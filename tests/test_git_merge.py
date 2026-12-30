"""Merging and applying: no change of either side is lost, whenever muninn is killed."""

import json
import random
import unicodedata
from pathlib import Path

import pytest
from vaults import Killed, World, git

from muninn.atomic import atomic_write
from muninn.git import apply as apply_module
from muninn.git.merge import ConflictNames
from muninn.git.repo import BASE, GitError, Repo
from muninn.git.sync import ATTEMPTS
from muninn.runner import NeedsPerson, RetryableFailure

LINES = "".join(f"line {n}\n" for n in range(10))
COPY = "Note (conflict 2026-01-31T12-00-00).md"
SEED = {"Note.md": LINES, "Folder/Other.md": "other\n", ".obsidian/app.json": '{\n"a": 1\n}\n'}


@pytest.fixture
def synced(world: World) -> World:
    world.write(SEED)
    world.round()
    return world


def expect(world: World, files: dict[str, str]) -> None:
    """Both sides have `files`, and more rounds change nothing."""
    assert world.files() == files
    assert world.tracked() == files
    commits = world.commits()
    world.restart().round()
    assert world.commits() == commits
    assert world.files() == files
    assert world.sync.repo.ref(BASE) == git(world.remote, "rev-parse", "main").decode().strip()


def test_remote_change_reaches_the_vault(synced: World) -> None:
    synced.commit({"Note.md": "remote\n", "New/Deep/a.md": "new", "Folder/Other.md": None})
    commits = synced.commits()
    assert synced.round() == []
    assert not (synced.vault / "Folder").exists()
    files = {k: v for k, v in SEED.items() if k != "Folder/Other.md"}
    expect(synced, {**files, "Note.md": "remote\n", "New/Deep/a.md": "new"})
    assert synced.commits() == commits  # No commit without a change of its own.


def test_both_sides_in_different_files_and_places(synced: World) -> None:
    synced.write({"Note.md": LINES.replace("line 1", "vault"), "Vault.md": "v"})
    synced.commit({"Note.md": LINES.replace("line 8", "remote"), "Remote.md": "r"})
    assert synced.round() == []
    both = LINES.replace("line 1", "vault").replace("line 8", "remote")
    expect(synced, {**SEED, "Note.md": both, "Vault.md": "v", "Remote.md": "r"})


def test_overlap_makes_a_conflict_copy(synced: World) -> None:
    synced.write({"Note.md": LINES.replace("line 1", "vault")})
    synced.commit({"Note.md": LINES.replace("line 1", "remote")})
    problem = f"open conflict: {COPY}"
    assert synced.round() == [problem]
    vault, remote = LINES.replace("line 1", "vault"), LINES.replace("line 1", "remote")
    expect(synced, {**SEED, "Note.md": vault, COPY: remote})
    assert synced.restart().round() == [problem]
    # Merging the note and deleting the copy settles it.
    synced.write({"Note.md": "settled\n", COPY: None})
    assert synced.round() == []
    expect(synced, {**SEED, "Note.md": "settled\n"})


def test_add_add(synced: World) -> None:
    synced.write({"New.md": "vault", "Same.md": "same"})
    synced.commit({"New.md": "remote", "Same.md": "same"})
    synced.round()
    copy = COPY.replace("Note", "New")
    expect(synced, {**SEED, "New.md": "vault", copy: "remote", "Same.md": "same"})


def test_binary_file(synced: World) -> None:
    synced.write({"Image.png": b"\x00\xff base"})
    synced.round()
    synced.write({"Image.png": b"\x00\xff vault"})
    synced.commit({"Image.png": b"\x00\xff remote"})
    synced.round()
    copy = COPY.replace("Note", "Image").replace(".md", ".png")
    expect(synced, {**SEED, "Image.png": "\0\\xff vault", copy: "\0\\xff remote"})


