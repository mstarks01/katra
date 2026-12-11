"""The ``JobStore`` contract: every backend pair answers these the same way.

Each test gets its store from :func:`new_store`, which takes one parameter for
each backend pair. A new backend adds its parameter there and proves the same
behaviour as ``memory``. Read a store here only through the ``JobStore``
protocol, never through a private attribute or method.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast, get_args
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.pool import NullPool

from katra import jobs, sql_store, store_backends
from katra.account_model import Actor
from katra.answer_sets import (
    NO_ANSWERS,
    NO_SENT_ANSWERS,
    AnswerSet,
    SentAnswers,
)
from katra.budgets import BudgetPolicy, LimitOverride, spent_tokens
from katra.controls import (
    Control,
    ControlDocument,
    ControlLimits,
    EvidenceRefusal,
)
from katra.fact_answers import FactAnswer
from katra.file_writes import is_partial
from katra.images import Size
from katra.job_controls import (
    ControlFact,
    ControlFacts,
    CopiedControl,
    LeftOutScope,
)
from katra.jobs import (
    NEVER_STARTED_MESSAGE,
    NON_LOCKING_STATUSES,
    RECORD_FIELDS,
    RESTART_FAILURE_MESSAGE,
    TERMINAL_STATUSES,
    Admission,
    Checkpoint,
    DeleteRefusal,
    JobRecord,
    JobStatus,
    JobStore,
    Resumption,
    StatusMoved,
    Surface,
    UnreadableRecord,
    WorkStore,
    Yielded,
    envelope_parts,
    execute_job,
    readable,
    same_schema,
)
from katra.objects import (
    CorruptObject,
    FilesystemObjectStore,
    ObjectStore,
    build_object_store,
    evidence_key,
    file_key,
    object_key,
)
from katra.owner_files import OwnerFile
from katra.readings import (
    DIRECT_READING_LIFETIME,
    DfdEnd,
    TypedDfd,
    new_reading_id,
)
from katra.report import SCHEMA_VERSION, NodeRun, TokenUsage
from katra.sources import Source, text_digest
from katra.sql_store import DATABASES, SqlJobStore
from katra.store_backends import JOB_STORES, build_store
from katra.store_settings import StoreConfigError
from tests import test_resume
from tests.factories import (
    IMAGE_PNG,
    SEEDING_BUDGET,
    StubPipelineRunner,
    admit,
    dfd_element,
    dfd_flow,
    held_image,
    held_reading,
    memory_store,
    reading_row,
    sample_report,
    sample_selection,
    seed_account,
    valid_model,
)
from tests.memory_job_store import InMemoryJobStore
from tests.sql_stores import (
    OBJECT_ENVS,
    object_env,
    postgres_env,
    server_marks,
    sql_env,
)
from tests.test_controls import CONTROL_ID, copied_control
from tests.test_parsing import ISDIGIT_TRAPS
from tests.test_pause import waiting

POLICY = BudgetPolicy(
    window_seconds=3600,
    max_jobs_per_window=3,
    max_tokens_per_window=1000,
    global_max_tokens_per_window=2000,
)

#: A fact key the store keeps without reading it.
KEY = ("df-1", "encryption_in_transit", "", "", "", "")


#: The settings of a fresh ``sql`` store on each database, under a new
#: directory, with the named object store.
SQL_SETTINGS = {
    "sqlite+aiosqlite": sql_env,
    "postgresql+asyncpg": postgres_env,
}

#: Every backend pair the suite runs on: the job store, then the database and
#: the object store where the job store keeps objects. ``tests/test_backends.py``
#: checks these against the backend tables, so a new row needs a pair here.
BACKEND_PAIRS = (
    "memory",
    *(f"sql/{driver}/{objects}" for driver in SQL_SETTINGS for objects in OBJECT_ENVS),
)


def _param(pair: str):
    return pytest.param(pair, marks=server_marks(*pair.split("/")))


def _settings(request, tmp_path_factory, monkeypatch):
    """A maker of the settings of fresh stores of the pair ``request.param``,
    which keeps objects."""
    _, driver, objects = request.param.split("/")
    object_env(request, objects)
    # Each test runs each call in an event loop of its own, and a pooled
    # connection belongs to the loop that opened it. So the stores here keep
    # no pool. tests/test_postgres.py checks the pool of PostgreSQL.
    for name, database in DATABASES.items():
        monkeypatch.setitem(DATABASES, name, replace(database, pool=NullPool))
    settings = SQL_SETTINGS[driver]
    return lambda: settings(tmp_path_factory.mktemp("store"), objects)


@pytest.fixture(params=[_param(pair) for pair in BACKEND_PAIRS])
def new_store(request, tmp_path_factory, monkeypatch):
    """A maker of fresh stores of one backend pair."""
    if request.param == "memory":
        return InMemoryJobStore
    settings = _settings(request, tmp_path_factory, monkeypatch)
    return lambda: build_store(settings())


@pytest.fixture
def store(new_store):
    return new_store()


@pytest.fixture
def work_store(new_store):
    """A store of a pair that keeps Owner Files and Controls: each ``sql``
    pair. The in-memory store keeps only jobs (#2432)."""
    if new_store is InMemoryJobStore:
        pytest.skip("the in-memory store keeps no Owner File and no Control")
    return new_store()


class FailingDeletes:
    """An object store whose delete raises ``error`` for each key in ``failing``."""

    def __init__(self, objects: ObjectStore) -> None:
        self._objects = objects
        self.failing: set[str] = set()
        self.error: BaseException = PermissionError("the delete is refused")

    def __getattr__(self, name: str):
        return getattr(self._objects, name)

    async def delete(self, key: str) -> bool:
        if key in self.failing:
            raise self.error
        return await self._objects.delete(key)


#: The backend pairs whose job store keeps objects: each pair that names an
#: object store.
OBJECT_PAIRS = tuple(pair for pair in BACKEND_PAIRS if "/" in pair)


@pytest.fixture(params=[_param(pair) for pair in OBJECT_PAIRS])
def held(request, tmp_path_factory, monkeypatch):
    """A fresh store of a pair that keeps objects, and its object store, whose
    deletes a test can make fail."""
    env = _settings(request, tmp_path_factory, monkeypatch)()
    objects = FailingDeletes(build_object_store(env))
    return JOB_STORES[env["KATRA_JOB_STORE"]].build(env, objects), objects


class DeletingReads:
    """An object store that deletes the job of each key in ``deleting``
    through ``store`` before it reads that key: a delete that commits between
    the store's row read and its object read."""

    def __init__(self, objects: ObjectStore) -> None:
        self._objects = objects
        self.store: JobStore | None = None
        self.deleting: set[str] = set()

    def __getattr__(self, name: str):
        return getattr(self._objects, name)

    async def get(self, key: str) -> bytes | None:
        if key in self.deleting:
            owner_id, job_id, _ = key.split("/")
            assert self.store is not None
            assert isinstance(await self.store.delete(job_id, owner_id), int)
        return await self._objects.get(key)


class RestartingPuts:
    """An object store that runs the start's scan through ``store`` before
    each put: a start that commits between a save's row read and its row
    write."""

    def __init__(self, objects: ObjectStore) -> None:
        self._objects = objects
        self.store: JobStore | None = None

    def __getattr__(self, name: str):
        return getattr(self._objects, name)

    async def put(self, key: str, data: bytes) -> None:
        assert self.store is not None
        await self.store.fail_running("web")
        await self._objects.put(key, data)


@pytest.fixture(params=[_param(pair) for pair in OBJECT_PAIRS])
def restarting(request, tmp_path_factory, monkeypatch):
    """A fresh store of a pair that keeps objects, whose object store runs the
    start's scan before each put."""
    env = _settings(request, tmp_path_factory, monkeypatch)()
    objects = RestartingPuts(build_object_store(env))
    objects.store = JOB_STORES[env["KATRA_JOB_STORE"]].build(env, objects)
    return objects.store


@pytest.fixture(params=[_param(pair) for pair in OBJECT_PAIRS])
def racing(request, tmp_path_factory, monkeypatch):
    """A fresh store of a pair that keeps objects, and its object store, which
    can delete a job during a read."""
    env = _settings(request, tmp_path_factory, monkeypatch)()
    objects = DeletingReads(build_object_store(env))
    objects.store = JOB_STORES[env["KATRA_JOB_STORE"]].build(env, objects)
    return objects.store, objects


def new_record(
    subject: str = "alice", reserved: int = 0, surface: Surface | None = "web"
) -> JobRecord:
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id=subject,
        sources=[Source.description("a web app storing orders")],
        frameworks=sample_selection(),
        reserved_tokens=reserved,
    )
    record.surface = surface
    return record


async def reserving(
    store,
    rec,
    *,
    ceiling: int = 100,
    budget: BudgetPolicy = POLICY,
    places: int = 100,
) -> Admission:
    """Reserve ``rec``, and give its owner an account where it has none."""
    await seed_account(store, rec.owner_id)
    return await store.reserve(rec, ceiling=ceiling, budget=budget, places=places)


def reserve(
    store,
    rec,
    *,
    ceiling: int = 100,
    budget: BudgetPolicy = POLICY,
    places: int = 100,
):
    return asyncio.run(
        reserving(store, rec, ceiling=ceiling, budget=budget, places=places)
    )


def enrol(store, owner: str = "alice") -> None:
    """Give ``owner`` an account before a race, through a job that holds no
    slot, no token and no parent: a rejected job that measured nothing."""
    record = new_record(owner)
    record.transition("running")
    record.transition("rejected")
    asyncio.run(admit(store, record))


def completed(store, subject="alice", **create) -> str:
    """The ID of a completed job with a report, admitted to ``store``."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id=subject,
        sources=[Source.description("a web app storing orders")],
        frameworks=sample_selection(),
        **create,
    )
    record.transition("running")
    record.report = sample_report()
    record.transition("completed")
    asyncio.run(admit(store, record))
    return record.id


def follow_up(parent: str) -> JobRecord:
    """A report's follow-up of ``parent``, still queued."""
    return JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="alice",
        sources=[Source.description("a web app storing orders")],
        frameworks=sample_selection(),
        resumption=Resumption(
            parent_id=parent,
            checkpoint=Checkpoint(system_model=valid_model(), assertions=None),
            follow_up=True,
        ),
        parent_revision=0,
    )


def final(store, parent: str) -> str:
    """The ID of a completed follow-up of ``parent``: a final report."""
    return completed(store, resumption=follow_up(parent).resumption, parent_revision=0)


def amendment(parent: str, revision: int = 0) -> JobRecord:
    """A job an amendment of ``parent`` started, still queued."""
    return JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="alice",
        sources=[Source.description("a web app storing orders")],
        frameworks=sample_selection(),
        amends=parent,
        parent_revision=revision,
        ask_questions=True,
    )


class TestReadsAndSaves:
    def test_create_get_roundtrip(self, store):
        async def scenario():
            record = new_record()
            await admit(store, record)
            return await store.get(record.id)

        fetched = asyncio.run(scenario())
        assert fetched is not None
        assert fetched.status == "queued"

    def test_get_unknown_returns_none(self, store):
        assert asyncio.run(store.get("job-missing")) is None

    def test_reserve_get_roundtrip_keeps_the_record_queued(self, store):
        async def scenario():
            record = new_record()
            await admit(store, record)
            return await store.get(record.id)

        fetched = asyncio.run(scenario())
        assert fetched is not None
        assert fetched.status == "queued"

    def test_store_round_trips_a_resumed_job(self, store):
        # An owner ID is a part of each object key, so it takes that shape.
        record = test_resume.TestTheResumedRun().resumed_job()
        record.owner_id = "alice"
        record.resumption = record.resumption.model_copy(
            update={"parent_id": completed(store)}
        )
        record.parent_revision = 0
        asyncio.run(admit(store, record))
        assert asyncio.run(store.get(record.id)).resumption == record.resumption

    def test_owned_answers_none_for_a_foreign_job(self, store):
        """A foreign job and a missing one are the same answer, so a job id
        cannot be probed for existence."""

        async def scenario():
            record = new_record()
            await admit(store, record)
            return await store.owned(record.id, "mallory")

        assert asyncio.run(scenario()) is None

    def test_owned_leaves_the_report_behind(self, store):
        """The status and event routes read the envelope and never the
        analysis. Copying the report for them is the whole cost of a read, and
        a read carries none of the bounds admission does."""

        async def scenario():
            record = new_record()
            await admit(store, record)
            record.transition("running")
            await store.save(record)
            record.report = sample_report()
            record.transition("completed")
            await store.save(record)
            return await store.owned(record.id, "alice"), await store.get(record.id)

        trimmed, whole = asyncio.run(scenario())
        assert trimmed is not None and whole is not None
        assert trimmed.status == "completed"
        assert trimmed.report is None
        assert whole.report is not None, "get still answers with the whole record"

    def test_owned_leaves_the_checkpoint_and_the_resumption_behind(self, store):
        """A waiting job's checkpoint and a resumed job's parent checkpoint are
        each a whole model and catalog, and the envelope reads neither. The one
        route that needs a checkpoint asks for it by name."""

        parent = completed(store)

        async def scenario():
            held = Checkpoint(system_model=valid_model(), assertions=None)
            record = new_record()
            record.resumption = Resumption(
                follow_up=False, parent_id=parent, checkpoint=held
            )
            record.parent_revision = 0
            await admit(store, record)
            record.transition("running")
            await store.save(record)
            record.checkpoint = held
            record.transition("awaiting-answers")
            await store.save(record)
            return (
                await store.owned(record.id, "alice"),
                await store.checkpoint(record.id, "alice"),
                await store.checkpoint(record.id, "mallory"),
                await store.resumption(record.id, "alice"),
                await store.resumption(record.id, "mallory"),
            )

        envelope, asked, foreign, resumption, foreign_resumption = asyncio.run(
            scenario()
        )
        assert envelope is not None
        assert envelope.status == "awaiting-answers"
        assert envelope.checkpoint is None
        assert envelope.resumption is None
        assert asked is not None and asked.system_model == valid_model()
        assert foreign is None
        assert resumption is not None and resumption.parent_id == parent
        assert foreign_resumption is None

    def test_report_is_one_copy_and_rechecks_ownership(self, store):
        async def scenario():
            record = new_record()
            await admit(store, record)
            record.transition("running")
            await store.save(record)
            record.report = sample_report()
            record.transition("completed")
            await store.save(record)
            mine = await store.report(record.id, "alice")
            mine.system_model.external_entities.clear()
            return (
                mine,
                await store.report(record.id, "alice"),
                await store.report(record.id, "mallory"),
            )

        mutated, again, foreign = asyncio.run(scenario())
        assert again == sample_report(), "the caller's copy aliases nothing stored"
        assert mutated != again
        assert foreign is None

    def test_report_json_serializes_without_a_second_copy(self, store):
        async def scenario():
            record = new_record()
            await admit(store, record)
            record.transition("running")
            await store.save(record)
            record.report = sample_report()
            record.transition("completed")
            await store.save(record)
            return (
                await store.report_json(record.id, "alice"),
                await store.report_json(record.id, "mallory"),
            )

        mine, foreign = asyncio.run(scenario())
        assert isinstance(mine, dict) and mine
        assert foreign is None, "ownership is re-checked, not assumed of the caller"

    def test_report_json_answers_none_when_no_report_is_attached(self, store):
        async def scenario():
            record = new_record()
            await admit(store, record)
            return await store.report_json(record.id, "alice")

        assert asyncio.run(scenario()) is None

    def test_events_after_answers_the_unseen_events_as_copies(self, store):
        record = new_record()
        asyncio.run(admit(store, record))
        record.transition("running")
        asyncio.run(store.save(record))
        status, events = asyncio.run(store.events_after(record.id, 1))
        assert status == "running"
        assert [event.seq for event in events] == [2]
        events.clear()
        assert len(asyncio.run(store.events_after(record.id, 0))[1]) == 2
        assert asyncio.run(store.events_after("job-missing", 0)) is None

    def test_save_requires_existing_record(self, store):
        with pytest.raises(ValueError, match="does not exist"):
            asyncio.run(store.save(new_record()))

    def test_mutations_invisible_until_saved(self, store):
        async def scenario():
            record = new_record()
            await admit(store, record)
            record.transition("running")
            before_save = await store.get(record.id)
            await store.save(record)
            after_save = await store.get(record.id)
            return before_save.status, after_save.status

        assert asyncio.run(scenario()) == ("queued", "running")


