"""The open facts a job asks before its analysis, at the pause after extraction.

A question after the report is ranked by the findings that wait on it. Before
the analysis there are no findings, so this module ranks each element's open
attributes, its assumed zone and the question kinds by two facts the paused
job does hold (``QA-2026-09-26-03-E13``):

* **the prior**: how often findings in earlier runs cite that attribute or
  kind, per element of that type, for each framework the job selected;
* **the candidates**: how many of that framework's rules fire on the element,
  in the lanes the job runs. A lane the job's options leave idle
  (:meth:`~katra.claims.Claim.idle`) leads nothing.

A question's score is the prior times one plus the candidates, summed over
the job's frameworks. On 13 development cases that order settled about 60% of what
the report's own order settled, at six and at ten questions a case. The count
cannot see the main reason to ask early: the lanes then write their findings
with the answer in hand.

**Eligibility and order read two values** (ADR 0115). The floor reads the
score, so every candidate on an element keeps a question eligible. The list
ranks a field question by its relevance: the same product with only the
candidates whose rule reads that fact (:func:`reads`). A candidate that reads
another fact of the element does not move the question up. On the archive,
where a kind ranked by its prior alone, this order completed 12% to 14% more
STRIDE findings than the score did at 10 and 15 choices.

**A rule reads a question kind where it names one of the kind's parts** in
:attr:`~katra.candidates.Rule.informed_by` (ADR 0117). A
framework's candidates count only toward the fields of its own prior. The ASVS
prior names no question kind, so the ASVS rows do not move the early order.
Against the order where a kind ranked by its prior alone, STRIDE alone
completed 14 more findings at 15 choices and 35 more at 20. With STRIDE
also selected, ASVS settled 144 fewer units at 20 choices (833 to 689)
(``QA-2026-11-13-01-E1``).

**The list ranks a question by its relevance per choice.** A question answered in
facets costs a choice a facet, so a table of four facets must score four
times a one-choice question to come before it. Ranked by score alone, a
STRIDE-only pause opened with tables, and a submitter's first ten choices
completed 517 of 2,744 conditional findings on the archive; ranked per
choice, 1,488 (``QA-2026-09-26-03-E33``). The floor still reads the score.

**Only what is open is asked.** An attribute or a zone is asked where
:func:`~katra.open_facts.open_attribute` says it is open, the rule
the answer check reads too. A question kind has no field, so each kind the
prior names for the element's type is asked.

**The prior decides which fields are asked, as well as their order.** Asking
every open attribute and zone the prior does not name added about 18% to the
list and covered one more finding in 337 (``QA-2026-09-26-03-E17``).

**The prior is a table with its provenance.** ``question_prior.json`` holds one
row per framework in :data:`~katra.frameworks.PACKAGES`, and each
row names the runs it was counted from. ``run.py question-prior`` writes a
row. A framework whose row counted no run asks nothing ranked by it.

**A capability question needs no prior.** A framework whose units apply by a
rule over capabilities counts how many units each unknown capability could
settle, and those questions come first (:func:`capability_questions`).

**A framework that will not run asks nothing** (ADR 0067). Each selected
framework's precondition is read first, through the gate ``prepare`` runs
(:func:`framework_gates`). A refuted framework adds no question and no score.
An undecidable one asks only the facts its package says decide it
(``precondition_facts``), ahead of every other question; its own questions
wait until an answer satisfies it. A question another framework asks is still
asked for that framework.

An answer takes the path a fact answer after the report takes: a
:class:`~katra.answer_state.QuestionSet` admits it, and the resumed
job writes it (#1252).
"""

from __future__ import annotations

import json
from collections import Counter, OrderedDict
from collections.abc import Collection, Container, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

from katra import graph_api
from katra.answer_forms import AnswerForm, answer_form
from katra.assertions import (
    REGISTRY,
    Predicate,
    PredicateName,
    parse_predicate,
    projected_attribute,
)
from katra.candidates import Candidate, Rule, generate_candidates
from katra.capabilities import CAPABILITIES, lineage
from katra.characters import visible
from katra.claims import (
    FrameworkName,
    UnknownKey,
    UnknownRef,
)
from katra.fact_answers import (
    FactKind,
    asked_facets,
    fact_kind,
    key_ref,
)
from katra.file_reads import read_json_object
from katra.frameworks import (
    PACKAGES,
    PreconditionResult,
    framework_display_name,
    run_precondition,
)
from katra.graph_api import (
    RecordGraph,
    SystemGraph,
    graph_element_nodes,
)
from katra.memo import Memo, remembered
from katra.open_facts import (
    element_names,
    group_of,
    label_of,
    open_attribute,
    subject_labels,
    value_label,
)
from katra.parsing import non_negative, table_entry
from katra.question_kinds import QUESTION_KINDS, parse_question_kind
from katra.system_model import (
    ELEMENT_CLASS_NAMES,
    ZONE_ATTRIBUTE,
    ElementPrefix,
)

