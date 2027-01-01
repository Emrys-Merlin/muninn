"""Community plugins: the list of active ones, and since when their files are synced."""

import json
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from muninn.atomic import atomic_write
from muninn.config import Config

PLUGIN_LIST = "community-plugins.json"
"""The file in the settings folder with the IDs of the active plugins."""


class NotAPluginList(Exception):
    """The file is not a list of plugin IDs, for instance because it is damaged."""

    def __init__(self) -> None:
        super().__init__("it is not a list of plugin IDs")


class PluginList:
    """Carries the list of active plugins from one side to the other, except for exempt plugins.

    A file that is missing is None and counts as an empty list.
    """

    def __init__(self, config: Config) -> None:
        self._exempt = frozenset(config.git.exempt_plugins)
        path = f"{config.vault.settings_folder}/{PLUGIN_LIST}"
        synced = PLUGIN_LIST in config.git.settings_files
        self.path = path if self._exempt and synced else None
        """The path of the list, or None if it is a settings file like any other."""

    def carry(self, source: bytes | None, target: bytes | None) -> bytes | None:
        """What `target` must become to agree with `source`; `target` itself if it does already.

        Raises `NotAPluginList` if `source` is none. Such a `target` is replaced.
        """
        new = _parse(source)
        try:
            old = _parse(target)
        except NotAPluginList:
            old = []
        own = [plugin for plugin in old if plugin in self._exempt]
        others = [plugin for plugin in new if plugin not in self._exempt]
        if not own and len(others) == len(new):
            return source
        if others == [plugin for plugin in old if plugin not in self._exempt]:
            return target
        if source is None and not own:
            return None
        plugins = others + own
        if plugins == new:
            return source
        # The form in which Obsidian writes it.
        return json.dumps(plugins, indent=2, ensure_ascii=False).encode()


def _parse(data: bytes | None) -> list[str]:
    if data is None:
        return []
    try:
        plugins = json.loads(data)
    except ValueError:
        raise NotAPluginList from None
    if not isinstance(plugins, list) or not all(isinstance(plugin, str) for plugin in plugins):
        raise NotAPluginList
    return plugins


class PluginRecord:
    """Remembers which plugin files the settings covered when the vault last matched the base.

    The base can contain files of plugins that were out of scope until now. Nobody compared those
    with the vault, so a file missing there was not deleted there.
    """

    _KEYS = ("plugin_files", "plugin_data", "exempt_plugins")

    def __init__(self, path: Path, config: Config) -> None:
        self._path = path
        self._config = config

    def before(self) -> Config:
        """The config with the plugin settings of that time."""
        old: dict[str, object] = {"plugin_files": False, "plugin_data": (), "exempt_plugins": ()}
        try:
            saved = json.loads(self._path.read_bytes())
            old["plugin_files"] = bool(saved["plugin_files"])
            old |= {key: _ids(saved[key]) for key in self._KEYS[1:]}
        except OSError, ValueError, KeyError, TypeError:
            # Too little is safe: a plugin deleted meanwhile comes back, and nothing is lost.
            old["plugin_files"] = False
        return replace(self._config, git=replace(self._config.git, **old))

    def save(self) -> None:
        git = self._config.git
        if not git.plugin_files:
            self._path.unlink(missing_ok=True)
            return
        data = json.dumps({key: getattr(git, key) for key in self._KEYS}).encode()
        if not self._path.exists() or self._path.read_bytes() != data:
            atomic_write(self._path, data)


def _ids(values: Iterable[object]) -> tuple[str, ...]:
    return tuple(str(value) for value in values)
