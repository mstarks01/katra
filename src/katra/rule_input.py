"""The input document of the Rego rules: the typed graph of one job as JSON.

The document names no framework, and it reads the typed graph
(:mod:`katra.graph_api`) only. A rule reads it as ``input``. The types of this
module are its contract: ``tests/rego_check.py`` checks each rule against them.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, NotRequired, TypedDict

from katra.analysis import ControlState, sensitive_assets
from katra.graph_api import (
    Crossing,
    GraphFlow,
    Node,
    SystemGraph,
    graph_endpoint_nodes,
    graph_flows,
    graph_nodes,
)
from katra.system_model import (
    AssetTag,
    BoundaryKind,
    DataClassification,
    EntityKind,
    Exposure,
    Operations,
)

__all__ = ["Document", "document"]

#: Each kind of ID. The check of the rules refuses an ID of one kind where a
#: rule needs another kind.
ElementId = Annotated[str, "element"]
FlowId = Annotated[str, "flow"]
ZoneId = Annotated[str, "zone"]
PrincipalId = Annotated[str, "principal"]
FactId = Annotated[int, "fact"]


class Control(TypedDict):
    """A control as the graph gives it: its text and its state."""

    value: str
    state: ControlState


class Endpoint(TypedDict):
    """What each element that a Data Flow can run between has."""

    id: ElementId
    assets: list[AssetTag]
    sensitive_assets: list[AssetTag]


class Entity(Endpoint):
    type: Literal["entity"]
    kind: EntityKind


class Process(Endpoint):
    """``reachable_elements`` counts the elements that the process reaches
    through the Data Flows."""

    type: Literal["process"]
    exposure: Exposure
    reachable_elements: int


class Store(Endpoint):
    type: Literal["store"]
    data_classification: DataClassification
    encryption_at_rest: Control


class FlowCrossing(TypedDict):
    """The Boundary Crossing of a Data Flow. The kind of a zone that the model
    does not hold is blank."""

    source_zone: ZoneId
    destination_zone: ZoneId
    source_kind: BoundaryKind | Literal[""]
    destination_kind: BoundaryKind | Literal[""]
    decided: bool
    source_assumed: bool
    destination_assumed: bool


class Flow(TypedDict):
    """A Data Flow. It has a ``crossing`` only where it is one."""

    id: FlowId
    source: ElementId
    destination: ElementId
    sensitive_assets: list[AssetTag]
    authentication: Control
    encryption_in_transit: Control
    operations: Operations
    protocol: str
    crossing: NotRequired[FlowCrossing]


class Path(TypedDict):
    """A Through Path, with the crossing of each of its two Data Flows."""

    through: ElementId
    in_flow: FlowId
    out_flow: FlowId
    from_zone: ZoneId
    to_zone: ZoneId
    from_assumed: bool
    to_assumed: bool
    decided: bool


class Fact(TypedDict):
    """A settled observation. ``id`` is its place in
    :meth:`~katra.graph_api.SystemGraph.observations`."""

    id: FactId
    value: str


class Document(TypedDict):
    """Each list is in the order of the graph, and ``principals`` is sorted.
    ``facts`` holds the settled facts of each subject by predicate, in record
    order."""

    elements: list[Entity | Process | Store]
    flows: list[Flow]
    paths: list[Path]
    principals: list[PrincipalId]
    facts: dict[str, dict[str, list[Fact]]]


def document(graph: SystemGraph) -> Document:
    """The document of ``graph``."""
    crossings = {
        crossing.flow_id: _crossing(graph, crossing) for crossing in graph.crossings()
    }
    facts: dict[str, dict[str, list[Fact]]] = {}
    for place, row in enumerate(graph.observations()):
        if row.settled:
            held = facts.setdefault(row.subject, {}).setdefault(row.predicate, [])
            held.append({"id": place, "value": row.value})
    return {
        "elements": [_endpoint(graph, node) for node in graph_endpoint_nodes(graph)],
        "flows": [
            _flow(graph, flow, crossings.get(flow.id)) for flow in graph_flows(graph)
        ],
        "paths": [
            {
                "through": path.through,
                "in_flow": path.in_crossing.flow_id,
                "out_flow": path.out_crossing.flow_id,
                "from_zone": path.from_zone,
                "to_zone": path.to_zone,
                "from_assumed": path.in_crossing.source_assumed,
                "to_assumed": path.out_crossing.destination_assumed,
                "decided": path.in_crossing.decided and path.out_crossing.decided,
            }
            for path in graph.through_paths()
        ],
        "principals": sorted(graph_nodes(graph, "principal")),
        "facts": facts,
    }


def _value(graph: SystemGraph, element_id: str, attribute: str) -> Any:
    """The value of an attribute. The record holds it to its closed set, and the
    graph gives it as text, so no type can carry the set."""
    return graph.attribute(element_id, attribute).value


def _control(graph: SystemGraph, element_id: str, attribute: str) -> Control:
    held = graph.attribute(element_id, attribute)
    return {"value": held.value, "state": held.reading}


def _sensitive(graph: SystemGraph, element_id: str) -> Any:
    """The sensitive asset tags, which the graph gives as text (:func:`_value`)."""
    return list(sensitive_assets(graph.assets(element_id)))


def _endpoint(graph: SystemGraph, node: Node) -> Entity | Process | Store:
    # mypy cannot narrow the union of the three types by the key `type`.
    held: Any = {
        "id": node.id,
        "type": node.type,
        "assets": list(graph.assets(node.id)),
        "sensitive_assets": _sensitive(graph, node.id),
    }
    match node.type:
        case "entity":
            held["kind"] = _value(graph, node.id, "kind")
        case "process":
            held["exposure"] = _value(graph, node.id, "exposure")
            held["reachable_elements"] = len(graph.reachable_from(node.id))
        case "store":
            held["data_classification"] = _value(graph, node.id, "data_classification")
            held["encryption_at_rest"] = _control(graph, node.id, "encryption_at_rest")
    return held


def _flow(graph: SystemGraph, flow: GraphFlow, crossing: FlowCrossing | None) -> Flow:
    held: Flow = {
        "id": flow.id,
        "source": flow.source,
        "destination": flow.destination,
        "sensitive_assets": _sensitive(graph, flow.id),
        "authentication": _control(graph, flow.id, "authentication"),
        "encryption_in_transit": _control(graph, flow.id, "encryption_in_transit"),
        "operations": _value(graph, flow.id, "operations"),
        "protocol": _value(graph, flow.id, "protocol"),
    }
    if crossing is not None:
        held["crossing"] = crossing
    return held


def _crossing(graph: SystemGraph, crossing: Crossing) -> FlowCrossing:
    zones = graph_nodes(graph, "boundary")

    def kind(zone: str) -> Any:
        return _value(graph, zone, "kind") if zone in zones else ""

    return {
        "source_zone": crossing.source_zone,
        "destination_zone": crossing.destination_zone,
        "source_kind": kind(crossing.source_zone),
        "destination_kind": kind(crossing.destination_zone),
        "decided": crossing.decided,
        "source_assumed": crossing.source_assumed,
        "destination_assumed": crossing.destination_assumed,
    }
