"""Why each conditional finding is still open, and what a correction reaches.

A report shows each conditional finding beside the facts it waits on and why
each is still open (#1289, PR 4). A final report takes corrections, and marks
each finding that rests on a corrected fact (ADR 0054). Both are read here.
"""

from __future__ import annotations

from collections.abc import Sequence

from katra.claims import FrameworkAnalysis, RuledClaim, UnknownKey
from katra.fact_answers import (
    ControlLines,
    FactAnswer,
    FactStatus,
    SkipKey,
    answer_quotes,
    attribute_place,
    control_line,
    fact_kind,
    fact_line,
    fact_record,
    fact_status,
    quotes_answer,
    stated_spans,
)
from katra.graph_api import SystemGraph
from katra.grounding import folded_fragments, lands_on, normalize
from katra.open_facts import (
    element_names,
    fact_routes,
    label_of,
)
from katra.sources import ANSWERS_LABEL

__all__ = [
    "conditions",
    "corrected_findings",
]


def conditions(
    analyses: Sequence[FrameworkAnalysis],
    graph: SystemGraph,
    answered: Sequence[FactAnswer],
    shown: Sequence[UnknownKey],
    skipped: Sequence[SkipKey],
) -> dict[str, list[tuple[UnknownKey, str, FactStatus]]]:
    """Each conditional finding's open facts, as ``framework/claim``: key, label and
    status.

    **The one reader of "why is this finding still conditional"**, which a
    report shows beside it. ``answered`` is what the run read, ``shown`` what
    its pause presented and ``skipped`` what its submitter skipped
    (:func:`fact_status`). An answer that does not settle its fact
    (:attr:`~katra.fact_answers.FactAnswer.settles`) is
    ``unknown`` where it says "I don't know", and ``partial`` where it answers
    some facets: the finding is neither confirmed nor cleared, and nothing
    reads the fact as absent.

    The card shows the facts the finding waits on
    (:meth:`~katra.claims.RuledClaim.waits_on`), which the
    follow-up's counts and order read too. It reads them from the record of
    facts of the Claim (:func:`~katra.fact_answers.fact_record`). A ground the
    critic dismissed is not one (ADR 0094). The observations of ``graph`` word
    an assertion, and a reference to a row the model contradicts or another
    row disputes reads as the fact it is asked as
    (:func:`~katra.open_facts.fact_routes`). ``graph`` reads the model as the
    lanes read it (:meth:`~katra.graph_api.RecordGraph.of_extracted`, or
    :meth:`~katra.graph_api.RecordGraph.of_projected` for the model of a
    Report).
    """
    names = element_names(graph)
    routes = fact_routes(graph)
    said = {answer.key: answer for answer in answered}
    showed, aside = set(shown), set(skipped)

    def status(key: UnknownKey, facets: Sequence[str]) -> FactStatus:
        return fact_status(key, said, showed, aside, facets)

    found: dict[str, list[tuple[UnknownKey, str, FactStatus]]] = {}
    for block in analyses:
        for claim in block.all_claims():
            if claim.verdict.status != "needs-info":
                continue
            record = fact_record(claim, routes)
            refs = {ref.key: ref for ref in record.of("related-unknown")}
            wanted = record.needs()
            found[f"{block.framework}/{claim.id}"] = [
                (key, label_of(ref, names, graph), status(key, wanted[key]))
                for key, ref in refs.items()
            ]
    return found


def corrected_findings(
    analyses: Sequence[FrameworkAnalysis],
    earlier: Sequence[FactAnswer],
    corrections: Sequence[FactAnswer],
    graph: SystemGraph,
    controls: ControlLines,
) -> tuple[str, ...]:
    """Every finding, as ``framework/claim``, that rests on a fact a correction changed.

    **The one reader of "which findings does a correction reach"** (ADR 0054).
    ``earlier`` is the answers the report's run read, and ``controls`` each
    fact a Control wrote with the Control's name. A finding rests on a
    corrected fact where it:

    - quotes the answer's words in the fact's line of the answers Source;
    - quotes the answer's words in a Control's line of the same fact,
      whatever value the Control wrote;
    - grounds on the same element's attribute;
    - grounds on a row the fact's earlier answer wrote
      (:func:`_answer_row_ids`);
    - or names the fact as one it waits on.

    Facts match by key, not by facet. A quote matches a line under the
    grounding ladder, which admitted it, where some placement of it lands on
    the answer's value or detail (:func:`~katra.grounding.lands_on`,
    :func:`~katra.fact_answers.stated_spans`). So a quote of the words that
    every line holds, such as ``".`` or the Control's name, rests on no
    corrected fact. A fact is named as it is asked
    (:func:`~katra.open_facts.fact_routes`), against ``graph``, which reads
    the model as the lanes read it. A finding names the grounds and the facts
    it waits on in its record of facts (:func:`~katra.fact_answers.fact_record`).
    """
    routes = fact_routes(graph)
    before = {fact.key: fact for fact in earlier}
    answered = [before[fact.key] for fact in corrections if fact.key in before]
    lines = [normalize(fact_line(fact)) for fact in answered]
    keys = {fact.key for fact in corrections}
    # Each line of a corrected fact, with where it holds the answer's words.
    quoted = [
        *zip(lines, map(stated_spans, answered), strict=True),
        *(
            (normalize(control_line(name, fact)), stated_spans(fact))
            for name, fact in controls
            if fact.key in keys
        ),
    ]
    answer_row_ids = _answer_row_ids(graph, lines)
    attributes = {attribute_place(key) for key in keys if fact_kind(key) == "attribute"}

    def rests_on(claim: RuledClaim) -> bool:
        record = fact_record(claim, routes)
        cited = {
            ref.key for role in ("ground", "related-unknown") for ref in record.of(role)
        }
        if cited & keys:
            return True
        for ground in claim.grounds:
            if (ground.element_id, ground.attribute) in attributes:
                return True
            if ground.kind == "assertion" and ground.assertion in answer_row_ids:
                return True
            if ground.source_label == ANSWERS_LABEL:
                parts = folded_fragments(ground.text)
                if any(lands_on(parts, line, spans) for line, spans in quoted):
                    return True
        return False

    return tuple(
        f"{block.framework}/{claim.id}"
        for block in analyses
        for claim in block.all_claims()
        if rests_on(claim)
    )


def _answer_row_ids(graph: SystemGraph, lines: Sequence[str]) -> frozenset[str]:
    """The assertion ID of each answer row of ``graph`` that one of ``lines``
    wrote (:func:`~katra.fact_answers.quotes_answer`), a superseded row too.
    ``lines`` are normalized.
    """
    return frozenset(
        entry.id
        for entry in graph.observations()
        if quotes_answer(answer_quotes(entry), lines)
    )
