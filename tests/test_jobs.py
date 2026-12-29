"""Job lifecycle, event log, store selection, and executor behavior."""

import asyncio
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from katra import job_deadline
from katra.assertions import AssertionCatalog, AssertionRecord
from katra.execution import GraphFailed
from katra.frameworks import PACKAGES
from katra.job_deadline import JobDeadline
from katra.jobs import (
    DEADLINE_FAILURE_MESSAGE,
    GENERIC_FAILURE_MESSAGE,
    Checkpoint,
    InvalidTransitionError,
    JobFailure,
    JobRecord,
    NodeCallback,
    PipelineCompleted,
    PipelineOutcome,
    PipelineRejected,
    StopSignal,
    execute_job,
)
from katra.report import (
    FrameworkSelection,
    InputRef,
    NodeRun,
    Report,
    TokenUsage,
)
from katra.retry import FailureKind
from katra.scopes import SCOPE_RULE_VERSION
from katra.sources import Source
from katra.sql_store import SqlJobStore
from katra.store_backends import build_store
from katra.store_settings import StoreConfigError
from katra.validation import ValidationIssue
from tests.factories import (
    HANG_SECONDS,
    NO_MODEL_NODES,
    TEST_PLACE,
    FailedCallRunner,
    StubPipelineRunner,
    admit,
    sample_report,
    sample_selection,
)
from tests.memory_job_store import InMemoryJobStore
from tests.test_webapp import COMPLETE_OPTIONS


def make_record() -> JobRecord:
    return JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="alice",
        sources=[Source.description("a web app storing orders")],
        frameworks=sample_selection(),
    )


class RejectingRunner:
    prompt_bounds = NO_MODEL_NODES

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        await on_node("extract")
        return PipelineRejected(
            issues=[
                ValidationIssue(
                    code="no-trust-zones",
                    message="the model declares no Trust Boundary",
                )
            ]
        )


class FailingRunner:
    prompt_bounds = NO_MODEL_NODES

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        raise RuntimeError("db password hunter2 leaked in traceback")


class MidGraphFailingRunner:
    """A lane raised after extraction ran and was metered at ``tokens``."""

    prompt_bounds = NO_MODEL_NODES

    def __init__(self, tokens: int = 100) -> None:
        self.tokens = tokens

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        await on_node("extract")
        raise GraphFailed(
            RuntimeError("provider refused"),
            [
                NodeRun(
                    node="extract",
                    duration_ms=10,
                    usage=TokenUsage(
                        prompt_tokens=self.tokens, total_tokens=self.tokens
                    ),
                )
            ],
        )


class TestTheStubRunner:
    """The stand-in runner's report is a report the envelope reads back."""

    @pytest.mark.parametrize("name", sorted(PACKAGES))
    def test_its_report_survives_a_round_trip_for_each_framework(self, name):
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description("a web app storing orders")],
            frameworks=[FrameworkSelection(name=name, options=COMPLETE_OPTIONS[name])],
        )

        async def ignore(node: str) -> None:
            pass

        outcome = asyncio.run(StubPipelineRunner().run(record, ignore))
        assert isinstance(outcome, PipelineCompleted)
        report = outcome.report
        assert Report.model_validate_json(report.model_dump_json()) == report


