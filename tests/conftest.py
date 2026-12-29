import pytest
from fake_zotero import FakeZotero
from fakes import FakeClock
from vaults import World

from muninn.config import CONFIG_ENV, Config, load_config


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def config(tmp_path, monkeypatch) -> Config:
    """A config with temporary state and status folders that expects only the git job."""
    path = tmp_path / "config.toml"
    path.write_text(
        f'[state]\nfolder = "{tmp_path}/state"\n'
        f'[status]\nfolder = "{tmp_path}/status"\njobs = ["git"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(CONFIG_ENV, str(path))
    monkeypatch.setenv("MUNINN_GIT_SSH_KEY", "hunter2")
    return load_config()


@pytest.fixture
def zotero() -> FakeZotero:
    return FakeZotero()


@pytest.fixture
def world(tmp_path, config, clock) -> World:
    """An empty vault and an empty remote."""
    return World(tmp_path, config, clock)


@pytest.fixture
def cli(world: World, monkeypatch) -> World:
    """The world's settings as a config file, for the command itself."""
    monkeypatch.setattr("muninn.commands.git.SystemClock", lambda: world.clock)
    text = world.config.path.read_text()
    world.config.path.write_text(
        f'[vault]\npath = "{world.vault}"\n[git]\nremote = "{world.remote}"\nquiet_time = 0\n{text}'
    )
    return world
