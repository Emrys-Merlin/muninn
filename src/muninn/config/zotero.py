"""`[import]`: the settings of `muninn import`."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import ClassVar
from urllib.parse import urlsplit

from muninn.config.base import ConfigError, Secret, Section

API_KEY = "MUNINN_ZOTERO_API_KEY"
WEBDAV_USER = "MUNINN_WEBDAV_USER"
WEBDAV_PASSWORD = "MUNINN_WEBDAV_PASSWORD"
PERSONAL = "user"
"""The name of the personal library of the key's owner; a group is `group:<id>`."""
LIBRARY = re.compile(r"user|group:[1-9][0-9]*")


@dataclass(frozen=True)
class ImportSettings(Section):
    secrets: ClassVar[tuple[str, ...]] = (API_KEY, WEBDAV_USER, WEBDAV_PASSWORD)

    folder: str = "Literature Notes"
    name: str = "{{ now.strftime('%Y-%m-%dT%H-%M-%S') }}_{{ citekey }}"
    template: str | None = None
    image_folder: str = "Assets/zotero"
    max_pdf_size_mib: int = 100
    tag: str = "to-obsidian"
    interval: int = 60
    libraries: tuple[str, ...] = (PERSONAL,)
    webdav_url: str | None = None
    webdav_allow_http: bool = False

    def validate(self) -> None:
        _check_vault_folder("import.folder", self.folder)
        if not self.name.strip():
            raise ConfigError("import.name: must not be empty")
        if self.template is not None and not self.template.strip():
            raise ConfigError("import.template: must not be empty")
        _check_vault_folder("import.image_folder", self.image_folder)
        if set("[]|#^") & set(self.image_folder):
            raise ConfigError("import.image_folder: must not contain [ ] | # ^ (Obsidian links)")
        if self.max_pdf_size_mib < 1:
            raise ConfigError("import.max_pdf_size_mib: must be at least 1")
        if not self.tag.strip() or self.tag != self.tag.strip() or "||" in self.tag:
            raise ConfigError("import.tag: must be one tag, without spaces around it or ||")
        if self.interval < 1:
            raise ConfigError("import.interval: must be at least 1")
        if (
            not self.libraries
            or len(set(self.libraries)) != len(self.libraries)
            or not all(map(LIBRARY.fullmatch, self.libraries))
        ):
            raise ConfigError('import.libraries: must list "user" or "group:<id>", each once')
        if self.webdav_url is not None:
            _check_url(self.webdav_url, self.webdav_allow_http)

    def missing(self, secrets: Mapping[str, Secret]) -> list[str]:
        needed = [API_KEY]
        if self.webdav_url is not None:
            needed += [WEBDAV_USER, WEBDAV_PASSWORD]
        return [f"{name} is not set" for name in needed if name not in secrets]


def _check_url(url: str, allow_http: bool) -> None:
    try:
        parts = urlsplit(url)
        valid = bool(parts.hostname) and parts.port != 0 and not (parts.query or parts.fragment)
    except ValueError:
        valid = False
    if not valid or parts.scheme not in ("http", "https"):
        raise ConfigError("import.webdav_url: not a WebDAV address")
    if parts.scheme == "http" and not allow_http:
        raise ConfigError("import.webdav_url: use https, or set import.webdav_allow_http")
    if parts.username is not None or parts.password is not None:
        raise ConfigError("import.webdav_url: must not contain credentials")


def _check_vault_folder(key: str, folder: str) -> None:
    """A folder inside the vault that sync tools do not skip as hidden."""
    path = PurePosixPath(folder)
    if not path.parts or path.is_absolute() or any(part.startswith(".") for part in path.parts):
        raise ConfigError(f"{key}: must be a folder inside the vault, without hidden parts")
