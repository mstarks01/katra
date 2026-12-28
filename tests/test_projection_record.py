"""The record of the projections of a job on its Report (ADR 0180, section 6).

Each job here runs on the real graph from ``prepare``, over the rows of
``tests/test_graph_api.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence

import pytest
from pydantic import ValidationError

from katra.analysis import held_text
from katra.assertions import (
    AssertionCatalog,
    AssertionRecord,
    ProjectionStatus,
)
from katra.fact_answers import FactAnswer
from katra.fact_writes import answered_model, with_current_notes
from katra.graph_api import RecordGraph
from katra.jobs import Checkpoint, JobRecord
from katra.preparation import render_model
from katra.report import Report
from katra.sources import Source
from katra.system_model import (
    DESCRIPTION_MAX_CHARS,
    ELEMENT_CLASSES,
    ElementControl,
    SystemModel,
)
from tests.factories import admit, memory_store, sample_selection, valid_model
from tests.graph_memory import MemoryGraph
from tests.test_graph_api import (
    CREDENTIAL,
    LOGIN,
    NOTES,
    NOTES_TEXT,
    TOKEN,
    WEB_APP,
    _subjects,
    row,
)
from tests.test_part_rows import kind_answer
from tests.test_questions import resume

SOURCES = [Source(kind="description", label=NOTES, text=NOTES_TEXT)]
OAUTH = row(LOGIN, "authentication-mechanism", "OAuth bearer token")
NO_LOGIN = row(LOGIN, "authentication-mechanism", "absent", quote="no login check")
BY_TOKEN = row(LOGIN, "credential-presented", TOKEN, quote="session token")
TLS_12 = row(LOGIN, "transport-encryption", "TLS 1.2")
TLS_13 = row(LOGIN, "transport-encryption", "TLS 1.3")

#: One job for each status: the rows of its catalog, the answers of its
#: submitter, the attribute, and the codes of the gate.
STATUSES: dict[ProjectionStatus, tuple[list, list[str], tuple[str, str], tuple]] = {
    "applied": ([NO_LOGIN], [], (LOGIN, "authentication"), ()),
    "qualified": ([TLS_12, TLS_13], [], (LOGIN, "encryption_in_transit"), ()),
    "guarded": ([TLS_13], [], (LOGIN, "encryption_in_transit"), ()),
    "held-back": ([OAUTH, BY_TOKEN], [], (LOGIN, "authentication"), ()),
    "rejected": (
        [
            row(WEB_APP, "internet-exposure", "internal"),
            row(WEB_APP, "internet-exposure", "internet-facing"),
        ],
        [],
        (WEB_APP, "exposure"),
        ("assumption-on-unknown",),
    ),
    "answered": ([OAUTH], ["mutual TLS"], (LOGIN, "authentication"), ()),
}


def checkpoint(rows: Sequence | None, model: SystemModel | None = None) -> Checkpoint:
    """The checkpoint of a paused job: the extracted model, and its catalog or
    no assertion pass."""
    record = None
    if rows is not None:
        catalog = AssertionCatalog(subjects=_subjects(CREDENTIAL), entries=list(rows))
        record = AssertionRecord(proposed=len(rows), catalog=catalog)
    held = open_transport() if model is None else model
    return Checkpoint(system_model=held, assertions=record)


def open_transport() -> SystemModel:
    """The shared valid model, with an open transport on the login."""
    model = valid_model()
    (login,) = (flow for flow in model.data_flows if flow.id == LOGIN)
    login.encryption_in_transit = ElementControl(state="unknown", detail="not said")
    return model


def answer(place: tuple[str, str], value: str) -> FactAnswer:
    return FactAnswer(key=(*place, "", "", "", ""), value=value)


def extracted(place: tuple[str, str]) -> str:
    return held_text(open_transport().attribute_value(*place))


def job_of(status: ProjectionStatus) -> tuple[Report, tuple[str, str]]:
    rows, answered, place, _ = STATUSES[status]
    facts = [answer(place, value) for value in answered]
    return resume(checkpoint(rows), facts, given=SOURCES), place


def stored(report: Report) -> Report:
    """``report`` as a store reads it back."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="alice",
        sources=SOURCES,
        frameworks=sample_selection(),
    )
    record.transition("running")
    record.report = report
    record.transition("completed")
    store = memory_store()
    asyncio.run(admit(store, record))
    held = asyncio.run(store.report(record.id, "alice"))
    assert held is not None
    return held


