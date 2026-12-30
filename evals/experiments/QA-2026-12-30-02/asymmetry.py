"""Experiment 3 of #3148: ``python evals/experiments/QA-2026-12-30-02/asymmetry.py``.

A read-only prototype. It compares the disclosure and the alteration on the path
of one flow in the stored answers of two earlier runs, by the rules in
``criteria-asymmetry.frozen.txt``. A flag is a cue for a person and never proof
of a missed threat. It sends no request and writes ``asymmetry.json``.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from order import reports

from evals.harness.lane_replay import prepare_today
from evals.harness.reference import load_case, refuse_holdout
from katra.assertions import Assertion, AssertionCatalog, assertion_id
from katra.candidates import generate_candidates
from katra.frameworks import PACKAGES
from katra.graph import typed_graph
from katra.graph_api import Observation, RecordGraph, SystemGraph
from katra.graph_state import STATE_VALID_MODEL
from katra.scopes import chain_state
from katra.system_model import DataFlow, ElementControl, SystemModel
from tests.factories import valid_model

HERE = Path(__file__).parent
FIRST = HERE.parent / "QA-2026-12-29-01"
SECOND = HERE.parent / "QA-2026-12-30-01"

Side = Literal["disclosure", "alteration"]
#: The rule that says that a side applies to a flow, and the verb that states it.
RULE: Mapping[Side, str] = {
    "disclosure": "information-disclosure-unprotected-sensitive-transit",
    "alteration": "tampering-unprotected-transit-crossing",
}
VERB: Mapping[Side, str] = {"disclosure": "intercept", "alteration": "alter-in-transit"}
OTHER: Mapping[Side, Side] = {"disclosure": "alteration", "alteration": "disclosure"}


@dataclass(frozen=True)
class Stated:
    """One claim, as the check reads it."""

    verb: str
    elements: frozenset[str]
    rows: tuple[Observation, ...] = ()


@dataclass(frozen=True)
class Flag:
    """One flow where one side is stated and the other is not."""

    flow: str
    missing: Side
    reason: Literal["not stated", "different environments"]


def applies(graph: SystemGraph) -> dict[Side, set[str]]:
    """The flows that each side applies to, by the shipped rules."""
    package = PACKAGES["stride"]
    sets = generate_candidates(graph, package.lanes, package.rules)
    leads = [lead for found in sets.values() for lead in found.candidates]
    return {
        side: {lead.element_ids[0] for lead in leads if lead.rule_id == rule}
        for side, rule in RULE.items()
    }


def check(
    applicable: Mapping[Side, set[str]], claims: Iterable[Stated]
) -> tuple[list[Flag], int]:
    """The flags, and the pairs whose scopes leave the comparison open."""
    held: dict[tuple[str, Side], list[Stated]] = defaultdict(list)
    for claim in claims:
        for side, verb in VERB.items():
            if claim.verb == verb:
                for element in claim.elements:
                    held[element, side].append(claim)
    flags, scope_open = [], 0
    for flow in sorted(applicable["disclosure"] & applicable["alteration"]):
        for side in VERB:
            other = OTHER[side]
            if not held[flow, side]:
                continue
            if not held[flow, other]:
                flags.append(Flag(flow, other, "not stated"))
                continue
            for claim in held[flow, side]:
                states = [
                    chain_state(claim.rows + answer.rows)[0]
                    if claim.rows and answer.rows
                    else "compatible"
                    for answer in held[flow, other]
                ]
                if set(states) == {"incompatible"}:
                    flags.append(Flag(flow, other, "different environments"))
                # Each pair of claims counts once, from the side of the disclosure.
                if side == "disclosure":
                    scope_open += states.count("indeterminate")
    return flags, scope_open


# --- The constructed cases -------------------------------------------------


def constructed() -> dict[str, dict[str, Any]]:
    """Each constructed case of the criteria: the flags and the expected ones."""
    model = valid_model()
    flow = model.data_flows[0]
    unknown = ElementControl(state="unknown")
    both = _with(model, encryption_in_transit=unknown)
    inside = _with(model, encryption_in_transit=unknown, source="process:web-app")
    bare = both.model_copy(deep=True)
    for element in bare.elements():
        if hasattr(element, "assets"):
            element.assets = []
    rows = _scoped_rows(both, flow.id)
    read = Stated("intercept", frozenset({flow.id}))
    alter = Stated("alter-in-transit", frozenset({flow.id}))
    forged = Stated("forge", frozenset({flow.id}))
    cases: dict[str, tuple[SystemModel, list[Stated], list[str]]] = {
        "both apply, both stated": (both, [read, alter], []),
        "both apply, only disclosure stated": (both, [read], ["alteration"]),
        "both apply, only alteration stated": (both, [alter], ["disclosure"]),
        "both apply, neither stated": (both, [], []),
        "only disclosure applies: no crossing": (inside, [read], []),
        "only alteration applies: no sensitive asset": (bare, [alter], []),
        "neither applies: TLS is stated": (model, [read], []),
        "a forged caller beside a disclosure": (both, [read, forged], ["alteration"]),
        "a forged caller alone": (both, [forged], []),
        "staging disclosure, production alteration": (
            both,
            [replace(read, rows=(rows[1],)), replace(alter, rows=(rows[0],))],
            ["alteration", "disclosure"],
        ),
        "staging disclosure, staging alteration": (
            both,
            [replace(read, rows=(rows[1],)), replace(alter, rows=(rows[1],))],
            [],
        ),
    }
    found = {}
    for name, (case, claims, expected) in cases.items():
        flags, _ = check(applies(RecordGraph.of_projected(case, None)), claims)
        missing = sorted(flag.missing for flag in flags if flag.flow == flow.id)
        found[name] = {"missing": missing, "as expected": missing == expected}
    return found


def _with(model: SystemModel, **changes: Any) -> SystemModel:
    """A copy of ``model`` whose first flow has ``changes``."""
    copied = model.model_copy(deep=True)
    for name, value in changes.items():
        setattr(copied.data_flows[0], name, value)
    return copied


def _scoped_rows(model: SystemModel, flow: str) -> list[Observation]:
    """What production and staging say about the protection of ``flow``."""
    entries = [
        Assertion(
            subject=flow,
            predicate="transport-encryption",
            value=value,
            scope=[{"kind": "environment", "value": name}],
            basis="stated",
            origin="assertion-pass",
        )
        for name, value in (("production", "TLS 1.3"), ("staging", "absent"))
    ]
    graph = RecordGraph.of_projected(
        model, AssertionCatalog(subjects=[], entries=entries)
    )
    return [graph.observations(assertion_id(entry))[0] for entry in entries]


# --- The stored answers ----------------------------------------------------


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class Case:
    """One corpus case: where each side applies, and what the reference holds."""

    def __init__(self, name: str) -> None:
        refuse_holdout(name)
        case = load_case(Path("evals/corpus") / name)
        state = prepare_today(case, "stride", "signed").state
        model = SystemModel.model_validate(state[STATE_VALID_MODEL])
        graph = typed_graph(state, model)
        self.applies = applies(graph)
        self.rows = {row.id: row for row in graph.observations()}
        self.reference = {
            (side, element)
            for claim in case.references["stride"]
            for side, verb in VERB.items()
            if claim.verb == verb
            for element in claim.affected_element_ids
        }

    def stated(self, claims: Iterable[Mapping[str, Any]]) -> list[Stated]:
        return [
            Stated(
                claim["verb"],
                frozenset(claim["affected_element_ids"]),
                tuple(
                    self.rows[ref] for ref in claim["evidence_refs"] if ref in self.rows
                ),
            )
            for claim in claims
        ]


def tampering_calls() -> list[tuple[str, dict[str, Any], dict[str, set[str]] | None]]:
    """Each stored tampering call: its text, the call, and for the runs with
    labels the leads that the label reader named, by claim."""
    held = []
    first = _answers(FIRST / "labels.json")
    for name, text, labels in (
        ("outputs.jsonl", "December, new prompt", first),
        ("outputs-old-prompt.jsonl", "December, old prompt", None),
        ("outputs-repeat.jsonl", "December, repeat", None),
    ):
        for call in lines(FIRST / name):
            if call["lane"] == "tampering":
                shown = f"{text}, {call['prompt']} prompt" if "prompt" in call else text
                held.append((shown, call, labels))
    for name, labels in (
        ("outputs.jsonl", _answers(SECOND / "labels.json")),
        ("outputs-third.jsonl", _answers(SECOND / "labels-third.json")),
    ):
        held += [(call["text"], call, labels) for call in lines(SECOND / name)]
    return held


def _answers(path: Path) -> dict[str, set[str]]:
    read = json.loads(path.read_text(encoding="utf-8"))
    return {claim: set(row["answers"]) for claim, row in read.items()}


def stored() -> dict[str, Any]:
    """The flags of each text, as useful, noise or unlisted, and each flag."""
    leads = json.loads((SECOND / "lanes.json").read_text(encoding="utf-8"))
    disclosures = {
        name: {
            call["case"]: call["claims"]
            for call in lines(FIRST / name)
            if call["lane"] == "information-disclosure"
        }
        for name in ("outputs.jsonl", "outputs-old-prompt.jsonl")
    }
    cases: dict[str, Case] = {}
    totals: dict[str, Counter[str]] = defaultdict(Counter)
    listed: dict[str, Counter[str]] = defaultdict(Counter)
    for text, call, labels in tampering_calls():
        name = call["case"]
        if name not in cases:
            cases[name] = Case(name)
        case = cases[name]
        source = (
            "outputs-old-prompt.jsonl"
            if text == "December, old prompt"
            else "outputs.jsonl"
        )
        claims = case.stated(disclosures[source][name] + call["claims"])
        flags, scope_open = check(case.applies, claims)
        total = totals[text]
        total["calls"] += 1
        total["calls with labels"] += labels is not None
        total["scope open"] += scope_open
        answered = set()
        if labels is not None:
            answered = {ref for one in call["claims"] for ref in labels[one["claim"]]}
        flow_of = {
            lead["id"]: lead["element_ids"][0]
            for lead in leads[name]["candidates"]
            if lead["rule_id"] == RULE["alteration"]
        }
        by_other_verb = {flow_of[ref] for ref in answered if ref in flow_of}
        for flag in flags:
            kind = (
                "noise"
                if flag.missing == "alteration" and flag.flow in by_other_verb
                else "useful"
                if (flag.missing, flag.flow) in case.reference
                else "unlisted"
            )
            total["flags"] += 1
            total[f"missing {flag.missing}"] += 1
            total[kind] += 1
            total[flag.reason] += 1
            listed[text][f"{name} | {flag.flow} | {flag.missing} | {kind}"] += 1
    return {
        "totals": {text: dict(row) for text, row in totals.items()},
        "flags": {text: dict(sorted(row.items())) for text, row in listed.items()},
        "flows where both apply": {
            name: len(case.applies["disclosure"] & case.applies["alteration"])
            for name, case in cases.items()
        },
    }


# --- The reports -----------------------------------------------------------


def in_reports() -> dict[str, dict[str, int]]:
    """The flags on the 52 Baseline reports, and the flags where a draft that
    the critic rejected states the missing side."""
    totals: dict[str, Counter[str]] = defaultdict(Counter)
    for name, report in reports().items():
        (block,) = report.analyses
        baseline, case = name.split("/")
        wanted = _reference_flows(case)
        named = {flow.id: _flow_name(flow) for flow in report.system_model.data_flows}
        applicable = applies(report.graph())
        kept = _of_claims(block.claims)
        flags, _ = check(applicable, kept)
        rejected = _of_claims(block.rejected_claims)
        total = totals[baseline]
        total["reports"] += 1
        total["flows where both apply"] += len(
            applicable["disclosure"] & applicable["alteration"]
        )
        for flag in flags:
            total["flags"] += 1
            total[f"missing {flag.missing}"] += 1
            total["useful, at least"] += (
                flag.missing,
                named[flag.flow],
            ) in wanted
            total["the critic rejected the missing side"] += any(
                one.verb == VERB[flag.missing] and flag.flow in one.elements
                for one in rejected
            )
    return {name: dict(row) for name, row in totals.items()}


def _flow_name(flow: DataFlow) -> tuple[str, str, str]:
    """What tells a flow of a report from another: the IDs of the flows differ
    from those of the reference set, and the IDs of the other elements agree."""
    return flow.source, flow.destination, flow.name.lower()


def _reference_flows(name: str) -> set[tuple[Side, tuple[str, str, str]]]:
    """Each side that the reference set of a case holds, by the name of its flow."""
    refuse_holdout(name)
    case = load_case(Path("evals/corpus") / name)
    flows = {flow.id: _flow_name(flow) for flow in case.model.data_flows}
    return {
        (side, flows[element])
        for claim in case.references["stride"]
        for side, verb in VERB.items()
        if claim.verb == verb
        for element in claim.affected_element_ids
        if element in flows
    }


def _of_claims(claims: Sequence[Any]) -> list[Stated]:
    return [
        Stated(claim.verb, frozenset(claim.affected_element_ids)) for claim in claims
    ]


def main() -> None:
    found = {
        "constructed": constructed(),
        "stored": stored(),
        "reports": in_reports(),
    }
    (HERE / "asymmetry.json").write_text(
        json.dumps(found, indent=1) + "\n", encoding="utf-8"
    )
    print(json.dumps(found, indent=1))


if __name__ == "__main__":
    main()
