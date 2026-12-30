"""`[sync]`: how Obsidian Headless syncs the vault."""

from dataclasses import dataclass
from typing import ClassVar

from muninn.config.base import ConfigError, Section

CONFLICT_STRATEGIES = ("merge", "conflict")
FILE_TYPES = ("image", "audio", "video", "pdf", "unsupported")
CONFIG_CATEGORIES = (
    "app",
    "appearance",
    "appearance-data",
    "hotkey",
    "core-plugin",
    "core-plugin-data",
    "community-plugin",
    "community-plugin-data",
)


@dataclass(frozen=True)
class SyncSettings(Section):
    vault: str | None = None
    device_name: str = "muninn"
    conflict_strategy: str = "conflict"
    file_types: tuple[str, ...] = FILE_TYPES
    config_categories: tuple[str, ...] = (
        "app",
        "appearance",
        "hotkey",
        "core-plugin",
        "community-plugin",
    )
    interval: int = 10
    stable_after: int = 60

    secrets: ClassVar[tuple[str, ...]] = ("OBSIDIAN_AUTH_TOKEN",)

    def validate(self) -> None:
        if self.vault is not None and not self.vault.strip():
            raise ConfigError("sync.vault: must not be empty")
        if not self.device_name.strip():
            raise ConfigError("sync.device_name: must not be empty")
        if self.conflict_strategy not in CONFLICT_STRATEGIES:
            raise ConfigError("sync.conflict_strategy: must be merge or conflict")
        for key, allowed in (
            ("file_types", FILE_TYPES),
            ("config_categories", CONFIG_CATEGORIES),
        ):
            if unknown := set(getattr(self, key)) - set(allowed):
                raise ConfigError(f"sync.{key}: unknown value {min(unknown)!r}")
        # The client treats a lock younger than 5 s as held by a running instance.
        if self.interval < 5:
            raise ConfigError("sync.interval: must be at least 5")
        if self.stable_after < 1:
            raise ConfigError("sync.stable_after: must be at least 1")
