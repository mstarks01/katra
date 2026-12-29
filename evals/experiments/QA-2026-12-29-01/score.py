"""Score the links of QA-2026-12-29-01 again: ``python score.py``.

Each line of ``outputs.jsonl`` holds one call: the Candidates of the lane, and
the claims with the links in ``candidate_refs``. ``labels.json`` holds the labels
for each claim. ``criteria.frozen.txt`` holds the limits for each figure.
"""

import json
import re
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).parent


def share(part, whole):
    return f"{part}/{whole} = {part / whole:.1%}"


def compare(name, links, labels, claims):
    """Print precision, recall and the empty lists for one set of pairs."""
    both = links & labels
    linked = {claim for claim, _ in links}
    unlabelled = claims - {claim for claim, _ in labels}
    print(
        f"{name}: precision {share(len(both), len(links))},"
        f" recall {share(len(both), len(labels))},"
        f" empty lists {share(len(unlabelled - linked), len(unlabelled))}"
    )


def main():
    lines = (HERE / "outputs.jsonl").read_text(encoding="utf-8").splitlines()
    calls = [json.loads(line, parse_float=Decimal) for line in lines]
    read = json.loads((HERE / "labels.json").read_text(encoding="utf-8"))
    claims = {claim["claim"]: claim for call in calls for claim in call["claims"]}
    leads = {
        (claim["claim"], lead["id"]): lead
        for call in calls
        for claim in call["claims"]
        for lead in call["candidate_set"]["candidates"]
    }
    links = {(key, ref) for key in claims for ref in claims[key]["candidate_refs"]}
    labels = {(key, ref) for key in read for ref in read[key]["answers"]}
    unsure = {(key, one["id"]) for key in read for one in read[key]["unsure"]}
    by_elements = {
        (key, ref)
        for (key, ref), lead in leads.items()
        if set(lead["element_ids"]) <= set(claims[key]["affected_element_ids"])
    }

    lead_count = sum(len(call["candidate_set"]["candidates"]) for call in calls)
    print("calls", len(calls), "spend", sum(call["usd"] for call in calls))
    print("claims", len(claims), "Candidates", lead_count)
    print("links", len(links), "labelled pairs", len(labels))
    long_lists = sum(len(claim["candidate_refs"]) > 3 for claim in claims.values())
    print("claims with more than 3 links", share(long_lists, len(claims)))
    print("links that name no Candidate", share(len(links - set(leads)), len(links)))
    compare("as labelled", links, labels, set(claims))

    print("unsure pairs", len(unsure), "of these labelled", len(unsure & labels))
    compare("unsure pairs all no", links, labels - unsure, set(claims))
    compare("unsure pairs all yes", links, labels | unsure, set(claims))

    print("pairs of the code rule", len(by_elements))
    compare("code rule", by_elements, labels, set(claims))

    for key, ref in sorted(links ^ labels):
        side = "link, no label" if (key, ref) in links else "label, no link"
        mark = "unsure" if (key, ref) in unsure else "sure"
        rule = leads[key, ref]["rule_id"]
        print(f"difference {key} {ref}: {side}, {mark}, {rule}: {claims[key]['title']}")
    for key, claim in claims.items():
        if re.search(
            r"candidate|\bC\d+\b", claim["title"] + " " + claim["description"]
        ):
            print("text that names a Candidate", key)


if __name__ == "__main__":
    main()
