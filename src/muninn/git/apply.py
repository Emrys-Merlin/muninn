"""Bringing a merge into the vault, without touching anything edited since the snapshot."""

import logging
import os
import stat
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field

from muninn.atomic import atomic_create, atomic_write, sync_folder
from muninn.git.lfs import Pointer, write_pointer
from muninn.git.lfs_store import Downloads, LfsStore, Unavailable
from muninn.git.plugins import NotAPluginList, PluginList
from muninn.git.repo import GitError, Repo, Tree, blob_id
from muninn.git.scope import PLUGIN_MANIFEST, Scope, fold, nfc, parents, respell, show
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

    def written(self) -> dict[str, str]:
        """The new content of all files that get one."""
        replaced = {path: new for path, (_, new) in self.replace.items()}
        return dict(sorted(replaced.items())) | dict(sorted(self.create.items()))


class Applier:
    def __init__(
        self,
        repo: Repo,
        lfs: LfsStore,
        vault: Vault,
        scope: Scope,
        plugin_list: PluginList,
        max_size_mib: int,
    ) -> None:
        self._repo = repo
        self._lfs = lfs
        self._max_size_mib = max_size_mib
        self._vault = vault
        self._scope = scope
        self._plugin_list = plugin_list

    def apply(self, snapshot: Snapshot, merged: Tree, commit: str) -> Applied:
        """Change the vault from `snapshot` to `merged`, the tree of `commit`."""
        changes = self._changes(snapshot, merged)
        result = Applied(set(snapshot.scan.names))
        pointers = self._repo.pointers(changes.written().values())
        self._drop_present(changes, pointers, result)

        def delete(path: str) -> None:
            if self._try(result, path, lambda: self._delete(path, changes.delete[path])):
                result.names.discard(path)

        # New files come first, so that a crash in between never looks like a mass deletion. Only
        # what is in their way goes before them.
        waiting = _in_the_way(changes)
        first = {path for paths in waiting.values() for path in paths}
        for path in sorted(first):
            delete(path)
        with self._repo.blobs() as blob:
            read = self._reader(blob, snapshot, changes, pointers, commit)
            self._hold_back_plugins(snapshot, changes, read, result)
            for path, (old, new) in sorted(changes.replace.items()):
                self._try(result, path, lambda p=path, o=old, n=new: self._replace(p, o, read(n)))
            # The manifest last: until then, a plugin does not count as installed.
            for path, new in sorted(
                changes.create.items(),
                key=lambda item: (item[0].endswith(f"/{PLUGIN_MANIFEST}"), item[0]),
            ):
                if any(name in result.edited or name in result.blocked for name in waiting[path]):
                    result.edited.append(path)
                elif self._try(result, path, lambda p=path, n=new: self._create(p, read(n))):
                    result.names.add(path)
        # Not `first` again: by now, a new file may have the name.
        for path in sorted(changes.delete.keys() - first):
            delete(path)
        self._apply_plugin_list(snapshot, merged, result)
        if pointers:
            waiting_for = (oid for path, oid in changes.written().items() if path in result.blocked)
            self._lfs.clean(pointers[oid].sha256 for oid in waiting_for if oid in pointers)
        return result

    def _hold_back_plugins(
        self,
        snapshot: Snapshot,
        changes: _Changes,
        read: Callable[[str], bytes],
        result: Applied,
    ) -> None:
        """Leave a plugin alone if not all of its files can be changed, so that they stay a set."""
        written = changes.written()
        plugins: dict[str, list[str]] = {}
        for path in [*written, *changes.delete]:
            if folder := self._scope.plugin(path):
                plugins.setdefault(folder, []).append(path)

        def check(path: str) -> None:
            if path in written:
                read(written[path])
            here = path in snapshot.disk and path in snapshot.tree
            expected = {snapshot.tree[path].oid if here else None}
            if path in written or path in changes.delete:
                expected.add(written.get(path))  # Someone did the same.
            current = self._current(path)
            if not any(current is None if oid is None else _is(current, oid) for oid in expected):
                raise _Edited

        for folder, paths in plugins.items():
            files = [path for path in self._scope.plugin_files(folder) if self._scope.plugin(path)]
            # Not a generator: a file with a problem of its own is to be reported.
            if not all([self._try(result, path, lambda p=path: check(p)) for path in files]):
                result.edited.extend(
                    path
                    for path in paths
                    if path not in result.edited and path not in result.blocked
                )

    def _apply_plugin_list(self, snapshot: Snapshot, merged: Tree, result: Applied) -> None:
        path = self._plugin_list.path
        if path and snapshot.tree.get(path) != merged.get(path):
            self._try(result, path, lambda: self._write_plugin_list(path, snapshot, merged))

    def _write_plugin_list(self, path: str, snapshot: Snapshot, merged: Tree) -> None:
        current, new = self._current(path), None
        if current != snapshot.plugin_list:
            raise _Edited
        if entry := merged.get(path):
            with self._repo.blobs() as read:
                new = read(entry.oid)
        try:
            data = self._plugin_list.carry(new, current)
        except NotAPluginList as error:
            raise _Blocked(str(error)) from None
        if data == current:
            return
        if data is None:
            assert current is not None
            self._delete(path, blob_id(current))
        elif current is None:
            self._create(path, data)
        else:
            self._replace(path, blob_id(current), data)

    def _drop_present(
        self, changes: _Changes, pointers: dict[str, Pointer], result: Applied
    ) -> None:
        """Take out the large files whose content is in the vault already."""
        for path, oid in changes.written().items():
            if oid not in pointers:
                continue
            try:
                data = self._current(path)
            except _Blocked, VaultBusy, OSError, RetryableFailure:
                continue  # Whoever writes the file will meet it again.
            if data is not None and blob_id(write_pointer(data)) == oid:
                changes.replace.pop(path, None)
                changes.create.pop(path, None)
                result.names.add(path)

    def _reader(
        self,
        blob: Callable[[str], bytes],
        snapshot: Snapshot,
        changes: _Changes,
        pointers: dict[str, Pointer],
        commit: str,
    ) -> Callable[[str], bytes]:
        """Like `blob`, but returns the content for a pointer."""
        # A file that was moved or copied need not be downloaded.
        here = {
            entry.oid: snapshot.disk[path]
            for path, entry in snapshot.tree.items()
            if entry.oid in pointers
            and path in snapshot.disk
            and path not in snapshot.left_out
            and path not in snapshot.stubs
        }
        limit = self._max_size_mib << 20
        order = (
            oid
            for oid in changes.written().values()
            if oid in pointers and oid not in here and pointers[oid].size <= limit
        )
        downloads = Downloads(self._repo, pointers, order, commit)

        def read(oid: str) -> bytes:
            if oid not in pointers:
                return blob(oid)
            if oid in here:
                data = self._vault.read(here[oid])
                if blob_id(write_pointer(data)) != oid:
                    raise _Edited
                return data
            if pointers[oid].size > limit:
                raise _Blocked(f"it is larger than {self._max_size_mib} MiB")
            try:
                return downloads.get(oid)
            except Unavailable as error:
                raise _Blocked(str(error)) from None

        return read

    def _changes(self, snapshot: Snapshot, merged: Tree) -> _Changes:
        old = {
            path: entry.oid
            for path, entry in snapshot.tree.items()
            if entry.regular and path not in snapshot.missing
        }
        new = {path: entry.oid for path, entry in merged.items() if entry.regular}
        changed = {path for path in old.keys() | new.keys() if old.get(path) != new.get(path)}
        changed = self._scope.select(changed) - {self._plugin_list.path}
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
        for path in snapshot.stubs - changed:
            changes.replace[snapshot.disk[path]] = (old[path], old[path])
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

    def _current(self, path: str) -> bytes | None:
        """The file's content now, or None if there is no such file."""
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
        return self._vault.read(path)

    def _replace(self, path: str, old: str, data: bytes) -> None:
        def check() -> None:
            if not _is(self._current(path), old):
                raise _Edited

        if self._current(path) == data:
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
        elif current != data:
            raise _Edited

    def _delete(self, path: str, old: str) -> None:
        current = self._current(path)
        if current is None:
            return
        if not _is(current, old):
            raise _Edited
        target = self._vault.path / path
        target.unlink()
        sync_folder(target.parent)
        # Git knows no empty folders. One that still has a file, even a hidden one, stays.
        with suppress(OSError):
            for folder in parents(path):
                os.rmdir(self._vault.path / folder)


def _is(data: bytes | None, oid: str) -> bool:
    """Whether `oid` stands for the file `data`, directly or as a pointer of Git LFS."""
    return data is not None and oid in (blob_id(data), blob_id(write_pointer(data)))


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
