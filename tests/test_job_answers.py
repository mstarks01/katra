"""The job answer operations: one store in, saved answers, a started job or a
typed refusal out.

These tests drive :class:`~katra.job_answers.JobAnswers` over an
in-memory store and a stub runner, with no route between the test and the
rule. The ``/v1`` route tests hold the HTTP mapping of each refusal.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from katra import answer_state
from katra.account_model import Actor, Audience, FrameworkAccess
from katra.answer_sets import AnswerSet, SentAnswers
from katra.answer_state import (
    AlreadyResumed,
    Answers,
    SourcesOverLimit,
    StaleRevision,
)
from katra.brand import DEFAULT_BRAND
from katra.claims import FrameworkName, UnknownRef
from katra.critic_round import MAX_CRITIC_BATCHES
from katra.deployment import FrameworkNotCarried
from katra.errors import ConfigError
from katra.fact_answers import FactAnswer
from katra.fact_writes import LineageConflict, check_fact_answers
from katra.graph_api import RecordGraph
from katra.job_answers import (
    OWNER_FILE_GONE,
    YIELD_SECONDS,
    AnswersSaved,
    ClaimYield,
    DraftSaved,
    JobAnswers,
    NoCatalog,
    NoSuchJob,
    NotAdmitted,
    NotCompleted,
    Refused,
    RunnerUnavailable,
    Started,
    Submission,
)
from katra.job_deadline import DeadlinePolicy, waves
from katra.jobs import (
    ACCOUNT_DISABLED_MESSAGE,
    NEVER_STARTED_MESSAGE,
    Checkpoint,
    JobRecord,
    WorkStore,
)
from katra.links import LinkAnswer
from katra.owner_files import OwnerFile
from katra.readings import DIRECT_READING_LIFETIME, reading_mermaid
from katra.report import FrameworkSelection
from katra.selection import SelectionError
from katra.sources import ANSWERS_LABEL, Source, SourceLimits
from katra.sql_store import SqlJobStore
from tests.factories import (
    SEEDING_BUDGET,
    StubPipelineRunner,
    admit,
    held_image,
    held_reading,
    memory_store,
    reading_source,
    sample_selection,
    seed_account,
    valid_model,
)
from tests.test_pause import asking_job, held, waiting
from tests.test_questions import TestTheRoutes

OWNER = "alice"
ROOMY = SourceLimits(max_total_bytes=100_000, max_sources=10)
#: What the deployment under test carries, in its config order.
CARRIED: tuple[FrameworkName, ...] = ("stride", "asvs")
#: The complete selection of each carried package, as a submission lists it.
PICKED = (
    FrameworkSelection(name="stride"),
    FrameworkSelection(name="asvs", options={"level": 2}),
)
#: The fact the completed report of :meth:`TestTheRoutes.completed` asks.
ASKED = (valid_model().data_flows[1].id, "encryption_in_transit", "", "", "", "")


class Starts:
    """Records each start the operations ask for."""

    def __init__(self) -> None:
        self.started: list[tuple[JobRecord, object]] = []

    def __call__(self, record: JobRecord, runner: object) -> None:
        self.started.append((record, runner))


class OpenAccess:
    """Framework Restrictions that hold none: each owner is a member who can
    run each carried framework (ADR 0148)."""

    async def framework_access(self, owner_id: str) -> FrameworkAccess:
        return FrameworkAccess(role="member", teams=frozenset(), restrictions={})


def operations(
    store: WorkStore,
    *,
    ceiling: int = 100,
    catalog: bool = True,
    runner_for=None,
    places: int = 100,
) -> JobAnswers:
    runner = StubPipelineRunner()
    return JobAnswers(
        store=store,
        runner_for=runner_for or (lambda selection, entry: runner),
        limits=ROOMY,
        ceiling=ceiling,
        budget=SEEDING_BUDGET,
        places=places,
        deadline=DeadlinePolicy(30.0, 0.0),
        carried_frameworks=CARRIED,
        audiences=OpenAccess(),
        carries_catalog=catalog,
        gate=None,
        surface="web",
    )


def first_early_key(answers: JobAnswers, job: str) -> tuple[str, ...]:
    payload = asyncio.run(answers.questions(job, OWNER))
    return tuple(payload["early_questions"][0]["key"])


class TestReadingAJob:
    def test_a_foreign_or_missing_job_reads_the_same(self):
        store = memory_store()
        job = waiting(store)
        answers = operations(store)
        with pytest.raises(NoSuchJob):
            asyncio.run(answers.questions("job-nobody", OWNER))
        with pytest.raises(NoSuchJob):
            asyncio.run(answers.questions(job, "mallory"))

    def test_a_running_job_has_no_report_to_ask_about(self):
        store = memory_store()
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id=OWNER,
            sources=list(valid_model_sources()),
            frameworks=sample_selection(),
        )
        record.transition("running")
        asyncio.run(admit(store, record))
        with pytest.raises(NotCompleted) as refused:
            asyncio.run(operations(store).questions(record.id, OWNER))
        assert refused.value.status == "running"

    def test_a_waiting_job_asks_its_early_questions(self):
        store = memory_store()
        job = waiting(store)
        payload = asyncio.run(operations(store).questions(job, OWNER))
        assert payload["early_questions"]
        assert payload["revision"] == 0
        assert payload["fact_questions"] == []

    def test_a_waiting_job_reads_one_graph_of_its_model_with_no_catalog(
        self, monkeypatch
    ):
        """The detected facts, the hues and the carried answers read one graph
        of the model of the checkpoint with no catalog."""
        given = []
        scope = Checkpoint.scope_graph

        class Counted(RecordGraph):
            def __init__(self, model, catalog, **held):
                if catalog is None:
                    given.append(model)
                super().__init__(model, catalog, **held)

        def counted(checkpoint):
            given.append(checkpoint.system_model)
            return scope(checkpoint)

        monkeypatch.setattr(answer_state, "RecordGraph", Counted)
        monkeypatch.setattr(Checkpoint, "scope_graph", counted)
        store = memory_store()
        job = waiting(store)
        payload = asyncio.run(operations(store).questions(job, OWNER))

        assert payload["detected_facts"]
        assert payload["element_hues"]
        assert len(given) == 1

    def test_a_finished_job_reads_its_report_and_projects_no_model_again(
        self, monkeypatch
    ):
        """The questions of a finished job read the graph of its Report, whose
        model holds the projection of its catalog already."""
        extracted = []
        graph = RecordGraph.of_extracted

        def counted(model, catalog):
            extracted.append(model)
            return graph(model, catalog)

        monkeypatch.setattr(RecordGraph, "of_extracted", counted)
        store = memory_store()
        job = TestTheRoutes().completed(store)
        payload = asyncio.run(operations(store).questions(job, OWNER))

        assert "corrected_findings" in payload
        assert extracted == []


class TestAnsweringAWaitingJob:
    def test_a_save_writes_the_answers_and_starts_nothing(self):
        store = memory_store()
        job = waiting(store)
        answers = operations(store)
        key = first_early_key(answers, job)
        starts = Starts()
        outcome = asyncio.run(
            answers.answer(
                job,
                OWNER,
                Answers(
                    given=SentAnswers(facts=(FactAnswer(key=key, value="unknown"),)),
                    save=True,
                    skips=(),
                    revision=0,
                ),
                start=starts,
                caller_role="member",
            )
        )
        assert outcome == AnswersSaved(job_id=job)
        assert starts.started == []
        record = asyncio.run(store.get(job))
        assert record is not None
        assert record.revision == 1
        assert [fact.key for fact in record.answers.facts] == [key]

    def test_a_continue_starts_the_resumed_job(self):
        store = memory_store()
        job = waiting(store)
        answers = operations(store)
        starts = Starts()
        outcome = asyncio.run(
            answers.answer(
                job,
                OWNER,
                Answers(given=SentAnswers(), save=False, skips=(), revision=0),
                start=starts,
                caller_role="member",
            )
        )
        assert isinstance(outcome, Started)
        [(record, _)] = starts.started
        assert record.id == outcome.job_id
        assert record.resumption is not None
        assert record.resumption.parent_id == job
        assert not record.resumption.follow_up
        assert asyncio.run(store.resumed_by(job, OWNER)) == record.id

    def test_a_link_answer_needs_a_catalog_before_any_read(self):
        store = memory_store()
        answers = operations(store, catalog=False)
        given = SentAnswers(
            links=(LinkAnswer(principal="shopper accounts", element="none"),)
        )
        with pytest.raises(NoCatalog):
            asyncio.run(
                answers.answer(
                    "job-nobody",
                    OWNER,
                    Answers(given=given, save=False, skips=(), revision=0),
                    start=Starts(),
                    caller_role="member",
                )
            )

    def test_an_empty_save_is_refused_in_the_rules_own_words(self):
        store = memory_store()
        job = waiting(store)
        with pytest.raises(Refused, match="answers, skips or takes back at least one"):
            asyncio.run(
                operations(store).answer(
                    job,
                    OWNER,
                    Answers(given=SentAnswers(), save=True, skips=(), revision=0),
                    start=Starts(),
                    caller_role="member",
                )
            )

    def test_an_answer_read_off_an_older_revision_is_refused_and_starts_nothing(self):
        store = memory_store()
        job = waiting(store)
        answers = operations(store)
        key = first_early_key(answers, job)
        saved = Answers(
            given=SentAnswers(facts=(FactAnswer(key=key, value="unknown"),)),
            save=True,
            skips=(),
            revision=0,
        )
        asyncio.run(
            answers.answer(job, OWNER, saved, start=Starts(), caller_role="member")
        )
        starts = Starts()
        with pytest.raises(StaleRevision):
            asyncio.run(
                answers.answer(
                    job,
                    OWNER,
                    Answers(given=SentAnswers(), save=False, skips=(), revision=0),
                    start=starts,
                    caller_role="member",
                )
            )
        assert starts.started == []
        assert asyncio.run(store.resumed_by(job, OWNER)) is None

    def test_a_save_of_skips_alone_is_kept_and_listed(self):
        store = memory_store()
        job = waiting(store)
        answers = operations(store)
        key = first_early_key(answers, job)
        outcome = asyncio.run(
            answers.answer(
                job,
                OWNER,
                Answers(
                    given=SentAnswers(),
                    save=True,
                    skips=(key,),
                    presented=(key,),
                    revision=0,
                ),
                start=Starts(),
                caller_role="member",
            )
        )
        assert outcome == AnswersSaved(job_id=job)
        payload = asyncio.run(answers.questions(job, OWNER))
        assert [tuple(q["key"]) for q in payload["skipped_early"]] == [key]
        assert key not in {tuple(q["key"]) for q in payload["early_questions"]}

    def test_a_save_after_the_start_is_refused(self):
        store = memory_store()
        job = waiting(store)
        answers = operations(store)
        key = first_early_key(answers, job)
        asyncio.run(
            answers.answer(
                job,
                OWNER,
                Answers(given=SentAnswers(), save=False, skips=(), revision=0),
                start=Starts(),
                caller_role="member",
            )
        )
        with pytest.raises(AlreadyResumed):
            asyncio.run(
                answers.answer(
                    job,
                    OWNER,
                    Answers(
                        given=SentAnswers(),
                        save=True,
                        skips=(key,),
                        presented=(key,),
                        revision=0,
                    ),
                    start=Starts(),
                    caller_role="member",
                )
            )

    def test_answers_over_the_input_limits_start_nothing(self):
        store = memory_store()
        job = waiting(store)
        tight = replace(
            operations(store), limits=SourceLimits(max_total_bytes=10, max_sources=10)
        )
        key = first_early_key(tight, job)
        starts = Starts()
        with pytest.raises(SourcesOverLimit, match="bytes"):
            asyncio.run(
                tight.answer(
                    job,
                    OWNER,
                    Answers(
                        given=SentAnswers(
                            facts=(FactAnswer(key=key, value="unknown"),)
                        ),
                        save=False,
                        skips=(),
                        revision=0,
                    ),
                    start=starts,
                    caller_role="member",
                )
            )
        assert starts.started == []


class TestAnsweringAReport:
    def test_an_answer_starts_the_one_follow_up(self):
        store = memory_store()
        job = TestTheRoutes().completed(store)
        starts = Starts()
        outcome = asyncio.run(
            operations(store).answer(
                job,
                OWNER,
                Answers(
                    given=SentAnswers(facts=(FactAnswer(key=ASKED, value="TLS 1.3"),)),
                    save=False,
                    skips=(),
                    revision=None,
                ),
                start=starts,
                caller_role="member",
            )
        )
        assert isinstance(outcome, Started)
        [(record, _)] = starts.started
        assert record.resumption is not None and record.resumption.follow_up

    def test_a_draft_is_kept_with_its_next_revision(self):
        store = memory_store()
        job = TestTheRoutes().completed(store)
        outcome = asyncio.run(
            operations(store).answer(
                job,
                OWNER,
                Answers(
                    given=SentAnswers(facts=(FactAnswer(key=ASKED, value="TLS 1.3"),)),
                    save=True,
                    skips=(),
                    revision=0,
                ),
                start=Starts(),
                caller_role="member",
            )
        )
        record = asyncio.run(store.get(job))
        assert record is not None
        assert outcome == DraftSaved(job_id=job, revision=1, draft=record.draft)
        assert [fact.key for fact in record.draft.facts] == [ASKED]

    def test_a_correction_needs_a_final_report(self):
        store = memory_store()
        job = TestTheRoutes().completed(store)
        with pytest.raises(Refused, match="final"):
            asyncio.run(
                operations(store).correct(
                    job, OWNER, [FactAnswer(key=ASKED, value="TLS 1.3")], revision=0
                )
            )

    def test_a_fact_the_report_does_not_hold_is_refused(self):
        store = memory_store()
        job = TestTheRoutes().completed(store)
        wrong = (ASKED[0], "exposure", "", "", "", "")
        with pytest.raises(Refused, match=r"facts\[0\]: no attribute"):
            asyncio.run(
                operations(store).answer(
                    job,
                    OWNER,
                    Answers(
                        given=SentAnswers(
                            facts=(FactAnswer(key=wrong, value="internal"),)
                        ),
                        save=False,
                        skips=(),
                        revision=None,
                    ),
                    start=Starts(),
                    caller_role="member",
                )
            )


class TestAmending:
    def test_an_amendment_starts_a_job_that_asks_again_and_carries_the_answers(
        self,
    ):
        store = memory_store()
        job = waiting(store)
        answers = operations(store)
        key = first_early_key(answers, job)
        asyncio.run(
            answers.answer(
                job,
                OWNER,
                Answers(
                    given=SentAnswers(facts=(FactAnswer(key=key, value="unknown"),)),
                    save=True,
                    skips=(),
                    revision=0,
                ),
                start=Starts(),
                caller_role="member",
            )
        )
        starts = Starts()
        outcome = asyncio.run(
            answers.amend(
                job,
                OWNER,
                "The web app also calls a payment gateway.",
                revision=1,
                start=starts,
                caller_role="member",
            )
        )
        assert isinstance(outcome, Started)
        [(record, _)] = starts.started
        assert record.amends == job
        assert record.ask_questions and record.resumption is None
        assert [fact.key for fact in record.carried.facts] == [key]
        assert record.sources[-1].label.startswith("Amendment")

    def test_a_stale_amendment_is_refused(self):
        store = memory_store()
        job = waiting(store)
        answers = operations(store)
        key = first_early_key(answers, job)
        asyncio.run(
            answers.answer(
                job,
                OWNER,
                Answers(
                    given=SentAnswers(),
                    save=True,
                    skips=(key,),
                    presented=(key,),
                    revision=0,
                ),
                start=Starts(),
                caller_role="member",
            )
        )
        starts = Starts()
        with pytest.raises(StaleRevision):
            asyncio.run(
                answers.amend(
                    job,
                    OWNER,
                    "More text.",
                    revision=0,
                    start=starts,
                    caller_role="member",
                )
            )
        assert starts.started == []


def submission(**changes) -> Submission:
    """A complete submission of every carried framework, in config order."""
    return Submission(
        **{"sources": valid_model_sources(), "frameworks": PICKED} | changes
    )


class TestSubmitting:
    """The one submission of a new job, for both HTTP surfaces (ADR 0077)."""

    def submit(self, answers: JobAnswers, submission: Submission) -> JobRecord:
        starts = Starts()
        asyncio.run(seed_account(answers.store, OWNER))
        started = asyncio.run(
            answers.submit(OWNER, submission, start=starts, caller_role="member")
        )
        assert isinstance(started, Started)
        assert [record.id for record, _ in starts.started] == [started.job_id]
        record = asyncio.run(answers.store.get(started.job_id))
        assert record is not None
        return record

    def test_the_admission_writes_the_deadline_of_the_job_in_its_record(self):
        """ADR 0174: the deadline is the base deadline and an allowance for
        each wave beyond the one-call path, from the job's own plan."""
        answers = replace(
            operations(memory_store()), deadline=DeadlinePolicy(30.0, 10.0)
        )

        record = self.submit(answers, submission(frameworks=PICKED))

        assert record.deadline is not None
        assert record.deadline.seconds == 30.0 + 10.0 * (
            record.deadline.lane_waves
            + 2 * max(0, waves(len(PICKED) * MAX_CRITIC_BATCHES) - 1)
        )

    @pytest.mark.parametrize("picked", [PICKED, tuple(reversed(PICKED))])
    def test_the_blocks_follow_the_config_order_whatever_order_was_sent(self, picked):
        """ADR 0102: the report's blocks are in ``config/frameworks.toml`` order."""
        record = self.submit(operations(memory_store()), submission(frameworks=picked))
        assert record.selection() == CARRIED
        assert record.frameworks == list(PICKED)

    def test_a_selection_the_install_cannot_run_is_refused_before_an_owner_exists(
        self,
    ):
        store = memory_store()
        twice = (PICKED[0], PICKED[0])
        with pytest.raises(SelectionError, match="repeats stride"):
            self.submit(operations(store), submission(frameworks=twice))
        assert asyncio.run(store.owned_jobs(OWNER)) == []

    def test_an_answers_source_of_the_callers_own_is_refused(self):
        forged = Source(kind="answers", label=ANSWERS_LABEL, text="shoppers: web-app")
        with pytest.raises(Refused, match="this service composes"):
            self.submit(
                operations(memory_store()),
                submission(sources=[*valid_model_sources(), forged]),
            )

    @pytest.mark.parametrize(
        ("sources", "rung"),
        [
            pytest.param([], "empty", id="empty"),
            pytest.param(
                [Source.description("x", label=f"Doc {n}") for n in range(11)],
                "count",
                id="count",
            ),
        ],
    )
    def test_sources_over_the_limits_are_refused_by_rung(self, sources, rung):
        with pytest.raises(SourcesOverLimit) as refused:
            self.submit(operations(memory_store()), submission(sources=sources))
        assert refused.value.breach.rung == rung

    def test_a_new_job_carries_the_earlier_jobs_answers(self):
        """ADR 0079: the new job keeps them apart from its own answers."""
        store = memory_store()
        answers = operations(store)
        saved = FactAnswer(
            key=("store:orders-db", "encryption_at_rest", "", "", "", ""), value="AES"
        )
        earlier = waiting(store, owner=OWNER)
        record = asyncio.run(store.get(earlier))
        asyncio.run(
            store.save(record.model_copy(update={"answers": AnswerSet(facts=(saved,))}))
        )

        child = self.submit(answers, submission(questions=True, answers_from=earlier))

        assert child.carried.facts == (saved,) and child.answers.empty
        assert child.amends is None, "it locks nothing"
        assert asyncio.run(store.resumed_by(earlier, OWNER)) is None

    def test_carried_answers_need_the_questions_on(self):
        store = memory_store()
        earlier = waiting(store, owner=OWNER)
        with pytest.raises(Refused, match="only an analysis that asks questions"):
            self.submit(operations(store), submission(answers_from=earlier))


