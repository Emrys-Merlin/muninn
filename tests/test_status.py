"""What `/status` reports, from status files written by the runner."""

import json
from dataclasses import replace

import pytest
from fakes import FakeClock

from muninn.cli import main
from muninn.config import Config, ConfigError, load_config
from muninn.runner import GRACE, JobRunner, NeedsPerson, RetryableFailure
from muninn.status import evaluate, read_status


@pytest.fixture
def runner(config: Config, clock: FakeClock) -> JobRunner:
    return JobRunner("git", config, clock)


def reasons(runner: JobRunner) -> list[str]:
    return [r.reason for r in evaluate(runner.config, runner.clock.now())]


def fail() -> list[str]:
    raise RetryableFailure("remote unreachable")


def test_all_fine(runner) -> None:
    runner.once(lambda: [])
    assert reasons(runner) == []
    status = read_status(runner.config.status.folder, "git")
    assert status is not None
    assert status.last_success == runner.clock.now()
    assert status.running_since is None


def test_failure_turns_red_only_after_the_attempts(runner) -> None:
    runner.once(fail)
    runner.once(fail)
    assert reasons(runner) == []
    runner.once(fail)
    assert reasons(runner) == ["failed 3 times in a row: remote unreachable"]
    runner.once(lambda: [])
    assert reasons(runner) == []


def test_open_problem_is_red_at_once_and_survives_failures(runner) -> None:
    runner.once(lambda: ["conflict copy: Note (conflict).md"])
    assert reasons(runner) == ["conflict copy: Note (conflict).md"]
    runner.once(fail)
    runner.once(lambda: None)
    assert reasons(runner) == ["conflict copy: Note (conflict).md"]
    runner.once(lambda: [])
    assert reasons(runner) == []


def test_needs_person_is_red_at_once_until_a_success(runner) -> None:
    def round_() -> list[str]:
        raise NeedsPerson("run `muninn git adopt`")

    assert runner.once(round_).kind == "needs-person"
    assert reasons(runner) == ["needs a person: run `muninn git adopt`"]
    runner.once(lambda: [])
    assert reasons(runner) == []


def test_unexpected_exception_is_a_failure(runner) -> None:
    def round_() -> list[str]:
        raise KeyError("x")

    outcome = runner.once(round_)
    assert (outcome.kind, outcome.failures) == ("failure", 1)
    assert outcome.reason == "unexpected KeyError: 'x'"


def test_overdue(runner, clock) -> None:
    runner.once(lambda: [])
    clock.advance(GRACE)
    assert reasons(runner) == []
    clock.advance(1)
    assert reasons(runner)[0].startswith("overdue: no sign of life since 2026-01-31T12:00:00")


def test_job_never_started(runner) -> None:
    assert reasons(runner) == ["no status file: the job never started"]


def test_only_expected_jobs_count(runner) -> None:
    config = replace(runner.config, status=replace(runner.config.status, jobs=()))
    assert evaluate(config, runner.clock.now()) == []


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        "{}",
        '{"updated": "x"}',
        "\udcff",
    ],
)
def test_damaged_status_file(runner, content) -> None:
    folder = runner.config.status.folder
    folder.mkdir()
    (folder / "git.json").write_bytes(content.encode(errors="surrogateescape"))
    assert reasons(runner) == ["damaged status file"]
    runner.once(lambda: [])
    assert reasons(runner) == []


def test_time_without_zone_is_damaged(runner) -> None:
    runner.once(lambda: [])
    path = runner.config.status.folder / "git.json"
    data = json.loads(path.read_text())
    path.write_text(json.dumps(data | {"expected_by": "2026-01-31T12:00:00"}))
    assert reasons(runner) == ["damaged status file"]


@pytest.mark.parametrize("error", [NeedsPerson, RetryableFailure, RuntimeError])
def test_reasons_contain_no_secrets(runner, error, caplog) -> None:
    def round_() -> list[str]:
        raise error("auth with hunter2 failed for https://me:pw@example.com/v.git")

    for _ in range(3):
        runner.once(round_)
    text = (runner.config.status.folder / "git.json").read_text() + " ".join(reasons(runner))
    assert "hunter2" not in text
    assert "me:pw" not in text
    assert "***@example.com" in text


def test_problems_contain_no_secrets(runner) -> None:
    runner.once(lambda: ["token hunter2 rejected"])
    assert reasons(runner) == ["token *** rejected"]


def test_status_command(runner, capsys) -> None:
    assert main(["status"]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "ok": False,
        "reasons": [{"job": "git", "reason": "no status file: the job never started"}],
    }


@pytest.mark.parametrize(
    "text",
    [
        "[status]\njobs = ['mail']",
        "[status]\njobs = ['git', 'git']",
        "[status]\nattempts = 0",
        "[status]\ngit_port = 70000",
        "[status]\ngit_port = 8081",
        "[status]\nfolder = 'x'",
        "[state]\nfolder = 'x'",
    ],
)
def test_bad_status_config(tmp_path, text) -> None:
    path = tmp_path / "bad.toml"
    path.write_text(text)
    with pytest.raises(ConfigError):
        load_config({"MUNINN_CONFIG": str(path)})
