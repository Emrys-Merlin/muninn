"""What a note template gets to see, built from the API's objects."""

import json
import re
from dataclasses import dataclass

from muninn.config.zotero import PERSONAL
from muninn.importer import CannotImport
from muninn.importer.api import Zotero

_COLORS = {
    "#ffd400": "yellow",
    "#ff6666": "red",
    "#5fb236": "green",
    "#2ea8e5": "blue",
    "#a28ae5": "purple",
    "#e56eee": "magenta",
    "#f19837": "orange",
    "#aaaaaa": "gray",
}
_KINDS = {"ink": "Handwriting"}
_CITATION_KEY = re.compile(r"^\s*citation key\s*:\s*(\S.*?)\s*$", re.IGNORECASE | re.MULTILINE)
_YEAR = re.compile(r"\b(1[5-9]\d\d|20\d\d)\b")


@dataclass(frozen=True)
class Annotation:
    key: str
    type: str
    """Zotero's type: highlight, underline, note, image, ink, text, …"""
    kind: str
    """The type as a word for people."""
    text: str
    comment: str
    color: str
    color_name: str
    page: str
    """The page as printed on it."""
    link: str
    tags: tuple[str, ...]
    attachment_key: str
    image: str = ""
    """Path in the vault of the image of an image or ink annotation."""
    missing_image: str = ""
    """Why there is no image where there should be one."""
    grouped: bool = False
    """The handwriting is part of the image of an earlier annotation."""


@dataclass(frozen=True)
class Attachment:
    key: str
    title: str
    filename: str
    link: str
    annotations: tuple[Annotation, ...]


@dataclass(frozen=True)
class Paper:
    zotero_key: str
    citekey: str
    item_type: str
    title: str
    authors: tuple[str, ...]
    year: str
    date: str
    doi: str
    url: str
    publication: str
    abstract: str
    tags: tuple[str, ...]
    collections: tuple[str, ...]
    zotero_link: str
    attachments: tuple[Attachment, ...]
    """The PDFs of the item, oldest first."""
    library: str = "user"
    """`user` or `group:<id>`."""
    library_name: str = ""
    """The name of the group, empty for the personal library."""

    @property
    def annotations(self) -> tuple[Annotation, ...]:
        return tuple(a for attachment in self.attachments for a in attachment.annotations)


@dataclass(frozen=True)
class Source:
    """An item with its PDFs and their annotations, as the API sends them."""

    item: dict
    attachments: tuple[dict, ...]
    annotations: dict[str, tuple[dict, ...]]
    """By attachment key, in reading order."""


def read_source(zotero: Zotero, key: str) -> Source:
    item = zotero.item(key)
    if item is None:
        raise CannotImport(f"the library has no item {key}")
    kind = item["data"].get("itemType")
    if kind in ("attachment", "note", "annotation"):
        article = "a note" if kind == "note" else f"an {kind}"
        raise CannotImport(f"{key} is {article}, not an item of its own")
    attachments = sorted(
        (child for child in zotero.children(key) if _is_pdf(child["data"])),
        key=lambda child: (child["data"].get("dateAdded", ""), child["key"]),
    )
    annotations = {
        attachment["key"]: tuple(
            sorted(
                (
                    child
                    for child in zotero.children(attachment["key"])
                    if child["data"].get("itemType") == "annotation"
                    and not child["data"].get("deleted")
                ),
                key=lambda child: (child["data"].get("annotationSortIndex", ""), child["key"]),
            )
        )
        for attachment in attachments
    }
    return Source(item, tuple(attachments), annotations)


def _is_pdf(data: dict) -> bool:
    return (
        data.get("itemType") == "attachment"
        and data.get("contentType") == "application/pdf"
        and not data.get("deleted")
    )