class TestTheOneAdmission:
    def test_a_runner_that_cannot_build_holds_no_slot(self):
        store = memory_store()

        def unconfigured(selection, entry):
            raise ConfigError("KATRA_TIERS_FILE is unset")

        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id=OWNER,
            sources=list(valid_model_sources()),
            frameworks=sample_selection(),
        )
        starts = Starts()
        with pytest.raises(RunnerUnavailable):
            asyncio.run(
                operations(store, runner_for=unconfigured).admit(record, start=starts)
            )
        assert asyncio.run(store.get(record.id)) is None
        assert starts.started == []

    def test_an_owner_at_the_ceiling_is_refused_and_nothing_starts(self):
        store = memory_store()
        asyncio.run(seed_account(store, OWNER))
        answers = operations(store, ceiling=1)
        first = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id=OWNER,
            sources=list(valid_model_sources()),
            frameworks=sample_selection(),
        )
        asyncio.run(answers.admit(first, start=Starts()))
        second = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id=OWNER,
            sources=list(valid_model_sources()),
            frameworks=sample_selection(),
        )
        starts = Starts()
        with pytest.raises(NotAdmitted) as refused:
            asyncio.run(answers.admit(second, start=starts))
        assert refused.value.admission.outcome == "at_ceiling"
        assert refused.value.admission.ceiling == 1
        assert starts.started == []


