"""Test a plain repeat of a lane call that links few leads: ``python repeat_rule.py``.

Experiment 1 of #3148, arm E, by the rules in ``criteria-repeat.frozen.txt``. It
reads the stored answers, sends no request and writes ``repeat.json``.
``later-calls.json`` holds the figures of 80 calls whose answers this record does not
hold. ``python repeat_rule.py <folder>`` wrote it from the output files of
``lane-replay --plan`` in that folder.
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import account_leads as account

HERE = Path(__file__).parent
LATER = HERE / "later-calls.json"
LIMITS = (30, 50, 70, 90, 100)
#: The text of each commit that the output files of a later run name.
TEXTS = {"afd1b4877": "present", "9bfd70ec3": "third", "cb0b907e9": "fourth"}
NO_LINKS = "24 lanes, text with no links"


class Call(NamedTuple):
    """One stored lane call: what it linked, matched and cost."""

    text: str
    run: str
    case: str
    lane: str
    leads: int
    linked: list[str]
    must_finds: list[int]
    #: The missed must-finds with a lead with no link at their place.
    at_open_lead: list[int]
    usd: float

    @property
    def group(self) -> tuple[str, str, str]:
        """The calls that got the same request."""
        return self.text, self.case, self.lane

    def under(self, limit: int) -> bool:
        return 0 < self.leads and 100 * len(self.linked) < limit * self.leads


def read(text: str, run: str, stored: Mapping[str, Any]) -> Call:
    """One stored answer, accounted as ``account_leads.py`` does."""
    found = account.account_call(stored)
    misses = found["missed must-finds, lead open at the place"]
    return Call(
        text=text,
        run=run,
        case=stored["case"],
        lane=stored["lane"],
        leads=len(found["leads"]),
        linked=[e["lead"] for e in found["leads"] if e["state"] == account.KEPT],
        must_finds=found["must-finds"],
        at_open_lead=[index for index, at_open in misses.items() if at_open],
        usd=float(stored["usd"]),
    )


def recorded_calls() -> list[Call]:
    """The calls with links whose answers the two earlier records hold."""
    return [
        read(name.removeprefix("tampering, ").split(" ")[0], name, stored)
        if name.startswith("tampering") and "repeat" not in name
        else read("present", name, stored)
        for name, calls in account.arms().items()
        if name != NO_LINKS
        for stored in calls
    ]


def write_later(folder: Path) -> None:
    """Write the figures of the answers of the two later runs under ``folder``."""
    calls = []
    for run in ("run-lanes", "run-final"):
        for path in sorted((folder / run).glob("*/*.json")):
            held = json.loads(path.read_text("utf-8"))
            table = held["record"]["table"]
            answers = held["call"]["answers"]
            stored = {
                "call": path.stem,
                "case": table["case"],
                "lane": table["lane"],
                "claims": held["claims"],
                "usd": sum(answer["reported_charge_usd"] for answer in answers),
            }
            text = TEXTS[held["record"]["commit"][:9]]
            calls.append(read(text, run, stored)._asdict())
    lines = ",\n".join(json.dumps(call) for call in calls)
    LATER.write_text(f"[\n{lines}\n]\n", encoding="utf-8")


def later_calls() -> list[Call]:
    return [Call(**held) for held in json.loads(LATER.read_text("utf-8"))]


def interval(hits: int, calls: int) -> tuple[float, float]:
    """The 95% interval of Clopper and Pearson for ``hits`` of ``calls``."""

    def tail(p: float, counts: range) -> float:
        return sum(math.comb(calls, k) * p**k * (1 - p) ** (calls - k) for k in counts)

    def root(rises: Callable[[float], bool]) -> float:
        low, high = 0.0, 1.0
        for _ in range(50):
            middle = (low + high) / 2
            low, high = (low, middle) if rises(middle) else (middle, high)
        return low

    lower = (
        0.0 if hits == 0 else root(lambda p: tail(p, range(hits, calls + 1)) > 0.025)
    )
    upper = 1.0 if hits == calls else root(lambda p: tail(p, range(hits + 1)) < 0.025)
    return round(lower, 3), round(upper, 3)


def added(call: Call, group: Sequence[Call]) -> dict[str, float] | None:
    """The mean of what one other call of the group adds to ``call``, or ``None``
    where the group has no other call."""
    others = [other for other in group if other is not call]
    if not others:
        return None
    return {
        "leads": sum(len(set(o.linked) - set(call.linked)) for o in others)
        / len(others),
        "must-finds": sum(len(set(o.must_finds) - set(call.must_finds)) for o in others)
        / len(others),
    }


def one_of_each_lane(calls: Sequence[Call], fires: Sequence[Call]) -> float:
    """The mean cost of the repeats of a job that sends one call of each lane."""
    mean = sum(call.usd for call in calls) / len(calls)
    asked = Counter(call.lane for call in calls)
    again = Counter(call.lane for call in fires)
    return round(mean * sum(again[lane] / asked[lane] for lane in asked), 4)


def figures(calls: Sequence[Call]) -> dict[str, Any]:
    """The rule at each limit over the calls of one text, beside the second try."""
    groups: dict[tuple[str, str, str], list[Call]] = defaultdict(list)
    for call in calls:
        groups[call.group].append(call)
    mean = sum(call.usd for call in calls) / len(calls)
    with_open = [call for call in calls if len(call.linked) < call.leads]
    table = {}
    for limit in LIMITS:
        fires = [call for call in calls if call.under(limit)]
        gains = [added(call, groups[call.group]) for call in fires]
        known = [gain for gain in gains if gain is not None]
        table[f"under {limit}%"] = {
            "fires": len(fires),
            "interval": interval(len(fires), len(calls)),
            "which": [f"{call.case}/{call.lane}" for call in fires],
            "fires with another call of its group": len(known),
            "leads added": round(sum(gain["leads"] for gain in known), 2),
            "must-finds added": round(sum(gain["must-finds"] for gain in known), 2),
            "cost for a job of six lanes": round(6 * mean * len(fires) / len(calls), 4),
            "cost with one call of each lane": one_of_each_lane(calls, fires),
        }
    return {
        "calls": len(calls),
        "mean cost of a call": round(mean, 4),
        "cost of six lanes": round(6 * mean, 4),
        "repeat": table,
        "second try": {
            "runs": len(with_open),
            "must-finds at most": sum(len(call.at_open_lead) for call in with_open),
            "cost for a job of six lanes": round(
                6 * mean * len(with_open) / len(calls), 4
            ),
            "cost with one call of each lane": one_of_each_lane(calls, with_open),
        },
    }


def main() -> None:
    calls = [*recorded_calls(), *later_calls()]
    texts = ("present", "second", "third", "fourth")
    found = {
        text: figures([call for call in calls if call.text == text]) for text in texts
    }
    found["third and fourth"] = figures([c for c in calls if c.text in texts[2:]])
    for text, held in found.items():
        print(text, {key: held[key] for key in list(held)[:3]})
        for limit, row in held["repeat"].items():
            print("  ", limit, row)
        print("   second try", held["second try"])
    (HERE / "repeat.json").write_text(json.dumps(found, indent=1) + "\n", "utf-8")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        write_later(Path(sys.argv[1]))
    main()
