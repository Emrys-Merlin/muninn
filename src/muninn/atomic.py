"""Writing files so that a reader, or a crash, never sees half of one.

The content goes to a temporary file next to the target (hidden, so Obsidian Sync and the Git scope
ignore it), is flushed to disk and then moved into place. A crash can leave the temporary file.
"""

import os
import stat
import tempfile
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from pathlib import Path

TEMP_PREFIX = ".muninn-tmp-"


def atomic_write(
    path: Path, data: bytes, *, mode: int = 0o644, check: Callable[[], None] | None = None
) -> None:
    """Create or replace `path`. A replaced file keeps its permissions; `mode` is for new ones.

    `check` runs at the last moment before the replacement and can prevent it by raising.
    """
    with suppress(FileNotFoundError):
        mode = stat.S_IMODE(path.stat().st_mode)
    with _temporary(path, data, mode) as temporary:
        if check:
            check()
        os.replace(temporary, path)
        sync_folder(path.parent)


def atomic_create(path: Path, data: bytes, *, mode: int = 0o644) -> None:
    """Create `path`. Never replaces anything: raises `FileExistsError` if it exists."""
    with _temporary(path, data, mode) as temporary:
        # Unlike a rename, a hard link fails if the target exists.
        os.link(temporary, path)
        sync_folder(path.parent)


@contextmanager
def _temporary(path: Path, data: bytes, mode: int) -> Generator[Path]:
    descriptor, name = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def sync_folder(folder: Path) -> None:
    """Make sure that changes to the list of files in `folder` survive a power cut."""
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
