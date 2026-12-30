"""A record of a system that names no data flow diagram (#3159, second study).

The record holds four lists, as plain JSON:

- **entities**: a type and a key. The types are katra's own words, and none is
  an element type of a data flow diagram.
- **relationships**: a type, two ends and a key. A relationship can be the
  subject of a statement.
- **statements**: a subject, a property and a scope, with one observation or
  more. An observation holds a value, its origin, its basis and its evidence.
- **processing**: what code did to the record, such as a repaired quote.

:func:`encode` writes the record from today's System Model and assertion
catalog. :func:`diagram` computes both back from the record alone. The element
types, the Element IDs and the trust zone of an element are outputs of
:func:`diagram`. Each attribute keeps its present name as a property, and an
assertion that is a premise keeps its present ID, which holds an Element ID.

This is a research prototype. No module of the service imports it.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from katra.assertions import Assertion, AssertionCatalog, Subject
from katra.system_model import SystemModel, parse_flow_id

Record = dict[str, Any]

#: The entity types that a diagram shows, with the prefix and the list that
#: today's record gives them.
SHOWN = {
    "outside-party": ("entity", "external_entities"),
    "running-part": ("process", "processes"),
    "data-holder": ("store", "data_stores"),
    "area": ("boundary", "trust_boundaries"),
}
SENDS = "sends-data"
PLACED = "placed-in"
#: The entity that a statement about the whole system is about.
SYSTEM = {"type": "system", "key": "system"}
#: The fields of an element that name it or that a relationship holds.
STRUCTURE = frozenset(
    {"id", "name", "assets", "citations", "trust_zone", "source", "destination"}
)
#: What code did, by the field of today's record.
PROCESSING = (
    "excerpt_repairs",
    "dropped_stubs",
    "stripped_stubs",
    "dropped_citations",
    "answered",
    "extracted_values",
)
UNSTATED = ("unknown", "absent")


def _type_of(prefix: str) -> str:
    """The entity type of the prefix of a subject ID. A subject that no diagram
    shows, such as a credential, keeps its own word."""
    return next((name for name, (held, _) in SHOWN.items() if held == prefix), prefix)


def _name_of(element_id: str) -> Any:
    """The record's name of an ID: an entity, or the ends and the key of a flow."""
    prefix, _, key = element_id.partition(":")
    if prefix != "flow":
        return {"type": _type_of(prefix), "key": key}
    parts = parse_flow_id(element_id, 2)
    return {
        "relationship": SENDS,
        "ends": [_name_of(parts.source), _name_of(parts.destination)],
        "key": parts.label,
    }


def element_id(name: Mapping[str, Any]) -> str:
    """The ID that today's record gives to a name of this record."""
    if "relationship" in name:
        source, destination = map(element_id, name["ends"])
        return f"flow:{source}>{destination}>{name['key']}"
    prefix = SHOWN[name["type"]][0] if name["type"] in SHOWN else name["type"]
    return f"{prefix}:{name['key']}"


def _renamed(detail: dict, rename: Any, kind: type) -> dict:
    """``detail`` with each name of an element in the other form."""
    out = dict(detail)
    if isinstance(out.get("element_id"), kind):
        out["element_id"] = rename(out["element_id"])
    if "flows" in out:
        out["flows"] = [rename(flow) for flow in out["flows"]]
    if out.get("attribute") == "trust_zone" and out["value"] not in UNSTATED:
        out["value"] = rename(out["value"])
    return out


