"""Prepare and publish frontend files only inside the confirmed write scope."""

from __future__ import annotations

import os
import stat
import uuid
import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import atomic_write_json, canonical_json, read_json, sha256_file
from .frontend import FrontendError
from .scope import load_authorization
from .state import _root
from .journal import update_journal_entry, write_journal_entry
from .locks import project_lock


class WriteConflict(FrontendError):
    """Raised when a target changed after the write plan was prepared."""

    status = "ask_user"


def _relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise FrontendError("write path must be a non-empty project-relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        raise FrontendError("write path must not contain absolute, parent or dot segments")
    if any(part in {".git", ".git-hooks", ".pixsembly"} or part == ".env" or part.startswith(".env.") for part in path.parts):
        raise FrontendError("write path is reserved")
    return path.as_posix()


def _under(path: str, roots: list[str]) -> bool:
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


def _check_components(root: Path, relative: str) -> None:
    current = root
    parts = Path(relative).parts
    for part in parts[:-1]:
        current = current / part
        if current.exists() or current.is_symlink():
            metadata = os.lstat(current)
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise FrontendError(f"write parent is not a real directory: {relative}")


def _check_internal_frontend_directory(root: Path) -> Path:
    current = root / ".pixsembly"
    for part in ("frontend",):
        current = current / part
        if current.exists() or current.is_symlink():
            metadata = os.lstat(current)
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise FrontendError(".pixsembly/frontend must be a real directory")
        else:
            current.mkdir()
    return current


def _content_bytes(value: str | bytes | Path) -> bytes:
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, bytes):
        return value
    if isinstance(value, Path):
        if value.is_symlink() or not value.is_file():
            raise FrontendError("candidate content must be a regular file")
        return value.read_bytes()
    raise FrontendError("write content must be text or bytes")


