"""A second reader of the example standard, for ``tests/test_view_frameworks.py``.

:func:`states` reads the typed graph in plain Python, with no input document and no
Rego. :func:`random_graph` makes a graph with each kind of fact that the standard reads.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Set as AbstractSet
from typing import Any, get_args

from katra.analysis import sensitive_assets
from katra.assertions import AssertionCatalog, Subject, SubjectType
from katra.graph_api import RecordGraph, SystemGraph, graph_flows, graph_nodes
from katra.open_facts import element_names, subject_labels
from katra.system_model import AssetTag, EntityKind, SystemModel
from tests.factories import valid_model
from tests.test_scoped_leads import catalog_of

#: The state of a control as the standard reads it.
CONTROL = {"stated": "clear", "absent": "problem", "unverified": "open"}


def states(
    graph: SystemGraph, unread: AbstractSet[str]
) -> dict[str, list[tuple[str, str]]]:
    """The name and the state of each subject of each checked requirement, in the
    order of the names. Two flows can share a name. ``unread`` holds each
    predicate that no reader was asked for."""
    kinds = {node.id: node.type for node in graph.nodes()}
    names = {**subject_labels(graph), **element_names(graph)}
    decided = {one.flow_id: one.decided for one in graph.crossings()}
    rows: dict[tuple[str, str], list[str]] = defaultdict(list)
    for row in graph.observations():
        if row.settled:
            rows[row.subject, row.predicate].append(row.value)
    found: dict[str, dict[str, str]] = {
        one: {}
        for one in ("AC-1", "AC-2", "AC-3", "AC-4", "DP-1", "DP-2", "NW-1", "OP-1")
    }

    def control(element: str, attribute: str) -> str:
        return CONTROL[graph.attribute(element, attribute).reading]

    def waits(state: str, *predicates: str) -> str:
        """``state``, where no reader was asked for one of ``predicates``."""
        open_state = state in ("open", "clear") and not unread.isdisjoint(predicates)
        return "not-read" if open_state else state

    def factor(values: list[str]) -> str:
        state = {
            (True, True): "review",
            (True, False): "problem",
            (False, True): "clear",
            (False, False): "open",
        }["absent" in values, "required" in values]
        return waits(state, "mfa-requirement", "represented-by")

    def crossed(flow: str, attribute: str) -> str:
        state = control(flow, attribute)
        return state if decided[flow] or state == "clear" else "open"

    for flow in graph_flows(graph):
        if flow.id in decided:
            found["AC-1"][flow.id] = crossed(flow.id, "authentication")
            if sensitive_assets(graph.assets(flow.id)):
                found["DP-1"][flow.id] = crossed(flow.id, "encryption_in_transit")
        if (
            kinds[flow.source] == "entity"
            and graph.attribute(flow.source, "kind").value == "human"
        ):
            state = control(flow.id, "authentication")
            found["AC-2"][flow.id] = "review" if state == "clear" else state
            values = list(rows[flow.id, "mfa-requirement"])
            for one in graph_nodes(graph, "principal"):
                if flow.source in rows[one, "represented-by"]:
                    values += rows[one, "mfa-requirement"]
            found["AC-3"][flow.id] = factor(values)
    people = {flow.source for flow in graph_flows(graph) if flow.id in found["AC-3"]}
    for one in graph_nodes(graph, "principal"):
        values = rows[one, "mfa-requirement"]
        if values and people.isdisjoint(rows[one, "represented-by"]):
            found["AC-3"][one] = factor(values)
    for one in graph_nodes(graph, "credential"):
        rotation = set(rows[one, "credential-rotation"])
        expiry = set(rows[one, "credential-expiry"])
        if rotation == {"rotated"} or expiry == {"expires"}:
            state = "clear"
        elif "rotated" in rotation or "expires" in expiry or (rotation and expiry):
            state = "review"
        else:
            state = "open"
        found["AC-4"][one] = waits(state, "credential-rotation", "credential-expiry")
    for one, kind in kinds.items():
        if kind == "store" and sensitive_assets(graph.assets(one)):
            found["DP-2"][one] = control(one, "encryption_at_rest")
            direct = {
                graph.attribute(flow.source, "kind").value
                for flow in graph_flows(graph)
                if flow.destination == one and kinds[flow.source] == "entity"
            }
            person = "review" if direct else "clear"
            found["NW-1"][one] = "problem" if "external-system" in direct else person
        values = rows[one, "record-attribution"]
        if kind == "process" or (values and kind in ("entity", "store")):
            state = "open"
            if values:
                wrong = any(value != "principal" for value in values)
                state = "problem" if wrong else "clear"
            found["OP-1"][one] = waits(state, "record-attribution")
    return {
        requirement: sorted((names[one], state) for one, state in held.items())
        for requirement, held in found.items()
    }


#: Each fact that a random catalog can hold, by the kind of its subject.
FACTS = {
    "flow": [("mfa-requirement", one) for one in ("absent", "required")],
    "principal": [("mfa-requirement", one) for one in ("absent", "required")],
    "credential": [
        ("credential-rotation", "rotated"),
        ("credential-rotation", "not-rotated"),
        ("credential-rotation", "absent"),
        ("credential-expiry", "expires"),
        ("credential-expiry", "does-not-expire"),
        ("credential-expiry", "absent"),
    ],
    "element": [
        ("record-attribution", one) for one in ("principal", "intermediary", "absent")
    ],
}


def random_graph(
    seed: int, *, nodes: int = 8, flows: int = 12, facts: int = 30
) -> RecordGraph:
    """The graph of ``seed``, with two trust boundaries, three principals and three
    credentials."""
    pick = random.Random(seed)
    base: dict[str, Any] = valid_model().model_dump(mode="json")
    lists = {
        "external_entities": "entity",
        "processes": "process",
        "data_stores": "store",
        "data_flows": "flow",
        "trust_boundaries": "boundary",
    }
    first = {name: base[name][0] for name in lists}
    made: dict[str, list[Any]] = {name: [] for name in lists}

    def control() -> dict[str, str]:
        state = pick.choice(["stated", "unknown", "absent"])
        return {"state": state, "detail": 'mutual "TLS"' if state == "stated" else ""}

    def tags() -> list[str]:
        return pick.sample(get_args(AssetTag), pick.choice([0, 0, 1, 2]))

    zones = [f"boundary:z{n}" for n in range(2)]
    for zone in zones:
        name = zone.partition(":")[2]
        made["trust_boundaries"].append(
            first["trust_boundaries"] | {"id": zone, "name": name}
        )
    ends = []
    for n in range(nodes):
        name = pick.choice(["external_entities", "processes", "data_stores"])
        one = f"{lists[name]}:n{n}"
        row = first[name] | {"id": one, "name": f"n{n}", "assets": tags()}
        row["trust_zone"] = pick.choice([*zones, "unknown"])
        if name == "external_entities":
            row["kind"] = pick.choice(get_args(EntityKind))
        if name == "data_stores":
            row["encryption_at_rest"] = control()
        made[name].append(row)
        ends.append(one)
    for n in range(flows):
        source, destination = pick.sample(ends, 2)
        made["data_flows"].append(
            first["data_flows"]
            | {
                "id": f"flow:{source}>{destination}>f{n}",
                "name": f"f{n}",
                "source": source,
                "destination": destination,
                "assets": tags(),
                "authentication": control(),
                "encryption_in_transit": control(),
            }
        )
    model = SystemModel.model_validate(
        base | made | {"assumptions": [], "capabilities": []}
    )
    subjects = {
        "flow": [one.id for one in model.data_flows],
        "principal": [f"principal:p{n}" for n in range(3)],
        "credential": [f"credential:c{n}" for n in range(3)],
        "element": ends,
    }
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for _ in range(facts):
        kind = pick.choice(list(FACTS))
        subject = pick.choice(subjects[kind])
        predicate, value = pick.choice(FACTS[kind])
        if kind == "principal" and pick.random() < 0.5:
            predicate, value = "represented-by", pick.choice([*ends, "absent"])
        scope = pick.choice([(), (("environment", "staging"),)])
        rows[subject, predicate, str(scope)] = {
            "subject": subject,
            "predicate": predicate,
            "value": value,
            "scope": scope,
        }
    types: dict[str, SubjectType] = {
        "flow": "interaction",
        "element": "component",
        "principal": "principal",
        "credential": "credential",
    }
    catalog = AssertionCatalog(
        subjects=[
            Subject(id=one, type=types[kind], label=one)
            for kind, listed in subjects.items()
            for one in listed
        ],
        entries=catalog_of(list(rows.values())).entries,
    )
    return RecordGraph.of_projected(model, catalog)