@pytest.mark.parametrize("deleted_in", ["vault", "remote"])
def test_changed_file_survives_a_deletion(synced: World, deleted_in) -> None:
    changes = [{"Note.md": None}, {"Note.md": LINES + "more\n"}]
    vault, remote = changes if deleted_in == "vault" else reversed(changes)
    synced.write(vault)
    synced.commit(remote)
    assert synced.round() == []
    expect(synced, {**SEED, "Note.md": LINES + "more\n"})


@pytest.mark.parametrize("renamed_in", ["vault", "remote"])
def test_edit_follows_a_rename(synced: World, renamed_in) -> None:
    changes = [{"Note.md": None, "Moved/Name.md": LINES}, {"Note.md": LINES + "more\n"}]
    vault, remote = changes if renamed_in == "vault" else reversed(changes)
    synced.write(vault)
    synced.commit(remote)
    assert synced.round() == []
    files = {**SEED, "Moved/Name.md": LINES + "more\n"}
    del files["Note.md"]
    expect(synced, files)


def test_renamed_on_both_sides(synced: World) -> None:
    synced.write({"Note.md": None, "Vault.md": LINES + "vault\n"})
    synced.commit({"Note.md": None, "Remote.md": LINES + "remote\n"})
    synced.round()
    files = {**SEED, "Vault.md": LINES + "vault\n", "Remote.md": LINES + "remote\n"}
    del files["Note.md"]
    expect(synced, files)


def test_rename_onto_a_new_file_of_the_other_side(synced: World) -> None:
    """Git would merge within the merge here, and leave conflict markers in a version."""
    synced.write({"Note.md": None, "Name.md": LINES.replace("line 1", "vault")})
    synced.commit({"Note.md": LINES.replace("line 1", "remote"), "Name.md": "unrelated\n"})
    synced.round()
    expect(
        synced,
        {
            **SEED,
            "Note.md": LINES.replace("line 1", "remote"),
            "Name.md": LINES.replace("line 1", "vault"),
            COPY.replace("Note", "Name"): "unrelated\n",
        },
    )


def test_edit_does_not_follow_a_rename_out_of_scope(synced: World) -> None:
    synced.write({"Note.md": LINES + "vault\n"})
    synced.commit({"Note.md": None, ".archive/Note.md": LINES})
    synced.round()
    assert synced.files() == {**SEED, "Note.md": LINES + "vault\n"}
    assert synced.tracked() == {**synced.files(), ".archive/Note.md": LINES}


def test_settings_are_not_merged_by_line(synced: World) -> None:
    app = ".obsidian/app.json"
    base = json.dumps({str(n): n for n in range(20)}, indent=1)
    synced.write({app: base})
    synced.round()
    synced.write({app: base.replace('"1": 1', '"1": 100')})
    synced.commit({app: base.replace('"18": 18', '"18": 0'), ".obsidian/hotkeys.json": "{}"})
    assert synced.round() == []
    expected = {**SEED, app: base.replace('"1": 1', '"1": 100'), ".obsidian/hotkeys.json": "{}"}
    expect(synced, expected)


def test_paths_out_of_scope_are_never_written(synced: World) -> None:
    outside = {
        ".obsidian/plugins/x/main.js": "code",
        ".obsidian/workspace.json": "{}",
        ".gitattributes": "*.md merge=union\n",
        "Folder/.hidden": "",
    }
    synced.commit(outside)
    synced.write({"Vault.md": "v"})
    assert synced.round() == []
    assert synced.files() == {**SEED, "Vault.md": "v"}
    assert synced.tracked() == {**SEED, "Vault.md": "v", **outside}