def encode(model: SystemModel, catalog: AssertionCatalog | None) -> Record:
    """The record of a model and its catalog, with a position on each item.

    A position holds the order of the source, and nothing else reads it.
    """
    record: Record = {
        "entities": [],
        "relationships": [],
        "statements": [],
        "processing": [],
    }
    statements: dict[str, dict] = {}

    def state(about: Any, name: str, scope: list, observation: dict) -> None:
        key = json.dumps([about, name, sorted(map(list, scope))], sort_keys=True)
        if key not in statements:
            statements[key] = {
                "about": about,
                "property": name,
                "scope": scope,
                "observations": [],
            }
            record["statements"].append(statements[key])
        elif statements[key]["scope"] != scope:
            # One scope in two orders is one statement, and the order stays.
            observation = observation | {"scope": scope}
        statements[key]["observations"].append(observation)

    dump = model.model_dump(mode="json")
    for position, element in enumerate(model.elements()):
        held = element.model_dump(mode="json")
        name = _name_of(held["id"])
        item = {
            "position": position,
            "label": held["name"],
            "evidence": held["citations"],
        }
        if "relationship" in name:
            record["relationships"].append(name | item)
        else:
            record["entities"].append(name | item)
        for order, tag in enumerate(held["assets"]):
            state(
                name,
                "holds",
                [],
                {"origin": "extraction", "value": tag, "position": order},
            )
        if "trust_zone" in held:
            zone = held["trust_zone"]
            known = zone.startswith("boundary:")
            state(
                name,
                PLACED,
                [],
                {"origin": "extraction"}
                | ({"entity": _name_of(zone)} if known else {"value": zone}),
            )
        for field, value in held.items():
            if field not in STRUCTURE:
                state(name, field, [], {"origin": "extraction", "value": value})
    for position, held in enumerate(dump["assumptions"]):
        state(
            _name_of(held["element_id"]),
            "assumption",
            [],
            {
                "origin": "extraction",
                "property": held["attribute"],
                "value": held["assumption"],
                "explanation": held["basis"],
                "position": position,
            },
        )
    for position, held in enumerate(dump["capabilities"]):
        state(
            SYSTEM,
            "capability",
            [],
            {
                "origin": held["origin"],
                "property": held["capability"],
                "value": held["state"],
                "evidence": [
                    {"label": held["source_label"], "excerpt": held["source_excerpt"]}
                ],
                "explanation": held["basis"],
                "position": position,
            },
        )
    for field in PROCESSING:
        for position, held in enumerate(dump.get(field, [])):
            detail = _renamed(held, _name_of, str)
            record["processing"].append(
                {"did": field, "position": position, "detail": detail}
            )
    if model.covering_zone is not None:
        record["processing"].append(
            {
                "did": "covering-area",
                "position": 0,
                "detail": _name_of(model.covering_zone),
            }
        )
    if catalog is not None:
        _encode_catalog(record, catalog, state)
    return record


def _encode_catalog(record: Record, catalog: AssertionCatalog, state: Any) -> None:
    record["vocabulary"] = catalog.registry_version
    shown = {element_id(e): e for e in record["entities"] + record["relationships"]}
    for position, subject in enumerate(catalog.subjects):
        named = shown.get(subject.id)
        if named is None:
            named = _name_of(subject.id) | {"evidence": [], "label": subject.label}
            record["entities"].append(named)
        named["subject"] = {"position": position, "type": subject.type}
        if named["label"] != subject.label:
            named["subject"]["label"] = subject.label
    known = {subject.id for subject in catalog.subjects} | set(shown)
    for superseded, rows in ((False, catalog.entries), (True, catalog.superseded)):
        for position, row in enumerate(rows):
            held = row.model_dump(mode="json")
            scope = [[q["kind"], q["value"]] for q in held.pop("scope")]
            about, name = _name_of(held.pop("subject")), held.pop("predicate")
            value = held.pop("value")
            held["position"] = position
            if superseded:
                held["superseded"] = True
            # A value that names a subject is a relationship to that entity.
            named = {"entity": _name_of(value)} if value in known else {"value": value}
            state(about, name, scope, held | named)


# --- The view ----------------------------------------------------------------


def _ordered(items: Iterable[dict]) -> list[dict]:
    """By position where the record keeps one, else by the content itself."""
    return sorted(
        items,
        key=lambda item: (item.get("position", 0), json.dumps(item, sort_keys=True)),
    )


def _value(observation: Mapping[str, Any]) -> Any:
    named = observation.get("entity")
    return observation["value"] if named is None else element_id(named)


def _from(statements: Iterable[dict], name: str) -> list[dict]:
    return _ordered(
        observation
        for held in statements
        if held["property"] == name
        for observation in held["observations"]
        if "basis" not in observation
    )


