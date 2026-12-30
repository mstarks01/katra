"""Experiment 2 of #3148: ``python evals/experiments/QA-2026-12-30-02/order.py``.

It compares the present follow-up order with three others on the archived
reports of the four Baselines, by the rules in ``criteria-order.frozen.txt``. It
calls the shipped readers, sends no request and writes ``order.json``.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from itertools import combinations, groupby
from pathlib import Path
from typing import Any
from unittest import mock

import katra.early_questions as early_module
from evals.harness.bundle import read_report
from evals.harness.question_prior import count, report_findings
from evals.harness.reference import development_cases, load_corpus
from evals.harness.shared_answers import boxes as shared_boxes_of
from evals.harness.shared_answers import shareable
from katra.answer_state import passes_floor
from katra.bands import Band
from katra.claims import UnknownKey, UnknownRef
from katra.early_questions import QUESTION_PRIOR, PriorRow, early_questions
from katra.fact_answers import FactAnswer
from katra.graph_api import RecordGraph
from katra.questions import (
    FindingRef,
    FollowUpNeeds,
    choices_of,
    fact_questions,
    follow_up_needs,
    follow_up_order,
)
from katra.report import Report

HERE = Path(__file__).parent
BASELINES = Path("evals/baselines")
BUDGETS = (1, 3, 5)
TOP = ("critical", "high")
SHUFFLES = 20

Facts = frozenset[UnknownKey]
Cost = Callable[[UnknownKey], int]


def reports() -> dict[str, Report]:
    """Each archived Baseline report, by its Baseline and its case."""
    return {
        f"{path.parents[1].name[:7]}/{path.name.split('.')[0]}": read_report(path)
        for path in sorted(BASELINES.rglob("*.report.json"))
    }


def frequency(waiting: Mapping[FindingRef, Facts]) -> list[UnknownKey]:
    """The fact that the most uncovered findings wait on, again and again."""
    left, order = dict(waiting), []
    while left:
        cites = Counter(
            key for keys in left.values() for key in keys if key not in order
        )
        order.append(min(cites, key=lambda key: (-cites[key], key)))
        left = {one: keys for one, keys in left.items() if not keys <= set(order)}
    return order


def greedy(waiting: Mapping[FindingRef, Facts]) -> list[UnknownKey]:
    """The fact that covers the most further findings, again and again."""
    left, order = {one: set(keys) for one, keys in waiting.items()}, []
    while left:
        cites = Counter(key for keys in left.values() for key in keys)
        gain = Counter(next(iter(keys)) for keys in left.values() if len(keys) == 1)
        chosen = min(cites, key=lambda key: (-gain[key], -cites[key], key))
        order.append(chosen)
        left = {one: keys - {chosen} for one, keys in left.items() if keys - {chosen}}
    return order


def prefix(order: Iterable[UnknownKey], budget: int, cost: Cost) -> Facts:
    """The facts an owner answers from the top, up to the first that does not fit."""
    spent, answered = 0, set()
    for key in order:
        spent += cost(key)
        if spent > budget:
            break
        answered.add(key)
    return frozenset(answered)


def covered(
    waiting: Mapping[FindingRef, Facts],
    bands: Mapping[FindingRef, str],
    answered: Facts,
) -> tuple[int, int]:
    """The critical and high findings, and all findings, that ``answered`` covers."""
    done = [bands[one] for one, keys in waiting.items() if keys <= answered]
    return sum(band in TOP for band in done), len(done)


def exhaustive(
    waiting: Mapping[FindingRef, Facts],
    bands: Mapping[FindingRef, str],
    budget: int,
    cost: Cost,
) -> tuple[tuple[int, int], tuple[int, int]]:
    """The best cover for the critical and high findings, and the best in all.

    A best set of facts is the union of what its covered findings wait on, so
    the search adds findings and not facts, and it misses no best set.
    """
    needs = sorted(set(waiting.values()), key=lambda keys: (len(keys), sorted(keys)))
    seen: set[Facts] = set()
    stack: list[tuple[int, Facts]] = [(0, frozenset())]
    while stack:
        at, held = stack.pop()
        seen.add(held)
        for later in range(at, len(needs)):
            union = held | needs[later]
            if sum(map(cost, union)) <= budget:
                stack.append((later + 1, union))
    found = [covered(waiting, bands, held) for held in seen]
    return max(found), max(found, key=lambda pair: (pair[1], pair[0]))


def brute_force(
    waiting: Mapping[FindingRef, Facts], bands: Mapping[FindingRef, str], budget: int
) -> tuple[int, int]:
    """The best cover for the critical and high findings, over every set of facts."""
    facts = sorted({key for keys in waiting.values() for key in keys})
    return max(
        covered(waiting, bands, frozenset(chosen))
        for chosen in combinations(facts, min(budget, len(facts)))
    )


def read_orders(report: Report) -> tuple[dict[str, list[UnknownKey]], dict, dict]:
    """The three orders of one report, its waiting findings and their bands."""
    needs = follow_up_needs(report.analyses, report.graph())
    waiting = dict(needs.waiting)
    bands = {one: needs.bands[one].label for one in waiting}
    orders = {
        "present": [key for _, key in follow_up_order(needs)],
        "frequency": frequency(waiting),
        "greedy": greedy(waiting),
    }
    return orders, waiting, bands


def compare(held: Mapping[str, Report]) -> dict[str, dict[str, dict[str, list[int]]]]:
    """For each budget and report, each order's cover: critical and high, all."""
    table: dict[str, dict[str, dict[str, list[int]]]] = {}
    for name, report in held.items():
        orders, waiting, bands = read_orders(report)
        asks = {
            each.key: len(each.asks) or 1
            for each in fact_questions(report.analyses, report.graph())
        }
        costs: dict[str, Cost] = {
            "facts": lambda key: 1,
            "choices": lambda key, asks=asks: asks.get(key, choices_of(key)),
        }
        for unit, cost in costs.items():
            for budget in BUDGETS:
                row = {
                    policy: list(covered(waiting, bands, prefix(order, budget, cost)))
                    for policy, order in orders.items()
                }
                top, most = exhaustive(waiting, bands, budget, cost)
                if unit == "facts" and budget <= 3:
                    assert top == brute_force(waiting, bands, budget), name
                row["exhaustive (top)"] = list(top)
                row["exhaustive (all)"] = list(most)
                row["waiting"] = [
                    sum(band in TOP for band in bands.values()),
                    len(waiting),
                ]
                table.setdefault(f"{budget} {unit}", {})[name] = row
    return table


