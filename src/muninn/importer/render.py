"""Turning a `Paper` into the text and the file name of a note."""

import json
import re
from dataclasses import fields
from datetime import datetime
from pathlib import Path

from jinja2 import StrictUndefined, Template, TemplateError
from jinja2.sandbox import ImmutableSandboxedEnvironment

from muninn.config import Config, ConfigError
from muninn.importer import CannotImport
from muninn.importer.model import Annotation, Attachment, Paper

DEFAULT_TEMPLATE = Path(__file__).with_name("default_note.md.j2")
# Characters that file systems, Obsidian or its links do not take.
_INVALID = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|#^\[\]]')
# Left unescaped by JSON, but line breaks or unprintable to YAML.
_UNPRINTABLE = re.compile(r"[\x7f-\x9f\u2028\u2029\ud800-\udfff\ufeff\ufffe\uffff]")
_MAX_NAME_BYTES = 200


def yaml_value(value: object) -> str:
    """A string or list as a YAML value on one line (JSON is YAML)."""
    text = json.dumps(value, ensure_ascii=False)
    return _UNPRINTABLE.sub(lambda match: f"\\u{ord(match[0]):04x}", text)


def quote(text: str) -> str:
    """Every line as part of one Markdown block quote."""
    return "\n".join(f"> {line}".rstrip() for line in str(text).split("\n"))


def obsidian_tag(tag: str) -> str:
    """A Zotero tag in the characters Obsidian allows in tags; empty if nothing fits."""
    tag = re.sub(r"[^\w/-]+", "-", str(tag)).strip("-/")
    return "" if tag.isdigit() else tag


class Templates:
    """The note and file name templates of a config, compiled."""

    def __init__(self, config: Config) -> None:
        environment = ImmutableSandboxedEnvironment(
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=True,
        )
        environment.filters |= {"yaml": yaml_value, "quote": quote, "obsidian_tag": obsidian_tag}
        settings = config.import_
        if settings.template is None:
            path, label = DEFAULT_TEMPLATE, "the built-in template"
        else:
            path = config.path.parent / settings.template
            label = f"import.template ({path})"
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            reason = getattr(error, "strerror", None) or "not UTF-8 text"
            raise ConfigError(f"{label}: cannot read it: {reason}") from None
        self._note = _compile(environment, label, source)
        self._name = _compile(environment, "import.name", settings.name)

    def note(self, paper: Paper, now: datetime) -> str:
        return _render(self._note, "the note template", paper, now).rstrip() + "\n"

    def name(self, paper: Paper, now: datetime) -> str:
        """The file name of the note, without `.md`."""
        name = _INVALID.sub("-", _render(self._name, "import.name", paper, now))
        name = name.strip().lstrip(".")
        name = name.encode("utf-8")[:_MAX_NAME_BYTES].decode("utf-8", "ignore").rstrip(". ")
        if not name:
            raise CannotImport("import.name gives an empty file name")
        return name


def _compile(environment: ImmutableSandboxedEnvironment, label: str, source: str) -> Template:
    try:
        return environment.from_string(source)
    except TemplateError as error:
        line = getattr(error, "lineno", None)
        where = f", line {line}" if line else ""
        raise ConfigError(f"{label}{where}: {error.message}") from None


def _render(template: Template, label: str, paper: Paper, now: datetime) -> str:
    context = {field.name: getattr(paper, field.name) for field in fields(paper)}
    try:
        return template.render(
            context,
            annotations=paper.annotations,
            now=now,
            imported=now.strftime("%Y-%m-%dT%H:%M:%S"),
        )
    except Exception as error:  # noqa: BLE001 - a template can raise anything
        raise CannotImport(f"{label} failed: {error}") from None


def check_templates(config: Config) -> None:
    """Compile the templates and try them on made-up papers. Raises `ConfigError`."""
    templates = Templates(config)
    now = datetime.fromisoformat("2026-01-31T12:00:00+00:00")
    for paper in _samples():
        try:
            templates.name(paper, now)
            templates.note(paper, now)
        except CannotImport as error:
            raise ConfigError(str(error)) from None


def _samples() -> tuple[Paper, Paper]:
    """A paper with everything and one with as little as an item can have."""
    link = "zotero://open-pdf/library/items/SAMPLEAT?page=1&annotation=SAMPLEAN"
    annotation = Annotation(
        key="SAMPLEAN",
        type="highlight",
        kind="Highlight",
        text="text",
        comment="comment",
        color="#ffd400",
        color_name="yellow",
        page="1",
        link=link,
        tags=("tag",),
        attachment_key="SAMPLEAT",
    )
    attachment = Attachment(
        "SAMPLEAT",
        "PDF",
        "paper.pdf",
        "zotero://open-pdf/library/items/SAMPLEAT",
        (annotation,),
    )
    full = Paper(
        zotero_key="SAMPLEIT",
        citekey="doe2024",
        item_type="journalArticle",
        title="A title",
        authors=("Jane Doe",),
        year="2024",
        date="2024-01-01",
        doi="10.1000/1",
        url="https://example.com",
        publication="A journal",
        abstract="An abstract.",
        tags=("tag",),
        collections=("A collection",),
        zotero_link="zotero://select/library/items/SAMPLEIT",
        attachments=(attachment,),
    )
    bare = Paper("SAMPLEIT", "doe2024", "document", "", (), "", "", "", "", "", "", (), (), "", ())
    return full, bare
