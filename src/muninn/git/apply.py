"""Bringing a merge into the vault, without touching anything edited since the snapshot."""

import logging
import os
import stat
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field

from muninn.atomic import atomic_create, atomic_write, sync_folder
from muninn.git.repo import GitError, Repo, Tree, blob_id
from muninn.git.scope import Scope, fold, nfc, parents, respell, show
from muninn.git.snapshot import Snapshot
from muninn.git.vault import Vault, VaultBusy
from muninn.runner import RetryableFailure

log = logging.getLogger(__name__)


class _Edited(Exception):
    """The file is no longer what the snapshot has. The next round merges it."""


class _Blocked(Exception):
    """The file cannot be written, and waiting will not help."""


@dataclass
class Applied:
    names: set[str]
    """The files and folders of the vault, as far as known."""
    edited: list[str] = field(default_factory=list)
    """Files left alone because they changed after the snapshot."""
    blocked: dict[str, str] = field(default_factory=dict)
    """Files that cannot be written, with the reason."""

    @property
    def complete(self) -> bool:
        return not self.edited and not self.blocked

    def problems(self) -> list[str]:
        return [
            f"{show(path)} cannot be updated in the vault: {reason}"
            for path, reason in sorted(self.blocked.items())
        ]


@dataclass
class _Changes:
    """Paths are spelled as on disk, contents are IDs."""

    replace: dict[str, tuple[str, str]] = field(default_factory=dict)
    create: dict[str, str] = field(default_factory=dict)
    delete: dict[str, str] = field(default_factory=dict)


class Applier:
    def __init__(self, repo: Repo, vault: Vault, scope: Scope) -> None:
        self._repo = repo
        self._vault = vault
        self._scope = scope

    def apply(self, snapshot: Snapshot, merged: Tree) -> Applied:
        """Change the vault from `snapshot` to `merged`."""
        changes = self._changes(snapshot, merged)
        result = Applied(set(snapshot.scan.names))

        def delete(path: str) -> None:
            if self._try(result, path, lambda: self._delete(path, changes.delete[path])):
                result.names.discard(path)

        # New files come first, so that a crash in between never looks like a mass deletion. Only
        # what is in their way goes before them.
        waiting = _in_the_way(changes)
        first = {path for paths in waiting.values() for path in paths}
        for path in sorted(first):
            delete(path)
        with self._repo.blobs() as read:
            for path, (old, new) in sorted(changes.replace.items()):
                self._try(result, path, lambda p=path, o=old, n=new: self._replace(p, o, read(n)))
            for path, new in sorted(changes.create.items()):
                if any(name in result.edited or name in result.blocked for name in waiting[path]):
                    result.edited.append(path)
                elif self._try(result, path, lambda p=path, n=new: self._create(p, read(n))):
                    result.names.add(path)
        # Not `first` again: by now, a new file may have the name.
        for path in sorted(changes.delete.keys() - first):
            delete(path)
        return result

    def _changes(self, snapshot: Snapshot, merged: Tree) -> _Changes:
        old = {path: entry.oid for path, entry in snapshot.tree.items() if entry.regular}
        new = {path: entry.oid for path, entry in merged.items() if entry.regular}
        changed = {path for path in old.keys() | new.keys() if old.get(path) != new.get(path)}
        changed = self._scope.select(changed)
        # A file whose name the remote only encodes differently stays the same file on disk.
        gone = {path for path in changed if path not in new}
        respelled = {nfc(path): path for path in gone}
        changes = _Changes()
        for path in changed & new.keys():
            source = path if path in old else respelled.pop(nfc(path), None)
            gone.discard(path if source is None else source)
            if source is None:
                disk = snapshot.disk.get(path) or respell(path, snapshot.scan.folders)
                changes.create[disk] = new[path]
            elif old[source] != new[path]:
                changes.replace[snapshot.disk[source]] = (old[source], new[path])
        for path in gone:
            changes.delete[snapshot.disk[path]] = old[path]
        return changes

    def _try(self, result: Applied, path: str, action: Callable[[], None]) -> bool:
        """Whether `action` could be done."""
        if path in result.edited or path in result.blocked:
            return False
        try:
            action()
        except GitError:
            raise  # Not about this file.
        except _Edited, VaultBusy:
            log.info("%s changed since the snapshot; left alone", show(path))
            result.edited.append(path)
        except _Blocked as error:
            result.blocked[path] = str(error)
        except OSError as error:
            result.blocked[path] = error.strerror or type(error).__name__
        except RetryableFailure as error:
            result.blocked[path] = str(error)
        else:
            return True
        return False

    def _current(self, path: str) -> str | None:
        """The ID of the file's content now, or None if there is no such file."""
        for name in [*reversed(parents(path)), path]:
            try:
                mode = (self._vault.path / name).lstat().st_mode
            except FileNotFoundError:
                return None
            if stat.S_ISLNK(mode):
                # Writing through it could end up outside the vault.
                raise _Blocked(f"{show(name)} is a symbolic link")
            if name != path and not stat.S_ISDIR(mode):
                raise _Blocked(f"{show(name)} is not a folder")
        if not stat.S_ISREG(mode):
            raise _Blocked("something else has this name")
        return blob_id(self._vault.read(path))

    def _replace(self, path: str, old: str, data: bytes) -> None:
        def check() -> None:
            if self._current(path) != old:
                raise _Edited

        if self._current(path) == blob_id(data):
            return
        check()
        atomic_write(self._vault.path / path, data, check=check)

    def _create(self, path: str, data: bytes) -> None:
        current = self._current(path)
        if current is None:
            target = self._vault.path / path
            for folder in reversed(parents(path)):
                if not (self._vault.path / folder).exists():
                    (self._vault.path / folder).mkdir()
                    sync_folder((self._vault.path / folder).parent)
            try:
                atomic_create(target, data)
            except FileExistsError:
                raise _Edited from None
        elif current != blob_id(data):
            raise _Edited

    def _delete(self, path: str, old: str) -> None:
        current = self._current(path)
        if current is None:
            return
        if current != old:
            raise _Edited
        target = self._vault.path / path
        target.unlink()
        sync_folder(target.parent)
        # Git knows no empty folders. One that still has a file, even a hidden one, stays.
        with suppress(OSError):
            for folder in parents(path):
                os.rmdir(self._vault.path / folder)


def _in_the_way(changes: _Changes) -> dict[str, list[str]]:
    """For each new file, the deleted ones that must go first: folder against file, or same name."""
    files: dict[str, list[str]] = {}
    inside: dict[str, list[str]] = {}
    for path in changes.delete:
        files.setdefault(fold(path), []).append(path)
        for folder in parents(path):
            inside.setdefault(fold(folder), []).append(path)
    return {
        path: [
            *inside.get(fold(path), []),
            *(other for name in [path, *parents(path)] for other in files.get(fold(name), [])),
        ]
        for path in changes.create
    }
