"""Durable transaction notes used by later recovery steps."""

from __future__ import annotations

import hashlib
import os
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .contracts import atomic_write_json, read_json, sha256_file


def _journal_directory(project_root: Path) -> Path:
    root = Path(project_root)
    pixsembly = root / ".pixsembly"
    if pixsembly.is_symlink() or not pixsembly.is_dir():
        raise OSError(".pixsembly must be a real directory")
    directory = pixsembly / "journal"
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise OSError("journal directory must be a real directory")
    directory.mkdir(exist_ok=True)
    return directory


def _safe_relative_path(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("journal path is invalid")
    path = Path(value)
    if path.is_absolute() or "." in path.parts or ".." in path.parts:
        raise ValueError("journal path must be relative")
    if any(part.startswith(".") and part != ".pixsembly" for part in path.parts):
        raise ValueError("journal path is reserved")
    return path.as_posix()


def _hash_fd(fd: int) -> str:
    digest = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _open_parent(root: Path, relative: str) -> tuple[int, str]:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(root, flags)
    try:
        parts = Path(relative).parts
        for part in parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd, parts[-1]
    except Exception:
        os.close(fd)
        raise


def _restore_file(parent_fd: int, name: str, previous: bytes | None, previous_mode: int | None = None) -> None:
    if previous is None:
        os.unlink(name, dir_fd=parent_fd)
        return
    temporary = f".{name}.{uuid.uuid4().hex}.recovery"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temporary, flags, 0o644, dir_fd=parent_fd)
    try:
        offset = 0
        while offset < len(previous):
            offset += os.write(fd, previous[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(temporary, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    if previous_mode is not None:
        restored_fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
        try:
            os.fchmod(restored_fd, previous_mode)
        finally:
            os.close(restored_fd)
    try:
        os.fsync(parent_fd)
    except OSError:
        pass


def write_journal_entry(project_root: Path, *, operation: str, files: list[dict[str, Any]]) -> Path:
    journal_dir = _journal_directory(Path(project_root))
    transaction_id = f"txn-{uuid.uuid4().hex}"
    path = journal_dir / f"{transaction_id}.json"
    atomic_write_json(
        path,
        {
            "schema_version": "2.0",
            "transaction_id": transaction_id,
            "operation": operation,
            "files": files,
            "status": "prepared",
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return path


def update_journal_entry(path: Path, *, status: str, error: str | None = None, file_updates: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Durably advance a transaction record after each publication boundary."""

    if status not in {"prepared", "publishing", "committed", "failed", "recovered"}:
        raise ValueError("unsupported journal status")
    value = read_json(Path(path))
    if not isinstance(value, dict):
        raise ValueError("journal entry must be an object")
    value["status"] = status
    value["updated_at"] = datetime.now(timezone.utc).isoformat()
    if error:
        value["error"] = error[:500]
    if file_updates:
        for raw in value.get("files", []):
            if isinstance(raw, dict) and raw.get("path") in file_updates:
                raw.update(dict(file_updates[raw["path"]]))
    atomic_write_json(Path(path), value)
    return value


def recover_journals(project_root: Path) -> list[dict[str, Any]]:
    """Recover interrupted writes without replacing a user's later change."""

    root = Path(project_root)
    try:
        journal_dir = _journal_directory(root)
    except OSError:
        return []
    recovered: list[dict[str, Any]] = []
    for path in sorted(journal_dir.glob("txn-*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            entry = read_json(path)
        except Exception:
            continue
        if not isinstance(entry, dict) or entry.get("status") not in {"prepared", "publishing", "failed"}:
            continue
        changed: list[str] = []
        skipped: list[str] = []
        for raw in entry.get("files", []):
            if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
                continue
            try:
                relative = _safe_relative_path(raw["path"])
                parent_fd, name = _open_parent(root, relative)
            except (OSError, ValueError):
                skipped.append(str(raw.get("path")))
                continue
            expected_new = raw.get("new_sha256")
            current_hash = None
            current_inode = None
            current_mode = None
            try:
                current_fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
                metadata = os.fstat(current_fd)
                if stat.S_ISREG(metadata.st_mode):
                    current_hash = _hash_fd(current_fd)
                    current_inode = metadata.st_ino
                    current_mode = stat.S_IMODE(metadata.st_mode)
                os.close(current_fd)
            except OSError:
                current_hash = None
                current_inode = None
            if (
                current_hash != expected_new
                or (raw.get("new_inode") is not None and current_inode != raw.get("new_inode"))
                or (raw.get("new_mode") is not None and current_mode != raw.get("new_mode"))
            ):
                skipped.append(raw["path"])
                os.close(parent_fd)
                continue
            previous = raw.get("previous_bytes")
            try:
                previous_bytes = None if previous is None else bytes.fromhex(previous)
                _restore_file(parent_fd, name, previous_bytes, raw.get("previous_mode"))
                changed.append(raw["path"])
            except (OSError, ValueError):
                skipped.append(raw["path"])
            finally:
                os.close(parent_fd)
        try:
            updated = update_journal_entry(path, status="recovered")
        except Exception:
            updated = entry
        recovered.append({"transaction_id": entry.get("transaction_id"), "changed": changed, "skipped": skipped, "status": updated.get("status")})
    return recovered


__all__ = ["recover_journals", "update_journal_entry", "write_journal_entry"]
