"""Say where each lead of a lane went: ``python account_leads.py``.

Experiment 1 of #3148. ``criteria-leads.frozen.txt`` holds the states and the
rules. The script reads the stored lane answers of QA-2026-12-29-01 and
QA-2026-12-30-01, runs the shipped preparation and the shipped fan-in over them,
sends no request and writes ``leads.json``. :func:`account_block` reads the
STRIDE block of a Report that holds links.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

from evals.harness.descendants import lane_must_finds
from evals.harness.lane_replay import PreparedToday, captured_candidates, prepare_today
from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import GoldenCase, load_case
from katra.candidates import Candidate
from katra.claims import FrameworkAnalysis
from katra.evidence import known_proposals
from katra.fan_in import FanIn, fan_in
from katra.frameworks import PACKAGES
from katra.frameworks.stride.record import ThreatProposals
from katra.graph import typed_graph
from katra.graph_state import (
    PARKED_RULED_IN,
    PARKED_RULED_OUT,
    STATE_SOURCE_TEXTS,
    STATE_VALID_MODEL,
    FrameworkNodes,
    GraphKeys,
    seeded_source_texts,
)
from katra.system_model import SystemModel, cited_model

HERE = Path(__file__).parent
FIRST = HERE.parent / "QA-2026-12-29-01"
SECOND = HERE.parent / "QA-2026-12-30-01"
STRIDE = PACKAGES["stride"]

NOT_DELIVERED = "not delivered"
UNKNOWN = "unknown"
NO_LINK = "delivered, no link"
KEPT = "kept by the fan-in, critic unknown"
DROPPED = "each linked claim dropped by the fan-in"
SURVIVES = "survives in the Report"
RETURNED = "returned with its unit"
REJECTED = "each linked claim rejected by the critic"

#: The two fields that a stored answer leaves out. No drop reads them.
FILLER = {
    "severity": {
        "likelihood": "medium",
        "impact": "medium",
        "justification": "not stored",
    },
    "mitigations": [],
}


class Lead(NamedTuple):
    """One lead of a request, its state, and the causes where claims dropped."""

    lead: str
    rule: str
    state: str
    causes: tuple[str, ...] = ()


def lead_states(
    leads: Iterable[Candidate],
    claims: Sequence[Mapping[str, Any]],
    kept: frozenset[int],
    causes: Mapping[int, str],
) -> list[Lead]:
    """The state of each lead of one answer.

    ``kept`` holds the place of each claim that the fan-in keeps, and ``causes``
    the recorded cause of each other claim.
    """
    named: dict[str, list[int]] = defaultdict(list)
    for place, claim in enumerate(claims):
        for ref in claim.get("candidate_refs") or ():
            named[ref].append(place)
    has_links = all("candidate_refs" in claim for claim in claims)
    states = []
    for lead in leads:
        places = named[lead.id]
        if not has_links:
            states.append(Lead(lead.id, lead.rule_id, UNKNOWN))
        elif not places:
            states.append(Lead(lead.id, lead.rule_id, NO_LINK))
        elif kept.intersection(places):
            states.append(Lead(lead.id, lead.rule_id, KEPT))
        else:
            why = tuple(sorted({causes[place] for place in places}))
            states.append(Lead(lead.id, lead.rule_id, DROPPED, why))
    return states


def account_block(
    block: FrameworkAnalysis, leads: Mapping[str, Sequence[Candidate]]
) -> dict[str, list[Lead]]:
    """The state of each lead of a STRIDE block, by lane.

    ``leads`` is what each lane read. The block narrows its links to the claims
    that it holds, so where a claim of the lane was dropped, a lead with no link
    is unknown.
    """
    place = {
        claim.id: state
        for state, claims in (
            (REJECTED, block.rejected_claims),
            (SURVIVES, [*block.claims, *block.mitigated_claims]),
        )
        for claim in claims
    } | {returned.claim_id: RETURNED for returned in block.returned_claims}
    linked: dict[tuple[str, tuple[str, ...]], set[str]] = defaultdict(set)
    for link in block.answered_candidates or ():
        linked[link.rule_id, tuple(link.element_ids)].add(place[link.claim_id])
    found = {}
    for lane, offered in leads.items():
        prefix = STRIDE.compose_id(lane, "")
        lost = any(d.claim_id.startswith(prefix) for d in block.dropped_claims)
        silent = UNKNOWN if lost or block.answered_candidates is None else NO_LINK
        found[lane] = [
            Lead(
                lead.id,
                lead.rule_id,
                next(
                    (
                        state
                        for state in (SURVIVES, RETURNED, REJECTED)
                        if state in linked[lead.rule_id, tuple(lead.element_ids)]
                    ),
                    silent,
                ),
            )
            for lead in offered
        ]
    return found


@cache
def case_today(case_id: str) -> tuple[GoldenCase, PreparedToday]:
    """A case, and what the shipped preparation gives its lanes today."""
    case = load_case(CORPUS_DIR / case_id)
    return case, prepare_today(case, "stride", "signed")


def leads_today(case_id: str) -> dict[str, tuple[Candidate, ...]]:
    """Each lead that today's preparation gives, by lane."""
    lanes = case_today(case_id)[1].material["lanes"]["stride"]
    return {
        lane: captured_candidates(held, lane).candidates for lane, held in lanes.items()
    }