def new_job(owner_id: str = OWNER) -> JobRecord:
    return JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id=owner_id,
        sources=list(valid_model_sources()),
        frameworks=sample_selection(),
    )


class TestTheInstallQueue:
    """A job over the install limit waits, and a claim starts the oldest one
    through the one admission (ADRs 0142, 0153)."""

    def test_a_job_over_the_install_limit_waits_and_nothing_starts_it(self):
        store = memory_store()
        for owner in (OWNER, "bob"):
            asyncio.run(seed_account(store, owner))
        answers = operations(store, places=1)
        starts = Starts()
        asyncio.run(answers.admit(new_job(), start=starts))
        waiting = new_job("bob")
        started = asyncio.run(answers.admit(waiting, start=starts))
        assert started.status == "queued"
        assert [record.owner_id for record, _ in starts.started] == [OWNER]
        stored = asyncio.run(store.get(waiting.id))
        assert (stored.status, stored.started_at, stored.surface) == (
            "queued",
            None,
            "web",
        )

    def test_a_claim_starts_the_oldest_waiting_job_when_a_place_is_free(self):
        store = memory_store()
        for owner in (OWNER, "bob", "carol"):
            asyncio.run(seed_account(store, owner))
        answers = operations(store, places=1)
        first = new_job()
        asyncio.run(answers.admit(first, start=Starts()))
        older, younger = new_job("bob"), new_job("carol")
        for record in (older, younger):
            asyncio.run(answers.admit(record, start=Starts()))
        starts = Starts()
        assert asyncio.run(answers.claim(start=starts, yields=ClaimYield())) is False
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        assert asyncio.run(answers.claim(start=starts, yields=ClaimYield())) is True
        assert [record.id for record, _ in starts.started] == [older.id]
        assert asyncio.run(answers.claim(start=starts, yields=ClaimYield())) is False

    @staticmethod
    def other_app_waits_first():
        """A web job ends while an older ``/v1`` job and a newer web job
        wait. Gives the web app's answers, the store and the two jobs."""
        store = memory_store()
        for owner in (OWNER, "bob", "carol"):
            asyncio.run(seed_account(store, owner))
        web = operations(store, places=1)
        v1 = replace(web, surface="v1")
        first = new_job()
        asyncio.run(web.admit(first, start=Starts()))
        older, newer = new_job("bob"), new_job("carol")
        asyncio.run(v1.admit(older, start=Starts()))
        asyncio.run(web.admit(newer, start=Starts()))
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        return web, v1, store, older, newer

    def test_an_app_takes_the_place_after_the_other_app_leaves_it_15_seconds(self):
        web, _, store, older, newer = self.other_app_waits_first()
        now = [100.0]
        yields = ClaimYield(clock=lambda: now[0])
        starts = Starts()
        assert asyncio.run(web.claim(start=starts, yields=yields)) is False
        now[0] += YIELD_SECONDS - 1
        assert asyncio.run(web.claim(start=starts, yields=yields)) is False
        now[0] += 1
        assert asyncio.run(web.claim(start=starts, yields=yields)) is True
        assert [record.id for record, _ in starts.started] == [newer.id]
        assert asyncio.run(store.get(older.id)).started_at is None

    def test_the_other_app_takes_the_place_inside_the_15_seconds(self):
        web, v1, _, older, _ = self.other_app_waits_first()
        now = [100.0]
        yields = ClaimYield(clock=lambda: now[0])
        assert asyncio.run(web.claim(start=Starts(), yields=yields)) is False
        now[0] += YIELD_SECONDS - 1
        starts = Starts()
        assert asyncio.run(v1.claim(start=starts, yields=ClaimYield())) is True
        assert [record.id for record, _ in starts.started] == [older.id]

    @staticmethod
    def backlog_behind_the_other_app(jobs: int):
        """A web job holds the one place; an older ``/v1`` job waits, then
        ``jobs`` web jobs. Gives the web and ``/v1`` answers, the store, the
        ``/v1`` job and the running web job."""
        store = memory_store()
        for owner in (OWNER, "bob", "carol"):
            asyncio.run(seed_account(store, owner))
        web = operations(store, places=1)
        v1 = replace(web, surface="v1")
        first = new_job()
        asyncio.run(web.admit(first, start=Starts()))
        older = new_job("bob")
        asyncio.run(v1.admit(older, start=Starts()))
        for _ in range(jobs):
            asyncio.run(web.admit(new_job("carol"), start=Starts()))
        return web, v1, store, older, first

    @staticmethod
    def end(store, record) -> None:
        held = asyncio.run(store.get(record.id))
        for status in ("running", "rejected"):
            held.transition(status)
            asyncio.run(store.save(held))

    def claim(self, answers, yields):
        """One claim; gives the started record, or ``None``."""
        starts = Starts()
        asyncio.run(answers.claim(start=starts, yields=yields))
        return starts.started[0][0] if starts.started else None

    def test_a_pass_over_lasts_15_seconds_and_then_a_new_wait_starts(self):
        web, _, store, older, running = self.backlog_behind_the_other_app(3)
        now = [0.0]
        yields = ClaimYield(clock=lambda: now[0])
        self.end(store, running)
        assert self.claim(web, yields) is None
        now[0] = YIELD_SECONDS
        running = self.claim(web, yields)
        assert running is not None
        now[0] = 2 * YIELD_SECONDS - 1
        self.end(store, running)
        running = self.claim(web, yields)
        assert running is not None
        now[0] = 2 * YIELD_SECONDS
        self.end(store, running)
        assert self.claim(web, yields) is None
        now[0] = 3 * YIELD_SECONDS - 1
        assert self.claim(web, yields) is None
        now[0] = 3 * YIELD_SECONDS
        assert self.claim(web, yields) is not None
        assert asyncio.run(store.get(older.id)).started_at is None

    def test_the_other_app_gets_its_job_in_the_next_wait_after_it_comes_back(self):
        web, v1, store, older, running = self.backlog_behind_the_other_app(4)
        now = [0.0]
        yields = ClaimYield(clock=lambda: now[0])
        self.end(store, running)
        assert self.claim(web, yields) is None
        now[0] = YIELD_SECONDS
        running = self.claim(web, yields)
        assert running is not None
        now[0] = 2 * YIELD_SECONDS
        self.end(store, running)
        assert self.claim(web, yields) is None
        started = self.claim(v1, ClaimYield())
        assert started is not None and started.id == older.id

    def test_a_job_that_comes_back_to_the_queue_gets_a_full_new_wait(self):
        web, _, store, older, running = self.backlog_behind_the_other_app(2)
        now = [0.0]
        yields = ClaimYield(clock=lambda: now[0])
        self.end(store, running)
        assert self.claim(web, yields) is None
        assert asyncio.run(store.claim(1, "v1", pass_over=None)) == (
            older.id,
            "bob",
        )
        now[0] = 5.0
        assert self.claim(web, yields) is None
        asyncio.run(store.give_back(older.id))
        now[0] = YIELD_SECONDS + 1
        assert self.claim(web, yields) is None
        now[0] = 2 * YIELD_SECONDS
        assert self.claim(web, yields) is None
        now[0] = 2 * YIELD_SECONDS + 1
        assert self.claim(web, yields) is not None

    def test_a_new_oldest_job_of_the_other_app_starts_a_new_wait(self):
        store = memory_store()
        for owner in (OWNER, "bob", "carol"):
            asyncio.run(seed_account(store, owner))
        web = operations(store, places=1)
        v1 = replace(web, surface="v1")
        first = new_job()
        asyncio.run(web.admit(first, start=Starts()))
        oldest, next_oldest = new_job("bob"), new_job("bob")
        for record in (oldest, next_oldest):
            asyncio.run(v1.admit(record, start=Starts()))
        asyncio.run(web.admit(new_job("carol"), start=Starts()))
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        now = [100.0]
        yields = ClaimYield(clock=lambda: now[0])
        assert asyncio.run(web.claim(start=Starts(), yields=yields)) is False
        now[0] += YIELD_SECONDS - 1
        assert asyncio.run(store.fail_queued(oldest.id, "never_started"))
        assert asyncio.run(web.claim(start=Starts(), yields=yields)) is False
        now[0] += 1
        assert asyncio.run(web.claim(start=Starts(), yields=yields)) is False
        now[0] += YIELD_SECONDS - 1
        assert asyncio.run(web.claim(start=Starts(), yields=yields)) is True

    @pytest.mark.parametrize(
        "refusal",
        [
            FrameworkNotCarried("asvs"),
            ConfigError("KATRA_TIERS_FILE is unset"),
        ],
    )
    def test_a_claimed_job_this_deployment_cannot_run_never_starts(self, refusal):
        store = memory_store()
        for owner in (OWNER, "bob"):
            asyncio.run(seed_account(store, owner))
        full = operations(store, places=1)
        asyncio.run(full.admit(new_job("bob"), start=Starts()))
        waiting = new_job()
        asyncio.run(full.admit(waiting, start=Starts()))

        def cannot(selection, entry):
            raise refusal

        answers = operations(store, places=2, runner_for=cannot)
        starts = Starts()
        assert asyncio.run(answers.claim(start=starts, yields=ClaimYield())) is True
        assert starts.started == []
        failed = asyncio.run(store.get(waiting.id))
        assert (failed.status, failed.error, failed.measured_tokens) == (
            "failed",
            NEVER_STARTED_MESSAGE,
            0,
        )

    def test_a_store_error_at_a_claim_gives_the_place_back(self, monkeypatch):
        store = memory_store()
        for owner in (OWNER, "bob"):
            asyncio.run(seed_account(store, owner))
        full = operations(store, places=1)
        first = new_job("bob")
        asyncio.run(full.admit(first, start=Starts()))
        waiting = new_job()
        asyncio.run(full.admit(waiting, start=Starts()))
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        owned = store.owned

        async def broken(job_id, owner_id):
            monkeypatch.setattr(store, "owned", owned)
            raise OSError("the database went away")

        monkeypatch.setattr(store, "owned", broken)
        with pytest.raises(OSError):
            asyncio.run(full.claim(start=Starts(), yields=ClaimYield()))
        assert asyncio.run(store.get(waiting.id)).started_at is None
        starts = Starts()
        assert asyncio.run(full.claim(start=starts, yields=ClaimYield())) is True
        assert [record.id for record, _ in starts.started] == [waiting.id]

    def test_a_failed_give_back_is_logged_and_the_first_error_raises(
        self, monkeypatch, caplog
    ):
        """Where the give-back fails too, the job keeps its place until a
        restart. The log names the job, and the claim raises the error of
        the start."""
        store = memory_store()
        asyncio.run(seed_account(store, OWNER))
        answers = operations(store, places=1)
        waiting = new_job()
        asyncio.run(answers.admit(waiting, start=Starts()))
        asyncio.run(store.give_back(waiting.id))

        async def broken(*args):
            raise OSError("the database went away")

        async def no_give_back(job_id):
            raise RuntimeError("the database is still away")

        monkeypatch.setattr(store, "owned", broken)
        monkeypatch.setattr(store, "give_back", no_give_back)
        with (
            caplog.at_level(logging.ERROR, logger="katra.job_answers"),
            pytest.raises(OSError),
        ):
            asyncio.run(answers.claim(start=Starts(), yields=ClaimYield()))
        logged = (
            f"job {waiting.id} keeps its place until a restart: the give-back"
            " failed (RuntimeError)"
        )
        assert [record.message for record in caplog.records] == [logged]


