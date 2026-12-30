"""Importing one item: building its note and writing it, without ever replacing a file."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from muninn.atomic import atomic_create
from muninn.clock import Clock
from muninn.config import Config
from muninn.importer import CannotImport
from muninn.importer.api import Zotero
from muninn.importer.model import Source, build_paper
from muninn.importer.render import Templates
from muninn.runner import NeedsPerson


@dataclass(frozen=True)
class Note:
    path: str
    """Relative to the vault."""
    content: bytes


def build_note(
    config: Config, templates: Templates, zotero: Zotero, clock: Clock, source: Source
) -> Note:
    paper = build_paper(zotero, source)
    now = clock.now().astimezone()
    name = templates.name(paper, now)
    folder = config.import_.folder.strip("/")
    content = templates.note(paper, now).encode("utf-8", "replace")
    return Note(f"{folder}/{name}.md", content)


def check_vault(config: Config) -> None:
    if not config.vault.path.is_dir():
        raise NeedsPerson(f"the vault folder {config.vault.path} does not exist")


def target(config: Config, relative: str) -> Path:
    """The path of `relative` in the vault, refusing one that a link leads out of it."""
    check_vault(config)
    vault = config.vault.path.resolve()
    path = vault / relative
    if not path.parent.resolve().is_relative_to(vault):
        raise CannotImport(f"{relative} would be outside the vault")
    return path


def write_note(config: Config, note: Note, before: Callable[[], None] = lambda: None) -> None:
    """Create the note. `before` runs once nothing but the note itself is left to write."""
    path = target(config, note.path)
    if path.exists() or path.is_symlink():
        raise _taken(note)
    path.parent.mkdir(parents=True, exist_ok=True)
    before()
    try:
        atomic_create(path, note.content)
    except FileExistsError:
        raise _taken(note) from None


def _taken(note: Note) -> CannotImport:
    return CannotImport(f"{note.path} already exists; muninn never replaces a note")
