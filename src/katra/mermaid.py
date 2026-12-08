"""The System Model as a Mermaid flowchart, for a person to paste elsewhere.

The report page draws the model itself. :func:`model_mermaid` writes the same
facts as Mermaid text: a ``subgraph`` labelled ``Trust zone: <name>`` for each
trust zone that holds an element, an element with no stated zone outside every
subgraph, and an edge for each data flow, labelled with its name and the
protocol where the model states one. A flow that crosses a boundary, or may
cross one, takes a link style, read from
:func:`~katra.analysis.crossings_by_flow`.

**The text reads back as a ``diagram`` Source**, with or without the
``style`` lines of :func:`styled_mermaid`, which add no node. That register takes a
subgraph as a trust zone only where its label says so, so the label says so.
It takes a node's shape as its type only where a comment states the shape
convention, so the text opens with :data:`SHAPE_CONVENTION`.
``evals/diagrams/`` holds this text for the corpus cases, as extraction input.

**A reading is written with the same convention** (ADR 0162).
:func:`reading_mermaid` writes a confirmed reading's typed DFD with the same
shapes, labels, subgraphs and position IDs. A reading also states facts that
a System Model does not: an element of no stated type is a hexagon, which the
shape line names, a node's label adds its technology, and an edge's arrowheads
state its direction. It draws no link style, because no crossing is derived
from a reading.

**Every name is submitted text.** A name reaches Mermaid only inside a quoted
label, and each character that Mermaid or HTML reads as syntax is written as a
Mermaid entity code. A node takes an ID from its position (``n0``, ``z0``),
never from its element ID or its name, so nothing submitted is ever a Mermaid
identifier or keyword.
"""

from __future__ import annotations

from katra.analysis import crossings_by_flow
from katra.element_hues import FILL, LINE, element_hues, hsl_hex
from katra.readings import Direction, ElementType, TypedDfd, require_confirmable
from katra.system_model import (
    UNKNOWN,
    DataFlow,
    DataStore,
    ExternalEntity,
    SystemModel,
    ZonedElement,
)
from katra.visible_text import visible

__all__ = ["model_mermaid", "reading_mermaid", "reading_nodes", "styled_mermaid"]

#: The characters a label writes as an entity code: the quote that closes the
#: label, the start of an entity code, the edge label delimiter, the backtick
#: that opens a Markdown string, the percent sign that opens a directive, and
#: the characters HTML reads.
_ENCODED = frozenset('"#%&<>`|')

