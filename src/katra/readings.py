"""A **Reading**: a model's typed DFD of one diagram image (ADRs 0162, 0164).

Each name, attribute and data text of a reading is a plain name
(:func:`~katra.characters.plain_name`): one line, with no emoji and no
control, formatting or invisible character. :func:`flatten` takes each such
character out of the model's read, and a :class:`TypedDfd` refuses one. A
read whose names the removal empties, or makes equal, fails the flatten.

A model reads an image into an :class:`ImageRead`. That schema keeps the
groups that the model sees, nested ones and plain ones too, and each edge end
at a node or at a group. :func:`flatten` then applies the fixed rules that
ADR 0162 gives to code, so the person reviews a :class:`TypedDfd` with flat
trust boundaries only:

- a ``trust_zone`` group and a ``network`` group are each a trust boundary
  (:data:`GROUP_RULES`);
- each node takes the nearest trust boundary group that contains it, and a
  node with none is unplaced;
- each plain group goes, and an edge end at a plain group moves to that
  group's nearest trust boundary group;
- an edge end at a trust boundary, or at a plain group with no trust boundary
  group above it, points at the one element in it. Where it holds no element,
  code adds one element named after it, unless an element already holds that
  name: an ``external_entity`` in a network, else an ``unknown`` element.
  :func:`require_confirmable` refuses the reading until the person accepts,
  changes or deletes each added element. Otherwise the end stays open for the
  person, and :func:`require_confirmable` refuses the reading until the person
  points it at an element.

The draft marks each end that these rules pointed or left open, and each
element that they added, so the review page can list them. :func:`confirmed`
drops the marks.

:func:`reading_mermaid` writes a confirmed reading as the Mermaid text of its
Source, with the parts of :mod:`katra.mermaid_labels`. :func:`shaped_node`
draws an element in the shape of its type, for the model diagram too.

The module imports no module that imports :mod:`katra.sources`, because a
:class:`~katra.sources.Source` carries a :class:`SourceReading`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from operator import attrgetter
from typing import Annotated, Literal, NamedTuple, Self
from uuid import uuid4

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from katra.characters import as_plain_name, plain_name, without_emoji
from katra.images import Size
from katra.mermaid_labels import (
    SHAPE_CONVENTION,
    flowchart_head,
    mermaid_label,
    with_detail,
)
from katra.model_size import (
    ATTRIBUTE_VALUE_MAX_CHARS,
    DATA_DESCRIPTION_MAX_CHARS,
    MAX_ELEMENTS,
    NAME_MAX_CHARS,
)
from katra.parsing import Sha256Hex

__all__ = [
    "DIRECT_READING_LIFETIME",
    "ELEMENT_COLUMNS",
    "FLOW_COLUMNS",
    "GROUP_RULES",
    "MAX_READ_ITEMS",
    "READING_ID",
    "RETRY_CAN_SUCCEED",
    "DfdBoundary",
    "DfdElement",
    "DfdEnd",
    "DfdFlow",
    "DirectImage",
    "Direction",
    "DrawnKind",
    "ElementType",
    "EndKind",
    "EndMark",
    "EndSide",
    "GroupKind",
    "ImageFacts",
    "ImageRead",
    "KnownElementType",
    "NotConfirmable",
    "OpenGroup",
    "ReadingRefusal",
    "ReadingRefusalCause",
    "ReadingRow",
    "SourceReading",
    "TypedDfd",
    "confirmed",
    "dfd_text",
    "flatten",
    "is_reading_id",
    "json_row",
    "json_table",
    "new_reading_id",
    "reading_mermaid",
    "reading_nodes",
    "require_confirmable",
    "shaped_node",
]

#: The type of an element that the image shows.
KnownElementType = Literal["external_entity", "process", "data_store"]
#: The type of an element, or ``unknown`` where the image shows none.
ElementType = Literal[KnownElementType, "unknown"]
#: What a group of the image is: a trust zone, a network that a cloud shape
#: stands for (such as the Internet), or a plain group that changes no
#: analysis.
GroupKind = Literal["trust_zone", "group", "network"]
#: The arrowheads of an edge: one way, two ways, or none.
Direction = Literal["one_way", "two_ways", "none"]


class GroupRule(NamedTuple):
    """What the flatten does with a group of one kind: whether the group is a
    trust boundary, and the type of the element that the edge-end rules add
    where a data flow ends at the group and it holds no element."""

    is_trust_boundary: bool
    added_type: ElementType


#: **The one rule of each group kind**. Code types the element of an empty
#: network as an external entity; the model judges only that the cloud is a
#: network. The person sets the type of any other added element.
GROUP_RULES: dict[GroupKind, GroupRule] = {
    "trust_zone": GroupRule(is_trust_boundary=True, added_type="unknown"),
    "network": GroupRule(is_trust_boundary=True, added_type="external_entity"),
    "group": GroupRule(is_trust_boundary=False, added_type="unknown"),
}
#: Why an image holds no DFD.
NoDfdReason = Literal["not_a_diagram", "other_diagram", "unreadable", "other"]
#: Who wrote an item: the reading, or the person in the review. The store
#: decides it from the draft of the model's read
#: (:func:`~katra.reading_origins.decided_origins`); a request cannot set it.
ItemOrigin = Literal["read", "added"]
#: The state of a reading row.
ReadingState = Literal["draft", "confirmed"]

#: The most nodes, groups or edges of one read: the System Model's element
#: limit.
MAX_READ_ITEMS = MAX_ELEMENTS

#: The shape of a reading ID: it carries its type, as a job ID does.
READING_ID = r"^reading-[0-9a-f]{32}$"


def is_reading_id(value: str) -> bool:
    """Whether ``value`` has the shape of a reading ID (:data:`READING_ID`)."""
    return re.fullmatch(READING_ID, value) is not None


def new_reading_id() -> str:
    """A new reading ID, of the shape :data:`READING_ID`."""
    return f"reading-{uuid4().hex}"


#: How long a direct upload's reading row lasts (ADR 0164).
DIRECT_READING_LIFETIME = timedelta(hours=24)

_Name = Annotated[str, Field(min_length=1, max_length=NAME_MAX_CHARS)]
_Attribute = Annotated[str, Field(max_length=ATTRIBUTE_VALUE_MAX_CHARS)]
_Data = Annotated[str, Field(max_length=DATA_DESCRIPTION_MAX_CHARS)]


#: The texts of a reading: the same limits as the model's read, and plain
#: names (:func:`~katra.characters.plain_name`).
_PlainName = Annotated[_Name, AfterValidator(plain_name)]
_PlainAttribute = Annotated[_Attribute, AfterValidator(plain_name)]
_PlainData = Annotated[_Data, AfterValidator(plain_name)]


class _Shape(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _unique(names: Sequence[str], what: str) -> None:
    """Raise :class:`ValueError` where ``names`` repeats one."""
    if len(set(names)) != len(names):
        raise ValueError(f"each {what} name is unique")


class ReadNode(_Shape):
    """A box of the image: its name, its innermost group and whether the
    image states the name."""

    name: _Name
    technology: _Attribute
    type: ElementType
    group: _Name | None
    name_stated: bool


class ReadGroup(_Shape):
    """A group of the image, inside the group ``parent`` or none."""

    name: _Name
    kind: GroupKind
    parent: _Name | None
    name_stated: bool


class ReadEnd(_Shape):
    """One end of an edge: a node or a group, by its name."""

    kind: Literal["node", "group"]
    name: _Name


class ReadEdge(_Shape):
    """A line of the image between two ends."""

    source: ReadEnd
    target: ReadEnd
    direction: Direction
    data: _Data
    protocol: _Attribute


class ImageRead(_Shape):
    """The model's output for one image: a DFD, or why it holds none.

    The schema states no item limit on ``nodes``, ``groups`` and ``edges``,
    because a Vendor refuses a cap on a root array of objects
    (``tests/test_vendor_neutrality.py``). A validator holds each list to
    :data:`MAX_READ_ITEMS` instead.
    """

    outcome: Literal["dfd", "no_dfd"]
    reason: NoDfdReason | None = None
    note: _Data = ""
    nodes: tuple[ReadNode, ...] = ()
    groups: tuple[ReadGroup, ...] = ()
    edges: tuple[ReadEdge, ...] = ()

    @model_validator(mode="after")
    def _each_list_is_bounded(self) -> Self:
        for what, items in (
            ("nodes", self.nodes),
            ("groups", self.groups),
            ("edges", self.edges),
        ):
            if len(items) > MAX_READ_ITEMS:
                raise ValueError(f"{len(items)} {what}, over {MAX_READ_ITEMS}")
        return self

    @model_validator(mode="after")
    def _outcome_holds_its_fields(self) -> Self:
        if self.outcome == "dfd" and self.reason is not None:
            raise ValueError("a DFD states no reason")
        if self.outcome == "no_dfd":
            if self.reason is None:
                raise ValueError("an image with no DFD states a reason")
            if self.nodes or self.groups or self.edges:
                raise ValueError("an image with no DFD holds no node, group or edge")
            if self.reason == "other" and not self.note.strip():
                raise ValueError("the reason 'other' requires the note")
        return self

    @model_validator(mode="after")
    def _each_reference_names_one_item(self) -> Self:
        _unique([node.name for node in self.nodes], "node")
        _unique([group.name for group in self.groups], "group")
        nodes = {node.name for node in self.nodes}
        parents = {group.name: group.parent for group in self.groups}
        named = [node.group for node in self.nodes] + list(parents.values())
        named += [
            end.name
            for edge in self.edges
            for end in (edge.source, edge.target)
            if end.kind == "group"
        ]
        if any(name is not None and name not in parents for name in named):
            raise ValueError("a reference names no group")
        if any(
            end.kind == "node" and end.name not in nodes
            for edge in self.edges
            for end in (edge.source, edge.target)
        ):
            raise ValueError("an edge end names no node")
        for start, parent in parents.items():
            seen = {start}
            at = parent
            while at is not None:
                if at in seen:
                    raise ValueError("the parents of a group make a cycle")
                seen.add(at)
                at = parents[at]
        return self


class DfdElement(_Shape):
    """An element of a reading, in the trust boundary it names or in none."""

    name: _PlainName
    technology: _PlainAttribute
    type: ElementType
    trust_boundary: _PlainName | None
    name_stated: bool
    origin: ItemOrigin


class DfdBoundary(_Shape):
    """A trust boundary of a reading."""

    name: _PlainName
    name_stated: bool
    origin: ItemOrigin


#: What the image drew an open end at: a trust boundary or a plain group.
DrawnKind = Literal["trust_boundary", "group"]
#: What a data flow end names: an element, or, before the person points the
#: end at an element, the trust boundary or the plain group that the image
#: drew it at.
EndKind = Literal["element", DrawnKind]
#: Which end of a data flow.
EndSide = Literal["source", "destination"]

#: The most element names that the open groups of one draft list together:
#: the members of four groups of the largest size.
MAX_GROUP_MEMBERS = 4 * MAX_READ_ITEMS


class DfdEnd(_Shape):
    """One end of a data flow, by its kind and its name. An end of kind
    ``group`` names a plain group that the reading does not keep, so the
    draft lists the elements of that group in :class:`OpenGroup`."""

    kind: EndKind
    name: _PlainName


class EndMark(_Shape):
    """A draft's mark of a flow end that the edge-end rules pointed at an
    element or left open (story 11): the flow by its position, the end, and
    what the image drew the end at. A confirmed reading holds no mark (ADR
    0162)."""

    flow: int = Field(ge=0)
    end: EndSide
    drawn_kind: DrawnKind
    drawn_at: _PlainName


class OpenGroup(_Shape):
    """A plain group that an open end names, with the elements in it: the
    elements that the person can point the end at. The elements of an open
    trust boundary are the elements that name it, so no row lists them."""

    name: _PlainName
    members: tuple[_PlainName, ...] = Field(
        max_length=MAX_GROUP_MEMBERS, fail_fast=True
    )


class DfdFlow(_Shape):
    """A data flow of a reading."""

    source: DfdEnd
    destination: DfdEnd
    direction: Direction
    data: _PlainData
    protocol: _PlainAttribute
    origin: ItemOrigin


class TypedDfd(_Shape):
    """A reading's flat typed DFD. Each name is unique in its list, and each
    reference names an item of the reading."""

    trust_boundaries: tuple[DfdBoundary, ...] = Field(
        max_length=MAX_READ_ITEMS, fail_fast=True
    )
    # The edge-end rules can add one element for each group.
    elements: tuple[DfdElement, ...] = Field(
        max_length=2 * MAX_READ_ITEMS, fail_fast=True
    )
    data_flows: tuple[DfdFlow, ...] = Field(max_length=MAX_READ_ITEMS, fail_fast=True)
    #: The draft's marks of the edge-end rules: each end they pointed or left
    #: open, and each element they added. The person drops the mark of an
    #: added element, and the confirm drops the other marks.
    end_marks: tuple[EndMark, ...] = Field(
        max_length=2 * MAX_READ_ITEMS, fail_fast=True
    )
    added_elements: tuple[_PlainName, ...] = Field(
        max_length=MAX_READ_ITEMS, fail_fast=True
    )
    open_groups: tuple[OpenGroup, ...] = Field(
        max_length=MAX_READ_ITEMS, fail_fast=True
    )

    @model_validator(mode="after")
    def _each_reference_names_one_item(self) -> Self:
        elements = [element.name for element in self.elements]
        boundaries = [boundary.name for boundary in self.trust_boundaries]
        _unique(elements, "element")
        _unique(boundaries, "trust boundary")
        if any(
            element.trust_boundary not in (None, *boundaries)
            for element in self.elements
        ):
            raise ValueError("an element names no trust boundary")
        for flow in self.data_flows:
            for end in (flow.source, flow.destination):
                held = {"element": elements, "trust_boundary": boundaries}.get(end.kind)
                if held is not None and end.name not in held:
                    raise ValueError(
                        f"a flow end names no {end.kind.replace('_', ' ')}"
                    )
        if any(mark.flow >= len(self.data_flows) for mark in self.end_marks):
            raise ValueError("an end mark names no data flow")
        named = set(elements)
        if any(name not in named for name in self.added_elements):
            raise ValueError("an added element mark names no element")
        open_groups = [group.name for group in self.open_groups]
        _unique(open_groups, "open group")
        members = [name for group in self.open_groups for name in group.members]
        if len(members) > MAX_GROUP_MEMBERS:
            raise ValueError(
                f"the open groups list {len(members)} elements, over"
                f" {MAX_GROUP_MEMBERS}"
            )
        if any(name not in named for name in members):
            raise ValueError("an open group names no element")
        if any(
            end.kind == "group" and end.name not in open_groups
            for flow in self.data_flows
            for end in (flow.source, flow.destination)
        ):
            raise ValueError("a flow end names no open group")
        return self

    def open_ends(self) -> int:
        """How many flow ends are not an element."""
        return sum(
            end.kind != "element"
            for flow in self.data_flows
            for end in (flow.source, flow.destination)
        )

    def items(self) -> int:
        """How many elements, trust boundaries and data flows the reading
        holds: the count that the gate holds to
        :data:`~katra.model_size.MAX_ELEMENTS`."""
        return len(self.elements) + len(self.trust_boundaries) + len(self.data_flows)


class NotConfirmable(ValueError):
    """A reading that a person cannot confirm yet. The message tells the
    person what to change."""


def _require_distinct_normalized_names(names: Sequence[str], what: str) -> None:
    """Raise :class:`NotConfirmable` where a name of ``names`` has an empty
    normalized name, or where two of them have one normalized name. The
    gate matches a reading's names to the model's by the normalized name
    (:func:`~katra.system_model.normalize_name`)."""
    # katra.system_model imports this module through katra.sources.
    from katra.system_model import slug_or_none

    by_slug: dict[str, str] = {}
    for name in names:
        slug = slug_or_none(name)
        if slug is None:
            raise NotConfirmable(
                f"the {what} name {name!r} holds no letter A to Z and no digit,"
                " so its normalized name is empty; add a letter or a digit to"
                " the name"
            )
        first = by_slug.setdefault(slug, name)
        if first != name:
            raise NotConfirmable(
                f"the {what} names {first!r} and {name!r} have one normalized"
                f" name, {slug!r}; rename one of them"
            )


def require_confirmable(dfd: TypedDfd) -> TypedDfd:
    """``dfd``, or :class:`NotConfirmable` while a flow end is not an element,
    while an element that the edge-end rules added waits for the person, or
    while the reading holds more items than a System Model may."""
    if dfd.open_ends():
        raise NotConfirmable(
            f"{dfd.open_ends()} data flow end(s) are a trust boundary or a group;"
            " point each end at an element"
        )
    if dfd.added_elements:
        raise NotConfirmable(
            "the reading added these elements where a data flow ends at an empty"
            f" trust boundary or group: {', '.join(dfd.added_elements)}; accept,"
            " change or delete each one"
        )
    if dfd.items() > MAX_ELEMENTS:
        raise NotConfirmable(
            f"the reading holds {dfd.items()} elements, trust boundaries and data"
            f" flows, over the {MAX_ELEMENTS} that a model may hold; delete some"
            " of them, or split the diagram"
        )
    return dfd


def confirmed(dfd: TypedDfd) -> TypedDfd:
    """``dfd`` as a person confirms it: :func:`require_confirmable`, then
    with no mark of the edge-end rules, because a confirmed end is the
    person's claim (ADR 0162).

    The confirm also refuses an element name or a trust boundary name with
    an empty normalized name, and two names of one list with one normalized
    name. Only the confirm reads this rule, so a stored confirmed reading
    still loads."""
    require_confirmable(dfd)
    _require_distinct_normalized_names(
        [element.name for element in dfd.elements], "element"
    )
    _require_distinct_normalized_names(
        [boundary.name for boundary in dfd.trust_boundaries], "trust boundary"
    )
    return dfd.model_copy(
        update={"end_marks": (), "added_elements": (), "open_groups": ()}
    )


def _require_confirmed(dfd: TypedDfd) -> None:
    """Raise :class:`ValueError` unless ``dfd`` is a confirmed reading."""
    require_confirmable(dfd)
    if dfd.end_marks or dfd.added_elements or dfd.open_groups:
        raise ValueError("a confirmed reading holds no mark of the edge-end rules")


def _as_plain(value: object) -> object:
    """``value`` with each string in it a plain name: each emoji removed
    (:func:`~katra.characters.without_emoji`), then each other character that
    a plain name refuses taken out (:func:`~katra.characters.as_plain_name`),
    and the string stripped."""
    if isinstance(value, str):
        return as_plain_name(without_emoji(value)[0]).strip()
    if isinstance(value, dict):
        return {key: _as_plain(each) for key, each in value.items()}
    if isinstance(value, list):
        return [_as_plain(each) for each in value]
    return value


def flatten(read: ImageRead) -> TypedDfd:
    """The flat typed DFD of a DFD ``read``, by the rules of this module."""
    if read.outcome != "dfd":
        raise ValueError("an image with no DFD has nothing to flatten")
    read = ImageRead.model_validate(_as_plain(read.model_dump(mode="json")))
    groups = {group.name: group for group in read.groups}

    def zone_of(name: str | None) -> str | None:
        # The parents make no cycle, so the walk ends.
        while name is not None and not GROUP_RULES[groups[name].kind].is_trust_boundary:
            name = groups[name].parent
        return name

    boundaries = tuple(
        DfdBoundary(name=group.name, name_stated=group.name_stated, origin="read")
        for group in read.groups
        if GROUP_RULES[group.kind].is_trust_boundary
    )
    elements = [
        DfdElement(
            name=node.name,
            technology=node.technology,
            type=node.type,
            trust_boundary=zone_of(node.group),
            name_stated=node.name_stated,
            origin="read",
        )
        for node in read.nodes
    ]
    stated = {group.name: group.name_stated for group in read.groups}

    added: list[str] = []

    def add(name: str, zone: str | None) -> list[str]:
        elements.append(
            DfdElement(
                name=name,
                technology="",
                type=GROUP_RULES[groups[name].kind].added_type,
                trust_boundary=zone,
                name_stated=stated[name],
                origin="read",
            )
        )
        added.append(name)
        return [name]

    group_nodes: dict[str, list[str]] = {}

    def in_group(name: str) -> list[str]:
        # Each node whose chain of groups passes ``name``, walked once for
        # each group.
        if name not in group_nodes:
            group_nodes[name] = []
            for node in read.nodes:
                at = node.group
                while at is not None and at != name:
                    at = groups[at].parent
                if at == name:
                    group_nodes[name].append(node.name)
        return group_nodes[name]

    def members(kind: DrawnKind, name: str) -> list[str]:
        # The elements that an end drawn at ``name`` may point at. An empty
        # trust boundary or plain group gets one element named after it, of
        # the type that its kind's rule adds, unless an element already holds
        # that name.
        held = (
            [e.name for e in elements if e.trust_boundary == name]
            if kind == "trust_boundary"
            else in_group(name)
        )
        if not held and name in added:
            return [name]
        if not held and name not in {e.name for e in elements}:
            return add(name, name if kind == "trust_boundary" else None)
        return held

    marks: list[EndMark] = []
    open_groups: dict[str, OpenGroup] = {}

    def end_of(end: ReadEnd, flow: int, side: EndSide) -> DfdEnd:
        if end.kind == "node":
            return DfdEnd(kind="element", name=end.name)
        zone = zone_of(end.name)
        kind: DrawnKind = "group" if zone is None else "trust_boundary"
        name = end.name if zone is None else zone
        held = members(kind, name)
        marks.append(EndMark(flow=flow, end=side, drawn_kind=kind, drawn_at=name))
        if len(held) == 1:
            return DfdEnd(kind="element", name=held[0])
        if kind == "group":
            open_groups[name] = OpenGroup(name=name, members=tuple(held))
        return DfdEnd(kind=kind, name=name)

    flows = tuple(
        DfdFlow(
            source=end_of(edge.source, at, "source"),
            destination=end_of(edge.target, at, "destination"),
            direction=edge.direction,
            data=edge.data,
            protocol=edge.protocol,
            origin="read",
        )
        for at, edge in enumerate(read.edges)
    )
    return TypedDfd(
        trust_boundaries=boundaries,
        elements=tuple(elements),
        data_flows=flows,
        end_marks=tuple(marks),
        added_elements=tuple(added),
        open_groups=tuple(open_groups.values()),
    )


def json_row(value: object) -> str:
    """One row of a table in a prompt: JSON with no spaces."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def json_table(rows: Sequence[object]) -> str:
    """A list of rows as JSON, one row on each line: the layout of each table
    that a prompt holds beside a diagram."""
    if not rows:
        return "[]"
    return "[\n" + ",\n".join(map(json_row, rows)) + "]"


