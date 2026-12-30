"""Building blocks of the config: errors, secrets and the strict reading of one TOML table.

A section is a frozen dataclass deriving from `Section`, in a module of its own. Its fields are the
keys of the TOML table, their defaults the defaults, and their annotations the accepted types.
"""

import types
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, ClassVar, get_args, get_origin, get_type_hints


class ConfigError(Exception):
    """The config cannot be used. The message names the key or variable, never a secret value."""


@dataclass(frozen=True)
class Secret:
    """A secret from `<name>` or from the file that `<name>_FILE` points to."""

    name: str
    value: str = field(repr=False)
    path: Path | None = None
    """The file the value came from, for tools that want a path (e.g. `ssh -i`)."""


def read_secret(env: Mapping[str, str], name: str) -> Secret | None:
    """The secret `name`, or None if neither variable is set. Empty variables count as unset."""
    value = env.get(name, "")
    file = env.get(f"{name}_FILE", "")
    if value and file:
        raise ConfigError(f"{name} and {name}_FILE are both set; use one of them")
    if value:
        return Secret(name, value)
    if not file:
        return None
    try:
        content = Path(file).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, UnicodeDecodeError) as error:
        reason = getattr(error, "strerror", None) or "not UTF-8 text"
        raise ConfigError(f"{name}_FILE: cannot read {file}: {reason}") from None
    if not content:
        raise ConfigError(f"{name}_FILE: {file} is empty")
    return Secret(name, content, Path(file))


class Section:
    """Base class of the config sections."""

    secrets: ClassVar[tuple[str, ...]] = ()
    """Environment variables holding the secrets of this section."""

    def validate(self) -> None:
        """Check the values, raising `ConfigError`. Called for every section on every load."""

    def missing(self, secrets: Mapping[str, Secret]) -> list[str]:
        """What the section's job needs but does not have. Only that job cares."""
        return []


_TYPE_NAMES = {str: "a string", int: "an integer", bool: "a boolean", Path: "a string"}


def _convert(key: str, value: Any, annotation: Any) -> Any:
    if isinstance(annotation, types.UnionType):  # `str | None`: TOML has no null
        annotation = next(a for a in get_args(annotation) if a is not type(None))
    if get_origin(annotation) is tuple:
        if not isinstance(value, list):
            raise ConfigError(f"{key}: expected an array")
        item = get_args(annotation)[0]
        return tuple(_convert(f"{key}[{i}]", v, item) for i, v in enumerate(value))
    expected = str if annotation is Path else annotation
    # `type` rather than `isinstance`: true is not an integer here.
    if type(value) is not expected:
        raise ConfigError(f"{key}: expected {_TYPE_NAMES[annotation]}")
    return Path(value) if annotation is Path else value


def read_section[S: Section](cls: type[S], name: str, table: Any) -> S:
    """Build section `cls` from the TOML table `[name]`."""
    if not isinstance(table, dict):
        raise ConfigError(f"{name}: expected a table")
    hints = get_type_hints(cls)
    keys = {f.name for f in fields(cls)}  # ty: ignore[invalid-argument-type]
    values = {}
    for key, value in table.items():
        if key not in keys:
            raise ConfigError(f"{name}.{key}: unknown key")
        values[key] = _convert(f"{name}.{key}", value, hints[key])
    section = cls(**values)
    section.validate()
    return section
