"""The loop: intervals, back-off, lock, heartbeat, crash windows and the endpoints."""

import json
import os
import signal
from dataclasses import replace
from http.client import HTTPConnection
from itertools import pairwise

import pytest
from fakes import START, FakeClock

from muninn.cli import main
from muninn.clock import SystemClock
from muninn.config import Config
from muninn.lock import LockHeld
from muninn.runner import BEAT, JobRunner, RetryableFailure
from muninn.server import serve
from muninn.status import evaluate, read_status


@pytest.fixture
def runner(config: Config, clock: FakeClock) -> JobRunner:
    return JobRunner("git", config, clock)


def run_rounds(runner: JobRunner, outcomes: list, interval: float = 60) -> list[float]:
    """Loop over `outcomes`, then stop. Returns when each round started, in seconds."""
    starts = []

    def round_():
        starts.append((runner.clock.now() - START).total_seconds())
        outcome = outcomes[len(starts) - 1]
        if len(starts) == len(outcomes):
            runner.clock.stop()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    runner.loop(round_, interval)
    return starts


def test_interval_and_back_off_up_to_the_cap(config, clock) -> None:
    config = replace(config, status=replace(config.status, retry_max=200))
    runner = JobRunner("git", config, clock)
    error = RetryableFailure("down")
    starts = run_rounds(runner, [[], error, error, error, error, [], []])
    assert [b - a for a, b in pairwise(starts)] == [60, 60, 120, 200, 200, 60]


def test_heartbeat_stays_fresh_while_waiting(runner, clock) -> None:
    def check() -> None:
        assert runner.healthy()
        assert evaluate(runner.config, clock.now()) == []

    clock.on_wait = check
    run_rounds(runner, [[], []], interval=3600)
    assert max(clock.waits) == BEAT
    assert sum(clock.waits) == 3600


def test_hung_round_turns_health_and_status_red(runner, clock) -> None:
    def round_() -> list[str]:
        clock.advance(runner.config.status.round_limit)
        assert runner.healthy()
        assert evaluate(runner.config, clock.now()) == []
        clock.advance(1)
        assert not runner.healthy()
        assert evaluate(runner.config, clock.now())
        return []

    runner.once(round_)
    assert runner.healthy()


def test_round_cut_off_counts_as_a_failure(runner, config, clock) -> None:
    class Killed(BaseException):
        pass

    def killed() -> list[str]:
        raise Killed

    for _ in range(3):
        with pytest.raises(Killed):
            runner.once(killed)
        # The next process finds the unfinished round.
        restarted = JobRunner("git", config, clock)
        restarted._recover()
    status = read_status(config.status.folder, "git")
    assert status is not None
    assert status.failures == 3
    assert status.running_since is None


def test_restart_keeps_the_state(runner, config, clock) -> None:
    runner.once(lambda: ["conflict"])
    JobRunner("git", config, clock)._recover()
    status = read_status(config.status.folder, "git")
    assert status is not None
    assert (status.problems, status.last_success, status.failures) == (("conflict",), START, 0)


def test_one_round_at_a_time(runner, config, clock) -> None:
    other = JobRunner("git", config, clock)

    def round_() -> list[str]:
        with pytest.raises(LockHeld):
            other.once(lambda: [])
        return []

    runner.once(round_)
    other.once(lambda: [])


def test_loop_skips_a_round_while_the_lock_is_held(runner, clock) -> None:
    calls = []
    with runner.lock():
        clock.on_wait = clock.stop
        runner.loop(lambda: calls.append(1), 10)
    assert calls == []


def test_unwritable_status_folder_does_not_stop_the_job(runner) -> None:
    runner.config.status.folder.write_text("a file, not a folder")
    assert runner.once(lambda: []).kind == "success"


def get(port: int, path: str) -> tuple[int, dict]:
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", path)
    response = connection.getresponse()
    body = response.read()
    connection.close()
    return response.status, json.loads(body) if response.status != 404 else {}


def test_endpoints(runner, clock) -> None:
    server = serve(
        0,
        {"/health": runner._health_check, "/status": runner._status_check},
        host="127.0.0.1",
    )
    port = server.server_address[1]
    try:
        assert get(port, "/health") == (200, {"healthy": True})
        assert get(port, "/status")[0] == 503
        runner.once(lambda: [])
        assert get(port, "/status") == (200, {"ok": True, "reasons": []})
        assert get(port, "/other")[0] == 404
        clock.advance(10_000)
        assert get(port, "/health")[0] == 503
    finally:
        server.shutdown()
        server.server_close()


def test_health_command(config, capsys) -> None:
    server = serve(0, {"/health": lambda: (True, {})}, host="127.0.0.1")
    path = config.path
    text = path.read_text() + f"git_port = {server.server_address[1]}\n"
    path.write_text(text)
    try:
        assert main(["health", "git"]) == 0
    finally:
        server.shutdown()
        server.server_close()
    assert main(["health", "git"]) == 1
    assert "no answer" in capsys.readouterr().out


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_signal_stops_the_run(config, number, monkeypatch) -> None:
    previous = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGINT)}
    monkeypatch.setattr("muninn.runner.serve", lambda port, routes: serve(0, routes, "127.0.0.1"))
    monkeypatch.setattr("muninn.runner.setup_logging", lambda redactor: None)
    runner = JobRunner("git", config, SystemClock())
    try:
        runner.run(lambda: os.kill(os.getpid(), number), 3600)
    finally:
        for n, handler in previous.items():
            signal.signal(n, handler)
    assert runner.clock.stopped
