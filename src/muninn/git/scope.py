"""Which paths muninn looks after, and how names are compared."""

import unicodedata
from collections.abc import Callable, Iterable, Mapping

from muninn.config import Config

PLUGIN_CODE = ("main.js", "manifest.json", "styles.css")
"""The files a plugin is installed with. They belong together."""
PLUGIN_MANIFEST = "manifest.json"
"""The file that makes a folder a plugin."""
PLUGIN_DATA = "data.json"


def nfc(path: str) -> str:
    """`path` in Unicode NFC: macOS and Linux may spell the same name differently."""
    return unicodedata.normalize("NFC", path)


def fold(path: str) -> str:
    """Equal for names that macOS or Windows take for the same file."""
    return nfc(nfc(path).lower())


def parents(path: str) -> list[str]:
    """The folders above `path`, the closest first."""
    parts = path.split("/")
    return ["/".join(parts[:end]) for end in range(len(parts) - 1, 0, -1)]


def respell(path: str, folders: Mapping[str, str]) -> str:
    """`path` with its folder spelled as in `folders`, which is keyed by the NFC spelling."""
    for folder in parents(path):
        if known := folders.get(nfc(folder)):
            return known + path[len(folder) :]
    return path


def is_text(path: str) -> bool:
    """False for file names that are not UTF-8."""
    return not any("\udc80" <= char <= "\udcff" for char in path)


def show(path: str) -> str:
    """`path` for people: without the characters that cannot be printed."""
    return path.encode(errors="surrogateescape").decode(errors="replace")


class Scope:
    def __init__(self, config: Config, ignored: Callable[[Iterable[str]], set[str]]) -> None:
        self.folder = config.vault.settings_folder
        self.plugins = f"{self.folder}/plugins"
        """The folder with a folder for each plugin."""
        self.with_plugins = config.git.plugin_files
        self._plugin_data = frozenset(config.git.plugin_data)
        self._exempt = frozenset(config.git.exempt_plugins)
        self.settings = frozenset(
            path
            for path in (f"{self.folder}/{name}" for name in config.git.settings_files)
            if not self.exempt(path)
        )
        self._patterns = bool(config.git.ignore)
        self._ignored = ignored
        self._known: dict[str, bool] = {}
        """Whether a path is ignored."""

    def select(self, paths: Iterable[str]) -> set[str]:
        """Those of `paths` that are in scope."""
        visible = {path for path in paths if self._visible(path)}
        return visible - self.ignored(visible)

    def ignored(self, paths: Iterable[str]) -> set[str]:
        """Those of `paths` that match an ignore pattern of the config."""
        if not self._patterns:
            return set()
        names = {path: nfc(path) for path in paths}
        if new := sorted(set(names.values()) - self._known.keys()):
            found = self._ignored(new)
            self._known.update((name, name in found) for name in new)
        return {path for path, name in names.items() if self._known[name]}

    def exempt(self, path: str) -> bool:
        """Whether `path` is the folder of an exempt plugin or inside it."""
        inside = path.removeprefix(f"{self.plugins}/")
        return inside != path and nfc(inside.split("/")[0]) in self._exempt

    def plugin_files(self, folder: str) -> list[str]:
        """The files that are synced of the plugin in `folder`."""
        names = PLUGIN_CODE
        if nfc(folder.rsplit("/", 1)[-1]) in self._plugin_data:
            names = (*names, PLUGIN_DATA)
        return [f"{folder}/{name}" for name in names]

    def plugin(self, path: str) -> str | None:
        """The folder of the plugin that is synced as a whole and has the file `path`."""
        folder, _, name = path.rpartition("/")
        return folder if name in PLUGIN_CODE and self._plugin_file(path) else None

    def is_setting(self, path: str) -> bool:
        """Whether `path` is a file for programs: never merged line by line, and never copied."""
        return path in self.settings or self._plugin_file(path)

    def _plugin_file(self, path: str) -> bool:
        if not self.with_plugins or not path.startswith(f"{self.plugins}/"):
            return False
        folder, plugin = path.rpartition("/")[0], path.split("/")[2]
        if folder != f"{self.plugins}/{plugin}" or plugin.startswith(".") or not is_text(plugin):
            return False
        return path in self.plugin_files(folder) and not self.exempt(path)

    def _visible(self, path: str) -> bool:
        parts = path.split("/")
        if nfc(parts[0]) == nfc(self.folder):
            return self.is_setting(path)
        # Hidden files, and with them `..` and `.git`; an empty part is not a valid path.
        return is_text(path) and not any(part == "" or part.startswith(".") for part in parts)
