"""Pairs of cases with one diagram and two conclusions (#3159, stage B).

Each pair holds a rule in words, and the facts of its two variants as rows: the
best rows that today's registry admits, and rows of the extended registry of
``neutral-record-extension*.diff``.

A ``decide`` function reads typed values alone: a term, a reference, a date or a
quantity. It gives ``open`` where a fact is missing, unknown or disputed, except
where the pair is about the dispute (D5) or about the missing evidence (K5).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

#: One row: subject, predicate, value, and a scope.
Row = tuple[str, str, str, dict[str, str]]
Rows = tuple[Row, ...]

OPEN = "open"
TODAY = date(2026, 12, 30)
DAYS = {"days": 1.0, "years": 365.0}
BAR = {"bar": 1.0, "psi": 0.0689476}


@dataclass(frozen=True)
class Pair:
    id: str
    rule: str
    #: The conclusion of variant A and of variant B.
    conclusions: tuple[str, str]
    today: tuple[Rows, Rows]
    extended: tuple[Rows, Rows]
    decide: Callable[[list[Row]], str]
    note: str = ""


def one(rows: list[Row], predicate: str, subject: str = "") -> str | None:
    """The one known value of a predicate, or ``None``."""
    found = {
        value
        for about, name, value, _ in rows
        if name == predicate and subject in ("", about) and value != "unknown"
    }
    return found.pop() if len(found) == 1 else None


def many(rows: list[Row], predicate: str) -> set[str]:
    return {
        value for _, name, value, _ in rows if name == predicate and value != "unknown"
    }


def size(text: str, units: dict[str, float]) -> float:
    number, unit = text.split(" ")
    return float(number) * units[unit]


def _grant(rows: list[Row]) -> str:
    until = one(rows, "grant-valid-until")
    if until is None:
        return OPEN
    return "in force" if date.fromisoformat(until) >= TODAY else "expired"


def _purpose(rows: list[Row]) -> str:
    allowed, used = many(rows, "permitted-purpose"), many(rows, "used-for")
    if not allowed or not used:
        return OPEN
    return "within the purpose" if used <= allowed else "outside the purpose"


def _within(
    limit: str, held: str, units: dict[str, float]
) -> Callable[[list[Row]], str]:
    def decide(rows: list[Row]) -> str:
        most, now = one(rows, limit), one(rows, held)
        if most is None or now is None:
            return OPEN
        return "within the limit" if size(now, units) <= size(most, units) else "over"

    return decide


def _first(wanted: str, other: str) -> Callable[[list[Row]], str]:
    """Whether ``wanted`` happens before ``other``."""

    def decide(rows: list[Row]) -> str:
        order = {(about, value) for about, name, value, _ in rows if name == "precedes"}
        before, after = (wanted, other) in order, (other, wanted) in order
        if before == after:
            return OPEN
        return "in order" if before else "out of order"

    return decide


def _duty(rows: list[Row]) -> str:
    applies = one(rows, "duty-applies")
    if applies is None:
        return OPEN
    if applies == "no":
        return "not applicable"
    evidence = many(rows, "duty-evidence")
    if len(evidence) > 1:
        return OPEN
    return "done" if evidence == {"held"} else "evidence unavailable"


def _fail_safe(rows: list[Row]) -> str:
    held = one(rows, "failure-handling-fails-closed")
    return OPEN if held is None else {"yes": "safe", "no": "unsafe"}.get(held, OPEN)


def _tested(rows: list[Row]) -> str:
    evidence = many(rows, "duty-evidence")
    if len(evidence) > 1:
        return "disputed"
    test = one(rows, "happened-on", "event:trip-test")
    batch = one(rows, "happened-on", "event:batch")
    if evidence != {"held"} or test is None or batch is None:
        return OPEN
    age = (date.fromisoformat(batch) - date.fromisoformat(test)).days
    return "met" if 0 <= age <= 365 else "too old"


def _condition(who: str, what: str, resource: str, words: str) -> Row:
    """A grant of today's registry, which holds a condition in words."""
    scope = {"resource": resource, "operation": what, "condition": words}
    return (f"principal:{who}", "authorization-grant", what, scope)


GRANT = {"resource": "store:orders", "operation": "release"}
DATA = "artifact:driver-location"
REVIEW = "duty:supplier-access-review"
KEEP_OUT = "duty:keep-people-from-the-vent"
TEST = "duty:high-temperature-trip-test"
CONTROLLER = "process:shutdown-controller"
NONE: tuple[Rows, Rows] = ((), ())


def _held(until: str) -> Rows:
    return (("principal:fulfilment-partner", "grant-valid-until", until, GRANT),)


def _uses(purpose: str) -> Rows:
    return (
        (DATA, "permitted-purpose", "purpose:dispatch", {}),
        (DATA, "used-for", purpose, {}),
    )