__all__ = [
    "CONFLICT_LEAD",
    "CONFLICT_REASON",
    "GATE_REASON",
    "KIND_REASON",
    "NOT_COMPARED",
    "PRIOR_REASON",
    "QUESTION_PRIOR",
    "QUESTION_PRIOR_PATH",
    "READING_QUOTE",
    "ConflictValue",
    "EarlyQuestion",
    "PriorError",
    "PriorRow",
    "SourceConflict",
    "SourceStatement",
    "asked_parent",
    "capability_questions",
    "early_questions",
    "element_type",
    "framework_gates",
    "load_prior",
    "reads",
    "source_conflicts",
    "uncompared",
    "waiting_parts",
]

QUESTION_PRIOR_PATH = Path(__file__).with_name("question_prior.json")


#: The reason an attribute question gives where no rule reads its fact: the
#: prior, which is why it is asked at all.
PRIOR_REASON = "Findings in earlier analyses often depend on this fact."

#: The reason a question kind gives where no rule reads its fact: what the
#: kind covers (:attr:`~katra.question_kinds.QuestionKind.covers`),
#: which names the findings an answer informs.
KIND_REASON = "An answer informs which findings about {covers} the analysis reports for {element}."

#: The reason a gate question gives, once for each framework it decides.
#: ``{framework}`` stands for the display name of the framework.
GATE_REASON = "Whether the {framework} analysis runs depends on this fact."

#: The reason a conflict question gives where no rule reads its fact and no
#: prior rate names it (ADR 0163).
CONFLICT_REASON = "An answer settles which value the analysis reads."

#: The first sentence of a question on a fact that the Sources state
#: differently (ADR 0163).
CONFLICT_LEAD = "Your sources state this differently."
#: What a value's line shows in place of a confirmed reading's Mermaid line.
READING_QUOTE = "the confirmed diagram reading"
#: What a page shows in place of the values where no rows compare the
#: Sources: a deployment with ``KATRA_ASSERTIONS`` off.
NOT_COMPARED = (
    "This deployment does not compare sources, so their values are not shown."
)


@dataclass(frozen=True)
class SourceStatement:
    """One Source that states a value, and its quote, or ``None`` for a
    confirmed reading, which a page shows as :data:`READING_QUOTE`."""

    source: str
    quote: str | None

    def to_json(self) -> dict[str, object]:
        return {"source": self.source, "quote": self.quote}


@dataclass(frozen=True)
class ConflictValue:
    """One value of a conflict: the value, its label on a page, and each
    Source that states it."""

    value: str
    label: str
    said: tuple[SourceStatement, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "value": self.value,
            "label": self.label,
            "said": [statement.to_json() for statement in self.said],
        }


@dataclass(frozen=True)
class SourceConflict:
    """The values that the Sources state for one open fact (ADR 0163).

    ``question`` is the question of the predicate whose rows disagree, about
    the element. ``values`` holds each value with the Sources that state it.
    A page shows each quote as the text of its own element, so a quote that
    holds a quotation mark shows as written. ``compared`` is false where the
    deployment has no rows, so no code knows that the Sources disagree: the
    page then shows no lead sentence and no values, and :data:`NOT_COMPARED`
    in their place.
    """

    question: str
    values: tuple[ConflictValue, ...]
    compared: bool = True

    def to_json(self) -> dict[str, object]:
        return {
            "lead": CONFLICT_LEAD if self.compared else None,
            "question": self.question,
            "values": [value.to_json() for value in self.values],
            "reading_words": READING_QUOTE,
            "note": None if self.compared else NOT_COMPARED,
            "compared": self.compared,
        }


