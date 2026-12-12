"""Logging setup shared by the scanner (the GUI has its own uvicorn filters).

One plain-text format on stderr. Secrets (the bot token) are replaced by
``<redacted>`` in every record, and httpx/httpcore are kept at WARNING: at
INFO httpx logs every request URL, and Bot API URLs contain the token.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
QUIET_LOGGERS = ("httpx", "httpcore", "uvicorn.access")


class RedactingFilter(logging.Filter):
    """Replace every secret in the formatted message (args included)."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        self.secrets = tuple(
            secret for secret in secrets if secret and len(secret) >= 8
        )

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.secrets:
            return True
        message = record.getMessage()
        redacted = message
        for secret in self.secrets:
            redacted = redacted.replace(secret, "<redacted>")
        if redacted != message:
            record.msg = redacted
            record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            for secret in self.secrets:
                record.exc_text = record.exc_text.replace(secret, "<redacted>")
        return True


def configure(level: str, *, secrets: Iterable[str] = ()) -> None:
    """Configure the root logger once (idempotent)."""
    root = logging.getLogger()
    root.setLevel(level)
    handler = next(
        (h for h in root.handlers if getattr(h, "_iks_handler", False)), None
    )
    if handler is None:
        handler = logging.StreamHandler()
        handler._iks_handler = True  # type: ignore[attr-defined]
        handler.setFormatter(logging.Formatter(FORMAT))
        root.addHandler(handler)
    handler.filters = [RedactingFilter(secrets)]
    for name in QUIET_LOGGERS:
        quiet = logging.getLogger(name)
        if quiet.level < logging.WARNING:
            quiet.setLevel(logging.WARNING)
