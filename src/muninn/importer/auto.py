"""The round of `muninn import run`: a note for every tagged item, then the tag comes off.

Safe to kill at any point: the intent is recorded before the note is created, and a record that is
not `done` is finished before anything else happens to its item.
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from muninn.clock import Clock
from muninn.config import Config
from muninn.importer import CannotImport
from muninn.importer.api import Zotero
from muninn.importer.model import Source, read_source
from muninn.importer.notes import build_note, check_vault, target, write_note
from muninn.importer.render import Templates
from muninn.importer.store import Record, Store, Watched
from muninn.runner import NeedsPerson, RetryableFailure

log = logging.getLogger(__name__)

ATTEMPTS = 3
"""Tries to remove a tag from an item that keeps changing."""


@dataclass
class Tagged:
    """An item to import, found through the tag on it or on something under it."""

    item: dict
    carriers: set[str] = field(default_factory=set)
    """The keys that have the tag."""


class AutoImport:
    def __init__(
        self, config: Config, templates: Templates, zotero: Zotero, clock: Clock, store: Store
    ) -> None:
        self.config = config
        self.templates = templates
        self.zotero = zotero
        self.clock = clock
        self.store = store

    def round(self) -> list[str] | None:
        check_vault(self.config)
        # Without write access the tag would stay, so nothing is imported.
        self.zotero.check_write()
        tagged = self._tagged()
        pending = {record.item: record for record in self.store.pending()}
        problems: list[str] = []
        failure: RetryableFailure | None = None
        for key in dict.fromkeys([*pending, *tagged]):
            if self.clock.stopped:
                return None
            found = tagged.get(key)
            record = pending.get(key)
            title = record.title if record else _title(found.item) if found else key
            try:
                if record and self._resume(record, found):
                    continue
                if found and (problem := self._attempt(found)):
                    problems.append(f"{title} ({key}): {problem}")
            except NeedsPerson:
                raise
            except RetryableFailure as error:
                failure = failure or error
            except Exception as error:
                if not isinstance(error, CannotImport):
                    log.warning("cannot import %s", key, exc_info=True)
                problems.append(f"{title} ({key}): {error}")
        self.store.keep_watching(tagged)
        if failure:
            raise failure
        return problems

    def _tagged(self) -> dict[str, Tagged]:
        """The tagged items, by the key of the paper they belong to."""
        tag = self.config.import_.tag
        found: dict[str, Tagged] = {}
        for carrier in self.zotero.tagged(tag):
            # The server's search ignores case; removing the tag does not.
            if not any(t.get("tag") == tag for t in carrier["data"].get("tags", ())):
                continue
            item = carrier
            for _ in range(3):  # annotation, attachment, item
                parent = item["data"].get("parentItem")
                if not parent or (above := self.zotero.item(parent)) is None:
                    break
                item = above
            found.setdefault(item["key"], Tagged(item)).carriers.add(carrier["key"])
        return found

    def _resume(self, record: Record, found: Tagged | None) -> bool:
        """Finish an interrupted import. False if it has to start over."""
        if record.stage == "writing":
            if not self._note_exists(record):
                self.store.drop(record)
                return False
            self.store.written(record)
        self._finish(record, found.carriers if found else set())
        return True

    def _note_exists(self, record: Record) -> bool:
        """Whether the recorded note was created; it may have been edited since."""
        path = target(self.config, record.note)
        if not path.is_file():
            return False
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() == record.sha256:
            return True
        front = re.match(rb"---\n(.*?)\n---", content, re.DOTALL)
        key = re.escape(record.item.encode())
        line = rb"""^zotero-key:\s*["']?""" + key + rb"""["']?\s*$"""
        return bool(front and re.search(line, front[1], re.MULTILINE))

    def _attempt(self, found: Tagged) -> str:
        """Import the item once it is quiet. Returns the problem to report meanwhile."""
        key = found.item["key"]
        watched = self.store.watched(key)
        try:
            source = self._read(found.item)
            signature = _signature(source)
            now = self.clock.now()
            if watched is None or watched.signature != signature:
                problem = watched.problem if watched else ""
                self.store.watch(key, Watched(signature, now, problem))
                return problem
            if (now - watched.since).total_seconds() < self.config.import_.interval:
                return watched.problem
            self._import(source, found)
        except CannotImport as error:
            if watched := self.store.watched(key):
                self.store.watch(key, replace(watched, problem=str(error)))
            raise
        return ""

    def _read(self, item: dict) -> Source:
        kind = item["data"].get("itemType")
        if kind in ("attachment", "note", "annotation"):
            what = "a file" if kind == "attachment" else f"a {kind}"
            raise CannotImport(f"{what} without a parent item; create a parent item in Zotero")
        return read_source(self.zotero, item["key"])

    def _import(self, source: Source, found: Tagged) -> None:
        key = source.item["key"]
        note = build_note(self.config, self.templates, self.zotero, self.clock, source)
        records: list[Record] = []

        def record_intent() -> None:
            records.append(
                self.store.begin(
                    key,
                    _title(source.item),
                    note.path,
                    hashlib.sha256(note.content).hexdigest(),
                    found.carriers,
                    self.clock.now(),
                )
            )

        try:
            write_note(self.config, note, record_intent)
        except CannotImport:
            for record in records:  # the path was taken after all
                self.store.drop(record)
            raise
        self.store.written(records[0])
        log.info("imported %s into %s", key, note.path)
        self._finish(records[0], found.carriers)

    def _finish(self, record: Record, carriers: set[str]) -> None:
        """Remove the tag and close the record."""
        for key in sorted({*record.carriers, *carriers}):
            _remove_tag(self.zotero, key, self.config.import_.tag, lambda: self.clock.stopped)
        self.store.done(record)
        self.store.unwatch(record.item)


def _remove_tag(zotero: Zotero, key: str, tag: str, stopped: Callable[[], bool]) -> None:
    for _ in range(ATTEMPTS):
        item = zotero.item(key)
        if item is None:
            return
        tags = item["data"].get("tags", [])
        kept = [t for t in tags if t.get("tag") != tag]
        if len(kept) == len(tags) or zotero.update_tags(key, kept, item["version"]):
            return
        if stopped():
            break
    raise RetryableFailure(f"could not remove the tag from {key}: the item keeps changing")


def _signature(source: Source) -> str:
    """Changes whenever the item, a PDF or an annotation does."""
    objects = [source.item, *source.attachments]
    objects += [a for annotations in source.annotations.values() for a in annotations]
    return json.dumps(sorted((o["key"], o["version"]) for o in objects))


def _title(item: dict) -> str:
    data = item["data"]
    return " ".join(str(data.get("title") or data.get("filename") or item["key"]).split())
