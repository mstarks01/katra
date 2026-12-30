"""Print "true" where a pull request changes only research records, else "false".

A research record is a file under :data:`RESEARCH`. No code reads one, and of the
tests only the lints do. So ``.github/workflows/ci.yml`` runs the static checks
and the lints for such a pull request, and leaves out the other tests.

    short_run.py <first parent of the merge commit> <merge commit>

An empty list of paths prints "false". Where git cannot list the paths, the
script fails and prints no answer, and the workflow runs everything.
"""

from __future__ import annotations

import sys

from five_class_read import changed_paths

#: The folder of the research records.
RESEARCH = "docs/research/"


def main(argv: list[str]) -> int:
    parent, merge = argv
    paths = changed_paths(parent, merge)
    short = bool(paths) and all(path.startswith(RESEARCH) for path in paths)
    print("true" if short else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
