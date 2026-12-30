"""Figures and handwriting: images cut out of small PDFs made here."""

import io
from pathlib import Path

import pytest
from fake_zotero import FakeZotero
from PIL import Image

from muninn.config import ConfigError, load_config
from muninn.importer import notes
from muninn.importer.images import Area, Unrenderable, areas, render
from muninn.importer.model import read_source
from muninn.importer.notes import build_note, write_note
from muninn.importer.render import Templates
from muninn.runner import RetryableFailure

RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)
# Three squares of 40 points in PDF user space, on a page of 200 x 300.
SQUARES = "1 0 0 rg 20 20 40 40 re f 0 1 0 rg 140 240 40 40 re f 0 0 1 rg 140 20 40 40 re f"


def pdf(*, rotate: int = 0, crop: tuple[int, int, int, int] | None = None) -> bytes:
    """A one-page PDF with the squares."""
    box = f"/CropBox [{' '.join(map(str, crop))}] " if crop else ""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 300] {box}/Rotate {rotate} "
        "/Contents 4 0 R >>",
        f"<< /Length {len(SQUARES)} >>\nstream\n{SQUARES}\nendstream",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets = []
    for number, content in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{content}\nendobj\n".encode())
    start = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    out.write("".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode())
    out.write(f"startxref\n{start}\n%%EOF\n".encode())
    return out.getvalue()