def boxes(held: Mapping[str, Report]) -> dict[str, dict[str, list[int]]]:
    """For 1, 3 and 5 shared answers from the top: the facts that they supply,
    and the critical and high findings and all findings that they cover.

    ``page`` reads the boxes as the page builds them: a new box for each run of
    one group, as :func:`evals.harness.shared_answers.shared_boxes` reads them.
    A question that the page shares with no other one is an answer of its own.
    ``shape`` puts each question of one shape in one box, wherever the list
    holds it. The page does not do this.
    """
    sums = {
        rule: {f"{budget} answers": [0, 0, 0] for budget in BUDGETS}
        for rule in ("page", "shape")
    }
    for report in held.values():
        _, waiting, bands = read_orders(report)
        asked = fact_questions(report.analyses, report.graph())
        page: list[list[UnknownKey]] = []
        for _, run in groupby(asked, key=lambda question: question.group):
            rows = list(run)
            first = rows[0].to_json()
            keys = [row.key for row in rows]
            shared = all(shareable(row.to_json(), first) for row in rows)
            page += [keys] if shared else [[key] for key in keys]
        shape: list[tuple[dict[str, Any], list[UnknownKey]]] = []
        for each in asked:
            served = each.to_json()
            box = next((keys for one, keys in shape if shareable(one, served)), None)
            if box is None:
                shape.append((served, [each.key]))
            else:
                box.append(each.key)
        found = {"page": page, "shape": [keys for _, keys in shape]}
        for rule, answers in found.items():
            for budget in BUDGETS:
                answered = frozenset(key for keys in answers[:budget] for key in keys)
                values = (len(answered), *covered(waiting, bands, answered))
                row = sums[rule][f"{budget} answers"]
                for at, value in enumerate(values):
                    row[at] += value
    return sums


