"""A **Reading**: a model's typed DFD of one diagram image (ADRs 0162, 0164).

A reading holds no emoji, as no other stored Source does: :func:`flatten`
removes each one from the model's read, and a :class:`TypedDfd` refuses one.
A read whose names the removal empties, or makes equal, fails the flatten.

A model reads an image into an :class:`ImageRead`. That schema keeps the
groups that the model sees, nested ones and plain ones too, and each edge end
at a node or at a group. :func:`flatten` then applies the fixed rules that
ADR 0162 gives to code, so the person reviews a :class:`TypedDfd` with flat
trust boundaries only:

- each node takes the nearest ``trust_zone`` group that contains it, and a
  node with none is unplaced;
- each plain group goes, and an edge end at a plain group moves to that
  group's nearest ``trust_zone`` group;
- an edge end at a trust boundary points at the boundary's one element. At a
  boundary with no element, code adds an ``unknown`` element named after it,
  unless an element already holds that name; then the end stays for the
  person.
  With two or more, the end stays for the person, and :func:`require_confirmable`
  refuses the reading until the person points it at an element.

A plain group with no ``trust_zone`` group above it has no boundary to move an
end to. Such an end points at the one node in the group, or at one ``unknown``
element that code adds for the group, named after it and unplaced. Where an element
already holds that name, the added one takes " (2)", " (3)" and so on.

The module imports no module that imports :mod:`katra.sources`, because a
:class:`~katra.sources.Source` carries a :class:`SourceReading`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from katra.emoji import without_emoji
from katra.parsing import Sha256Hex

__all__ = [
    "DIRECT_READING_LIFETIME",
    "MAX_READ_ITEMS",
    "READING_ID",
    "DfdBoundary",
    "DfdElement",
    "DfdEnd",
    "DfdFlow",
    "Direction",
    "ElementType",
    "ImageFacts",
    "ImageRead",
    "ReadingRow",
    "SourceReading",
    "TypedDfd",
    "dfd_text",
    "flatten",
    "json_row",
    "json_table",
    "require_confirmable",
]

#: The type of an element, or ``unknown`` where the image shows none.
ElementType = Literal["external_entity", "process", "data_store", "unknown"]
#: What a group of the image is: a trust zone, or a plain group that changes
#: no analysis.
GroupKind = Literal["trust_zone", "group"]
#: The arrowheads of an edge: one way, two ways, or none.
Direction = Literal["one_way", "two_ways", "none"]
#: Why an image holds no DFD.
NoDfdReason = Literal["not_a_diagram", "other_diagram", "unreadable", "other"]
#: Who wrote an item: the reading, or the person in the review.
Origin = Literal["read", "added"]
#: The state of a reading row.
ReadingState = Literal["draft", "confirmed"]

#: The System Model's limits (``tests/test_readings.py`` holds them to it): a
#: name, a technology and a protocol, and the data of a flow.
NAME_MAX_CHARS = 200
DATA_MAX_CHARS = 1000
#: The most nodes, groups or edges of one read: the System Model's element
#: limit, which ``tests/test_readings.py`` holds to it.
MAX_READ_ITEMS = 150

#: The shape of a reading ID: it carries its type, as a job ID does.
READING_ID = r"^reading-[0-9a-f]{32}$"
#: How long a direct upload's reading row lasts (ADR 0164).
DIRECT_READING_LIFETIME = timedelta(hours=24)

_Name = Annotated[str, Field(min_length=1, max_length=NAME_MAX_CHARS)]
_Attribute = Annotated[str, Field(max_length=NAME_MAX_CHARS)]
_Data = Annotated[str, Field(max_length=DATA_MAX_CHARS)]


def _no_emoji(value: str) -> str:
    """``value``, or :class:`ValueError` where it holds an emoji: a reading
    holds none, as no other stored Source does."""
    if without_emoji(value)[1]:
        raise ValueError("holds an emoji")
    return value


#: The texts of a reading: the same limits as the model's read, and no emoji.
_PlainName = Annotated[_Name, AfterValidator(_no_emoji)]
_PlainAttribute = Annotated[_Attribute, AfterValidator(_no_emoji)]
_PlainData = Annotated[_Data, AfterValidator(_no_emoji)]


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
    """The model's output for one image: a DFD, or why it holds none."""

    outcome: Literal["dfd", "no_dfd"]
    reason: NoDfdReason | None = None
    note: _Data = ""
    nodes: tuple[ReadNode, ...] = Field(default=(), max_length=MAX_READ_ITEMS)
    groups: tuple[ReadGroup, ...] = Field(default=(), max_length=MAX_READ_ITEMS)
    edges: tuple[ReadEdge, ...] = Field(default=(), max_length=MAX_READ_ITEMS)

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
    origin: Origin


