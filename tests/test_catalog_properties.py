"""The properties of the catalog, the answers and the projections (issue #3091).

One generator makes a small System Model, a catalog of a few rows and a history
of answers. Each test takes one property over a range of seeds, and names the
seed in its ID. The rows share their places, so they meet:

- two spellings of one value, and two origins of one assertion ID;
- scopes that share an environment, and scopes that share none;
- a row that a reviewer set aside, a premise that closes a circle, and a span
  that the gate refuses.

A test that reads the graph reads both implementations of it.
"""

from __future__ import annotations

import random
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from functools import cache
from itertools import combinations, combinations_with_replacement, product
from typing import get_args

import pytest

from katra import graph_api
from katra.analysis import held_text
from katra.assertions import (
    ABSENT,
    EQUIVALENT_FACTS,
    REGISTRY,
    UNIVERSAL_TERMS,
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    CatalogIssue,
    ProjectionStatus,
    Qualifier,
    QualifierKind,
    Subject,
    assertion_id,
    disagree,
    identity_parts,
    place_identity,
    projected_attribute,
    read_assertion_id,
    states_value,
    support_span,
)
from katra.candidates import Candidate, fact_text, generate_candidates
from katra.evidence import prepared_model
from katra.fact_answers import FactAnswer, composed_answers, merged_facts
from katra.fact_writes import answered_model, with_current_notes
from katra.frameworks import PACKAGES
from katra.frameworks.stride import STRIDE
from katra.graph_api import (
    AttributeValue,
    GraphFlow,
    RecordGraph,
    SystemGraph,
    graph_flows,
)
from katra.jobs import Checkpoint
from katra.links import apply_answers, check_answers
from katra.parsing import table_entry
from katra.scopes import ChainState, ScopeEvidence, chain_state
from katra.sources import ANSWERS_LABEL, Source, text_digest
from katra.system_model import ControlStateWord, ElementControl, SystemModel
from katra.validation import validate
from tests.factories import valid_model
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_graph_api import (
    CLERK,
    CREDENTIAL,
    LOGIN,
    PRINCIPAL,
    TOKEN,
    WEB_APP,
    _subjects,
)
from tests.test_projection_record import answer as attribute_answer
from tests.test_projection_record import stored
from tests.test_questions import resume

SEEDS = range(24)
#: The seeds of a property that makes no save, because it takes little time.
CATALOG_SEEDS = range(60)
#: The seeds of the property that runs whole jobs: few, because a job takes
#: longer, and chosen so that they give each status of a projection.
JOB_SEEDS = (14, 22, 37, 43, 107, 166)

CUSTOMER = "entity:customer"
ORDERS = "store:orders-db"
INTERNAL = "boundary:internal-network"
INTERNET = "boundary:internet"
KEY = "credential:api-key"

#: The label and the text of the one Source. Each row quotes a note of its own.
NOTES = "Design notes"
NOTES_TEXT = " ".join(f"Note {number:02} says so." for number in range(20))

#: The values that a row can state at each subject and predicate.
VALUES: dict[tuple[str, str], tuple[str, ...]] = {
    (LOGIN, "transport-encryption"): ("TLS 1.3", "TLS 1.2", ABSENT),
    (LOGIN, "authentication-mechanism"): ("OAuth", "mutual TLS", ABSENT),
    (LOGIN, "credential-presented"): (TOKEN, KEY, ABSENT),
    (LOGIN, "mfa-requirement"): ("required", ABSENT),
    (WEB_APP, "internet-exposure"): ("internet-facing", "internal"),
    (WEB_APP, "network-membership"): (INTERNAL, INTERNET),
    (ORDERS, "storage-encryption"): ("CMEK", ABSENT),
    (ORDERS, "data-classification"): ("public", "confidential"),
    (TOKEN, "credential-rotation"): ("rotated", "not-rotated"),
    (TOKEN, "credential-sharing"): ("shared", "per-principal"),
    (CLERK, "represented-by"): (CUSTOMER,),
    (CLERK, "credential-presented"): (TOKEN, KEY),
    (CLERK, "mfa-requirement"): ("required", ABSENT),
}

#: Each scope of a row.
SCOPES: tuple[tuple[tuple[QualifierKind, str], ...], ...] = (
    (),
    (("environment", "production"),),
    (("environment", "test"),),
    (("environment", "production"), ("environment", "test")),
    (("environment", "test"), ("environment", "staging")),
    (("resource", "backups"),),
)

#: The answers to each attribute that a question can ask, ``unknown`` first.
ATTRIBUTE_ANSWERS: dict[tuple[str, str], tuple[str, ...]] = {
    (LOGIN, "authentication"): (UNKNOWN, "none", "mutual TLS", "OAuth"),
    (LOGIN, "encryption_in_transit"): (UNKNOWN, "none", "TLS 1.2", "tls 1.3"),
    (WEB_APP, "exposure"): (UNKNOWN, "internet-facing", "internal"),
    (WEB_APP, "trust_zone"): (UNKNOWN, INTERNAL, INTERNET),
    (ORDERS, "encryption_at_rest"): (UNKNOWN, "none", "CMEK"),
    (ORDERS, "data_classification"): (UNKNOWN, "public", "internal"),
}


@dataclass(frozen=True)
class Generated:
    """One System Model and the catalog of its Sources, before the gate."""

    model: SystemModel
    catalog: AssertionCatalog


