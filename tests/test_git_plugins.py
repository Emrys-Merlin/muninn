"""Community plugins: their files are synced as a set, and exempt plugins are left alone."""

import json
import logging

import pytest
from vaults import Files, Killed, World, git

from muninn.git import apply as apply_module
from muninn.git.repo import BASE, Repo
from muninn.git.sync import GitSync
from muninn.runner import NeedsPerson

PLUGINS = ".obsidian/plugins"
LIST = ".obsidian/community-plugins.json"
NOTE = {"Note.md": "one\n"}
CODE = ("main.js", "manifest.json", "styles.css")


def plugin(name: str, version: str | None, files: tuple[str, ...] = CODE) -> Files:
    """The files of a plugin; None deletes them."""
    # Mostly the same in all plugins and versions, so that Git could take them for renamed.
    text = "".join(f"line {n}\n" for n in range(20))
    return {f"{PLUGINS}/{name}/{file}": version and f"{text}{file} {version}\n" for file in files}


def active(*plugins: str) -> str:
    return json.dumps(plugins, indent=2)


def listed(files: dict[str, str]) -> list[str]:
    return json.loads(files[LIST])


@pytest.fixture
def synced(world: World) -> World:
    world.restart(plugin_files=True)
    world.write({**NOTE, **plugin("tasks", "1"), LIST: active("tasks")})
    world.round()
    return world


def expect(world: World, files: Files) -> None:
    """Both sides have `files`, and more rounds change nothing."""
    assert world.files() == files
    assert world.tracked() == files
    commits = world.commits()
    assert world.restart().round() == []
    assert world.commits() == commits
    assert world.files() == files


def change(world: World, side: str, files: Files) -> None:
    (world.write if side == "vault" else world.commit)(files)


both_sides = pytest.mark.parametrize("side", ["vault", "remote"])


def test_off_by_default(world: World) -> None:
    world.write({**NOTE, **plugin("tasks", "1"), LIST: active("tasks", "obsidian-git")})
    world.round()
    assert world.tracked() == {**NOTE, LIST: active("tasks", "obsidian-git")}
    world.commit(plugin("other", "1"))
    world.round()
    assert not (world.vault / PLUGINS / "other").exists()
    assert set(plugin("other", "1")) < set(world.tracked())
    assert not (world.config.state.job_folder("git") / "plugins.json").exists()


@both_sides
def test_install_update_turn_off_and_remove(synced: World, side) -> None:
    old = plugin("tasks", "1")
    change(synced, side, {**plugin("new", "1"), LIST: active("tasks", "new")})
    assert synced.round() == []
    expect(synced, {**NOTE, **old, **plugin("new", "1"), LIST: active("tasks", "new")})
    # The update has no styles.css any more.
    update = plugin("new", "2", CODE[:2])
    change(synced, side, {**update, f"{PLUGINS}/new/styles.css": None})
    assert synced.round() == []
    expect(synced, {**NOTE, **old, **update, LIST: active("tasks", "new")})
    change(synced, side, {LIST: active("tasks")})
    assert synced.round() == []
    expect(synced, {**NOTE, **old, **update, LIST: active("tasks")})
    change(synced, side, plugin("new", None, CODE[:2]))
    assert synced.round() == []
    expect(synced, {**NOTE, **old, LIST: active("tasks")})
    if side == "remote":
        assert not (synced.vault / PLUGINS / "new").exists()


def test_only_known_files(synced: World) -> None:
    folder = f"{PLUGINS}/tasks"
    secret = {f"{folder}/data.json": "key", f"{folder}/x.node": "x", f"{folder}/sub/main.js": "x"}
    hidden = {f"{PLUGINS}/.hidden/main.js": "x", f"{PLUGINS}/main.js": "x"}
    synced.write({**secret, **hidden, f"{PLUGINS}/other/data.json": "key"})
    tracked = synced.tracked()
    synced.round()
    assert synced.tracked() == tracked
    # Nor do they come from the remote.
    synced.commit({f"{folder}/data.json": "remote", f"{PLUGINS}/more/data.json": "remote"})
    synced.round()
    assert synced.files()[f"{folder}/data.json"] == "key"
    assert not (synced.vault / PLUGINS / "more").exists()
    assert synced.tracked()[f"{folder}/data.json"] == "remote"
    # They outlive the plugin.
    synced.commit(plugin("tasks", None))
    synced.round()
    assert not (synced.vault / folder / "main.js").exists()
    assert synced.files()[f"{folder}/data.json"] == "key"


