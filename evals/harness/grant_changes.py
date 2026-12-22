"""The grants that a pull request changes, for the ``Ledger`` workflow.

A grant raises what an audit may spend and do, and it holds the user's words. A
row carries no signature, so the pull request that adds it is the evidence of
who gave it. :func:`check_grants` puts each new and each removed grant in the job
summary, and it refuses the change where the maintainer did not open the pull
request, or where its head is in the repository of another person, who can push
to it.

The check reads the grant files of two commits and not a list of file names, so
a new row in an existing file counts. It cannot tell the maintainer from a tool
that opens a pull request with the maintainer's login. The lines in the summary
are the control in that case: the maintainer reads them before the merge.

Standard library only, as :mod:`evals.harness.ledger_isolation` is.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath

from evals.harness.printable import html_line

#: The folder of the grant files. A path is compared with its case folded,
#: because a checkout on a filesystem that ignores case reads more than one
#: spelling of it.
GRANTS_DIR = "evals/experiments/grants/"

#: The most bytes that the summary may take. GitHub drops the summary of a step
#: over 1 MiB and does not fail the step.
MAX_SUMMARY_BYTES = 1_000_000

#: Each grant file of one commit, with its mode and its blob.
Entries = Mapping[str, str]


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE).stdout


def grant_entries(commit: str) -> Entries:
    """The path of each entry of the grants folder at ``commit``, with its mode,
    type and object ID."""
    listing = _git("ls-tree", "-r", "-z", "--end-of-options", commit)
    entries = {}
    for row in os.fsdecode(listing).split("\0"):
        held, _, path = row.partition("\t")
        # The slash makes an entry with the name of the folder itself count.
        if f"{path.casefold()}/".startswith(GRANTS_DIR):
            entries[path] = held
    return entries


def _rows(held: str | None) -> Counter[str]:
    """The rows of one grant file, from its entry, or none for no entry."""
    if held is None:
        return Counter()
    blob = held.split()[2]
    text = _git("cat-file", "blob", "--end-of-options", blob)
    lines = text.decode("utf-8", "replace").splitlines()
    return Counter(line for line in lines if line.strip())


def described(row: str) -> str:
    """One grant row as HTML text: the audit, the amounts, the mode and the
    user's words. A row that holds no JSON object is shown as it is."""
    try:
        grant = json.loads(row)
    except (ValueError, RecursionError):
        grant = None
    if not isinstance(grant, dict):
        return f"a row that is not a grant: {html_line(row)}"

    def shown(name: str) -> str:
        return html_line(str(grant.get(name, "not stated")))

    return (
        f"{shown('audit_id')}, ${shown('budget_usd')}, {shown('attempts')}"
        f" attempt(s), mode {shown('mode')}: {shown('words')}"
    )


def changed_grants(base: Entries, head: Entries) -> Iterator[str]:
    """One line of HTML text for each grant row that ``head`` adds to ``base`` or
    removes from it. A changed row is a removed row and a new row."""
    for path in sorted(base.keys() | head.keys()):
        if base.get(path) == head.get(path):
            continue
        before, after = _rows(base.get(path)), _rows(head.get(path))
        name = html_line(PurePosixPath(path).name)
        for row in (before - after).elements():
            yield f"Removed grant in {name}: {described(row)}"
        for row in (after - before).elements():
            yield f"New grant in {name}: {described(row)}"


def check_grants(
    base: str, head: str, author: str, head_owner: str, maintainer: str
) -> int:
    """Write the changed grants of a pull request to the job summary, and give
    the exit status: 1 where ``author`` or ``head_owner``, the owner of the
    repository of the head, is not the maintainer, and where the grants do not
    fit in the summary.

    The log gets a count and none of the text. ``base`` is the tip of the base
    branch, so the comparison starts from the merge base."""
    fork = _git("merge-base", "--end-of-options", base, head).decode().strip()
    before, after = grant_entries(fork), grant_entries(head)
    if before == after:
        return 0
    lines = list(changed_grants(before, after))
    summary = "\n".join(["## Changed grants", "", "<pre>", *lines, "</pre>", ""])
    if len(summary) > MAX_SUMMARY_BYTES:
        print(
            f"The {len(lines)} changed grant rows do not fit in the job summary, so"
            " nobody can read them before the merge.",
            file=sys.stderr,
        )
        return 1
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as file:
        file.write(summary)
    print(f"{len(lines)} grant row(s) changed; the job summary shows each one.")
    if author == head_owner == maintainer:
        return 0
    print(
        "This pull request changes a file of grants. A grant holds what the"
        " maintainer authorised, so only a pull request of the maintainer,"
        " from a branch of the maintainer, changes one.",
        file=sys.stderr,
    )
    return 1
