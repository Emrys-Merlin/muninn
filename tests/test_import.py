"""`muninn import once`: from a Zotero item to a note."""

from pathlib import Path

import pytest
import yaml

from muninn.cli import main
from muninn.commands import importing
from muninn.config import CONFIG_ENV, ConfigError, load_config
from muninn.importer import CannotImport
from muninn.importer.model import read_source
from muninn.importer.notes import build_note, write_note
from muninn.importer.render import Templates, check_templates


@pytest.fixture
def vault(tmp_path) -> Path:
    path = tmp_path / "vault"
    path.mkdir()
    return path


@pytest.fixture
def setup(tmp_path, vault, monkeypatch):
    """Write a config with `settings` added to `[import]`, and load it."""
    monkeypatch.setenv("TZ", "UTC")

    def write(settings: str = ""):
        path = tmp_path / "config.toml"
        path.write_text(
            f'[vault]\npath = "{vault}"\n[state]\nfolder = "{tmp_path}/state"\n'
            f'[status]\nfolder = "{tmp_path}/status"\n[import]\n{settings}\n',
            encoding="utf-8",
        )
        monkeypatch.setenv(CONFIG_ENV, str(path))
        return load_config()

    return write


def note_of(config, zotero, clock, key: str = "PAPER001"):
    return build_note(config, Templates(config), zotero, clock, read_source(zotero, key))


def split(text: str) -> tuple[dict, str]:
    _, front, body = text.split("---\n", 2)
    return yaml.safe_load(front), body


def test_several_pdfs_in_reading_order(setup, zotero, clock) -> None:
    config = setup()
    zotero.collections["COLL0001"] = "Corvids"
    zotero.paper(collections=["COLL0001", "GONE0000"], tags=[{"tag": "memory and time"}])
    zotero.pdf("PDFMAIN1", "PAPER001", title="Article")
    zotero.pdf("PDFSUPP1", "PAPER001", title="Supplement")
    zotero.annotation("ANNSUPP1", "PDFSUPP1", "underline", page=1)
    zotero.annotation("ANNLATE1", "PDFMAIN1", "note", page=4, annotationComment="A thought", at=1)
    zotero.annotation(
        "ANNEARLY",
        "PDFMAIN1",
        page=2,
        annotationText="first line\nsecond line",
        annotationComment="Important",
        annotationPageLabel="xii",
        annotationColor="#5fb236",
    )
    zotero.add("CHILDNOT", "note", "PAPER001", note="<p>a Zotero note</p>")

    note = note_of(config, zotero, clock)

    assert note.path == "Literature Notes/2026-01-31T12-00-00_doe2024ravens.md"
    properties, body = split(note.content.decode())
    assert properties["zotero-key"] == "PAPER001"
    assert properties["citekey"] == "doe2024ravens"
    assert properties["title"] == "On the Memory of Ravens"
    assert properties["authors"] == ["Jane Doe"]
    assert (properties["year"], properties["DOI"]) == ("2024", "10.1000/ravens")
    assert properties["tags"] == ["memory-and-time"]
    assert properties["imported"].isoformat() == "2026-01-31T12:00:00"
    order = [body.index(k) for k in ("Ravens remember.", "ANNEARLY", "ANNLATE1", "ANNSUPP1")]
    assert order == sorted(order)
    assert body.index("### Article") < body.index("### Supplement")
    assert "> first line\n> second line\n\nImportant\n\n*Highlight, p. xii, green*" in body
    assert "A thought\n\n*Note, p. 5, yellow*" in body
    assert "zotero://open-pdf/library/items/PDFMAIN1?page=3&annotation=ANNEARLY" in body
    assert "zotero://open-pdf/library/items/PDFSUPP1?page=2&annotation=ANNSUPP1" in body
    assert "a Zotero note" not in body


@pytest.mark.parametrize("with_pdf", [False, True])
def test_no_pdf_or_no_annotations(setup, zotero, clock, with_pdf) -> None:
    config = setup()
    zotero.paper()
    if with_pdf:
        zotero.pdf("PDFMAIN1", "PAPER001")
    _, body = split(note_of(config, zotero, clock).content.decode())
    assert "## Abstract" in body
    assert "## Annotations" not in body


@pytest.mark.parametrize(
    "title",
    [
        'Ravens: "clever" birds',
        "- [a] {b} # c: d\n---\ne",
        "back\\slash 'single' | > & * ! % @ `",
        "odd \x85 \u2028 \x7f chars",
    ],
)
def test_any_title_gives_valid_properties(setup, zotero, clock, title) -> None:
    config = setup()
    zotero.paper(title=title, creators=[{"creatorType": "author", "name": title}])
    properties, _ = split(note_of(config, zotero, clock).content.decode())
    expected = " ".join(title.split())
    assert properties["title"] == expected
    assert properties["authors"] == [expected]


