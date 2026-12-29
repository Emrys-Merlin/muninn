"""Keeping secrets out of logs and status files."""

import logging
import re
from collections.abc import Iterable

MASK = "***"
_URL_CREDENTIALS = re.compile(r"(?<=://)[^/\s@'\"]+(?=@)")
# Shorter lines of a multi-line secret (a key file) are too common to search for.
_MIN_LINE = 8


class Redactor:
    """Replaces the secret values it knows, and credentials in URLs."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._values: set[str] = set()
        for secret in secrets:
            self.add(secret)

    def add(self, secret: str) -> None:
        """Add a secret, for instance a token obtained at run time."""
        lines = secret.splitlines()
        if len(lines) > 1:
            self._values.update(
                line for line in lines if len(line) >= _MIN_LINE and not line.startswith("-----")
            )
        if secret.strip():
            self._values.add(secret)

    def __call__(self, text: str) -> str:
        # Longest first, so that no secret is left partly visible.
        for value in sorted(self._values, key=len, reverse=True):
            text = text.replace(value, MASK)
        return _URL_CREDENTIALS.sub(MASK, text)


class RedactingFormatter(logging.Formatter):
    """Redacts the whole formatted record, tracebacks included."""

    def __init__(self, redactor: Redactor) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        return self._redactor(super().format(record))


def setup_logging(redactor: Redactor) -> None:
    """Send all logging to stderr, redacted."""
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter(redactor))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