class RestrictedAfterTheFirstRead:
    """The Framework Restrictions of ``store``, where a restriction of each
    carried framework to administrators commits just after the first read
    (ADR 0148)."""

    def __init__(self, store: SqlJobStore) -> None:
        self.store = store
        self.reads = 0

    async def framework_access(self, owner_id: str) -> FrameworkAccess | None:
        access = await self.store.audiences.framework_access(owner_id)
        self.reads += 1
        if self.reads == 1:
            nobody = Audience(teams=frozenset(), accounts=frozenset())
            for name in CARRIED:
                await self.store.audiences.change_restrictions({name: nobody}, Actor())
        return access


class FailsAfterTheFirstRead:
    """Framework Restrictions that hold none, whose reads after the first
    raise ``error``. With ``store``, the second read first fails each queued
    job as an account disable does, so the job moves before the admission
    fails it."""

    def __init__(self, error: BaseException, store: SqlJobStore | None = None) -> None:
        self.error = error
        self.store = store
        self.reads = 0

    async def framework_access(self, owner_id: str) -> FrameworkAccess:
        self.reads += 1
        if self.reads == 1:
            return await OpenAccess().framework_access(owner_id)
        if self.store is not None:
            for job_id, _ in await self.store.queued():
                await self.store.fail_queued(job_id, "account_disabled")
        raise self.error


