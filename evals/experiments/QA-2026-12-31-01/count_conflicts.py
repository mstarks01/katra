"""Count what two known conflicts do in the stored STRIDE lane answers.

Run from the root of the repository: ``PYTHONPATH=. python
evals/experiments/QA-2026-12-31-01/count_conflicts.py``. It counts the claims whose
verb the lane does not file (P10), the quotes that the fan-in could not verify (S3)
and how often each must-find is missed. It sends no request.
"""

from __future__ import annotations

from collections import Counter

from charge_losses import arms, case_today, charge, passes

from katra.frameworks.stride.record import LANES_OF_VERB


def main() -> None:
    held: Counter[tuple[str, int]] = Counter()
    lost: Counter[tuple[str, int]] = Counter()
    for arm, found in arms().items():
        claims = foreign = unverified = quotes = 0
        for case_id, by_lane in passes(found):
            missed, _, result, _ = charge(case_id, by_lane)
            unverified += len(result.marks.unverified_grounds)
            for lane, call in by_lane.items():
                claims += len(call["claims"])
                quotes += sum(len(claim["quotes"]) for claim in call["claims"])
                foreign += sum(
                    lane not in LANES_OF_VERB[claim["verb"]] for claim in call["claims"]
                )
            if arm.startswith(("third", "fourth")):
                lost.update((case_id, loss.reference_index) for loss in missed)
                held.update(called_must_finds(case_id, set(by_lane)))
        print(
            f"{arm}: {claims} claims, {foreign} with a verb of another lane, "
            f"{quotes} quotes, {unverified} not verified"
        )
    print("\nMissed must-finds with the third and the fourth text:")
    for key, count in lost.most_common():
        print(f"  {key[0]} {key[1]}: {count} of {held[key]} calls")


def called_must_finds(case_id: str, lanes: set[str]) -> list[tuple[str, int]]:
    references = case_today(case_id)[0].stride_claims()
    return [
        (case_id, index)
        for index, ref in enumerate(references)
        if ref.must_find and ref.category in lanes
    ]


if __name__ == "__main__":
    main()
