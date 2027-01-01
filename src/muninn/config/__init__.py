"""The TOML config of all jobs: `load_config()` returns it validated and frozen.

To add a section, write its module (see `muninn.config.base`), then add it to `SECTIONS` and
`Config`. A section named like a Python keyword gets a trailing underscore as attribute
(`[import]` is `config.import_`).
"""

import keyword
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from muninn.config.base import ConfigError, Secret, Section, read_secret, read_section
from muninn.config.git import GitSettings
from muninn.config.state import StateSettings
from muninn.config.status import StatusSettings
from muninn.config.sync import SyncSettings
from muninn.config.vault import VaultSettings
from muninn.config.zotero import ImportSettings
from muninn.redact import Redactor

__all__ = [
    "CONFIG_ENV",
    "DEFAULT_PATH",
    "SECTIONS",
    "Config",
    "ConfigError",
    "GitSettings",
    "ImportSettings",
    "Secret",
    "Section",
    "StateSettings",
    "StatusSettings",
    "SyncSettings",
    "VaultSettings",
    "attribute",
    "load_config",
]

CONFIG_ENV = "MUNINN_CONFIG"
DEFAULT_PATH = Path("/config/config.toml")

SECTIONS: dict[str, type[Section]] = {
    "vault": VaultSettings,
    "sync": SyncSettings,
    "git": GitSettings,
    "import": ImportSettings,
    "state": StateSettings,
    "status": StatusSettings,
}


def attribute(section: str) -> str:
    """The `Config` attribute of the TOML section `section`."""
    return f"{section}_" if keyword.iskeyword(section) else section


@dataclass(frozen=True)
class Config:
    path: Path
    vault: VaultSettings
    sync: SyncSettings
    git: GitSettings
    import_: ImportSettings
    state: StateSettings
    status: StatusSettings
    secrets: Mapping[str, Secret] = field(default_factory=dict)
    """The secrets that are set, by variable name."""

    def redactor(self) -> Redactor:
        """A redactor that knows the configured secrets."""
        return Redactor(secret.value for secret in self.secrets.values())

    def missing(self, section: str) -> list[str]:
        """What the job of `section` still needs to start."""
        return getattr(self, attribute(section)).missing(self.secrets)

    def warnings(self, section: str) -> list[str]:
        """What is allowed in `section` but does not do what one would expect."""
        if (
            section == "git"
            and self.git.plugin_files
            and "sync" in self.status.jobs
            and "community-plugin-data" not in self.sync.config_categories
        ):
            return [
                "git.plugin_files is on, but sync.config_categories lacks community-plugin-data, "
                "so plugin files do not pass between Obsidian Sync and the vault"
            ]
        return []

    def require(self, section: str) -> None:
        """Raise `ConfigError` unless the job of `section` has all it needs."""
        if missing := self.missing(section):
            raise ConfigError("; ".join(missing))


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Read the file named by `MUNINN_CONFIG`, and the secrets, from `env` or the environment."""
    env = os.environ if env is None else env
    path = Path(env.get(CONFIG_ENV) or DEFAULT_PATH)
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror} (set {CONFIG_ENV})") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from None
    for name in document:
        if name not in SECTIONS:
            raise ConfigError(f"{name}: unknown key")
    sections = {
        attribute(name): read_section(cls, name, document.get(name, {}))
        for name, cls in SECTIONS.items()
    }
    secrets = {}
    for cls in SECTIONS.values():
        for name in cls.secrets:
            if secret := read_secret(env, name):
                secrets[name] = secret
    config = Config(path=path, secrets=secrets, **sections)  # ty: ignore[invalid-argument-type]
    # Filled in here, so that `check-config` shows what the job uses.
    beside = path.absolute().with_name("known_hosts")
    if config.git.known_hosts is None and beside.is_file():
        config = replace(config, git=replace(config.git, known_hosts=beside))
    return config
