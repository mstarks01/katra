"""Only the one check reads the owner of a target (ADR 0149)."""

from __future__ import annotations

import ast

import pytest

from tests.source_tree import PYTHON, REPO_ROOT, parse, source_files

pytestmark = pytest.mark.lint


def _calls_owner_of(node: ast.AST) -> bool:
    match node:
        case ast.Call(func=ast.Attribute(attr="owner_of")):
            return True
    return False


def test_only_the_check_reads_the_owner_of_a_target():
    """``owner_of`` has one caller: the decision of
    :func:`katra.authorization.authorize`, which the stream check shares."""
    found = [
        (str(path.relative_to(REPO_ROOT)), function.name)
        for path in source_files(*PYTHON)
        for function in ast.walk(parse(path))
        if isinstance(function, ast.AsyncFunctionDef | ast.FunctionDef)
        and any(_calls_owner_of(node) for node in ast.walk(function))
    ]
    assert found == [("src/katra/authorization.py", "_decide")]
