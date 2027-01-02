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
it cannot become a :class:`~katra.claims.Claim`. A lane agent can say
which candidates a claim answers. A report keeps that statement beside the
claim (:class:`~katra.claims.AnsweredCandidate`), and no critic, no ruling and
no count reads it. A rule's whole contribution is attention.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from itertools import chain
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from katra import graph_api
from katra.analysis import zone_facts
from katra.assertions import PredicateName, QualifierKind
from katra.graph_api import (
    AttributeValue,
    Crossing,
    SystemGraph,
    graph_scope_text,
)
from katra.model_size import clipped
from katra.scopes import OpenComparison, ScopeEvidence, ScopeJoin, ScopeReason

__all__ = [
    "CONDITIONAL_SCOPES",
    "MAX_FACT_CHARS",
    "MAX_OPEN_CHARS",
    "Candidate",
    "CandidateSet",
    "Fact",
    "JoinedFacts",
    "JoinedMatch",
    "Match",
    "Rule",
    "as_lanes_read",
    "by_id",
    "clip_fact",
    "fact_text",
    "facts_text",
    "generate_candidates",
    "graph_crossing_facts",
    "leads",
    "verified",
    "with_rule_tables",
]

# The longest text of a fact. A fact says which state an attribute is in, and
# the agent has the whole text under ``{system_model}``. The longest text that
# a lead of the corpus shows measured 563 characters on 2026-12-28, so a lead on
# a word shows the word there. A ``description`` holds up to 2,000 characters of
# submitted text, and several leads can repeat it, so a limit stays.
MAX_FACT_CHARS = 600

# The longest texts of the open comparisons of one lead together. The facts of
# one lead from the catalog hold three texts at most, so a lead at most doubles.
# The first comparison is always shown: a join of three steps fits it here.
MAX_OPEN_CHARS = 3 * MAX_FACT_CHARS

#: What a ``conditional`` lead says about its facts, to the lane agent that
#: answers its question and to the reader of a report.
CONDITIONAL_SCOPES = (
    "The facts behind this question hold together only if their scopes match, and"
    " nothing in the sources settles that."
)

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


def fact_text(fact: graph_api.Observation) -> str:
    """The words of one fact of the catalog in a Candidate: its subject, its
    predicate, its value and its scope, the four parts of its assertion ID."""
    scope = graph_scope_text(fact)
    return f"{fact.subject} {fact.predicate} {fact.value}{scope}"


def facts_text(texts: Iterable[str]) -> str:
    """Several facts as one text of a Candidate: each of ``texts`` once, in
    sorted order, so that the text and its cut do not follow the order of the
    rows of the catalog."""
    return clip_fact("; ".join(sorted(set(texts))))


@dataclass(frozen=True)
class JoinedFacts:
    """What one lead takes from the joins that it rests on.

    ``supported`` holds the facts of the compatible chains, which the facts of
    the lead show. ``compared`` holds the first open comparisons of the joins,
    as many as a lead shows, and ``open_count`` is the count of all of them.
    ``evidence`` is ``full`` where it is full for each join, ``conditional``
    where it is conditional for each join, else ``mixed``. It is ``None`` where
    no join has a chain, and then the rule gives no lead.
    """

    supported: tuple[graph_api.Observation, ...] = ()
    compared: tuple[ScopeComparison, ...] = ()
    open_count: int = 0
    evidence: ScopeEvidence | None = None

    @classmethod
    def of(cls, joins: Iterable[ScopeJoin]) -> JoinedFacts:
        """The facts of ``joins``, with each supported fact once.

        It reads one join at a time and keeps none, because the comparisons of
        many joins can hold one fact many times.
        """
        supported: dict[graph_api.Observation, None] = {}
        compared: tuple[ScopeComparison, ...] = ()
        open_count = 0
        found: set[ScopeEvidence | None] = set()
        for join in joins:
            if join.evidence is None:
                continue
            found.add(join.evidence)
            supported.update(dict.fromkeys(join.supported))
            if len(compared) == open_count:
                compared = _that_fit(
                    chain(compared, map(ScopeComparison.of, join.open))
                )
            open_count += len(join.open)
        return cls(tuple(supported), compared, open_count, _together(found))

    def __add__(self, other: JoinedFacts) -> JoinedFacts:
        """The facts of this value, then those of ``other``."""
        whole = len(self.compared) == self.open_count
        return JoinedFacts(
            self.supported + other.supported,
            _that_fit(chain(self.compared, other.compared if whole else ())),
            self.open_count + other.open_count,
            _together({self.evidence, other.evidence}),
        )

    def scope_open(self) -> ScopeOpen | None:
        """The open comparisons as a lead shows them, or ``None`` with none."""
        if not self.compared:
            return None
        return ScopeOpen(
            comparisons=self.compared, left_out=self.open_count - len(self.compared)
        )