class TestLifecycle:
    def test_new_job_is_queued_with_initial_status_event(self):
        record = make_record()
        assert record.status == "queued"
        assert [(e.kind, e.status) for e in record.events] == [("status", "queued")]

    def test_legal_path_to_completed(self):
        record = make_record()
        record.transition("running")
        record.transition("completed")
        assert [e.status for e in record.events if e.kind == "status"] == [
            "queued",
            "running",
            "completed",
        ]

    @pytest.mark.parametrize("terminal", ["completed", "failed", "rejected"])
    def test_running_reaches_each_terminal_state(self, terminal):
        record = make_record()
        record.transition("running")
        record.transition(terminal)
        assert record.status == terminal

    def test_a_queued_job_can_fail(self):
        # The restart scan fails a job that never started (#1529).
        record = make_record()
        record.transition("failed")
        assert record.status == "failed"

    @pytest.mark.parametrize(
        ("start", "target"),
        [
            ("queued", "completed"),
            ("queued", "rejected"),
            ("queued", "awaiting-answers"),
            ("running", "queued"),
            ("completed", "running"),
            ("failed", "queued"),
            ("rejected", "running"),
        ],
    )
    def test_illegal_transitions_are_refused(self, start, target):
        record = make_record()
        if start != "queued":
            record.transition("running")
            if start != "running":
                record.transition(start)
        with pytest.raises(InvalidTransitionError):
            record.transition(target)

    def test_events_have_dense_monotonic_seq(self):
        record = make_record()
        record.transition("running")
        record.record_node("extract")
        record.record_node("critic")
        record.transition("completed")
        assert [e.seq for e in record.events] == [1, 2, 3, 4, 5]

    def test_transition_bumps_updated_at(self):
        record = make_record()
        before = record.updated_at
        record.transition("running")
        assert record.updated_at >= before


class TestBuildStore:
    def test_the_memory_store_s_directory_goes_when_the_process_exits(self):
        """The ``memory`` row keeps its database and objects in a private
        temporary directory, which the process removes at its exit."""
        import subprocess
        import sys
        from pathlib import Path

        script = (
            "from katra.store_backends import build_store\n"
            "store = build_store({'KATRA_JOB_STORE': 'memory'})\n"
            "print(store._engine.url.database)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=True,
        )
        database = Path(result.stdout.strip().splitlines()[-1])
        assert database.name == "jobs.db"
        assert not database.parent.exists()

    def test_builds_configured_backend(self):
        """The ``memory`` row is the ``sql`` store on a private SQLite file,
        which keeps the accounts, and loses all at a restart (#2428)."""
        store = build_store({"KATRA_JOB_STORE": "memory"})
        assert isinstance(store, SqlJobStore)
        assert store.account_tables is not None
        assert not store.durable

    def test_backend_selection_is_case_insensitive(self):
        store = build_store({"KATRA_JOB_STORE": "  Memory  "})
        assert isinstance(store, SqlJobStore)

    def test_unset_backend_fails_closed(self):
        with pytest.raises(StoreConfigError, match="KATRA_JOB_STORE"):
            build_store({})

    def test_unknown_backend_fails_closed(self):
        with pytest.raises(StoreConfigError, match="unknown value for KATRA_JOB_STORE"):
            build_store({"KATRA_JOB_STORE": "redis"})


class HangingRunner:
    """A runner that never returns: the wedged run the deadline exists for.

    It records whether it was cancelled, because "the job was marked failed" and
    "the work actually stopped" are different claims — a deadline that gives up
    on the await while the provider calls run on would free no worker.
    """

    prompt_bounds = NO_MODEL_NODES

    def __init__(self, nodes: tuple[str, ...] = ()) -> None:
        self.nodes = nodes
        self.cancelled = False

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        for node in self.nodes:
            await on_node(node)
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise AssertionError("the hanging runner returned")


