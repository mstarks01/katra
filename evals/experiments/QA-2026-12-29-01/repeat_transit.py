"""Judge the repeat on the tampering lanes again: ``python repeat_transit.py``.

``outputs-repeat.jsonl`` holds one call on each line, two for each prompt and
case. ``outputs.jsonl`` holds the Candidates of the same lanes.
``criteria3.frozen.txt`` holds the rule.
"""

import json
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).parent
VERB = "alter-in-transit"
RULE = "tampering-unprotected-transit-crossing"


def calls_of(name):
    lines = (HERE / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line, parse_float=Decimal) for line in lines]


def verdict(old, new):
    """The result by the frozen rule, for the claims of the two prompts."""
    if old >= 5 and 3 * new <= old:
        return "the loss repeats"
    if old >= 5 and 3 * new >= 2 * old:
        return "the loss does not repeat"
    return "not decided"


def main():
    # The Candidates about transport protection: the flow of each, by case and ID.
    leads = {}
    for call in calls_of("outputs.jsonl"):
        if call["lane"] == "tampering":
            leads[call["case"]] = {
                lead["id"]: next(e for e in lead["element_ids"] if e[:5] == "flow:")
                for lead in call["candidate_set"]["candidates"]
                if lead["rule_id"] == RULE
            }

    calls = calls_of("outputs-repeat.jsonl")
    print("calls", len(calls), "spend", sum(call["usd"] for call in calls))
    in_transit = {}
    for arm in ("old", "new"):
        ours = [call for call in calls if call["prompt"] == arm]
        counts = [
            sum(claim["verb"] == VERB for claim in call["claims"]) for call in ours
        ]
        in_transit[arm] = sum(counts)
        print(
            f"{arm}: {VERB} {sum(counts)}, in {sum(map(bool, counts))}"
            f" of {len(ours)} calls,"
            f" claims {sum(len(call['claims']) for call in ours)},"
            f" must-finds {sum(len(call['must_finds']) for call in ours)}"
        )
    print("rule:", verdict(in_transit["old"], in_transit["new"]))

    print("Links to a transit Candidate, new prompt, by the verb of the claim:")
    for verb_matches in (True, False):
        links = sum(
            ref in leads[call["case"]]
            for call in calls
            for claim in call["claims"]
            if (claim["verb"] == VERB) == verb_matches
            for ref in claim.get("candidate_refs", [])
        )
        print(f"  {VERB if verb_matches else 'other verbs'}: {links}")

    print("Read after the answers: transit Candidates with such a claim on their flow")
    for call in calls:
        flows = {
            element
            for claim in call["claims"]
            if claim["verb"] == VERB
            for element in claim["affected_element_ids"]
        }
        ours = leads[call["case"]]
        named = sum(flow in flows for flow in ours.values())
        print(f"  {call['call']}: {named} of {len(ours)}, must-finds", end=" ")
        print(call["must_finds"])


if __name__ == "__main__":
    main()
