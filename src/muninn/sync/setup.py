"""`muninn sync setup`: log in, choose the remote vault and apply the options.

The client asks for password, two-factor code and encryption password itself, on the terminal, so
no secret is ever passed on a command line or through muninn.
"""

import os
import subprocess
from collections.abc import Callable, Mapping

from muninn.atomic import atomic_write
from muninn.clock import Clock
from muninn.config import Config
from muninn.lock import LockHeld, file_lock
from muninn.sync.client import TOKEN, Paths, child_env, options_args, vault_args

WAIT = 60
"""Seconds to wait for the running job to stop its client."""


class SetupError(Exception):
    """Setup cannot go on."""


def run_setup(
    config: Config,
    paths: Paths,
    clock: Clock,
    command: Callable[[], list[str]],
    *,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
    environ: Mapping[str, str] | None = None,
) -> None:
    if not config.vault.path.is_dir():
        raise SetupError(f"the vault folder {config.vault.path} does not exist")
    paths.home.mkdir(parents=True, exist_ok=True)
    env = child_env(config, paths, os.environ if environ is None else environ)
    say("Preparing Obsidian Headless ...")
    ob = command()

    def client(*args: str) -> None:
        code = subprocess.call([*ob, *args], env=env)
        if code != 0:
            raise SetupError(f"`ob {args[0]}` failed with exit code {code}")

    with file_lock(paths.setup_lock, blocking=True):
        _wait_for_client(paths, clock, say)
        if TOKEN in config.secrets:
            say(f"Using the token in {TOKEN}.")
        else:
            client("login")
        vault = config.sync.vault
        if vault is None:
            client("sync-list-remote")
            vault = ask("Remote vault (name or ID): ").strip()
            if not vault:
                raise SetupError("no vault chosen")
        client(
            "sync-setup",
            "--vault",
            vault,
            *vault_args(config),
            "--device-name",
            config.sync.device_name,
        )
        client(*options_args(config))
        atomic_write(paths.setup_done, clock.now().isoformat().encode())
    say(
        "Done. If `muninn sync run` is running already, it goes on by itself. If not, start it now."
    )


def _wait_for_client(paths: Paths, clock: Clock, say: Callable[[str], None]) -> None:
    """Return once no client runs. The job sees `setup.lock` and stops its own."""
    for attempt in range(WAIT + 1):
        try:
            with file_lock(paths.client_lock):
                return
        except LockHeld:
            if attempt == 0:
                say("Waiting for the running client to stop ...")
            clock.wait(1)
    raise SetupError("a client is still running; stop it and try again")