def test_links_from_the_remote_are_never_written(synced: World, tmp_path) -> None:
    synced.pull()
    (synced.clone / "Folder" / "Link.md").symlink_to("/etc/passwd")
    (synced.clone / "Note.md").unlink()
    (synced.clone / "Note.md").symlink_to("/etc/passwd")
    synced.commit({})
    assert synced.round() == []
    assert synced.files() == SEED
    assert not (synced.vault / "Folder/Link.md").is_symlink()
    assert synced.tracked()["Folder/Link.md"] == "/etc/passwd"
    # A folder that is a link in the vault must not be written through.
    (tmp_path / "outside").mkdir()
    (synced.vault / "Linked").symlink_to(tmp_path / "outside")
    synced.commit({"Linked/a.md": "x"})
    problems = synced.round()
    assert problems is not None
    assert any("Linked/a.md cannot be updated" in problem for problem in problems)
    assert list((tmp_path / "outside").iterdir()) == []
    (synced.vault / "Linked").unlink()
    assert synced.round() == []
    assert synced.files()["Linked/a.md"] == "x"


def test_names_that_differ_only_in_case(synced: World) -> None:
    synced.commit({"note.md": "remote"})
    synced.round()
    copy = COPY.replace("Note", "note")
    expect(synced, {**SEED, copy: "remote"})
    # The same file under another name is only a rename.
    synced.commit({"Note.md": None, "NOTE.md": LINES + "more\n"})
    synced.round()
    files = {**SEED, copy: "remote", "NOTE.md": LINES + "more\n"}
    del files["Note.md"]
    expect(synced, files)


def test_names_that_differ_only_in_encoding(synced: World) -> None:
    composed = "Übung.md"
    decomposed = unicodedata.normalize("NFD", composed)
    synced.write({decomposed: "vault\n"})
    synced.round()
    synced.commit({composed: "remote\n"})
    synced.round()
    assert synced.files() == {**SEED, decomposed: "remote\n"}
    synced.commit({composed: None, decomposed: "again\n"})
    synced.round()
    assert synced.files() == {**SEED, decomposed: "again\n"}
    synced.commit({composed: "another\n"})
    synced.round()
    copy = COPY.replace("Note", "Übung")
    assert synced.files() == {**SEED, decomposed: "again\n", copy: "another\n"}


@pytest.mark.parametrize("file_in", ["vault", "remote"])
def test_file_against_folder(synced: World, file_in) -> None:
    file, folder = {"Topic": "file"}, {"Topic/a.md": "inside"}
    synced.write(file if file_in == "vault" else folder)
    synced.commit(folder if file_in == "vault" else file)
    synced.round()
    copy = "Topic (conflict 2026-01-31T12-00-00)"
    if file_in == "vault":
        expect(synced, {**SEED, **file, f"{copy}/a.md": "inside"})
    else:
        expect(synced, {**SEED, **folder, copy: "file"})
    assert synced.round() == [f"open conflict: {copy}"]


def test_file_becomes_folder_and_back(synced: World) -> None:
    synced.write({"Topic": "file"})
    synced.round()
    synced.commit({"Topic": None})
    synced.commit({"Topic/a.md": "inside"})
    synced.round()
    expect(synced, {**SEED, "Topic/a.md": "inside"})
    synced.commit({"Topic/a.md": None})
    synced.commit({"Topic": "file"})
    synced.round()
    expect(synced, {**SEED, "Topic": "file"})


def test_conflict_copy_never_takes_an_existing_name(synced: World) -> None:
    synced.write({COPY: "mine", "Note.md": "vault\n"})
    synced.commit({"Note.md": "remote\n"})
    synced.round()
    second = COPY.replace("00).md", "00-2).md")
    expect(synced, {**SEED, "Note.md": "vault\n", COPY: "mine", second: "remote\n"})
    assert synced.round() == [f"open conflict: {COPY}", f"open conflict: {second}"]


def test_conflict_name_of_a_long_name(synced: World) -> None:
    long = "ü" * 126 + ".md"
    synced.write({long: "vault"})
    synced.commit({long: "remote"})
    problems = synced.round()
    assert problems is not None
    assert len(problems) == 1
    assert "remote" in synced.files().values()


