"""The System Model of a job whose sources are diagrams, built by code from
the structure that Mermaid's parsers read (ADR 0173).

Each ``diagram`` Source that Mermaid's parser read takes this path on the
``full`` transport (:func:`~katra.sections.extract_plan`). Where the job also
holds text, the text goes to its own calls, and code merges the models
(:mod:`katra.merge`, ADR 0174).

**Code decides each fact that the structure states.** Each node is an
element, named by :func:`~katra.diagrams.node_names`. Each edge between two
nodes is a data flow in the direction of its arrow, named by the same rule
over its label. Each element cites its diagram line. An element takes the
trust zone of the nearest group above it that is a trust zone.

**A model decides only what the structure cannot state**, in one row for
each part (:class:`DiagramRows`): the type of a node, whether a group is a
trust zone, the direction of an edge with two arrowheads or none, the name
of an edge with no label, the element at an edge end that is a group or a
junction, the ``interface_kind`` of a process, and a few attributes that a
label can state. Each field is a member of a closed set or a span of a label,
and code checks each span. The parts go to the model in batches of
:data:`DIAGRAM_BATCH_PARTS`, so the output of one call does not grow with the
diagram.

``exposure``, ``data_classification`` and the three controls stay
``unknown``: a diagram does not draw them. ``interface_kind`` is the one
exception, because the ASVS precondition reads it, and a diagram with no edge
labels otherwise leaves that precondition ``undecidable``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from katra.compact import FULL_FORMAT, ExtractionFormat
from katra.diagrams import DiagramStructure, node_names
from katra.model_size import MAX_ELEMENTS
from katra.readings import KnownElementType
from katra.sources import diagram_header, fenced
from katra.system_model import (
    ATTRIBUTE_VALUE_MAX_CHARS,
    DESCRIPTION_MAX_CHARS,
    ELEMENT_TYPE_ATTRIBUTE,
    ELEMENT_TYPE_NOUNS,
    EXCERPT_MAX_CHARS,
    NAME_MAX_CHARS,
    UNKNOWN,
    AssetTag,
    Assumption,
    BoundaryKind,
    Citation,
    DataFlow,
    DataStore,
    Element,
    ElementControl,
    EntityKind,
    ExternalEntity,
    InterfaceKind,
    Operations,
    Process,
    SystemModel,
    TrustBoundary,
    derive_element_id,
    slug_or_none,
)
from katra.validation import ARROW_DIRECTIONS, TYPE_CLASSES, runs_either_way

__all__ = [
    "DIAGRAM_BATCH_PARTS",
    "MAX_DIAGRAM_BATCHES",
    "MAX_DIAGRAM_PARTS",
    "ROWS_KEY",
    "SYSTEM_ZONE_ID",
    "SYSTEM_ZONE_NAME",
    "DiagramAnswerError",
    "DiagramRows",
    "DrawnPart",
    "Roots",
    "batch_rows",
    "batches",
    "build_model",
    "checked_rows",
    "drawn_parts",
    "end_choices",
    "extracts_in_batches",
    "fewest_elements",
    "node_slugs",
    "rows_text",
]

#: The parts that one call rules on. The rule of the critic batch size
#: (#2804): 16,384 tokens, a quarter of the smallest strong-tier output
#: ceiling, divided by the highest measured output for each part. The
#: highest is 1,128 tokens, thinking included (``extract`` on
#: ``gemini-3.8-flash``, case 01), so 16,384 / 1,128 = 14.5.
DIAGRAM_BATCH_PARTS = 14

#: The most parts that the diagrams of one job on this path may give: nodes,
#: groups and edge pairs together. A group that is no trust zone gives no
#: element, so this limit is twice the element limit, and the element check
#: (:func:`fewest_elements`) refuses what the gate refuses.
#: :func:`~katra.prompt_bounds.check_diagram_size` refuses a job above it.
MAX_DIAGRAM_PARTS = 2 * MAX_ELEMENTS

#: The most batches of one job on this path, so the most calls of ``extract``.
MAX_DIAGRAM_BATCHES = math.ceil(MAX_DIAGRAM_PARTS / DIAGRAM_BATCH_PARTS)


def extracts_in_batches(extraction_format: ExtractionFormat | None) -> bool:
    """Whether ``extract`` answers a diagram job in batches on the transport
    ``extraction_format``: only on the ``full`` transport (ADR 0173). A
    ``compact-v4`` deployment, and a graph that extracts nothing, keep one
    call."""
    return extraction_format == FULL_FORMAT


#: The placeholder of ``prompts/extract-diagram.md`` that holds the rows of
#: one batch. Each call renders its own; it is no state key.
ROWS_KEY = "diagram_rows"

#: The name of the trust boundary that code writes for a diagram whose groups
#: the model rules no trust zone, where the diagram's label has no slug: the
#: validity gate needs at least one boundary, and ``prompts/extract.md`` rule 2
#: asks for one that covers the system.
SYSTEM_ZONE_NAME = "system"

#: The ID of the trust boundary that code writes to cover the system, on a
#: diagram whose label has no slug and on a merge where no unit states one.
SYSTEM_ZONE_ID = f"{TrustBoundary.id_prefix}:{SYSTEM_ZONE_NAME}"

#: The description of the one trust boundary of a diagram that draws none. A
#: page shows it.
DIAGRAM_ZONE_DESCRIPTION = (
    "The diagram draws no trust boundary, so one trust boundary holds each"
    " element that it draws."
)

PartKind = Literal["node", "group", "edge"]
#: The direction that a row gives an edge with two arrowheads or none: one
#: flow from source to target, one from target to source, or one flow each
#: way. Each is an :data:`~katra.diagrams.Arrow`, read through
#: :data:`~katra.validation.ARROW_DIRECTIONS`.
EdgeDirection = Literal["forward", "backward", "both"]


class DiagramAnswerError(RuntimeError):
    """The rows of a batch do not answer each part of the batch once, or a
    part has no name that an ID can name."""


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str = Field(max_length=20)


class NodeRow(_Row):
    """What the model decides about one node."""

    #: The type of the node (:data:`~katra.validation.TYPE_CLASSES`).
    type: KnownElementType
    type_stated: bool
    entity_kind: EntityKind
    interface_kind: InterfaceKind
    technology: str = Field(max_length=ATTRIBUTE_VALUE_MAX_CHARS)
    assets: list[AssetTag] = Field(max_length=6)


class GroupRow(_Row):
    """What the model decides about one group."""

    trust_zone: bool
    kind: BoundaryKind
    name: str = Field(max_length=NAME_MAX_CHARS)


class EdgeRow(_Row):
    """What the model decides about one edge."""

    direction: EdgeDirection
    protocol: str = Field(max_length=ATTRIBUTE_VALUE_MAX_CHARS)
    operations: Operations
    assets: list[AssetTag] = Field(max_length=6)
    name: str = Field(default="", max_length=NAME_MAX_CHARS)
    source: str = Field(default="", max_length=20)
    target: str = Field(default="", max_length=20)


class DiagramRows(BaseModel):
    """One batch's answer: one row for each part of the batch."""

    model_config = ConfigDict(extra="forbid")

    nodes: list[NodeRow] = Field(default_factory=list)
    groups: list[GroupRow] = Field(default_factory=list)
    edges: list[EdgeRow] = Field(default_factory=list)

    def by_ref(self) -> dict[str, NodeRow | GroupRow | EdgeRow]:
        """Each row by its ref. Raises :class:`DiagramAnswerError` where two
        rows give one ref."""
        rows: list[NodeRow | GroupRow | EdgeRow] = [
            *self.nodes,
            *self.groups,
            *self.edges,
        ]
        found = {row.ref: row for row in rows}
        if len(found) != len(rows):
            raise DiagramAnswerError("two rows of one batch give one ref")
        return found