@dataclass(frozen=True)
class Saved:
    """The state after one save: the answers in force, the model that they
    answer and the record that the gate admits."""

    answers: tuple[FactAnswer, ...]
    model: SystemModel
    record: AssertionRecord

    @property
    def catalog(self) -> AssertionCatalog:
        return self.record.catalog


def generated(rng: random.Random) -> Generated:
    """A valid model with open, stated and absent attributes, and up to nine
    rows at up to four places."""
    model = valid_model()
    login = model.data_flows[0]
    (orders,) = model.data_stores
    (web_app,) = model.processes
    login.encryption_in_transit = _control(rng, "TLS 1.3")
    login.authentication = _control(rng, "session cookie")
    orders.encryption_at_rest = _control(rng, "CMEK")
    if rng.random() < 0.6:
        web_app.exposure = UNKNOWN
        model.assumptions = []
    assert not validate(model)
    # The places of two or three subjects, so rows of two predicates meet.
    subjects = rng.sample([LOGIN, LOGIN, WEB_APP, ORDERS, TOKEN, CLERK], 3)
    held = [place for place in VALUES if place[0] in subjects]
    places = rng.sample(held, min(4, len(held)))
    rows: list[Assertion] = []
    for note in range(rng.randint(4, 9)):
        rows.append(_row(rng, rng.choice(places), note, rows))
    return Generated(model, _catalog(rows))


def _catalog(rows: Iterable[Assertion]) -> AssertionCatalog:
    """The rows as the catalog of the shared model, with a subject for each ID
    that a row can name."""
    key = Subject(id=KEY, type="credential", label="API key")
    return AssertionCatalog(
        subjects=_subjects(CREDENTIAL, PRINCIPAL, key), entries=list(rows)
    )


def _control(rng: random.Random, stated: str) -> ElementControl:
    state: ControlStateWord = rng.choice(["stated", "absent", "unknown", "unknown"])
    return ElementControl(state=state, detail=stated if state == "stated" else "")


def _row(
    rng: random.Random, place: tuple[str, str], note: int, before: Sequence[Assertion]
) -> Assertion:
    """One row with a quote of its own, at ``place``, or at the place and the
    scope of a row of ``before``. A premise names a row of ``before`` or the
    row itself."""
    picked = rng.choice([(), (), (), *SCOPES])
    scope = [Qualifier(kind=kind, value=name) for kind, name in picked]
    values = [*VALUES[place], *VALUES[place], UNKNOWN]
    if before and rng.random() < 0.6:
        met = rng.choice(before)
        place, scope = (met.subject, met.predicate), met.scope
        values = [met.value, *VALUES[place], UNKNOWN]
    subject, predicate = place
    value = rng.choice(values)
    # A span of another text is one that the gate refuses.
    text = NOTES_TEXT if rng.random() < 0.95 else f"{NOTES_TEXT} "
    quote = support_span(f"Note {note:02} says so.", NOTES, text)
    assert quote is not None
    held = Assertion(
        subject=subject,
        predicate=predicate,
        value=_respelled(rng, predicate, value),
        scope=[
            each.model_copy(
                update={"value": rng.choice([each.value, each.value.title()])}
            )
            for each in scope
        ],
        basis="stated",
        origin=rng.choice(["assertion-pass", "reading"]),
        reason=rng.choice(["silent", "hedged"]) if value == UNKNOWN else None,
        support=[quote],
    )
    if rng.random() < 0.25:
        judged = rng.choice(["supported", "supported", "unsupported", "unresolved"])
        held = held.model_copy(update={"assessment": judged, "assessor": "a reviewer"})
    if rng.random() < 0.2 and predicate != "represented-by":
        named = rng.choice([*before, held])
        held = held.model_copy(
            update={
                "basis": "inferred",
                "explanation": "the notes imply it",
                "support": [],
                "premises": rng.choice([[], [assertion_id(named)]]),
            }
        )
    return held


def _respelled(rng: random.Random, predicate: str, value: str) -> str:
    """``value``, or another spelling of it where it is free text: the
    assertion ID reads the two as one value."""
    if table_entry(REGISTRY, predicate).value != "text" or value in UNIVERSAL_TERMS:
        return value
    return rng.choice([value, value.swapcase(), value.replace(" ", "  ")])


def record_of(
    catalog: AssertionCatalog,
    model: SystemModel,
    answers: Sequence[FactAnswer] = (),
    issues: Sequence[CatalogIssue] = (),
    before: AssertionRecord | None = None,
) -> AssertionRecord:
    """The record that the gate gives for ``catalog``, after ``before``."""
    return AssertionRecord.over(
        catalog,
        model,
        {NOTES: NOTES_TEXT, ANSWERS_LABEL: composed_answers((), answers, ())[0]},
        proposed=len(catalog.entries),
        issues=issues,
        quarantined=() if before is None else before.quarantined,
        sections=(),
    )


def saved(start: Generated, held: Saved, answers: Sequence[FactAnswer]) -> Saved:
    """The state after a save of ``answers``, each answer in force, over the
    catalog of ``held``. The answers write on the extracted model each time, as
    in a job that waits for answers."""
    model = answered_model(start.model, answers)
    written, issues = apply_answers(held.catalog, model, [], answers)
    record = record_of(written, model, answers, issues, held.record)
    return Saved(tuple(answers), model, record)