def test_conflict_name_pattern() -> None:
    names = ConflictNames("{time} {stem} [x]{suffix}")
    assert names.matches("a/2026-01-31T12-00-00 A b.c [x].md")
    assert names.matches("2026-01-31T12-00-00-2 A [x]")
    assert not names.matches("2026-01-31 A [x].md")


def test_remote_deletions_over_the_limit(synced: World) -> None:
    files = {f"{n}.md": str(n) for n in range(4)}
    synced.write(files)
    synced.round()
    synced.commit(dict.fromkeys(files))
    synced.write({"Note.md": "vault\n"})
    synced.restart(deletion_limit=3)
    before = synced.commits()
    with pytest.raises(NeedsPerson, match=r"the remote deleted 4 files.*--allow-deletions 4"):
        synced.round()
    assert synced.commits() == before
    assert synced.files() == {**SEED, **files, "Note.md": "vault\n"}
    assert synced.round(4) == []
    expect(synced, {**SEED, "Note.md": "vault\n"})


def test_remote_that_deletes_everything(synced: World) -> None:
    synced.commit(dict.fromkeys(SEED))
    with pytest.raises(NeedsPerson, match="deleted all files"):
        synced.round(100)
    assert synced.files() == SEED


def test_unrelated_history(synced: World) -> None:
    synced.pull()
    git(synced.clone, "checkout", "--orphan", "other")
    synced_files = synced.files()
    git(synced.clone, "commit", "-m", "Another repository")
    git(synced.clone, "push", "--force", "origin", "HEAD:main")
    with pytest.raises(NeedsPerson, match="nothing in common"):
        synced.round()
    assert synced.files() == synced_files


def on_push(world: World, monkeypatch, times: int) -> None:
    """Someone else pushes right before muninn does, `times` times."""
    push = Repo.push
    left = iter(range(times))

    def late(repo: Repo, commit: str) -> bool:
        if (n := next(left, None)) is not None:
            world.commit({f"Remote {n}.md": str(n)})
        return push(repo, commit)

    monkeypatch.setattr(Repo, "push", late)


def test_push_race_merges_again(synced: World, monkeypatch) -> None:
    on_push(synced, monkeypatch, 2)
    synced.write({"Vault.md": "v"})
    assert synced.round() == []
    expect(synced, {**SEED, "Vault.md": "v", "Remote 0.md": "0", "Remote 1.md": "1"})


def test_push_race_ends(synced: World, monkeypatch) -> None:
    on_push(synced, monkeypatch, ATTEMPTS)
    synced.write({"Vault.md": "v"})
    with pytest.raises(RetryableFailure, match="changed 5 times"):
        synced.round()
    assert "Remote 0.md" not in synced.files()
    synced.round()
    assert len(synced.files()) == len(SEED) + 1 + ATTEMPTS


def before_apply(monkeypatch, action) -> None:
    """Do something once, between the push and the changes to the vault."""
    original = apply_module.Applier.apply

    def apply(self, *args):
        monkeypatch.setattr(apply_module.Applier, "apply", original)
        action()
        return original(self, *args)

    monkeypatch.setattr(apply_module.Applier, "apply", apply)


def test_edit_between_snapshot_and_apply(synced: World, monkeypatch) -> None:
    remote = LINES.replace("line 8", "remote")
    synced.commit({"Note.md": remote, "Folder/Other.md": None, "New.md": "remote", "Ok.md": "ok"})
    typed = {"Note.md": LINES.replace("line 1", "typed"), "Folder/Other.md": "typed\n"}
    before_apply(monkeypatch, lambda: synced.write({**typed, "New.md": "typed"}))
    assert synced.round() == []
    assert synced.files() == {**SEED, **typed, "New.md": "typed", "Ok.md": "ok"}
    assert synced.round() == ["open conflict: " + COPY.replace("Note", "New")]
    both = remote.replace("line 1", "typed")
    expected = {**SEED, **typed, "Note.md": both, "New.md": "typed", "Ok.md": "ok"}
    expect(synced, {**expected, COPY.replace("Note", "New"): "remote"})


