"""The candidate machinery: how a rule fires and how its hits are grouped.

A **Candidate** is a structural condition a deterministic rule found in the
validated System Model and handed to one lane agent to investigate. It carries a
rule ID, the elements it is about, and the model facts that made it fire.

This module is neutral by design, and holds no rules. The rules belong to a
**Framework Package**, because a rule decides which lane sees a lead and a lane
is a framework's own unit. STRIDE's rules therefore live in
:mod:`katra.frameworks.stride.rules`. What is here is the shape a rule
takes, the shape a hit takes, and the fold that evaluates a package's whole
table against the typed graph of one model.

There is a line this module does not cross: a candidate is never evidence. It
carries no severity, no attacker story and no claim that anything is wrong, and
it cannot become a :class:`~katra.claims.Claim`. Nothing downstream
of the prompt reads a candidate at all. A rule's whole contribution is
attention.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace

from pydantic import BaseModel, ConfigDict, Field

from katra import graph_api
from katra.analysis import zone_facts
from katra.assertions import PredicateName
from katra.graph_api import AcrossScopes, AttributeValue, Crossing, SystemGraph
from katra.grounding import normalize
from katra.model_size import clipped

__all__ = [
    "MAX_FACT_CHARS",
    "Candidate",
    "CandidateSet",
    "Fact",
    "Match",
    "Rule",
    "clip_fact",
    "generate_candidates",
    "graph_crossing_facts",
    "leads",
    "rows_in_one_environment",
    "verified",
    "with_rule_tables",
]

# The longest text of a fact. A fact says which state an attribute is in, and
# the agent has the whole text under ``{system_model}``. The longest text that
# a lead of the corpus shows measured 563 characters on 2026-12-28, so a lead on
# a word shows the word there. A ``description`` holds up to 2,000 characters of
# submitted text, and several leads can repeat it, so a limit stays.
MAX_FACT_CHARS = 600

Fact = str | int | bool
Match = tuple[tuple[str, ...], dict[str, Fact]]
"""One rule hit: the element IDs it is about, and the facts that made it fire."""


def clip_fact(value: str) -> str:
    """``value`` cut to :data:`MAX_FACT_CHARS`, with an ellipsis where the cut
    drops words."""
    return clipped(value, MAX_FACT_CHARS)


def graph_crossing_facts(crossing: Crossing) -> dict[str, str | bool]:
    """What every rule keyed on a crossing says about it
    (:func:`~katra.analysis.zone_facts`)."""
    return zone_facts(
        crossing.source_zone,
        crossing.destination_zone,
        source_assumed=crossing.source_assumed,
        destination_assumed=crossing.destination_assumed,
        decided=crossing.decided,
    )


def verified(control: AttributeValue) -> bool:
    """Whether a control reads ``stated``. A control that is unverified or
    stated absent is a lead: both mean that the model carries no verified
    control, and the facts tell the two apart."""
    return control.reading == "stated"


def _environments(fact: graph_api.Observation) -> frozenset[str]:
    """Each environment that ``fact`` names, folded as the scope key of an
    assertion ID folds it."""
    return frozenset(
        normalize(value) for kind, value in fact.scope if kind == "environment"
    )


def rows_in_one_environment(
    *steps: AcrossScopes,
) -> tuple[graph_api.Observation, ...]:
    """Each row of a join that is in a chain that one environment can hold.

    A chain takes one row of each step, and any row of a step can follow any
    row of the step before it. One environment holds a chain where each row
    names it or names no environment, so two facts of a chain that name
    environments and share none reject the chain (ADR 0034). The rule reads the
    whole chain, because each two of three facts can share an environment that
    the third does not name. ``prod`` and ``production`` are two environments.
    No other kind of qualifier rejects a chain.

    The rows are in the order of the steps. The function reads each row once
    and builds no chain, so its work is the sum of the steps and not their
    product.
    """
    rows = [step.each_scope() for step in steps]
    named = [[_environments(row) for row in step] for step in rows]
    # A step with a row that names no environment has a row for each one.
    open_steps = [any(not each for each in step) for step in named]
    held_by_step = [frozenset[str]().union(*step) for step in named]
    shared = {
        environment
        for environment in frozenset[str]().union(*held_by_step)
        if all(
            is_open or environment in held
            for is_open, held in zip(open_steps, held_by_step, strict=True)
        )
    }
    joins = bool(shared) or all(open_steps)
    return tuple(
        row
        for step, environments in zip(rows, named, strict=True)
        for row, each in zip(step, environments, strict=True)
        if (each & shared if each else joins)
    )


class Candidate(BaseModel):
    """One fired trigger: a condition to investigate, with the facts behind it.

    ``facts`` are the model values the rule read, so the agent can see the
    trigger without taking the rule's word for it — an ``authentication`` of
    ``unknown`` is a question to ask, one of ``none`` is a control the
    submitter said is not there, and the two produce different findings.

    ``lane`` is a plain string rather than a typed enum, because the legal set
    is whatever package declared the rule. The package gate checks that every
    rule names a lane its package declares.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str = Field(min_length=1, max_length=100)
    lane: str = Field(min_length=1, max_length=100)
    element_ids: tuple[str, ...] = Field(min_length=1)
    facts: dict[str, Fact] = Field(default_factory=dict)


