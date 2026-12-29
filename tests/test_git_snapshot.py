"""Snapshot and push: scope, guards, exact bytes, and what is never committed."""

import os
import unicodedata
from datetime import UTC, datetime, timedelta

import pytest
from vaults import SEED, World, git

from muninn.cli import main
from muninn.git.repo import GitError, Repo
from muninn.git.sync import PATIENCE
from muninn.runner import NeedsPerson, RetryableFailure

UMLAUT = "Übung.md"
NFD = unicodedata.normalize("NFD", UMLAUT)


@pytest.fixture
def synced(world: World) -> World:
    """A vault that has been pushed."""
    world.write(SEED)
    assert world.round() == []
    return world


def test_first_push_and_then_nothing(synced: World) -> None:
    assert synced.tracked() == SEED
    before = synced.commits()
    assert synced.round() == []
    assert synced.restart().round() == []
    assert synced.commits() == before


def test_change_delete_rename_and_special_names(synced: World) -> None:
    names = {"A b/Übung ß.md": "x", ":odd \n name.md": "y", "-dash.md": "z", "Image.png": "\0\r\n"}
    synced.write({"Note.md": "changed\n", "Folder/Other.md": None, "Moved/Other.md": "two\n"})
    synced.write(names)
    assert synced.round() == []
    assert synced.tracked() == {"Note.md": "changed\n", "Moved/Other.md": "two\n", **names}
    assert len(synced.commits()) == 2


def test_scope(world: World) -> None:
    settings = {".obsidian/app.json": "{}", ".obsidian/hotkeys.json": "{}"}
    world.write({**SEED, **settings})
    world.write(
        {
            ".obsidian/workspace.json": "{}",
            ".obsidian/plugins/x/data.json": '{"key": "secret"}',
            ".trash/Old.md": "",
            "Folder/.muninn-tmp-abc": "half",
            "Folder/.hidden/Note.md": "",
        }
    )
    world.round()
    assert world.tracked() == {**SEED, **settings}


def test_settings_folder_with_a_visible_name(world: World) -> None:
    config = world.config
    object.__setattr__(config.vault, "settings_folder", "config")
    world.restart()
    world.write({"Note.md": "", "config/app.json": "{}", "config/plugins/x.json": "{}"})
    world.round()
    assert world.tracked().keys() == {"Note.md", "config/app.json"}


def test_tracked_paths_out_of_scope_stay(synced: World) -> None:
    carried = {".obsidian/plugins/x/main.js": "code", ".gitignore": "*.md\n", "Folder/.keep": ""}
    synced.commit(carried)
    git(synced.clone, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},Sub")
    git(synced.clone, "commit", "-m", "Submodule")
    git(synced.clone, "push", "origin", "HEAD:main")
    adopt_remote(synced)
    synced.write({"Note.md": "changed\n", "Folder/Other.md": None})
    assert synced.round() == []
    tree = git(synced.remote, "ls-tree", "-r", "main").decode()
    assert f"160000 commit {'1' * 40}\tSub" in tree
    files = {p for p in tree.splitlines() if "160000" not in p}
    assert {line.split("\t")[1] for line in files} == {"Note.md", *carried}


def adopt_remote(world: World) -> None:
    """Make the remote's commit the base, as if muninn had applied it."""
    world.sync.repo.fetch()
    commit = world.sync.repo.ref("refs/muninn/remote")
    assert commit
    world.sync.repo.update_ref("refs/muninn/base", commit)


def test_bytes_are_committed_as_they_are(world: World, tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / ".config/git").mkdir(parents=True)
    (home / ".gitconfig").write_text("[core]\nautocrlf = true\n[commit]\ngpgSign = true\n")
    (home / ".config/git/attributes").write_text("* text eol=lf ident\n")
    (home / ".config/git/ignore").write_text("*.md\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_DIR", "/nowhere")
    monkeypatch.setenv("GIT_INDEX_FILE", "/nowhere")
    world.write({"Note.md": "a\r\nb\n$Id$\r", ".gitattributes": "* text=auto eol=lf\n"})
    world.write({".gitignore": "*\n"})
    world.round()
    assert world.tracked() == {"Note.md": "a\r\nb\n$Id$\r"}


