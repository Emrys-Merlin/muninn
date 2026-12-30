"""`muninn import run`: tagged items become notes, then lose the tag."""

import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from fake_zotero import FakeZotero

from muninn.clock import Clock
from muninn.commands import importing
from muninn.config import CONFIG_ENV, Config, ConfigError, load_config
from muninn.importer import notes
from muninn.importer.auto import AutoImport
from muninn.importer.render import Templates
from muninn.importer.store import Store
from muninn.runner import JobRunner, NeedsPerson, RetryableFailure
from muninn.status import read_status

TAG = {"tag": "to-obsidian"}
OTHER = {"tag": "birds", "type": 1}


@pytest.fixture
def vault(tmp_path) -> Path:
    path = tmp_path / "vault"
    path.mkdir()
    return path


@pytest.fixture
def setup(tmp_path, vault, monkeypatch) -> Callable[..., Config]:
    monkeypatch.setenv("TZ", "UTC")

    def write(settings: str = "") -> Config:
        path = tmp_path / "config.toml"
        path.write_text(
            f'[vault]\npath = "{vault}"\n[state]\nfolder = "{tmp_path}/state"\n'
            f'[status]\nfolder = "{tmp_path}/status"\njobs = ["import"]\n[import]\n{settings}\n',
            encoding="utf-8",
        )
        monkeypatch.setenv(CONFIG_ENV, str(path))
        return load_config()

    return write


def start(config: Config, zotero: FakeZotero, clock: Clock) -> AutoImport:
    """A freshly started job over the state on disk."""
    state = config.state.job_folder("import")
    state.mkdir(parents=True, exist_ok=True)
    return AutoImport(config, Templates(config), zotero, clock, Store(state / "import.db"))


def rounds(job: AutoImport, clock, count: int = 2) -> list[str] | None:
    result: list[str] | None = []
    for _ in range(count):
        result = job.round()
        clock.advance(60)
    return result


def written(vault: Path) -> list[Path]:
    return sorted(vault.rglob("*.md"))


def tags(zotero: FakeZotero, key: str) -> list[dict]:
    return zotero.items[key]["data"]["tags"]


def test_waits_until_the_item_is_quiet(setup, zotero, clock, vault) -> None:
    job = start(setup(), zotero, clock)
    zotero.paper(tags=[TAG, OTHER])
    zotero.pdf("PDFMAIN1", "PAPER001")

    assert job.round() == []
    clock.advance(30)
    assert job.round() == []
    zotero.annotation("LATE0001", "PDFMAIN1")  # a device is still uploading
    clock.advance(30)
    assert job.round() == []
    clock.advance(59)
    assert job.round() == []
    assert written(vault) == []

    clock.advance(1)
    assert job.round() == []
    [note] = written(vault)
    assert "text of LATE0001" in note.read_text(encoding="utf-8")
    assert 'tags: ["birds"]' in note.read_text(encoding="utf-8")
    assert tags(zotero, "PAPER001") == [OTHER]


def test_one_failing_item_does_not_stop_the_others(setup, zotero, clock, vault) -> None:
    job = start(setup(), zotero, clock)
    zotero.paper("BADPAPER", title="No key yet", citationKey="", tags=[TAG])
    zotero.paper("GOODPAPE", tags=[TAG])

    problems = rounds(job, clock)
    assert problems is not None
    [problem] = problems
    assert problem.startswith("No key yet (BADPAPER): no citation key")
    assert len(written(vault)) == 1
    assert tags(zotero, "BADPAPER") == [TAG]
    assert tags(zotero, "GOODPAPE") == []

    # Fixed in Zotero: the problem stays listed until the import works.
    zotero.change("BADPAPER", citationKey="doe2024keys")
    assert job.round() == [problem]
    clock.advance(60)
    assert job.round() == []
    assert len(written(vault)) == 2
    assert tags(zotero, "BADPAPER") == []


@pytest.mark.parametrize("carrier", ["PDFMAIN1", "NOTE0001"])
def test_tag_below_the_item_counts_for_it(setup, zotero, clock, vault, carrier) -> None:
    job = start(setup(), zotero, clock)
    zotero.paper()
    zotero.pdf("PDFMAIN1", "PAPER001")
    zotero.annotation("NOTE0001", "PDFMAIN1", "note", annotationComment="here")
    zotero.change(carrier, tags=[TAG, OTHER])

    assert rounds(job, clock) == []
    assert len(written(vault)) == 1
    assert tags(zotero, carrier) == [OTHER]


