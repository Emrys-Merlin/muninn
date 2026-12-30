"""A fake Zotero library with invented papers, shaped like the web API's answers."""

import json

from muninn.importer.api import FileUnavailable


class FakeZotero:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.collections: dict[str, str] = {}
        self.version = 0
        self.files: dict[str, bytes] = {}
        self.downloads: list[str] = []

    def add(self, key: str, itemType: str, parent: str | None = None, **data: object) -> dict:
        self.version += 1
        data = {"key": key, "itemType": itemType, "tags": [], **data}
        if parent:
            data["parentItem"] = parent
        data.setdefault("dateAdded", f"2026-01-01T00:00:{self.version % 60:02d}Z")
        self.items[key] = {"key": key, "version": self.version, "meta": {}, "data": data}
        return self.items[key]

    def paper(self, key: str = "PAPER001", **data: object) -> dict:
        data = {
            "title": "On the Memory of Ravens",
            "creators": [{"creatorType": "author", "firstName": "Jane", "lastName": "Doe"}],
            "date": "March 2024",
            "DOI": "10.1000/ravens",
            "citationKey": "doe2024ravens",
            "abstractNote": "Ravens remember.",
            **data,
        }
        return self.add(key, "journalArticle", None, **data)

    def pdf(self, key: str, parent: str | None, **data) -> dict:
        data = {
            "title": "Full Text PDF",
            "filename": f"{key}.pdf",
            "contentType": "application/pdf",
            "linkMode": "imported_file",
            **data,
        }
        return self.add(key, "attachment", parent, **data)

    def annotation(
        self, key: str, parent: str, type: str = "highlight", *, page: int = 0, at: int = 0, **data
    ) -> dict:
        position = {"pageIndex": page, **data.pop("position", {"rects": [[0, 0, 10, 10]]})}
        data = {
            "annotationType": type,
            "annotationColor": "#ffd400",
            "annotationPageLabel": str(page + 1),
            "annotationSortIndex": f"{page:05d}|{at:06d}|00000",
            "annotationPosition": json.dumps(position),
            **data,
        }
        if type in ("highlight", "underline"):
            data.setdefault("annotationText", f"text of {key}")
        return self.add(key, "annotation", parent, **data)

    def item(self, key: str) -> dict | None:
        return self.items.get(key)

    def children(self, key: str) -> list[dict]:
        return [o for o in self.items.values() if o["data"].get("parentItem") == key]

    def collection(self, key: str) -> dict | None:
        if key not in self.collections:
            return None
        return {"key": key, "version": 1, "data": {"key": key, "name": self.collections[key]}}

    def download(self, key: str, limit: int) -> bytes:
        self.downloads.append(key)
        if key not in self.files:
            raise FileUnavailable("Zotero storage has no file for this PDF")
        if len(self.files[key]) > limit:
            raise FileUnavailable("the PDF is larger than import.max_pdf_size_mib")
        return self.files[key]
