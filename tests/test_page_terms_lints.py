"""The page text names the parts of a System Model in the STRIDE terms.

The people who read the pages are threat analysts, so each page uses the terms
of the **Element** entry of ``GLOSSARY.md``: an element, or its type (external
entity, process, data store), a data flow and a trust boundary. No page text
calls an element a "part", or a trust boundary a "zone" or a "trust zone".

The page text is each string literal of a page script, each line of an HTML
template without its comments, and each string with a space in the Python of
the web app. A refusal or a reason of the service reaches a page too, so the
lint also reads the modules of :data:`PAGE_MODULES`, the questions of the
predicates and of the capabilities, the words of each attribute and the words
of a trust boundary that code writes. A message that a page shows in the words
of :data:`~webapp.page_words.ISSUE_WORDS` is model text, so the lint reads
those words in its place.

The word "part" has other meanings on a page, such as "answered in part". Each
pattern of :data:`OTHER_MEANINGS` removes one of those meanings before the
search.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from katra.assertions import REGISTRY
from katra.capabilities import CAPABILITIES
from katra.diagram_model import DIAGRAM_ZONE_DESCRIPTION
from katra.merge import (
    SYSTEM_ZONE_ASSUMPTION,
    SYSTEM_ZONE_BASIS,
    SYSTEM_ZONE_DESCRIPTION,
)
from katra.open_facts import attribute_words
from katra.system_model import ZONE_ATTRIBUTE, assumable_attribute_names
from tests.source_tree import PYTHON, parse, source_files
from tests.test_framework_neutrality import PAGES, script_strings
from webapp.page_words import ISSUE_WORDS

pytestmark = pytest.mark.lint

#: A word that names an element or a trust boundary outside the STRIDE terms.
OFF_TERM = re.compile(r"\b(?:parts?|zones?)\b", re.IGNORECASE)

#: Each other meaning of "part" or "zone" on a page, with the reason.
OTHER_MEANINGS: dict[str, str] = {
    r"\b(?:answered|display|that) part of\b": (
        "a share of one thing: answered part of it, or a feature of the application"
    ),
    r"\banswered in part\b|\banswers in parts\b": (
        "answered in part, or saved in batches"
    ),
    r"\bas part of an OpenID\b|\bpart of a server-side call\b": (
        "a share of a sign-in flow or of a call"
    ),
    r"\bparts left open\b": "the facets of one question that stay open",
    r"\btakes part\b": "a reader who joins a sitting",
    r"\bPart(?= [12]\b|$)": "the two steps of a sitting",
    r"\bsmaller parts\b|\bsubmit each part\b": "a smaller system to submit",
    r"[-/.\[]parts?\b|\bparts?-": "a path, an attribute or a selector",
    r"[-.\[]zones?\b|\bzones?[-\[]|^zone(?: unplaced)?$": (
        "a class name or a selector of the drawn diagram"
    ),
    r"\{zone\}": "the place of a name in a message",
    r"\btime with its zone\b": "a time zone",
}

_OTHER = re.compile("|".join(OTHER_MEANINGS))

#: The modules of the service whose strings a page shows: the reasons and the
#: refusals of a Control, the questions and the limits of an answer, and the
#: messages of the validity gate.
PAGE_MODULES = (
    "src/katra/answer_bodies.py",
    "src/katra/answer_sets.py",
    "src/katra/controls.py",
    "src/katra/job_controls.py",
    "src/katra/compact.py",
    "src/katra/open_facts.py",
    "src/katra/validation.py",
)


def _python_strings(path: Path) -> Iterator[tuple[int, str]]:
    """Each line of each string with a space in ``path`` that is not a
    docstring. A string with no space is a key or an ID, not page text."""
    tree = parse(path)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and " " in node.value
            and id(node) not in docstrings
        ):
            yield from ((node.lineno, line) for line in node.value.splitlines())


def _page_lines(path: Path) -> list[tuple[int, str]]:
    """The page text of one file of the web app, numbered."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".js":
        return script_strings(text)
    if path.suffix == ".html":
        text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
        return list(enumerate(text.splitlines(), start=1))
    return list(_python_strings(path))


def _service_words() -> Iterator[tuple[str, str]]:
    """Each question that a page shows for a capability, each question and
    statement that a page shows for a predicate, the
    words of each attribute that a page shows, and the words of the trust
    boundary that code writes where the sources state none."""
    yield "the trust boundary of a diagram", DIAGRAM_ZONE_DESCRIPTION
    for text in SYSTEM_ZONE_DESCRIPTION, SYSTEM_ZONE_ASSUMPTION, SYSTEM_ZONE_BASIS:
        yield "the trust boundary of the system", text
    for attribute in {ZONE_ATTRIBUTE, *assumable_attribute_names()}:
        yield attribute, attribute_words(attribute)
    for key, capability in CAPABILITIES.items():
        yield key, capability.page_question
    for name, predicate in REGISTRY.items():
        yield name, predicate.question
        if predicate.asked is not None:
            yield name, predicate.asked.question or ""
            yield name, predicate.asked.statement


def off_terms(line: str) -> list[str]:
    """Each word of ``line`` that names an element or a trust boundary outside
    the STRIDE terms."""
    return OFF_TERM.findall(_OTHER.sub(" ", line.strip()))


def test_no_page_text_calls_an_element_a_part_or_a_boundary_a_zone():
    """Each page says element, data flow and trust boundary, as the
    **Element** entry of ``GLOSSARY.md`` says."""
    files = [
        path
        for path in source_files(*PYTHON, suffixes=(".py", ".html", ".js"))
        if path.is_relative_to(REPO_ROOT / PAGES)
    ] + [REPO_ROOT / module for module in PAGE_MODULES]
    found = [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{number}: {line.strip()}"
        for path in files
        for number, line in _page_lines(path)
        if off_terms(line) and line not in ISSUE_WORDS
    ] + [f"{name}: {text}" for name, text in _service_words() if off_terms(text)]

    assert not found


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("Tick each part this answer covers.", ["part"]),
        ("Trust zone", ["zone"]),
        ("Zone not stated", ["Zone"]),
        ('counted(n, "part", "parts")', ["part", "parts"]),
        ("You answered part of it, and the parts left open stay open.", []),
        ("Earlier answer: answered in part", []),
        ("Save your answers in parts, then run the follow-up.", []),
        ("in parts of your system", ["parts"]),
        ("Is part of your system missing?", ["part"]),
        ("the checks that need that part of the application", []),
        ("a part of this description has its name", ["part"]),
        ("Part", []),
        ("Part 2 — compare with the recorded findings", []),
        ("/api/part-one?case=", []),
        ("zone unplaced", []),
        ('g.zone[data-zone="', []),
        ("since and until as a time with its zone", []),
        ("codes, including as part of an OpenID Connect hybrid flow?", []),
        ("Can input influence any part of a server-side call?", []),
        ("Is any part of the program written in C?", ["part"]),
        ("No trust boundary stated", []),
    ],
)
def test_the_lint_tells_an_element_part_from_another_part(line, found):
    assert off_terms(line) == found
