"""Turning the vault's files into a tree, on top of the tree of the base."""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

from muninn.git.lfs import parse_pointer, write_pointer
from muninn.git.lfs_store import LfsStore
from muninn.git.repo import REGULAR, Entry, Repo, Tree, blob_id
from muninn.git.scope import Scope, nfc, parents, respell, show
from muninn.git.vault import Scan, Vault, VaultBusy

_RACY = 2
"""Seconds within which two changes of a file may get the same time stamp."""


@dataclass
class Snapshot:
    tree: Tree
    scan: Scan
    disk: dict[str, str] = field(default_factory=dict)
    """How a file of the tree is spelled in the vault."""
    left_out: dict[str, str] = field(default_factory=dict)
    """Files of the vault that are not in the tree as they are, with the reason."""
    stubs: set[str] = field(default_factory=set)
    """Files of the tree for which the vault has a pointer of Git LFS instead of the content."""

    def problems(self) -> list[str]:
        return [f"{show(p)} is not synced: {reason}" for p, reason in sorted(self.left_out.items())]


class _Ids(NamedTuple):
    """The object IDs a file can have in a tree."""

    raw: str
    pointer: str
    """With Git LFS. Equal to `raw` if the file is empty."""
    stub: bool
    """Whether the file is itself a pointer."""


class Snapshots:
    """Takes snapshots. Remembers the IDs of files, so that only changed ones are read again."""

    def __init__(
        self, repo: Repo, lfs: LfsStore, vault: Vault, scope: Scope, max_size_mib: int
    ) -> None:
        self._repo = repo
        self._lfs = lfs
        self._vault = vault
        self._scope = scope
        self._max_size_mib = max_size_mib
        self._ids: dict[str, tuple[tuple[int, ...], _Ids]] = {}
        self._stored: set[str] = set()
        """The IDs of what earlier snapshots stored."""

    def take(self, base: Tree, commit: str | None, scan: Scan, now: datetime) -> Snapshot:
        """The vault as `scan` found it, its content stored in the repository.

        `base` is the tree of `commit`, whose attributes say which files belong to Git LFS. A file
        with the content that it has in `base` stays there in the form it has, pointer or not.

        Files of `base` that are out of scope or cannot be committed are carried along. Raises
        `VaultBusy` if the vault changes meanwhile.
        """
        managed = {path for path in self._scope.select(base) if base[path].regular}
        snapshot = Snapshot({}, scan)
        self._name_files(snapshot, managed)
        self._leave_out_large(snapshot, base, now)
        ours = snapshot.disk.keys() - snapshot.left_out.keys()
        carried = {
            path: entry for path, entry in base.items() if path not in managed or path not in ours
        }
        for path in managed - snapshot.disk.keys():
            del carried[path]  # Deleted in the vault.
        for path in _clashes(ours - managed, [*(ours & managed), *carried]):
            snapshot.left_out[path] = (
                "the repository has a file where the vault has a folder, or vice versa"
            )
            ours.remove(path)
        in_lfs = self._in_lfs(base, commit, ours)

        def new_files() -> Iterator[bytes]:
            known = {entry.oid for entry in base.values()} | self._stored
            for path in sorted(ours):
                disk = snapshot.disk[path]
                ids, data = self._identify(disk, scan, now)
                old = base.get(path) if path in managed else None
                oid = _choose(snapshot, path, old, ids, in_lfs=path in in_lfs)
                if oid not in known:
                    known.add(oid)
                    self._stored.add(oid)
                    yield self._form(disk, data, ids, oid)
                mode = base[path].mode if path in managed else REGULAR
                snapshot.tree[path] = Entry(mode, oid)

        try:
            self._repo.store(new_files())
        except BaseException:
            self.forget()  # The IDs may stand for content that was not stored.
            raise
        for path in snapshot.left_out.keys() - managed:
            snapshot.tree.pop(path, None)
        if self._vault.scan().signature() != scan.signature():
            raise VaultBusy
        snapshot.tree = carried | snapshot.tree
        return snapshot

    def forget(self) -> None:
        """Read every file again the next time."""
        self._ids.clear()
        self._stored.clear()

    def _in_lfs(self, base: Tree, commit: str | None, paths: set[str]) -> set[str]:
        if commit is None or not any(p.rsplit("/", 1)[-1] == ".gitattributes" for p in base):
            return set()
        return self._repo.lfs_paths(commit, paths)

    def _form(self, disk: str, data: bytes | None, ids: _Ids, oid: str) -> bytes:
        """What the repository stores as `oid` for a file of the vault."""
        data = self._vault.read(disk) if data is None else data
        if blob_id(data) != ids.raw:
            raise VaultBusy(disk)
        if oid == ids.raw:
            return data
        self._lfs.stage(data)
        return write_pointer(data)

    def _name_files(self, snapshot: Snapshot, managed: set[str]) -> None:
        """Find the name in the repository for each file: the one it has there already, or NFC."""
        scan = snapshot.scan
        found = scan.files.keys() | scan.left_out.keys()
        tracked = {nfc(path): path for path in sorted(managed - found)}
        folders = {nfc(folder): folder for path in managed for folder in parents(path)}
        snapshot.disk = {path: path for path in managed & found}
        for path in sorted(found - managed, key=lambda path: (path != nfc(path), path)):
            name = tracked.get(nfc(path)) or respell(nfc(path), folders)
            if name in snapshot.disk:
                snapshot.left_out[path] = "another file has the same name in a different encoding"
                continue
            snapshot.disk[name] = path
        for name, path in snapshot.disk.items():
            if path in scan.left_out:
                snapshot.left_out[name] = scan.left_out[path]

    def _leave_out_large(self, snapshot: Snapshot, base: Tree, now: datetime) -> None:
        for name, path in snapshot.disk.items():
            info = snapshot.scan.files.get(path)
            if info is None or info.st_size <= self._max_size_mib << 20:
                continue
            if name in base and base[name].oid in self._identify(path, snapshot.scan, now)[0]:
                continue  # It came from the repository.
            snapshot.left_out[name] = f"it is larger than {self._max_size_mib} MiB"

    def _identify(self, path: str, scan: Scan, now: datetime) -> tuple[_Ids, bytes | None]:
        """The IDs of a file, and its content if it had to be read."""
        info = scan.files[path]
        stamp = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        known = self._ids.get(path)
        if known and known[0] == stamp:
            return known[1], None
        data = self._vault.read(path)
        stub = parse_pointer(data) is not None
        ids = _Ids(blob_id(data), blob_id(write_pointer(data)), stub)
        if abs(now.timestamp() - info.st_ctime) > _RACY:
            self._ids[path] = (stamp, ids)
        return ids, data