def test_plugin_data_that_is_named(synced: World) -> None:
    tasks, other = f"{PLUGINS}/tasks/data.json", f"{PLUGINS}/other/data.json"
    synced.restart(plugin_data=("tasks",))
    synced.write({tasks: '{\n"a": 1,\n"b": 1\n}', other: "key"})
    synced.round()
    assert other not in synced.tracked()
    # Not merged by line, and apart from the code: settings change more often.
    synced.write({tasks: '{\n"a": 2,\n"b": 1\n}'})
    synced.commit({tasks: '{\n"a": 1,\n"b": 2\n}', **plugin("tasks", "2")})
    assert synced.round() == []
    assert synced.files()[tasks] == synced.tracked()[tasks] == '{\n"a": 2,\n"b": 1\n}'
    assert plugin("tasks", "2").items() <= synced.files().items()


@pytest.mark.parametrize("mode", ["copy", "branch"])
def test_conflict_between_two_versions(synced: World, mode, caplog) -> None:
    synced.restart(conflict_mode=mode)
    synced.write(plugin("tasks", "2", CODE[:1]))
    # Changes in different files, which Git would merge.
    synced.commit({**plugin("tasks", "3", CODE[1:2]), f"{PLUGINS}/tasks/styles.css": None})
    assert synced.round() == []
    ours = {**plugin("tasks", "1"), **plugin("tasks", "2", CODE[:1])}
    assert f"{PLUGINS}/tasks differs on both sides" in caplog.text
    expect(synced, {**NOTE, **ours, LIST: active("tasks")})


@both_sides
def test_update_survives_a_removal(synced: World, side) -> None:
    other = "remote" if side == "vault" else "vault"
    change(synced, side, plugin("tasks", "2"))
    change(synced, other, plugin("tasks", None))
    synced.round()
    expect(synced, {**NOTE, **plugin("tasks", "2"), LIST: active("tasks")})


def test_similar_files_are_not_renamed_ones(synced: World) -> None:
    """Git sees the plugin's file move to a note, and would carry the update there."""
    note = plugin("tasks", "1")[f"{PLUGINS}/tasks/main.js"]
    synced.write(plugin("tasks", "2"))
    synced.commit({**plugin("tasks", None), "Code.md": note})
    synced.round()
    files = {**NOTE, "Code.md": note, **plugin("tasks", "2"), LIST: active("tasks")}
    expect(synced, files)


def test_folders_that_differ_only_in_case(synced: World, caplog) -> None:
    synced.commit(plugin("Tasks", "2"))
    synced.round()
    assert f"{PLUGINS}/Tasks is there twice" in caplog.text
    expect(synced, {**NOTE, **plugin("tasks", "1"), LIST: active("tasks")})


@both_sides
def test_deletion_limit_counts_plugins(synced: World, side) -> None:
    many = {k: v for n in range(3) for k, v in plugin(f"p{n}", "1").items()}
    synced.write(many)
    synced.round()
    synced.restart(deletion_limit=2)
    change(synced, side, dict.fromkeys(many))
    with pytest.raises(NeedsPerson, match=rf"deleted 3 files.*{PLUGINS}/p0, .*p1, .*p2"):
        synced.round()
    synced.restart(deletion_limit=3)
    synced.round()
    expect(synced, {**NOTE, **plugin("tasks", "1"), LIST: active("tasks")})


def test_links_are_not_deletions(synced: World, tmp_path) -> None:
    tracked = synced.tracked()
    folder = synced.vault / PLUGINS
    (folder / "tasks").rename(tmp_path / "tasks")
    (folder / "tasks").symlink_to(tmp_path / "tasks")
    problems = synced.round()
    assert problems is not None
    assert [p.split(": ")[1] for p in problems] == ["it is a symbolic link"] * 3
    folder.rename(tmp_path / "plugins")
    folder.symlink_to(tmp_path / "plugins")
    with pytest.raises(NeedsPerson, match="not a folder"):
        synced.round()
    assert synced.tracked() == tracked