def followed(held: Saved, given: Sequence[FactAnswer]) -> Saved:
    """The state after a follow-up that sends ``given`` to the Report of
    ``held``. The follow-up starts from the model of the Report, which holds
    the projections and the answers of the run of ``held``."""
    projected = prepared_model(held.model, held.catalog)
    answers = admitted(projected, held, given, reopen=False)
    noted = with_current_notes(projected, held.answers, answers)
    model = answered_model(noted, answers, notes=False)
    written, issues = apply_answers(held.catalog, model, [], answers)
    record = record_of(written, model, answers, issues, held.record)
    return Saved(tuple(answers), model, record)


def unanswered(start: Generated) -> Saved:
    """The state before the first save."""
    return Saved((), start.model, record_of(start.catalog, start.model))


def _asked(
    rng: random.Random, first: Saved, held: Sequence[FactAnswer] = ()
) -> list[FactAnswer]:
    """One to three answers, each to its own fact, which can be refused.

    A question asks about a place that the Sources leave open: a row of
    ``first`` there says ``unknown`` or is disputed.

    Each fact that ``held`` answers comes four times as often as the others,
    so a revision and a return to an earlier answer are common.
    """
    rows = {
        row.place: row
        for row in RecordGraph.of_extracted(first.model, first.catalog).observations()
        if row.value == UNKNOWN or row.disputed
    }
    answers = [
        attribute_answer(place, rng.choice(values))
        for place, values in ATTRIBUTE_ANSWERS.items()
    ]
    for place, row in rows.items():
        value = rng.choice([*VALUES[row.subject, row.predicate], UNKNOWN])
        said = _respelled(rng, row.predicate, value)
        answers += [FactAnswer(key=("", "", place, "", "", ""), value=said)] * 2
    parts = {
        "internet": rng.choice(["yes", "no"]),
        "named-callers": rng.choice(["yes", "no"]),
    }
    answers.append(
        FactAnswer.model_validate(
            {"key": (WEB_APP, "", "", "", "reachability", ""), "facets": parts}
        )
    )
    earlier = {answer.key for answer in held}
    answers += [answer for answer in answers if answer.key in earlier] * 3
    picked = rng.sample(answers, rng.randint(1, 3))
    return list({answer.key: answer for answer in picked}.values())


def admitted(
    model: SystemModel,
    held: Saved,
    given: Sequence[FactAnswer],
    *,
    reopen: bool = True,
) -> list[FactAnswer]:
    """The answers in force after ``given``, without each answer of ``given``
    that the admission check over ``model`` refuses. ``reopen`` is false for a
    follow-up, which takes back no answer."""
    now = list(held.answers)
    for answer in given:
        try:
            check_answers(
                [],
                [answer],
                model,
                held.catalog,
                [answer.key],
                now,
                asked_links=[],
                earlier_links=[],
                reopen=reopen,
            )
        except ValueError:
            continue
        now = merged_facts(now, [answer])
    return now


@cache
def history(seed: int) -> tuple[Generated, tuple[Saved, ...]]:
    """What the Sources of ``seed`` give, the state before the first save and
    the state after each of four saves."""
    rng = random.Random(seed)
    start = generated(rng)
    states = [unanswered(start)]
    for _ in range(4):
        now = admitted(
            start.model, states[-1], _asked(rng, states[0], states[-1].answers)
        )
        states.append(saved(start, states[-1], now))
    return start, tuple(states)


def graphs(model: SystemModel, catalog: AssertionCatalog) -> tuple[SystemGraph, ...]:
    """The two graphs of an extracted model."""
    return (
        RecordGraph.of_extracted(model, catalog),
        MemoryGraph(memory_record(model, catalog)),
    )


def places_of(model: SystemModel) -> list[tuple[str, str]]:
    """The element and the name of each attribute of text or of a control."""
    return [
        (element.id, name)
        for element in model.elements()
        for name, value in element
        if isinstance(value, str | ElementControl)
    ]


def attributes_of(graph: SystemGraph, model: SystemModel) -> list[AttributeValue]:
    """Each attribute of :func:`places_of`, with its projection."""
    return [graph.attribute(*place) for place in places_of(model)]


def dumped(rows: Iterable[Assertion]) -> Counter[str]:
    return Counter(row.model_dump_json() for row in rows)


def folded(value: object) -> str:
    """``value`` as a text that is equal for two spellings of one value."""
    return " ".join(repr(value).casefold().split())


def issues_of(record: AssertionRecord) -> set[str]:
    return {folded(issue) for issue in record.issues}


def read(graph: SystemGraph, model: SystemModel) -> dict[str, object]:
    """What ``graph`` gives about each row and each attribute, with no order
    and with one text for the spellings of one value.

    The order of the rows decides the spelling alone. A conflict takes the text
    of the first row (ADR 0180, section 5), and so does a projected value. An
    answer to a place takes the scope as the first row there spells it. So a
    qualified ``unknown`` counts each of its texts once. A text that the code
    cut at its limit does not count.
    """
    rows = graph.observations()
    return {
        "observations": Counter(map(folded, rows)),
        "states": {
            (row.subject, row.predicate, row.scope_key): graph.facts(
                row.subject, row.predicate, scope=row.scope
            ).state
            for row in rows
        },
        "conflicts": {
            (
                found.kind,
                found.subject,
                found.predicate,
                found.scope_key,
                frozenset(map(folded, found.values)),
                frozenset(found.observations),
            )
            for found in graph.conflicts()
        },
        "attributes": [
            (
                found.element_id,
                found.attribute,
                found.value.endswith("…")
                or frozenset(map(folded, re.split("[:;] ", found.value))),
                folded(found.extracted),
                folded(found.projection),
            )
            for found in attributes_of(graph, model)
        ],
        "contradicted": graph.contradicted(),
        "held open": graph.held_open_attributes(),
        "evidence": {ref: folded(ground) for ref, ground in graph.evidence().items()},
    }