@dataclass(frozen=True)
class DrawnPart:
    """One part that a row answers: a node, a group, or one edge pair.

    ``index`` is the part's index in its structure, and for an edge the
    index of the edge line in :attr:`DiagramStructure.edges`; ``pair`` is the
    pair's place in that line's ``ends``.
    """

    ref: str
    kind: PartKind
    label: str
    structure: DiagramStructure
    index: int
    pair: int = 0


def node_slugs(label: str) -> list[str]:
    """The slug of each name of a node with ``label``
    (:func:`~katra.diagrams.node_names`) that has one, in order: the gate's
    key of each name."""
    return [
        slug for name in node_names(label) if (slug := slug_or_none(name)) is not None
    ]


class Roots:
    """Sets of keys that :meth:`join` joins (union-find, with the path
    halved): the one join of the groups of the merge and of the nodes that
    share a slug."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}

    def root(self, key: str) -> str:
        """The key that stands for the set of ``key``."""
        parent = self._parent
        while parent.setdefault(key, key) != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def join(self, key: str, other: str) -> None:
        """Join the set of ``other`` to the set of ``key``."""
        self._parent[self.root(other)] = self.root(key)

    def met(self) -> list[str]:
        """Each key that a call met, in the order that the calls met them."""
        return list(self._parent)


def fewest_elements(structures: Iterable[DiagramStructure]) -> int:
    """The fewest elements that a model of these diagrams can hold and pass
    the gate of ADR 0121.

    Each node needs an element whose name is one of its
    :func:`~katra.diagrams.node_names`, compared as
    :func:`~katra.system_model.slug_or_none` spells them, which is the gate's
    key. Two nodes can share an element only where their names share a slug,
    so the nodes fall into groups that share no slug, and each group needs one
    element at least. Each edge between two nodes needs a flow between their
    elements, so each pair of groups that an edge joins needs one flow at
    least. A node with no name that has a slug is a group of its own.
    """
    roots = Roots()
    root = roots.root
    keys: dict[tuple[int, int], str] = {}
    for structure in structures:
        for index, part in enumerate(structure.parts):
            if part.type != "node":
                continue
            slugs = node_slugs(structure.name(index))
            key = slugs[0] if slugs else f"{id(structure)}:{index}"
            for slug in slugs[1:]:
                roots.join(key, slug)
            keys[id(structure), index] = key
    edges = {
        frozenset((root(keys[id(s), source]), root(keys[id(s), target])))
        for s in structures
        for line in s.edges
        for source, target in line.ends
        if (id(s), source) in keys and (id(s), target) in keys
    }
    return len({root(key) for key in keys.values()}) + len(edges)


def drawn_parts(structures: Mapping[str, DiagramStructure]) -> list[DrawnPart]:
    """Each part that a row answers, in diagram order: the nodes and groups of
    each diagram, then its edge pairs. A junction takes no row."""
    parts: list[DrawnPart] = []
    for structure in structures.values():
        for index, part in enumerate(structure.parts):
            if part.type != "junction":
                kind: PartKind = part.type
                ref = f"p{len(parts) + 1}"
                parts.append(
                    DrawnPart(ref, kind, structure.name(index), structure, index)
                )
        for index, edges in enumerate(structure.edges):
            label = "" if edges.label is None else structure.labels[edges.label]
            for pair in range(len(edges.ends)):
                ref = f"p{len(parts) + 1}"
                parts.append(DrawnPart(ref, "edge", label, structure, index, pair))
    return parts


def batches(parts: Sequence[DrawnPart]) -> list[list[DrawnPart]]:
    """``parts`` in order, cut into batches of :data:`DIAGRAM_BATCH_PARTS`.

    **The one reader of the batch size.** Each part goes to exactly one batch.
    """
    size = DIAGRAM_BATCH_PARTS
    return [list(parts[start : start + size]) for start in range(0, len(parts), size)]


#: The nodes that each edge end that is a group or a junction may stand for,
#: by the identity of its structure and its part index.
EndChoices = dict[tuple[int, int], list[DrawnPart]]


def end_choices(parts: Sequence[DrawnPart]) -> EndChoices:
    """The nodes that each group end and each junction end may stand for,
    read once over ``parts``.

    A group end may stand for a node that the group holds, at any depth. A
    junction end may stand for a node that an edge of the diagram joins to
    the junction.
    """
    choices: dict[tuple[int, int], dict[str, DrawnPart]] = {}
    nodes = {
        (id(part.structure), part.index): part for part in parts if part.kind == "node"
    }
    for (key, index), node in nodes.items():
        for group in _groups_above(node.structure, index):
            choices.setdefault((key, group), {})[node.ref] = node
    for part in parts:
        if part.kind != "edge":
            continue
        structure = part.structure
        pair = structure.edges[part.index].ends[part.pair]
        for end, other in (pair, pair[::-1]):
            joined = nodes.get((id(structure), other))
            if structure.parts[end].type == "junction" and joined is not None:
                choices.setdefault((id(structure), end), {})[joined.ref] = joined
    return {key: list(found.values()) for key, found in choices.items()}


def _choices_of(
    choices: EndChoices, structure: DiagramStructure, index: int
) -> list[DrawnPart] | None:
    """The nodes that the edge end ``index`` may stand for, or ``None`` where
    the end is a node itself."""
    if structure.parts[index].type == "node":
        return None
    return choices.get((id(structure), index), [])


def _groups_above(structure: DiagramStructure, index: int) -> list[int]:
    """The group parts that hold the part at ``index``, nearest first."""
    above: list[int] = []
    group = structure.parts[index].group
    while group is not None and group not in above:
        above.append(group)
        group = structure.parts[group].group
    return above


def _line(part: DrawnPart) -> int | None:
    """The diagram line of ``part``."""
    if part.kind == "edge":
        return part.structure.edges[part.index].line
    return part.structure.parts[part.index].line


def rows_text(batch: Sequence[DrawnPart], choices: EndChoices) -> str:
    """The table that one batch's call reads: one line for each part of the
    batch, as JSON. ``choices`` is :func:`end_choices` over every part of the
    job, which an edge end that is a group or a junction chooses from.

    An edge row names each end, and each node that an end can stand for, by
    its diagram ID, which the diagram text and the structure both hold, and
    never by its label. So the row of an edge does not grow with the labels of
    the nodes that a group holds.
    """
    lines = []
    for part in batch:
        row: dict[str, object] = {
            "ref": part.ref,
            "part": part.kind,
            "label": part.label,
            "line": _line(part),
        }
        structure = part.structure
        if part.kind == "node":
            row["icon"] = structure.parts[part.index].shape
        elif part.kind == "edge":
            edges = structure.edges[part.index]
            source, target = edges.ends[part.pair]
            row["arrow"] = edges.arrow
            for side, end in (("source", source), ("target", target)):
                row[side] = structure.parts[end].id
                listed = _choices_of(choices, structure, end)
                if listed is not None:
                    row[f"{side}_choices"] = [
                        [choice.ref, structure.parts[choice.index].id]
                        for choice in listed
                    ]
        lines.append(row)
    return "\n".join(json.dumps(row, ensure_ascii=False) for row in lines)


def batch_rows(parts: Sequence[DrawnPart]) -> list[str]:
    """The fenced rows text of each batch of ``parts``, in batch order: what
    each call reads in place of :data:`ROWS_KEY`. The model callback of
    ``extract`` sends them, and the admission counts them."""
    choices = end_choices(parts)
    return [fenced(rows_text(batch, choices)) for batch in batches(parts)]


def checked_rows(
    batch: Sequence[DrawnPart], answer: DiagramRows
) -> dict[str, NodeRow | GroupRow | EdgeRow]:
    """The rows of ``answer``, each checked to answer a part of ``batch`` of its
    kind, and each part of ``batch`` answered once.

    Raises :class:`DiagramAnswerError` where a row names a part that is not in
    the batch, a row of the wrong kind answers a part, or a part has no row.
    """
    rows = answer.by_ref()
    kinds: Mapping[PartKind, type[NodeRow | GroupRow | EdgeRow]] = {
        "node": NodeRow,
        "group": GroupRow,
        "edge": EdgeRow,
    }
    wanted = {part.ref: part for part in batch}
    strays = sorted(set(rows) - set(wanted))
    missing = sorted(set(wanted) - set(rows))
    wrong = sorted(
        ref
        for ref, row in rows.items()
        if ref in wanted and not isinstance(row, kinds[wanted[ref].kind])
    )
    if strays or missing or wrong:
        raise DiagramAnswerError(
            "the rows of a batch do not answer each of its parts once:"
            f" no row for {missing}, rows for parts outside the batch {strays},"
            f" rows of the wrong kind for {wrong}"
        )
    return rows


def _span(value: str, label: str) -> str:
    """``value`` where it is a span of ``label``, else ``unknown``."""
    text = value.strip()
    if text and text.casefold() != UNKNOWN and text.casefold() in label.casefold():
        return text
    return UNKNOWN


E = TypeVar("E", bound=Element)


def _derived(element: E) -> E:
    """``element`` with the ID that its type, name and endpoints derive. Code
    builds each element under a stand-in ID of its part's ref first."""
    element.id = derive_element_id(element)
    return element


