"""Non-blocking project lock used by mutating Pixsembly commands."""

from __future__ import annotations

import contextlib
import fcntl
import os
import stat
from pathlib import Path
from typing import Iterator


class LockBusy(RuntimeError):
    """Raised when another process owns the project lock."""


class LockError(RuntimeError):
    """Raised when the lock path is not a regular file."""


def _lock_path(project_root: Path) -> Path:
    return Path(project_root) / ".pixsembly" / "locks" / "project.lock"


@contextlib.contextmanager
def project_lock(project_root: Path) -> Iterator[None]:
    """Acquire the project lock without waiting indefinitely or following links."""

    path = _lock_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = os.lstat(path)
        if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode):
            raise LockError("project.lock must be a regular file")
    except FileNotFoundError:
        pass
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise LockError("cannot open project.lock safely") from exc
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusy("project lock is held by another process") from exc
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)
