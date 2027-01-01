"""Merging the vault's snapshot with the remote so that both sides keep their words.

Git does the three-way merge, including files that were renamed on one side and edited on the other.
Its tree can contain conflict markers and names of its own making, so every conflict is settled here
again from the versions of the two sides.
"""

import logging
import re
import string
from collections.abc import Iterable
from datetime import datetime
from pathlib import PurePosixPath

from muninn.git.plugins import NotAPluginList, PluginList
from muninn.git.repo import Conflicts, Entry, Repo, Tree, blob_id
from muninn.git.scope import Scope, fold, parents, show
from muninn.runner import NeedsPerson

log = logging.getLogger(__name__)

_MAX_NAME = 255
"""Bytes in a file name on common file systems."""


class ConflictNames:
    """Names of conflict copies, from the template in the config."""

    def __init__(self, template: str) -> None:
        self._template = template
        fields = {
            "stem": ".+",
            "time": r"\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d(-\d+)?",
            "suffix": r"(\.[^.]*)?",
        }
        self._pattern = re.compile(
            "".join(
                re.escape(literal) + (fields[name] if name else "")
                for literal, name, _, _ in string.Formatter().parse(template)
            ),
            re.DOTALL,
        )

    def matches(self, path: str) -> bool:
        """Whether the file or folder `path` is a conflict copy."""
        return self._pattern.fullmatch(path.rsplit("/", 1)[-1]) is not None

    def copy_of(self, path: str, now: datetime, taken: set[str]) -> str:
        """The name of a copy next to `path`, not in `taken`, to which it is added (folded)."""
        file = PurePosixPath(path)
        stem, time, number = file.stem, f"{now:%Y-%m-%dT%H-%M-%S}", 1
        while True:
            unique = time if number == 1 else f"{time}-{number}"
            name = self._template.format(stem=stem, time=unique, suffix=file.suffix)
            if len(name.encode()) > _MAX_NAME and len(stem) > 1:
                stem = stem[:-1]
                continue
            copy = str(file.with_name(name))
            if fold(copy) not in taken:
                taken.add(fold(copy))
                return copy
            number += 1