def test_file_without_a_parent(setup, zotero, clock, vault) -> None:
    job = start(setup(), zotero, clock)
    zotero.pdf("LONEPDF1", None, title="scan.pdf", tags=[TAG])
    problems = rounds(job, clock, 1)
    assert problems == [
        "scan.pdf (LONEPDF1): a file without a parent item; create a parent item in Zotero"
    ]
    assert written(vault) == []


def test_other_spelling_of_the_tag_is_ignored(setup, zotero, clock, vault) -> None:
    job = start(setup(), zotero, clock)
    zotero.paper(tags=[{"tag": "To-Obsidian"}])
    assert rounds(job, clock, 3) == []
    assert written(vault) == []


def test_tagged_again_gives_a_new_note(setup, zotero, clock, vault) -> None:
    job = start(setup(), zotero, clock)
    zotero.paper(tags=[TAG])
    rounds(job, clock)
    zotero.change("PAPER001", tags=[TAG])
    rounds(job, clock, 1)
    assert len(written(vault)) == 1  # the quiet time applies again
    rounds(job, clock, 1)
    assert len(written(vault)) == 2
    assert tags(zotero, "PAPER001") == []


def test_tagged_again_with_a_fixed_name_keeps_the_first_note(setup, zotero, clock, vault) -> None:
    job = start(setup('name = "{{ citekey }}"'), zotero, clock)
    zotero.paper(tags=[TAG])
    rounds(job, clock)
    [note] = written(vault)
    note.write_text("my own words", encoding="utf-8")
    zotero.change("PAPER001", tags=[TAG])
    problems = rounds(job, clock)
    assert problems is not None
    assert "already exists" in problems[0]
    assert note.read_text(encoding="utf-8") == "my own words"
    assert tags(zotero, "PAPER001") == [TAG]


def test_taken_path_is_noticed_before_the_download(setup, zotero, clock) -> None:
    config = setup('name = "{{ citekey }}"')
    zotero.paper(tags=[TAG])
    zotero.pdf("PDFMAIN1", "PAPER001")
    zotero.annotation("IMAGE001", "PDFMAIN1", "image")
    (config.vault.path / "Literature Notes").mkdir()
    (config.vault.path / "Literature Notes/doe2024ravens.md").write_text("mine", encoding="utf-8")
    assert rounds(start(config, zotero, clock), clock, 3)
    assert zotero.downloads == []


def test_version_conflict_reads_again(setup, zotero, clock, monkeypatch) -> None:
    job = start(setup(), zotero, clock)
    zotero.paper(tags=[TAG])
    real = zotero.update_tags

    def edited_meanwhile(key: str, new: list[dict], version: int) -> bool:
        monkeypatch.setattr(zotero, "update_tags", real)
        zotero.change(key, tags=[TAG, OTHER])
        return real(key, new, version)

    monkeypatch.setattr(zotero, "update_tags", edited_meanwhile)
    assert rounds(job, clock) == []
    assert tags(zotero, "PAPER001") == [OTHER]


def test_failed_tag_removal_is_all_the_next_round_does(
    setup, zotero, clock, vault, monkeypatch
) -> None:
    job = start(setup(), zotero, clock)
    zotero.paper("PAPER001", tags=[TAG])
    zotero.paper("PAPER002", citationKey="roe2024", tags=[TAG])
    real = zotero.update_tags

    def offline_for_one(key: str, new: list[dict], version: int) -> bool:
        if key == "PAPER001":
            raise RetryableFailure("offline")
        return real(key, new, version)

    monkeypatch.setattr(zotero, "update_tags", offline_for_one)
    job.round()
    clock.advance(60)
    with pytest.raises(RetryableFailure):
        job.round()
    assert len(written(vault)) == 2
    assert tags(zotero, "PAPER002") == []

    monkeypatch.setattr(zotero, "update_tags", real)
    zotero.change("PAPER001", title="Edited since")
    assert job.round() == []
    assert len(written(vault)) == 2
    assert tags(zotero, "PAPER001") == []


class Killed(BaseException):
    pass