class DfdBoundary(_Shape):
    """A trust boundary of a reading."""

    name: _PlainName
    name_stated: bool
    origin: Origin


class DfdEnd(_Shape):
    """One end of a data flow: an element, or a trust boundary before the
    person points the end at an element."""

    kind: Literal["element", "trust_boundary"]
    name: _PlainName


class DfdFlow(_Shape):
    """A data flow of a reading."""

    source: DfdEnd
    destination: DfdEnd
    direction: Direction
    data: _PlainData
    protocol: _PlainAttribute
    origin: Origin


class TypedDfd(_Shape):
    """A reading's flat typed DFD. Each name is unique in its list, and each
    reference names an item of the reading."""

    trust_boundaries: tuple[DfdBoundary, ...] = Field(max_length=MAX_READ_ITEMS)
    # The edge-end rules can add one element for each group.
    elements: tuple[DfdElement, ...] = Field(max_length=2 * MAX_READ_ITEMS)
    data_flows: tuple[DfdFlow, ...] = Field(max_length=MAX_READ_ITEMS)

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
                held = elements if end.kind == "element" else boundaries
                if end.name not in held:
                    raise ValueError(
                        f"a flow end names no {end.kind.replace('_', ' ')}"
                    )
        return self

    def open_ends(self) -> int:
        """How many flow ends are a trust boundary."""
        return sum(
            end.kind == "trust_boundary"
            for flow in self.data_flows
            for end in (flow.source, flow.destination)
        )


def require_confirmable(dfd: TypedDfd) -> TypedDfd:
    """``dfd``, or :class:`ValueError` while a flow end is a trust boundary."""
    if dfd.open_ends():
        raise ValueError(
            f"{dfd.open_ends()} data flow end(s) are a trust boundary; point each"
            " end at an element"
        )
    return dfd


def _without_emoji(value: object) -> object:
    """``value`` with each emoji removed from each string in it, and each
    string stripped."""
    if isinstance(value, str):
        return without_emoji(value)[0].strip()
    if isinstance(value, dict):
        return {key: _without_emoji(each) for key, each in value.items()}
    if isinstance(value, list):
        return [_without_emoji(each) for each in value]
    return value


