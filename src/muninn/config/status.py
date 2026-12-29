"""`[status]`: the status folder and endpoints, shared by all jobs."""

from dataclasses import dataclass
from pathlib import Path

from muninn.config.base import ConfigError, Section

JOBS = ("sync", "import", "git")


@dataclass(frozen=True)
class StatusSettings(Section):
    folder: Path = Path("/status")
    jobs: tuple[str, ...] = JOBS
    attempts: int = 3
    retry_max: int = 900
    round_limit: int = 3600
    sync_port: int = 8081
    import_port: int = 8082
    git_port: int = 8083

    def port(self, job: str) -> int:
        return getattr(self, f"{job}_port")

    def validate(self) -> None:
        if not self.folder.is_absolute():
            raise ConfigError("status.folder: must be an absolute path")
        if set(self.jobs) - set(JOBS) or len(set(self.jobs)) != len(self.jobs):
            raise ConfigError(f"status.jobs: must list each job once, out of {', '.join(JOBS)}")
        for key in ("attempts", "retry_max", "round_limit"):
            if getattr(self, key) < 1:
                raise ConfigError(f"status.{key}: must be at least 1")
        for job in JOBS:
            if not 1 <= self.port(job) <= 65535:
                raise ConfigError(f"status.{job}_port: must be a port number")
        if len({self.port(job) for job in JOBS}) != len(JOBS):
            raise ConfigError("status: the ports of the jobs must differ")
