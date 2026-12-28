"""The reads of a text file and of a JSON file that name each fault.

A file that nobody can open, a file that is not UTF-8 text and a file that is
not JSON each raise the error class that the caller gives, and the message
names the file. So does a JSON file that holds no object, for a loader that
reads an object. The handler of a loader then catches one class, and none of
these faults leaves the loader as a traceback. :func:`katra.config_files.read_toml`
is the same read for a TOML file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def read_text(path: Path | str, error: type[Exception]) -> str:
    """The text of the UTF-8 file ``path``, or raise ``error``.

    A message about bytes that are not UTF-8 holds no byte of the file."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise error(f"{path}: cannot be read: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise error(f"{path}: is not UTF-8 text: {exc.reason}") from exc


def parse_json(text: str, source: str, error: type[Exception]) -> Any:
    """The JSON value of ``text``, or raise ``error`` with the name ``source``.

    ``json`` raises ``RecursionError`` for a nesting too deep to parse, and a
    plain ``ValueError`` for an integer of too many digits."""
    try:
        return json.loads(text)
    except ValueError as exc:
        raise error(f"{source}: invalid JSON: {exc}") from exc
    except RecursionError as exc:
        raise error(f"{source}: holds JSON nested too deep to read") from exc


def read_json(path: Path | str, error: type[Exception]) -> Any:
    """The JSON value that the file ``path`` holds, or raise ``error``."""
    return parse_json(read_text(path, error), str(path), error)


def parse_json_object(text: str, source: str, error: type[Exception]) -> dict[Any, Any]:
    """The JSON object of ``text``, or raise ``error`` with the name ``source``.

    It checks no key and no value of the object."""
    value = parse_json(text, source, error)
    if not isinstance(value, dict):
        raise error(f"{source}: holds no JSON object")
    return value


def read_json_object(path: Path | str, error: type[Exception]) -> dict[Any, Any]:
    """The JSON object that the file ``path`` holds, or raise ``error``."""
    return parse_json_object(read_text(path, error), str(path), error)