class Merger:
    """One merge of `ours`, the vault's tree, with `theirs`, the tree of the remote."""

    def __init__(
        self,
        repo: Repo,
        scope: Scope,
        plugin_list: PluginList,
        names: ConflictNames,
        now: datetime,
        ours: Tree,
        theirs: Tree,
        vault: Iterable[str],
        *,
        branches: bool = False,
    ) -> None:
        """`vault` lists all files in the vault, also those that are not in `ours`.

        With `branches`, conflicts between two versions of a file are set aside for a branch.
        """
        self._repo = repo
        self._scope = scope
        self._plugin_list = plugin_list
        self._names = names
        self._now = now
        self._ours = ours
        self.theirs = theirs
        self._branches = branches
        known = {*ours, *theirs, *vault}
        self._taken = {fold(name) for path in known for name in [path, *parents(path)]}
        self.copies: list[str] = []
        """The conflict copies made."""
        self.aside: dict[str, Entry] = {}
        """The remote's version of files in conflict that got no copy, by path in the merge."""
        self.common: str | None = None
        """The common ancestor of the two commits."""

    def merge(self, ours: str, theirs: str) -> Tree:
        """Merge the commits `ours` and `theirs`, whose trees this object has."""
        repo = self._repo
        common = repo.merge_base(ours, theirs)
        if common is None:
            raise NeedsPerson(
                "the history of the remote branch has nothing in common with that of the vault; "
                "check git.remote and git.branch"
            )
        self.common = common
        base = repo.tree(common)
        tree_id, conflicts = repo.merge_tree(ours, theirs, renames=True)
        merged = repo.tree(tree_id)
        if self._understood(base, merged, conflicts):
            tree = {path: entry for path, entry in merged.items() if path not in conflicts}
            for path, versions in conflicts.items():
                self._settle(tree, path, versions.get(2), versions.get(3))
            for path in filter(self._scope.is_setting, {*tree, *self._ours, *self.theirs}):
                tree.pop(path, None)
                if not self._scope.plugin(path):
                    self._three_way(tree, path, base, {})
        else:
            # Without renames each conflict is about one path, and every case is a simple one.
            tree_id, conflicts = repo.merge_tree(ours, theirs, renames=False)
            merged = repo.tree(tree_id)
            clean = {path: entry for path, entry in merged.items() if path not in conflicts}
            tree = self._by_path(base, clean)
        self._merge_plugins(tree, base, theirs)
        return self.fit(tree)

    def copy_aside(self, tree: Tree, paths: Iterable[str]) -> None:
        """Make conflict copies of `paths` after all, which were set aside."""
        for path in sorted(paths):
            self._add_copy(tree, path, self.aside.pop(path))

    def union(self) -> Tree:
        """Combine trees with no common history: whatever differs is a conflict."""
        self._branches = False  # A branch needs a common ancestor.
        tree = self._by_path({}, {})
        self._merge_plugins(tree, {}, None)
        return self.fit(tree)

    def fit(self, tree: Tree) -> Tree:
        """Make `tree` fit into a vault that contains `ours`."""
        self._separate_files_from_folders(tree)
        in_scope = sorted(self._scope.select(tree))
        in_scope = self._one_spelling_per_plugin(tree, in_scope)
        ours = {fold(path) for path in self._ours.keys() & set(in_scope)}
        seen: set[str] = set()
        for path in in_scope:
            if path in self._ours:
                if self._ours[path].regular and not tree[path].regular:
                    tree[path] = self._ours[path]  # The remote replaced a note by a link.
                continue
            # Names that differ only in case or encoding are one file on many devices.
            if fold(path) in ours or fold(path) in seen:
                self._add_copy(tree, path, tree.pop(path))
            seen.add(fold(path))
        return tree

    def _understood(self, base: Tree, merged: Tree, conflicts: Conflicts) -> bool:
        """Whether Git's result with renames can be used."""
        outside = merged.keys() - self._scope.select(merged)
        expected = self.theirs.keys() - self._scope.select(self.theirs)
        if outside != expected or any(merged[path] != self.theirs[path] for path in outside):
            # The vault's edit of a note followed a rename out of the scope.
            return False
        if conflicts.keys() - self._scope.select(conflicts):
            return False
        if self._drops_an_edit(base, merged):
            return False
        if any(
            path in base and not (path in self._ours and path in self.theirs)
            for path in {*base, *self._ours, *self.theirs}
            if self._scope.plugin(path)
        ):
            # Plugins contain similar files, which Git may take for renamed ones, even for notes.
            return False
        # Versions that neither side has: merges within the merge, or names made up by Git.
        ours = {entry.oid for entry in self._ours.values()}
        theirs = {entry.oid for entry in self.theirs.values()}
        return all(
            (path in self._ours or path in self.theirs)
            and (2 in versions or 3 in versions)
            and (2 not in versions or versions[2].oid in ours)
            and (3 not in versions or versions[3].oid in theirs)
            for path, versions in conflicts.items()
        )

    def _drops_an_edit(self, base: Tree, merged: Tree) -> bool:
        """Whether Git may have dropped the edit of a file that the other side renamed.

        It does so when the edited file's side has the renamed file too, which happens after a kill
        between writing the new name and deleting the old one.
        """
        if not (self._ours.keys() & self.theirs.keys()) - base.keys():
            return False
        kept = {entry.oid for entry in merged.values()}
        return any(
            path not in merged and entry != base.get(path) and entry.oid not in kept
            for side in (self._ours, self.theirs)
            for path, entry in side.items()
        )

    def _by_path(self, base: Tree, clean: Tree) -> Tree:
        """Merge path by path. `clean` has the files that Git merged without a conflict."""
        paths = self._ours.keys() | self.theirs.keys()
        in_scope = self._scope.select(paths)
        # What is out of scope belongs to the repository.
        tree = {path: entry for path, entry in self.theirs.items() if path not in in_scope}
        for path in sorted(in_scope):
            if not self._scope.plugin(path):
                self._three_way(tree, path, base, clean)
        return tree

    def _merge_plugins(self, tree: Tree, base: Tree, theirs: str | None) -> None:
        """Take each plugin from one side as a whole. `theirs` is the commit of the remote."""
        folders = {self._scope.plugin(path) for path in {*self._ours, *self.theirs}} - {None}
        for folder in sorted(filter(None, folders)):
            files = [path for path in self._scope.plugin_files(folder) if self._scope.plugin(path)]
            if ignored := self._scope.ignored(files):
                tree |= {path: self.theirs[path] for path in ignored & self.theirs.keys()}
                files = [path for path in files if path not in ignored]

            def version(side: Tree, files: list[str] = files) -> Tree:
                return {path: side[path] for path in files if path in side}

            old, ours, new = version(base), version(self._ours), version(self.theirs)
            if ours == new or new == old:
                winner = ours
            elif (
                ours == old
                or not ours
                or (theirs and self._comes_from_the_remote(files, old, theirs))
            ):
                winner = new
            else:
                winner = ours
                if new:
                    log.warning("%s differs on both sides; the vault's version stays", show(folder))
            tree |= winner

    def _comes_from_the_remote(self, files: list[str], old: Tree, theirs: str) -> bool:
        """Whether the vault only has versions that the remote had, perhaps of different age.

        So it is after a kill in the middle of an update that came from the remote.
        """
        assert self.common is not None
        known = self._repo.versions(self.common, theirs, files)
        for path in files:
            entry = self._ours.get(path)
            if entry != old.get(path) and (entry and entry.oid) not in known.get(path, ()):
                return False
        return True

    def _one_spelling_per_plugin(self, tree: Tree, paths: list[str]) -> list[str]:
        """Drop plugins of the remote whose folder differs from another only in case or encoding."""
        spelled: dict[str, str] = {}
        for path in [*sorted(self._ours), *paths]:
            if folder := self._scope.plugin(path):
                spelled.setdefault(fold(folder), folder)
        kept, dropped = [], set()
        for path in paths:
            folder = self._scope.plugin(path)
            if folder and spelled[fold(folder)] != folder:
                del tree[path]
                dropped.add(folder)
            else:
                kept.append(path)
        for folder in sorted(dropped):
            log.warning("%s is there twice; the one from the remote is dropped", show(folder))
        return kept

    def _three_way(self, tree: Tree, path: str, base: Tree, clean: Tree) -> None:
        old, ours, theirs = base.get(path), self._ours.get(path), self.theirs.get(path)
        if ours == theirs or theirs == old:
            result = ours
        elif ours == old:
            result = theirs
        elif ours and theirs and path in clean and not self._scope.is_setting(path):
            result = clean[path]
        else:
            self._settle(tree, path, ours, theirs)
            return
        if result:
            tree[path] = result

    def _settle(self, tree: Tree, path: str, ours: Entry | None, theirs: Entry | None) -> None:
        """Settle a conflict. A file that one side deleted stays."""
        if winner := ours or theirs:
            tree[path] = winner
        if ours and path == self._plugin_list.path:
            self._settle_plugin_list(tree, path, ours, theirs)
        # Nobody would read a copy of a settings file; the other version is in the Git history.
        copied = theirs is not None and theirs.regular and not self._scope.is_setting(path)
        if ours and theirs and copied and ours.oid != theirs.oid:
            if self._branches:
                self.aside[path] = theirs
            else:
                self._add_copy(tree, path, theirs)

    def _settle_plugin_list(self, tree: Tree, path: str, ours: Entry, theirs: Entry | None) -> None:
        """The vault's list wins, but the remote keeps its state of the exempt plugins."""
        with self._repo.blobs() as read:
            source, target = read(ours.oid), read(theirs.oid) if theirs else None
        try:
            data = self._plugin_list.carry(source, target)
        except NotAPluginList:
            return
        if data is None:
            del tree[path]
        else:
            self._repo.store([data])
            tree[path] = Entry(ours.mode, blob_id(data))

    def _add_copy(self, tree: Tree, path: str, entry: Entry) -> None:
        copy = self._names.copy_of(path, self._now, self._taken)
        self.copies.append(copy)
        tree[copy] = entry

    def _separate_files_from_folders(self, tree: Tree) -> None:
        """Where one side has a file and the other a folder of that name, rename the remote's."""
        folders = {folder for path in tree for folder in parents(path)}
        for path in sorted(folders & tree.keys()):
            copy = self._names.copy_of(path, self._now, self._taken)
            self.copies.append(copy)
            if path not in self._ours:
                tree[copy] = tree.pop(path)
                continue
            inside = [name for name in tree if name.startswith(f"{path}/")]
            if len(self._scope.select(inside)) < len(inside):
                raise NeedsPerson(
                    f"{show(path)} is a file in the vault, but a folder with hidden or ignored "
                    "files in the repository; rename one of them"
                )
            for name in inside:
                tree[copy + name.removeprefix(path)] = tree.pop(name)
