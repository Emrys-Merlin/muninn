"""The status files, one per job, and what `/status` makes of them."""

import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from muninn.atomic import atomic_write
from muninn.config import Config
from muninn.lock import file_lock
from muninn.redact import Redactor

log = logging.getLogger(__name__)


class DamagedStatus(Exception):
    """A status file exists but cannot be understood."""


@dataclass(frozen=True)
class Failure:
    at: datetime
    reason: str


@dataclass(frozen=True)
class JobStatus:
    updated: datetime
    expected_by: datetime
    """A job that has not written again by then is overdue."""
    last_success: datetime | None = None
    last_failure: Failure | None = None
    failures: int = 0
    """Failed attempts in a row."""
    problems: tuple[str, ...] = ()
    needs_person: str | None = None
    running_since: datetime | None = None


def _encode(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(value)


def _time(value: Any) -> datetime:
    time = datetime.fromisoformat(value)
    if time.tzinfo is None:
        raise ValueError("time without a zone")
    return time


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("not a string")
    return value


def _optional[T](parse: Callable[[Any], T], value: Any) -> T | None:
    return None if value is None else parse(value)


def _decode(data: Any) -> JobStatus:
    failure = data["last_failure"]
    if type(data["failures"]) is not int or not isinstance(data["problems"], list):
        raise ValueError("wrong type")
    return JobStatus(
        updated=_time(data["updated"]),
        expected_by=_time(data["expected_by"]),
        last_success=_optional(_time, data["last_success"]),
        last_failure=None
        if failure is None
        else Failure(_time(failure["at"]), _text(failure["reason"])),
        failures=data["failures"],
        problems=tuple(_text(problem) for problem in data["problems"]),
        needs_person=_optional(_text, data["needs_person"]),
        running_since=_optional(_time, data["running_since"]),
    )


def read_status(folder: Path, job: str) -> JobStatus | None:
    """The status of `job`, or None if it never wrote one. Raises `DamagedStatus`."""
    try:
        return _decode(json.loads((folder / f"{job}.json").read_bytes()))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise DamagedStatus(f"cannot read the status file of {job}") from error


def update_status(
    folder: Path,
    job: str,
    change: Callable[[JobStatus], JobStatus],
    *,
    now: datetime,
    lock: Path,
    redactor: Redactor,
) -> JobStatus:
    """Read, change and write the status of `job`, holding `lock`. A damaged file is replaced."""
    with file_lock(lock, blocking=True):
        try:
            status = read_status(folder, job)
        except DamagedStatus:
            log.warning("replacing the damaged status file of %s", job)
            status = None
        status = change(status or JobStatus(updated=now, expected_by=now))
        status = replace(
            status,
            problems=tuple(redactor(problem) for problem in status.problems),
            needs_person=_optional(redactor, status.needs_person),
            last_failure=status.last_failure
            and Failure(status.last_failure.at, redactor(status.last_failure.reason)),
        )
        folder.mkdir(parents=True, exist_ok=True)
        data = json.dumps(asdict(status), default=_encode, indent=2)
        atomic_write(folder / f"{job}.json", data.encode() + b"\n")
    return status


@dataclass(frozen=True)
class Reason:
    job: str
    reason: str


def _job_reasons(status: JobStatus, attempts: int, now: datetime) -> list[str]:
    reasons = []
    if status.needs_person is not None:
        reasons.append(f"needs a person: {status.needs_person}")
    reasons += status.problems
    if status.failures >= attempts:
        last = status.last_failure.reason if status.last_failure else "unknown reason"
        reasons.append(f"failed {status.failures} times in a row: {last}")
    if now > status.expected_by:
        reasons.append(f"overdue: no sign of life since {status.updated.isoformat()}")
    return reasons


def evaluate(config: Config, now: datetime) -> list[Reason]:
    """Why `/status` is red: empty if every expected job is fine."""
    reasons = []
    for job in config.status.jobs:
        try:
            status = read_status(config.status.folder, job)
        except DamagedStatus:
            reasons.append(Reason(job, "damaged status file"))
            continue
        if status is None:
            reasons.append(Reason(job, "no status file: the job never started"))
            continue
        found = _job_reasons(status, config.status.attempts, now)
        reasons += [Reason(job, reason) for reason in found]
    return reasons


def report(config: Config, now: datetime) -> dict[str, Any]:
    """The body of `/status`."""
    reasons = evaluate(config, now)
    return {"ok": not reasons, "reasons": [asdict(reason) for reason in reasons]}
