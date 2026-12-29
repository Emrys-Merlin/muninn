"""The `muninn` command. Each job (sync, import, git) adds its subcommand with its own issue."""

import argparse
import sys
from collections.abc import Sequence

import muninn
from muninn.commands import check_config, git, importing, monitoring, sync
from muninn.config import ConfigError

COMMANDS = (check_config, monitoring, sync, importing, git)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="muninn",
        description="Keeps an Obsidian vault in sync with Git and imports literature notes "
        "from Zotero.",
    )
    parser.add_argument("--version", action="version", version=muninn.__version__)
    subparsers = parser.add_subparsers(metavar="command")
    for command in COMMANDS:
        command.register(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the exit code. `argv` defaults to `sys.argv`."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "run"):
        parser.error("no command given")
    try:
        return args.run(args)
    except ConfigError as error:
        print(f"muninn: config error: {error}", file=sys.stderr)
        return 1
