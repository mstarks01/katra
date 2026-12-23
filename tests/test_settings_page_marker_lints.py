"""Each test of a browser module that opens ``/settings`` carries ``settings_page``.

Before a push that changes the Settings page, an agent runs the marked tests
of each module that :func:`browser_modules` gives with ``-m settings_page``.
So the marker sits on each test of those modules that opens the page, and on
no other test.

A test opens the page when a string in it holds the path ``/settings``. The
string can sit in the test, its decorators, or a module-level function,
fixture or constant that the test names, at any depth. A path under
``/settings/`` is another route, and a docstring is no open, so neither
counts.

The lint does not see three shapes: a redirect from ``/``, a click on a link
to the page, and a helper from another module. A test of one of those shapes
counts only when it names the path, for example in an assert on the URL.
A module that reaches ``tests.test_browser`` with no ``from tests.test_browser
import`` is no browser module to the lint.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import TESTS, parse, source_files

pytestmark = pytest.mark.lint

MARKER = "pytest.mark.settings_page"
BROWSER_TESTS = REPO_ROOT / "tests" / "test_browser.py"


def browser_modules() -> list[Path]:
    """:data:`BROWSER_TESTS` and each test module that imports from it."""
    return [BROWSER_TESTS] + [
        path
        for path in source_files(*TESTS)
        if any(
            isinstance(node, ast.ImportFrom) and node.module == "tests.test_browser"
            for node in ast.walk(parse(path))
        )
    ]


#: The path of the Settings page, alone or with a fragment, a query or a
#: suffix such as the ``:operator`` of a stored key.
_PATH = re.compile(r"(?<![\w/])/settings(?![\w/-])")


def _docstrings(node: ast.AST) -> set[ast.AST]:
    return {
        each.body[0].value
        for each in ast.walk(node)
        if isinstance(each, ast.FunctionDef | ast.AsyncFunctionDef)
        and ast.get_docstring(each) is not None
        and isinstance(each.body[0], ast.Expr)
    }


def _holds_the_path(node: ast.AST) -> bool:
    docstrings = _docstrings(node)
    return any(
        isinstance(each, ast.Constant)
        and isinstance(each.value, str)
        and _PATH.search(each.value)
        and each not in docstrings
        for each in ast.walk(node)
    )


def _names_in(node: ast.AST) -> set[str]:
    """Each name that ``node`` reads, and each parameter, which names a fixture."""
    return {each.id for each in ast.walk(node) if isinstance(each, ast.Name)} | {
        each.arg for each in ast.walk(node) if isinstance(each, ast.arg)
    }


def _module_names(module: ast.Module) -> dict[str, ast.AST]:
    """Each module-level function, fixture and constant of ``module``, by name."""
    named: dict[str, ast.AST] = {}
    for node in module.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            named[node.name] = node
        elif isinstance(node, ast.Assign):
            named |= {
                target.id: node
                for target in node.targets
                if isinstance(target, ast.Name)
            }
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            named[node.target.id] = node
    return named


def _reaches(name: str, named: dict[str, ast.AST], seen: set[str]) -> bool:
    if name in seen or name not in named:
        return False
    seen.add(name)
    node = named[name]
    return _holds_the_path(node) or any(
        _reaches(each, named, seen) for each in _names_in(node)
    )


def opens_the_settings_page(module: ast.Module) -> set[str]:
    """The name of each test function of ``module`` that opens the page."""
    named = _module_names(module)
    return {
        name
        for name in named
        if name.startswith("test_") and _reaches(name, named, set())
    }


def marked(module: ast.Module) -> set[str]:
    """The name of each test function of ``module`` that carries :data:`MARKER`."""
    return {
        node.name
        for node in module.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(ast.unparse(mark) == MARKER for mark in node.decorator_list)
    }


@pytest.mark.parametrize("path", browser_modules(), ids=lambda path: path.name)
@pytest.mark.per_file
def test_the_marker_sits_on_each_test_that_opens_the_settings_page(path):
    module = parse(path)
    opens, carries = opens_the_settings_page(module), marked(module)
    assert not opens - carries, f"open /settings with no marker: {opens - carries}"
    assert not carries - opens, f"carry the marker, never open: {carries - opens}"


def test_the_vendor_card_test_opens_the_settings_page():
    """The positive check: the lint reads the vendor-card test of the page."""
    assert (
        "test_a_vendor_card_shows_only_while_a_tier_or_an_override_uses_its_vendor"
        in opens_the_settings_page(parse(BROWSER_TESTS))
    )


def test_the_reader_finds_each_shape_of_an_open():
    source = """
PAGES = ("/files", "/settings#models")
OTHER = ("/files",)

def _open_settings(page):
    page.goto("/settings")

def _through_a_helper(page):
    _open_settings(page)

@pytest.fixture
def settings_tab(page):
    _open_settings(page)

def test_a_literal(browser, url):
    opened(browser, url + "/settings")

def test_a_helper(page):
    _through_a_helper(page)

def test_a_constant(page):
    for path in PAGES:
        page.goto(path)

def test_a_fixture(settings_tab):
    pass

@pytest.mark.parametrize("path", ["/settings?tab=x"])
def test_a_parameter(page, path):
    page.goto(path)

def test_another_page(page):
    for path in OTHER:
        page.goto(path)

def test_a_sub_route(page):
    page.request.post("/settings/check")

def test_a_longer_name(page):
    page.goto("/settingsx")

def test_a_docstring(page):
    '''Leaves /settings alone.'''
    page.goto("/files")
"""
    assert opens_the_settings_page(ast.parse(source)) == {
        "test_a_literal",
        "test_a_helper",
        "test_a_constant",
        "test_a_fixture",
        "test_a_parameter",
    }
