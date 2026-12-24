"""Count how often three runs of one model give one item the same type.

The classification numbers in ``framework-relationships.md`` come from this
script and from ``probe_framework_d3fend.py``. Run it from the repository
root::

    python3 docs/research/probe_framework_classification.py

It reads ``framework-relationships-classification.json``: 78 corpus terms,
the 12 kinds of arm B, and the recorded answers of seven paid calls. Arm A
offered the 903 digital artifact labels of D3FEND 1.6.0. The script makes no
model call and no network call.

The figures measure agreement between runs. They do not measure whether an
answer is correct: no person marked an answer.

This is a probe, not a gate. It asserts nothing and fails no build.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

DATA = Path("docs/research/framework-relationships-classification.json")
NONE = "none-of-these"
ARMS = {"B": "12 kinds", "A": "903 classes"}


def main() -> None:
    data = json.loads(DATA.read_text())
    items = data["items"]
    calls = data["calls"]
    cost = sum(call["list_price_usd"] for call in calls)
    print(f"calls {len(calls)}, list price ${cost:.3f}")
    for call in calls:
        if call["answers"] is None:
            print(
                f"  {call['call']}: no complete answer, finish"
                f" {call['finish_reason']}, output tokens"
                f" {call['completion_tokens']}, reasoning tokens"
                f" {call['reasoning_tokens']}, ${call['list_price_usd']:.3f}"
            )
    for arm, name in ARMS.items():
        runs = [
            call["answers"]
            for call in calls
            if call["call"].startswith(arm) and call["answers"] is not None
        ]
        answers = [answer for run in runs for answer in run.values()]
        used = set(answers) - {NONE}
        print(f"== {name}: {len(runs)} runs, {len(answers)} answers")
        for subset in (None, "tech", "subj"):
            chosen = [item for item in items if subset in (None, item["set"])]
            agree = sum(
                len({run[str(item["n"])] for run in runs}) == 1 for item in chosen
            )
            share = round(100 * agree / len(chosen))
            print(
                f"  {subset or 'all'}: all runs agree on {agree} of"
                f" {len(chosen)} ({share}%)"
            )
        print(f"  {NONE}: {answers.count(NONE)} | distinct types used: {len(used)}")
        if arm == "B":
            unused = set(data["kinds"]) - used - {NONE}
            print("  kinds never used:", sorted(unused))
        for item in items:
            given = [run[str(item["n"])] for run in runs]
            if len(set(given)) > 1:
                print(f"  differ: {item['term'][:44]!r}: {dict(Counter(given))}")


if __name__ == "__main__":
    main()
