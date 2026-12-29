"""`muninn import`: literature notes from Zotero."""

import argparse
import sys

from muninn.clock import Clock, SystemClock
from muninn.config import Config, load_config
from muninn.config.zotero import (
    API_KEY,
    LIBRARY,
    PERSONAL,
    WEBDAV_PASSWORD,
    WEBDAV_USER,
)
from muninn.importer import CannotImport
from muninn.importer.api import HttpZotero, Zotero, ZoteroError
from muninn.importer.auto import AutoImport
from muninn.importer.model import read_source
from muninn.importer.notes import build_note, write_note
from muninn.importer.render import Templates, check_templates
from muninn.importer.store import Store
from muninn.importer.webdav import WebDav
from muninn.lock import LockHeld
from muninn.runner import JobRunner, NeedsPerson, RetryableFailure


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("import", help="write literature notes from Zotero")
    commands = parser.add_subparsers(metavar="command", required=True)
    once = commands.add_parser("once", help="write the note of one item")
    once.add_argument("item", help="the item's key in Zotero, 8 letters and digits")
    once.add_argument("--dry-run", action="store_true", help="print the note, write nothing")
    once.add_argument(
        "--library", default=PERSONAL, type=_library, help='"user" (default) or "group:<id>"'
    )
    once.set_defaults(run=run_once)
    run = commands.add_parser("run", help="import tagged items until stopped")
    run.set_defaults(run=run_run)


def _library(value: str) -> str:
    if not LIBRARY.fullmatch(value):
        raise argparse.ArgumentTypeError('must be "user" or "group:<id>"')
    return value


def client(config: Config, clock: Clock) -> Zotero:
    values = {name: secret.value for name, secret in config.secrets.items()}
    webdav = None
    if url := config.import_.webdav_url:
        webdav = WebDav(url, values.get(WEBDAV_USER), values.get(WEBDAV_PASSWORD))
    return HttpZotero(values.get(API_KEY), clock, files=webdav)


def run_run(_args: argparse.Namespace) -> int:
    config = load_config()
    check_templates(config)
    runner = JobRunner("import", config)
    store = Store(runner.state_folder / "import.db")
    zotero = client(config, runner.clock)
    auto = AutoImport(config, Templates(config), zotero, runner.clock, store)
    try:
        runner.run(auto.round, config.import_.interval)
    finally:
        store.close()
    return 0


def run_once(args: argparse.Namespace) -> int:
    config = load_config()
    clock = SystemClock()
    templates = Templates(config)
    zotero = client(config, clock).for_library(args.library)
    try:
        if args.dry_run:
            source = read_source(zotero, args.item)
            note = build_note(config, templates, zotero, clock, source, fetch_files=False)
            print(f"would write {note.path}:\n")
            print(note.content.decode("utf-8"), end="")
            return 0
        with JobRunner("import", config, clock).lock():
            note = build_note(config, templates, zotero, clock, read_source(zotero, args.item))
            write_note(config, note)
    except (CannotImport, ZoteroError, NeedsPerson, RetryableFailure, LockHeld, OSError) as error:
        print(
            f"muninn: cannot import {args.item}: {config.redactor()(str(error))}", file=sys.stderr
        )
        return 1
    print(f"wrote {note.path}")
    return 0