def test_edit_during_the_write(synced: World, monkeypatch) -> None:
    """The last check comes after the temporary file is written."""

    def write(path: Path, data: bytes, **kwargs) -> None:
        synced.write({"Note.md": LINES.replace("line 1", "typed")})
        atomic_write(path, data, **kwargs)

    synced.commit({"Note.md": LINES.replace("line 8", "remote")})
    with monkeypatch.context() as patch:
        patch.setattr(apply_module, "atomic_write", write)
        synced.round()
    assert synced.files()["Note.md"] == LINES.replace("line 1", "typed")
    synced.round()
    both = LINES.replace("line 1", "typed").replace("line 8", "remote")
    expect(synced, {**SEED, "Note.md": both})


def test_case_rename_of_a_note_being_edited(synced: World, monkeypatch) -> None:
    synced.commit({"Note.md": None, "note.md": LINES})
    before_apply(monkeypatch, lambda: synced.write({"Note.md": LINES + "typed\n"}))
    synced.round()
    assert synced.files() == {**SEED, "Note.md": LINES + "typed\n"}
    synced.round()
    files = {**SEED, "note.md": LINES + "typed\n"}
    del files["Note.md"]
    expect(synced, files)


def test_file_that_cannot_be_written(synced: World, monkeypatch) -> None:
    def full(path: Path, data: bytes, **_kwargs) -> None:
        raise OSError(28, "No space left on device")

    synced.commit({"Note.md": "remote\n", "New.md": "new"})
    with monkeypatch.context() as patch:
        patch.setattr(apply_module, "atomic_write", full)
        for _ in range(3):
            assert synced.round() == [
                "Note.md cannot be updated in the vault: No space left on device"
            ]
    assert synced.tracked()["Note.md"] == "remote\n"
    assert synced.round() == []
    expect(synced, {**SEED, "Note.md": "remote\n", "New.md": "new"})


def kill_points() -> list[tuple[str, type, str, bool]]:
    return [
        ("during the snapshot", Repo, "write_tree", False),
        ("after the snapshot commit, before it is the base", Repo, "commit", True),
        ("after the snapshot", Repo, "fetch", False),
        ("after the fetch", Repo, "fetch", True),
        ("after the merge", Repo, "push", False),
        ("after the push", Repo, "push", True),
        ("before applying", apply_module.Applier, "apply", False),
        ("after applying", apply_module.Applier, "apply", True),
        ("during applying, before a write", apply_module.Applier, "_replace", False),
        ("during applying, after a write", apply_module.Applier, "_replace", True),
        ("during applying, after a new file", apply_module.Applier, "_create", True),
        ("during applying, after a deletion", apply_module.Applier, "_delete", True),
        ("after the round", Repo, "tidy", False),
    ]


@pytest.mark.parametrize(
    ("target", "name", "after"),
    [point[1:] for point in kill_points()],
    ids=[point[0] for point in kill_points()],
)
def test_killed(synced: World, monkeypatch, target, name, after) -> None:
    synced.write({"A.md": LINES, "B.md": "b", "Old/C.md": "c"})
    synced.round()
    synced.write({"Note.md": LINES.replace("line 1", "vault"), "A.md": LINES + "vault\n"})
    synced.commit({"Note.md": LINES.replace("line 1", "remote"), "A.md": "remote\n" + LINES})
    synced.commit({"B.md": None, "Old/C.md": None, "New/D.md": "d", "Folder/Other.md": "new\n"})
    original = getattr(target, name)

    def killed(*args, **kwargs):
        if after:
            original(*args, **kwargs)
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(target, name, killed)
        with pytest.raises(Killed):
            synced.round()
    assert synced.restart().round() == [f"open conflict: {COPY}"]
    expect(
        synced,
        {
            **SEED,
            "Note.md": LINES.replace("line 1", "vault"),
            COPY: LINES.replace("line 1", "remote"),
            "A.md": "remote\n" + LINES + "vault\n",
            "New/D.md": "d",
            "Folder/Other.md": "new\n",
        },
    )


