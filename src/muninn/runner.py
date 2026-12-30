"""Running a job's rounds: once, or in a loop with status file, health and endpoints.

A round is a function that does one pass of a job. It returns the list of open problems (empty if
all is well), or None if it did nothing and the previous state still holds. It raises
`RetryableFailure` when trying again may help, and `NeedsPerson` when it cannot continue until
someone acts.
"""

import logging
import signal
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal

from muninn.clock import Clock, SystemClock
from muninn.config import Config
from muninn.lock import LockHeld, file_lock
from muninn.redact import Redactor, setup_logging
from muninn.server import serve
from muninn.status import Failure, JobStatus, report, update_status

log = logging.getLogger(__name__)

BEAT = 30
"""Seconds between signs of life while waiting."""
GRACE = 300
"""Seconds of silence outside a round after which a job counts as gone."""


class RetryableFailure(Exception):
    """The round failed; the next one may succeed."""


class NeedsPerson(Exception):
    """The job cannot continue until a person does something."""


Round = Callable[[], Sequence[str] | None]


@dataclass(frozen=True)
class Outcome:
    kind: Literal["success", "skipped", "failure", "needs-person"]
    problems: tuple[str, ...] = ()
    reason: str | None = None
    failures: int = 0
    """Failed attempts in a row, this one included."""


class JobRunner:
    def __init__(
        self,
        job: str,
        config: Config,
        clock: Clock | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self.job = job
        self.config = config
        self.clock = clock or SystemClock()
        self.redactor = redactor or config.redactor()
        self.state_folder = config.state.job_folder(job)
        self.state_folder.mkdir(parents=True, exist_ok=True)
        self._deadline = self.clock.now() + timedelta(seconds=GRACE)

    def lock(self) -> AbstractContextManager[None]:
        """The job lock, held for each round. Raises `LockHeld` if another process has it."""
        return file_lock(self.state_folder / "lock")

    def healthy(self) -> bool:
        """False once a round has taken longer than the limit, or the loop has stopped beating."""
        return self.clock.now() <= self._deadline

    def once(self, round_: Round) -> Outcome:
        """Run one round under the job lock and record it. Raises `LockHeld`."""
        with self.lock():
            start = self.clock.now()
            limit = self.config.status.round_limit
            self._sign_of_life(limit, lambda status: replace(status, running_since=start))
            outcome = self._execute(round_)
            status = self._sign_of_life(GRACE, lambda status: self._apply(status, outcome))
        return replace(outcome, failures=status.failures if status else 0)

    def loop(self, round_: Round, interval: float) -> None:
        """Run rounds until the clock is stopped: every `interval` s, backing off on failure."""
        self._recover()
        failures = 0
        while not self.clock.stopped:
            try:
                outcome = self.once(round_)
            except LockHeld as error:
                log.info("skipping a round: %s", error)
                outcome = None
            delay = interval
            if outcome is not None and outcome.kind == "failure":
                # Counted here too, in case the status file cannot be written.
                failures = max(failures + 1, outcome.failures)
                longest = max(self.config.status.retry_max, interval)
                delay = min(interval * 2 ** min(failures - 1, 30), longest)
            elif outcome is not None:
                failures = 0
            self._sleep(delay)

    def run(self, round_: Round, interval: float) -> None:
        """What `muninn <job> run` does: endpoints, signal handling and the loop."""
        setup_logging(self.redactor)
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, lambda *_: self.clock.stop())
        server = serve(
            self.config.status.port(self.job),
            {"/health": self._health_check, "/status": self._status_check},
        )
        try:
            self.loop(round_, interval)
        finally:
            server.shutdown()
            server.server_close()

    def _health_check(self) -> tuple[bool, dict]:
        healthy = self.healthy()
        return healthy, {"healthy": healthy}

    def _status_check(self) -> tuple[bool, dict]:
        body = report(self.config, self.clock.now())
        return body["ok"], body

    def _execute(self, round_: Round) -> Outcome:
        try:
            problems = round_()
        except NeedsPerson as error:
            reason = self.redactor(str(error))
            log.warning("needs a person: %s", reason)
            return Outcome("needs-person", reason=reason)
        except RetryableFailure as error:
            reason = self.redactor(str(error))
            log.warning("round failed: %s", reason)
            return Outcome("failure", reason=reason)
        except Exception as error:
            log.exception("round failed unexpectedly")
            reason = self.redactor(f"unexpected {type(error).__name__}: {error}")
            return Outcome("failure", reason=reason)
        if problems is None:
            return Outcome("skipped")
        return Outcome("success", problems=tuple(self.redactor(p) for p in problems))

    def _apply(self, status: JobStatus, outcome: Outcome) -> JobStatus:
        now = self.clock.now()
        status = replace(status, running_since=None)
        if outcome.kind == "success":
            return replace(
                status,
                last_success=now,
                failures=0,
                problems=outcome.problems,
                needs_person=None,
            )
        if outcome.kind == "skipped":
            return status
        failure = Failure(now, outcome.reason or "")
        if outcome.kind == "needs-person":
            return replace(status, last_failure=failure, needs_person=outcome.reason)
        return replace(status, last_failure=failure, failures=status.failures + 1)

    def _recover(self) -> None:
        """Count a round that never ended (crash, kill, hang) as a failed attempt."""

        def interrupted(status: JobStatus) -> JobStatus:
            if status.running_since is None:
                return status
            return self._apply(status, Outcome("failure", reason="the last round did not finish"))

        try:
            with self.lock():
                self._sign_of_life(GRACE, interrupted)
        except LockHeld:
            self._sign_of_life(GRACE)

    def _sleep(self, seconds: float) -> None:
        while seconds > 0 and not self.clock.stopped:
            self._sign_of_life(GRACE)
            step = min(seconds, BEAT)
            self.clock.wait(step)
            seconds -= step

    def _sign_of_life(
        self, expect: float, change: Callable[[JobStatus], JobStatus] = lambda status: status
    ) -> JobStatus | None:
        """Renew the heartbeat and the status file; the next sign is due within `expect` s."""
        now = self.clock.now()
        self._deadline = now + timedelta(seconds=expect)
        try:
            return update_status(
                self.config.status.folder,
                self.job,
                lambda status: replace(change(status), updated=now, expected_by=self._deadline),
                now=now,
                lock=self.state_folder / "status.lock",
                redactor=self.redactor,
            )
        except OSError:
            # The job goes on; `/status` will report it as overdue.
            log.exception("cannot write the status file")
            return None