@dataclass(frozen=True)
class PriorRow:
    """One framework's prior, and the runs it was counted from."""

    #: The run record of the command that counted the rates
    #: (``evals/harness/run_record.py``): the commit, whether the tree was
    #: clean, the command's options and the sha256 of each file it read.
    #: ``None`` where no recorded run counted them.
    record: Mapping[str, Any] | None
    #: The archived runs the rates were counted from, as ``run.py`` was given them.
    runs: tuple[str, ...]
    #: The development cases counted. A holdout case is never counted.
    cases: int
    #: Citations of each attribute or kind, per element of each type.
    rates: Mapping[str, Mapping[str, float]]

    def to_json(self) -> dict[str, object]:
        return {
            "record": None if self.record is None else dict(self.record),
            "runs": list(self.runs),
            "cases": self.cases,
            "rates": {kind: dict(fields) for kind, fields in self.rates.items()},
        }


#: The element types a prior row may key its rates by.
_ELEMENT_TYPES = frozenset(ELEMENT_CLASS_NAMES.values())


class PriorError(ValueError):
    """A prior file no list can be ranked from, naming the file, and the key where
    one is at fault."""


def _refuse_prior(path: Path, raw: Mapping[str, Any]) -> None:
    """Refuse a prior a list could not be ranked from, naming the file and the key.

    A framework outside ``PACKAGES`` or an element type no model holds would
    load and then rank nothing, so the list would shrink without a word. A row
    with no ``record`` would hide whether a recorded run counted it.
    """
    for name, row in raw.items():
        if name not in PACKAGES:
            raise PriorError(f"{path}: {name!r} is not a framework package")
        if not isinstance(row, dict):
            raise PriorError(f"{path}: {name}: the row is not an object")
        if "record" not in row or not isinstance(row["record"], dict | None):
            raise PriorError(f"{path}: {name}: record is not an object or null")
        rates = row.get("rates")
        if not isinstance(rates, dict):
            raise PriorError(f"{path}: {name}: rates is not an object")
        for kind, fields in rates.items():
            if kind not in _ELEMENT_TYPES:
                raise PriorError(f"{path}: {name}: {kind!r} is not an element type")
            if not isinstance(fields, dict) or not all(
                non_negative(rate) for rate in fields.values()
            ):
                raise PriorError(
                    f"{path}: {name}: {kind}: a rate is not a finite number of"
                    " zero or more"
                )


def load_prior(path: Path = QUESTION_PRIOR_PATH) -> Mapping[FrameworkName, PriorRow]:
    """The prior table, one row per framework the file holds."""
    raw = read_json_object(path, PriorError)
    _refuse_prior(path, raw)
    return MappingProxyType(
        {
            name: PriorRow(
                record=row["record"],
                runs=tuple(row["runs"]),
                cases=row["cases"],
                rates=MappingProxyType(
                    {
                        kind: MappingProxyType(fields)
                        for kind, fields in row["rates"].items()
                    }
                ),
            )
            for name, row in raw.items()
        }
    )


QUESTION_PRIOR = load_prior()


def element_type(prefix: ElementPrefix) -> str:
    """The name of the element class for the ID prefix ``prefix``. The prior
    keys its rates by this name, never by an ID."""
    return ELEMENT_CLASS_NAMES[prefix]