def one_lane(state: Mapping[str, Any], lane: str, batch: ThreatProposals) -> FanIn:
    """The shipped fan-in over the answer of one lane, with the state of the run."""
    nodes = FrameworkNodes("stride")
    session = GraphKeys.of(["stride"]).state(SimpleNamespace(state=state))
    model = SystemModel.model_validate(cited_model(STATE_VALID_MODEL.required(state)))
    return fan_in(
        {lane: batch},
        nodes.package,
        typed_graph(session, model),
        seeded_source_texts(STATE_SOURCE_TEXTS.of(state)),
        nodes.parked(PARKED_RULED_OUT).of(state) or {},
        ruled_in=nodes.parked(PARKED_RULED_IN).of(state) or {},
    )


def filled(claims: Sequence[Mapping[str, Any]]) -> ThreatProposals:
    """The stored claims as the batch that the fan-in reads."""
    batch = ThreatProposals.model_validate(
        {
            "claims": [
                {k: v for k, v in claim.items() if k != "claim"} | FILLER
                for claim in claims
            ]
        }
    )
    if len(batch.claims) != len(claims):
        raise ValueError(f"{batch.invalid} of the stored claims do not parse")
    return batch


def fates(
    merged: FanIn, lane: str, batch: ThreatProposals
) -> tuple[frozenset[int], dict[int, str]]:
    """The places of the claims that the fan-in kept, and why each other one went."""
    drafts = {draft.id for draft in merged.drafts}
    causes = {drop.claim_id: str(drop.cause) for drop in merged.marks.dropped_claims}
    known, _ = known_proposals(batch.claims, STRIDE, lane)
    ids = [STRIDE.compose_id(lane, claim.sequence) for claim in known]
    if len(ids) != len(batch.claims) or len(set(ids)) != len(ids):
        raise ValueError("a stored claim has no ID of its own")
    return (
        frozenset(place for place, each in enumerate(ids) if each in drafts),
        {place: causes[each] for place, each in enumerate(ids) if each not in drafts},
    )


def missed_at_open_leads(
    case: GoldenCase, lane: str, found: Sequence[int], open_leads: Sequence[Candidate]
) -> dict[int, bool]:
    """Each must-find of the lane that the claims missed, and if a lead with no
    link sits at its place, by the grain of the criteria."""
    missed = {}
    for index, claim in enumerate(case.stride_claims()):
        if not claim.must_find or claim.category != lane or index in found:
            continue
        place = set(claim.affected_element_ids)
        missed[index] = any(
            place <= set(lead.element_ids) or set(lead.element_ids) <= place
            for lead in open_leads
        )
    return missed


def rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def arms() -> dict[str, list[dict[str, Any]]]:
    """The stored calls of each run and text."""
    repeat, first = (
        rows(FIRST / "outputs-repeat.jsonl"),
        rows(SECOND / "outputs.jsonl"),
    )
    return {
        "24 lanes, present text": rows(FIRST / "outputs.jsonl"),
        "24 lanes, text with no links": rows(FIRST / "outputs-old-prompt.jsonl"),
        "tampering, first repeat": [c for c in repeat if c["prompt"] == "new"],
        "tampering, present text": [c for c in first if c["text"] == "present"],
        "tampering, second text": [c for c in first if c["text"] == "second"],
        "tampering, third text": rows(SECOND / "outputs-third.jsonl"),
    }


