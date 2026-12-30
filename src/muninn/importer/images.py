"""Areas and handwriting of a PDF as PNG images.

Zotero gives their positions in PDF user space: points from the bottom left corner of the unrotated
page, whatever its crop box. PDFium renders what a viewer shows (cropped and rotated) and translates
between the two.
"""

import io
from collections.abc import Sequence
from dataclasses import dataclass

import pypdfium2
from PIL import Image, ImageColor, ImageDraw

from muninn.importer.model import position

SCALE = 200 / 72
"""Pixels per point."""
MAX_SIDE = 5000
"""Longest side of a rendered page in pixels, which bounds the memory a huge page takes."""
MARGIN = 12
"""Points of page around handwriting."""

Box = tuple[float, float, float, float]
"""`(left, bottom, right, top)` in PDF points."""


@dataclass(frozen=True)
class Stroke:
    color: str
    width: float
    points: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Area:
    """One image: a selected area, or handwriting that belongs together."""

    keys: tuple[str, ...]
    """The annotations in it, in reading order."""
    page: int
    box: Box | None
    """None if the positions cannot be read."""
    strokes: tuple[Stroke, ...] = ()


def areas(annotations: Sequence[dict]) -> list[Area]:
    """The images the annotations of one PDF need, given them in reading order."""
    found: list[Area] = []
    ink: list[Area] = []
    for annotation in annotations:
        kind = annotation["data"].get("annotationType")
        if kind not in ("image", "ink"):
            continue
        try:
            area = _area(annotation, kind)
        except KeyError, TypeError, ValueError, IndexError:
            area = Area((annotation["key"],), 0, None)
        (ink if kind == "ink" and area.box else found).append(area)
    order = [annotation["key"] for annotation in annotations]
    return sorted(found + _merge(ink, order), key=lambda area: order.index(area.keys[0]))


def _area(annotation: dict, kind: str) -> Area:
    place = position(annotation)
    page = int(place["pageIndex"])
    if kind == "image":
        corners = [(float(x), float(y)) for r in place["rects"] for x, y in (r[:2], r[2:4])]
        return Area((annotation["key"],), page, _bounds(corners, 0))
    color = annotation["data"].get("annotationColor") or "#000000"
    width = float(place.get("width", 1))
    strokes = tuple(
        Stroke(color, width, tuple((float(x), float(y)) for x, y in zip(p[::2], p[1::2])))  # noqa: B905
        for p in place["paths"]
        if len(p) >= 2
    )
    points = [point for stroke in strokes for point in stroke.points]
    return Area((annotation["key"],), page, _bounds(points, MARGIN + width / 2), strokes)


def _bounds(points: list[tuple[float, float]], margin: float) -> Box:
    xs, ys = zip(*points, strict=True)
    return min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin


def _merge(ink: list[Area], order: list[str]) -> list[Area]:
    """Join handwriting on the same page whose surroundings touch."""
    merged: list[Area] = []
    for area in ink:
        # A joined area is larger and may reach further ones.
        while other := next((o for o in merged if _touch(o, area)), None):
            merged.remove(other)
            area = _join(other, area, order)
        merged.append(area)
    return merged


def _touch(a: Area, b: Area) -> bool:
    assert a.box is not None
    assert b.box is not None
    return (
        a.page == b.page
        and a.box[0] <= b.box[2]
        and b.box[0] <= a.box[2]
        and a.box[1] <= b.box[3]
        and b.box[1] <= a.box[3]
    )


def _join(a: Area, b: Area, order: list[str]) -> Area:
    assert a.box is not None
    assert b.box is not None
    box = (
        min(a.box[0], b.box[0]),
        min(a.box[1], b.box[1]),
        max(a.box[2], b.box[2]),
        max(a.box[3], b.box[3]),
    )
    keys = tuple(sorted(a.keys + b.keys, key=order.index))
    return Area(keys, a.page, box, a.strokes + b.strokes)


class Unrenderable(Exception):
    """The image cannot be made. The message goes into the note."""


def render(pdf: bytes, wanted: Sequence[Area]) -> list[bytes | Unrenderable]:
    """The PNG of each area, or why there is none."""
    try:
        document = pypdfium2.PdfDocument(pdf)
    except pypdfium2.PdfiumError:
        return [Unrenderable("the PDF cannot be opened")] * len(wanted)
    pages: dict[int, tuple] = {}
    results: list[bytes | Unrenderable] = []
    try:
        for area in wanted:
            try:
                results.append(_crop(document, pages, area))
            except Unrenderable as error:
                results.append(error)
            except pypdfium2.PdfiumError, ValueError, OverflowError, MemoryError:
                results.append(Unrenderable("the page cannot be rendered"))
    finally:
        document.close()
    return results


def _crop(document: pypdfium2.PdfDocument, pages: dict[int, tuple], area: Area) -> bytes:
    if area.box is None:
        raise Unrenderable("the annotation has no readable position")
    if area.page not in pages:
        if not 0 <= area.page < len(document):
            raise Unrenderable("the PDF has no such page")
        page = document[area.page]
        scale = min(SCALE, MAX_SIDE / max(page.get_size()))
        bitmap = page.render(scale=scale)
        pages[area.page] = (bitmap.to_pil().convert("RGB"), bitmap.get_posconv(page), scale)
    image, converter, scale = pages[area.page]
    left, bottom, right, top = area.box
    x0, y0 = converter.to_bitmap(left, bottom)
    x1, y1 = converter.to_bitmap(right, top)
    box = (
        max(min(x0, x1), 0),
        max(min(y0, y1), 0),
        min(max(x0, x1), image.width),
        min(max(y0, y1), image.height),
    )
    if box[0] >= box[2] or box[1] >= box[3]:
        raise Unrenderable("the area is outside the page")
    cut: Image.Image = image.crop(box)
    draw = ImageDraw.Draw(cut)
    for stroke in area.strokes:
        points = [converter.to_bitmap(x, y) for x, y in stroke.points]
        points = [(x - box[0], y - box[1]) for x, y in points]
        _draw(draw, points, stroke.color, max(1, round(stroke.width * scale)))
    output = io.BytesIO()
    cut.save(output, "PNG")
    return output.getvalue()


def _draw(draw: ImageDraw.ImageDraw, points: list, color: str, width: int) -> None:
    try:
        fill = ImageColor.getrgb(color)
    except ValueError:
        fill = (0, 0, 0)
    if len(points) > 1:
        draw.line(points, fill=fill, width=width, joint="curve")
    radius = width / 2
    for x, y in (points[0], points[-1]):  # round ends; a single point is a dot
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)