@dataclass(frozen=True)
class EarlyQuestion:
    """One open fact asked before the analysis, and why it is asked."""

    key: UnknownKey
    kind: FactKind
    #: What a reader sees: an element's name and the attribute, or the kind's
    #: question about the element.
    label: str
    #: Why the fact matters before any finding exists: the effect sentence
    #: (:attr:`~katra.candidates.Rule.effect`) of each rule
    #: that reads this fact on this element, :data:`KIND_REASON` for a
    #: question kind no rule there reads, or :data:`PRIOR_REASON` where no rule
    #: reads it. Never a rule that only names the element.
    reasons: tuple[str, ...]
    #: The selected frameworks an answer serves, by name, in name order.
    frameworks: tuple[FrameworkName, ...]
    #: How a page takes the answer.
    form: AnswerForm
    #: The group a page shows it in, the group's heading, and the element's
    #: name as its row in that group (:func:`~katra.open_facts.group_of`).
    group: str
    group_heading: str
    element: str
    #: The value the floor reads. For a field, the prior's rate for the field
    #: on the element's type times one plus the candidates the rules raise on
    #: the element, summed over the frameworks: a heuristic, not a measured
    #: count of the findings an answer changes. For a capability, how many
    #: units it could settle. The recommended list takes its places with the
    #: frameworks in turn (:func:`~katra.answer_state.by_turn`).
    #: Within a turn a capability ranks by its :attr:`standing`, and what an
    #: answer settles (:mod:`katra.answer_effects`) breaks a tie.
    score: float = 0.0
    #: For a field, the value the list ranks it by, per choice
    #: (:attr:`decisions`): :attr:`score` with only the candidates whose rule
    #: reads the field (:func:`reads`). A question kind takes the prior alone.
    #: Zero for every other question.
    relevance: float = 0.0
    #: The key of the question this one depends on: a capability's parent,
    #: whose "no" makes this one moot. ``None`` for every other question.
    parent: UnknownKey | None = None
    #: The selected frameworks whose undecidable precondition this fact can
    #: decide, by name. The list asks every such question first, outside the
    #: limits (:func:`~katra.answer_state.recommended`). Empty for
    #: every other question.
    gates: tuple[FrameworkName, ...] = ()
    #: For a capability, each framework it serves with the band of the most
    #: important unit it could settle for that framework, in name order; empty
    #: for every other question.
    #: :func:`~katra.answer_state.passes_floor` reads it, so one
    #: framework's bands never decide another framework's floor (ADR 0071).
    framework_bands: tuple[tuple[FrameworkName, int], ...] = ()
    #: The values the Sources state for this fact where they disagree, or
    #: ``None``. A question with one comes first in each framework's turn.
    conflict: SourceConflict | None = None

    @property
    def decisions(self) -> int:
        """The choices a person makes to answer it: one a facet, else one."""
        return len(self.form.facets) or 1

    @property
    def standing(self) -> tuple[int, float]:
        """A capability's place: the band of its most important unit, then its units.

        **The one reader of the band-and-units order** (ADR 0055). It sorts
        ascending, the highest band and the most units first.
        :func:`capability_questions` orders the list by it, and
        :func:`~katra.answer_state.recommended` ranks by it before
        the effects break a tie.
        """
        band = max((band for _, band in self.framework_bands), default=0)
        return (-band, -self.score)

    def to_json(self) -> dict[str, object]:
        return {
            "key": list(self.key),
            "kind": self.kind,
            "label": self.label,
            "reasons": list(self.reasons),
            "frameworks": list(self.frameworks),
            **self.form.to_json(),
            "asks": list(asked_facets(self.key)),
            "decisions": self.decisions,
            "group": self.group,
            "group_heading": self.group_heading,
            "element": self.element,
            "parent": None if self.parent is None else list(self.parent),
            "gates": list(self.gates),
            "conflict": None if self.conflict is None else self.conflict.to_json(),
        }


def _open_key(graph: SystemGraph, element_id: str, field: str) -> UnknownKey | None:
    """The fact this field asks about this element, or ``None`` where it is not open."""
    if parse_question_kind(field) is not None:
        return UnknownRef(element_id=element_id, question=field).key
    if open_attribute(graph, element_id, field):
        return UnknownRef(element_id=element_id, attribute=field).key
    return None


def framework_gates(
    graph: SystemGraph, frameworks: Mapping[FrameworkName, Mapping[str, Any]]
) -> dict[FrameworkName, PreconditionResult]:
    """Each selected framework's precondition, read off the model the lanes will read.

    **The gate ``prepare`` runs**, through the same
    :func:`~katra.frameworks.run_precondition`, over the typed graph of the
    model with the answers written in and the catalog applied, which is the
    model a resumed job's ``prepare`` reads.
    """
    return {
        name: run_precondition(PACKAGES[name], graph) for name in sorted(frameworks)
    }


_lists: Memo[tuple[EarlyQuestion, ...]] = OrderedDict()


def early_questions(
    graph: RecordGraph,
    frameworks: Mapping[FrameworkName, Mapping[str, Any]],
    prior: Mapping[FrameworkName, PriorRow] = QUESTION_PRIOR,
    *,
    assume: Collection[FrameworkName] = (),
    readings: Collection[str] = (),
) -> tuple[EarlyQuestion, ...]:
    """Every open fact the prior names for the model of ``graph``, the most
    likely cited first.

    The list is kept by the content it was built from (:func:`remembered`):
    a paused job's checkpoint list is built once, and a read after a save
    builds only the list with the answers in. ``graph`` is a graph that
    :meth:`~katra.graph_api.RecordGraph.of_extracted` gives, so the texts of
    its record (:meth:`~katra.graph_api.RecordGraph.record_texts`) decide the
    list. The key holds those texts, which no member of
    :class:`~katra.graph_api.SystemGraph` gives, so ``graph`` is a
    :class:`~katra.graph_api.RecordGraph`. A kept list reads no projection.
    The registry and the prior are part of the key by identity, so a test
    that swaps either builds afresh. See :func:`_early_questions` for the
    rule.
    """
    return remembered(
        _lists,
        (
            *graph.record_texts(),
            json.dumps(frameworks, sort_keys=True, default=str),
            json.dumps(sorted(assume)),
            json.dumps(sorted(readings)),
        ),
        lambda: _early_questions(graph, frameworks, prior, assume, readings),
        held=(prior, PACKAGES, reads),
    )