# Killed or disturbed while a plugin is written


def interrupt(world: World, monkeypatch, name: str, count: int) -> None:
    """A round that is killed after `count` calls of the applier's method `name`."""
    original = getattr(apply_module.Applier, name)
    calls = []

    def killed(*args) -> None:
        original(*args)
        calls.append(args)
        if len(calls) == count:
            raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(apply_module.Applier, name, killed)
        with pytest.raises(Killed):
            world.round()


@pytest.mark.parametrize("later", [False, True])
@pytest.mark.parametrize("count", [1, 2])
def test_killed_during_an_update(synced: World, monkeypatch, count, later) -> None:
    synced.commit(plugin("tasks", "2"))
    interrupt(synced, monkeypatch, "_replace", count)
    if later:
        synced.commit(plugin("tasks", "3"))
    synced.restart().round()
    version = plugin("tasks", "3" if later else "2")
    expect(synced, {**NOTE, **version, LIST: active("tasks")})


@pytest.mark.parametrize("name", ["_create", "_delete"])
def test_killed_during_installation_or_removal(synced: World, monkeypatch, name) -> None:
    installs = name == "_create"
    synced.commit(plugin("new", "1") if installs else plugin("tasks", None))
    interrupt(synced, monkeypatch, name, 1)
    synced.restart().round()
    new = {**plugin("tasks", "1"), **plugin("new", "1")} if installs else {}
    expect(synced, {**NOTE, **new, LIST: active("tasks")})


def test_update_in_the_vault_before_the_remote_one_is_written(synced: World, monkeypatch) -> None:
    synced.commit(plugin("tasks", "2"))
    original = apply_module.Applier.apply

    def apply(self, *args):
        # Only one of the files so far.
        synced.write(plugin("tasks", "3", CODE[2:]))
        return original(self, *args)

    with monkeypatch.context() as patch:
        patch.setattr(apply_module.Applier, "apply", apply)
        synced.round()
    ours = {**plugin("tasks", "1"), **plugin("tasks", "3", CODE[2:])}
    assert synced.files() == {**NOTE, **ours, LIST: active("tasks")}
    synced.write(plugin("tasks", "3"))
    synced.round()
    expect(synced, {**NOTE, **plugin("tasks", "3"), LIST: active("tasks")})


# Turning it on for a vault that is connected already


@pytest.fixture
def connected(world: World) -> World:
    """The repository has plugin files, which were out of scope until now."""
    files = {**plugin("same", "1"), **plugin("differs", "1"), **plugin("here", "1")}
    world.write({**NOTE, **files})
    world.round()
    world.commit({**plugin("same", "1"), **plugin("differs", "2"), **plugin("there", "1")})
    world.round()
    assert not (world.vault / PLUGINS / "there").exists()
    return world


ALL = {
    **NOTE,
    **plugin("same", "1"),
    **plugin("differs", "1"),
    **plugin("here", "1"),
    **plugin("there", "1"),
}


def test_turning_it_on(connected: World, caplog) -> None:
    connected.restart(plugin_files=True)
    assert connected.round() == []
    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [f"{PLUGINS}/differs differs from the repository; the vault's version stays"]
    expect(connected, ALL)
    # From now on, a missing plugin is a deleted one.
    connected.write(plugin("there", None))
    connected.round()
    expect(connected, {k: v for k, v in ALL.items() if "/there/" not in k})


@pytest.mark.parametrize(
    ("target", "name"),
    [(Repo, "fetch"), (Repo, "push"), (apply_module.Applier, "_create"), (GitSync, "_finish")],
)
def test_killed_while_turning_it_on(connected: World, monkeypatch, target, name) -> None:
    connected.restart(plugin_files=True)
    original = getattr(target, name)

    def killed(*args, **kwargs):
        original(*args, **kwargs)
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(target, name, killed)
        with pytest.raises(Killed):
            connected.round()
    connected.restart().round()
    expect(connected, ALL)