def test_failed_push_is_retried_without_a_second_commit(synced: World, monkeypatch) -> None:
    synced.write({"Note.md": "changed\n"})
    hook = synced.remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho no space >&2\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(GitError, match="pre-receive hook declined"):
        synced.round()
    base = synced.sync.repo.ref("refs/muninn/base")
    hook.unlink()
    assert synced.restart().round() == []
    assert synced.commits()[0] == base
    assert len(synced.commits()) == 2


def test_deletions_over_the_limit(synced: World) -> None:
    files = {f"{n}.md": f"{n}" for n in range(6)}
    synced.write(files)
    synced.round()
    synced.restart(deletion_limit=5)
    before = synced.commits()
    # Moving a folder deletes nothing.
    (synced.vault / "Moved").mkdir()
    for name in files:
        (synced.vault / name).rename(synced.vault / "Moved" / name)
    assert synced.round() == []
    synced.write({f"Moved/{name}": None for name in files})
    for _ in range(2):
        with pytest.raises(NeedsPerson, match="--allow-deletions 6"):
            synced.round()
    with pytest.raises(NeedsPerson):
        synced.round(5)
    assert len(synced.commits()) == len(before) + 1
    assert synced.round(6) == []
    assert synced.tracked() == SEED


def test_empty_or_missing_vault(synced: World) -> None:
    before = synced.commits()
    synced.write({"Note.md": None, "Folder/Other.md": None})
    synced.write({".DS_Store": ""})
    with pytest.raises(NeedsPerson, match="is empty"):
        synced.round(100)
    synced.vault.rename(synced.vault.with_name("gone"))
    with pytest.raises(NeedsPerson, match="is missing"):
        synced.round(100)
    assert synced.commits() == before


@pytest.mark.parametrize("folder", ["Folder", ""])
def test_unreadable_folder_is_not_a_deletion(synced: World, monkeypatch, folder) -> None:
    scandir = os.scandir

    def denied(path):
        if path == synced.vault / folder:
            raise PermissionError(13, "Permission denied")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", denied)
    with pytest.raises(RetryableFailure, match="cannot read"):
        synced.round()
    if folder:
        # A folder that is ignored may be unreadable, such as lost+found.
        synced.restart(ignore=("/Folder/",))
        assert synced.round() == []
    assert synced.tracked() == SEED


def test_unreadable_file_is_not_a_deletion(synced: World, monkeypatch) -> None:
    os_open = os.open

    def denied(path, *args, **kwargs):
        if str(path).endswith("Note.md"):
            raise PermissionError(13, "Permission denied")
        return os_open(path, *args, **kwargs)

    synced.restart()
    monkeypatch.setattr(os, "open", denied)
    with pytest.raises(RetryableFailure, match=r"cannot read Note\.md"):
        synced.round()
    assert len(synced.commits()) == 1


def test_links_are_not_followed(synced: World, tmp_path) -> None:
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "Private.md").write_text("private")
    (synced.vault / "Linked").symlink_to(tmp_path / "outside")
    (synced.vault / "Folder/Other.md").unlink()
    (synced.vault / "Folder/Other.md").symlink_to(tmp_path / "outside" / "Private.md")
    os.mkfifo(synced.vault / "Pipe")
    problems = synced.round()
    assert problems is not None
    assert [p.split(" is not")[0] for p in problems] == ["Folder/Other.md", "Linked", "Pipe"]
    assert synced.tracked() == SEED