class TestReserve:
    """The seam the per-caller concurrency ceiling is enforced through (#113).

    It lives on the store rather than beside the API so the ceiling is exactly
    as shared as the deployment's storage is: an in-process counter would be
    per-instance whatever backend was configured, so two instances would enforce
    double the configured number and reset it on every deploy.

    Counting and creating is **one** call (#505). There is no bare count to ask,
    so what these tests read is the count the reservation itself observed.
    """

    @pytest.fixture(autouse=True)
    def _stores(self, new_store):
        self.new_store = new_store

    def counts(self, statuses: list[JobStatus], subject: str = "alice") -> int:
        """How many jobs a fresh reservation for ``subject`` sees in flight."""

        async def scenario():
            store = self.new_store()
            for status in statuses:
                record = new_record()
                await admit(store, record)
                if status != "queued":
                    record.transition("running")
                    await store.save(record)
                if status not in ("queued", "running"):
                    record.transition(status)
                await store.save(record)
            probe = JobRecord.create(
                caller_role="member",
                assertion_pass=True,
                owner_id=subject,
                sources=[Source.description("an app")],
                frameworks=sample_selection(),
            )
            return (await admit(store, probe)).active

        return asyncio.run(scenario())

    def test_an_empty_store_holds_nothing_in_flight(self):
        assert self.counts([]) == 0

    @pytest.mark.parametrize("status", ["queued", "running"])
    def test_a_job_before_a_terminal_state_is_in_flight(self, status):
        assert self.counts([status]) == 1

    @pytest.mark.parametrize("status", ["completed", "failed", "rejected"])
    def test_a_terminal_job_is_not(self, status):
        # Every terminal state releases the slot, not just the happy one: a
        # failed run holds no provider capacity, and counting it would let a
        # burst of failures lock a caller out until the process restarted.
        assert self.counts([status]) == 0

    def test_only_the_named_subject_is_counted(self, store):
        async def scenario():
            seen = {}
            for owner in ("alice", "alice", "bob", "alice", "bob"):
                record = JobRecord.create(
                    caller_role="member",
                    assertion_pass=True,
                    owner_id=owner,
                    sources=[Source.description("an app")],
                    frameworks=sample_selection(),
                )
                seen[owner] = (await admit(store, record)).active
            return seen["alice"], seen["bob"]

        # alice's third reservation saw her first two; bob's second saw only his
        # first. One store, two budgets.
        assert asyncio.run(scenario()) == (2, 1)

    def test_an_unknown_subject_holds_nothing(self):
        assert self.counts(["queued"], subject="carol") == 0

    def test_the_count_follows_the_records_rather_than_a_counter(self):
        # The records are the truth. A maintained counter is a second copy that
        # drifts the moment one path that ends a job forgets to decrement it.
        assert self.counts(["running"]) == 1
        assert self.counts(["completed"]) == 0

    def test_a_reservation_at_the_ceiling_admits_nothing(self, store):
        async def scenario():
            await admit(store, new_record())
            refused = new_record()
            outcome = await store.reserve(
                refused, ceiling=1, budget=SEEDING_BUDGET, places=100
            )
            return outcome, await store.get(refused.id)

        outcome, stored = asyncio.run(scenario())
        assert outcome == Admission(
            outcome="at_ceiling",
            active=1,
            ceiling=1,
            max_owner_tokens=SEEDING_BUDGET.max_tokens_per_window,
        )
        # A refusal that still wrote the record would be a queue with extra
        # steps: the caller's place in the provider quota would be held anyway.
        assert stored is None

    def test_a_reservation_below_the_ceiling_is_admitted(self, store):
        async def scenario():
            await admit(store, new_record())
            record = new_record()
            return await store.reserve(
                record, ceiling=2, budget=SEEDING_BUDGET, places=100
            ), await store.get(record.id)

        outcome, stored = asyncio.run(scenario())
        assert outcome == Admission(
            outcome="admitted",
            active=1,
            ceiling=2,
            max_owner_tokens=SEEDING_BUDGET.max_tokens_per_window,
        )
        assert stored is not None

    def test_a_ceiling_another_subject_fills_does_not_refuse_this_one(self, store):
        async def scenario():
            for _ in range(3):
                await admit(store, new_record())
            bob = JobRecord.create(
                caller_role="member",
                assertion_pass=True,
                owner_id="bob",
                sources=[Source.description("an app")],
                frameworks=sample_selection(),
            )
            return await reserving(store, bob, ceiling=1, budget=SEEDING_BUDGET)

        assert asyncio.run(scenario()).outcome == "admitted"

    def test_a_duplicate_id_is_named_rather_than_raised(self, store):
        # The API mints the id, so this is a defect report and not a caller
        # error; it is distinct from at_ceiling so the API can answer 500
        # rather than 429 for it.
        async def scenario():
            record = new_record()
            await admit(store, record)
            return await store.reserve(
                record, ceiling=2, budget=SEEDING_BUDGET, places=100
            )

        assert asyncio.run(scenario()).outcome == "duplicate"

    def test_a_duplicate_is_settled_before_the_ceiling(self, store):
        # A record the store already holds is inside the budget already.
        # Counting it against the ceiling as well would report at_ceiling for
        # what is really a collision, and send a defect out as a 429.
        async def scenario():
            record = new_record()
            await admit(store, record)
            return await store.reserve(
                record, ceiling=1, budget=SEEDING_BUDGET, places=100
            )

        assert asyncio.run(scenario()).outcome == "duplicate"

    def test_simultaneous_reservations_never_exceed_the_ceiling(self, store):
        # The check-then-act race, run at a barrier: every task is released at
        # the same moment and they contend for one slot. Two calls -- a count
        # then a create -- would let all of them read 0 before any wrote.
        enrol(store)

        async def scenario():
            start = asyncio.Event()

            async def contend():
                await start.wait()
                return await store.reserve(
                    new_record(), ceiling=2, budget=SEEDING_BUDGET, places=100
                )

            racers = [asyncio.create_task(contend()) for _ in range(20)]
            start.set()
            outcomes = await asyncio.gather(*racers)
            return sum(1 for outcome in outcomes if outcome.outcome == "admitted")

        assert asyncio.run(scenario()) == 2

    def test_the_store_holds_exactly_what_it_admitted(self, store):
        # The count and the records cannot disagree: an admitted reservation is
        # a written record, and a refused one is nothing at all.
        enrol(store)

        async def scenario():
            async def contend():
                record = new_record()
                outcome = await store.reserve(
                    record, ceiling=3, budget=SEEDING_BUDGET, places=100
                )
                return record.id, outcome.outcome

            results = await asyncio.gather(
                *(asyncio.create_task(contend()) for _ in range(20))
            )
            written = [
                job_id for job_id, _ in results if await store.get(job_id) is not None
            ]
            admitted = [job_id for job_id, outcome in results if outcome == "admitted"]
            return sorted(written), sorted(admitted)

        written, admitted = asyncio.run(scenario())
        assert written == admitted
        assert len(admitted) == 3


class TestTheRateBound:
    def test_a_burst_of_finished_jobs_still_hits_the_rate(self, store):
        # What the concurrency ceiling cannot do. Each of these finished before
        # the next was sent, so every one of them cleared a ceiling of 1.
        for _ in range(POLICY.max_jobs_per_window):
            rec = new_record()
            reserve(store, rec, ceiling=1)
            rec.transition("running")
            asyncio.run(store.save(rec))
            rec.transition("completed")
            asyncio.run(store.save(rec))
        assert reserve(store, new_record(), ceiling=1).outcome == "over_rate"

    def test_the_rate_is_per_subject(self, store):
        for _ in range(POLICY.max_jobs_per_window):
            reserve(store, new_record("alice"))
        assert reserve(store, new_record("bob")).outcome == "admitted"

    def test_a_job_outside_the_window_does_not_count(self, store):
        for _ in range(POLICY.max_jobs_per_window):
            rec = new_record()
            reserve(store, rec)
            # Backdate past the window, as the clock would have.
            stale = rec.model_copy(deep=True)
            stale.created_at = datetime.now(UTC) - timedelta(seconds=7200)
            asyncio.run(store.save(stale))
        assert reserve(store, new_record()).outcome == "admitted"


class TestTheTokenBounds:
    def test_serial_failing_jobs_cannot_outspend_the_token_budget(self, store):
        # The attack the reservation stands against: a caller whose submissions
        # outrun the deadline, each freeing its estimate on the way out.
        budget = POLICY.model_copy(update={"max_jobs_per_window": 100})
        outcomes = []
        for _ in range(4):
            rec = new_record(reserved=400)
            outcome = reserve(store, rec, budget=budget).outcome
            outcomes.append(outcome)
            if outcome != "admitted":
                continue
            rec.transition("running")
            rec.transition("failed")
            asyncio.run(store.save(rec))
        assert outcomes == [
            "admitted",
            "admitted",
            "over_owner_budget",
            "over_owner_budget",
        ]

    def test_one_large_job_can_exhaust_a_budget_a_count_would_admit(self, store):
        # The bound a job count cannot express: this is the first submission,
        # so the rate is nowhere near its limit.
        assert (
            reserve(
                store, new_record(reserved=POLICY.max_tokens_per_window + 1)
            ).outcome
            == "over_owner_budget"
        )

    def test_the_reservation_of_the_job_being_admitted_counts(self, store):
        # Checking only what is already committed would admit a job that takes
        # the window over on its own.
        reserve(store, new_record(reserved=600))
        assert reserve(store, new_record(reserved=600)).outcome == "over_owner_budget"

    def test_settling_below_the_estimate_frees_the_difference(self, store):
        # Reconciliation is what stops a coarse estimate from being a hard cap:
        # a job that reserved 900 and cost 10 leaves the window nearly empty.
        rec = new_record(reserved=900)
        reserve(store, rec)
        rec.transition("running")
        asyncio.run(store.save(rec))
        rec.transition("completed")
        rec.measured_tokens = 10
        asyncio.run(store.save(rec))
        assert reserve(store, new_record(reserved=900)).outcome == "admitted"

    def test_the_subject_budget_is_per_subject(self, store):
        reserve(store, new_record("alice", reserved=900))
        assert reserve(store, new_record("bob", reserved=900)).outcome == "admitted"

    def test_the_global_budget_holds_when_the_per_subject_ones_do_not(self, store):
        # Three subjects each well inside their own allowance, together past the
        # deployment's. This is the guardrail a per-owner bound cannot be.
        for subject in ("alice", "bob", "carol"):
            outcome = reserve(store, new_record(subject, reserved=800))
        assert outcome.outcome == "over_global_budget"

    def test_a_global_refusal_reports_the_callers_own_figure(self, store):
        # `owner_tokens` is the caller's; `global_tokens` is the operator's.
        # A caller learning the deployment's load learns about other callers.
        reserve(store, new_record("alice", reserved=800))
        reserve(store, new_record("bob", reserved=800))
        outcome = reserve(store, new_record("carol", reserved=800))
        assert outcome.outcome == "over_global_budget"
        assert outcome.owner_tokens == 0
        assert outcome.global_tokens == 1600

    def test_the_tokens_of_the_other_owners_are_spent_tokens_of_their_jobs(self, store):
        """A store sums the tokens of the other owners itself. The sum takes
        the measured tokens where known and the reserved ones where not, as
        ``spent_tokens`` does, for a live job, a settled one and a deleted one."""
        live = new_record("bob", reserved=300)
        reserve(store, live)
        settled = new_record("carol", reserved=500)
        reserve(store, settled)
        settled.transition("running")
        asyncio.run(store.save(settled))
        settled.transition("completed")
        settled.measured_tokens = 40
        asyncio.run(store.save(settled))
        deleted = new_record("dave", reserved=200)
        reserve(store, deleted)
        deleted.transition("running")
        asyncio.run(store.save(deleted))
        deleted.transition("failed")
        deleted.measured_tokens = 70
        asyncio.run(store.save(deleted))
        asyncio.run(store.delete(deleted.id, "dave"))

        outcome = reserve(store, new_record("alice", reserved=1))

        assert outcome.global_tokens == spent_tokens(
            [(300, None), (500, 40), (200, 70)]
        )


def reserve_reading(store, tokens: int, owner: str = "alice", **ids):
    """Reserve ``tokens`` for a new reading of ``owner``, and give the owner an
    account where it has none."""
    reading_id = ids.get("reading_id", new_reading_id())

    async def reserving_reading():
        await seed_account(store, owner)
        return await store.reserve_reading(reading_id, owner, tokens, budget=POLICY)

    return reading_id, asyncio.run(reserving_reading())


class TestAReadingSpendsFromTheTokenWindow:
    """A reading reserves its tokens in the step that admits a job, and a job
    reads the same window (ADR 0164)."""

    def test_a_reading_over_the_owner_s_window_is_refused_and_keeps_no_row(self, store):
        _, admission = reserve_reading(store, POLICY.max_tokens_per_window + 1)
        assert admission.outcome == "over_owner_budget"
        assert reserve(store, new_record(reserved=1000)).outcome == "admitted"

    def test_a_job_after_a_reading_counts_the_reading_s_tokens(self, store):
        _, admission = reserve_reading(store, 600)
        assert admission.outcome == "admitted"
        assert reserve(store, new_record(reserved=600)).outcome == "over_owner_budget"

    def test_a_reading_after_a_job_counts_the_job_s_tokens(self, store):
        reserve(store, new_record(reserved=600))
        assert reserve_reading(store, 600)[1].outcome == "over_owner_budget"

    def test_the_measured_usage_replaces_the_reservation(self, store):
        reading_id, _ = reserve_reading(store, 900)
        asyncio.run(store.settle_reading(reading_id, measured=10, status="completed"))
        assert reserve(store, new_record(reserved=900)).outcome == "admitted"

    def test_a_failed_reading_that_measured_nothing_keeps_its_reservation(self, store):
        reading_id, _ = reserve_reading(store, 900)
        asyncio.run(store.settle_reading(reading_id, measured=None, status="failed"))
        assert reserve(store, new_record(reserved=900)).outcome == "over_owner_budget"

    def test_the_global_window_counts_the_readings_of_every_owner(self, store):
        reserve_reading(store, 900, "bob")
        reserve_reading(store, 900, "carol")
        assert reserve(store, new_record(reserved=900)).outcome == "over_global_budget"

    def test_a_reading_starts_no_job_of_the_rate_limit(self, store):
        for _ in range(POLICY.max_jobs_per_window):
            reserve_reading(store, 1)
        assert reserve(store, new_record(reserved=1)).outcome == "admitted"

    def test_an_id_that_a_row_holds_is_a_duplicate(self, store):
        reading_id, _ = reserve_reading(store, 1)
        assert reserve_reading(store, 1, reading_id=reading_id)[1].outcome == (
            "duplicate"
        )

    def test_a_settle_of_no_reservation_raises(self, store):
        with pytest.raises(LookupError):
            asyncio.run(
                store.settle_reading(new_reading_id(), measured=1, status="completed")
            )

    def test_a_reservation_that_nothing_settles_keeps_its_tokens(self, store):
        """A crash between the reservation and the settle leaves a row that
        has ended and keeps its reservation inside its window."""
        reserve_reading(store, 900)
        assert reserve(store, new_record(reserved=900)).outcome == "over_owner_budget"


class TestOrderingAndAtomicity:
    def test_the_soonest_clearing_bound_is_the_one_reported(self, store):
        # A submission over several bounds hears about the ceiling first,
        # because that is the one a job of theirs finishing will clear.
        reserve(store, new_record(reserved=900))
        assert (
            reserve(store, new_record(reserved=900), ceiling=1).outcome == "at_ceiling"
        )

    def test_a_refusal_writes_nothing(self, store):
        refused = new_record(reserved=POLICY.max_tokens_per_window + 1)
        reserve(store, refused)
        assert asyncio.run(store.get(refused.id)) is None

    def test_simultaneous_reservations_never_exceed_the_token_budget(self, store):
        # The same barrier the ceiling is tested at, on the budget: a check
        # separated from the insert would let every task read an empty window.
        enrol(store)

        async def scenario():
            start = asyncio.Event()

            async def contend():
                await start.wait()
                return await store.reserve(
                    new_record(reserved=400), ceiling=100, budget=POLICY, places=100
                )

            racers = [asyncio.create_task(contend()) for _ in range(20)]
            start.set()
            outcomes = await asyncio.gather(*racers)
            return sum(1 for o in outcomes if o.outcome == "admitted")

        # 1000 // 400 == 2, and the third would take the window past it.
        assert asyncio.run(scenario()) == 2

    def test_a_duplicate_is_settled_before_every_bound(self, store):
        # A record the store already holds is inside the budgets it charged.
        rec = new_record(reserved=900)
        reserve(store, rec)
        assert reserve(store, rec).outcome == "duplicate"


class TestTheParentLock:
    """A resumed job and an amendment's job each lock their parent (ADR 0072)."""

    @pytest.mark.parametrize("child", [follow_up, amendment])
    def test_a_child_in_flight_locks_its_parent(self, store, child):
        parent = waiting(store) if child is amendment else completed(store)
        locking = child(parent)
        asyncio.run(admit(store, locking))
        assert asyncio.run(store.resumed_by(parent, "alice")) == locking.id
        assert asyncio.run(store.resumed_by(parent, "mallory")) is None
        second = reserve(store, child(parent))
        assert second == Admission(outcome="resumed_already", active=0)

    @pytest.mark.parametrize("status", sorted(NON_LOCKING_STATUSES))
    def test_a_child_that_read_nothing_into_a_report_releases_its_parent(
        self, store, status
    ):
        parent = completed(store)
        failed = follow_up(parent)
        asyncio.run(admit(store, failed))
        failed.transition("running")
        asyncio.run(store.save(failed))
        failed.transition(status)
        asyncio.run(store.save(failed))
        assert asyncio.run(store.resumed_by(parent, "alice")) is None
        asyncio.run(admit(store, follow_up(parent)))

    def test_a_child_read_off_an_older_revision_is_refused(self, store):
        parent = waiting(store)
        assert asyncio.run(
            store.save_answers(
                parent,
                "alice",
                NO_ANSWERS,
                [],
                [],
                0,
                renames=(),
                control_scopes=None,
                control_facts=None,
            )
        )
        stale = reserve(store, amendment(parent, revision=0))
        assert stale == Admission(outcome="parent_stale", active=0)
        asyncio.run(admit(store, amendment(parent, revision=1)))

    @pytest.mark.parametrize("child", [follow_up, amendment])
    def test_a_child_of_a_deleted_parent_is_refused(self, store, child):
        """A delete that commits after the route read the parent leaves no
        parent for the child."""
        parent = waiting(store) if child is amendment else completed(store)
        assert isinstance(asyncio.run(store.delete(parent, "alice")), int)
        orphan = child(parent)
        refused = reserve(store, orphan)
        assert refused == Admission(outcome="parent_missing", active=0)
        assert asyncio.run(store.owned(orphan.id, "alice")) is None

    @pytest.mark.parametrize("child", [follow_up, amendment])
    def test_a_parent_whose_child_is_in_flight_is_kept(self, store, child):
        """A delete takes the parent's lock, as admission does, so a delete
        and an answer that starts a child never both land (ADR 0107)."""
        parent = waiting(store) if child is amendment else completed(store)
        flying = child(parent)
        asyncio.run(admit(store, flying))
        assert asyncio.run(store.delete(parent, "alice")) == DeleteRefusal(
            "child", flying.id
        )
        assert asyncio.run(store.owned(parent, "alice")) is not None
        flying.transition("running")
        flying.transition("failed")
        asyncio.run(store.save(flying))
        assert isinstance(asyncio.run(store.delete(parent, "alice")), int)

    @pytest.mark.parametrize("child", [follow_up, amendment])
    def test_a_child_of_another_owners_job_is_refused(self, store, child):
        parent = (
            waiting(store, owner="mallory")
            if child is amendment
            else completed(store, "mallory")
        )
        refused = reserve(store, child(parent))
        assert refused == Admission(outcome="parent_missing", active=0)

    def test_a_save_and_an_amendment_never_both_land(self, store):
        """Each one locks the parent's row, so the second one sees the first."""
        parent = waiting(store)

        async def race():
            return await asyncio.gather(
                store.save_answers(
                    parent,
                    "alice",
                    NO_ANSWERS,
                    [],
                    [],
                    0,
                    renames=(),
                    control_scopes=None,
                    control_facts=None,
                ),
                reserving(store, amendment(parent, revision=0)),
            )

        saved, admission = asyncio.run(race())
        assert saved != (admission.outcome == "admitted")


