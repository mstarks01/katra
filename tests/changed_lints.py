"""The lints to run before a push: the part of ``-m lint`` that a change can
fail. CI runs the full set.

Run ``python -m tests.changed_lints`` from the repository root. It compares the
working tree with ``origin/main``, or with the revision given as its argument.
It runs:

- each lint module that :func:`reads_a_change` names, over the whole tree;
- each test marked ``per_file`` of the other lint modules, over the changed files.
  A lint of the references in prose also reads each file that names a changed one;
- the other tests of each lint module that takes no parser from
  :mod:`tests.source_tree`, over the whole tree;
- each lint module that takes the parser and has no ``per_file`` test, over the
  whole tree, where a Python file changed. Such a lint gives one verdict over the
  Python of the whole tree, so an edit of any Python file can fail it.

The other tests of a lint module that takes the parser and has ``per_file``
tests cost the most time and memory, because they keep the syntax tree of each
Python file, so the command leaves them out.

The last lines name each module that did not run in full.
"""

from __future__ import annotations

import argparse
import ast
import os
import subprocess
import sys
from collections.abc import Collection, Sequence
from functools import cache
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    CHANGED_SINCE_VAR,
    DEFINITIONS,
    PER_FILE_MARKER,
    PYTHON,
    changed_files,
    closure_files,
    imports,
    lint_modules,
    merge_base,
    module_name,
    parse,
    text_at,
)
from tests.suite_part import SHARD_IDS_VAR, SHARD_VAR, XDIST_WORKER_VAR

#: The arguments of each pytest run.
PYTEST = ("-q", "-p", "no:cacheprovider")

#: The variables of the parent pytest run that a child run must not inherit:
#: the CI part that the child would run and write the test IDs of.
PARENT_RUN_VARS = (SHARD_VAR, SHARD_IDS_VAR, XDIST_WORKER_VAR)

#: The suffixes of a rule table that a lint opens by its file name.
_TABLES = (".toml", ".json", ".tsv")

#: The folder of the CI scripts and their tables.
_SCRIPTS = ".github/scripts/"


def _parses_the_project(lint: Path) -> bool:
    """Whether ``lint`` takes the parser of the source tree."""
    return "tests.source_tree.parse" in imports(parse(lint)).values()


def _leaves_out(lint: Path, changed: Collection[str]) -> bool:
    """Whether the command leaves out each test of ``lint`` that is not
    ``per_file``, for a change of the files ``changed``: ``lint`` takes the
    parser, and it has a ``per_file`` test or no Python file changed."""
    if not _parses_the_project(lint):
        return False
    return bool(_per_file_tests(lint)) or not any(
        name.endswith(".py") for name in changed
    )


def _definitions(text: str) -> dict[str, str]:
    """The syntax of each function, class and assigned name at the top level of
    the module ``text``."""
    found: dict[str, str] = {}
    for node in ast.parse(text).body:
        if isinstance(node, DEFINITIONS):
            found[node.name] = ast.dump(node)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                found[ast.unparse(target)] = ast.dump(node)
    return found


def changed_names(since: str) -> frozenset[str]:
    """The dotted name of each definition in the Python of the project that
    differs from the merge base with ``since``, and of its module."""
    names: set[str] = set()
    for name in changed_files(since):
        path = REPO_ROOT / name
        if path.suffix != ".py" or not name.startswith(tuple(f"{r}/" for r in PYTHON)):
            continue
        old = _definitions(text_at(merge_base(since), name))
        new = _definitions(path.read_text(encoding="utf-8") if path.exists() else "")
        if differing := {key for key, _ in old.items() ^ new.items()}:
            module = module_name(path)
            names |= {module, *(f"{module}.{key}" for key in differing)}
    return frozenset(names)


def reads_a_change(
    lint: Path, changed: Collection[str], names: Collection[str]
) -> bool:
    """Whether the rule of ``lint`` comes from one of the files ``changed`` or the
    dotted ``names``: the module itself, a module of ``tests`` that it imports at
    any depth, a name of the project that it imports, or a table or a CI script
    that it opens."""
    tests = closure_files(lint)
    if not tests.isdisjoint(changed):
        return True
    if not set(imports(parse(lint)).values()).isdisjoint(names):
        return True
    own = lint.relative_to(REPO_ROOT).as_posix()
    return any(
        text.endswith(Path(name).name)
        for name in changed
        if name.endswith(_TABLES) or name.startswith(_SCRIPTS)
        # A lint reads a table of the CI scripts through another test module.
        for module in (tests if name.startswith(_SCRIPTS) else {own})
        for text in _strings(module)
    )


@cache
def _strings(name: str) -> frozenset[str]:
    """Each string in the module at ``name``."""
    return frozenset(
        node.value
        for node in ast.walk(parse(REPO_ROOT / name))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )


def _per_file_tests(lint: Path) -> list[str]:
    """The ID of each test of ``lint`` marked ``per_file``."""
    return [
        f"{lint.relative_to(REPO_ROOT).as_posix()}::{node.name}"
        for node in parse(lint).body
        if isinstance(node, ast.FunctionDef)
        and PER_FILE_MARKER in map(ast.unparse, node.decorator_list)
    ]


def child_env(since: str) -> dict[str, str]:
    """The environment of a child pytest that narrows the lints to the files
    changed since ``since``."""
    env = {
        var: value for var, value in os.environ.items() if var not in PARENT_RUN_VARS
    }
    return env | {CHANGED_SINCE_VAR: since}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.changed_lints", description=__doc__.partition("\n\n")[0]
    )
    parser.add_argument("since", nargs="?", default="origin/main")
    since = parser.parse_args(argv).since
    # A value from the shell would narrow the run over the whole tree, or keep
    # one part of it.
    for var in (CHANGED_SINCE_VAR, *PARENT_RUN_VARS):
        os.environ.pop(var, None)

    changed, names = changed_files(since), changed_names(since)
    others = [
        lint for lint in lint_modules() if not reads_a_change(lint, changed, names)
    ]
    left_out = [lint for lint in others if _leaves_out(lint, changed)]
    per_file = [test for lint in others for test in _per_file_tests(lint)]
    failed = False
    # With no test named, pytest runs the whole suite.
    if per_file:
        # A process of its own: a lint reads its file set on import.
        narrowed = subprocess.run(
            [sys.executable, "-m", "pytest", *PYTEST, *per_file],
            cwd=REPO_ROOT,
            env=child_env(since),
            check=False,
        )
        failed = narrowed.returncode != 0
    whole = [str(lint) for lint in lint_modules() if lint not in left_out]
    deselected = [f"--deselect={test}" for test in per_file]
    failed |= pytest.main([*PYTEST, *whole, *deselected]) != 0

    print(f"\n{'FAILED' if failed else 'No failure'} in the lints that ran.")
    in_part = [lint for lint in others if lint in left_out or _per_file_tests(lint)]
    if in_part:
        print("Not run here in full. CI runs each test of these lints:")
    for lint in in_part:
        ran = "its per_file tests, over the changed files only"
        if not _per_file_tests(lint):
            ran = "no test"
        elif lint not in left_out:
            ran += ", and each other test in full"
        print(f"  {lint.name}: {ran}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
