"""`muninn git`: sync the vault with a Git remote."""

import argparse
import sys
from collections.abc import Callable, Sequence

from muninn.clock import Clock, SystemClock
from muninn.config import Config, ConfigError, load_config
from muninn.git.scope import show
from muninn.git.sync import Differences, GitSync
from muninn.lock import LockHeld
from muninn.redact import setup_logging
from muninn.runner import JobRunner, NeedsPerson, RetryableFailure, Round

LOCK_TRIES = 60
"""Seconds to wait for another muninn process to finish its round."""


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("git", help="sync the vault with a Git remote")
    commands = parser.add_subparsers(metavar="command", required=True)
    once = commands.add_parser("once", help="sync once and exit")
    _add_round_options(once)
    once.set_defaults(run=lambda args: run_once(args, SystemClock()))
    service = commands.add_parser("run", help="sync until stopped")
    service.set_defaults(run=lambda _args: run_service(SystemClock()))
    adopt = commands.add_parser(
        "adopt",
        help="connect the vault to the repository for the first time",
        description="Connects the vault to the repository. If the repository already has files, "
        "it only lists the differences until one of --base and --keep-all is given.",
    )
    choice = adopt.add_mutually_exclusive_group()
    choice.add_argument(
        "--base",
        metavar="COMMIT",
        help="the vault last matched this commit; merge everything since then",
    )
    choice.add_argument(
        "--keep-all",
        action="store_true",
        help="keep all files of both sides; where they differ, keep both versions",
    )
    _add_round_options(adopt)
    adopt.set_defaults(run=lambda args: run_adopt(args, SystemClock()))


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
        try:
            with sync.rehearsal() as rehearsal:
                _print_plan(rehearsal, rehearsal.round(args.allow_deletions))
        except (NeedsPerson, RetryableFailure) as error:
            return _fail(config, error)
        return 0
    return _record(config, clock, sync, lambda: sync.round(args.allow_deletions))


def run_service(clock: Clock) -> int:
    config = _load()
    # The same clock for both: stopping it also ends a fetch or push that is under way.
    sync = GitSync(config, clock)
    JobRunner("git", config, clock).run(sync.round, config.git.interval)
    return 0


def run_adopt(args: argparse.Namespace, clock: Clock) -> int:
    config = _load()
    sync = GitSync(config, clock)
    chosen = args.base or args.keep_all

    def adopt(sync: GitSync) -> Sequence[str] | None:
        return sync.adopt(args.base, keep_all=args.keep_all, allow_deletions=args.allow_deletions)

    # The rehearsal comes first in any case: a wrong choice fails before anything is changed, and a
    # refusal is not recorded in the status of a job that is fine.
    try:
        if not args.dry_run:
            _patiently(clock, lambda: _prefetch(config, clock, sync))
        with sync.rehearsal() as rehearsal:
            # An empty remote leaves no choice.
            if not chosen and (differences := rehearsal.compare()):
                _print_differences(differences)
                return 0
            problems = adopt(rehearsal)
            if args.dry_run:
                _print_plan(rehearsal, problems)
                return 0
    except (LockHeld, NeedsPerson, RetryableFailure) as error:
        return _fail(config, error)
    return _record(config, clock, sync, lambda: adopt(sync))


def _load() -> Config:
    config = load_config()
    config.require("git")
    if config.state.folder.resolve().is_relative_to(config.vault.path.resolve()):
        raise ConfigError("state.folder: must not be inside the vault")
    setup_logging(config.redactor())
    return config


def _patiently[T](clock: Clock, work: Callable[[], T]) -> T:
    """Do `work` as soon as no other muninn process holds the lock."""
    for _ in range(LOCK_TRIES):
        try:
            return work()
        except LockHeld:
            clock.wait(1)
    return work()


def _prefetch(config: Config, clock: Clock, sync: GitSync) -> None:
    with JobRunner("git", config, clock).lock():
        sync.prefetch()


def _record(config: Config, clock: Clock, sync: GitSync, round_: Round) -> int:
    """Run a round as soon as the vault is quiet, record it and print the result."""
    runner = JobRunner("git", config, clock)
    while True:
        try:
            outcome = _patiently(clock, lambda: runner.once(round_))
        except LockHeld as error:
            return _fail(config, error)
        if outcome.kind != "skipped":
            break
        print(f"waiting {sync.pause:.0f} s for the vault to be quiet", file=sys.stderr)
        clock.wait(sync.pause)
    for problem in outcome.problems:
        print(f"open problem: {problem}")
    if outcome.kind == "success":
        return 0
    print(f"muninn: {outcome.reason}", file=sys.stderr)
    return 1


def _fail(config: Config, error: Exception) -> int:
    print(f"muninn: {config.redactor()(str(error))}", file=sys.stderr)
    return 1


def _print_plan(rehearsal: GitSync, problems: Sequence[str] | None) -> None:
    for line in rehearsal.plan or ["nothing to do"]:
        print(line)
    for problem in problems or ():
        print(f"open problem: {problem}")


def _print_differences(differences: Differences) -> None:
    for title, paths in (
        ("Only in the vault", differences.vault),
        ("Only in the repository", differences.repository),
        ("Different in both", differences.both),
    ):
        print(f"{title}: {len(paths)}")
        for path in paths:
            print(f"  {show(path)}")
    for problem in differences.problems:
        print(f"open problem: {problem}")
    print("\nNothing was changed. To connect the two, run `muninn git adopt` with one of:")
    print("  --base COMMIT  if you know the commit that the vault last matched")
    print("  --keep-all     to keep all files, and both versions where they differ")