@pytest.mark.parametrize("count", [1, 2])
def test_killed_while_a_newer_plugin_arrives(connected: World, monkeypatch, count) -> None:
    connected.restart(plugin_files=True)
    connected.commit(plugin("there", "2"))
    interrupt(connected, monkeypatch, "_create", count)
    connected.restart().round()
    expect(connected, {**ALL, **plugin("there", "2")})


def test_turning_it_on_while_the_remote_moves(connected: World) -> None:
    connected.restart(plugin_files=True)
    connected.commit({**plugin("there", "2"), **plugin("same", "2"), **plugin("differs", "3")})
    connected.round()
    expect(connected, {**ALL, **plugin("there", "2"), **plugin("same", "2")})


def test_dry_run_of_turning_it_on(connected: World) -> None:
    connected.restart(plugin_files=True)
    files, tracked = connected.files(), connected.tracked()
    with connected.sync.rehearsal() as rehearsal:
        rehearsal.round()
    assert f"vault: added {PLUGINS}/there/main.js" in rehearsal.plan
    assert not any("deleted" in line for line in rehearsal.plan)
    assert (connected.files(), connected.tracked()) == (files, tracked)
    connected.round()
    expect(connected, ALL)


def test_adoption(world: World, caplog) -> None:
    world.restart(plugin_files=True)
    world.write({**NOTE, **plugin("differs", "1", CODE[:2]), **plugin("here", "1")})
    world.commit({**plugin("differs", "2"), **plugin("there", "1")})
    assert world.sync.adopt(keep_all=True) == []
    assert f"{PLUGINS}/differs differs on both sides" in caplog.text
    ours = {**plugin("differs", "1", CODE[:2]), **plugin("here", "1"), **plugin("there", "1")}
    expect(world, {**NOTE, **ours})


def test_adoption_with_a_base_from_before_plugins_were_synced(world: World) -> None:
    world.restart(plugin_files=True)
    world.write(NOTE)
    world.commit({**NOTE, **plugin("there", "1")})
    commit = git(world.remote, "rev-parse", "main").decode().strip()
    assert world.sync.adopt(commit) == []
    expect(world, {**NOTE, **plugin("there", "1")})


# Exempt plugins


@pytest.fixture
def exempt(world: World) -> World:
    """obsidian-git is on in the repository and off in the vault."""
    world.restart(exempt_plugins=("obsidian-git",), plugin_files=True)
    world.write({**NOTE, LIST: active("tasks")})
    world.round()
    world.commit({LIST: active("obsidian-git", "tasks"), **plugin("obsidian-git", "1")})
    return world


def quiet(world: World) -> None:
    commits, files = world.commits(), world.files()
    stamp = (world.vault / LIST).stat().st_mtime_ns if LIST in files else None
    for _ in range(2):
        assert world.restart().round() == []
    assert (world.commits(), world.files()) == (commits, files)
    assert stamp is None or (world.vault / LIST).stat().st_mtime_ns == stamp


def test_exempt_plugin_over_several_rounds(exempt: World) -> None:
    quiet(exempt)
    assert exempt.files() == {**NOTE, LIST: active("tasks")}
    # A plugin from the vault, and one from the remote.
    exempt.write({LIST: active("tasks", "a")})
    exempt.round()
    assert listed(exempt.tracked()) == ["tasks", "a", "obsidian-git"]
    quiet(exempt)
    exempt.commit({LIST: active("tasks", "a", "obsidian-git", "b")})
    exempt.round()
    assert exempt.files()[LIST] == active("tasks", "a", "b")
    quiet(exempt)
    exempt.commit({LIST: active("b", "obsidian-git")})
    exempt.round()
    assert exempt.files()[LIST] == active("b")
    quiet(exempt)
    # Each side changes its own state.
    exempt.write({LIST: active("b", "obsidian-git")})
    exempt.commit({LIST: active("b")})
    quiet(exempt)
    assert exempt.files()[LIST] == active("b", "obsidian-git")
    assert exempt.tracked()[LIST] == active("b")
    # Both at once: the vault wins, but not for the exempt one.
    exempt.write({LIST: active("obsidian-git", "c")})
    exempt.commit({LIST: active("d")})
    exempt.round()
    assert listed(exempt.tracked()) == ["c"]
    assert listed(exempt.files()) == ["obsidian-git", "c"]
    quiet(exempt)


