"""The import records in the job's state folder (SQLite).

An import goes `writing` (recorded before the note is created), `written` (the note exists, the tag
may still be there) and `done`. `watched` holds since when a tagged item has not changed. An `item`
is a key of the personal library, or `group:<id>/<key>`.
"""

import json
import sqlite3
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class Record:
    id: int
    item: str
    title: str
    note: str
    """Path of the note, relative to the vault."""
    sha256: str
    carriers: tuple[str, ...]
    """The items that had the trigger tag."""
    stage: str


@dataclass(frozen=True)
class Watched:
    signature: str
    since: datetime
    problem: str
    """Why the last attempt failed, empty if none did."""


class Store:
    def __init__(self, path: Path) -> None:
        # Autocommit: every change is on disk when the call returns.
        self._db = sqlite3.connect(path, autocommit=True)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS imports (id INTEGER PRIMARY KEY, item TEXT, title TEXT,"
            " note TEXT, sha256 TEXT, carriers TEXT, stage TEXT, at TEXT)"
        )
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS watched"
            " (item TEXT PRIMARY KEY, signature TEXT, since TEXT, problem TEXT)"
        )

    def close(self) -> None:
        self._db.close()

    def begin(
        self,
        item: str,
        title: str,
        note: str,
        sha256: str,
        carriers: Collection[str],
        at: datetime,
    ) -> Record:
        stored = json.dumps(sorted(carriers))
        cursor = self._db.execute(
            "INSERT INTO imports (item, title, note, sha256, carriers, stage, at)"
            " VALUES (?, ?, ?, ?, ?, 'writing', ?)",
            (item, title, note, sha256, stored, at.isoformat()),
        )
        assert cursor.lastrowid is not None
        return Record(
            cursor.lastrowid, item, title, note, sha256, tuple(sorted(carriers)), "writing"
        )

    def written(self, record: Record) -> None:
        self._db.execute("UPDATE imports SET stage = 'written' WHERE id = ?", (record.id,))

    def done(self, record: Record) -> None:
        self._db.execute("UPDATE imports SET stage = 'done' WHERE id = ?", (record.id,))

    def drop(self, record: Record) -> None:
        self._db.execute("DELETE FROM imports WHERE id = ?", (record.id,))

    def pending(self) -> list[Record]:
        rows = self._db.execute(
            "SELECT id, item, title, note, sha256, carriers, stage FROM imports"
            " WHERE stage != 'done' ORDER BY id"
        )
        return [Record(*row[:5], tuple(json.loads(row[5])), row[6]) for row in rows]

    def watched(self, item: str) -> Watched | None:
        row = self._db.execute(
            "SELECT signature, since, problem FROM watched WHERE item = ?", (item,)
        ).fetchone()
        return Watched(row[0], datetime.fromisoformat(row[1]), row[2]) if row else None

    def watch(self, item: str, watched: Watched) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO watched VALUES (?, ?, ?, ?)",
            (item, watched.signature, watched.since.isoformat(), watched.problem),
        )

    def unwatch(self, item: str) -> None:
        self._db.execute("DELETE FROM watched WHERE item = ?", (item,))

    def keep_watching(self, items: Collection[str], looked_at: Callable[[str], bool]) -> None:
        """Forget the items that were looked for and are not among these."""
        for (item,) in self._db.execute("SELECT item FROM watched").fetchall():
            if item not in items and looked_at(item):
                self.unwatch(item)
