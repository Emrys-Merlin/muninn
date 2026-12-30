"""Repositories that keep attachments in Git LFS."""

import hashlib
import logging
import shutil
from pathlib import Path

import pytest
from vaults import SEED, Killed, World, git

from muninn.cli import main
from muninn.git import apply as apply_module
from muninn.git import lfs_store
from muninn.git.lfs import Pointer, parse_pointer
from muninn.git.lfs_store import LfsStore
from muninn.git.repo import BASE, GitError, Repo

IMAGE = b"\x89PNG\x00\xff" * 500
OTHER = b"\x89PNG\x01\xfe" * 700
ATTRIBUTES = {".gitattributes": "*.png filter=lfs diff=lfs merge=lfs -text\n"}


def pointer(data: bytes) -> str:
    return (
        "version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{hashlib.sha256(data).hexdigest()}\nsize {len(data)}\n"
    )


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def on_server(world: World, data: bytes) -> Path:
    name = digest(data)
    return world.remote / "lfs" / "objects" / name[:2] / name[2:4] / name


def images(world: World) -> dict[str, bytes]:
    return {
        str(path.relative_to(world.vault)): path.read_bytes()
        for path in sorted(world.vault.rglob("*.png"))
    }


def pointers(world: World) -> dict[str, str]:
    return {path: text for path, text in world.tracked().items() if path.endswith(".png")}


def settled(world: World, expected: dict[str, bytes]) -> None:
    """The vault has the images, Git the pointers and the server the content; nothing is left."""
    assert images(world) == expected
    assert pointers(world) == {path: pointer(data) for path, data in expected.items()}
    assert all(on_server(world, data).read_bytes() == data for data in expected.values())
    commits = world.commits()
    world.restart().round()
    assert world.commits() == commits
    assert images(world) == expected
    folder = world.sync.repo.folder
    assert not [path for path in (folder / "lfs-upload").glob("*") if path.is_file()]
    assert not [path for path in (folder / "repo.git" / "lfs").rglob("*") if path.is_file()]


