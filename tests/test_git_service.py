"""`muninn git run`: interval, back-off, recovery, stop and the endpoints, on a fixed clock."""

import json
import signal
from collections.abc import Callable, Generator
from http.client import HTTPConnection

import pytest
from fakes import START
from vaults import World

from muninn.cli import main
from muninn.git.repo import Repo
from muninn.lock import file_lock
from muninn.runner import JobRunner
from muninn.server import serve
from muninn.status import evaluate, read_status

SEED = {"Note.md": "one\n"}


@pytest.fixture(autouse=True)
def _signals() -> Generator[None]:
    previous = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGINT)}
    yield
    for number, handler in previous.items():
        signal.signal(number, handler)


class Service:
    """Runs `muninn git run`, doing things at the start of a wait after a round."""

    def __init__(self, world: World, monkeypatch) -> None:
        self.world = world
        self.rounds: list[float] = []
        self.port = 0
        original = Repo.prepare

        def prepare(repo: Repo) -> None:
            self.rounds.append((world.clock.now() - START).total_seconds())
            original(repo)

        def local(_port: int, routes):
            server = serve(0, routes, "127.0.0.1")
            self.port = server.server_address[1]
            return server

        monkeypatch.setattr(Repo, "prepare", prepare)
        monkeypatch.setattr("muninn.runner.serve", local)

    def run(self, *steps: Callable[[], None]) -> None:
        """One step after each round, then stop."""
        done = 0

        def on_wait() -> None:
            nonlocal done
            if len(self.rounds) <= done:
                return
            if done == len(steps):
                self.world.clock.stop()
                return
            done += 1
            steps[done - 1]()

        self.world.clock.on_wait = on_wait
        assert main(["git", "run"]) == 0

    def get(self, path: str) -> tuple[int, dict]:
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()


@pytest.fixture
def service(cli: World, monkeypatch) -> Service:
    cli.write(SEED)
    cli.sync.adopt()
    return Service(cli, monkeypatch)


def nothing() -> None:
    pass


def test_interval_and_both_directions(service: Service) -> None:
    world = service.world
    service.run(
        lambda: world.write({"Vault.md": "v"}),
        lambda: world.commit({"Remote.md": "r"}),
        nothing,
    )
    assert service.rounds == [0, 60, 120, 180]
    assert world.files() == world.tracked() == {**SEED, "Vault.md": "v", "Remote.md": "r"}


def test_backs_off_and_recovers(service: Service) -> None:
    world = service.world
    away = world.remote.with_name("away.git")
    seen = []

    def check() -> None:
        seen.append((service.get("/health")[0], service.get("/status")[0]))

    def back() -> None:
        check()
        away.rename(world.remote)

    world.remote.rename(away)
    world.write({"Note.md": "offline\n"})
    service.run(check, check, back, check)
    # 60, 120 and 240 s after a failure, and the interval again after a success.
    assert service.rounds == [0, 60, 180, 420, 480]
    assert seen == [(200, 200), (200, 200), (200, 503), (200, 200)]
    assert world.tracked() == {"Note.md": "offline\n"}


def test_waits_for_adoption_in_the_same_container(cli: World, monkeypatch) -> None:
    cli.write(SEED)
    cli.commit({"Remote.md": "r"})
    service = Service(cli, monkeypatch)
    seen = []

    def adopt() -> None:
        seen.append((service.get("/health"), service.get("/status")))
        before = len(service.rounds)
        assert main(["git", "adopt", "--keep-all"]) == 0
        del service.rounds[before:]

    service.run(adopt, lambda: seen.append(service.get("/status")))
    (health, status), after = seen
    assert health == (200, {"healthy": True})
    assert status[0] == 503
    assert "muninn git adopt" in status[1]["reasons"][0]["reason"]
    assert after == (200, {"ok": True, "reasons": []})
    assert cli.files() == cli.tracked() == {**SEED, "Remote.md": "r"}


def test_conflict_is_red_until_the_copy_is_gone(service: Service) -> None:
    world = service.world
    copy = "Note (conflict 2026-01-31T12-00-00).md"
    seen = []

    def status() -> None:
        seen.append(service.get("/status"))

    def settle() -> None:
        status()
        world.write({copy: None})

    world.write({"Note.md": "vault\n"})
    world.commit({"Note.md": "remote\n"})
    service.run(status, settle, status)
    red = (503, {"ok": False, "reasons": [{"job": "git", "reason": f"open conflict: {copy}"}]})
    assert seen == [red, red, (200, {"ok": True, "reasons": []})]


def test_skips_a_round_while_another_process_works(service: Service) -> None:
    world = service.world
    world.write({"Note.md": "changed\n"})
    runner = JobRunner("git", world.config, world.clock)
    with file_lock(runner.state_folder / "lock"):
        world.clock.on_wait = world.clock.stop
        runner.loop(world.sync.round, 60)
    assert world.tracked() == SEED


@pytest.mark.parametrize("command", ["ls-remote", "push"])
def test_stop_cuts_off_the_network(service: Service, monkeypatch, tmp_path, command) -> None:
    """A stop during a fetch or push abandons the round; the next start makes good for it."""
    world = service.world
    world.write({"Note.md": "changed\n"})
    wait = Repo._wait

    def stop_while_waiting(repo: Repo, process, input, interruptible):
        if command in process.args:
            world.clock.stop()
        return wait(repo, process, input, interruptible)

    with monkeypatch.context() as patch:
        patch.setattr(Repo, "_wait", stop_while_waiting)
        service.run()
    status = read_status(world.config.status.folder, "git")
    assert status is not None
    assert (status.failures, status.running_since) == (0, None)
    assert evaluate(world.config, world.clock.now()) == []
    assert world.files() == {"Note.md": "changed\n"}
    world.clock._stopped = False
    world.restart().round()
    assert world.tracked() == {"Note.md": "changed\n"}


def test_stop_does_not_interrupt_applying(service: Service, monkeypatch) -> None:
    world = service.world
    world.commit({"Remote.md": "r", "Note.md": "remote\n"})
    fetch = Repo.fetch

    def stop_after(repo: Repo) -> str | None:
        commit = fetch(repo)
        world.clock.stop()
        return commit

    monkeypatch.setattr(Repo, "fetch", stop_after)
    service.run()
    assert world.files() == {"Remote.md": "r", "Note.md": "remote\n"}
    assert evaluate(world.config, world.clock.now()) == []


def test_bad_config_ends_the_start(cli: World, capsys) -> None:
    text = cli.config.path.read_text()
    cli.config.path.write_text(text.replace("remote =", "# remote ="))
    assert main(["git", "run"]) == 1
    assert "git.remote is not set" in capsys.readouterr().err