def _slugged(part: DrawnPart) -> bool:
    """Whether a name from the label of ``part`` has a slug."""
    return bool(node_slugs(part.label))


def _name(label: str, written: str = "") -> str:
    """The name of a part with ``label``: the part of the label before its
    first colon or bracket, else the whole label, else the name ``written``
    that a row gives an edge or a group. Raises :class:`DiagramAnswerError`
    where none has an ASCII letter or digit."""
    for name in (*reversed(node_names(label)), written.strip()):
        if slug_or_none(name) is not None:
            return name[:NAME_MAX_CHARS]
    raise DiagramAnswerError(
        f"the part {label!r} has no name with an ASCII letter or digit"
    )


def _excerpt(text: str, line: int | None, fallback: str) -> str:
    """The diagram line ``line`` of ``text``, as written and trimmed, or
    ``fallback`` where the parse gives no line."""
    lines = text.split("\n")
    quoted = lines[line - 1].strip() if line and line <= len(lines) else ""
    return (quoted or fallback)[:EXCERPT_MAX_CHARS]


def _unknown() -> ElementControl:
    return ElementControl(state="unknown")


#: The basis of the Assumption on a type that the diagram does not state.
_TYPE_BASIS = (
    "The diagram states no type for this node: no comment states a shape"
    " convention and no icon names a kind, so the type is judged from its"
    " label and its edges."
)


