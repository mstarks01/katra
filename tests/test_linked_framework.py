"""A Linked Job analyses a finished assessment under a framework that its job did
not select, over the stored record (#3182, ADR 0054)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

import pytest

from evals.harness.reference import GoldenCase
from katra import graph
from katra.answer_sets import NO_ANSWERS, AnswerSet, SentAnswers
from katra.answer_state import Answers, AnswerState
from katra.assertions import AssertionCatalog, AssertionRecord
from katra.capabilities import CAPABILITIES
from katra.capability_reader import CapabilityReading, with_stated_capabilities
from katra.certification import CertificationGate
from katra.claims import FrameworkName
from katra.execution import emitted_state
from katra.fact_answers import FactAnswer
from katra.fact_writes import answered_model, linked_model
from katra.field_capabilities import with_field_capabilities
from katra.framework_views import (
    START_REFUSALS,
    added_reading,
    framework_views,
    option_sets,
)
from katra.frameworks import PACKAGES, vocabulary
from katra.graph_state import (
    CRITIC_ROLE,
    STATE_INPUT_TEXT,
    STATE_SUBMITTED_TEXT,
    FrameworkNodes,
)
from katra.job_answers import (
    JobAnswers,
    NoSuchJob,
    NotAdmitted,
    NotCompleted,
    Refused,
)
from katra.jobs import (
    Checkpoint,
    JobRecord,
    PipelineCompleted,
    Resumption,
)
from katra.links import with_link_answers
from katra.pipeline import entry_of
from katra.report import FrameworkSelection, Report
from katra.selection import SelectionError
from katra.sources import ANSWERS_LABEL, SourceLimits, source_texts
from katra.system_model import (
    UNKNOWN,
    ZONE_ATTRIBUTE,
    Assumption,
    CapabilityStatement,
    SystemModel,
)
from tests.factories import (
    SCRIPTED_FRAMEWORKS,
    adk_runner,
    admit,
    blessed_manifest,
    memory_store,
    scripted_pipeline,
)
from tests.prompt_requests import RecordingLlm, _draft
from tests.test_answer_admission import _known_answer
from tests.test_framework_views import (
    PAIRS,
    cases,
    catalog_of,
    finished,
    record_of,
)
from tests.test_job_answers import OWNER, Starts, operations

LIMITS = SourceLimits(max_total_bytes=10_000_000, max_sources=100)
#: The nodes that read the Sources into the record of an assessment.
READING_NODES = {
    graph.EXTRACT_NODE,
    graph.ASSERT_NODE,
    graph.READ_MODEL_NODE,
    graph.VALIDATE_NODE,
}


def selection_of(name: FrameworkName) -> FrameworkSelection:
    """``name`` with the last choice of each of its options."""
    return FrameworkSelection(name=name, options=list(option_sets(PACKAGES[name]))[-1])


def reading_of(one: GoldenCase, keys: Sequence[str]) -> CapabilityReading:
    """What a capability reader states of ``one``: a quote of a Source for every
    second key of ``keys``."""
    source = one.sources[0]
    quote = next(line for line in source.text.splitlines() if len(line) > 20)
    return CapabilityReading.model_validate(
        {
            "capabilities": [
                {
                    "capability": key,
                    "quote": quote,
                    "source_label": source.label,
                }
                for key in list(keys)[::2]
            ]
        }
    )


def read_model(one: GoldenCase, name: FrameworkName) -> SystemModel:
    """The model that the head of a job of ``name`` leaves: the fields, and the
    capabilities that the reader of its framework states."""
    model = with_field_capabilities(one.model)
    asked = [k for k in CAPABILITIES if k in vocabulary([name]).capabilities]
    return with_stated_capabilities(
        model, reading_of(one, asked), source_texts(one.sources), asked
    )


def resumed(
    one: GoldenCase,
    name: FrameworkName,
    model: SystemModel,
    record: AssertionRecord | None,
    answers: AnswerSet,
    parent_id: str = "job-" + "0" * 32,
    *,
    follow_up: bool = False,
    owner: str = OWNER,
) -> JobRecord:
    """A job of ``name`` that a pause with ``model`` and ``record`` starts."""
    return JobRecord.create(
        caller_role="member",
        owner_id=owner,
        sources=with_link_answers(list(one.sources), answers.links, answers.facts),
        frameworks=[selection_of(name)],
        answers=answers,
        ask_questions=True,
        assertion_pass=record is not None,
        resumption=Resumption(
            parent_id=parent_id,
            checkpoint=Checkpoint(system_model=model, assertions=record),
            follow_up=follow_up,
        ),
        parent_revision=0,
    )


@dataclass(frozen=True)
class Ran:
    report: Report
    #: The name of each node that finished.
    nodes: tuple[str, ...]
    #: Each request of each lane agent and critic, by its node.
    requests: Mapping[str, list[Any]]
    #: Each request of the capability reader.
    reader: list[Any]


def run(
    one: GoldenCase, job: JobRecord, reading: CapabilityReading | None = None
) -> Ran:
    """Run ``job`` over the real graph of its entry, with scripted models. One
    lane drafts a finding, so the critic runs too."""
    (name,) = job.selection()
    entry = entry_of(job)
    nodes, scripted = FrameworkNodes(name), SCRIPTED_FRAMEWORKS[name]
    lanes = {lane.lane: lane.node_name for lane in nodes.lanes}
    replies = {
        lanes[scripted.lane]: _draft(one, name),
        nodes.node(CRITIC_ROLE): scripted.ruling,
    }
    if entry == graph.ENTRY_LINKED and reading is not None:
        replies[graph.CAPABILITIES_NODE] = reading.model_dump_json()
    pipeline, models = scripted_pipeline(
        replies,
        llm_class=RecordingLlm,
        entry=entry,
        frameworks=[name],
        capability_reader=entry == graph.ENTRY_LINKED,
    )
    visited: list[str] = []

    async def on_node(node: str) -> None:
        visited.append(node)

    running = job.model_copy(deep=True)
    running.transition("running")
    outcome = asyncio.run(adk_runner(pipeline).run(running, on_node))
    assert isinstance(outcome, PipelineCompleted), outcome
    return Ran(
        outcome.report,
        tuple(visited),
        {
            node: cast(RecordingLlm, model).requests
            for node, model in models.items()
            if node != graph.CAPABILITIES_NODE
        },
        [
            request
            for node, model in models.items()
            if node == graph.CAPABILITIES_NODE
            for request in cast(RecordingLlm, model).requests
        ],
    )


def finish(job: JobRecord, report: Report) -> JobRecord:
    done = job.model_copy(deep=True)
    done.transition("running")
    # As a store gives it back.
    done.report = Report.model_validate_json(report.model_dump_json())
    done.transition("completed")
    return done


def paused(
    one: GoldenCase, checkpoint: Checkpoint, name: FrameworkName, owner: str = OWNER
) -> JobRecord:
    """A job of ``name`` that waits for answers at ``checkpoint``."""
    job = JobRecord.create(
        caller_role="member",
        owner_id=owner,
        sources=list(one.sources),
        frameworks=[selection_of(name)],
        ask_questions=True,
        assertion_pass=checkpoint.assertions is not None,
    )
    job.transition("running")
    job.checkpoint = checkpoint
    job.transition("awaiting-answers")
    return job


def seed_report(
    store: Any,
    one: GoldenCase,
    name: FrameworkName,
    model: SystemModel,
    record: AssertionRecord | None,
    answers: AnswerSet,
    *,
    follow_up: bool = False,
    owner: str = OWNER,
) -> JobRecord:
    """The finished job that continued a pause of ``name`` with ``answers``, in
    ``store`` with the job that paused."""
    root = paused(one, Checkpoint(system_model=model, assertions=record), name, owner)
    asyncio.run(admit(store, root))
    job = resumed(
        one, name, model, record, answers, root.id, follow_up=follow_up, owner=owner
    )
    done = finish(job, run(one, job).report)
    asyncio.run(admit(store, done))
    return done


def linking(store: Any) -> JobAnswers:
    """The job operations over ``store``, with room for the Sources of a case."""
    return replace(operations(store), limits=LIMITS)


def unread_of(job: JobRecord) -> tuple[str, ...]:
    assert job.resumption is not None
    return job.resumption.unread


def linked_to(
    store: Any,
    parent: JobRecord,
    name: FrameworkName,
    answers: JobAnswers | None = None,
) -> JobRecord:
    """The Linked Job that a start of ``name`` on ``parent`` admits."""
    starts = Starts()
    started = asyncio.run(
        (answers or linking(store)).add_framework(
            parent.id,
            parent.owner_id,
            selection_of(name),
            start=starts,
            caller_role="member",
        )
    )
    ((record, _),) = starts.started
    assert record.id == started.job_id
    return record


def asked_facts(
    one: GoldenCase,
    model: SystemModel,
    record: AssertionRecord | None,
    name: FrameworkName,
) -> list[dict[str, Any]]:
    """The questions that a pause of ``name`` lists."""
    state = AnswerState(
        checkpoint=Checkpoint(system_model=model, assertions=record),
        frameworks={name: selection_of(name).options},
        analyses=(),
        asks=True,
        waiting=True,
        final=False,
        sources=one.sources,
        answers=AnswerSet(),
        shown=(),
        skipped=(),
        corrections=(),
        revision=0,
        resumed_by=None,
    )
    return cast(list[dict[str, Any]], state.questions.to_json()["early_questions"])


def first_answers(
    one: GoldenCase,
    model: SystemModel,
    record: AssertionRecord | None,
    name: FrameworkName,
) -> AnswerSet:
    """An answer to each of the first questions of :func:`asked_facts`."""
    rows = asked_facts(one, model, record, name)[:4]
    return AnswerSet(
        facts=tuple(FactAnswer.model_validate(_known_answer(row)) for row in rows)
    )


def both_runs(
    one: GoldenCase, first: FrameworkName, added: FrameworkName, *, answered: bool
) -> tuple[Ran, Ran] | None:
    """The run of the Linked Job that adds ``added`` to an assessment of
    ``first``, and the run of a job that selects ``added`` alone, over one
    record and one set of answers. ``None`` where the facts say that ``added``
    does not apply, so that no start is possible.

    Nothing starts from a job with no catalog, so a case with no signed facts
    stands for a pass that stated none.
    """
    record = record_of(catalog_of(one) or AssertionCatalog())
    model = read_model(one, first)
    given = first_answers(one, model, record, first) if answered else AnswerSet()
    store = memory_store()
    parent = seed_report(store, one, first, model, record, given)
    assert parent.report is not None
    before = parent.report.model_dump_json()

    (view,) = framework_views(
        parent.report, parent.report.graph(), [added], certified_only=False
    )
    if view.precondition == "refuted":
        with pytest.raises(Refused, match="does not apply"):
            linked_to(store, parent, added)
        return None
    job = linked_to(store, parent, added)
    linked = run(one, job, reading_of(one, unread_of(job)))

    read = vocabulary([added]).capabilities
    kept = AnswerSet(
        facts=tuple(
            f for f in given.facts if f.kind != "capability" or f.key[-1] in read
        )
    )
    start = with_stated_capabilities(
        with_field_capabilities(one.model),
        reading_of(one, unread_of(job)),
        source_texts(one.sources),
        unread_of(job),
    )
    alone = run(one, resumed(one, added, start, record, kept))
    assert not READING_NODES & set(linked.nodes)
    assert (graph.CAPABILITIES_NODE in linked.nodes) == bool(read)
    stored = asyncio.run(store.get(parent.id))
    assert stored is not None and stored.report is not None
    assert stored.report.model_dump_json() == before
    ran = view.precondition == "satisfied"
    lanes = FrameworkNodes(added).lanes
    assert all(bool(linked.requests[lane.node_name]) == ran for lane in lanes)
    return linked, alone


@pytest.mark.parametrize(("first", "added"), PAIRS)
@pytest.mark.parametrize("one", cases(), ids=lambda one: one.id)
def test_a_linked_job_sends_the_requests_of_a_job_that_selects_the_framework(
    one, first, added
):
    """For one record, each lane agent and the critic of an added framework get
    from the Linked Job the bytes that they get from a job that selects the
    framework at the start. Both hold the same answers: one to each of the
    first questions that the pause of the assessment lists. The Linked Job runs
    no extraction and no assertion pass, it runs the capability reader only for
    a framework that reads Capabilities, and the first report keeps its bytes."""
    runs = both_runs(one, first, added, answered=True)
    if runs is not None:
        linked, alone = runs
        assert linked.requests == alone.requests


@pytest.mark.parametrize(("first", "added"), PAIRS)
def test_the_critic_of_a_linked_job_gets_the_same_request(first, added):
    """The critic runs in both jobs, and it gets the same bytes in both."""
    runs = both_runs(cases()[0], first, added, answered=False)
    assert runs is not None
    linked, alone = runs
    assert linked.requests[FrameworkNodes(added).node(CRITIC_ROLE)]
    assert linked.requests == alone.requests


def test_the_reader_of_a_linked_job_gets_no_answer_of_the_owner():
    """Code drops a row that quotes an answer, so the reader gets the submitted
    Sources alone. The lanes get the answers."""
    given = AnswerSet(facts=attribute_answers(ADDED))
    store, parent = an_assessment(ADDED, given)
    job = linked_to(store, parent, FIRST)
    assert ANSWERS_LABEL in {source.label for source in job.sources}
    ran = run(CASE, job, reading_of(CASE, unread_of(job)))
    (request,) = ran.reader
    assert ANSWERS_LABEL not in str(request)
    assert CASE.sources[0].label in str(request)
    assert all(ANSWERS_LABEL in str(sent) for sent in ran.requests.values() if sent)


def test_a_failed_linked_job_keeps_no_copy_of_the_submitted_text():
    """The state kept with a failure leaves out each rendered copy of the
    Sources."""
    state = {STATE_INPUT_TEXT: "the text", STATE_SUBMITTED_TEXT: "the text", "x": 1}
    assert emitted_state(state) == {"x": 1}


@pytest.mark.parametrize(("first", "added"), PAIRS)
@pytest.mark.parametrize("one", cases(), ids=lambda one: one.id)
def test_a_new_reading_changes_no_unit_that_the_view_decided(one, first, added):
    """The Linked Job reads the Sources only for a key that the assessment
    holds nothing about. So a statement of the reader, present or absent,
    changes no unit that the view shows as applicable or not applicable."""
    record = record_of(catalog_of(one) or AssertionCatalog())
    report = finished(read_model(one, first), record, [first])
    package = PACKAGES[added]
    reading = added_reading(package, report, report.graph(), certified_only=False)
    held = {row.capability for row in report.system_model.capabilities}
    assert not reading.capabilities & held
    if reading.refusal is not None:
        return
    (view,) = framework_views(report, report.graph(), [added], certified_only=False)
    decided = {
        unit.entry.unit: unit.state
        for unit in view.units
        if unit.state in ("applicable", "not-applicable")
    }
    for state in ("present", "absent"):
        said = [
            CapabilityStatement(
                capability=key,
                state=state,
                origin="reader",
                source_label=CASE.sources[0].label,
                source_excerpt="the reader quotes a Source",
            )
            for key in sorted(reading.capabilities)
        ]
        model = report.system_model
        read = report.model_copy(
            update={
                "system_model": model.model_copy(
                    update={"capabilities": [*model.capabilities, *said]}
                )
            }
        )
        (after,) = framework_views(read, read.graph(), [added], certified_only=False)
        states = {unit.entry.unit: unit.state for unit in after.units}
        assert {unit: states[unit] for unit in decided} == decided


#: The first development case: both frameworks apply to it.
CASE = cases()[0]
FIRST: FrameworkName = "asvs"
ADDED: FrameworkName = "stride"


def an_assessment(
    first: FrameworkName = FIRST,
    answers: AnswerSet = NO_ANSWERS,
    *,
    store: Any = None,
    **fields: Any,
) -> tuple[Any, JobRecord]:
    """A store with one finished assessment of ``first``, which holds
    ``answers``, and its job. ``store`` is a new one where the test gives none."""
    record = record_of(catalog_of(CASE))
    model = read_model(CASE, first)
    store = store or memory_store()
    return store, seed_report(store, CASE, first, model, record, answers, **fields)


def attribute_answers(name: FrameworkName = FIRST) -> tuple[FactAnswer, ...]:
    """Two known answers to attributes that the pause of ``name`` asks."""
    record = record_of(catalog_of(CASE))
    rows = asked_facts(CASE, read_model(CASE, name), record, name)
    answers = [FactAnswer.model_validate(_known_answer(row)) for row in rows]
    found = [one for one in answers if one.kind == "attribute"][:2]
    assert len(found) == 2
    return tuple(found)


def finish_in(store: Any, job: JobRecord, report: Report) -> JobRecord:
    """Store ``report`` as the report of the admitted ``job``."""
    held = job.model_copy(deep=True)
    held.transition("running")
    asyncio.run(store.save(held))
    held.report = Report.model_validate_json(report.model_dump_json())
    held.transition("completed")
    asyncio.run(store.save(held))
    return held


class TestTheRecord:
    def test_it_names_its_parent_and_selects_the_added_framework_alone(self):
        store, parent = an_assessment()
        job = linked_to(store, parent, ADDED)
        assert job.adds == ADDED
        assert job.selection() == (ADDED,)
        assert job.resumption is not None
        assert job.resumption.parent_id == parent.id
        assert not job.final()

    def test_it_takes_the_options_that_the_user_chose(self):
        """A level of the standard that differs selects other requirements."""
        store, parent = an_assessment(ADDED)
        chosen = [next(iter(option_sets(PACKAGES[FIRST])))]
        starts = Starts()
        asyncio.run(
            linking(store).add_framework(
                parent.id,
                OWNER,
                FrameworkSelection(name=FIRST, options=chosen[0]),
                start=starts,
                caller_role="member",
            )
        )
        ((record, _),) = starts.started
        assert chosen != [selection_of(FIRST).options]
        assert [one.options for one in record.whole_frameworks()] == chosen

    def test_the_parent_keeps_its_own_follow_up(self):
        """A Linked Job locks nothing, whatever state the parent is in."""
        store, parent = an_assessment()
        linked_to(store, parent, ADDED)
        assert asyncio.run(store.resumed_by(parent.id, OWNER)) is None
        questions = asyncio.run(linking(store).answerable(parent.id, OWNER)).state()
        assert questions.resumed_by is None
        assert not questions.final

    def test_a_final_parent_takes_one_too(self):
        """The limit of one follow-up is of the first framework (ADR 0054)."""
        store, parent = an_assessment(follow_up=True)
        assert parent.final()
        job = linked_to(store, parent, ADDED)
        assert not job.final()


class TestAParentWithAFollowUp:
    """The start from a report whose follow-up is used (ADR 0054)."""

    def followed(self):
        """An assessment whose follow-up runs with one new answer."""
        store, parent = an_assessment()
        state = asyncio.run(linking(store).answerable(parent.id, OWNER)).state()
        answer = next(
            FactAnswer.model_validate(_known_answer(row))
            for row in asked_rows(state)
            if row["kind"] == "attribute"
        )
        starts = Starts()
        asyncio.run(
            linking(store).answer(
                parent.id,
                OWNER,
                Answers(given=SentAnswers(facts=(answer,)), revision=parent.revision),
                start=starts,
                caller_role="member",
            )
        )
        ((follow_up, _),) = starts.started
        return store, parent, follow_up, answer

    def test_it_starts_from_the_report_of_the_follow_up(self):
        store, parent, follow_up, answer = self.followed()
        report = run(CASE, follow_up, reading_of(CASE, ())).report
        done = finish_in(store, follow_up, report)
        job = linked_to(store, parent, ADDED)
        assert job.resumption.parent_id == done.id
        assert answer in job.answers.facts
        assert asyncio.run(store.additions(parent.id, OWNER)).jobs == {ADDED: job.id}

    def test_a_deleted_follow_up_leaves_the_report_before_it(self):
        store, parent, follow_up, _ = self.followed()
        finish_in(store, follow_up, run(CASE, follow_up, reading_of(CASE, ())).report)
        asyncio.run(store.delete(follow_up.id, OWNER))
        job = linked_to(store, parent, ADDED)
        assert job.resumption.parent_id == parent.id

    def test_it_is_refused_while_the_follow_up_runs(self):
        store, parent, _, _ = self.followed()
        assert "still runs" in refusal(store, parent, ADDED)


class TestTheFollowUp:
    def test_the_report_offers_one_follow_up_and_then_it_is_final(self):
        store, parent = an_assessment()
        job = linked_to(store, parent, ADDED)
        done = finish_in(store, job, run(CASE, job, reading_of(CASE, ())).report)
        answers = linking(store)
        state = asyncio.run(answers.answerable(done.id, OWNER)).state()
        assert not state.final
        payload = state.questions.to_json()
        question = next(
            row for row in [*payload["fact_questions"], *payload["early_questions"]]
        )
        starts = Starts()
        asyncio.run(
            answers.answer(
                done.id,
                OWNER,
                Answers(
                    given=SentAnswers(
                        facts=(FactAnswer.model_validate(_known_answer(question)),)
                    ),
                    revision=done.revision,
                ),
                start=starts,
                caller_role="member",
            )
        )
        ((follow_up, _),) = starts.started
        assert follow_up.selection() == (ADDED,)
        assert follow_up.adds is None
        assert follow_up.final()
        assert entry_of(follow_up) == graph.ENTRY_RESUME
        assert asyncio.run(store.additions(follow_up.id, OWNER)).linked


class TestTheAnswers:
    """The Linked Job reads each answer that the owner gave the assessment, in
    the order of ADR 0125: a correction over a draft over the answers that the
    run read."""

    def test_no_held_answer_is_asked_again(self):
        given = AnswerSet(facts=attribute_answers())
        store, parent = an_assessment(answers=given)
        job = linked_to(store, parent, ADDED)
        assert set(given.facts) <= set(job.answers.facts)
        report = run(CASE, job, reading_of(CASE, ())).report
        done = finish_in(store, job, report)
        state = asyncio.run(linking(store).answerable(done.id, OWNER)).state()
        asked = {tuple(row["key"]) for row in asked_rows(state)}
        assert not asked & {tuple(fact.key) for fact in given.facts}

    def test_a_correction_replaces_the_answer_that_the_report_read(self):
        """A correction to "I don't know" opens the fact again."""
        held, other = attribute_answers()
        store, parent = an_assessment(
            answers=AnswerSet(facts=(held, other)), follow_up=True
        )
        unknown = FactAnswer(key=held.key, value="unknown")
        asyncio.run(
            linking(store).correct(
                parent.id, OWNER, [unknown], revision=parent.revision
            )
        )
        job = linked_to(store, asyncio.run(store.get(parent.id)), ADDED)
        assert unknown in job.answers.facts
        assert other in job.answers.facts
        report = run(CASE, job, reading_of(CASE, ())).report
        values = {
            fact.key: report.graph().attribute(fact.key[0], fact.key[1]).value
            for fact in (held, other)
        }
        assert values[held.key].startswith("unknown")
        assert values[other.key] == other.value

    def test_an_answer_that_the_framework_does_not_read_is_set_aside(self):
        """STRIDE reads no Capability, so an answer about one states no fact of
        its run (ADR 0182, rule 6). The job keeps it for a later analysis."""
        key = next(iter(CAPABILITIES))
        answer = FactAnswer(key=("", "", "", "", "", key), value="yes")
        kept = attribute_answers()[0]
        store, parent = an_assessment(answers=AnswerSet(facts=(answer, kept)))
        job = linked_to(store, parent, ADDED)
        assert answer not in job.answers.facts
        assert kept in job.answers.facts
        assert job.carried.facts == (answer,)
        assert answer in job.held_answers([parent]).facts
        later = job.model_copy(update={"adds": None, "carried": NO_ANSWERS})
        assert answer in later.held_answers([job, parent]).facts


def refusal(store: Any, parent: JobRecord, name: FrameworkName, **fields: Any) -> str:
    with pytest.raises(Refused) as refused:
        linked_to(store, parent, name, replace(linking(store), **fields))
    return str(refused.value)


class TestTheRefusals:
    def test_a_framework_of_the_job_is_refused(self):
        store, parent = an_assessment()
        assert "holds an analysis of this framework" in refusal(store, parent, FIRST)

    def test_an_unfinished_job_is_refused(self):
        store = memory_store()
        root = paused(CASE, Checkpoint(system_model=CASE.model, assertions=None), FIRST)
        asyncio.run(admit(store, root))
        with pytest.raises(NotCompleted):
            linked_to(store, root, ADDED)

    def test_a_job_of_another_owner_reads_as_missing(self):
        store, parent = an_assessment()
        other = parent.model_copy(update={"owner_id": "mallory"})
        with pytest.raises(NoSuchJob):
            linked_to(store, other, ADDED)

    def test_a_framework_that_the_owner_cannot_run_is_refused(self):
        store, parent = an_assessment()
        carried = replace(linking(store), carried_frameworks=(FIRST,))
        with pytest.raises(SelectionError):
            linked_to(store, parent, ADDED, carried)

    def test_an_assessment_with_no_assertion_pass_is_refused(self):
        """No reader read the predicates of the added framework, and the job
        runs no assertion pass, so the owner submits the description again."""
        store = memory_store()
        parent = seed_report(
            store, CASE, ADDED, read_model(CASE, ADDED), None, NO_ANSWERS
        )
        assert refusal(store, parent, FIRST) == START_REFUSALS["facts-not-read"]

    def test_a_gate_that_requires_certification_refuses_a_new_reading(self):
        """No manifest covers the graph with the reader, so the gate would
        withhold the report after its model calls. A start with no reading
        goes on."""
        gate = CertificationGate(
            manifest=blessed_manifest({}),
            binding_of=lambda node: "strong",
            require_certified=True,
        )
        store, parent = an_assessment(ADDED)
        assert "only certified reports" in refusal(store, parent, FIRST, gate=gate)
        store, parent = an_assessment(FIRST)
        gated = replace(linking(store), gate=gate)
        assert not unread_of(linked_to(store, parent, ADDED, gated))

    def test_a_second_start_is_refused_while_the_first_job_stands(self):
        store, parent = an_assessment()
        job = linked_to(store, parent, ADDED)
        with pytest.raises(NotAdmitted) as refused:
            linked_to(store, parent, ADDED)
        assert refused.value.admission.outcome == "already_added"
        assert asyncio.run(store.additions(parent.id, OWNER)).jobs == {ADDED: job.id}

    def test_a_linked_job_starts_no_other_framework(self):
        """It holds the facts that its own framework reads and no others."""
        store, parent = an_assessment()
        job = linked_to(store, parent, ADDED)
        done = finish_in(store, job, run(CASE, job, reading_of(CASE, ())).report)
        assert "was added to an earlier one" in refusal(store, done, FIRST)


def asked_rows(state: AnswerState) -> list[dict[str, Any]]:
    payload = cast(dict[str, list[dict[str, Any]]], state.questions.to_json())
    return [*payload["fact_questions"], *payload["early_questions"]]


def test_the_zone_that_an_answer_settled_is_open_again_where_it_was_inferred():
    """An answer about a trust zone removes the Assumption on it. The model
    that a Linked Job starts from holds the inference and its Assumption, and
    the answer settles the zone again."""
    model = with_field_capabilities(CASE.model)
    element = next(e for e in model.zoned_elements() if e.trust_zone)
    zones = {e.trust_zone for e in model.zoned_elements() if e.trust_zone}
    other = next(zone for zone in sorted(zones) if zone != element.trust_zone)
    assumption = Assumption(
        assumption=f"{ZONE_ATTRIBUTE} is {element.trust_zone}",
        element_id=element.id,
        attribute=ZONE_ATTRIBUTE,
        basis="the prose suggests it",
    )
    inferred = model.model_copy(update={"assumptions": [assumption]})
    answer = FactAnswer(key=(element.id, ZONE_ATTRIBUTE, "", "", "", ""), value=other)
    answered = answered_model(inferred, [answer])
    assert not answered.assumptions

    started = linked_model(answered, ())
    held = next(e for e in started.zoned_elements() if e.id == element.id)
    assert held.trust_zone == element.trust_zone
    assert [(a.element_id, a.attribute) for a in started.assumptions] == [
        (element.id, ZONE_ATTRIBUTE)
    ]


def test_a_zone_that_extraction_left_open_gets_no_assumption():
    """An Assumption records an inference, and an open zone holds none."""
    element = CASE.model.zoned_elements()[0]
    zone = element.trust_zone
    model = CASE.model.model_copy(deep=True)
    next(
        one for one in model.zoned_elements() if one.id == element.id
    ).trust_zone = UNKNOWN
    answer = FactAnswer(key=(element.id, ZONE_ATTRIBUTE, "", "", "", ""), value=zone)
    started = linked_model(answered_model(model, [answer]), ())
    held = next(one for one in started.zoned_elements() if one.id == element.id)
    assert held.trust_zone == UNKNOWN
    assert element.id not in {one.element_id for one in started.assumptions}
