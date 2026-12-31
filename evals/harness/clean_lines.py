"""The log lines of an eval program, with no private value of the deployment.

The agent library logs the error of a failed call with its traceback, and a
person saves the terminal of a sweep in a file (``docs/Vertex-Sweeps.md``).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

from katra.error_text import clean_error_text


class CleanLines(logging.Formatter):
    """Write a record as text, through :func:`~katra.error_text.clean_error_text`."""

    def __init__(self, env: Mapping[str, str]) -> None:
        super().__init__()
        self._env = env

    def format(self, record: logging.LogRecord) -> str:
        return clean_error_text(super().format(record), self._env)


def log_clean_lines() -> None:
    """Send each log line of this process to the terminal through
    :class:`CleanLines`. Each program that can pay for a call starts with this."""
    handler = logging.StreamHandler()
    handler.setFormatter(CleanLines(os.environ))
    logging.basicConfig(handlers=[handler])
