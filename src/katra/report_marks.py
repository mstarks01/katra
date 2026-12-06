"""What a report shows beside a judgement that code cannot prove, and the
words of each mark.

Code refuses only what it can prove wrong: a fact that does not exist, or a
quote that its check does not find. Every other judgement that a model makes
and that code cannot prove keeps its place in the report, with a mark and
the evidence for the mark (ADR 0157). No mark here is a warning.

This module computes the Sources each claim rests on, and writes the words
of each mark once. The report page and the Markdown and CSV exports read
these words, so the three views of one report say the same thing.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache

from katra.assertions import AssertionCatalog, assertion_id
from katra.basis import UnbasedAttribute, UnbasedControl
from katra.claims import (
    ASSERTION_GROUNDS,
    Claim,
    ClaimSources,
    FrameworkAnalysis,
    UnverifiedGround,
)
from katra.evidence import ground_places
from katra.readings import Origin, TypedDfd
from katra.system_model import (
    DataFlow,
    Element,
    ModelIndex,
    SystemModel,
    TrustBoundary,
    derive_element_id,
)
from katra.validation import (
    READING_ARROWS,
    READING_TYPE_CLASSES,
    arrow_pairs,
    drawn_elements,
)

__all__ = [
    "ADDED_BY_ANALYST",
    "NO_EVIDENCE_LINE",
    "UNBASED_ATTRIBUTE",
    "UNBASED_CONTROL",
    "analyst_added",
    "claim_sources",
    "refused_count_line",
    "rest_only_lines",
    "sources_by_claim",
    "sources_line",
    "unbased_attribute_line",
    "unbased_line",
    "unverified_by_claim",
    "unverified_line",
]

#: The mark beside a ruling that applies a Control where its reason quotes
#: no line of the Control's evidence, only the Control's name.
#: :func:`~katra.job_controls.quotes_control` lets such a ruling through, so the
#: reader sees that the ruling rests on the name alone.
NO_EVIDENCE_LINE = "No evidence line quoted"

#: The mark beside a stated control whose cited Source shares no word with
#: it (:func:`~katra.basis.unbased_controls`).
UNBASED_CONTROL = "No source states this control"


def unbased_line(flag: UnbasedControl) -> str:
    """The mark of ``flag``, with the words the check searched for."""
    return (
        f"{UNBASED_CONTROL}: none of {', '.join(flag.tokens)} appears in"
        f" {flag.source_label}."
    )


#: The mark beside a stated ``technology`` or ``protocol`` whose cited Source
#: shares no word with it and that no Assumption covers
#: (:func:`~katra.basis.read_attributes`).
UNBASED_ATTRIBUTE = "No source states this value"


def unbased_attribute_line(flag: UnbasedAttribute) -> str:
    """The mark of ``flag``, with the words the check searched for."""
    return (
        f"{UNBASED_ATTRIBUTE}: none of {', '.join(flag.tokens)} appears in"
        f" {flag.source_label}."
    )


def unverified_line(mark: UnverifiedGround) -> str:
    """The mark of a quote that its check did not find, with the quote."""
    return f"Quote removed from the grounds ({mark.reason}): {mark.text}"


def unverified_by_claim(block: FrameworkAnalysis) -> dict[str, list[str]]:
    """The mark of each quote that left a claim's grounds, by claim ID."""
    found: dict[str, list[str]] = {}
    for mark in block.unverified_grounds:
        found.setdefault(mark.claim_id, []).append(unverified_line(mark))
    return found


def refused_count_line(count: int) -> str:
    """The line that counts the quotes of one block that left their grounds."""
    quotes = "quote" if count == 1 else "quotes"
    return (
        f"{count} {quotes} not found in the named source, so removed from the"
        " grounds; each sits under its finding"
    )


def claim_sources(
    claims: Iterable[Claim], model: SystemModel, assertions: AssertionCatalog | None
) -> list[ClaimSources]:
    """Which Sources each of ``claims`` rests on, as its grounds say.

    **The one reader of a claim's Sources.** A ``quote`` ground names its
    Source, and an assertion ground names the Sources of its row's support
    spans: both are ``quoted``. Every other ground that names a part of the
    model (:func:`~katra.evidence.ground_places`) reaches the Source that
    the part's excerpt quotes: that is ``cited``, less each Source already
    ``quoted``. An ``absent-element`` ground names no part, so it adds no
    Source. Each list keeps the order of first citation.
    """
    index = ModelIndex.of(model)
    rows = (
        {}
        if assertions is None
        else {assertion_id(row): row for row in assertions.entries}
    )
    found = []
    for claim in claims:
        quoted: dict[str, None] = {}
        cited: dict[str, None] = {}
        for ground in claim.grounds:
            if ground.kind == "quote":
                quoted[ground.source_label] = None
            if ground.kind in ASSERTION_GROUNDS and ground.assertion in rows:
                quoted.update(
                    dict.fromkeys(
                        span.source_label for span in rows[ground.assertion].support
                    )
                )
            for place in ground_places(ground, assertions):
                element = index.get(place)
                if element is not None and element.source_label:
                    cited[element.source_label] = None
        found.append(
            ClaimSources(
                claim_id=claim.id,
                quoted=list(quoted),
                cited=[label for label in cited if label not in quoted],
            )
        )
    return found


def sources_by_claim(
    block: FrameworkAnalysis,
    model: SystemModel,
    assertions: AssertionCatalog | None,
) -> dict[str, ClaimSources]:
    """The Sources of each claim of ``block``, by claim ID: the ones the
    block carries, or, for a block written before schema 4.2, the ones
    :func:`claim_sources` gives."""
    found = block.claim_sources
    if found is None:
        found = claim_sources(block.all_claims(), model, assertions)
    return {entry.claim_id: entry for entry in found}


