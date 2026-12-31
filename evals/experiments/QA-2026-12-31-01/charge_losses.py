"""Charge the must-finds that the stored STRIDE lane answers miss.

Run from the root of the repository: ``PYTHONPATH=. python
evals/experiments/QA-2026-12-31-01/charge_losses.py``. ``criteria.frozen.txt``
holds the questions and the rules. The script sends no request. It writes
``losses.json``.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from evals.harness.identity import CaseFlows, SubsetVerbIdentity
from evals.harness.lane_replay import PreparedToday, captured_candidates, prepare_today
from evals.harness.ledger import Ledger
from evals.harness.losses import Loss, attribute_case
from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import (
    GoldenCase,
    flows_by_case,
    load_case,
    refuse_holdout,
)
from evals.harness.scorer import score_case
from katra.fan_in import FanIn, fan_in
from katra.frameworks.stride.record import DraftThreat, ThreatProposals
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
ROOT = HERE.parent

#: The fields that a stored answer leaves out. No drop and no match reads them.
FILLER = {
    "severity": {"likelihood": "medium", "impact": "medium", "justification": "none"},
    "mitigations": [],
}
#: The fields of a record that are not fields of a proposal.
RECORD_ONLY = frozenset({"claim"})

Call = Mapping[str, Any]


def calls(path: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (ROOT / path).read_text("utf-8").splitlines()]


def arms() -> dict[str, list[dict[str, Any]]]:
    """The stored calls, by text and by what the run covered."""
    lanes = calls("QA-2026-12-30-04/outputs-lanes.jsonl")
    tampering = calls("QA-2026-12-30-01/outputs.jsonl")
    fourth = [
        *calls("QA-2026-12-30-04/outputs-final.jsonl"),
        *calls("QA-2026-12-30-04/outputs-pooled.jsonl"),
    ]
    return {
        "third, six lanes": [call for call in lanes if call["text"] == "third"],
        "before #3156, six lanes": [
            call for call in lanes if call["text"] == "present"
        ],
        "before #3156, 24 lanes": calls("QA-2026-12-29-01/outputs.jsonl"),
        "fourth (main), tampering": [c for c in fourth if c["lane"] == "tampering"],
        "fourth (main), disclosure": [c for c in fourth if c["lane"] != "tampering"],
        "third, tampering": calls("QA-2026-12-30-01/outputs-third.jsonl"),
        "before #3156, tampering": [c for c in tampering if c["text"] == "present"],
    }


def passes(found: Sequence[Call]) -> Iterator[tuple[str, dict[str, Call]]]:
    """The calls of one case and one pass, by lane."""
    grouped: dict[tuple[str, int], dict[str, Call]] = defaultdict(dict)
    seen: Counter[tuple[str, str]] = Counter()
    for call in found:
        key = (call["case"], call["lane"])
        grouped[call["case"], seen[key]][call["lane"]] = call
        seen[key] += 1
    for (case_id, _), by_lane in grouped.items():
        yield case_id, by_lane


@cache
def case_today(
    case_id: str,
) -> tuple[GoldenCase, PreparedToday, dict[str, CaseFlows]]:
    refuse_holdout(case_id)
    case = load_case(CORPUS_DIR / case_id)
    flows = flows_by_case([case], {case.id: case.graph()})
    return case, prepare_today(case, "stride", "signed"), flows


def proposals(call: Call) -> ThreatProposals:
    claims = [
        {name: value for name, value in claim.items() if name not in RECORD_ONLY}
        | FILLER
        for claim in call["claims"]
    ]
    batch = ThreatProposals.model_validate({"claims": claims})
    if len(batch.claims) != len(claims):
        raise ValueError(f"{batch.invalid} stored claims do not parse")
    return batch


def merged(state: Mapping[str, Any], batches: Mapping[str, ThreatProposals]) -> FanIn:
    """The shipped fan-in over the called lanes of one pass."""
    nodes = FrameworkNodes("stride")
    session = GraphKeys.of(["stride"]).state(SimpleNamespace(state=state))
    model = SystemModel.model_validate(cited_model(STATE_VALID_MODEL.required(state)))
    return fan_in(
        batches,
        nodes.package,
        typed_graph(session, model),
        seeded_source_texts(STATE_SOURCE_TEXTS.of(state)),
        nodes.parked(PARKED_RULED_OUT).of(state) or {},
        ruled_in=nodes.parked(PARKED_RULED_IN).of(state) or {},
    )


def charge(
    case_id: str, by_lane: Mapping[str, Call]
) -> tuple[list[Loss], list[DraftThreat], FanIn, int]:
    """The missed must-finds of the called lanes, the drafts, the fan-in and the
    count of the must-finds of these lanes."""
    case, prepared, flows = case_today(case_id)
    batches = {lane: proposals(call) for lane, call in by_lane.items()}
    result = merged(prepared.state, batches)
    drafts = [draft for draft in result.drafts if isinstance(draft, DraftThreat)]
    score = score_case(case, drafts, SubsetVerbIdentity(flows), Ledger())
    held = prepared.material["lanes"]["stride"]
    candidates = {lane: captured_candidates(held[lane], lane) for lane in held}
    rules = {c.rule_id for each in candidates.values() for c in each.candidates}
    block = SimpleNamespace(
        re_ask_kinds=lambda _claim_id: (),
        dropped_claims=result.marks.dropped_claims,
        unresolved_references=result.marks.unresolved_references,
        fired_rules=sorted(rules),
    )
    losses = attribute_case(
        case,
        score,
        drafts,
        drafts,
        flows[case.id],
        block,
        proposed={lane: batch.model_dump() for lane, batch in batches.items()},
        candidates=candidates,
    ).losses
    references = case.stride_claims()
    total = sum(ref.must_find and ref.category in by_lane for ref in references)
    missed = [loss for loss in losses if loss.must_find and loss.lane in by_lane]
    found = {pair.reference_index for pair in score.matched}
    for lane, call in by_lane.items():
        stored = call.get("must_finds")
        today = {
            index
            for index in found
            if references[index].must_find and references[index].category == lane
        }
        if stored is not None and today != set(stored):
            print(f"  MOVED {case_id} {lane}: stored {stored}, today {sorted(today)}")
    return missed, drafts, result, total


def main() -> None:
    written = {}
    for arm, found in arms().items():
        causes: Counter[str] = Counter()
        verbs: Counter[str] = Counter()
        drops: Counter[str] = Counter()
        rows = []
        total = claims = 0
        for case_id, by_lane in passes(found):
            missed, drafts, result, held = charge(case_id, by_lane)
            total += held
            claims += sum(len(call["claims"]) for call in by_lane.values())
            drops.update(str(drop.cause) for drop in result.marks.dropped_claims)
            by_id = {draft.id: draft for draft in drafts}
            for loss in missed:
                causes[loss.cause] += 1
                if loss.cause == "verb":
                    verbs[f"{loss.reference_verb} <- {loss.draft_verb}"] += 1
                draft = by_id.get(loss.draft_id or "")
                rows.append(
                    {"case": case_id}
                    | loss.to_json()
                    | {
                        "draft_position": draft.attacker_position if draft else None,
                        "draft_title": draft.title if draft else None,
                    }
                )
        distinct = {(row["case"], row["reference_index"]) for row in rows}
        print(f"\n== {arm}: {len(found)} calls, {claims} claims")
        print(f"  must-finds {total - len(rows)} of {total}, {len(distinct)} different")
        print(f"  causes {dict(causes.most_common())}")
        print(f"  verb pairs {dict(verbs.most_common())}")
        print(f"  fan-in drops {dict(drops)}")
        written[arm] = {
            "calls": len(found),
            "claims": claims,
            "must_finds": total,
            "causes": dict(causes),
            "verb_pairs": dict(verbs),
            "fan_in_drops": dict(drops),
            "losses": rows,
        }
    (HERE / "losses.json").write_text(json.dumps(written, indent=1) + "\n", "utf-8")


if __name__ == "__main__":
    main()