def _together(found: AbstractSet[ScopeEvidence | None]) -> ScopeEvidence | None:
    """The evidence of several joins, where ``None`` is a join with no chain."""
    kinds = found - {None}
    return next(iter(kinds)) if len(kinds) == 1 else "mixed" if kinds else None


def _that_fit(found: Iterable[ScopeComparison]) -> tuple[ScopeComparison, ...]:
    """The first of ``found`` whose texts together fit :data:`MAX_OPEN_CHARS`.

    The first one is always here, so a lead never has open comparisons and
    shows none. It reads one more than it gives, and no other one.
    """
    shown: list[ScopeComparison] = []
    chars = 0
    for each in found:
        chars += sum(map(len, each.facts))
        if shown and chars > MAX_OPEN_CHARS:
            break
        shown.append(each)
    return tuple(shown)


@dataclass(frozen=True)
class JoinedMatch:
    """One hit of a rule that joins facts of the catalog. ``facts`` shows the
    supported facts of ``joined`` only."""

    element_ids: tuple[str, ...]
    facts: dict[str, Fact]
    joined: JoinedFacts


class ScopeComparison(BaseModel):
    """One open comparison of a lead: facts that hold together only if their
    scopes do, and ``kind`` does not settle that.

    ``facts`` holds one text for each step of the join. The text names each
    fact of the step as :func:`fact_text` does, with its basis and its origin.
    So it names each observation, because an assertion ID and an origin name one
    (ADR 0180).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: QualifierKind
    reason: ScopeReason
    facts: tuple[str, ...]

    @classmethod
    def of(cls, found: OpenComparison) -> ScopeComparison:
        """``found`` as a lead shows it."""
        texts = tuple(map(_step_text, found.steps))
        return cls(kind=found.kind, reason=found.reason, facts=texts)


class ScopeOpen(BaseModel):
    """The open comparisons of a lead, and the count of those that it leaves
    out for :data:`MAX_OPEN_CHARS`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    comparisons: tuple[ScopeComparison, ...] = Field(min_length=1)
    left_out: int = Field(ge=0)


def _step_text(facts: Iterable[graph_api.Observation]) -> str:
    """The facts of one step of an open comparison."""
    return facts_text(
        f"{fact_text(fact)} ({fact.basis}, {fact.origin})" for fact in facts
    )


def _shows_no_scope(evidence: ScopeEvidence | None) -> bool:
    """Whether the JSON of a lead leaves out its ``scope_evidence``."""
    return evidence is None or evidence == "full"


def _is_none(value: object) -> bool:
    return value is None


