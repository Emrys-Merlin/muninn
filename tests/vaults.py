"""A vault, a remote and a second clone for the tests of the git job, all temporary and local."""

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from fakes import FakeClock

from muninn.config import Config
from muninn.git.repo import BASE
from muninn.git.sync import GitSync

type Files = Mapping[str, str | bytes | None]

SEED = {"Note.md": "one\n", "Folder/Other.md": "two\n"}


class Killed(BaseException):
    """Stands for a kill: nothing catches it."""


def git(folder: Path, *args: str, input: bytes = b"") -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    for role in ("AUTHOR", "COMMITTER"):
        env |= {
            f"GIT_{role}_NAME": "Someone",
            f"GIT_{role}_EMAIL": "someone@example.com",
            f"GIT_{role}_DATE": "2026-01-30T12:00:00Z",
        }
    return subprocess.run(
        ["git", *args], cwd=folder, env=env, input=input, check=True, capture_output=True
    ).stdout


class World:
    """A vault and a bare remote, and what people do with them."""

    def __init__(self, folder: Path, config: Config, clock: FakeClock) -> None:
        self.vault = folder / "vault"
        self.remote = folder / "remote.git"
        self.clone = folder / "clone"
        self.clock = clock
        self.vault.mkdir()
        git(folder, "init", "--bare", "--initial-branch=main", str(self.remote))
        git(folder, "clone", str(self.remote), str(self.clone))
        self.config = replace(
            config,
            vault=replace(config.vault, path=self.vault),
            git=replace(config.git, remote=str(self.remote)),
        )
        self.sync = self.restart()

    def restart(self, **settings: object) -> GitSync:
        """A new muninn process, with other settings if given."""
        git_settings = replace(self.config.git, **settings)
        self.config = replace(self.config, git=git_settings)
        self.sync = GitSync(self.config, self.clock)
        return self.sync

    def write(self, files: Files) -> None:
        """Change files of the vault; None deletes."""
        _write(self.vault, files)

    def files(self) -> dict[str, str]:
        """The files of the vault, hidden ones included."""
        return {
            str(path.relative_to(self.vault)): path.read_bytes().decode(errors="backslashreplace")
            for path in self.vault.rglob("*")
            if path.is_file() and not path.is_symlink()
        }

    def commit(self, files: Files) -> None:
        """Someone else changes files through Git."""
        self.pull()
        _write(self.clone, files)
        git(self.clone, "add", "-A")
        git(self.clone, "commit", "--allow-empty", "-m", "Someone else's change")
        git(self.clone, "push", "origin", "HEAD:main")

    def pull(self) -> None:
        git(self.clone, "fetch", "origin")
        if self.commits():
            git(self.clone, "checkout", "-B", "main", "origin/main")

    def tracked(self) -> dict[str, str]:
        """The files on the remote."""
        lines = git(self.remote, "ls-tree", "-r", "-z", "--name-only", "main").split(b"\0")
        return {
            os.fsdecode(path): git(self.remote, "show", f"main:{os.fsdecode(path)}").decode(
                errors="backslashreplace"
            )
            for path in lines
            if path
        }

    def commits(self) -> list[str]:
        return git(self.remote, "log", "--all", "--format=%H").decode().split()

    def round(self, allow_deletions: int = 0) -> Sequence[str] | None:
        """A round; the first one connects the vault to the empty remote."""
        if not self.sync.repo.path.exists() or self.sync.repo.ref(BASE) is None:
            return self.sync.adopt(allow_deletions=allow_deletions)
        return self.sync.round(allow_deletions)


def _write(folder: Path, files: Files) -> None:
    for name, content in files.items():
        path = folder / name
        if content is None:
            path.unlink()
            continue
        if path.is_dir():
            path.rmdir()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