class TestTheSaves:
    def test_the_store_refuses_a_save_against_an_old_revision(self, store):
        job = waiting(store)
        record = asyncio.run(store.get(job))

        def save(revision):
            return asyncio.run(
                store.save_answers(
                    job,
                    record.owner_id,
                    NO_ANSWERS,
                    [],
                    [],
                    revision,
                    renames=(),
                    control_scopes=None,
                    control_facts=None,
                )
            )

        assert save(0)
        assert not save(0)
        assert save(1)

    def test_a_save_keeps_its_answers_and_its_checkpoint(self, store):
        job = waiting(store)
        given = AnswerSet(facts=(FactAnswer(key=KEY, value="unknown"),))
        assert asyncio.run(
            store.save_answers(
                job,
                "alice",
                given,
                [KEY],
                [],
                0,
                renames=(),
                control_scopes=None,
                control_facts=None,
            )
        )
        saved = asyncio.run(store.get(job))
        assert saved.revision == 1
        assert saved.answers == given
        assert saved.shown_early == [KEY]
        assert saved.checkpoint is not None

    def test_a_save_is_refused_on_a_foreign_finished_or_locked_job(self, store):
        job = waiting(store)
        assert not asyncio.run(
            store.save_answers(
                job,
                "mallory",
                NO_ANSWERS,
                [],
                [],
                0,
                renames=(),
                control_scopes=None,
                control_facts=None,
            )
        )
        done = completed(store)
        assert not asyncio.run(
            store.save_answers(
                done,
                "alice",
                NO_ANSWERS,
                [],
                [],
                0,
                renames=(),
                control_scopes=None,
                control_facts=None,
            )
        )
        asyncio.run(admit(store, amendment(job)))
        assert not asyncio.run(
            store.save_answers(
                job,
                "alice",
                NO_ANSWERS,
                [],
                [],
                0,
                renames=(),
                control_scopes=None,
                control_facts=None,
            )
        )
        assert asyncio.run(store.get(job)).revision == 0

    def test_a_draft_lands_once_for_each_revision(self, store):
        job = completed(store)
        draft = SentAnswers(facts=(FactAnswer(key=KEY, value="TLS 1.3"),))
        assert asyncio.run(store.save_draft(job, "alice", draft, 0))
        assert not asyncio.run(store.save_draft(job, "alice", NO_SENT_ANSWERS, 0))
        saved = asyncio.run(store.get(job))
        assert saved.revision == 1
        assert saved.draft == draft

    def test_a_draft_is_refused_on_a_foreign_final_or_locked_report(self, store):
        job = completed(store)
        assert not asyncio.run(store.save_draft(job, "mallory", NO_SENT_ANSWERS, 0))
        final_job = final(store, job)
        assert not asyncio.run(store.save_draft(final_job, "alice", NO_SENT_ANSWERS, 0))
        assert not asyncio.run(store.save_draft(job, "alice", NO_SENT_ANSWERS, 0))

    def test_a_correction_lands_only_on_a_final_report(self, store):
        corrections = [FactAnswer(key=KEY, value="TLS 1.2")]
        job = completed(store)
        assert not asyncio.run(store.save_corrections(job, "alice", corrections, 0))
        final_job = final(store, job)
        assert not asyncio.run(
            store.save_corrections(final_job, "mallory", corrections, 0)
        )
        assert asyncio.run(store.save_corrections(final_job, "alice", corrections, 0))
        assert asyncio.run(store.get(final_job)).corrections == corrections

    def test_two_corrections_that_read_one_revision_land_once(self, store):
        """The check and the next revision are one step (ADR 0090)."""
        final_job = final(store, completed(store))
        revision = asyncio.run(store.get(final_job)).revision
        first = [FactAnswer(key=KEY, value="TLS 1.2")]
        second = [FactAnswer(key=KEY, value="TLS 1.3")]
        assert asyncio.run(store.save_corrections(final_job, "alice", first, revision))
        assert not asyncio.run(
            store.save_corrections(final_job, "alice", second, revision)
        )
        saved = asyncio.run(store.get(final_job))
        assert (saved.corrections, saved.revision) == (first, revision + 1)

    def test_a_title_lands_only_on_the_owners_job_and_moves_no_revision(self, store):
        """ADR 0106: a rename makes no saved answer stale."""
        job = completed(store)
        before = asyncio.run(store.get(job))
        assert not asyncio.run(store.set_title(job, "mallory", "Orders"))
        assert not asyncio.run(store.set_title("job-missing", "alice", "Orders"))
        assert asyncio.run(store.set_title(job, "alice", "Orders"))
        saved = asyncio.run(store.get(job))
        assert saved.title == "Orders"
        assert (saved.revision, saved.updated_at) == (
            before.revision,
            before.updated_at,
        )
        assert asyncio.run(store.owned(job, "alice")).title == "Orders"
        assert asyncio.run(store.set_title(job, "alice", None))
        assert asyncio.run(store.get(job)).title is None

    def test_a_save_keeps_the_stored_title(self, store):
        """A runner saves the record it read, so a save never writes the title."""
        job = completed(store)
        held = asyncio.run(store.get(job))
        assert asyncio.run(store.set_title(job, "alice", "Orders"))
        asyncio.run(store.save(held))
        assert asyncio.run(store.get(job)).title == "Orders"

    def test_a_continue_refusal_lands_only_on_the_owners_job_and_a_save_keeps_it(
        self, store
    ):
        """ADR 0125: a runner saves the record it read, so a save never
        writes the continue refusal, and a revision does not move."""
        job = completed(store)
        held = asyncio.run(store.get(job))
        assert not asyncio.run(store.set_continue_refusal(job, "mallory", "No."))
        assert not asyncio.run(
            store.set_continue_refusal("job-missing", "alice", "No.")
        )
        assert asyncio.run(store.set_continue_refusal(job, "alice", "Untick one."))
        asyncio.run(store.save(held))
        saved = asyncio.run(store.get(job))
        assert (saved.continue_refusal, saved.revision, saved.updated_at) == (
            "Untick one.",
            held.revision,
            held.updated_at,
        )
        assert asyncio.run(store.owned(job, "alice")).continue_refusal == "Untick one."

    def test_a_child_s_admission_clears_the_parent_s_continue_refusal(self, store):
        job = completed(store)
        assert asyncio.run(store.set_continue_refusal(job, "alice", "Untick one."))
        final(store, job)
        assert asyncio.run(store.get(job)).continue_refusal is None


class TestTheControlsCopy:
    """A job keeps its own copy of its Controls (ADR 0127), and a pause save
    keeps their resolution on the row (ADR 0124)."""

    def copied(self, store) -> tuple[str, CopiedControl]:
        copy = copied_control()
        record = new_record()
        record.controls = [copy]
        asyncio.run(admit(store, record))
        return record.id, copy

    def test_the_copy_reads_back_for_its_owner_only(self, store):
        job, copy = self.copied(store)
        assert asyncio.run(store.controls(job, "alice")) == [copy]
        assert asyncio.run(store.get(job)).controls == [copy]
        assert asyncio.run(store.controls(job, "mallory")) is None
        assert asyncio.run(store.owned(job, "alice")).controls == []

    def test_a_job_with_no_control_holds_no_copy(self, store):
        record = new_record()
        asyncio.run(admit(store, record))
        assert asyncio.run(store.controls(record.id, "alice")) == []

    def test_a_job_with_no_control_writes_no_object(self, held):
        store, objects = held
        record = new_record()
        asyncio.run(admit(store, record))
        key = object_key("alice", record.id, "controls.json")
        assert asyncio.run(objects.get(key)) is None

    def test_a_copy_that_fails_its_digest_raises(self, held):
        store, objects = held
        job, _ = self.copied(store)
        key = object_key("alice", job, "controls.json")
        asyncio.run(objects.delete(key))
        asyncio.run(objects.put(key, b"[]"))
        with pytest.raises(CorruptObject):
            asyncio.run(store.controls(job, "alice"))
        with pytest.raises(CorruptObject):
            asyncio.run(store.get(job))

    def test_a_delete_removes_the_copy(self, held):
        store, objects = held
        record = new_record()
        record.controls = [copied_control()]
        record.transition("running")
        record.transition("failed")
        asyncio.run(admit(store, record))
        assert isinstance(asyncio.run(store.delete(record.id, "alice")), int)
        key = object_key("alice", record.id, "controls.json")
        assert asyncio.run(objects.get(key)) is None

    def test_a_save_keeps_the_resolution_and_the_fact_states(self, store):
        job = waiting(store)
        stated = [LeftOutScope(control=CONTROL_ID, reason="unticked")]
        facts = [
            ControlFacts(
                control=CONTROL_ID,
                name="Encrypted",
                facts=[
                    ControlFact(
                        answer=FactAnswer(
                            key=("store:db", "encryption_at_rest", "", "", "", ""),
                            value="AES-256",
                        ),
                        state="stated",
                        stated="KMS",
                    )
                ],
            )
        ]
        assert asyncio.run(
            store.save_answers(
                job,
                "alice",
                NO_ANSWERS,
                [],
                [],
                0,
                renames=(),
                control_scopes=stated,
                control_facts=facts,
            )
        )
        for read in (store.get(job), store.owned(job, "alice")):
            record = asyncio.run(read)
            assert (record.control_scopes, record.control_facts) == (stated, facts)


class TestTheSaveContract:
    """A report is written once, and a save only appends events."""

    def test_a_save_never_replaces_the_report(self, store):
        record = asyncio.run(store.get(completed(store)))
        record.report = sample_report().model_copy(update={"disclaimer": "another"})
        with pytest.raises(ValueError, match="written once"):
            asyncio.run(store.save(record))
        assert asyncio.run(store.get(record.id)).report == sample_report()

    def test_a_save_never_clears_the_report(self, store):
        record = asyncio.run(store.get(completed(store)))
        record.report = None
        with pytest.raises(ValueError, match="written once"):
            asyncio.run(store.save(record))
        assert asyncio.run(store.get(record.id)).report == sample_report()

    @pytest.mark.parametrize("change", ["drop", "edit"])
    def test_a_save_never_drops_or_changes_an_event(self, store, change):
        record = new_record()
        asyncio.run(admit(store, record))
        record.transition("running")
        asyncio.run(store.save(record))
        held = list(record.events)
        if change == "drop":
            record.events = record.events[:1]
        else:
            record.events[0] = record.events[0].model_copy(
                update={"at": record.events[0].at - timedelta(minutes=1)}
            )
        with pytest.raises(ValueError, match="appended to only"):
            asyncio.run(store.save(record))
        assert asyncio.run(store.get(record.id)).events == held


class TestADeletedJobLeavesAUsageRow:
    """ADR 0066: a delete removes the content and keeps what admission reads."""

    def test_no_read_serves_a_deleted_job(self, store):
        job = completed(store)
        assert isinstance(asyncio.run(store.delete(job, "alice")), int)
        assert asyncio.run(store.get(job)) is None
        assert asyncio.run(store.owned(job, "alice")) is None
        assert asyncio.run(store.report(job, "alice")) is None
        assert asyncio.run(store.events_after(job, 0)) is None
        assert asyncio.run(store.owned_jobs("alice")) == []

    def test_a_new_job_never_takes_the_id_of_a_deleted_job(self, store):
        job = completed(store)
        asyncio.run(store.delete(job, "alice"))
        reused = new_record().model_copy(update={"id": job})
        admission = asyncio.run(
            store.reserve(reused, ceiling=100, budget=POLICY, places=100)
        )
        assert admission.outcome == "duplicate"
        assert asyncio.run(store.get(job)) is None

    def test_only_the_owner_deletes_and_only_a_terminal_job(self, store):
        job = completed(store)
        queued = new_record()
        asyncio.run(admit(store, queued))
        assert asyncio.run(store.delete(job, "mallory")) == DeleteRefusal("absent")
        assert asyncio.run(store.delete(queued.id, "alice")) == DeleteRefusal(
            "in_flight"
        )
        assert asyncio.run(store.delete("job-missing", "alice")) == DeleteRefusal(
            "absent"
        )
        assert asyncio.run(store.get(job)) is not None

    def test_a_deleted_job_still_counts_toward_the_rate(self, store):
        job = completed(store)
        asyncio.run(store.delete(job, "alice"))
        one_a_window = BudgetPolicy(
            window_seconds=3600,
            max_jobs_per_window=1,
            max_tokens_per_window=10**9,
            global_max_tokens_per_window=10**9,
        )
        admission = asyncio.run(
            store.reserve(new_record(), ceiling=100, budget=one_a_window, places=100)
        )
        assert admission.outcome == "over_rate"

    def test_a_deleted_job_still_counts_toward_the_token_budgets(self, store):
        spent = new_record(reserved=900)
        spent.transition("running")
        spent.transition("failed")
        asyncio.run(admit(store, spent))
        asyncio.run(store.delete(spent.id, "alice"))
        assert reserve(store, new_record(reserved=200)).outcome == "over_owner_budget"
        one_owner = POLICY.model_copy(update={"global_max_tokens_per_window": 1000})
        bob = reserve(store, new_record("bob", reserved=200), budget=one_owner)
        assert bob.outcome == "over_global_budget"

    def test_a_deleted_follow_up_still_locks_its_parent(self, store):
        parent = completed(store)
        child = follow_up(parent)
        child.transition("running")
        child.report = sample_report()
        child.transition("completed")
        asyncio.run(admit(store, child))
        assert isinstance(asyncio.run(store.delete(child.id, "alice")), int)
        assert asyncio.run(store.resumed_by(parent, "alice")) == child.id

    def test_the_listing_is_the_owner_s_jobs_oldest_first_as_envelopes(self, store):
        first = completed(store)
        second = completed(store)
        completed(store, subject="bob")
        listed = asyncio.run(store.owned_jobs("alice"))
        assert [record.id for record in listed] == [first, second]
        assert all(record.report is None for record in listed)

    def test_the_listing_orders_by_age_and_not_by_admission(self, store):
        aged = admitted_youngest_first(store, "failed")
        assert [record.id for record in asyncio.run(store.owned_jobs("alice"))] == aged


def admitted_youngest_first(store, status: JobStatus) -> list[str]:
    """The IDs of three jobs in ``status``, oldest first, which ``store``
    admits youngest first. A job's creation and last update are one age."""
    records = []
    for days in (3, 2, 1):
        record = new_record()
        if status != "queued":
            record.transition("running")
        if status not in ("queued", "running"):
            record.transition(status)
        record.created_at = record.updated_at = datetime.now(UTC) - timedelta(days=days)
        records.append(record)
    for record in reversed(records):
        asyncio.run(admit(store, record))
    return [record.id for record in records]


def last_updated(store, status: JobStatus, days_ago: int, reserved: int = 0) -> str:
    """The ID of a job in ``status`` whose last update was ``days_ago`` days ago."""
    record = new_record(reserved=reserved)
    if status != "queued":
        record.transition("running")
    if status not in ("queued", "running"):
        record.transition(status)
    record.updated_at = datetime.now(UTC) - timedelta(days=days_ago, minutes=1)
    asyncio.run(admit(store, record))
    return record.id


class ChangedAfterListing:
    """A store whose owner saves a draft on each job just after the sweep lists it."""

    def __init__(self, store) -> None:
        self._store = store

    def __getattr__(self, name: str):
        return getattr(self._store, name)

    async def expired(self, before: datetime) -> list[tuple[str, str]]:
        listed = await self._store.expired(before)
        for job_id, owner_id in listed:
            assert await self._store.save_draft(job_id, owner_id, NO_SENT_ANSWERS, 0)
        return listed


class StopInEachDelete:
    """A store that sets ``stop`` in each delete of a job, and records the
    deleted job IDs."""

    def __init__(self, store) -> None:
        self._store = store
        self.stop = asyncio.Event()
        self.deleted: list[str] = []

    def __getattr__(self, name: str):
        return getattr(self._store, name)

    async def delete(self, job_id: str, owner_id: str, **kwargs):
        self.deleted.append(job_id)
        self.stop.set()
        return await self._store.delete(job_id, owner_id, **kwargs)


class TestTheRetentionSweep:
    """#1530: the sweep deletes each terminal job older than the period, through
    the delete of the route."""

    def test_the_listing_orders_by_last_update_and_not_by_admission(self, store):
        aged = admitted_youngest_first(store, "failed")
        listed = asyncio.run(store.expired(datetime.now(UTC)))
        assert listed == [(job, "alice") for job in aged]

    def test_a_delete_with_a_cutoff_keeps_a_job_updated_since(self, store):
        job = last_updated(store, "completed", days_ago=2)
        cutoff = datetime.now(UTC) - timedelta(days=1)
        assert asyncio.run(store.save_draft(job, "alice", NO_SENT_ANSWERS, 0))
        refused = asyncio.run(store.delete(job, "alice", updated_before=cutoff))
        assert refused == DeleteRefusal("changed")
        assert asyncio.run(store.get(job)) is not None

    def test_a_draft_and_a_delete_with_a_cutoff_never_both_land(self, store):
        """Each one locks the job's row: the job goes, or it keeps its draft."""
        job = last_updated(store, "completed", days_ago=2)
        cutoff = datetime.now(UTC) - timedelta(days=1)

        async def race():
            return await asyncio.gather(
                store.delete(job, "alice", updated_before=cutoff),
                store.save_draft(job, "alice", NO_SENT_ANSWERS, 0),
            )

        removed, saved = asyncio.run(race())
        assert isinstance(removed, int) != saved

    def test_a_set_stop_ends_the_sweep_after_the_delete_that_runs(self, store):
        jobs = [last_updated(store, "completed", days_ago=2) for _ in range(3)]
        stopping = StopInEachDelete(store)
        asyncio.run(store_backends.expire_jobs(stopping, 1, stopping.stop))
        assert len(stopping.deleted) == 1
        assert sum(asyncio.run(store.get(job)) is not None for job in jobs) == 2

    def test_it_keeps_a_job_that_changes_after_the_listing(self, store):
        job = last_updated(store, "completed", days_ago=2)
        asyncio.run(
            store_backends.expire_jobs(ChangedAfterListing(store), 1, asyncio.Event())
        )
        assert asyncio.run(store.get(job)) is not None

    @pytest.mark.parametrize(
        "status", ["completed", "failed", "rejected", "awaiting-answers"]
    )
    def test_it_deletes_a_terminal_job_older_than_the_period(self, store, status):
        old = last_updated(store, status, days_ago=30)
        recent = last_updated(store, status, days_ago=29)
        asyncio.run(store_backends.expire_jobs(store, 30, asyncio.Event()))
        assert asyncio.run(store.get(old)) is None
        assert asyncio.run(store.get(recent)) is not None

    @pytest.mark.parametrize("status", ["queued", "running"])
    def test_it_never_deletes_a_job_in_flight(self, store, status):
        job = last_updated(store, status, days_ago=400)
        asyncio.run(store_backends.expire_jobs(store, 1, asyncio.Event()))
        assert asyncio.run(store.get(job)).status == status

    def test_a_swept_job_keeps_its_usage_row(self, store):
        last_updated(store, "failed", days_ago=2, reserved=900)
        asyncio.run(store_backends.expire_jobs(store, 1, asyncio.Event()))
        assert asyncio.run(store.owned_jobs("alice")) == []
        assert reserve(store, new_record(reserved=200)).outcome == "over_owner_budget"

    def test_each_delete_writes_the_line_of_the_route_with_cause_retention(
        self, store, caplog
    ):
        job = last_updated(store, "completed", days_ago=2)
        with caplog.at_level(logging.INFO, logger="katra.store_backends"):
            asyncio.run(store_backends.expire_jobs(store, 1, asyncio.Event()))
        [line] = caplog.messages
        assert re.fullmatch(
            f"deleted job {job} of owner alice: cause retention,"
            r" \d+ object\(s\) removed",
            line,
        )


