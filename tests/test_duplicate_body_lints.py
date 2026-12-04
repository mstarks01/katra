"""Two functions with one body are one rule with two readers.

The class this repository keeps meeting: a helper copied into a second module,
or into a test, and then the two drift, and each one's test agrees with it.
``_references`` sat in two harness modules, ``all_claims`` on a record and on
its test fake, and one migration's manifest refresh in the next. Every copy
was verbatim on the day it was made, so a lint over verbatim bodies finds
this class on that day rather than after the drift.

The comparison is the ``ast`` dump of the body with the docstring removed, so
a renamed function or a re-wrapped line still matches, and a small body --
one ``return`` of a field -- is below :data:`FLOOR` because two such bodies
are a coincidence rather than a copy. :data:`FLOOR` counts the nodes of the
body, because the text of a dump is shorter on one Python version than on
another, and the lint must give one answer on each version. The fix is always
the same: one home, and the other site imports it.
"""

from __future__ import annotations

import ast
from collections import defaultdict

import pytest

from tests.source_tree import PYTHON, REPO_ROOT, TESTS, parse, source_files

pytestmark = pytest.mark.lint

SEARCHED = source_files(*PYTHON, *TESTS)

#: The count of ``ast`` nodes below which a body is too small to be a copy.
#: It is a count of nodes and not of characters: Python 3.13 leaves the empty
#: fields out of ``ast.dump``, and Python 3.12 writes them, so the length of a
#: dump depends on the version.
FLOOR = 11

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _node_count(module: ast.Module) -> int:
    """The count of the nodes of ``module``, without the module itself."""
    return sum(1 for _ in ast.walk(module)) - 1


def _body_key(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    body = node.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    ):
        body = body[1:]
    module = ast.Module(body=body, type_ignores=[])
    return ast.dump(module) if _node_count(module) >= FLOOR else None


def duplicates() -> list[list[str]]:
    """Every body defined verbatim in more than one file, with each location."""
    sites: dict[str, list[str]] = defaultdict(list)
    for path in SEARCHED:
        for node in ast.walk(parse(path)):
            if isinstance(node, _FUNCTIONS) and (key := _body_key(node)):
                sites[key].append(
                    f"{path.relative_to(REPO_ROOT)}:{node.lineno} {node.name}"
                )
    return [
        found
        for found in sites.values()
        if len({site.split(":")[0] for site in found}) > 1
    ]


def test_no_function_body_is_defined_in_two_files():
    found = duplicates()

    assert not found, (
        f"these functions share one body across files: {found}. Give the rule"
        " one home and import it at the other site."
    )


def test_a_copied_body_is_seen_whatever_it_is_called():
    """Positive check on the key: the name and the docstring do not count."""
    one = ast.parse(
        'def a():\n    """doc"""\n    return {k: (v.x, v.y) for k, v in items.items() if v.z}\n'
    )
    two = ast.parse(
        "def b():\n    return {k: (v.x, v.y) for k, v in items.items() if v.z}\n"
    )

    assert _body_key(one.body[0]) == _body_key(two.body[0])
    assert _body_key(ast.parse("def c():\n    return 1\n").body[0]) is None


def _nodes(source: str) -> int:
    """The count of nodes in the body of the one function in ``source``."""
    function = ast.parse(source).body[0]
    assert isinstance(function, ast.FunctionDef)
    return _node_count(ast.Module(body=function.body, type_ignores=[]))


#: The smallest body that the lint compares: a helper that two tests shared.
#: Its dump is 257 characters on Python 3.12 and 214 on 3.13.
_COMPARED = (
    'def refuse(path):\n    raise PermissionError(13, "Permission denied", str(path))\n'
)

#: The largest body that the lint leaves out: the delegation of a test fake,
#: which several fakes write alike and which no rule owns.
_LEFT_OUT = "def __getattr__(self, name):\n    return getattr(self._store, name)\n"


def test_the_floor_counts_nodes_so_each_python_version_gives_one_answer():
    """The floor sits between the two bodies by their count of nodes, which
    each Python version gives alike."""
    assert (_nodes(_LEFT_OUT), _nodes(_COMPARED)) == (FLOOR - 1, FLOOR)
    assert _body_key(ast.parse(_COMPARED).body[0]) is not None
    assert _body_key(ast.parse(_LEFT_OUT).body[0]) is None
