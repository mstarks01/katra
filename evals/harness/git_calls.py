"""The one runner of git in this repository's programs.

Git reads an argument that starts with a hyphen as an option until it reads
``--end-of-options``. A revision, a path or the name of a remote can come from
a data file or from a command line. So a caller gives each argument by its
kind, and :func:`git` puts the marks between the kinds: a value that is no
option cannot become one.

``tests/test_git_revision_lints.py`` refuses a git command that another module
writes, and an option that is not text of the program.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

__all__ = ["GitError", "git", "git_bytes"]


class GitError(RuntimeError):
    """A git command that did not run or did not succeed. The message names the
    command and holds what git said."""


def git_bytes(
    root: Path | str,
    command: str,
    *options: str,
    names: Sequence[str],
    paths: Sequence[str] = (),
    raises: type[Exception] = GitError,
) -> bytes:
    """What ``git <command>`` writes in the checkout ``root``.

    ``options`` are text of the program. ``names`` are the arguments that git
    reads by position, such as a revision, a remote or a blob, and ``paths``
    are the paths after them. A failure raises ``raises`` with the command and
    the words of git.
    """
    argv = ["git", command, *options]
    if names:
        argv += ["--end-of-options", *names]
    if paths:
        argv += ["--", *paths]
    try:
        done = subprocess.run(argv, cwd=root, capture_output=True, check=True)
    except subprocess.CalledProcessError as exc:
        said = (exc.stderr or exc.stdout).decode("utf-8", "replace").strip()
        raise raises(f"{' '.join(argv)}: {said}") from exc
    except OSError as exc:
        raise raises(f"{' '.join(argv)}: {exc}") from exc
    return done.stdout


def git(
    root: Path | str,
    command: str,
    *options: str,
    names: Sequence[str] = (),
    paths: Sequence[str] = (),
    raises: type[Exception] = GitError,
) -> str:
    """:func:`git_bytes` as text."""
    return git_bytes(
        root, command, *options, names=names, paths=paths, raises=raises
    ).decode("utf-8")
