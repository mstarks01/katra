"""A test wait that turns a hang into a failure reads one limit.

A full garbage collection of a test worker takes up to 4.2 s on CI, and a wait
with a shorter limit fails on a correct path. So such a wait reads
:data:`tests.factories.HANG_SECONDS`, and a Playwright wait reads the timeout of
its browser context, which ``BROWSER_TIMEOUT_MS`` shortens. A wait whose own
time is under test, or whose end fails nothing, is a row of a table here, with
the reason.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

import pytest

from tests.source_tree import TESTS, in_scope, parse, source_files

pytestmark = pytest.mark.lint

#: A site: the file name and the enclosing function.
Site = tuple[str, str]

#: The calls that take a limit in seconds as a positional argument.
_TIMED = {
    "fail_after",
    "join",
    "move_on_after",
    "result",
    "timeout",
    "wait",
    "wait_for",
}

#: The clocks that a deadline adds its limit to.
_CLOCKS = {"monotonic", "perf_counter"}

#: The calls that run another function in a thread, with its arguments.
_IN_A_THREAD = {"to_thread", "run_sync"}

#: Each site that keeps a number of its own, with the reason.
OWN_LIMIT: Mapping[Site, str] = {
    ("test_browser.py", "serve"): (
        "the join of the server thread at the end of the test, which fails nothing"
    ),
    ("test_browser.py", "_takes_no_press"): (
        "the press must not land, so the test waits for this limit to end"
    ),
    (
        "test_sitting_app.py",
        "test_a_write_that_read_the_draft_first_never_undoes_a_record",
    ): "the record must wait for the first write, so the test waits for this limit",
    ("test_object_stores.py", "create_during_a_delete"): (
        "the delete waits for the lock of the put, so this limit always ends"
    ),
    ("test_vendor_access.py", "refresh"): (
        "the slow login itself, whose thread the caller waits for to its end"
    ),
    (
        "test_webapp_network.py",
        "test_the_app_serves_tls_1_2_or_later_itself",
    ): "the join of the server thread at the end of the test, which fails nothing",
}

#: The test modules that drive a browser.
BROWSER_MODULES = {"test_browser.py", "test_accessibility.py", "test_page_saves.py"}


def _called(node: ast.Call) -> str:
    return getattr(node.func, "attr", getattr(node.func, "id", ""))


def _is_a_limit(node: ast.expr) -> bool:
    """Whether ``node`` is a number above zero, written out."""
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int | float)
        and node.value > 0
    )


def _waits_for_a_number(node: ast.AST) -> bool:
    """Whether ``node`` is a wait with its limit written out: a ``timeout``
    argument, the argument of a timed call, or a deadline on the clock. A
    ``get_json`` of a test has a mock transport, so it waits for nothing. The
    lint does not follow a constant of another name to its number, and it does
    not read a product, a queue or the clock of an event loop."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        sides = (node.left, node.right)
        return any(map(_is_a_limit, sides)) and any(
            isinstance(side, ast.Call) and _called(side) in _CLOCKS for side in sides
        )
    if not isinstance(node, ast.Call) or _called(node) == "get_json":
        return False
    in_a_thread = (
        _called(node) in _IN_A_THREAD
        and getattr(node.args[0] if node.args else None, "attr", "") in _TIMED
    )
    timed = _called(node) in _TIMED or in_a_thread
    names = {"timeout", "delay"} if timed else {"timeout"}
    named = [key.value for key in node.keywords if key.arg in names]
    return any(map(_is_a_limit, [*named, *(node.args if timed else ())]))


def _sets_a_timeout(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and any(
        key.arg == "timeout" for key in node.keywords
    )


def _sites(match: Callable[[ast.AST], bool], paths: Iterable[Path]) -> set[Site]:
    found = set()

    def walk(node: ast.AST, name: str, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = owner
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                inner = child.name
            if match(child):
                found.add((name, inner))
            walk(child, name, inner)

    for path in paths:
        walk(parse(path), path.name, "<module>")
    return found


@pytest.mark.parametrize(
    ("expression", "refused"),
    [
        ("release.wait(10)", True),
        ("release.wait(timeout=10)", True),
        ("asyncio.wait_for(task, 5)", True),
        ("asyncio.timeout(30)", True),
        ("pytest.mark.timeout(3)", True),
        ("asyncio.to_thread(started.wait, 5)", True),
        ("subprocess.run(command, timeout=30)", True),
        ("time.monotonic() + 10", True),
        ("5 + time.monotonic()", True),
        ("future.result(10)", True),
        ("anyio.fail_after(delay=5)", True),
        ('page.wait_for_url("**/report/**", timeout=20_000)', True),
        ("release.wait(HANG_SECONDS)", False),
        ("time.monotonic() + HANG_SECONDS", False),
        ("asyncio.timeout(0)", False),
        ('", ".join(names)', False),
        ("page.wait_for_timeout(20)", False),
    ],
)
def test_the_wait_lint_reads_each_form(expression: str, refused: bool):
    found = any(_waits_for_a_number(node) for node in ast.walk(ast.parse(expression)))
    assert found is refused


@pytest.mark.per_file
def test_each_wait_reads_the_hang_limit():
    """Each wait of a test reads ``HANG_SECONDS``, except the sites of
    :data:`OWN_LIMIT`, and each of those still holds a limit of its own."""
    assert _sites(_waits_for_a_number, source_files(*TESTS)) == {
        site for site in OWN_LIMIT if in_scope(f"tests/{site[0]}")
    }


def test_each_browser_wait_reads_the_timeout_of_its_context():
    """A ``timeout`` argument overrides ``BROWSER_TIMEOUT_MS``, so no browser
    wait gives one, except the press of :data:`OWN_LIMIT`."""
    modules = [path for path in source_files(*TESTS) if path.name in BROWSER_MODULES]
    assert _sites(_sets_a_timeout, modules) == {("test_browser.py", "_takes_no_press")}
