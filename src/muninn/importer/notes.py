"""Importing one item: building its note and writing it, without ever replacing a file."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from itertools import count
from pathlib import Path

from muninn.atomic import atomic_create
from muninn.clock import Clock
from muninn.config import Config
from muninn.importer import CannotImport
from muninn.importer.api import FileUnavailable, Zotero
from muninn.importer.images import Area, Unrenderable, areas, render
from muninn.importer.model import Annotation, Paper, Source, build_paper
from muninn.importer.render import Templates
from muninn.runner import NeedsPerson


@dataclass(frozen=True)
class Note:
    path: str
    """Relative to the vault."""
    content: bytes
    images: dict[str, bytes] = field(default_factory=dict)
    """The images the note embeds, by path in the vault."""


def build_note(
    config: Config,
    templates: Templates,
    zotero: Zotero,
    clock: Clock,
    source: Source,
    *,
    fetch_files: bool = True,
) -> Note:
    """Everything the import writes. Without `fetch_files`, images are only named (dry run)."""
    paper = build_paper(zotero, source)
    # The trigger tag comes off after the import, so it does not belong in the note.
    paper = replace(paper, tags=tuple(t for t in paper.tags if t != config.import_.tag))
    now = clock.now().astimezone()
    name = templates.name(paper, now)
    path = f"{config.import_.folder.strip('/')}/{name}.md"
    # Before the download, which a taken path would waste every round.
    if fetch_files and target(config, path).exists():
        raise _taken(path)
    images: dict[str, bytes] = {}
    paper = _with_images(config, zotero, source, paper, name, images, fetch_files)
    content = templates.note(paper, now).encode("utf-8", "replace")
    return Note(path, content, images)


def _with_images(
    config: Config,
    zotero: Zotero,
    source: Source,
    paper: Paper,
    name: str,
    images: dict[str, bytes],
    fetch_files: bool,
) -> Paper:
    """The paper with its image annotations pointing to images, which are added to `images`."""
    folder = f"{config.import_.image_folder.strip('/')}/{name}"
    changes: dict[str, dict] = {}
    for attachment in source.attachments:
        wanted = areas(source.annotations[attachment["key"]])
        if not wanted:
            continue
        rendered = _render(config, zotero, attachment, wanted) if fetch_files else None
        for number, area in enumerate(wanted):
            first, *others = area.keys
            changes |= {key: {"grouped": True} for key in others}
            result = rendered[number] if rendered else None
            if isinstance(result, Unrenderable):
                changes[first] = {"missing_image": str(result)}
                continue
            path = f"{folder}/{first}.png"
            if result is not None:
                path = _free(config, folder, first, result)
                images[path] = result
            changes[first] = {"image": path}

    def change(annotation: Annotation) -> Annotation:
        return replace(annotation, **changes.get(annotation.key, {}))

    attachments = tuple(
        replace(a, annotations=tuple(map(change, a.annotations))) for a in paper.attachments
    )
    return replace(paper, attachments=attachments)


def _render(
    config: Config, zotero: Zotero, attachment: dict, wanted: list[Area]
) -> list[bytes | Unrenderable]:
    """Download the PDF, once, and cut the areas out of it."""
    try:
        if not str(attachment["data"].get("linkMode", "")).startswith("imported_"):
            raise FileUnavailable("the PDF is a linked file, not in Zotero storage")
        limit = config.import_.max_pdf_size_mib * 1024 * 1024
        pdf = zotero.download(attachment["key"], limit)
    except FileUnavailable as error:
        return [Unrenderable(str(error))] * len(wanted)
    return render(pdf, wanted)


def _free(config: Config, folder: str, key: str, content: bytes) -> str:
    """A path for the image that is free, or holds exactly it already (an interrupted import)."""
    for number in count(1):
        path = f"{folder}/{key}{f'-{number}' if number > 1 else ''}.png"
        found = target(config, path)
        if not found.exists() or found.read_bytes() == content:
            return path
    raise AssertionError("unreachable")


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
    """Create the images, then the note, so that a note never points to a missing image.

    `before` runs once nothing but the note itself is left to write.
    """
    path = target(config, note.path)
    if path.exists() or path.is_symlink():
        raise _taken(note.path)
    for relative, content in note.images.items():
        image = target(config, relative)
        image.parent.mkdir(parents=True, exist_ok=True)
        try:
            atomic_create(image, content)
        except FileExistsError:
            if image.read_bytes() != content:
                raise CannotImport(f"{relative} already exists with other content") from None
    path.parent.mkdir(parents=True, exist_ok=True)
    before()
    try:
        atomic_create(path, note.content)
    except FileExistsError:
        raise _taken(note.path) from None


def _taken(path: str) -> CannotImport:
    return CannotImport(f"{path} already exists; muninn never replaces a note")
