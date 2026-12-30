"""Experiment 4 of #3148: ``python evals/experiments/QA-2026-12-30-02/assumptions.py``.

It traces each assumed zone to the crossings, the leads and the claims that
depend on it, and then changes only that zone in a copy of the model, by the
rules in ``criteria-assumptions.frozen.txt``. The shipped code computes each
crossing and each lead. No model runs, and no verdict is computed. It writes
``assumptions.json``.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from order import reports

from evals.harness.reference import development_cases, load_corpus
from katra.answer_forms import answer_form
from katra.answer_state import passes_floor
from katra.candidates import generate_candidates
from katra.claims import Claim
from katra.early_questions import EarlyQuestion, early_questions
from katra.fact_answers import attribute_place
from katra.frameworks import PACKAGES
from katra.graph_api import RecordGraph
from katra.questions import follow_up_needs, follow_up_order
from katra.system_model import (
    UNKNOWN,
    ZONE_ATTRIBUTE,
    ElementControl,
    SystemModel,
)

HERE = Path(__file__).parent
FIRST = HERE.parent / "QA-2026-12-29-01"
SELECTED: Mapping[str, Mapping[str, Mapping[str, Any]]] = {
    "stride": {"stride": {}},
    "stride and asvs": {"stride": {}, "asvs": {"level": 2}},
}
#: A lead: its framework, its rule and its elements.
Lead = tuple[str, str, tuple[str, ...]]
MOVED = 3
#: The Baseline whose reports hold every assumed zone of the four.
ONCE = "6bff717"


@dataclass(frozen=True)
class Derived:
    """What code derives from one model: the crossings and the leads."""

    crossings: Mapping[str, tuple[str, str, bool]]
    leads: Mapping[Lead, str]
    #: The ASVS units and the state that the applicability rule gives them.
    units: Mapping[str, str]

    @classmethod
    def of(cls, model: SystemModel) -> Derived:
        graph = RecordGraph.of_projected(model, None)
        leads = {
            (name, lead.rule_id, tuple(lead.element_ids)): json.dumps(
                lead.facts, sort_keys=True
            )
            for name, package in PACKAGES.items()
            for found in generate_candidates(
                graph, package.lanes, package.rules
            ).values()
            for lead in found.candidates
        }
        units = PACKAGES["asvs"].record.applicability(graph, {"level": 2})
        return cls(
            crossings={
                each.flow_id: (each.source_zone, each.destination_zone, each.decided)
                for each in graph.crossings()
            },
            leads=leads,
            units={unit.unit: unit.state for unit in units},
        )


def with_value(
    model: SystemModel, element: str, attribute: str, value: Any
) -> SystemModel:
    """A copy of ``model`` where only one attribute of one element changes."""
    copied = model.model_copy(deep=True)
    held = copied.get(element)
    if held is None:
        raise KeyError(element)
    setattr(held, attribute, value)
    return copied


def assumed_zones(model: SystemModel) -> list[str]:
    """Each element whose zone an Assumption names, once."""
    return sorted(
        {
            each.element_id
            for each in model.assumptions
            if each.attribute == ZONE_ATTRIBUTE and model.get(each.element_id)
        }
    )


def other_zones(model: SystemModel, element: str) -> list[str]:
    now = getattr(model.get(element), ZONE_ATTRIBUTE)
    zones = [zone.id for zone in model.trust_boundaries] + [UNKNOWN]
    return [zone for zone in zones if zone != now]


def flows_of(model: SystemModel, element: str) -> set[str]:
    return {
        flow.id
        for flow in model.data_flows
        if element in (flow.source, flow.destination)
    }


def differences(before: Mapping, after: Mapping) -> dict[str, set]:
    return {
        "added": after.keys() - before.keys(),
        "removed": before.keys() - after.keys(),
        "changed": {
            key for key in before.keys() & after.keys() if before[key] != after[key]
        },
    }


def trace(model: SystemModel, element: str, claims: Iterable[Claim]) -> dict[str, Any]:
    """The crossings with ``element`` as an assumed end, the leads on them, and
    the claims with a direct dependence and with a shared element."""
    graph = RecordGraph.of_projected(model, None)
    ends = {flow.id: (flow.source, flow.destination) for flow in model.data_flows}
    crossings = {
        each.flow_id
        for each in graph.crossings()
        if element
        in [
            end
            for end, held in zip(
                ends[each.flow_id],
                (each.source_assumed, each.destination_assumed),
                strict=True,
            )
            if held
        ]
    }
    near = flows_of(model, element) | {element}
    direct, shared = [], []
    for claim in claims:
        if any(ground.flow_id in crossings for ground in claim.grounds):
            direct.append(claim.id)
        elif near & set(claim.affected_element_ids):
            shared.append(claim.id)
    return {"crossings": sorted(crossings), "direct": direct, "shared": shared}


def change(
    model: SystemModel, base: Derived, element: str, zone: str, claims: Iterable[Claim]
) -> dict[str, Any]:
    """What one other zone adds, removes and changes, against both predictions."""
    after = Derived.of(with_value(model, element, ZONE_ATTRIBUTE, zone))
    crossings = differences(base.crossings, after.crossings)
    leads = differences(base.leads, after.leads)
    near = flows_of(model, element)
    predicted = set(trace(model, element, ())["crossings"])
    moved = set().union(*crossings.values())
    moved_leads = set().union(*leads.values())
    resting = [
        claim.id
        for claim in claims
        if any(ground.flow_id in crossings["removed"] for ground in claim.grounds)
    ]
    undecided = {
        flow for flow in crossings["changed"] if not after.crossings[flow][2]
    } - {flow for flow, held in base.crossings.items() if not held[2]}
    return {
        "zone": zone,
        "crossings": {kind: sorted(found) for kind, found in crossings.items()},
        "crossings now undecided": sorted(undecided),
        "leads": {
            name: {
                kind: sorted(
                    f"{rule} on {', '.join(elements)}"
                    for framework, rule, elements in found
                    if framework == name
                )
                for kind, found in leads.items()
            }
            for name in PACKAGES
        },
        "asvs units that change state": sorted(
            unit for unit, state in base.units.items() if after.units[unit] != state
        ),
        "crossings outside prediction A": sorted(moved - predicted),
        "outside prediction B": sorted(moved - near)
        + sorted(str(lead) for lead in moved_leads if not near & set(lead[2])),
        "claims that rest on a crossing that goes away": resting,
    }


# --- The question about the zone -------------------------------------------


def alternatives(model: SystemModel, question: EarlyQuestion) -> list[Any] | None:
    """The other values of the attribute of ``question``, or ``None`` where the
    answer is free text or the question names no attribute."""
    element, attribute = attribute_place(question.key)
    if question.kind != "attribute" or not attribute:
        return None
    if attribute == ZONE_ATTRIBUTE:
        return list(other_zones(model, element))
    if isinstance(getattr(model.get(element), attribute), ElementControl):
        return [
            ElementControl(state="stated", detail="mutual TLS"),
            ElementControl(state="absent"),
        ]
    form = answer_form(question.key, RecordGraph.of_extracted(model, None))
    return list(form.choices) or None


def lead_effects(
    model: SystemModel, base: Derived, question: EarlyQuestion, names: Iterable[str]
) -> tuple[int, float] | None:
    """How many leads of ``names`` another value adds or removes: the most, and
    the mean over the answers that a person can give.

    The frozen criteria name the first count only. The second one leaves out
    "unknown", which no answer writes, and it counts the answer "the assumed
    zone is right", which moves no lead.
    """
    values = alternatives(model, question)
    if values is None:
        return None
    element, attribute = attribute_place(question.key)
    found = {}
    for value in values:
        after = Derived.of(with_value(model, element, attribute, value))
        leads = differences(base.leads, after.leads)
        found[str(value)] = sum(
            lead[0] in names for lead in leads["added"] | leads["removed"]
        )
    most = max(found.values(), default=0)
    if attribute == ZONE_ATTRIBUTE:
        found.pop(UNKNOWN, None)
        found["the assumed zone"] = 0
    return most, sum(found.values()) / len(found)


def zone_places(model: SystemModel, base: Derived) -> dict[str, dict[str, Any]]:
    """For each selection and assumed zone, the place of its early question."""
    graph = RecordGraph.of_extracted(model, None)
    found: dict[str, dict[str, Any]] = {}
    for label, frameworks in SELECTED.items():
        listed = early_questions(graph, frameworks)
        effects = [
            (question, effect)
            for question in listed
            if (effect := lead_effects(model, base, question, frameworks)) is not None
        ]
        by_most, by_mean = (
            [one for one, _ in sorted(effects, key=lambda pair: -pair[1][at])]
            for at in (0, 1)
        )
        for element in assumed_zones(model):
            at = next(
                (
                    place
                    for place, (question, _) in enumerate(effects, 1)
                    if attribute_place(question.key) == (element, ZONE_ATTRIBUTE)
                ),
                None,
            )
            row: dict[str, Any] = {"asked": at is not None}
            if at is not None:
                question, (most, mean) = effects[at - 1]
                place, place_by_mean = (
                    1 + order.index(question) for order in (by_most, by_mean)
                )
                row |= {
                    "passes the floor": passes_floor(question, listed),
                    "place in the whole list": 1 + listed.index(question),
                    "of": len(listed),
                    "place among attribute questions": at,
                    "of these": len(effects),
                    "lead effect": most,
                    "place by lead effect": place,
                    "earlier place justified": at - place >= MOVED,
                    "mean lead effect": round(mean, 2),
                    "place by mean effect": place_by_mean,
                    "earlier by mean effect": at - place_by_mean >= MOVED,
                }
            found.setdefault(label, {})[element] = row
    return found


def follow_up_place(report: Any, element: str) -> dict[str, Any]:
    needs = follow_up_needs(report.analyses, report.graph())
    order = [key for _, key in follow_up_order(needs)]
    key = next(
        (one for one in order if attribute_place(one) == (element, ZONE_ATTRIBUTE)),
        None,
    )
    return {
        "place": None if key is None else 1 + order.index(key),
        "of": len(order),
        "waiting findings": 0
        if key is None
        else sum(key in keys for keys in needs.waiting.values()),
    }


# --- The data --------------------------------------------------------------


def read_model(
    model: SystemModel, claims: list[Claim], report: Any = None
) -> dict[str, Any]:
    """Everything the record holds for one model."""
    original = model.model_dump_json()
    base = Derived.of(model)
    zones = {
        element: {
            "zone": getattr(model.get(element), ZONE_ATTRIBUTE),
            "trace": trace(model, element, claims),
            "changes": [
                change(model, base, element, zone, claims)
                for zone in other_zones(model, element)
            ],
            **(
                {}
                if report is None
                else {"follow-up": follow_up_place(report, element)}
            ),
        }
        for element in assumed_zones(model)
    }
    found = {"zones": zones, "early": zone_places(model, base) if zones else {}}
    assert model.model_dump_json() == original
    return found


def linked() -> dict[str, dict[str, Any]]:
    """The 24 answers of QA-2026-12-29-01, which hold the links of each claim:
    the claims that link a lead on an assumed zone, that cite its crossing, or
    both. The facts of the lead say which end is assumed."""
    found: dict[str, Counter[str]] = {}
    text = (FIRST / "outputs.jsonl").read_text(encoding="utf-8")
    for call in map(json.loads, text.splitlines()):
        leads = {
            lead["id"]: lead["element_ids"]
            for lead in call["candidate_set"]["candidates"]
            if lead["facts"].get("source_zone_assumed")
            or lead["facts"].get("destination_zone_assumed")
        }
        flows = {
            element
            for elements in leads.values()
            for element in elements
            if element.startswith("flow:")
        }
        row = found.setdefault(call["case"], Counter())
        for claim in call["claims"]:
            lead = any(ref in leads for ref in claim["candidate_refs"])
            ground = any(f"crossing:{flow}" in claim["evidence_refs"] for flow in flows)
            row["claims"] += 1
            row["links a lead on an assumed zone"] += lead
            row["cites the crossing of such a lead"] += ground
            row["does both"] += lead and ground
    return {case: dict(row) for case, row in found.items()}


def summary(held: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    """The counts over every zone and every other zone of ``held``."""
    total: Counter[str] = Counter()
    places: dict[str, Counter[str]] = {label: Counter() for label in SELECTED}
    for row in held.values():
        for zone in row["zones"].values():
            total["assumed zones"] += 1
            total["zones with a crossing"] += bool(zone["trace"]["crossings"])
            total["claims, direct"] += len(zone["trace"]["direct"])
            total["claims, shared element"] += len(zone["trace"]["shared"])
            if "follow-up" in zone:
                total["zones the follow-up asks"] += (
                    zone["follow-up"]["place"] is not None
                )
                total["findings that wait on a zone"] += zone["follow-up"][
                    "waiting findings"
                ]
            total["zones where a change adds a crossing"] += any(
                one["crossings"]["added"] for one in zone["changes"]
            )
            for one in zone["changes"]:
                total["changes"] += 1
                total["changes that add a crossing"] += bool(one["crossings"]["added"])
                placed = one["zone"] != UNKNOWN
                total["changes to a trust boundary"] += placed
                total["changes to a trust boundary that add a crossing"] += (
                    placed and bool(one["crossings"]["added"])
                )
                total["changes that add a crossing and a lead"] += bool(
                    one["crossings"]["added"]
                ) and any(leads["added"] for leads in one["leads"].values())
                total["changes that remove a crossing"] += bool(
                    one["crossings"]["removed"]
                )
                total["changes outside prediction A"] += bool(
                    one["crossings outside prediction A"]
                )
                total["changes outside prediction B"] += bool(
                    one["outside prediction B"]
                )
                total["changes that move an ASVS unit"] += bool(
                    one["asvs units that change state"]
                )
                for name, leads in one["leads"].items():
                    for kind, found in leads.items():
                        total[f"{name} leads {kind}"] += len(found)
        for label, zones in row["early"].items():
            for place in zones.values():
                seen = places[label]
                seen["assumed zones"] += 1
                seen["asked"] += place["asked"]
                seen["passes the floor"] += place.get("passes the floor", False)
                seen["earlier place justified"] += place.get(
                    "earlier place justified", False
                )
                seen["earlier by mean effect"] += place.get(
                    "earlier by mean effect", False
                )
                if place["asked"]:
                    seen["in the lower half of the list"] += (
                        2 * place["place in the whole list"] > place["of"]
                    )
    return {
        "counts": dict(total),
        "early list": {label: dict(row) for label, row in places.items()},
    }


def main() -> None:
    held = {}
    for name, report in reports().items():
        (block,) = report.analyses
        held[name] = read_model(report.system_model, list(block.claims), report)
    blessed = {
        case.id: case.model
        for case in development_cases(load_corpus(Path("evals/corpus")))
        # The criteria leave out 14 and 15 too, which the ledger exhausted.
        if not case.meta.holdout
    }
    corpus = {name: read_model(model, []) for name, model in blessed.items()}
    held = {name: row for name, row in held.items() if row["zones"]}
    corpus = {name: row for name, row in corpus.items() if row["zones"]}
    same = sum(
        getattr(blessed[name.split("/")[1]].get(element), ZONE_ATTRIBUTE, None)
        == zone["zone"]
        for name, row in held.items()
        for element, zone in row["zones"].items()
    )
    zones = {
        (name.split("/")[1], element)
        for name, row in held.items()
        for element in row["zones"]
    }
    once = {
        (name.split("/")[1], element)
        for name, row in held.items()
        if name.startswith(ONCE)
        for element in row["zones"]
    }
    assert zones == once
    found = {
        "assumed zones of the reports that equal the blessed zone": same,
        "reports": summary(held),
        # This Baseline holds each assumed zone of the reports, once.
        "reports, each zone once": summary(
            {name: row for name, row in held.items() if name.startswith(ONCE)}
        ),
        "corpus": summary(corpus),
        "linked claims": linked(),
        "by report": held,
        "by corpus case": corpus,
    }
    (HERE / "assumptions.json").write_text(json.dumps(found) + "\n", encoding="utf-8")
    shown = {name: row for name, row in found.items() if not name.startswith("by ")}
    print(json.dumps(shown, indent=1))


if __name__ == "__main__":
    main()
