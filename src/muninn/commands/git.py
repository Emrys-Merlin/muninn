"""`muninn git`: sync the vault with a Git remote."""

import argparse
import sys
from collections.abc import Callable, Sequence

from muninn.clock import Clock, SystemClock
from muninn.config import Config, ConfigError, load_config
from muninn.git.sync import GitSync
from muninn.lock import LockHeld
from muninn.redact import setup_logging
from muninn.runner import JobRunner, NeedsPerson, Outcome, RetryableFailure, Round

LOCK_TRIES = 60
"""Seconds to wait for another muninn process to finish its round."""


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("git", help="sync the vault with a Git remote")
    commands = parser.add_subparsers(metavar="command", required=True)
    once = commands.add_parser("once", help="sync once and exit")
    _add_round_options(once)
    once.set_defaults(run=lambda args: run_once(args, SystemClock()))


def _add_round_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dry-run", action="store_true", help="show what would happen and change nothing"
    )
    parser.add_argument(
        "--allow-deletions",
        type=_count,
        default=0,
        metavar="N",
        help="allow up to N deleted files in this round, for a large clean-up you made on purpose",
    )


def _count(text: str) -> int:
    if (number := int(text)) < 0:
        raise ValueError
    return number


def run_once(args: argparse.Namespace, clock: Clock) -> int:
    config = _load()
    sync = GitSync(config, clock)
    if args.dry_run:
        return _dry_run(config, sync, lambda rehearsal: rehearsal.round(args.allow_deletions))
    return _report(_attempt(config, clock, sync, lambda: sync.round(args.allow_deletions)))


def _load() -> Config:
    config = load_config()
    config.require("git")
    if config.state.folder.resolve().is_relative_to(config.vault.path.resolve()):
        raise ConfigError("state.folder: must not be inside the vault")
    setup_logging(config.redactor())
    return config


def _attempt(config: Config, clock: Clock, sync: GitSync, round_: Round) -> Outcome | None:
    """Run a round as soon as no other process works and the vault is quiet."""
    runner = JobRunner("git", config, clock)
    tries = 0
    while not clock.stopped:
        try:
            outcome = runner.once(round_)
        except LockHeld as error:
            tries += 1
            if tries >= LOCK_TRIES:
                print(f"muninn: {error}", file=sys.stderr)
                return None
            clock.wait(1)
            continue
        if outcome.kind != "skipped":
            return outcome
        print(f"waiting {sync.pause:.0f} s for the vault to be quiet", file=sys.stderr)
        clock.wait(sync.pause)
    return None


def _report(outcome: Outcome | None) -> int:
    if outcome is None:
        return 1
    for problem in outcome.problems:
        print(f"open problem: {problem}")
    if outcome.reason:
        print(f"muninn: {outcome.reason}", file=sys.stderr)
    return 0 if outcome.kind == "success" else 1


def _dry_run(
    config: Config, sync: GitSync, round_: Callable[[GitSync], Sequence[str] | None]
) -> int:
    redactor = config.redactor()
    with sync.rehearsal() as rehearsal:
        try:
            problems = round_(rehearsal)
        except (NeedsPerson, RetryableFailure) as error:
            print(f"muninn: {redactor(str(error))}", file=sys.stderr)
            return 1
        for line in rehearsal.plan or ["nothing to do"]:
            print(line)
        for problem in problems or ():
            print(f"open problem: {redactor(problem)}")
    return 0
