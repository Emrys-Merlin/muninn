"""Atomic writes and redaction."""

import logging
import stat

import pytest

from muninn.atomic import atomic_create, atomic_write
from muninn.redact import RedactingFormatter, Redactor


def test_atomic_write_replaces_and_keeps_permissions(tmp_path) -> None:
    path = tmp_path / "note.md"
    atomic_write(path, b"one")
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    path.chmod(0o600)
    atomic_write(path, b"two")
    assert path.read_bytes() == b"two"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_create_never_replaces(tmp_path) -> None:
    path = tmp_path / "note.md"
    atomic_create(path, b"one")
    with pytest.raises(FileExistsError):
        atomic_create(path, b"two")
    assert path.read_bytes() == b"one"
    assert list(tmp_path.iterdir()) == [path]


def test_crash_before_the_move_leaves_the_old_content(tmp_path, monkeypatch) -> None:
    path = tmp_path / "note.md"
    path.write_bytes(b"old")

    def crash(*_args) -> None:
        raise OSError("crash")

    monkeypatch.setattr("os.replace", crash)
    with pytest.raises(OSError, match="crash"):
        atomic_write(path, b"new")
    assert path.read_bytes() == b"old"


def test_redactor() -> None:
    redact = Redactor(["abc", "abcdef", "-----BEGIN KEY-----\nc2VjcmV0LWxpbmU\n-----END KEY-----"])
    assert redact("abcdef abc") == "*** ***"
    assert redact("bad line c2VjcmV0LWxpbmU") == "bad line ***"
    assert redact("-----BEGIN KEY-----") == "-----BEGIN KEY-----"
    assert redact("https://token@example.com/a") == "https://***@example.com/a"
    redact.add("later")
    assert redact("later") == "***"


def test_log_records_and_tracebacks_are_redacted() -> None:
    formatter = RedactingFormatter(Redactor(["hunter2"]))
    try:
        raise ValueError("hunter2")
    except ValueError as error:
        record = logging.LogRecord(
            "x", logging.ERROR, __file__, 1, "got %s", ("hunter2",), (type(error), error, None)
        )
    text = formatter.format(record)
    assert "hunter2" not in text
    assert "got ***" in text
