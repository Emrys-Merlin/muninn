"""Running `git` on muninn's own bare repository, which lives in the state folder.

Neither the user's nor the system's Git config, attributes, hooks or prompts can change what happens
here, and nothing is ever checked out: trees are read into, and written from, plain dictionaries.
"""

import hashlib
import os
import re
import shlex
import signal
import subprocess
import tempfile
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from muninn.atomic import atomic_write
from muninn.clock import Clock
from muninn.config import Config
from muninn.config.git import SSH_KEY
from muninn.git.lfs import POINTER_LIMIT, Pointer, parse_pointer
from muninn.redact import Redactor
from muninn.runner import RetryableFailure

BASE = "refs/muninn/base"
"""The last commit the vault is known to contain."""
REMOTE = "refs/muninn/remote"
"""The remote branch as last seen."""

REGULAR = "100644"

_CONFIG = {
    "core.attributesFile": "/dev/null",
    "core.hooksPath": "/dev/null",
    # A power cut must not leave a reference to an object that never reached the disk.
    "core.fsync": "all",
    "gc.autoDetach": "false",
    "maintenance.auto": "false",
    # Give up on a connection that has gone silent.
    "http.lowSpeedLimit": "1",
    "http.lowSpeedTime": "60",
}
_POLL = 0.2
_NOISE = ("hint:", "Fetching reference", "Uploading LFS objects")
"""Lines of Git's messages that do not say what went wrong."""


class GitError(RetryableFailure):
    """A git command failed."""


class Stopped(Exception):
    """muninn is asked to stop, so the round is abandoned."""


class Entry(NamedTuple):
    """A file in a tree."""

    mode: str
    oid: str

    @property
    def regular(self) -> bool:
        """False for symbolic links and submodules, which muninn never touches."""
        return self.mode in (REGULAR, "100755")


Tree = dict[str, Entry]
"""All files of a commit by path. Paths that are not UTF-8 contain surrogate escapes."""


Conflicts = dict[str, dict[int, Entry]]
"""Conflicting files by path, with the versions of the merge base (1), ours (2) and theirs (3)."""


@dataclass(frozen=True)
class _Result:
    code: int
    out: bytes
    error: str


