"""Conflicts as branches on the remote, for a person to merge.

A branch starts at the common ancestor of the two sides and contains the remote's version of the
files in conflict. The synced branch has the vault's version, so Git finds the same conflict again
when the branch is merged. Started anywhere else, it would merge cleanly and drop one version.
"""

from datetime import datetime

from muninn.config import Config
from muninn.git.merge import Merger
from muninn.git.repo import Repo, Tree
from muninn.git.scope import Scope, parents, show
from muninn.runner import NeedsPerson

_HEADS = "refs/heads/"


class ConflictBranches:
    def __init__(self, repo: Repo, scope: Scope, config: Config) -> None:
        self._repo = repo
        self._scope = scope
        self._prefix = config.git.conflict_branch_prefix
        self._synced = config.git.branch

    def name(self, now: datetime) -> str:
        """A name that no branch of the remote has."""
        for branch in (head.removeprefix(_HEADS) for head in self._repo.heads):
            if self._prefix.startswith(f"{branch}/"):
                raise NeedsPerson(
                    f"the remote has a branch {branch}, so Git allows none below it; "
                    "rename it or change git.conflict_branch_prefix"
                )
        time, number = f"{self._prefix}{now:%Y-%m-%dT%H-%M-%S}", 1
        name = time
        while _HEADS + name in self._repo.heads:
            number += 1
            name = f"{time}-{number}"
        return name

    def commit(self, merger: Merger, ours: str, theirs: str) -> str:
        """A commit with the remote's version of the files that `merger` has set aside."""
        assert merger.common is not None
        tree = self._repo.tree(merger.common)
        old = set(tree)
        for path, entry in merger.aside.items():
            place = path
            if path not in old:
                if merger.theirs.get(path) == entry:
                    # The remote renamed it: without its old name, Git sees that too.
                    tree.pop(self._repo.renames(merger.common, theirs).get(path, path), None)
                else:
                    place = self._repo.renames(merger.common, ours).get(path, path)
            for name in [*parents(place), *(p for p in tree if p.startswith(f"{place}/"))]:
                tree.pop(name, None)
            tree[place] = entry
        names = [show(path) for path in sorted(merger.aside)]
        more = f" and {len(names) - 1} more" if len(names) > 1 else ""
        message = (
            f"Conflict: {names[0]}{more}\n\nThe remote's version of:\n"
            + "".join(f"- {name}\n" for name in names)
            + f"\nThe branch {self._synced} has the vault's version. Merge this branch to settle\n"
            "the conflict, or delete it to keep the vault's version.\n"
        )
        return self._repo.commit(self._repo.write_tree(tree), [merger.common], message)

    def unsuitable(self, merger: Merger, merged: str, branch: str) -> set[str]:
        """The files set aside that nobody would be asked about when merging `branch`."""
        tree_id, conflicts = self._repo.merge_tree(merged, branch, renames=True)

        def others(tree: Tree) -> Tree:
            return {path: entry for path, entry in tree.items() if path not in merger.aside}

        if others(self._repo.tree(tree_id)) != others(self._repo.tree(merged)):
            return set(merger.aside)  # It would change more than the files in conflict.
        return merger.aside.keys() - conflicts.keys()

    def open(self, merged: str) -> list[str]:
        """The problems to report: branches of the remote that `merged` does not contain."""
        problems = []
        for head, tip in sorted(self._repo.heads.items()):
            name = head.removeprefix(_HEADS)
            if not name.startswith(self._prefix):
                continue
            if self._repo.ref(tip) is None:  # Someone has worked on it.
                problems.append(f"open conflict in the branch {show(name)}")
            elif not self._repo.is_ancestor(tip, merged):
                problems.append(
                    f"open conflict in the branch {show(name)}{self._files(tip, merged)}"
                )
        return problems

    def _files(self, tip: str, merged: str) -> str:
        common = self._repo.merge_base(tip, merged)
        old = self._repo.tree(common) if common else {}
        new = self._repo.tree(tip)
        paths = sorted(self._scope.select(p for p in new if new[p] != old.get(p)))
        names = ", ".join(show(path) for path in paths[:5]) + (", …" if len(paths) > 5 else "")
        return f": {names}" if names else ""
