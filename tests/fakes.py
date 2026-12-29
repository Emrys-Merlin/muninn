"""Fakes of muninn's interfaces."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

START = datetime(2026, 1, 31, 12, 0, tzinfo=UTC)


class FakeClock:
    """A `Clock` on which time passes only by waiting or `advance`."""

    def __init__(self, start: datetime = START) -> None:
        self.time = start
        self.waits: list[float] = []
        self.on_wait: Callable[[], None] | None = None
        self._stopped = False

    def now(self) -> datetime:
        return self.time

    def advance(self, seconds: float) -> None:
        self.time += timedelta(seconds=seconds)

    def wait(self, seconds: float) -> bool:
        if not self._stopped:
            self.waits.append(seconds)
            self.advance(seconds)
            if self.on_wait:
                self.on_wait()
        return self._stopped

    def stop(self) -> None:
        self._stopped = True

    @property
    def stopped(self) -> bool:
        return self._stopped