class TestARestrictionBeforeTheRunStarts:
    """The check runs when a run starts (ADR 0148). A restriction that
    commits after the first check and before the start stops the run: the
    admitted job fails as never started and settles to zero."""

    @staticmethod
    def restricted_late(store: SqlJobStore) -> JobAnswers:
        return replace(operations(store), audiences=RestrictedAfterTheFirstRead(store))

    @staticmethod
    def assert_never_started(store: SqlJobStore) -> JobRecord:
        """The one job of ``OWNER`` that is not paused. It failed as never
        started and holds nothing."""
        [admitted] = [
            job
            for job in asyncio.run(store.owned_jobs(OWNER))
            if job.status != "awaiting-answers"
        ]
        record = asyncio.run(store.get(admitted.id))
        assert record is not None
        assert (record.status, record.error, record.measured_tokens) == (
            "failed",
            NEVER_STARTED_MESSAGE,
            0,
        )
        return record

    def test_a_submission_does_not_start(self):
        store = memory_store()
        asyncio.run(seed_account(store, OWNER))
        starts = Starts()
        with pytest.raises(FrameworkNotCarried):
            asyncio.run(
                self.restricted_late(store).submit(
                    OWNER, submission(), start=starts, caller_role="member"
                )
            )
        assert starts.started == []
        self.assert_never_started(store)

    def test_a_submission_of_a_session_that_acts_as_a_member_does_not_start(self):
        """The check before the start reads the caller's role too, so a
        restriction that commits after the first check stops the run of an
        administrator account whose session acts as a member (ADR 0139)."""
        store = memory_store()
        asyncio.run(seed_account(store, OWNER, role="administrator"))
        starts = Starts()
        with pytest.raises(FrameworkNotCarried):
            asyncio.run(
                self.restricted_late(store).submit(
                    OWNER, submission(), start=starts, caller_role="member"
                )
            )
        assert starts.started == []
        self.assert_never_started(store)

    @staticmethod
    def restrict_each_carried_framework(store: SqlJobStore) -> None:
        nobody = Audience(teams=frozenset(), accounts=frozenset())
        for name in CARRIED:
            asyncio.run(store.audiences.change_restrictions({name: nobody}, Actor()))

    def test_a_queued_job_of_a_session_that_acts_as_a_member_never_starts(self):
        """The claim reads the role that the job stores: the caller's role at
        the submission. So a restriction that commits while the job waits
        stops the queued job of an administrator account whose session acts
        as a member (ADR 0139)."""
        store = memory_store()
        asyncio.run(seed_account(store, "bob"))
        asyncio.run(seed_account(store, OWNER, role="administrator"))
        answers = replace(operations(store, places=1), audiences=store.audiences)
        running = asyncio.run(
            answers.submit("bob", submission(), start=Starts(), caller_role="member")
        )
        queued = asyncio.run(
            answers.submit(OWNER, submission(), start=Starts(), caller_role="member")
        )
        assert queued.status == "queued"
        self.restrict_each_carried_framework(store)
        first = asyncio.run(store.get(running.job_id))
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        starts = Starts()
        assert asyncio.run(answers.claim(start=starts, yields=ClaimYield())) is True
        assert starts.started == []
        self.assert_never_started(store)

    def test_a_continue_at_a_pause_of_a_session_that_acts_as_a_member_does_not_start(
        self,
    ):
        """The continue at a pause reads the role that the paused job stores,
        as the claim does."""
        store = memory_store()
        asyncio.run(seed_account(store, OWNER, role="administrator"))
        answers = replace(operations(store), audiences=store.audiences)
        started = asyncio.run(
            answers.submit(OWNER, submission(), start=Starts(), caller_role="member")
        )
        paused = asyncio.run(store.get(started.job_id))
        paused.continues_at_pause = True
        paused.transition("running")
        asyncio.run(store.save(paused))
        paused.checkpoint = held()
        paused.transition("awaiting-answers")
        asyncio.run(store.save(paused))
        self.restrict_each_carried_framework(store)
        starts = Starts()
        with pytest.raises(FrameworkNotCarried):
            asyncio.run(answers.continue_at_pause(paused.id, OWNER, start=starts))
        assert starts.started == []
        jobs = asyncio.run(store.owned_jobs(OWNER))
        assert [(job.id, job.status) for job in jobs] == [
            (paused.id, "awaiting-answers")
        ]

    def test_a_run_from_a_paused_job_does_not_start_and_the_job_stays_open(self):
        store = memory_store()
        job = waiting(store)
        starts = Starts()
        with pytest.raises(FrameworkNotCarried):
            asyncio.run(
                self.restricted_late(store).answer(
                    job, OWNER, Answers(revision=0), start=starts, caller_role="member"
                )
            )
        assert starts.started == []
        assert self.assert_never_started(store).resumption.parent_id == job
        assert asyncio.run(store.resumed_by(job, OWNER)) is None

    def test_an_amendment_does_not_start_and_the_job_stays_open(self):
        store = memory_store()
        job = waiting(store)
        starts = Starts()
        with pytest.raises(FrameworkNotCarried):
            asyncio.run(
                self.restricted_late(store).amend(
                    job,
                    OWNER,
                    "More text.",
                    revision=0,
                    start=starts,
                    caller_role="member",
                )
            )
        assert starts.started == []
        assert self.assert_never_started(store).amends == job
        assert asyncio.run(store.resumed_by(job, OWNER)) is None

    @pytest.mark.parametrize(
        "error", [OSError("the store is gone"), asyncio.CancelledError()]
    )
    def test_a_store_error_or_a_cancellation_in_the_check_fails_the_job(self, error):
        store = memory_store()
        asyncio.run(seed_account(store, OWNER))
        answers = replace(operations(store), audiences=FailsAfterTheFirstRead(error))
        starts = Starts()
        with pytest.raises(type(error)):
            asyncio.run(
                answers.submit(OWNER, submission(), start=starts, caller_role="member")
            )
        assert starts.started == []
        self.assert_never_started(store)

    def test_an_error_of_fail_queued_is_logged_and_the_check_error_raises(self, caplog):
        store = memory_store()
        asyncio.run(seed_account(store, OWNER))
        answers = replace(
            operations(store), audiences=FailsAfterTheFirstRead(OSError("gone"))
        )

        async def broken(job_id: str, error: str) -> bool:
            raise RuntimeError("the store is down")

        store.fail_queued = broken
        with (
            caplog.at_level(logging.ERROR, logger="katra.job_answers"),
            pytest.raises(OSError, match="gone"),
        ):
            asyncio.run(
                answers.submit(
                    OWNER, submission(), start=Starts(), caller_role="member"
                )
            )
        [job] = asyncio.run(store.owned_jobs(OWNER))
        assert [entry.message for entry in caplog.records] == [
            f"job {job.id} cannot start and did not fail (RuntimeError)"
        ]

    def test_a_job_that_another_writer_moved_stays_as_it_was_moved(self, caplog):
        store = memory_store()
        asyncio.run(seed_account(store, OWNER))
        audiences = FailsAfterTheFirstRead(OSError("the store is gone"), store=store)
        answers = replace(operations(store), audiences=audiences)
        with (
            caplog.at_level(logging.ERROR, logger="katra.job_answers"),
            pytest.raises(OSError),
        ):
            asyncio.run(
                answers.submit(
                    OWNER, submission(), start=Starts(), caller_role="member"
                )
            )
        [job] = asyncio.run(store.owned_jobs(OWNER))
        record = asyncio.run(store.get(job.id))
        assert record is not None
        assert (record.status, record.error) == ("failed", ACCOUNT_DISABLED_MESSAGE)
        assert [entry.message for entry in caplog.records] == [
            f"job {job.id} cannot start and did not fail"
        ]