#: The candidate facts that name a field by another name. The zone of either end
#: of a flow is that end's ``trust_zone``, and so is each zone that a
#: **Through Path** joins.
ZONE_FACTS = frozenset({"source_zone", "destination_zone", "from_zone", "to_zone"})


def reads(
    candidate: Candidate, informed_by: Collection[PredicateName], field: str
) -> bool:
    """Whether ``candidate``'s rule read ``field`` on the elements it names.

    **The one reader of the facts a candidate reads.** A rule reads each fact
    it names, the ``trust_zone`` of an element where it names the zone of a
    flow's end or of an end of a **Through Path** (:data:`ZONE_FACTS`), and the
    attribute it names where it reads a named attribute. It
    reads a question kind where ``informed_by``, the rule's
    :attr:`~katra.candidates.Rule.informed_by`, names one of the
    kind's parts. It reads that kind on each element the candidate names, so
    a part of the process at a flow's source can inform a rule about the flow.
    """
    kind = parse_question_kind(field)
    if kind is not None:
        return any(
            predicate in informed_by for _, predicate in QUESTION_KINDS[kind].parts
        )
    read = set(candidate.facts)
    if read & ZONE_FACTS:
        read.add("trust_zone")
    if "attribute" in candidate.facts:
        read.add(str(candidate.facts["attribute"]))
    return field in read


def _early_questions(
    graph: SystemGraph,
    frameworks: Mapping[FrameworkName, Mapping[str, Any]],
    prior: Mapping[FrameworkName, PriorRow],
    assume: Collection[FrameworkName],
    readings: Collection[str],
) -> tuple[EarlyQuestion, ...]:
    """The rule :func:`early_questions` keeps the result of.

    ``frameworks`` maps each framework the job selected to its options.
    ``graph`` is the typed graph of the model with the catalog applied, which
    is the model the lanes will read, so a fact the catalog states is not
    asked. The questions that decide an undecidable framework come first
    (:func:`framework_gates`), then the capability questions
    (:func:`capability_questions`). Only a framework whose precondition is
    satisfied ranks the capability and field questions.
    ``assume`` names undecidable frameworks to rank as if satisfied, which a
    paused job reads to say what each one would ask (ADR 0078); a refuted
    framework is never assumed. ``readings`` holds the label of each Source
    from a confirmed reading, whose quotes a conflict shows as the reading's
    (:func:`source_conflicts`).
    """
    gates = framework_gates(graph, frameworks)
    runnable = {
        name: frameworks[name]
        for name, state in gates.items()
        if state == "satisfied" or (state == "undecidable" and name in assume)
    }
    names = element_names(graph)
    disagreements = source_conflicts(graph, names, subject_labels(graph), readings)
    deciding = _gate_questions(gates, graph, names, disagreements)
    decided = {question.key for question in deciding}
    score: dict[UnknownKey, float] = {}
    relevance: dict[UnknownKey, float] = {}
    helps: dict[UnknownKey, list[FrameworkName]] = {}
    reasons: dict[UnknownKey, list[str]] = {}
    # A conflict between Sources is asked with no prior rate, for each
    # framework the job runs (ADR 0163).
    conflicted = [
        key
        for key in disagreements
        if runnable
        and key not in decided
        and open_attribute(graph, key_ref(key).element_id, key_ref(key).attribute)
    ]
    for name in runnable:
        package = PACKAGES[name]
        rules = {rule.rule_id: rule for rule in package.rules}
        named: dict[str, list[Candidate]] = {}
        for lane, found in generate_candidates(
            graph, package.lanes, package.rules
        ).items():
            if package.record.idle(graph, frameworks[name], lane):
                continue
            for candidate in found.candidates:
                for element_id in set(candidate.element_ids):
                    named.setdefault(element_id, []).append(candidate)
        for node in graph_element_nodes(graph):
            # An element node gives the ID prefix of its element as its type.
            prefix = cast(ElementPrefix, node.type)
            rates = prior[name].rates.get(element_type(prefix), {})
            for field, rate in rates.items():
                key = _open_key(graph, node.id, field)
                if key is None or key in decided:
                    continue
                on_element = named.get(node.id, [])
                reading = [
                    one
                    for one in on_element
                    if reads(one, rules[one.rule_id].informed_by, field)
                ]
                score[key] = score.get(key, 0.0) + rate * (1 + len(on_element))
                relevance[key] = relevance.get(key, 0.0) + rate * (1 + len(reading))
                helps.setdefault(key, []).append(name)
                _add_effects(reasons.setdefault(key, []), on_element, rules, field)
        for key in conflicted:
            ref = key_ref(key)
            on_element = named.get(ref.element_id, [])
            _add_effects(reasons.setdefault(key, []), on_element, rules, ref.attribute)
    for key in conflicted:
        rated = key in score
        score.setdefault(key, 0.0)
        relevance.setdefault(key, 0.0)
        helps[key] = list(runnable)
        if not rated and not reasons[key]:
            reasons[key] = [CONFLICT_REASON]
    asked = [
        _question(
            key,
            graph,
            names,
            reasons=tuple(reasons[key]) or (_unread_reason(key, names),),
            frameworks=tuple(helps[key]),
            score=value,
            relevance=relevance[key],
            conflict=disagreements.get(key),
        )
        for key, value in score.items()
    ]
    asked.sort(
        key=lambda question: (
            question.conflict is None,
            -question.relevance / question.decisions,
            question.key,
        )
    )
    return (*deciding, *capability_questions(graph, runnable), *asked)


