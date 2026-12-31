"""Refuse a pull request that changes the experiment ledger and code together.

Ledger rows and grants go to ``main`` through their own pull request, so a
reverted candidate does not take its record with it (the "Isolation" section of
``.claude/skills/quality-audit/references/experiment-protocol.md``). This
script fails when the paths that a pull request changes hold a ledger file and a
code path.

A record pull request may also change a guide, an ADR, a test or an archived
run, so only the paths in :data:`CODE` count as code: the paths a candidate
change touches, and that a revert takes away.

The command then runs :func:`evals.harness.grant_changes.check_grants`, which refuses
a changed grant unless the maintainer opened the pull request from a branch of
this repository, and :func:`evals.harness.machine_paths.check_records`, which
refuses a new line of a record that holds a path of a developer machine.

Standard library only: ``.github/workflows/ledger.yml`` runs the base branch's
copy with the runner's own Python, before any dependency is installed.
``.github/scripts/five_class_read.py`` holds the rule of the merge base, so its
folder is on the import path::

    PYTHONPATH=.github/scripts python3 -m evals.harness.ledger_isolation \\
        BASE HEAD AUTHOR HEAD_OWNER MAINTAINER

Each check compares the head with the one merge base.
``GITHUB_STEP_SUMMARY`` names the file that gets the changed grants.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from five_class_read import changed_paths, merge_base

from evals.harness.grant_changes import check_grants
from evals.harness.machine_paths import RECORDS, check_records
from evals.harness.printable import log_line

#: The folders that hold the ledger: one JSONL file of rows for each audit,
#: and one JSONL file of grants for each audit.
LEDGER_DIRS: tuple[str, ...] = ("evals/experiments", "evals/experiments/grants")

#: The code paths, as ``fnmatch`` patterns, in which ``*`` also matches ``/``.
CODE = (
    "src/*",
    "webapp/*",
    "prompts/*",
    "evals/prompts/*",
    "frameworks/*",
    "domains/*",
    "config/*",
    "evals/harness/*",
    "evals/*.py",
    ".github/*",
    ".githooks/*",
    "pyproject.toml",
    "uv.lock",
)


def is_ledger(path: str) -> bool:
    """Whether ``path`` is a file of ledger rows or of grants."""
    posix = PurePosixPath(path)
    return posix.suffix == ".jsonl" and posix.parent.as_posix() in LEDGER_DIRS


def is_code(path: str) -> bool:
    """Whether ``path`` is code outside the audit records."""
    outside = not path.startswith(RECORDS)
    return outside and any(fnmatchcase(path, pattern) for pattern in CODE)


def code_beside_ledger(paths: Iterable[str]) -> tuple[str, ...]:
    """The code paths in ``paths``, where ``paths`` also change the ledger."""
    changed = tuple(paths)
    if not any(is_ledger(path) for path in changed):
        return ()
    return tuple(path for path in changed if is_code(path))


def main(base: str, head: str, author: str, head_owner: str, maintainer: str) -> int:
    start = merge_base(base, head)
    paths = changed_paths(start, head)
    code = code_beside_ledger(paths)
    if code:
        ledger = [path for path in paths if is_ledger(path)]
        print(
            "This pull request changes the experiment ledger and code. Ledger"
            " rows and grants go to main in their own pull request, so a"
            " reverted candidate keeps its record.",
            file=sys.stderr,
        )
        print("Ledger:", *map(log_line, ledger), sep="\n  ", file=sys.stderr)
        print("Code:", *map(log_line, code), sep="\n  ", file=sys.stderr)
    refused = check_grants(start, head, author, head_owner, maintainer)
    machine = check_records(start, head)
    return 1 if code or refused or machine else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
