"""Which paths muninn looks after, and how names are compared."""

import unicodedata
from collections.abc import Callable, Iterable, Mapping

from muninn.config import Config


def nfc(path: str) -> str:
    """`path` in Unicode NFC: macOS and Linux may spell the same name differently."""
    return unicodedata.normalize("NFC", path)


def fold(path: str) -> str:
    """Equal for names that some file systems take for the same file."""
    return nfc(nfc(path).casefold())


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
        self.settings = frozenset(f"{self.folder}/{name}" for name in config.git.settings_files)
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

    def _visible(self, path: str) -> bool:
        parts = path.split("/")
        if nfc(parts[0]) == nfc(self.folder):
            return path in self.settings
        # Hidden files, and with them `..` and `.git`; an empty part is not a valid path.
        return is_text(path) and not any(part == "" or part.startswith(".") for part in parts)
