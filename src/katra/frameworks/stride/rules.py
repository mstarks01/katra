"""STRIDE's deterministic candidate rules.

A **Candidate** is not a finding. It is a mechanically evaluated condition over
the validated System Model — "this flow crosses a trust boundary and its
``authentication`` is unverified" — handed to the lane agent as something to look
at. Whether it is a threat, and what the attacker achieves, is the agent's
judgement and stays there.

These rules are STRIDE's, which is why they live in STRIDE's package. A rule
decides which lane sees a lead, and a lane is a framework's own unit. The
machinery that fires a rule and groups the results is neutral, and stays in
:mod:`katra.candidates`. The retrieval tables that select a
**Reference Note** or a **Worked Case** key on the IDs below, and they are this
package's for the same reason.

There is a line this module does not cross: a candidate is never evidence. It
carries no severity, no attacker story and no claim that anything is wrong, and
it cannot become a
:class:`~katra.frameworks.stride.record.Threat`. Nothing downstream
of the prompt reads a candidate at all. What grounds a finding is still the
submitter's words, an ``unknown`` attribute, or a derived crossing. A rule's
whole contribution is attention.

The representation is deliberately small. It is a tuple of
:class:`~katra.candidates.Rule` values, each holding a rule ID, the
lane it belongs to, the question it puts to that agent, and a plain function
from the typed graph to matches. There is no rule DSL, no condition tree and no
engine, because the thing a maintainer needs to do most often is read one rule and
decide whether it is right, and a table of plain functions is the
representation that makes that cheapest. Adding a rule means writing a function
and appending to :data:`RULES`. A rule that reads an assertion predicate is also
named against it in :data:`PREDICATE_READERS`.

Each rule reads the typed graph (:mod:`katra.graph_api`) only, and never the
System Model or the assertion catalog. So the graph gives one interpretation of
each fact, and a rule cannot apply a second one.

Rules fire on structure, never on prose. The reading of an attribute comes
from the typed graph, which reads the state of a control or the leading token
of text and nothing else, so no rule here is a natural-language classifier
wearing a rule's clothes. A rule that needed to understand what
``"company SSO"`` implies is a rule that belongs in the lane skill text instead.

Two rules may fire on one attribute from different lanes, and that is correct.
An unverified ``authentication`` on a boundary-crossing flow is a spoofing
question and an attribution question, and the two agents answer differently.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from itertools import islice
from types import MappingProxyType
from typing import NamedTuple, get_args

from katra import graph_api
from katra.analysis import sensitive_assets, zone_facts
from katra.assertions import ABSENT, PredicateName
from katra.candidates import Fact, Match, Rule, clip_fact, with_rule_tables
from katra.frameworks import NoRule, PredicateReader
from katra.frameworks.stride.record import StrideCategory
from katra.graph_api import AttributeValue, Crossing, Relationship, SystemGraph
from katra.model_size import MAX_ELEMENTS
from katra.system_model import BoundaryKind, ElementPrefix

__all__ = [
    "ENTERED_ZONE_KINDS",
    "LEFT_ZONE_KINDS",
    "MAX_PATH_LEADS",
    "PREDICATE_READERS",
    "RULES",
    "SHARED_DEPENDENCY_MIN",
]

# A shared dependency is an element two or more distinct elements flow into.
# Two rather than three: on the small models this service sees, the second
# dependent is already the point — one queue behind two producers is a
# chokepoint, and the agent decides whether it matters.
SHARED_DEPENDENCY_MIN = 2

# The zone kinds a crossing *enters* to be a privilege transition rather than a
# network hop. ``network`` and ``other`` are excluded: every boundary crossing
# is already surfaced to every agent, and a rule that fires on all of them adds
# no attention anywhere.
ENTERED_ZONE_KINDS: frozenset[BoundaryKind] = frozenset({"privilege", "tenant"})

# The zone kind a crossing *leaves* to be one as well, and the asymmetry is the
# point. Entering a ``privilege`` zone is the transition and leaving it is not:
# the authority is on the inside. A ``tenant`` zone separates parties rather
# than authority levels, so both directions cross something — inward hands
# authority to a party we do not control, and outward is a party we do not
# control reaching a zone we do. That second direction is the multi-tenancy
# escape, and reading only the destination makes it invisible.
LEFT_ZONE_KINDS: frozenset[BoundaryKind] = frozenset({"tenant"})

#: The most leads that each through-path rule gives for one model. A model
#: holds at most :data:`~katra.model_size.MAX_ELEMENTS` items, so a rule that
#: reads each element or each flow once gives no more. The pairs of zones
#: that one element joins can give about nine times more, which only a
#: model with dozens of zones at one element reaches.
MAX_PATH_LEADS = MAX_ELEMENTS

_clip = clip_fact

#: The node type of each of the five element types.
_ELEMENT_TYPES: tuple[ElementPrefix, ...] = get_args(ElementPrefix)


class _Flow(NamedTuple):
    """One Data Flow of the typed graph: its Element ID and its two ends."""

    id: str
    source: str
    destination: str


def _flows(graph: SystemGraph) -> tuple[_Flow, ...]:
    """Each Data Flow, in model order."""
    return tuple(
        _flow(found) for found in graph.relationships() if found.type == "data-flow"
    )


def _flow(found: Relationship) -> _Flow:
    source, destination = (end.node for end in found.ends)
    if source is None or destination is None:
        raise ValueError(f"the data flow {found.id!r} has an end with no node")
    return _Flow(found.id, source, destination)


def _inbound(graph: SystemGraph, element_id: str) -> tuple[_Flow, ...]:
    """Each Data Flow into ``element_id``, in model order."""
    return tuple(flow for flow in _flows(graph) if flow.destination == element_id)


def _nodes(graph: SystemGraph, node_type: str) -> tuple[str, ...]:
    """The ID of each node of ``node_type``, in the order of the graph."""
    return tuple(node.id for node in graph.nodes() if node.type == node_type)


def _elements(graph: SystemGraph) -> tuple[str, ...]:
    """The Element ID of each element, in model order."""
    return tuple(node.id for node in graph.nodes() if node.type in _ELEMENT_TYPES)


def _crossings(graph: SystemGraph) -> dict[str, Crossing]:
    """Each Boundary Crossing, by the ID of its Data Flow."""
    return {crossing.flow_id: crossing for crossing in graph.crossings()}


def _crossing_facts(crossing: Crossing) -> dict[str, str | bool]:
    """What every rule keyed on a crossing says about it
    (:func:`~katra.analysis.zone_facts`)."""
    return zone_facts(
        crossing.source_zone,
        crossing.destination_zone,
        source_assumed=crossing.source_assumed,
        destination_assumed=crossing.destination_assumed,
        decided=crossing.decided,
    )


def _verified(control: AttributeValue) -> bool:
    """Whether a control reads ``stated``. A control that is unverified or
    stated absent is a lead: both mean that the model carries no verified
    control, and the facts tell the two apart."""
    return control.reading == "stated"


def _auth_facts(authentication: AttributeValue) -> dict[str, Fact]:
    """What a lead on a flow says about its ``authentication``."""
    return {
        "authentication": _clip(authentication.value),
        "authentication_state": authentication.reading,
    }


def _exposed_processes(graph: SystemGraph) -> tuple[str, ...]:
    """Each process whose ``exposure`` is ``internet-facing``, in model order.

    ``unknown`` exposure is a question and not a lead, so it is not here.
    """
    return tuple(
        process
        for process in _nodes(graph, "process")
        if graph.attribute(process, "exposure").value == "internet-facing"
    )


# --- Spoofing ---------------------------------------------------------------


def _unverified_boundary_auth(graph: SystemGraph) -> Iterator[Match]:
    crossings = _crossings(graph)
    for flow in _flows(graph):
        authentication = graph.attribute(flow.id, "authentication")
        if flow.id not in crossings or _verified(authentication):
            continue
        yield (
            (flow.id, flow.source, flow.destination),
            {
                **_auth_facts(authentication),
                **_crossing_facts(crossings[flow.id]),
            },
        )


def _unverified_external_caller(graph: SystemGraph) -> Iterator[Match]:
    external = {
        entity
        for entity in _nodes(graph, "entity")
        if graph.attribute(entity, "kind").value == "external-system"
    }
    for flow in _flows(graph):
        authentication = graph.attribute(flow.id, "authentication")
        if flow.source not in external or _verified(authentication):
            continue
        yield (
            (flow.id, flow.source),
            {**_auth_facts(authentication), "source_kind": "external-system"},
        )


def _second_factor_stated_absent(graph: SystemGraph) -> Iterator[Match]:
    """A flow the sources say needs no second factor.

    **The first rule here that reads the catalog, and it has to.**
    ``mfa-requirement`` projects into no graph attribute, so the fact reaches a
    reader as a row or not at all: a flow whose ``authentication`` reads
    ``"session cookie"`` is a stated control on every graph reading of it, and
    that the submitter also said there is no second factor is nowhere in the
    model. That is the substitution #926 was opened for — an explicit lack of
    MFA becoming a control — and it is a spoofing lead rather than a report of
    a contradiction, because the two facts agree: there is one factor.

    It asks the typed graph for the settled observations of the fact
    (:meth:`~katra.graph_api.FactGroup.holding`) rather than walking the rows,
    so which rows count is ``settled``'s rule and not a second one here.
    An absence is a positive claim about the world, so ``basis`` rides in the
    facts: what the source stated and what this service inferred are different
    leads, and the agent sees which it has.

    **A row about a principal reaches the flows that principal originates.**
    ``mfa-requirement`` takes a principal as well as an interaction, and over
    15 archived proposal/graph pairs 15 of 18 rows sat on the principal
    ``shopper accounts`` against 3 on a flow. A candidate names elements, so
    such a row reaches a flow only through a settled ``represented-by``: which
    element the principal *is*, which the sources must state rather than this
    service infer. The lead then lands on every flow out of
    that element, because that is where a single factor is presented.
    """
    for flow in _flows(graph):
        stated_on = graph.facts(flow.id, "mfa-requirement").holding(ABSENT)
        held = stated_on or _principal_absence(graph, flow.source)
        if not held:
            continue
        yield (
            (flow.id, flow.source, flow.destination),
            {
                **_auth_facts(graph.attribute(flow.id, "authentication")),
                "second_factor": ABSENT,
                "second_factor_basis": held[0].basis,
                "second_factor_subject": "interaction" if stated_on else "principal",
            },
        )


def _principals_of(graph: SystemGraph, element_id: str) -> tuple[str, ...]:
    """The principals the sources say this element stands for.

    The identification is read from the catalog and never guessed here: a
    principal reaches an element only through a settled ``represented-by``,
    whose own gate rule refuses a basis this service inferred. So a wrong lead
    needs a source that states the wrong thing, rather than a rule that decided
    two names looked alike. Every rule that places a fact about a principal
    asks this. It reads each subject of the catalog once, at most
    ``MAX_SUBJECTS``, and a rule asks it once for each flow.
    """
    return tuple(
        principal
        for principal in _nodes(graph, "principal")
        if element_id
        in {entry.value for entry in graph.facts(principal, "represented-by").settled}
    )


def _principal_absence(
    graph: SystemGraph, element_id: str
) -> tuple[graph_api.Observation, ...]:
    """Rows saying a principal this element stands for needs no second factor."""
    return tuple(
        row
        for principal in _principals_of(graph, element_id)
        for row in graph.facts(principal, "mfa-requirement").holding(ABSENT)
    )


def _presented_on(graph: SystemGraph, flow: _Flow) -> frozenset[str]:
    """The credentials the sources say this flow presents.

    Read from ``credential-presented`` on the flow itself, and on each
    principal its source element stands for, because a principal presents its
    credential on every flow it originates. The second path is the one the
    sources usually take: they say who holds a key more often than which call
    carries it.
    """
    subjects = (flow.id, *_principals_of(graph, flow.source))
    return frozenset(
        entry.value
        for subject in subjects
        for entry in graph.facts(subject, "credential-presented").settled
    )


def _credential_rows(
    graph: SystemGraph, weak: tuple[tuple[str, str], ...]
) -> Iterator[tuple[_Flow, tuple[graph_api.Observation, ...]]]:
    """Each flow that presents a credential, with the rows that hold ``weak``.

    ``weak`` pairs a credential predicate with the value that makes it a lead.
    A flow that presents no such credential is not yielded.
    """
    for flow in _flows(graph):
        rows = tuple(
            row
            for credential in sorted(_presented_on(graph, flow))
            for predicate, value in weak
            for row in graph.facts(credential, predicate).holding(value)
        )
        if rows:
            yield flow, rows


def _stated(rows: tuple[graph_api.Observation, ...]) -> dict[str, Fact]:
    """What a lead from catalog rows tells the agent: each fact and its basis."""
    return {
        "stated": _clip(
            "; ".join(f"{row.subject} {row.predicate} {row.value}" for row in rows)
        ),
        "basis": ", ".join(sorted({row.basis for row in rows})),
    }


def _stated_on_flow(predicate: str) -> Callable[[SystemGraph], Iterator[Match]]:
    """A rule that fires where the sources say a flow lacks ``predicate``'s check.

    For the verification predicates, whose subject is the interaction itself,
    so the lead lands on the flow and both its endpoints with no
    identification to read. Only a stated absence fires: silence about a check
    is an ``unknown`` row, which is a question and not a lead.
    """

    def find(graph: SystemGraph) -> Iterator[Match]:
        for flow in _flows(graph):
            rows = graph.facts(flow.id, predicate).holding(ABSENT)
            if rows:
                yield (flow.id, flow.source, flow.destination), _stated(rows)

    return find


#: The credential facts that keep a credential valid after it leaks.
_STAYS_VALID = (
    ("credential-rotation", "not-rotated"),
    ("credential-expiry", "does-not-expire"),
    ("credential-revocation", ABSENT),
)


def _standing_credential(graph: SystemGraph) -> Iterator[Match]:
    """A flow that presents a credential the sources say stays valid."""
    for flow, rows in _credential_rows(graph, _STAYS_VALID):
        yield (flow.id, flow.source, flow.destination), _stated(rows)


# --- Tampering --------------------------------------------------------------


def _unprotected_transit_crossing(graph: SystemGraph) -> Iterator[Match]:
    crossings = _crossings(graph)
    for flow in _flows(graph):
        encryption = graph.attribute(flow.id, "encryption_in_transit")
        if flow.id not in crossings or _verified(encryption):
            continue
        yield (
            (flow.id, flow.source, flow.destination),
            {
                "encryption_in_transit": _clip(encryption.value),
                "encryption_state": encryption.reading,
                "protocol": _clip(graph.attribute(flow.id, "protocol").value),
                **_crossing_facts(crossings[flow.id]),
            },
        )


def _unverified_write_to_store(graph: SystemGraph) -> Iterator[Match]:
    """A store an unverified caller may write, by the flow's own ``operations``.

    A :class:`~katra.system_model.DataFlow`'s direction is who
    initiates, so by direction alone a service that only *reads* a database
    looks exactly like one that writes it — and the lead would tell an agent a
    read-only path can be tampered with. ``operations`` is the field that
    separates them, and a flow stating ``read`` is skipped.

    ``unknown`` still fires, and that is the point of raising a lead rather than
    a finding: nobody said what the connection carries, so a write cannot be
    ruled out. The facts carry the value, so the agent argues from what the
    model says rather than from the rule's name.

    **This deliberately loses three corpus triggers, one of them a must-find,
    and the losses name the next rule rather than argue against this one.** All
    three are the same shape: a store the model shows only being *read* — case
    02's device registry, case 03's Airflow metadata database, case 04's feature
    store — where the reference is about an attacker writing it over a path
    nobody drew. Reading a read as a write would credit the lead by accident,
    for a fact this rule cannot see.

    What those references actually rest on is that the store is unauthenticated
    *at all*, so anyone who reaches the network writes it. That is authority
    rather than operations, the model carries no field for it, and inventing one
    here would be the same mistake in the other direction. It is the next
    structured fact, in the order #671 finding 11 asks for: facts first, then
    the rules that read them.
    """
    stores = set(_nodes(graph, "store"))
    for flow in _flows(graph):
        authentication = graph.attribute(flow.id, "authentication")
        if flow.destination not in stores or _verified(authentication):
            continue
        operations = graph.attribute(flow.id, "operations").value
        if operations == "read":
            continue
        yield (
            (flow.id, flow.destination),
            {
                **_auth_facts(authentication),
                "operations": operations,
                "data_classification": _clip(
                    graph.attribute(flow.destination, "data_classification").value
                ),
            },
        )


# --- Repudiation ------------------------------------------------------------


def _unattributable_action(graph: SystemGraph) -> Iterator[Match]:
    """Unverified callers writing into an element that holds a graded asset."""
    for flow in _flows(graph):
        authentication = graph.attribute(flow.id, "authentication")
        if _verified(authentication):
            continue
        assets = sensitive_assets(graph.assets(flow.destination))
        if not assets:
            continue
        yield (
            (flow.id, flow.destination),
            {**_auth_facts(authentication), "destination_assets": ", ".join(assets)},
        )


def _shared_credential(graph: SystemGraph) -> Iterator[Match]:
    """A flow that presents a credential the sources say more than one holds."""
    for flow, rows in _credential_rows(graph, (("credential-sharing", "shared"),)):
        yield (flow.id, flow.source, flow.destination), _stated(rows)


def _record_names_intermediary(graph: SystemGraph) -> Iterator[Match]:
    """A component whose records the sources say name no principal who acted.

    ``intermediary`` means a record names only the component that passed the
    request on, and ``absent`` that no record is kept. The lead covers the
    component and every flow into it, because the principal the record loses
    is at the far end of one of those flows.
    """
    for element in _elements(graph):
        rows = tuple(
            row
            for value in ("intermediary", ABSENT)
            for row in graph.facts(element, "record-attribution").holding(value)
        )
        if rows:
            writers = tuple(flow.id for flow in _inbound(graph, element))
            yield (element, *writers), _stated(rows)


# --- Information disclosure -------------------------------------------------


def _unprotected_sensitive_transit(graph: SystemGraph) -> Iterator[Match]:
    """An unprotected flow whose own tags, or whose endpoints', name an asset.

    **The flow's own ``assets`` are read first, because they are the closest
    statement of what the channel carries.** Reading only the endpoints made the
    rule miss a graded flow between two ungraded elements: case 02's telemetry
    publish tags ``pii`` while the node and the gateway tag nothing, and its
    ``must-find`` disclosure reference drew no lead at all. An endpoint's tags
    stay in the union — a store holding ``financial`` says what a flow reaching
    it moves, and a submitter who tags the store and not the flow has still said
    it.
    """
    for flow in _flows(graph):
        encryption = graph.attribute(flow.id, "encryption_in_transit")
        if _verified(encryption):
            continue
        carriers = (flow.id, flow.source, flow.destination)
        assets = sorted(
            {
                asset
                for carrier in carriers
                for asset in sensitive_assets(graph.assets(carrier))
            }
        )
        if not assets:
            continue
        yield (
            (flow.id, flow.source, flow.destination),
            {
                "encryption_in_transit": _clip(encryption.value),
                "encryption_state": encryption.reading,
                # Named for the union it holds: a fact key that says where a
                # value came from has to keep saying it.
                "assets_in_transit": ", ".join(assets),
            },
        )


def _store_at_rest_unverified(graph: SystemGraph) -> Iterator[Match]:
    for store in _nodes(graph, "store"):
        encryption = graph.attribute(store, "encryption_at_rest")
        if _verified(encryption):
            continue
        yield (
            (store,),
            {
                "encryption_at_rest": _clip(encryption.value),
                "encryption_state": encryption.reading,
                "data_classification": _clip(
                    graph.attribute(store, "data_classification").value
                ),
                "assets": ", ".join(graph.assets(store)),
            },
        )


#: The operations that prove a caller reads a store.
_READS = frozenset({"read", "read-write"})


def _store_readers(graph: SystemGraph) -> Iterator[Match]:
    """A store holding a graded asset, with every element that reads it.

    **The access path, beside the storage layer.** The at-rest rule asks who
    reaches the storage beneath the application, and on its own it pointed
    every lane at a raw copy: in QA-2026-09-26-01 all 16 drafts at four
    references that name a read grant or a compromised reader read a storage
    copy instead, with or without the completeness instruction. This rule names
    the readers, so the lane can ask what one of them, or a grant like theirs,
    exposes.

    **A caller's status comes from all of its flows into the store.** A
    caller with one flow stating ``read`` or ``read-write`` is a reader, and
    the fact ``readers`` names it. A caller whose flows state ``unknown`` and
    never a read may or may not read, so ``callers_of_unknown_operation``
    names it and the question asks the lane to settle the operation first. A
    caller that only writes supplies no lead, for the reason
    :func:`_unverified_write_to_store` skips a read. Each caller appears once,
    at the strongest status its flows support (#2105).
    """
    for store in _nodes(graph, "store"):
        assets = sensitive_assets(graph.assets(store))
        if not assets:
            continue
        operations: dict[str, set[str]] = {}
        for flow in _inbound(graph, store):
            stated = graph.attribute(flow.id, "operations").value
            operations.setdefault(flow.source, set()).add(stated)
        readers = sorted(
            caller for caller, stated in operations.items() if stated & _READS
        )
        unknown = sorted(
            caller
            for caller, stated in operations.items()
            if "unknown" in stated and not stated & _READS
        )
        if not readers and not unknown:
            continue
        facts: dict[str, Fact] = {}
        if readers:
            facts["readers"] = _clip(", ".join(readers))
        if unknown:
            facts["callers_of_unknown_operation"] = _clip(", ".join(unknown))
        facts["assets"] = ", ".join(assets)
        yield (store, *readers, *unknown), facts


# --- Denial of service ------------------------------------------------------


def _internet_exposed_process(graph: SystemGraph) -> Iterator[Match]:
    for process in _exposed_processes(graph):
        yield (
            (process,),
            {
                "exposure": "internet-facing",
                "inbound_flows": len(_inbound(graph, process)),
                "reachable_elements": len(graph.reachable_from(process)),
            },
        )


def _shared_dependency(graph: SystemGraph) -> Iterator[Match]:
    """Elements several distinct callers flow into: one stall stalls them all.

    Convergence is arithmetic over the graph, and it is the whole trigger. The
    ``availability-critical`` tag names the same idea and a model guesses it:
    over the thirteen corpus models this rule fires on 20 elements, a
    consequence tag sits on 12, and the two agree about 3 (#877). So the facts
    carry the count, and ``assets`` reports the element's tags through
    :func:`~katra.analysis.comparable_asset_tags`, which the
    extraction scorer reads too. Every shipped tag names what the element
    holds (#877); what stops here is a guess being handed to the agent as a
    lead.
    """
    for element in _elements(graph):
        flows = _inbound(graph, element)
        callers = {flow.source for flow in flows}
        if len(callers) < SHARED_DEPENDENCY_MIN:
            continue
        yield (
            (element, *sorted(callers)),
            {
                "inbound_flows": len(flows),
                "distinct_callers": len(callers),
                "assets": ", ".join(graph.assets(element)),
            },
        )


# --- Elevation of privilege -------------------------------------------------


def _privilege_zone_crossing(graph: SystemGraph) -> Iterator[Match]:
    """Crossings that change authority, and which way the flow runs.

    One candidate per crossing at most. A flow leaving one tenant zone for
    another qualifies twice over, and the destination is the end that decides
    it — the facts carry both zones' kinds either way, so the agent loses
    nothing that a second candidate would have told it.
    """
    kinds = {
        zone: graph.attribute(zone, "kind").value for zone in _nodes(graph, "boundary")
    }
    for crossing in graph.crossings():
        # This rule fires on what the zones *are*, so it reads the kind of the
        # zone it names. A flow into a privilege or tenant zone fires on that
        # zone's kind, also where no source places the other endpoint: the
        # crossing stays undecided in the facts, so the lead confers
        # eligibility for analysis and no transition (ADR 0039 rule 4, ADR
        # 0128). A flow out of a tenant zone fires only on a decided crossing,
        # because an unplaced destination may sit in the same zone.
        source_kind = kinds.get(crossing.source_zone, "")
        destination_kind = kinds.get(crossing.destination_zone, "")
        if destination_kind in ENTERED_ZONE_KINDS:
            zone, direction = crossing.destination_zone, "into"
        elif crossing.decided and source_kind in LEFT_ZONE_KINDS:
            zone, direction = crossing.source_zone, "out-of"
        else:
            continue
        yield (
            (crossing.flow_id, zone),
            {
                "direction": direction,
                "zone": zone,
                "zone_kind": kinds[zone],
                "source_zone_kind": source_kind,
                "destination_zone_kind": destination_kind,
                **_auth_facts(graph.attribute(crossing.flow_id, "authentication")),
                **_crossing_facts(crossing),
            },
        )


def _inbound_from_exposed_process(graph: SystemGraph) -> Iterator[Match]:
    """What an internet-facing process can command in another zone.

    The structural half of a foothold: whoever holds the exposed process holds
    every authority it exercises across a boundary. The rule states the reach;
    whether the authority is excessive is the agent's call.
    """
    exposed = set(_exposed_processes(graph))
    crossings = _crossings(graph)
    for flow in _flows(graph):
        if flow.source not in exposed or flow.id not in crossings:
            continue
        yield (
            (flow.id, flow.source, flow.destination),
            {
                "source_exposure": "internet-facing",
                **_auth_facts(graph.attribute(flow.id, "authentication")),
                **_crossing_facts(crossings[flow.id]),
            },
        )


# --- Through paths ----------------------------------------------------------


class _PathLane(NamedTuple):
    """One lane's row of :data:`_PATH_LANES`: the end of its question, its
    effect sentence and the predicates that inform its finding."""

    ask: str
    effect: str
    predicates: frozenset[PredicateName]


#: The lanes that get a lead for each through path. Each threat of these
#: lanes can land on a path through an element in no trust boundary: a
#: caller that the far side takes for another, data that the element on the
#: path changes or reads, and a record that names only the element. The
#: elevation-of-privilege lane is not one of them, because a path gives a
#: caller reach, and reach alone is not a higher privilege (#2638). The
#: package gate holds each lane to the lanes of STRIDE, and
#: :func:`~katra.candidates.with_rule_tables` holds each rule to its rows.
_PATH_LANES: Mapping[StrideCategory, _PathLane] = MappingProxyType(
    {
        "spoofing": _PathLane(
            ask=(
                "as whom does the receiver in `to_zone` treat a caller in"
                " `from_zone`, and what checks who is calling?"
            ),
            effect=(
                "Informs whether the analysis reports that a caller through this"
                " element can pose as another party."
            ),
            predicates=frozenset(
                {
                    "network-membership",
                    "reachability-named-callers",
                    "provenance-sender",
                }
            ),
        ),
        "tampering": _PathLane(
            ask=(
                "what can this element, or a caller in `from_zone`, change on"
                " the way, and what in `to_zone` acts on the changed data?"
            ),
            effect=(
                "Informs whether the analysis reports that a party on the path"
                " through this element can change what it carries."
            ),
            predicates=frozenset({"network-membership", "provenance-integrity"}),
        ),
        "repudiation": _PathLane(
            ask=(
                "does the record in `to_zone` name the caller in `from_zone`, or"
                " only this element?"
            ),
            effect=(
                "Informs whether the analysis reports records that name only this"
                " element and not the caller behind it."
            ),
            predicates=frozenset({"network-membership", "record-attribution"}),
        ),
        "information-disclosure": _PathLane(
            ask=(
                "what in `to_zone` can a caller in `from_zone` read, and what can"
                " this element read on the way?"
            ),
            effect=(
                "Informs whether the analysis reports what a caller, or this"
                " element, can read on the path through it."
            ),
            predicates=frozenset({"network-membership", "reachability-named-callers"}),
        ),
    }
)

_PATH_QUESTION = (
    "This element is in no trust boundary. A flow comes in to it from"
    " `from_zone`, and a flow goes out of it to `to_zone`. If it passes"
    " requests from one zone to the other, "
)


def _path_rule_id(lane: str) -> str:
    return f"{lane}-path-through-unplaced-element"


def _path_through_unplaced_element(graph: SystemGraph) -> Iterator[Match]:
    """A path through an element in no trust boundary, from one placed zone
    to another.

    No crossing names this path: each of its two flows has one unplaced end,
    so each crossing is undecidable. The facts name the two placed zones and
    the element between them, and ``crossing_decided`` is False, so the lead
    confers eligibility for analysis and no transition (ADR 0039 rule 4).

    The pairs of zones grow as the square of the zones that one element
    joins, so each rule of :data:`_PATH_LANES` gives at most
    :data:`MAX_PATH_LEADS` leads.
    """
    for path in islice(graph.through_paths(), MAX_PATH_LEADS):
        into, out = path.in_crossing, path.out_crossing
        yield (
            (into.flow_id, path.through, out.flow_id),
            {
                "from_zone": path.from_zone,
                "to_zone": path.to_zone,
                "through": path.through,
                "in_flow": into.flow_id,
                "out_flow": out.flow_id,
                "from_zone_assumed": into.source_assumed,
                "to_zone_assumed": out.destination_assumed,
                "crossing_decided": into.decided and out.decided,
            },
        )


_RULES: tuple[Rule, ...] = (
    Rule(
        rule_id="spoofing-unverified-boundary-auth",
        lane="spoofing",
        question=(
            "This flow crosses a trust boundary and states no verified caller"
            " identity. Who in the source zone can originate it, and as whom"
            " would the destination treat them?"
        ),
        find_on_graph=_unverified_boundary_auth,
    ),
    Rule(
        rule_id="spoofing-unverified-external-caller",
        lane="spoofing",
        question=(
            "An external system originates this flow and its authentication is"
            " unverified. Can anyone who learns the endpoint impersonate that"
            " party, and what does the receiver do with the events?"
        ),
        find_on_graph=_unverified_external_caller,
    ),
    Rule(
        rule_id="spoofing-second-factor-stated-absent",
        lane="spoofing",
        question=(
            "The sources say this interaction needs no second factor, and the"
            " graph shows the one it does use. What can an attacker who holds"
            " that single factor do, and what would a second one have stopped?"
        ),
        find_on_graph=_second_factor_stated_absent,
    ),
    Rule(
        rule_id="spoofing-origin-stated-unverified",
        lane="spoofing",
        question=(
            "The sources say the receiver of this flow does not check who"
            " supplied what it takes. Who else can supply it, and as whose"
            " does the receiver then treat what arrives?"
        ),
        find_on_graph=_stated_on_flow("origin-verification"),
    ),
    Rule(
        rule_id="spoofing-standing-credential",
        lane="spoofing",
        question=(
            "The sources say a credential this flow presents stays valid: it"
            " is not rotated, does not expire, or cannot be withdrawn. Who"
            " could come to hold it, and for how long could they act as its"
            " owner?"
        ),
        find_on_graph=_standing_credential,
    ),
    Rule(
        rule_id="tampering-unprotected-transit-crossing",
        lane="tampering",
        question=(
            "This flow crosses a trust boundary with no verified transport"
            " protection. What could an on-path attacker alter in it, and what"
            " acts on the altered data?"
        ),
        find_on_graph=_unprotected_transit_crossing,
    ),
    Rule(
        rule_id="tampering-unverified-write-to-store",
        lane="tampering",
        question=(
            "This flow may write into a data store without a verified caller"
            " identity — read `operations` for what the model says it carries,"
            " and treat `unknown` as a question rather than as a write. What"
            " can be written, and what downstream reader trusts what it finds"
            " there?"
        ),
        find_on_graph=_unverified_write_to_store,
    ),
    Rule(
        rule_id="tampering-signature-stated-unverified",
        lane="tampering",
        question=(
            "The sources say the receiver of this flow does not check who"
            " signed what it takes. Who can substitute or alter it before it"
            " arrives, and what runs or trusts it afterwards?"
        ),
        find_on_graph=_stated_on_flow("signature-verification"),
    ),
    Rule(
        rule_id="tampering-content-stated-unvalidated",
        lane="tampering",
        question=(
            "The sources say the receiver of this flow does not check the"
            " contents of what it takes, beyond their format. Who can put"
            " well-formed but false values into it, and what acts on them?"
        ),
        find_on_graph=_stated_on_flow("content-validation"),
    ),
    Rule(
        rule_id="repudiation-unattributable-action",
        lane="repudiation",
        question=(
            "An unverified caller acts on an element holding a graded asset."
            " What record names the actor, and would it survive a dispute?"
        ),
        find_on_graph=_unattributable_action,
    ),
    Rule(
        rule_id="repudiation-shared-credential",
        lane="repudiation",
        question=(
            "The sources say more than one principal holds a credential this"
            " flow presents. Could the record name which holder acted, and"
            " who could deny an action taken with it?"
        ),
        find_on_graph=_shared_credential,
    ),
    Rule(
        rule_id="repudiation-record-names-intermediary",
        lane="repudiation",
        question=(
            "The sources say this component's records name only the component"
            " that passed a request on, or keep none. Which principal could"
            " deny an action here, and what else would contradict them?"
        ),
        find_on_graph=_record_names_intermediary,
    ),
    Rule(
        rule_id="information-disclosure-unprotected-sensitive-transit",
        lane="information-disclosure",
        question=(
            "This flow has no verified transport protection and an endpoint"
            " holds a graded asset. Who can observe the channel, and what"
            " exactly would they read?"
        ),
        find_on_graph=_unprotected_sensitive_transit,
    ),
    Rule(
        rule_id="information-disclosure-destination-stated-unverified",
        lane="information-disclosure",
        question=(
            "The sources say the sender of this flow does not check that it"
            " reaches the right place. Who could receive it instead, and what"
            " would they read?"
        ),
        find_on_graph=_stated_on_flow("destination-verification"),
    ),
    Rule(
        rule_id="information-disclosure-store-at-rest-unverified",
        lane="information-disclosure",
        question=(
            "This store states no verified protection at rest. Who reaches the"
            " storage layer beneath the application, and what is in it?"
        ),
        find_on_graph=_store_at_rest_unverified,
    ),
    Rule(
        rule_id="information-disclosure-store-readers",
        lane="information-disclosure",
        question=(
            "Each element under `readers` reads this store through access it"
            " already holds. Each element under `callers_of_unknown_operation`"
            " sends this store a flow whose operation the sources do not state,"
            " so it is a reader only if that flow reads. Who else holds a grant"
            " like a reader's, and what does compromising one of them expose?"
        ),
        find_on_graph=_store_readers,
    ),
    Rule(
        rule_id="denial-of-service-internet-exposed-process",
        lane="denial-of-service",
        question=(
            "This process is reachable from the internet. What does an"
            " unauthenticated request cost it, and what else stalls when it"
            " saturates?"
        ),
        find_on_graph=_internet_exposed_process,
    ),
    Rule(
        rule_id="denial-of-service-shared-dependency",
        lane="denial-of-service",
        question=(
            "Several callers depend on this element. If it slows or stops,"
            " which of them fail, and does anything shed load or degrade?"
        ),
        find_on_graph=_shared_dependency,
    ),
    Rule(
        rule_id="elevation-of-privilege-privilege-zone-crossing",
        lane="elevation-of-privilege",
        question=(
            "This flow crosses a privilege or tenant boundary; `direction`"
            " says whether it runs into the named zone or out of it. Going"
            " in, what enforces the transition and what would the caller"
            " command if nothing did? Coming out of a tenant zone, what does"
            " a party we do not control reach on our side?"
        ),
        find_on_graph=_privilege_zone_crossing,
    ),
    Rule(
        rule_id="elevation-of-privilege-inbound-from-exposed-process",
        lane="elevation-of-privilege",
        question=(
            "An internet-facing process exercises authority across a boundary."
            " What does whoever compromises it inherit, and is that authority"
            " wider than the process's own job?"
        ),
        find_on_graph=_inbound_from_exposed_process,
    ),
    *(
        Rule(
            rule_id=_path_rule_id(lane),
            lane=lane,
            question=_PATH_QUESTION + row.ask,
            find_on_graph=_path_through_unplaced_element,
        )
        for lane, row in _PATH_LANES.items()
    ),
)


#: What an answer about a fact each rule reads informs, as the early list shows
#: it to the owner.
EFFECTS: Mapping[str, str] = MappingProxyType(
    {
        "spoofing-unverified-boundary-auth": (
            "Informs whether the analysis reports that a caller across this "
            "boundary can pose as another party."
        ),
        "spoofing-unverified-external-caller": (
            "Informs whether the analysis reports that someone can pose as this"
            " external system."
        ),
        "spoofing-second-factor-stated-absent": (
            "Informs whether the analysis reports what a holder of one sign-in "
            "factor can do."
        ),
        "spoofing-origin-stated-unverified": (
            "Informs whether the analysis reports that another party can supply"
            " what this receiver takes."
        ),
        "spoofing-standing-credential": (
            "Informs whether the analysis reports the risk of a credential that"
            " stays valid."
        ),
        "tampering-unprotected-transit-crossing": (
            "Informs whether the analysis reports that an attacker on the path "
            "can change this flow."
        ),
        "tampering-unverified-write-to-store": (
            "Informs whether the analysis reports writes to this store that no "
            "caller check stops."
        ),
        "tampering-signature-stated-unverified": (
            "Informs whether the analysis reports that someone can replace what"
            " this receiver runs or trusts."
        ),
        "tampering-content-stated-unvalidated": (
            "Informs whether the analysis reports false values that pass the "
            "format check."
        ),
        "repudiation-unattributable-action": (
            "Informs whether the analysis reports actions that no record ties "
            "to an actor."
        ),
        "repudiation-shared-credential": (
            "Informs whether the analysis reports actions that a shared "
            "credential hides."
        ),
        "repudiation-record-names-intermediary": (
            "Informs whether the analysis reports records that name only the "
            "component in between."
        ),
        "information-disclosure-unprotected-sensitive-transit": (
            "Informs whether the analysis reports that an observer can read this flow."
        ),
        "information-disclosure-destination-stated-unverified": (
            "Informs whether the analysis reports delivery to the wrong party."
        ),
        "information-disclosure-store-at-rest-unverified": (
            "Informs whether the analysis reports access to the storage beneath"
            " this store."
        ),
        "information-disclosure-store-readers": (
            "Informs whether the analysis reports what the readers of this "
            "store expose."
        ),
        "denial-of-service-internet-exposed-process": (
            "Informs whether the analysis reports that requests from the "
            "internet can exhaust this process."
        ),
        "denial-of-service-shared-dependency": (
            "Informs whether the analysis reports failures that spread from "
            "this shared element."
        ),
        "elevation-of-privilege-privilege-zone-crossing": (
            "Informs whether the analysis reports privilege gained across this "
            "boundary."
        ),
        "elevation-of-privilege-inbound-from-exposed-process": (
            "Informs whether the analysis reports the authority an attacker "
            "gets from this process."
        ),
        **{_path_rule_id(lane): row.effect for lane, row in _PATH_LANES.items()},
    }
)


#: The predicates whose fact bears on each rule's finding (ADR 0117). The early
#: list ranks a question kind on an element by the rules here that name one of
#: its parts (:func:`~katra.early_questions.reads`).
INFORMED_BY: Mapping[str, frozenset[PredicateName]] = MappingProxyType(
    {
        "spoofing-unverified-boundary-auth": frozenset(
            {"provenance-sender", "reachability-named-callers"}
        ),
        "spoofing-unverified-external-caller": frozenset(
            {"provenance-sender", "reachability-named-callers"}
        ),
        "spoofing-second-factor-stated-absent": frozenset(),
        "spoofing-origin-stated-unverified": frozenset({"provenance-sender"}),
        "spoofing-standing-credential": frozenset(
            {"security-configuration-secret-store"}
        ),
        "tampering-unprotected-transit-crossing": frozenset({"provenance-integrity"}),
        "tampering-unverified-write-to-store": frozenset(
            {"authorization-scope-checks-each-request"}
        ),
        "tampering-signature-stated-unverified": frozenset(
            {"provenance-sender", "provenance-integrity"}
        ),
        "tampering-content-stated-unvalidated": frozenset(
            {"content-validation-validates", "content-validation-encodes"}
        ),
        "repudiation-unattributable-action": frozenset(
            {"record-attribution", "audit-evidence-record-protected"}
        ),
        "repudiation-shared-credential": frozenset({"record-attribution"}),
        "repudiation-record-names-intermediary": frozenset(
            {"audit-evidence-record-protected"}
        ),
        "information-disclosure-unprotected-sensitive-transit": frozenset(
            {
                "security-configuration-cookies",
                "security-configuration-headers",
                "security-configuration-cross-origin",
                "data-exposure-minimal-fields",
            }
        ),
        "information-disclosure-destination-stated-unverified": frozenset(
            {"destination"}
        ),
        "information-disclosure-store-at-rest-unverified": frozenset(
            {
                "stored-copy-access-encrypted",
                "stored-copy-access-restricted",
                "stored-copy-integrity",
                "physical-access",
            }
        ),
        "information-disclosure-store-readers": frozenset(
            {"data-exposure-restricted-readers", "data-exposure-clean-logs"}
        ),
        "denial-of-service-internet-exposed-process": frozenset(
            {
                "capacity-limits-rate",
                "capacity-limits-size",
                "capacity-limits-concurrency",
                "capacity-limits-quota",
                "internet-exposure",
                "reachability-named-callers",
            }
        ),
        "denial-of-service-shared-dependency": frozenset(
            {
                "capacity-limits-rate",
                "capacity-limits-size",
                "capacity-limits-concurrency",
                "capacity-limits-quota",
                "failure-handling-fails-closed",
                "failure-handling-alerts",
                "failure-handling-recovers",
            }
        ),
        "elevation-of-privilege-privilege-zone-crossing": frozenset(
            {
                "authorization-scope-checks-each-request",
                "authorization-scope-least-privilege",
                "authorization-scope-checks-ownership",
            }
        ),
        "elevation-of-privilege-inbound-from-exposed-process": frozenset(
            {
                "authorization-scope-least-privilege",
                "code-execution",
                "update-process-scheduled",
                "update-process-vulnerability-alerts",
                "update-process-tested",
                "internet-exposure",
            }
        ),
        **{_path_rule_id(lane): row.predicates for lane, row in _PATH_LANES.items()},
    }
)

RULES: tuple[Rule, ...] = with_rule_tables(_RULES, EFFECTS, INFORMED_BY)


#: Why no rule here fires on a part of a question kind (ADR 0117). An owner's
#: answer, a Control or, for a part it extracts, the assertion pass writes such
#: a row, and the lane reads it as evidence. Each rule that the fact informs
#: names the part in :data:`INFORMED_BY`.
_QUESTION_KIND_PART = NoRule(
    "an owner's answer, a Control or, for a part it extracts, the assertion"
    " pass writes the row, and the lane reads it as evidence; each rule the"
    " fact informs names it in INFORMED_BY"
)


#: Every assertion predicate with no graph field, and the rule here that reads
#: it or why none does. A fact of these kinds reaches a lane as an evidence row
#: whatever this table says; an entry decides only whether it is also a lead.
PREDICATE_READERS: Mapping[str, PredicateReader] = MappingProxyType(
    {
        "mfa-requirement": "spoofing-second-factor-stated-absent",
        "origin-verification": "spoofing-origin-stated-unverified",
        "signature-verification": "tampering-signature-stated-unverified",
        "destination-verification": (
            "information-disclosure-destination-stated-unverified"
        ),
        "credential-sharing": "repudiation-shared-credential",
        "record-attribution": "repudiation-record-names-intermediary",
        "content-validation": "tampering-content-stated-unvalidated",
        "credential-rotation": "spoofing-standing-credential",
        "credential-expiry": "spoofing-standing-credential",
        "credential-revocation": "spoofing-standing-credential",
        "credential-lifetime": NoRule(
            "the value is free text, and a rule reads structure, never prose;"
            " whether a window is long is the lane's judgement"
        ),
        "credential-custody": NoRule(
            "the value is free text naming where a credential is kept, and a"
            " rule reads structure, never prose"
        ),
        "authorization-grant": NoRule(
            "the resource a grant covers is often something the graph has no"
            " element for, so a rule cannot place it; the lane reads the row"
            " (QA-2026-09-22-02)"
        ),
        "administrative-authority": NoRule(
            "it states which component a principal administers, which is a"
            " role and not a weakness, so there is nothing for a lead to ask"
        ),
        "tenant-ownership": NoRule(
            "it states which party controls a component, which is an owner"
            " and not a weakness; a crossing into a tenant zone already leads"
            " the elevation lane"
        ),
        "represented-by": NoRule(
            "it identifies the element a principal is, and the rules read it"
            " to place every other fact about that principal"
        ),
        "capacity-limits-rate": _QUESTION_KIND_PART,
        "capacity-limits-size": _QUESTION_KIND_PART,
        "capacity-limits-concurrency": _QUESTION_KIND_PART,
        "capacity-limits-quota": _QUESTION_KIND_PART,
        "audit-evidence-record-protected": _QUESTION_KIND_PART,
        "authorization-scope-checks-each-request": _QUESTION_KIND_PART,
        "authorization-scope-least-privilege": _QUESTION_KIND_PART,
        "authorization-scope-checks-ownership": _QUESTION_KIND_PART,
        "stored-copy-integrity": _QUESTION_KIND_PART,
        "stored-copy-access-encrypted": _QUESTION_KIND_PART,
        "stored-copy-access-restricted": _QUESTION_KIND_PART,
        "reachability-named-callers": _QUESTION_KIND_PART,
        "provenance-sender": _QUESTION_KIND_PART,
        "provenance-integrity": _QUESTION_KIND_PART,
        "code-execution": _QUESTION_KIND_PART,
        "physical-access": _QUESTION_KIND_PART,
        "content-validation-validates": _QUESTION_KIND_PART,
        "content-validation-encodes": _QUESTION_KIND_PART,
        "destination": _QUESTION_KIND_PART,
        "security-configuration-cookies": _QUESTION_KIND_PART,
        "security-configuration-headers": _QUESTION_KIND_PART,
        "security-configuration-cross-origin": _QUESTION_KIND_PART,
        "security-configuration-secret-store": _QUESTION_KIND_PART,
        "failure-handling-fails-closed": _QUESTION_KIND_PART,
        "failure-handling-alerts": _QUESTION_KIND_PART,
        "failure-handling-recovers": _QUESTION_KIND_PART,
        "update-process-scheduled": _QUESTION_KIND_PART,
        "update-process-vulnerability-alerts": _QUESTION_KIND_PART,
        "update-process-tested": _QUESTION_KIND_PART,
        "data-exposure-minimal-fields": _QUESTION_KIND_PART,
        "data-exposure-clean-logs": _QUESTION_KIND_PART,
        "data-exposure-restricted-readers": _QUESTION_KIND_PART,
    }
)