@pytest.mark.parametrize("seed", SEEDS)
def test_the_order_of_the_rows_changes_no_result(seed):
    """The Sources alone, and then the Sources with the answers of a job."""
    start, (*_, last) = history(seed)

    def results(rows: list[Assertion]) -> list[dict[str, object]]:
        given = replace(start, catalog=_catalog(rows))
        first = unanswered(given)
        found: list[dict[str, object]] = []
        for state in (first, saved(given, first, last.answers)):
            record = state.record
            found.append(
                {
                    "live": Counter(map(folded, record.catalog.entries)),
                    "superseded": Counter(map(folded, record.catalog.superseded)),
                    "issues": issues_of(record),
                    "quarantined": Counter(map(folded, record.quarantined)),
                    "graphs": [
                        read(graph, state.model)
                        for graph in graphs(state.model, record.catalog)
                    ],
                }
            )
        return found

    rows = start.catalog.entries
    shuffled = random.Random(seed).sample(rows, len(rows))
    assert results(shuffled) == results(rows)


def sets_of(state: Saved) -> dict[str, object]:
    """The live, the superseded, the settled and the quarantined rows of
    ``state``, and its issues.

    An answer to a place spells the scope as the first row there, so the order
    of the rows decides that text, and one text stands for the spellings.
    """
    record, memory = (
        Counter(folded(row) for row in graph.observations() if row.settled)
        for graph in graphs(state.model, state.catalog)
    )
    return {
        "live": Counter(map(folded, state.catalog.entries)),
        "superseded": Counter(map(folded, state.catalog.superseded)),
        "settled": record,
        "settled in memory": memory,
        "quarantined": Counter(map(folded, state.record.quarantined)),
        "issues": issues_of(state.record),
    }


@pytest.mark.parametrize("seed", SEEDS)
def test_only_the_answers_in_force_decide_the_rows(seed):
    """A state is the state of one save of its answers over the Sources. So a
    second equal save changes none of the sets. A return to the first answers
    gives the state of the first save."""
    start, (first, *states) = history(seed)

    for state in states:
        direct = saved(start, first, state.answers)
        assert sets_of(state) == sets_of(direct)
        assert sets_of(saved(start, state, state.answers)) == sets_of(state)


@pytest.mark.parametrize("seed", CATALOG_SEEDS)
def test_a_follow_up_gives_the_state_of_one_save_of_its_answers(seed):
    """The rows are those of one save over the Sources, and so is each
    attribute, whether or not the follow-up changes an answer. Where the
    projection of the last run writes nothing, the attribute keeps the value
    of the earlier run (ADR 0180, section 6). The notes hold the same answers
    in another order, so the test does not compare them."""
    rng = random.Random(seed)
    start = generated(rng)
    before = unanswered(start)
    first = saved(start, before, admitted(start.model, before, _asked(rng, before)))

    for given in ((), _asked(rng, before, first.answers)):
        state = followed(first, given)
        direct = saved(start, before, state.answers)
        assert rows_of(state) == rows_of(direct)
        for one, other in zip(
            graphs(state.model, state.catalog),
            graphs(direct.model, direct.catalog),
            strict=True,
        ):
            for found, wanted in zip(
                attributes_of(one, start.model),
                attributes_of(other, start.model),
                strict=True,
            ):
                held = found.projection
                kept = held is not None and held.status in {"held-back", "rejected"}
                kept = kept or found.attribute == "notes"
                assert folded(found.extracted) == folded(wanted.extracted)
                assert kept or folded(found.value) == folded(wanted.value)


def rows_of(state: Saved) -> dict[str, object]:
    """:func:`sets_of` without the issues, which also read the attributes that
    the state starts from."""
    return {name: rows for name, rows in sets_of(state).items() if name != "issues"}


@pytest.mark.parametrize("seed", SEEDS)
def test_each_row_is_kept_once_and_each_answer_is_in_force(seed):
    """The gate removes each row with a fault and no other row
    (:func:`at_fault`). Each other row is live or superseded, with its text."""
    start, states = history(seed)
    rows = start.catalog.entries

    for state in states:
        live = [row for row in state.catalog.entries if row.origin != "answer"]
        kept = [*live, *state.catalog.superseded]
        lost = [row for row in rows if at_fault(row, rows)]
        assert dumped([*kept, *lost]) == dumped(rows)
        assert Counter(map(assertion_id, lost)) == Counter(
            row.identity for row in state.record.quarantined
        )
        assert_in_force(state)


def at_fault(row: Assertion, rows: Sequence[Assertion]) -> bool:
    """Whether the gate refuses ``row`` among ``rows``.

    A quote of another text is a fault, and so is another row of the origin
    with the same assertion ID: the gate removes all of those. A premise needs
    a row with no fault that does not rest on ``row`` (ADR 0180, section 2).
    """
    return _bad_alone(row, rows) or not _rests(row, rows, {assertion_id(row)})


