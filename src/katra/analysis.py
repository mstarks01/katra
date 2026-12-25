"""Deterministic traversal of a validated System Model.

Exhaustive enumeration is mechanical work, and mechanical work belongs in code.
Everything here answers a structural question — what flows touch this element,
what it reaches, which controls are unverified — from the validated
:class:`~katra.system_model.SystemModel` and nothing else. It reads
no source text, introduces no security claim, and gives identical output for
identical input, down to list order.

That last property is the point rather than a nicety. These results become
:mod:`katra.candidates` triggers, which become prompt bytes. A helper
that reordered its output between runs would make two otherwise identical jobs
send two different instructions, and would break the cacheable prefix for
nothing.

A helper may not decide that a control is absent. A control field holds a
:class:`~katra.system_model.ElementControl` whose ``state`` the model wrote, and this
module reads that state (:func:`control_reading`) as ``unverified``,
``absent`` or ``stated``. A text attribute such as ``exposure`` is read by its
leading token only (:func:`control_state`). An absent control is absent
because the model says so. ``"company SSO"`` is a stated mechanism, and this
module has nothing further to say
about whether that SSO is any good. That judgement is the category agent's, and
pushing it here would be the thing this design exists to avoid.

Reachability is over Data Flows in their stated direction, which is who
initiates; see :class:`~katra.system_model.DataFlow`. A flow is
therefore not a channel an attacker can only ride forwards, and the second-order
reach a category agent reasons about is wider than what :func:`reachable_from`
returns. The helper answers the narrow structural question, and the prompt says
so.

Every function takes the model as its first argument rather than living on
:class:`SystemModel`, because the model is a schema shared with the report, and
this is analysis over it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType
from typing import Literal, NamedTuple, get_args

from pydantic import BaseModel, ConfigDict, Field

from katra.system_model import (
    ATTRIBUTE_NAME_MAX_CHARS,
    CONTROL_VALUE_MAX_CHARS,
    ELEMENT_ID_MAX_CHARS,
    UNKNOWN,
    AssetTag,
    BoundaryCrossing,
    ControlStateWord,
    DataFlow,
    Element,
    ElementControl,
    SystemModel,
    control_text,
    first_word_state,
)

__all__ = [
    "CONTROL_ATTRIBUTES",
    "CONTROL_READING",
    "TEXT_ATTRIBUTES",
    "WHOLE_WORD",
    "ControlState",
    "ModelText",
    "ThroughPath",
    "UnknownControl",
    "assumed_ends",
    "comparable_asset_tags",
    "control_reading",
    "control_state",
    "cross_boundary_flows",
    "crossing_facts",
    "crossings_by_flow",
    "held_state",
    "held_text",
    "inbound_flows",
    "internet_exposed_elements",
    "is_unverified",
    "matches_term",
    "model_text",
    "names_term",
    "outbound_flows",
    "reachable_from",
    "sensitive_assets",
    "states_a_protocol",
    "through_paths",
    "unknown_controls",
    "zone_facts",
    "zone_kinds",
]

ControlState = Literal["unverified", "absent", "stated"]

#: The reading of each :class:`~katra.system_model.ElementControl` state. **The one
#: mapping** from what a model writes to what a reader decides on: a control
#: nobody stated reads as ``unverified``.
CONTROL_READING: Mapping[ControlStateWord, ControlState] = MappingProxyType(
    {"stated": "stated", "absent": "absent", "unknown": "unverified"}
)

# The five attributes ``prompts/extract.md`` names as security-relevant and
# defaults to ``unknown``. The list is here rather than derived from the
# schema because "is a control" is a fact about what the attribute means, not
# about its type: ``protocol`` and ``technology`` are strings too, and neither
# is a control whose absence is a finding.
ControlAttribute = Literal[
    "authentication",
    "encryption_in_transit",
    "encryption_at_rest",
    "exposure",
    "data_classification",
]
CONTROL_ATTRIBUTES: tuple[ControlAttribute, ...] = get_args(ControlAttribute)

#: Asset tags whose exposure is a confidentiality loss on its own.
#:
#: Every tag the service ships is one, so this equals
#: :data:`~katra.system_model.CORE_ASSET_TAGS`. It is a separate
#: set so that a tag added to the vocabulary needs a reading here.
#: ``test_analysis.py`` holds the two together, so a core tag added without a
#: reading fails.
SENSITIVE_ASSET_TAGS: frozenset[AssetTag] = frozenset(
    {"credentials", "pii", "financial", "health", "secrets", "business-critical-data"}
)


class UnknownControl(BaseModel):
    """One security-relevant attribute that the model does not verify.

    Deliberately shaped like the ``unknown-attribute`` ground branch
    (:class:`~katra.claims.Ground`) it will most often justify: an
    element ID and an attribute name, no free text. ``value`` carries the raw
    attribute so an agent can see *which* of the two states it is in without
    re-deriving it — ``unknown`` is a question to ask, ``none`` is a control
    the submitter said is not there.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    element_id: str = Field(min_length=1, max_length=ELEMENT_ID_MAX_CHARS)
    attribute: str = Field(min_length=1, max_length=ATTRIBUTE_NAME_MAX_CHARS)
    value: str = Field(max_length=CONTROL_VALUE_MAX_CHARS)
    state: ControlState


