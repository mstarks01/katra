"""One alignment between a reference model and a produced one, read by every scorer.

## Why one object

Which produced element stands for which reference element is one question,
and every figure that asks it reads the answer here: strict recall, the
attribute join, the initiator and actor readings, the zone partition and the
end-to-end loss attribution. A figure resolving identity on its own is how a
reader's ruling reaches one number and not the next — the audit's probe on
corpus case 09 is an approved alias that moved ``sourced_recall`` and left
``initiator_recall`` at 0.0 with every incident interaction charged as lost
(#961).

This module pairs reference elements with produced ones **one to one**,
records the evidence each pair rests on, and lists what it could not decide
rather than guessing.

## The rules, in order

1. **Exact.** The same ID on both sides. Nodes and zones first, then flows.
2. **Alias.** A node or zone under a name a reader ruled supported, from the
   case's own ``aliases``. The alias keeps its element's type, and a produced
   element already paired exactly is not available to an alias.
3. **Respelled.** A node or zone whose slug differs from an unpaired produced
   element's of the same type by a plural ``s`` alone — ``shoppers`` for
   ``shopper`` — when exactly one element on each side carries that
   singularised slug (:func:`slug_key`). Which spelling ``extract.md`` asks
   for is naming conformity, measured by the strict figures, and not a
   component the model failed to read. Two on either side are listed and
   paired with nothing.
4. **Membership.** A zone under any name, when one unpaired produced zone
   holds more of the reference zone's paired members than any other. A zone's
   name is a word the model coins for a partition; which elements sit in it
   is the fact, and the partition-agreement figure already reads it that way.
   A tie, or one produced zone that two reference zones both claim, is listed
   and paired with nothing.
5. **Label.** A flow between aligned endpoints carrying the reference flow's
   own label, or a label a reader ruled an alias for that flow. The endpoints
   resolved through rules 1 to 4, so a flow whose endpoint was renamed under a
   ruling is still that flow.
6. **Discriminated.** A flow between aligned endpoints under a different label,
   when exactly one reference flow and exactly one produced flow there agree
   on every discriminator in :data:`FLOW_DISCRIMINATORS`. A label is a word the
   model coins for an interaction; the operation and whether a protocol is
   stated are facts about it.
7. **Sole.** The only reference flow and the only produced flow between an
   aligned endpoint pair, when the labels and the discriminators both differ.
   One interaction on each side between two found elements is one interaction
   described twice, and the facts that differ are charged as wrong facts on
   the pair rather than as an element lost and an element invented (#961 step
   6). Only where each side holds one flow in all: a produced interaction
   beside a paired one is not the sole flow, so a fabricated parallel stays
   unpaired.

Anything else stays unaligned. Two flows on either side that the discriminators
cannot tell apart are recorded in :attr:`Alignment.ambiguous` and paired with
nothing, so a split or a merge is a listed fact rather than a silent choice.

## What this is not

Not a fuzzy match. No rule reads name similarity: rule 3 reads one plural
``s``, dropped on both sides by :func:`slug_key`, and nothing else about a
name. Rules 4 and 7 read structure — who sits in a zone, what sits between
two endpoints — and each pair records which rule made it, so a figure can be
read with or without them. A produced interaction beside a real one between
the same endpoints is still an invention: rule 7 pairs only where each side
holds one in all. The
strict figures stay beside the aligned ones, so nothing here rewrites a
number an archived sweep reported.

## What it reads

The rules read the typed graph of each model
(:class:`~katra.graph_api.SystemGraph`), built with
:meth:`~katra.graph_api.RecordGraph.of_projected` and no catalog. The one
read of a produced model itself is the alias rule's
:func:`~katra.system_model.derive_element_id`, which takes an element.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from evals.harness.reference import ElementAlias, GoldenCase
from katra.analysis import states_a_protocol
from katra.graph_api import (
    GraphFlow,
    RecordGraph,
    SystemGraph,
    graph_element_names,
    graph_elements,
    graph_endpoint_nodes,
    graph_flows,
    graph_nodes,
)
from katra.system_model import (
    UNKNOWN,
    ZONE_ATTRIBUTE,
    DataFlow,
    Element,
    SystemModel,
    derive_element_id,
    flow_label,
    id_prefix,
    id_slug,
    make_element_id,
    normalize_name,
    slug_or_none,
)

#: What a pair rests on, in the order the rules run.
Evidence = Literal[
    "exact", "alias", "respelled", "membership", "label", "discriminated", "sole"
]


#: What :func:`protocol_state` reduces a protocol to.
ProtocolState = Literal["stated", "silent"]


def protocol_state(value: Any) -> ProtocolState:
    """A flow's protocol reduced to whether it says anything: ``stated`` or ``silent``.

    The one reader of that reduction, shared by the scored-attribute table in
    :mod:`evals.harness.modes` and by :data:`FLOW_DISCRIMINATORS`, so the two
    cannot disagree about what a silent protocol is.
    """
    return "stated" if states_a_protocol(value) else "silent"


#: The facts that tell two interactions between one pair of endpoints apart,
#: each with the reduction it is compared under. ``operations`` is a closed
#: vocabulary and compares as written. ``protocol`` is free text, so only
#: whether it is stated compares — ``HTTPS`` against ``HTTP over TLS`` is one
#: fact worded twice, and a state is what the scorer compares it on too.
FLOW_DISCRIMINATORS: Mapping[str, Callable[[Any], str]] = {
    "operations": str,
    "protocol": protocol_state,
}


def zones_of(graph: SystemGraph) -> dict[str, str]:
    """The zone of each element that a trust boundary can hold, by its Element
    ID, in model order: each external entity, process and data store. Where
    two elements hold one ID, the ID reads the zone of the last, as the graph
    reads it."""
    return {
        node.id: graph.attribute(node.id, ZONE_ATTRIBUTE).value
        for node in graph_endpoint_nodes(graph)
    }


def placeholder_zones(model: SystemModel) -> frozenset[str]:
    """The zones a reference holds only because the schema requires one.

    A blessed zone whose every member's placement is an assumption the model
    records — the schema requires a zone and the source gives none — is a
    placement, not a fact the source states, and a reader has ruled that a
    producer is not required to draw it (#961 step 6). Read off
    :meth:`~katra.graph_api.SystemGraph.assumed_zones` of the typed graph of
    ``model``, which reads
    :meth:`~katra.system_model.SystemModel.assumed_zone_elements`, the one
    reader of which placements are inferred, so the rule has no second
    spelling here. A zone with no member is not a placeholder:
    nothing says why it exists.
    """
    graph = RecordGraph.of_projected(model, None)
    assumed = graph.assumed_zones()
    members: dict[str, list[str]] = defaultdict(list)
    for element_id, zone in zones_of(graph).items():
        if zone != UNKNOWN:
            members[zone].append(element_id)
    return frozenset(
        zone
        for zone in graph_nodes(graph, "boundary")
        if members[zone] and all(one in assumed for one in members[zone])
    )


def singular(word: str) -> str:
    """One word with a plural ``s`` dropped, so ``servers`` and ``server`` are one.

    Public because it has a second reader: ``evals/critic_review/replay.py``
    matches a rejection reason against the anchors a reader named, and a critic
    writing "queues" where the anchor says "queue" engaged with the fact
    either way.

    Deliberately crude: three letters of stem before the ``s``, and no other
    ending. It serves a check that must not accuse, so under-stemming leaves a
    pair looking different and over-stemming never invents a match that a
    reader would dispute.
    """
    return (
        word[:-1] if len(word) > 3 and word.endswith("s") and word[-2] != "s" else word
    )


def slug_key(element_id: str) -> str:
    """One element ID with each slug segment singularised.

    ``entity:analysts`` and ``entity:analyst`` are one key. Which of the two an
    extraction should write is ``extract.md``'s rule and is measured as naming
    conformity; charging it as a different component would count one
    disagreement twice.
    """
    slug = id_slug(element_id)
    return f"{id_prefix(element_id)}:{'-'.join(singular(part) for part in slug.split('-'))}"


def retyped(element_id: str, candidates: Iterable[str]) -> tuple[str, ...]:
    """Each of ``candidates`` under the singularised slug of ``element_id``
    and a type that differs.

    The loss replay reads them as the ``mistyped`` fate of a blessed element,
    and the reading score pairs an element with the one candidate here.
    """
    slug = id_slug(slug_key(element_id))
    kind = id_prefix(element_id)
    return tuple(
        one
        for one in candidates
        if id_slug(slug_key(one)) == slug and id_prefix(one) != kind
    )


@dataclass(frozen=True)
class Pair:
    """One reference element and the produced element that stands for it."""

    reference: str
    produced: str
    evidence: Evidence
    #: The reader's words behind an ``alias`` pair. Empty under any other
    #: evidence, because no other rule rests on a person's ruling.
    excerpt: str = ""

    def to_json(self) -> dict[str, str]:
        return {
            "reference": self.reference,
            "produced": self.produced,
            "evidence": self.evidence,
            "excerpt": self.excerpt,
        }


@dataclass(frozen=True)
class Ambiguity:
    """Elements no one-to-one rule could decide between, on both sides.

    For flows: interactions between one aligned endpoint pair that the
    discriminators do not tell apart. For nodes: two alias rulings that derive
    one produced element, or two produced elements under one singularised
    slug. Listed, and paired with nothing.
    """

    reference: tuple[str, ...]
    produced: tuple[str, ...]

    def to_json(self) -> dict[str, list[str]]:
        return {"reference": list(self.reference), "produced": list(self.produced)}


@dataclass(frozen=True)
class Alignment:
    """Every pair the rules made, and everything they left.

    ``unaligned_reference`` and ``unaligned_produced`` are the two sides'
    leftovers, every element of the model that is in no pair. ``ambiguous``
    names the leftovers that had a candidate and lost it to a second one.
    """

    pairs: tuple[Pair, ...]
    unaligned_reference: tuple[str, ...]
    unaligned_produced: tuple[str, ...]
    ambiguous: tuple[Ambiguity, ...] = ()

    @classmethod
    def empty(cls) -> Alignment:
        """No pairs and nothing to pair: the alignment of a model nobody produced."""
        return cls((), (), ())

    @property
    def produced_of(self) -> Mapping[str, str]:
        """Each reference ID against the produced ID that stands for it."""
        return {pair.reference: pair.produced for pair in self.pairs}

    @property
    def reference_of(self) -> Mapping[str, str]:
        """Each produced ID against the reference ID it stands for."""
        return {pair.produced: pair.reference for pair in self.pairs}

    @property
    def aligned_reference(self) -> frozenset[str]:
        return frozenset(self.produced_of)

    def by_evidence(self, evidence: Evidence) -> tuple[Pair, ...]:
        return tuple(pair for pair in self.pairs if pair.evidence == evidence)

    def to_json(self) -> dict[str, Any]:
        return {
            "pairs": [pair.to_json() for pair in self.pairs],
            "unaligned_reference": list(self.unaligned_reference),
            "unaligned_produced": list(self.unaligned_produced),
            "ambiguous": [entry.to_json() for entry in self.ambiguous],
        }


def align(case: GoldenCase, produced: SystemModel | None) -> Alignment:
    """Pair the case's blessed model with a produced one, by the rules above."""
    return align_models(case.model, case.meta.aliases, produced)


def align_models(
    reference: SystemModel,
    aliases: Sequence[ElementAlias],
    produced: SystemModel | None,
) -> Alignment:
    """Pair a reference model with a produced one, by the rules above, with
    ``aliases`` as the names a reader ruled supported. The reading eval set
    calls it for an answer that is no corpus case. Each rule reads the typed
    graph of each model, and the alias rule reads the elements of
    ``produced`` too."""
    ours = RecordGraph.of_projected(reference, None)
    reference_ids = graph_elements(ours)
    if produced is None:
        return Alignment((), reference_ids, ())
    theirs = RecordGraph.of_projected(produced, None)
    produced_ids = graph_elements(theirs)
    pairs: list[Pair] = []
    ambiguous: list[Ambiguity] = []
    _align_nodes(aliases, reference_ids, produced_ids, produced, pairs, ambiguous)
    _align_zones(ours, theirs, pairs, ambiguous)
    _align_flows(ours, aliases, theirs, pairs, ambiguous)
    aligned = {pair.reference for pair in pairs}
    found = {pair.produced for pair in pairs}
    return Alignment(
        tuple(pairs),
        tuple(element_id for element_id in reference_ids if element_id not in aligned),
        tuple(element_id for element_id in produced_ids if element_id not in found),
        tuple(ambiguous),
    )


def _align_nodes(
    aliases: Sequence[ElementAlias],
    reference_ids: Iterable[str],
    produced_ids: Iterable[str],
    produced: SystemModel,
    pairs: list[Pair],
    ambiguous: list[Ambiguity],
) -> None:
    """Rules 1 to 3 over everything that is not a flow.

    **An alias is matched against a produced element's name, not its ID.** The
    two agree on any model the gate passed, because ``id-mismatch`` holds an ID
    to the slug its name derives. They part on an *archived* model, whose ID
    was derived under whatever :func:`~katra.system_model.normalize_name`
    said on the day — and this rule re-derives the alias's slug today. Keying
    on the ID made those two readings of one rule, and a normalization change
    then broke a reader's ruling that is still correct about the words.
    ``normalize_element_ids`` states the precedence this follows: names are
    authoritative and IDs follow.

    The rule reads the elements of ``produced``, because
    :func:`~katra.system_model.derive_element_id` takes an element.
    """
    nodes = frozenset(_nodes(reference_ids))
    held = frozenset(_nodes(produced_ids))
    pairs.extend(Pair(one, one, "exact") for one in sorted(nodes & held))
    by_key = _by_slug_key(
        (_named_id(element), element.id)
        for element in produced.elements()
        if element.id not in nodes and id_prefix(element.id) != DataFlow.id_prefix
    )
    # Every produced element under the alias's key is a claim, so two
    # spellings of one slug reach the ambiguity below as two claims.
    claims: dict[tuple[str, str], str] = {}
    for alias in aliases:
        if alias.element in held or alias.element not in nodes:
            continue
        key = slug_key(make_element_id(id_prefix(alias.element), alias.name))
        for found in by_key.get(key, ()):
            claims.setdefault((alias.element, found), alias.excerpt)
    # One to one on both sides: a produced element two rulings derive, and a
    # blessed element two of its rulings found, are each listed and not paired.
    per_reference = Counter(reference for reference, _ in claims)
    per_found = Counter(found for _, found in claims)
    for (reference, found), excerpt in sorted(claims.items()):
        if per_reference[reference] == 1 and per_found[found] == 1:
            pairs.append(Pair(reference, found, "alias", excerpt))
    for found in sorted(name for name, count in per_found.items() if count > 1):
        ambiguous.append(
            Ambiguity(tuple(sorted(r for r, f in claims if f == found)), (found,))
        )
    for reference in sorted(name for name, count in per_reference.items() if count > 1):
        ambiguous.append(
            Ambiguity(
                (reference,), tuple(sorted(f for r, f in claims if r == reference))
            )
        )
    _align_respelled(nodes, held, pairs, ambiguous)


def _align_respelled(
    nodes: frozenset[str],
    held: frozenset[str],
    pairs: list[Pair],
    ambiguous: list[Ambiguity],
) -> None:
    """Rule 3: the one unpaired node on each side under one singularised slug.

    Read off the IDs, which the gate holds to the names, and after the alias
    rule, so a reader's ruling takes the produced element before a plural
    can. A singularised slug that two references or two produced elements
    share is listed and paired with nothing.
    """
    paired_reference = {pair.reference for pair in pairs}
    paired_produced = {pair.produced for pair in pairs}
    by_key = _by_slug_key((one, one) for one in held - paired_produced)
    # A singularised slug keeps its type prefix, so one key never crosses types.
    claims = _by_slug_key((one, one) for one in nodes - paired_reference)
    for key, references in sorted(claims.items()):
        if key not in by_key:
            continue
        found = by_key[key]
        if len(references) == 1 and len(found) == 1:
            pairs.append(Pair(references[0], found[0], "respelled"))
        else:
            ambiguous.append(Ambiguity(references, found))


def _by_slug_key(spelled: Iterable[tuple[str, str]]) -> dict[str, tuple[str, ...]]:
    """Each singularised slug against every element ID spelled under it, sorted.

    The one reader of a slug collision, for the alias rule and rule 3: a key
    with two IDs is two candidates, and neither rule pairs it.
    ``spelled`` holds each element's spelling beside its ID.
    """
    by_key: dict[str, list[str]] = defaultdict(list)
    for spelling, element_id in spelled:
        by_key[slug_key(spelling)].append(element_id)
    return {key: tuple(sorted(ids)) for key, ids in by_key.items()}


def _named_id(element: Element) -> str:
    """The ID an element's name derives today, or its own ID where none derives."""
    try:
        return derive_element_id(element)
    except ValueError:
        return element.id


def _nodes(element_ids: Iterable[str]) -> Iterable[str]:
    return (
        element_id
        for element_id in element_ids
        if id_prefix(element_id) != DataFlow.id_prefix
    )


def _align_zones(
    reference: SystemGraph,
    produced: SystemGraph,
    pairs: list[Pair],
    ambiguous: list[Ambiguity],
) -> None:
    """Rule 3: an unpaired zone by where its paired members sit."""
    produced_of = {pair.reference: pair.produced for pair in pairs}
    taken = {pair.produced for pair in pairs}
    zone_of = {
        element_id: zone
        for element_id, zone in zones_of(produced).items()
        if zone != UNKNOWN
    }
    held = set(graph_nodes(produced, "boundary")) - taken
    members = zones_of(reference)
    claims: dict[str, str] = {}
    for zone in graph_nodes(reference, "boundary"):
        if zone in produced_of:
            continue
        votes = Counter(
            zone_of[produced_of[member]]
            for member, member_zone in members.items()
            if member_zone == zone
            and member in produced_of
            and zone_of.get(produced_of[member]) in held
        )
        if not votes:
            continue
        ranked = votes.most_common()
        top = [candidate for candidate, n in ranked if n == ranked[0][1]]
        if len(top) == 1:
            claims[zone] = top[0]
        else:
            ambiguous.append(Ambiguity((zone,), tuple(sorted(top))))
    per_produced = Counter(claims.values())
    for reference_id, produced_id in sorted(claims.items()):
        if per_produced[produced_id] == 1:
            pairs.append(Pair(reference_id, produced_id, "membership"))
    for produced_id in sorted(p for p, n in per_produced.items() if n > 1):
        ambiguous.append(
            Ambiguity(
                tuple(sorted(r for r, p in claims.items() if p == produced_id)),
                (produced_id,),
            )
        )


def _align_flows(
    reference: SystemGraph,
    aliases: Sequence[ElementAlias],
    produced: SystemGraph,
    pairs: list[Pair],
    ambiguous: list[Ambiguity],
) -> None:
    """Rules 5 to 7, over the endpoint pairs the node rules resolved.

    A flow alias is another label a reader ruled supported for one blessed
    flow, and it is read between the same aligned endpoints the label rule
    reads: a produced flow there under the alias's label pairs as ``alias``,
    with the reader's excerpt. It never reaches across endpoints, because a
    flow under a ruled label between other elements is a different flow.
    """
    aliased: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for alias in aliases:
        if id_prefix(alias.element) == "flow":
            aliased[alias.element].append((normalize_name(alias.name), alias.excerpt))
    produced_of = {pair.reference: pair.produced for pair in pairs}
    theirs: dict[tuple[str, str], list[GraphFlow]] = defaultdict(list)
    for flow in graph_flows(produced):
        theirs[flow.source, flow.destination].append(flow)
    ours: dict[tuple[str, str], list[GraphFlow]] = defaultdict(list)
    for flow in graph_flows(reference):
        source = produced_of.get(flow.source)
        destination = produced_of.get(flow.destination)
        if source is not None and destination is not None:
            ours[source, destination].append(flow)
    our_names = graph_element_names(reference)
    their_names = graph_element_names(produced)
    for endpoints, reference_flows in sorted(ours.items()):
        candidates = theirs.get(endpoints, [])
        by_label = {_label(flow, their_names): flow for flow in candidates}
        rest: list[GraphFlow] = []
        for flow in reference_flows:
            found = by_label.pop(_label(flow, our_names), None)
            if found is not None:
                evidence: Evidence = "exact" if found.id == flow.id else "label"
                pairs.append(Pair(flow.id, found.id, evidence))
                continue
            ruled = next(
                (
                    (by_label.pop(label), excerpt)
                    for label, excerpt in aliased[flow.id]
                    if label in by_label
                ),
                None,
            )
            if ruled is None:
                rest.append(flow)
            else:
                pairs.append(Pair(flow.id, ruled[0].id, "alias", ruled[1]))
        left = list(by_label.values())
        alone = len(reference_flows) == 1 and len(candidates) == 1
        if alone and len(rest) == 1 and len(left) == 1:
            evidence = (
                "discriminated"
                if _signature(reference, rest[0]) == _signature(produced, left[0])
                else "sole"
            )
            pairs.append(Pair(rest[0].id, left[0].id, evidence))
            continue
        _discriminate(reference, rest, produced, left, pairs, ambiguous)


def _label(flow: GraphFlow, names: Mapping[str, str]) -> str:
    """One flow's label, slugged, for comparing it with another flow's.

    **Read off the name, for the reason the node rule reads a name.** A flow's
    ID is derived from its label — ``derive_element_id`` composes it through
    ``make_flow_id`` and the gate's ``id-mismatch`` holds every flow to that —
    so the two agree on any model the gate passed. They part on an **archived**
    flow, whose ID was slugged under whatever
    :func:`~katra.system_model.normalize_name` said on the day, and
    a reader's flow alias is slugged here *today*. Keying on the ID made those
    two readings of one rule.

    The ID answers where the name cannot be slugged at all: an archived flow
    carrying an empty or symbol-only name still has to compare with something,
    and :func:`~katra.system_model.flow_label` reads it under
    whichever version wrote it.

    Measured over the whole of ``evals/emissions/`` when this moved off the ID:
    216 of 913 archived flows key differently and **no figure moves**, because
    both sides of every comparison are keyed the same way. ``names`` holds the
    name of each element of the flow's graph.
    """
    return slug_or_none(names[flow.id]) or flow_label(flow.id)


def _signature(graph: SystemGraph, flow: GraphFlow) -> tuple[str, ...]:
    return tuple(
        reduce(graph.attribute(flow.id, attribute).value)
        for attribute, reduce in FLOW_DISCRIMINATORS.items()
    )


def _discriminate(
    reference: SystemGraph,
    reference_flows: list[GraphFlow],
    produced: SystemGraph,
    candidates: list[GraphFlow],
    pairs: list[Pair],
    ambiguous: list[Ambiguity],
) -> None:
    """Rule 4: one reference flow against one produced flow, or a listed ambiguity."""
    ours: dict[tuple[str, ...], list[GraphFlow]] = defaultdict(list)
    for flow in reference_flows:
        ours[_signature(reference, flow)].append(flow)
    theirs: dict[tuple[str, ...], list[GraphFlow]] = defaultdict(list)
    for flow in candidates:
        theirs[_signature(produced, flow)].append(flow)
    for signature, flows in sorted(ours.items()):
        found = theirs.get(signature)
        if not found:
            continue
        if len(flows) == 1 and len(found) == 1:
            pairs.append(Pair(flows[0].id, found[0].id, "discriminated"))
        else:
            ambiguous.append(
                Ambiguity(
                    tuple(sorted(flow.id for flow in flows)),
                    tuple(sorted(flow.id for flow in found)),
                )
            )