def valid_model_sources():
    from katra.sources import Source
    from tests.factories import DESCRIPTION_TEXT

    return [Source.description(DESCRIPTION_TEXT, label="overview")]


class TestAContradictionIsNamed:
    """A refused lineage names the part and the ancestor, so a page can offer
    to answer both in one save (#1632)."""

    PART = UnknownRef(capability="oauth-client").key
    ANCESTOR = UnknownRef(capability="oauth").key

    def test_the_rule_names_the_part_and_the_ancestor(self):
        answers = [
            FactAnswer(key=self.ANCESTOR, value="no"),
            FactAnswer(key=self.PART, value="yes"),
        ]
        with pytest.raises(LineageConflict) as refused:
            check_fact_answers(answers, valid_model(), None)
        assert (refused.value.part, refused.value.ancestor) == ("oauth-client", "oauth")

    def test_the_refusal_carries_the_two_question_keys(self):
        def rule():
            raise LineageConflict("oauth-client", "oauth")

        with pytest.raises(Refused) as refused:
            JobAnswers._refusing(rule)
        assert refused.value.contradiction == (self.PART, self.ANCESTOR)
        assert "answer both" in str(refused.value)

    def test_another_refusal_adds_no_field(self):
        assert Refused("refused").fields() == {}

    def test_both_drivers_add_the_same_field_to_the_body(self):
        from katra import api
        from webapp import job_refusals

        refused = Refused("refused", (self.PART, self.ANCESTOR))
        request = SimpleNamespace(state=SimpleNamespace(brand=DEFAULT_BRAND))
        page = asyncio.run(job_refusals._refused(400, request, refused))
        problem = asyncio.run(api._refusal_response(400, None, refused))
        named = {"part": list(self.PART), "ancestor": list(self.ANCESTOR)}
        assert json.loads(page.body) == {"message": "refused", "contradiction": named}
        assert json.loads(problem.body)["contradiction"] == named
        assert json.loads(problem.body)["detail"] == "refused"