def unreadable(
    store, status: JobStatus, days_ago: int = 0, record: JobRecord | None = None
) -> str:
    """The ID of a job in ``status`` that ``store`` holds under another schema
    version, last updated ``days_ago`` days ago: ``record``, or a new job. It
    is unreadable on every store, so it has ended (ADR 0095)."""
    if record is None:
        record = new_record()
    if status == "running":
        record.transition("running")
    record.schema_version = "2.10"
    record.updated_at = datetime.now(UTC) - timedelta(days=days_ago, minutes=1)
    asyncio.run(admit(store, record))
    return record.id


IN_FLIGHT: tuple[JobStatus, ...] = tuple(
    status for status in get_args(JobStatus) if status not in TERMINAL_STATUSES
)


class TestAnUnreadableJobHasEnded:
    """An unreadable job has ended, whatever its stored status, by the
    maintainer's ruling of 2026-10-16 (ADR 0095)."""

    @pytest.mark.parametrize("status", IN_FLIGHT)
    def test_it_holds_no_slot(self, store, status):
        unreadable(store, status)
        assert reserve(store, new_record(), ceiling=1).outcome == "admitted"

    @pytest.mark.parametrize("status", IN_FLIGHT)
    def test_its_owner_deletes_it_and_its_usage_row_holds_no_slot(self, store, status):
        job = unreadable(store, status)
        assert isinstance(asyncio.run(store.delete(job, "alice")), int)
        assert asyncio.run(store.owned(job, "alice")) is None
        assert reserve(store, new_record(), ceiling=1).outcome == "admitted"

    @pytest.mark.parametrize("status", IN_FLIGHT)
    def test_another_owner_cannot_delete_it(self, store, status):
        job = unreadable(store, status)
        assert asyncio.run(store.delete(job, "mallory")) == DeleteRefusal("absent")
        assert asyncio.run(store.owned(job, "alice")) is not None

    @pytest.mark.parametrize("status", IN_FLIGHT)
    def test_the_retention_sweep_removes_it(self, store, status):
        old = unreadable(store, status, days_ago=30)
        recent = unreadable(store, status, days_ago=29)
        asyncio.run(store_backends.expire_jobs(store, 30, asyncio.Event()))
        assert asyncio.run(store.owned(old, "alice")) is None
        assert asyncio.run(store.owned(recent, "alice")) is not None

    @pytest.mark.parametrize("status", IN_FLIGHT)
    def test_no_stored_status_changes(self, store, status):
        job = unreadable(store, status)
        reserve(store, new_record(), ceiling=1)
        asyncio.run(store.expired(datetime.now(UTC)))
        assert asyncio.run(store.owned(job, "alice")).status == status

    @pytest.mark.parametrize("status", IN_FLIGHT)
    @pytest.mark.parametrize("deleted", [False, True], ids=["held", "deleted"])
    def test_it_does_not_lock_its_parent(self, store, status, deleted):
        """It read nothing into a report, so its parent takes answers again.
        Its usage row keeps the stored status and locks nothing either."""
        parent = completed(store)
        child = unreadable(store, status, record=follow_up(parent))
        if deleted:
            assert isinstance(asyncio.run(store.delete(child, "alice")), int)
        assert asyncio.run(store.resumed_by(parent, "alice")) is None
        assert reserve(store, follow_up(parent)).outcome == "admitted"

    def test_one_with_a_report_still_locks_its_parent(self, store):
        parent = completed(store)
        child = follow_up(parent)
        child.transition("running")
        child.report = sample_report()
        child.transition("completed")
        child.schema_version = "2.10"
        asyncio.run(admit(store, child))
        assert asyncio.run(store.resumed_by(parent, "alice")) == child.id


def later() -> datetime:
    """A cutoff after now, so that the orphan sweep counts each object as old."""
    return datetime.now(UTC) + timedelta(minutes=1)


def earlier() -> datetime:
    """A cutoff before now, so that the orphan sweep counts each object as young."""
    return datetime.now(UTC) - timedelta(minutes=1)


#: One job a window, so that a second submission is refused.
ONE_A_WINDOW = BudgetPolicy(
    window_seconds=3600,
    max_jobs_per_window=1,
    max_tokens_per_window=10**9,
    global_max_tokens_per_window=10**9,
)

#: Each class of error an object store raises on a failed delete: the
#: filesystem row, then the two error classes of ``boto3``.
DELETE_ERRORS = [
    PermissionError("the delete is refused"),
    ClientError({"Error": {"Code": "InternalError"}}, "DeleteObject"),
    EndpointConnectionError(endpoint_url="https://objects.example"),
]


class TestAFailedObjectDelete:
    """#1673: an object delete that fails leaves the object for the orphan
    sweep. It never undoes the row change, and it never hides an outcome."""

    @pytest.mark.parametrize("error", DELETE_ERRORS)
    def test_the_delete_answers_the_count_it_removed(self, held, error):
        store, objects = held
        job = completed(store)
        sources = object_key("alice", job, "sources.json")
        objects.failing = {sources}
        objects.error = error
        assert asyncio.run(store.delete(job, "alice")) == 1
        assert asyncio.run(store.get(job)) is None
        assert asyncio.run(objects.get(sources)) is not None
        report = object_key("alice", job, "report.json")
        assert asyncio.run(objects.get(report)) is None

    def test_the_usage_row_still_counts(self, held):
        store, objects = held
        job = completed(store)
        objects.failing = {object_key("alice", job, "sources.json")}
        asyncio.run(store.delete(job, "alice"))
        admission = asyncio.run(
            store.reserve(new_record(), ceiling=100, budget=ONE_A_WINDOW, places=100)
        )
        assert admission.outcome == "over_rate"

    def test_the_log_names_the_key_and_no_content(self, held, caplog):
        store, objects = held
        job = completed(store)
        sources = object_key("alice", job, "sources.json")
        objects.failing = {sources}
        with caplog.at_level(logging.WARNING, logger="katra.sql_store"):
            asyncio.run(store.delete(job, "alice"))
        [line] = caplog.messages
        assert sources in line
        assert "PermissionError" in line
        assert "orders" not in line

    def test_the_audit_line_counts_the_objects_removed(self, held, caplog):
        store, objects = held
        job = completed(store)
        objects.failing = {object_key("alice", job, "sources.json")}
        with caplog.at_level(logging.INFO, logger="katra.store_backends"):
            assert (
                asyncio.run(store_backends.audited_delete(store, job, "alice", "owner"))
                == 1
            )
        assert [
            record.getMessage()
            for record in caplog.records
            if record.name == "katra.store_backends"
        ] == [f"deleted job {job} of owner alice: cause owner, 1 object(s) removed"]

    def test_a_cancellation_is_never_caught(self, held):
        store, objects = held
        job = completed(store)
        objects.failing = {object_key("alice", job, "sources.json")}
        objects.error = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(store.delete(job, "alice"))

    @pytest.mark.parametrize("error", DELETE_ERRORS)
    def test_a_refused_job_answers_its_refusal(self, held, error):
        store, objects = held
        completed(store)
        refused = new_record()
        sources = object_key("alice", refused.id, "sources.json")
        objects.failing = {sources}
        objects.error = error
        admission = asyncio.run(
            store.reserve(refused, ceiling=100, budget=ONE_A_WINDOW, places=100)
        )
        assert admission.outcome == "over_rate"
        assert asyncio.run(objects.get(sources)) is not None
        objects.failing = set()
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 1
        assert asyncio.run(objects.get(sources)) is None

    def test_a_child_of_a_deleted_parent_leaves_no_object(self, held):
        store, objects = held
        parent = completed(store)
        asyncio.run(store.delete(parent, "alice"))
        orphan = follow_up(parent)
        assert reserve(store, orphan).outcome == "parent_missing"
        sources = object_key("alice", orphan.id, "sources.json")
        assert asyncio.run(objects.get(sources)) is None

    def test_an_admission_that_raises_keeps_its_own_error(self, held):
        store, objects = held
        stranger = new_record("mallory")
        objects.failing = {object_key("mallory", stranger.id, "sources.json")}
        with pytest.raises(ValueError, match="holds no account"):
            asyncio.run(store.reserve(stranger, ceiling=100, budget=POLICY, places=100))


class TestADeleteDuringARead:
    """A delete that commits between the row read and the object read leaves
    a missing job, never a corrupt object."""

    @pytest.mark.parametrize(
        ("read", "name"),
        [
            ("sources", "sources.json"),
            ("report", "report.json"),
            ("report_json", "report.json"),
        ],
    )
    def test_an_owned_read_finds_no_job(self, racing, read, name, caplog):
        store, objects = racing
        job_id = completed(store)
        objects.deleting = {object_key("alice", job_id, name)}
        with caplog.at_level(logging.ERROR):
            assert asyncio.run(getattr(store, read)(job_id, "alice")) is None
        assert not caplog.records

    @pytest.mark.parametrize("name", ["sources.json", "report.json"])
    def test_a_whole_read_finds_no_job(self, racing, name):
        store, objects = racing
        job_id = completed(store)
        objects.deleting = {object_key("alice", job_id, name)}
        assert asyncio.run(store.get(job_id)) is None

    @pytest.mark.parametrize("read", ["sources", "report", "report_json"])
    def test_a_missing_object_of_a_row_that_stays_is_corrupt(self, racing, read):
        store, objects = racing
        job_id = completed(store)
        for name in ("sources.json", "report.json"):
            asyncio.run(objects.delete(object_key("alice", job_id, name)))
        with pytest.raises(CorruptObject):
            asyncio.run(getattr(store, read)(job_id, "alice"))


class TestARepeatedSave:
    """A save that stopped after its report put and before its row write left
    a report object that no row names. A later save puts its report there."""

    def running(self, store) -> JobRecord:
        record = new_record()
        asyncio.run(admit(store, record))
        record.transition("running")
        asyncio.run(store.save(record))
        record.report = sample_report()
        record.transition("completed")
        return record

    @pytest.mark.parametrize("left", [b"{}", None], ids=["other", "same"])
    def test_the_save_puts_its_report_over_the_orphan(self, held, left):
        store, objects = held
        record = self.running(store)
        data = record.report.model_dump_json().encode()
        key = object_key("alice", record.id, "report.json")
        asyncio.run(objects.put(key, data if left is None else left))
        asyncio.run(store.save(record))
        assert asyncio.run(store.get(record.id)).report == record.report
        assert asyncio.run(objects.get(key)) == data

    def test_a_sweep_between_the_put_and_the_row_write_keeps_the_report(self, held):
        """The sweep reads the row of a running job, which names no report yet."""
        store, objects = held
        record = self.running(store)
        asyncio.run(objects.put(object_key("alice", record.id, "report.json"), b"{}"))
        put = objects.put

        async def put_then_sweep(key: str, data: bytes) -> None:
            await put(key, data)
            await store.sweep_orphans(later(), asyncio.Event())

        objects.put = put_then_sweep
        asyncio.run(store.save(record))
        assert asyncio.run(store.get(record.id)).report == record.report


async def listed(objects: ObjectStore) -> list[tuple[str, datetime]]:
    return [entry async for entry in objects.list()]


class TestTheOrphanSweep:
    """#1673: the sweep deletes each old object that no row names, and only those."""

    def test_it_removes_nothing_that_a_row_names(self, store):
        job = completed(store)
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 0
        assert asyncio.run(store.get(job)).report is not None

    def test_it_deletes_an_old_object_that_no_row_names(self, held):
        store, objects = held
        key = object_key("alice", new_record().id, "sources.json")
        asyncio.run(objects.put(key, b"[]"))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 1
        assert asyncio.run(objects.get(key)) is None

    def test_it_deletes_an_old_partial_file_that_a_stopped_put_left(
        self, held, monkeypatch
    ):
        """ADR 0155: a process that stops between the write and the link leaves
        a partial file, and no row can name it."""
        store, objects = held
        if not isinstance(objects._objects, FilesystemObjectStore):
            pytest.skip("only the filesystem store writes a partial file")
        key = object_key("alice", new_record().id, "sources.json")

        def stopped(*_, **__):
            raise KeyboardInterrupt

        with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
            patch.setattr(os, "link", stopped)
            patch.setattr(os, "unlink", lambda *_, **__: None)
            asyncio.run(objects.put(key, b"[]"))
        [(partial, _)] = asyncio.run(listed(objects))
        assert is_partial(partial.rpartition("/")[2])

        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 1
        assert asyncio.run(listed(objects)) == []

    def test_a_set_stop_ends_the_sweep_after_the_delete_that_runs(self, held):
        store, objects = held
        keys = [object_key("alice", new_record().id, "sources.json") for _ in range(5)]
        for key in keys:
            asyncio.run(objects.put(key, b"[]"))
        stop = asyncio.Event()
        deleted = []

        async def delete_then_stop(key: str) -> bool:
            deleted.append(key)
            stop.set()
            return await objects._objects.delete(key)

        objects.delete = delete_then_stop
        assert asyncio.run(store.sweep_orphans(later(), stop)) == 1
        assert len(deleted) == 1
        assert sum(asyncio.run(objects.get(key)) is not None for key in keys) == 4

    def test_it_keeps_a_young_object(self, held):
        store, objects = held
        key = object_key("alice", new_record().id, "sources.json")
        asyncio.run(objects.put(key, b"[]"))
        assert asyncio.run(store.sweep_orphans(earlier(), asyncio.Event())) == 0
        assert asyncio.run(objects.get(key)) == b"[]"

    def test_it_keeps_each_object_of_a_job_that_holds_it(self, held):
        store, _ = held
        job = completed(store)
        queued = new_record()
        asyncio.run(admit(store, queued))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 0
        assert asyncio.run(store.get(job)).report is not None
        assert asyncio.run(store.get(queued.id)) is not None

    def test_each_batch_of_the_row_read_keeps_what_its_rows_name(
        self, held, monkeypatch
    ):
        store, objects = held
        monkeypatch.setattr(sql_store, "_ID_BATCH", 1)
        named = [completed(store), completed(store)]
        queued = new_record()
        asyncio.run(admit(store, queued))
        orphan = object_key("alice", new_record().id, "sources.json")
        asyncio.run(objects.put(orphan, b"[]"))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 1
        assert asyncio.run(objects.get(orphan)) is None
        assert all(asyncio.run(store.get(job)).report for job in named)
        assert asyncio.run(store.get(queued.id)) is not None

    def test_it_keeps_each_object_of_a_job_that_is_not_terminal(self, held):
        """A later save of the job can still name the report."""
        store, objects = held
        queued = new_record()
        asyncio.run(admit(store, queued))
        report = object_key("alice", queued.id, "report.json")
        asyncio.run(objects.put(report, b"{}"))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 0
        assert asyncio.run(objects.get(report)) == b"{}"

    def test_it_deletes_an_old_report_that_a_terminal_row_does_not_name(self, held):
        """A report put before a save wrote its digest, as a crash leaves it,
        once the restart scan failed the job."""
        store, objects = held
        running = new_record()
        running.transition("running")
        asyncio.run(admit(store, running))
        report = object_key("alice", running.id, "report.json")
        asyncio.run(objects.put(report, b"{}"))
        asyncio.run(store.fail_running("web"))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 1
        assert asyncio.run(objects.get(report)) is None
        assert asyncio.run(store.get(running.id)).status == "failed"

    def test_a_row_names_an_object_only_under_its_own_owner(self, held):
        store, objects = held
        queued = new_record()
        asyncio.run(admit(store, queued))
        key = object_key("bob", queued.id, "sources.json")
        asyncio.run(objects.put(key, b"[]"))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 1
        assert asyncio.run(store.get(queued.id)) is not None

    def test_it_never_deletes_a_key_that_the_service_never_writes(self, held):
        store, objects = held
        job_id = new_record().id
        strays = [
            "notes.txt",
            f"alice/{job_id}/notes.json",
            "alice/job-1/sources.json",
            f"Alice/{job_id}/sources.json",
            f"alice/{job_id}/report.json/extra",
            f"tenant/alice/{job_id}/sources.json",
        ]
        for key in strays:
            asyncio.run(objects.put(key, b"kept"))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 0
        assert [asyncio.run(objects.get(key)) for key in strays] == [b"kept"] * 6

    def test_one_pass_writes_one_line_with_its_count(self, held, caplog, monkeypatch):
        store, objects = held
        monkeypatch.setattr(store_backends, "ORPHAN_GRACE", timedelta(minutes=-1))
        key = object_key("alice", new_record().id, "sources.json")
        asyncio.run(objects.put(key, b"[]"))
        with caplog.at_level(logging.INFO, logger="katra.store_backends"):
            asyncio.run(store_backends.remove_orphans(store, asyncio.Event()))
        assert caplog.messages == ["the orphan sweep removed 1 object(s)"]


class LifespanStore(InMemoryJobStore):
    """An in-memory store of jobs with the account tables of a ``memory``
    store, which the audit sweep of each lifespan reads."""

    def __init__(self) -> None:
        super().__init__()
        self.account_tables = memory_store().account_tables
        self.reading_sweeps: list[datetime] = []

    async def sweep_readings(self, now: datetime) -> int:
        self.reading_sweeps.append(now)
        return 0


class SweepSpy(LifespanStore):
    """A ``memory`` store that counts the passes of the orphan sweep, and
    whose first ``failures`` passes raise."""

    def __init__(self, failures: int = 0) -> None:
        super().__init__()
        self.passes = 0
        self.failures = failures

    async def sweep_orphans(self, before: datetime, stop: asyncio.Event) -> int:
        self.passes += 1
        if self.passes <= self.failures:
            raise OSError("the object store cannot list")
        return 0


async def passes_in_lifespan(store: SweepSpy, passes: int) -> None:
    """Start the store's lifespan, and wait until the orphan sweep ran
    ``passes`` times, for five seconds at most."""
    async with store_backends.store_lifespan(cast(WorkStore, store), {}, "web"):
        for _ in range(500):
            if store.passes >= passes:
                break
            await asyncio.sleep(0.01)