def opened(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


def colors(image: Image.Image) -> set:
    """The colours away from the edges, where pixels blend."""
    inner = image.crop((3, 3, image.width - 3, image.height - 3))
    return {color for _, color in inner.getcolors(100_000) or []}


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("crop", [None, (10, 10, 190, 290)])
def test_area_on_rotated_and_cropped_pages(rotate, crop) -> None:
    wanted = [
        Area(("A",), 0, (20, 20, 60, 60)),
        Area(("B",), 0, (140, 240, 180, 280)),
        Area(("C",), 0, (140, 20, 180, 60)),
    ]
    results = render(pdf(rotate=rotate, crop=crop), wanted)
    for png, color in zip(results, (RED, GREEN, BLUE), strict=True):
        image = opened(png)  # ty: ignore[invalid-argument-type]
        assert colors(image) == {color}
        assert abs(image.width - 40 * 200 / 72) <= 2
        assert abs(image.height - 40 * 200 / 72) <= 2


@pytest.mark.parametrize("rotate", [0, 90])
def test_area_shows_the_page_as_viewed(rotate) -> None:
    """The red square is on the left of the area; rotated by 90 degrees, it is on top."""
    image = opened(render(pdf(rotate=rotate), [Area(("A",), 0, (20, 20, 100, 60))])[0])  # ty: ignore[invalid-argument-type]
    red = (10, image.height // 2) if rotate == 0 else (image.width // 2, 10)
    assert image.getpixel(red) == RED
    assert image.getpixel((image.width - 10, image.height - 10)) == WHITE
    assert (image.width > image.height) == (rotate == 0)


def test_unrenderable() -> None:
    wanted = [Area(("A",), 3, (0, 0, 1, 1)), Area(("B",), 0, (900, 900, 950, 950))]
    assert all(isinstance(r, Unrenderable) for r in render(pdf(), wanted))
    assert isinstance(render(b"not a PDF", wanted[:1])[0], Unrenderable)


def ink(zotero: FakeZotero, key: str, path: list, **data: object) -> dict:
    position = {"width": 4, "paths": [path]}
    return zotero.annotation(key, "PDFMAIN1", "ink", position=position, **data)  # ty: ignore[invalid-argument-type]


def test_close_strokes_become_one_image(zotero) -> None:
    zotero.paper()
    zotero.pdf("PDFMAIN1", "PAPER001")
    found = [
        ink(zotero, "FAR00000", [150, 250, 160, 260]),
        ink(zotero, "NEAR0001", [20, 20, 40, 40]),
        ink(zotero, "NEAR0003", [100, 40, 110, 40]),
        ink(zotero, "NEAR0002", [60, 40, 80, 40]),  # joins the two others
        ink(zotero, "OTHERPAG", [20, 20, 40, 40], page=1),
    ]
    assert [a.keys for a in areas(found)] == [
        ("FAR00000",),
        ("NEAR0001", "NEAR0003", "NEAR0002"),
        ("OTHERPAG",),
    ]


def test_ink_is_drawn_over_the_page(zotero) -> None:
    zotero.paper()
    zotero.pdf("PDFMAIN1", "PAPER001")
    stroke = ink(zotero, "INK00001", [20, 80, 60, 80], annotationColor="#00ff00")
    image = opened(render(pdf(), areas([stroke]))[0])  # ty: ignore[invalid-argument-type]
    # The box is the stroke plus half its width and the margin: (6, 66, 74, 94).
    assert abs(image.width - 68 * 200 / 72) <= 2
    assert image.getpixel((image.width // 2, image.height // 2)) == GREEN
    assert image.getpixel((5, 5)) == WHITE


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    (tmp_path / "vault").mkdir()
    path = tmp_path / "config.toml"
    path.write_text(f'[vault]\npath = "{tmp_path}/vault"\n', encoding="utf-8")
    return load_config({"MUNINN_CONFIG": str(path)})


@pytest.fixture
def illustrated(zotero) -> FakeZotero:
    zotero.paper()
    zotero.pdf("PDFMAIN1", "PAPER001")
    zotero.files["PDFMAIN1"] = pdf()
    zotero.annotation("IMAGE001", "PDFMAIN1", "image", position={"rects": [[20, 20, 60, 60]]})
    ink(zotero, "INK00001", [100, 150, 110, 150], at=1)
    ink(zotero, "INK00002", [115, 150, 120, 150], at=2, annotationComment="underlined twice")
    ink(zotero, "INK00003", [115, 155, 120, 155], at=3)
    zotero.annotation("HIGH0001", "PDFMAIN1", at=4)
    return zotero


def build(config, zotero, clock, **options: bool):
    source = read_source(zotero, "PAPER001")
    return build_note(config, Templates(config), zotero, clock, source, **options)


NAME = "2026-01-31T12-00-00_doe2024ravens"


def test_images_are_embedded_in_reading_order(config, illustrated, clock) -> None:
    note = build(config, illustrated, clock)
    write_note(config, note)

    folder = f"Assets/zotero/{NAME}"
    assert sorted(note.images) == [f"{folder}/IMAGE001.png", f"{folder}/INK00001.png"]
    for path, content in note.images.items():
        assert (config.vault.path / path).read_bytes() == content
    assert illustrated.downloads == ["PDFMAIN1"]
    body = note.content.decode()
    order = [
        body.index(text)
        for text in (
            f"![[{folder}/IMAGE001.png]]",
            f"![[{folder}/INK00001.png]]",
            "underlined twice",
            "text of HIGH0001",
        )
    ]
    assert order == sorted(order)
    assert "annotation=INK00002" in body
    assert "annotation=INK00003" not in body  # in the image of INK00001, nothing to add


@pytest.mark.parametrize("why", ["missing", "linked", "large", "broken"])
def test_note_without_the_pdf_has_a_hint(config, illustrated, clock, why) -> None:
    if why == "missing":
        del illustrated.files["PDFMAIN1"]
    elif why == "linked":
        illustrated.items["PDFMAIN1"]["data"]["linkMode"] = "linked_file"
    elif why == "large":
        illustrated.files["PDFMAIN1"] = pdf() + b" " * (101 * 1024 * 1024)
    else:
        illustrated.files["PDFMAIN1"] = b"PK not a PDF"
    note = build(config, illustrated, clock)
    body = note.content.decode()
    assert note.images == {}
    assert body.count("> [!warning] Image missing") == 2
    assert "![[" not in body
    assert "text of HIGH0001" in body


def test_dry_run_downloads_nothing(config, illustrated, clock) -> None:
    note = build(config, illustrated, clock, fetch_files=False)
    assert f"![[Assets/zotero/{NAME}/IMAGE001.png]]" in note.content.decode()
    assert note.images == {}
    assert illustrated.downloads == []


def test_network_trouble_is_not_a_missing_image(config, illustrated, clock, monkeypatch) -> None:
    def fail(key: str, limit: int) -> bytes:
        raise RetryableFailure("offline")

    monkeypatch.setattr(illustrated, "download", fail)
    with pytest.raises(RetryableFailure):
        build(config, illustrated, clock)


class Killed(BaseException):
    pass


@pytest.mark.parametrize("survive", [0, 1, 2])
def test_interrupted_import_leaves_no_note_and_a_repeat_succeeds(
    config, illustrated, clock, monkeypatch, survive
) -> None:
    """Killed before the first image, between the images, or before the note."""
    real, written = notes.atomic_create, []

    def dying(path: Path, data: bytes) -> None:
        if len(written) == survive:
            raise Killed
        written.append(path)
        real(path, data)

    monkeypatch.setattr(notes, "atomic_create", dying)
    with pytest.raises(Killed):
        write_note(config, build(config, illustrated, clock))
    assert list(config.vault.path.rglob("*.md")) == []

    monkeypatch.setattr(notes, "atomic_create", real)
    note = build(config, illustrated, clock)
    write_note(config, note)
    assert (config.vault.path / note.path).exists()
    assert len(list(config.vault.path.rglob("*.png"))) == 2


def test_other_content_at_an_image_path_is_kept(config, illustrated, clock) -> None:
    path = config.vault.path / f"Assets/zotero/{NAME}/IMAGE001.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"mine")
    note = build(config, illustrated, clock)
    write_note(config, note)
    assert path.read_bytes() == b"mine"
    assert f"{NAME}/IMAGE001-2.png]]" in note.content.decode()


@pytest.mark.parametrize("folder", ["../x", ".assets", "a[1]", ""])
def test_bad_image_folder(tmp_path, folder) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'[import]\nimage_folder = "{folder}"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="image_folder"):
        load_config({"MUNINN_CONFIG": str(path)})
