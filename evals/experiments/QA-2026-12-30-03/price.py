"""Price the paid parts of experiments 1 and 5: ``python price.py``.

The prices of a call come from the ledger, and the counts of the calls from
``plan.json``, ``leads.json`` and ``evidence.json``. It sends no request.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
LEDGER = HERE.parent
LANES = 5
REPEATS = 3
#: The calls of three ledger rows, as their scopes state them.
EXTRACTIONS = 5 * 21 * 2  # QA-2026-12-05-01-E1: 5 sweeps a side of 21 cases
ASSERTIONS = 2 * 4 * 5  # QA-2026-12-28-01-E1: 2 arms, 4 Sources, 5 repeats
#: An extraction call of QA-2026-12-20-02-E1 by its thinking, from cost-log.tsv.
OTHER_EXTRACTION = {"default": 0.0669, "low": 0.0211}


def ledger_usd(experiment_id: str) -> float:
    path = LEDGER / f"{experiment_id.rsplit('-', 1)[0]}.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    (row,) = (row for row in rows if row["experiment_id"] == experiment_id)
    return float(row["actual_usd"])


def held(name: str) -> Any:
    return json.loads((HERE / name).read_text("utf-8"))


def lane_part() -> None:
    """Experiment 1: four calls a lane at most, for each pass over five lanes."""
    path = LEDGER / "QA-2026-12-30-01" / "outputs-third.jsonl"
    calls = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    mean = sum(call["usd"] for call in calls) / len(calls)
    dearest = max(call["usd"] for call in calls)
    print(f"a tampering lane call: mean {mean:.4f}, dearest {dearest:.4f}")
    for name, passes in held("plan.json")["smallest"].items():
        if passes is None:
            print(f"  {name}: no number of passes decides it")
            continue
        most = passes * LANES * 4
        print(
            f"  {name}: {passes} passes, at most {most} calls,"
            f" ${most * mean:.2f} at the mean, ${most * dearest:.2f} at the dearest"
        )


def evidence_part() -> None:
    """Experiment 5: one extraction call and one assertion call for each section,
    and one join where a condition has more than one section."""
    extraction = ledger_usd("QA-2026-12-05-01-E1") / EXTRACTIONS
    assertion = ledger_usd("QA-2026-12-28-01-E1") / ASSERTIONS
    print(f"an extraction call {extraction:.4f}, an assertion call {assertion:.4f}")
    found = held("evidence.json")
    counts = [
        condition["extraction calls"]
        for case in found.values()
        for condition in [
            *(c for name, c in case["conditions"].items() if name != "answers"),
            case["full description"],
        ]
    ]
    extractions = sum(count + (count > 1) for count in counts)
    assertions = sum(counts)
    each = extractions * extraction + assertions * assertion
    print(
        f"  a repeat: {len(counts)} runs, {extractions} extraction calls with the"
        f" joins, {assertions} assertion calls, ${each:.2f}"
    )
    print(
        f"  {REPEATS} repeats: {REPEATS * (extractions + assertions)} calls,"
        f" ${REPEATS * each:.2f}"
    )
    for level, usd in OTHER_EXTRACTION.items():
        total = REPEATS * extractions * usd
        print(
            f"  route of QA-2026-12-20-02-E1, thinking {level}: extraction alone ${total:.2f}"
        )


if __name__ == "__main__":
    lane_part()
    evidence_part()
