"""Find how many calls can decide the paid part: ``python plan_calls.py``.

Experiment 1 of #3148, by the rules in ``criteria-plan.frozen.txt``. It reads
``leads.json``, sends no request and writes ``plan.json``.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from itertools import accumulate
from pathlib import Path

HERE = Path(__file__).parent
TEXT = "tampering, third text"
DRAWS = 20_000
MOST_PASSES = 40
FALSE_ALARM = 0.10
POWER = 0.80


def second_chance(scenario: str, p: float, at_open_lead: float) -> float:
    """The chance that the second try finds a must-find that the first call missed."""
    return {
        "null": p,
        "half": max(0.5, p),
        "ceiling": 1.0,
        "measured": at_open_lead,
    }[scenario]


def history() -> list[tuple[int, int, float]]:
    """For each must-find: its matches, its misses, and the share of the misses
    that sit at a lead with no link."""
    calls = json.loads((HERE / "leads.json").read_text("utf-8"))["calls"][TEXT]
    matched: Counter[tuple[str, int]] = Counter()
    missed: Counter[tuple[str, int]] = Counter()
    at_open: Counter[tuple[str, int]] = Counter()
    for call in calls:
        matched.update((call["case"], index) for index in call["must-finds"])
        for index, lead_open in call[
            "missed must-finds, lead open at the place"
        ].items():
            missed[call["case"], int(index)] += 1
            at_open[call["case"], int(index)] += lead_open
    return [
        (matched[key], missed[key], at_open[key] / missed[key] if missed[key] else 0.0)
        for key in sorted(matched | missed)
    ]


def leads_over_repeat(
    scenario: str, found: list[tuple[int, int, float]], rng: random.Random
) -> list[int]:
    """One draw: the must-finds of C less those of D, after 1, 2, ... passes."""
    chances = [
        (rng.betavariate(hits + 0.5, misses + 0.5), share)
        for hits, misses, share in found
    ]
    each_pass = []
    for _ in range(MOST_PASSES):
        lead = 0
        for p, share in chances:
            second = rng.random() < p or (
                rng.random() < second_chance(scenario, p, share)
            )
            repeat = rng.random() < p or rng.random() < p
            lead += second - repeat
        each_pass.append(lead)
    return list(accumulate(each_pass))


def share_at_least(draws: list[list[int]], passes: int, margin: int) -> float:
    return sum(draw[passes - 1] >= margin for draw in draws) / len(draws)


def main() -> None:
    rng = random.Random(3148)
    found = history()
    draws = {
        scenario: [leads_over_repeat(scenario, found, rng) for _ in range(DRAWS)]
        for scenario in ("null", "half", "ceiling", "measured")
    }
    table = []
    for passes in range(1, MOST_PASSES + 1):
        margin = 1
        while share_at_least(draws["null"], passes, margin) > FALSE_ALARM:
            margin += 1
        table.append(
            {"passes": passes, "margin": margin}
            | {
                name: round(share_at_least(drawn, passes, margin), 3)
                for name, drawn in draws.items()
            }
        )
    smallest = {
        name: next((row["passes"] for row in table if row[name] >= POWER), None)
        for name in ("half", "ceiling", "measured")
    }
    for row in table[:12] + table[19::10]:
        print(row)
    print("smallest number of passes:", smallest)
    text = json.dumps({"history": found, "table": table, "smallest": smallest})
    (HERE / "plan.json").write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
