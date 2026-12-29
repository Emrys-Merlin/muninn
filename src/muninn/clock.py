"""Time as an interface, so that tests run with a fixed clock."""

import os
import select
from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """The current time, timezone-aware, in UTC."""
        ...

    def wait(self, seconds: float) -> bool:
        """Sleep for `seconds`, or until `stop` is called. True if stop was requested."""
        ...

    def stop(self) -> None:
        """Ask to stop. Safe to call from a signal handler."""
        ...

    @property
    def stopped(self) -> bool: ...


class SystemClock:
    def __init__(self) -> None:
        # A pipe rather than a threading.Event: writing to it cannot deadlock in a signal handler.
        self._read, self._write = os.pipe()
        os.set_blocking(self._write, False)
        self._stopped = False

    def now(self) -> datetime:
        return datetime.now(UTC)

    def wait(self, seconds: float) -> bool:
        if not self._stopped:
            select.select([self._read], [], [], max(seconds, 0))
        return self._stopped

    def stop(self) -> None:
        if not self._stopped:
            self._stopped = True
            os.write(self._write, b"\0")

    @property
    def stopped(self) -> bool:
        return self._stopped
