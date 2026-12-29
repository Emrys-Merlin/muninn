"""`[state]`: what the jobs keep between restarts."""

from dataclasses import dataclass
from pathlib import Path

from muninn.config.base import ConfigError, Section


@dataclass(frozen=True)
class StateSettings(Section):
    folder: Path = Path("/state")

    def job_folder(self, job: str) -> Path:
        return self.folder / job

    def validate(self) -> None:
        if not self.folder.is_absolute():
            raise ConfigError("state.folder: must be an absolute path")