def _keeps(period: str) -> Rows:
    return ((DATA, "keep-limit", "1 years", {}), (DATA, "kept-for", period, {}))


def _order(first: str, second: str) -> Rows:
    return ((f"event:{first}", "precedes", f"event:{second}", {}),)


def _pressures(setting: str) -> Rows:
    return (
        ("artifact:vessel", "max-pressure", "10 bar", {}),
        ("artifact:relief-valve", "set-pressure", setting, {}),
    )


def _test_rows(*evidence: str) -> Rows:
    return (
        *((TEST, "duty-evidence", value, {}) for value in evidence),
        ("event:trip-test", "happened-on", "2025-03-10", {}),
        ("event:batch", "happened-on", "2025-09-03", {}),
    )


_LOSS = tuple(
    ((CONTROLLER, "failure-handling-fails-closed", value, {}),)
    for value in ("yes", "no")
)

#: K1 to K5 are from the request. D1 to D5 are from the held-out domain in
#: ``neutral-record-heldout-domain.json``, which a separate sub-task wrote.
PAIRS = (
    Pair(
        "K1",
        "A partner that releases held orders has an authority that is in force.",
        ("in force", "expired"),
        (
            (
                _condition(
                    "fulfilment-partner", "release", "store:orders", "until 2027-06-30"
                ),
            ),
            (
                _condition(
                    "fulfilment-partner", "release", "store:orders", "until 2026-06-30"
                ),
            ),
        ),
        (_held("2027-06-30"), _held("2026-06-30")),
        _grant,
    ),
    Pair(
        "K2",
        "Driver location is used only for a purpose that the register permits.",
        ("within the purpose", "outside the purpose"),
        (
            (_condition("shop", "use", "driver location", "for dispatch"),),
            (_condition("shop", "use", "driver location", "for a rating of drivers"),),
        ),
        (_uses("purpose:dispatch"), _uses("purpose:rating")),
        _purpose,
    ),
    Pair(
        "K3",
        "Driver location is kept no longer than one year.",
        ("within the limit", "over"),
        NONE,
        (_keeps("90 days"), _keeps("7 years")),
        _within("keep-limit", "kept-for", DAYS),
    ),
    Pair(
        "K4",
        "A person approves a refund before the service pays it.",
        ("in order", "out of order"),
        (
            (_condition("shop", "pay a refund", "refund", "after a person approves"),),
            (_condition("shop", "pay a refund", "refund", "before a person approves"),),
        ),
        (_order("approval", "refund"), _order("refund", "approval")),
        _first("event:approval", "event:refund"),
    ),
    Pair(
        "K5",
        "Someone reviews the access of the suppliers.",
        ("not applicable", "evidence unavailable"),
        NONE,
        (
            ((REVIEW, "duty-applies", "no", {}),),
            (
                (REVIEW, "duty-applies", "yes", {}),
                (REVIEW, "duty-evidence", "unknown", {}),
            ),
        ),
        _duty,
    ),
    Pair(
        "D1",
        "The trip is active before feed starts.",
        ("in order", "out of order"),
        (
            (
                _condition(
                    "operator", "start feed", "reactor", "after the trip is active"
                ),
            ),
            (
                _condition(
                    "operator", "start feed", "reactor", "before the trip is active"
                ),
            ),
        ),
        (_order("trip-active", "feed-start"), _order("feed-start", "trip-active")),
        _first("event:trip-active", "event:feed-start"),
    ),
    Pair(
        "D2",
        "The relief valve opens at or below the limit of the vessel.",
        ("within the limit", "over"),
        NONE,
        (_pressures("9.5 bar"), _pressures("160 psi")),
        _within("max-pressure", "set-pressure", BAR),
        "The vessel and the valve are of the type artifact, as a data set is.",
    ),
    Pair(
        "D3",
        "Loss of the pressure signal puts the reactor in its safe state.",
        ("safe", "unsafe"),
        (_LOSS[0], _LOSS[1]),
        (_LOSS[0], _LOSS[1]),
        _fail_safe,
        "A predicate of today is near enough: whether a component refuses requests"
        " when a dependency fails.",
    ),
    Pair(
        "D4",
        "The site keeps people away from the vent, where the duty applies.",
        (OPEN, "not applicable"),
        NONE,
        (
            ((KEEP_OUT, "duty-applies", "unknown", {}),),
            ((KEEP_OUT, "duty-applies", "no", {}),),
        ),
        _duty,
    ),
    Pair(
        "D5",
        "The trip passed a full test in the 12 months before the batch.",
        ("met", "disputed"),
        NONE,
        (_test_rows("held"), _test_rows("held", "absent")),
        _tested,
    ),
)