def control_state(value: str) -> ControlState:
    """Classify one text attribute from its leading token alone.

    For ``exposure``, ``data_classification`` and ``protocol``, which hold
    text. A :class:`~katra.system_model.ElementControl` field has its state as a
    field, and :func:`control_reading` reads it.

    ``unverified`` for ``unknown`` and for a blank value, ``absent`` for
    ``none``, ``stated`` for everything else, by
    :func:`~katra.system_model.first_word_state`. Reading only the leading
    token keeps this from becoming a natural-language classifier with a
    security opinion. A blank value is a fact nobody stated, so it reads as
    ``unverified``.
    """
    return CONTROL_READING[first_word_state(value)]


def control_reading(control: ElementControl) -> ControlState:
    """The reading of one control field, from its ``state``."""
    return CONTROL_READING[control.state]


def held_state(value: object) -> ControlState:
    """The reading of the value an attribute holds: a control or text.

    A :class:`~katra.system_model.ElementControl` reads by
    its ``state`` and text by :func:`control_state`. Any other value raises
    ``TypeError``, so a value of a shape this does not know is never read as
    silence.
    """
    if isinstance(value, ElementControl):
        return control_reading(value)
    if isinstance(value, str):
        return control_state(value)
    raise TypeError(f"an attribute holds a control or text, not {value!r}")


def held_text(value: object) -> str:
    """The value an attribute holds, as text: a control by
    :func:`~katra.system_model.control_text`, and text as it is. Any other
    value raises ``TypeError``."""
    if isinstance(value, ElementControl):
        return control_text(value)
    if isinstance(value, str):
        return value
    raise TypeError(f"an attribute holds a control or text, not {value!r}")


def states_a_protocol(protocol: str) -> bool:
    """Whether a flow's ``protocol`` says anything at all about what it speaks.

    **Read through the service's own leading-token rule**, not a bare prefix
    test. :func:`control_state` is what every other reader of an attribute in
    this repo uses: it matches ``unknown`` or ``none`` as a *word*, so
    ``"unknownish binary framing"`` is a stated protocol and ``"unknown; the
    team never said"`` is not. A prefix test read the first as silence.

    A protocol nobody filled in is the same fact as one nobody knew, and
    :func:`control_state` answers that directly: a blank value is
    ``unverified`` there, so this needs no separate empty-string test of its
    own.

    The extraction scorer reads it to check that a silent protocol stays
    silent.
    """
    return control_state(protocol) == "stated"


def is_unverified(control: ElementControl) -> bool:
    """True when a control is unverified *or* stated absent.

    The union, because it is what a trigger asks about: both states mean the
    model carries no verified control, and the difference between them is
    reported in the facts rather than in whether the candidate exists.
    """
    return control_reading(control) != "stated"


def inbound_flows(model: SystemModel, element_id: str) -> list[DataFlow]:
    """Every Data Flow whose ``destination`` is this element, in model order."""
    return [flow for flow in model.data_flows if flow.destination == element_id]


def outbound_flows(model: SystemModel, element_id: str) -> list[DataFlow]:
    """Every Data Flow whose ``source`` is this element, in model order."""
    return [flow for flow in model.data_flows if flow.source == element_id]