def kill(monkeypatch, owner: object, name: str, when: str) -> None:
    """Die just before or just after the next call of `owner.name`."""
    real = getattr(owner, name)

    def dying(*args: object, **kwargs: object) -> None:
        if when == "after":
            real(*args, **kwargs)
        raise Killed

    monkeypatch.setattr(owner, name, dying)


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize(
    "step", ["begin", "atomic_create", "written", "update_tags", "done", "unwatch"]
)
def test_killed_at_any_step_gives_exactly_one_note(
    setup, zotero, clock, vault, monkeypatch, step, when
) -> None:
    config = setup()
    zotero.paper(tags=[TAG, OTHER])
    zotero.pdf("PDFMAIN1", "PAPER001", tags=[TAG])
    job = start(config, zotero, clock)
    job.round()
    clock.advance(60)

    owners = {"atomic_create": notes, "update_tags": zotero}
    with monkeypatch.context() as patch:
        kill(patch, owners.get(step, job.store), step, when)
        with pytest.raises(Killed):
            job.round()

    assert rounds(start(config, zotero, clock), clock, 4) == []
    assert len(written(vault)) == 1
    assert tags(zotero, "PAPER001") == [OTHER]
    assert tags(zotero, "PDFMAIN1") == []
    assert job.store.pending() == []


def test_note_edited_before_the_restart_counts_as_written(
    setup, zotero, clock, vault, monkeypatch
) -> None:
    config = setup()
    zotero.paper(tags=[TAG])
    job = start(config, zotero, clock)
    job.round()
    clock.advance(60)
    with monkeypatch.context() as patch:
        kill(patch, job.store, "written", "before")
        with pytest.raises(Killed):
            job.round()
    [note] = written(vault)
    text = note.read_text(encoding="utf-8")
    note.write_text(re.sub("Ravens remember.", "Do they?", text), encoding="utf-8")

    rounds(start(config, zotero, clock), clock)
    assert written(vault) == [note]
    assert tags(zotero, "PAPER001") == []


def test_needs_a_person(setup, zotero, clock, vault) -> None:
    job = start(setup(), zotero, clock)
    zotero.writable = False
    zotero.paper(tags=[TAG])
    with pytest.raises(NeedsPerson, match="write access"):
        job.round()
    zotero.writable = True
    vault.rmdir()
    with pytest.raises(NeedsPerson, match="vault"):
        job.round()
    assert not vault.exists()


def test_stop_ends_the_round(setup, zotero, clock) -> None:
    job = start(setup(), zotero, clock)
    zotero.paper(tags=[TAG])
    clock.stop()
    assert job.round() is None


def test_problems_reach_the_status_file(setup, zotero, clock) -> None:
    config = setup()
    zotero.paper(citationKey="", tags=[TAG])
    runner = JobRunner("import", config, clock)
    job = start(config, zotero, clock)
    runner.once(job.round)
    clock.advance(60)
    runner.once(job.round)
    status = read_status(config.status.folder, "import")
    assert status is not None
    assert "On the Memory of Ravens (PAPER001): no citation key" in status.problems[0]


def test_run_command(setup, zotero, clock, vault, monkeypatch) -> None:
    setup("interval = 5")
    zotero.paper(tags=[TAG])
    monkeypatch.setattr(importing, "client", lambda config, clock: zotero)
    started = []

    def run(self: JobRunner, round_, interval: float) -> None:
        started.append((self.job, interval))
        round_()

    monkeypatch.setattr(JobRunner, "run", run)
    assert importing.run_run(None) == 0  # ty: ignore[invalid-argument-type]
    assert started == [("import", 5)]


@pytest.mark.parametrize("settings", ['tag = ""', 'tag = "a || b"', "interval = 0"])
def test_bad_settings(setup, settings) -> None:
    with pytest.raises(ConfigError, match="import"):
        setup(settings)


BOTH = 'libraries = ["user", "group:77"]'


def test_same_key_in_two_libraries_is_imported_independently(setup, zotero, clock, vault) -> None:
    job = start(setup(BOTH), zotero, clock)
    group = zotero.for_library("group:77")
    zotero.paper(tags=[TAG])
    group.paper(tags=[TAG], title="The group's copy", citationKey="group2024")
    group.pdf("PDFMAIN1", "PAPER001")
    group.annotation("ANNOT001", "PDFMAIN1")
    group.items["PAPER001"]["library"] = {"type": "group", "id": 77, "name": "Corvid lab"}

    assert rounds(job, clock) == []

    theirs, mine = sorted(written(vault), key=lambda p: "group2024" not in p.name)
    assert 'zotero-library: "user"' in mine.read_text(encoding="utf-8")
    text = theirs.read_text(encoding="utf-8")
    assert 'zotero-library: "group:77"' in text
    assert "zotero://select/groups/77/items/PAPER001" in text
    assert "zotero://open-pdf/groups/77/items/PDFMAIN1?page=1&annotation=ANNOT001" in text
    assert tags(zotero, "PAPER001") == tags(group, "PAPER001") == []