@pytest.mark.parametrize("status", STATUSES)
def test_a_stored_report_gives_each_projection_of_the_job(status):
    """The value, the extracted value, the status and the gate codes of a
    stored Report are those of the graph of the extracted model."""
    report, place = job_of(status)
    catalog = report.assertions.catalog
    model = open_transport()
    facts = [answer(place, value) for value in STATUSES[status][1]]
    before = RecordGraph.of_extracted(answered_model(model, facts), catalog)

    found = stored(report).graph().attribute(*place)

    assert found == before.attribute(*place)
    assert found.extracted == extracted(place)
    assert found.projection is not None
    assert found.projection.status == status
    assert found.projection.gate_codes == STATUSES[status][3]


@pytest.mark.parametrize("revised", ["no", "yes"])
def test_a_follow_up_writes_the_row_of_a_question_kind_again(revised):
    """The model of the Report holds the projection of the first answer, which
    is no statement of the Sources. So the follow-up gives the rows, the value
    and the record of a run that reads the last answer alone."""
    model = valid_model()
    model.processes[0].exposure, model.assumptions = "unknown", []

    def reachable(internet: str) -> FactAnswer:
        return kind_answer(WEB_APP, "reachability", internet=internet)

    first = stored(resume(checkpoint([], model), [reachable("no")], given=SOURCES))
    direct = resume(checkpoint([], model), [reachable(revised)], given=SOURCES)

    later = resume(
        Checkpoint.of_report(first),
        [reachable(revised)],
        earlier=[reachable("no")],
        given=SOURCES,
    )

    assert first.system_model.processes[0].exposure == "internal"
    assert later.assertions == direct.assertions
    assert later.assertions.projections
    assert later.system_model == direct.system_model


@pytest.mark.parametrize("status", STATUSES)
def test_a_second_run_of_one_job_gives_the_same_record(status):
    first, _ = job_of(status)
    second, _ = job_of(status)

    assert first.assertions.model_dump_json() == second.assertions.model_dump_json()
    assert first.system_model.model_dump_json() == second.system_model.model_dump_json()


