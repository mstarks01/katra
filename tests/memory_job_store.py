"""A job store held in a dict, which the store contract tests run beside each
``sql`` pair."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from itertools import chain
from typing import Any

from katra.answer_sets import AnswerSet, SentAnswers
from katra.budgets import BudgetPolicy, spent_tokens
from katra.carried_renames import ElementRename
from katra.claims import UnknownKey
from katra.fact_answers import FactAnswer, SkipKey
from katra.job_controls import ControlFacts, ControlResolution, CopiedControl
from katra.jobs import (
    NO_ADDITIONS,
    RESTART_FAILURES,
    Additions,
    Admission,
    Checkpoint,
    Claimed,
    DeleteRefusal,
    EnvelopeRead,
    JobEvent,
    JobRecord,
    JobStatus,
    QueuedFailureKind,
    Resumption,
    Surface,
    UsageRow,
    Yielded,
    additions_of,
    check_bounds,
    check_job_save,
    check_status_save,
    check_tokens,
    ended,
    envelope_parts,
    holds_a_place,
    holds_a_slot,
    locks_its_parent,
    parent_of,
    reading_usage,
    report_digest,
    store_failed,
)
from katra.report import Report
from katra.sources import Source


def _parent_id(row: JobRecord | UsageRow) -> str | None:
    return parent_of(row) if isinstance(row, JobRecord) else row.parent_id


def _waits(record: JobRecord) -> bool:
    """Whether ``record`` waits for a place: it is ``queued``, no place went
    to it, and it names an app. Admission counts the waiting jobs of both
    apps. A claim reads the oldest of them. It starts that job where the job
    is of its own app, leaves the place to the other app where it is not, and
    starts its own oldest job where it passes that job over. This store keeps
    no account."""
    return (
        record.status == "queued"
        and record.started_at is None
        and record.surface is not None
    )


def _by_creation(record: JobRecord) -> tuple[datetime, str]:
    """The order of a listing oldest first, as a SQL store sorts its rows."""
    return record.created_at, record.id


def _by_update(record: JobRecord) -> tuple[datetime, str]:
    """The order of a listing oldest update first, as a SQL store sorts its rows."""
    return record.updated_at, record.id


class InMemoryJobStore:
    """Dict-backed store; hands out copies so callers must ``save`` mutations.

    A deleted job leaves a :class:`UsageRow`, which this store keeps for the
    life of the process: admission reads it, and no route does.
    """

    #: A restart loses every job this store holds.
    durable = False

    def __init__(self) -> None:
        self._records: dict[str, JobRecord] = {}
        self._usage: dict[str, UsageRow] = {}

    def _rows(self) -> Iterator[JobRecord | UsageRow]:
        """Every job admission counts: the records held, and the usage rows left."""
        return chain(self._records.values(), self._usage.values())

    def _window(
        self, owner_id: str, since: datetime
    ) -> tuple[list[JobRecord | UsageRow], int]:
        """Each job and reading of ``owner_id``, and what every other owner
        spent since ``since``."""
        held = [job for job in self._rows() if job.owner_id == owner_id]
        other_tokens = spent_tokens(
            (job.reserved_tokens, job.measured_tokens)
            for job in self._rows()
            if job.owner_id != owner_id and job.created_at >= since
        )
        return held, other_tokens

    async def startup_check(self) -> None:
        """Nothing to check: this store needs no schema and no object store."""

    async def close(self) -> None:
        """Nothing to release: this store holds no connection."""

    async def quota(
        self,
        record: JobRecord,
        *,
        ceiling: int,
        budget: BudgetPolicy,
        places: int,
    ) -> Admission:
        """:func:`check_bounds` over this store's jobs, with no insert."""
        records = self._records.values()
        held, other_tokens = self._window(record.owner_id, budget.window_start())
        return check_bounds(
            record,
            held,
            other_tokens=other_tokens,
            ceiling=ceiling,
            budget=budget,
            places=places,
            running=sum(1 for held in records if holds_a_place(held)),
            waiting=sum(1 for held in records if _waits(held)),
        )

    async def reserve(
        self,
        record: JobRecord,
        *,
        ceiling: int,
        budget: BudgetPolicy,
        places: int,
    ) -> Admission:
        """Check every admission bound and insert, as one step.

        Atomic here because the body awaits nothing: asyncio can only switch
        tasks at an ``await``, so no second submission runs between the count and
        the insert. That is this backend's whole claim, and it is a property of
        the coroutine rather than of a lock — a networked backend cannot borrow
        it and needs the count and the insert inside one transaction or one
        conditional write.

        The count is a scan rather than a maintained counter, because the records
        are the truth and a counter is a second copy of it that can drift — every
        path that ends a job would have to remember to decrement, and the one that
        forgets leaks ceiling until the process restarts. This store retains
        terminal records, so the scan is linear in everything the process has ever
        run; that is the same growth the dict itself already has, and bounding it
        is a property of the backend rather than of this count.

        A duplicate id is settled before every bound, so a record the store
        already holds is never also counted against the budgets it is already
        inside. The ID of a deleted job is a duplicate too, because its usage
        row keeps it. Then the parent: the owner must hold it, no other
        child may lock it, and its revision must be the record's. Last,
        :func:`check_bounds` checks the bounds. The admission of a child clears
        its parent's ``continue_refusal`` in the same step (ADR 0125).
        """
        if record.id in self._records or record.id in self._usage:
            return Admission(outcome="duplicate", active=0)
        parent = parent_of(record)
        if parent is not None:
            parent_record = self._records.get(parent)
            if parent_record is None or parent_record.owner_id != record.owner_id:
                return Admission(outcome="parent_missing", active=0)
            if record.adds is not None:
                if record.adds in self._additions(parent, record.owner_id).jobs:
                    return Admission(outcome="already_added", active=0)
            elif self._resumed_by(parent) is not None:
                return Admission(outcome="resumed_already", active=0)
            if parent_record.revision != record.parent_revision:
                return Admission(outcome="parent_stale", active=0)

        admission = await self.quota(
            record, ceiling=ceiling, budget=budget, places=places
        )
        if admission.outcome == "admitted":
            if parent is not None:
                self._records[parent].continue_refusal = None
            started_at = None if admission.waits else datetime.now(UTC)
            self._records[record.id] = record.model_copy(
                deep=True, update={"started_at": started_at}
            )
        return admission

    async def reading_window(
        self, owner_id: str, tokens: int, *, budget: BudgetPolicy
    ) -> Admission:
        """Check the token bounds as :meth:`reserve_reading` does, and keep no
        row."""
        held, other_tokens = self._window(owner_id, budget.window_start())
        return check_tokens(tokens, held, other_tokens=other_tokens, budget=budget)

    async def reserve_reading(
        self, reading_id: str, owner_id: str, tokens: int, *, budget: BudgetPolicy
    ) -> Admission:
        """Check the token bounds and keep the reading's usage row, as one step:
        atomic here because the body awaits nothing, as in :meth:`reserve`.
        This store keeps no account, so no account is disabled."""
        if reading_id in self._records or reading_id in self._usage:
            return Admission(outcome="duplicate", active=0)
        held, other_tokens = self._window(owner_id, budget.window_start())
        admission = check_tokens(tokens, held, other_tokens=other_tokens, budget=budget)
        if admission.outcome == "admitted":
            self._usage[reading_id] = reading_usage(reading_id, owner_id, tokens)
        return admission

    async def settle_reading(
        self, reading_id: str, *, measured: int | None, status: JobStatus
    ) -> None:
        """End the reading's usage row with ``status``, and ``measured`` where
        the call measured its tokens."""
        row = self._usage[reading_id]
        self._usage[reading_id] = replace(
            row,
            status=status,
            measured_tokens=row.measured_tokens if measured is None else measured,
        )

    def _resumed_by(self, parent_id: str) -> str | None:
        """The resumed job of ``parent_id`` that locks it, if any.

        **The in-memory store's reader of "does this job still take
        answers".** ``SqlJobStore._resumed_by`` is the SQL store's, and both ask
        :func:`locks_its_parent`. A job takes
        one resumed job: a report's follow-up runs the analysis once (ADR
        0054), and a paused job's answers start one analysis. A job an
        amendment started locks its paused job the same way (ADR 0072). A
        child that :func:`locks_its_parent` refuses read nothing into a report,
        so its parent takes answers again. Admission, a save and the questions
        route all ask this.
        """
        return next(
            (
                child.job_id if isinstance(child, UsageRow) else child.id
                for child in self._rows()
                if _parent_id(child) == parent_id and locks_its_parent(child)
            ),
            None,
        )

    async def resumed_by(self, job_id: str, owner_id: str) -> str | None:
        """The ID of the owned job's resumed job that locks it, or ``None``.

        ``None`` too where the job is not the owner's, as every other read
        answers a foreign job.
        """
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return None
        return self._resumed_by(job_id)

    def _additions(self, job_id: str, owner_id: str) -> Additions:
        rows = {
            row.job_id if isinstance(row, UsageRow) else row.id: row
            for row in self._rows()
            if row.owner_id == owner_id
        }
        if job_id not in rows:
            return NO_ADDITIONS
        parents = {each: _parent_id(row) for each, row in rows.items()}

        def root(each: str) -> str:
            above = parents.get(each)
            return each if above is None else root(above)

        assessment = {
            each: row for each, row in rows.items() if root(each) == root(job_id)
        }
        return additions_of(job_id, assessment, parents, self._records)

    async def additions(self, job_id: str, owner_id: str) -> Additions:
        return self._additions(job_id, owner_id)

    async def get(self, job_id: str) -> JobRecord | None:
        record = self._records.get(job_id)
        return None if record is None else record.model_copy(deep=True)

    async def owned(self, job_id: str, owner_id: str) -> JobRecord | None:
        """The record ``owner_id`` owns, as an envelope, or ``None``.

        What the status and event routes need: they read the envelope and never
        the analysis. The envelope leaves out each part that the schema
        version covers, as on every store. The report, the checkpoint and the
        resumption are also nearly all of a record's weight.
        Copying them is work no caller asked for, and a read carries none of
        the bounds admission does — no ceiling, no rate, no budget — so a caller
        who polls a job makes the process copy each of them per request, on
        the event loop. A route that needs one of them asks for it by name:
        :meth:`report_json`, :meth:`report`, :meth:`checkpoint`.

        Ownership is checked before anything is copied, so a foreign job takes
        the same work as a missing one. Answering the same ``None`` for both is
        what keeps a job id from being probed for existence, and answering it at
        the same *speed* is the other half of that.
        """
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return None
        envelope = record.model_copy(update=envelope_parts(record.schema_version))
        return envelope.model_copy(deep=True)

    async def sources(self, job_id: str, owner_id: str) -> list[Source] | None:
        """The owned job's sources, as a copy, or ``None``.

        Ownership is re-checked, as :meth:`report_json` does.
        """
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id or record.sources is None:
            return None
        return [source.model_copy(deep=True) for source in record.sources]

    async def controls(self, job_id: str, owner_id: str) -> list[CopiedControl] | None:
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return None
        return list(record.controls)

    async def report_json(self, job_id: str, owner_id: str) -> dict[str, Any] | None:
        """The owned job's report, already JSON, or ``None`` if it has none.

        Serialized straight off the stored record. ``model_dump`` builds a fresh
        structure that aliases nothing the record holds, so the deep copy a
        caller would otherwise take first is a second copy of the same bytes.

        Ownership is re-checked rather than assumed of the caller: this reads
        the one thing on the record worth reading.
        """
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return None
        if record.report is None:
            return None
        return record.report.model_dump(mode="json")

    async def report(self, job_id: str, owner_id: str) -> Report | None:
        """The owned job's report, as a copy the caller may keep, or ``None``.

        One pass over the stored report. Serializing it with :meth:`report_json`
        and validating the result again is two passes to reach the same object.
        Ownership is re-checked, as :meth:`report_json` does.
        """
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return None
        if record.report is None:
            return None
        return record.report.model_copy(deep=True)

    async def checkpoint(self, job_id: str, owner_id: str) -> Checkpoint | None:
        """The owned job's checkpoint, as a copy the caller may keep, or ``None``.

        The only route that reads a checkpoint asks for it here, so a status
        read never copies it. Ownership is re-checked, as :meth:`report_json`
        does.
        """
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return None
        if record.checkpoint is None:
            return None
        return record.checkpoint.model_copy(deep=True)

    async def resumption(self, job_id: str, owner_id: str) -> Resumption | None:
        """The owned job's resumption, as a copy, or ``None``.

        The envelope leaves it out, and a finished job's
        questions need it: whether the job came from a report's answers is
        whether its report is final (ADR 0054).
        """
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return None
        if record.resumption is None:
            return None
        return record.resumption.model_copy(deep=True)

    async def events_after(
        self, job_id: str, seen: int
    ) -> tuple[JobStatus, list[JobEvent]] | None:
        """The job's status and the events past ``seen``, and nothing else.

        The SSE endpoint asks this on every poll, so it copies the events a
        client has not seen rather than the record they hang off, whose report
        can be hundreds of kilobytes.
        """
        record = self._records.get(job_id)
        if record is None:
            return None
        return record.status, [
            event.model_copy(deep=True) for event in record.events[seen:]
        ]

    async def save(self, record: JobRecord) -> None:
        held = self._records.get(record.id)
        if held is None:
            raise ValueError(f"job {record.id!r} does not exist")
        check_status_save(record, held.status)
        digest = None if held.report is None else report_digest(held.report)
        check_job_save(record, digest, held.events)
        self._records[record.id] = record.model_copy(
            deep=True,
            update={
                name: getattr(held, name)
                for name in ("title", "continue_refusal", "started_at", "surface")
            },
        )

    async def save_answers(
        self,
        job_id: str,
        owner_id: str,
        answers: AnswerSet,
        shown: Sequence[UnknownKey],
        skipped: Sequence[SkipKey],
        revision: int,
        *,
        renames: Sequence[ElementRename],
        control_scopes: Sequence[ControlResolution] | None,
        control_facts: Sequence[ControlFacts] | None,
    ) -> bool:
        """Keep the saved answers of a job that still waits for them.

        ``shown`` is every early question the pause has shown, ``skipped``
        every one its submitter skipped for now, ``renames`` every rename
        of a carried answer's element (ADR 0116), and ``control_scopes`` the
        resolution of each copied Control (ADR 0124), and ``control_facts``
        what each applied Control writes (ADR 0125). ``revision`` is the
        revision the save read: the check and the next revision are one step,
        so of two saves that read one revision only the first lands. Only these
        change, so the checkpoint an envelope read leaves
        behind is kept. False where the job is not the owner's, no longer
        waits, or its answers already started a resumed job that nothing
        reads a later save into, and nothing is written.
        """
        record = self._records.get(job_id)
        if (
            record is None
            or record.owner_id != owner_id
            or record.status != "awaiting-answers"
            or record.revision != revision
            or self._resumed_by(job_id) is not None
        ):
            return False
        record.revision += 1
        record.answers = answers
        record.shown_early = list(shown)
        record.skipped_early = list(skipped)
        record.carried_renames = list(renames)
        record.control_scopes = None if control_scopes is None else list(control_scopes)
        record.control_facts = None if control_facts is None else list(control_facts)
        record.updated_at = datetime.now(UTC)
        return True

    async def save_draft(
        self,
        job_id: str,
        owner_id: str,
        draft: SentAnswers,
        revision: int,
    ) -> bool:
        """Keep a finished report's draft answers, which run nothing (ADR 0070).

        ``draft`` is every draft answer so far. ``revision`` is
        the revision the save read: the check and the next revision are one
        step, as for :meth:`save_answers`. False where the job is not the
        owner's, has no report, has a final report, or its answers already
        started a resumed job, and nothing is written.
        """
        record = self._records.get(job_id)
        if (
            record is None
            or record.owner_id != owner_id
            or record.status != "completed"
            or record.final()
            or record.revision != revision
            or self._resumed_by(job_id) is not None
        ):
            return False
        record.revision += 1
        record.draft = draft
        record.updated_at = datetime.now(UTC)
        return True

    async def save_corrections(
        self,
        job_id: str,
        owner_id: str,
        corrections: Sequence[FactAnswer],
        revision: int,
    ) -> bool:
        """Keep a final report's corrections.

        ``corrections`` is every correction so far. ``revision`` is the
        revision the correction read: the check and the next revision are one
        step, as for :meth:`save_answers`. False where the job is not the
        owner's, its report is not final, or another save moved its revision,
        and nothing is written.
        """
        record = self._records.get(job_id)
        if (
            record is None
            or record.owner_id != owner_id
            or record.status != "completed"
            or not record.final()
            or record.revision != revision
        ):
            return False
        record.revision += 1
        record.corrections = list(corrections)
        record.updated_at = datetime.now(UTC)
        return True

    async def set_title(self, job_id: str, owner_id: str, title: str | None) -> bool:
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return False
        record.title = title
        return True

    async def set_continue_refusal(
        self, job_id: str, owner_id: str, refusal: str
    ) -> bool:
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return False
        record.continue_refusal = refusal
        return True

    async def owned_jobs(self, owner_id: str) -> list[EnvelopeRead]:
        """Every job of the owner, as envelopes, oldest first.

        A deleted job is not listed: its usage row is admission's to read.
        This store holds each record as it parsed it, so it holds no
        :class:`~katra.jobs.UnreadableRecord`.
        """
        return [
            await self.owned(record.id, owner_id)  # type: ignore[misc]
            for record in sorted(self._records.values(), key=_by_creation)
            if record.owner_id == owner_id
        ]

    async def delete(
        self, job_id: str, owner_id: str, *, updated_before: datetime | None = None
    ) -> int | DeleteRefusal:
        """Remove the owned job's content, and keep its usage row (ADR 0066).

        Only a job that has :func:`ended` can be deleted: a job in flight
        holds a slot its run releases. A job whose child holds a slot stays
        too (ADR 0107). A :class:`DeleteRefusal` where nothing changes, else
        ``0``: this store holds no objects.
        """
        record = self._records.get(job_id)
        if record is None or record.owner_id != owner_id:
            return DeleteRefusal("absent")
        if not ended(record):
            return DeleteRefusal("in_flight")
        if updated_before is not None and record.updated_at >= updated_before:
            return DeleteRefusal("changed")
        # A usage row holds no slot, so only the records can keep the job.
        for child in self._records.values():
            if parent_of(child) == job_id and holds_a_slot(child):
                return DeleteRefusal("child", child.id)
        del self._records[job_id]
        self._usage[job_id] = UsageRow(
            job_id=job_id,
            owner_id=record.owner_id,
            created_at=record.created_at,
            reserved_tokens=record.reserved_tokens,
            measured_tokens=record.measured_tokens,
            status=record.status,
            parent_id=parent_of(record),
            adds=record.adds,
        )
        return 0

    async def expired(self, before: datetime) -> list[tuple[str, str]]:
        return [
            (record.id, record.owner_id)
            for record in sorted(self._records.values(), key=_by_update)
            if ended(record) and record.updated_at < before
        ]

    async def sweep_orphans(self, before: datetime, stop: asyncio.Event) -> int:
        """Remove nothing: this store holds no objects."""
        return 0

    async def fail_running(self, surface: Surface) -> list[str]:
        """Fail each running job as ``service_restarted``.

        The restart scan (#1529, ADR 0154). A running job at startup has no
        run left to finish it. Each failed job keeps its full charge and gets
        a status event, as :meth:`JobRecord.transition` settles it. A queued
        job waits for its start, and a terminal job, which includes one in
        ``awaiting-answers``, stays as it is. A queued job that names no app
        fails as ``never_started``. Returns the IDs of the
        failed jobs.
        """
        failed = []
        for record in sorted(self._records.values(), key=_by_creation):
            if record.status == "queued" and record.surface == surface:
                record.started_at = None
            fails = record.status == "running" or (
                record.status == "queued" and record.surface is None
            )
            if not fails:
                continue
            store_failed(record, RESTART_FAILURES[record.status])
            failed.append(record.id)
        return failed

    async def queued(self) -> list[tuple[str, str]]:
        return [
            (record.id, record.owner_id)
            for record in sorted(self._records.values(), key=_by_creation)
            if record.status == "queued"
        ]

    async def claim(
        self, places: int, surface: Surface, *, pass_over: str | None
    ) -> Claimed | Yielded | None:
        """:meth:`~katra.jobs.JobStore.claim`. This store keeps no account."""
        records = sorted(self._records.values(), key=_by_creation)
        if sum(1 for record in records if holds_a_place(record)) >= places:
            return None
        waiting = [record for record in records if _waits(record)]
        if not waiting:
            return None
        if waiting[0].surface != surface and waiting[0].id != pass_over:
            return Yielded(waiting[0].id)
        oldest = next((job for job in waiting if job.surface == surface), None)
        if oldest is None:
            return None
        oldest.started_at = datetime.now(UTC)
        return Claimed(oldest.id, oldest.owner_id)

    async def give_back(self, job_id: str) -> None:
        """:meth:`~katra.jobs.JobStore.give_back`."""
        record = self._records.get(job_id)
        if record is not None and record.status == "queued":
            record.started_at = None

    async def fail_queued(self, job_id: str, kind: QueuedFailureKind) -> bool:
        record = self._records.get(job_id)
        if record is None or record.status != "queued":
            return False
        store_failed(record, kind)
        return True
