"""`[vault]`: where the vault is."""

from dataclasses import dataclass
from pathlib import Path

from muninn.config.base import ConfigError, Section


@dataclass(frozen=True)
class VaultSettings(Section):
    path: Path = Path("/vault")
    settings_folder: str = ".obsidian"

    def validate(self) -> None:
        if not self.path.is_absolute():
            raise ConfigError("vault.path: must be an absolute path")
        if self.settings_folder in ("", ".", "..") or "/" in self.settings_folder:
            raise ConfigError("vault.settings_folder: must be the name of a folder, not a path")
