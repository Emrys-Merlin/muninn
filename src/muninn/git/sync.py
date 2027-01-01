"""One round of the `git` job."""

import logging
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from muninn.clock import Clock
from muninn.config import Config
from muninn.git.apply import Applier
from muninn.git.branches import ConflictBranches
from muninn.git.lfs import write_pointer
from muninn.git.lfs_store import LfsStore
from muninn.git.merge import ConflictNames, Merger
from muninn.git.plugins import NotAPluginList, PluginList, PluginRecord
from muninn.git.repo import BASE, GitError, Repo, Stopped, Tree, blob_id
from muninn.git.scope import Scope, show
from muninn.git.snapshot import Snapshot, Snapshots, deletions
from muninn.git.vault import Vault, VaultBusy
from muninn.runner import NeedsPerson, RetryableFailure

log = logging.getLogger(__name__)

ATTEMPTS = 5
"""How often a round merges again because the remote has moved."""
PATIENCE = 3600
"""Seconds of constant change in the vault after which waiting for quiet counts as a failure."""


@dataclass(frozen=True)
class Differences:
    """The files of a vault and a repository that are not connected yet."""

    vault: list[str]
    """Only in the vault."""
    repository: list[str]
    """Only in the repository."""
    both: list[str]
    """In both, with different content."""
    problems: list[str]


@dataclass(frozen=True)
class Merge:
    commit: str
    branches: dict[str, str] = field(default_factory=dict)
    """Commits with the remote's version of files in conflict, by the branch to push them to."""