class TestReadingSources:
    """ADRs 0162, 0164: the server builds a ``diagram`` Source from the ID of
    a confirmed reading."""

    submit = TestSubmitting.submit

    def test_a_named_reading_is_a_diagram_source_with_its_field(self):
        store = memory_store()
        row = held_reading(store)
        record = self.submit(operations(store), submission(readings=[row.id]))
        source = record.sources[-1]
        assert (source.kind, source.label) == ("diagram", "Whiteboard")
        assert source.text == reading_mermaid(row.dfd)
        assert source.reading == row.source_reading()

    def test_a_files_reading_takes_the_file_name_as_its_label(self):
        store = memory_store()
        file = held_image(store, OWNER, name="Network diagram")
        row = held_reading(store, OWNER, owner_file_id=file.id)
        record = self.submit(operations(store), submission(readings=[row.id]))
        assert record.sources[-1].label == "Network diagram"
        assert record.sources[-1].owner_file_id is None

    def test_a_missing_draft_expired_or_foreign_reading_gets_one_refusal(self):
        store = memory_store()
        old = datetime.now(UTC) - DIRECT_READING_LIFETIME
        named = [
            "reading-" + "0" * 32,
            held_reading(store, state="draft").id,
            held_reading(store, created_at=old).id,
            held_reading(store, owner="bob").id,
        ]
        refusals = []
        for reading_id in named:
            with pytest.raises(Refused) as refused:
                self.submit(operations(store), submission(readings=[reading_id]))
            refusals.append(str(refused.value))
        assert refusals == [OWNER_FILE_GONE] * 4

    def test_a_repeated_reading_is_refused(self):
        store = memory_store()
        row = held_reading(store)
        with pytest.raises(Refused, match="twice"):
            self.submit(operations(store), submission(readings=[row.id] * 2))

    def test_more_readings_than_the_source_limit_are_refused_before_a_read(self):
        store = memory_store()
        named = ["reading-" + f"{n:032x}" for n in range(ROOMY.max_sources + 1)]
        with pytest.raises(SourcesOverLimit) as refused:
            self.submit(operations(store), submission(readings=named))
        assert refused.value.breach.rung == "count"

    def test_a_submitted_source_with_a_reading_is_refused(self):
        store = memory_store()
        forged = [*valid_model_sources(), reading_source()]
        with pytest.raises(Refused, match="reading"):
            self.submit(operations(store), submission(sources=forged))


