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

from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache

from katra.readings import DfdEnd, DfdFlow, Origin, TypedDfd
from katra.system_model import Element, Process, TrustBoundary, derive_element_id
from katra.validation import ARROW_DIRECTIONS, READING_ARROWS, arrow_pairs

__all__ = ["decided_origins", "reading_element_id"]


def reading_element_id(kind: type[Element] | None, name: str) -> str | None:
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


def _element_key(name: str) -> str | None:
    """The key of a reading's element of ``name``, whatever its type: its
    Element ID as a process. Each type puts its own prefix before the same
    slug, so one fixed type matches two names of any types. A change of type
    then keeps the element the same item."""
    return reading_element_id(Process, name)


def _end_key(end: DfdEnd) -> str | None:
    """The key of a flow end: the element key of the element it names, or,
    for an open end, its kind and the name of what it was drawn at. An open
    key never equals an element key, whose prefix is ``process``."""
    if end.kind == "element":
        return _element_key(end.name)
    return f"{end.kind}:{end.name}"


def _drawn_keys(read: TypedDfd, end: DfdEnd) -> frozenset[str]:
    """The keys that an end of the draft ``read`` can become: its own key and,
    for an open end, the element key of each element in the trust boundary
    or the plain group it names, so the analyst can point it at one of
    them."""
    if end.kind == "element":
        names: Iterable[str] = ()
    elif end.kind == "trust_boundary":
        names = (e.name for e in read.elements if e.trust_boundary == end.name)
    else:
        names = next(g.members for g in read.open_groups if g.name == end.name)
    keys = (_end_key(end), *map(_element_key, names))
    return frozenset(key for key in keys if key is not None)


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


def _drawn_flow(read: TypedDfd, flow: DfdFlow) -> _DrawnFlow:
    ahead, behind = ARROW_DIRECTIONS[READING_ARROWS[flow.direction]]
    return _DrawnFlow(
        _drawn_keys(read, flow.source),
        _drawn_keys(read, flow.destination),
        ahead,
        behind,
    )


def _origin(held: bool) -> Origin:
    return "read" if held else "added"


def decided_origins(read: TypedDfd, dfd: TypedDfd) -> TypedDfd:
    """``dfd`` with the ``origin`` of each item set from ``read``, the draft
    that :func:`~katra.readings.flatten` wrote from the model's read.

    - An element is ``read`` where ``read`` holds an element of the same
      Element ID under some one type: a change of type or of a text keeps
      it, and a new name makes it ``added``.
    - A trust boundary is ``read`` where ``read`` holds one of its Element ID.
    - A data flow is ``read`` where ``read`` runs each (source, destination)
      pair that :func:`~katra.validation.arrow_pairs` gives it, by the keys
      of its two ends. An open end of ``read`` can be each element in it, so
      the analyst can point it at one of them. A reversed one-way flow, a
      flow at a renamed element and a flow that gains a direction are
      ``added``.

    The work is linear in the items of each flow end: each edited flow
    checks its two pairs against each flow of ``read`` by set lookups, so
    no product of two open ends is built.

    The origin that ``dfd`` sends is ignored. Nothing else changes.
    """
    elements = {_element_key(e.name) for e in read.elements} - {None}
    boundaries = {
        reading_element_id(TrustBoundary, b.name) for b in read.trust_boundaries
    } - {None}
    drawn = [_drawn_flow(read, flow) for flow in read.data_flows]

    def flow_held(flow: DfdFlow) -> bool:
        source, destination = _end_key(flow.source), _end_key(flow.destination)
        if source is None or destination is None:
            return False
        pairs = arrow_pairs(READING_ARROWS[flow.direction], source, destination)
        return all(any(each.runs(*pair) for each in drawn) for pair in pairs)

    return dfd.model_copy(
        update={
            "trust_boundaries": tuple(
                b.model_copy(
                    update={
                        "origin": _origin(
                            reading_element_id(TrustBoundary, b.name) in boundaries
                        )
                    }
                )
                for b in dfd.trust_boundaries
            ),
            "elements": tuple(
                e.model_copy(
                    update={"origin": _origin(_element_key(e.name) in elements)}
                )
                for e in dfd.elements
            ),
            "data_flows": tuple(
                f.model_copy(update={"origin": _origin(flow_held(f))})
                for f in dfd.data_flows
            ),
        }
    )
