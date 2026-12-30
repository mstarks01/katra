"""Two grants that share a holder, a resource and an operation (#3159, #3001).

The figures of check 3 in ``structured-knowledge-checks.md`` come from this
script. Run it from the repository root::

    KATRA_OFFLINE=1 uv run python docs/research/probe_grants.py

It copies ``src`` to a temporary folder, applies ``grant-extension.diff`` there,
and runs itself again on that copy. So the validity gate, the writer of an
owner's answer and the typed graph are the service's own. The repository does not
change. ``--write`` stores the results in ``grants-results.json``, and
``--check`` compares a new run with that file. It makes no model call.

**The forms.** Each holds the same facts:

- ``words``: today's registry, with one ``authorization-grant`` row for a grant;
- ``scope``: new predicates of the holder, with the resource, the operation and
  the name of the grant as qualifiers;
- ``relationship``: the same predicates of the relationship ID of ADR 0181;
- ``grant``: the same predicates of a subject of its own for each grant.

``scope`` and ``relationship`` also run with no name of the grant.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from itertools import product
from pathlib import Path
from typing import Any

from katra.assertions import (
    REGISTRY,
    SUBJECT_PREFIXES,
    Assertion,
    AssertionCatalog,
    Qualifier,
    Subject,
    assertion_id,
    catalog_issues,
    identity_parts,
    support_span,
)
from katra.fact_answers import FactAnswer
from katra.fact_writes import fact_rows
from katra.graph_api import RecordGraph
from katra.sources import ANSWERS_LABEL
from tests.factories import valid_model

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PATCH = HERE / "grant-extension.diff"
RESULTS = HERE / "grants-results.json"
SOURCE = "Partner contract"

HOLDER = "principal:fulfilment-partner"
PLACE = {"resource": "held orders", "operation": "release"}
#: A grant in the words of its source, by the key of its own subject.
NAMES = {"january": "the January agreement", "june": "the June agreement"}


@dataclass(frozen=True)
class Fact:
    """One statement of a Source. ``grant`` is blank where the Source does not
    say which grant it means."""

    grant: str
    predicate: str
    value: str


#: January: 500 EUR, approved by Ana, for 2026. June: 2000 EUR, approved by Ben,
#: from June, revoked on 1 September. In October, Chris lets January go to 1000.
FACTS = (
    Fact("january", "grant-approver", "principal:ana"),
    Fact("january", "grant-limit", "500 eur"),
    Fact("january", "grant-from", "2026-01-01"),
    Fact("january", "grant-until", "2026-12-31"),
    Fact("june", "grant-approver", "principal:ben"),
    Fact("june", "grant-limit", "2000 eur"),
    Fact("june", "grant-from", "2026-06-01"),
    Fact("june", "grant-until", "2027-06-30"),
    Fact("june", "grant-revoked-on", "2026-09-01"),
    Fact("january", "exception-approver", "principal:chris"),
    Fact("january", "exception-limit", "1000 eur"),
    Fact("january", "exception-from", "2026-10-01"),
    Fact("january", "exception-until", "2026-10-31"),
)
CONFLICT = Fact("june", "grant-revoked-on", "2026-08-01")
#: A Source says that one of the two grants ended, and not which one.
AMBIGUOUS = Fact("", "grant-revoked-on", "2026-07-01")

#: A day, an amount, and the right answer with the approvers it rests on.
Question = tuple[str, int, str, tuple[str, ...]]
PLAIN: tuple[Question, ...] = (
    ("2026-03-01", 400, "yes", ("ana",)),
    ("2026-07-15", 1500, "yes", ("ben",)),
    ("2026-07-15", 400, "yes", ("ana", "ben")),
    ("2026-09-15", 1500, "no", ()),
    ("2026-09-15", 400, "yes", ("ana",)),
    ("2026-10-15", 900, "yes", ("ana", "chris")),
    ("2026-11-15", 900, "no", ()),
    ("2027-02-01", 100, "no", ()),
)
DISPUTED: tuple[Question, ...] = (
    ("2026-07-15", 1500, "yes", ("ben",)),
    ("2026-08-15", 1500, "unknown", ()),
    ("2026-08-15", 400, "yes", ("ana",)),
    ("2026-09-15", 1500, "no", ()),
)
UNCLEAR: tuple[Question, ...] = (
    ("2026-06-15", 1500, "yes", ("ben",)),
    ("2026-07-15", 1500, "unknown", ()),
    # One of two grants ended, so the other still allows the amount.
    ("2026-07-15", 400, "yes", ()),
    # Only the June grant can hold on this day.
    ("2027-02-01", 400, "unknown", ()),
)

Row = tuple[str, str, str, dict[str, str]]


# --- The forms ----------------------------------------------------------------


def in_words(facts: list[Fact]) -> list[Row]:
    """Today: one row for a grant, with each value in the words of a condition.

    A qualifier holds at most 200 characters, so the words are short."""
    held: dict[str, list[str]] = defaultdict(list)
    for fact in facts:
        held[fact.grant].append(fact.value.removeprefix("principal:"))
    return [
        (
            HOLDER,
            "authorization-grant",
            "release held orders",
            PLACE
            | {"condition": "; ".join([NAMES.get(grant, "one of the grants"), *said])},
        )
        for grant, said in held.items()
    ]


def in_scope(facts: list[Fact], named: bool = True) -> list[Row]:
    return [
        (
            HOLDER,
            fact.predicate,
            fact.value,
            PLACE | ({"condition": NAMES[fact.grant]} if named and fact.grant else {}),
        )
        for fact in facts
    ]


def of_relationship(facts: list[Fact], named: bool = True) -> list[Row]:
    """Facts about the relationship ID that ADR 0181 computes for the grant."""
    grants: dict[str, Row] = {}
    for grant in dict.fromkeys(fact.grant for fact in facts):
        words = {"condition": NAMES[grant]} if named and grant else {}
        grants[grant] = (
            HOLDER,
            "authorization-grant",
            "release held orders",
            PLACE | words,
        )
    rows = [row for grant, row in grants.items() if grant]
    for fact in facts:
        if fact.grant:
            rows.append(
                (relationship_id(grants[fact.grant]), fact.predicate, fact.value, {})
            )
        else:
            rows.append((HOLDER, fact.predicate, fact.value, dict(PLACE)))
    return rows


def of_grant(facts: list[Fact]) -> list[Row]:
    rows: list[Row] = [
        (f"grant:{grant}", "grant-holder", HOLDER, dict(PLACE))
        for grant in dict.fromkeys(fact.grant for fact in facts if fact.grant)
    ]
    for fact in facts:
        if fact.grant:
            rows.append((f"grant:{fact.grant}", fact.predicate, fact.value, {}))
        else:
            rows.append((HOLDER, fact.predicate, fact.value, dict(PLACE)))
    return rows


def relationship_id(row: Row) -> str:
    subject, predicate, value, scope = row
    entry = Assertion(
        subject=subject,
        predicate=predicate,
        value=value,
        scope=[Qualifier(kind=k, value=v) for k, v in scope.items()],  # type: ignore[arg-type]
        basis="inferred",
        origin="assertion-pass",
        explanation="x",
    )
    digest = identity_parts(entry).scope.replace(".", "-")
    return f"relationship:{predicate}~{subject}~{digest}"


# --- The readers of a form -------------------------------------------------------

#: Each fact of each grant, with each value that a Source states and that no
#: answer set aside. Two values are a dispute.
Held = dict[str, dict[str, tuple[str, ...]]]
Loose = dict[str, tuple[str, ...]]


def _values(graph: RecordGraph) -> dict[Any, tuple[str, ...]]:
    out: dict[Any, tuple[str, ...]] = {}
    for seen in graph.observations():
        if seen.settled or seen.disputed:
            place = seen.subject, seen.predicate, tuple(sorted(seen.scope))
            out[place] = tuple(sorted({*out.get(place, ()), seen.value}))
    return out


def read_scope(graph: RecordGraph) -> tuple[Held, Loose]:
    grants: Held = defaultdict(dict)
    for (_, predicate, scope), value in _values(graph).items():
        grants[dict(scope).get("condition", "")][predicate] = value
    return _split(grants)


def read_subject(graph: RecordGraph) -> tuple[Held, Loose]:
    """The reader of both forms whose subject is the grant."""
    grants: Held = defaultdict(dict)
    for (subject, predicate, _), value in _values(graph).items():
        if predicate not in ("authorization-grant", "grant-holder"):
            grants["" if subject == HOLDER else subject][predicate] = value
    return _split(grants)


def _split(grants: Held) -> tuple[Held, Loose]:
    """The named grants, and what is said of a grant that no Source names.

    With no named grant, the facts with no name are those of the one grant
    that the form holds.
    """
    loose = grants.pop("", {})
    return (dict(grants), loose) if grants else ({"": loose}, {})


def read_words(graph: RecordGraph) -> tuple[Held, Loose]:
    """Code reads no fact out of the words of a condition."""
    return {"": {}}, {}


# --- The one rule of authority -----------------------------------------------------


def amount(text: str) -> float:
    return float(text.split(" ")[0])


def covers(grant: dict[str, tuple[str, ...]], day: date, wanted: int) -> str:
    """Whether one grant allows the amount on the day: yes, no or unknown.

    A dispute stays unknown only where its values give different answers.
    """
    if any(name not in grant for name in ("grant-from", "grant-until", "grant-limit")):
        return "unknown"
    names = list(grant)
    answers = {
        _covers(dict(zip(names, chosen, strict=True)), day, wanted)
        for chosen in product(*grant.values())
    }
    return answers.pop() if len(answers) == 1 else "unknown"


def _covers(grant: dict[str, str], day: date, wanted: int) -> str:
    if not _day(grant, "grant-from") <= day <= _day(grant, "grant-until"):
        return "no"
    if "grant-revoked-on" in grant and day >= _day(grant, "grant-revoked-on"):
        return "no"
    limit = "exception-limit" if excepted(grant, day) else "grant-limit"
    return "yes" if wanted <= amount(grant[limit]) else "no"


def _day(grant: dict[str, str], name: str) -> date:
    return date.fromisoformat(grant[name])


def excepted(grant: dict[str, str], day: date) -> bool:
    if any(
        n not in grant for n in ("exception-from", "exception-until", "exception-limit")
    ):
        return False
    return _day(grant, "exception-from") <= day <= _day(grant, "exception-until")


def authority(
    grants: Held, loose: Loose, day: date, wanted: int
) -> tuple[str, tuple[str, ...]]:
    """Whether the holder may act, and the approvers of the grants that allow it."""
    found = {name: covers(grant, day, wanted) for name, grant in grants.items()}
    allowed = [name for name, answer in found.items() if answer == "yes"]
    if any(
        day >= date.fromisoformat(ended) for ended in loose.get("grant-revoked-on", ())
    ):
        # One of the grants ended, and no Source says which one.
        if len(allowed) > 1:
            return "yes", ()
        return ("unknown" if allowed or "unknown" in found.values() else "no"), ()
    if not allowed:
        return ("unknown" if "unknown" in found.values() else "no"), ()
    people: set[str] = set()
    for name in allowed:
        grant = grants[name]
        people.update(grant.get("grant-approver", ("nobody named",)))
        one = {key: values[0] for key, values in grant.items()}
        if excepted(one, day) and wanted > amount(one["grant-limit"]):
            people.update(grant.get("exception-approver", ("nobody named",)))
    return "yes", tuple(sorted(person.removeprefix("principal:") for person in people))


# --- One form against each scenario -----------------------------------------------


def catalog_of(rows: list[Row]) -> tuple[AssertionCatalog, str]:
    lines = [f"Line {i}: {s} {p} {v}." for i, (s, p, v, _) in enumerate(rows)]
    text = "\n".join(lines)
    names = {s for s, *_ in rows} | {
        v
        for _, p, v, _ in rows
        if REGISTRY[p].value == "reference"  # type: ignore[index]
    }
    entries = []
    for (subject, predicate, value, scope), line in zip(rows, lines, strict=True):
        span = support_span(line, SOURCE, text)
        assert span is not None
        entries.append(
            Assertion(
                subject=subject,
                predicate=predicate,
                value=value,
                scope=[Qualifier(kind=k, value=v) for k, v in scope.items()],  # type: ignore[arg-type]
                basis="stated",
                origin="assertion-pass",
                support=[span],
            )
        )
    subjects = [
        Subject(id=n, type=type_of(n), label=n.split(":")[1][:60])
        for n in sorted(names)
    ]
    return AssertionCatalog(subjects=subjects, entries=entries), text


def type_of(name: str) -> Any:
    prefix = name.split(":")[0]
    return next(kind for kind, held in SUBJECT_PREFIXES.items() if prefix in held)


def through_json(catalog: AssertionCatalog, seed: int) -> AssertionCatalog:
    """The stored record read back, with its rows in another order."""
    held = AssertionCatalog.model_validate_json(catalog.model_dump_json())
    rows = list(held.entries)
    random.Random(seed).shuffle(rows)
    return held.model_copy(update={"entries": rows})


def corrected(catalog: AssertionCatalog, value: str) -> AssertionCatalog:
    """The owner answers the disputed day of the revocation, by the service's
    own writer of an answer."""
    graph = RecordGraph.of_extracted(valid_model(), catalog)
    row = next(seen for seen in graph.observations() if seen.disputed)
    span = support_span(value, ANSWERS_LABEL, value)
    assert span is not None
    answer = FactAnswer(key=("", "", row.place, "", "", ""), value=value)
    held, issues, displaced = fact_rows(catalog, valid_model(), [answer], [span], [])
    assert not issues and not displaced
    return held


@dataclass(frozen=True)
class Form:
    write: Callable[[list[Fact]], list[Row]]
    read: Callable[[RecordGraph], tuple[Held, Loose]]


FORMS = {
    "words": Form(in_words, read_words),
    "scope": Form(in_scope, read_scope),
    "scope, no name": Form(lambda facts: in_scope(facts, named=False), read_scope),
    "relationship": Form(of_relationship, read_subject),
    "relationship, no name": Form(
        lambda facts: of_relationship(facts, named=False), read_subject
    ),
    "grant": Form(of_grant, read_subject),
}


def asked(
    form: Form, catalog: AssertionCatalog, questions: tuple[Question, ...]
) -> dict[str, Any]:
    """The answers of a form, from the record and from two reads of its JSON."""
    seen = []
    for held in (catalog, through_json(catalog, 1), through_json(catalog, 2)):
        grants, loose = form.read(RecordGraph.of_extracted(valid_model(), held))
        seen.append(
            [
                authority(grants, loose, date.fromisoformat(day), wanted)
                for day, wanted, _, _ in questions
            ]
        )
    right = [
        answer == (want, people)
        for answer, (_, _, want, people) in zip(seen[0], questions, strict=True)
    ]
    false_yes = sum(
        answer[0] == "yes" and want != "yes"
        for answer, (_, _, want, _) in zip(seen[0], questions, strict=True)
    )
    return {
        "right": sum(right),
        "of": len(questions),
        "false yes": false_yes,
        "wrong approver": sum(
            answer[0] == want == "yes" and answer[1] != people
            for answer, (_, _, want, people) in zip(seen[0], questions, strict=True)
        ),
        "unknown where a Source is clear": sum(
            answer[0] == "unknown" and want != "unknown"
            for answer, (_, _, want, _) in zip(seen[0], questions, strict=True)
        ),
        "the same after a replay": seen[0] == seen[1] == seen[2],
    }


def measure(form: Form) -> dict[str, Any]:
    out: dict[str, Any] = {}
    scenarios = {
        "plain": (list(FACTS), PLAIN),
        "conflict": ([*FACTS, CONFLICT], DISPUTED),
        "not named": (
            [f for f in FACTS if f.predicate != "grant-revoked-on"] + [AMBIGUOUS],
            UNCLEAR,
        ),
    }
    for name, (facts, questions) in scenarios.items():
        catalog, text = catalog_of(form.write(facts))
        issues = catalog_issues(
            catalog, model=valid_model(), sources={SOURCE: text}, sections=()
        )
        out[name] = {"gate": sorted({i.issue.code for i in issues})} | asked(
            form, catalog, questions
        )
        if name == "conflict" and any(
            seen.disputed
            for seen in RecordGraph.of_extracted(valid_model(), catalog).observations()
        ):
            try:
                fixed = corrected(catalog, "2026-09-01")
                out["after a correction"] = asked(form, fixed, PLAIN) | {
                    "rows of a Source kept": len(fixed.superseded)
                }
            except (AssertionError, ValueError) as error:
                out["after a correction"] = {"error": type(error).__name__}
    return out


def renamed() -> dict[str, Any]:
    """The eight plain questions, where a second Source states the revocation of
    the June grant under another name."""
    other = FACTS[8]
    first = [fact for fact in FACTS if fact is not other]
    out = {}
    for name in ("scope", "relationship", "grant"):
        kept = dict(NAMES)
        NAMES["june"] = "Ben's approval"
        rows = [
            row for row in FORMS[name].write([other]) if row[1] == "grant-revoked-on"
        ]
        NAMES.update(kept)
        if name == "grant":
            rows = [("grant:bens-approval", *rows[0][1:])]
        catalog, _ = catalog_of(FORMS[name].write(first) + rows)
        grants, loose = FORMS[name].read(
            RecordGraph.of_extracted(valid_model(), catalog)
        )
        out[name] = _eight(grants, loose)
        out[f"{name}, with the guard"] = _eight(*guarded(grants, loose))
    return out


def guarded(grants: Held, loose: Loose) -> tuple[Held, Loose]:
    """Read a grant with a revocation and no term as a grant that no Source names.

    Such a grant holds no limit and no day, so it can be another name of one
    that the record holds already.
    """
    whole = {name: held for name, held in grants.items() if "grant-limit" in held}
    bare = [held for name, held in grants.items() if name not in whole]
    ended = tuple(day for held in bare for day in held.get("grant-revoked-on", ()))
    return whole, loose | ({"grant-revoked-on": ended} if ended else {})


def _eight(grants: Held, loose: Loose) -> dict[str, int]:
    found = [
        (authority(grants, loose, date.fromisoformat(day), wanted), want, people)
        for day, wanted, want, people in PLAIN
    ]
    return {
        "right": sum(answer == (want, people) for answer, want, people in found),
        "false yes": sum(
            answer[0] == "yes" and want == "no" for answer, want, _ in found
        ),
        "unknown": sum(answer[0] == "unknown" for answer, _, _ in found),
    }


def lines_of(*functions: Callable[..., Any]) -> int:
    """The code lines of the functions, with no docstring and no blank line."""
    total = 0
    for function in functions:
        text = inspect.getsource(function)
        doc = function.__doc__
        body = text.replace(doc, "") if doc else text
        total += sum(bool(line.strip().strip('"')) for line in body.splitlines())
    return total


def run() -> dict[str, Any]:
    catalog, _ = catalog_of(of_grant(list(FACTS)))
    return {
        "forms": {name: measure(form) for name, form in FORMS.items()},
        "8 plain questions, where a second Source gives a grant another name": renamed(),
        "code lines of a form": {
            "scope": lines_of(in_scope, read_scope),
            "relationship": lines_of(of_relationship, relationship_id, read_subject),
            "grant": lines_of(of_grant, read_subject),
            "the rule that each form shares": lines_of(
                covers, _covers, _day, excepted, authority, amount
            ),
        },
        "rows of a form": {
            name: len(FORMS[name].write(list(FACTS)))
            for name in ("scope", "relationship", "grant")
        },
        "one assertion ID": assertion_id(catalog.entries[0])[:60],
    }


def patched() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder)
        shutil.copytree(
            ROOT / "src", copy / "src", ignore=shutil.ignore_patterns("__pycache__")
        )
        for item in ROOT.iterdir():
            if item.name not in ("src", ".git") and not (copy / item.name).exists():
                (copy / item.name).symlink_to(item)
        subprocess.run(["patch", "-p0", "-s", "-i", str(PATCH)], cwd=copy, check=True)
        done = subprocess.run(
            [sys.executable, str(HERE / Path(__file__).name), "--patched"],
            cwd=copy,
            env=os.environ
            | {
                "PYTHONPATH": os.pathsep.join([str(copy / "src"), str(copy)]),
                "KATRA_OFFLINE": "1",
            },
            check=True,
            capture_output=True,
            text=True,
        )
    found: dict[str, Any] = json.loads(done.stdout)
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--patched", action="store_true")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    if options.patched:
        print(json.dumps(run()))
        return 0
    text = json.dumps(patched(), indent=1)
    if options.check:
        same = json.loads(RESULTS.read_text(encoding="utf-8")) == json.loads(text)
        print("the results are the same" if same else "the results DIFFER")
        return 0 if same else 1
    if options.write:
        RESULTS.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