def _choose(snapshot: Snapshot, path: str, old: Entry | None, ids: _Ids, *, in_lfs: bool) -> str:
    """The ID that a file of the vault gets in the tree. `old` is its entry in the base."""
    if in_lfs and ids.stub:
        if old and old.oid == ids.raw:
            snapshot.stubs.add(path)
            return old.oid
        snapshot.left_out[path] = "it is only a pointer of Git LFS, not the file itself"
        return old.oid if old else ids.raw
    if old and old.oid in (ids.raw, ids.pointer):
        return old.oid
    return ids.pointer if in_lfs else ids.raw


def _clashes(new: set[str], tree: Iterable[str]) -> list[str]:
    """Those of `new` that `tree` has no room for: one's folder is the other's file."""
    files = set(tree)
    folders = {folder for path in files for folder in parents(path)}
    clashes = []
    for path in sorted(new):
        if path in folders or not files.isdisjoint(parents(path)):
            clashes.append(path)
        else:
            files.add(path)
            folders.update(parents(path))
    return clashes


def deletions(old: Tree, new: Tree, scope: Scope) -> list[str]:
    """The files in scope that `new` lacks, except those that only moved."""
    gone = sorted(path for path in scope.select(old.keys() - new.keys()) if old[path].regular)
    moved = Counter(new[path].oid for path in new.keys() - old.keys())
    deleted = []
    for path in gone:
        if moved[old[path].oid] > 0:
            moved[old[path].oid] -= 1
        else:
            deleted.append(path)
    return deleted
