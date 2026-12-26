"""Which items of a reading the model read and which the analyst added
(story 16).

The store keeps the draft that :func:`~katra.readings.flatten` wrote from
the model's read beside the reading row. At each edit and at the confirm,
:func:`decided_origins` sets the ``origin`` of each item from that draft, so
a request cannot set it. The report mark of
:func:`~katra.report_marks.analyst_added` reads only these values. Code
decides each origin, and no model.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass

from katra.readings import (
    DfdBoundary,
    DfdElement,
    DfdEnd,
    DfdFlow,
    DrawnKind,
    ElementType,
    ItemOrigin,
    TypedDfd,
)
from katra.system_model import ElementPrefix, make_element_id
from katra.validation import (
    ARROW_DIRECTIONS,
    READING_ARROWS,
    READING_TYPE_CLASSES,
    arrow_pairs,
)

__all__ = ["decided_origins", "reading_boundary_id", "reading_element_id"]


def reading_element_id(element_type: ElementType, name: str) -> str | None:
    """The Element ID of a reading's item of the type ``element_type`` and
    ``name``. An item of the type ``unknown`` names no element class, and a
    name with no slug has no ID: both give ``None``."""
    kind = READING_TYPE_CLASSES[element_type]
    return None if kind is None else _reading_id(kind.id_prefix, name)


def reading_boundary_id(name: str) -> str | None:
    """The Element ID of a reading's trust boundary of ``name``, by the rule
    of :func:`reading_element_id`."""
    return _reading_id("boundary", name)


def _reading_id(prefix: ElementPrefix, name: str) -> str | None:
    """The Element ID of the type ``prefix`` and ``name``, or ``None`` for a
    name with no slug. A reading's item is a name and a type, and not an
    element: :func:`~katra.system_model.make_element_id` builds its ID, as
    :func:`~katra.system_model.derive_element_id` builds the ID of each
    element that is not a data flow. A reading states no data flow ID."""
    try:
        return make_element_id(prefix, name)
    except ValueError:
        return None


def _item_key(prefix: ElementPrefix, name: str) -> str:
    """The key of a reading's item of the type ``prefix`` and ``name``: its
    Element ID, or, for a name with no slug, ``name:`` and the exact name.
    No Element ID starts with ``name:``."""
    return _reading_id(prefix, name) or f"name:{name}"


def _items(
    dfd: TypedDfd,
) -> tuple[tuple[DfdElement, ...], tuple[DfdBoundary, ...], tuple[DfdFlow, ...]]:
    """The elements, the trust boundaries and the data flows of ``dfd``."""
    return dfd.elements, dfd.trust_boundaries, dfd.data_flows


def _element_keys(elements: tuple[DfdElement, ...]) -> dict[str, str]:
    """The key of each element of ``elements``, by its name, whatever its
    type: its Element ID as a process. Each type puts its own prefix before
    the same slug, so one fixed type matches two names of any types, and a
    change of type keeps the element the same item."""
    return {e.name: _item_key("process", e.name) for e in elements}


def _end_key(end: DfdEnd, elements: Mapping[str, str]) -> str:
    """The key of a flow end: the key of the element it names, from
    ``elements``, or, for an open end, its kind and the name of what it was
    drawn at. An open key never equals an element key."""
    if end.kind == "element":
        return elements[end.name]
    return _open_key(end.kind, end.name)


def _open_key(kind: DrawnKind, name: str) -> str:
    """The key of an open end drawn at the trust boundary or the plain group
    ``name``: its kind and the name. No element key starts with a kind."""
    return f"{kind}:{name}"


@dataclass(frozen=True)
class _DrawnFlow:
    """A data flow of the draft: the keys each end can be, and whether it
    runs from its source to its destination and back, from
    :data:`~katra.validation.ARROW_DIRECTIONS`."""

    sources: frozenset[str]
    destinations: frozenset[str]
    ahead: bool
    behind: bool

    def runs(self, source: str, destination: str) -> bool:
        """Whether this flow runs from ``source`` to ``destination``."""
        return (
            self.ahead and source in self.sources and destination in self.destinations
        ) or (
            self.behind and source in self.destinations and destination in self.sources
        )


def _drawn_flows(read: TypedDfd, elements: Mapping[str, str]) -> list[_DrawnFlow]:
    """Each data flow of the draft ``read``. An end can become its own key
    and, for an open end, the key of each element in the trust boundary or
    the plain group it names, so the analyst can point it at one of them.
    ``elements`` holds the key of each element of ``read``, so each key is
    built once."""
    drawn_elements, _, data_flows = _items(read)
    members: defaultdict[str, set[str]] = defaultdict(set)
    for element in drawn_elements:
        if element.trust_boundary is not None:
            members[_open_key("trust_boundary", element.trust_boundary)].add(
                elements[element.name]
            )
    for group in read.open_groups:
        members[_open_key("group", group.name)] = {
            elements[name] for name in group.members
        }

    def keys(end: DfdEnd) -> frozenset[str]:
        own = _end_key(end, elements)
        return frozenset({own, *members.get(own, ())})

    drawn = []
    for flow in data_flows:
        ahead, behind = ARROW_DIRECTIONS[READING_ARROWS[flow.direction]]
        drawn.append(
            _DrawnFlow(keys(flow.source), keys(flow.destination), ahead, behind)
        )
    return drawn


def _origin(held: bool) -> ItemOrigin:
    return "read" if held else "added"


def decided_origins(read: TypedDfd, dfd: TypedDfd) -> TypedDfd:
    """``dfd`` with the ``origin`` of each item set from ``read``, the draft
    that :func:`~katra.readings.flatten` wrote from the model's read.

    - An element is ``read`` where ``read`` holds an element of the same
      Element ID under some one type: a change of type or of a text keeps
      it, and a new name makes it ``added``. A name with no slug matches its
      exact text.
    - A trust boundary is ``read`` where ``read`` holds one of its Element
      ID, or of its exact name where the name has no slug.
    - A data flow is ``read`` where ``read`` runs each (source, destination)
      pair that :func:`~katra.validation.arrow_pairs` gives it, by the keys
      of its two ends. An open end of ``read`` can be each element in it, so
      the analyst can point it at one of them. A reversed one-way flow, a
      flow at a renamed element and a flow that gains a direction are
      ``added``.

    An item matches each item of ``read`` of its key, so two items of one
    key are both ``read``; the report mark gives neither a mark. In the same
    way, one flow of ``read`` with an open end matches each element in it,
    so each of several edited flows to those elements is ``read``.

    The work is linear in the items: each key is built once, and each edited
    flow checks its two pairs against each flow of ``read`` by set lookups,
    so no product of two open ends is built.

    The origin that ``dfd`` sends is ignored. Nothing else changes.
    """
    read_elements, read_boundaries, _ = _items(read)
    edited_elements, edited_boundaries, edited_flows = _items(dfd)
    read_keys = _element_keys(read_elements)
    elements = set(read_keys.values())
    boundaries = {_item_key("boundary", b.name) for b in read_boundaries}
    drawn = _drawn_flows(read, read_keys)
    keys = _element_keys(edited_elements)

    def flow_held(flow: DfdFlow) -> bool:
        source, destination = (
            _end_key(flow.source, keys),
            _end_key(flow.destination, keys),
        )
        pairs = arrow_pairs(READING_ARROWS[flow.direction], source, destination)
        return all(any(each.runs(*pair) for each in drawn) for pair in pairs)

    return dfd.model_copy(
        update={
            "trust_boundaries": tuple(
                b.model_copy(
                    update={
                        "origin": _origin(_item_key("boundary", b.name) in boundaries)
                    }
                )
                for b in edited_boundaries
            ),
            "elements": tuple(
                e.model_copy(update={"origin": _origin(keys[e.name] in elements)})
                for e in edited_elements
            ),
            "data_flows": tuple(
                f.model_copy(update={"origin": _origin(flow_held(f))})
                for f in edited_flows
            ),
        }
    )