def held_file(
    store,
    name: str = "Kickoff call",
    text: str = "Ana: the API uses mTLS.",
    owner: str = OWNER,
) -> OwnerFile:
    """An Owner File of ``owner`` in ``store``."""
    file = OwnerFile.create(owner_id=owner, name=name, kind="transcript", text=text)
    asyncio.run(seed_account(store, owner))
    assert asyncio.run(store.add_file(file, text, limit=100)) == "added"
    return file


class TestOwnerFileSources:
    """ADR 0119: a job copies each Owner File it names as a Source."""

    submit = TestSubmitting.submit

    def test_each_named_file_is_a_source_after_the_body(self):
        store = memory_store()
        file = held_file(store)
        record = self.submit(operations(store), submission(owner_files=[file.id]))
        assert [source.kind for source in record.sources] == [
            "description",
            "transcript",
        ]
        copy = record.sources[1]
        assert (copy.label, copy.text, copy.owner_file_id) == (
            file.name,
            "Ana: the API uses mTLS.",
            file.id,
        )
        assert copy.digest() == file.sha256
        assert record.sources[0].owner_file_id is None

    def test_a_file_alone_makes_a_job(self):
        store = memory_store()
        file = held_file(store)
        record = self.submit(
            operations(store), submission(sources=[], owner_files=[file.id])
        )
        assert [source.owner_file_id for source in record.sources] == [file.id]

    def test_a_deleted_file_and_another_owners_file_get_one_refusal(self):
        store = memory_store()
        gone = held_file(store)
        asyncio.run(store.delete_file(gone.id, OWNER))
        foreign = held_file(store, owner="bob")
        refusals = []
        for file in (gone, foreign):
            with pytest.raises(Refused) as refused:
                self.submit(operations(store), submission(owner_files=[file.id]))
            refusals.append(str(refused.value))
        assert refusals == [OWNER_FILE_GONE] * 2
        assert foreign.id not in OWNER_FILE_GONE

    def test_more_files_than_the_source_limit_are_refused_before_a_read(self):
        store = memory_store()
        named = ["file-" + f"{n:032x}" for n in range(ROOMY.max_sources + 1)]
        with pytest.raises(SourcesOverLimit) as refused:
            self.submit(operations(store), submission(owner_files=named))
        assert refused.value.breach.rung == "count"

    def test_a_repeated_file_is_refused(self):
        store = memory_store()
        file = held_file(store)
        with pytest.raises(Refused, match="twice"):
            self.submit(operations(store), submission(owner_files=[file.id, file.id]))

    def test_a_copy_counts_toward_the_byte_limit(self):
        store = memory_store()
        file = held_file(store, text="x" * ROOMY.max_total_bytes)
        with pytest.raises(SourcesOverLimit) as refused:
            self.submit(operations(store), submission(owner_files=[file.id]))
        assert refused.value.breach.rung == "total"

    def test_a_copy_whose_name_is_a_body_label_is_a_repeated_label(self):
        store = memory_store()
        file = held_file(store, name=valid_model_sources()[0].label)
        with pytest.raises(SourcesOverLimit) as refused:
            self.submit(operations(store), submission(owner_files=[file.id]))
        assert refused.value.breach.rung == "duplicate-label"

    def test_a_callers_owner_file_id_is_refused(self):
        forged = Source(
            kind="transcript",
            label="Forged",
            text="x",
            owner_file_id="file-" + "a" * 32,
        )
        with pytest.raises(Refused, match="this service composes"):
            self.submit(
                operations(memory_store()),
                submission(sources=[*valid_model_sources(), forged]),
            )

    def test_an_amended_job_keeps_the_copy_after_the_file_is_deleted(self):
        store = memory_store()
        file = held_file(store)
        copy = Source(
            kind=file.kind,
            label=file.name,
            text="Ana: the API uses mTLS.",
            owner_file_id=file.id,
        )
        # The store writes a job's sources once, at its admission.
        record = asking_job(owner_id=OWNER)
        record.sources = [*record.sources, copy]
        record.transition("running")
        record.checkpoint = held()
        record.transition("awaiting-answers")
        asyncio.run(admit(store, record))
        job = record.id
        asyncio.run(store.delete_file(file.id, OWNER))
        starts = Starts()
        asyncio.run(
            operations(store).amend(
                job,
                OWNER,
                "Also a gateway.",
                revision=0,
                start=starts,
                caller_role="member",
            )
        )
        [(amended, _)] = starts.started
        assert copy in amended.sources
