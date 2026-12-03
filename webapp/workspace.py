"""The workspace of the web app: the jobs that this process holds, the tasks
that run them and the bound on them."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import AsyncIterator, Collection, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import partial

from katra import FrameworkSelection
from katra.job_answers import (
    Claims,
    ClaimYield,
    JobAnswers,
    NoSuchJob,
    NotCompleted,
    Start,
    Withheld,
    owned_job,
)
from katra.job_state import (
    JobState,
    NotContinuedReason,
    continues,
    job_state,
    waits_for_answers,
    why_not_continued,
)
from katra.jobs import (
    ACCOUNT_DISABLED_MESSAGE,
    Envelope,
    JobRecord,
    PipelineRunner,
    StopSignal,
    WorkStore,
    ended,
    execute_job,
    parent_of,
    readable,
)
from katra.store_backends import audited_delete
from webapp.cell import Cell
from webapp.job_refusals import NOT_STARTED, WorkspaceFull, refusal_message

logger = logging.getLogger("webapp")


#: The most jobs that the app holds for each account. :class:`Workspace` says
#: which job it deletes to stay inside the bound.
MAX_RUNS = 20


#: How long the stop route waits for a stopped run to end. A run ends when
#: its graph's cancellation finishes, so the wait is short.
STOP_WAIT_SECONDS = 10.0


class Workspace:
    """The jobs this process holds: the store, the tasks that run them, and
    the cap on them.

    The jobs live in a job store, capped at ``max_jobs`` for each account.
    The oldest job of the account that waits for no answers is deleted first,
    and a job that waits for answers is never deleted: where every job of the
    account waits, a new one is refused instead. The store's admission
    refuses a job over the account's running-job limit (LLM10), and keeps a
    job over the install limit ``queued`` until a claim gives it a free place
    (ADR 0142). A restart keeps the jobs of a durable store and loses those
    of ``memory``.

    The workspace holds nothing of the Deployment, so it outlives a swap of
    the :class:`~webapp.cell.Cell`. Each read through the job operations takes the
    :class:`~katra.job_answers.JobAnswers` that the route read
    from the cell.
    """

    def __init__(self, *, store: WorkStore, max_jobs: int = MAX_RUNS) -> None:
        self.store = store
        self._max_jobs = max_jobs
        self._runs: dict[str, tuple[asyncio.Task[None], StopSignal]] = {}
        self._claims: Claims | None = None
        #: The lock of each account, by owner ID: one submission of an
        #: account at a time counts, admits and deletes (:meth:`make_room`).
        self._account_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def start(self, deadline_seconds: float, answers: JobAnswers) -> Start:
        """What runs an admitted job on this process's event loop, under
        ``deadline_seconds``. A job keeps the runner, the deadline and the job
        operations that it got at admission, whatever the cell holds later."""

        def run(record: JobRecord, runner: PipelineRunner) -> None:
            stop = StopSignal()
            task = asyncio.create_task(
                self._run(answers, record, runner, deadline_seconds, stop)
            )
            # Held so the task is not garbage-collected mid-flight, and so
            # :meth:`stop` can reach it.
            self._runs[record.id] = (task, stop)
            task.add_done_callback(lambda _: self._runs.pop(record.id, None))

        return run

    async def _run(
        self,
        answers: JobAnswers,
        record: JobRecord,
        runner: PipelineRunner,
        deadline_seconds: float,
        stop: StopSignal,
    ) -> None:
        """Run the job, then continue it where it pauses for its Controls
        alone (ADR 0125). The continue runs in the job's own task, so a read
        of the job can wait for it with :meth:`settled`."""
        try:
            await execute_job(
                self.store,
                runner,
                record.id,
                deadline_seconds=deadline_seconds,
                stop=stop,
            )
            if record.continues_at_pause and not stop.requested:
                await self._continue(answers, record, deadline_seconds)
        finally:
            if self._claims is not None:
                self._claims.wake()

    async def _continue(
        self, answers: JobAnswers, record: JobRecord, deadline_seconds: float
    ) -> None:
        """Continue the paused job ``record`` with no own answers, and store
        the page's words for a refusal, which leaves the job paused."""
        try:
            async with self.make_room(answers, record.owner_id, answering=record.id):
                await answers.continue_at_pause(
                    record.id,
                    record.owner_id,
                    start=self.start(deadline_seconds, answers),
                )
        except Exception as refusal:
            words = refusal_message(refusal)
            if words is None:
                logger.exception("job %s did not continue at its pause", record.id)
                words = NOT_STARTED
            try:
                kept = await self.store.set_continue_refusal(
                    record.id, record.owner_id, words
                )
            except Exception:
                logger.exception("job %s did not store its refusal", record.id)
            else:
                if not kept:
                    logger.warning(
                        "job %s left the store before its refusal", record.id
                    )

    async def claim(self, cell: Cell, yields: ClaimYield) -> bool:
        """Give a free place to the oldest queued job, and start it on the
        Deployment of ``cell`` (:meth:`~katra.job_answers.JobAnswers.claim`).
        With an empty cell, each job stays queued."""
        current = cell.current
        if current is None:
            return False
        return await current.answers.claim(
            start=self.start(current.deadline_seconds, current.answers),
            yields=yields,
        )

    def claims(self, cell: Cell) -> Claims:
        """The claims of free places on the Deployment of ``cell``. The end of
        each job of this process wakes them (ADR 0153)."""
        self._claims = Claims(partial(self.claim, cell))
        return self._claims

    async def fail_queued_of(self, owner_ids: Collection[str]) -> None:
        """Fail each queued job of the accounts ``owner_ids`` with
        :data:`~katra.jobs.ACCOUNT_DISABLED_MESSAGE`: the disable of
        ADR 0143. A disable calls it, and the start calls it for each disabled
        account before it starts the queued jobs."""
        for job_id, owner_id in await self.store.queued():
            if owner_id in owner_ids and await self.store.fail_queued(
                job_id, ACCOUNT_DISABLED_MESSAGE
            ):
                logger.warning("queued job %s failed: account-disabled", job_id)

    async def settled(self, job_id: str) -> None:
        """Wait for the task of ``job_id`` to end, where this process runs
        one. The task of a job that pauses for its Controls alone ends after
        the continue."""
        if (held := self._runs.get(job_id)) is not None:
            await asyncio.wait([held[0]])

    async def state(self, record: Envelope) -> JobState:
        """The Job State of ``record``. The task of a job of this process
        continues it at its pause (ADR 0125)."""
        return await job_state(self.store, record, runs_here=self.runs_here(record.id))

    def continues(self, record: JobRecord) -> bool:
        """Whether this process continues ``record`` at its pause
        (:func:`continues`)."""
        return continues(record, runs_here=self.runs_here(record.id))

    async def why_not_continued(self, record: JobRecord) -> NotContinuedReason | None:
        """Why the continue at the pause of ``record`` did not happen
        (:func:`~katra.job_state.why_not_continued`)."""
        return await why_not_continued(
            self.store, record, runs_here=self.runs_here(record.id)
        )

    def runs_here(self, job_id: str) -> bool:
        """Whether this process runs the task of ``job_id``."""
        return job_id in self._runs

    async def stop(self, job_ids: Iterable[str]) -> bool:
        """Stop each run of ``job_ids`` that this process runs, and wait up to
        :data:`STOP_WAIT_SECONDS` for them to end. False where it runs none
        of them (ADR 0109)."""
        tasks = []
        for job_id in job_ids:
            if (held := self._runs.get(job_id)) is not None:
                task, stop = held
                stop.request()
                tasks.append(task)
        if tasks:
            await asyncio.wait(tasks, timeout=STOP_WAIT_SECONDS)
        return bool(tasks)

    async def owned(
        self, answers: JobAnswers, job_id: str, owner_id: str
    ) -> Envelope | None:
        """The job ``job_id`` of ``owner_id``, as an envelope, or ``None``.
        ``owner_id`` comes from the request's grant."""
        try:
            return await answers.owned(job_id, owner_id)
        except NoSuchJob:
            return None

    async def envelope(
        self, answers: JobAnswers, job_id: str, owner_id: str
    ) -> JobRecord | None:
        """The job ``job_id`` of ``owner_id``, as an envelope that parses, or
        ``None``. Raises :class:`~katra.job_answers.UnreadableSchema` where it
        does not parse."""
        try:
            return await answers.envelope(job_id, owner_id)
        except NoSuchJob:
            return None

    async def parsable(
        self, answers: JobAnswers, job_id: str, owner_id: str
    ) -> JobRecord | None:
        """The job ``job_id`` of ``owner_id``, as an envelope, or ``None``.
        Raises :class:`~katra.job_answers.UnreadableSchema` where this app
        cannot parse the record."""
        try:
            return await answers.parsable(job_id, owner_id)
        except NoSuchJob:
            return None

    async def jobs(self, owner_id: str) -> list[Envelope]:
        """Every job of ``owner_id``, as envelopes, oldest first."""
        return await self.store.owned_jobs(owner_id)

    @asynccontextmanager
    async def make_room(
        self, answers: JobAnswers, owner_id: str, *, answering: str | None = None
    ) -> AsyncIterator[None]:
        """Delete the oldest jobs that wait for nothing, once the body admits a
        new job, until that job fits.

        The bound counts only the jobs that the web app submitted, and the
        account's Limit Override can replace ``max_jobs`` (ADR 0142). A job of
        ``/v1`` neither counts nor goes to make room.

        One submission of an account at a time holds the lock of the account,
        from the count to the last delete. So a second submission counts the
        job of the first, and two submissions cannot both take one free place.
        The lock is of this process, and the web app runs as one instance
        (ADR 0154).

        The jobs are chosen on entry and deleted on a clean exit, so a
        submission the body refuses deletes nothing. A body that refuses its
        job after the admission leaves a failed job, and the workspace can then
        hold one job over its bound until the next submission. Each delete
        goes through :func:`~katra.store_backends.audited_delete` with the cause
        ``workspace`` and the time of the choice, so a chosen job that changes
        before the delete stays, and the workspace then holds one job over its
        bound. A job that answers the job ``answering``, paused or finished,
        may hold one place over the bound: that job stays the place to retry
        from until its answer has a report, and it is never deleted to make
        room for its own answer. Raises :class:`WorkspaceFull` where every
        held job runs or waits.
        """
        async with self._account_locks[owner_id]:
            kept = (await self.store.account_tables.accounts.limits(owner_id)).kept(
                self._max_jobs
            )
            limit = kept + (answering is not None)
            chosen_at = datetime.now(UTC)
            held = [job for job in await self.jobs(owner_id) if job.surface == "web"]
            removable = [
                job
                for job in held
                if ended(job)
                and job.id != answering
                and not await waits_for_answers(self.store, job)
            ]
            excess = len(held) - limit + 1
            if excess > len(removable):
                raise WorkspaceFull(
                    f"{len(held)} analyses run or wait for answers, so none can"
                    " make room. Answer or continue one of them before you start"
                    " another."
                )
            yield
            for job in removable[: max(excess, 0)]:
                await audited_delete(
                    self.store,
                    job.id,
                    job.owner_id,
                    "workspace",
                    updated_before=chosen_at,
                )

    async def parent_of(self, record: Envelope) -> str | None:
        """The job this one resumes or amends: :func:`parent_of` over the
        record with its resumption, which an envelope leaves out.

        The resumption is read only where :func:`readable` accepts the
        record. A record of another schema version names only the job it
        amends, and a record whose envelope does not parse names none.
        """
        if readable(record):
            resumption = await self.store.resumption(record.id, record.owner_id)
            return parent_of(record.model_copy(update={"resumption": resumption}))
        return parent_of(record) if isinstance(record, JobRecord) else None

    async def workspace_id(self, record: Envelope) -> str:
        """The analysis this job belongs to: the root of its parent chain.

        A parent deleted since still names the root, so the group holds.
        """
        current = record
        while (parent := await self.parent_of(current)) is not None:
            above = await self.store.owned(parent, current.owner_id)
            if above is None:
                return parent
            current = above
        return current.id

    async def analysis(self, job_id: str, owner_id: str) -> list[Envelope]:
        """Every job of the analysis that holds ``job_id``, oldest first, or
        none where ``owner_id`` holds no job ``job_id``. The group comes from
        the jobs of the job's owner. It reads only the store."""
        try:
            record = await owned_job(self.store, job_id, owner_id)
        except NoSuchJob:
            return []
        group = await self.workspace_id(record)
        return [
            item
            for item in await self.jobs(record.owner_id)
            if await self.workspace_id(item) == group
        ]

    async def snapshots(
        self, answers: JobAnswers, owner_id: str
    ) -> list[dict[str, object]]:
        """Latest retained job per analysis of ``owner_id``, with its retained
        reports, newest first."""
        grouped: dict[str, list[Envelope]] = {}
        for record in await self.jobs(owner_id):
            grouped.setdefault(await self.workspace_id(record), []).append(record)
        snapshots = []
        for records in reversed(list(grouped.values())):
            shown = records[-1]
            for record in reversed(records):
                if await waits_for_answers(self.store, record):
                    shown = record
                    break
            state = await self.state(shown)
            snapshots.append(await self.snapshot(answers, shown, state, records))
        return snapshots

    async def snapshot(
        self,
        answers: JobAnswers,
        record: Envelope,
        state: JobState,
        related: list[Envelope] | None = None,
    ) -> dict[str, object]:
        """Public workspace metadata; descriptions only on the detail route.
        ``state`` is the Job State of ``record``."""
        if related is None:
            group = await self.workspace_id(record)
            related = [
                item
                for item in await self.jobs(record.owner_id)
                if await self.workspace_id(item) == group
            ]
        return {
            "run": record.id,
            "name": name_of(record),
            "title": record.title,
            "system_name": record.system_name,
            "created_at": min(
                (item.created_at for item in related), default=record.created_at
            ).isoformat(),
            "status": state.page_status,
            # Whether the run stops to ask a person, so the page shows its
            # progress under the Questions tab rather than Reports.
            "pauses": state.asks,
            "frameworks": [selection.name for selection in _selection_of(record)],
            "reports": [
                {
                    "run": item.id,
                    "name": name_of(item),
                    "generated_at": item.updated_at.isoformat(),
                }
                for item in related
                if served(answers, item)
            ],
        }


def served(answers: JobAnswers, record: Envelope) -> bool:
    """True where this app can read the job's record and
    :meth:`~katra.job_answers.JobAnswers.servable` lets its report be served.
    Each view that links to a report or shows one asks it. The report page
    refuses a record that :func:`readable` refuses, so no view links to its
    report."""
    if not readable(record):
        return False
    try:
        answers.servable(record)
    except (NotCompleted, Withheld):
        return False
    return True


DEFAULT_NAME = "Your system"


def name_of(record: Envelope) -> str:
    """The name each workspace view shows. The report shows its own
    ``system_name`` and never the title (ADR 0106)."""
    return record.title or record.system_name or DEFAULT_NAME


def _selection_of(record: Envelope) -> list[FrameworkSelection]:
    """The selection the record holds: none on an envelope that leaves it out."""
    if isinstance(record, JobRecord) and record.frameworks is not None:
        return record.frameworks
    return []