def diagram(record: Record) -> tuple[SystemModel, AssertionCatalog | None]:
    """The data flow diagram and the catalog of rows that the record gives."""
    about: dict[str, list[dict]] = defaultdict(list)
    for held in record["statements"]:
        about[json.dumps(held["about"], sort_keys=True)].append(held)

    def element(item: dict) -> dict[str, Any]:
        name = {
            k: item[k] for k in ("type", "key", "relationship", "ends") if k in item
        }
        out = {
            "id": element_id(item),
            "name": item["label"],
            "citations": item["evidence"],
        }
        own = about[json.dumps(name, sort_keys=True)]
        if "relationship" in item:
            out["source"], out["destination"] = map(element_id, item["ends"])
        for held in own:
            for observation in held["observations"]:
                if "basis" in observation or held["property"] in (
                    "assumption",
                    "holds",
                ):
                    continue
                field = "trust_zone" if held["property"] == PLACED else held["property"]
                out[field] = _value(observation)
        out["assets"] = [found["value"] for found in _from(own, "holds")]
        return out

    model: dict[str, Any] = defaultdict(list)
    for item in _ordered(e for e in record["entities"] if e["type"] in SHOWN):
        # The catalog can name a subject that extraction did not write.
        own = about[
            json.dumps({"type": item["type"], "key": item["key"]}, sort_keys=True)
        ]
        if any("basis" not in found for held in own for found in held["observations"]):
            model[SHOWN[item["type"]][1]].append(element(item))
    for item in _ordered(
        r for r in record["relationships"] if r["relationship"] == SENDS
    ):
        model["data_flows"].append(element(item))
    for held in record["statements"]:
        for observation in held["observations"]:
            if held["property"] == "assumption":
                model["assumptions"].append(
                    {
                        "position": observation.get("position", 0),
                        "assumption": observation["value"],
                        "element_id": element_id(held["about"]),
                        "attribute": observation["property"],
                        "basis": observation["explanation"],
                    }
                )
            elif held["property"] == "capability":
                (quote,) = observation["evidence"]
                model["capabilities"].append(
                    {
                        "position": observation.get("position", 0),
                        "capability": observation["property"],
                        "state": observation["value"],
                        "source_excerpt": quote["excerpt"],
                        "source_label": quote["label"],
                        "origin": observation["origin"],
                        "basis": observation["explanation"],
                    }
                )
    for name in ("assumptions", "capabilities"):
        model[name] = [
            {k: v for k, v in item.items() if k != "position"}
            for item in _ordered(model[name])
        ]
    for item in _ordered(record["processing"]):
        if item["did"] == "covering-area":
            model["covering_zone"] = element_id(item["detail"])
        else:
            model[item["did"]].append(_renamed(item["detail"], element_id, dict))
    return SystemModel.model_validate(dict(model)), _catalog(record)


def _catalog(record: Record) -> AssertionCatalog | None:
    if "vocabulary" not in record:
        return None
    subjects = _ordered(
        {
            "position": item["subject"].get("position", 0),
            "id": element_id(item),
            "type": item["subject"]["type"],
            "label": item["subject"].get("label", item["label"]),
        }
        for item in record["entities"] + record["relationships"]
        if "subject" in item
    )
    rows: dict[bool, list[dict]] = {False: [], True: []}
    for held in record["statements"]:
        for observation in held["observations"]:
            if "basis" not in observation:
                continue
            row = {
                k: v
                for k, v in observation.items()
                if k not in ("superseded", "entity", "value", "scope")
            }
            row |= {
                "subject": element_id(held["about"]),
                "predicate": held["property"],
                "scope": [
                    {"kind": kind, "value": value}
                    for kind, value in observation.get("scope", held["scope"])
                ],
                "value": _value(observation),
            }
            rows[bool(observation.get("superseded"))].append(row)

    def built(items: list[dict]) -> list[Assertion]:
        return [
            Assertion.model_validate({k: v for k, v in item.items() if k != "position"})
            for item in _ordered(items)
        ]

    return AssertionCatalog(
        registry_version=record["vocabulary"],
        subjects=[
            Subject(id=s["id"], type=s["type"], label=s["label"]) for s in subjects
        ],
        entries=built(rows[False]),
        superseded=built(rows[True]),
    )


def missing(record: Record) -> list[str]:
    """What a diagram of the record cannot show, in words."""
    areas = [e for e in record["entities"] if e["type"] == "area"]
    out = [] if areas else ["no source states a trust boundary"]
    placed = {
        json.dumps(held["about"], sort_keys=True)
        for held in record["statements"]
        if held["property"] == PLACED
        and any("entity" in o for o in held["observations"])
    }
    for item in record["entities"]:
        name = json.dumps({"type": item["type"], "key": item["key"]}, sort_keys=True)
        if item["type"] in SHOWN and item["type"] != "area" and name not in placed:
            out.append(f"no source places {element_id(item)}")
    if not record["relationships"]:
        out.append("no source states a data flow")
    return out