#: **The one row layout of a reading in a prompt**: each column of a row of
#: ``elements`` and of ``data_flows``, by the words that the prompt names it
#: with, and the value it reads. :func:`dfd_text` writes the rows from it,
#: and :mod:`katra.sources` writes the prompt's line about the rows from it.
ELEMENT_COLUMNS: dict[str, Callable[[DfdElement], object]] = {
    "name": attrgetter("name"),
    "technology": attrgetter("technology"),
    "type": attrgetter("type"),
    "trust boundary": attrgetter("trust_boundary"),
}
FLOW_COLUMNS: dict[str, Callable[[DfdFlow], object]] = {
    "source": attrgetter("source.name"),
    "destination": attrgetter("destination.name"),
    "direction": attrgetter("direction"),
    "data": attrgetter("data"),
    "protocol": attrgetter("protocol"),
}


def dfd_text(dfd: TypedDfd) -> str:
    """The facts of ``dfd`` that extraction reads, as JSON with one row on
    each line in the layout of :data:`ELEMENT_COLUMNS` and
    :data:`FLOW_COLUMNS`: the one render of a reading in a prompt."""
    boundaries: list[object] = [b.name for b in dfd.trust_boundaries]
    elements: list[object] = [
        [read(e) for read in ELEMENT_COLUMNS.values()] for e in dfd.elements
    ]
    flows: list[object] = [
        [read(f) for read in FLOW_COLUMNS.values()] for f in dfd.data_flows
    ]
    return (
        f'{{"trust_boundaries":{json_table(boundaries)},\n'
        f'"elements":{json_table(elements)},\n"data_flows":{json_table(flows)}}}'
    )


