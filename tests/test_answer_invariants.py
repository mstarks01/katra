"""An attribute answer is the effective fact for every reader, whatever the catalog
held.

The catalog must not write over an answer that the model takes in
``prepare`` (#1289, Q1). A test of one function at a time cannot see that
defect. So this module drives the real resume graph from ``prepare`` once
for each shape a catalog can hold about one attribute, and asks every reader
the same question: the report's model, its catalog, and the view that
:func:`~katra.evidence.prepared_view` gives a later reader of them.

**The table is keyed by** :data:`~katra.assertions.PROJECTION_EFFECT`.
A projection reason added tomorrow has no row here, and the completeness test
fails until one is written.
"""

from __future__ import annotations

import pytest

from katra.analysis import held_text
from katra.assertions import (
    ABSENT,
    PROJECTION_EFFECT,
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Qualifier,
    Subject,
    assertion_id,
    attribute_answer_supersedes,
    project,
    projected_attribute,
    support_span,
    writes_an_answer,
)
from katra.early_questions import early_questions
from katra.evidence import prepared_view
from katra.fact_answers import FactAnswer
from katra.graph_api import RecordGraph
from katra.jobs import Checkpoint
from katra.links import check_answers
from katra.open_facts import open_attribute
from katra.sources import Source
from tests.factories import DESCRIPTION_TEXT, valid_model, write_text
from tests.test_early_questions import prior_of
from tests.test_questions import resume

FLOW = valid_model().data_flows[0].id
CREDENTIAL = "credential:session-cookie"
FACTS = Source(
    kind="description",
    label="Flow facts",
    text=(
        "TLS protects the order flow. The order flow is not encrypted."
        " We are not sure how the order flow is protected."
        " Shoppers sign in with a password and present a session cookie."
    ),
)
SOURCES = [Source.description(DESCRIPTION_TEXT), FACTS]


def row(predicate: str, value: str, quote: str | None, **overrides) -> Assertion:
    """One row about the flow, quoting ``quote`` from :data:`FACTS`."""
    support = [] if quote is None else [support_span(quote, FACTS.label, FACTS.text)]
    fields = {
        "subject": FLOW,
        "predicate": predicate,
        "value": value,
        "basis": "stated",
        "origin": "assertion-pass",
        "support": support,
    }
    return Assertion(**{**fields, **overrides})


def tls(**overrides) -> Assertion:
    return row(
        "transport-encryption", "TLS", "TLS protects the order flow", **overrides
    )


def mechanism(value: str) -> Assertion:
    return row("authentication-mechanism", value, "Shoppers sign in with a password")


def credential() -> Assertion:
    return row("credential-presented", CREDENTIAL, "present a session cookie")


#: Each projection reason, as the rows that make it, and the attribute they reach.
SHAPES: dict[str, tuple[str, list[Assertion]]] = {
    "stated": ("encryption_in_transit", [tls()]),
    "absent": (
        "encryption_in_transit",
        [
            row(
                "transport-encryption",
                ABSENT,
                "The order flow is not encrypted",
            )
        ],
    ),
    "unknown": (
        "encryption_in_transit",
        [row("transport-encryption", UNKNOWN, None, reason="silent")],
    ),
    "hedged": (
        "encryption_in_transit",
        [
            row(
                "transport-encryption",
                UNKNOWN,
                "We are not sure how the order flow is protected",
                reason="hedged",
            )
        ],
    ),
    "scoped": (
        "encryption_in_transit",
        [tls(scope=[Qualifier(kind="environment", value="staging")])],
    ),
    "several-values": (
        "encryption_in_transit",
        [
            tls(),
            row("transport-encryption", ABSENT, "The order flow is not encrypted"),
        ],
    ),
    "several-predicates": (
        "authentication",
        [
            mechanism("a password"),
            row("credential-presented", ABSENT, "present a session cookie"),
        ],
    ),
    "cross-conflict": ("authentication", [mechanism(ABSENT), credential()]),
    "compatible": ("authentication", [mechanism("a password"), credential()]),
    "unsupported": (
        "encryption_in_transit",
        [tls(assessment="unsupported", assessor="audit")],
    ),
}

#: Each answer an attribute can take: a value, the opposite, and a revision.
ANSWERS = {
    "encryption_in_transit": ("TLS 1.3", "none"),
    "authentication": ("mutual TLS", "none"),
}


def checkpoint(rows: list[Assertion]) -> Checkpoint:
    catalog = AssertionCatalog(
        subjects=[
            Subject(id=FLOW, type="interaction", label="place order"),
            Subject(id=CREDENTIAL, type="credential", label="session cookie"),
        ],
        entries=rows,
    )
    model = valid_model()
    for attribute in ANSWERS:
        write_text(model.data_flows[0], attribute, UNKNOWN)
    return Checkpoint(
        system_model=model,
        assertions=AssertionRecord(proposed=len(rows), catalog=catalog),
    )


