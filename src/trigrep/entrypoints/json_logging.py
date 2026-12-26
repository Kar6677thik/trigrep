"""JSON log lines on standard error, for the commands that do long work.

``search`` never logs and does not import this: ``logging`` is start-up time that
every query would pay (ADR-0003).
"""

from __future__ import annotations

import json
import logging
import sys


class JsonFormatter(logging.Formatter):
    """One JSON object per record."""

    def format(self, record: logging.LogRecord) -> str:
        """Level, logger name and message."""
        return json.dumps(
            {"level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        )


def configure() -> None:
    """Send warnings and above to standard error."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.WARNING, handlers=[handler])