def test_edit_of_the_old_name_after_a_kill_during_a_rename(synced: World, monkeypatch) -> None:
    """Git drops the edit here: the vault has both names, and the remote only the new one."""

    def killed(*_args) -> None:
        raise Killed

    synced.commit({"Note.md": None, "Moved.md": LINES + "remote\n"})
    with monkeypatch.context() as patch:
        patch.setattr(apply_module.Applier, "_delete", killed)
        with pytest.raises(Killed):
            synced.round()
    synced.write({"Note.md": "typed\n" + LINES})
    synced.restart().round()
    expect(synced, {**SEED, "Note.md": "typed\n" + LINES, "Moved.md": LINES + "remote\n"})


class Chaos:
    """Random edits and kills. An edit adds a word to a note, or to a renamed copy of it."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.words: set[str] = set()

    def edit(self, files: dict[str, str]) -> dict[str, str | None]:
        changes: dict[str, str | None] = {}
        notes = sorted(name for name in files if name.endswith(".md"))
        for _ in range(self.random.randint(0, 3)):
            name = self.random.choice([*notes, f"{self.random.choice('ABab')}.md"])
            if name in changes:
                continue
            word = f"word{len(self.words)}"
            self.words.add(word)
            lines = files.get(name, "").splitlines()
            lines.insert(self.random.randint(0, len(lines)), word)
            if name in files and self.random.random() < 0.2:
                changes[name] = None
                name = f"Moved/{word}.md"
            changes[name] = "\n".join(lines) + "\n"
        return changes

    def maybe_kill(self, original):
        def wrapper(*args, **kwargs):
            if self.random.random() < 0.1:
                raise Killed
            result = original(*args, **kwargs)
            if self.random.random() < 0.1:
                raise Killed
            return result

        return wrapper


@pytest.mark.parametrize("seed", range(6))
def test_no_word_is_ever_lost(synced: World, monkeypatch, seed) -> None:
    chaos = Chaos(seed)
    with monkeypatch.context() as patch:
        for target, name in {point[1:3] for point in kill_points()}:
            patch.setattr(target, name, chaos.maybe_kill(getattr(target, name)))
        for _ in range(12):
            synced.write(chaos.edit(synced.files()))
            synced.commit(chaos.edit(synced.tracked()))
            synced.clock.advance(60)
            try:
                synced.round(1000)
            except Killed:
                synced.restart()
    for _ in range(2):
        synced.round(1000)
    assert synced.files() == synced.tracked()
    text = "\n".join(synced.files().values())
    assert "<<<<<<<" not in text
    # Nobody removed a word, so all are still in the files, not only in the Git history.
    assert chaos.words <= set(text.splitlines())


def test_dry_run_shows_the_merge(synced: World) -> None:
    synced.write({"Note.md": "vault\n"})
    synced.commit({"Note.md": "remote\n", "New.md": "x", "Folder/Other.md": None})
    commits, files = synced.commits(), synced.files()
    base = synced.sync.repo.ref(BASE)
    with synced.sync.rehearsal() as rehearsal:
        assert rehearsal.round() == [f"open conflict: {COPY}"]
        assert rehearsal.plan == [
            "commit: changed Note.md",
            "vault: added New.md",
            f"vault: added {COPY}",
            "vault: deleted Folder/Other.md",
        ]
    assert (synced.commits(), synced.files(), synced.sync.repo.ref(BASE)) == (commits, files, base)


def test_damaged_repository_fails_the_round(synced: World) -> None:
    synced.commit({"New.md": "x"})
    synced.sync.repo.fetch()
    oid = git(synced.remote, "rev-parse", "main:New.md").decode().strip()
    (synced.sync.repo.path / "objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(GitError, match="is missing"):
        synced.round()
    assert synced.files() == SEED
