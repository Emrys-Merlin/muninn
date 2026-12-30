"""Repositories that keep attachments in Git LFS."""

import hashlib

import pytest
from vaults import SEED, World, git

from muninn.cli import main
from muninn.git.lfs import Pointer, parse_pointer
from muninn.git.repo import BASE
from muninn.runner import NeedsPerson

IMAGE = b"\x89PNG\x00\xff" * 500
ATTRIBUTES = {".gitattributes": "*.png filter=lfs diff=lfs merge=lfs -text\n"}


def pointer(data: bytes) -> str:
    return (
        "version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{hashlib.sha256(data).hexdigest()}\nsize {len(data)}\n"
    )


def test_pointer() -> None:
    text = pointer(IMAGE).encode()
    assert parse_pointer(text) == Pointer(hashlib.sha256(IMAGE).hexdigest(), len(IMAGE))
    assert parse_pointer(text + b"more\n") is None
    assert parse_pointer(b"# How Git LFS works\n\n" + text) is None


@pytest.fixture
def synced(world: World) -> World:
    world.write(SEED)
    world.round()
    return world


def refused(world: World, example: str) -> None:
    """A round stops, and neither side changes."""
    before = world.files(), world.commits()
    for sync in (world.sync, world.restart()):
        with pytest.raises(NeedsPerson, match=f"in Git LFS, such as {example};"):
            sync.round()
    assert (world.files(), world.commits()) == before


@pytest.mark.parametrize("attributes", [ATTRIBUTES, {}], ids=["with attributes", "without"])
def test_pointer_from_the_remote_is_not_written(synced: World, attributes) -> None:
    synced.write({"Vault.md": "v"})
    synced.commit({**attributes, "Image.png": pointer(IMAGE)})
    refused(synced, "Image.png")


def test_switched_on_for_an_existing_file(synced: World) -> None:
    synced.write({"Folder/Image.png": IMAGE})
    assert synced.round() == []
    synced.commit({"Folder/.gitattributes": ATTRIBUTES[".gitattributes"]})
    refused(synced, "Folder/Image.png")
    # It goes on by itself once LFS is gone.
    synced.commit({"Folder/.gitattributes": None})
    assert synced.round() == []


def test_attributes_without_lfs_do_not_matter(synced: World) -> None:
    synced.commit({".gitattributes": "*.png binary\n*.psd filter=lfs\n", "Image.png": IMAGE})
    assert synced.round() == []
    assert (synced.vault / "Image.png").read_bytes() == IMAGE


@pytest.mark.parametrize("choice", [[], ["--keep-all"], ["--base"]], ids=["list", "keep", "base"])
def test_adopt(cli: World, choice, capsys) -> None:
    cli.write({**SEED, "Image.png": IMAGE})
    cli.commit({**SEED, **ATTRIBUTES, "Image.png": pointer(IMAGE)})
    if choice == ["--base"]:
        choice = ["--base", git(cli.remote, "rev-parse", "main").decode().strip()]
    before = cli.files(), cli.commits()
    assert main(["git", "adopt", *choice]) == 1
    assert "in Git LFS, such as Image.png" in capsys.readouterr().err
    assert (cli.files(), cli.commits()) == before
    assert cli.sync.repo.ref(BASE) is None
