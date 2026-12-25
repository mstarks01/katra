"""The System Model as a Mermaid flowchart, for a person to paste elsewhere.

The report page draws the model itself. :func:`model_mermaid` writes the same
facts as Mermaid text: a ``subgraph`` labelled ``Trust zone: <name>`` for each
trust zone that holds an element, an element with no stated zone outside every
subgraph, and an edge for each data flow, labelled with its name and the
protocol where the model states one. A flow that crosses a boundary, or may
cross one, takes a link style, read from the Boundary Crossings of the typed
graph (:meth:`~katra.graph_api.SystemGraph.crossings`).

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

from collections.abc import Mapping
from typing import TYPE_CHECKING

from katra.characters import visible
from katra.element_hues import FILL, LINE, element_hues, hsl_hex
from katra.parsing import table_entry
from katra.readings import Direction, ElementType, TypedDfd, require_confirmable
from katra.system_model import ENDPOINT_PREFIXES, UNKNOWN, ElementPrefix

if TYPE_CHECKING:
    from katra.graph_api import Node, Relationship, SystemGraph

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

#: The shape of each node type of the typed graph that a diagram draws: an
#: external entity is a rectangle, a process a rounded box and a data store a
#: cylinder.
_NODE_SHAPES: Mapping[ElementPrefix, ElementType] = {
    "entity": "external_entity",
    "process": "process",
    "store": "data_store",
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
    """``text`` in its visible form (:func:`~katra.characters.visible`), as a
    quoted Mermaid label on one line."""
    flat = " ".join(visible(text).split())
    return '"{}"'.format(
        "".join(f"#{ord(char)};" if char in _ENCODED else char for char in flat)
    )


def _shaped(node_id: str, element_type: ElementType, text: str) -> str:
    """One node: ``text`` as a label in the shape of ``element_type``."""
    return node_id + _SHAPES[element_type].format(_label(text))


def _with_detail(text: str, detail: str) -> str:
    """``text`` with ``detail`` in brackets, where a value is stated."""
    if detail in ("", UNKNOWN):
        return text
    return f"{text} ({detail})"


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


def _drawn(graph: SystemGraph) -> list[Node]:
    """The node of each element that the diagram draws, in model order."""
    return [node for node in graph.nodes() if node.type in ENDPOINT_PREFIXES]


def _ends(flow: Relationship) -> tuple[str, str]:
    """The source and the destination of a Data Flow. Each end of a Data Flow
    of the typed graph is a node."""
    source, destination = flow.ends
    assert source.node is not None and destination.node is not None
    return source.node, destination.node


def _node_ids(graph: SystemGraph) -> dict[str, str]:
    """The Mermaid node ID of each element: its position, never its name."""
    return {node.id: f"n{at}" for at, node in enumerate(_drawn(graph))}


def model_mermaid(graph: SystemGraph) -> str:
    """The model of ``graph`` as Mermaid ``flowchart`` text, or ``""`` for a
    model with no element to draw."""
    drawn = _drawn(graph)
    if not drawn:
        return ""
    ids = _node_ids(graph)
    nodes = {
        each.id: _shaped(ids[each.id], table_entry(_NODE_SHAPES, each.type), each.label)
        for each in drawn
    }
    zone_of = {each.id: graph.attribute(each.id, "trust_zone").value for each in drawn}
    zones = {node.id: node.label for node in graph.nodes() if node.type == "boundary"}
    lines = _flowchart(
        SHAPE_CONVENTION,
        [
            (at, name, [nodes[each] for each in nodes if zone_of[each] == zone])
            for at, (zone, name) in enumerate(zones.items())
        ],
        [nodes[each] for each in nodes if zone_of[each] not in zones],
    )
    labels = {node.id: node.label for node in graph.nodes()}
    crossings = {crossing.flow_id: crossing for crossing in graph.crossings()}
    flows = [found for found in graph.relationships() if found.type == "data-flow"]
    for at, flow in enumerate(flows):
        source, destination = _ends(flow)
        text = _with_detail(labels[flow.id], graph.attribute(flow.id, "protocol").value)
        lines.append(f"    {ids[source]} -->|{_label(text)}| {ids[destination]}")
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


def styled_mermaid(graph: SystemGraph) -> str:
    """:func:`model_mermaid` with a ``style`` line for each element in the
    colours the report gives it, for the report's download. The corpus
    diagrams take the plain text, because they are extraction input."""
    text = model_mermaid(graph)
    if not text:
        return ""
    hues = element_hues(graph)
    styles = [
        f"    style {node} fill:{hsl_hex(hues[element], *FILL)},"
        f"stroke:{hsl_hex(hues[element], *LINE)}"
        for element, node in _node_ids(graph).items()
    ]
    return text + "\n".join(styles) + "\n"