def _open_parent_fd(root: Path, relative: str) -> int:
    """Open every parent directory with O_NOFOLLOW.

    Later operations use this descriptor rather than resolving the path again,
    so replacing a parent with a symlink cannot redirect the publication.
    """

    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(root, flags)
    try:
        for part in Path(relative).parts[:-1]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                os.mkdir(part, mode=0o755, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except Exception:
        os.close(fd)
        raise


def _hash_fd(fd: int) -> str:
    digest = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _read_at(parent_fd: int, name: str) -> tuple[bytes, os.stat_result] | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except (FileNotFoundError, OSError):
        return None
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise FrontendError(f"write target is not a regular file: {name}")
        data = b""
        os.lseek(fd, 0, os.SEEK_SET)
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            data += chunk
        return data, metadata
    finally:
        os.close(fd)


def _matches_original_at(parent_fd: int, name: str, original: Mapping[str, Any]) -> bool:
    try:
        metadata = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return not original.get("exists")
    except OSError:
        return False
    if not original.get("exists"):
        return False
    if not stat.S_ISREG(metadata.st_mode):
        return False
    try:
        fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
    except OSError:
        return False
    try:
        return (
            metadata.st_dev == original.get("device")
            and metadata.st_ino == original.get("inode")
            and _hash_fd(fd) == original.get("sha256")
        )
    finally:
        os.close(fd)


def _publish_at(parent_fd: int, name: str, data: bytes, original: Mapping[str, Any] | None = None) -> tuple[str, int]:
    # Updating an existing file through its already-open inode avoids
    # replacing a file that a user swapped in after the preflight check.  A
    # newly created file uses a no-replace hard link so a concurrent creator
    # wins rather than being silently overwritten.
    existing_fd: int | None = None
    try:
        existing_fd = os.open(name, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
    except FileNotFoundError:
        existing_fd = None
    if existing_fd is not None:
        try:
            metadata = os.fstat(existing_fd)
            if not stat.S_ISREG(metadata.st_mode):
                raise FrontendError(f"write target is not a regular file: {name}")
            if original is not None:
                if not original.get("exists"):
                    raise WriteConflict(f"file was created concurrently: {name}; ask_user")
                if (
                    metadata.st_dev != original.get("device")
                    or metadata.st_ino != original.get("inode")
                    or _hash_fd(existing_fd) != original.get("sha256")
                ):
                    raise WriteConflict(f"file changed concurrently: {name}; ask_user")
            os.ftruncate(existing_fd, 0)
            offset = 0
            while offset < len(data):
                offset += os.write(existing_fd, data[offset:])
            os.fsync(existing_fd)
            return _hash_fd(existing_fd), metadata.st_ino
        finally:
            os.close(existing_fd)

    if original is not None and original.get("exists"):
        raise WriteConflict(f"file was removed concurrently: {name}; ask_user")
    temporary = f".{name}.{uuid.uuid4().hex}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temporary, flags, 0o644, dir_fd=parent_fd)
    try:
        offset = 0
        while offset < len(data):
            offset += os.write(fd, data[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(temporary, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd, follow_symlinks=False)
    finally:
        try:
            os.unlink(temporary, dir_fd=parent_fd)
        except FileNotFoundError:
            pass
    try:
        os.fsync(parent_fd)
    except OSError:
        # The file is already durable on filesystems without directory fsync;
        # the journal still records the publication boundary.
        pass
    check_fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
    try:
        metadata = os.fstat(check_fd)
        return _hash_fd(check_fd), metadata.st_ino
    finally:
        os.close(check_fd)


def _authorization_checksum(root: Path) -> str:
    return sha256_file(root / ".pixsembly/scope/authorization.json")


def create_write_plan(project_root: Path, files: Mapping[str, str | bytes | Path]) -> dict[str, Any]:
    """Create a content-bearing plan after checking the current authorization."""

    root = _root(project_root)
    if not isinstance(files, Mapping) or not files:
        raise FrontendError("files must be a non-empty object")
    authorization = load_authorization(root)
    _check_internal_frontend_directory(root)
    allowed_write = list(authorization.get("allowed_write_paths", []))
    allowed_create = list(authorization.get("allowed_create_paths", []))
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    candidate_root = (root / ".pixsembly/frontend/candidates").resolve(strict=False)
    for raw_path, content in files.items():
        relative = _relative_path(raw_path)
        if relative in seen:
            raise FrontendError(f"duplicate write path: {relative}")
        seen.add(relative)
        _check_components(root, relative)
        destination = root / relative
        exists = destination.exists() or destination.is_symlink()
        if exists:
            metadata = os.lstat(destination)
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                raise FrontendError(f"write target is not a regular file: {relative}")
            if not _under(relative, allowed_write):
                raise FrontendError(f"path is not authorized for update: {relative}")
            original = {
                "exists": True,
                "sha256": sha256_file(destination),
                "device": metadata.st_dev,
                "inode": metadata.st_ino,
            }
            action = "update"
        else:
            if not _under(relative, allowed_create):
                raise FrontendError(f"path is not authorized for creation: {relative}")
            original = {"exists": False, "sha256": None, "device": None, "inode": None}
            action = "create"
        if isinstance(content, Path):
            try:
                candidate = content.resolve(strict=True)
            except OSError as exc:
                raise FrontendError("candidate content cannot be resolved") from exc
            if candidate_root not in candidate.parents:
                raise FrontendError("candidate content must be inside frontend scratch")
        raw_content = _content_bytes(content)
        try:
            serialized_content = raw_content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FrontendError("write-plan content must be UTF-8 text") from exc
        entries.append(
            {
                "path": relative,
                "action": action,
                "original": original,
                "content": serialized_content,
                "content_sha256": "sha256:" + hashlib.sha256(raw_content).hexdigest(),
            }
        )
    plan = {
        "schema_version": "2.0",
        "plan_id": "write-" + uuid.uuid4().hex,
        "project_id": authorization["project_id"],
        "authorization_sha256": _authorization_checksum(root),
        "files": entries,
        "status": "ready",
    }
    from .contracts import validate_document
    validate_document(plan, "write-plan.schema.json")
    atomic_write_json(root / ".pixsembly/frontend/write-plan.json", plan)
    return plan


def _matches_original(path: Path, original: Mapping[str, Any]) -> bool:
    exists = path.exists() or path.is_symlink()
    if not original.get("exists"):
        return not exists
    if not exists or path.is_symlink():
        return False
    metadata = os.lstat(path)
    return (
        stat.S_ISREG(metadata.st_mode)
        and metadata.st_dev == original.get("device")
        and metadata.st_ino == original.get("inode")
        and sha256_file(path) == original.get("sha256")
    )


def apply_write_plan(project_root: Path, plan: Mapping[str, Any], contents: Mapping[str, str | bytes | Path] | None = None) -> dict[str, Any]:
    """Publish all planned files or leave the project unchanged on conflict."""

    root = _root(project_root)
    if not isinstance(plan, Mapping) or plan.get("schema_version") != "2.0":
        raise FrontendError("write plan is invalid")
    from .contracts import validate_document, ContractError
    try:
        validate_document(dict(plan), "write-plan.schema.json")
    except ContractError as exc:
        raise FrontendError("write plan does not match its Schema") from exc
    if plan.get("status") != "ready":
        raise FrontendError("write plan is not ready")
    stored_plan_path = root / ".pixsembly/frontend/write-plan.json"
    if stored_plan_path.is_symlink() or not stored_plan_path.is_file():
        raise WriteConflict("write plan is missing; ask_user")
    try:
        stored_plan = read_json(stored_plan_path)
    except Exception as exc:
        raise WriteConflict("stored write plan is invalid; ask_user") from exc
    if not isinstance(stored_plan, Mapping) or canonical_json(dict(stored_plan)) != canonical_json(dict(plan)):
        raise WriteConflict("write plan changed; ask_user")
    with project_lock(root):
        try:
            locked_stored_plan = read_json(stored_plan_path)
        except Exception as exc:
            raise WriteConflict("stored write plan is invalid; ask_user") from exc
        if not isinstance(locked_stored_plan, Mapping) or canonical_json(dict(locked_stored_plan)) != canonical_json(dict(plan)):
            raise WriteConflict("write plan changed; ask_user")
        authorization = load_authorization(root)
        _check_internal_frontend_directory(root)
        if plan.get("project_id") != authorization["project_id"] or plan.get("authorization_sha256") != _authorization_checksum(root):
            raise WriteConflict("authorization changed; ask_user")
        entries = plan.get("files")
        if not isinstance(entries, list) or not entries:
            raise FrontendError("write plan files must be a non-empty array")
        if contents is not None:
            plan_paths = {raw.get("path") for raw in entries if isinstance(raw, Mapping)}
            unexpected = set(contents) - plan_paths
            if unexpected:
                raise FrontendError("supplied content contains an unplanned path")
        payloads: dict[str, bytes] = {}
        parents: dict[str, int] = {}
        try:
            for raw in entries:
                if not isinstance(raw, Mapping):
                    raise FrontendError("write plan entry must be an object")
                relative = _relative_path(raw.get("path"))
                if relative in payloads:
                    raise FrontendError(f"duplicate write path: {relative}")
                allowed_write = list(authorization.get("allowed_write_paths", []))
                allowed_create = list(authorization.get("allowed_create_paths", []))
                destination = root / relative
                exists = destination.exists() or destination.is_symlink()
                if exists:
                    if not _under(relative, allowed_write):
                        raise WriteConflict(f"path is not authorized for update: {relative}; ask_user")
                elif not _under(relative, allowed_create):
                    raise WriteConflict(f"path is not authorized for creation: {relative}; ask_user")
                original = raw.get("original")
                if not isinstance(original, Mapping):
                    raise FrontendError(f"write plan original record is invalid: {relative}")
                if bool(original.get("exists")) != exists:
                    raise WriteConflict(f"file existence changed: {relative}; ask_user")
                supplied = contents[relative] if contents is not None and relative in contents else raw.get("content", "")
                if isinstance(supplied, Path):
                    candidate_root = (root / ".pixsembly/frontend/candidates").resolve(strict=False)
                    try:
                        candidate = supplied.resolve(strict=True)
                    except OSError as exc:
                        raise FrontendError("candidate content cannot be resolved") from exc
                    if candidate_root not in candidate.parents:
                        raise FrontendError("candidate content must be inside frontend scratch")
                payloads[relative] = _content_bytes(supplied)
                expected_content_hash = raw.get("content_sha256")
                actual_content_hash = "sha256:" + hashlib.sha256(payloads[relative]).hexdigest()
                if expected_content_hash != actual_content_hash:
                    raise WriteConflict(f"planned content changed: {relative}; ask_user")
                parent_fd = _open_parent_fd(root, relative)
                parents[relative] = parent_fd
                if not _matches_original_at(parent_fd, Path(relative).name, raw.get("original", {})):
                    raise WriteConflict(f"file changed: {relative}; ask_user")
        except Exception:
            for fd in parents.values():
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise

        journal_files: list[dict[str, Any]] = []
        backups: dict[str, bytes | None] = {}
        for relative, data in payloads.items():
            name = Path(relative).name
            old = _read_at(parents[relative], name)
            backups[relative] = old[0] if old else None
            journal_files.append({
                "path": relative,
                "previous_bytes": old[0].hex() if old else None,
                "new_sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
            })
        journal_path = write_journal_entry(root, operation="frontend_write", files=journal_files)
        written: list[tuple[str, str, int]] = []
        try:
            update_journal_entry(journal_path, status="publishing")
            for relative, data in payloads.items():
                raw_entry = next(item for item in entries if isinstance(item, Mapping) and item.get("path") == relative)
                digest, inode = _publish_at(
                    parents[relative],
                    Path(relative).name,
                    data,
                    raw_entry.get("original", {}),
                )
                written.append((relative, digest, inode))
                update_journal_entry(journal_path, status="publishing", file_updates={relative: {"new_inode": inode}})
            atomic_write_json(root / ".pixsembly/frontend/write-plan-result.json", {"schema_version": "2.0", "plan_id": plan["plan_id"], "status": "passed", "paths": sorted(payloads)})
            update_journal_entry(journal_path, status="committed")
            return {"status": "passed", "plan_id": plan["plan_id"], "paths": sorted(payloads)}
        except Exception as exc:
            try:
                update_journal_entry(journal_path, status="failed", error=str(exc))
            except Exception:
                pass
            # Restore only through the already-open parent descriptor, and
            # only while the newly published inode and bytes are still ours.
            for relative, digest, inode in reversed(written):
                fd = parents[relative]
                name = Path(relative).name
                try:
                    current_fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
                    metadata = os.fstat(current_fd)
                    current_digest = _hash_fd(current_fd)
                    os.close(current_fd)
                    if metadata.st_ino != inode or current_digest != digest:
                        continue
                    previous = backups[relative]
                    if previous is None:
                        os.unlink(name, dir_fd=fd)
                    else:
                        _publish_at(fd, name, previous)
                except OSError:
                    continue
            raise
        finally:
            for fd in parents.values():
                try:
                    os.close(fd)
                except OSError:
                    pass


safe_write = apply_write_plan


__all__ = ["WriteConflict", "apply_write_plan", "create_write_plan", "safe_write"]
