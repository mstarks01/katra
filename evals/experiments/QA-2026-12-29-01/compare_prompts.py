"""Compare the claims of the two prompts again: ``python compare_prompts.py``.

``outputs-old-prompt.jsonl`` holds the answers with the prompt before #3130, and
``outputs.jsonl`` those with the prompt of #3130. ``must-finds.json`` holds, for
each call, the index of each must-find that the claims of the lane match.
``labels.json`` holds the labels for the claims with the new prompt.
``criteria2.frozen.txt`` holds the limits.
"""

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).parent


def calls_of(name):
    lines = (HERE / name).read_text(encoding="utf-8").splitlines()
    calls = (json.loads(line, parse_float=Decimal) for line in lines)
    return {call["call"]: call for call in calls}


def main():
    arms = {
        "old": calls_of("outputs-old-prompt.jsonl"),
        "new": calls_of("outputs.jsonl"),
    }
    matched = json.loads((HERE / "must-finds.json").read_text(encoding="utf-8"))
    counts = {}
    for arm, calls in arms.items():
        counts[arm] = sum(len(call["claims"]) for call in calls.values())
        found = sum(len(matched[key][arm]) for key in calls)
        spend = sum(call["usd"] for call in calls.values())
        tokens = sum(call["usage"]["completion_tokens"] for call in calls.values())
        print(
            f"{arm}: calls {len(calls)}, claims {counts[arm]},"
            f" must-finds {found}, output tokens {tokens}, spend {spend}"
        )
    print(f"change in claims {counts['new'] / counts['old'] - 1:+.1%}")

    for key, call in arms["new"].items():
        old, new = set(matched[key]["old"]), set(matched[key]["new"])
        if old != new:
            print(
                f"{key} {call['case']} {call['lane']}:"
                f" lost {sorted(old - new)}, gained {sorted(new - old)}"
            )

    print("Read after the answers, and not in the frozen criteria:")
    for arm, calls in arms.items():
        in_transit = Counter(
            call["case"]
            for call in calls.values()
            for claim in call["claims"]
            if claim["verb"] == "alter-in-transit"
        )
        print(f"{arm}: alter-in-transit {in_transit.total()} {dict(in_transit)}")
    labels = json.loads((HERE / "labels.json").read_text(encoding="utf-8"))
    pairs = [
        (labels[claim["claim"]], call["call"], lead["id"])
        for call in arms["new"].values()
        for lead in call["candidate_set"]["candidates"]
        if lead["rule_id"] == "tampering-unprotected-transit-crossing"
        for claim in call["claims"]
    ]
    leads = {(call, lead) for _, call, lead in pairs}
    sure = {(call, lead) for label, call, lead in pairs if lead in label["answers"]}
    unsure = {
        (call, lead)
        for label, call, lead in pairs
        if lead in [one["id"] for one in label["unsure"]]
    }
    print(
        f"new: transit Candidates {len(leads)}, with a label {len(sure)},"
        f" with a label or an unsure pair {len(sure | unsure)}"
    )


if __name__ == "__main__":
    main()
