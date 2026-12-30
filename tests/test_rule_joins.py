"""Each join of a rule, on each state of its scopes (ADR 0034).

:data:`JOINS` holds the chains of each call of ``join_scopes`` in a **Framework
Package**. The tests run the rule on a catalog of one chain, so a lead comes from
that chain alone. ``tests/test_record_boundary_lints.py`` refuses a call with no
row here.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import get_args

import pytest

from katra.assertions import ABSENT, AssertionCatalog, QualifierKind
from katra.frameworks import PACKAGES
from katra.graph_api import ANY_SCOPE, AnyScope, FactScope, RecordGraph
from katra.scopes import ChainState, ScopeEvidence, chain_state
from tests.factories import valid_model
from tests.test_catalog_properties import (
    CREDENTIAL_RULES,
    CUSTOMER,
    SECOND_FACTOR_RULE,
)
from tests.test_graph_api import CLERK, LOGIN, TOKEN, WEB_APP
from tests.test_predicate_readers import LEADS
from tests.test_scoped_leads import catalog_of
from tests.test_scopes import named

#: One fact of a chain: its subject, its predicate and its value.
Fact = tuple[str, str, str]
Chain = tuple[Fact, ...]

RULES = "katra.frameworks.stride.rules"

IDENTIFIED: Fact = (CLERK, "represented-by", CUSTOMER)
#: Each way in which a flow presents the credential.
PRESENTED: tuple[Chain, ...] = (
    ((LOGIN, "credential-presented", TOKEN),),
    (IDENTIFIED, (CLERK, "credential-presented", TOKEN)),
)

#: The chains of each join, by the definition that calls ``join_scopes`` and by
#: the ID of the rule. A chain holds one fact for each step, in order.
JOINS: dict[str, dict[str, tuple[Chain, ...]]] = {
    f"{RULES}._second_factor_stated_absent": {
        SECOND_FACTOR_RULE: (((LOGIN, "mfa-requirement", ABSENT),),),
    },
    f"{RULES}._principal_absences": {
        SECOND_FACTOR_RULE: ((IDENTIFIED, (CLERK, "mfa-requirement", ABSENT)),),
    },
    f"{RULES}._presents_a_credential": {
        rule_id: tuple(
            (*presented, (TOKEN, predicate, value))
            for presented in PRESENTED
            for predicate, value in sorted(facts)
        )
        for rule_id, facts in CREDENTIAL_RULES.items()
    },
}

#: Each chain of :data:`JOINS`, with the ID of its rule.
CHAINS = [
    (rule_id, chain)
    for rules in JOINS.values()
    for rule_id, chains in rules.items()
    for chain in chains
]

#: The evidence of the one lead that a chain of each state gives.
LEAD_OF: dict[ChainState, list[ScopeEvidence]] = {
    "compatible": ["full"],
    "indeterminate": ["conditional"],
    "incompatible": [],
}


def scopings(steps: int) -> Iterator[tuple[FactScope, ...]]:
    """Scopes for a chain of ``steps`` facts, for each kind of qualifier: one
    scope for all of them, then one fact with another scope or with none, at
    each place of the chain."""
    yield ((),) * steps
    for kind in get_args(QualifierKind):
        # "one" is no known environment, and "test" and "staging" are.
        one, *others = (
            ("test", "staging", "one") if kind == "environment" else ("one", "two")
        )
        same = [named(kind, one)] * steps
        yield tuple(same)
        for at in range(steps):
            for other in (*(named(kind, value) for value in others), ()):
                yield (*same[:at], other, *same[at + 1 :])


def catalog(chain: Iterable[Fact], scopes: Iterable[FactScope]) -> AssertionCatalog:
    return catalog_of(
        [
            {"subject": subject, "predicate": predicate, "value": value, "scope": scope}
            for (subject, predicate, value), scope in zip(chain, scopes, strict=True)
        ]
    )


#: Each rule of each package, by its ID.
RULE_OF = {rule.rule_id: rule for held in PACKAGES.values() for rule in held.rules}


@pytest.mark.parametrize(
    ("rule_id", "chain"),
    [
        pytest.param(rule_id, chain, id=f"{rule_id}-{len(chain)}-{chain[-1][1]}")
        for rule_id, chain in CHAINS
    ],
)
def test_the_scopes_of_a_chain_decide_its_lead(rule_id: str, chain: Chain) -> None:
    """A compatible chain gives a lead with full evidence, an indeterminate one
    gives a conditional lead, and an incompatible one gives none. A chain of one
    fact is always compatible."""
    seen = set()
    for scopes in scopings(len(chain)):
        graph = RecordGraph.of_projected(valid_model(), catalog(chain, scopes))
        state, _ = chain_state(graph.observations())
        seen.add(state)

        found = [lead.scope_evidence for lead in RULE_OF[rule_id].fire(graph)]

        assert found == LEAD_OF[state], scopes

    assert seen == ({"compatible"} if len(chain) == 1 else set(get_args(ChainState)))


@pytest.mark.parametrize("disputed", [True, False])
@pytest.mark.parametrize(
    ("rule_id", "chain", "at"),
    [
        pytest.param(rule_id, chain, at, id=f"{rule_id}-{len(chain)}-{chain[at][1]}")
        for rule_id, chain in CHAINS
        for at in range(len(chain))
    ],
)
def test_an_unsettled_step_supports_no_lead(
    rule_id: str, chain: Chain, at: int, disputed: bool
) -> None:
    """A chain with one step that is disputed, or that an assessment sets aside,
    gives no lead. Beside a settled chain, such a row changes nothing of its
    lead."""
    subject, predicate, value = chain[at]
    contrary = (subject, predicate, "required" if value == ABSENT else ABSENT)
    # The step in the state of the test, in the empty scope.
    unsettled = catalog([chain[at], contrary][: 1 + disputed], [(), ()][: 1 + disputed])
    if not disputed:
        aside = {"assessment": "unsupported", "assessor": "a reviewer"}
        unsettled.entries[0] = unsettled.entries[0].model_copy(update=aside)

    def graph(facts: Chain, scope: FactScope, *, more: bool) -> RecordGraph:
        held = catalog(facts, [scope] * len(facts))
        if more:
            held.entries.extend(unsettled.entries)
        return RecordGraph.of_projected(valid_model(), held)

    rest = (*chain[:at], *chain[at + 1 :])
    alone = graph(rest, (), more=True)
    states = [(row.settled, row.disputed) for row in alone.observations()]
    assert states[len(rest) :] == [(False, disputed)] * (1 + disputed)
    assert list(RULE_OF[rule_id].fire(alone)) == []

    one = named("environment", "one")
    valid = list(RULE_OF[rule_id].fire(graph(chain, one, more=False)))
    assert valid
    assert list(RULE_OF[rule_id].fire(graph(chain, one, more=True))) == valid


#: A subject for each place of a fact in :data:`LEADS`.
SUBJECT_OF = {"flow": LOGIN, "credential": TOKEN, "component": WEB_APP}

#: Each fact that fires a rule, once.
FACTS = sorted(
    {fact for _, chain in CHAINS for fact in chain}
    | {
        (SUBJECT_OF[where], predicate, value)
        for predicate, (where, value) in LEADS.items()
    }
)


@pytest.mark.parametrize("rule_id", RULE_OF)
def test_a_rule_that_reads_two_predicates_has_a_chain(
    monkeypatch: pytest.MonkeyPatch, rule_id: str
) -> None:
    """The predicates that a rule reads in every scope are those of its chains.
    A rule with no chain reads one at most."""
    joined = {
        predicate
        for held, chain in CHAINS
        if held == rule_id
        for _, predicate, _ in chain
    }
    read = set()
    facts = RecordGraph.facts

    def reading(
        graph: RecordGraph,
        subject: str,
        predicate: str,
        *,
        scope: FactScope | AnyScope,
    ) -> object:
        if scope is ANY_SCOPE:
            read.add(predicate)
        return facts(graph, subject, predicate, scope=scope)

    monkeypatch.setattr(RecordGraph, "facts", reading)
    RULE_OF[rule_id].fire(
        RecordGraph.of_projected(valid_model(), catalog(FACTS, [()] * len(FACTS)))
    )

    assert read == joined or (not joined and len(read) == 1)
