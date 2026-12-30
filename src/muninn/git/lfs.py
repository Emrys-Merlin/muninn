"""Git LFS: large files are kept on a server of their own, and Git has a small pointer to each."""

import re
from typing import NamedTuple

POINTER_LIMIT = 1024
"""Bytes. Git LFS takes no larger file for a pointer."""

_POINTER = re.compile(
    rb"version https://git-lfs\.github\.com/spec/v1\noid sha256:([0-9a-f]{64})\nsize (\d+)\n"
)


class Pointer(NamedTuple):
    """What Git has in place of a file."""

    sha256: str
    size: int


def parse_pointer(data: bytes) -> Pointer | None:
    """The pointer that `data` is, or None if it is a file of its own."""
    match = _POINTER.fullmatch(data)
    return Pointer(match[1].decode(), int(match[2])) if match else None
