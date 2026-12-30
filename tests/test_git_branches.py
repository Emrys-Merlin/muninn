"""`conflict_mode = "branch"`: a conflict becomes a branch that a person merges."""

import subprocess
from collections.abc import Callable

import pytest
from test_git_merge import COPY, LINES, SEED, Chaos, before_apply, kill_points
from vaults import Files, Killed, World, git

from muninn.git import apply as apply_module
from muninn.git.branches import ConflictBranches
from muninn.git.merge import Merger
from muninn.git.repo import GitError, Repo
from muninn.runner import NeedsPerson

BRANCH = "muninn/conflict/2026-01-31T12-00-00"
VAULT = LINES.replace("line 1", "vault")
REMOTE = LINES.replace("line 1", "remote")


@pytest.fixture
def synced(world: World) -> World:
    world.restart(conflict_mode="branch")
    world.write(SEED)
    world.round()
    return world


def heads(world: World) -> list[str]:
    out = git(world.remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").decode()
    return [name for name in out.split() if name != "main"]


def problem(*files: str, branch: str = BRANCH) -> str:
    return f"open conflict in the branch {branch}: {', '.join(files)}"


def conflict(world: World, vault: Files, remote: Files) -> None:
    world.write(vault)
    world.commit(remote)


def merge(world: World, branch: str = BRANCH) -> set[str]:
    """Start to merge the branch in the clone, as a person would. Returns what is in conflict."""
    world.pull()
    with pytest.raises(subprocess.CalledProcessError):
        git(world.clone, "merge", f"origin/{branch}")
    out = git(world.clone, "diff", "--name-only", "-z", "--diff-filter=U")
    return {name.decode() for name in out.split(b"\0") if name}


def finish(world: World, files: Files) -> None:
    for name, content in files.items():
        assert content is not None
        data = content.encode() if isinstance(content, str) else content
        (world.clone / name).write_bytes(data)
    git(world.clone, "add", "-A")
    git(world.clone, "commit", "-m", "Settle the conflict")
    git(world.clone, "push", "origin", "HEAD:main")


def test_overlap(synced: World) -> None:
    remote = REMOTE.replace("line 8", "also remote")
    conflict(synced, {"Note.md": VAULT, "Vault.md": "v"}, {"Note.md": remote, "Remote.md": "r"})
    theirs = git(synced.remote, "rev-parse", "main").decode().strip()
    assert synced.round() == [problem("Note.md")]
    # The vault's version stays, there is no copy, and all else is synced.
    files = {**SEED, "Note.md": VAULT, "Vault.md": "v", "Remote.md": "r"}
    assert synced.files() == synced.tracked() == files
    assert heads(synced) == [BRANCH]
    subject = git(synced.remote, "log", "-1", "--format=%s", BRANCH).decode().strip()
    assert subject == "Conflict: Note.md"
    # It stays open, also after a restart, and makes no second branch.
    assert synced.restart().round() == [problem("Note.md")]
    assert heads(synced) == [BRANCH]
    # Merging asks about the overlap only.
    assert merge(synced) == {"Note.md"}
    text = (synced.clone / "Note.md").read_text()
    assert "<<<<<<<" in text
    assert "also remote" in text.split(">>>>>>>")[1]
    settled = remote.replace("remote\n", "both\n", 1)
    finish(synced, {"Note.md": settled})
    assert synced.round() == []
    assert synced.files() == synced.tracked() == {**files, "Note.md": settled}
    # Whatever becomes of the branch, the remote's version is in the history.
    git(synced.remote, "merge-base", "--is-ancestor", theirs, "main")


def test_deleting_the_branch_keeps_the_vaults_version(synced: World) -> None:
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE})
    theirs = git(synced.remote, "rev-parse", "main").decode().strip()
    synced.round()
    git(synced.remote, "branch", "-D", BRANCH)
    assert synced.round() == []
    assert synced.files() == {**SEED, "Note.md": VAULT}
    assert git(synced.remote, "show", f"{theirs}:Note.md").decode() == REMOTE
    git(synced.remote, "merge-base", "--is-ancestor", theirs, "main")


def test_branch_that_someone_works_on_is_still_open(synced: World) -> None:
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE})
    synced.round()
    # As a Git host does it: the synced branch is merged into the conflict branch first.
    git(synced.clone, "fetch", "origin")
    git(synced.clone, "checkout", "-B", "work", f"origin/{BRANCH}")
    with pytest.raises(subprocess.CalledProcessError):
        git(synced.clone, "merge", "origin/main")
    (synced.clone / "Note.md").write_text("both\n")
    git(synced.clone, "commit", "-am", "Resolve")
    git(synced.clone, "push", "origin", f"HEAD:{BRANCH}")
    assert synced.round() == [f"open conflict in the branch {BRANCH}"]
    git(synced.clone, "push", "origin", "HEAD:main")
    assert synced.round() == []
    assert synced.files() == {**SEED, "Note.md": "both\n"}


