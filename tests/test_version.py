from importlib.metadata import version

import pytest

import muninn
from muninn.cli import main


def test_version_flag_prints_version(monkeypatch, capsys) -> None:
    monkeypatch.setattr(muninn, "__version__", "1.2.3")
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == "1.2.3\n"


def test_version_comes_from_package_metadata() -> None:
    assert muninn.__version__ == version("muninn")


def test_help_names_the_command(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("usage: muninn")


def test_without_arguments_is_a_usage_error(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2
    assert "usage: muninn" in capsys.readouterr().err