class TestTheSweepLoop:
    """#1673: the orphan sweep runs on every start-up, with or without a
    retention period, and a failed pass does not stop the loop."""

    def test_the_orphan_sweep_runs_without_a_retention_period(self, monkeypatch):
        monkeypatch.delenv("KATRA_RETENTION_DAYS", raising=False)
        store = SweepSpy()
        asyncio.run(passes_in_lifespan(store, 1))
        assert store.passes == 1

    def test_each_pass_sweeps_the_readings_of_direct_uploads(self, monkeypatch):
        monkeypatch.delenv("KATRA_RETENTION_DAYS", raising=False)
        store = SweepSpy()
        asyncio.run(passes_in_lifespan(store, 1))
        assert len(store.reading_sweeps) == 1

    def test_a_failed_pass_is_logged_and_the_next_pass_runs(self, monkeypatch, caplog):
        monkeypatch.delenv("KATRA_RETENTION_DAYS", raising=False)
        monkeypatch.setattr(store_backends, "SWEEP_SECONDS", 0)
        store = SweepSpy(failures=1)
        with caplog.at_level(logging.INFO, logger="katra.store_backends"):
            asyncio.run(passes_in_lifespan(store, 2))
        assert store.passes >= 2
        assert "the orphan sweep failed" in caplog.messages

    def test_a_failed_retention_pass_does_not_stop_the_orphan_sweep(self, monkeypatch):
        monkeypatch.setenv("KATRA_RETENTION_DAYS", "30")
        store = SweepSpy()

        async def refused(before: datetime) -> list[tuple[str, str]]:
            raise OSError("the database is down")

        monkeypatch.setattr(store, "expired", refused)
        asyncio.run(passes_in_lifespan(store, 1))
        assert store.passes == 1


class CloseSpy(LifespanStore):
    """A ``memory`` store that records the tasks still open when it closes."""

    def __init__(self) -> None:
        super().__init__()
        self.open_at_close: set[asyncio.Task] | None = None

    async def close(self) -> None:
        current = asyncio.current_task()
        self.open_at_close = {
            task for task in asyncio.all_tasks() if task is not current
        }


class SlowSweep(LifespanStore):
    """A ``memory`` store whose orphan sweep yields to the event loop before
    it ends."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.ended = False

    async def sweep_orphans(self, before: datetime, stop: asyncio.Event) -> int:
        self.started.set()
        await asyncio.sleep(0.01)
        self.ended = True
        return 0


class SlowRetention(SweepSpy):
    """A store whose retention sweep yields to the event loop before it lists
    no job, and that counts the passes of the orphan sweep."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    async def expired(self, before: datetime) -> list[tuple[str, str]]:
        self.started.set()
        await asyncio.sleep(0.01)
        return []


class RefusedStartup(CloseSpy):
    """A store whose startup check refuses the store."""

    async def startup_check(self) -> None:
        raise StoreConfigError("the schema is old")


class StalledSweep(CloseSpy):
    """A store whose orphan sweep never ends."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    async def sweep_orphans(self, before: datetime, stop: asyncio.Event) -> int:
        self.started.set()
        await asyncio.Event().wait()
        return 0


class TestTheStoreClose:
    """The lifespan closes the store when the app stops, after the sweeps stop.

    No cancel stops the sweep, because a cancel that stops an ``aiosqlite``
    connect leaves the connection open. A pass ends at its next check of the
    stop, and the loop checks the stop between its two sweeps.
    """

    def test_the_lifespan_closes_the_store_after_the_sweep_stops(self):
        store = CloseSpy()

        async def serve() -> None:
            async with store_backends.store_lifespan(store, {}, "web"):
                assert store.open_at_close is None

        asyncio.run(serve())
        assert store.open_at_close == set()

    def test_the_lifespan_closes_the_store_when_the_app_fails(self):
        store = CloseSpy()

        async def fail() -> None:
            async with store_backends.store_lifespan(store, {}, "web"):
                raise RuntimeError("the app failed")

        with pytest.raises(RuntimeError, match="the app failed"):
            asyncio.run(fail())
        assert store.open_at_close == set()

    def test_the_lifespan_lets_a_running_pass_end(self):
        store = SlowSweep()

        async def stop_in_a_pass() -> None:
            async with store_backends.store_lifespan(store, {}, "web"):
                await store.started.wait()

        asyncio.run(stop_in_a_pass())
        assert store.ended

    def test_a_stop_in_the_retention_sweep_skips_the_orphan_sweep(self):
        store = SlowRetention()

        async def stop_in_a_pass() -> None:
            async with store_backends.store_lifespan(
                store, {"KATRA_RETENTION_DAYS": "30"}, "web"
            ):
                await store.started.wait()

        asyncio.run(stop_in_a_pass())
        assert store.passes == 0

    def test_the_store_closes_where_the_wait_for_the_sweep_is_cancelled(self):
        store = StalledSweep()

        async def cancel_the_stop() -> None:
            async def serve() -> None:
                async with store_backends.store_lifespan(store, {}, "web"):
                    await store.started.wait()

            app = asyncio.create_task(serve())
            await store.started.wait()
            await asyncio.sleep(0.01)
            app.cancel()
            with pytest.raises(asyncio.CancelledError):
                await app

        asyncio.run(cancel_the_stop())
        assert store.open_at_close is not None

    def test_the_store_closes_where_the_startup_check_fails(self):
        store = RefusedStartup()

        async def start() -> None:
            async with store_backends.store_lifespan(store, {}, "web"):
                pass

        with pytest.raises(StoreConfigError, match="the schema is old"):
            asyncio.run(start())
        assert store.open_at_close == set()

    def test_a_closed_store_serves_its_next_call(self, store):
        """A later app can start over the store that an app closed."""
        record = new_record()

        async def close_then_read() -> JobRecord | None:
            await admit(store, record)
            await store.close()
            return await store.get(record.id)

        assert asyncio.run(close_then_read()).id == record.id


class TestTheRetentionSetting:
    """#1530: unset keeps every job, and a value that is not a period refuses."""

    def test_unset_keeps_every_job(self):
        assert store_backends.retention_days({}) is None

    @pytest.mark.parametrize(
        "value", ["1", "30", str(store_backends.MAX_RETENTION_DAYS)]
    )
    def test_a_whole_number_of_days(self, value):
        assert store_backends.retention_days({"KATRA_RETENTION_DAYS": value}) == int(
            value
        )

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "0",
            "-1",
            "+7",
            " 7",
            "7 ",
            "1.5",
            "1e3",
            "thirty",
            str(store_backends.MAX_RETENTION_DAYS + 1),
            *ISDIGIT_TRAPS,
        ],
    )
    def test_any_other_value_stops_the_startup(self, value):
        with pytest.raises(StoreConfigError, match="KATRA_RETENTION_DAYS"):
            store_backends.retention_days({"KATRA_RETENTION_DAYS": value})


class TestTheInstallLimit:
    """ADR 0142: a job over the install limit on running jobs waits
    ``queued``, an account limit and the install token bound refuse, and a
    claim gives a free place to the oldest waiting job (ADR 0153)."""

    def test_a_job_under_the_limit_takes_a_place(self, store):
        record = new_record()
        admission = reserve(store, record, places=1)
        assert (admission.outcome, admission.waits) == ("admitted", False)
        assert asyncio.run(store.get(record.id)).started_at is not None

    def test_a_job_over_the_limit_waits_queued_with_no_place(self, store):
        reserve(store, new_record("alice"), places=1)
        waiting = new_record("bob")
        admission = reserve(store, waiting, places=1)
        assert (admission.outcome, admission.waits) == ("admitted", True)
        stored = asyncio.run(store.get(waiting.id))
        assert (stored.status, stored.started_at) == ("queued", None)

    def test_a_waiting_job_holds_no_place(self, store):
        reserve(store, new_record("alice"), places=2)
        waiting = new_record("bob")
        reserve(store, waiting, places=1)
        assert asyncio.run(store.claim(2, "web", pass_over=None)) == (waiting.id, "bob")
        assert reserve(store, new_record("carol"), places=3).waits is False

    def test_a_new_job_waits_behind_an_older_waiting_job(self, store):
        first = new_record("alice")
        reserve(store, first, places=1)
        waiting = new_record("bob")
        assert reserve(store, waiting, places=1).waits
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        assert reserve(store, new_record("carol"), places=1).waits
        assert asyncio.run(store.claim(1, "web", pass_over=None)) == (waiting.id, "bob")

    def test_an_account_limit_refuses_before_the_queue(self, store):
        reserve(store, new_record("alice"), places=1)
        refused = reserve(store, new_record("alice"), ceiling=1, places=1)
        assert (refused.outcome, refused.waits) == ("at_ceiling", False)

    def test_a_waiting_job_counts_against_its_account(self, store):
        reserve(store, new_record("alice"), places=1)
        reserve(store, new_record("bob"), places=1)
        refused = reserve(store, new_record("bob"), ceiling=1, places=1)
        assert refused.outcome == "at_ceiling"

    def test_the_install_token_bound_refuses_and_never_queues(self, store):
        budget = POLICY.model_copy(update={"global_max_tokens_per_window": 1000})
        reserve(store, new_record("alice", reserved=900), budget=budget, places=1)
        refused = reserve(
            store, new_record("bob", reserved=900), budget=budget, places=1
        )
        assert (refused.outcome, refused.waits) == ("over_global_budget", False)
        assert [owner for _, owner in asyncio.run(store.queued())] == ["alice"]

    def test_a_claim_gives_a_free_place_to_the_oldest_waiting_job(self, store):
        first = new_record("alice")
        reserve(store, first, places=1)
        older, younger = new_record("bob"), new_record("carol")
        reserve(store, older, places=1)
        reserve(store, younger, places=1)
        assert asyncio.run(store.claim(1, "web", pass_over=None)) is None
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        assert asyncio.run(store.claim(1, "web", pass_over=None)) == (older.id, "bob")
        assert asyncio.run(store.get(older.id)).started_at is not None
        assert asyncio.run(store.claim(1, "web", pass_over=None)) is None
        assert asyncio.run(store.get(younger.id)).started_at is None

    def test_a_waiting_job_of_one_app_counts_at_the_admission_of_the_other(self, store):
        first = new_record("alice")
        reserve(store, first, places=1)
        waiting = new_record("bob")
        assert reserve(store, waiting, places=1).waits
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        v1 = new_record("carol", surface="v1")
        assert reserve(store, v1, places=1).waits
        assert asyncio.run(store.get(v1.id)).started_at is None
        assert asyncio.run(store.claim(1, "web", pass_over=None)) == (waiting.id, "bob")

    def test_each_app_claims_only_its_own_waiting_jobs(self, store):
        reserve(store, new_record("alice"), places=1)
        web, v1 = new_record("bob"), new_record("carol", surface="v1")
        reserve(store, web, places=1)
        reserve(store, v1, places=1)
        assert asyncio.run(store.claim(2, "web", pass_over=None)) == (web.id, "bob")
        assert asyncio.run(store.claim(3, "web", pass_over=None)) == Yielded(v1.id)
        assert asyncio.run(store.claim(3, "web", pass_over=v1.id)) is None
        assert asyncio.run(store.claim(3, "v1", pass_over=None)) == (v1.id, "carol")

    def test_a_claim_leaves_the_place_to_an_older_job_of_the_other_app(self, store):
        first = new_record("alice")
        reserve(store, first, places=1)
        v1, web = new_record("bob", surface="v1"), new_record("carol")
        assert reserve(store, v1, places=1).waits
        assert reserve(store, web, places=1).waits
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        assert asyncio.run(store.claim(1, "web", pass_over=None)) == Yielded(v1.id)
        assert asyncio.run(store.get(web.id)).started_at is None
        assert asyncio.run(store.claim(1, "v1", pass_over=None)) == (v1.id, "bob")

    def test_a_claim_passes_over_the_older_job_of_the_other_app_it_names(self, store):
        first = new_record("alice")
        reserve(store, first, places=1)
        v1, web = new_record("bob", surface="v1"), new_record("carol")
        reserve(store, v1, places=1)
        reserve(store, web, places=1)
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        assert asyncio.run(store.claim(1, "web", pass_over="other")) == Yielded(v1.id)
        assert asyncio.run(store.claim(1, "web", pass_over=v1.id)) == (web.id, "carol")
        assert asyncio.run(store.get(v1.id)).started_at is None

    def test_a_claim_starts_its_own_oldest_job_ahead_of_a_newer_one_of_the_other_app(
        self, store
    ):
        first = new_record("alice")
        reserve(store, first, places=1)
        web, v1 = new_record("bob"), new_record("carol", surface="v1")
        reserve(store, web, places=1)
        reserve(store, v1, places=1)
        for status in ("running", "rejected"):
            first.transition(status)
            asyncio.run(store.save(first))
        assert asyncio.run(store.claim(1, "web", pass_over=None)) == (web.id, "bob")
        assert asyncio.run(store.get(v1.id)).started_at is None

    def test_a_restart_takes_back_only_the_places_of_its_own_app(self, store):
        web, v1 = new_record("alice"), new_record("bob", surface="v1")
        reserve(store, web, places=2)
        reserve(store, v1, places=2)
        asyncio.run(store.fail_running("v1"))
        assert asyncio.run(store.get(web.id)).started_at is not None
        assert asyncio.run(store.get(v1.id)).started_at is None

    def test_a_save_keeps_the_start_and_the_surface_as_stored(self, store):
        record = new_record()
        reserve(store, record, places=1)
        held = asyncio.run(store.get(record.id))
        held.transition("running")
        held.started_at, held.surface = None, "v1"
        asyncio.run(store.save(held))
        stored = asyncio.run(store.get(record.id))
        assert (stored.status, stored.surface) == ("running", "web")
        assert stored.started_at is not None

    def test_a_claim_with_no_waiting_job_claims_nothing(self, store):
        assert asyncio.run(store.claim(1, "web", pass_over=None)) is None

    def test_a_restart_takes_back_the_place_of_a_queued_job(self, store):
        claimed = new_record()
        reserve(store, claimed, places=1)
        assert asyncio.run(store.get(claimed.id)).started_at is not None
        asyncio.run(store.fail_running("web"))
        assert asyncio.run(store.get(claimed.id)).started_at is None
        assert asyncio.run(store.claim(1, "web", pass_over=None)) == (
            claimed.id,
            "alice",
        )


class TestALimitOverride:
    """ADR 0142: a Limit Override replaces the install value of one limit for
    one account, and the bound across every owner has none. Only the ``sql``
    store keeps accounts."""

    @staticmethod
    def override(store, owner: str, **limits) -> None:
        asyncio.run(seed_account(store, owner))
        made = asyncio.run(
            store.account_tables.accounts.set_limits(
                owner, LimitOverride(**limits), actor=Actor()
            )
        )
        assert isinstance(made, list) and made, made

    def test_it_replaces_the_running_job_limit_of_one_account(self, work_store):
        self.override(work_store, "alice", max_running_jobs=2)
        for owner in ("alice", "alice", "bob"):
            assert reserve(work_store, new_record(owner), ceiling=1).outcome == (
                "admitted"
            )
        refused = reserve(work_store, new_record("bob"), ceiling=1)
        assert (refused.outcome, refused.ceiling) == ("at_ceiling", 1)
        refused = reserve(work_store, new_record("alice"), ceiling=1)
        assert (refused.outcome, refused.ceiling) == ("at_ceiling", 2)

    def test_it_replaces_the_jobs_in_each_window(self, work_store):
        self.override(work_store, "alice", max_jobs_per_window=4)
        outcomes = [
            reserve(work_store, terminal(owner)).outcome
            for owner in ("alice",) * 4 + ("bob",) * 4
        ]
        assert outcomes == ["admitted"] * 7 + ["over_rate"]

    def test_it_replaces_the_tokens_in_each_window(self, work_store):
        self.override(work_store, "alice", max_tokens_per_window=1500)
        assert reserve(work_store, new_record("alice", reserved=1500)).outcome == (
            "admitted"
        )
        refused = reserve(work_store, new_record("bob", reserved=1500))
        assert (refused.outcome, refused.max_owner_tokens) == (
            "over_owner_budget",
            1000,
        )

    def test_the_bound_across_every_owner_has_none(self, work_store):
        self.override(work_store, "alice", max_tokens_per_window=10**6)
        reserve(work_store, new_record("bob", reserved=1000))
        refused = reserve(work_store, new_record("alice", reserved=1500))
        assert refused.outcome == "over_global_budget"
        with pytest.raises(ValidationError):
            LimitOverride.model_validate({"global_max_tokens_per_window": 10**6})

    def test_a_cleared_override_uses_the_install_value_again(self, work_store):
        self.override(work_store, "alice", max_running_jobs=2)
        self.override(work_store, "alice")
        reserve(work_store, new_record("alice"), ceiling=1)
        assert reserve(work_store, new_record("alice"), ceiling=1).outcome == (
            "at_ceiling"
        )


def terminal(owner: str) -> JobRecord:
    """A job of ``owner`` that holds no slot and no token."""
    record = new_record(owner)
    record.transition("running")
    record.transition("rejected")
    return record


class TestTheRestartScan:
    """#1529 and ADR 0154: a running job at startup fails, nothing runs it
    again, and a queued job waits for its start."""

    def test_it_fails_each_running_job_and_keeps_each_queued_one(self, store):
        queued = new_record()
        running = new_record()
        running.transition("running")
        for record in (queued, running):
            asyncio.run(admit(store, record))
        assert asyncio.run(store.fail_running("web")) == [running.id]
        record = asyncio.run(store.get(running.id))
        assert (record.status, record.error) == ("failed", RESTART_FAILURE_MESSAGE)
        assert (record.events[-1].kind, record.events[-1].status) == (
            "status",
            "failed",
        )
        assert asyncio.run(store.get(queued.id)).status == "queued"
        assert asyncio.run(store.queued()) == [(queued.id, "alice")]
        assert asyncio.run(store.fail_running("web")) == []

    def test_it_fails_each_queued_job_that_names_no_app(self, store):
        """A queued row with no surface waits in no app's queue, so no claim
        starts it. The restart fails it, so it does not stay queued."""
        orphan = new_record(surface=None)
        web = new_record()
        for record in (orphan, web):
            asyncio.run(admit(store, record))
        assert asyncio.run(store.fail_running("v1")) == [orphan.id]
        record = asyncio.run(store.get(orphan.id))
        assert (record.status, record.error) == ("failed", NEVER_STARTED_MESSAGE)
        assert asyncio.run(store.get(web.id)).status == "queued"

    def test_it_fails_the_jobs_by_age_and_not_by_admission(self, store):
        aged = admitted_youngest_first(store, "running")
        assert asyncio.run(store.fail_running("web")) == aged

    def test_it_lists_the_queued_jobs_oldest_first(self, store):
        aged = admitted_youngest_first(store, "queued")
        assert [job for job, _ in asyncio.run(store.queued())] == aged

    def test_a_waiting_or_terminal_job_stays_as_it_is(self, store):
        jobs = [completed(store)]
        for status in ("awaiting-answers", "failed", "rejected"):
            record = new_record()
            record.transition("running")
            record.transition(status)
            asyncio.run(admit(store, record))
            jobs.append(record.id)
        before = [asyncio.run(store.get(job)) for job in jobs]
        assert asyncio.run(store.fail_running("web")) == []
        assert [asyncio.run(store.get(job)) for job in jobs] == before

    def test_a_failed_job_keeps_its_full_charge(self, store):
        # max(measured, reserved): the vendor billed the lost node runs, and a
        # smaller charge would let a restart reset the budget.
        budget = POLICY.model_copy(update={"max_jobs_per_window": 100})
        first = new_record(reserved=400)
        first.transition("running")
        running = new_record(reserved=400)
        running.transition("running")
        running.unreported_nodes = [
            NodeRun(
                node="extract",
                duration_ms=10,
                usage=TokenUsage(prompt_tokens=10, total_tokens=10),
            )
        ]
        for record in (first, running):
            reserve(store, record, budget=budget)
        asyncio.run(store.fail_running("web"))
        outcome = reserve(store, new_record(reserved=300), budget=budget).outcome
        assert outcome == "over_owner_budget"

    def test_a_failed_job_keeps_every_part_the_scan_does_not_change(self, store):
        parent = completed(store)
        child = follow_up(parent)
        child.transition("running")
        asyncio.run(admit(store, child))
        before = asyncio.run(store.get(child.id))
        assert asyncio.run(store.fail_running("web")) == [child.id]
        after = asyncio.run(store.get(child.id))
        changed = {"status", "measured_tokens", "updated_at", "error", "events"}
        assert after.model_dump(exclude=changed) == before.model_dump(exclude=changed)
        assert after.events[:-1] == before.events

    def test_a_failed_job_frees_its_slot(self, store):
        running = new_record()
        running.transition("running")
        reserve(store, running, ceiling=1)
        asyncio.run(store.fail_running("web"))
        assert reserve(store, new_record(), ceiling=1).outcome == "admitted"


