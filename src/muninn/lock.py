"""`flock` locks, which the kernel releases when the process dies, however it dies."""

import fcntl
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path


class LockHeld(Exception):
    """Another process holds the lock."""


@contextmanager
def file_lock(path: Path, *, blocking: bool = False) -> Generator[None]:
    """Hold the lock on `path`, creating the file. Unless `blocking`, raise `LockHeld` if taken."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            raise LockHeld(f"another muninn process holds {path}") from None
        yield
    finally:
        os.close(descriptor)