class Candidate(BaseModel):
    """One fired trigger: a condition to investigate, with the facts behind it.

    ``facts`` are the model values the rule read, so the agent can see the
    trigger without taking the rule's word for it — an ``authentication`` of
    ``unknown`` is a question to ask, one of ``none`` is a control the
    submitter said is not there, and the two produce different findings.

    ``lane`` is a plain string rather than a typed enum, because the legal set
    is whatever package declared the rule. The package gate checks that every
    rule names a lane its package declares.

    **``scope_evidence`` says whether the scopes of the facts let them hold
    together** (:mod:`katra.scopes`), for a rule that joins facts of the
    catalog. It is ``full`` where each chain of facts is compatible,
    ``conditional`` where none is, and ``mixed`` where only some are.
    ``scope_open`` then holds what is not settled. A ``conditional`` lead shows
    its joined facts in ``scope_open`` only, so ``facts`` states none of them.
    The JSON leaves out both fields where the evidence is ``full``, and for a
    rule that joins no facts, so a lead that is read from its JSON has ``None``
    for both.

    **Code adds two fields to a candidate that a lane reads**
    (:func:`as_lanes_read`).
    ``id`` names the candidate in one lane input, and ``scope_note`` is
    :data:`CONDITIONAL_SCOPES` on a ``conditional`` lead. The question of a rule
    is one text for all its leads, so it states the facts of a conditional lead
    as settled, and the note corrects that. Each field is ``None``, and the JSON
    leaves it out, where no lane reads the candidate, and the note also where
    the lead is not conditional. A rule gives neither, so they are no part of
    what a rule found.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str | None = Field(
        default=None, min_length=1, max_length=20, exclude_if=_is_none
    )
    rule_id: str = Field(min_length=1, max_length=100)
    lane: str = Field(min_length=1, max_length=100)
    element_ids: tuple[str, ...] = Field(min_length=1)
    facts: dict[str, Fact] = Field(default_factory=dict)
    scope_evidence: ScopeEvidence | None = Field(
        default=None, exclude_if=_shows_no_scope
    )
    scope_note: str | None = Field(default=None, exclude_if=_is_none)
    scope_open: ScopeOpen | None = Field(default=None, exclude_if=_is_none)

    @model_validator(mode="after")
    def _check_scope(self) -> Self:
        """Refuse a lead that is not settled and does not say so, or the
        opposite."""
        if _shows_no_scope(self.scope_evidence) != (self.scope_open is None):
            raise ValueError(
                f"a lead with scope_evidence {self.scope_evidence!r} has"
                f" {'no' if self.scope_open is None else 'an'} open comparison"
            )
        return self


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
    yields :data:`Match` values, or :class:`JoinedMatch` ones where the rule
    joins facts. It yields no :class:`Candidate`, so a rule cannot file under a
    lane that is not its own: :meth:`fire` stamps the ID and the lane from the
    fields of the rule.
    """

    rule_id: str
    lane: str
    question: str
    find_on_graph: Callable[[SystemGraph], Iterator[Match | JoinedMatch]]
    #: What an answer about a fact the rule reads informs, as the early list
    #: shows it to the owner. ``question`` is what the
    #: lane reads.
    effect: str = ""
    #: The predicates whose fact bears on this rule's finding (ADR 0117). The
    #: package gives both, in ``rules.toml`` or through
    #: :func:`with_rule_tables`. The rule need not fire
    #: on a row of one; the early list reads this to rank a question kind.
    informed_by: frozenset[PredicateName] = frozenset()

    def fire(self, graph: SystemGraph) -> list[Candidate]:
        """Every candidate this rule produces for the typed graph ``graph``,
        in model order."""
        found = (
            hit if isinstance(hit, JoinedMatch) else JoinedMatch(*hit, JoinedFacts())
            for hit in self.find_on_graph(graph)
        )
        return [
            Candidate(
                rule_id=self.rule_id,
                lane=self.lane,
                element_ids=hit.element_ids,
                facts=hit.facts,
                scope_evidence=hit.joined.evidence,
                scope_open=hit.joined.scope_open(),
            )
            for hit in found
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


def as_lanes_read(sets: Mapping[str, CandidateSet]) -> dict[str, CandidateSet]:
    """``sets`` as the lane agents read them: an ID on each candidate that is
    unique in its lane, and a ``scope_note`` on each ``conditional`` one.

    The ID is the place of the candidate in the whole set of its lane, so it is
    the same in each target batch that reads the candidate. The rules give the
    same candidates in the same order for one graph, so the preparation and the
    fan-in give each candidate the same ID.
    """
    return {
        lane: held.model_copy(
            update={
                "candidates": tuple(
                    candidate.model_copy(
                        update={
                            "id": f"C{place}",
                            "scope_note": CONDITIONAL_SCOPES
                            if candidate.scope_evidence == "conditional"
                            else None,
                        }
                    )
                    for place, candidate in enumerate(held.candidates, start=1)
                )
            }
        )
        for lane, held in sets.items()
    }


def by_id(candidate_set: CandidateSet) -> dict[str, Candidate]:
    """Each candidate of ``candidate_set`` that has an ID, by its ID."""
    return {
        candidate.id: candidate
        for candidate in candidate_set.candidates
        if candidate.id is not None
    }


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
