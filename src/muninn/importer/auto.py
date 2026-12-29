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
from muninn.config.zotero import PERSONAL
from muninn.importer import CannotImport, PathTaken
from muninn.importer.api import Zotero, ZoteroError
from muninn.importer.model import Source, read_source
from muninn.importer.notes import build_note, check_vault, target, write_note
from muninn.importer.render import Templates
from muninn.importer.store import Record, Store, Watched
from muninn.runner import NeedsPerson, RetryableFailure

log = logging.getLogger(__name__)

ATTEMPTS = 3
"""Tries to remove a tag from an item that keeps changing."""


def state_id(library: str, key: str) -> str:
    """How the records name an item. Keys are only unique within a library; the personal one has
    no prefix, as before there were others."""
    return key if library == PERSONAL else f"{library}/{key}"


def _split(item_id: str) -> tuple[str, str]:
    library, _, key = item_id.rpartition("/")
    return library or PERSONAL, key


@dataclass
class Tagged:
    """An item to import, found through the tag on it or on something under it."""

    zotero: Zotero
    """Its library."""
    item: dict
    carriers: set[str] = field(default_factory=set)
    """The keys that have the tag."""


@dataclass
class Reach:
    """What the libraries of one round gave."""

    libraries: dict[str, Zotero] = field(default_factory=dict)
    """Those that could be asked."""
    tagged: dict[str, Tagged] = field(default_factory=dict)
    unusable: list[str] = field(default_factory=list)
    """Why the others cannot be used until a person acts."""
    failure: RetryableFailure | None = None