def reachable_from(model: SystemModel, element_id: str) -> list[str]:
    """Element IDs reachable by following outbound flows, excluding the start.

    Breadth-first, so the order is by distance and then by model order — a
    stable order that also reads as "what is one hop away, then two". The
    start element is not in the result, also where a cycle leads back to it.
    """
    seen: set[str] = set()
    order: list[str] = []
    frontier = [element_id]
    while frontier:
        next_frontier: list[str] = []
        for current in frontier:
            for flow in outbound_flows(model, current):
                if flow.destination in seen or flow.destination == element_id:
                    continue
                seen.add(flow.destination)
                order.append(flow.destination)
                next_frontier.append(flow.destination)
        frontier = next_frontier
    return order


def sensitive_assets(tags: Iterable[str]) -> tuple[str, ...]:
    """The asset tags of ``tags`` whose disclosure is itself a loss, in
    :func:`comparable_asset_tags` form."""
    return comparable_asset_tags(tag for tag in tags if tag in SENSITIVE_ASSET_TAGS)


def comparable_asset_tags(tags: Iterable[str]) -> tuple[str, ...]:
    """``tags`` as a comparable value: sorted, and each one once.

    **It normalises and it selects nothing.** Every shipped tag names what an
    element holds, so there is no half to drop (#877).

    The one reader, so the places that compare an element's tags cannot
    disagree about what they are comparing. An extraction is scored on the
    result (:mod:`evals.harness.modes`) and a candidate rule reports it as the
    fact it read, and neither may depend on the order a model happened to emit.
    """
    return tuple(sorted(set(tags)))


def cross_boundary_flows(model: SystemModel) -> list[BoundaryCrossing]:
    """The derived boundary crossings.

    A thin alias for :meth:`SystemModel.boundary_crossings`, so this module is
    the one import a caller doing structural analysis needs, and so the
    crossing derivation stays defined in exactly one place.
    """
    return model.boundary_crossings()


def crossings_by_flow(model: SystemModel) -> Mapping[str, BoundaryCrossing]:
    """Each derived crossing, by the flow it was derived from.

    **The one reader a rule needs to weigh a crossing.** A crossing carries
    more than the fact that it happened: its two zones, and which of them this
    service *inferred* rather than read
    ([ADR 0032](../../docs/adr/0032-a-derived-crossing-names-an-inferred-zone.md)).
    A rule given only the flow IDs cannot tell a crossing both sources state
    from one resting on two placements nobody wrote down, and over the thirteen
    corpus cases 29 of 43 crossings rest on at least one of those.
    """
    return MappingProxyType(
        {crossing.flow_id: crossing for crossing in cross_boundary_flows(model)}
    )


def crossing_facts(crossing: BoundaryCrossing, flow: DataFlow) -> dict[str, str | bool]:
    """What every rule keyed on a crossing says about it, in one spelling.

    **Stated as a property of a crossing rather than of a package**: a crossing
    is derived from two zones and either may be an inference, so any rule that
    fires *because* of one must give its reader both zones and say which of
    them the service assumed. Every package reads the same System Model, so a
    package written tomorrow gets the same three facts by calling this.

    Scalars, because a :data:`~katra.candidates.Fact` is one. The
    crossing names its assumed endpoints by **Element ID** and the flow names
    which is which, so the pair of flags says the same thing in the shape a
    fact can carry.
    """
    source_assumed, destination_assumed = assumed_ends(crossing, flow)
    return zone_facts(
        crossing.source_zone,
        crossing.destination_zone,
        source_assumed=source_assumed,
        destination_assumed=destination_assumed,
        decided=crossing.decided,
    )


def assumed_ends(crossing: BoundaryCrossing, flow: DataFlow) -> tuple[bool, bool]:
    """Whether the service assumed the zone of the source of ``flow``, and of its
    destination, in that order. :func:`crossing_facts` and the typed graph
    (:class:`~katra.graph_api.Crossing`) read an assumed end through it."""
    assumed = set(crossing.assumed_endpoints)
    return flow.source in assumed, flow.destination in assumed


