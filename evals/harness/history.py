"""Old commit IDs, resolved through the history rewrite maps.

A history rewrite gives commits new IDs, and ``docs/history/`` keeps one map
per rewrite from each old ID to the new one. A record that is signed or
append-only keeps the ID it was written with, such as a Baseline's identity or
an experiment's revision. So a reader that asks git about a recorded commit
resolves the ID here first, and follows every rewrite since the record.

A recorded commit ID comes from a data file, and a pull request can change that
file. :data:`COMMIT_ID` is the one shape of such an ID. Each reader of a
recorded ID refuses another shape, so git never gets another text as a revision.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

from evals.harness.paths import REPO_ROOT
from katra.file_reads import read_text

__all__ = [
    "COMMIT_ID",
    "HISTORY_DIR",
    "HistoryError",
    "current_commit",
    "is_commit_id",
]

HISTORY_DIR = REPO_ROOT / "docs" / "history"

#: A full or abbreviated commit ID. A model field takes it as its pattern, and
#: :func:`is_commit_id` reads it for other values.
COMMIT_ID = r"^[0-9a-f]{7,40}$"


class HistoryError(ValueError):
    """A history rewrite map that does not read, or a line of it that does not
    hold two commit IDs."""


def is_commit_id(value: str) -> bool:
    """Whether ``value`` has the shape of :data:`COMMIT_ID`."""
    return re.fullmatch(COMMIT_ID, value) is not None


@cache
def _renames(directory: Path) -> dict[str, str]:
    """Every old ID to its new one, across every map in ``directory``.

    Raises :class:`HistoryError` for a file that is not text, or a line that
    is not two commit IDs."""
    renames: dict[str, str] = {}
    for path in sorted(directory.glob("*.tsv")):
        lines = read_text(path, HistoryError).splitlines()
        for number, line in enumerate(lines[1:], start=2):
            ids = line.split("\t")
            if len(ids) != 2 or not all(map(is_commit_id, ids)):
                raise HistoryError(
                    f"{path.name}:{number}: not an old and a new commit ID,"
                    " with one tab between them"
                )
            old, new = ids
            renames[old] = new
    return renames


def current_commit(commit: str, directory: Path = HISTORY_DIR) -> str:
    """The ID ``commit`` has now, or ``commit`` itself where no rewrite renamed it."""
    renames = _renames(directory)
    seen: set[str] = set()
    while commit in renames and commit not in seen:
        seen.add(commit)
        commit = renames[commit]
    return commit