def answer(attribute: str, value: str) -> FactAnswer:
    return FactAnswer(key=(FLOW, attribute, "", "", "", ""), value=value)


def reaching(report, attribute: str, *, superseded: bool = False) -> list[Assertion]:
    """The entries, or the superseded rows, that reach the attribute."""
    catalog = report.assertions.catalog
    return [
        entry
        for entry in (catalog.superseded if superseded else catalog.entries)
        if entry.subject == FLOW
        and projected_attribute(entry.predicate, entry.subject) == attribute
    ]


def settled_by_the_answer(
    report, attribute: str, rows: list[Assertion], value: str
) -> None:
    """Each row of a Source still reaches the attribute. The answer
    supersedes the unscoped rows that the rule of an attribute answer names,
    and no other row, and its own row is unscoped."""
    reached = reaching(report, attribute)
    gone = reaching(report, attribute, superseded=True)
    subjects = {subject.id: subject for subject in report.assertions.catalog.subjects}
    sources = [entry for entry in reached if not writes_an_answer(entry)]
    assert sorted(map(assertion_id, [*sources, *gone])) == sorted(
        map(assertion_id, rows)
    )
    for entry in [*sources, *gone]:
        assert (entry in gone) == attribute_answer_supersedes(
            entry, (FLOW, attribute), value, subjects
        )
    assert not any(entry.scope for entry in reached if writes_an_answer(entry))


def effective(report, attribute: str) -> str:
    """What every reader of the report sees for the attribute."""
    model = report.system_model
    prepared, _, _ = prepared_view(model, report.assertions.catalog)
    held = getattr(model.data_flows[0], attribute)
    again = getattr(prepared.data_flows[0], attribute)
    assert held == again, "the report's model and a later reader's view disagree"
    return held_text(held)


def test_every_projection_reason_has_a_shape():
    assert set(SHAPES) == set(PROJECTION_EFFECT)


@pytest.mark.parametrize("reason", sorted(SHAPES))
def test_each_shape_projects_its_reason_without_an_answer(reason):
    """A positive check: the fixture holds the shape it is named after."""
    attribute, rows = SHAPES[reason]
    report = resume(checkpoint(rows), given=SOURCES)

    reasons = {
        p.reason
        for p in project(report.assertions.catalog)
        if (p.element_id, p.attribute) == (FLOW, attribute)
    }
    assert reason in reasons


@pytest.mark.parametrize("value_index", [0, 1], ids=["value", "opposite"])
@pytest.mark.parametrize("reason", sorted(SHAPES))
def test_an_answer_is_the_fact_every_reader_sees(reason, value_index):
    attribute, rows = SHAPES[reason]
    given = answer(attribute, ANSWERS[attribute][value_index])

    report = resume(checkpoint(rows), [given], given=SOURCES)

    assert effective(report, attribute) == given.value
    settled_by_the_answer(report, attribute, rows, given.value)
    assert "superseded-without-answer" not in {
        issue.code for issue in report.assertions.issues
    }


def test_an_answer_keeps_a_scoped_fact_beside_it():
    """Staging-only TLS was removed by an answer about the flow as a whole
    (#1289, F5). The answer settles the attribute, and the staging row stays."""
    staging = tls(scope=[Qualifier(kind="environment", value="staging")])

    report = resume(
        checkpoint([staging]), [answer("encryption_in_transit", "none")], given=SOURCES
    )

    assert effective(report, "encryption_in_transit") == "none"
    assert staging in report.assertions.catalog.entries
    (written,) = [
        entry
        for entry in reaching(report, "encryption_in_transit")
        if writes_an_answer(entry)
    ]
    assert (written.origin, written.scope) == ("answer", [])
    assert report.assertions.catalog.superseded == []


@pytest.mark.parametrize("reason", sorted(SHAPES))
def test_the_answer_holds_in_a_later_run_and_a_revision_replaces_it(reason):
    attribute, rows = SHAPES[reason]
    first_value, second_value = ANSWERS[attribute]
    first = answer(attribute, first_value)
    report = resume(checkpoint(rows), [first], given=SOURCES)
    parent = Checkpoint(system_model=report.system_model, assertions=report.assertions)

    kept = resume(parent, earlier=[first], given=SOURCES)
    revised = resume(parent, [answer(attribute, second_value)], [first], SOURCES)

    assert effective(kept, attribute) == first_value
    assert effective(revised, attribute) == second_value
    for later, value in ((kept, first_value), (revised, second_value)):
        settled_by_the_answer(later, attribute, rows, value)
        codes = {issue.code for issue in later.assertions.issues}
        assert "superseded-without-answer" not in codes


