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
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from katra.basis import UnbasedAttribute, UnbasedControl
from katra.claims import (
    ASSERTION_GROUNDS,
    Claim,
    ClaimSources,
    FrameworkAnalysis,
    Ground,
    UnverifiedGround,
)
from katra.evidence import graph_ground_places
from katra.graph_api import (
    GraphFlow,
    Node,
    SystemGraph,
    graph_element_nodes,
    graph_elements,
    graph_endpoint_nodes,
    graph_flows,
)
from katra.reading_origins import reading_boundary_id, reading_element_id
from katra.readings import ItemOrigin, TypedDfd
from katra.system_model import ElementPrefix
from katra.validation import (
    READING_ARROWS,
    READING_TYPE_CLASSES,
    arrow_pairs,
    of_name,
)

__all__ = [
    "ADDED_BY_ANALYST",
    "UNBASED_ATTRIBUTE",
    "UNBASED_CONTROL",
    "SourceFacts",
    "analyst_added",
    "claim_sources",
    "claim_sources_of",
    "refused_count_line",
    "rest_only_lines",
    "sources_by_claim",
    "sources_line",
    "unbased_attribute_line",
    "unbased_line",
    "unverified_by_claim",
    "unverified_line",
]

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


class SourceFacts(NamedTuple):
    """What :func:`claim_sources_of` reads of one model and its catalog.

    ``cited`` gives the label of each citation of an element that has a
    label, in model order, or nothing for an ID that names no element.
    ``supported`` gives the label of the Source of each support span of each
    row of an assertion ID, in record order. ``places`` gives the graph
    elements that one ground is about
    (:func:`~katra.evidence.ground_places`).
    """

    cited: Callable[[str], Iterable[str]]
    supported: Callable[[str], Iterable[str]]
    places: Callable[[Ground], Iterable[str]]


def claim_sources_of(claims: Iterable[Claim], facts: SourceFacts) -> list[ClaimSources]:
    """Which Sources each of ``claims`` rests on, as its grounds say.

    **The one reader of a claim's Sources.** A ``quote`` ground names its
    Source, and an assertion ground names the Sources of the support spans of
    each row of its assertion ID: both are ``quoted``. Every other ground that
    names a part of the model reaches the Source that the part's excerpt
    quotes: that is ``cited``, less each Source already ``quoted``. An
    ``absent-element`` ground names no part, so it adds no Source. Each list
    keeps the order of first citation. The places of one ground are a set, so
    the rule reads them in sorted order, and each process gives one order.

    :func:`claim_sources` reads the facts from the typed graph. The load check
    of a Report reads them from the records, because the typed graph cannot
    serve the validity gate (ADR 0184).
    """
    found = []
    for claim in claims:
        quoted: dict[str, None] = {}
        cited: dict[str, None] = {}
        for ground in claim.grounds:
            if ground.kind == "quote":
                quoted[ground.source_label] = None
            if ground.kind in ASSERTION_GROUNDS:
                quoted.update(dict.fromkeys(facts.supported(ground.assertion)))
            for place in sorted(facts.places(ground)):
                cited.update(dict.fromkeys(facts.cited(place)))
        found.append(
            ClaimSources(
                claim_id=claim.id,
                quoted=list(quoted),
                cited=[label for label in cited if label not in quoted],
            )
        )
    return found


def claim_sources(claims: Iterable[Claim], graph: SystemGraph) -> list[ClaimSources]:
    """Which Sources each of ``claims`` rests on, by the rules of
    :func:`claim_sources_of`, from the typed graph of the job."""
    elements = frozenset(graph_elements(graph))

    def cited(place: str) -> Iterator[str]:
        if place in elements:
            yield from (label for label, _ in graph.citations(place) if label)

    def supported(assertion: str) -> Iterator[str]:
        for row in graph.observations(assertion):
            yield from (label for label, _ in row.support)

    return claim_sources_of(
        claims,
        SourceFacts(
            cited=cited,
            supported=supported,
            places=lambda ground: graph_ground_places(ground, graph),
        ),
    )


def sources_by_claim(
    block: FrameworkAnalysis, graph: SystemGraph
) -> dict[str, ClaimSources]:
    """The Sources of each claim of ``block``, by claim ID: the ones the
    block carries, or, for a block written before schema 4.2, the ones
    :func:`claim_sources` gives from ``graph``, the typed graph of the
    report."""
    found = block.claim_sources
    if found is None:
        found = claim_sources(block.all_claims(), graph)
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

