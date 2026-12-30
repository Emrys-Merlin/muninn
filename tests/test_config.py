"""Loading and validating the config, and `muninn check-config`."""

import tomllib
from dataclasses import fields
from pathlib import Path

import pytest

from muninn.cli import main
from muninn.config import CONFIG_ENV, SECTIONS, ConfigError, attribute, load_config

EXAMPLE = Path(__file__).parent.parent / "config.example.toml"
KEY = "MUNINN_GIT_SSH_KEY"


def write(tmp_path: Path, text: str, **env: str) -> dict[str, str]:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return {CONFIG_ENV: str(path), **env}


def test_example_shows_the_defaults(tmp_path) -> None:
    example = load_config({CONFIG_ENV: str(EXAMPLE)})
    empty = load_config(write(tmp_path, ""))
    for name in SECTIONS:
        assert getattr(example, attribute(name)) == getattr(empty, attribute(name))


def test_example_names_every_key() -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    document = tomllib.loads(text)
    assert set(document) == set(SECTIONS)
    for name, cls in SECTIONS.items():
        for key in (f.name for f in fields(cls)):  # ty: ignore[invalid-argument-type]
            assert key in document[name] or f"# {key} = " in text, f"{name}.{key}"


def test_values_are_read_and_frozen(tmp_path) -> None:
    config = load_config(write(tmp_path, '[vault]\npath = "/v"\n[git]\nignore = ["*.iso"]\n'))
    assert config.vault.path == Path("/v")
    assert config.git.ignore == ("*.iso",)
    with pytest.raises(AttributeError):
        config.git.interval = 5  # ty: ignore[invalid-assignment]


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("colour = 1", "colour"),
        ("[zotero]", "zotero"),
        ("git = 1", "git: expected a table"),
        ("[git]\nremot = 'x'", "git.remot: unknown key"),
        ("[git]\ninterval = '60'", "git.interval: expected an integer"),
        ("[git]\ninterval = true", "git.interval: expected an integer"),
        ("[git]\nremote = 1", "git.remote: expected a string"),
        ("[git]\nignore = 'x'", "git.ignore: expected an array"),
        ("[git]\nignore = [1]", r"git.ignore\[0\]: expected a string"),
        ("[git]\ninterval = 0", "git.interval"),
        ("[git]\ndeletion_limit = -1", "git.deletion_limit"),
        ("[git]\nbranch = ' '", "git.branch"),
        ("[git]\nremote = 'https://token@example.com/v.git'", "git.remote"),
        ("[git]\nremote = 'ssh://git:pass@example.com/v.git'", "git.remote"),
        ("[git]\nconflict_copy_name = '{stem}{suffix}'", "git.conflict_copy_name"),
        ("[git]\nconflict_copy_name = '{stem}{time:x}{suffix}'", "git.conflict_copy_name"),
        ("[git]\nconflict_copy_name = '{'", "git.conflict_copy_name"),
        ("[git]\nconflict_mode = 'merge'", "git.conflict_mode"),
        ("[git]\nconflict_branch_prefix = ''", "git.conflict_branch_prefix"),
        ("[git]\nconflict_branch_prefix = 'a b/'", "git.conflict_branch_prefix"),
        ("[git]\nconflict_branch_prefix = '/a/'", "git.conflict_branch_prefix"),
        ("[git]\nconflict_branch_prefix = 'a.lock/'", "git.conflict_branch_prefix"),
        ("[git]\nconflict_branch_prefix = 'ma'", "git.conflict_branch_prefix"),
        ("[git]\nsettings_files = ['../x.json']", "git.settings_files"),
        ("[git]\nexempt_plugins = ['a/b']", "git.exempt_plugins"),
        ("[git]\nplugin_files = true\nplugin_data = ['']", "git.plugin_data"),
        ("[git]\nplugin_data = ['a']", "git.plugin_data: needs git.plugin_files"),
        (
            "[git]\nplugin_files = true\nplugin_data = ['a']\nexempt_plugins = ['a']",
            "git.plugin_data: a is also in git.exempt_plugins",
        ),
        ("[vault]\npath = 'relative'", "vault.path"),
        ("[vault]\nsettings_folder = 'a/b'", "vault.settings_folder"),
        ("[git", "not valid TOML"),
    ],
)
def test_bad_config_names_the_key(tmp_path, text, key) -> None:
    with pytest.raises(ConfigError, match=key):
        load_config(write(tmp_path, text))


@pytest.mark.parametrize(
    "remote",
    ["git@example.com:a/v.git", "ssh://git@example.com/v.git", "https://example.com/v", "/srv/v"],
)
def test_remote_forms(tmp_path, remote) -> None:
    config = load_config(write(tmp_path, f"[git]\nremote = '{remote}'"))
    assert config.git.remote == remote
    config.require("git")


