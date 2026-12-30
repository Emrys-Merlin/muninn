"""Reading the vault: which files it has, and their exact content."""

import os
import stat
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from muninn.atomic import TEMP_PREFIX
from muninn.git.scope import Scope, is_text, nfc
from muninn.runner import NeedsPerson, RetryableFailure

STALE = 3600
"""Seconds after which a temporary file was surely left by a crash."""


class VaultBusy(Exception):
    """The vault changed while it was read."""


@dataclass
class Scan:
    """The part of the vault that is in scope. Paths are relative and spelled as on disk."""

    changed: datetime
    """The last change of a file, or of a folder's list of files."""
    files: dict[str, os.stat_result] = field(default_factory=dict)
    left_out: dict[str, str] = field(default_factory=dict)
    """What cannot be committed, with the reason."""
    folders: dict[str, str] = field(default_factory=dict)
    """The folders, keyed by their NFC spelling."""
    names: set[str] = field(default_factory=set)
    """All files and folders seen, also those that are not in scope."""

    def signature(self) -> object:
        """Differs if anything has changed."""
        files = {
            path: (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            for path, info in self.files.items()
        }
        return files, self.left_out


class Vault:
    def __init__(self, path: Path, scope: Scope) -> None:
        self.path = path
        self._scope = scope

    def scan(self) -> Scan:
        """List the vault. Symbolic links are not followed. What cannot be read is an error."""
        if not self.path.is_dir():
            raise NeedsPerson(f"the vault folder {self.path} is missing; is the volume mounted?")
        found: dict[str, os.stat_result] = {}
        errors: dict[str, OSError] = {}
        self._walk(found, errors)
        scan = Scan(changed=datetime.fromtimestamp(self.path.stat().st_ctime, UTC))
        # `_` stands for a file in the folder: a pattern may cover the folder as a whole.
        skipped = {
            path.removesuffix("/_") for path in self._scope.ignored(f"{e}/_" for e in errors)
        }
        for path, error in errors.items():
            if path not in skipped:
                raise RetryableFailure(f"cannot read {path or self.path}: {error.strerror}")
        self._find_settings(found)
        if self._scope.with_plugins:
            self._find_plugins(found)
        scan.names = set(found)
        ignored = self._scope.ignored(found)
        for path, info in found.items():
            if path not in ignored:
                self._add(scan, path, info)
        return scan

    def remove_leftovers(self, now: datetime) -> None:
        """Delete the temporary files of muninn processes that were killed."""
        for folder, _, names in self.path.walk():
            for name in names:
                if name.startswith(TEMP_PREFIX):
                    with suppress(FileNotFoundError):
                        if now.timestamp() - (folder / name).lstat().st_ctime > STALE:
                            (folder / name).unlink()

    def read(self, path: str) -> bytes:
        """The content of a file; `VaultBusy` if it changes meanwhile or has gone."""
        try:
            # A link or a pipe that took the file's place must not be followed or waited for.
            descriptor = os.open(self.path / path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as file:
                before = os.fstat(file.fileno())
                data = file.read()
                after = os.fstat(file.fileno())
        except FileNotFoundError:
            raise VaultBusy(path) from None
        except OSError as error:
            raise RetryableFailure(f"cannot read {path}: {error.strerror}") from None
        if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
            raise VaultBusy(path)
        return data

    def _walk(self, found: dict[str, os.stat_result], errors: dict[str, OSError]) -> None:
        folders = [""]
        while folders:
            folder = folders.pop()
            try:
                with os.scandir(self.path / folder) as entries:
                    for entry in entries:
                        path = f"{folder}/{entry.name}".removeprefix("/")
                        if entry.name.startswith(".") or path == self._scope.folder:
                            continue
                        found[path] = entry.stat(follow_symlinks=False)
                        if stat.S_ISDIR(found[path].st_mode):
                            folders.append(path)
            except FileNotFoundError:
                raise VaultBusy(folder) from None
            except OSError as error:
                errors[folder] = error

    def _find_settings(self, found: dict[str, os.stat_result]) -> None:
        for path in self._scope.settings:
            parts = path.split("/")
            for end in range(1, len(parts) + 1):
                try:
                    info = (self.path / "/".join(parts[:end])).lstat()
                except FileNotFoundError, NotADirectoryError:
                    break
                except OSError as error:
                    raise RetryableFailure(f"cannot read {path}: {error.strerror}") from None
                if end == len(parts) or stat.S_ISLNK(info.st_mode):
                    found[path] = info
                    break

    def _find_plugins(self, found: dict[str, os.stat_result]) -> None:
        path = self._scope.folder
        try:
            self._check_folder(path)
            path = self._scope.plugins
            info = self._check_folder(path)
            names = os.listdir(self.path / path)
        except FileNotFoundError:
            return
        except OSError as error:
            raise RetryableFailure(f"cannot read {path}: {error.strerror}") from None
        found[path] = info
        for name in names:
            folder = f"{path}/{name}"
            if not name.startswith(".") and is_text(name) and not self._scope.exempt(folder):
                self._find_plugin(folder, found)

    def _check_folder(self, path: str) -> os.stat_result:
        info = (self.path / path).lstat()
        if not stat.S_ISDIR(info.st_mode):
            # To go on would look as if all plugins had been deleted.
            raise NeedsPerson(f"{path} is not a folder, which git.plugin_files needs")
        return info

    def _find_plugin(self, folder: str, found: dict[str, os.stat_result]) -> None:
        try:
            info = (self.path / folder).lstat()
            if stat.S_ISLNK(info.st_mode):
                # Reported, and so not taken for deleted.
                found.update(dict.fromkeys(self._scope.plugin_files(folder), info))
            elif stat.S_ISDIR(info.st_mode):
                found[folder] = info
                for file in self._scope.plugin_files(folder):
                    with suppress(FileNotFoundError):
                        found[file] = (self.path / file).lstat()
        except FileNotFoundError:
            raise VaultBusy(folder) from None
        except OSError as error:
            raise RetryableFailure(f"cannot read {folder}: {error.strerror}") from None

    def _add(self, scan: Scan, path: str, info: os.stat_result) -> None:
        # Not the modification time, which a sync tool may set to that of the original.
        scan.changed = max(scan.changed, datetime.fromtimestamp(info.st_ctime, UTC))
        if stat.S_ISDIR(info.st_mode) and not self._scope.is_setting(path):
            scan.folders[nfc(path)] = path
        elif not is_text(path):
            scan.left_out[path] = "its name is not valid UTF-8"
        elif stat.S_ISREG(info.st_mode):
            scan.files[path] = info
        elif stat.S_ISLNK(info.st_mode):
            scan.left_out[path] = "it is a symbolic link"
        else:
            scan.left_out[path] = "it is not a regular file"
