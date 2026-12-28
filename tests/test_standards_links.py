"""``docs/standards-links.toml`` holds one row for each term of the registries.

The file links the predicates, the subject types and the Capability keys to the
terms of three standards. No job loads it, so only these tests hold it to the
registries.
"""

from __future__ import annotations

import datetime
import re
import tomllib
from collections.abc import Iterator
from typing import Final, Literal, get_args

import pytest

from evals.harness.paths import REPO_ROOT
from katra.assertions import REGISTRY, SubjectType
from katra.capabilities import CAPABILITIES

pytestmark = pytest.mark.lint

LINKS: Final = tomllib.loads(
    (REPO_ROOT / "docs/standards-links.toml").read_text(encoding="utf-8")
)

#: The terms that each table of the file must hold.
TERMS: Final = {
    "predicates": set(REGISTRY),
    "subject-types": set(get_args(SubjectType)),
    "capabilities": set(CAPABILITIES),
}

#: How the term of a standard fits a term of ours.
Fit = Literal["exact", "broader", "narrower"]

#: Whether the version that the links name is a release or a development branch.
Status = Literal["released", "development"]

#: One identifier. It holds no space, so a sentence of a standard does not match.
IDENTIFIER: Final = re.compile(r"[A-Za-z][A-Za-z0-9.:-]*")


def _links() -> Iterator[tuple[str, str, dict[str, str]]]:
    """Each term, each standard that it names, and the link to that standard."""
    for table in TERMS:
        for term, row in LINKS[table].items():
            for standard, link in row.items():
                yield term, standard, link


def test_the_file_holds_these_tables_only():
    assert LINKS.keys() == {"reviewed_by", "standards", *TERMS}


@pytest.mark.parametrize("table", TERMS)
def test_each_term_has_a_row_and_each_row_has_a_term(table):
    rows = LINKS[table].keys()

    assert not TERMS[table] - rows, "add a row, or `<term> = {}` for no match"
    assert not rows - TERMS[table], "no registry holds these terms"


def test_each_link_names_a_listed_standard():
    named = {standard for _, standard, _ in _links()}

    assert named == LINKS["standards"].keys()


def test_each_link_is_one_fit_and_one_identifier():
    broken = [
        (term, standard, link)
        for term, standard, link in _links()
        if len(link) != 1
        or not link.keys() <= set(get_args(Fit))
        or not all(IDENTIFIER.fullmatch(name) for name in link.values())
    ]

    assert broken == []


@pytest.mark.parametrize("standard", LINKS["standards"])
def test_each_standard_states_what_was_read(standard):
    entry = LINKS["standards"][standard]

    assert entry.keys() == {"name", "version", "status", "source", "checked"}
    assert entry["name"] and entry["version"]
    assert entry["status"] in get_args(Status)
    assert entry["source"].startswith("https://")
    assert isinstance(entry["checked"], datetime.date)


def test_the_file_states_who_reviewed_the_matches():
    """An empty value says that no person reviewed them."""
    assert isinstance(LINKS["reviewed_by"], str)