def zone_facts(
    source_zone: str,
    destination_zone: str,
    *,
    source_assumed: bool,
    destination_assumed: bool,
    decided: bool,
) -> dict[str, str | bool]:
    """The facts of :func:`crossing_facts`, from the zones of the two ends.

    The one spelling of those facts. A rule that reads a crossing of the
    typed graph (:class:`~katra.graph_api.Crossing`) calls it with the fields
    of that crossing.
    """
    return {
        "source_zone": source_zone,
        "destination_zone": destination_zone,
        "source_zone_assumed": source_assumed,
        "destination_zone_assumed": destination_assumed,
        # False says the model could not compare the two zones at all, so the
        # lead is eligibility for analysis and nothing more. A reader that
        # weighs it as a crossing has accepted a fact nobody stated.
        "crossing_decided": decided,
    }


class ThroughPath(NamedTuple):
    """A path from one placed zone to another through an element in no
    trust boundary: a data flow in to ``through`` and a data flow out of it.

    Each flow rests on an undecidable crossing, so a through path confers
    eligibility for analysis and nothing more (ADR 0039 rule 4). It does not
    state that ``through`` forwards traffic from one zone to the other.
    """

    through: str
    in_flow: DataFlow
    out_flow: DataFlow
    in_crossing: BoundaryCrossing
    out_crossing: BoundaryCrossing

    @property
    def from_zone(self) -> str:
        """The placed zone of the source of ``in_flow``."""
        return self.in_crossing.source_zone

    @property
    def to_zone(self) -> str:
        """The placed zone of the destination of ``out_flow``."""
        return self.out_crossing.destination_zone


def through_paths(model: SystemModel) -> list[ThroughPath]:
    """Each through path of ``model``, in model order: the one reader of a
    through path.

    For each element whose ``trust_zone`` is ``unknown``, each placed zone
    that a data flow comes in from pairs with each different placed zone
    that a data flow goes out to. One through path stands for each such pair
    of zones, with the first flow in and the first flow out in model order,
    so several flows between the same zones give one lead. A through path
    names only the zones of the placed ends, which a source states, and
    writes no zone (ADR 0039 rule 1).
    """
    crossings = crossings_by_flow(model)
    found = []
    for element in model.zoned_elements():
        if element.trust_zone != UNKNOWN:
            continue
        ins: dict[str, DataFlow] = {}
        for flow in inbound_flows(model, element.id):
            ins.setdefault(crossings[flow.id].source_zone, flow)
        outs: dict[str, DataFlow] = {}
        for flow in outbound_flows(model, element.id):
            outs.setdefault(crossings[flow.id].destination_zone, flow)
        found += [
            ThroughPath(
                element.id,
                in_flow,
                out_flow,
                crossings[in_flow.id],
                crossings[out_flow.id],
            )
            for from_zone, in_flow in ins.items()
            for to_zone, out_flow in outs.items()
            if UNKNOWN not in (from_zone, to_zone) and from_zone != to_zone
        ]
    return found


def internet_exposed_elements(model: SystemModel) -> list[Element]:
    """Processes whose ``exposure`` is ``internet-facing``.

    Exposure is a ``Literal`` on :class:`~katra.system_model.Process`
    and on nothing else, so this is the whole of what the model states about
    internet reachability. ``unknown`` exposure is *not* included: it is a
    question, and it is reported as an unknown control rather than assumed
    into an attacker population.
    """
    return [
        process for process in model.processes if process.exposure == "internet-facing"
    ]


def unknown_controls(model: SystemModel) -> list[UnknownControl]:
    """Every control attribute across the model that states no verified control.

    Walks elements in :meth:`SystemModel.elements` order and attributes in
    :data:`CONTROL_ATTRIBUTES` order, so the list is stable and complete.
    Elements that carry none of the five — trust boundaries, external
    entities — simply contribute nothing.
    """
    return [
        UnknownControl(
            element_id=element.id,
            attribute=attribute,
            value=value[:CONTROL_VALUE_MAX_CHARS],
            state=state,
        )
        for element in model.elements()
        for attribute, value, state in _control_values(element)
        if state != "stated"
    ]


