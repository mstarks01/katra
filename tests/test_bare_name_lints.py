"""A public name that callers import bare has one meaning in the tree.

Two modules may each define a public name, and a caller reaches each one
module-qualified, as in ``roster.load`` and ``ledger.load``: the module says
which rule runs. A bare import drops the module. Where callers import one name
bare from two of the modules that define it, a reader of a call such as
``load(path)`` cannot tell which rule it runs without the import block.

The lint reads the module level of each file of :data:`PYTHON` for the
names it defines, and every file of :data:`PYTHON` and :data:`TESTS` for
``from <module> import <name>`` with no other local name. A public name that
two modules define, and that callers import bare from two of them, fails,
unless :data:`KEPT` gives it with the reason. The fix is a name that says what
the value holds in its module, or a caller that reaches it module-qualified.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path

import pytest

from tests.source_tree import (
    EXPERIMENTS_LEFT_OUT,
    PYTHON,
    SHORTEST_REASON,
    TESTS,
    module_name,
    parse,
    source_files,
    without,
)

pytestmark = pytest.mark.lint

#: The files that define the names the lint compares.
DEFINERS = without(source_files(*PYTHON), EXPERIMENTS_LEFT_OUT)

#: The files whose imports the lint reads.
IMPORTERS = [*DEFINERS, *source_files(*TESTS)]

#: The shared names that callers may import bare from several modules, with
#: the reason. Each is a shape that the modules repeat on purpose, so one
#: reader reaches each module the same way.
KEPT: Mapping[str, str] = {
    "create_app": "the app factory of each web app, which its server or test calls",
    "RULES": (
        "the rule table of each Framework Package, one per package in PACKAGES,"
        " which the registry reads"
    ),
    "PREDICATE_READERS": (
        "the table of each Framework Package that pairs a predicate with its"
        " reader, one per package in PACKAGES"
    ),
    "SUPPORTED_VERSION": (
        "the schema version of each config loader, which that loader checks"
        " against the file it reads"
    ),
}


def definitions(paths: Iterable[Path]) -> dict[str, set[str]]:
    """Each public name defined at the module level of ``paths``, with the
    modules that define it."""
    defined: dict[str, set[str]] = defaultdict(set)
    for path in paths:
        module = module_name(path)
        for node in parse(path).body:
            for name in _defined_names(node):
                if not name.startswith("_"):
                    defined[name].add(module)
    return defined


def _defined_names(node: ast.stmt) -> list[str]:
    """The names that one module-level statement defines."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [target.id for target in node.targets if isinstance(target, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def bare_imports(trees: Iterable[ast.Module]) -> dict[str, set[str]]:
    """Each name that ``trees`` import bare, with the modules it comes from."""
    imported: dict[str, set[str]] = defaultdict(set)
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for alias in node.names:
                    if alias.asname in {None, alias.name}:
                        imported[alias.name].add(node.module)
    return imported


def shared_bare_names(
    defined: Mapping[str, set[str]], imported: Mapping[str, set[str]]
) -> dict[str, list[str]]:
    """Each name that two or more modules define and that callers import bare
    from two or more of them, with those modules."""
    shared = {
        name: sorted(modules & imported.get(name, set()))
        for name, modules in defined.items()
        if len(modules) > 1
    }
    return {name: modules for name, modules in shared.items() if len(modules) > 1}


def test_each_bare_imported_name_has_one_meaning():
    found = shared_bare_names(
        definitions(DEFINERS), bare_imports(map(parse, IMPORTERS))
    )
    unkept = {name: modules for name, modules in found.items() if name not in KEPT}

    assert not unkept, (
        f"callers import these names bare from two modules that define them:"
        f" {unkept}. Give each a name that says what it holds in its module, or"
        " import its module and reach the name through it."
    )


def test_each_kept_name_is_shared_and_has_a_reason():
    found = shared_bare_names(
        definitions(DEFINERS), bare_imports(map(parse, IMPORTERS))
    )

    assert not set(KEPT) - set(found), (
        f"{sorted(set(KEPT) - set(found))} are no longer imported bare from two"
        " modules, so drop them from KEPT"
    )
    assert all(len(reason) >= SHORTEST_REASON for reason in KEPT.values())


def test_a_name_imported_bare_from_two_of_its_modules_is_found():
    """Positive check: a module-qualified reach and an alias do not count."""
    defined = {"load": {"a", "b", "c"}, "only": {"a"}}

    assert shared_bare_names(defined, {"load": {"a", "b"}}) == {"load": ["a", "b"]}
    assert shared_bare_names(defined, {"load": {"a"}}) == {}
    assert shared_bare_names(defined, {"only": {"a", "x"}}) == {}
    tree = ast.parse("from a import load\nfrom b import load as load_b\nimport c\n")
    assert bare_imports([tree]) == {"load": {"a"}}