def test_same_note_name_in_two_libraries_waits_a_round(setup, zotero, clock, vault) -> None:
    job = start(setup(BOTH), zotero, clock)
    zotero.paper(tags=[TAG])
    zotero.for_library("group:77").paper(tags=[TAG])
    assert rounds(job, clock) == []
    assert len(written(vault)) == 1
    assert rounds(job, clock, 1) == []
    assert len(written(vault)) == 2


def test_personal_library_only_by_default(setup, zotero, clock, vault) -> None:
    job = start(setup(), zotero, clock)
    zotero.for_library("group:77").paper(tags=[TAG])
    assert rounds(job, clock) == []
    assert written(vault) == []


def test_library_without_access_does_not_stop_the_others(setup, zotero, clock, vault) -> None:
    job = start(setup(BOTH), zotero, clock)
    zotero.paper(tags=[TAG])
    zotero.for_library("group:77").writable = False
    assert rounds(job, clock) == [
        "library group:77: the Zotero API key has no write access to the library"
    ]
    assert len(written(vault)) == 1
    zotero.writable = False
    with pytest.raises(NeedsPerson, match=r"library user.*library group:77"):
        job.round()


def test_item_that_needs_a_person_does_not_stop_the_others(
    setup, zotero, clock, vault, monkeypatch
) -> None:
    job = start(setup(BOTH), zotero, clock)
    group = zotero.for_library("group:77")
    zotero.paper(tags=[TAG])
    group.paper(tags=[TAG], citationKey="group2024")

    def refused(*args: object) -> bool:
        raise NeedsPerson("Zotero rejected the API key (403)")

    monkeypatch.setattr(group, "update_tags", refused)
    problems = rounds(job, clock)
    assert problems is not None
    assert "(group:77/PAPER001): Zotero rejected" in problems[0]
    assert tags(zotero, "PAPER001") == []


def test_unreachable_library_keeps_its_record(setup, zotero, clock, vault, monkeypatch) -> None:
    config = setup(BOTH)
    group = zotero.for_library("group:77")
    group.paper(tags=[TAG])
    job = start(config, zotero, clock)
    job.round()
    clock.advance(60)
    with monkeypatch.context() as patch:
        kill(patch, job.store, "written", "before")
        with pytest.raises(Killed):
            job.round()
    group.writable = False
    rounds(start(config, zotero, clock), clock)
    assert len(job.store.pending()) == 1
    group.writable = True
    assert rounds(start(config, zotero, clock), clock) == []
    assert len(written(vault)) == 1
    assert tags(group, "PAPER001") == []


def test_state_of_an_earlier_version_keeps_working(setup, zotero, clock, vault) -> None:
    """The database as the first version of `import run` left it, a tag still to be removed."""
    config = setup(BOTH)
    zotero.paper(tags=[TAG])
    state = config.state.job_folder("import")
    state.mkdir(parents=True)
    old = sqlite3.connect(state / "import.db", autocommit=True)
    old.execute(
        "CREATE TABLE imports (id INTEGER PRIMARY KEY, item TEXT, title TEXT,"
        " note TEXT, sha256 TEXT, carriers TEXT, stage TEXT, at TEXT)"
    )
    old.execute(
        "CREATE TABLE watched (item TEXT PRIMARY KEY, signature TEXT, since TEXT, problem TEXT)"
    )
    old.execute(
        "INSERT INTO imports VALUES (1, 'PAPER001', 't', 'x.md', 'h', '[\"PAPER001\"]',"
        " 'written', '2026-01-01T00:00:00+00:00')"
    )
    old.close()
    assert rounds(start(config, zotero, clock), clock) == []
    assert written(vault) == []
    assert tags(zotero, "PAPER001") == []


@pytest.mark.parametrize(
    "value", ["[]", '["group:x"]', '["user", "user"]', '["users"]', '["group:0"]']
)
def test_bad_libraries(setup, value) -> None:
    with pytest.raises(ConfigError, match="libraries"):
        setup(f"libraries = {value}")