def blob_id(data: bytes) -> str:
    """The object ID Git gives to a file with this content."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


class Repo:
    def __init__(self, folder: Path, config: Config, clock: Clock, redactor: Redactor) -> None:
        self.folder = folder
        self.path = folder / "repo.git"
        self._settings = config.git
        self._ssh_key = config.secrets.get(SSH_KEY)
        self._key_file = folder / "ssh_key"
        self.heads: dict[str, str] = {}
        """The branches of the remote when last seen, by full name."""
        self._clock = clock
        self._redactor = redactor
        # One hung command must not use up the time of the whole round.
        self._timeout = config.status.round_limit / 2

    def prepare(self) -> None:
        """Create the repository, or clean up what a killed round left. Needs the job lock."""
        self.folder.mkdir(parents=True, exist_ok=True)
        for lock in [*self.path.glob("*.lock"), *(self.path / "refs").rglob("*.lock")]:
            lock.unlink(missing_ok=True)
        self._run("init", "--bare", "--quiet", "--template=", "--initial-branch=main", self.path)
        if self._ssh_key:
            # ssh refuses keys that others can read, which mounted secrets often are.
            atomic_write(self._key_file, self._ssh_key.value.encode() + b"\n", mode=0o600)
            self._key_file.chmod(0o600)

    @contextmanager
    def scratch(self) -> Generator[Path]:
        """A temporary folder with a repository that sees this one's data but never changes it."""
        with tempfile.TemporaryDirectory(prefix="muninn-") as name:
            copy = Repo.__new__(Repo)
            copy.__dict__.update(self.__dict__)
            copy.folder, copy.path = Path(name), Path(name) / "repo.git"
            copy._key_file = copy.folder / "ssh_key"
            copy.prepare()
            if self.path.exists():
                alternates = copy.path / "objects" / "info" / "alternates"
                alternates.parent.mkdir(exist_ok=True)
                alternates.write_text(f"{self.path.resolve()}/objects\n", encoding="utf-8")
                for ref in (BASE, REMOTE):
                    if commit := self.ref(ref):
                        copy.update_ref(ref, commit)
            yield copy.folder

    # References and commits

    def ref(self, name: str) -> str | None:
        """The commit that `name` stands for, or None."""
        result = self._git(
            "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}", ok=None
        )
        return result.out.decode().strip() if result.code == 0 else None

    def update_ref(self, ref: str, commit: str) -> None:
        self._git("update-ref", ref, commit)

    def commit(self, tree: str, parents: Iterable[str], message: str) -> str:
        date = self._clock.now().isoformat(timespec="seconds")
        name, email = self._settings.author_name, self._settings.author_email
        env = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": date}
        env |= {key.replace("AUTHOR", "COMMITTER"): value for key, value in env.items()}
        args = [arg for parent in parents for arg in ("-p", parent)]
        result = self._git("commit-tree", tree, *args, input=message.encode(), env=env)
        return result.out.decode().strip()

    def is_ancestor(self, commit: str, of: str) -> bool:
        return self._git("merge-base", "--is-ancestor", commit, of, ok=(0, 1)).code == 0

    # Trees and files

    def tree(self, commit: str) -> Tree:
        tree = {}
        for line in self._git("ls-tree", "-r", "-z", "--full-tree", commit).out.split(b"\0"):
            if line:
                meta, path = line.split(b"\t", 1)
                mode, _, oid = meta.decode().split()
                tree[os.fsdecode(path)] = Entry(mode, oid)
        return tree

    def tree_id(self, commit: str) -> str:
        return self._git("rev-parse", "--verify", f"{commit}^{{tree}}").out.decode().strip()

    def write_tree(self, tree: Tree) -> str:
        """Store `tree`; fails if one of its files is not in the repository."""
        index = self.path / "muninn-index"
        index.unlink(missing_ok=True)
        env = {"GIT_INDEX_FILE": str(index)}
        lines = b"".join(
            f"{entry.mode} {entry.oid}\t".encode() + os.fsencode(path) + b"\0"
            for path, entry in tree.items()
        )
        self._git("update-index", "-z", "--index-info", input=lines, env=env)
        return self._git("write-tree", env=env).out.decode().strip()

    def store(self, files: Iterable[bytes]) -> None:
        """Store the content of files exactly as it is. Reads `files` one by one."""
        with tempfile.TemporaryFile() as errors:
            with subprocess.Popen(
                self._command("fast-import", "--quiet", "--done"),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                env=self._env(),
                start_new_session=True,
            ) as process:
                assert process.stdin is not None
                try:
                    for data in files:
                        process.stdin.write(b"blob\ndata %d\n" % len(data))
                        process.stdin.write(data)
                        process.stdin.write(b"\n")
                    process.stdin.write(b"done\n")
                    process.stdin.close()
                    code = process.wait(self._timeout)
                except BrokenPipeError:
                    code = process.wait(self._timeout)
                except BaseException:
                    process.kill()
                    raise
            if code:
                errors.seek(0)
                raise GitError(self._describe("fast-import", errors.read()))

    @contextmanager
    def blobs(self) -> Generator[Callable[[str], bytes]]:
        """A function that returns the content of a file by its ID."""
        with subprocess.Popen(
            self._command("cat-file", "--batch"),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=self._env(),
            start_new_session=True,
        ) as process:
            stdin, stdout = process.stdin, process.stdout
            assert stdin is not None
            assert stdout is not None

            def read(oid: str) -> bytes:
                stdin.write(f"{oid}\n".encode())
                stdin.flush()
                header = stdout.readline().split()
                if len(header) != 3:
                    raise GitError(f"the object {oid} is missing in {self.path}")
                data = stdout.read(int(header[2]))
                stdout.read(1)
                if blob_id(data) != oid:
                    raise GitError(f"the object {oid} in {self.path} is damaged")
                return data

            yield read

    def pointers(self, oids: Iterable[str]) -> dict[str, Pointer]:
        """Those of the files `oids` that are pointers of Git LFS."""
        lines = "".join(f"{oid}\n" for oid in sorted(set(oids)))
        out = self._git("cat-file", "--batch-check", input=lines.encode()).out.decode()
        small = [
            oid
            for oid, kind, *size in (line.split() for line in out.splitlines())
            if kind == "blob" and int(size[0]) < POINTER_LIMIT
        ]
        with self.blobs() as read:
            found = {oid: parse_pointer(read(oid)) for oid in small}
        return {oid: pointer for oid, pointer in found.items() if pointer}

    def lfs_paths(self, commit: str, paths: Iterable[str]) -> set[str]:
        """Those of `paths` that the `.gitattributes` files of `commit` give to Git LFS."""
        out = self._git(
            "check-attr",
            f"--source={commit}",
            "--stdin",
            "-z",
            "filter",
            input=b"".join(os.fsencode(path) + b"\0" for path in paths),
        ).out
        fields = out.split(b"\0")  # Path, attribute and value in turn.
        return {
            os.fsdecode(path)
            for path, value in zip(fields[::3], fields[2::3], strict=False)
            if value == b"lfs"
        }

    # Git LFS

    def lfs_fetch(self, oids: Iterable[str], config: str) -> str:
        """Download the content of the pointers `oids` into `lfs_file`. Returns what went wrong."""
        # Git LFS downloads what a commit needs, so it gets one that needs just these.
        tree = {str(number): Entry(REGULAR, oid) for number, oid in enumerate(oids)}
        commit = self.commit(self.write_tree(tree), [], "Files to download\n")
        result = self._lfs("fetch", "origin", commit, config=config)
        return "" if result.code == 0 else result.error

    def lfs_push(self, digests: Iterable[str], config: str) -> None:
        """Upload `lfs_file` for each of `digests`."""
        result = self._lfs("push", "--object-id", "origin", *digests, config=config)
        if result.code:
            raise GitError(result.error)

    def lfs_file(self, digest: str) -> Path:
        """Where Git LFS keeps the content with this SHA-256."""
        return self.path / "lfs" / "objects" / digest[:2] / digest[2:4] / digest

    def _lfs(self, *args: str, config: str) -> _Result:
        options = [f"remote.origin.url={self._settings.remote}", "lfs.locksverify=false"]
        # Git LFS itself would look for this file in a branch that is checked out.
        url = self._git("config", f"--blob={config}:.lfsconfig", "--get", "lfs.url", ok=None)
        if url.code == 0:
            options.append(f"lfs.url={url.out.decode(errors='replace').strip()}")
        options = [part for option in options for part in ("-c", option)]
        return self._git(*options, "lfs", *args, ok=None, interruptible=True)

    # Merging

    def merge_base(self, ours: str, theirs: str) -> str | None:
        result = self._git("merge-base", ours, theirs, ok=(0, 1))
        return result.out.decode().split()[0] if result.code == 0 else None

    def merge_tree(self, ours: str, theirs: str, *, renames: bool) -> tuple[str, Conflicts]:
        """Merge two commits. Returns the tree, which may hold conflict markers, and conflicts."""
        result = self._git(
            "-c",
            f"merge.renames={str(renames).lower()}",
            "-c",
            "merge.directoryRenames=false",
            "merge-tree",
            "--write-tree",
            "--no-messages",
            "-z",
            ours,
            theirs,
            ok=(0, 1),
        )
        tree, *lines = result.out.split(b"\0")
        conflicts: Conflicts = {}
        for line in filter(None, lines):
            meta, path = line.split(b"\t", 1)
            mode, oid, stage = meta.decode().split()
            conflicts.setdefault(os.fsdecode(path), {})[int(stage)] = Entry(mode, oid)
        return tree.decode(), conflicts

    def versions(self, since: str, until: str, paths: Iterable[str]) -> dict[str, set[str | None]]:
        """The IDs that files got in the commits of `until` that `since` lacks; None if deleted."""
        options = ("--format=", "--raw", "--no-abbrev", "--no-renames", "-z", "-m")
        paths = [f":(literal){path}" for path in paths]
        log = self._git("log", *options, f"{since}..{until}", "--", *paths).out
        fields = [field for field in log.split(b"\0") if field]
        found: dict[str, set[str | None]] = {}
        for meta, path in zip(fields[::2], fields[1::2], strict=False):
            oid = meta.decode().split()[3]
            found.setdefault(os.fsdecode(path), set()).add(oid if oid.strip("0") else None)
        return found

    def renames(self, old: str, new: str) -> dict[str, str]:
        """The files renamed between two commits: the old name by the new one."""
        options = ("-r", "-z", "-M", "--name-status", "--diff-filter=R")
        fields = self._git("diff-tree", *options, old, new).out.split(b"\0")
        return {
            os.fsdecode(name): os.fsdecode(before)
            for before, name in zip(fields[1::3], fields[2::3], strict=False)
        }

    # The remote

    def fetch(self) -> str | None:
        """Get the remote branch. Returns its commit, or None if it does not exist."""
        ref = f"refs/heads/{self._settings.branch}"
        self.heads = self.remote_heads()
        commit = self.heads.get(ref)
        if commit and commit != self.ref(REMOTE):
            options = ("--quiet", "--no-tags", "--no-write-fetch-head")
            self._remote("fetch", *options, refs=[f"+{ref}:{REMOTE}"])
            return self.ref(REMOTE)
        return commit

    def remote_heads(self) -> dict[str, str]:
        """The branches of the remote, by full name."""
        lines = self._remote("ls-remote", "--heads").out.decode(errors="replace").splitlines()
        return {ref: commit for commit, ref in (line.split("\t", 1) for line in lines)}

    def push(self, commit: str, branches: Mapping[str, str] | None = None) -> bool:
        """Push without force. False if the remote has moved in the meantime.

        `branches` are more commits to push, by branch. Either all arrive or none.
        """
        heads = {self._settings.branch: commit, **(branches or {})}
        refs = [f"{commit}:refs/heads/{branch}" for branch, commit in heads.items()]
        atomic = ["--atomic"] if branches else []
        result = self._remote("push", *atomic, "--porcelain", "--no-verify", refs=refs, ok=None)
        if result.code == 0:
            self.update_ref(REMOTE, commit)
            self.saw(heads)
            return True
        report = [
            line for line in result.out.decode(errors="replace").splitlines() if line[:1] == "!"
        ]
        # What only failed along with another branch says nothing.
        report = [line for line in report if "(atomic " not in line] or report
        moved = ("[rejected]", "cannot lock ref", "failed to update ref", "incorrect old value")
        if any(sign in line for line in report for sign in moved):
            return False
        raise GitError(self._redactor("; ".join(["git push failed", *report, result.error])))

    def saw(self, branches: Mapping[str, str]) -> None:
        """Take note of `branches` of the remote."""
        self.heads |= {f"refs/heads/{branch}": commit for branch, commit in branches.items()}

    def tidy(self) -> None:
        """Let Git pack its data if there is much of it."""
        self._git("gc", "--auto", "--quiet", interruptible=True)

    def _remote(
        self,
        command: str,
        *options: str,
        refs: Iterable[str] = (),
        ok: tuple[int, ...] | None = (0,),
    ) -> _Result:
        remote = self._settings.remote
        assert remote is not None
        return self._git(command, *options, "--", remote, *refs, ok=ok, interruptible=True)

    # Running git

    def _git(
        self,
        *args: str | Path,
        input: bytes = b"",
        env: dict[str, str] | None = None,
        ok: tuple[int, ...] | None = (0,),
        interruptible: bool = False,
    ) -> _Result:
        """Run git on the repository. Raises `GitError` if the exit code is not in `ok`."""
        return self._run(
            f"--git-dir={self.path}",
            *args,
            input=input,
            env=env,
            ok=ok,
            interruptible=interruptible,
        )

    def _run(
        self,
        *args: str | Path,
        input: bytes = b"",
        env: dict[str, str] | None = None,
        ok: tuple[int, ...] | None = (0,),
        interruptible: bool = False,
    ) -> _Result:
        name = next(str(arg) for arg in args if not re.search("^-|=", str(arg)))
        command = self._options() + [str(arg) for arg in args]
        with subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._env() | (env or {}),
            # A group of its own: a timeout must also end ssh, and Ctrl-C must not reach git.
            start_new_session=True,
        ) as process:
            try:
                out, error = self._wait(process, input, interruptible)
            except subprocess.TimeoutExpired:
                raise GitError(f"git {name} took longer than {self._timeout:.0f} s") from None
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
        result = _Result(process.returncode, out, self._describe(name, error))
        if ok is not None and result.code not in ok:
            raise GitError(result.error)
        return result

    def _wait(
        self, process: subprocess.Popen[bytes], input: bytes, interruptible: bool
    ) -> tuple[bytes, bytes]:
        if not interruptible:
            return process.communicate(input, self._timeout)
        waited = 0.0
        while not self._clock.stopped:
            try:
                return process.communicate(input, _POLL)
            except subprocess.TimeoutExpired:
                waited += _POLL
                if waited >= self._timeout:
                    raise
        raise Stopped

    def _describe(self, name: str, error: bytes) -> str:
        lines = [line.strip() for line in error.decode(errors="replace").splitlines()]
        text = " / ".join(line for line in lines if line and not line.startswith(_NOISE))
        return self._redactor(f"git {name} failed: {text[-1000:] or 'no message'}")

    def _command(self, *args: str) -> list[str]:
        return [*self._options(), f"--git-dir={self.path}", *args]

    def _options(self) -> list[str]:
        return ["git", *(arg for key, value in _CONFIG.items() for arg in ("-c", f"{key}={value}"))]

    def _env(self) -> dict[str, str]:
        # MUNINN_*: git has no use for the secrets.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "MUNINN_"))}
        return env | {
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "false",
            "SSH_ASKPASS_REQUIRE": "never",
            "GIT_SSH_COMMAND": self._ssh_command(),
        }

    def _ssh_command(self) -> str:
        def quoted(path: Path) -> str:
            return '"' + str(path).replace("%", "%%") + '"'

        options = [
            "BatchMode=yes",
            "StrictHostKeyChecking=yes",
            "ConnectTimeout=30",
            "ServerAliveInterval=15",
        ]
        if self._ssh_key:
            options += [f"IdentityFile={quoted(self._key_file)}", "IdentitiesOnly=yes"]
            options += ["IdentityAgent=none"]
        if known_hosts := self._settings.known_hosts:
            options += [f"UserKnownHostsFile={quoted(known_hosts)}"]
            options += ["GlobalKnownHostsFile=/dev/null"]
        # No config file: only what is set here counts.
        command = ["ssh", "-F", "none", *(arg for option in options for arg in ("-o", option))]
        return shlex.join(command)

    # Ignore patterns

    def ignored(self, paths: Iterable[str]) -> set[str]:
        """Those of `paths` that match `git.ignore`, by Git's own rules."""
        worktree = self.folder / "empty"
        worktree.mkdir(exist_ok=True)
        patterns = self.folder / "ignore"
        patterns.write_text("".join(f"{p}\n" for p in self._settings.ignore), encoding="utf-8")
        result = self._run(
            f"--git-dir={self.path}",
            f"--work-tree={worktree}",
            "-c",
            f"core.excludesFile={patterns}",
            "check-ignore",
            "--no-index",
            "--stdin",
            "-z",
            # Without `./`, a name that starts with a colon would have a special meaning.
            input=b"".join(b"./" + os.fsencode(path) + b"\0" for path in paths),
            ok=(0, 1),
        )
        return {os.fsdecode(path).removeprefix("./") for path in result.out.split(b"\0") if path}
