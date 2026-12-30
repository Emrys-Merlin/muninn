"""`[import]`: the settings of `muninn import`."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import ClassVar

from muninn.config.base import ConfigError, Secret, Section

API_KEY = "MUNINN_ZOTERO_API_KEY"


@dataclass(frozen=True)
class ImportSettings(Section):
    secrets: ClassVar[tuple[str, ...]] = (API_KEY,)

    folder: str = "Literature Notes"
    name: str = "{{ now.strftime('%Y-%m-%dT%H-%M-%S') }}_{{ citekey }}"
    template: str | None = None

    def validate(self) -> None:
        _check_vault_folder("import.folder", self.folder)
        if not self.name.strip():
            raise ConfigError("import.name: must not be empty")
        if self.template is not None and not self.template.strip():
            raise ConfigError("import.template: must not be empty")

    def missing(self, secrets: Mapping[str, Secret]) -> list[str]:
        return [] if API_KEY in secrets else [f"{API_KEY} is not set"]


def _check_vault_folder(key: str, folder: str) -> None:
    """A folder inside the vault that sync tools do not skip as hidden."""
    path = PurePosixPath(folder)
    if not path.parts or path.is_absolute() or any(part.startswith(".") for part in path.parts):
        raise ConfigError(f"{key}: must be a folder inside the vault, without hidden parts")
