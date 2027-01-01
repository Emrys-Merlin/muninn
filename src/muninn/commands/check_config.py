"""`muninn check-config`: validate the config and print what it resolves to."""

import argparse
import json
from dataclasses import fields
from pathlib import Path
from typing import Any

from muninn.config import SECTIONS, Config, attribute, load_config
from muninn.importer.render import check_templates


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "check-config", help="validate the config and print the resolved settings"
    )
    parser.set_defaults(run=run)


def run(_args: argparse.Namespace) -> int:
    config = load_config()
    check_templates(config)
    print(render(config), end="")
    return 0


def _toml(value: Any) -> str:
    if isinstance(value, Path):
        value = str(value)
    if isinstance(value, tuple):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    # JSON strings, integers and booleans are valid TOML.
    return json.dumps(value, ensure_ascii=False)


def render(config: Config) -> str:
    """The settings as TOML, followed by comments on secrets and unmet needs."""
    lines = [f"# {config.path}"]
    for name, cls in SECTIONS.items():
        section = getattr(config, attribute(name))
        lines += ["", f"[{name}]"]
        for field in fields(section):
            value = getattr(section, field.name)
            if value is None:
                lines.append(f"# {field.name} is not set")
            else:
                lines.append(f"{field.name} = {_toml(value)}")
        for secret in cls.secrets:
            lines.append(f"# {secret}: {'set' if secret in config.secrets else 'not set'}")
        for missing in config.missing(name):
            lines.append(f"# the {name} job cannot start: {missing}")
        for warning in config.warnings(name):
            lines.append(f"# warning: {warning}")
    return "\n".join(lines) + "\n"
