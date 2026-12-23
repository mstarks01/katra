"""One runner starts git, and only text of the program is an option of git.

Git reads an argument that starts with a hyphen as an option until it reads
``--end-of-options``. A revision can come from a data file or from a command
line. :mod:`evals.harness.git_calls` puts that mark before each argument that
it gets by its kind. So no other module writes a git command, and each option
that a caller gives the runner is text of the program.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from itertools import takewhile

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

RUNNER = "evals/harness/git_calls.py"

#: The one other file that writes a git command. A workflow runs a copy of it
#: alone, from outside the tree, so it can import no module of the tree.
STANDS_ALONE = ".github/scripts/five_class_read.py"

#: An option that carries its value after ``=``. Git reads the value as text,
#: whatever its first character is.
_VALUED_OPTION = re.compile(r"--[a-z][a-z-]*=")


#: The program itself, by its name or by its path.
_GIT = re.compile(r"(?:\S*/)?git")


def _runners(tree: ast.Module) -> dict[str, ast.FunctionDef | None]:
    """Each name that runs git in ``tree``: the two of the runner, also under
    the name that an import gives them, a name that ``partial`` makes from one,
    and a function that passes its own ``*options`` to one, with that
    function."""
    names: dict[str, ast.FunctionDef | None] = {"git": None, "git_bytes": None}
    for node in ast.walk(tree):
        match node:
            case ast.ImportFrom(names=imported):
                for one in imported:
                    if one.name in ("git", "git_bytes") and one.asname is not None:
                        names[one.asname] = None
            case ast.Assign(
                targets=[ast.Name(id=name)],
                value=ast.Call(func=ast.Name(id="partial"), args=[ast.Name(id=made)]),
            ) if made in names:
                names[name] = None
            case ast.FunctionDef(name=name) if any(_passes_on(node, names)):
                names[name] = node
    return names


def _passes_on(function: ast.FunctionDef, names: dict) -> Iterator[bool]:
    """Whether each call of a runner in ``function`` takes its ``*options``."""
    vararg = function.args.vararg
    for node in ast.walk(function):
        match node:
            case ast.Call(func=ast.Name(id=name), args=args) if name in names:
                yield vararg is not None and any(
                    isinstance(arg, ast.Starred)
                    and isinstance(arg.value, ast.Name)
                    and arg.value.id == vararg.arg
                    for arg in args
                )


def _is_program_text(argument: ast.expr) -> bool:
    match argument:
        case ast.Constant(value=str()):
            return True
        case ast.JoinedStr(values=[ast.Constant(value=str(start)), *_]):
            return _VALUED_OPTION.match(start) is not None
    return False


def refused_calls(tree: ast.Module) -> list[int]:
    """The line of each text of ``tree`` that is ``git`` or a path to it, of each
    ``shell`` argument, of each import of the runner's module in place of its names, of
    each call of a runner with an option that is not text of the program, and of
    each other use of a runner, such as an assignment of it to a name."""
    names = _runners(tree)
    own_options = {
        id(node)
        for function in names.values()
        if function is not None
        for node in ast.walk(function)
    }
    called: set[int] = set()
    lines = []
    for node in ast.walk(tree):
        match node:
            case ast.Constant(value=str(text)) if _GIT.fullmatch(text):
                lines.append(node.lineno)
            case ast.keyword(arg="shell"):
                lines.append(node.lineno)
            case ast.Import(names=imported) | ast.ImportFrom(names=imported) if any(
                one.name.rpartition(".")[2] == "git_calls" for one in imported
            ):
                lines.append(node.lineno)
            case ast.Call(func=ast.Name(id="partial"), args=[ast.Name() as made]):
                called.add(id(made))
            case ast.Call(func=ast.Name(id=name) as func, args=args) if name in names:
                called.add(id(func))
                if id(node) in own_options:
                    continue
                if not all(map(_is_program_text, args[1:])):
                    lines.append(node.lineno)
    return lines + [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in names
        and id(node) not in called
    ]


def test_each_git_command_goes_through_the_runner():
    files = declared_subset(source_files(*PYTHON), EXPERIMENTS_LEFT_OUT)
    trees = {path.relative_to(REPO_ROOT).as_posix(): parse(path) for path in files}
    assert refused_calls(trees.pop(RUNNER)), "the runner writes no git command"
    assert refused_calls(trees.pop(STANDS_ALONE)), f"{STANDS_ALONE} writes none"

    found = {path: refused_calls(tree) for path, tree in trees.items()}
    assert {path: lines for path, lines in found.items() if lines} == {}


def test_the_script_that_stands_alone_ends_its_options():
    commands = [
        [
            word.value if isinstance(word, ast.Constant) else None
            for word in command.elts
        ]
        for command in ast.walk(parse(REPO_ROOT / STANDS_ALONE))
        if isinstance(command, ast.List)
        and command.elts
        and isinstance(command.elts[0], ast.Constant)
        and command.elts[0].value == "git"
    ]
    assert commands
    for words in commands:
        assert None not in takewhile(lambda word: word != "--end-of-options", words)


def test_one_module_states_the_shape_of_a_commit_id():
    """A second pattern of a recorded commit ID could admit another shape."""
    stating = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in source_files(*PYTHON)
        for node in ast.walk(parse(path))
        if isinstance(node, ast.Constant) and "[0-9a-f]{7,40}" in str(node.value)
    ]
    assert stating == ["evals/harness/history.py"]


_HELPER = """
def answer(root, command, *options):
    return git(root, command, *options)

"""


@pytest.mark.parametrize(
    ("source", "refused"),
    [
        ('run(["git", "show", rev])', True),
        ('run(("git", "show"))', True),
        ('git(root, "show", rev)', True),
        ('git(root, "diff", *revs)', True),
        ("git(root, command)", True),
        ('git(root, "commit", f"{title}")', True),
        ('git(root, "commit", f"--message={title}")', False),
        ('git(root, "show", names=[rev])', False),
        ('git_bytes(root, "show", names=[rev], paths=paths)', False),
        ('_git = partial(git, raises=E)\n_git(root, "show", rev)', True),
        ('_git = partial(git, raises=E)\n_git(root, "show", names=[rev])', False),
        ("run_it = git", True),
        ('run("git show " + rev, shell=True)', True),
        ('run(["/usr/bin/git", "show", rev])', True),
        ("from evals.harness import git_calls", True),
        ("import evals.harness.git_calls", True),
        ('from evals.harness.git_calls import git as g\ng(root, "show", rev)', True),
        ('from evals.harness.git_calls import git as g\ng(root, "show")', False),
        (f'{_HELPER}answer(root, "show", rev)', True),
        (f'{_HELPER}answer(root, "show")', False),
    ],
)
def test_the_lint_reads_each_shape_of_a_call(source, refused):
    assert bool(refused_calls(ast.parse(source))) is refused