#: The node types of a trust boundary and of a data flow.
_BOUNDARY: ElementPrefix = "boundary"
_FLOW: ElementPrefix = "flow"


@dataclass(frozen=True)
class _ReadFlow:
    """A data flow of a reading: the end pairs that the gate's pairing by
    name lets it be, the end pairs that its own Element IDs give, and its
    origin."""

    can_be: frozenset[_Ends]
    is_by_id: frozenset[_Ends]
    origin: ItemOrigin


def analyst_added(graph: SystemGraph, readings: Iterable[TypedDfd]) -> list[str]:
    """The ID of each element and data flow of ``graph``, the typed graph of
    the job, that the analyst added to one of ``readings``, the job's
    confirmed readings (story 16).

    The mark goes on an element where exactly one item of the readings
    carries its Element ID, from
    :func:`~katra.system_model.derive_element_id`, and that item
    has the origin ``added``. It goes on a data flow where exactly one data
    flow of the readings runs between the Element IDs of its two ends, in
    the pairs that :func:`~katra.validation.arrow_pairs` gives, and that
    flow has the origin ``added``. A reading's flow states no label, so its
    two ends are all of its flow identity that a reading holds.

    The mark reads each external entity, process and data store of a reading
    element's name, of any type, as :func:`~katra.validation.drawn_elements`
    reads them (:func:`~katra.validation.of_name`). So a read item
    of the type ``unknown``, or of another type, may be the element the
    graph holds. Such an item blocks the mark: an element gets none where a
    second item of the readings has its name, and a data flow gets none
    where a second flow of the readings can be it, or where its reading flow
    can be a second data flow of the graph. A missing mark is the safe
    error; a wrong mark is not. Code decides this, and no model.
    """
    held_of = of_name(graph_endpoint_nodes(graph), lambda node: node.label)
    origins: defaultdict[str, list[ItemOrigin]] = defaultdict(list)
    named: Counter[str] = Counter()
    flows: defaultdict[_Ends, list[_ReadFlow]] = defaultdict(list)
    for dfd in readings:
        held: dict[str, list[str]] = {}
        ids: dict[str, str | None] = {}
        for drawn in dfd.elements:
            held[drawn.name] = [node.id for node in held_of(drawn.name)]
            named.update(held[drawn.name])
            element_id = reading_element_id(
                READING_TYPE_CLASSES[drawn.type], drawn.name
            )
            ids[drawn.name] = element_id
            if element_id is not None:
                origins[element_id].append(drawn.origin)
        for boundary in dfd.trust_boundaries:
            boundary_id = reading_boundary_id(boundary.name)
            if boundary_id is not None:
                origins[boundary_id].append(boundary.origin)
        for flow in dfd.data_flows:
            arrow = READING_ARROWS[flow.direction]
            source, destination = flow.source.name, flow.destination.name
            can_be = {
                pair
                for a in held[source]
                for b in held[destination]
                for pair in arrow_pairs(arrow, a, b)
            }
            source_id, destination_id = ids[source], ids[destination]
            is_by_id = (
                set()
                if source_id is None or destination_id is None
                else arrow_pairs(arrow, source_id, destination_id)
            )
            read = _ReadFlow(frozenset(can_be), frozenset(is_by_id), flow.origin)
            for each in read.can_be:
                flows[each].append(read)
    graph_ends = Counter((flow.source, flow.destination) for flow in graph_flows(graph))

    def flow_added(flow: GraphFlow) -> bool:
        ends = (flow.source, flow.destination)
        found = flows.get(ends, [])
        if len(found) != 1 or found[0].origin != "added":
            return False
        read = found[0]
        return (
            ends in read.is_by_id and sum(graph_ends[pair] for pair in read.can_be) == 1
        )

    def element_added(node: Node) -> bool:
        blocked = node.type != _BOUNDARY and named[node.id] != 1
        return not blocked and origins.get(node.id) == ["added"]

    added_flows = {flow.id for flow in graph_flows(graph) if flow_added(flow)}
    return [
        node.id
        for node in graph_element_nodes(graph)
        if (node.id in added_flows if node.type == _FLOW else element_added(node))
    ]