def _add_effects(
    said: list[str],
    candidates: Collection[Candidate],
    rules: Mapping[str, Rule],
    field: str,
) -> None:
    """Add to ``said`` the effect of each candidate's rule that reads
    ``field`` (:func:`reads`), once each: the reasons of a field question."""
    for candidate in candidates:
        rule = rules[candidate.rule_id]
        if reads(candidate, rule.informed_by, field) and rule.effect not in said:
            said.append(rule.effect)


def _unread_reason(key: UnknownKey, names: Mapping[str, str]) -> str:
    """The reason a question gives where no rule reads its fact."""
    if fact_kind(key) != "question":
        return PRIOR_REASON
    ref = key_ref(key)
    return KIND_REASON.format(
        covers=table_entry(QUESTION_KINDS, ref.question).covers,
        element=names.get(ref.element_id, ref.element_id),
    )


def _question(
    key: UnknownKey,
    graph: SystemGraph,
    names: Mapping[str, str],
    *,
    reasons: tuple[str, ...],
    frameworks: tuple[FrameworkName, ...],
    score: float = 0.0,
    relevance: float = 0.0,
    gates: tuple[FrameworkName, ...] = (),
    conflict: SourceConflict | None,
) -> EarlyQuestion:
    """One early question about an element's fact, with the form its answer
    takes. A ``conflict``'s values come first among the choices."""
    ref = key_ref(key)
    group, heading = group_of(ref)
    form = answer_form(key, graph)
    if conflict is not None:
        stated = [each.value for each in conflict.values]
        first = tuple(value for value in stated if value in form.choices)
        rest = tuple(choice for choice in form.choices if choice not in first)
        form = replace(form, choices=first + rest)
    return EarlyQuestion(
        key=key,
        kind=fact_kind(key),
        label=label_of(ref, names, graph),
        reasons=reasons,
        frameworks=frameworks,
        form=form,
        conflict=conflict,
        group=group,
        group_heading=heading,
        element=names.get(ref.element_id, ref.element_id),
        score=score,
        relevance=relevance,
        gates=gates,
    )