class TestTheExtractedValue:
    """The value that extraction wrote, through each run after the first."""

    PLACE = (LOGIN, "authentication")

    def test_a_paused_job_holds_no_record_of_a_projection(self):
        """No projection ran before the pause, so the model holds each
        extracted value itself."""
        paused = checkpoint([NO_LOGIN])

        assert paused.assertions.projections is None
        assert paused.system_model.extracted_values == []
        assert paused.graph().attribute(*self.PLACE).extracted == extracted(self.PLACE)

    def test_a_follow_up_over_a_projected_model_keeps_it(self):
        first = resume(checkpoint([NO_LOGIN]), given=SOURCES)
        assert held_text(first.system_model.attribute_value(*self.PLACE)) == "none"

        later = [answer((LOGIN, "encryption_in_transit"), "TLS 1.3")]
        second = resume(Checkpoint.of_report(first), later, given=SOURCES)

        for place in (self.PLACE, (LOGIN, "encryption_in_transit")):
            assert second.graph().attribute(*place).extracted == extracted(place)

    def test_an_answer_over_a_projected_attribute_keeps_it(self):
        """The answer supersedes the one row of the attribute, so the second
        run has no projection there."""
        first = resume(checkpoint([NO_LOGIN]), given=SOURCES)
        fact = answer(self.PLACE, "mutual TLS")

        second = resume(Checkpoint.of_report(first), [fact], given=SOURCES)

        found = second.graph().attribute(*self.PLACE)
        assert (found.value, found.projection) == ("mutual TLS", None)
        assert found.extracted == extracted(self.PLACE)

    def test_a_revised_answer_keeps_it(self):
        earlier = answer(self.PLACE, "mutual TLS")
        first = resume(checkpoint([OAUTH]), [earlier], given=SOURCES)
        revised = answer(self.PLACE, "none")

        second = resume(
            Checkpoint.of_report(first), [revised], earlier=[earlier], given=SOURCES
        )

        found = second.graph().attribute(*self.PLACE)
        assert (found.value, found.extracted) == ("none", extracted(self.PLACE))

    @pytest.mark.parametrize("rows", [None, []], ids=["no pass", "no row"])
    def test_an_answer_with_no_projection_keeps_it(self, rows):
        report = resume(
            checkpoint(rows), [answer(self.PLACE, "mutual TLS")], given=SOURCES
        )

        found = report.graph().attribute(*self.PLACE)
        assert (found.value, found.projection) == ("mutual TLS", None)
        assert found.extracted == extracted(self.PLACE)

    def test_the_notes_that_an_answer_writes_on_keep_it(self):
        """An "I don't know" answer settles no attribute, and it writes a note."""
        report = resume(
            checkpoint(None), [answer(self.PLACE, "unknown")], given=SOURCES
        )

        notes = report.graph().attribute(LOGIN, "notes")
        assert notes.value != notes.extracted
        assert notes.extracted == extracted((LOGIN, "notes"))

    @pytest.mark.parametrize("value", ["TLS 1.3", "unknown"])
    def test_the_notes_that_a_follow_up_writes_on_keep_it(self, value):
        """The submission of a follow-up writes the notes, before its run."""
        given = [answer((LOGIN, "encryption_in_transit"), value)]
        submitted = with_current_notes(open_transport(), [], given)

        model = answered_model(submitted, given, notes=False)

        notes = RecordGraph.of_projected(model, None).attribute(LOGIN, "notes")
        assert notes.value != notes.extracted
        assert notes.extracted == extracted((LOGIN, "notes"))

    @pytest.mark.parametrize("graph_of", [RecordGraph, MemoryGraph])
    def test_a_model_that_lost_it_gives_none(self, graph_of):
        """An answered attribute with no extracted value: the graph says that
        the value is not available, and a later run does not guess it."""
        kept = answered_model(valid_model(), [answer(self.PLACE, "mutual TLS")])
        lost = kept.model_copy(update={"extracted_values": []})
        later = answered_model(lost, [answer(self.PLACE, "none")])

        for model in (lost, later):
            found = graph_of.of_projected(model, None).attribute(*self.PLACE)
            assert found.extracted is None

    def test_no_model_reads_it(self):
        model = resume(checkpoint([NO_LOGIN]), given=SOURCES).system_model
        assert model.extracted_values

        assert render_model(model.model_dump(mode="json")) == render_model(
            model.model_copy(update={"extracted_values": []}).model_dump(mode="json")
        )

    def test_its_bound_holds_each_attribute(self):
        """No attribute of text is longer than the bound of an entry."""
        bounds = [
            step.max_length
            for element_class in ELEMENT_CLASSES.values()
            for field in element_class.model_fields.values()
            if field.annotation is str
            for step in field.metadata
            if hasattr(step, "max_length")
        ]

        assert max(bounds) <= DESCRIPTION_MAX_CHARS


def _drop_record(held):
    held["assertions"]["projections"] = None


def _drop_outcome(held):
    held["assertions"]["projections"].pop()


def _repeat_outcome(held):
    held["assertions"]["projections"] *= 2


def _other_effect(held):
    held["assertions"]["projections"][0]["status"] = "qualified"


