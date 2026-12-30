"""Judge the two runs of QA-2026-12-30-01 again: ``python score.py``.

``outputs.jsonl`` and ``outputs-third.jsonl`` hold one call on each line.
``lanes.json`` holds the leads of each lane and the verb of each must-find.
``labels.json`` and ``labels-third.json`` hold the leads that the blind reader
named for each claim, by the rule in ``label-rule.txt``. ``repeats.json`` pairs each repeated sheet with its first
sheet. The two ``criteria`` files hold the rules.
"""

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).parent
END_VERBS = ("plant", "forge", "inject", "alter")
ON_PATH = "alter-in-transit"
TRANSIT_RULE = "tampering-unprotected-transit-crossing"


def read(name):
    """The value of a ``.json`` file, or the list of the lines of a ``.jsonl`` file."""
    text = (HERE / name).read_text(encoding="utf-8")
    if name.endswith(".jsonl"):
        return [json.loads(line, parse_float=Decimal) for line in text.splitlines()]
    return json.loads(text)


def figures(calls, lanes, labels):
    """The figures of the calls of one text."""
    total = Counter()
    for call in calls:
        lane = lanes[call["case"]]
        rules = {lead["id"]: lead["rule_id"] for lead in lane["candidates"]}
        transit = {lead for lead, rule in rules.items() if rule == TRANSIT_RULE}
        linked, answered = set(), set()
        for claim in call["claims"]:
            links = set(claim["candidate_refs"])
            answers = set(labels[claim["claim"]]["answers"])
            linked |= links
            answered |= answers
            on_path = claim["verb"] == ON_PATH
            free = not on_path and not answers
            total["links"] += len(links)
            total["links that agree with the labels"] += len(links & answers)
            total["other links to a transit lead"] += len((links - answers) & transit)
            total["other links to a write lead"] += len(links - answers - transit)
            total["claims on the path"] += on_path
            total["claims at an end"] += claim["verb"] in END_VERBS
            total["free claims"] += free
            total["free claims with no link"] += free and not links
            total["free claims about a storage copy"] += (
                free and claim["attacker_position"] == "storage-copy"
            )
        verbs = [lane["must_find_verbs"][str(index)] for index in call["must_finds"]]
        total["calls"] += 1
        total["spend"] += call["usd"]
        total["claims"] += len(call["claims"])
        total["leads"] += len(rules)
        total["leads linked"] += len(linked & set(rules))
        total["leads answered"] += len(answered)
        total["transit leads"] += len(transit)
        total["transit leads answered"] += len(answered & transit)
        total["must-finds in these calls"] += len(lane["must_find_verbs"])
        total["must-finds matched"] += len(verbs)
        total["must-finds at an end"] += sum(verb in END_VERBS for verb in verbs)
    return total


def falls(old, new):
    """The harm rule of the first criteria: 20% or more, and at least 3."""
    return old - new >= 3 and 5 * (old - new) >= old


def verdict_second(old, new):
    """The result of E1 by ``criteria.frozen.txt``."""
    if any(
        falls(old[k], new[k]) for k in ("must-finds matched", "must-finds at an end")
    ):
        return "harm"
    points = {
        name: 100 * (new[name] - old[name]) / old["leads"]
        for name in ("leads linked", "leads answered")
    }
    print("points gained", {name: round(gain, 1) for name, gain in points.items()})
    gain = points["leads linked"] >= 12.5 and points["leads answered"] >= 10
    return "gain" if gain else "no gain shown"


def points_third(new):
    """The three points of E2 by ``criteria-third.frozen.txt``."""
    return (
        new["leads answered"] >= 95,
        new["must-finds matched"] >= 21 and new["must-finds at an end"] >= 14,
        new["free claims"] >= 30,
    )


def main():
    lanes = read("lanes.json")
    first, third = read("labels.json"), read("labels-third.json")
    calls, calls_third = read("outputs.jsonl"), read("outputs-third.jsonl")
    blocks = Counter((call["text"], call["case"]) for call in calls + calls_third)
    assert set(blocks.values()) == {4}, "a case has an incomplete block"
    table = {
        text: figures([c for c in calls if c["text"] == text], lanes, first)
        for text in ("present", "second")
    }
    table["third"] = figures(calls_third, lanes, third)
    for name in table["present"]:
        print(f"{name}: " + ", ".join(f"{text} {table[text][name]}" for text in table))

    print("spend of E1", table["present"]["spend"] + table["second"]["spend"])
    print("spend of E2", table["third"]["spend"])
    print("E1:", verdict_second(table["present"], table["second"]))

    again = {
        claim: f"{sheet}-{claim.split('-')[1]}"
        for new_sheet, sheet in read("repeats.json").items()
        for claim in third
        if claim.split("-")[0] == new_sheet
    }
    equal = sum(
        set(third[claim]["answers"]) == set(first[earlier]["answers"])
        for claim, earlier in again.items()
    )
    print(f"repeated claims with equal labels: {equal} of {len(again)}")
    if 100 * equal >= 85 * len(again):
        print("E2, points 1 to 3:", *points_third(table["third"]))
    else:
        print("E2: the labels do not count")

    threats = {third[claim].get("free") for claim in third.keys() - again.keys()}
    print("different threats of the free claims of E2:", len(threats - {None}))
    marked = [
        k for k in third if third[k].get("repeat_of") or third[k].get("other_lane")
    ]
    print("free claims marked as a repeat or for another lane:", len(marked))


if __name__ == "__main__":
    main()