def test_large_files_are_left_out(synced: World) -> None:
    synced.write({"Small.bin": "old"})
    synced.round()
    big = "x" * (1 << 20) + "x"
    synced.write({"Small.bin": big, "Big.bin": big, "Note.md": "changed\n"})
    synced.restart(max_file_size_mib=1)
    problems = synced.round()
    assert problems == [
        "Big.bin is not synced: it is larger than 1 MiB",
        "Small.bin is not synced: it is larger than 1 MiB",
    ]
    assert synced.tracked() == {**SEED, "Note.md": "changed\n", "Small.bin": "old"}
    synced.restart(ignore=("*.bin",))
    assert synced.round() == []
    assert synced.tracked()["Small.bin"] == "old"


def test_ignore_patterns(world: World) -> None:
    world.restart(ignore=("/Drafts/", "*.tmp", "!Keep.tmp", "Übung.md"))
    world.write({**SEED, "Drafts/a.md": "", "x/Drafts/b.md": "", "a.tmp": "", "Keep.tmp": ""})
    world.write({NFD: "", ":x.tmp": ""})
    world.round()
    assert world.tracked().keys() == {*SEED, "x/Drafts/b.md", "Keep.tmp"}


def test_unicode_spellings_are_one_name(world: World) -> None:
    folder = unicodedata.normalize("NFD", "Fächer")
    world.write({NFD: "a", f"{folder}/x.md": "b"})
    world.round()
    assert world.tracked() == {UMLAUT: "a", "Fächer/x.md": "b"}
    commits = world.commits()
    (world.vault / NFD).rename(world.vault / UMLAUT)
    world.round()
    assert world.commits() == commits
    # Both at once: neither replaces the other.
    world.write({NFD: "other"})
    problems = world.round()
    assert problems is not None
    assert "different encoding" in problems[0]
    assert world.tracked()[UMLAUT] == "a"


def test_name_that_is_not_utf8(synced: World) -> None:
    (synced.vault / os.fsdecode(b"caf\xe9.md")).write_text("x")
    assert synced.round() == ["caf\ufffd.md is not synced: its name is not valid UTF-8"]
    assert synced.tracked() == SEED


def test_note_where_the_repository_has_a_folder(synced: World) -> None:
    synced.commit({"Topic/.keep": ""})
    adopt_remote(synced)
    synced.write({"Topic": "a note without extension"})
    problems = synced.round()
    assert problems is not None
    assert problems[0].startswith("Topic is not synced")
    assert synced.tracked() == {**SEED, "Topic/.keep": ""}


def test_remote_with_other_commits(synced: World) -> None:
    synced.commit({"New.md": "x"})
    synced.write({"Note.md": "changed\n"})
    before = synced.commits()
    with pytest.raises(NeedsPerson, match="commits that the vault does not contain"):
        synced.round()
    assert synced.commits() == before


def test_waits_for_quiet(synced: World) -> None:
    synced.write({"Note.md": "typing"})
    changed = datetime.fromtimestamp((synced.vault / "Note.md").stat().st_ctime, UTC)
    synced.clock.time = changed + timedelta(seconds=10)
    assert synced.round() is None
    assert synced.sync.pause == pytest.approx(20)
    assert synced.tracked() == SEED
    synced.clock.advance(20)
    assert synced.round() == []
    assert synced.tracked()["Note.md"] == "typing"


def test_never_quiet_is_a_failure(synced: World) -> None:
    def touch() -> None:
        info = (synced.vault / "Note.md").stat()
        synced.clock.time = datetime.fromtimestamp(info.st_ctime, UTC)

    touch()
    assert synced.round() is None
    synced.sync._busy_since = synced.clock.now() - timedelta(seconds=PATIENCE)
    with pytest.raises(RetryableFailure, match="keeps changing"):
        synced.round()


def test_change_while_reading_skips_the_round(synced: World, monkeypatch) -> None:
    store = Repo.store

    def meanwhile(repo: Repo, files) -> None:
        store(repo, files)
        synced.write({"Folder/Other.md": None})

    synced.write({"Note.md": "changed\n"})
    monkeypatch.setattr(Repo, "store", meanwhile)
    assert synced.round() is None
    assert len(synced.commits()) == 1