class TestAnEndStateWrite:
    """ADR 0154: each save of a job's status follows the lifecycle table. An
    end state needs ``running``, except ``queued -> failed`` for a job that
    never started, so a job that a later start failed stays failed."""

    def test_a_queued_job_never_saves_as_completed(self, store):
        record = new_record()
        asyncio.run(admit(store, record))
        forged = record.model_copy(
            update={"status": "completed", "report": sample_report()}
        )

        with pytest.raises(StatusMoved, match="queued"):
            asyncio.run(store.save(forged))

        assert asyncio.run(store.get(record.id)).status == "queued"

    def test_a_failed_job_never_saves_as_running(self, store):
        record = new_record()
        asyncio.run(admit(store, record))
        record.transition("failed")
        asyncio.run(store.save(record))

        with pytest.raises(StatusMoved, match="failed"):
            asyncio.run(store.save(record.model_copy(update={"status": "running"})))

        assert asyncio.run(store.get(record.id)).status == "failed"

    def test_a_queued_job_that_never_started_can_fail(self, store):
        record = new_record()
        asyncio.run(admit(store, record))
        record.transition("failed")

        asyncio.run(store.save(record))

        assert asyncio.run(store.get(record.id)).status == "failed"

    def test_a_job_that_a_later_start_failed_stays_failed(self, store):
        record = new_record(reserved=400)
        record.transition("running")
        asyncio.run(admit(store, record))
        asyncio.run(store.fail_running("web"))
        failed = asyncio.run(store.get(record.id))
        record.transition("completed")
        with pytest.raises(StatusMoved):
            asyncio.run(store.save(record))
        assert asyncio.run(store.get(record.id)) == failed
        assert (failed.status, failed.error) == ("failed", RESTART_FAILURE_MESSAGE)

    def test_a_start_between_the_read_and_the_write_refuses_the_save(self, restarting):
        """The write requires the status that the save read, so a start that
        fails the job after the read leaves the job as the start wrote it."""
        record = new_record(reserved=400)
        record.transition("running")
        asyncio.run(admit(restarting, record))
        record.report = sample_report()
        record.transition("completed")

        with pytest.raises(StatusMoved, match="failed"):
            asyncio.run(restarting.save(record))

        stored = asyncio.run(restarting.get(record.id))
        assert (stored.status, stored.error) == ("failed", RESTART_FAILURE_MESSAGE)
        assert stored.report is None

    @pytest.mark.parametrize(
        ("raises", "logged"),
        [
            (False, "as failed; nothing written"),
            (True, "could not store its failed record"),
        ],
        ids=["a run that completes", "a run that raises"],
    )
    def test_the_worker_stops_and_writes_nothing_more(
        self, store, caplog, raises, logged
    ):
        """The store refuses the worker's end state after a later start failed
        the job. A completed end state fails the lifecycle check. A failed
        end state passes it, and the append-only event log refuses it."""
        record = new_record()
        asyncio.run(admit(store, record))

        class Late(StubPipelineRunner):
            """A run that ends after a later start failed its job."""

            async def run(self, job, on_node):
                outcome = await super().run(job, on_node)
                await store.fail_running("web")
                if raises:
                    raise RuntimeError("the run ended after the start")
                return outcome

        with caplog.at_level(logging.WARNING, logger="katra.jobs"):
            asyncio.run(execute_job(store, Late(), record.id, deadline_seconds=5))
        assert logged in caplog.text
        stored = asyncio.run(store.get(record.id))
        assert (stored.status, stored.error) == ("failed", RESTART_FAILURE_MESSAGE)
        assert [event.status for event in stored.events if event.kind == "status"] == [
            "queued",
            "running",
            "failed",
        ]


@pytest.mark.parametrize(
    ("stored", "message"),
    [
        ("failed", "the store holds job job-1 as failed"),
        (None, "the store holds no job job-1"),
        ("a-removed-status", "a status this service does not list"),
    ],
    ids=["a status", "a deleted row", "an unlisted status"],
)
def test_a_refused_save_names_what_the_store_holds(stored, message):
    assert message in str(StatusMoved("job-1", stored))


class TestAFailThatAWriterRaces:
    """A writer that moves the job between the fail's read and its write
    leaves the job as the writer stored it. The fail gives False for that
    job, and the start goes on (ADR 0154)."""

    @staticmethod
    def _moving(monkeypatch, store, move) -> None:
        """Run ``move`` on the stored job after each read of its envelope."""
        read = store.owned

        async def owned(job_id: str, owner_id: str):
            envelope = await read(job_id, owner_id)
            record = await store.get(job_id)
            move(record)
            await store.save(record)
            return envelope

        monkeypatch.setattr(store, "owned", owned)

    def test_a_queued_job_that_a_start_took_stays_running(self, racing, monkeypatch):
        store, _ = racing
        record = new_record()
        asyncio.run(admit(store, record))
        self._moving(monkeypatch, store, lambda job: job.transition("running"))

        assert asyncio.run(store.fail_queued(record.id, NEVER_STARTED_MESSAGE)) is False

        assert asyncio.run(store.get(record.id)).status == "running"

    def test_a_running_job_that_completed_stays_completed(self, racing, monkeypatch):
        store, _ = racing
        record = new_record()
        record.transition("running")
        asyncio.run(admit(store, record))

        def complete(job: JobRecord) -> None:
            job.report = sample_report()
            job.transition("completed")

        self._moving(monkeypatch, store, complete)

        assert asyncio.run(store.fail_running("web")) == []

        assert asyncio.run(store.get(record.id)).status == "completed"


class TestTheSchemaVersion:
    """Each record keeps the ``SCHEMA_VERSION`` that created it, and
    :func:`~katra.jobs.same_schema` reads it (#1532)."""

    def test_a_new_record_holds_the_current_version(self, store):
        record = new_record()
        asyncio.run(admit(store, record))
        held = asyncio.run(store.owned(record.id, "alice"))
        assert held.schema_version == SCHEMA_VERSION
        assert same_schema(held.schema_version)

    @pytest.mark.parametrize("version", ["2.10", "1.0"])
    def test_every_read_and_save_keeps_the_version_the_record_states(
        self, store, version
    ):
        job = waiting(store)
        record = asyncio.run(store.get(job))
        record.schema_version = version
        asyncio.run(store.save(record))
        assert asyncio.run(
            store.save_answers(
                job,
                "alice",
                NO_ANSWERS,
                (),
                (),
                0,
                renames=(),
                control_scopes=None,
                control_facts=None,
            )
        )
        reads = [
            asyncio.run(store.get(job)),
            asyncio.run(store.owned(job, "alice")),
            *asyncio.run(store.owned_jobs("alice")),
        ]
        assert {read.schema_version for read in reads} == {version}

    def test_an_envelope_holds_no_part_the_version_covers(self, store):
        """Each part is read by name, after :func:`same_schema` (#1532)."""
        job = final(store, completed(store))
        whole = asyncio.run(store.get(job))
        envelope = asyncio.run(store.owned(job, "alice"))
        listed = asyncio.run(store.owned_jobs("alice"))[-1]
        for read in (envelope, listed):
            covered = (read.sources, read.report, read.checkpoint, read.resumption)
            assert covered == (None, None, None, None)
        assert asyncio.run(store.sources(job, "alice")) == whole.sources
        assert asyncio.run(store.sources(job, "mallory")) is None

    def test_readable_refuses_another_version_and_an_unreadable_record(self):
        record = new_record()
        unreadable = UnreadableRecord(
            id=record.id,
            owner_id=record.owner_id,
            schema_version=SCHEMA_VERSION,
            system_name=None,
            title=None,
            created_at=record.created_at,
            updated_at=record.updated_at,
            status=None,
            reserved_tokens=0,
            measured_tokens=None,
            surface="web",
        )
        assert readable(record)
        assert not readable(record.model_copy(update={"schema_version": "2.10"}))
        assert not readable(unreadable)

    def test_every_field_states_how_an_envelope_holds_it(self):
        assert RECORD_FIELDS.keys() == JobRecord.model_fields.keys()

    @pytest.mark.parametrize("version", [SCHEMA_VERSION, "2.10"])
    def test_an_envelope_holds_a_versioned_part_only_of_its_own_version(
        self, store, version
    ):
        job = final(store, completed(store))
        record = asyncio.run(store.get(job))
        record.schema_version = version
        asyncio.run(store.save(record))
        whole = asyncio.run(store.get(job))
        left_out = envelope_parts(version)
        for read in (
            asyncio.run(store.owned(job, "alice")),
            asyncio.run(store.owned_jobs("alice"))[-1],
        ):
            for name, value in read:
                if name not in {"events", *left_out}:
                    assert value == getattr(whole, name), name
            assert {name: getattr(read, name) for name in left_out} == left_out
        assert ("answers" in left_out) is not same_schema(version)

    def test_a_save_never_writes_an_envelope(self, store):
        job = completed(store)
        envelope = asyncio.run(store.owned(job, "alice"))
        before = asyncio.run(store.get(job))
        with pytest.raises(ValueError, match="envelope"):
            asyncio.run(store.save(envelope))
        assert asyncio.run(store.get(job)) == before

    def test_the_restart_scan_keeps_the_version_of_a_job_it_fails(self, store):
        record = new_record()
        record.transition("running")
        record.schema_version = "2.10"
        asyncio.run(admit(store, record))
        assert asyncio.run(store.fail_running("web")) == [record.id]
        failed = asyncio.run(store.get(record.id))
        assert (failed.status, failed.schema_version) == ("failed", "2.10")

    @pytest.mark.parametrize(
        ("version", "readable"),
        [
            ("9.4", True),
            ("9.1", False),  # an older minor
            ("9.7", False),  # a newer minor
            ("9", False),
            ("8.4", False),  # an older major
            ("10.0", False),  # a newer major
            ("90.4", False),  # a major that starts with this one
            ("", False),
            (" 9.4", False),
        ],
    )
    def test_same_schema_matches_exactly_what_the_store_returns(
        self, store, monkeypatch, version, readable
    ):
        monkeypatch.setattr(jobs, "SCHEMA_VERSION", "9.4")
        record = new_record()
        record.schema_version = version
        asyncio.run(admit(store, record))
        held = asyncio.run(store.owned(record.id, "alice"))
        assert same_schema(held.schema_version) is readable


class TestAccounts:
    """#2428: a job, a file and a Control belong to an Account that exists
    before them, and no store call makes one."""

    def test_a_job_whose_owner_holds_no_account_is_a_defect(self, store):
        if not isinstance(store, SqlJobStore):
            pytest.skip("the in-memory store keeps no account")
        with pytest.raises(ValueError, match="holds no account"):
            asyncio.run(
                store.reserve(
                    new_record("nobody"), ceiling=100, budget=POLICY, places=100
                )
            )

    def test_a_file_whose_owner_holds_no_account_is_a_defect(self, store):
        if not isinstance(store, SqlJobStore):
            pytest.skip("the in-memory store keeps no account")
        file, text = owner_file("nobody")
        with pytest.raises(ValueError, match="holds no account"):
            asyncio.run(store.add_file(file, text, limit=100))

    def test_a_control_whose_owner_holds_no_account_is_a_defect(self, store):
        if not isinstance(store, SqlJobStore):
            pytest.skip("the in-memory store keeps no account")
        held, texts = control("nobody")
        with pytest.raises(ValueError, match="holds no account"):
            asyncio.run(store.add_control(held, texts, limits=CONTROL_LIMITS))


def owner_file(
    owner: str = "alice", name: str = "Call notes", text: str = "Ana: hi"
) -> tuple[OwnerFile, str]:
    """A new Owner File row of ``owner`` and its text."""
    file = OwnerFile.create(owner_id=owner, name=name, kind="transcript", text=text)
    return file, text


def add(
    store, owner: str = "alice", *, limit: int = 100, **made
) -> tuple[OwnerFile, str]:
    """Add a new Owner File of ``owner``, with an account where it holds none."""
    file, text = owner_file(owner, **made)
    asyncio.run(seed_account(store, owner))
    outcome = asyncio.run(store.add_file(file, text, limit=limit))
    assert outcome == "added"
    return file, text


class TestOwnerFiles:
    """ADR 0118: an Owner File is a row and its text, under one owner."""

    @pytest.fixture
    def store(self, work_store):
        return work_store

    @pytest.mark.parametrize(
        ("kind", "file_format"),
        [
            ("description", "text/plain"),
            ("transcript", "text/plain"),
            ("diagram", "text/vnd.mermaid"),
        ],
    )
    def test_the_kind_gives_the_format(self, kind, file_format):
        file = OwnerFile.create(owner_id="alice", name="A file", kind=kind, text="x")
        assert file.format == file_format

    @pytest.mark.parametrize("kind", ["description", "transcript"])
    @pytest.mark.parametrize("file_format", ["text/vnd.mermaid", "image/png"])
    def test_a_text_kind_holds_only_its_format(self, kind, file_format):
        file = OwnerFile.create(owner_id="alice", name="A file", kind=kind, text="x")
        with pytest.raises(ValidationError, match="is not"):
            file.model_validate(file.model_dump() | {"format": file_format})

    def test_an_image_is_a_diagram_in_png(self):
        image = OwnerFile.create_image(
            owner_id="alice",
            name="A",
            png=IMAGE_PNG,
            source_size=Size(width=4032, height=3024),
        )
        assert (image.kind, image.format, image.is_image) == (
            "diagram",
            "image/png",
            True,
        )
        assert image.source_size == Size(width=4032, height=3024)
        with pytest.raises(ValidationError, match="is not"):
            image.model_validate(image.model_dump() | {"kind": "transcript"})
        with pytest.raises(ValidationError, match="size of its upload"):
            image.model_validate(image.model_dump() | {"source_width": None})

    def test_a_kind_that_no_format_allows_is_refused(self):
        with pytest.raises(ValidationError, match="no upload format allows"):
            OwnerFile.create(owner_id="alice", name="A file", kind="answers", text="x")

    def test_an_added_file_reads_back_with_its_text(self, store):
        file, text = add(store)
        assert asyncio.run(store.file_text(file.id, "alice")) == (file, text)
        assert asyncio.run(store.owned_files("alice")) == [file]

    def test_the_list_is_the_newest_first_and_only_the_owners(self, store):
        older, _ = add(store, name="Older")
        newer, text = owner_file(name="Newer")
        newer = newer.model_copy(
            update={"created_at": older.created_at + timedelta(hours=1)}
        )
        assert asyncio.run(store.add_file(newer, text, limit=100)) == "added"
        add(store, "bob")
        assert [held.name for held in asyncio.run(store.owned_files("alice"))] == [
            "Newer",
            "Older",
        ]

    def test_another_owners_file_reads_as_missing_and_stays(self, store):
        file, text = add(store)
        add(store, "bob", name="Other")
        assert asyncio.run(store.file_text(file.id, "bob")) is None
        assert asyncio.run(store.delete_file(file.id, "bob")) is False
        assert asyncio.run(store.file_text(file.id, "alice")) == (file, text)

    def test_a_delete_keeps_nothing(self, store):
        file, _ = add(store)
        assert asyncio.run(store.delete_file(file.id, "alice")) is True
        assert asyncio.run(store.file_text(file.id, "alice")) is None
        assert asyncio.run(store.owned_files("alice")) == []
        assert asyncio.run(store.delete_file(file.id, "alice")) is False

    def test_a_name_the_owner_uses_is_refused(self, store):
        first, _ = add(store)
        again, _ = owner_file(name=first.name, text="other text")
        outcome = asyncio.run(store.add_file(again, "other text", limit=100))
        assert outcome == "name_in_use"
        assert asyncio.run(store.owned_files("alice")) == [first]
        assert asyncio.run(store.file_text(again.id, "alice")) is None

    @pytest.mark.parametrize("other", ["call notes", "Call notes ", "Call notes"])
    def test_names_are_one_only_where_the_strings_are_equal(self, store, other):
        add(store)
        add(store, name=other)
        assert len(asyncio.run(store.owned_files("alice"))) == 2

    def test_another_owner_may_use_the_name(self, store):
        add(store)
        add(store, "bob")

    def test_the_count_limit_refuses_one_more_file(self, store):
        add(store, name="One", limit=2)
        add(store, name="Two", limit=2)
        file, text = owner_file(name="Three")
        outcome = asyncio.run(store.add_file(file, text, limit=2))
        assert outcome == "over_limit"
        assert len(asyncio.run(store.owned_files("alice"))) == 2

    def test_the_count_comes_before_the_name(self, store):
        first, _ = add(store, limit=1)
        again, text = owner_file(name=first.name)
        assert asyncio.run(store.add_file(again, text, limit=1)) == "over_limit"

    def test_a_text_with_another_digest_is_a_defect(self, store):
        add(store, name="Seed")
        file, _ = owner_file()
        with pytest.raises(ValueError, match="another digest"):
            asyncio.run(store.add_file(file, "changed", limit=100))
        assert asyncio.run(store.file_text(file.id, "alice")) is None

    def test_simultaneous_uploads_never_exceed_the_limit(self, store):
        add(store, name="Seed", limit=3)

        async def scenario():
            start = asyncio.Event()

            async def contend(at: int):
                await start.wait()
                file, text = owner_file(name=f"Racer {at}")
                return await store.add_file(file, text, limit=3)

            racers = [asyncio.create_task(contend(at)) for at in range(12)]
            start.set()
            return await asyncio.gather(*racers)

        outcomes = asyncio.run(scenario())
        assert outcomes.count("added") == 2
        assert len(asyncio.run(store.owned_files("alice"))) == 3


