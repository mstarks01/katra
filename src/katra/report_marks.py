"""What a report shows beside a judgement that code cannot prove, and the
words of each mark.

Code refuses only what it can prove wrong: a fact that does not exist, or a
quote that its check does not find. Every other judgement that a model makes
and that code cannot prove keeps its place in the report, with a mark and
the evidence for the mark (ADR 0157). No mark here is a warning.

This module computes the Sources each claim rests on and the leads that its
lane agent says it answers, and writes the words of each mark once. The report
page and the Markdown and CSV exports read these words, so the three views of
one report say the same thing. The CSV export holds no lead.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from katra.assertions import QualifierKind
from katra.basis import UnbasedAttribute, UnbasedControl
from katra.candidates import CONDITIONAL_SCOPES, Candidate, generate_candidates
from katra.claims import (
    ASSERTION_GROUNDS,
    MAX_REFS_PER_PROPOSAL,
    AnsweredCandidate,
    Claim,
    ClaimSources,
    FrameworkAnalysis,
    UnresolvedCandidate,
    UnresolvedCandidateCause,
    UnverifiedGround,
)
from katra.evidence import graph_ground_places
from katra.frameworks import package_for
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
from katra.scopes import ScopeEvidence, ScopeReason
from katra.system_model import ElementPrefix
from katra.validation import (
    READING_ARROWS,
    arrow_pairs,
    of_name,
)

__all__ = [
    "ADDED_BY_ANALYST",
    "ANSWERED_HEADING",
    "ANSWERED_NOTE",
    "UNBASED_ATTRIBUTE",
    "UNBASED_CONTROL",
    "analyst_added",
    "answered_leads",
    "claim_sources",
    "dropped_candidate_lines",
    "first_claims",
    "open_elsewhere",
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


def claim_sources(claims: Iterable[Claim], graph: SystemGraph) -> list[ClaimSources]:
    """Which Sources each of ``claims`` rests on, as its grounds say, from the
    typed graph ``graph``.

    **The one reader of a claim's Sources.** A ``quote`` ground names its
    Source, and an assertion ground names the Sources of the support spans of
    each row of its assertion ID: both are ``quoted``. Every other ground that
    names an element reaches the Source that the excerpt of each citation of
    the element quotes: that is ``cited``, less each Source already
    ``quoted``. An ``absent-element`` ground names no element, so it adds no
    Source. Each list keeps the order of first citation. The places of one
    ground are a set (:func:`~katra.evidence.graph_ground_places`), so the
    rule reads them in sorted order, and each process gives one order.
    """
    elements = frozenset(graph_elements(graph))
    found = []
    for claim in claims:
        quoted: dict[str, None] = {}
        cited: dict[str, None] = {}
        for ground in claim.grounds:
            if ground.kind == "quote":
                quoted[ground.source_label] = None
            if ground.kind in ASSERTION_GROUNDS:
                for row in graph.observations(ground.assertion):
                    quoted.update(dict.fromkeys(label for label, _ in row.support))
            for place in sorted(graph_ground_places(ground, graph)):
                if place in elements:
                    cited.update(
                        dict.fromkeys(
                            label for label, _ in graph.citations(place) if label
                        )
                    )
        found.append(
            ClaimSources(
                claim_id=claim.id,
                quoted=list(quoted),
                cited=[label for label in cited if label not in quoted],
            )
        )
    return found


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


#: The heading over the questions that a finding answers, and the words that say
#: whose statement they are.
ANSWERED_HEADING = "Questions this finding answers, as the agent stated them"
ANSWERED_NOTE = (
    "The agent named these questions. The service did not check that any of them"
    " led to the finding. A question is not evidence."
)

#: What a lead says about the scopes of its facts, where they are not settled.
# partial: a lead with full evidence, or with no joined fact, has nothing open
_OPEN_SCOPES: Mapping[ScopeEvidence, str] = MappingProxyType(
    {
        "conditional": CONDITIONAL_SCOPES,
        "mixed": (
            "Some facts behind this question hold together. The others do so"
            " only if their scopes match, and nothing in the sources settles"
            " that."
        ),
    }
)

#: Why a comparison is open, by its reason.
# partial: only these two reasons leave a comparison open
_OPEN_REASONS: Mapping[ScopeReason, str] = MappingProxyType(
    {
        "scope-on-some-facts": "A fact names {one}, and another fact names none",
        "different-values": "The facts name {many} in different words",
    }
)

_SCOPE_NOUNS: Mapping[QualifierKind, tuple[str, str]] = MappingProxyType(
    {
        "principal": ("a principal", "principals"),
        "operation": ("an operation", "operations"),
        "resource": ("a resource", "resources"),
        "environment": ("an environment", "environments"),
        "condition": ("a condition", "conditions"),
    }
)

_DROPPED_CANDIDATE: Mapping[UnresolvedCandidateCause, str] = MappingProxyType(
    {
        "unknown": "The agent named a question that this service did not ask it",
        "other-target-batch": (
            "The agent named a question that another call of its lane read"
        ),
        "over-limit": (
            f"The agent named more than {MAX_REFS_PER_PROPOSAL} questions, and the"
            " service dropped each one past the limit. The first of them is"
        ),
    }
)


@dataclass(frozen=True)
class OpenLine:
    """One open comparison of a lead: why it is open, and its facts."""

    reason: str
    facts: tuple[str, ...]


@dataclass(frozen=True)
class LeadInWords:
    """One lead of a Candidate rule, in the words that a page shows."""

    question: str
    element_ids: tuple[str, ...]
    #: Why the scopes of its facts are not settled, or ``""`` where they are.
    scopes: str
    comparisons: tuple[OpenLine, ...]
    #: How many more comparisons are open, or ``""`` where none is.
    left_out: str


def answered_leads(
    block: FrameworkAnalysis, graph: SystemGraph
) -> dict[str, list[LeadInWords]]:
    """The leads that each claim of ``block`` answers, by claim ID, as its lane
    agent stated them (:class:`~katra.claims.AnsweredCandidate`).

    The rules of the package give each lead again from ``graph``, the typed
    graph of the report. A load refuses a block with a link whose rules are of
    another version or of no known version, so a lead has the facts and the
    scopes that the lane read. A block that states no link
    runs no rule, and the rules run once for a block. Claims that answer one
    lead share one :class:`LeadInWords`, and :func:`first_claims` says which
    claim shows its comparisons.
    """
    links = block.answered_candidates
    if not links:
        return {}
    package = package_for(block.framework)
    questions = {rule.rule_id: rule.question for rule in package.rules}
    fired = {
        (candidate.rule_id, candidate.element_ids): candidate
        for held in generate_candidates(graph, package.lanes, package.rules).values()
        for candidate in held.candidates
    }
    in_words: dict[tuple[str, tuple[str, ...]], LeadInWords] = {}
    found: dict[str, list[LeadInWords]] = {}
    for link in links:
        key = (link.rule_id, link.element_ids)
        if key not in in_words:
            question = questions.get(link.rule_id)
            in_words[key] = _answered_lead(link, question, fired.get(key))
        found.setdefault(link.claim_id, []).append(in_words[key])
    return found


def first_claims(
    answered: Mapping[str, Sequence[LeadInWords]],
) -> dict[LeadInWords, str]:
    """The first claim that answers each lead of ``answered``.

    The report page and the Markdown export write the comparisons of a lead
    under this claim only, and :func:`open_elsewhere` under each other one. So
    their text grows with the leads, and not with the links, whose count the
    agents control.
    """
    first: dict[LeadInWords, str] = {}
    for claim_id, found in answered.items():
        for lead in found:
            first.setdefault(lead, claim_id)
    return first


def open_elsewhere(claim_id: str) -> str:
    """The line that names the claim that shows the comparisons of a lead."""
    return f"{claim_id} shows what is open"


def _answered_lead(
    link: AnsweredCandidate, question: str | None, candidate: Candidate | None
) -> LeadInWords:
    """``link`` in words. Where the rules give no such lead, the line says so
    and names the rule, because the statement of the agent still stands."""
    if question is None or candidate is None:
        gone = f"The rules of this service do not give this question again ({link.rule_id})"
        return LeadInWords(gone, link.element_ids, "", (), "")
    return lead_in_words(question, candidate)


def lead_in_words(question: str, candidate: Candidate) -> LeadInWords:
    """``candidate`` in words, where ``question`` is the question of its rule.
    A lead that is not settled says so, with each open comparison of it."""
    if candidate.scope_evidence is None or candidate.scope_open is None:
        return LeadInWords(question, candidate.element_ids, "", (), "")
    comparisons = []
    for each in candidate.scope_open.comparisons:
        one, many = _SCOPE_NOUNS[each.kind]
        reason = _OPEN_REASONS[each.reason].format(one=one, many=many)
        comparisons.append(OpenLine(reason, each.facts))
    more = candidate.scope_open.left_out
    return LeadInWords(
        question,
        candidate.element_ids,
        _OPEN_SCOPES[candidate.scope_evidence],
        tuple(comparisons),
        f"{more} more open {'comparison' if more == 1 else 'comparisons'}"
        if more
        else "",
    )


def dropped_candidate_lines(block: FrameworkAnalysis) -> dict[str, list[str]]:
    """The mark of each question that a claim named and code dropped, by claim
    ID."""
    found: dict[str, list[str]] = {}
    for mark in block.unresolved_candidates:
        found.setdefault(mark.claim_id, []).append(_dropped_candidate_line(mark))
    return found


def _dropped_candidate_line(mark: UnresolvedCandidate) -> str:
    return f"{_DROPPED_CANDIDATE[mark.cause]}: {mark.reference}"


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
    carries its Element ID, which
    :func:`~katra.reading_origins.reading_element_id` gives, and that item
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
            element_id = reading_element_id(drawn.type, drawn.name)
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