class GitSync:
    def __init__(
        self, config: Config, clock: Clock, folder: Path | None = None, *, dry: bool = False
    ) -> None:
        """`folder` is for muninn's own data. If `dry`, only that folder is changed."""
        self._config = config
        self._clock = clock
        self._dry = dry
        self.repo = Repo(folder or config.state.job_folder("git"), config, clock, config.redactor())
        self.scope = Scope(config, self.repo.ignored)
        self.vault = Vault(config.vault.path, self.scope)
        self._lfs = LfsStore(self.repo, dry=dry)
        self._plugin_list = PluginList(config)
        self._record = PluginRecord(config.state.job_folder("git") / "plugins.json", config)
        parts = (self.repo, self._lfs, self.vault, self.scope, self._plugin_list)
        self._snapshots = Snapshots(*parts, config.git.max_file_size_mib)
        self._applier = Applier(*parts, config.git.max_file_size_mib)
        self._branches = ConflictBranches(self.repo, self.scope, config)
        self._names = ConflictNames(config.git.conflict_copy_name)
        self._busy_since: datetime | None = None
        self._allow = "run `muninn git once --allow-deletions {}`"
        """How a person lets a large deletion through."""
        self.pause = 0.0
        """After a skipped round: seconds until the vault may be quiet."""
        self.plan: list[str] = []
        """What a dry round would do."""

    @contextmanager
    def rehearsal(self) -> Generator[GitSync]:
        """A `GitSync` whose rounds change nothing and fill `plan`."""
        with self.repo.scratch() as folder:
            yield GitSync(self._config, self._clock, folder, dry=True)

    def round(self, allow_deletions: int = 0) -> Sequence[str] | None:
        """Sync once. Returns the open problems, or None if the vault was not quiet.

        `allow_deletions` raises the deletion limit for this round.
        """
        limit = max(self._config.git.deletion_limit, allow_deletions)
        return self._guarded(lambda: self._round(limit))

    def adopt(
        self, base: str | None = None, *, keep_all: bool = False, allow_deletions: int = 0
    ) -> Sequence[str] | None:
        """Connect the vault and the repository, and sync. The result is that of a round.

        If the remote has content, it takes a choice: `base` is a commit that the vault contains, or
        `keep_all` combines both sides.
        """
        limit = max(self._config.git.deletion_limit, allow_deletions)
        self._allow = "repeat the command with `--allow-deletions {}`"
        return self._guarded(lambda: self._adopt(base, keep_all, limit))

    def prefetch(self) -> None:
        """Download the remote into muninn's own data, where a rehearsal finds it."""
        self.repo.prepare()
        self.repo.fetch()

    def compare(self) -> Differences | None:
        """How the vault and the remote differ; None if the remote is empty. For a rehearsal."""
        return self._guarded(self._compare)

    def _compare(self) -> Differences | None:
        self._refuse_second_adoption()
        theirs = self._remote_branch()
        if theirs is None:
            return None
        their_tree = self.repo.tree(theirs)
        snapshot = self._own_files(their_tree, theirs)
        assert snapshot is not None, "a rehearsal does not wait for quiet"
        ours, theirs_too = snapshot.tree, self._in_scope(their_tree)
        return Differences(
            vault=sorted(ours.keys() - theirs_too.keys()),
            repository=sorted(theirs_too.keys() - ours.keys() - snapshot.left_out.keys()),
            both=sorted(p for p in ours.keys() & theirs_too.keys() if ours[p] != theirs_too[p]),
            problems=snapshot.problems(),
        )

    def _guarded[T](self, work: Callable[[], T | None]) -> T | None:
        """What all rounds have in common before and after the work."""
        self.plan.clear()
        try:
            self.repo.prepare()
            if not self._dry:
                self.vault.remove_leftovers(self._clock.now())
            return work()
        except VaultBusy as error:
            if self._dry:
                raise RetryableFailure("the vault is changing right now") from error
            return self._wait_for_quiet(1)
        except Stopped:
            log.info("round abandoned: muninn is stopping")
            return None
        except GitError:
            self._snapshots.forget()
            raise

    def _round(self, limit: int) -> Sequence[str] | None:
        base = self.repo.ref(BASE)
        if base is None:
            raise NeedsPerson(
                "the vault is not connected to the repository yet; run `muninn git adopt`"
            )
        return self._sync_from(base, limit)

    def _sync_from(self, base: str | None, limit: int) -> Sequence[str] | None:
        """A round for a vault known to contain `base`, or nothing that the remote has."""
        snapshot = self._snapshot(self.repo.tree(base) if base else {}, base)
        if snapshot is None:
            return None
        ours = self._commit(snapshot, base, limit)
        merged = self._integrate(snapshot, ours, limit)
        return self._finish(snapshot, merged)

    def _finish(self, snapshot: Snapshot, merged: str) -> list[str]:
        problems = snapshot.problems() + self._apply(snapshot, merged)
        if not self._dry:
            try:
                self.repo.tidy()
            except GitError, Stopped:
                log.warning(
                    "packing the Git data did not finish; trying again later", exc_info=True
                )
        return problems

    def _adopt(self, base: str | None, keep_all: bool, limit: int) -> Sequence[str] | None:
        self._refuse_second_adoption()
        theirs = self._remote_branch()
        if theirs is None:
            if base:
                raise NeedsPerson("the remote is empty, so there is no commit to start from")
            return self._sync_from(None, limit)
        if keep_all:
            return self._combine(theirs, limit)
        if base is None:
            raise NeedsPerson(
                "the remote already has content; choose `--base <commit>` or `--keep-all`"
            )
        commit = self.repo.ref(base)
        if commit is None or not self.repo.is_ancestor(commit, theirs):
            raise NeedsPerson(f"{base} is not a commit of the branch {self._config.git.branch}")
        return self._sync_from(commit, limit)

    def _combine(self, theirs: str, limit: int) -> Sequence[str] | None:
        """Adopt by keeping the files of both sides."""
        their_tree = self.repo.tree(theirs)
        snapshot = self._own_files(their_tree, theirs, may_be_empty=True)
        if snapshot is None:
            return None
        if snapshot.tree == self._in_scope(their_tree):
            self.repo.update_ref(BASE, theirs)
            return self._finish(snapshot, theirs)
        changed = {path for path in snapshot.tree if snapshot.tree[path] != their_tree.get(path)}
        added = changed - their_tree.keys()
        self._note("commit", added=added, changed=changed - added)
        # A history of its own for the vault: the two sides have nothing in common.
        message = "Vault before it was connected to the repository\n"
        ours = self.repo.commit(self.repo.write_tree(snapshot.tree), [], message)
        merged = self._integrate(snapshot, ours, limit, union=True)
        # Only now: before the push, the remote knows nothing of `ours`, and no later round could
        # merge the two. After a kill in between, the adoption is simply repeated.
        self.repo.update_ref(BASE, ours)
        return self._finish(snapshot, merged)

    def _own_files(
        self, their_tree: Tree, theirs: str, *, may_be_empty: bool = False
    ) -> Snapshot | None:
        """A snapshot of nothing but the vault, with names spelled as the remote does."""
        snapshot = self._snapshot(their_tree, theirs, may_be_empty=may_be_empty)
        if snapshot:
            own = snapshot.disk.keys() - snapshot.left_out.keys()
            snapshot.tree = {path: entry for path, entry in snapshot.tree.items() if path in own}
            snapshot.missing.clear()
        return snapshot

    def _in_scope(self, tree: Tree) -> Tree:
        return {path: tree[path] for path in self.scope.select(tree) if tree[path].regular}

    def _refuse_second_adoption(self) -> None:
        if self.repo.ref(BASE):
            raise NeedsPerson("the vault is already connected to the repository")

    def _remote_branch(self) -> str | None:
        """The remote's commit, or None if the remote is empty."""
        theirs = self.repo.fetch()
        if theirs is None and (heads := self.repo.remote_heads()):
            names = ", ".join(sorted(head.removeprefix("refs/heads/") for head in heads))
            raise NeedsPerson(
                f"the remote has no branch {self._config.git.branch}, but these: {names}; "
                "check git.branch"
            )
        return theirs

    def _integrate(self, snapshot: Snapshot, ours: str, limit: int, *, union: bool = False) -> str:
        """Merge the remote with the snapshot `ours` and push. Returns the resulting commit.

        With `union`, the two have no common history, and all files of both are kept.
        """
        for _ in range(ATTEMPTS):
            theirs = self.repo.fetch()
            merge = self._merge(snapshot, ours, theirs, union=union) if theirs else Merge(ours)
            merged = merge.commit
            tree = self.repo.tree(merged)
            self._check_deletions(snapshot.tree, tree, limit, "the remote")
            if self.scope.select(snapshot.tree) and not self.scope.select(tree):
                raise NeedsPerson("the remote deleted all files; muninn does not empty the vault")
            if merged == theirs:
                return merged
            if self._dry:
                self.plan.extend(f"branch: added {name}" for name in merge.branches)
                self.repo.saw(merge.branches)
                return merged
            # First the content: nobody may ever see a pointer without it.
            self._lfs.upload(theirs or merged)
            if self.repo.push(merged, *([merge.branches] if merge.branches else [])):
                return merged
            log.info("the remote changed during the round; merging again")
        raise RetryableFailure(f"the remote changed {ATTEMPTS} times during the round")

    def _merge(self, snapshot: Snapshot, ours: str, theirs: str, *, union: bool) -> Merge:
        """The commit that contains both `ours` and `theirs`."""
        if self.repo.is_ancestor(theirs, ours):
            return Merge(ours)
        their_tree = self.repo.tree(theirs)
        merger = Merger(
            self.repo,
            self.scope,
            self._plugin_list,
            self._names,
            self._clock.now(),
            snapshot.tree,
            their_tree,
            snapshot.scan.names,
            branches=self._config.git.conflict_mode == "branch",
        )
        parents = [ours, theirs]
        if union:
            tree = merger.union()
            parents.reverse()  # The history of the repository continues.
        elif self.repo.is_ancestor(ours, theirs):
            tree = merger.fit(dict(their_tree))
            if tree == their_tree:
                return Merge(theirs)
        else:
            tree = merger.merge(ours, theirs)
        if not merger.aside:
            return Merge(self._commit_merge(merger, tree, parents))
        name = self._branches.name(self._clock.now())
        while merger.aside:
            merged = self._commit_merge(merger, tree, parents, name)
            branch = self._branches.commit(merger, ours, theirs)
            unsuitable = self._branches.unsuitable(merger, merged, branch)
            if not unsuitable:
                return Merge(merged, {name: branch})
            merger.copy_aside(tree, unsuitable)
        return Merge(self._commit_merge(merger, tree, parents))

    def _commit_merge(
        self, merger: Merger, tree: Tree, parents: list[str], branch: str | None = None
    ) -> str:
        message = "Merge the vault with the remote\n"
        if branch:
            message += f"\nIn conflict, with the remote's version in the branch {branch}:\n"
            message += "".join(f"- {show(path)}\n" for path in sorted(merger.aside))
        if merger.copies:
            message += "\nConflict copies:\n" + "".join(f"- {show(c)}\n" for c in merger.copies)
            for copy in merger.copies:
                log.warning("conflict: the remote's version is in %s", show(copy))
        return self.repo.commit(self.repo.write_tree(tree), parents, message)

    def _apply(self, snapshot: Snapshot, merged: str) -> list[str]:
        """Bring the merge into the vault. Returns the open problems."""
        tree = self.repo.tree(merged)
        old = {p: entry for p, entry in snapshot.tree.items() if p not in snapshot.missing}
        changed = self.scope.select(p for p, _ in old.items() ^ tree.items())
        added, deleted = changed - old.keys(), changed - tree.keys()
        changed -= added | deleted
        changed -= self._same_content(old, tree, changed)
        same = self._unaffected_list(snapshot, tree)
        added, changed, deleted = added - same, changed - same, deleted - same
        self._note("vault", added=added, changed=changed, deleted=deleted)
        if self._dry:
            return self._conflicts(snapshot.scan.names | added, merged)
        applied = self._applier.apply(snapshot, tree, merged)
        if applied.complete:
            # Too early, and the next round would take what is missing for the vault's own change
            # and undo it on the remote. Until then the base is the snapshot.
            self.repo.update_ref(BASE, merged)
            self._record.save()
        return applied.problems() + self._conflicts(applied.names, merged)

    def _unaffected_list(self, snapshot: Snapshot, tree: Tree) -> set[str]:
        """The list of active plugins, if `tree` differs from the vault in exempt ones only."""
        path = self._plugin_list.path
        if path is None:
            return set()
        with self.repo.blobs() as read:
            new = read(tree[path].oid) if path in tree else None
        try:
            same = self._plugin_list.carry(new, snapshot.plugin_list) == snapshot.plugin_list
        except NotAPluginList:
            same = False
        return {path} if same else set()

    def _name_unlike_plugins(self, base: Tree, new: Tree, is_new: Callable[[str], bool]) -> None:
        """Log the plugins whose files the settings have just brought in and that differ."""
        for folder in sorted(
            {
                plugin
                for path in base.keys() | new.keys()
                if base.get(path) != new.get(path)
                and is_new(path)
                and (plugin := self.scope.plugin(path))
                and any(file in base for file in self.scope.plugin_files(plugin))
            }
        ):
            log.warning("%s differs from the repository; the vault's version stays", show(folder))

    def _same_content(self, old: Tree, new: Tree, paths: set[str]) -> set[str]:
        """Those of `paths` that differ only in being a pointer of Git LFS or the file itself."""
        pointers = self.repo.pointers(tree[path].oid for tree in (old, new) for path in paths)
        same = set()
        with self.repo.blobs() as read:
            for path in paths:
                ids = {old[path].oid, new[path].oid}
                files = ids - pointers.keys()
                if len(ids) == 2 and len(files) == 1:
                    file = files.pop()
                    if ids == {file, blob_id(write_pointer(read(file)))}:
                        same.add(path)
        return same

    def _conflicts(self, names: set[str], merged: str) -> list[str]:
        """Open conflicts of both kinds, whichever the config asks for now."""
        copies = [name for name in sorted(names) if self._names.matches(name)]
        return [f"open conflict: {show(name)}" for name in copies] + self._branches.open(merged)

    def _snapshot(
        self, base: Tree, commit: str | None, *, may_be_empty: bool = False
    ) -> Snapshot | None:
        """The vault as it is now, or None if it is not quiet. `base` is the tree of `commit`."""
        scan = self.vault.scan()
        if not scan.files and not scan.left_out and not may_be_empty:
            raise NeedsPerson(f"the vault {self.vault.path} is empty; is the volume mounted?")
        now = self._clock.now()
        # A distant time in the future means that the clock was set back, not a change.
        age = abs((now - scan.changed).total_seconds())
        if age < self._config.git.quiet_time and not self._dry:
            return self._wait_for_quiet(self._config.git.quiet_time - age)
        known = Scope(self._record.before(), self.repo.ignored)

        def is_new(path: str) -> bool:
            return self.scope.is_setting(path) and not known.is_setting(path)

        snapshot = self._snapshots.take(base, commit, scan, now, is_new)
        self._name_unlike_plugins(base, snapshot.tree, is_new)
        self._busy_since = None
        return snapshot

    def _wait_for_quiet(self, pause: float) -> None:
        now = self._clock.now()
        self._busy_since = self._busy_since or now
        if (now - self._busy_since).total_seconds() >= PATIENCE:
            raise RetryableFailure(
                f"the vault keeps changing; no quiet moment since {self._busy_since.isoformat()}"
            )
        self.pause = max(pause, 1)

    def _commit(self, snapshot: Snapshot, base: str | None, limit: int) -> str:
        """Commit the snapshot, unless the base has the same content, and make it the base."""
        old = self.repo.tree(base) if base else {}
        new = snapshot.tree
        self._check_deletions(old, new, limit, "the vault")
        if base and new == old:
            self.repo.update_ref(BASE, base)
            return base
        added, deleted = new.keys() - old.keys(), old.keys() - new.keys()
        changed = {path for path in new.keys() & old.keys() if new[path] != old[path]}
        self._note("commit", added=added, changed=changed, deleted=deleted)
        message = f"Vault: {len(added)} added, {len(changed)} changed, {len(deleted)} deleted\n"
        commit = self.repo.commit(self.repo.write_tree(new), [base] if base else [], message)
        # From here on the vault is known to contain this commit, whatever happens next.
        self.repo.update_ref(BASE, commit)
        return commit

    def _check_deletions(self, old: Tree, new: Tree, limit: int, side: str) -> None:
        gone = deletions(old, new, self.scope)
        if len(gone) > limit:
            names = ", ".join(show(path) for path in gone[:5]) + (", …" if len(gone) > 5 else "")
            raise NeedsPerson(
                f"{side} deleted {len(gone)} files, more than the limit of {limit}: {names}. "
                f"If that is right, {self._allow.format(len(gone))}"
            )

    def _note(self, action: str, **paths: set[str]) -> None:
        for kind, names in paths.items():
            for path in sorted(names):
                self.plan.append(f"{action}: {kind} {show(path)}")
                if not self._dry:
                    log.info(self.plan[-1])