def test_several_files(synced: World) -> None:
    canvas = '{\n"nodes": 1\n}\n'
    synced.write({"Map.canvas": canvas, "Image.png": b"\x00\xff base"})
    synced.round()
    conflict(
        synced,
        {
            "Note.md": VAULT,
            "New.md": "vault\n",
            "Map.canvas": canvas.replace("1", "2"),
            "Image.png": b"\x00\xff vault",
        },
        {
            "Note.md": REMOTE,
            "New.md": "remote\n",
            "Map.canvas": canvas.replace("1", "3"),
            "Image.png": b"\x00\xff remote",
        },
    )
    names = ["Image.png", "Map.canvas", "New.md", "Note.md"]
    assert synced.round() == [problem(*names)]
    assert (synced.vault / "Image.png").read_bytes() == b"\x00\xff vault"
    assert synced.files()["Map.canvas"] == canvas.replace("1", "2")
    assert merge(synced) == set(names)
    git(synced.clone, "checkout", "--theirs", "Image.png", "Map.canvas", "New.md")
    git(synced.clone, "checkout", "--ours", "Note.md")
    finish(synced, {})
    assert synced.round() == []
    assert (synced.vault / "Image.png").read_bytes() == b"\x00\xff remote"
    assert synced.files()["New.md"] == "remote\n"
    assert synced.files()["Note.md"] == VAULT


@pytest.mark.parametrize("renamed_in", ["vault", "remote", "both"])
def test_renamed(synced: World, renamed_in) -> None:
    moved = "Moved/Name.md"
    vault: Files = {"Note.md": VAULT}
    remote: Files = {"Note.md": REMOTE}
    if renamed_in != "remote":
        vault = {"Note.md": None, moved: VAULT}
    if renamed_in != "vault":
        remote = {"Note.md": None, moved: REMOTE}
    conflict(synced, vault, remote)
    problems = synced.round()
    assert problems is not None
    assert len(problems) == 1
    assert heads(synced) == [BRANCH]
    files = {name: text for name, text in SEED.items() if name != "Note.md"}
    assert synced.files() == {**files, moved: VAULT}
    assert merge(synced) == {moved}
    finish(synced, {moved: "both\n"})
    assert synced.round() == []
    assert synced.files() == {**files, moved: "both\n"}


def test_second_conflict_gets_its_own_branch(synced: World) -> None:
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE})
    synced.round()
    first = git(synced.remote, "rev-parse", BRANCH)
    conflict(synced, {"Note.md": "vault 2\n"}, {"Note.md": "remote 2\n"})
    second = f"{BRANCH}-2"
    assert synced.round() == [problem("Note.md"), problem("Note.md", branch=second)]
    assert git(synced.remote, "rev-parse", BRANCH) == first
    git(synced.remote, "branch", "-D", second)
    assert synced.round() == [problem("Note.md")]


def test_what_still_makes_copies(synced: World) -> None:
    conflict(synced, {"Topic": "file"}, {"note.md": "other", "Topic/a.md": "inside"})
    synced.round()
    copies = ["Topic (conflict 2026-01-31T12-00-00)", COPY.replace("Note", "note")]
    assert synced.round() == [f"open conflict: {copy}" for copy in sorted(copies)]
    assert heads(synced) == []
    assert synced.files()[COPY.replace("Note", "note")] == "other"


def test_adopt_makes_copies(world: World) -> None:
    world.restart(conflict_mode="branch")
    conflict(world, {"Note.md": VAULT}, {"Note.md": REMOTE})
    assert world.sync.adopt(keep_all=True) == [f"open conflict: {COPY}"]
    assert heads(world) == []


def test_unsuitable_branch_becomes_a_copy(synced: World, monkeypatch) -> None:
    """If merging the branch would not ask about a file, it must not be the only trace of it."""
    original = ConflictBranches.commit

    def without_note(self, merger: Merger, *args) -> str:
        note = merger.aside.pop("Note.md", None)
        commit = original(self, merger, *args)
        if note:
            merger.aside["Note.md"] = note
        return commit

    monkeypatch.setattr(ConflictBranches, "commit", without_note)
    conflict(
        synced,
        {"Note.md": VAULT, "Folder/Other.md": "vault\n"},
        {"Note.md": REMOTE, "Folder/Other.md": "remote\n"},
    )
    assert synced.round() == [f"open conflict: {COPY}", problem("Folder/Other.md")]
    assert synced.files() == {**SEED, "Note.md": VAULT, COPY: REMOTE, "Folder/Other.md": "vault\n"}
    assert merge(synced) == {"Folder/Other.md"}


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
    lines = {line for text in synced.files().values() for line in text.splitlines()}
    for branch in heads(synced):
        files = git(synced.remote, "ls-tree", "-r", "-z", "--name-only", branch).decode()
        for name in filter(None, files.split("\0")):
            lines |= set(git(synced.remote, "show", f"{branch}:{name}").decode().splitlines())
    assert not any(line.startswith("<<<<<<<") for line in lines)
    assert chaos.words <= lines