def _bad_alone(row: Assertion, rows: Sequence[Assertion]) -> bool:
    """Whether ``row`` has a fault, whatever its premises are."""
    named = (assertion_id(row), row.origin)
    sharing = [other for other in rows if (assertion_id(other), other.origin) == named]
    return len(sharing) > 1 or any(
        span.digest != text_digest(NOTES_TEXT) for span in row.support
    )


def _rests(row: Assertion, rows: Sequence[Assertion], path: set[str]) -> bool:
    """Whether each premise of ``row`` names a row with no fault, whose own
    premises do the same and lead back to no assertion ID of ``path``."""
    return all(
        premise not in path
        and any(
            assertion_id(other) == premise
            and not _bad_alone(other, rows)
            and _rests(other, rows, path | {premise})
            for other in rows
        )
        for premise in row.premises
    )


def assert_in_force(state: Saved) -> None:
    """Assert that each known answer of ``state`` gives its fact.

    An answer to a place behind an answered attribute writes its row, or an
    issue names the place where the two cannot both hold
    (:func:`~katra.fact_writes.fact_rows`). The answer to a part of a Question
    Kind fills only an open fact (ADR 0125).
    """
    written = {
        (place_identity(row), row.value)
        for row in state.catalog.entries
        if row.origin == "answer"
    }
    unplaced = [i for i in state.record.issues if i.code == "unmatched-answer"]
    settled = {
        (answer.key[0], answer.key[1])
        for answer in state.answers
        if answer.kind == "attribute" and answer.known
    }
    for answer in state.answers:
        element_id, attribute, place, *_ = answer.key
        if answer.kind == "attribute" and answer.known:
            held = state.model.attribute_value(element_id, attribute)
            assert held_text(held) == answer.value
        if answer.kind == "assertion" and answer.known:
            named = [issue for issue in unplaced if repr(place) in issue.message]
            parts = read_assertion_id(place)
            assert parts is not None
            reached = projected_attribute(parts.predicate, parts.subject)
            behind = parts.scope == "any" and (parts.subject, reached) in settled
            assert behind or not named
            assert bool(named) != ((place, answer.value) in written)
        if answer.kind == "question":
            assert_parts_in_force(state, answer)


def assert_parts_in_force(state: Saved, answer: FactAnswer) -> None:
    """Assert that ``answer`` to ``reachability`` gives each part. Another
    answer and a row of a Source come before the part ``internet``, and no
    generated row is about the other part."""
    assert answer.facets is not None
    rows = [
        row
        for row in state.catalog.entries
        if row.subject == WEB_APP and not row.scope and states_value(row)
    ]
    written = {row.predicate: row.value for row in rows if row.origin == "answer"}
    assert written["reachability-named-callers"] == answer.facets["named-callers"]
    exposure = ("internet-exposure", WEB_APP, "any")
    decided = (
        state.model.attribute_value(WEB_APP, "exposure") != UNKNOWN
        or any(
            row.predicate == "internet-exposure" and row.origin != "answer"
            for row in rows
        )
        or any(
            other.known and (read_assertion_id(other.key[2]) or ())[:3] == exposure
            for other in state.answers
        )
    )
    said = {"yes": "internet-facing", "no": "internal"}[answer.facets["internet"]]
    assert decided or written["internet-exposure"] == said


@pytest.mark.parametrize("seed", SEEDS)
def test_a_save_changes_no_observation_of_another_scope(seed):
    """An answer to an attribute or to a Question Kind has no scope, and an
    answer to a place has the scope of the place. A conflict of another scope
    stays open too."""
    rng = random.Random(seed)
    start = generated(rng)
    before = unanswered(start)
    after = saved(start, before, admitted(start.model, before, _asked(rng, before)))
    touched = {
        read_assertion_id(answer.key[2]).scope if answer.kind == "assertion" else "any"
        for answer in after.answers
    }

    for first, second in zip(
        graphs(before.model, before.catalog),
        graphs(after.model, after.catalog),
        strict=True,
    ):
        assert outside(first, touched) == outside(second, touched)


@pytest.mark.parametrize("seed", CATALOG_SEEDS)
def test_a_new_row_changes_no_observation_of_another_scope(seed):
    rng = random.Random(seed)
    start = generated(rng)
    place = rng.choice([(row.subject, row.predicate) for row in start.catalog.entries])
    row = _row(rng, place, 19, start.catalog.entries)
    if rng.random() < 0.5:
        row = spoken(row)
    wider = _catalog([*start.catalog.entries, row])
    touched = {identity_parts(row).scope}

    for first, second in zip(
        graphs(start.model, start.catalog), graphs(start.model, wider), strict=True
    ):
        assert outside(first, touched) == outside(second, touched)


def spoken(row: Assertion) -> Assertion:
    """``row`` as an answer of the submitter."""
    quote = support_span("Said.", ANSWERS_LABEL, "Said.")
    return row.model_copy(update={"origin": "answer", "support": [quote]})


def outside(graph: SystemGraph, scopes: set[str]) -> list[Counter[str]]:
    """Each observation and each conflict of ``graph`` at no scope of
    ``scopes``, with its settle marks."""
    return [
        Counter(repr(found) for found in given if found.scope_key not in scopes)
        for given in (graph.observations(), graph.conflicts())
    ]


