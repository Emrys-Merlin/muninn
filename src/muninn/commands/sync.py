"""`muninn sync`: set up and run Obsidian Sync."""

import argparse
import os
import shlex
import sys

from muninn.clock import SystemClock
from muninn.config import Config, load_config
from muninn.lock import LockHeld
from muninn.runner import JobRunner
from muninn.sync.client import Paths, Supervisor, child_env, logged_in, options_args
from muninn.sync.install import Installer, InstallError
from muninn.sync.setup import SetupError, run_setup


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("sync", help="sync the vault with Obsidian Sync")
    commands = parser.add_subparsers(metavar="action", required=True)
    for name, function, text in (
        ("setup", setup, "log in, choose the remote vault and apply the options (interactive)"),
        ("run", run, "keep the Obsidian client running"),
    ):
        action = commands.add_parser(name, help=text)
        action.add_argument(
            "--dry-run", action="store_true", help="show what would happen and change nothing"
        )
        action.set_defaults(run=function)


def _installer(config: Config, paths: Paths) -> Installer:
    return Installer(paths.client, child_env(config, paths, os.environ))


def _dry_run(config: Config, action: str) -> int:
    paths = Paths(config.state.job_folder("sync"))
    try:
        installer = _installer(config, paths)
        installed = paths.client.is_dir() and installer.installed()
    except InstallError as error:
        print(f"cannot look for the client: {error}")
        return 1
    print(f"client: {'installed' if installed else 'would be installed'} in {paths.client}")
    print(f"login: {'present' if logged_in(config, paths) else 'missing'}")
    if action == "setup":
        print("would run: ob login, ob sync-list-remote, ob sync-setup")
    print(f"would run: ob {shlex.join(options_args(config))}")
    if action == "run":
        print(f"would run: ob sync --path {shlex.quote(str(config.vault.path))} --continuous")
    return 0


def run(args: argparse.Namespace) -> int:
    config = load_config()
    if args.dry_run:
        return _dry_run(config, "run")
    runner = JobRunner("sync", config)
    installer = _installer(config, Paths(runner.state_folder))
    supervisor = Supervisor(
        config, runner.state_folder, runner.clock, runner.redactor, installer.command
    )
    try:
        runner.run(supervisor.round, config.sync.interval)
    finally:
        supervisor.close()
    return 0


def setup(args: argparse.Namespace) -> int:
    config = load_config()
    if args.dry_run:
        return _dry_run(config, "setup")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(
            "muninn: sync setup needs a terminal (e.g. `podman exec -it <container> muninn sync "
            "setup`)",
            file=sys.stderr,
        )
        return 1
    paths = Paths(config.state.job_folder("sync"))
    try:
        paths.home.mkdir(parents=True, exist_ok=True)
        run_setup(config, paths, SystemClock(), _installer(config, paths).command)
    except (SetupError, InstallError, LockHeld, OSError) as error:
        print(f"muninn: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt, EOFError:
        print("\nmuninn: setup aborted", file=sys.stderr)
        return 1
    return 0
