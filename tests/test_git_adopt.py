"""Connecting a vault and a repository that both have content."""

import unicodedata

import pytest
from vaults import Killed, World, git

from muninn.cli import main
from muninn.commands.git import LOCK_TRIES
from muninn.git import apply as apply_module
from muninn.git.repo import BASE, Repo
from muninn.lock import file_lock
from muninn.runner import NeedsPerson
from muninn.status import read_status

SAME = {"Same.md": "same\n", "Folder/Same.md": "same too\n"}
VAULT = {**SAME, "Vault.md": "vault\n", "Both.md": "a\nb\nc\nd\ne\nvault\n"}
REMOTE = {**SAME, "Remote.md": "remote\n", "Both.md": "remote\na\nb\nc\nd\ne\n"}
COPY = "Both (conflict 2026-01-31T12-00-00).md"
UNION = {**VAULT, **REMOTE, "Both.md": VAULT["Both.md"], COPY: REMOTE["Both.md"]}


@pytest.fixture
def apart(cli: World) -> World:
    """A vault and a repository with content that differs."""
    cli.write(VAULT)
    cli.commit({**SAME, "Both.md": "a\nb\nc\nd\ne\n", "Gone.md": "gone\n"})
    cli.commit({"Gone.md": None, **REMOTE, ".obsidian/plugins/x.js": "code"})
    return cli


def test_refuses_without_adoption(apart: World, capsys) -> None:
    before = apart.commits()
    with pytest.raises(NeedsPerson, match="muninn git adopt"):
        apart.sync.round()
    assert main(["git", "once"]) == 1
    assert "muninn git adopt" in capsys.readouterr().err
    assert (apart.files(), apart.commits()) == (VAULT, before)