class TestExecuteJob:
    @staticmethod
    def run_with(runner, deadline_seconds: float = 30, reserved: int = 0) -> JobRecord:
        async def scenario():
            store = InMemoryJobStore()
            record = make_record()
            record.reserved_tokens = reserved
            await admit(store, record)
            await execute_job(
                store, runner, record.id, deadline_seconds=deadline_seconds
            )
            return await store.get(record.id)

        return asyncio.run(scenario())

    def test_a_job_runs_under_the_deadline_in_its_record(self):
        """The admission wrote the deadline, so the run reads it, and not the
        base deadline of the deployment (ADR 0174)."""

        async def scenario():
            store = InMemoryJobStore()
            record = make_record()
            record.deadline = JobDeadline(seconds=0.05, wave_seconds=0, lane_waves=0)
            await admit(store, record)
            await execute_job(store, HangingRunner(), record.id, deadline_seconds=30)
            return await store.get(record.id)

        record = asyncio.run(scenario())

        assert record.status == "failed" and record.failure.kind == "deadline"

    def test_the_run_sets_its_deadline_again_from_its_lane_batches(self):
        """A node body on a worker thread sets the deadline once, from the
        lane batches of the model, and the record keeps the new deadline."""

        class Rescheduling(StubPipelineRunner):
            async def run(self, job, on_node):
                run = job_deadline._RUN.get()
                assert run is not None
                # 10 lane calls take one wave, so the four lane waves go.
                await asyncio.to_thread(run.reschedule, 10)
                await asyncio.sleep(0.5)
                return await super().run(job, on_node)

        async def scenario():
            store = InMemoryJobStore()
            record = make_record()
            record.deadline = JobDeadline(seconds=40.1, wave_seconds=10, lane_waves=4)
            await admit(store, record)
            await execute_job(store, Rescheduling(), record.id, deadline_seconds=30)
            return await store.get(record.id)

        record = asyncio.run(scenario())

        assert record.status == "failed" and record.failure.kind == "deadline"
        assert record.deadline is not None
        assert abs(record.deadline.seconds - 0.1) < 1e-6
        assert record.deadline.lane_waves == 0

    def test_a_report_the_record_refuses_fails_the_job(self, caplog):
        """A report that does not answer the job's selection is refused by the
        record. The job ends ``failed`` with the generic message, so it frees
        its slot and its stream ends, rather than staying ``running``."""

        class ForeignReportRunner(StubPipelineRunner):
            async def run(self, job, on_node):
                outcome = await super().run(job, on_node)
                return PipelineCompleted(
                    report=outcome.report.model_copy(update={"analyses": []})
                )

        with caplog.at_level(logging.ERROR, logger="katra.jobs"):
            record = self.run_with(ForeignReportRunner())

        assert record is not None
        assert record.status == "failed"
        assert record.error == GENERIC_FAILURE_MESSAGE
        assert record.report is None
        assert "refused its outcome" in caplog.text

    def test_a_completed_job_logs_its_use_of_the_catalog(self, caplog):
        """The job store keeps no history, so the log is where the figures go."""

        class CatalogRunner(StubPipelineRunner):
            async def run(self, job, on_node):
                outcome = await super().run(job, on_node)
                record = AssertionRecord(
                    scope_rule_version=SCOPE_RULE_VERSION,
                    proposed=0,
                    catalog=AssertionCatalog(),
                    projections=[],
                )
                return PipelineCompleted(
                    report=outcome.report.model_copy(update={"assertions": record})
                )

        with caplog.at_level(logging.INFO, logger="katra.jobs"):
            record = self.run_with(CatalogRunner())

        (line,) = [
            entry.getMessage()
            for entry in caplog.records
            if "assertion use" in entry.getMessage()
        ]
        assert line.startswith(f"job {record.id} assertion use: ")
        assert json.loads(line.split(": ", 1)[1])["rows"] == 0

    def test_a_job_that_ran_no_pass_logs_no_use(self, caplog):
        with caplog.at_level(logging.INFO, logger="katra.jobs"):
            self.run_with(StubPipelineRunner())

        assert not any(
            "assertion use" in entry.getMessage() for entry in caplog.records
        )

    def test_stub_runner_completes_with_report(self):
        record = self.run_with(StubPipelineRunner())
        assert record.status == "completed"
        assert record.report is not None
        assert record.report.job.id == record.id
        node_events = [e.node for e in record.events if e.kind == "node"]
        assert node_events == list(StubPipelineRunner.nodes)
        assert record.events[-1].status == "completed"

    def test_stub_report_references_every_source_it_was_given(self):
        import hashlib

        record = self.run_with(StubPipelineRunner())
        ref = record.report.input

        assert [r.label for r in ref.sources] == [s.label for s in record.sources]
        assert (
            ref.sources[0].sha256
            == hashlib.sha256(record.sources[0].text.encode("utf-8")).hexdigest()
        )
        # Recomputable from the report alone: the aggregate is taken over the
        # refs, which the report carries.
        assert ref.source_sha256 == InputRef.aggregate_digest(ref.sources)

    def test_rejection_embeds_validation_issues(self):
        record = self.run_with(RejectingRunner())
        assert record.status == "rejected"
        assert record.report is None
        assert [issue.code for issue in record.validation_issues] == ["no-trust-zones"]

    def test_runner_exception_fails_closed_with_generic_error(self):
        record = self.run_with(FailingRunner())
        assert record.status == "failed"
        assert record.error == GENERIC_FAILURE_MESSAGE
        assert "hunter2" not in record.error
        assert record.report is None

    def test_a_failed_model_call_stores_its_kind_and_place(self):
        """The record holds the kind and the place of the failed call, and no
        text of the provider."""
        record = self.run_with(FailedCallRunner())
        assert record.status == "failed"
        assert record.error == GENERIC_FAILURE_MESSAGE
        assert record.failure == JobFailure(kind=FailureKind.NETWORK, place=TEST_PLACE)
        assert "hunter2" not in record.model_dump_json()

    def test_a_critic_that_did_not_reconcile_stores_its_framework_and_node(self):
        """The record names the kind, the framework and the re-ask node, and
        no draft ID or other text of the model."""
        from tests.factories import CriticFailedRunner

        record = self.run_with(CriticFailedRunner())
        assert record.status == "failed"
        assert record.error == GENERIC_FAILURE_MESSAGE
        assert record.failure == JobFailure(
            kind="critic_unreconciled", framework="stride", node="recritic_stride"
        )
        assert "hunter2" not in record.model_dump_json()

    def test_a_critic_over_its_batch_limit_stores_the_framework_node_and_count(self):
        from tests.factories import BatchLimitRunner

        record = self.run_with(BatchLimitRunner())
        assert record.status == "failed"
        assert record.error == GENERIC_FAILURE_MESSAGE
        assert record.failure == JobFailure(
            kind="critic_batch_limit",
            framework="stride",
            node="critic_stride",
            draft_count=201,
        )

    @pytest.mark.parametrize(
        "kind", ["truncated", "content_filter", "empty_answer", "invalid_answer"]
    )
    def test_a_failed_model_answer_stores_its_kind_and_place(self, kind):
        """The record holds the kind and the place of the node whose answer
        ended the run, and no text of the model."""
        from tests.factories import ANSWER_FAILED_NODE, AnswerFailedRunner

        record = self.run_with(AnswerFailedRunner(kind))
        assert record.status == "failed"
        assert record.error == GENERIC_FAILURE_MESSAGE
        assert record.failure == JobFailure(
            kind=kind, place=replace(TEST_PLACE, node=ANSWER_FAILED_NODE)
        )
        assert "hunter2" not in record.model_dump_json()

    def test_a_failure_that_is_no_model_call_stores_no_failure(self):
        assert self.run_with(FailingRunner()).failure is None

    def test_a_graph_that_raised_mid_run_keeps_a_larger_reservation(self):
        """The runs that finished are a floor on the spend: the raising node's
        own call is not among them. So the reservation stays where it is the
        larger figure, and a bound that must hold before anything is spent
        errs upward. `transition` states the rule."""
        record = self.run_with(MidGraphFailingRunner(tokens=1), reserved=3_857)
        assert record.status == "failed"
        assert record.error == GENERIC_FAILURE_MESSAGE
        assert "provider refused" not in record.error
        assert record.measured_tokens == 3_857

    def test_a_graph_that_raised_mid_run_settles_to_a_larger_floor(self):
        """A job that fails mid-run settles to its measured tokens where they
        are larger than its reservation: a small job reserves 3,857 tokens while
        its instructions alone are about 456,000."""
        record = self.run_with(MidGraphFailingRunner(tokens=456_000), reserved=3_857)
        assert record.status == "failed"
        assert record.measured_tokens == 456_000


