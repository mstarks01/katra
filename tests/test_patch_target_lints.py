"""A test patches a module under its own name, never through a module that
imports it.

``monkeypatch.setattr("katra.objects.os.fsync", fake)`` and
``monkeypatch.setattr(config_files.os, "open", fake)`` read as a patch local to
one module. Each replaces the attribute of the one ``os`` module, so it holds
for each module in the process. Write ``monkeypatch.setattr(os, "fsync", fake)``.
"""

from __future__ import annotations

import ast
import pkgutil
import sys
from collections.abc import Iterator, Mapping
from types import ModuleType

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import TESTS, imports, parse, source_files

pytestmark = pytest.mark.lint


def _owner(call: ast.Call, bound: Mapping[str, str]) -> str | None:
    """The dotted name of the object whose attribute ``call`` patches, where
    the call is a ``setattr`` method and the lint can read the name."""
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "setattr" and call.args):
        return None
    target = call.args[0]
    if isinstance(target, ast.Constant) and isinstance(target.value, str):
        return target.value.rpartition(".")[0] or None
    if isinstance(target, ast.Name) and target.id in bound:
        return bound[target.id]
    if (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id in bound
    ):
        return f"{bound[target.value.id]}.{target.attr}"
    return None


def _reached_through(name: str) -> bool:
    """Whether ``name`` gives a module that no import knows by that name."""
    try:
        found = pkgutil.resolve_name(name)
    except (ImportError, AttributeError, ValueError):
        return False
    return isinstance(found, ModuleType) and sys.modules.get(name) is not found


def _patches(tree: ast.Module) -> Iterator[tuple[int, str]]:
    bound = imports(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (owner := _owner(node, bound)):
            yield node.lineno, owner


def _found() -> list[str]:
    return [
        f"{path.relative_to(REPO_ROOT)}:{line}: {owner}"
        for path in source_files(*TESTS)
        for line, owner in _patches(parse(path))
        if _reached_through(owner)
    ]


@pytest.mark.per_file
def test_each_patch_names_the_module_it_changes():
    assert _found() == []


@pytest.mark.parametrize(
    ("source", "reached"),
    [
        ('monkeypatch.setattr("katra.objects.os.fsync", f)', True),
        ("from katra import config_files\nm.setattr(config_files.os, 'open', f)", True),
        ('monkeypatch.setattr("os.fsync", f)', False),
        ('monkeypatch.setattr("os.path.exists", f)', False),
        ("from katra.objects import os\nm.setattr(os, 'fsync', f)", True),
        ("import os\nmonkeypatch.setattr(os, 'fsync', f)", False),
        ("from katra import objects\nmonkeypatch.setattr(objects, 'os', f)", False),
        ("monkeypatch.setattr(store.os, 'open', f)", False),
    ],
)
def test_the_lint_reads_each_form(source, reached):
    found = [_reached_through(owner) for _, owner in _patches(ast.parse(source))]
    assert any(found) is reached