#: Each rule that joins a presented credential with a fact of the credential,
#: and the predicate and the value of each such fact.
CREDENTIAL_RULES = {
    "spoofing-standing-credential": {
        ("credential-rotation", "not-rotated"),
        ("credential-expiry", "does-not-expire"),
        ("credential-revocation", ABSENT),
    },
    "repudiation-shared-credential": {("credential-sharing", "shared")},
}
SECOND_FACTOR_RULE = "spoofing-second-factor-stated-absent"
JOIN_RULES = (*CREDENTIAL_RULES, SECOND_FACTOR_RULE)

#: The facts that the rules of :data:`JOIN_RULES` join, and one that disagrees
#: with a fact of the credential.
JOINED = (
    (LOGIN, "credential-presented", TOKEN),
    (CLERK, "credential-presented", TOKEN),
    (CLERK, "represented-by", CUSTOMER),
    (LOGIN, "mfa-requirement", ABSENT),
    (CLERK, "mfa-requirement", ABSENT),
    (TOKEN, "credential-rotation", "rotated"),
    *(
        (TOKEN, predicate, value)
        for facts in CREDENTIAL_RULES.values()
        for predicate, value in sorted(facts)
    ),
)
#: Short names, so that a Candidate has room for most facts. A catalog names three
#: known environments, or two of them and another one.
ENVIRONMENTS = (("test", "staging", "production"), ("test", "staging", "eu-1"))


@cache
def joined_catalog(seed: int) -> AssertionCatalog:
    """Ten facts of :data:`JOINED`, each in at most two environments, and some
    about one resource."""
    rng = random.Random(seed)
    resources = [(), (), ("x",), ("y",)]
    environments = ENVIRONMENTS[seed % 2]
    return _catalog(
        Assertion(
            subject=subject,
            predicate=predicate,
            value=value,
            scope=[
                Qualifier(kind="environment", value=name)
                for name in rng.sample(environments, rng.choice([0, 1, 2, 2, 2]))
            ]
            + [
                Qualifier(kind="resource", value=name) for name in rng.choice(resources)
            ],
            basis="stated",
            origin="assertion-pass",
        )
        for subject, predicate, value in rng.choices(JOINED, k=10)
    )


def join_leads(graph: SystemGraph) -> dict[tuple[str, str], Candidate]:
    """The lead of each rule of :data:`JOIN_RULES` on each flow."""
    return {
        (candidate.rule_id, candidate.element_ids[0]): candidate
        for found in generate_candidates(graph, STRIDE.lanes, STRIDE.rules).values()
        for candidate in found.candidates
        if candidate.rule_id in JOIN_RULES
    }


def whole(texts: Iterable[object]) -> tuple[set[str], bool]:
    """Each fact in ``texts``, and whether none is cut."""
    found = {fact for text in texts for fact in str(text).split("; ")}
    kept = {fact for fact in found if not fact.endswith("…")}
    return kept, kept == found


@pytest.mark.parametrize("seed", CATALOG_SEEDS)
def test_a_lead_shows_what_the_scopes_of_its_facts_settle(seed):
    """ADR 0034: the facts of a lead are those of its compatible chains, and
    its open comparisons hold each fact of its other chains. The test walks
    each whole chain."""
    for graph in graphs(valid_model(), joined_catalog(seed)):
        leads = join_leads(graph)
        for rule_id, flow in product(JOIN_RULES, graph_flows(graph)):
            states = defaultdict(set)
            for chain in chains(graph, rule_id, flow):
                states[chain_state(chain)[0]] |= set(chain)
            compatible, open_facts = states["compatible"], states["indeterminate"]
            lead = leads.get((rule_id, flow.id))
            if lead is None:
                assert not compatible | open_facts
                continue
            assert lead.scope_evidence == (
                "mixed"
                if compatible and open_facts
                else "full"
                if compatible
                else "conditional"
            )
            shown, all_shown = whole(
                lead.facts[name]
                for name in (
                    "identified",
                    "presented",
                    "stated",
                    "second_factor_stated",
                )
                if name in lead.facts
            )
            expected = {fact_text(row) for row in compatible}
            assert shown == expected if all_shown else shown <= expected
            if lead.scope_open is None:
                continue
            shown, all_shown = whole(
                text for each in lead.scope_open.comparisons for text in each.facts
            )
            named = [
                {f"{fact_text(row)} ({row.basis}, {row.origin})" for row in rows}
                for rows in (open_facts, compatible | open_facts)
            ]
            assert shown <= named[1]
            if all_shown and not lead.scope_open.left_out:
                assert named[0] <= shown


@pytest.mark.parametrize("seed", CATALOG_SEEDS)
def test_the_order_of_the_rows_changes_no_lead(seed):
    """Each lead of each package has the same text in each order."""
    start = joined_catalog(seed)
    rows = random.Random(seed).sample(start.entries, len(start.entries))
    for first, second in zip(
        graphs(valid_model(), start), graphs(valid_model(), _catalog(rows)), strict=True
    ):
        for package in PACKAGES.values():
            assert generate_candidates(
                first, package.lanes, package.rules
            ) == generate_candidates(second, package.lanes, package.rules)


