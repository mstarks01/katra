"""The answers of another report of the assessment that a report did not read, and
what code can say of their order (#3182)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from katra.answer_sets import NO_ANSWERS, AnswerSet
from katra.fact_answers import FactAnswer, fact_label
from katra.frameworks import vocabulary
from katra.links import LinkAnswer
from katra.newer_answers import MarkedAnswer, ReportAnswers, newer_answers
from tests.test_linked_framework import (
    ADDED,
    FIRST,
    an_assessment,
    attribute_answers,
)

FACT = attribute_answers()[0]
#: Three values of one fact, and the answer that states none.
OLD, NEW, OTHER = (
    FactAnswer(key=FACT.key, value=value) for value in ("one", "two", "three")
)
UNSURE = FactAnswer(key=FACT.key, value="unknown")


@pytest.fixture(scope="module")
def reports():
    """The report of each framework, each with its graph."""
    found = {}
    for name in (FIRST, ADDED):
        _, job = an_assessment(name)
        found[name] = (job.report, job.report.graph())
    return found


def holds(*facts: FactAnswer) -> AnswerSet:
    return AnswerSet(facts=facts)


def first(read: AnswerSet, held: AnswerSet | None = None, *, followed: bool = False):
    """The answers of a report of the first analysis."""
    return ReportAnswers(
        adds=None,
        read=read,
        held=read if held is None else held,
        followed=followed,
        start=None,
    )


def added(start: AnswerSet | None, held: AnswerSet | None = None, name: str = ADDED):
    """The answers of a report of a Linked Job, which started from ``start``."""
    return replace(first(start or NO_ANSWERS, held or start), adds=name, start=start)


def marks(reports, mine: ReportAnswers, other: ReportAnswers) -> list[str]:
    report, graph = reports[FIRST if mine.adds is None else ADDED]
    found = newer_answers(report, graph, mine, other)
    assert {mark.question for mark in found} <= {fact_label(FACT.key, graph)}
    return [mark.order for mark in found]


@pytest.mark.parametrize("base", [NO_ANSWERS, holds(OLD)], ids=["open", "answered"])
def test_the_answer_that_one_analysis_changed_is_newer(reports, base):
    """The other report gets the mark, and the one that holds the change does
    not."""
    one, two = first(base, holds(NEW)), added(base)
    assert marks(reports, two, one) == ["newer"]
    assert marks(reports, one, two) == []
    one, two = first(base), added(base, holds(NEW))
    assert marks(reports, one, two) == ["newer"]
    assert marks(reports, two, one) == []


def test_two_changes_to_other_values_have_no_order(reports):
    """The store holds no time of an answer, so each report says that the other
    one holds another answer."""
    one, two = first(holds(OLD), holds(NEW)), added(holds(OLD), holds(OTHER))
    assert marks(reports, one, two) == marks(reports, two, one) == ["unknown"]


@pytest.mark.parametrize(
    ("mine", "theirs"),
    [(NEW, NEW), (UNSURE, UNSURE), (None, UNSURE)],
    ids=["same", "both-unsure", "unsure-tells-nothing"],
)
def test_the_same_information_gets_no_mark(reports, mine, theirs):
    held = NO_ANSWERS if mine is None else holds(mine)
    one, two = first(NO_ANSWERS, held), added(NO_ANSWERS, holds(theirs))
    assert marks(reports, one, two) == marks(reports, two, one) == []


def test_a_changed_note_gets_a_mark(reports):
    """A note is a part of the answer, and the analysis reads it."""
    noted = FactAnswer(key=FACT.key, value=OLD.value, detail="except on staging")
    assert marks(reports, added(holds(OLD)), first(holds(OLD), holds(noted))) == [
        "newer"
    ]


def test_a_report_with_a_follow_up_did_not_read_a_later_answer(reports):
    """The follow-up took the saved answers, so the report stands for what its run
    read. The Linked Job started later than that read."""
    mine = first(holds(OLD), holds(NEW), followed=True)
    follow_up = first(holds(NEW))
    assert marks(reports, mine, follow_up) == ["newer"]
    assert marks(reports, mine, added(holds(NEW))) == ["newer"]
    assert marks(reports, mine, added(holds(OLD))) == []


def test_a_deleted_start_gives_no_order(reports):
    """What the Linked Job read at its start is deleted with it."""
    one, two = first(holds(OLD)), added(None, holds(NEW))
    assert marks(reports, one, two) == marks(reports, two, one) == ["unknown"]


def test_two_linked_jobs_order_only_from_one_start(reports):
    """Each one starts from the answers of the first analysis. Where those differ,
    nothing shows which one is later."""
    mine = added(holds(OLD))
    assert marks(reports, mine, added(holds(OLD), holds(NEW), "other")) == ["newer"]
    assert marks(reports, mine, added(holds(NEW), holds(OTHER), "other")) == ["unknown"]
    assert marks(reports, mine, added(holds(NEW), None, "other")) == ["unknown"]


def orders(reports, name, theirs: AnswerSet) -> list[MarkedAnswer]:
    """The marks on the report of ``name`` for answers of a report that it did
    not read."""
    report, graph = reports[name]
    return list(newer_answers(report, graph, first(NO_ANSWERS), first(theirs)))


def test_an_answer_that_the_framework_does_not_read_gets_no_mark(reports):
    """Only one of the two packages reads a Capability."""
    readers = {name: vocabulary([name]).capabilities for name in (FIRST, ADDED)}
    key = min(readers[FIRST] - readers[ADDED])
    answer = FactAnswer(key=("", "", "", "", "", key), value="present")
    assert len(orders(reports, FIRST, holds(answer))) == 1
    assert orders(reports, ADDED, holds(answer)) == []


def test_a_question_of_another_review_gets_no_mark(reports):
    """A question in the words of a reviewer is about its own report. It gets a
    mark only where this report answered it too, or waits on it."""
    answer = FactAnswer(key=("", "", "", "who rotates the keys", "", ""), value="ops")
    assert orders(reports, FIRST, holds(answer)) == []
    report, graph = reports[FIRST]
    mine = first(holds(answer.model_copy(update={"value": "nobody"})))
    (mark,) = newer_answers(report, graph, mine, first(holds(answer)))
    assert mark == MarkedAnswer("who rotates the keys", "newer")


def test_a_link_answer_gets_a_mark(reports):
    """Each report reads the placement of a principal."""
    link = LinkAnswer(principal="the worker", element="none")
    (mark,) = orders(reports, FIRST, AnswerSet(links=(link,)))
    assert mark == MarkedAnswer('Which element is "the worker"?', "newer")