class TestJobDeadline:
    """The one bound on a job as a whole (wayfinder #61).

    The per-call knobs compose to a worst case in the hours while each is
    individually respected. Without a job deadline, the tail is a product of
    numbers nobody chose, and a wedged run holds ``running`` until the process
    dies.
    """

    def test_a_wedged_run_fails_at_the_deadline_instead_of_hanging(self):
        record = TestExecuteJob.run_with(HangingRunner(), deadline_seconds=0.05)
        assert record.status == "failed"
        assert record.report is None

    def test_the_deadline_actually_stops_the_work(self):
        """Marking the job failed is not the same as freeing the worker."""
        runner = HangingRunner()
        TestExecuteJob.run_with(runner, deadline_seconds=0.05)
        assert runner.cancelled

    def test_a_deadline_failure_says_so_rather_than_reading_as_a_crash(self):
        """Distinct from the generic message, and it names no internals.

        "internal error" would send a caller straight back to retry an identical
        submission against an identical bound; the deadline is a fact about this
        deployment's configuration, not about how the pipeline is built.
        """
        record = TestExecuteJob.run_with(HangingRunner(), deadline_seconds=0.05)
        assert record.error == DEADLINE_FAILURE_MESSAGE
        assert record.error != GENERIC_FAILURE_MESSAGE
        assert record.failure == JobFailure(kind="deadline")

    def test_the_nodes_that_landed_before_the_deadline_are_kept(self):
        """The partial progress is the diagnostic; it is not a partial report."""
        runner = HangingRunner(nodes=("extract", "validate", "prepare"))
        record = TestExecuteJob.run_with(runner, deadline_seconds=0.05)

        assert [e.node for e in record.events if e.kind == "node"] == [
            "extract",
            "validate",
            "prepare",
        ]
        assert record.report is None
        assert record.events[-1].status == "failed"

    def test_a_run_inside_the_deadline_is_untouched(self):
        record = TestExecuteJob.run_with(StubPipelineRunner(), deadline_seconds=30)
        assert record.status == "completed"
        assert record.report is not None

    @staticmethod
    def started_before(seconds: float, deadline_seconds: float) -> JobRecord:
        """Run a job whose place came ``seconds`` before its run starts."""

        class EarlierPlace(InMemoryJobStore):
            async def get(self, job_id):
                record = await super().get(job_id)
                if record is not None and record.status == "queued":
                    record.started_at = datetime.now(UTC) - timedelta(seconds=seconds)
                return record

        class SlowRunner(StubPipelineRunner):
            async def run(self, job, on_node):
                await asyncio.sleep(0.5)
                return await super().run(job, on_node)

        async def scenario():
            store = EarlierPlace()
            record = make_record()
            await admit(store, record)
            await execute_job(
                store,
                SlowRunner(),
                record.id,
                deadline_seconds=deadline_seconds,
            )
            return await store.get(record.id)

        return asyncio.run(scenario())

    def test_the_deadline_starts_when_the_job_takes_its_place(self):
        """ADR 0142: the deadline runs from ``started_at``, so a run whose
        place came earlier has less time left."""
        record = self.started_before(10, deadline_seconds=10.2)
        assert (record.status, record.error) == ("failed", DEADLINE_FAILURE_MESSAGE)

    def test_a_wait_in_the_queue_takes_no_time_from_the_deadline(self):
        """A job admitted long ago that took its place now has its whole
        deadline: ``created_at`` is not the start."""

        async def scenario():
            store = InMemoryJobStore()
            record = make_record()
            record.created_at = datetime.now(UTC) - timedelta(hours=1)
            await admit(store, record)
            await execute_job(
                store, StubPipelineRunner(), record.id, deadline_seconds=60
            )
            return await store.get(record.id)

        assert asyncio.run(scenario()).status == "completed"

    def test_a_job_with_no_place_does_not_run(self, caplog):
        """A job that holds no place waits for a claim, so no run can pass
        the install limit."""

        class NoPlace(InMemoryJobStore):
            async def get(self, job_id):
                record = await super().get(job_id)
                if record is not None:
                    record.started_at = None
                return record

        async def scenario():
            store = NoPlace()
            record = make_record()
            await admit(store, record)
            await execute_job(store, HangingRunner(), record.id, deadline_seconds=0.05)
            return await store.get(record.id)

        with caplog.at_level(logging.ERROR, logger="katra.jobs"):
            record = asyncio.run(scenario())
        assert record.status == "queued"
        assert "holds no place" in caplog.text


