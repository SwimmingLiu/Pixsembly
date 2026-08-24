"""Load a signed-bytes manifest for a pre-release evidence package."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import atomic_write_json, canonical_json, read_json, sha256_file, validate_document


class EvidencePackageError(RuntimeError):
    """Raised when a pre-release evidence directory is incomplete or unsafe."""


def _reject_symlink_components(value: Path, message: str) -> None:
    absolute = Path(os.path.abspath(value))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            metadata = os.lstat(current)
        except FileNotFoundError:
            break
        if stat.S_ISLNK(metadata.st_mode):
            # macOS may expose temporary directories through a root-owned
            # /var alias. Caller-owned links, and a linked final target, are
            # never accepted.
            if current == absolute or metadata.st_uid != 0:
                raise EvidencePackageError(message)
            try:
                target = os.stat(current)
            except OSError as exc:
                raise EvidencePackageError(message) from exc
            if not stat.S_ISDIR(target.st_mode) or target.st_mode & 0o022:
                raise EvidencePackageError(message)
        elif stat.S_ISDIR(metadata.st_mode) and metadata.st_mode & 0o022:
            raise EvidencePackageError(message)


def build_evidence_package_checksums(
    root: Path,
    *,
    execution_id: str,
    run_id: str,
    checksums_name: str = "checksums.json",
) -> dict[str, Any]:
    """Create the checksum index after all evidence files have been written."""

    raw_root = Path(root)
    _reject_symlink_components(raw_root, "evidence package root contains a symbolic component")
    if raw_root.is_symlink() or not raw_root.is_dir():
        raise EvidencePackageError("evidence package root is unavailable")
    if "\\" in checksums_name or Path(checksums_name).is_absolute() or ".." in Path(checksums_name).parts:
        raise EvidencePackageError("evidence package checksums path is unsafe")
    root = raw_root.resolve()
    if root.stat().st_mode & 0o022:
        raise EvidencePackageError("evidence package root is writable by another user")
    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            if path.is_symlink():
                raise EvidencePackageError("evidence package contains a symbolic directory")
            continue
        if path.is_symlink() or not path.is_file():
            raise EvidencePackageError("evidence package contains an unsafe file")
        relative = path.relative_to(root).as_posix()
        if relative == checksums_name:
            continue
        mode = stat.S_IMODE(path.stat().st_mode)
        files.append({"path": relative, "size": path.stat().st_size, "mode": mode, "sha256": sha256_file(path)})
    if not files:
        raise EvidencePackageError("evidence package has no files")
    body = {
        "schema_version": "1.0",
        "kind": "evidence_package_checksums",
        "execution_id": execution_id,
        "run_id": run_id,
        "files": files,
    }
    checksums = {**body, "manifest_sha256": "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()}
    try:
        validate_document(checksums, "evidence-package-checksums.schema.json")
        atomic_write_json(root / checksums_name, checksums)
    except Exception as exc:
        raise EvidencePackageError("evidence package checksums cannot be written") from exc
    return checksums


def assemble_evidence_package(
    destination: Path,
    files: Mapping[str, Path],
    *,
    execution_id: str,
    run_id: str,
) -> dict[str, Any]:
    """Copy protected records into a new package, then index their bytes."""

    target = Path(destination)
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_dir() or any(target.iterdir()):
            raise EvidencePackageError("evidence package destination is not empty")
    else:
        target.mkdir(parents=True, exist_ok=False)
    if not isinstance(files, Mapping) or not files:
        raise EvidencePackageError("evidence package source files are missing")
    for relative, source_value in files.items():
        relative_path = Path(str(relative))
        _safe_relative(relative_path.as_posix())
        source = Path(source_value)
        _reject_symlink_components(source, "evidence package source contains a symbolic component")
        if not source.is_absolute() or source.is_symlink() or not source.is_file() or source.stat().st_mode & 0o022:
            raise EvidencePackageError(f"evidence package source is unavailable: {relative}")
        parent = target
        for part in relative_path.parts[:-1]:
            parent = parent / part
            if parent.is_symlink():
                raise EvidencePackageError("evidence package destination contains a symbolic component")
            parent.mkdir(exist_ok=True)
        target_file = target / relative_path
        if target_file.exists() or target_file.is_symlink():
            raise EvidencePackageError(f"evidence package contains duplicate destination: {relative}")
        shutil.copyfile(source, target_file)
        target_file.chmod(stat.S_IMODE(source.stat().st_mode))
    return build_evidence_package_checksums(target, execution_id=execution_id, run_id=run_id)


def _safe_relative(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise EvidencePackageError("evidence package path is invalid")
    path = Path(value)
    if path.is_absolute() or "." in path.parts or ".." in path.parts:
        raise EvidencePackageError("evidence package path is unsafe")
    return path.as_posix()


def load_evidence_package(
    root: Path,
    *,
    execution_id: str,
    run_id: str,
    checksums_name: str = "checksums.json",
) -> dict[str, Any]:
    """Verify every package file before any admission check consumes it."""

    raw_root = Path(root)
    _reject_symlink_components(raw_root, "evidence package root contains a symbolic component")
    if raw_root.is_symlink():
        raise EvidencePackageError("evidence package root is symbolic")
    root = raw_root.resolve()
    if not root.is_absolute() or not root.is_dir():
        raise EvidencePackageError("evidence package root is unavailable")
    if root.stat().st_mode & 0o022:
        raise EvidencePackageError("evidence package root is writable by another user")
    if "\\" in checksums_name or Path(checksums_name).is_absolute() or ".." in Path(checksums_name).parts:
        raise EvidencePackageError("evidence package checksums path is unsafe")
    checksums_path = root / checksums_name
    _reject_symlink_components(checksums_path.parent, "evidence package checksums path contains a symbolic component")
    if checksums_path.is_symlink() or not checksums_path.is_file():
        raise EvidencePackageError("evidence package checksums are missing")
    try:
        checksums = read_json(checksums_path)
        validate_document(checksums, "evidence-package-checksums.schema.json")
    except Exception as exc:
        raise EvidencePackageError("evidence package checksums are invalid") from exc
    if checksums.get("execution_id") != execution_id or checksums.get("run_id") != run_id:
        raise EvidencePackageError("evidence package identity does not match the request")
    entries = checksums.get("files")
    if not isinstance(entries, list):
        raise EvidencePackageError("evidence package has no file list")
    expected: dict[str, Mapping[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise EvidencePackageError("evidence package file entry is invalid")
        relative = _safe_relative(entry.get("path"))
        if relative in expected:
            raise EvidencePackageError("evidence package contains duplicate files")
        expected[relative] = entry
    actual: dict[str, Path] = {}
    for path in root.rglob("*"):
        if path.is_dir():
            if path.is_symlink():
                raise EvidencePackageError("evidence package contains a symbolic directory")
            continue
        if path.is_symlink() or not path.is_file():
            raise EvidencePackageError("evidence package contains an unsafe file")
        relative = path.relative_to(root).as_posix()
        if relative == checksums_name:
            continue
        actual[relative] = path
    if set(expected) != set(actual):
        raise EvidencePackageError("evidence package file list does not match its directory")
    verified: list[dict[str, Any]] = []
    for relative in sorted(expected):
        entry = expected[relative]
        path = actual[relative]
        mode = stat.S_IMODE(path.stat().st_mode)
        if entry.get("size") != path.stat().st_size or entry.get("mode") != mode or entry.get("sha256") != sha256_file(path):
            raise EvidencePackageError(f"evidence package file changed: {relative}")
        verified.append({"path": relative, "size": path.stat().st_size, "mode": mode, "sha256": entry["sha256"]})
    body = {"schema_version": checksums["schema_version"], "kind": checksums["kind"], "execution_id": execution_id, "run_id": run_id, "files": verified}
    digest = "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()
    if checksums.get("manifest_sha256") != digest:
        raise EvidencePackageError("evidence package checksums digest is invalid")
    return {**body, "manifest_sha256": digest}


__all__ = ["EvidencePackageError", "assemble_evidence_package", "build_evidence_package_checksums", "load_evidence_package"]