class TestOwnerFileObjects:
    """The text is an object that one row names (ADR 0118)."""

    def keys(self, objects) -> set[str]:
        async def listed():
            return {key async for key, _ in objects.list()}

        return asyncio.run(listed())

    def test_the_text_is_an_object_under_the_file_key(self, held):
        store, objects = held
        file, text = add(store)
        assert asyncio.run(objects.get(file_key("alice", file.id))) == text.encode()

    def test_a_refused_upload_leaves_no_object(self, held):
        store, objects = held
        add(store)
        before = self.keys(objects)
        again, text = owner_file(text="other")
        assert asyncio.run(store.add_file(again, text, limit=100)) == "name_in_use"
        over, text = owner_file(name="Over")
        assert asyncio.run(store.add_file(over, text, limit=1)) == "over_limit"
        assert self.keys(objects) == before

    def test_a_delete_removes_the_object(self, held):
        store, objects = held
        file, _ = add(store)
        asyncio.run(store.delete_file(file.id, "alice"))
        assert asyncio.run(objects.get(file_key("alice", file.id))) is None

    def test_a_text_that_fails_its_digest_raises(self, held):
        store, objects = held
        file, _ = add(store)
        key = file_key("alice", file.id)
        asyncio.run(objects.delete(key))
        asyncio.run(objects.put(key, b"changed"))
        with pytest.raises(CorruptObject):
            asyncio.run(store.file_text(file.id, "alice"))

    def test_the_sweep_deletes_a_file_object_that_no_row_names(self, held):
        store, objects = held
        named, _ = add(store)
        orphan = file_key("alice", owner_file()[0].id)
        foreign = file_key("bob", named.id)
        asyncio.run(objects.put(orphan, b"x"))
        asyncio.run(objects.put(foreign, b"x"))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 2
        assert asyncio.run(objects.get(orphan)) is None
        assert asyncio.run(store.file_text(named.id, "alice")) is not None

    def test_the_sweep_keeps_a_young_file_object(self, held):
        store, objects = held
        orphan = file_key("alice", owner_file()[0].id)
        asyncio.run(objects.put(orphan, b"x"))
        assert asyncio.run(store.sweep_orphans(earlier(), asyncio.Event())) == 0


#: The bounds of a Control save in the tests: a byte limit far over each text.
CONTROL_LIMITS = ControlLimits(
    max_controls=100, max_evidence=3, max_evidence_bytes=1000
)


def control(
    owner: str = "alice",
    name: str = "Orders DB encrypted",
    *,
    scope: tuple[str, str, list[str]] = ("store", "Orders DB", ["orders database"]),
    files: Sequence[tuple[str, str]] = (("rds.tf", "storage_encrypted = true\n"),),
    control_id: str | None = None,
) -> tuple[Control, dict[str, str]]:
    """A new Control of ``owner`` with one evidence file for each pair of a name
    and a text, and the texts by evidence ID."""
    texts = {f"evidence-{uuid4().hex}": text for _, text in files}
    scope_type, scope_name, aliases = scope
    document = ControlDocument.model_validate(
        {
            "id": control_id or f"control-{uuid4().hex}",
            "name": name,
            "scope": {"type": scope_type, "name": scope_name, "aliases": aliases},
            "facts": [
                {"key": ["", "encryption_at_rest", "", "", "", ""], "value": "AES"}
            ],
            "rows": [],
            "evidence": [
                {
                    "id": evidence_id,
                    "name": file_name,
                    "class": "code",
                    "sha256": text_digest(text),
                    "size_bytes": len(text.encode("utf-8")),
                }
                for evidence_id, (file_name, text) in zip(texts, files, strict=True)
            ],
        }
    )
    return Control.create(owner_id=owner, document=document), texts


def save(
    store, owner: str = "alice", *, limits: ControlLimits = CONTROL_LIMITS, **made
) -> tuple[Control, dict[str, str]]:
    """Add a new Control of ``owner``, with an account where it holds none."""
    held, texts = control(owner, **made)
    asyncio.run(seed_account(store, owner))
    outcome = asyncio.run(store.add_control(held, texts, limits=limits))
    assert outcome == "added"
    return held, texts


def edited(held: Control, **changed) -> Control:
    """``held`` with its document changed, saved now."""
    document = held.document.model_copy(update=changed)
    return Control.create(owner_id=held.owner_id, document=document)


def evidence_of(held: Control) -> list[str]:
    return [file.id for file in held.document.evidence]