def sources_line(sources: ClaimSources) -> str:
    """The "Based on" line of one claim."""
    parts = []
    if sources.quoted:
        parts.append(", ".join(sources.quoted))
    if sources.cited:
        parts.append(f"element cited from {', '.join(sources.cited)}")
    return f"Based on: {'; '.join(parts) or 'no quote and no cited element'}"


def rest_only_lines(
    findings: Iterable[Claim], sources: Sequence[ClaimSources]
) -> list[str]:
    """One line for each Source that some of ``findings`` rest on alone, as
    "N findings rest only on <Source>", in order of the Source's first
    finding."""
    by_claim = {entry.claim_id: entry for entry in sources}
    alone: Counter[str] = Counter()
    for finding in findings:
        entry = by_claim.get(finding.id)
        if entry is None:
            continue
        labels = {*entry.quoted, *entry.cited}
        if len(labels) == 1:
            alone.update(labels)
    return [
        f"{count} {'finding rests' if count == 1 else 'findings rest'} only on {label}"
        for label, count in alone.items()
    ]


#: The mark beside an element or a data flow that the analyst added to a
#: confirmed reading of the job (story 16).
ADDED_BY_ANALYST = "Added by the analyst"


#: The Element IDs of a data flow's source and destination.
_Ends = tuple[str, str]


@dataclass(frozen=True)
class _ReadFlow:
    """A data flow of a reading: the end pairs of each model flow that it
    can be, the end pairs that its own Element IDs give, and its origin."""

    can_be: frozenset[_Ends]
    is_by_id: frozenset[_Ends]
    origin: Origin


def _reading_id(kind: type[Element] | None, name: str) -> str | None:
    """The Element ID of a reading's item of class ``kind`` and ``name``, from
    the one function that builds Element IDs. An item of the type
    ``unknown`` names no class, and a name with no slug has no ID: both give
    ``None``."""
    if kind is None:
        return None
    try:
        return derive_element_id(_blank(kind).model_copy(update={"name": name}))
    except ValueError:
        return None


@cache
def _blank(kind: type[Element]) -> Element:
    """An element of class ``kind`` with no field set: a copy of it is much
    cheaper than a new :meth:`~pydantic.BaseModel.model_construct`, which
    fills each default again."""
    return kind.model_construct()


def analyst_added(model: SystemModel, readings: Iterable[TypedDfd]) -> list[str]:
    """The ID of each element and data flow of ``model`` that the analyst
    added to one of ``readings``, the job's confirmed readings (story 16).

    The mark goes on an element where exactly one item of the readings
    carries its Element ID, from :func:`derive_element_id`, and that item
    has the origin ``added``. It goes on a data flow where exactly one data
    flow of the readings runs between the Element IDs of its two ends, in
    the pairs that :func:`~katra.validation.arrow_pairs` gives, and that
    flow has the origin ``added``. A reading's flow states no label, so its
    two ends are all of its flow identity that a reading holds.

    The gate pairs a reading's element with each model element of its name,
    of any type (:func:`~katra.validation.drawn_elements`). So a read item
    of the type ``unknown``, or of another type, may be the element the
    model holds. Such an item blocks the mark: an element gets none where a
    second item of the readings has its name, and a data flow gets none
    where a second flow of the readings can be it, or where its reading flow
    can be a second data flow of the model. A missing mark is the safe
    error; a wrong mark is not. Code decides this, and no model.
    """
    origins: defaultdict[str, list[Origin]] = defaultdict(list)
    named: Counter[str] = Counter()
    flows: defaultdict[_Ends, list[_ReadFlow]] = defaultdict(list)
    for dfd in readings:
        held: dict[str, list[str]] = {}
        for element, same_name, _ in drawn_elements(model, dfd):
            held[element.name] = [each.id for each in same_name]
            named.update(held[element.name])
            element_id = _reading_id(READING_TYPE_CLASSES[element.type], element.name)
            if element_id is not None:
                origins[element_id].append(element.origin)
        for boundary in dfd.trust_boundaries:
            boundary_id = _reading_id(TrustBoundary, boundary.name)
            if boundary_id is not None:
                origins[boundary_id].append(boundary.origin)
        types = {element.name: element.type for element in dfd.elements}
        for flow in dfd.data_flows:
            arrow = READING_ARROWS[flow.direction]
            source, destination = flow.source.name, flow.destination.name
            can_be = {
                pair
                for a in held[source]
                for b in held[destination]
                for pair in arrow_pairs(arrow, a, b)
            }
            source_id = _reading_id(READING_TYPE_CLASSES[types[source]], source)
            destination_id = _reading_id(
                READING_TYPE_CLASSES[types[destination]], destination
            )
            is_by_id = (
                set()
                if source_id is None or destination_id is None
                else arrow_pairs(arrow, source_id, destination_id)
            )
            read = _ReadFlow(frozenset(can_be), frozenset(is_by_id), flow.origin)
            for each in read.can_be:
                flows[each].append(read)
    model_ends = Counter((flow.source, flow.destination) for flow in model.data_flows)

    def flow_added(flow: DataFlow) -> bool:
        ends = (flow.source, flow.destination)
        found = flows.get(ends, [])
        if len(found) != 1 or found[0].origin != "added":
            return False
        read = found[0]
        return (
            ends in read.is_by_id and sum(map(model_ends.__getitem__, read.can_be)) == 1
        )

    def element_added(element: Element) -> bool:
        blocked = not isinstance(element, TrustBoundary) and named[element.id] != 1
        return not blocked and origins.get(element.id) == ["added"]

    return [
        element.id
        for element in model.elements()
        if (
            flow_added(element)
            if isinstance(element, DataFlow)
            else element_added(element)
        )
    ]