def test_the_order_of_the_rows_changes_no_cut_text():
    """A lead whose facts and open comparisons do not fit shows the same part
    of them in each order of the rows."""
    rows = [
        Assertion(
            subject=subject,
            predicate=predicate,
            value=value,
            scope=[Qualifier(kind="resource", value=f"site {at}")],
            basis="stated",
            origin="assertion-pass",
        )
        for at in range(40)
        for subject, predicate, value in (
            (LOGIN, "credential-presented", (TOKEN, KEY)[at % 2]),
            ((TOKEN, KEY)[at % 2], "credential-rotation", "not-rotated"),
        )
    ]
    for one, other in zip(
        graphs(valid_model(), _catalog(rows)),
        graphs(valid_model(), _catalog(reversed(rows))),
        strict=True,
    ):
        assert join_leads(one) == join_leads(other)
        (lead,) = join_leads(one).values()
        assert str(lead.facts["presented"]).endswith("…")
        assert str(lead.facts["stated"]).endswith("…")
        assert lead.scope_open is not None


def test_the_order_of_the_principals_changes_no_lead():
    """Each of two principals of one element gives a join with an open
    comparison."""
    guest = Subject(id="principal:guest", type="principal", label="guest")
    rows = [
        Assertion(
            subject=subject,
            predicate=predicate,
            value=value,
            scope=[Qualifier(kind="resource", value=subject)] if scoped else [],
            basis="stated",
            origin="assertion-pass",
        )
        for subject, predicate, value, scoped in (
            (CLERK, "represented-by", CUSTOMER, True),
            (guest.id, "represented-by", CUSTOMER, True),
            (CLERK, "credential-presented", TOKEN, False),
            (guest.id, "credential-presented", TOKEN, False),
            (TOKEN, "credential-rotation", "not-rotated", False),
        )
    ]
    subjects = _subjects(CREDENTIAL, PRINCIPAL, guest)
    start, other = (
        AssertionCatalog(subjects=order, entries=rows)
        for order in (subjects, subjects[::-1])
    )
    for one, two in zip(
        graphs(valid_model(), start), graphs(valid_model(), other), strict=True
    ):
        assert join_leads(one) == join_leads(two)
        (lead,) = join_leads(one).values()
        assert lead.scope_open is not None
        assert len(lead.scope_open.comparisons) == 2


def test_the_seeds_hold_each_kind_of_chain():
    """Each rule gets a chain of each state and a lead of each evidence. One
    chain joins in each pair of its facts, and not as a whole."""
    kinds: set[object] = set()
    for seed in CATALOG_SEEDS:
        graph = RecordGraph.of_extracted(valid_model(), joined_catalog(seed))
        kinds |= {
            (rule_id, lead.scope_evidence)
            for (rule_id, _), lead in join_leads(graph).items()
        }
        for rule_id, flow in product(JOIN_RULES, graph_flows(graph)):
            for chain in chains(graph, rule_id, flow):
                state, _ = chain_state(chain)
                kinds.add((rule_id, state))
                pairs = [chain_state(pair)[0] for pair in combinations(chain, 2)]
                if state == "incompatible" and state not in pairs:
                    kinds.add("only in pairs")

    wanted = (*get_args(ChainState), *get_args(ScopeEvidence))
    assert kinds == {*product(JOIN_RULES, wanted), "only in pairs"}


def chains(
    graph: SystemGraph, rule_id: str, flow: GraphFlow
) -> Iterator[tuple[graph_api.Observation, ...]]:
    """Each chain of settled facts that ``rule_id`` can join for ``flow``, in
    any environment."""
    held = defaultdict(list)
    for row in graph.observations():
        if row.settled:
            held[row.predicate].append(row)
    named = [row for row in held["represented-by"] if row.value == flow.source]
    if rule_id == SECOND_FACTOR_RULE:
        ends: list[tuple[graph_api.Observation, ...]] = [
            (row,) for row in held["mfa-requirement"] if row.value == ABSENT
        ]
    else:
        ends = [
            (presented, weak)
            for predicate, value in CREDENTIAL_RULES[rule_id]
            for presented, weak in product(
                held["credential-presented"], held[predicate]
            )
            if weak.value == value and weak.subject == presented.value
        ]
    for end in ends:
        if end[0].subject == flow.id:
            yield end
        yield from ((row, *end) for row in named if row.subject == end[0].subject)


def stated_parts(row: Assertion) -> tuple[object, ...]:
    """What makes two rows one assertion: the subject, the predicate, the set
    of qualifiers and the value. Case and spacing of free text do not count."""
    scope = frozenset((each.kind, folded(each.value)) for each in row.scope)
    return row.subject, row.predicate, scope, folded(row.value)


@pytest.mark.parametrize("seed", CATALOG_SEEDS)
def test_the_assertion_id_decides_whether_two_rows_disagree(seed):
    rng = random.Random(seed)
    start = generated(rng)

    for first, second in combinations_with_replacement(start.catalog.entries, 2):
        same = assertion_id(first) == assertion_id(second)
        assert same == (stated_parts(first) == stated_parts(second))
        assert disagree(first, second) == disagree(second, first)
        assert not (same and disagree(first, second))
        turned = second.model_copy(update={"scope": second.scope[::-1]})
        assert assertion_id(turned) == assertion_id(second)