def _stopped(runner, *, early: bool = False, reserved: int = 0) -> JobRecord:
    """Run ``runner`` and request a stop: before the run starts where
    ``early``, else once the run reached its first await."""

    async def scenario():
        store = InMemoryJobStore()
        record = make_record()
        record.reserved_tokens = reserved
        await admit(store, record)
        stop = StopSignal()
        if early:
            stop.request()
        task = asyncio.create_task(
            execute_job(store, runner, record.id, deadline_seconds=30, stop=stop)
        )
        await asyncio.sleep(0.05)
        stop.request()
        await asyncio.wait_for(task, timeout=HANG_SECONDS)
        return await store.get(record.id)

    return asyncio.run(scenario())


class TestTheStop:
    """A person's stop takes the deadline's path and ends ``stopped`` (ADR 0109)."""

    def test_a_stop_ends_the_run_stopped_and_cancels_the_work(self):
        runner = HangingRunner(nodes=("extract", "validate"))
        record = _stopped(runner, reserved=3_857)
        assert runner.cancelled
        assert record.status == "stopped"
        assert record.error is None
        assert record.report is None
        assert [e.node for e in record.events if e.kind == "node"] == [
            "extract",
            "validate",
        ]
        assert record.events[-1].status == "stopped"
        # Nothing measured the cancelled graph, so the reservation stays.
        assert record.measured_tokens is None
        assert record.reserved_tokens == 3_857

    def test_a_stop_before_the_run_starts_stops_it_at_its_start(self):
        runner = HangingRunner()
        record = _stopped(runner, early=True)
        assert runner.cancelled
        assert [e.status for e in record.events if e.kind == "status"] == [
            "queued",
            "running",
            "stopped",
        ]

    def test_a_stop_after_the_run_returned_changes_nothing(self):
        record = _stopped(StubPipelineRunner())
        assert record.status == "completed"
        assert record.report is not None


