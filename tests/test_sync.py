import json
import logging
import sys
import time
from pathlib import Path

import pytest

from muninn.cli import main
from muninn.config import ConfigError, load_config
from muninn.redact import Redactor
from muninn.runner import NeedsPerson, RetryableFailure
from muninn.sync import client as client_module
from muninn.sync.client import Supervisor
from muninn.sync.install import InstallError
from muninn.sync.setup import SetupError, run_setup

FAKE_OB = Path(__file__).parent / "fake_ob.py"


class Fake:
    """The fake `ob` and what it was asked to do."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir()
        self.behave()

    def behave(self, **behaviour) -> None:
        (self.folder / "behaviour.json").write_text(json.dumps(behaviour))

    def command(self) -> list[str]:
        return [sys.executable, str(FAKE_OB), str(self.folder)]

    def calls(self) -> list[dict]:
        path = self.folder / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def commands(self) -> list[str]:
        return [call["args"][0] for call in self.calls()]

    def set_up(self) -> None:
        (self.folder / "set-up").touch()


@pytest.fixture
def fake(tmp_path) -> Fake:
    return Fake(tmp_path / "ob")


@pytest.fixture
def sync_config(config, tmp_path, monkeypatch):
    (tmp_path / "vault").mkdir()
    text = config.path.read_text()
    config.path.write_text(f'[vault]\npath = "{tmp_path}/vault"\n{text}')
    monkeypatch.delenv("OBSIDIAN_AUTH_TOKEN", raising=False)
    return load_config()


@pytest.fixture
def state(sync_config) -> Path:
    folder = sync_config.state.job_folder("sync")
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def make(sync_config, state, clock, fake):
    made: list[Supervisor] = []

    def factory(command=fake.command, config=sync_config, **kwargs) -> Supervisor:
        redactor = config.redactor()
        made.append(Supervisor(config, state, clock, redactor, command, **kwargs))
        return made[-1]

    yield factory
    for supervisor in made:
        supervisor.close()


def log_in(state: Path) -> None:
    (state / "config" / "obsidian-headless").mkdir(parents=True, exist_ok=True)
    (state / "config" / "obsidian-headless" / "auth_token").write_text("fake-session-token")


def wait_until(condition) -> None:
    """Wait for the client process, which runs in real time."""
    for _ in range(1000):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def exit_of(supervisor: Supervisor) -> None:
    assert supervisor.child is not None
    supervisor.child.wait(10)


def started(supervisor: Supervisor, caplog) -> None:
    wait_until(lambda: "ob: ready" in caplog.text)


def test_not_logged_in_needs_a_person(make, fake) -> None:
    with pytest.raises(NeedsPerson, match="not logged in"):
        make().round()
    assert fake.calls() == []


def test_not_set_up_needs_a_person_and_goes_on_after_setup(make, fake, state, caplog) -> None:
    caplog.set_level(logging.INFO)
    log_in(state)
    supervisor = make()
    for _ in range(2):
        with pytest.raises(NeedsPerson, match="not set up"):
            supervisor.round()
    fake.set_up()
    assert supervisor.round() is None
    started(supervisor, caplog)
    assert supervisor.child is not None


def test_missing_vault_needs_a_person(make, sync_config, state) -> None:
    sync_config.vault.path.rmdir()
    log_in(state)
    with pytest.raises(NeedsPerson, match="vault"):
        make().round()


def test_failed_install_is_retryable(make, state) -> None:
    def command() -> list[str]:
        raise InstallError("npm exited with code 1")

    log_in(state)
    with pytest.raises(RetryableFailure, match="not installed: npm"):
        make(command).round()


def test_options_are_applied_before_the_client_starts(
    make, fake, state, sync_config, clock, caplog
) -> None:
    caplog.set_level(logging.INFO)
    log_in(state)
    fake.set_up()
    supervisor = make()
    supervisor.round()
    started(supervisor, caplog)
    options, sync = (call["args"] for call in fake.calls())
    vault = str(sync_config.vault.path)
    assert options == [
        "sync-config",
        "--path",
        vault,
        "--mode",
        "bidirectional",
        "--conflict-strategy",
        "conflict",
        "--file-types",
        "image,audio,video,pdf,unsupported",
        "--configs",
        "app,appearance,hotkey,core-plugin,community-plugin",
        "--device-name",
        "muninn",
    ]
    assert sync == ["sync", "--path", vault, "--continuous"]
    # A young client says nothing new; one that stayed up is a success.
    assert supervisor.round() is None
    clock.advance(sync_config.sync.stable_after)
    assert supervisor.round() == []
    assert fake.commands() == ["sync-config", "sync"]


def test_environment_and_output(make, fake, state, caplog) -> None:
    caplog.set_level(logging.INFO)
    log_in(state)
    fake.set_up()
    fake.behave(output=["token is fake-session-token", "env-token-123"])
    config = load_config(
        {
            "MUNINN_CONFIG": str(state.parents[1] / "config.toml"),
            "OBSIDIAN_AUTH_TOKEN": "env-token-123",
        }
    )
    supervisor = make(config=config, environ={"PATH": "/usr/bin", "MUNINN_GIT_SSH_KEY": "key"})
    supervisor.round()
    started(supervisor, caplog)
    env = fake.calls()[-1]["env"]
    assert env["OBSIDIAN_AUTH_TOKEN"] == "env-token-123"
    assert env["XDG_CONFIG_HOME"] == str(state / "config")
    assert env["HOME"] == str(state / "home")
    assert "MUNINN_GIT_SSH_KEY" not in env
    assert "ob: token is ***" in caplog.text
    assert "env-token-123" not in caplog.text


def test_exiting_client_is_restarted_with_backoff_and_reported(
    make, fake, state, sync_config, clock
) -> None:
    log_in(state)
    fake.set_up()
    fake.behave(exit=1)
    supervisor = make()
    starts = lambda: fake.commands().count("sync")  # noqa: E731
    assert supervisor.round() is None
    for count, delay in ((1, 10), (2, 20), (3, 40)):
        exit_of(supervisor)
        report = supervisor.round()
        assert supervisor.child is None
        clock.advance(delay - 1)
        assert supervisor.round() == report
        assert starts() == count
        clock.advance(1)
        supervisor.round()
        assert supervisor.child is not None
    assert report is not None
    assert "keeps exiting (3 times" in report[0]
    # Once it stays up, the problem is gone.
    exit_of(supervisor)
    fake.behave()
    supervisor.round()
    clock.advance(sync_config.status.retry_max)
    supervisor.round()
    clock.advance(sync_config.sync.stable_after)
    assert supervisor.round() == []


def test_rejected_credentials_wait_for_setup(make, fake, state, clock) -> None:
    log_in(state)
    fake.set_up()
    fake.behave(exit=2)
    supervisor = make()
    supervisor.round()
    exit_of(supervisor)
    for _ in range(2):
        with pytest.raises(NeedsPerson, match="rejected"):
            supervisor.round()
        clock.advance(3600)
    assert fake.commands().count("sync") == 1
    fake.behave()
    (state / "setup-done").write_text("now")
    supervisor.round()
    wait_until(lambda: fake.commands().count("sync") == 2)


@pytest.mark.parametrize("ignore_term", [False, True])
def test_close_stops_the_client(make, fake, state, caplog, monkeypatch, ignore_term) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(client_module, "GRACE", 0.5)
    log_in(state)
    fake.set_up()
    fake.behave(ignore_term=ignore_term)
    supervisor = make()
    supervisor.round()
    started(supervisor, caplog)
    child = supervisor.child
    assert child is not None
    supervisor.close()
    assert child.returncode == (-9 if ignore_term else -15)


def test_only_one_client_runs(make, fake, state, caplog) -> None:
    caplog.set_level(logging.INFO)
    log_in(state)
    fake.set_up()
    first, second = make(), make()
    first.round()
    started(first, caplog)
    with pytest.raises(RetryableFailure, match="another client"):
        second.round()


def setup(config, state, clock, fake, say=lambda _: None, **kwargs) -> None:
    kwargs.setdefault("ask", lambda _: "Example Vault")
    run_setup(config, client_module.Paths(state), clock, fake.command, say=say, **kwargs)


def test_setup_logs_in_chooses_a_vault_and_applies_the_options(
    sync_config, state, clock, fake
) -> None:
    setup(sync_config, state, clock, fake)
    assert fake.commands() == ["login", "sync-list-remote", "sync-setup", "sync-config"]
    assert fake.calls()[2]["args"][1:3] == ["--vault", "Example Vault"]
    assert not any("--password" in call["args"] for call in fake.calls())
    assert (state / "setup-done").is_file()


def test_setup_with_token_and_configured_vault(sync_config, state, clock, fake) -> None:
    path = sync_config.path
    path.write_text(path.read_text() + '[sync]\nvault = "abc123"\n')
    config = load_config({"MUNINN_CONFIG": str(path), "OBSIDIAN_AUTH_TOKEN": "env-token"})
    setup(config, state, clock, fake)
    assert fake.commands() == ["sync-setup", "sync-config"]


def test_setup_stops_the_running_client_first(make, sync_config, state, clock, fake) -> None:
    log_in(state)
    fake.set_up()
    supervisor = make()
    supervisor.round()
    child = supervisor.child
    assert child is not None
    results, said = [], []
    clock.on_wait = lambda: results.append((supervisor.round(), child.poll() is not None))
    setup(sync_config, state, clock, fake, say=said.append)
    assert "goes on by itself" in said[-1]
    assert results == [(None, True)]
    assert fake.commands()[-1] == "sync-config"


def test_setup_gives_up_on_a_client_that_stays(sync_config, state, clock, fake, make) -> None:
    log_in(state)
    fake.set_up()
    make().round()
    with pytest.raises(SetupError, match="still running"):
        setup(sync_config, state, clock, fake)


def test_failed_login_stops_setup(sync_config, state, clock, fake) -> None:
    fake.behave(fail={"login": 2})
    with pytest.raises(SetupError, match="exit code 2"):
        setup(sync_config, state, clock, fake)
    assert not (state / "setup-done").exists()


def test_setup_needs_a_terminal(sync_config, capsys) -> None:
    assert main(["sync", "setup"]) == 1
    assert "terminal" in capsys.readouterr().err


@pytest.mark.parametrize("action", ["setup", "run"])
def test_dry_run_changes_nothing(sync_config, capsys, action) -> None:
    assert main(["sync", action, "--dry-run"]) == 0
    assert "would be installed" in capsys.readouterr().out
    assert not sync_config.state.folder.exists()
    assert not sync_config.status.folder.exists()


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ('conflict_strategy = "theirs"', "sync.conflict_strategy"),
        ('file_types = ["text"]', "sync.file_types"),
        ('config_categories = ["plugins"]', "sync.config_categories"),
        ("interval = 1", "sync.interval"),
        ('vault = ""', "sync.vault"),
    ],
)
def test_bad_options(sync_config, text, key) -> None:
    sync_config.path.write_text(sync_config.path.read_text() + f"[sync]\n{text}\n")
    with pytest.raises(ConfigError, match=key):
        load_config()


def test_runner_records_what_the_supervisor_says(make, sync_config, clock) -> None:
    from muninn.runner import JobRunner
    from muninn.status import read_status

    runner = JobRunner("sync", sync_config, clock, Redactor())
    assert runner.once(make().round).kind == "needs-person"
    status = read_status(sync_config.status.folder, "sync")
    assert status is not None
    assert "not logged in" in (status.needs_person or "")