def zone_kinds(model: SystemModel) -> dict[str, str]:
    """Trust boundary ID -> its ``kind``, for zone-aware triggers.

    A zoned element's ``trust_zone`` is a boundary ID by the validity gate's
    rule, or the unknown sentinel for a component the sources place nowhere
    (ADR 0039 rule 1). So this is the lookup over the System Model that turns
    "these zones differ" into "this crossing is a *privilege* transition". The
    STRIDE rules read the same kinds through the typed graph, and
    ``test_stride_rule_parity.py::test_the_graph_reads_of_the_rules_equal_the_readers_of_the_records``
    holds the two equal. An unplaced endpoint reaches it as a key the map does
    not hold. A caller reads the kind
    of a placed endpoint's zone only, and reads ``BoundaryCrossing.decided``
    before it claims anything about the other end.
    """
    return {boundary.id: boundary.kind for boundary in model.trust_boundaries}


def _control_values(element: Element) -> Iterator[tuple[str, str, ControlState]]:
    """This element's control attributes, with each one's text and state."""
    for attribute in CONTROL_ATTRIBUTES:
        if attribute not in type(element).model_fields:
            continue
        value = getattr(element, attribute)
        yield attribute, held_text(value), held_state(value)


#: The free-text attributes a term is matched against, per element type. Each
#: one holds words the submitter authored: text, or a control read through
#: :func:`held_text`. So a search here matches a term rather than looking a
#: value up.
TEXT_ATTRIBUTES: tuple[str, ...] = (
    "name",
    "description",
    "notes",
    "technology",
    "protocol",
    "authentication",
    "data_description",
    "data_classification",
    "encryption_at_rest",
    "encryption_in_transit",
)

#: Marks a term that matches a whole word only: ``java$`` does not reach
#: ``javascript`` and ``log$`` does not reach ``login``. A term without it
#: matches at the start of a word, because most terms are stems —
#: ``authenticat`` reaches ``authenticated`` and ``http`` reaches ``https``.
#: The mode is data in the term, per term, rather than a rule in the matcher.
WHOLE_WORD = "$"


def matches_term(term: str, text: str) -> bool:
    """Whether ``term`` appears in ``text`` at the start of a word, or as one.

    ``text`` is matched as given, so a caller comparing against a submitter's
    prose lowercases it first — the terms this reads are written lowercase.

    The word-start check looks back from the end of the stem, which states the
    same rule as a leading ``(?<!\\w)``. The order is for speed: the engine
    scans for a leading literal at C speed, and a leading lookbehind makes it
    try every position. On a 17,000-character text a term costs 45
    microseconds this way and 289 the other way (#1316).
    """
    stem = re.escape(term.rstrip(WHOLE_WORD))
    tail = r"(?!\w)" if term.endswith(WHOLE_WORD) else ""
    return re.search(rf"{stem}(?<!\w{stem}){tail}", text) is not None


class ModelText(NamedTuple):
    """A model's :data:`TEXT_ATTRIBUTES` values, lowercased once for many terms.

    One fan-in asks one model about thousands of terms, because a lane may name
    20 absent elements on each proposal. Reading every value again for each
    term costs 11 seconds of CPU for one STRIDE lane at its bound (#1316).
    """

    values: tuple[str, ...]
    joined: str


def model_text(model: SystemModel) -> ModelText:
    """The text :func:`names_term` searches, read from ``model`` once."""
    values = tuple(
        held_text(getattr(element, attribute)).lower()
        for element in model.elements()
        for attribute in TEXT_ATTRIBUTES
        if attribute in type(element).model_fields
    )
    return ModelText(values, "\n".join(values))


def names_term(text: ModelText, term: str) -> bool:
    """Whether any element's free text names ``term``.

    The structural question behind "the model contains no such thing". It reads
    only :data:`TEXT_ATTRIBUTES`, so an element *named* for a technology answers
    for it and a control value mentioning one does too — which is the whole of
    what a submitter's prose offers. Answering ``False`` is not proof of
    absence from the *system*; it is proof of absence from the description,
    which is the only thing this service ever has.

    The values are searched as one text joined by line breaks. A line break is
    not a word character, so each value starts and ends a word in the joined
    text exactly as it does alone.
    """
    if "\n" in term or not text.values:
        # The two shapes the joined text answers wrongly: a term holding a line
        # break can match across two values, and an empty stem (``$``) matches
        # an empty joined text where no value exists.
        return any(matches_term(term, value) for value in text.values)
    return matches_term(term, text.joined)