@pytest.mark.parametrize("reason", sorted(SHAPES))
def test_i_do_not_know_changes_nothing_the_catalog_says(reason):
    attribute, rows = SHAPES[reason]
    silent = resume(checkpoint(rows), given=SOURCES)

    report = resume(checkpoint(rows), [answer(attribute, UNKNOWN)], given=SOURCES)

    assert effective(report, attribute) == effective(silent, attribute)
    assert reaching(report, attribute) == reaching(silent, attribute)
    assert report.assertions.catalog.superseded == []


# --- The pause reads the model the lanes will read ---------------------------
#
# A paused checkpoint holds the model before prepare projects the catalog, so
# the lists and the check read ``prepared_model``. Read before the projection,
# a fact the catalog states would look open, and an answer to it would
# supersede what the sources stated.

PRIOR = prior_of({"DataFlow": {attribute: 1.0 for attribute in ANSWERS}})


def early_keys(checkpoint):
    catalog = checkpoint.assertions.catalog
    return {
        question.key
        for question in early_questions(
            RecordGraph.of_extracted(checkpoint.system_model, catalog),
            {"stride": {}},
            PRIOR,
        )
    }


@pytest.mark.parametrize("reason", sorted(SHAPES))
def test_every_early_question_is_admitted(reason):
    """The early list and the answer check read one model, for every shape."""
    _, rows = SHAPES[reason]
    held = checkpoint(rows)
    catalog = held.assertions.catalog
    for question in early_questions(
        RecordGraph.of_extracted(held.system_model, catalog), {"stride": {}}, PRIOR
    ):
        attribute = question.key[1]
        value = (
            question.form.choices[0]
            if question.form.choices
            else ANSWERS.get(attribute, ("stated by the submitter",))[0]
        )
        answer = FactAnswer(key=question.key, value=value)
        check_answers(
            [],
            [answer],
            held.system_model,
            catalog,
            early_keys(held),
            earlier=(),
            asked_links=(),
            earlier_links=(),
            reopen=False,
        )


def lanes_read_open(held, attribute):
    """Whether the model the lanes will read leaves the attribute open.

    Read through ``prepared_view``, the reader ``prepare`` calls, and not
    through ``prepared_model``, so the expectation does not follow the code it
    checks.
    """
    catalog = held.assertions.catalog
    prepared, _, _ = prepared_view(held.system_model, catalog)
    graph = RecordGraph(held.system_model, catalog, prepared=prepared)
    return open_attribute(graph, FLOW, attribute)


@pytest.mark.parametrize("stated_by_extraction", [False, True])
@pytest.mark.parametrize("reason", sorted(SHAPES))
def test_the_pause_asks_exactly_what_the_lanes_read_open(reason, stated_by_extraction):
    """Asked and admitted where the lanes read the fact open; else neither.

    ADR 0041 holds an unchecked value back from an open attribute, so a
    ``stated`` row can leave the fact open to the lanes too.
    """
    attribute, rows = SHAPES[reason]
    held = checkpoint(rows)
    if stated_by_extraction:
        write_text(held.system_model.data_flows[0], attribute, "TLS 1.2")
    key = (FLOW, attribute, "", "", "", "")
    given = [answer(attribute, ANSWERS[attribute][0])]
    catalog = held.assertions.catalog

    if lanes_read_open(held, attribute):
        assert key in early_keys(held)
        check_answers(
            [],
            given,
            held.system_model,
            catalog,
            early_keys(held),
            earlier=(),
            asked_links=(),
            earlier_links=(),
            reopen=False,
        )
    else:
        assert key not in early_keys(held)
        with pytest.raises(ValueError, match="is stated"):
            check_answers(
                [],
                given,
                held.system_model,
                catalog,
                early_keys(held),
                earlier=(),
                asked_links=(),
                earlier_links=(),
                reopen=False,
            )


def test_the_pause_table_holds_both_outcomes():
    """A positive check: some shape settles the fact at the pause, and some opens it
    over a value extraction stated, so neither branch above is vacuous."""
    settles = set()
    opens = set()
    for reason, (attribute, rows) in SHAPES.items():
        held = checkpoint(rows)
        if not lanes_read_open(held, attribute):
            settles.add(reason)
        write_text(held.system_model.data_flows[0], attribute, "TLS 1.2")
        if lanes_read_open(held, attribute):
            opens.add(reason)

    assert "absent" in settles
    assert {"hedged", "scoped", "several-values"} <= opens