def stored_leads(call: Mapping[str, Any]) -> list[tuple[str, ...]] | None:
    """The leads that the record of a call holds, or ``None`` where it holds none."""
    if "candidate_set" in call:
        held = call["candidate_set"]["candidates"]
    elif "sheet" in call:
        lanes = json.loads((SECOND / "lanes.json").read_text("utf-8"))
        held = lanes[call["case"]]["candidates"]
    else:
        return None
    return [(lead["id"], lead["rule_id"], *lead["element_ids"]) for lead in held]


def account_call(call: Mapping[str, Any]) -> dict[str, Any]:
    """One stored call: its leads, its claims with no lead, and its misses."""
    case, prepared = case_today(call["case"])
    lane, claims = call["lane"], call["claims"]
    leads = leads_today(call["case"])[lane]
    stored = stored_leads(call)
    batch = filled(claims)
    merged = one_lane(prepared.state, lane, batch)
    kept, causes = fates(merged, lane, batch)
    states = lead_states(leads, claims, kept, causes)
    open_ids = {each.lead for each in states if each.state == NO_LINK}
    found = lane_must_finds(case, prepared.state, lane, batch)
    return {
        "call": call["call"],
        "case": call["case"],
        "lane": lane,
        "same leads": stored
        and stored == [(c.id, c.rule_id, *c.element_ids) for c in leads],
        "leads": [each._asdict() for each in states],
        "claims": len(claims),
        "claims with no lead": sum(
            claim.get("candidate_refs") == [] for claim in claims
        )
        if "candidate_refs" in claims[0]
        else None,
        "claims dropped": {str(place): why for place, why in sorted(causes.items())},
        "linked claims dropped": sum(
            bool(claims[p].get("candidate_refs")) for p in causes
        ),
        "must-finds": list(found),
        "missed must-finds, lead open at the place": missed_at_open_leads(
            case, lane, found, [lead for lead in leads if lead.id in open_ids]
        ),
    }


def summary(calls: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The figures of one arm."""
    states = Counter(lead["state"] for call in calls for lead in call["leads"])
    by_place: dict[str, Counter[str]] = defaultdict(Counter)
    for call in calls:
        for place in (call["lane"], call["case"]):
            by_place[place].update(lead["state"] for lead in call["leads"])
    asked: Counter[str] = Counter(call["case"] + "/" + call["lane"] for call in calls)
    open_misses: Counter[str] = Counter()
    misses: Counter[str] = Counter()
    for call in calls:
        for index, at_open in call["missed must-finds, lead open at the place"].items():
            key = f"{call['case']}/{call['lane']}/{index}"
            misses[key] += 1
            open_misses[key] += at_open
    return {
        "calls": len(calls),
        "leads": states.total(),
        "states": dict(states),
        "states by lane and by case": {p: dict(c) for p, c in by_place.items()},
        "calls with the same leads today": dict(
            Counter(str(call["same leads"]) for call in calls)
        ),
        "claims": sum(call["claims"] for call in calls),
        "claims with no lead": sum(call["claims with no lead"] or 0 for call in calls)
        if calls[0]["claims with no lead"] is not None
        else None,
        "claims dropped": dict(
            Counter(why for call in calls for why in call["claims dropped"].values())
        ),
        "linked claims dropped": sum(call["linked claims dropped"] for call in calls),
        "must-finds matched": sum(len(call["must-finds"]) for call in calls),
        "misses": dict(misses),
        "misses at a lead with no link": sum(open_misses.values()),
        "must-finds missed at a lead with no link, in half or more of their calls": [
            key
            for key, count in open_misses.items()
            if 2 * count >= asked[key.rsplit("/", 1)[0]]
        ],
    }


def not_asked(calls: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Each lane of the cases that holds leads and that the run did not ask."""
    asked = {(call["case"], call["lane"]) for call in calls}
    return {
        f"{case}/{lane}": len(leads)
        for case in sorted({call["case"] for call in calls})
        for lane, leads in leads_today(case).items()
        if leads and (case, lane) not in asked
    }


def main() -> None:
    held = {
        name: [account_call(call) for call in calls] for name, calls in arms().items()
    }
    figures = {name: summary(calls) for name, calls in held.items()}
    lanes = "24 lanes, present text"
    figures[lanes][NOT_DELIVERED] = not_asked(held[lanes])
    for name, found in figures.items():
        print(name)
        for key, value in found.items():
            print(f"  {key}: {value}")
    text = json.dumps({"figures": figures, "calls": held}, indent=1, sort_keys=True)
    (HERE / "leads.json").write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
