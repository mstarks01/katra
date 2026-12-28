"""Score the 40 outputs of QA-2026-12-28-01 again: ``python score.py``.

``fixtures.frozen.txt`` holds the Sources, the expected facts and the pass rule.
Each line of ``outputs.jsonl`` holds one call.
"""

import json
import re
import runpy
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
SOURCES = runpy.run_path(str(HERE / "fixtures.frozen.txt"))["SRC"]
PLACES = ["tenant", "principal", "resource", "operation", "environment", "condition"]
PLACES += ["subject", "unscoped", "missing"]


def place_of(row, tenant):
    """Where ``row`` names ``tenant``: the kind of a scope, or another place."""

    def names(text):
        return tenant.lower() in text.lower()

    kinds = [scope["kind"] for scope in row["scope"] if names(scope["value"])]
    if kinds:
        return min(kinds, key=PLACES.index)
    if names(row["subject"]):
        return "subject"
    if names(row["value"]) or any(names(quote["quote"]) for quote in row["quotes"]):
        return "unscoped"
    return "missing"


def best_place(rows, tenant, predicates, pattern):
    """The first place of ``PLACES`` that a row of the expected fact reaches."""
    places = [
        place_of(row, tenant)
        for row in rows
        if row["predicate"] in predicates
        and re.search(pattern, row["value"], re.IGNORECASE)
    ]
    return min(places, key=PLACES.index, default="missing")


def main():
    lines = (HERE / "outputs.jsonl").read_text(encoding="utf-8").splitlines()
    calls = [json.loads(line) for line in lines]
    for arm in "AB":
        ours = [call for call in calls if call["arm"] == arm]
        found = Counter(
            best_place(call["proposal"]["assertions"], *expected)
            for call in ours
            for expected in SOURCES[call["source"]][2]
        )
        print(arm, "expected facts", found.total(), dict(found))
        for kind in ("tenant", "environment"):
            runs = [
                any(
                    scope["kind"] == kind
                    for row in call["proposal"]["assertions"]
                    for scope in row["scope"]
                )
                for call in ours
                if call["source"] == "S4"
            ]
            print(
                arm, f"S4 runs with a scope of kind {kind}", sum(runs), "of", len(runs)
            )
        every = Counter(
            (call["rep"], scope["kind"])
            for call in ours
            if call["source"] == "S4"
            for row in call["proposal"]["assertions"]
            for scope in row["scope"]
            if scope["value"].lower() == "every tenant"
        )
        print(arm, "S4 repeats and kinds with 'every tenant'", sorted(every))
        kinds = Counter(
            scope["kind"]
            for call in ours
            for row in call["proposal"]["assertions"]
            for scope in row["scope"]
        )
        rows = sum(len(call["proposal"]["assertions"]) for call in ours)
        refused = sum(len(call["issues"]) for call in ours)
        print(arm, "rows", rows, "refused", refused, "scopes", dict(kinds))
    print("calls", len(calls), "spend", round(sum(call["usd"] for call in calls), 4))


if __name__ == "__main__":
    main()