def build_paper(zotero: Zotero, source: Source) -> Paper:
    data = source.item["data"]
    key = source.item["key"]
    citekey = _line(data.get("citationKey"))
    if not citekey and (match := _CITATION_KEY.search(_text(data.get("extra")))):
        citekey = _line(match[1])
    if not citekey:
        raise CannotImport("no citation key: neither the Citation Key field nor a line in Extra")
    parsed = _line(source.item.get("meta", {}).get("parsedDate"))
    year = _YEAR.search(parsed) or _YEAR.search(_line(data.get("date")))
    names = []
    for collection in data.get("collections", ()):
        if (found := zotero.collection(collection)) is not None:
            names.append(_line(found["data"].get("name")))
    return Paper(
        zotero_key=key,
        citekey=citekey,
        item_type=_line(data.get("itemType")),
        title=_line(data.get("title")),
        authors=_authors(data.get("creators", [])),
        year=year[1] if year else "",
        date=_line(data.get("date")),
        doi=_line(data.get("DOI")),
        url=_line(data.get("url")),
        publication=_line(data.get("publicationTitle")),
        abstract=_text(data.get("abstractNote")),
        tags=_tags(data),
        collections=tuple(names),
        zotero_link=f"zotero://select/{_link_path(zotero.library)}/items/{key}",
        attachments=tuple(
            _attachment(zotero.library, a, source.annotations[a["key"]]) for a in source.attachments
        ),
        library=zotero.library,
        library_name=""
        if zotero.library == PERSONAL
        else _line(source.item.get("library", {}).get("name")),
    )


def _link_path(library: str) -> str:
    """How `zotero://` links name a library."""
    return "library" if library == PERSONAL else f"groups/{library.removeprefix('group:')}"


def _attachment(library: str, attachment: dict, annotations: tuple[dict, ...]) -> Attachment:
    data = attachment["data"]
    key = attachment["key"]
    link = f"zotero://open-pdf/{_link_path(library)}/items/{key}"
    return Attachment(
        key=key,
        title=_line(data.get("title")) or _line(data.get("filename")) or key,
        filename=_line(data.get("filename")),
        link=link,
        annotations=tuple(_annotation(key, link, a) for a in annotations),
    )


def _annotation(attachment: str, attachment_link: str, annotation: dict) -> Annotation:
    data = annotation["data"]
    key = annotation["key"]
    kind = _line(data.get("annotationType"))
    color = _line(data.get("annotationColor")).lower()
    link = f"{attachment_link}?"
    if (index := position(annotation).get("pageIndex")) is not None:
        # The link counts the pages of the file from 1, whatever is printed on them.
        link += f"page={int(index) + 1}&"
    return Annotation(
        key=key,
        type=kind,
        kind=_KINDS.get(kind, kind.capitalize() or "Annotation"),
        text=_text(data.get("annotationText")),
        comment=_text(data.get("annotationComment")),
        color=color,
        color_name=_COLORS.get(color, color),
        page=_line(data.get("annotationPageLabel")),
        link=f"{link}annotation={key}",
        tags=_tags(data),
        attachment_key=attachment,
    )


def position(annotation: dict) -> dict:
    """The decoded `annotationPosition`, or an empty dict if there is none to read."""
    try:
        found = json.loads(annotation["data"].get("annotationPosition") or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _authors(creators: list[dict]) -> tuple[str, ...]:
    authors = [c for c in creators if c.get("creatorType") == "author"] or creators
    names = (
        _line(c.get("name") or f"{c.get('firstName', '')} {c.get('lastName', '')}") for c in authors
    )
    return tuple(name for name in names if name)


def _tags(data: dict) -> tuple[str, ...]:
    return tuple(_line(tag.get("tag")) for tag in data.get("tags", ()))


def _text(value: object) -> str:
    """A string from Zotero that can safely be written to a file."""
    text = str(value or "").encode("utf-8", "replace").decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "").strip()


def _line(value: object) -> str:
    """Like `_text`, on one line."""
    return " ".join(_text(value).split())