class ImageFacts(_Shape):
    """What a report says of the image a reading came from: the SHA-256 of
    the decoded PNG, the model that read it, and the size of the upload and
    of the PNG the model got. It names no Account (ADR 0164)."""

    sha256: Sha256Hex
    model: _Name
    source_size: Size
    sent_size: Size


#: Why a reading wrote no row: a model that reads no image (``model``), image
#: reading that is off or a decoder that cannot run (``off``), a decode of
#: the owner that runs (``busy``), a bad image at upload (``image``), a
#: decode of the stored PNG that failed at read time, such as a timeout, a
#: crash or the memory limit (``decode``), a file that is gone (``file``), a
#: spent token window (``window``), a failed call or an empty answer of the
#: model service (``vendor``), a refusal of the model (``refused``), a
#: reading past the output limit (``truncated``), an image with no DFD
#: (``no_dfd``), an answer that breaks the schema or a rule of a reading
#: (``schema``), a store that did not keep the row (``store``), and a fault
#: of the service (``fault``).
ReadingRefusalCause = Literal[
    "model",
    "off",
    "busy",
    "image",
    "decode",
    "file",
    "window",
    "vendor",
    "refused",
    "truncated",
    "no_dfd",
    "schema",
    "store",
    "fault",
]

#: Whether a second reading of the same image can give another outcome after
#: each cause (ADR 0164). A cause that gives the same outcome again, at the
#: cost of a second model call, is False: the model's own answer about the
#: image, a refusal, an output limit that only the operator can raise, and a
#: bad or missing image. The stored PNG decoded once at upload, so a decode
#: that fails at read time may read again. :attr:`ReadingRefusal.retry` is
#: its one reader.
RETRY_CAN_SUCCEED: dict[ReadingRefusalCause, bool] = {
    "model": True,
    "off": True,
    "busy": True,
    "image": False,
    "decode": True,
    "file": False,
    "window": True,
    "vendor": True,
    "refused": False,
    "truncated": False,
    "no_dfd": False,
    "schema": True,
    "store": True,
    "fault": True,
}


