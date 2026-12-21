"""Two functions with one body are one rule with two readers, and two equal
texts in one page script are one text with two homes.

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

A page script that writes one text for a person twice drifts the same way: a
fix to the words reaches one site and not the other. The scan of client
scripts is at the end of this module.
"""

from __future__ import annotations

import ast
import re
from collections import Counter, defaultdict

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import PYTHON, TESTS, parse, source_files
from tests.test_framework_neutrality import script_literals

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


#: The client scripts of the app's pages.
CLIENT_SCRIPTS = [
    path
    for path in source_files(*PYTHON, suffixes=(".js",))
    if path.parent == REPO_ROOT / "webapp" / "static"
]


#: A word that a space ends: a letter and then a space.
_WORD_AND_SPACE = re.compile(r"[^\W\d_] ")

#: The characters of a CSS class list: lowercase letters, digits, ``-``, ``_``
#: and white space.
_CLASS_LIST = re.compile(r"[a-z0-9_\s-]*")

#: A backslash before a quote, which two spellings of one text may differ by.
_ESCAPED_QUOTE = re.compile(r"\\(['\"`])")


def is_person_text(text: str) -> bool:
    """Whether the text of a literal reads as a text for a person.

    The text, without the ``${...}`` of a template, holds a letter and then a
    space, and it holds a character that a CSS class list does not hold. An
    element ID, a URL, an HTTP method and a header name hold no space. A CSS
    selector and a media query put punctuation before each space, as in
    ``".box, .fill"`` and ``"(prefers-color-scheme: dark)"``.

    Three shapes are not read. A text of one word, such as ``"Name"``, holds no
    space, like an element ID. A text of lowercase words and digits, such as
    ``"questions are"`` or ``"2 of 4"``, has the shape of a class list such as
    ``"tag warn"``. A text with punctuation before each space, such as
    ``e.g. ${row.example}``, has the shape of a selector.
    """
    return bool(_WORD_AND_SPACE.search(text)) and not _CLASS_LIST.fullmatch(text)


def repeated_texts(source: str) -> list[str]:
    """Each text for a person that two or more literals of ``source`` write.

    A template compares as its whole source, each ``${...}`` in it, and an
    escaped quote compares as the quote.
    """
    counts = Counter(
        _ESCAPED_QUOTE.sub(r"\1", literal.source)
        for literal in script_literals(source)
        if is_person_text(literal.text)
    )
    return sorted(text for text, count in counts.items() if count > 1)


def test_no_client_script_writes_one_text_for_a_person_twice():
    found = {
        path.name: repeated
        for path in CLIENT_SCRIPTS
        if (repeated := repeated_texts(path.read_text(encoding="utf-8")))
    }

    assert not found, (
        f"these scripts write one text for a person twice: {found}. Give each"
        " text one named const in its script, or one home in a shared script"
        " such as save_flow.js or dom.js."
    )


def test_the_repeated_text_scan_finds_one_when_there_is_one():
    """Positive check: a repeat fails, and code, comments, a class list, a
    selector, a media query and a header name do not."""
    source = (
        'const a = "Not saved";\n'
        "// Not saved\n"
        'node("p", `Not saved`, "tag warn");\n'
        "node(\"p\", 'Don\\'t go', \"Don't go\");\n"
        'node("p", `${a} could not read it.`, "tag warn");\n'
        'node("p", `${a} could not read it.`, `${b} tag-none`);\n'
        'node("p", `Team ${a}`, `${b} tag-none`);\n'
        'node("p", `Team ${b}`, "Content-Type", "Content-Type");\n'
        'q(".box, .fill", ".box, .fill", "(prefers-color-scheme: dark)");\n'
        'q("(prefers-color-scheme: dark)");\n'
    )

    assert repeated_texts(source) == [
        "${a} could not read it.",
        "Don't go",
        "Not saved",
    ]


def test_the_repeated_text_scan_reads_a_real_population():
    assert len(CLIENT_SCRIPTS) > 30
