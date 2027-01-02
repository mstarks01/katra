"""Each lane names the predicates whose facts inform its rules (ADR 0117).

A rule names a predicate in one of two ways: it gives a lead on a row of it
(``READERS`` of ``tests/test_predicate_readers.py``), or the rule's
``informed_by`` names a predicate whose answer bears on the rule's finding.
The early list ranks a question kind by the second (:func:`reads`).
"""

from __future__ import annotations

import pytest

from katra.assertions import CROSS_CONFLICTS, REGISTRY
from katra.candidates import Candidate
from katra.claims import FrameworkName
from katra.early_questions import load_prior, reads
from katra.frameworks import (
    PACKAGES,
    TEXT_PACKAGES,
    readers_of_predicates,
    unprojected_predicates,
)
from katra.question_kinds import QUESTION_KINDS, parse_question_kind
from tests.test_predicate_readers import READERS

#: Each predicate of a part of a question kind.
PARTS = frozenset(
    predicate for kind in QUESTION_KINDS.values() for _, predicate in kind.parts
)

#: Each predicate with no graph field that no rule of any package names. A
#: package gives each one the class ``evidence``, or ``required`` where code
#: outside its rule tables reads it.
UNREAD = frozenset(
    {
        "administrative-authority",
        "authorization-grant",
        "credential-custody",
        "credential-lifetime",
        "represented-by",
        "tenant-ownership",
    }
)

#: Whether each package's prior names a question kind, so that its
#: ``informed_by`` rows move the early order. Where a value is False, the
#: package's comment in ``rules.toml``, the ``early_questions`` docstring,
#: ``GLOSSARY.md`` and ADR 0117 say that its rows do not move the order.
MOVES_THE_EARLY_ORDER: dict[FrameworkName, bool] = {"stride": True, "asvs": False}


def lane_predicates(name: FrameworkName) -> dict[str, set[str]]:
    """Each lane of the package ``name``, with every predicate its rules name."""
    package = PACKAGES[name]
    lane_of = {rule.rule_id: rule.lane for rule in package.rules}
    named: dict[str, set[str]] = {lane: set() for lane in package.lanes}
    for rule in package.rules:
        named[rule.lane] |= rule.informed_by
    for predicate, reader in READERS[name].items():
        named[lane_of[reader]].add(predicate)
    return named


@pytest.mark.parametrize("name", sorted(TEXT_PACKAGES))
def test_every_lane_names_a_predicate(name):
    assert [lane for lane, named in lane_predicates(name).items() if not named] == []


@pytest.mark.parametrize("name", sorted(PACKAGES))
def test_a_rule_names_only_registered_predicates(name):
    for rule in PACKAGES[name].rules:
        assert rule.informed_by <= REGISTRY.keys(), rule.rule_id


def test_every_part_informs_a_rule_of_a_package():
    """Each part informs a rule of one or more packages (ADR 0182, rule 8).

    Only ``informed_by`` ranks a kind, so a rule that only gives a lead
    on a row does not count here."""
    rules = [rule for package in TEXT_PACKAGES.values() for rule in package.rules]
    named = set().union(*(rule.informed_by for rule in rules))
    assert sorted(PARTS - named) == []


@pytest.mark.parametrize("name", sorted(PACKAGES))
def test_a_package_reads_both_sides_of_a_conflict_pair_or_neither(name):
    """Where a package reads one side alone, the conflict of the pair is lost.

    A predicate that projects into an attribute has no class, and each package
    reads it through the System Model."""
    readers = readers_of_predicates()

    def is_read(predicate):
        return predicate not in readers or name in readers[predicate]

    split = [pair for pair in CROSS_CONFLICTS if len(set(map(is_read, pair))) > 1]
    assert split == [], (
        f"{name} reads one side of each of these pairs: class both sides as read,"
        " or both as `unused` (ADR 0182, rule 7)"
    )


def test_every_predicate_with_no_graph_field_is_named_or_listed_unread():
    named = {
        predicate
        for name in TEXT_PACKAGES
        for lane in lane_predicates(name).values()
        for predicate in lane
    }
    assert unprojected_predicates() - named == UNREAD


def test_a_kind_is_read_by_a_rule_that_names_one_of_its_parts():
    rule = next(
        rule
        for rule in PACKAGES["stride"].rules
        if rule.rule_id == "denial-of-service-internet-exposed-process"
    )
    candidate = Candidate(rule_id=rule.rule_id, lane=rule.lane, element_ids=("p",))
    assert reads(candidate, rule.informed_by, "capacity-limits")
    assert not reads(candidate, rule.informed_by, "audit-evidence")


def test_a_package_moves_the_early_order_only_where_its_prior_names_a_kind():
    prior = load_prior()
    names_a_kind = {
        name: any(
            parse_question_kind(field) is not None
            for rates in prior[name].rates.values()
            for field in rates
        )
        for name in TEXT_PACKAGES
    }
    assert names_a_kind == MOVES_THE_EARLY_ORDER