def test_kill_leaves_locks_and_temporary_files(synced: World) -> None:
    locks = [synced.sync.repo.path / name for name in ("refs/muninn/base.lock", "config.lock")]
    for lock in locks:
        lock.touch()
    leftover = synced.vault / "Folder" / ".muninn-tmp-x"
    leftover.touch()
    changed = datetime.fromtimestamp(leftover.stat().st_ctime, UTC)
    synced.write({"Note.md": "changed\n"})
    synced.clock.time = changed + timedelta(minutes=5)
    synced.round()
    assert leftover.exists()  # Another job may be writing it.
    synced.clock.time = changed + timedelta(minutes=61)
    synced.round()
    assert not leftover.exists()
    assert synced.tracked() == {**SEED, "Note.md": "changed\n"}


def test_ssh_key_and_known_hosts(world: World, monkeypatch, tmp_path) -> None:
    script = tmp_path / "bin" / "ssh"
    script.parent.mkdir()
    script.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$0.args"\nenv > "$0.env"\n'
        'echo "Permission denied: hunter2" >&2\nexit 255\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script.parent}:{os.environ['PATH']}")
    world.write(SEED)
    world.restart(remote="git@git.example.com:x/y.git", known_hosts=tmp_path / "known hosts")
    with pytest.raises(GitError, match=r"Permission denied: \*\*\*"):
        world.round()
    args = script.with_name("ssh.args").read_text().splitlines()
    key = world.sync.repo.folder / "ssh_key"
    assert f'IdentityFile="{key}"' in args
    assert f'UserKnownHostsFile="{tmp_path / "known hosts"}"' in args
    assert "StrictHostKeyChecking=yes" in args
    assert "hunter2" not in script.with_name("ssh.env").read_text()
    assert key.read_text() == "hunter2\n"
    assert key.stat().st_mode & 0o777 == 0o600


def test_hung_command_times_out(world: World, monkeypatch, tmp_path) -> None:
    script = tmp_path / "bin" / "ssh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\nexec sleep 60\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script.parent}:{os.environ['PATH']}")
    world.write(SEED)
    world.restart(remote="git@git.example.com:x/y.git").repo._timeout = 0.5
    with pytest.raises(GitError, match="took longer"):
        world.round()


@pytest.fixture
def cli(world: World, monkeypatch) -> World:
    """The world's settings as a config file, for the command itself."""
    text = world.config.path.read_text()
    world.config.path.write_text(
        f'[vault]\npath = "{world.vault}"\n[git]\nremote = "{world.remote}"\nquiet_time = 0\n{text}'
    )
    return world


def test_once(cli: World, capsys) -> None:
    cli.write(SEED)
    assert main(["git", "once"]) == 0
    assert cli.tracked() == SEED
    cli.write({"Note.md": None, "Folder/Other.md": None})
    assert main(["git", "once"]) == 1
    assert "is empty" in capsys.readouterr().err


def test_dry_run_changes_nothing(cli: World, capsys) -> None:
    cli.write(SEED)
    assert main(["git", "once", "--dry-run"]) == 0
    assert capsys.readouterr().out == "commit: added Folder/Other.md\ncommit: added Note.md\n"
    assert cli.commits() == []
    assert not cli.config.state.folder.exists()
    main(["git", "once"])
    capsys.readouterr()
    cli.write({"Note.md": "changed", "Folder/Other.md": None})
    base = cli.sync.repo.ref("refs/muninn/base")
    assert main(["git", "once", "--dry-run"]) == 0
    assert capsys.readouterr().out == "commit: changed Note.md\ncommit: deleted Folder/Other.md\n"
    assert len(cli.commits()) == 1
    assert cli.sync.repo.ref("refs/muninn/base") == base


def test_state_inside_the_vault_is_refused(cli: World, capsys) -> None:
    text = cli.config.path.read_text()
    cli.config.path.write_text(text.replace('/state"', '/vault/.state"'))
    assert main(["git", "once"]) == 1
    assert "must not be inside the vault" in capsys.readouterr().err
