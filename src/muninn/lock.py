"""`flock` locks, which the kernel releases when the process dies, however it dies."""

import fcntl
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path


class LockHeld(Exception):
    """Another process holds the lock."""


def acquire(path: Path, *, blocking: bool = False) -> int:
    """Lock `path` and return the descriptor that holds the lock until it is closed everywhere."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    except BlockingIOError:
        os.close(descriptor)
        raise LockHeld(f"another muninn process holds {path}") from None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


@contextmanager
def file_lock(path: Path, *, blocking: bool = False) -> Generator[None]:
    """Hold the lock on `path`, creating the file. Unless `blocking`, raise `LockHeld` if taken."""
    descriptor = acquire(path, blocking=blocking)
    try:
        yield
    finally:
        os.close(descriptor)
