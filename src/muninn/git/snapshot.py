"""Turning the vault's files into a tree, on top of the tree of the base."""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime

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

    def problems(self) -> list[str]:
        return [f"{show(p)} is not synced: {reason}" for p, reason in sorted(self.left_out.items())]


class Snapshots:
    """Takes snapshots. Remembers the IDs of files, so that only changed ones are read again."""

    def __init__(self, repo: Repo, vault: Vault, scope: Scope, max_size_mib: int) -> None:
        self._repo = repo
        self._vault = vault
        self._scope = scope
        self._max_size_mib = max_size_mib
        self._ids: dict[str, tuple[tuple[int, ...], str]] = {}

    def take(self, base: Tree, scan: Scan, now: datetime) -> Snapshot:
        """The vault as `scan` found it, its content stored in the repository.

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

        def new_files() -> Iterator[bytes]:
            known = {entry.oid for entry in base.values()}
            for path in sorted(ours):
                oid, data = self._identify(snapshot.disk[path], scan, now)
                if data is not None and oid not in known:
                    known.add(oid)
                    yield data
                mode = base[path].mode if path in managed else REGULAR
                snapshot.tree[path] = Entry(mode, oid)

        try:
            self._repo.store(new_files())
        except BaseException:
            self.forget()  # The IDs may stand for content that was not stored.
            raise
        if self._vault.scan().signature() != scan.signature():
            raise VaultBusy
        snapshot.tree = carried | snapshot.tree
        return snapshot

    def forget(self) -> None:
        """Read every file again the next time."""
        self._ids.clear()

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
            if name in base and self._identify(path, snapshot.scan, now)[0] == base[name].oid:
                continue  # It came from the repository.
            snapshot.left_out[name] = f"it is larger than {self._max_size_mib} MiB"

    def _identify(self, path: str, scan: Scan, now: datetime) -> tuple[str, bytes | None]:
        """The ID of a file, and its content unless that was stored by an earlier snapshot."""
        info = scan.files[path]
        stamp = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        known = self._ids.get(path)
        if known and known[0] == stamp:
            return known[1], None
        data = self._vault.read(path)
        oid = blob_id(data)
        if abs(now.timestamp() - info.st_ctime) > _RACY:
            self._ids[path] = (stamp, oid)
        return oid, data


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