def test_citation_key_from_extra(setup, zotero, clock) -> None:
    config = setup()
    zotero.paper(citationKey="", extra="arXiv: 1\nCitation Key: doe/2024:x\n")
    note = note_of(config, zotero, clock)
    assert split(note.content.decode())[0]["citekey"] == "doe/2024:x"
    assert note.path.endswith("_doe-2024-x.md")


def test_no_citation_key_is_not_invented(setup, zotero, clock) -> None:
    config = setup()
    zotero.paper(citationKey=None, extra="Citation Key:\n")
    with pytest.raises(CannotImport, match="no citation key"):
        note_of(config, zotero, clock)


@pytest.mark.parametrize(("key", "match"), [("NOSUCH00", "no item"), ("PDFMAIN1", "attachment")])
def test_not_a_paper(setup, zotero, clock, key, match) -> None:
    config = setup()
    zotero.pdf("PDFMAIN1", None)
    with pytest.raises(CannotImport, match=match):
        note_of(config, zotero, clock, key)


def test_existing_file_is_never_replaced(setup, zotero, clock, vault) -> None:
    config = setup('name = "{{ citekey }}"')
    zotero.paper()
    note = note_of(config, zotero, clock)
    write_note(config, note)
    (vault / note.path).write_text("my own words", encoding="utf-8")
    with pytest.raises(CannotImport, match="already exists"):
        write_note(config, note)
    assert (vault / note.path).read_text(encoding="utf-8") == "my own words"
    assert [p.name for p in (vault / "Literature Notes").iterdir()] == ["doe2024ravens.md"]


def test_note_stays_inside_the_vault(setup, zotero, clock, vault, tmp_path) -> None:
    config = setup()
    zotero.paper()
    (tmp_path / "elsewhere").mkdir()
    (vault / "Literature Notes").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(CannotImport, match="outside the vault"):
        write_note(config, note_of(config, zotero, clock))
    assert list((tmp_path / "elsewhere").iterdir()) == []


@pytest.mark.parametrize(
    "settings",
    ['folder = "../x"', 'folder = "/x"', 'folder = ".hidden"', 'folder = ""', 'name = " "'],
)
def test_bad_settings(setup, settings) -> None:
    with pytest.raises(ConfigError, match="import"):
        setup(settings)


def test_custom_template(setup, zotero, clock, tmp_path) -> None:
    (tmp_path / "mine.j2").write_text("{{ title }} {{ now.year }}", encoding="utf-8")
    config = setup('template = "mine.j2"')
    check_templates(config)
    zotero.paper()
    assert note_of(config, zotero, clock).content == b"On the Memory of Ravens 2026\n"


@pytest.mark.parametrize(
    ("template", "match"),
    [
        ("{% if %}", "line 1"),
        ("{{ tilte }}", "tilte"),
        ("{% for a in annotations %}{{ a.colour }}{% endfor %}", "colour"),
        ("{{ authors[0] }}", "note template failed"),
        ("{{ ''.__class__.__mro__ }}", "unsafe"),
    ],
)
def test_check_config_checks_the_template(setup, tmp_path, capsys, template, match) -> None:
    (tmp_path / "mine.j2").write_text(template, encoding="utf-8")
    setup('template = "mine.j2"')
    assert main(["check-config"]) == 1
    assert match in capsys.readouterr().err


@pytest.mark.parametrize("settings", ['template = "missing.j2"', 'name = "{{ nothing }}"'])
def test_check_config_checks_file_and_name(setup, capsys, settings) -> None:
    setup(settings)
    assert main(["check-config"]) == 1
    assert "import" in capsys.readouterr().err


def test_once_and_dry_run(setup, zotero, clock, vault, monkeypatch, capsys, tmp_path) -> None:
    setup()
    zotero.paper()
    monkeypatch.setattr(importing, "client", lambda config, clock: zotero)

    assert main(["import", "once", "PAPER001", "--dry-run"]) == 0
    assert "# On the Memory of Ravens" in capsys.readouterr().out
    assert list(vault.iterdir()) == []
    assert not (tmp_path / "state").exists()

    assert main(["import", "once", "PAPER001"]) == 0
    assert len(list((vault / "Literature Notes").glob("*_doe2024ravens.md"))) == 1
    assert main(["import", "once", "NOSUCH00"]) == 1
    assert "no item NOSUCH00" in capsys.readouterr().err


def test_once_without_a_key(setup, monkeypatch, capsys) -> None:
    setup()
    monkeypatch.delenv("MUNINN_ZOTERO_API_KEY", raising=False)
    monkeypatch.delenv("MUNINN_ZOTERO_API_KEY_FILE", raising=False)
    assert main(["import", "once", "PAPER001"]) == 1
    assert "MUNINN_ZOTERO_API_KEY is not set" in capsys.readouterr().err
