"""Moving the content of large files between the vault and the server of Git LFS."""

import hashlib
import logging
import os
import re
import shutil
from collections.abc import Iterable, Mapping
from pathlib import Path

from muninn.atomic import atomic_write
from muninn.git.lfs import Pointer
from muninn.git.repo import GitError, Repo

log = logging.getLogger(__name__)

_CHUNK = 256 << 20
"""Bytes to download at once, so that the state folder never holds all files of the vault."""
_BATCH = 200
"""Files to upload with one command."""
_TRIES = 3
"""Downloads in a row that bring nothing before the rest is left for the next round."""


class Unavailable(Exception):
    """The content of a file cannot be had now."""


class LfsStore:
    """Content on its way to or from the server.

    What goes up waits in a folder of its own from before its commit exists until it is uploaded.
    So no commit is ever pushed whose content the server lacks, even after a kill.
    """

    def __init__(self, repo: Repo, *, dry: bool = False) -> None:
        self._repo = repo
        self._dry = dry
        self._waiting = repo.folder / "lfs-upload"

    def stage(self, data: bytes) -> None:
        """Keep `data` until the next upload."""
        path = self._waiting / hashlib.sha256(data).hexdigest()
        if not self._dry and not path.exists():
            self._waiting.mkdir(exist_ok=True)
            atomic_write(path, data)

    def upload(self, config: str) -> None:
        """Bring all that waits to the server. `config` is a commit with the LFS settings."""
        if not self._waiting.exists():
            return
        waiting = []
        for path in sorted(self._waiting.iterdir()):
            if re.fullmatch("[0-9a-f]{64}", path.name):
                waiting.append(path)
            else:
                path.unlink()  # Left by a killed process.
        if waiting:
            files = "1 file" if len(waiting) == 1 else f"{len(waiting)} files"
            log.info("uploading %s to Git LFS; this can take a few minutes", files)
        for start in range(0, len(waiting), _BATCH):
            batch = waiting[start : start + _BATCH]
            for path in batch:
                target = self._repo.lfs_file(path.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.unlink(missing_ok=True)
                os.link(path, target)
            self._repo.lfs_push((path.name for path in batch), config)
            for path in batch:
                path.unlink()
                self._repo.lfs_file(path.name).unlink()

    def clean(self, keep: Iterable[str]) -> None:
        """Delete all downloads but those with the SHA-256 in `keep`."""
        kept = {self._repo.lfs_file(digest) for digest in keep}
        folder = self._repo.path / "lfs"
        if not kept:
            shutil.rmtree(folder, ignore_errors=True)
            return
        for path in (folder / "objects").rglob("*"):
            if path.is_file() and path not in kept:
                path.unlink()


class Downloads:
    """The content of files, downloaded in chunks as it is needed."""

    def __init__(
        self, repo: Repo, pointers: Mapping[str, Pointer], order: Iterable[str], config: str
    ) -> None:
        """`order` has the pointers' object IDs as they will be asked for."""
        self._repo = repo
        self._pointers = pointers
        self._left = list(dict.fromkeys(order))
        self._config = config
        self._failures = 0
        self._reason = ""

    def get(self, oid: str) -> bytes:
        """The content that the pointer `oid` stands for."""
        pointer = self._pointers[oid]
        path = self._repo.lfs_file(pointer.sha256)
        if not path.exists() and self._failures < _TRIES:
            self._fetch(oid)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise Unavailable(
                f"no content from the Git LFS server ({self._reason or 'it is missing'})"
            ) from None
        if len(data) != pointer.size or hashlib.sha256(data).hexdigest() != pointer.sha256:
            path.unlink()
            raise Unavailable("its content from the Git LFS server is damaged")
        return data

    def _fetch(self, first: str) -> None:
        chunk, size = [first], self._pointers[first].size
        if first in self._left:
            del self._left[: self._left.index(first) + 1]
        while self._left and size + self._pointers[self._left[0]].size <= _CHUNK:
            chunk.append(self._left.pop(0))
            size += self._pointers[chunk[-1]].size
        try:
            self._reason = self._repo.lfs_fetch(chunk, self._config)
        except GitError as error:
            self._reason = str(error)
        files: list[Path] = [self._repo.lfs_file(self._pointers[oid].sha256) for oid in chunk]
        self._failures = 0 if any(file.exists() for file in files) else self._failures + 1