def flatten(read: ImageRead) -> TypedDfd:
    """The flat typed DFD of a DFD ``read``, by the rules of this module."""
    if read.outcome != "dfd":
        raise ValueError("an image with no DFD has nothing to flatten")
    read = ImageRead.model_validate(_without_emoji(read.model_dump(mode="json")))
    groups = {group.name: group for group in read.groups}

    def zone_of(name: str | None) -> str | None:
        # The parents make no cycle, so the walk ends.
        while name is not None and groups[name].kind != "trust_zone":
            name = groups[name].parent
        return name

    boundaries = tuple(
        DfdBoundary(name=group.name, name_stated=group.name_stated, origin="read")
        for group in read.groups
        if group.kind == "trust_zone"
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

    def added(name: str, zone: str | None, *, stated: bool) -> DfdEnd:
        elements.append(
            DfdElement(
                name=name,
                technology="",
                type="unknown",
                trust_boundary=zone,
                name_stated=stated,
                origin="read",
            )
        )
        return DfdEnd(kind="element", name=name)

    def in_group(name: str) -> list[str]:
        # Each node whose chain of groups passes ``name``.
        held = []
        for node in read.nodes:
            at = node.group
            while at is not None and at != name:
                at = groups[at].parent
            if at == name:
                held.append(node.name)
        return held

    # The end of each plain group with no trust zone above it, so each edge
    # at the group ends at one element, and each group is walked once.
    stand_ins: dict[str, DfdEnd] = {}

    def end_of(end: ReadEnd) -> DfdEnd:
        if end.kind == "node":
            return DfdEnd(kind="element", name=end.name)
        zone = zone_of(end.name)
        taken = {element.name for element in elements}
        if zone is None:
            if end.name in stand_ins:
                return stand_ins[end.name]
            members = in_group(end.name)
            if len(members) == 1:
                stand_ins[end.name] = DfdEnd(kind="element", name=members[0])
                return stand_ins[end.name]
            name, count = end.name, 1
            while name in taken:
                count += 1
                name = f"{end.name} ({count})"
            stand_ins[end.name] = added(name, None, stated=stated[end.name])
            return stand_ins[end.name]
        members = [e.name for e in elements if e.trust_boundary == zone]
        if len(members) == 1:
            return DfdEnd(kind="element", name=members[0])
        if not members and zone not in taken:
            return added(zone, zone, stated=stated[zone])
        return DfdEnd(kind="trust_boundary", name=zone)

    flows = tuple(
        DfdFlow(
            source=end_of(edge.source),
            destination=end_of(edge.target),
            direction=edge.direction,
            data=edge.data,
            protocol=edge.protocol,
            origin="read",
        )
        for edge in read.edges
    )
    return TypedDfd(
        trust_boundaries=boundaries, elements=tuple(elements), data_flows=flows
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


def dfd_text(dfd: TypedDfd) -> str:
    """The facts of ``dfd`` that extraction reads, as JSON with one row on
    each line: the one render of a reading in a prompt.

    A row of ``elements`` is ``[name, technology, type, trust boundary]``,
    and a row of ``data_flows`` is ``[source, destination, direction, data,
    protocol]``, each end by its element's name.
    """

    boundaries: list[object] = [b.name for b in dfd.trust_boundaries]
    elements: list[object] = [
        [e.name, e.technology, e.type, e.trust_boundary] for e in dfd.elements
    ]
    flows: list[object] = [
        [f.source.name, f.destination.name, f.direction, f.data, f.protocol]
        for f in dfd.data_flows
    ]
    return (
        f'{{"trust_boundaries":{json_table(boundaries)},\n'
        f'"elements":{json_table(elements)},\n"data_flows":{json_table(flows)}}}'
    )


class Size(_Shape):
    """The width and height of an image, in pixels."""

    width: int = Field(ge=1)
    height: int = Field(ge=1)


class ImageFacts(_Shape):
    """What a report says of the image a reading came from: the SHA-256 of
    the decoded PNG, the model that read it, and the size of the upload and
    of the PNG the model got. It names no Account (ADR 0164)."""

    sha256: Sha256Hex
    model: _Name
    source_size: Size
    sent_size: Size


class SourceReading(_Shape):
    """The field of a ``diagram`` Source from a confirmed reading (ADR 0162):
    the typed DFD, its image, and who confirmed it when."""

    dfd: TypedDfd
    image: ImageFacts
    confirmed_by: str = Field(min_length=1, max_length=64)
    confirmed_at: datetime

    @model_validator(mode="after")
    def _each_end_is_an_element(self) -> Self:
        require_confirmable(self.dfd)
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
            require_confirmable(self.dfd)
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