@pytest.mark.parametrize("seed", CATALOG_SEEDS)
def test_an_answer_settles_each_row_that_it_does_not_disagree_with(seed):
    """ADR 0163. An answer that repeats a value in another spelling settles
    each row of that assertion ID. An answer with a scope decides nothing, so a
    row that disagrees with it leaves the place disputed, and a place with no
    such row stays settled."""
    rng = random.Random(seed)
    start = generated(rng)
    rows = start.catalog.entries

    for row in filter(states_value, rows):
        said = _respelled(rng, row.predicate, row.value)
        answer = spoken(row.model_copy(update={"value": said}))
        at_place = [
            index
            for index, held in enumerate(rows)
            if states_value(held) and place_identity(held) == place_identity(answer)
        ]
        opposed = {index for index in at_place if disagree(rows[index], answer)}
        contested = any(disagree(held, answer) for held in rows)
        for graph in graphs(start.model, _catalog([*rows, answer])):
            found = graph.observations()
            for index in at_place:
                marks = (found[index].settled, found[index].disputed)
                if answer.scope:
                    assert marks == (not contested, contested)
                else:
                    assert marks == (index not in opposed, False)


@pytest.mark.parametrize("seed", SEEDS)
def test_an_attribute_answer_writes_only_an_equivalent_row(seed):
    """ADR 0180, sections 4 and 5. The predicate fact of the pair then gives
    the answer. A scoped row states a narrower fact, so it stays."""
    rng = random.Random(seed)
    start = generated(rng)
    before = unanswered(start)
    given = [
        attribute_answer(place, rng.choice(values))
        for place, values in ATTRIBUTE_ANSWERS.items()
    ]
    state = saved(start, before, admitted(start.model, before, given))
    expected = {
        (answer.key[0], predicate): answer.value
        for answer in state.answers
        for attribute, predicate in EQUIVALENT_FACTS
        if answer.known and answer.key[1] == attribute
    }

    written = [row for row in state.catalog.entries if row.origin == "answer"]

    assert {(row.subject, row.predicate): row.value for row in written} == expected
    assert len(written) == len(expected)
    for first, graph in zip(
        graphs(before.model, before.catalog),
        graphs(state.model, state.catalog),
        strict=True,
    ):
        assert outside(first, {"any"}) == outside(graph, {"any"})
        for (subject, predicate), value in expected.items():
            settled = graph.facts(subject, predicate, scope=()).settled
            assert {row.value for row in settled} == {value}


@pytest.mark.parametrize("seed", CATALOG_SEEDS)
def test_the_two_graphs_give_one_outcome_for_each_projection(seed):
    """The second implementation reads the specification, and not the code of
    the projections. A reviewed row of ``unknown`` supports no value, so it
    changes no outcome."""
    state = unanswered(generated(random.Random(seed)))
    model, rows = state.model, state.catalog.entries
    reviewed = {
        "value": UNKNOWN,
        "reason": "silent",
        "assessment": "supported",
        "assessor": "a reviewer",
    }
    wider = [*rows, *(row.model_copy(update=reviewed) for row in rows)]

    record, memory = graphs(model, state.catalog)

    assert attributes_of(record, model) == attributes_of(memory, model)
    for graph in graphs(model, _catalog(wider)):
        assert outcomes_of(graph, model) == outcomes_of(record, model)


def outcomes_of(graph: SystemGraph, model: SystemModel) -> list[object]:
    """The value of each attribute, and what happened to its projection."""
    return [
        (
            found.value,
            found.projection
            and (
                found.projection.value,
                found.projection.reason,
                found.projection.status,
            ),
        )
        for found in attributes_of(graph, model)
    ]


def job_of(seed: int) -> tuple[Generated, AssertionRecord, list[FactAnswer]]:
    """What the Sources of ``seed`` give, the record of its pause, and the
    answers that its run writes."""
    rng = random.Random(seed)
    start = generated(rng)
    before = unanswered(start)
    answers = admitted(start.model, before, _asked(rng, before))
    return start, before.record, answers


def test_the_seeds_of_the_jobs_give_each_status_of_a_projection():
    """So the property below compares each status and the codes of the gate."""
    found = set()
    for seed in JOB_SEEDS:
        start, record, answers = job_of(seed)
        after = saved(start, Saved((), start.model, record), answers)
        graph = RecordGraph.of_extracted(after.model, after.catalog)
        found |= {outcome.status for outcome in graph.projection_outcomes()}

    assert found == set(get_args(ProjectionStatus))


@pytest.mark.parametrize("seed", JOB_SEEDS)
def test_a_stored_report_gives_each_attribute_of_the_job(seed):
    """The value, the extracted value and the outcome of each projection of a
    stored Report are those of the graph of the extracted model, and a
    follow-up keeps the value that extraction wrote."""
    start, held_record, answers = job_of(seed)
    sources = [Source(kind="description", label=NOTES, text=NOTES_TEXT)]
    paused = Checkpoint(system_model=start.model, assertions=held_record)

    report = stored(resume(paused, answers, given=sources))

    record = report.assertions
    model = answered_model(start.model, answers)
    expected = [
        attributes_of(graph, start.model) for graph in graphs(model, record.catalog)
    ]
    projected = MemoryGraph.of_projected(
        report.system_model, record.catalog, record.projections
    )
    assert expected == [
        attributes_of(report.graph(), start.model),
        attributes_of(projected, start.model),
    ]
    later = resume(
        Checkpoint.of_report(report),
        [attribute_answer((WEB_APP, "technology"), "Go")],
        earlier=answers,
        given=sources,
    )
    extracted = [
        held_text(start.model.attribute_value(*place))
        for place in places_of(start.model)
    ]
    for held in (report, later):
        found = attributes_of(held.graph(), start.model)
        assert [each.extracted for each in found] == extracted