def unlike_answers() -> dict[str, int]:
    """In the shared STRIDE boxes of the blessed models: the elements with a known
    value, and those whose value is not the most common one of their box. The
    holdout cases stay out, and so do 14 and 15, which the ledger exhausted."""
    found = [
        box
        for case in development_cases(load_corpus(Path("evals/corpus")))
        if not case.meta.holdout
        for box in shared_boxes_of(case.id, case.model)
        if box.selected == "stride"
    ]
    return {
        "elements with a known value": sum(box.known for box in found),
        "elements unlike the most common value": sum(box.unlike for box in found),
    }


def value_for(key: UnknownKey, report: Report) -> FactAnswer:
    """An answer that settles ``key``: the first choice, or a mechanism."""
    form = next(
        each.form
        for each in fact_questions(report.analyses, report.graph())
        if each.key == key
    )
    if form.facets:
        return FactAnswer(key=key, facets={one.id: "yes" for one in form.facets})
    return FactAnswer(key=key, value=form.choices[0] if form.choices else "mutual TLS")


def recomputed(report: Report) -> dict[str, int]:
    """After each answer, whether the list computed again is the rest of the list."""
    graph = report.graph()
    first = [each.key for each in fact_questions(report.analyses, graph)]
    waiting = follow_up_needs(report.analyses, graph).waiting
    result = Counter()
    order = first
    answers: list[FactAnswer] = []
    while order:
        answers.append(value_for(order[0], report))
        needs = follow_up_needs(report.analyses, graph, answers)
        again = [key for _, key in follow_up_order(needs)]
        result["steps"] += 1
        if again != order[1:]:
            result["steps that move the order"] += 1
            result["moved while a finding still waits"] += bool(needs.waiting)
        order = again
    result["reports"] = 1
    result["waiting findings"] = len(waiting)
    return dict(result)


def after_unknown(held: Mapping[str, Report]) -> dict[str, int]:
    """An owner who says "I don't know" to the first question and then answers
    three: from the list as it stood, and from the list computed again.

    This count is not in the frozen criteria.
    """
    found: Counter[str] = Counter()
    for report in held.values():
        graph = report.graph()
        needs = follow_up_needs(report.analyses, graph)
        waiting, bands = (
            dict(needs.waiting),
            {k: b.label for k, b in needs.bands.items()},
        )
        order = [key for _, key in follow_up_order(needs)]
        said = [FactAnswer(key=order[0], value="unknown")]
        later = follow_up_order(follow_up_needs(report.analyses, graph, said))
        again = [key for _, key in later]
        found["reports where the order moves"] += again != order[1:]
        for name, rest in (("as it stood", order[1:]), ("computed again", again)):
            top, every = covered(waiting, bands, frozenset(rest[:3]))
            found[f"{name}: critical and high"] += top
            found[f"{name}: all"] += every
    return dict(found)


def sizes(held: Mapping[str, Report]) -> dict[str, dict[int, int]]:
    """How many findings wait on 1, 2 or more facts, and how many of the asked
    questions take 1 choice or more."""
    waits, takes = Counter(), Counter()
    for report in held.values():
        waits.update(map(len, read_orders(report)[1].values()))
        takes.update(
            len(each.asks) or 1
            for each in fact_questions(report.analyses, report.graph())
        )
    return {
        "facts of a waiting finding": dict(sorted(waits.items())),
        "choices of a question": dict(sorted(takes.items())),
    }


def shuffled_same(report: Report, rng: random.Random) -> bool:
    """Whether the order stays the same when the claims change places."""
    graph = report.graph()
    first = follow_up_order(follow_up_needs(report.analyses, graph))
    for _ in range(SHUFFLES):
        blocks = [
            block.model_copy(
                update={"claims": rng.sample(block.claims, len(block.claims))}
            )
            for block in report.analyses
        ]
        if follow_up_order(follow_up_needs(blocks, graph)) != first:
            return False
    return True