class AutoImport:
    def __init__(
        self, config: Config, templates: Templates, zotero: Zotero, clock: Clock, store: Store
    ) -> None:
        self.config = config
        self.templates = templates
        self.zotero = zotero
        self.clock = clock
        self.store = store
        self._written: set[str] = set()
        """The notes written in this round."""

    def round(self) -> list[str] | None:
        check_vault(self.config)
        self._written.clear()
        reach = self._reach()
        libraries, tagged = reach.libraries, reach.tagged
        # Records of a library that cannot be reached wait for it.
        pending = {
            record.item: record
            for record in self.store.pending()
            if _split(record.item)[0] in libraries
        }
        several = len(self.config.import_.libraries) > 1
        problems = list(reach.unusable)
        failure = reach.failure
        for item_id in dict.fromkeys([*pending, *tagged]):
            if self.clock.stopped:
                return None
            found = tagged.get(item_id)
            record = pending.get(item_id)
            title = record.title if record else _title(found.item) if found else item_id
            try:
                if record and self._resume(libraries[_split(item_id)[0]], record, found):
                    continue
                if found and (problem := self._attempt(item_id, found)):
                    problems.append(f"{title} ({item_id}): {problem}")
            except RetryableFailure as error:
                failure = failure or error
            except Exception as error:
                # With one library, what needs a person stops the job; with more, only this item.
                if isinstance(error, NeedsPerson) and not several:
                    raise
                if not isinstance(error, CannotImport | NeedsPerson):
                    log.warning("cannot import %s", item_id, exc_info=True)
                problems.append(f"{title} ({item_id}): {error}")
        self.store.keep_watching(tagged, lambda item_id: _split(item_id)[0] in libraries)
        if failure:
            raise failure
        return problems

    def _reach(self) -> Reach:
        """Ask each library for its tagged items; one that fails does not stop the others."""
        reach = Reach()
        several = len(self.config.import_.libraries) > 1
        for name in self.config.import_.libraries:
            zotero = self.zotero.for_library(name)
            try:
                # Without write access the tag would stay, so nothing is imported.
                zotero.check_write()
                reach.tagged |= self._tagged(zotero)
            except (NeedsPerson, ZoteroError) as error:
                reach.unusable.append(f"library {name}: {error}" if several else str(error))
            except RetryableFailure as error:
                reach.failure = reach.failure or error
            else:
                reach.libraries[name] = zotero
        if not reach.libraries:
            if reach.failure:
                raise reach.failure
            raise NeedsPerson("; ".join(reach.unusable))
        return reach

    def _tagged(self, zotero: Zotero) -> dict[str, Tagged]:
        """The tagged items of a library, by the record name of the paper they belong to."""
        tag = self.config.import_.tag
        found: dict[str, Tagged] = {}
        for carrier in zotero.tagged(tag):
            # The server's search ignores case; removing the tag does not.
            if not any(t.get("tag") == tag for t in carrier["data"].get("tags", ())):
                continue
            item = carrier
            for _ in range(3):  # annotation, attachment, item
                parent = item["data"].get("parentItem")
                if not parent or (above := zotero.item(parent)) is None:
                    break
                item = above
            item_id = state_id(zotero.library, item["key"])
            found.setdefault(item_id, Tagged(zotero, item)).carriers.add(carrier["key"])
        return found

    def _resume(self, zotero: Zotero, record: Record, found: Tagged | None) -> bool:
        """Finish an interrupted import. False if it has to start over."""
        if record.stage == "writing":
            if not self._note_exists(record):
                self.store.drop(record)
                return False
            self.store.written(record)
        self._finish(zotero, record, found.carriers if found else set())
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
        if not front:
            return False
        library, key = _split(record.item)
        named = _property(front[1], "zotero-library")
        return _property(front[1], "zotero-key") == key and named in (None, library)

    def _attempt(self, item_id: str, found: Tagged) -> str:
        """Import the item once it is quiet. Returns the problem to report meanwhile."""
        watched = self.store.watched(item_id)
        try:
            source = self._read(found)
            signature = _signature(source)
            now = self.clock.now()
            if watched is None or watched.signature != signature:
                problem = watched.problem if watched else ""
                self.store.watch(item_id, Watched(signature, now, problem))
                return problem
            if (now - watched.since).total_seconds() < self.config.import_.interval:
                return watched.problem
            self._import(item_id, source, found)
        except PathTaken as error:
            # Taken by another library's copy just now: the next round has a later time.
            if error.path not in self._written:
                self._remember(item_id, error)
                raise
        except CannotImport as error:
            self._remember(item_id, error)
            raise
        return ""

    def _remember(self, item_id: str, error: CannotImport) -> None:
        if watched := self.store.watched(item_id):
            self.store.watch(item_id, replace(watched, problem=str(error)))

    def _read(self, found: Tagged) -> Source:
        item = found.item
        kind = item["data"].get("itemType")
        if kind in ("attachment", "note", "annotation"):
            what = "a file" if kind == "attachment" else f"a {kind}"
            raise CannotImport(f"{what} without a parent item; create a parent item in Zotero")
        return read_source(found.zotero, item["key"])

    def _import(self, item_id: str, source: Source, found: Tagged) -> None:
        note = build_note(self.config, self.templates, found.zotero, self.clock, source)
        records: list[Record] = []

        def record_intent() -> None:
            records.append(
                self.store.begin(
                    item_id,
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
        self._written.add(note.path)
        log.info("imported %s into %s", item_id, note.path)
        self._finish(found.zotero, records[0], found.carriers)

    def _finish(self, zotero: Zotero, record: Record, carriers: set[str]) -> None:
        """Remove the tag and close the record."""
        for key in sorted({*record.carriers, *carriers}):
            _remove_tag(zotero, key, self.config.import_.tag, lambda: self.clock.stopped)
        self.store.done(record)
        self.store.unwatch(record.item)


def _property(front: bytes, name: str) -> str | None:
    """The value of a one-line property, without quotes; None if it is not there."""
    line = re.search(rb"^" + name.encode() + rb""":[ \t]*["']?(.*?)["']?[ \t\r]*$""", front, re.M)
    return line[1].decode("utf-8", "replace") if line else None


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
