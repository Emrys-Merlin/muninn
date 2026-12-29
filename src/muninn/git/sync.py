"""One round of the `git` job."""

import logging
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from muninn.clock import Clock
from muninn.config import Config
from muninn.git.apply import Applier
from muninn.git.merge import ConflictNames, Merger
from muninn.git.repo import BASE, GitError, Repo, Stopped, Tree
from muninn.git.scope import Scope, show
from muninn.git.snapshot import Snapshot, Snapshots, deletions
from muninn.git.vault import Vault, VaultBusy
from muninn.runner import NeedsPerson, RetryableFailure

log = logging.getLogger(__name__)

ATTEMPTS = 5
"""How often a round merges again because the remote has moved."""
PATIENCE = 3600
"""Seconds of constant change in the vault after which waiting for quiet counts as a failure."""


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
        self._snapshots = Snapshots(self.repo, self.vault, self.scope, config.git.max_file_size_mib)
        self._applier = Applier(self.repo, self.vault, self.scope)
        self._names = ConflictNames(config.git.conflict_copy_name)
        self._busy_since: datetime | None = None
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
        self.plan.clear()
        try:
            self.repo.prepare()
            if not self._dry:
                self.vault.remove_leftovers(self._clock.now())
            return self._round(limit)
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
        snapshot = self._snapshot(self.repo.tree(base) if base else {})
        if snapshot is None:
            return None
        ours = self._commit(snapshot, base, limit)
        merged = self._integrate(snapshot, ours, limit)
        problems = snapshot.problems() + self._apply(snapshot, merged)
        if not self._dry:
            self.repo.tidy()
        return problems

    def _integrate(self, snapshot: Snapshot, ours: str, limit: int) -> str:
        """Merge the remote with the snapshot `ours` and push. Returns the resulting commit."""
        for _ in range(ATTEMPTS):
            theirs = self.repo.fetch()
            merged = self._merge(snapshot, ours, theirs) if theirs else ours
            tree = self.repo.tree(merged)
            self._check_deletions(snapshot.tree, tree, limit, "the remote")
            if not self.scope.select(tree):
                raise NeedsPerson("the remote deleted all files; muninn does not empty the vault")
            if merged == theirs or self._dry or self.repo.push(merged):
                return merged
            log.info("the remote changed during the round; merging again")
        raise RetryableFailure(f"the remote changed {ATTEMPTS} times during the round")

    def _merge(self, snapshot: Snapshot, ours: str, theirs: str) -> str:
        """The commit that contains both `ours` and `theirs`."""
        if self.repo.is_ancestor(theirs, ours):
            return ours
        their_tree = self.repo.tree(theirs)
        merger = Merger(
            self.scope,
            self._names,
            self._clock.now(),
            snapshot.tree,
            their_tree,
            snapshot.scan.names,
        )
        if self.repo.is_ancestor(ours, theirs):
            tree = merger.fit(dict(their_tree))
            if tree == their_tree:
                return theirs
        else:
            tree = merger.merge(self.repo, ours, theirs)
        message = "Merge the vault with the remote\n"
        if merger.copies:
            message += "\nConflict copies:\n" + "".join(f"- {show(c)}\n" for c in merger.copies)
            for copy in merger.copies:
                log.warning("conflict: the remote's version is in %s", show(copy))
        return self.repo.commit(self.repo.write_tree(tree), [ours, theirs], message)

    def _apply(self, snapshot: Snapshot, merged: str) -> list[str]:
        """Bring the merge into the vault. Returns the open problems."""
        tree = self.repo.tree(merged)
        changed = self.scope.select(p for p, _ in snapshot.tree.items() ^ tree.items())
        added, deleted = changed - snapshot.tree.keys(), changed - tree.keys()
        self._note("vault", added=added, changed=changed - added - deleted, deleted=deleted)
        if self._dry:
            return self._conflicts(snapshot.scan.names | added)
        applied = self._applier.apply(snapshot, tree)
        if applied.complete:
            # Too early, and the next round would take what is missing for the vault's own change
            # and undo it on the remote. Until then the base is the snapshot.
            self.repo.update_ref(BASE, merged)
        return applied.problems() + self._conflicts(applied.names)

    def _conflicts(self, names: set[str]) -> list[str]:
        return [
            f"open conflict: {show(name)}" for name in sorted(names) if self._names.matches(name)
        ]

    def _snapshot(self, base: Tree) -> Snapshot | None:
        """The vault as it is now, or None if it is not quiet."""
        scan = self.vault.scan()
        if not scan.files and not scan.left_out:
            raise NeedsPerson(f"the vault {self.vault.path} is empty; is the volume mounted?")
        now = self._clock.now()
        # A distant time in the future means that the clock was set back, not a change.
        age = abs((now - scan.changed).total_seconds())
        if age < self._config.git.quiet_time and not self._dry:
            return self._wait_for_quiet(self._config.git.quiet_time - age)
        snapshot = self._snapshots.take(base, scan, now)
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
                f"If that is right, run `muninn git once --allow-deletions {len(gone)}`"
            )

    def _note(self, action: str, **paths: set[str]) -> None:
        for kind, names in paths.items():
            for path in sorted(names):
                self.plan.append(f"{action}: {kind} {show(path)}")
                if not self._dry:
                    log.info(self.plan[-1])
