"""Each git call ends its options before a revision.

Git reads an argument that starts with a hyphen as an option until it reads
``--end-of-options``. A revision can come from a data file or from a command
line, so a git call of :data:`REVISION_COMMANDS` puts that mark before each
argument that is not a literal string. The rule asks for no reason why one
value is safe. A command that takes no revision, such as ``git add``, is
outside the rule.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from itertools import dropwhile, takewhile

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    EXPERIMENTS_LEFT_OUT,
    PYTHON,
    declared_subset,
    parse,
    source_files,
)

pytestmark = pytest.mark.lint

#: The git commands that this repository gives a revision from data or from a
#: command line. ``git worktree add`` takes one too, and the submit command
#: gives it only the constant ``BASE_REF``.
REVISION_COMMANDS = frozenset(
    {
        "archive",
        "cat-file",
        "diff",
        "log",
        "ls-tree",
        "merge-base",
        "rev-list",
        "rev-parse",
        "show",
    }
)

#: The marks after which git reads no option.
_ENDS = {"--end-of-options", "--"}


def _git_words(tree: ast.Module) -> Iterator[tuple[int, list[str | None]]]:
    """The line and the words after ``git`` of each git call: a list that
    starts with ``"git"``, or a call of a ``_git`` helper from its first literal
    argument. A word is ``None`` where the argument is not a literal."""
    for node in ast.walk(tree):
        match node:
            case ast.List(elts=[ast.Constant(value="git"), *arguments]):
                pass
            case ast.Call(func=ast.Name(id="_git"), args=arguments):
                pass
            case _:
                continue
        words = [
            str(argument.value) if isinstance(argument, ast.Constant) else None
            for argument in arguments
        ]
        if isinstance(node, ast.Call):
            words = list(dropwhile(lambda word: word is None, words))
        yield node.lineno, words


def open_revisions(tree: ast.Module) -> list[int]:
    """The line of each git call that git could read a revision of as an
    option."""
    return [
        line
        for line, words in _git_words(tree)
        if words
        and words[0] in REVISION_COMMANDS
        and None in takewhile(lambda word: word not in _ENDS, words)
    ]


def test_no_git_call_can_read_a_revision_as_an_option():
    files = declared_subset(source_files(*PYTHON), EXPERIMENTS_LEFT_OUT)
    trees = {path.relative_to(REPO_ROOT): parse(path) for path in files}
    calls = [line for tree in trees.values() for line, _ in _git_words(tree)]
    assert calls, "no git call found; this lint covers nothing"

    open_calls = {str(path): open_revisions(tree) for path, tree in trees.items()}
    assert {path: lines for path, lines in open_calls.items() if lines} == {}


def test_one_module_states_the_shape_of_a_commit_id():
    """A second pattern of a recorded commit ID could admit another shape."""
    stating = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in source_files(*PYTHON)
        for node in ast.walk(parse(path))
        if isinstance(node, ast.Constant) and "[0-9a-f]{7,40}" in str(node.value)
    ]
    assert stating == ["evals/harness/history.py"]


@pytest.mark.parametrize(
    ("call", "caught"),
    [
        ('run(["git", "diff", "--name-only", rev])', True),
        ('run(["git", "show", f"{rev}:{path}"])', True),
        ('_git(root, "ls-tree", "-r", rev, "--", place)', True),
        ('run(["git", "diff", *revs])', True),
        ('run(["git", "show", "--end-of-options", f"{rev}:{path}"])', False),
        ('run(["git", "diff", "--", *paths])', False),
        ('run(["git", "rev-parse", "HEAD"])', False),
        ('run(["git", "add", *paths])', False),
    ],
)
def test_the_lint_reads_each_shape_of_a_call(call, caught):
    assert bool(open_revisions(ast.parse(call))) is caught
