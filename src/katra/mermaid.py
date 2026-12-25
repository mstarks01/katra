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
convention, so the text opens with
:data:`~katra.mermaid_labels.SHAPE_CONVENTION`.
``evals/diagrams/`` holds this text for the corpus cases, as extraction input.

**A reading is written with the same convention** (ADR 0162):
:func:`~katra.readings.reading_mermaid` draws it with the parts of
:mod:`katra.mermaid_labels` and with :func:`~katra.readings.shaped_node`.

**Every name is submitted text**, and :mod:`katra.mermaid_labels` quotes it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from katra.element_hues import FILL, LINE, element_hues, hsl_hex
from katra.mermaid_labels import (
    SHAPE_CONVENTION,
    flowchart_head,
    mermaid_label,
    with_detail,
)
from katra.parsing import table_entry
from katra.readings import ElementType, shaped_node
from katra.system_model import ENDPOINT_PREFIXES, ElementPrefix

if TYPE_CHECKING:
    from katra.graph_api import Node, Relationship, SystemGraph

__all__ = ["model_mermaid", "styled_mermaid"]

#: The shape of each node type of the typed graph that a diagram draws: an
#: external entity is a rectangle, a process a rounded box and a data store a
#: cylinder.
_NODE_SHAPES: Mapping[ElementPrefix, ElementType] = {
    "entity": "external_entity",
    "process": "process",
    "store": "data_store",
}

#: The link style of a flow that crosses a boundary, and of one that may cross
#: one because a zone is not stated, as the report page draws them.
_CROSSING_STYLE = {
    True: "stroke:#c0392b,stroke-width:2px",
    False: "stroke-dasharray:3 3",
}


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
        each.id: shaped_node(
            ids[each.id], table_entry(_NODE_SHAPES, each.type), each.label
        )
        for each in drawn
    }
    zone_of = {each.id: graph.attribute(each.id, "trust_zone").value for each in drawn}
    zones = {node.id: node.label for node in graph.nodes() if node.type == "boundary"}
    lines = flowchart_head(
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
        text = with_detail(labels[flow.id], graph.attribute(flow.id, "protocol").value)
        lines.append(f"    {ids[source]} -->|{mermaid_label(text)}| {ids[destination]}")
        if flow.id in crossings:
            style = _CROSSING_STYLE[crossings[flow.id].decided]
            lines.append(f"    linkStyle {at} {style}")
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