def with_rule_tables(
    rules: Sequence[Rule],
    effects: Mapping[str, str],
    informed_by: Mapping[str, frozenset[PredicateName]],
) -> tuple[Rule, ...]:
    """``rules``, each with its row of a package's ``effects`` and ``informed_by``
    tables.

    Each table is checked against the rules: a rule with no row, or a row for
    no rule, raises. So a new rule cannot reach the early list with the
    analyst's question as its reason, and cannot leave out which predicates
    inform it.
    """
    ids = {rule.rule_id for rule in rules}
    for name, table in (("effect sentence", effects), ("informed_by row", informed_by)):
        if missing := sorted(ids - table.keys()):
            raise ValueError(f"no {name} for the rules {missing}")
        if extra := sorted(table.keys() - ids):
            raise ValueError(f"{name}s for no rule: {extra}")
    return tuple(
        replace(
            rule,
            effect=effects[rule.rule_id],
            informed_by=informed_by[rule.rule_id],
        )
        for rule in rules
    )


class CandidateSet(BaseModel):
    """One lane's candidates, plus the questions their rules put.

    The questions ride beside the candidates rather than inside each one: a
    rule that fires eight times would otherwise repeat its sentence eight
    times, and the agent reads the question once per rule either way.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    lane: str = Field(min_length=1, max_length=100)
    questions: dict[str, str] = Field(default_factory=dict)
    candidates: tuple[Candidate, ...] = ()


@dataclass(frozen=True)
class Rule:
    """One deterministic trigger: its lane, its question, and how it fires.

    ``find_on_graph`` reads the typed graph (:mod:`katra.graph_api`) only. It
    yields :data:`Match` values rather than :class:`Candidate` ones, so a rule
    cannot file under a lane that is not its own: :meth:`fire` stamps the ID
    and the lane from the fields of the rule.
    """

    rule_id: str
    lane: str
    question: str
    find_on_graph: Callable[[SystemGraph], Iterator[Match]]
    #: What an answer about a fact the rule reads informs, as the early list
    #: shows it to the owner (:func:`with_rule_tables`). ``question`` is what the
    #: lane reads.
    effect: str = ""
    #: The predicates whose fact bears on this rule's finding (ADR 0117), from
    #: its package's table (:func:`with_rule_tables`). The rule need not fire
    #: on a row of one; the early list reads this to rank a question kind.
    informed_by: frozenset[PredicateName] = frozenset()

    def fire(self, graph: SystemGraph) -> list[Candidate]:
        """Every candidate this rule produces for the typed graph ``graph``,
        in model order."""
        return [
            Candidate(
                rule_id=self.rule_id,
                lane=self.lane,
                element_ids=element_ids,
                facts=facts,
            )
            for element_ids, facts in self.find_on_graph(graph)
        ]


def generate_candidates(
    graph: SystemGraph, lanes: Sequence[str], rules: Sequence[Rule]
) -> dict[str, CandidateSet]:
    """One package's rules evaluated against the typed graph of the job,
    grouped into its lanes.

    Every lane gets an entry, including one whose rules all found nothing: an
    empty candidate set is the honest statement that deterministic analysis
    surfaced no structural lead here, and it is a different thing from a lane
    that was never offered any.

    **A rule reads the attributes and the facts of the graph, because some
    facts project into no attribute.** Most predicates project into no graph
    attribute (:func:`~katra.frameworks.unprojected_predicates`), so a rule
    that read the attributes alone could never see a second factor, a grant or
    a rotation — the facts the assertion layer exists to capture.

    A graph with no catalog is a job whose deployment ran no assertion pass.
    The graph reads it as an empty catalog, so "no pass ran" and "the pass
    found nothing" reach a rule as the same thing — which they are, to a rule
    — and no rule carries a branch for it.
    """
    return {lane: _candidate_set(lane, rules, graph) for lane in lanes}


def _candidate_set(
    lane: str, rules: Sequence[Rule], graph: SystemGraph
) -> CandidateSet:
    in_lane = [rule for rule in rules if rule.lane == lane]
    fired = [candidate for rule in in_lane for candidate in rule.fire(graph)]
    return CandidateSet(
        lane=lane,
        questions={
            rule.rule_id: rule.question
            for rule in in_lane
            if any(candidate.rule_id == rule.rule_id for candidate in fired)
        },
        candidates=tuple(fired),
    )


def leads(sets: Mapping[str, CandidateSet]) -> set[tuple[str, str, tuple[str, ...]]]:
    """Each lead in ``sets``, as its lane, its rule and its elements.

    A lead is a rule fired in a lane on a set of elements, so a rule that fires
    on one more element counts once more. The facts a candidate carries are not
    part of it: the same lead with a projected value in place of ``unknown`` is
    the same attention. The questions a set carries are not part of it either.
    """
    return {
        (candidate.lane, candidate.rule_id, candidate.element_ids)
        for candidate_set in sets.values()
        for candidate in candidate_set.candidates
    }


def catalog_leads(
    held: Mapping[str, CandidateSet], without: Mapping[str, CandidateSet]
) -> int:
    """How many :func:`leads` in ``held`` the rules give no lane in ``without``."""
    return len(leads(held) - leads(without))