def source_conflicts(
    graph: SystemGraph,
    names: Mapping[str, str],
    subjects: Mapping[str, str],
    readings: Collection[str],
) -> dict[UnknownKey, SourceConflict]:
    """The values the Sources state for each attribute where they disagree,
    by the key of the attribute's question.

    The groups come from :meth:`~katra.graph_api.SystemGraph.conflicts`: an
    unscoped conflict about an element, of a predicate that projects into the
    attribute. A conflict inside one group and a cross conflict are two
    records, each under its own original predicate. The values come from the
    disputed observations (:meth:`~katra.graph_api.SystemGraph.observations`)
    that project into the attribute, so both sides of a
    :data:`~katra.assertions.CROSS_CONFLICTS` pair are listed, and so is each
    other disputed value there. Each value reads the original predicate of
    its first observation. The values of the first conflict, in the order of
    :meth:`~katra.graph_api.SystemGraph.conflicts`, come first, in the order
    it sorts them; each other value follows in record order. The observations
    of one assertion ID state one value, in the text of the first. A field with
    fewer than two values gets none. ``subjects`` holds the label of each
    catalog subject
    (:func:`~katra.open_facts.subject_labels`), and ``readings`` the label of
    each Source from a confirmed reading. Empty where the job has no rows.
    """
    stated: dict[tuple[str, str], dict[str, list[graph_api.Observation]]] = {}
    first_text: dict[str, str] = {}
    for entry in graph.observations():
        if entry.disputed and entry.attribute and not entry.scope:
            place = stated.setdefault((entry.subject, entry.attribute), {})
            text = first_text.setdefault(entry.id, entry.value)
            place.setdefault(text, []).append(entry)
    found: dict[UnknownKey, SourceConflict] = {}
    for conflict in graph.conflicts():
        attribute = projected_attribute(conflict.predicate, conflict.subject)
        name = parse_predicate(conflict.predicate)
        if not (attribute and not conflict.scope and name is not None):
            continue
        key = UnknownRef(element_id=conflict.subject, attribute=attribute).key
        rows = stated.get((conflict.subject, attribute), {})
        first = [value for value in conflict.values if value in rows]
        values = (*first, *(value for value in rows if value not in first))
        if key not in found and len(values) > 1:
            found[key] = _conflict_of(
                conflict.subject,
                REGISTRY[name],
                values,
                rows,
                names,
                subjects,
                readings,
            )
    return found


def _conflict_of(
    subject: str,
    predicate: Predicate,
    values: Sequence[str],
    rows: Mapping[str, Sequence[graph_api.Observation]],
    names: Mapping[str, str],
    subjects: Mapping[str, str],
    readings: Collection[str],
) -> SourceConflict:
    """One conflict's values: each value, its Sources and their quotes.

    A span of a confirmed reading on a row of the ``origin`` ``reading``
    has no quote, and a page shows :data:`READING_QUOTE` in its place. No other
    span of such a row quotes a reading, because the assertion pass's zone
    quotes of a reading drop, so another Source that joined the row shows
    its quote. A row of another origin always shows its quotes. A value reads
    by the original predicate of its first observation, the element names and
    the catalog's subject labels (:func:`~katra.open_facts.value_label`)."""

    def stated(value: str) -> ConflictValue:
        said = tuple(
            SourceStatement(
                source=visible(source),
                quote=None
                if entry.origin == "reading" and source in readings
                else visible(quote),
            )
            for entry in rows[value]
            for source, quote in entry.support
        )
        first = rows[value][0]
        label = visible(value_label(first.predicate, first.value, names, subjects))
        return ConflictValue(value=value, label=label, said=said)

    return SourceConflict(
        question=predicate.question.format(subject=names.get(subject, subject)),
        values=tuple(map(stated, values)),
    )


def uncompared(
    questions: tuple[EarlyQuestion, ...], placed: Collection[str]
) -> tuple[EarlyQuestion, ...]:
    """``questions``, with each zone question about an element of ``placed``
    marked as one whose Sources no row compares.

    ``placed`` holds the elements that a confirmed reading places, in a job
    with no catalog: a deployment with ``KATRA_ASSERTIONS`` off writes no rows,
    so no conflict is known, and the page says so (:data:`NOT_COMPARED`). The
    question keeps its place, because it is an ordinary open-fact question.
    """
    question = REGISTRY["network-membership"].question
    zones = {
        UnknownRef(element_id=element, attribute=ZONE_ATTRIBUTE).key
        for element in placed
    }
    return tuple(
        replace(
            asked,
            conflict=SourceConflict(
                question=question.format(subject=asked.element),
                values=(),
                compared=False,
            ),
        )
        if asked.key in zones
        else asked
        for asked in questions
    )