def early_cover(held: Mapping[str, Report]) -> dict[str, dict[str, int]]:
    """What the early list covers with the present prior, with a prior that holds
    each case and with a prior that leaves the case of the report out."""
    samples = [
        (name.split("/")[1], one.graph(), report_findings(one, "stride"))
        for name, one in held.items()
    ]
    whole = count(samples)
    without = {
        case: count(one for one in samples if one[0] != case)
        for case in {case for case, _, _ in samples}
    }
    sums: dict[str, Counter[str]] = {}
    for name, report in held.items():
        _, waiting, bands = read_orders(report)
        graph = RecordGraph.of_extracted(report.system_model, None)
        rates = {
            "present prior": (None, 0),
            "recounted, with the case": (whole, len(without)),
            "recounted, without the case": (
                without[name.split("/")[1]],
                len(without) - 1,
            ),
        }
        for label, (row, cases) in rates.items():
            prior = dict(QUESTION_PRIOR)
            if row is not None:
                prior["stride"] = PriorRow(
                    record=None, runs=("recount",), cases=cases, rates=row
                )
            with mock.patch.object(early_module, "_lists", early_module.OrderedDict()):
                asked = early_questions(graph, {"stride": {}}, prior)
            order = [each for each in asked if passes_floor(each, asked)]
            for budget in (5, 10):
                cost = {each.key: each.decisions for each in order}
                answered = prefix(
                    [each.key for each in order], budget, cost.__getitem__
                )
                sums.setdefault(f"{budget} choices", Counter())[label] += covered(
                    waiting, bands, answered
                )[1]
    return {budget: dict(row) for budget, row in sums.items()}


def together() -> dict[str, list[int]]:
    """The constructed case of R3: finding X waits on A and B, while C and D are
    cited more often and cover nothing within two facts."""
    refs = {name: UnknownRef(subject=name) for name in "ABCDEFGHIJ"}
    a, b, c, d, *rest = [ref.key for ref in refs.values()]
    waiting: dict[FindingRef, Facts] = {("stride", "X"): frozenset({a, b})}
    for at, one in enumerate((rest[:2], rest[2:4], rest[4:6])):
        waiting[("stride", f"Y{at}")] = frozenset({c, d, *one})
    bands = dict.fromkeys(waiting, "high")
    needs = FollowUpNeeds(
        evidence={},
        named=waiting,
        waiting=waiting,
        bands=dict.fromkeys(waiting, Band(0, "high")),
        refs={ref.key: ref for ref in refs.values()},
    )
    orders = {
        "present": [key for _, key in follow_up_order(needs)],
        "frequency": frequency(waiting),
        "greedy": greedy(waiting),
    }
    cover = {
        policy: list(covered(waiting, bands, frozenset(order[:2])))
        for policy, order in orders.items()
    }
    cover["exhaustive"] = list(exhaustive(waiting, bands, 2, lambda key: 1)[0])
    return cover


def main() -> None:
    held = reports()
    table = compare(held)
    sums = {
        budget: {
            policy: [sum(row[policy][at] for row in rows.values()) for at in (0, 1)]
            for policy in next(iter(rows.values()))
        }
        for budget, rows in table.items()
    }
    rng = random.Random(3148)
    moves: Counter[str] = Counter()
    for report in held.values():
        moves.update(recomputed(report))
    found = {
        "sums": sums,
        "boxes": boxes(held),
        "shared boxes of the blessed models": unlike_answers(),
        "together": together(),
        "same order after 20 shuffles": sum(
            shuffled_same(report, rng) for report in held.values()
        ),
        "recomputed": dict(moves),
        "after I don't know": after_unknown(held),
        "sizes": sizes(held),
        "early list": early_cover(held),
        "by report": table,
    }
    (HERE / "order.json").write_text(json.dumps(found) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in found.items() if k != "by report"}, indent=1))


if __name__ == "__main__":
    main()
