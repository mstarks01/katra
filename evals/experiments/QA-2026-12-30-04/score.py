"""Judge the three runs of QA-2026-12-30-04 again: ``python score.py``.

``outputs-lanes.jsonl``, ``outputs-final.jsonl`` and ``outputs-pooled.jsonl``
hold one call on each line. ``leads.json`` holds the leads of each lane of cases
05, 10, 16, 17 and 20. ``QA-2026-12-30-01/lanes.json`` holds those of the
tampering lanes of the other five cases. ``labels-lanes.json`` holds what the
blind reader wrote for each claim of the first run. The three ``criteria`` files
hold the rules.
"""

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).parent
EARLIER = HERE.parent / "QA-2026-12-30-01"
DISCLOSURE, TAMPERING = "information-disclosure", "tampering"
TRANSIT = "information-disclosure-unprotected-sensitive-transit"


def lines(path):
    """The JSON value of each line of a file."""
    text = path.read_text(encoding="utf-8")
    return [json.loads(line, parse_float=Decimal) for line in text.splitlines()]


def read_leads():
    """The leads of each lane, by case and lane."""
    held = json.loads((HERE / "leads.json").read_text(encoding="utf-8"))
    leads = {(case, lane): held[case][lane] for case in held for lane in held[case]}
    earlier = json.loads((EARLIER / "lanes.json").read_text(encoding="utf-8"))
    return leads | {(case, TAMPERING): earlier[case]["candidates"] for case in earlier}


def linked(call):
    """Each lead that a claim of the call names."""
    return {ref for claim in call["claims"] for ref in claim["candidate_refs"]}


def figures(calls, leads):
    """The figures of some calls."""
    total = Counter()
    for call in calls:
        offered = leads[call["case"], call["lane"]]
        links = linked(call)
        total["calls"] += 1
        total["spend"] += call["usd"]
        total["claims"] += len(call["claims"])
        total["claims with no link"] += sum(
            not claim["candidate_refs"] for claim in call["claims"]
        )
        total["must-finds matched"] += len(call["must_finds"])
        for lead in offered:
            hit = lead["id"] in links
            total["leads"] += 1
            total["leads linked"] += hit
            if lead["rule_id"] == TRANSIT:
                zone = "one zone" if lead["ends_in_one_zone"] else "two zones"
                total[f"transit leads, {zone}"] += 1
                total[f"transit leads linked, {zone}"] += hit
    return total


def show(name, total):
    print(f"{name}: " + ", ".join(f"{key} {value}" for key, value in total.items()))


def falls(old, new):
    """The harm rule of ``criteria-lanes.frozen.txt``: 15% or more, and at least 3."""
    return old - new >= 3 and 100 * (old - new) >= 15 * old


def judge_lanes(calls, leads, labels):
    """E1 by ``criteria-lanes.frozen.txt``."""
    lanes = list(dict.fromkeys(call["lane"] for call in calls))
    arms = {
        text: [call for call in calls if call["text"] == text]
        for text in ("present", "third")
    }
    totals, others, shares = {}, {}, {}
    for text, arm in arms.items():
        totals[text] = figures(arm, leads)
        show(f"E1 {text}, all lanes", totals[text])
        for lane in lanes:
            part = figures([call for call in arm if call["lane"] == lane], leads)
            show(f"E1 {text}, {lane}", part)
        rest = [call for call in arm if call["lane"] != TAMPERING]
        others[text] = figures(rest, leads)["must-finds matched"]
        marks = [(call, labels[c["claim"]]) for call in arm for c in call["claims"]]
        unsupported = Counter(
            call["lane"] for call, mark in marks if not mark["supported"]
        )
        shares[text] = 100 * unsupported.total() / len(marks)
        print(
            f"E1 {text}: must-finds of the five other lanes {others[text]};"
            f" unsupported claims {dict(unsupported)}, {shares[text]:.1f}%;"
            f" of another lane {sum(not mark['right_lane'] for _, mark in marks)};"
            f" repeats {sum(bool(mark['repeat_of']) for _, mark in marks)}"
        )
    found = {
        text: {(c["case"], c["lane"], index) for c in arm for index in c["must_finds"]}
        for text, arm in arms.items()
    }
    print("E1 must-finds lost:", sorted(found["present"] - found["third"]))
    print("E1 must-finds gained:", sorted(found["third"] - found["present"]))
    harm = (
        falls(*(totals[text]["must-finds matched"] for text in arms)),
        falls(*(others[text] for text in arms)),
        shares["third"] - shares["present"] >= 5,
    )
    print("E1 harm, points 1 to 3:", *harm)


def judge_final(calls, leads):
    """E2 by ``criteria-final.frozen.txt``."""
    disclosure, tampering = (
        figures([call for call in calls if call["lane"] == lane], leads)
        for lane in (DISCLOSURE, TAMPERING)
    )
    show("E2 disclosure", disclosure)
    show("E2 tampering", tampering)
    points = (
        disclosure["transit leads linked, one zone"] >= 27,
        tampering["leads linked"] >= 50,
        tampering["must-finds matched"] >= 13,
        disclosure["must-finds matched"] >= 6,
    )
    print("E2 holds, points 1 to 4:", *points)


def judge_pooled(second, both, leads):
    """E3 by ``criteria-pooled.frozen.txt``."""
    pooled = figures(both, leads)
    show("E3 second ten calls", figures(second, leads))
    show("E3 pooled", pooled)
    points = pooled["leads linked"] >= 100, pooled["must-finds matched"] >= 26
    print("E3 holds, points 1 and 2:", *points)
    missed = Counter(
        (call["case"], lead["id"], lead["element_ids"][0])
        for call in both
        for lead in leads[call["case"], TAMPERING]
        if lead["id"] not in linked(call)
    )
    print("E3 leads with no link, of 4 calls each:", dict(missed))


def main():
    leads = read_leads()
    labels = json.loads((HERE / "labels-lanes.json").read_text(encoding="utf-8"))
    lanes, final, pooled = (
        lines(HERE / f"outputs-{name}.jsonl") for name in ("lanes", "final", "pooled")
    )
    assert (len(lanes), len(final), len(pooled)) == (60, 20, 10), "a call is missing"
    for name, calls in ("E1", lanes), ("E2", final), ("E3", pooled):
        print(f"spend of {name}:", sum(call["usd"] for call in calls))
    judge_lanes(lanes, leads, labels)
    judge_final(final, leads)
    first = [call for call in final if call["lane"] == TAMPERING]
    judge_pooled(pooled, first + pooled, leads)

    before = lines(EARLIER / "outputs.jsonl") + lines(EARLIER / "outputs-third.jsonl")
    for text in ("present", "third"):
        same = [call for call in before if call["text"] == text]
        show(f"QA-2026-12-30-01 {text}", figures(same, leads))
    sizes = Counter(
        len(call["claims"])
        for call in before + lanes + first + pooled
        if call["lane"] == TAMPERING
    )
    print("claims of a tampering call, with the count of calls:", sorted(sizes.items()))


if __name__ == "__main__":
    main()