@dataclass(frozen=True)
class ReadingRefusal:
    """A reading that wrote no row, the message for the analyst, and its
    cause. The store keeps the refusal of the last reading of an image."""

    message: str
    cause: ReadingRefusalCause

    @property
    def retry(self) -> bool:
        """Whether "Read again" may read the image again: the one reader of
        :data:`RETRY_CAN_SUCCEED`."""
        return RETRY_CAN_SUCCEED[self.cause]


class DirectImage(_Shape):
    """An image of the analysis form that the store holds with no reading
    row (ADR 0164): its decoded PNG is an object, and the row holds its name,
    the digest and the size of the upload, and the refusal of its last
    reading where that reading failed. The ID is the reading ID that its
    reading row takes. The row lasts :data:`DIRECT_READING_LIFETIME`."""

    id: str = Field(pattern=READING_ID)
    owner_id: str = Field(min_length=1, max_length=64)
    name: _Name
    sha256: Sha256Hex
    source_size: Size
    created_at: datetime
    failure: ReadingRefusal | None

    def expired(self, now: datetime) -> bool:
        """Whether the row is past its lifetime at ``now``."""
        return now >= self.created_at + DIRECT_READING_LIFETIME


class SourceReading(_Shape):
    """The field of a ``diagram`` Source from a confirmed reading (ADR 0162):
    the typed DFD, its image, and who confirmed it when."""

    dfd: TypedDfd
    image: ImageFacts
    confirmed_by: str = Field(min_length=1, max_length=64)
    confirmed_at: datetime

    @model_validator(mode="after")
    def _each_end_is_an_element(self) -> Self:
        _require_confirmed(self.dfd)
        return self


