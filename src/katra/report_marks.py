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
from katra.validation import READING_ARROWS, READING_TYPE_CLASSES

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
    """A data flow of a reading, by the ends of each data flow of a model
    that it matches, and its origin."""

    ends: frozenset[_Ends]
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

    An element of the model matches each element and trust boundary of the
    readings whose Element ID is its ID. A data flow of the model matches
    each data flow of the readings between the elements of its two ends:
    in its direction for a ``one_way`` flow, and either way for the others,
    as the gate reads them (:data:`~katra.validation.READING_ARROWS`).
    A reading's flow states no label, so its two ends are all of its flow
    identity that a reading holds.

    The mark goes on where exactly one item of the readings matches, and
    that item has the origin ``added``. A reading's flow that matches two
    data flows of the model marks neither. A missing mark is the safe
    error; a wrong mark is not. Code decides this, and no model.
    """
    origins: defaultdict[str, list[Origin]] = defaultdict(list)
    flows: defaultdict[_Ends, list[_ReadFlow]] = defaultdict(list)
    for dfd in readings:
        ids = {
            element.name: _reading_id(READING_TYPE_CLASSES[element.type], element.name)
            for element in dfd.elements
        }
        for element in dfd.elements:
            element_id = ids[element.name]
            if element_id is not None:
                origins[element_id].append(element.origin)
        for boundary in dfd.trust_boundaries:
            boundary_id = _reading_id(TrustBoundary, boundary.name)
            if boundary_id is not None:
                origins[boundary_id].append(boundary.origin)
        for flow in dfd.data_flows:
            source, destination = ids[flow.source.name], ids[flow.destination.name]
            if source is None or destination is None:
                continue
            ends = {(source, destination)}
            if READING_ARROWS[flow.direction] != "forward":
                ends.add((destination, source))
            read = _ReadFlow(frozenset(ends), flow.origin)
            for each in read.ends:
                flows[each].append(read)
    model_ends = Counter((flow.source, flow.destination) for flow in model.data_flows)

    def flow_added(flow: DataFlow) -> bool:
        found = flows.get((flow.source, flow.destination), [])
        if len(found) != 1 or found[0].origin != "added":
            return False
        return sum(model_ends[each] for each in found[0].ends) == 1

    return [
        element.id
        for element in model.elements()
        if (
            flow_added(element)
            if isinstance(element, DataFlow)
            else origins.get(element.id) == ["added"]
        )
    ]