def test_without_options_only_lists(apart: World, capsys) -> None:
    before = apart.commits()
    assert main(["git", "adopt"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(
        "Only in the vault: 1\n  Vault.md\n"
        "Only in the repository: 1\n  Remote.md\n"
        "Different in both: 1\n  Both.md\n"
    )
    assert (apart.files(), apart.commits()) == (VAULT, before)
    assert apart.sync.repo.ref(BASE) is None


def test_empty_remote_needs_no_choice(cli: World) -> None:
    cli.write(SAME)
    assert main(["git", "adopt"]) == 0
    assert cli.tracked() == SAME


def test_base(apart: World) -> None:
    commit = apart.commits()[-1]
    apart.write({"Gone.md": "gone\n"})
    assert main(["git", "adopt", "--base", commit[:10]]) == 0
    both = "remote\na\nb\nc\nd\ne\nvault\n"
    files = {**SAME, "Vault.md": "vault\n", "Remote.md": "remote\n", "Both.md": both}
    assert apart.files() == files
    assert apart.tracked() == {**files, ".obsidian/plugins/x.js": "code"}
    assert commit in apart.commits()


def test_base_that_the_vault_matches(apart: World) -> None:
    apart.write({"Vault.md": None, "Remote.md": "remote\n", "Both.md": REMOTE["Both.md"]})
    before = apart.commits()
    assert main(["git", "adopt", "--base", before[0]]) == 0
    assert main(["git", "once"]) == 0
    assert apart.commits() == before


def test_wrong_base_changes_nothing(apart: World, capsys) -> None:
    before = apart.commits()
    commit = before[0]
    text = apart.config.path.read_text()
    apart.config.path.write_text(text.replace("[git]", "[git]\ndeletion_limit = 0"))
    for base, message in (
        (commit, "the vault deleted 1 files"),  # Remote.md
        ("1234567", "not a commit of the branch main"),
        ("--all", None),
    ):
        if message is None:
            with pytest.raises(SystemExit):
                main(["git", "adopt", "--base", base])
            continue
        assert main(["git", "adopt", "--base", base]) == 1
        assert message in capsys.readouterr().err
    assert (apart.files(), apart.commits()) == (VAULT, before)
    assert apart.sync.repo.ref(BASE) is None
    assert main(["git", "adopt", "--base", commit, "--allow-deletions", "1"]) == 0


def test_keep_all(apart: World, capsys) -> None:
    before = apart.commits()
    assert main(["git", "adopt", "--keep-all"]) == 0
    assert capsys.readouterr().out == f"open problem: open conflict: {COPY}\n"
    assert apart.files() == UNION
    assert apart.tracked() == {**UNION, ".obsidian/plugins/x.js": "code"}
    # The history of the repository goes on.
    first_parents = git(apart.remote, "log", "--first-parent", "--format=%H", "main").decode()
    assert first_parents.split()[1:] == before
    # From here on it is a normal sync, without another commit.
    after = apart.commits()
    assert main(["git", "once"]) == 0
    assert apart.commits() == after
    apart.commit({"Remote.md": None})
    main(["git", "once"])
    assert "Remote.md" not in apart.files()


def test_keep_all_with_an_empty_vault(apart: World) -> None:
    for name in VAULT:
        (apart.vault / name).unlink()
    assert main(["git", "adopt", "--keep-all"]) == 0
    assert apart.files() == REMOTE


def test_keep_all_with_equal_sides(apart: World) -> None:
    apart.write({"Vault.md": None, **REMOTE})
    before = apart.commits()
    assert main(["git", "adopt", "--keep-all"]) == 0
    assert apart.commits() == before
    assert apart.sync.repo.ref(BASE) == before[0]


def test_keep_all_with_another_encoding_of_names(cli: World) -> None:
    decomposed = unicodedata.normalize("NFD", "Übung.md")
    cli.write({"Übung.md": "same", "Note.md": "x"})
    cli.commit({decomposed: "same"})
    assert main(["git", "adopt", "--keep-all"]) == 0
    assert cli.files() == {"Übung.md": "same", "Note.md": "x"}
    assert cli.tracked() == {decomposed: "same", "Note.md": "x"}


def test_keep_all_does_not_merge_settings(cli: World) -> None:
    cli.write({"Note.md": "x", ".obsidian/app.json": '{"a": 1}'})
    cli.commit({".obsidian/app.json": '{"a": 2}', ".obsidian/hotkeys.json": "{}"})
    assert main(["git", "adopt", "--keep-all"]) == 0
    expected = {
        "Note.md": "x",
        ".obsidian/app.json": '{"a": 1}',
        ".obsidian/hotkeys.json": "{}",
    }
    assert cli.files() == cli.tracked() == expected


@pytest.mark.parametrize(
    ("target", "name", "after"),
    [
        (Repo, "commit", True),
        (Repo, "push", False),
        (Repo, "push", True),
        (apply_module.Applier, "apply", False),
        (apply_module.Applier, "_create", True),
        (apply_module.Applier, "apply", True),
    ],
)
def test_killed_while_keeping_all(apart: World, monkeypatch, target, name, after) -> None:
    original = getattr(target, name)

    def killed(*args, **kwargs):
        if after:
            original(*args, **kwargs)
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(target, name, killed)
        with pytest.raises(Killed):
            apart.sync.adopt(keep_all=True)
    if apart.sync.repo.ref(BASE) is None:
        apart.restart().adopt(keep_all=True)
    apart.restart().round()
    assert apart.files() == UNION
    assert apart.tracked() == {**UNION, ".obsidian/plugins/x.js": "code"}


def test_second_adoption_is_refused(apart: World, capsys) -> None:
    main(["git", "adopt", "--keep-all"])
    commit = apart.commits()[0]
    status = read_status(apart.config.status.folder, "git")
    for options in ([], ["--keep-all"], ["--base", commit]):
        assert main(["git", "adopt", *options]) == 1
        assert "already connected" in capsys.readouterr().err
    # The refusal does not turn a job red that works.
    assert read_status(apart.config.status.folder, "git") == status


def test_another_branch_is_not_an_empty_remote(apart: World, capsys) -> None:
    git(apart.remote, "branch", "-m", "main", "master")
    assert main(["git", "adopt"]) == 1
    assert "no branch main, but these: master" in capsys.readouterr().err


def test_dry_run(apart: World, capsys) -> None:
    before = apart.commits()
    assert main(["git", "adopt", "--keep-all", "--dry-run"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "commit: added Vault.md",
        "commit: changed Both.md",
        f"vault: added {COPY}",
        "vault: added Remote.md",
        f"open problem: open conflict: {COPY}",
    ]
    assert (apart.files(), apart.commits()) == (VAULT, before)
    assert not apart.config.state.folder.exists()


def test_waits_for_the_lock(apart: World, capsys) -> None:
    folder = apart.config.state.job_folder("git")
    folder.mkdir(parents=True)
    with file_lock(folder / "lock"):
        assert main(["git", "adopt", "--keep-all"]) == 1
        assert main(["git", "once"]) == 1
    assert "another muninn process" in capsys.readouterr().err
    assert apart.clock.waits == [1] * 2 * LOCK_TRIES
    assert apart.files() == VAULT