@dataclass
class _Build:
    """The model under construction. An element or a flow that two parts give
    under one ID is written once, as the first part gives it."""

    choices: EndChoices
    texts: Mapping[str, str]
    labels: dict[int, str]
    elements: dict[str, ExternalEntity | Process | DataStore] = field(
        default_factory=dict
    )
    boundaries: dict[str, TrustBoundary] = field(default_factory=dict)
    flows: dict[str, DataFlow] = field(default_factory=dict)
    assumptions: dict[str, Assumption] = field(default_factory=dict)
    node_ids: dict[tuple[int, int], str] = field(default_factory=dict)
    zone_ids: dict[tuple[int, int], str] = field(default_factory=dict)
    #: The label of the diagram that first draws each element.
    drawn_in: dict[str, str] = field(default_factory=dict)

    def citation(
        self, part: DrawnPart, line: int | None, fallback: str
    ) -> tuple[str, str]:
        """The excerpt and the label of a part on diagram line ``line``."""
        label = self.labels[id(part.structure)]
        return _excerpt(self.texts[label], line, fallback), label

    def zone(self, part: DrawnPart, row: GroupRow) -> None:
        """A trust boundary for a group that the row rules a trust zone."""
        if not row.trust_zone:
            return
        name = row.name.strip()
        spans = name.casefold() in part.label.casefold()
        if not (slug_or_none(name) is not None and (spans or not _slugged(part))):
            name = _name(part.label)
        drawn = part.structure.parts[part.index]
        excerpt, label = self.citation(part, drawn.line, drawn.id)
        zone = self.own_zone(
            TrustBoundary(
                id=f"{TrustBoundary.id_prefix}:{part.ref}",
                name=name,
                kind=row.kind,
                citations=[Citation(excerpt=excerpt, label=label)],
            )
        )
        self.zone_ids[id(part.structure), part.index] = zone.id

    def own_zone(self, zone: TrustBoundary) -> TrustBoundary:
        """``zone`` under an ID that no other zone of the model holds.

        Each group that the model rules a zone, and each diagram with no zone,
        gives a zone of its own. Where its name derives an ID that another
        zone already holds, it takes the first free name of ``<name> 2``,
        ``<name> 3`` and so on, so two parts never merge into one zone.
        """
        base, number = zone.name, 1
        zone = _derived(zone)
        while zone.id in self.boundaries:
            number += 1
            # Room for the number, which a job of fewer than 10**9 zones holds.
            zone.name = f"{base[: NAME_MAX_CHARS - 10]} {number}"
            zone = _derived(zone)
        self.boundaries[zone.id] = zone
        return zone

    def node(self, part: DrawnPart, row: NodeRow) -> None:
        """The element of a node, in the nearest group above it that is a
        trust zone."""
        structure = part.structure
        drawn = structure.parts[part.index]
        name = _name(part.label)
        zone = next(
            (
                self.zone_ids[id(structure), group]
                for group in _groups_above(structure, part.index)
                if (id(structure), group) in self.zone_ids
            ),
            UNKNOWN,
        )
        description = part.label[:DESCRIPTION_MAX_CHARS] if part.label != name else ""
        assets: list[str] = list(dict.fromkeys(row.assets))
        excerpt, label = self.citation(part, drawn.line, drawn.id)
        prefix = TYPE_CLASSES[row.type].id_prefix
        element_id = f"{prefix}:{part.ref}"
        element: ExternalEntity | Process | DataStore
        if row.type == "external_entity":
            element = ExternalEntity(
                id=element_id,
                name=name,
                description=description,
                assets=assets,
                kind=row.entity_kind,
                trust_zone=zone,
                citations=[Citation(excerpt=excerpt, label=label)],
            )
        elif row.type == "process":
            element = Process(
                id=element_id,
                name=name,
                description=description,
                assets=assets,
                technology=_span(row.technology, part.label),
                trust_zone=zone,
                exposure="unknown",
                interface_kind=row.interface_kind,
                citations=[Citation(excerpt=excerpt, label=label)],
            )
        else:
            element = DataStore(
                id=element_id,
                name=name,
                description=description,
                assets=assets,
                technology=_span(row.technology, part.label),
                trust_zone=zone,
                data_classification=UNKNOWN,
                encryption_at_rest=_unknown(),
                citations=[Citation(excerpt=excerpt, label=label)],
            )
        element_id = _derived(element).id
        self.elements.setdefault(element_id, element)
        self.drawn_in.setdefault(element_id, label)
        self.node_ids[id(structure), part.index] = element_id
        if not row.type_stated and element_id not in self.assumptions:
            self.assumptions[element_id] = Assumption(
                assumption=f"{name} is modelled as a {ELEMENT_TYPE_NOUNS[prefix]}.",
                element_id=element_id,
                attribute=ELEMENT_TYPE_ATTRIBUTE,
                basis=_TYPE_BASIS,
            )

    def end(self, part: DrawnPart, index: int, chosen: str) -> str | None:
        """The element at the edge end ``index``: its node's element, or the
        element of the node that the row chooses for a group or a junction."""
        structure = part.structure
        choices = _choices_of(self.choices, structure, index)
        if choices is None:
            return self.node_ids.get((id(structure), index))
        pick = next((choice for choice in choices if choice.ref == chosen), None)
        if pick is None:
            return None
        return self.node_ids.get((id(pick.structure), pick.index))

    def edge(self, part: DrawnPart, row: EdgeRow) -> None:
        """The data flows of one edge pair: one in the direction of its arrow,
        or as the row decides for an edge with two arrowheads or none."""
        edges = part.structure.edges[part.index]
        first, second = edges.ends[part.pair]
        source = self.end(part, first, row.source)
        target = self.end(part, second, row.target)
        if source is None or target is None:
            return
        name = _name(part.label, row.name)
        arrow = row.direction if runs_either_way(edges.arrow) else edges.arrow
        ahead, behind = ARROW_DIRECTIONS[arrow]
        pairs = [(source, target)] * ahead + [(target, source)] * behind
        excerpt, label = self.citation(part, edges.line, part.structure.parts[first].id)
        for start, finish in pairs:
            flow = DataFlow(
                id=f"{DataFlow.id_prefix}:{part.ref}",
                name=name,
                description=part.label[:DESCRIPTION_MAX_CHARS]
                if part.label != name
                else "",
                assets=list(dict.fromkeys(row.assets)),
                source=start,
                destination=finish,
                protocol=_span(row.protocol, part.label),
                authentication=_unknown(),
                data_description=UNKNOWN,
                encryption_in_transit=_unknown(),
                operations=row.operations,
                citations=[Citation(excerpt=excerpt, label=label)],
            )
            flow = _derived(flow)
            self.flows.setdefault(flow.id, flow)

    def system_zone(self, label: str) -> None:
        """One network zone that holds each element that the diagram ``label``
        draws first, for a diagram whose groups are no trust zone. It takes the
        diagram's label as its name where the label has a slug, and cites the
        first diagram line."""
        name = label if slug_or_none(label) is not None else SYSTEM_ZONE_NAME
        zone = TrustBoundary(
            id=SYSTEM_ZONE_ID,
            name=name[:NAME_MAX_CHARS],
            kind="network",
            description=DIAGRAM_ZONE_DESCRIPTION,
            citations=[
                Citation(
                    excerpt=diagram_header(self.texts[label])[:EXCERPT_MAX_CHARS],
                    label=label,
                )
            ],
        )
        zone = self.own_zone(zone)
        for element_id, element in self.elements.items():
            if self.drawn_in[element_id] == label and element.trust_zone == UNKNOWN:
                element.trust_zone = zone.id

    def model(self) -> SystemModel:
        elements = list(self.elements.values())
        return SystemModel(
            external_entities=[e for e in elements if isinstance(e, ExternalEntity)],
            processes=[e for e in elements if isinstance(e, Process)],
            data_stores=[e for e in elements if isinstance(e, DataStore)],
            data_flows=list(self.flows.values()),
            trust_boundaries=list(self.boundaries.values()),
            assumptions=list(self.assumptions.values()),
        )


def build_model(
    structures: Mapping[str, DiagramStructure],
    texts: Mapping[str, str],
    rows: Mapping[str, NodeRow | GroupRow | EdgeRow],
) -> SystemModel:
    """The System Model of the diagrams, from their structure and the rows.

    ``texts`` holds each diagram's text by label, and ``rows`` the checked
    row of each part of :func:`drawn_parts`. Code builds the zones first, then
    the elements in them, then the flows between the elements.
    """
    parts = drawn_parts(structures)
    labels = {id(structure): label for label, structure in structures.items()}
    build = _Build(end_choices(parts), texts, labels)
    for part in parts:
        row = rows[part.ref]
        if isinstance(row, GroupRow):
            build.zone(part, row)
    for part in parts:
        row = rows[part.ref]
        if isinstance(row, NodeRow):
            build.node(part, row)
    for part in parts:
        row = rows[part.ref]
        if isinstance(row, EdgeRow):
            build.edge(part, row)
    zoned = {key for key, _ in build.zone_ids}
    for label, structure in structures.items():
        if id(structure) not in zoned:
            build.system_zone(label)
    return build.model()
