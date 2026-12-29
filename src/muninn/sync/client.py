"""Running the client: its environment, options, and supervision of `ob sync --continuous`."""

import contextlib
import logging
import os
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path

from muninn.clock import Clock
from muninn.config import Config
from muninn.lock import LockHeld, acquire, file_lock
from muninn.redact import Redactor
from muninn.runner import NeedsPerson, RetryableFailure
from muninn.sync.install import InstallError

log = logging.getLogger(__name__)

TOKEN = "OBSIDIAN_AUTH_TOKEN"
# What the client and npm need from muninn's environment; nothing else is passed on.
PASSED_ON = (
    "PATH",
    "LANG",
    "LC_ALL",
    "TZ",
    "TERM",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "NODE_EXTRA_CA_CERTS",
)
# Exit codes of `ob`.
EXIT_AUTH = 2
EXIT_NOT_SET_UP = 3
NOT_LOGGED_IN = "not logged in to Obsidian: run `muninn sync setup` in this container"
NOT_SET_UP = "sync is not set up: run `muninn sync setup` in this container"
REJECTED = (
    "the client rejected the login or the encryption key: run `muninn sync setup` in this container"
)
GRACE = 5
"""Seconds the client gets to stop before it is killed."""


class Paths:
    """Where the sync job keeps things, all below its state folder."""

    def __init__(self, state: Path) -> None:
        self.home = state / "home"
        self.xdg_config = state / "config"
        self.token_file = self.xdg_config / "obsidian-headless" / "auth_token"
        self.client = state / "client"
        # Held by the running client (it inherits the descriptor), and by `setup`.
        self.client_lock = state / "client.lock"
        # Held by `setup`; the job then stops the client.
        self.setup_lock = state / "setup.lock"
        self.setup_done = state / "setup-done"


def child_env(config: Config, paths: Paths, environ: Mapping[str, str]) -> dict[str, str]:
    env = {name: environ[name] for name in PASSED_ON if name in environ}
    env["HOME"] = str(paths.home)
    env["XDG_CONFIG_HOME"] = str(paths.xdg_config)
    if token := config.secrets.get(TOKEN):
        env[TOKEN] = token.value
    return env


def vault_args(config: Config) -> list[str]:
    args = ["--path", str(config.vault.path)]
    if config.vault.settings_folder != ".obsidian":
        args += ["--config-dir", config.vault.settings_folder]
    return args


def options_args(config: Config) -> list[str]:
    """`ob sync-config` for the options in the config."""
    sync = config.sync
    return [
        "sync-config",
        *vault_args(config),
        "--mode",
        "bidirectional",
        "--conflict-strategy",
        sync.conflict_strategy,
        "--file-types",
        ",".join(sync.file_types),
        "--configs",
        ",".join(sync.config_categories),
        "--device-name",
        sync.device_name,
    ]


def logged_in(config: Config, paths: Paths) -> bool:
    return TOKEN in config.secrets or paths.token_file.is_file()


def remember_token(paths: Paths, redactor: Redactor) -> None:
    with contextlib.suppress(OSError, UnicodeDecodeError):
        redactor.add(paths.token_file.read_text(encoding="utf-8").strip())