#: The comment that states which shape names which element type.
SHAPE_CONVENTION = (
    "%% Shapes: id[name] is an external entity, id(name) a process,"
    " id[(name)] a data store."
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

#: The link style of a flow that crosses a boundary, and of one that may cross
#: one because a zone is not stated, as the report page draws them.
_CROSSING_STYLE = {
    True: "stroke:#c0392b,stroke-width:2px",
    False: "stroke-dasharray:3 3",
}


def _label(text: str) -> str:
    """``text`` in its visible form (:func:`~katra.visible_text.visible`), as a
    quoted Mermaid label on one line."""
    flat = " ".join(visible(text).split())
    return '"{}"'.format(
        "".join(f"#{ord(char)};" if char in _ENCODED else char for char in flat)
    )


def _shaped(node_id: str, element_type: ElementType, text: str) -> str:
    """One node: ``text`` as a label in the shape of ``element_type``."""
    return node_id + _SHAPES[element_type].format(_label(text))


def _node(node_id: str, element: ZonedElement) -> str:
    """One element as a Mermaid node: an external entity is a rectangle, a
    process a rounded box and a data store a cylinder."""
    if isinstance(element, ExternalEntity):
        return _shaped(node_id, "external_entity", element.name)
    if isinstance(element, DataStore):
        return _shaped(node_id, "data_store", element.name)
    return _shaped(node_id, "process", element.name)


def _with_detail(text: str, detail: str) -> str:
    """``text`` with ``detail`` in brackets, where a value is stated."""
    if detail in ("", UNKNOWN):
        return text
    return f"{text} ({detail})"


def _edge_text(flow: DataFlow) -> str:
    """The text on a flow's edge: its name, with its protocol where the model
    states one."""
    return _with_detail(flow.name, flow.protocol)


def _flowchart(
    shape_line: str, zones: list[tuple[int, str, list[str]]], loose: list[str]
) -> list[str]:
    """The head of a flowchart: the shape line, a subgraph for each zone that
    holds a node, by its position, its name and its nodes, then each node
    outside every zone."""
    lines = ["flowchart LR", f"    {shape_line}"]
    for at, name, members in zones:
        if not members:
            continue
        lines.append(f"    subgraph z{at}[{_label(f'Trust zone: {name}')}]")
        lines.extend(f"        {member}" for member in members)
        lines.append("    end")
    lines.extend(f"    {each}" for each in loose)
    return lines


def _node_ids(model: SystemModel) -> dict[str, str]:
    """The Mermaid node ID of each element: its position, never its name."""
    return {element.id: f"n{at}" for at, element in enumerate(model.zoned_elements())}


def model_mermaid(model: SystemModel) -> str:
    """``model`` as Mermaid ``flowchart`` text, or ``""`` for a model with no
    element to draw."""
    elements = model.zoned_elements()
    if not elements:
        return ""
    ids = _node_ids(model)
    zones = {zone.id for zone in model.trust_boundaries}
    lines = _flowchart(
        SHAPE_CONVENTION,
        [
            (
                at,
                zone.name,
                [
                    _node(ids[each.id], each)
                    for each in elements
                    if each.trust_zone == zone.id
                ],
            )
            for at, zone in enumerate(model.trust_boundaries)
        ],
        [
            _node(ids[each.id], each)
            for each in elements
            if each.trust_zone not in zones
        ],
    )
    crossings = crossings_by_flow(model)
    for at, flow in enumerate(model.data_flows):
        lines.append(
            f"    {ids[flow.source]} -->|{_label(_edge_text(flow))}|"
            f" {ids[flow.destination]}"
        )
        if flow.id in crossings:
            style = _CROSSING_STYLE[crossings[flow.id].decided]
            lines.append(f"    linkStyle {at} {style}")
    return "\n".join(lines) + "\n"


def reading_nodes(dfd: TypedDfd) -> dict[str, str]:
    """Each element of a reading, by its name, as its node in
    :func:`reading_mermaid`'s text: the line that a row about the element
    quotes."""
    return {
        element.name: _shaped(
            f"n{at}", element.type, _with_detail(element.name, element.technology)
        )
        for at, element in enumerate(dfd.elements)
    }


def reading_mermaid(dfd: TypedDfd) -> str:
    """A confirmed reading's typed DFD as Mermaid ``flowchart`` text: the
    one text of a Source from a reading.

    Raises :class:`ValueError` for a reading that
    :func:`~katra.readings.require_confirmable` refuses.
    """
    require_confirmable(dfd)
    ids = {element.name: f"n{at}" for at, element in enumerate(dfd.elements)}
    nodes = reading_nodes(dfd)
    lines = _flowchart(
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
        text = _with_detail(flow.data, flow.protocol).strip()
        label = f"|{_label(text)}|" if text else ""
        lines.append(
            f"    {ids[flow.source.name]} {_LINKS[flow.direction]}{label}"
            f" {ids[flow.destination.name]}"
        )
    return "\n".join(lines) + "\n"


def styled_mermaid(model: SystemModel) -> str:
    """:func:`model_mermaid` with a ``style`` line for each element in the
    colours the report gives it, for the report's download. The corpus
    diagrams take the plain text, because they are extraction input."""
    text = model_mermaid(model)
    if not text:
        return ""
    hues = element_hues(model)
    styles = [
        f"    style {node} fill:{hsl_hex(hues[element], *FILL)},"
        f"stroke:{hsl_hex(hues[element], *LINE)}"
        for element, node in _node_ids(model).items()
    ]
    return text + "\n".join(styles) + "\n"
