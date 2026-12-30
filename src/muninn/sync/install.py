"""Installing the pinned Obsidian Headless client into the state folder.

The image must not contain the client (docs/explanation/decisions.md). The versions are pinned in
`npm/package-lock.json`, with an integrity hash for every package, which `npm ci` verifies. One
dependency, better-sqlite3, needs a native module that npm does not ship: its prebuilt archive is
downloaded here and checked against the hashes below. No install script runs.

Everything is built in a temporary folder that is renamed when complete, so an install that was
killed is never used. The folder name depends on the pin and on Node, so a change reinstalls.
"""

import hashlib
import io
import json
import logging
import os
import shutil
import subprocess
import tarfile
import urllib.request
from collections.abc import Callable, Mapping
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

from muninn.lock import file_lock

log = logging.getLogger(__name__)

PACKAGE = files("muninn.sync") / "npm"
PREBUILT_URL = (
    "https://github.com/WiseLibs/better-sqlite3/releases/download/v{version}/"
    "better-sqlite3-v{version}-node-v{abi}-linux-{arch}.tar.gz"
)
# SHA-256 of the prebuilt archives of better-sqlite3 12.11.1, by (Node ABI, architecture).
# Update them together with package-lock.json.
PREBUILT_SHA256 = {
    ("127", "x64"): "94ce113ea2d9347fcd1cf8e46445cc271d1dbd02d05a64aa460442222f023b11",
    ("127", "arm64"): "00f8035f4322c14ab4dbb3ee6f4b6c9ca25209fe2a77ac2759cd09dd42587d48",
    ("137", "x64"): "99c43785639d5d3690c396ba245ee680ac8b469a46b19233a3546f0eb7f8e312",
    ("137", "arm64"): "60da4cbe1b1714c8db62f2ee71a9928cde5303dab57bde14c02debd12a784439",
}
NATIVE_MODULE = "build/Release/better_sqlite3.node"
TIMEOUT = 600

Fetch = Callable[[str], bytes]


class InstallError(Exception):
    """The client could not be installed; trying again may help."""


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=TIMEOUT) as response:
        return response.read()


class Installer:
    """Keeps the pinned client in `folder`."""

    def __init__(
        self,
        folder: Path,
        env: Mapping[str, str],
        *,
        download: Fetch = fetch,
        package: Traversable = PACKAGE,
        checksums: Mapping[tuple[str, str], str] = PREBUILT_SHA256,
    ) -> None:
        self.folder = folder
        self.env = dict(env)
        self.download = download
        self.package = package
        self.checksums = checksums

    def command(self) -> list[str]:
        """The command that runs the client, installing it first if needed."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with file_lock(self.folder / "install.lock", blocking=True):
            target = self.target()
            if not target.is_dir():
                self._install(target)
        return ["node", str(target / "node_modules" / "obsidian-headless" / "cli.js")]

    def installed(self) -> bool:
        return self.target().is_dir()

    def target(self) -> Path:
        abi, arch = self._node()
        digest = hashlib.sha256()
        for name in ("package.json", "package-lock.json"):
            digest.update((self.package / name).read_bytes())
        digest.update(f"{abi} {arch} {self.checksums.get((abi, arch))}".encode())
        return self.folder / f"client-{digest.hexdigest()[:16]}"

    def _node(self) -> tuple[str, str]:
        script = "process.stdout.write(process.versions.modules + ' ' + process.arch)"
        abi, _, arch = self._run(["node", "-e", script], self.folder.parent).partition(" ")
        return abi, arch

    def _install(self, target: Path) -> None:
        abi, arch = self._node()
        if (abi, arch) not in self.checksums:
            raise InstallError(f"no prebuilt better-sqlite3 for Node ABI {abi} on {arch}")
        log.info("installing Obsidian Headless into %s", target)
        temporary = self.folder / ".tmp-install"
        try:
            shutil.rmtree(temporary, ignore_errors=True)
            temporary.mkdir()
            for name in ("package.json", "package-lock.json"):
                (temporary / name).write_bytes((self.package / name).read_bytes())
            cache = temporary / ".npm-cache"
            self._run(
                [
                    "npm",
                    "ci",
                    "--ignore-scripts",
                    "--omit=dev",
                    "--no-audit",
                    "--no-fund",
                    "--no-update-notifier",
                    f"--cache={cache}",
                ],
                temporary,
            )
            shutil.rmtree(cache, ignore_errors=True)
            self._native_module(temporary, abi, arch)
            # On disk before the rename, so that a power loss cannot leave a half-written client.
            os.sync()
            temporary.rename(target)
        except OSError as error:
            raise InstallError(f"cannot install Obsidian Headless: {error}") from None
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        for other in self.folder.glob("client-*"):
            if other != target:
                shutil.rmtree(other, ignore_errors=True)

    def _native_module(self, root: Path, abi: str, arch: str) -> None:
        module = root / "node_modules" / "better-sqlite3"
        version = json.loads((self.package / "package-lock.json").read_bytes())["packages"][
            "node_modules/better-sqlite3"
        ]["version"]
        url = PREBUILT_URL.format(version=version, abi=abi, arch=arch)
        archive = self.download(url)
        if hashlib.sha256(archive).hexdigest() != self.checksums[abi, arch]:
            raise InstallError(f"integrity check failed for {url}")
        try:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
                member = tar.extractfile(NATIVE_MODULE)
                assert member is not None
                content = member.read()
        except (tarfile.TarError, KeyError) as error:
            raise InstallError(f"unexpected content of {url}: {error}") from None
        (module / NATIVE_MODULE).parent.mkdir(parents=True, exist_ok=True)
        (module / NATIVE_MODULE).write_bytes(content)
        # Loading it shows now, and not in a crash loop, whether it fits this system.
        self._run(["node", "-e", "new (require('better-sqlite3'))(':memory:').close()"], root)

    def _run(self, command: list[str], cwd: Path) -> str:
        try:
            done = subprocess.run(
                command,
                cwd=cwd,
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise InstallError(f"cannot run {command[0]}: {error}") from None
        if done.returncode != 0:
            log.warning("%s: %s", command[0], done.stderr.strip()[-4000:])
            last = (done.stderr.strip().splitlines() or ["no output"])[-1]
            raise InstallError(f"{command[0]} exited with code {done.returncode}: {last}")
        return done.stdout