def test_both_sides_change_the_list_and_the_remote_its_exempt_plugin(exempt: World) -> None:
    exempt.write({LIST: active("tasks", "a")})
    exempt.round()
    assert listed(exempt.tracked()) == ["tasks", "a", "obsidian-git"]
    exempt.write({LIST: active("tasks")})
    exempt.commit({LIST: active("tasks", "a")})
    exempt.round()
    assert listed(exempt.tracked()) == ["tasks"]
    assert listed(exempt.files()) == ["tasks"]
    quiet(exempt)


def test_files_of_an_exempt_plugin_stay_apart(exempt: World) -> None:
    exempt.write(plugin("obsidian-git", "2"))
    exempt.round()
    assert plugin("obsidian-git", "1").items() <= exempt.tracked().items()
    exempt.commit(plugin("obsidian-git", "3"))
    exempt.round()
    assert plugin("obsidian-git", "2").items() <= exempt.files().items()
    exempt.write(plugin("obsidian-git", None))
    quiet(exempt)
    assert plugin("obsidian-git", "3").items() <= exempt.tracked().items()


def test_list_that_only_one_side_has(exempt: World) -> None:
    exempt.round()
    # Without the file, no plugin is on; the exempt one stays on in the repository.
    exempt.write({LIST: None})
    exempt.round()
    assert listed(exempt.tracked()) == ["obsidian-git"]
    quiet(exempt)
    assert LIST not in exempt.files()
    exempt.write({LIST: active("obsidian-git")})
    exempt.commit({LIST: None})
    quiet(exempt)
    assert LIST not in exempt.tracked()
    exempt.commit({LIST: active("a")})
    exempt.round()
    assert listed(exempt.files()) == ["a", "obsidian-git"]
    quiet(exempt)


def test_damaged_list_is_reported(exempt: World) -> None:
    exempt.round()
    tracked = exempt.tracked()
    exempt.write({LIST: '["tasks"'})
    assert exempt.round() == [f"{LIST} is not synced: it is not a list of plugin IDs"]
    assert exempt.tracked() == tracked
    exempt.write({LIST: active("tasks")})
    assert exempt.round() == []
    exempt.commit({LIST: "{}"})
    problem = f"{LIST} cannot be updated in the vault: it is not a list of plugin IDs"
    assert exempt.round() == [problem]
    assert exempt.restart().round() == [problem]
    assert exempt.files()[LIST] == active("tasks")
    exempt.commit({LIST: active("a", "obsidian-git")})
    assert exempt.round() == []
    assert exempt.files()[LIST] == active("a")
    quiet(exempt)


def test_list_edited_before_the_remote_one_is_written(exempt: World, monkeypatch) -> None:
    exempt.round()
    exempt.commit({LIST: active("tasks", "obsidian-git", "remote")})
    original = apply_module.Applier.apply

    def apply(self, *args):
        exempt.write({LIST: active("tasks", "vault")})
        return original(self, *args)

    with monkeypatch.context() as patch:
        patch.setattr(apply_module.Applier, "apply", apply)
        exempt.round()
    assert exempt.files()[LIST] == active("tasks", "vault")
    exempt.round()
    assert listed(exempt.tracked()) == ["tasks", "vault", "obsidian-git"]
    quiet(exempt)


def test_adoption_keeps_the_exempt_state(world: World) -> None:
    world.restart(exempt_plugins=("obsidian-git",))
    world.write({**NOTE, LIST: active("tasks")})
    world.commit({**NOTE, LIST: active("obsidian-git", "tasks")})
    assert world.sync.adopt(keep_all=True) == []
    assert world.files()[LIST] == active("tasks")
    assert listed(world.tracked()) == ["obsidian-git", "tasks"]
    assert world.sync.repo.ref(BASE) == git(world.remote, "rev-parse", "main").decode().strip()
    quiet(world)


def test_plugin_that_is_no_longer_exempt(exempt: World) -> None:
    exempt.round()
    exempt.restart(exempt_plugins=())
    exempt.round()
    # The list is that of the vault, and the plugin's files reach it.
    files = {**NOTE, LIST: active("tasks"), **plugin("obsidian-git", "1")}
    expect(exempt, files)