def test_settings_stay_as_in_the_vault(synced: World) -> None:
    app = ".obsidian/app.json"
    conflict(synced, {app: '{"a": 2}'}, {app: '{"a": 3}'})
    assert synced.round() == []
    assert heads(synced) == []
    assert synced.files()[app] == '{"a": 2}'


def test_changing_the_mode_hides_nothing(synced: World) -> None:
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE})
    synced.round()
    synced.restart(conflict_mode="copy")
    conflict(synced, {"Folder/Other.md": "vault"}, {"Folder/Other.md": "remote"})
    copy = f"Folder/{COPY}".replace("Note", "Other")
    assert synced.round() == [f"open conflict: {copy}", problem("Note.md")]
    synced.restart(conflict_mode="branch")
    assert synced.round() == [f"open conflict: {copy}", problem("Note.md")]


def test_push_race_leaves_one_branch(synced: World, monkeypatch) -> None:
    push = Repo.push
    calls: list[Callable[[], None]] = [lambda: synced.commit({"Late.md": "late"})]

    def late(repo: Repo, *args) -> bool:
        if calls:
            calls.pop()()
            assert push(repo, *args) is False
            assert heads(synced) == []
            return False
        return push(repo, *args)

    monkeypatch.setattr(Repo, "push", late)
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE})
    assert synced.round() == [problem("Note.md")]
    assert heads(synced) == [BRANCH]
    assert synced.files() == synced.tracked() == {**SEED, "Note.md": VAULT, "Late.md": "late"}


def test_refused_branch_fails_the_round(synced: World) -> None:
    """Neither arrives, so the next round finds the conflict again."""
    hook = synced.remote / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/muninn/*) echo no >&2; exit 1;; esac\n')
    hook.chmod(0o755)
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE})
    commits = synced.commits()
    with pytest.raises(GitError, match="hook declined"):
        synced.round()
    assert synced.commits() == commits
    hook.unlink()
    assert synced.round() == [problem("Note.md")]


def test_name_that_git_cannot_have(synced: World) -> None:
    git(synced.remote, "branch", "muninn", "main")
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE})
    with pytest.raises(NeedsPerson, match="has a branch muninn"):
        synced.round()
    git(synced.remote, "branch", "-D", "muninn")
    assert synced.round() == [problem("Note.md")]


def test_edit_between_snapshot_and_apply(synced: World, monkeypatch) -> None:
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE, "Folder/Other.md": "new\n"})
    before_apply(monkeypatch, lambda: synced.write({"Note.md": VAULT + "typed\n"}))
    synced.round()
    assert synced.round() == [problem("Note.md")]
    assert heads(synced) == [BRANCH]
    assert synced.files()["Note.md"] == VAULT + "typed\n"
    assert merge(synced) == {"Note.md"}


@pytest.mark.parametrize(
    ("target", "name", "after"),
    [
        (Repo, "fetch", True),
        (Repo, "merge_tree", True),
        (Repo, "push", False),
        (Repo, "push", True),
        (apply_module.Applier, "_replace", True),
        (Repo, "tidy", False),
    ],
)
def test_killed(synced: World, monkeypatch, target, name, after) -> None:
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE, "Folder/Other.md": "new\n"})
    original = getattr(target, name)

    def killed(*args, **kwargs):
        if after:
            original(*args, **kwargs)
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(target, name, killed)
        with pytest.raises(Killed):
            synced.round()
    synced.clock.advance(60)
    problems = synced.restart().round()
    assert len(heads(synced)) == 1
    assert problems == [problem("Note.md", branch=heads(synced)[0])]
    assert synced.files() == synced.tracked()
    assert synced.files() == {**SEED, "Note.md": VAULT, "Folder/Other.md": "new\n"}


def test_dry_run(synced: World) -> None:
    conflict(synced, {"Note.md": VAULT}, {"Note.md": REMOTE})
    before = synced.commits(), synced.files()
    with synced.sync.rehearsal() as rehearsal:
        assert rehearsal.round() == [problem("Note.md")]
        assert rehearsal.plan == ["commit: changed Note.md", f"branch: added {BRANCH}"]
    assert (synced.commits(), synced.files()) == before
    assert heads(synced) == []


def test_lfs(synced: World) -> None:
    git(synced.clone, "lfs", "install", "--local")
    synced.commit({".gitattributes": "*.png filter=lfs diff=lfs merge=lfs -text\n"})
    synced.write({"A.png": b"\x00base"})
    synced.round()
    conflict(synced, {"A.png": b"\x00vault"}, {"A.png": b"\x00remote"})
    assert synced.round() == [problem("A.png")]
    assert (synced.vault / "A.png").read_bytes() == b"\x00vault"
    assert merge(synced) == {"A.png"}
    git(synced.clone, "checkout", "--theirs", "A.png")
    finish(synced, {})
    assert synced.round() == []
    assert (synced.vault / "A.png").read_bytes() == b"\x00remote"
