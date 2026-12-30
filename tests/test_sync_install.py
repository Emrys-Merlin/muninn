"""The installer, with fake `node` and `npm` programs and a fake download."""

import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest

from muninn.sync.install import PACKAGE, PREBUILT_SHA256, Installer, InstallError

NPM = """
import os, pathlib, sys
log = pathlib.Path(os.environ["FAKE"])
with (log / "npm-calls").open("a") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\\n")
package = pathlib.Path("node_modules/obsidian-headless")
package.mkdir(parents=True)
(package / "cli.js").write_text("fake")
sys.exit(1 if (log / "npm-fails").exists() else 0)
"""
NODE = """
import sys
if "modules" in sys.argv[2]:
    print("137 x64", end="")
"""


def archive(content: bytes = b"native") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        member = tarfile.TarInfo("build/Release/better_sqlite3.node")
        member.size = len(content)
        tar.addfile(member, io.BytesIO(content))
    return buffer.getvalue()


# Built once: a gzip header holds the time, so two builds differ.
ARCHIVE = archive()


@pytest.fixture
def setting(tmp_path):
    programs = tmp_path / "bin"
    programs.mkdir()
    for name, source in (("npm", NPM), ("node", NODE)):
        (programs / name).write_text(f"#!{sys.executable}\n{source}")
        (programs / name).chmod(0o755)
    package = tmp_path / "package"
    package.mkdir()
    (package / "package.json").write_text("{}")
    lock = {"packages": {"node_modules/better-sqlite3": {"version": "1.2.3"}}}
    (package / "package-lock.json").write_text(json.dumps(lock))
    urls: list[str] = []

    def installer(data: bytes = ARCHIVE) -> Installer:
        def download(url: str) -> bytes:
            urls.append(url)
            return data

        return Installer(
            tmp_path / "client",
            {"PATH": str(programs), "FAKE": str(tmp_path)},
            download=download,
            package=package,
            checksums={("137", "x64"): hashlib.sha256(ARCHIVE).hexdigest()},
        )

    return tmp_path, installer, urls


def npm_calls(folder: Path) -> int:
    path = folder / "npm-calls"
    return len(path.read_text().splitlines()) if path.exists() else 0


def test_installs_once(setting) -> None:
    tmp_path, installer, urls = setting
    command = installer().command()
    assert installer().command() == command
    cli = Path(command[1])
    assert cli.read_text() == "fake"
    native = cli.parents[1] / "better-sqlite3" / "build" / "Release" / "better_sqlite3.node"
    assert native.read_bytes() == b"native"
    assert npm_calls(tmp_path) == 1
    assert (tmp_path / "npm-calls").read_text().startswith("ci --ignore-scripts")
    assert urls == [
        "https://github.com/WiseLibs/better-sqlite3/releases/download/v1.2.3/"
        "better-sqlite3-v1.2.3-node-v137-linux-x64.tar.gz"
    ]


def test_a_failed_install_is_never_used(setting) -> None:
    tmp_path, installer, _ = setting
    (tmp_path / "npm-fails").touch()
    with pytest.raises(InstallError, match="npm exited with code 1"):
        installer().command()
    assert not installer().installed()
    (tmp_path / "npm-fails").unlink()
    installer().command()
    assert installer().installed()


def test_a_killed_install_is_started_over(setting) -> None:
    tmp_path, installer, _ = setting
    partial = tmp_path / "client" / ".tmp-install" / "node_modules" / "obsidian-headless"
    partial.mkdir(parents=True)
    (partial / "cli.js").write_text("half")
    assert not installer().installed()
    assert Path(installer().command()[1]).read_text() == "fake"


def test_wrong_hash_is_rejected(setting) -> None:
    _, installer, _ = setting
    with pytest.raises(InstallError, match="integrity"):
        installer(archive(b"tampered")).command()
    assert not installer().installed()


def test_a_new_pin_reinstalls(setting) -> None:
    tmp_path, installer, _ = setting
    old = Path(installer().command()[1])
    (tmp_path / "package" / "package.json").write_text('{"changed": true}')
    new = Path(installer().command()[1])
    assert new != old
    assert new.is_file()
    assert not old.exists()
    assert npm_calls(tmp_path) == 2


def test_the_shipped_pin_has_a_hash_for_every_package() -> None:
    manifest = json.loads((PACKAGE / "package.json").read_bytes())
    packages = json.loads((PACKAGE / "package-lock.json").read_bytes())["packages"]
    assert manifest["dependencies"] == {"obsidian-headless": "0.0.14"}
    assert packages["node_modules/obsidian-headless"]["version"] == "0.0.14"
    for name, package in packages.items():
        if name:
            assert package["integrity"].startswith("sha512-"), name
            assert package["resolved"].startswith("https://registry.npmjs.org/"), name
    # The prebuilt hashes belong to this version of better-sqlite3.
    assert packages["node_modules/better-sqlite3"]["version"] == "12.11.1"
    assert {arch for abi, arch in PREBUILT_SHA256 if abi == "137"} == {"x64", "arm64"}
