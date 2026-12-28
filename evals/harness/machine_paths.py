"""Refuse a path of a developer machine in a new line of an experiment record.

A record keeps what its run wrote, so a tracked record can hold such a path. A
new record names its files by their path in the tree: a path of a developer
machine opens on no other machine, a reboot deletes a temporary folder, and a
home folder holds the name of a user. :func:`check_records` reads each line that
a pull request adds or changes under :data:`RECORDS`, so the records that the
base holds need no list of exceptions. :func:`evals.harness.audit.admit` reads
each field of a new ledger row with :func:`holds_a_machine_path` before it
appends the row.

Standard library only, as :mod:`evals.harness.ledger_isolation` is: the
``Ledger`` workflow runs the base branch's copy through that module.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from evals.harness.git_calls import git, git_bytes
from evals.harness.printable import log_line

#: The folder of the experiment records. A code path in it is part of a record.
RECORDS = "evals/experiments/"

#: A path of a developer machine on Linux and macOS: a temporary folder of a
#: user (``/tmp/``, ``/var/folders/``, each also under ``/private``) or a home
#: folder (``/home/<name>``, ``/Users/<name>``), where the next name starts with
#: a letter, a digit or an underscore. The path starts the text, follows a
#: character that no path or URL holds, or follows the JSON escape of a control
#: character, such as ``\n`` or ``\u001b``. So a path in the tree, a folder of a
#: container image such as ``/app`` or ``/root``, a URL (``file://`` too), a
#: path under ``~`` and a placeholder such as ``/home/<user>/`` do not match. A
#: path after a colon matches, as in a ``PATH`` list or an ``scp`` target. A path
#: that a JSON text writes with ``\/`` does not match; ``json.dumps`` does not
#: write that form.
MACHINE_PATH = re.compile(
    r"(?:(?<![\w./~-])|(?<=\\[bfnrt])|(?<=\\u[0-9a-fA-F]{4}))"
    r"(?:/private)?/(?:tmp|var/folders|home|Users)/\w"
)


def holds_a_machine_path(text: str) -> bool:
    """Whether ``text`` holds a :data:`MACHINE_PATH`."""
    return MACHINE_PATH.search(text) is not None


def _text(commit: str, path: str) -> str:
    """The text of ``path`` at ``commit``, empty where the commit holds none."""
    listed = git(Path(), "ls-tree", "--name-only", names=[commit], paths=[path])
    if not listed:
        return ""
    blob = git_bytes(Path(), "show", names=[f"{commit}:{path}"])
    return blob.decode("utf-8", "replace")


def new_lines(before: str, after: str) -> Iterator[tuple[int, str]]:
    """Each line of ``after`` that ``before`` does not hold, with its number,
    as often as ``after`` holds it more than ``before`` does."""
    held = Counter(before.splitlines())
    for number, line in enumerate(after.splitlines(), 1):
        if held[line]:
            held[line] -= 1
        else:
            yield number, line


def machine_path_lines(base: str, head: str) -> list[str]:
    """``path:line`` for each line under :data:`RECORDS` that ``head`` adds to
    or changes from the merge base with ``base``, and that holds a
    :data:`MACHINE_PATH`."""
    fork = git(Path(), "merge-base", names=[base, head]).strip()
    listed = git(
        Path(),
        "diff",
        "--name-only",
        "--no-renames",
        "--diff-filter=d",
        "-z",
        names=[fork, head],
        paths=[RECORDS],
    )
    return [
        f"{path}:{number}"
        for path in filter(None, listed.split("\0"))
        for number, line in new_lines(_text(fork, path), _text(head, path))
        if holds_a_machine_path(line)
    ]


def check_records(base: str, head: str) -> int:
    """Print each line of :func:`machine_path_lines` by its path and number, and
    give the exit status: 1 where one exists. The log holds no text of a line,
    because a home folder holds the name of a user."""
    found = machine_path_lines(base, head)
    if not found:
        return 0
    print(
        "These new lines of an experiment record hold a path of a developer"
        " machine. Name each file by its path in the tree, such as"
        f" {RECORDS}<audit-id>/:",
        *map(log_line, found),
        sep="\n  ",
        file=sys.stderr,
    )
    return 1
