"""The `muninn` command. Each job (sync, import, git) adds its subcommand with its own issue."""

import argparse
from collections.abc import Sequence

import muninn


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="muninn",
        description="Keeps an Obsidian vault in sync with Git and imports literature notes "
        "from Zotero.",
    )
    parser.add_argument("--version", action="version", version=muninn.__version__)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the exit code. `argv` defaults to `sys.argv`."""
    parser = build_parser()
    parser.parse_args(argv)
    parser.error("no command given")
