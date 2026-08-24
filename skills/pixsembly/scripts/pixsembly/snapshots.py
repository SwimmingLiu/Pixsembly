"""Byte snapshots that do not rely on links, descriptors, or original paths."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any


class SnapshotError(ValueError):
    """Raised when an input cannot be copied as an immutable byte snapshot."""


def _open_regular(path: Path) -> tuple[int, os.stat_result]:
    try:
        metadata = os.lstat(path)
    except OSError as exc:
        raise SnapshotError(f"cannot inspect input: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode):
        raise SnapshotError(f"input is a symbolic link: {path}")
    if not stat.S_ISREG(metadata.st_mode):
        raise SnapshotError(f"input must be a regular file: {path}")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise SnapshotError(f"cannot open input safely: {path}") from exc
    opened = os.fstat(descriptor)
    if opened.st_dev != metadata.st_dev or opened.st_ino != metadata.st_ino:
        os.close(descriptor)
        raise SnapshotError(f"input changed while opening: {path}")
    return descriptor, opened


def copy_byte_snapshot(source: Path, destination: Path, *, relative_path: str) -> dict[str, Any]:
    """Copy source bytes to destination and return a relative content record."""

    source = Path(source)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, opened_before = _open_regular(source)
    digest = hashlib.sha256()
    temporary = destination.with_name(f".{destination.name}.tmp")
    try:
        with os.fdopen(descriptor, "rb", closefd=True) as source_stream:
            with temporary.open("wb") as target_stream:
                while True:
                    chunk = source_stream.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    target_stream.write(chunk)
                target_stream.flush()
                os.fsync(target_stream.fileno())
        descriptor = -1
        opened_after = os.lstat(source)
        if (
            stat.S_ISLNK(opened_after.st_mode)
            or opened_after.st_dev != opened_before.st_dev
            or opened_after.st_ino != opened_before.st_ino
            or opened_after.st_size != opened_before.st_size
            or opened_after.st_mtime_ns != opened_before.st_mtime_ns
        ):
            raise SnapshotError(f"input changed while copying: {source}")
        os.replace(temporary, destination)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return {
        "source_path": str(source),
        "snapshot_path": relative_path,
        "sha256": "sha256:" + digest.hexdigest(),
        "bytes": opened_before.st_size,
    }
