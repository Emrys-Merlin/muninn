"""`[git]`: the settings of `muninn git`."""

import re
import string
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import ClassVar
from urllib.parse import urlsplit

from muninn.config.base import ConfigError, Secret, Section

SSH_KEY = "MUNINN_GIT_SSH_KEY"

CONFLICT_MODES = ("copy", "branch")
_CONFLICT_FIELDS = {"stem", "time", "suffix"}


@dataclass(frozen=True)
class GitSettings(Section):
    secrets: ClassVar[tuple[str, ...]] = (SSH_KEY,)

    remote: str | None = None
    branch: str = "main"
    known_hosts: Path | None = None
    """Unset, `load_config()` fills in a file `known_hosts` next to the config, if there is one."""
    author_name: str = "muninn"
    author_email: str = "muninn@localhost"
    interval: int = 60
    quiet_time: int = 30
    deletion_limit: int = 20
    max_file_size_mib: int = 100
    ignore: tuple[str, ...] = ()
    conflict_copy_name: str = "{stem} (conflict {time}){suffix}"
    conflict_mode: str = "copy"
    conflict_branch_prefix: str = "muninn/conflict/"
    settings_files: tuple[str, ...] = (
        "app.json",
        "appearance.json",
        "hotkeys.json",
        "core-plugins.json",
        "community-plugins.json",
    )
    plugin_files: bool = False
    plugin_data: tuple[str, ...] = ()
    exempt_plugins: tuple[str, ...] = ()

    def validate(self) -> None:
        if self.remote is not None:
            _check_remote(self.remote)
        if self.known_hosts is not None and not self.known_hosts.is_absolute():
            raise ConfigError("git.known_hosts: must be an absolute path")
        for key in ("branch", "author_name", "author_email"):
            if not getattr(self, key).strip():
                raise ConfigError(f"git.{key}: must not be empty")
        for key, minimum in (
            ("interval", 1),
            ("quiet_time", 0),
            ("deletion_limit", 0),
            ("max_file_size_mib", 1),
        ):
            if getattr(self, key) < minimum:
                raise ConfigError(f"git.{key}: must be at least {minimum}")
        if any(not pattern.strip() for pattern in self.ignore):
            raise ConfigError("git.ignore: patterns must not be empty")
        self._validate_conflicts()
        for name in self.settings_files:
            path = PurePosixPath(name)
            if not path.parts or path.is_absolute() or ".." in path.parts:
                raise ConfigError("git.settings_files: must be paths inside the settings folder")
        self._validate_plugins()

    def _validate_plugins(self) -> None:
        for key in ("plugin_data", "exempt_plugins"):
            if any(re.search(r"^$|^\.|[/\\\s]", plugin) for plugin in getattr(self, key)):
                raise ConfigError(f"git.{key}: must be plugin IDs, such as obsidian-git")
        if self.plugin_data and not self.plugin_files:
            raise ConfigError("git.plugin_data: needs git.plugin_files = true")
        if both := set(self.plugin_data) & set(self.exempt_plugins):
            raise ConfigError(f"git.plugin_data: {min(both)} is also in git.exempt_plugins")

    def _validate_conflicts(self) -> None:
        _check_conflict_name(self.conflict_copy_name)
        if self.conflict_mode not in CONFLICT_MODES:
            raise ConfigError("git.conflict_mode: must be copy or branch")
        _check_prefix(self.conflict_branch_prefix)
        if self.branch.startswith(self.conflict_branch_prefix):
            raise ConfigError("git.conflict_branch_prefix: git.branch must not start with it")

    def missing(self, secrets: Mapping[str, Secret]) -> list[str]:
        missing = [] if self.remote else ["git.remote is not set"]
        if self.known_hosts is not None:
            try:
                self.known_hosts.open("rb").close()
            except OSError as error:
                missing.append(f"git.known_hosts: cannot read {self.known_hosts}: {error.strerror}")
        return missing


def _check_remote(remote: str) -> None:
    if not remote.strip() or remote.startswith("-"):
        raise ConfigError("git.remote: not a Git URL")
    try:
        url = urlsplit(remote)
        password = url.password
    except ValueError:
        raise ConfigError("git.remote: not a Git URL") from None
    # Credentials in the URL would end up in logs and in the repository config.
    if password is not None or (url.scheme in ("http", "https") and url.username is not None):
        raise ConfigError("git.remote: must not contain credentials")


def _check_prefix(prefix: str) -> None:
    """The rules of `git check-ref-format` for a name that starts with `prefix`."""
    *folders, last = prefix.split("/")
    bad_folder = any(re.search(r"^$|^\.|\.$|\.lock$", folder) for folder in folders)
    bad = r"^$|^-|[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{"
    if bad_folder or last.startswith(".") or re.search(bad, prefix):
        raise ConfigError("git.conflict_branch_prefix: not the beginning of a branch name")


def _check_conflict_name(template: str) -> None:
    error = ConfigError(
        "git.conflict_copy_name: must be a file name using {stem}, {time} and {suffix}"
    )
    try:
        parts = list(string.Formatter().parse(template))
    except ValueError:
        raise error from None
    used = [(name, spec, conversion) for _, name, spec, conversion in parts if name is not None]
    if "/" in template or {name for name, _, _ in used} != _CONFLICT_FIELDS:
        raise error
    if any(spec or conversion for _, spec, conversion in used):
        raise error