class ReadingRow(_Shape):
    """One reading row of the job store (ADR 0164).

    A Files reading names its Owner File, and the Source takes the file's
    name as its label. A direct upload's reading names no file, holds the
    name of the uploaded image instead, and lasts
    :data:`DIRECT_READING_LIFETIME`.
    """

    id: str = Field(pattern=READING_ID)
    owner_id: str = Field(min_length=1, max_length=64)
    owner_file_id: str | None
    name: _Name | None
    state: ReadingState
    dfd: TypedDfd
    image: ImageFacts
    reserved_tokens: int = Field(ge=0)
    created_at: datetime
    confirmed_by: str | None
    confirmed_at: datetime | None

    @model_validator(mode="after")
    def _the_row_is_whole(self) -> Self:
        if (self.owner_file_id is None) == (self.name is None):
            raise ValueError("a reading names its Owner File or an image name")
        held = (self.confirmed_by is not None, self.confirmed_at is not None)
        if held != (self.state == "confirmed",) * 2:
            raise ValueError(
                "a confirmed reading names who confirmed it and when;"
                " a draft names neither"
            )
        if self.state == "confirmed":
            _require_confirmed(self.dfd)
        return self

    def expired(self, now: datetime) -> bool:
        """Whether this direct upload's row is past its lifetime."""
        return (
            self.owner_file_id is None
            and now >= self.created_at + DIRECT_READING_LIFETIME
        )

    def source_reading(self) -> SourceReading:
        """The Source field of this confirmed row."""
        if self.confirmed_by is None or self.confirmed_at is None:
            raise ValueError(f"the reading {self.id} is not confirmed")
        return SourceReading(
            dfd=self.dfd,
            image=self.image,
            confirmed_by=self.confirmed_by,
            confirmed_at=self.confirmed_at,
        )