def no_transfer(monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError

    monkeypatch.setattr(Repo, "_lfs", fail)


def test_pointer() -> None:
    text = pointer(IMAGE).encode()
    assert parse_pointer(text) == Pointer(hashlib.sha256(IMAGE).hexdigest(), len(IMAGE))
    assert parse_pointer(text + b"more\n") is None
    assert parse_pointer(b"# How Git LFS works\n\n" + text) is None


@pytest.fixture
def lfs(world: World) -> World:
    """A synced vault whose repository gives images to Git LFS; the clone uses it too."""
    git(world.clone, "lfs", "install", "--local")
    world.write(SEED)
    world.round()
    world.commit(ATTRIBUTES)
    world.round()
    return world


def test_both_ways(lfs: World) -> None:
    lfs.write({"Vault.png": IMAGE})
    lfs.commit({"Folder/Remote.png": OTHER})
    assert lfs.round() == []
    settled(lfs, {"Folder/Remote.png": OTHER, "Vault.png": IMAGE})
    lfs.pull()
    assert (lfs.clone / "Vault.png").read_bytes() == IMAGE
    lfs.write({"Vault.png": IMAGE + b"vault"})
    lfs.commit({"Folder/Remote.png": OTHER + b"remote"})
    assert lfs.round() == []
    settled(lfs, {"Folder/Remote.png": OTHER + b"remote", "Vault.png": IMAGE + b"vault"})
    lfs.write({"Vault.png": None})
    lfs.commit({"Folder/Remote.png": None})
    assert lfs.round() == []
    settled(lfs, {})


def vault_lines(caplog) -> list[str]:
    """What the log says about changes in the vault since the last call."""
    lines = [message for message in caplog.messages if message.startswith("vault: ")]
    caplog.clear()
    return lines


def test_log_of_a_conversion(world: World, caplog) -> None:
    """Only files with new content count as changed, whether they turn into pointers or back."""
    caplog.set_level(logging.INFO)
    git(world.clone, "lfs", "install", "--local")
    world.write({**SEED, "A.png": IMAGE, "B.png": IMAGE + b"b"})
    world.round()
    vault_lines(caplog)
    world.commit(ATTRIBUTES)
    world.commit({"A.png": IMAGE + b" ", "B.png": OTHER})
    world.commit({"A.png": IMAGE})
    with world.sync.rehearsal() as rehearsal:
        assert rehearsal.round() == []
        assert rehearsal.plan == ["vault: changed B.png"]
    assert world.round() == []
    assert vault_lines(caplog) == ["vault: changed B.png"]
    settled(world, {"A.png": IMAGE, "B.png": OTHER})
    world.commit({".gitattributes": "", "B.png": IMAGE})
    git(world.clone, "add", "--renormalize", ".")
    # Empty if Git was not sure that A.png is unchanged, and converted it in the commit before.
    git(world.clone, "commit", "--allow-empty", "-m", "Do not track images")
    git(world.clone, "push", "origin", "HEAD:main")
    assert world.round() == []
    assert vault_lines(caplog) == ["vault: changed B.png"]
    assert images(world) == {"A.png": IMAGE, "B.png": IMAGE}


def test_log_of_an_upload(lfs: World, caplog) -> None:
    caplog.set_level(logging.INFO)
    lfs.write({"A.png": IMAGE, "B.png": OTHER})
    lfs.round()
    assert "uploading 2 files to Git LFS; this can take a few minutes" in caplog.messages
    caplog.clear()
    lfs.write({"A.png": None, "Note.md": "No attachment"})
    lfs.round()
    assert not [message for message in caplog.messages if "Git LFS" in message]


@pytest.mark.parametrize("side", ["vault", "remote"])
def test_moved_file_is_not_transferred_again(lfs: World, monkeypatch, side) -> None:
    lfs.write({"A.png": IMAGE})
    lfs.round()
    move = {"A.png": None, "Moved/B.png": IMAGE}
    lfs.write(move) if side == "vault" else lfs.commit(move)
    with monkeypatch.context() as patch:
        no_transfer(patch)
        assert lfs.round() == []
    settled(lfs, {"Moved/B.png": IMAGE})


def test_conflict(lfs: World) -> None:
    lfs.write({"A.png": IMAGE})
    lfs.round()
    lfs.write({"A.png": IMAGE + b"vault"})
    lfs.commit({"A.png": IMAGE + b"remote"})
    copy = "A (conflict 2026-01-31T12-00-00).png"
    assert lfs.round() == [f"open conflict: {copy}"]
    settled(lfs, {copy: IMAGE + b"remote", "A.png": IMAGE + b"vault"})


@pytest.mark.parametrize("choice", ["--keep-all", "--base"])
def test_adopt_equal_sides(cli: World, monkeypatch, choice) -> None:
    git(cli.clone, "lfs", "install", "--local")
    cli.write({**SEED, "Image.png": IMAGE})
    cli.commit({**SEED, **ATTRIBUTES, "Image.png": IMAGE})
    head = git(cli.remote, "rev-parse", "main").decode().strip()
    with monkeypatch.context() as patch:
        no_transfer(patch)
        assert main(["git", "adopt", choice, *([head] if choice == "--base" else [])]) == 0
    assert cli.commits() == [head]
    cli.sync = cli.restart()
    settled(cli, {"Image.png": IMAGE})


def test_adopt_with_differences(cli: World) -> None:
    git(cli.clone, "lfs", "install", "--local")
    cli.write({"Both.png": IMAGE, "Vault.png": IMAGE + b"v"})
    cli.commit({**ATTRIBUTES, "Both.png": OTHER, "Remote.png": OTHER + b"r"})
    assert main(["git", "adopt", "--keep-all"]) == 0
    copy = "Both (conflict 2026-01-31T12-00-00).png"
    both = {copy: OTHER, "Both.png": IMAGE}
    settled(cli, {**both, "Remote.png": OTHER + b"r", "Vault.png": IMAGE + b"v"})


def test_missing_content(lfs: World) -> None:
    lfs.write({"Old.png": IMAGE})
    lfs.round()
    lfs.commit({"Old.png": OTHER, "New.png": OTHER + b"new", "Fine.png": IMAGE + b"fine"})
    lost = [on_server(lfs, OTHER), on_server(lfs, OTHER + b"new")]
    for path in lost:
        path.rename(f"{path}.lost")
    for _ in range(2):
        problems = lfs.round()
        assert problems is not None
        assert [problem.split(" (")[0] for problem in problems] == [
            f"{name}.png cannot be updated in the vault: no content from the Git LFS server"
            for name in ("New", "Old")
        ]
        assert images(lfs) == {"Old.png": IMAGE, "Fine.png": IMAGE + b"fine"}
    # The remote's version is not undone, and arrives as soon as it can.
    assert pointers(lfs)["Old.png"] == pointer(OTHER)
    for path in lost:
        Path(f"{path}.lost").rename(path)
    assert lfs.round() == []
    settled(lfs, {"Fine.png": IMAGE + b"fine", "New.png": OTHER + b"new", "Old.png": OTHER})


def test_damaged_content(lfs: World, monkeypatch) -> None:
    fetch = Repo.lfs_fetch

    def damaged(repo: Repo, *args) -> str:
        result = fetch(repo, *args)
        file = repo.lfs_file(digest(OTHER))
        file.unlink()  # It can be a hard link to the file on the server.
        file.write_bytes(OTHER[:-1] + b"?")
        return result

    lfs.write({"A.png": IMAGE})
    lfs.round()
    lfs.commit({"A.png": OTHER})
    with monkeypatch.context() as patch:
        patch.setattr(Repo, "lfs_fetch", damaged)
        assert lfs.round() == [
            "A.png cannot be updated in the vault: its content from the Git LFS server is damaged"
        ]
    assert images(lfs) == {"A.png": IMAGE}
    assert lfs.round() == []
    settled(lfs, {"A.png": OTHER})


def test_refused_upload(lfs: World) -> None:
    """Nothing is pushed without its content, also not that of versions replaced since."""
    server = lfs.remote / "lfs"
    if server.exists():
        shutil.rmtree(server)
    server.write_text("not a folder")
    commits = lfs.commits()
    for version in (IMAGE, OTHER):
        lfs.write({"A.png": version, "Note.md": digest(version)})
        with pytest.raises(GitError, match="git lfs failed"):
            lfs.restart().round()
    assert lfs.commits() == commits
    server.unlink()
    assert lfs.round() == []
    settled(lfs, {"A.png": OTHER})
    assert on_server(lfs, IMAGE).read_bytes() == IMAGE


def test_switched_on_and_off(world: World, caplog) -> None:
    caplog.set_level(logging.INFO)
    git(world.clone, "lfs", "install", "--local")
    world.write({**SEED, "A.png": IMAGE, "B.png": IMAGE + b"b"})
    world.round()
    commits = world.commits()
    # Without the filter, so that the files themselves stay as they are.
    git(world.clone, "fetch", "origin")
    git(world.clone, "checkout", "-B", "main", "origin/main")
    (world.clone / ".gitattributes").write_text(ATTRIBUTES[".gitattributes"])
    git(world.clone, "add", ".gitattributes")
    git(world.clone, "commit", "-m", "Track images")
    git(world.clone, "push", "origin", "HEAD:main")
    assert world.round() == []
    assert vault_lines(caplog) == []
    assert len(world.commits()) == len(commits) + 1
    world.write({"A.png": OTHER})
    assert world.round() == []
    tracked = pointers(world)
    assert tracked["A.png"] == pointer(OTHER)
    assert tracked["B.png"] == (IMAGE + b"b").decode(errors="backslashreplace")
    git(world.clone, "fetch", "origin")
    git(world.clone, "reset", "--hard", "origin/main")
    git(world.clone, "rm", ".gitattributes")
    git(world.clone, "commit", "-m", "Do not track images")
    git(world.clone, "push", "origin", "HEAD:main")
    assert world.restart().round() == []
    assert pointers(world) == tracked
    assert images(world) == {"A.png": OTHER, "B.png": IMAGE + b"b"}


def test_pointers_in_the_vault(lfs: World) -> None:
    """Another tool, or an older muninn, may have put them there."""
    lfs.write({"A.png": IMAGE, "B.png": OTHER})
    lfs.round()
    lfs.write({"A.png": pointer(IMAGE), "B.png": pointer(IMAGE), "C.png": pointer(IMAGE)})
    reason = "is not synced: it is only a pointer of Git LFS, not the file itself"
    assert lfs.round() == [f"B.png {reason}", f"C.png {reason}"]
    assert images(lfs)["A.png"] == IMAGE
    assert pointers(lfs) == {"A.png": pointer(IMAGE), "B.png": pointer(OTHER)}


def test_empty_file(lfs: World) -> None:
    lfs.write({"Vault.png": b""})
    lfs.commit({"Remote.png": b""})
    assert lfs.round() == []
    assert images(lfs) == {"Remote.png": b"", "Vault.png": b""}
    assert pointers(lfs) == {"Remote.png": "", "Vault.png": ""}


def test_large_content_is_not_downloaded(lfs: World) -> None:
    large = bytes(1 << 20) + b"more"
    lfs.commit({"Large.png": large, "Small.png": IMAGE})
    lfs.restart(max_file_size_mib=1)
    problem = "Large.png cannot be updated in the vault: it is larger than 1 MiB"
    assert lfs.round() == [problem]
    assert images(lfs) == {"Small.png": IMAGE}
    lfs.restart(max_file_size_mib=2)
    assert lfs.round() == []
    settled(lfs, {"Large.png": large, "Small.png": IMAGE})


def test_downloads_in_chunks(lfs: World, monkeypatch) -> None:
    fetched: list[int] = []
    fetch = Repo.lfs_fetch

    def counted(repo: Repo, oids, config) -> str:
        fetched.append(len(oids))
        return fetch(repo, oids, config)

    monkeypatch.setattr(Repo, "lfs_fetch", counted)
    monkeypatch.setattr(lfs_store, "_CHUNK", 2 * len(IMAGE) + 10)
    files = {f"{n}.png": IMAGE + bytes([n]) for n in range(5)}
    lfs.commit(files)
    assert lfs.round() == []
    assert fetched == [2, 2, 1]
    settled(lfs, files)


def test_dry_run_transfers_nothing(lfs: World, monkeypatch) -> None:
    lfs.write({"Vault.png": IMAGE})
    lfs.commit({"Remote.png": OTHER})
    before = lfs.files(), lfs.commits()
    no_transfer(monkeypatch)
    with lfs.sync.rehearsal() as rehearsal:
        assert rehearsal.round() == []
        assert rehearsal.plan == ["commit: added Vault.png", "vault: added Remote.png"]
    assert (lfs.files(), lfs.commits()) == before
    assert not (lfs.sync.repo.folder / "lfs-upload").exists()


def test_server_from_the_repository(lfs: World, tmp_path) -> None:
    other = tmp_path / "other.git"
    git(tmp_path, "init", "--bare", str(other))
    lfs.commit({".lfsconfig": f"[lfs]\n\turl = file://{other}\n"})
    lfs.write({"A.png": IMAGE})
    assert lfs.round() == []
    assert not on_server(lfs, IMAGE).exists()
    assert (other / on_server(lfs, IMAGE).relative_to(lfs.remote)).read_bytes() == IMAGE


@pytest.mark.parametrize(
    ("target", "name", "after"),
    [
        (LfsStore, "stage", True),
        (Repo, "commit", False),
        (Repo, "commit", True),
        (Repo, "lfs_push", False),
        (Repo, "lfs_push", True),
        (LfsStore, "upload", True),
        (Repo, "push", True),
        (Repo, "lfs_fetch", False),
        (Repo, "lfs_fetch", True),
        (apply_module.Applier, "_replace", True),
        (apply_module.Applier, "_create", True),
        (LfsStore, "clean", False),
    ],
)
def test_killed(lfs: World, monkeypatch, target, name, after) -> None:
    lfs.write({"A.png": IMAGE, "B.png": OTHER})
    lfs.round()
    lfs.write({"A.png": IMAGE + b"vault", "New.png": IMAGE + b"new"})
    lfs.commit({"B.png": OTHER + b"remote", "C.png": OTHER + b"c"})
    original = getattr(target, name)

    def killed(*args, **kwargs):
        if after:
            original(*args, **kwargs)
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(target, name, killed)
        with pytest.raises(Killed):
            lfs.round()
    # A pointer is never where somebody could meet it without its content.
    assert not any(data.startswith(b"version https") for data in images(lfs).values())
    lfs.pull()
    assert lfs.restart().round() == []
    settled(
        lfs,
        {
            "A.png": IMAGE + b"vault",
            "B.png": OTHER + b"remote",
            "C.png": OTHER + b"c",
            "New.png": IMAGE + b"new",
        },
    )


def test_base_moves_only_with_the_content(lfs: World) -> None:
    lfs.commit({"A.png": IMAGE})
    base = lfs.sync.repo.ref(BASE)
    on_server(lfs, IMAGE).unlink()
    lfs.round()
    assert lfs.sync.repo.ref(BASE) == base