def _other_value(held):
    held["assertions"]["projections"][0]["status"] = "guarded"


def _answered(held):
    held["assertions"]["projections"][0]["status"] = "answered"


def _codes(held):
    held["assertions"]["projections"][0]["gate_codes"] = ["invalid-reference"]


def _drop_value(held):
    del held["system_model"]["extracted_values"]


def _repeat_values(held):
    held["system_model"]["extracted_values"] *= 2


def _other_element(held):
    held["system_model"]["extracted_values"][0]["element_id"] = "process:gone"


def _other_attribute(held):
    held["system_model"]["extracted_values"][0]["attribute"] = "assets"


def _drop_row(held):
    held["assertions"]["catalog"]["entries"].pop()


def _applied(held):
    held["assertions"]["projections"][0]["status"] = "applied"


def _held_back(held):
    held["assertions"]["projections"][0]["status"] = "held-back"


def _rejected(held):
    outcome = held["assertions"]["projections"][0]
    outcome |= {"status": "rejected", "gate_codes": ["invalid-reference"]}


def _model_value(held):
    """A stated value on the login that no projection of these jobs writes."""
    (login,) = (f for f in held["system_model"]["data_flows"] if f["id"] == LOGIN)
    other = {"state": "stated", "detail": "a changed value"}
    login["authentication"] = login["encryption_in_transit"] = other


def _drop_login(held):
    flows = held["system_model"]["data_flows"]
    held["system_model"]["data_flows"] = [f for f in flows if f["id"] != LOGIN]


#: The status of the job, the change of its Report, and the words of the refusal.
CUTS: list[tuple[ProjectionStatus, Callable[[dict], None], str]] = [
    ("applied", _drop_record, "hold no record of the projections"),
    ("applied", _drop_outcome, "does not name each projection"),
    ("applied", _repeat_outcome, "does not name each projection"),
    ("applied", _drop_row, "does not name each projection"),
    ("applied", _other_effect, "the status 'qualified'"),
    ("applied", _other_value, "the status 'guarded'"),
    ("applied", _answered, "the status 'answered'"),
    ("applied", _codes, "the status 'applied'"),
    ("applied", _model_value, "the status 'applied'"),
    ("qualified", _model_value, "the status 'qualified'"),
    ("guarded", _model_value, "the status 'guarded'"),
    ("held-back", _applied, "the status 'applied'"),
    ("answered", _applied, "the status 'applied'"),
    ("applied", _held_back, "the status 'held-back'"),
    ("qualified", _held_back, "the status 'held-back'"),
    ("held-back", _rejected, "the status 'rejected'"),
    ("applied", _drop_login, "names no attribute"),
    ("applied", _drop_value, "extracted_values holds no value"),
    ("qualified", _drop_value, "extracted_values holds no value"),
    ("guarded", _drop_value, "extracted_values holds no value"),
    ("applied", _repeat_values, "2 times"),
    ("applied", _other_element, "'process:gone', which is not an attribute"),
    ("applied", _other_attribute, "'assets' of"),
]


@pytest.mark.parametrize(
    ("status", "change", "words"),
    CUTS,
    ids=[f"{status}-{change.__name__}" for status, change, _ in CUTS],
)
def test_a_cut_or_a_changed_record_does_not_load(status, change, words):
    report, _ = job_of(status)
    held = report.model_dump(mode="json")
    assert Report.model_validate(held) == report

    change(held)

    with pytest.raises(ValidationError, match=words):
        Report.model_validate(held)


def test_an_answered_attribute_with_no_extracted_value_does_not_load():
    report, _ = job_of("answered")
    held = report.model_dump(mode="json")
    held["system_model"]["extracted_values"] = [
        entry
        for entry in held["system_model"]["extracted_values"]
        if entry["attribute"] == "notes"
    ]

    with pytest.raises(ValidationError, match="holds no value for 'authentication'"):
        Report.model_validate(held)