#: What a reading's shape line adds: the shape of an element of no stated type.
_UNKNOWN_SHAPE = " id{{name}} has no stated type."

#: The shape of each element type, around a quoted label.
_SHAPES: dict[ElementType, str] = {
    "external_entity": "[{}]",
    "process": "({})",
    "data_store": "[({})]",
    "unknown": "{{{{{}}}}}",
}

#: The link of each direction of a reading's flow.
_LINKS: dict[Direction, str] = {"one_way": "-->", "two_ways": "<-->", "none": "---"}


def shaped_node(node_id: str, element_type: ElementType, text: str) -> str:
    """One node of a diagram: ``text`` as a label in the shape of
    ``element_type``."""
    return node_id + _SHAPES[element_type].format(mermaid_label(text))


def reading_nodes(dfd: TypedDfd) -> dict[str, str]:
    """Each element of a reading, by its name, as its node in
    :func:`reading_mermaid`'s text: the line that a row about the element
    quotes."""
    return {
        element.name: shaped_node(
            f"n{at}", element.type, with_detail(element.name, element.technology)
        )
        for at, element in enumerate(dfd.elements)
    }


def reading_mermaid(dfd: TypedDfd) -> str:
    """A confirmed reading's typed DFD as Mermaid ``flowchart`` text: the
    one text of a Source from a reading.

    The text has the shapes, labels, subgraphs and position IDs of
    :func:`~katra.mermaid.model_mermaid` (ADR 0162). A reading also states
    facts that a System Model does not: an element of no stated type is a
    hexagon, which the shape line names, a node's label adds its technology,
    and an edge's arrowheads state its direction. The text has no link style,
    because code derives no crossing from a reading.

    Raises :class:`ValueError` for a reading that :func:`require_confirmable`
    refuses.
    """
    require_confirmable(dfd)
    ids = {element.name: f"n{at}" for at, element in enumerate(dfd.elements)}
    nodes = reading_nodes(dfd)
    lines = flowchart_head(
        SHAPE_CONVENTION + _UNKNOWN_SHAPE,
        [
            (
                at,
                zone.name,
                [nodes[e.name] for e in dfd.elements if e.trust_boundary == zone.name],
            )
            for at, zone in enumerate(dfd.trust_boundaries)
        ],
        [nodes[e.name] for e in dfd.elements if e.trust_boundary is None],
    )
    for flow in dfd.data_flows:
        text = with_detail(flow.data, flow.protocol).strip()
        label = f"|{mermaid_label(text)}|" if text else ""
        lines.append(
            f"    {ids[flow.source.name]} {_LINKS[flow.direction]}{label}"
            f" {ids[flow.destination.name]}"
        )
    return "\n".join(lines) + "\n"