@pytest.mark.parametrize(
    ("kind", "place"),
    [
        ("deadline", TEST_PLACE),
        ("critic_unreconciled", TEST_PLACE),
        (FailureKind.NETWORK, None),
        ("truncated", None),
        ("empty_answer", None),
    ],
)
def test_a_failure_names_a_place_exactly_when_a_call_or_answer_failed(kind, place):
    with pytest.raises(ValueError, match="names its place"):
        JobFailure(kind=kind, place=place)


@pytest.mark.parametrize(
    ("kind", "place", "framework", "node"),
    [
        ("critic_unreconciled", None, None, "recritic_stride"),
        ("critic_unreconciled", None, "stride", None),
        ("critic_batch_limit", None, None, "critic_stride"),
        ("deadline", None, "stride", "recritic_stride"),
        (FailureKind.NETWORK, TEST_PLACE, "stride", None),
    ],
)
def test_a_failure_names_a_framework_exactly_when_a_critic_did_not_reconcile(
    kind, place, framework, node
):
    with pytest.raises(ValueError, match="names its framework and node"):
        JobFailure(
            kind=kind,
            place=place,
            framework=framework,
            node=node,
            draft_count=1 if kind == "critic_batch_limit" else None,
        )


@pytest.mark.parametrize(
    ("kind", "framework", "node", "draft_count"),
    [
        ("critic_batch_limit", "stride", "critic_stride", None),
        ("critic_unreconciled", "stride", "recritic_stride", 5),
    ],
)
def test_a_failure_names_a_draft_count_exactly_when_a_critic_is_over_its_limit(
    kind, framework, node, draft_count
):
    with pytest.raises(ValueError, match="names its draft count"):
        JobFailure(kind=kind, framework=framework, node=node, draft_count=draft_count)


def test_the_checkpoint_of_a_report_holds_its_record_and_its_marks():
    report = sample_report().model_copy(
        update={
            "assertions": AssertionRecord(proposed=0, catalog=AssertionCatalog()),
            "unbased_controls": [],
            "unbased_attributes": [],
        }
    )

    held = Checkpoint.of_report(report)

    assert held.system_model == report.system_model
    assert held.assertions == report.assertions
    assert held.unbased_controls == report.unbased_controls
    assert held.unbased_attributes == report.unbased_attributes