def _gate_questions(
    gates: Mapping[FrameworkName, PreconditionResult],
    graph: SystemGraph,
    names: Mapping[str, str],
    disagreements: Mapping[UnknownKey, SourceConflict],
) -> tuple[EarlyQuestion, ...]:
    """The open facts that can decide each undecidable framework, in its package's
    order.

    **No prior and no floor decide these.** The framework runs only once one
    of them is answered, so each is asked whatever its rank would be. An
    attribute is asked only where :func:`~katra.open_facts.open_attribute`
    says it is open, the rule the answer check reads too.
    """
    deciding: dict[UnknownKey, list[FrameworkName]] = {}
    for name, state in gates.items():
        if state != "undecidable":
            continue
        for ref in PACKAGES[name].precondition_facts(graph):
            if ref.kind == "attribute" and not open_attribute(
                graph, ref.element_id, ref.attribute
            ):
                continue
            deciding.setdefault(ref.key, []).append(name)
    return tuple(
        _question(
            key,
            graph,
            names,
            reasons=tuple(
                GATE_REASON.format(framework=framework_display_name(name))
                for name in held
            ),
            frameworks=tuple(held),
            gates=tuple(held),
            conflict=disagreements.get(key),
        )
        for key, held in deciding.items()
    )


def asked_parent(key: str, asked: Container[str]) -> str:
    """The nearest ancestor of ``key`` among the capabilities ``asked``, or empty."""
    return next((parent for parent in lineage(key) if parent in asked), "")


def waiting_parts(pool: Collection[str], settled: Container[str]) -> frozenset[str]:
    """The capabilities of ``pool`` that wait on a parent (ADR 0078).

    **The one reader of when a part is listed.** A part waits while its
    nearest ancestor in ``pool`` is not in ``settled``: the questions a save
    answered, "I don't know" included, or skipped. The list leaves a waiting
    part out (:func:`~katra.answer_state.recommended`), and an
    answer's effect reads the same rule to say what a "yes" lists
    (:mod:`katra.answer_effects`). A part whose parent is "no" is
    absent, and not in the pool at all.
    """
    return frozenset(
        key
        for key in pool
        if (parent := asked_parent(key, pool)) and parent not in settled
    )


def capability_questions(
    graph: SystemGraph,
    frameworks: Mapping[FrameworkName, Mapping[str, Any]],
) -> tuple[EarlyQuestion, ...]:
    """Every unknown capability a selected framework's applicability rule needs.

    ``graph`` is the typed graph that the applicability rule of each framework
    and the answer form of each question read
    (:func:`~katra.answer_forms.answer_form`).

    **No prior decides these.** A framework's own rule says which of its units
    an answer settles, so the need is proven before any run. Each question
    states how many units it could settle, summed over the frameworks.

    **The most important first, and a parent before its children.** Each
    question is ordered by the band of the most important unit it could
    settle, then by its count, as the report's follow-up is (ADR 0055). A
    parent's band and count are never below its child's, because it settles
    every unit the child does, and a tie goes to the shallower question, so
    every parent comes before its children without ordering by tree. A child
    names its parent, so a page can hide it until the parent is answered
    "yes", and the answer check refuses a "yes" under a "no".
    """
    counts: Counter[str] = Counter()
    helps: dict[str, list[FrameworkName]] = {}
    own: dict[str, list[tuple[FrameworkName, int]]] = {}
    for name in sorted(frameworks):
        for key, need in (
            PACKAGES[name].record.open_capabilities(graph, frameworks[name]).items()
        ):
            counts[key] += need.units
            helps.setdefault(key, []).append(name)
            own.setdefault(key, []).append((name, need.band))

    def depth(key: str) -> int:
        parent = asked_parent(key, counts)
        return depth(parent) + 1 if parent else 0

    questions: dict[str, EarlyQuestion] = {}
    for key in counts:
        ref = UnknownRef(capability=key)
        group, heading = group_of(ref)
        parent = asked_parent(key, counts)
        questions[key] = EarlyQuestion(
            key=ref.key,
            kind="capability",
            label=table_entry(CAPABILITIES, key).page_question,
            reasons=(f"An answer settles whether up to {counts[key]} units apply.",),
            form=answer_form(ref.key, graph),
            group=group,
            group_heading=heading,
            element=table_entry(CAPABILITIES, key).page_question,
            frameworks=tuple(helps[key]),
            score=float(counts[key]),
            framework_bands=tuple(own[key]),
            parent=UnknownRef(capability=parent).key if parent else None,
        )
    order = sorted(
        questions, key=lambda key: (*questions[key].standing, depth(key), key)
    )
    return tuple(questions[key] for key in order)