def test_remote_is_only_needed_by_git(tmp_path) -> None:
    config = load_config(write(tmp_path, ""))
    assert config.missing("vault") == []
    with pytest.raises(ConfigError, match=r"git\.remote"):
        config.require("git")


def test_known_hosts_next_to_the_config(tmp_path, monkeypatch) -> None:
    env = write(tmp_path, "[git]\nremote = '/srv/v'")
    assert load_config(env).git.known_hosts is None
    (tmp_path / "known_hosts").touch()
    config = load_config(env)
    assert config.git.known_hosts == tmp_path / "known_hosts"
    config.require("git")
    monkeypatch.chdir(tmp_path)
    assert load_config({CONFIG_ENV: "config.toml"}).git.known_hosts == tmp_path / "known_hosts"


def test_known_hosts_that_is_set_wins(tmp_path) -> None:
    (tmp_path / "known_hosts").touch()
    other = tmp_path / "other"
    env = write(tmp_path, f"[git]\nremote = '/srv/v'\nknown_hosts = '{other}'")
    config = load_config(env)  # The other jobs still start.
    with pytest.raises(ConfigError, match=rf"git\.known_hosts: cannot read {other}: No such file"):
        config.require("git")
    other.touch()
    config.require("git")
    assert config.git.known_hosts == other


def test_missing_file(tmp_path) -> None:
    with pytest.raises(ConfigError, match=CONFIG_ENV):
        load_config({CONFIG_ENV: str(tmp_path / "none.toml")})


def test_secret_from_variable_or_file(tmp_path) -> None:
    config = load_config(write(tmp_path, "", **{KEY: "hunter2"}))
    assert config.secrets[KEY].value == "hunter2"
    assert "hunter2" not in repr(config)

    file = tmp_path / "key"
    file.write_text("from-file\n", encoding="utf-8")
    secret = load_config(write(tmp_path, "", **{f"{KEY}_FILE": str(file)})).secrets[KEY]
    assert (secret.value, secret.path) == ("from-file", file)

    assert load_config(write(tmp_path, "", **{KEY: ""})).secrets == {}


def test_secret_errors(tmp_path) -> None:
    empty = tmp_path / "empty"
    empty.write_text("\n", encoding="utf-8")
    for env in (
        {KEY: "a", f"{KEY}_FILE": str(empty)},
        {f"{KEY}_FILE": str(empty)},
        {f"{KEY}_FILE": str(tmp_path / "none")},
    ):
        with pytest.raises(ConfigError, match=KEY):
            load_config(write(tmp_path, "", **env))


def test_check_config_prints_settings_without_secrets(tmp_path, monkeypatch, capsys) -> None:
    env = write(tmp_path, '[git]\nremote = "git@example.com:a/v.git"\n', **{KEY: "hunter2"})
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert main(["check-config"]) == 0
    out = capsys.readouterr().out
    assert f"# {KEY}: set" in out
    assert "hunter2" not in out
    assert "git job cannot start" not in out
    printed = tomllib.loads(out)
    assert printed["git"]["remote"] == "git@example.com:a/v.git"
    assert printed["git"]["interval"] == 60


def test_check_config_lists_unmet_needs(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv(CONFIG_ENV, write(tmp_path, "")[CONFIG_ENV])
    monkeypatch.delenv(KEY, raising=False)
    monkeypatch.delenv(f"{KEY}_FILE", raising=False)
    assert main(["check-config"]) == 0
    out = capsys.readouterr().out
    assert f"# {KEY}: not set" in out
    assert "# the git job cannot start: git.remote is not set" in out


def test_check_config_shows_known_hosts(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv(CONFIG_ENV, write(tmp_path, "")[CONFIG_ENV])
    assert main(["check-config"]) == 0
    assert "# known_hosts is not set" in capsys.readouterr().out
    file = tmp_path / "known_hosts"
    file.touch()
    assert main(["check-config"]) == 0
    assert tomllib.loads(capsys.readouterr().out)["git"]["known_hosts"] == str(file)


def test_check_config_warns_if_plugins_cannot_arrive(tmp_path, monkeypatch, capsys) -> None:
    def warns(text: str) -> bool:
        monkeypatch.setenv(CONFIG_ENV, write(tmp_path, text)[CONFIG_ENV])
        assert main(["check-config"]) == 0
        out = capsys.readouterr().out
        tomllib.loads(out)
        return "# warning: git.plugin_files is on" in out

    on = "[git]\nplugin_files = true\n"
    assert warns(on)
    assert not warns("")
    assert not warns(on + '[sync]\nconfig_categories = ["community-plugin-data"]')
    assert not warns(on + '[status]\njobs = ["git"]')  # Something else syncs the vault.


def test_check_config_exits_1_on_a_bad_config(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv(CONFIG_ENV, write(tmp_path, "[git]\ninterval = 'x'")[CONFIG_ENV])
    assert main(["check-config"]) == 1
    assert "git.interval" in capsys.readouterr().err