class TestControls:
    """ADR 0127: a Control is a row and its evidence, under one owner."""

    @pytest.fixture
    def store(self, work_store):
        return work_store

    def test_an_added_control_reads_back(self, store):
        held, texts = save(store)
        assert asyncio.run(store.get_control(held.document.id, "alice")) == held
        assert asyncio.run(store.list_controls("alice")) == [held]
        [evidence_id] = texts
        assert (
            asyncio.run(store.read_evidence(held.document.id, evidence_id, "alice"))
            == texts[evidence_id]
        )

    def test_the_list_is_the_latest_save_first_and_only_the_owners(self, store):
        older, _ = save(store, name="Older")
        newer, texts = control(name="Newer")
        newer = newer.model_copy(
            update={"updated_at": older.updated_at + timedelta(hours=1)}
        )
        assert (
            asyncio.run(store.add_control(newer, texts, limits=CONTROL_LIMITS))
            == "added"
        )
        save(store, "bob")
        assert [
            held.document.name for held in asyncio.run(store.list_controls("alice"))
        ] == ["Newer", "Older"]

    def test_another_owners_control_reads_as_missing_and_stays(self, store):
        held, texts = save(store)
        save(store, "bob", name="Other")
        control_id = held.document.id
        [evidence_id] = texts
        foreign = Control.create(owner_id="bob", document=held.document)
        assert asyncio.run(store.get_control(control_id, "bob")) is None
        assert asyncio.run(store.read_evidence(control_id, evidence_id, "bob")) is None
        assert (
            asyncio.run(
                store.replace_control(
                    foreign,
                    {},
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )
            == "absent"
        )
        assert asyncio.run(store.delete_control(control_id, "bob")) is False
        assert asyncio.run(store.get_control(control_id, "alice")) == held

    def test_an_unlisted_evidence_id_reads_as_missing(self, store):
        held, _ = save(store)
        other = f"evidence-{uuid4().hex}"
        assert (
            asyncio.run(store.read_evidence(held.document.id, other, "alice")) is None
        )

    def test_a_delete_keeps_nothing(self, store):
        held, texts = save(store)
        control_id = held.document.id
        [evidence_id] = texts
        assert asyncio.run(store.delete_control(control_id, "alice")) is True
        assert asyncio.run(store.get_control(control_id, "alice")) is None
        assert asyncio.run(store.list_controls("alice")) == []
        assert (
            asyncio.run(store.read_evidence(control_id, evidence_id, "alice")) is None
        )
        assert asyncio.run(store.delete_control(control_id, "alice")) is False

    def test_a_name_the_owner_uses_is_refused(self, store):
        first, _ = save(store)
        again, texts = control(name=first.document.name, scope=("process", "API", []))
        outcome = asyncio.run(store.add_control(again, texts, limits=CONTROL_LIMITS))
        assert outcome == "name_in_use"
        assert asyncio.run(store.list_controls("alice")) == [first]

    def test_another_owner_may_use_the_name(self, store):
        save(store)
        save(store, "bob")

    def test_the_count_limit_refuses_one_more_control(self, store):
        limits = replace(CONTROL_LIMITS, max_controls=2)
        save(store, name="One", limits=limits)
        save(store, name="Two", limits=limits)
        third, texts = control(name="Three")
        outcome = asyncio.run(store.add_control(third, texts, limits=limits))
        assert outcome == "over_limit"
        assert len(asyncio.run(store.list_controls("alice"))) == 2

    def test_the_evidence_limit_refuses_one_more_file(self, store):
        files = [(f"{at}.txt", f"line {at}\n") for at in range(4)]
        held, texts = control(files=files)
        asyncio.run(seed_account(store, "alice"))
        outcome = asyncio.run(store.add_control(held, texts, limits=CONTROL_LIMITS))
        assert outcome == EvidenceRefusal(
            None,
            "A Control holds at most 3 evidence files. Remove a file before you add"
            " another.",
        )
        assert asyncio.run(store.list_controls("alice")) == []

    def test_a_credential_is_refused_by_line_and_nothing_is_kept(self, store):
        text = "region: eu-west-1\nkey: AKIAIOSFODNN7EXAMPLE\n"
        held, texts = control(files=[("aws.yaml", text)])
        asyncio.run(seed_account(store, "alice"))
        outcome = asyncio.run(store.add_control(held, texts, limits=CONTROL_LIMITS))
        assert outcome == EvidenceRefusal(
            next(iter(texts)),
            "Line 2 of “aws.yaml” looks like it holds a cloud access key ID. The"
            " service did not save the file. Remove the value, then add the file"
            " again.",
        )
        assert asyncio.run(store.list_controls("alice")) == []

    @pytest.mark.parametrize(
        ("theirs", "mine"),
        [
            (("store", "Orders DB", ["edge"]), ("store", "Ledger", ["edge"])),
            (("store", "Orders DB", []), ("store", "Ledger", ["orders-db"])),
            (("store", "Orders DB", ["Ledger"]), ("store", "Ledger", [])),
        ],
    )
    def test_an_alias_that_names_another_scope_of_the_type_is_refused(
        self, store, theirs, mine
    ):
        first, _ = save(store, scope=theirs)
        again, texts = control(name="Second", scope=mine)
        outcome = asyncio.run(store.add_control(again, texts, limits=CONTROL_LIMITS))
        assert outcome == "alias_in_use"
        assert asyncio.run(store.list_controls("alice")) == [first]

    @pytest.mark.parametrize(
        ("owner", "mine"),
        [
            ("alice", ("store", "orders db", ["orders database", "edge"])),
            ("alice", ("process", "Ledger", ["Orders DB"])),
            ("bob", ("store", "Ledger", ["orders database"])),
        ],
    )
    def test_a_scope_may_share_its_name_its_type_or_its_owner(self, store, owner, mine):
        save(store)
        save(store, owner, name="Second", scope=mine)

    def test_a_replace_changes_the_document_in_place(self, store):
        held, _ = save(store)
        renamed = edited(held, name="Renamed")
        outcome = asyncio.run(
            store.replace_control(
                renamed, {}, limits=CONTROL_LIMITS, expected_updated_at=held.updated_at
            )
        )
        assert outcome == "replaced"
        assert asyncio.run(store.list_controls("alice")) == [renamed]
        assert renamed.updated_at > held.updated_at

    def test_a_replace_of_a_stale_control_changes_nothing(self, store):
        """Of two edits that read one version, only the first lands."""
        held, _ = save(store)
        first = edited(held, name="First")
        second = edited(held, name="Second")
        assert (
            asyncio.run(
                store.replace_control(
                    first,
                    {},
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )
            == "replaced"
        )
        assert (
            asyncio.run(
                store.replace_control(
                    second,
                    {},
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )
            == "stale"
        )
        assert asyncio.run(store.get_control(held.document.id, "alice")) == first

    def test_a_replace_adds_and_removes_evidence(self, store):
        held, texts = save(store)
        [old] = texts
        added, new_texts = control(files=[("new.tf", "kms = true\n")])
        changed = edited(held, evidence=added.document.evidence)
        assert (
            asyncio.run(
                store.replace_control(
                    changed,
                    new_texts,
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )
            == "replaced"
        )
        control_id = held.document.id
        [new] = new_texts
        assert asyncio.run(store.read_evidence(control_id, old, "alice")) is None
        assert (
            asyncio.run(store.read_evidence(control_id, new, "alice")) == "kms = true\n"
        )

    def test_a_replace_may_rename_a_kept_file(self, store):
        held, texts = save(store)
        [kept] = held.document.evidence
        changed = edited(held, evidence=[kept.model_copy(update={"name": "main.tf"})])
        assert (
            asyncio.run(
                store.replace_control(
                    changed,
                    {},
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )
            == "replaced"
        )
        assert asyncio.run(
            store.read_evidence(held.document.id, kept.id, "alice")
        ) == next(iter(texts.values()))

    def test_a_replace_is_refused_on_a_name_or_an_alias_in_use(self, store):
        save(store, name="Taken", scope=("process", "API", ["gateway"]))
        held, _ = save(store)
        named = edited(held, name="Taken")
        assert (
            asyncio.run(
                store.replace_control(
                    named,
                    {},
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )
            == "name_in_use"
        )
        scope = held.document.scope.model_copy(
            update={"type": "process", "name": "Admin", "aliases": ["gateway"]}
        )
        aliased = edited(held, scope=scope)
        assert (
            asyncio.run(
                store.replace_control(
                    aliased,
                    {},
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )
            == "alias_in_use"
        )
        assert asyncio.run(store.get_control(held.document.id, "alice")) == held

    def test_a_replace_checks_the_new_evidence(self, store):
        held, _ = save(store)
        added, texts = control(files=[("pem.txt", "-----BEGIN PRIVATE KEY-----\n")])
        changed = edited(held, evidence=added.document.evidence)
        refused = asyncio.run(
            store.replace_control(
                changed,
                texts,
                limits=CONTROL_LIMITS,
                expected_updated_at=held.updated_at,
            )
        )
        assert isinstance(refused, EvidenceRefusal)
        assert refused.message.startswith(
            "Line 1 of “pem.txt” looks like it holds a private key"
        )
        assert asyncio.run(store.get_control(held.document.id, "alice")) == held

    def test_a_kept_file_with_another_digest_is_a_defect(self, store):
        held, _ = save(store)
        [kept] = held.document.evidence
        changed = edited(held, evidence=[kept.model_copy(update={"sha256": "0" * 64})])
        with pytest.raises(ValueError, match="another digest"):
            asyncio.run(
                store.replace_control(
                    changed,
                    {},
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )

    def test_a_new_file_with_no_text_is_a_defect(self, store):
        held, _ = save(store)
        added, _ = control(files=[("new.tf", "kms = true\n")])
        changed = edited(held, evidence=added.document.evidence)
        with pytest.raises(ValueError, match="no text"):
            asyncio.run(
                store.replace_control(
                    changed,
                    {},
                    limits=CONTROL_LIMITS,
                    expected_updated_at=held.updated_at,
                )
            )

    def test_a_text_with_another_digest_is_a_defect(self, store):
        save(store, name="Seed")
        held, texts = control()
        changed = {evidence_id: "changed" for evidence_id in texts}
        with pytest.raises(ValueError, match="another digest"):
            asyncio.run(store.add_control(held, changed, limits=CONTROL_LIMITS))
        assert asyncio.run(store.get_control(held.document.id, "alice")) is None

    @pytest.mark.parametrize("owner", ["alice", "bob"])
    def test_a_held_control_id_is_a_defect_and_changes_nothing(self, store, owner):
        held, texts = save(store)
        save(store, "bob", name="Other")
        again, new_texts = control(owner, "Again", control_id=held.document.id)
        with pytest.raises(ValueError, match="already holds"):
            asyncio.run(store.add_control(again, new_texts, limits=CONTROL_LIMITS))
        assert asyncio.run(store.get_control(held.document.id, "alice")) == held
        [(evidence_id, text)] = texts.items()
        assert (
            asyncio.run(store.read_evidence(held.document.id, evidence_id, "alice"))
            == text
        )

    def test_two_saves_at_one_below_the_limit_admit_one(self, store):
        limits = replace(CONTROL_LIMITS, max_controls=2)
        save(store, name="Seed", limits=limits)

        async def scenario():
            start = asyncio.Event()

            async def contend(at: int):
                await start.wait()
                held, texts = control(name=f"Racer {at}")
                return await store.add_control(held, texts, limits=limits)

            racers = [asyncio.create_task(contend(at)) for at in range(2)]
            start.set()
            return await asyncio.gather(*racers)

        outcomes = asyncio.run(scenario())
        assert sorted(outcomes) == ["added", "over_limit"]
        assert len(asyncio.run(store.list_controls("alice"))) == 2


class TestControlEvidenceObjects:
    """Each evidence file is an object that one row lists (ADR 0127)."""

    def keys(self, objects) -> set[str]:
        async def listed():
            return {key async for key, _ in objects.list()}

        return asyncio.run(listed())

    def test_the_text_is_an_object_under_the_evidence_key(self, held):
        store, objects = held
        control_row, texts = save(store)
        [(evidence_id, text)] = texts.items()
        key = evidence_key("alice", control_row.document.id, evidence_id)
        assert asyncio.run(objects.get(key)) == text.encode()

    def test_a_refused_save_leaves_no_object(self, held):
        store, objects = held
        first, _ = save(store, limits=replace(CONTROL_LIMITS, max_controls=2))
        before = self.keys(objects)
        refused = [
            control(name=first.document.name, scope=("process", "API", [])),
            control(name="Alias", scope=("store", "Ledger", ["orders-db"])),
        ]
        for again, texts in refused:
            assert asyncio.run(
                store.add_control(again, texts, limits=CONTROL_LIMITS)
            ) in {"name_in_use", "alias_in_use"}
        save(store, name="Second", scope=("process", "API", []))
        over, texts = control(name="Over", scope=("process", "Admin", []))
        assert (
            asyncio.run(
                store.add_control(
                    over,
                    texts,
                    limits=replace(CONTROL_LIMITS, max_controls=2),
                )
            )
            == "over_limit"
        )
        assert len(self.keys(objects) - before) == 1
        kept = {
            evidence_key("alice", held.document.id, file.id)
            for held in asyncio.run(store.list_controls("alice"))
            for file in held.document.evidence
        }
        assert self.keys(objects) == kept

    def test_a_replace_removes_a_dropped_object_and_a_refusal_adds_none(self, held):
        store, objects = held
        first, texts = save(store)
        save(store, name="Taken", scope=("process", "API", []))
        [old] = texts
        control_id = first.document.id
        added, new_texts = control(files=[("new.tf", "kms = true\n")])
        refused = edited(first, name="Taken", evidence=added.document.evidence)
        assert (
            asyncio.run(
                store.replace_control(
                    refused,
                    new_texts,
                    limits=CONTROL_LIMITS,
                    expected_updated_at=first.updated_at,
                )
            )
            == "name_in_use"
        )
        [new] = new_texts
        assert asyncio.run(objects.get(evidence_key("alice", control_id, new))) is None
        changed = edited(first, evidence=added.document.evidence)
        assert (
            asyncio.run(
                store.replace_control(
                    changed,
                    new_texts,
                    limits=CONTROL_LIMITS,
                    expected_updated_at=first.updated_at,
                )
            )
            == "replaced"
        )
        assert asyncio.run(objects.get(evidence_key("alice", control_id, old))) is None

    def test_a_delete_removes_each_object(self, held):
        store, objects = held
        first, texts = save(store, files=[("a.txt", "a\n"), ("b.txt", "b\n")])
        asyncio.run(store.delete_control(first.document.id, "alice"))
        for evidence_id in texts:
            key = evidence_key("alice", first.document.id, evidence_id)
            assert asyncio.run(objects.get(key)) is None

    def test_a_file_that_a_replace_drops_during_a_read_reads_as_missing(self, held):
        store, objects = held
        first, texts = save(store)
        [evidence_id] = texts
        added, new_texts = control(files=[("new.tf", "kms = true\n")])
        changed = edited(first, evidence=added.document.evidence)
        read = objects.get

        async def replaced_first(key: str) -> bytes | None:
            await store.replace_control(
                changed,
                new_texts,
                limits=CONTROL_LIMITS,
                expected_updated_at=first.updated_at,
            )
            return await read(key)

        objects.get = replaced_first
        assert (
            asyncio.run(store.read_evidence(first.document.id, evidence_id, "alice"))
            is None
        )

    def test_a_text_that_fails_its_digest_raises(self, held):
        store, objects = held
        first, texts = save(store)
        [evidence_id] = texts
        key = evidence_key("alice", first.document.id, evidence_id)
        asyncio.run(objects.delete(key))
        asyncio.run(objects.put(key, b"changed"))
        with pytest.raises(CorruptObject):
            asyncio.run(store.read_evidence(first.document.id, evidence_id, "alice"))

    def test_the_sweep_deletes_an_evidence_object_that_no_row_lists(self, held):
        store, objects = held
        first, texts = save(store)
        control_id = first.document.id
        [listed] = texts
        unlisted = evidence_key("alice", control_id, f"evidence-{uuid4().hex}")
        unknown = evidence_key("alice", f"control-{uuid4().hex}", listed)
        foreign = evidence_key("bob", control_id, listed)
        for key in (unlisted, unknown, foreign):
            asyncio.run(objects.put(key, b"x"))
        assert asyncio.run(store.sweep_orphans(later(), asyncio.Event())) == 3
        assert self.keys(objects) == {evidence_key("alice", control_id, listed)}
        assert asyncio.run(store.read_evidence(control_id, listed, "alice")) is not None

    def test_the_sweep_keeps_a_young_evidence_object(self, held):
        store, objects = held
        orphan = evidence_key(
            "alice", f"control-{uuid4().hex}", f"evidence-{uuid4().hex}"
        )
        asyncio.run(objects.put(orphan, b"x"))
        assert asyncio.run(store.sweep_orphans(earlier(), asyncio.Event())) == 0


def _quota(store, rec, **bounds) -> Admission:
    """What the store's quota read answers for ``rec``, under the bounds of
    :func:`reserving`."""
    bounds = {"ceiling": 100, "budget": POLICY, "places": 100} | bounds
    return asyncio.run(store.quota(rec, **bounds))


#: Each admission state: the jobs held before the probe, as (owner, status,
#: reserved tokens), and the ceiling.
_QUOTA_STATES: dict[str, tuple[tuple[tuple[str, JobStatus, int], ...], int]] = {
    "admitted": ((), 100),
    "at_ceiling": ((("alice", "running", 0),), 1),
    "over_rate": ((("alice", "rejected", 0),) * 3, 100),
    "over_owner_budget": ((("alice", "running", 1_200),), 100),
    "over_global_budget": (
        (("alice", "running", 900), ("bob", "running", 1_200)),
        100,
    ),
}


class TestTheQuotaReadBeforeTheDiagramRead:
    """The admission asks ``quota`` before it reads a job's diagrams, and
    ``reserve`` after (ADR 0156). Both answer through
    :func:`~katra.jobs.check_bounds`.

    ``account_disabled`` has no row: the in-memory store keeps no account
    state, and the SQL stores read the account for both through one helper.
    """

    @pytest.mark.parametrize("state", sorted(_QUOTA_STATES))
    def test_the_quota_read_and_reserve_give_one_answer(self, store, state):
        held, ceiling = _QUOTA_STATES[state]
        for owner, status, reserved in held:
            record = new_record(owner, reserved=reserved)
            record.transition("running")
            if status != "running":
                record.transition(status)
            asyncio.run(admit(store, record))
        asyncio.run(seed_account(store, "alice"))
        probe = new_record()
        assert _quota(store, probe, ceiling=ceiling).outcome == state
        assert reserve(store, probe, ceiling=ceiling).outcome == state

    def test_a_refused_quota_read_is_a_refused_reserve_at_any_reservation(self, store):
        for _ in range(3):
            record = new_record()
            record.transition("running")
            record.transition("rejected")
            asyncio.run(admit(store, record))
        assert _quota(store, new_record()).outcome == "over_rate"
        assert reserve(store, new_record(reserved=500)).outcome == "over_rate"


class TestReadings:
    """ADR 0164: a reading is a row of its Account, with or without an Owner
    File."""

    NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)

    @pytest.fixture
    def store(self, work_store):
        return work_store

    def confirmed(self, store, row, owner="alice", now=None):
        return asyncio.run(store.confirmed_reading(row.id, owner, now or self.NOW))

    def test_a_direct_reading_reads_back_with_its_image_name(self, store):
        row = held_reading(store, created_at=self.NOW)
        assert self.confirmed(store, row) == (row, "Whiteboard")

    def test_a_files_reading_takes_the_file_name(self, store):
        file = held_image(store)
        row = held_reading(store, owner_file_id=file.id, created_at=self.NOW)
        assert self.confirmed(store, row) == (row, file.name)

    def test_a_draft_and_another_owners_reading_read_as_missing(self, store):
        draft = held_reading(store, state="draft", created_at=self.NOW)
        foreign = held_reading(store, "bob", created_at=self.NOW)
        assert self.confirmed(store, draft) is None
        assert self.confirmed(store, foreign) is None
        assert self.confirmed(store, foreign, owner="bob") is not None

    def test_a_direct_reading_expires_after_a_day_and_a_files_reading_does_not(
        self, store
    ):
        file = held_image(store)
        direct = held_reading(store, created_at=self.NOW)
        kept = held_reading(store, owner_file_id=file.id, created_at=self.NOW)
        later = self.NOW + DIRECT_READING_LIFETIME
        assert self.confirmed(store, direct, now=later - timedelta(seconds=1))
        assert self.confirmed(store, direct, now=later) is None
        assert self.confirmed(store, kept, now=later + timedelta(days=30))

    def test_the_delete_of_a_file_deletes_its_readings(self, store):
        file = held_image(store)
        row = held_reading(store, owner_file_id=file.id, created_at=self.NOW)
        held_reading(store, state="draft", owner_file_id=file.id)
        assert asyncio.run(store.delete_file(file.id, "alice")) is True
        assert self.confirmed(store, row) is None
        again = held_image(store, name="Again")
        held_reading(store, owner_file_id=again.id)
        held_reading(store, state="draft", owner_file_id=again.id)

    def files(self, store, file, owner="alice"):
        return asyncio.run(store.file_readings(file.id, owner))

    def test_a_file_holds_one_confirmed_reading_and_one_draft(self, store):
        file = held_image(store)
        kept = held_reading(store, owner_file_id=file.id)
        held_reading(store, state="draft", owner_file_id=file.id)
        # A second "read again" replaces the draft in one transaction.
        later = held_reading(store, state="draft", owner_file_id=file.id)
        assert self.files(store, file) == [kept, later]

    def test_the_store_adds_only_a_draft_of_the_model_s_read(self, store):
        """A row keeps its draft of the model's read as its ``read_dfd``, so
        the store adds a row only as a draft."""
        file = held_image(store)
        for row in (
            reading_row("alice"),
            reading_row("alice", owner_file_id=file.id),
        ):
            with pytest.raises(ValueError, match="only a draft"):
                asyncio.run(store.add_reading(row))
        assert self.files(store, file) == []

    def test_a_reading_names_only_an_image_file(self, store):
        file, _ = add(store)
        with pytest.raises(ValueError, match="no image Owner File"):
            held_reading(store, owner_file_id=file.id)

    def test_an_image_file_keeps_its_png_and_holds_no_text(self, store):
        file = held_image(store)
        text, _ = add(store, name="Notes")
        assert asyncio.run(store.file_png(file.id, "alice")) == (file, IMAGE_PNG)
        assert asyncio.run(store.file_text(file.id, "alice")) is None
        assert asyncio.run(store.file_png(text.id, "alice")) is None
        assert asyncio.run(store.file_png(file.id, "bob")) is None
        assert asyncio.run(store.image_file(file.id, "alice")) == file
        assert asyncio.run(store.image_file(text.id, "alice")) is None
        assert asyncio.run(store.image_file(file.id, "bob")) is None

    def test_an_edit_writes_only_a_draft_of_the_owner(self, store):
        file = held_image(store)
        kept = held_reading(store, owner_file_id=file.id)
        draft = held_reading(store, state="draft", owner_file_id=file.id)
        dfd = draft.dfd.model_copy(update={"data_flows": ()})
        edit = store.edit_reading
        assert asyncio.run(edit(draft.id, file.id, "bob", dfd)) is None
        assert asyncio.run(edit(kept.id, file.id, "alice", dfd)) is None
        assert asyncio.run(edit(draft.id, "file-" + "0" * 32, "alice", dfd)) is None
        edited = asyncio.run(edit(draft.id, file.id, "alice", dfd))
        assert edited == draft.model_copy(update={"dfd": dfd})
        assert self.files(store, file) == [kept, edited]

    def test_the_confirm_of_a_draft_deletes_the_old_row(self, store):
        file = held_image(store)
        old = held_reading(store, owner_file_id=file.id, created_at=self.NOW)
        draft = held_reading(store, state="draft", owner_file_id=file.id)
        # Until the confirm, the confirmed row's ID still builds a Source.
        assert self.confirmed(store, old) is not None
        row = asyncio.run(
            store.confirm_reading(
                draft.id,
                file.id,
                "alice",
                draft.dfd,
                confirmed_by="carol",
                now=self.NOW,
            )
        )
        assert row is not None
        assert (row.state, row.confirmed_by, row.confirmed_at) == (
            "confirmed",
            "carol",
            self.NOW,
        )
        assert self.confirmed(store, old) is None
        assert self.confirmed(store, row) == (row, file.name)
        assert self.files(store, file) == [row]

    def test_the_store_decides_each_origin_from_the_draft_of_the_read(self, store):
        """An edit and a confirm send ``added`` for each read item and
        ``read`` for a new one. Each written row holds the origins that the
        draft of the model's read gives, also after an earlier edit."""
        file = held_image(store)
        draft = held_reading(store, state="draft", owner_file_id=file.id)
        data = draft.dfd.model_dump(mode="json")
        for key in ("trust_boundaries", "elements", "data_flows"):
            data[key] = [item | {"origin": "added"} for item in data[key]]
        data["elements"].append(dfd_element("Cache", "data_store", None))
        data["data_flows"].append(dfd_flow("Web App", "Cache", "Sessions"))
        sent = TypedDfd.model_validate(data)
        expected = (
            ["read", "read"],
            ["read", "read", "read", "added"],
            ["read", "read", "added"],
        )

        def origins(row):
            assert row is not None
            dfd = row.dfd
            return tuple(
                [item.origin for item in items]
                for items in (dfd.trust_boundaries, dfd.elements, dfd.data_flows)
            )

        edited = asyncio.run(store.edit_reading(draft.id, file.id, "alice", sent))
        assert origins(edited) == expected
        assert (
            origins(asyncio.run(store.edit_reading(draft.id, file.id, "alice", sent)))
            == expected
        )
        done = asyncio.run(
            store.confirm_reading(
                draft.id, file.id, "alice", sent, confirmed_by="alice", now=self.NOW
            )
        )
        assert origins(done) == expected
        again = asyncio.run(
            store.confirm_reading(
                draft.id, file.id, "alice", sent, confirmed_by="alice", now=self.NOW
            )
        )
        assert origins(again) == expected
        direct = held_reading(store, state="draft")
        assert (
            origins(asyncio.run(store.edit_reading(direct.id, None, "alice", sent)))
            == expected
        )

    def test_a_confirm_refuses_an_open_end_and_another_owner(self, store):
        file = held_image(store)
        draft = held_reading(store, state="draft", owner_file_id=file.id)
        flow = draft.dfd.data_flows[0]
        boundary = draft.dfd.trust_boundaries[0].name
        opened = draft.dfd.model_copy(
            update={
                "data_flows": (
                    flow.model_copy(
                        update={"source": DfdEnd(kind="trust_boundary", name=boundary)}
                    ),
                    *draft.dfd.data_flows[1:],
                )
            }
        )

        def confirm(dfd, owner="alice"):
            return asyncio.run(
                store.confirm_reading(
                    draft.id, file.id, owner, dfd, confirmed_by=owner, now=self.NOW
                )
            )

        with pytest.raises(ValueError, match="point each end at an element"):
            confirm(opened)
        assert confirm(draft.dfd, owner="bob") is None
        assert self.files(store, file) == [draft]

    def confirm(self, store, row, file):
        return store.confirm_reading(
            row.id, file.id, "alice", row.dfd, confirmed_by="alice", now=self.NOW
        )

    def test_a_confirm_of_a_replaced_draft_finds_no_row(self, store):
        """A "read again" replaces the draft before its confirm: the confirm
        reads as missing, and the confirmed reading stays."""
        file = held_image(store)
        kept = held_reading(store, owner_file_id=file.id)
        draft = held_reading(store, state="draft", owner_file_id=file.id)
        later = held_reading(store, state="draft", owner_file_id=file.id)
        assert asyncio.run(self.confirm(store, draft, file)) is None
        assert self.files(store, file) == [kept, later]

    def test_a_confirm_beside_a_read_again_ends_with_one_of_them_first(self, store):
        """The confirm locks its row, so on each store the two writes end in
        the state of the confirm first or of the "read again" first. On
        PostgreSQL the server lane runs the two writes on two connections; on
        SQLite the writes run one after the other."""
        file = held_image(store)
        kept = held_reading(store, owner_file_id=file.id)
        draft = held_reading(store, state="draft", owner_file_id=file.id)
        again = reading_row("alice", state="draft", owner_file_id=file.id)

        async def both():
            return await asyncio.gather(
                self.confirm(store, draft, file), store.add_reading(again)
            )

        done, _ = asyncio.run(both())
        held = self.files(store, file)
        if done is None:
            assert held == [kept, again]
        else:
            assert [(row.id, row.state) for row in held] == [
                (draft.id, "confirmed"),
                (again.id, "draft"),
            ]

    def test_a_confirm_waits_for_the_lock_that_the_delete_of_the_file_takes(
        self, store
    ):
        """The confirm takes the file row's lock first, the lock that the
        delete of the file takes first. So a confirm beside a delete of the
        file waits for it, and then finds no file, with no deadlock."""
        if store._engine.dialect.name != "postgresql":
            pytest.skip(
                "SQLite runs one write transaction at a time, so no write waits"
                " on a row lock there; the PostgreSQL server lane runs this test"
            )
        file = held_image(store)
        held_reading(store, owner_file_id=file.id)
        draft = held_reading(store, state="draft", owner_file_id=file.id)

        async def scenario():
            locked = asyncio.Event()
            release = asyncio.Event()

            async def delete_the_file():
                async with store._transaction(writes=True) as connection:
                    await connection.execute(
                        select(sql_store.owner_files.c.id)
                        .where(sql_store.owner_files.c.id == file.id)
                        .with_for_update()
                    )
                    locked.set()
                    await release.wait()
                    await connection.execute(
                        delete(sql_store.owner_files).where(
                            sql_store.owner_files.c.id == file.id
                        )
                    )

            holder = asyncio.create_task(delete_the_file())
            await asyncio.wait_for(locked.wait(), timeout=10)
            confirm = asyncio.create_task(self.confirm(store, draft, file))
            await asyncio.sleep(0.5)
            waited = not confirm.done()
            release.set()
            await asyncio.wait_for(holder, timeout=10)
            return waited, await asyncio.wait_for(confirm, timeout=10)

        waited, confirmed = asyncio.run(scenario())
        assert waited
        assert confirmed is None
        assert self.files(store, file) == []

    def test_a_row_gone_after_the_lock_rolls_the_confirm_back(self, store, monkeypatch):
        """Where the update finds no row, the confirm reads as missing and the
        delete of the confirmed row rolls back."""
        file = held_image(store)
        kept = held_reading(store, owner_file_id=file.id)
        draft = held_reading(store, state="draft", owner_file_id=file.id)
        removed = sql_store.delete

        class Both:
            """A delete of the confirmed row that also takes the draft, as a
            write that the lock did not hold out would."""

            def __init__(self, table):
                self.statement = removed(table)

            def where(self, *_):
                return self.statement.where(
                    sql_store.readings.c.owner_file_id == file.id
                )

        monkeypatch.setattr(sql_store, "delete", Both)
        assert asyncio.run(self.confirm(store, draft, file)) is None
        monkeypatch.undo()
        assert self.files(store, file) == [kept, draft]

    def test_a_discard_deletes_only_a_draft(self, store):
        file = held_image(store)
        kept = held_reading(store, owner_file_id=file.id)
        draft = held_reading(store, state="draft", owner_file_id=file.id)
        discard = store.discard_reading
        assert asyncio.run(discard(draft.id, file.id, "bob")) is False
        assert asyncio.run(discard(kept.id, file.id, "alice")) is False
        assert asyncio.run(discard(draft.id, file.id, "alice")) is True
        assert self.files(store, file) == [kept]

    def test_a_reading_names_only_a_file_of_its_owner(self, store):
        file = held_image(store, "bob")
        with pytest.raises(ValueError, match="no image Owner File"):
            held_reading(store, owner_file_id=file.id)

    def test_an_image_name_follows_the_rule_of_a_name(self, store):
        row = reading_row("alice", state="draft").model_copy(
            update={"name": "white\u202eboard"}
        )
        asyncio.run(seed_account(store, "alice"))
        with pytest.raises(ValueError, match="formatting"):
            asyncio.run(store.add_reading(row))

    def test_the_sweep_deletes_each_direct_reading_past_its_day(self, store):
        file = held_image(store)
        old = held_reading(store, created_at=self.NOW - DIRECT_READING_LIFETIME)
        young = held_reading(store, created_at=self.NOW)
        kept = held_reading(
            store,
            owner_file_id=file.id,
            created_at=self.NOW - DIRECT_READING_LIFETIME,
        )
        assert asyncio.run(store.sweep_readings(self.NOW)) == 1
        far = self.NOW - timedelta(days=1)
        assert self.confirmed(store, old, now=far) is None
        assert self.confirmed(store, young) is not None
        assert self.confirmed(store, kept) is not None