class Supervisor:
    """The sync job's round: keep one `ob sync --continuous` running.

    `command` returns the command that runs `ob`, installing it first if needed. The client
    outlives rounds; `close` stops it.
    """

    def __init__(
        self,
        config: Config,
        state: Path,
        clock: Clock,
        redactor: Redactor,
        command: Callable[[], list[str]],
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.config = config
        self.paths = Paths(state)
        self.clock = clock
        self.redactor = redactor
        self.command = command
        self.env = child_env(config, self.paths, os.environ if environ is None else environ)
        self.child: subprocess.Popen[str] | None = None
        self._forwarder: threading.Thread | None = None
        self._started: datetime = clock.now()
        self._exits = 0
        """Exits in a row without the client having stayed up in between."""
        self._last_exit = 0
        self._restart_at: datetime | None = None
        self._rejected: bytes | None = None
        """`setup-done` as it was when the client rejected its credentials."""

    def round(self) -> list[str] | None:
        try:
            with file_lock(self.paths.setup_lock):
                pass
        except LockHeld:
            self.close()
            self._forget_failures()
            return None
        if not self.config.vault.path.is_dir():
            self.close()
            raise NeedsPerson(f"the vault folder {self.config.vault.path} does not exist")
        if self.child is not None:
            code = self.child.poll()
            if code is None:
                if self.clock.now() - self._started < timedelta(
                    seconds=self.config.sync.stable_after
                ):
                    return None
                self._exits = 0
                return []
            self._exited(code)
        if self._rejected is not None:
            if self._rejected == self._setup_marker():
                raise NeedsPerson(REJECTED)
            self._forget_failures()
        if self._restart_at is not None and self.clock.now() < self._restart_at:
            return self._problems()
        self._start()
        return self._problems()

    def close(self) -> None:
        """Stop the client: TERM, then KILL."""
        if self.child is None:
            return
        for number in (signal.SIGTERM, signal.SIGKILL):
            if self.child.poll() is not None:
                break
            try:
                os.killpg(self.child.pid, number)
                self.child.wait(GRACE)
            except ProcessLookupError, subprocess.TimeoutExpired:
                continue
        self.child.wait()
        self._join()
        self.child = None

    def _problems(self) -> list[str] | None:
        """The open problem of a client that keeps exiting, else None: nothing new to say."""
        if self._exits < self.config.status.attempts:
            return None
        return [
            f"the client keeps exiting ({self._exits} times in a row, "
            f"last exit code {self._last_exit}); see the log"
        ]

    def _forget_failures(self) -> None:
        self._exits = 0
        self._restart_at = None
        self._rejected = None

    def _setup_marker(self) -> bytes:
        try:
            return self.paths.setup_done.read_bytes()
        except FileNotFoundError:
            return b""

    def _join(self) -> None:
        if self._forwarder is not None:
            # A process left behind by the client could keep the pipe open.
            self._forwarder.join(GRACE)
            self._forwarder = None

    def _exited(self, code: int) -> None:
        self._join()
        self.child = None
        log.warning("the client exited with code %d", code)
        if code == EXIT_AUTH:
            self._rejected = self._setup_marker()
            return
        stable = timedelta(seconds=self.config.sync.stable_after)
        if self.clock.now() - self._started >= stable:
            self._exits = 0
        self._exits += 1
        self._last_exit = code
        longest = max(self.config.status.retry_max, self.config.sync.interval)
        delay = min(self.config.sync.interval * 2 ** min(self._exits - 1, 30), longest)
        self._restart_at = self.clock.now() + timedelta(seconds=delay)

    def _start(self) -> None:
        try:
            command = self.command()
        except InstallError as error:
            raise RetryableFailure(f"Obsidian Headless is not installed: {error}") from None
        if not logged_in(self.config, self.paths):
            raise NeedsPerson(NOT_LOGGED_IN)
        remember_token(self.paths, self.redactor)
        try:
            lock = acquire(self.paths.client_lock)
        except LockHeld as error:
            raise RetryableFailure(f"another client is running: {error}") from None
        try:
            self._apply_options(command)
            self.paths.home.mkdir(parents=True, exist_ok=True)
            self.child = subprocess.Popen(
                [*command, "sync", "--path", str(self.config.vault.path), "--continuous"],
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                # Signals for muninn must not reach the client before muninn stops it.
                start_new_session=True,
                # The client holds the lock for as long as it lives, even if muninn dies.
                pass_fds=(lock,),
            )
        except OSError as error:
            raise RetryableFailure(f"cannot start the client: {error}") from None
        finally:
            os.close(lock)
        self._started = self.clock.now()
        self._forwarder = threading.Thread(target=self._forward, args=(self.child,), daemon=True)
        self._forwarder.start()

    def _apply_options(self, command: list[str]) -> None:
        self.paths.home.mkdir(parents=True, exist_ok=True)
        try:
            done = subprocess.run(
                [*command, *options_args(self.config)],
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RetryableFailure(f"cannot run the client: {error}") from None
        if done.returncode == EXIT_NOT_SET_UP:
            raise NeedsPerson(NOT_SET_UP)
        if done.returncode != 0:
            for line in (done.stdout + done.stderr).splitlines():
                log.warning("ob: %s", self.redactor(line))
            raise RetryableFailure(f"cannot apply the sync options (exit code {done.returncode})")

    def _forward(self, child: subprocess.Popen[str]) -> None:
        assert child.stdout is not None
        with child.stdout:
            for line in child.stdout:
                log.info("ob: %s", self.redactor(line.rstrip()))
