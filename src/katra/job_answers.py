"""The one writer of a job's answers, and the one starter of every new job.

Every surface that submits a new job, or a submission to a job, comes through
here. A new job is read from its **Submission**: this module checks the
selection, composes the sources, holds them to the bounds, names the owner,
carries the earlier job's answers and admits the job. A submission to a job
reads the job through here, builds its **Answer State** from the record,
admits the submission, and either stores the answers, a draft or a
correction, or creates the **Resumed Job** and starts it. The Answer State
itself writes nothing (:mod:`katra.answer_state`); this module is
what writes, so no caller creates a job, stores answers or starts a job by
hand.

A refusal here is typed and never a status code. A driver maps each one to
its own transport: the ``/v1`` routes to a problem response, the first-run
app to a page message. The messages name the submitter's own choices, so a
driver may show them.

The start of a job is injected. The one admission looks the runner up
before it reserves a slot, because a graph is built on first use per
selection and a build that raised after the reservation would hold a slot
no task releases. The driver's ``start`` then schedules
:func:`~katra.jobs.execute_job` however its process runs tasks.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, NoReturn, TypeVar, cast

import anyio.to_thread
from pydantic import ValidationError

from katra import budgets
from katra.account_model import Role
from katra.answer_sets import NO_ANSWERS, AnswerSet, SentAnswers, within_held_limits
from katra.answer_state import (
    ANSWER_LIMITS,
    AlreadyResumed,
    Answers,
    AnswerState,
    LinkedJob,
    SavedAnswers,
    SavedDraft,
    SourcesOverLimit,
)
from katra.authorization import Restrictions, runnable_frameworks
from katra.budgets import BudgetPolicy
from katra.capabilities import CAPABILITIES, CapabilityKey
from katra.certification import CertificationGate, CertifyResult
from katra.characters import without_emoji
from katra.claims import (
    FrameworkAnalysis,
    FrameworkName,
    UnknownKey,
    UnknownRef,
)
from katra.deployment import FrameworkNotCarried
from katra.detected_facts import detected_facts
from katra.diagrams import DiagramReaderMissing
from katra.element_hues import element_hues
from katra.errors import ConfigError, refusal_text
from katra.execution import measured_input
from katra.fact_answers import FactAnswer
from katra.fact_writes import LineageConflict
from katra.framework_views import START_REFUSALS, added_reading
from katra.frameworks import package_for
from katra.graph import ASSERT_NODE, EXTRACT_NODE, Entry
from katra.graph_api import SystemGraph
from katra.job_controls import (
    CONTROL_GONE,
    ControlScopeEntry,
    CopiedControl,
    changes_nothing,
    control_lines,
    control_offer,
    fact_offer,
    facts_once,
    not_for_this_analysis,
    resolve_scopes,
    zone_offer,
)
from katra.job_deadline import DeadlinePolicy, JobDeadline
from katra.jobs import (
    JOB_ID_PATTERN,
    Admission,
    Checkpoint,
    Claimed,
    EnvelopeRead,
    JobRecord,
    JobStatus,
    PipelineRunner,
    Resumption,
    Surface,
    UnreadableSchema,
    WorkStore,
    Yielded,
    ended,
    readable,
)
from katra.links import (
    NoCatalogError,
    refuse_answers_source,
    refuse_service_fields,
)
from katra.objects import CorruptObject
from katra.owner_slots import OwnerSlots
from katra.pipeline import entry_of
from katra.prompt_bounds import InputRefused
from katra.questions import question_fallback
from katra.readings import reading_mermaid
from katra.report import Report
from katra.report_conditions import corrected_findings
from katra.selection import NotCarried, Requested, resolve_names, resolve_selection
from katra.sources import LimitBreach, Source, SourceLimits, numbered_label

logger = logging.getLogger(__name__)

__all__ = [
    "CLAIM_SECONDS",
    "YIELD_SECONDS",
    "Answerable",
    "AnswersSaved",
    "ClaimYield",
    "Claims",
    "Corrected",
    "DraftSaved",
    "JobAnswers",
    "JobDataMissing",
    "JobSaveConflict",
    "NoCatalog",
    "NoSuchJob",
    "NotAdmitted",
    "NotCompleted",
    "Refused",
    "RunnerFor",
    "RunnerUnavailable",
    "Start",
    "Started",
    "Submission",
    "UnreadableSchema",
    "Withheld",
    "built_off_loop",
]

#: How often an instance reads the queue for a free place (ADR 0153).
CLAIM_SECONDS = 5.0

#: How long an app leaves a free place to one older waiting job of the other
#: app, and then how long it passes over that job (ADR 0153).
YIELD_SECONDS = 3 * CLAIM_SECONDS


class ClaimYield:
    """The older waiting job of the other app that this app leaves free
    places to, and when the wait for it started. It is in process memory, so
    a restart clears it.

    The rule for one job X of the other app, with Y = :data:`YIELD_SECONDS`:

    - A claim that leaves the place to X starts a wait at that time, unless a
      wait for X is already on.
    - From the start to Y later, this app leaves each free place to X.
    - From Y to 2Y after the start, this app passes over X and starts its
      own oldest job.
    - After 2Y, the record is stale, and the next claim that leaves the place
      to X starts a new wait.
    - Outside the pass-over, a claim that does not leave the place to X ends
      the wait: X started, X failed, or no place is free. So X gets a full
      new wait when it waits again.
    - A claim that leaves the place to a different job starts a new wait for
      that job.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._job_id: str | None = None
        self._since = 0.0

    def passed_over(self) -> str | None:
        """The job that this app passes over now, or ``None``."""
        if self._job_id is None:
            return None
        waited = self._clock() - self._since
        return self._job_id if YIELD_SECONDS <= waited < 2 * YIELD_SECONDS else None

    def saw(self, claimed: Claimed | Yielded | None, passed_over: str | None) -> None:
        """Record what the claim that passed over ``passed_over`` gave."""
        if isinstance(claimed, Yielded):
            stale = self._clock() - self._since >= 2 * YIELD_SECONDS
            if claimed.job_id != self._job_id or stale:
                self._job_id, self._since = claimed.job_id, self._clock()
        elif passed_over is None:
            self._job_id = None


class Claims:
    """The claims of free places by one app (ADR 0153): at its start, every
    :data:`CLAIM_SECONDS`, and at once when one of its own jobs ends.

    ``claim`` gives a free place to one queued job and starts it, and says
    whether it claimed one: :meth:`JobAnswers.claim` under the app's current
    Deployment, with the app's one :class:`ClaimYield`. A pass claims until
    no place is free, no job waits, or the app leaves the place to an older
    waiting job of the other app. A pass that raises is logged, and the next
    pass runs.
    """

    def __init__(self, claim: Callable[[ClaimYield], Awaitable[bool]]) -> None:
        self._claim = claim
        self._yields = ClaimYield()
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()

    def wake(self) -> None:
        """Run a pass now: a job of this app ended."""
        self._wake.set()

    async def claim_all(self) -> None:
        """One pass."""
        try:
            while not self._stop.is_set() and await self._claim(self._yields):
                pass
        except Exception:
            logger.exception("the claim of a free place failed")

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Run one pass, then a pass at each wake and every
        :data:`CLAIM_SECONDS`, until the body ends."""
        await self.claim_all()
        task = asyncio.create_task(self._passes())
        try:
            yield
        finally:
            self._stop.set()
            self._wake.set()
            await task

    async def _passes(self) -> None:
        while not self._stop.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), CLAIM_SECONDS)
            self._wake.clear()
            if not self._stop.is_set():
                await self.claim_all()


#: Looks a runner up for one framework selection and one graph entry.
RunnerFor = Callable[[Sequence[FrameworkName], Entry], PipelineRunner]
#: Schedules an admitted job's run on its runner. The driver decides how: a
#: request's background task, or a task on the process's event loop.
Start = Callable[[JobRecord, PipelineRunner], None]


class NoSuchJob(LookupError):
    """The owner owns no job with this ID. A foreign job reads the same."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        super().__init__("job not found")


class JobDataMissing(RuntimeError):
    """A job in a status that promises a field, read without it. This
    service's defect, never the caller's."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        super().__init__("an internal error occurred")


class NotCompleted(Exception):
    """A read of what the report serves, before the job completed."""

    def __init__(self, status: JobStatus) -> None:
        self.status = status
        super().__init__(
            f"job status is {status!r}; the report exists only once the job is"
            " completed"
        )


class Withheld(Exception):
    """The deployment's gate withholds the job's output.

    Its execution identity is not blessed by the deployment's manifest. The
    result names the unblessed nodes and the unexercised tiers, and never the
    output: enough to act on, nothing that leaks past the gate.
    """

    def __init__(self, result: CertifyResult) -> None:
        self.result = result
        super().__init__(
            "the job's output is withheld: its execution identity is not blessed"
            " by this deployment's manifest"
        )


class NoCatalog(ValueError):
    """A link answer to a deployment that builds no assertion catalog."""

    def __init__(self) -> None:
        super().__init__(
            "this deployment builds no assertion catalog, so nothing would read a"
            " link answer"
        )


class Refused(ValueError):
    """The answer rules refused the submission. The message names the
    submitter's own choices, so a driver may show it.

    ``contradiction`` is set where the answers would leave a capability
    present under an absent ancestor: the part's question key and the
    ancestor's, so a page can offer to answer both in one save.
    """

    def __init__(
        self, message: str, contradiction: tuple[UnknownKey, UnknownKey] | None = None
    ) -> None:
        super().__init__(message)
        self.contradiction = contradiction

    def fields(self) -> dict[str, object]:
        """What a driver adds to the refusal's body beside its message."""
        if self.contradiction is None:
            return {}
        part, ancestor = self.contradiction
        return {"contradiction": {"part": list(part), "ancestor": list(ancestor)}}


#: The refusal of a submission that names an Owner File the owner does not
#: hold: one sentence for a deleted file and for another owner's ID.
OWNER_FILE_GONE = (
    "A file that this analysis names is no longer in Files. Remove it from the"
    " analysis to continue."
)


class RunnerUnavailable(Exception):
    """The deployment cannot build a runner now: its configuration is incomplete.

    The cause names environment variables, so it goes to the log and never
    to a caller.
    """

    def __init__(self) -> None:
        super().__init__(
            "this deployment cannot run an analysis now: its configuration is"
            " incomplete"
        )


class NotAdmitted(Exception):
    """The store refused the job a slot or a share of the budget."""

    def __init__(self, admission: Admission) -> None:
        self.admission = admission
        super().__init__(f"job not admitted: {admission.outcome}")


class JobSaveConflict(Exception):
    """A save landed on a job that moved: another save, a start, or a status
    change came first. Read the questions again."""


@dataclass(frozen=True)
class Answerable:
    """What one job asks about, read once from the store.

    A job waiting on answers holds its checkpoint and has no findings yet; a
    finished job answers from its report. ``resumed_by`` names the job this
    one's answers started while it locks this one.
    """

    record: JobRecord
    #: What the job's run built and its questions read: the model, the
    #: catalog and the marks of the gate.
    checkpoint: Checkpoint
    analyses: list[FrameworkAnalysis]
    resumed_by: str | None
    #: The finished job's report, the gate's verdict already read; a waiting
    #: job has none.
    report: Report | None = None

    def state(self) -> AnswerState:
        """The job's **Answer State**: everything its questions and answers read."""
        record = self.record
        return AnswerState(
            checkpoint=self.checkpoint,
            frameworks={
                selection.name: selection.options
                for selection in record.whole_frameworks()
            },
            analyses=self.analyses,
            asks=record.ask_questions,
            waiting=record.status == "awaiting-answers",
            final=record.final(),
            sources=record.whole_sources(),
            answers=record.answers,
            shown=record.shown_early,
            skipped=record.skipped_early,
            corrections=record.corrections,
            revision=record.revision,
            resumed_by=self.resumed_by,
            draft=record.draft,
            # A finished job asks for no carried answer. A Linked Job only keeps
            # the answers that its framework does not read.
            carried_in=record.carried
            if record.status == "awaiting-answers"
            else NO_ANSWERS,
            renames=tuple(record.carried_renames),
            controls=tuple(record.controls),
            scopes=None
            if record.control_scopes is None
            else tuple(record.control_scopes),
            stored_facts=None
            if record.control_facts is None
            else tuple(record.control_facts),
        )

    def payload(self) -> dict[str, Any]:
        """Every question the job asks, with its drafts, corrections and limits."""
        record = self.record
        state = self.state()
        # The detected facts, the hues, the carried answers and the offer of
        # each Control read the model of the checkpoint with no catalog, so one
        # graph serves them.
        given = self.checkpoint.scope_graph()
        asked = state.questions.to_json()
        # "Your answers" marks each answer with its rung (ADR 0125).
        for row in cast(list[dict[str, Any]], asked["answered_early"]):
            origin = state.fact_origin(tuple(row["key"]))
            row["origin"] = None if origin is None else asdict(origin)
        return (
            asked
            | state.carried.to_json(given)
            | {
                "fallback": question_fallback(self.analyses).to_json(),
                "revision": record.revision,
                # A job that asks nobody offers no amendment.
                "asks": record.ask_questions,
                "draft_links": [
                    link.model_dump(mode="json") for link in record.draft.links
                ],
                "draft_facts": [
                    fact.model_dump(mode="json") for fact in record.draft.facts
                ],
                "answered_shares": [
                    share.model_dump(mode="json") for share in record.answers.shares
                ],
                "draft_shares": [
                    share.model_dump(mode="json") for share in record.draft.shares
                ],
                "answer_limits": dict(ANSWER_LIMITS),
                "corrections": [
                    fact.model_dump(mode="json") for fact in record.corrections
                ],
                "corrected_findings": list(
                    corrected_findings(
                        self.analyses,
                        record.answers.facts,
                        record.corrections,
                        self.checkpoint.graph()
                        if self.report is None
                        else self.report.graph(),
                        control_lines(state.control_facts),
                    )
                ),
                # What the extraction read, for a person to review at the
                # pause; a finished report shows its model itself.
                "detected_facts": detected_facts(given) if state.waiting else [],
                # Each element's hue, so a question row shows the element's tag.
                "element_hues": element_hues(given),
            }
            | self._controls(state, given)
        )

    def _controls(self, state: AnswerState, graph: SystemGraph) -> dict[str, Any]:
        """The offer of each copied Control at the pause (ADR 0124), and each
        fact an applied Control writes with its state (ADR 0125). A zone's
        candidates and a fact that several Controls share are listed once, and
        the offer of each Control names them by ID and by index. A job with
        no copy, which each ``/v1`` job is, gets no key. ``graph`` is the
        :meth:`~katra.jobs.Checkpoint.scope_graph` of the checkpoint."""
        record = self.record
        if not record.controls or record.status != "awaiting-answers":
            return {}
        offer = control_offer(record.controls, record.control_scopes, graph)
        facts, stated_by = fact_offer(state.control_facts, graph)
        return {
            "controls": [
                entry | {"facts": stated_by.get(str(entry["id"]), [])}
                for entry in offer
            ],
            "control_zones": zone_offer(offer, graph),
            "control_facts": facts,
        }


@dataclass(frozen=True)
class DraftSaved:
    """A finished report's draft the job keeps. No model ran. ``revision`` is
    the revision the draft's next save names, and ``draft`` every answer of the
    draft."""

    job_id: str
    revision: int
    draft: SentAnswers


@dataclass(frozen=True)
class AnswersSaved:
    """A waiting job's answers the job keeps. No model ran."""

    job_id: str


@dataclass(frozen=True)
class Started:
    """A job admitted and started: a submission, a Resumed Job or an amended job.

    ``removed_emoji`` counts the emoji that the sources of a submission or
    the text of an amendment lost (:func:`~katra.characters.without_emoji`).
    """

    job_id: str
    status: JobStatus
    removed_emoji: int = 0


def sources_without_emoji(sources: Sequence[Source]) -> tuple[list[Source], int]:
    """``sources`` with each emoji removed from each text, and the count of
    emoji removed.

    A text that holds only emoji is refused as :class:`Refused`, because the
    removal leaves no text.
    """
    kept = []
    removed = 0
    for source in sources:
        text, count = without_emoji(source.text)
        if count:
            try:
                source = Source.model_validate(source.model_dump() | {"text": text})
            except ValidationError:
                raise Refused(
                    f"The source “{source.label}” holds only emoji, and the"
                    " service removes each emoji. Add the text of the source."
                ) from None
        kept.append(source)
        removed += count
    return kept, removed


@dataclass(frozen=True)
class Submission:
    """A new job as a route parsed it, before :meth:`JobAnswers.submit` reads it.

    ``frameworks`` is the selection as the caller listed it. ``system_name``
    passed :func:`~katra.sources.clean_system_name` already: each
    route refuses an unclean name in its own way. ``answers_from`` names the
    earlier job whose answers the new job carries (ADR 0079). ``owner_files``
    names the Owner Files whose text the new job copies (ADR 0119),
    ``readings`` the confirmed readings it takes as ``diagram`` Sources
    (ADR 0164), and ``controls`` the Controls it copies (ADR 0127).
    """

    sources: Sequence[Source]
    frameworks: Sequence[Requested]
    system_name: str | None = None
    questions: bool = False
    answers_from: str | None = None
    owner_files: Sequence[str] = ()
    readings: Sequence[str] = ()
    controls: Sequence[str] = ()


@dataclass(frozen=True)
class Corrected:
    """A final report's corrections once a submission landed."""

    job_id: str
    corrections: list[FactAnswer]
    #: The revision the next correction names.
    revision: int


#: The slot of each owner's reads of a report or its questions, and of its
#: answers to them: one of these builds for the owner at a time. Each derives
#: parts that grow faster than the report, such as the Controls section, the
#: facts that the Controls write, the findings that a correction reaches and
#: the order of the questions. So each runs in a thread, and the work of one
#: owner waits behind itself and not in front of the work of another.
_OWNER_BUILDS = OwnerSlots()

#: How many of these build at one time for all owners. Each is Python work in
#: a thread, so a small count leaves the event loop its share of the
#: interpreter.
_ALL_BUILDS = anyio.CapacityLimiter(2)

_Built = TypeVar("_Built")


async def built_off_loop(owner_id: str, build: Callable[[], _Built]) -> _Built:
    """What ``build`` returns, built in a thread under the limiter of the
    owner ``owner_id`` and the limiter of all owners."""
    # The owner's slot first, so that a build holds no slot of all owners
    # while it waits for its owner's.
    async with _OWNER_BUILDS.of(owner_id):
        return await anyio.to_thread.run_sync(build, limiter=_ALL_BUILDS)


async def owned_job(store: WorkStore, job_id: str, owner_id: str) -> EnvelopeRead:
    """The job of ``store`` that the owner owns, without its heavy fields, or
    :class:`NoSuchJob`.

    **The one check of a requested job ID, and every route reads a job
    through it.** An ID of another shape than
    :data:`~katra.jobs.JOB_ID_PATTERN` reads as missing, and the store never
    sees it (#1528). It needs no Deployment, so the stop of a running job
    reads through it while the Deployment does not load (ADR 0152).
    """
    if not JOB_ID_PATTERN.fullmatch(job_id):
        raise NoSuchJob(job_id)
    record = await store.owned(job_id, owner_id)
    if record is None:
        raise NoSuchJob(job_id)
    return record


@dataclass(frozen=True)
class JobAnswers:
    """One job store's answer operations, under one deployment's bounds.

    ``runner_for`` looks a runner up by selection and entry. ``limits`` bounds
    what a job may carry, ``ceiling`` how many jobs one owner may have in
    flight, and ``budget`` the tokens a window admits. ``carried_frameworks``
    is what the deployment carries, in ``config/frameworks.toml`` order, which
    is the order a report's blocks take (ADR 0102). ``audiences`` holds the
    Framework Restrictions, which narrow the carried set to the frameworks
    that an account can run (:meth:`runnable`). ``carries_catalog`` says
    whether a job here builds an assertion catalog. A link answer places a
    principal in that catalog, so a deployment without one refuses it
    (:class:`NoCatalog`); the answer's line also goes into the job's answers
    Source (:func:`~katra.links.with_link_answers`). ``gate`` is the
    certification gate that withholds an unblessed report; ``None`` where the
    runner is a stand-in and nothing was certified.
    """

    store: WorkStore
    runner_for: RunnerFor
    limits: SourceLimits
    ceiling: int
    budget: BudgetPolicy
    #: The install limit on running jobs (ADR 0142).
    places: int
    #: The base deadline and the allowance for each wave of a job.
    deadline: DeadlinePolicy
    carried_frameworks: Sequence[FrameworkName]
    audiences: Restrictions
    carries_catalog: bool
    gate: CertificationGate | None
    #: The app that submits each new job through these operations.
    surface: Surface

    async def runnable(
        self, owner_id: str, *, caller_role: Role
    ) -> tuple[FrameworkName, ...]:
        """The carried frameworks that the account ``owner_id`` can run, by
        :func:`~katra.authorization.runnable_frameworks`."""
        return await runnable_frameworks(
            self.audiences,
            owner_id,
            self.carried_frameworks,
            caller_role=caller_role,
        )

    async def refuse_unrunnable(self, record: JobRecord, *, caller_role: Role) -> None:
        """Refuse a run of ``record`` where its Owner cannot run one of its
        frameworks: a run from a paused job, before its slow steps, and the
        start of each job in :meth:`admit` (ADR 0148). The refusal is the one
        of a framework that the Deployment does not carry, and its message
        lists only the frameworks that the Owner can run, so a member cannot
        tell the two apart."""
        names = [selection.name for selection in record.whole_frameworks()]
        try:
            resolve_names(
                await self.runnable(record.owner_id, caller_role=caller_role), names
            )
        except NotCarried as exc:
            logger.warning("job %s refused: %s", record.id, exc)
            raise FrameworkNotCarried(str(exc)) from None

    def withheld(self, record: JobRecord) -> CertifyResult | None:
        """The certification that withholds this job's output, or ``None``.

        Withholding rather than failing is deliberate: a ``failed`` job
        carries no report, and the fingerprints that prove the drift live in
        the report, so failing would destroy the evidence an operator needs.
        """
        result = record.certification
        if self.gate is None or result is None or not self.gate.withholds(result):
            return None
        return result

    def servable(self, record: JobRecord) -> None:
        """Raise where this job's report may not be served.

        **The one reader of "may this report be served".** The report route
        and every read derived from the report ask it, so a report the gate
        withholds cannot reach a caller through a view of it. The HTTP surfaces
        apply this rule: the ``/v1`` routes and the first-run app. The
        in-process :meth:`~katra.engine.Engine.analyze` does not ask
        it, because its caller is trusted code.
        """
        if record.status != "completed":
            raise NotCompleted(record.status)
        result = self.withheld(record)
        if result is not None:
            raise Withheld(result)

    async def owned(self, job_id: str, owner_id: str) -> EnvelopeRead:
        """The job the owner owns, without its heavy fields, or
        :class:`NoSuchJob`, through :func:`owned_job`."""
        return await owned_job(self.store, job_id, owner_id)

    async def envelope(self, job_id: str, owner_id: str) -> JobRecord:
        """The owned job's envelope, of any schema version, where it parses.

        Raises :class:`UnreadableSchema` for an
        :class:`~katra.jobs.UnreadableRecord`, so a route that
        reads the status, the events or the certification never reads a part
        that does not parse.
        """
        record = await self.owned(job_id, owner_id)
        if not isinstance(record, JobRecord):
            raise UnreadableSchema(record.schema_version)
        return record

    async def missing(self, record: JobRecord, part: str) -> NoReturn:
        """Raise for the ``part`` of ``record`` that a read after :meth:`owned`
        did not find.

        **The one reader of "why is a part of an owned job missing".** A
        delete can remove the job after the first read, and then the job
        reads as missing: :class:`NoSuchJob`. Else the job's status promises
        the part, and :class:`JobDataMissing` reports this service's defect.
        """
        if await self.store.owned(record.id, record.owner_id) is None:
            raise NoSuchJob(record.id)
        logger.error("%s job %s holds no %s", record.status, record.id, part)
        raise JobDataMissing(record.id)

    async def parsable(self, job_id: str, owner_id: str) -> JobRecord:
        """The owned job, where this service can parse what its record holds.

        **The gate before every read that parses a stored record.** It raises
        :class:`UnreadableSchema` where :func:`~katra.jobs.readable`
        refuses the record: another schema version, or a stored part that does
        not parse. Ownership is checked first, so a foreign job reads as
        missing and never as unreadable.
        """
        record = await self.owned(job_id, owner_id)
        if not readable(record):
            raise UnreadableSchema(record.schema_version)
        return record

    async def answerable(
        self,
        job_id: str,
        owner_id: str,
        *,
        sources: Sequence[Source] | None = None,
        controls: Sequence[CopiedControl] | None = None,
    ) -> Answerable:
        """What this caller may ask or answer about, read once.

        **The one reader of "what does this job ask about".** Each part that
        the envelope leaves out is read by name, once, after :meth:`parsable`.
        ``sources`` and ``controls`` are the job's sources and its copy of its
        Controls where the caller read them already, so neither is read twice.
        """
        record = await self.parsable(job_id, owner_id)
        store = self.store
        # The envelope leaves the sources out, and the answers compose with them.
        if sources is None:
            sources = await store.sources(job_id, owner_id)
            if sources is None:
                await self.missing(record, "sources")
        record.sources = list(sources)
        if controls is None:
            controls = await store.controls(job_id, owner_id)
            if controls is None:
                await self.missing(record, "controls")
        record.controls = list(controls)
        if record.status == "awaiting-answers":
            # The questions are read off what the head built, so they answer
            # to the head's verdict as a report answers to its run's.
            result = self.withheld(record)
            if result is not None:
                raise Withheld(result)
            held = await store.checkpoint(job_id, owner_id)
            if held is None:
                await self.missing(record, "checkpoint")
            resumed_by = await store.resumed_by(job_id, owner_id)
            return Answerable(record, held, [], resumed_by)
        self.servable(record)
        report = await store.report(job_id, owner_id)
        if report is None:
            await self.missing(record, "report")
        # The envelope leaves the resumption out, and it says whether the
        # report is final: a report its follow-up wrote asks nothing (ADR 0054).
        record.resumption = await store.resumption(job_id, owner_id)
        resumed_by = await store.resumed_by(job_id, owner_id)
        return Answerable(
            record,
            Checkpoint.of_report(report),
            list(report.analyses),
            resumed_by,
            report,
        )

    async def questions(self, job_id: str, owner_id: str) -> dict[str, Any]:
        """Every question the job asks the submitter, derived at read time.
        A read carries no admission bound."""
        return await self.payload_of(await self.answerable(job_id, owner_id))

    @staticmethod
    async def payload_of(answerable: Answerable) -> dict[str, Any]:
        """Every question that ``answerable`` asks. The derivation grows with
        the report, so it runs off the event loop."""
        return await built_off_loop(answerable.record.owner_id, answerable.payload)

    async def submit(
        self,
        owner_id: str,
        submission: Submission,
        *,
        start: Start,
        caller_role: Role,
    ) -> Started:
        """Create the job ``submission`` describes, admit it and start it.

        **The one submission of a new job, for both HTTP surfaces** (ADR
        0077). ``owner_id`` is the caller's Account, which owns the new job.
        The steps run shape before size:

        1. the selection, by :func:`~katra.selection.resolve_selection`
           over the frameworks that the Owner can run (:meth:`runnable`),
           which orders it in the deployment's carried order and raises
           :class:`~katra.selection.SelectionError`. A restricted framework
           gets the refusal of one that the deployment does not carry
           (ADR 0148);
        2. the sources: the body's, with a caller's ``owner_file_id`` refused
           and a caller's reading refused
           (:func:`~katra.links.refuse_service_fields`), then a copy of each
           Owner File it names (:meth:`owner_file_sources`), each with each
           emoji removed (:func:`sources_without_emoji`), then the Source of
           each reading it names (:meth:`reading_sources`), whose text the
           service writes from the typed DFD, and
           a caller's own ``answers`` Source refused as :class:`Refused` by
           :func:`~katra.links.refuse_answers_source`;
        3. the source limits, which raise
           :class:`~katra.answer_state.SourcesOverLimit`;
        4. the carried answers, by :meth:`carried_from`;
        5. the record;
        6. the admission, by :meth:`admit`, which measures the rendered
           sources and reserves their tokens (:meth:`reservation`).

        The limits run before the admission because the call that reserves
        the slot is the call that inserts the record, and it needs the record.
        A count taken before the limits is a count another submission can
        land behind. A submission that breaks a limit and sits on the ceiling
        hears about the limit; both answers refuse it, and neither runs a
        model.
        """
        selection = resolve_selection(
            await self.runnable(owner_id, caller_role=caller_role),
            submission.frameworks,
        )
        sources = list(submission.sources)
        self._refusing(refuse_service_fields, sources)
        sources += await self.owner_file_sources(owner_id, submission.owner_files)
        sources, removed = await anyio.to_thread.run_sync(
            sources_without_emoji, sources
        )
        # After the removal: a reading's text is the service's own Mermaid
        # text of its typed DFD, and a removal would part the two. The typed
        # DFD holds no emoji (katra.readings).
        sources += await self.reading_sources(
            owner_id, submission.readings, taken={s.label for s in sources}
        )
        controls = await self.control_copies(owner_id, submission.controls)
        names = [framework.name for framework in selection]
        for copy in controls:
            if changes_nothing(copy, names):
                raise Refused(not_for_this_analysis(copy.document.name))
        self._refusing(refuse_answers_source, sources)
        breach = self.limits.breach(sources)
        if breach is not None:
            raise SourcesOverLimit(breach)
        carried = await self.carried_from(
            submission.answers_from, owner_id, asks=submission.questions
        )
        record = JobRecord.create(
            owner_id=owner_id,
            caller_role=caller_role,
            sources=sources,
            frameworks=selection,
            system_name=submission.system_name,
            carried=carried,
            controls=controls,
            ask_questions=submission.questions,
            continues_at_pause=bool(controls) and not submission.questions,
            assertion_pass=self.carries_catalog,
        )
        started = await self.admit(record, start=start)
        return replace(started, removed_emoji=removed)

    async def owner_file_sources(
        self, owner_id: str, file_ids: Sequence[str]
    ) -> list[Source]:
        """A copy of each Owner File that ``file_ids`` names, as a Source
        (ADR 0119).

        Each copy takes the row's kind, the row's name as its label, the text
        the store holds and the file's ID. Each file is read under
        ``owner_id``. A missing ID and another owner's ID get one refusal, which
        names no ID, and so does a repeated ID. More IDs than the source limit
        are refused before the store is read.
        """
        if not file_ids:
            return []
        self._check_named(file_ids, "files", "one file from Files")
        sources = []
        for file_id in file_ids:
            found = await self.store.file_text(file_id, owner_id)
            if found is None:
                raise Refused(OWNER_FILE_GONE)
            file, text = found
            sources.append(
                Source(
                    kind=file.kind, label=file.name, text=text, owner_file_id=file.id
                )
            )
        return sources

    def _check_named(self, ids: Sequence[str], plural: str, one: str) -> None:
        """Refuse more ``ids`` than the source limit, before a store read,
        and a repeated ID. ``plural`` and ``one`` name what the IDs name."""
        if len(ids) > self.limits.max_sources:
            raise SourcesOverLimit(
                LimitBreach(
                    "count",
                    f"{len(ids)} {plural} named, over the"
                    f" {self.limits.max_sources} source limit",
                )
            )
        if len(set(ids)) != len(ids):
            raise Refused(f"The analysis names {one} twice.")

    async def reading_sources(
        self, owner_id: str, reading_ids: Sequence[str], *, taken: Collection[str]
    ) -> list[Source]:
        """The ``diagram`` Source of each confirmed reading that
        ``reading_ids`` names (ADRs 0162, 0164).

        The server writes each Source from the row: the label the store
        gives, the Mermaid text that :func:`~katra.readings.reading_mermaid`
        writes from the typed DFD, and the typed DFD as the Source's field.
        A name that ``taken`` or an earlier reading holds gets a number
        (:func:`~katra.sources.numbered_label`), in the order of
        ``reading_ids``. A missing ID, another owner's ID, a draft and an
        expired direct upload get the refusal of a missing Owner File, which
        names no ID.
        A repeated ID is refused, and more IDs than the source limit are
        refused before the store is read.
        """
        if not reading_ids:
            return []
        self._check_named(reading_ids, "readings", "one diagram reading")
        now = datetime.now(UTC)
        labels = set(taken)
        sources = []
        for reading_id in reading_ids:
            found = await self.store.confirmed_reading(reading_id, owner_id, now)
            if found is None:
                raise Refused(OWNER_FILE_GONE)
            row, name = found
            label = numbered_label(name, labels)
            labels.add(label)
            sources.append(
                Source(
                    kind="diagram",
                    label=label,
                    text=reading_mermaid(row.dfd),
                    reading=row.source_reading(),
                )
            )
        return sources

    async def control_copies(
        self, owner_id: str, control_ids: Sequence[str]
    ) -> list[CopiedControl]:
        """A copy of each Control that ``control_ids`` names (ADR 0127).

        One read lists the Controls of ``owner_id``. A missing ID and another
        owner's ID get one refusal, which names no ID.
        """
        if not control_ids:
            return []
        if len(set(control_ids)) != len(control_ids):
            raise Refused("The analysis names one Control twice.")
        owned = {
            control.document.id: control
            for control in await self.store.list_controls(owner_id)
        }
        copies = []
        for control_id in control_ids:
            control = owned.get(control_id)
            if control is None:
                raise Refused(CONTROL_GONE)
            copies.append(CopiedControl.of(control))
        return copies

    async def answer(
        self,
        job_id: str,
        owner_id: str,
        answers: Answers,
        *,
        start: Start,
        caller_role: Role,
        control_scopes: Sequence[ControlScopeEntry] | None = None,
    ) -> DraftSaved | AnswersSaved | Started:
        """Keep the answers or a draft, or start the Resumed Job the answers start.

        A save keeps a waiting job's answers or a finished report's draft, and
        starts nothing. A send without ``save`` starts the Resumed Job, which
        is admitted as a new job against the ceiling and the budget, because
        its lanes and critics spend model calls. ``control_scopes`` states the
        resolution of each copied Control of a waiting job (ADR 0124); left
        out, the job keeps the resolution it holds. The Resumed Job copies the
        Controls and their resolution, and reads no Control from the store.
        """
        if answers.given.links and not self.carries_catalog:
            raise NoCatalog()
        answerable = await self.answerable(job_id, owner_id)
        parent = answerable.record
        state = answerable.state()
        scopes = parent.control_scopes
        if control_scopes is not None:
            if parent.status != "awaiting-answers":
                raise Refused("A Control's match is confirmed at the pause.")
            stated = await built_off_loop(
                owner_id,
                partial(
                    self._refusing,
                    resolve_scopes,
                    control_scopes,
                    parent.controls,
                    answerable.checkpoint.scope_graph(),
                ),
            )
            scopes = stated
            state = replace(state, scopes=tuple(stated), stored=state)
        sent = replace(answers, resolves_controls=control_scopes is not None)
        outcome = await built_off_loop(
            owner_id, partial(self._refusing, state.answer, sent, limits=self.limits)
        )
        if isinstance(outcome, SavedDraft):
            if not await self.store.save_draft(
                parent.id, owner_id, outcome.draft, outcome.revision
            ):
                raise JobSaveConflict(
                    "the report's follow-up has started, or another save landed"
                    " first; read the questions again"
                )
            # A draft runs nothing and uses no follow-up (ADR 0070).
            return DraftSaved(
                job_id=parent.id, revision=outcome.revision + 1, draft=outcome.draft
            )
        if isinstance(outcome, SavedAnswers):
            kept = await built_off_loop(
                owner_id, partial(facts_once, outcome.control_facts)
            )
            if not await self.store.save_answers(
                parent.id,
                owner_id,
                outcome.answers,
                outcome.shown,
                outcome.skipped,
                outcome.revision,
                renames=outcome.renames,
                control_scopes=scopes,
                control_facts=kept,
            ):
                raise JobSaveConflict(
                    "the job no longer waits on answers, or another save landed"
                    " first; read the questions again"
                )
            # A save never starts the analysis: a continue does.
            return AnswersSaved(job_id=parent.id)
        await self.refuse_unrunnable(parent, caller_role=caller_role)
        record = JobRecord.create(
            owner_id=owner_id,
            caller_role=caller_role,
            sources=outcome.sources,
            frameworks=parent.whole_frameworks(),
            system_name=parent.system_name,
            title=parent.title,
            # The Resumed Job never pauses, and its report asks what the
            # analysis asks.
            ask_questions=parent.ask_questions,
            answers=outcome.answers,
            shown_early=outcome.shown,
            skipped_early=list(outcome.skipped),
            resumption=Resumption(
                parent_id=parent.id,
                checkpoint=outcome.checkpoint,
                certification=parent.certification,
                follow_up=outcome.follow_up,
            ),
            parent_revision=parent.revision,
            controls=parent.controls,
            control_scopes=scopes,
            control_facts=outcome.control_facts,
            assertion_pass=parent.assertion_pass,
        )
        return await self.admit(record, start=start)

    async def add_framework(
        self,
        job_id: str,
        owner_id: str,
        requested: Requested,
        *,
        start: Start,
        caller_role: Role,
    ) -> Started:
        """Start the **Linked Job** that analyses a finished assessment under a
        framework that its job did not select (ADR 0054).

        The new job runs the lanes and the critic of ``requested`` over the
        stored record. It extracts nothing and runs no assertion pass. It
        reads the Sources only for each Capability that no reader of the
        assessment was asked for (:func:`~katra.framework_views.added_reading`),
        so the reading changes no fact that the assessment holds. It is
        admitted as a new job. The parent keeps its report, its answers and its
        own follow-up, and the new job's report offers one follow-up.

        Where ``job_id`` has a follow-up with a report, the new job starts from
        that report, which holds each later answer. So it asks no answer of
        the follow-up again. A deleted follow-up leaves no answer to read, and
        the new job starts from the report before it.

        A framework that the owner cannot run raises
        :class:`~katra.selection.SelectionError`, as at a submission
        (ADR 0148). :class:`Refused` says why the assessment cannot take the
        framework: the job selected it already, its follow-up still runs, the
        job is a Linked Job or comes from one, the gate would withhold a report
        that rests on a new reading, or
        :data:`~katra.framework_views.START_REFUSALS`. The store refuses a
        second Linked Job for one framework (``already_added``).
        """
        answerable = await self.answerable(job_id, owner_id)
        self.servable(answerable.record)
        while answerable.resumed_by is not None:
            try:
                later = await self.envelope(answerable.resumed_by, owner_id)
            except NoSuchJob:
                # Deleted, and its answers with it.
                break
            if not ended(later):
                raise Refused(
                    "The follow-up of this report still runs. Wait for its report,"
                    " which holds your later answers."
                )
            self.servable(later)
            answerable = await self.answerable(later.id, owner_id)
        parent, report = answerable.record, answerable.report
        if report is None:
            await self.missing(parent, "report")
        (selection,) = resolve_selection(
            await self.runnable(owner_id, caller_role=caller_role), [requested]
        )
        if selection.name in parent.selection():
            raise Refused("This assessment holds an analysis of this framework.")
        if (await self.store.additions(parent.id, owner_id)).linked:
            raise Refused(
                "This analysis was added to an earlier one. Add a framework from"
                " the report of the first analysis."
            )

        def linked() -> tuple[LinkedJob, tuple[CapabilityKey, ...]]:
            reading = added_reading(package_for(selection.name), report, report.graph())
            if reading.refusal is not None:
                raise Refused(START_REFUSALS[reading.refusal])
            gate = self.gate
            if reading.capabilities and gate is not None and gate.require_certified:
                # No sweep runs the graph of a Linked Job with a reader, so no
                # manifest covers it, and the gate would withhold the report.
                raise Refused(
                    "This service shows only certified reports, and no"
                    " certification covers the reading of the sources that this"
                    " framework needs. Submit the description again with this"
                    " framework selected."
                )
            state = answerable.state()
            return (
                self._refusing(state.linked, selection.name, limits=self.limits),
                tuple(key for key in CAPABILITIES if key in reading.capabilities),
            )

        added, unread = await built_off_loop(owner_id, linked)
        record = JobRecord.create(
            owner_id=owner_id,
            caller_role=caller_role,
            sources=added.run.sources,
            frameworks=[selection],
            system_name=parent.system_name,
            title=parent.title,
            ask_questions=parent.ask_questions,
            answers=added.run.answers,
            shown_early=added.run.shown,
            skipped_early=added.run.skipped,
            resumption=Resumption(
                parent_id=parent.id,
                checkpoint=added.run.checkpoint,
                certification=parent.certification,
                follow_up=added.run.follow_up,
                unread=unread,
            ),
            adds=selection.name,
            parent_revision=parent.revision,
            carried=added.set_aside,
            controls=parent.controls,
            control_scopes=parent.control_scopes,
            control_facts=added.run.control_facts,
            assertion_pass=parent.assertion_pass,
        )
        return await self.admit(record, start=start)

    async def continue_at_pause(
        self, job_id: str, owner_id: str, *, start: Start
    ) -> None:
        """Continue a job that pauses for its Controls alone, with no own
        answers, as a continue with an empty answer list does (ADR 0125).

        Each copied Control takes the resolution the job holds and writes its
        open facts. A job that does not wait at its pause, because its run
        failed, stopped or was rejected, starts nothing. A refusal raises as
        :meth:`answer` raises it, and the job stays paused. No request starts
        the continue, so it acts with the role that the paused job stores.
        """
        record = await self.envelope(job_id, owner_id)
        if record.waits_to_continue():
            await self.answer(
                job_id,
                owner_id,
                Answers(revision=record.revision),
                start=start,
                caller_role=record.caller_role,
            )

    async def amend(
        self,
        job_id: str,
        owner_id: str,
        text: str,
        *,
        revision: int | None,
        start: Start,
        caller_role: Role,
    ) -> Started:
        """Start the job that extracts a paused job's description again (ADR 0072).

        The amendment loses each emoji (:func:`~katra.characters.without_emoji`),
        and ``removed_emoji`` of the answer counts them. The source rule then
        refuses an amendment that held only emoji, as a blank one. The new job reads the
        paused job's sources with the amendment added,
        pauses again, and carries the paused job's answers, which its own
        questions take where they still ask them. It copies the paused job's
        Controls with no store read, and matches them again against its own
        model.
        """
        answerable = await self.answerable(job_id, owner_id)
        parent = answerable.record
        await self.refuse_unrunnable(parent, caller_role=caller_role)
        text, removed = await anyio.to_thread.run_sync(without_emoji, text)
        state = answerable.state()
        amended = await built_off_loop(
            owner_id,
            partial(
                self._refusing, state.amend, text, revision=revision, limits=self.limits
            ),
        )
        carried = await self._held_by(parent)
        record = JobRecord.create(
            owner_id=owner_id,
            caller_role=caller_role,
            sources=amended.sources,
            frameworks=parent.whole_frameworks(),
            system_name=parent.system_name,
            title=parent.title,
            ask_questions=True,
            amends=parent.id,
            parent_revision=parent.revision,
            carried=carried,
            controls=parent.controls,
            assertion_pass=self.carries_catalog,
        )
        started = await self.admit(record, start=start)
        return replace(started, removed_emoji=removed)

    async def carried_from(
        self, job_id: str | None, owner_id: str, *, asks: bool
    ) -> AnswerSet:
        """The answers a new job carries from an earlier job of this owner (ADR 0079).

        ``None`` names no job and carries nothing. Another owner's job reads
        as missing, as every read does. A job that does not pause would never
        read what it carries, so it is refused one; so is a job that holds no
        answer, or more than one job may hold.
        """
        if job_id is None:
            return NO_ANSWERS
        if not asks:
            raise Refused(
                "an analysis offers the answers of an earlier analysis as"
                " questions, so only an analysis that asks questions carries them"
            )
        earlier = await self.parsable(job_id, owner_id)
        held = await self._held_by(earlier)
        if held.empty:
            raise Refused("the earlier analysis holds no answers to carry")
        return held

    async def _held_by(self, record: JobRecord) -> AnswerSet:
        """The answers that a new job carries from ``record``
        (:meth:`~katra.jobs.JobRecord.held_answers`), refused where they are
        more than one job may hold. The merge reads each fact that the job's
        Controls write, so it runs off the event loop."""
        earlier = await self._resumed_from(record)
        return await built_off_loop(
            record.owner_id,
            lambda: self._refusing(within_held_limits, record.held_answers(earlier)),
        )

    async def _resumed_from(self, record: JobRecord) -> list[JobRecord | None]:
        """The job that ``record`` resumed, then the one that that job resumed,
        and so on. ``None`` ends the list where one is deleted or unreadable:
        an answer equal to that of a Control then counts as the Control's, and
        each carried answer that a Control kept out is lost, also where the two
        differ."""
        earlier: list[JobRecord | None] = []
        job: JobRecord | None = record
        while job is not None:
            resumption = await self.store.resumption(job.id, job.owner_id)
            if resumption is None:
                break
            held = await self.store.owned(resumption.parent_id, job.owner_id)
            job = held if held is not None and readable(held) else None
            earlier.append(job)
        return earlier

    async def correct(
        self,
        job_id: str,
        owner_id: str,
        facts: Sequence[FactAnswer],
        *,
        revision: int | None,
    ) -> Corrected:
        """Correct a final report's answers, and run nothing (ADR 0054).

        The corrections are kept beside the report; the report is not
        rewritten. ``revision`` is the revision the correction read, so of
        two corrections that read one revision only the first lands (ADR 0090).
        """
        answerable = await self.answerable(job_id, owner_id)
        parent = answerable.record
        state = answerable.state()
        corrections = await built_off_loop(
            owner_id, partial(self._refusing, state.correct, facts, revision=revision)
        )
        if not await self.store.save_corrections(
            parent.id, owner_id, corrections, parent.revision
        ):
            raise JobSaveConflict(
                "the job's report is no longer final, or another correction"
                " landed first; read the questions again"
            )
        return Corrected(
            job_id=parent.id,
            revision=parent.revision + 1,
            corrections=corrections,
        )

    async def admit(
        self,
        record: JobRecord,
        *,
        start: Start,
        claimed: bool = False,
    ) -> Started:
        """Admit one new job against the ceiling and the budget, and start it.

        **The one admission.** A submission, a Resumed Job and an amended job
        are all new jobs: each takes an in-flight slot and a share of the
        token budget, and each is refused the same way when it cannot have
        one. Every refusal is logged, because only the log shows these
        bounds outside the caller they refused, and the
        log carries the deployment-wide figure a response withholds. A job
        that the store admits while every place of the install limit is held
        waits ``queued``, and nothing starts it here (ADR 0142).

        A job that is not ``claimed`` first passes :meth:`reservation`, which
        refuses a job too large for its models and gives the tokens it
        reserves. A ``claimed`` job is a queued job that :meth:`claim` gave a
        free place. Its admission checked its bounds already, so it reserves
        nothing again, and only its runner and the check below run under this
        Deployment before it starts (ADR 0153).

        The check of the frameworks that the Owner can run
        (:meth:`refuse_unrunnable`) runs just before each start, because the
        run starts here (ADR 0148): after the store admits a job that starts
        now, and after a claim. It reads each restriction that committed
        before the admission or the claim. A job that starts now and that the
        check refuses fails as ``never_started`` and
        settles to zero, so it holds no place and does not lock its parent. A
        store error or a cancellation in the check fails the job too. The
        claim fails a claimed job that the check refuses. The check reads the
        role that the job stores (:attr:`~katra.jobs.JobRecord.caller_role`),
        so a claim reads the role of the caller that made the job.

        A selection that names a framework the Deployment no longer carries
        passes :class:`~katra.deployment.FrameworkNotCarried`
        through, because its message names the framework and no setting.
        """
        try:
            runner = self.runner_for(record.selection(), entry_of(record))
        except FrameworkNotCarried as exc:
            logger.warning("job %s not admitted: %s", record.id, exc)
            raise
        except ConfigError as exc:
            logger.error("cannot build a runner for job %s: %s", record.id, exc)
            raise RunnerUnavailable() from None
        if not claimed:
            record = record.model_copy(update={"surface": self.surface})
            # The bounds first with no tokens, so an account already over a
            # limit is refused before its diagrams take a reader slot.
            self._refuse_unless_admitted(
                record,
                await self.store.quota(
                    record.model_copy(update={"reserved_tokens": 0}),
                    ceiling=self.ceiling,
                    budget=self.budget,
                    places=self.places,
                ),
            )
            reserved, deadline = await self.reservation(record, runner)
            record = record.model_copy(
                update={"reserved_tokens": reserved, "deadline": deadline}
            )
            admission = await self.store.reserve(
                record, ceiling=self.ceiling, budget=self.budget, places=self.places
            )
            self._refuse_unless_admitted(record, admission)
            if admission.waits:
                logger.info("job %s waits for a free place", record.id)
                return Started(job_id=record.id, status=record.status)
        try:
            await self.refuse_unrunnable(record, caller_role=record.caller_role)
        except BaseException:
            # A refusal, a store error or a cancellation: the job never runs,
            # so it must not keep its place either. For a claimed job,
            # `_start_claimed` fails the job on a refusal, and `claim` gives
            # the place back on another `Exception`. A cancellation of a
            # claimed job keeps its place until a restart.
            if not claimed:
                await self._fail_unstarted(record.id)
            raise
        start(record, runner)
        return Started(job_id=record.id, status=record.status)

    def _refuse_unless_admitted(self, record: JobRecord, admission: Admission) -> None:
        """Log and raise :class:`NotAdmitted` where ``admission`` refuses
        ``record``. The log carries the deployment-wide figure that a
        response withholds."""
        if admission.outcome == "admitted":
            return
        logger.warning(
            "owner %s refused (%s): %d in flight of %d, %d tokens of %d"
            " in this owner's window, %d of %d across the deployment",
            record.owner_id,
            admission.outcome,
            admission.active,
            admission.ceiling,
            admission.owner_tokens,
            admission.max_owner_tokens,
            admission.global_tokens,
            self.budget.global_max_tokens_per_window,
        )
        raise NotAdmitted(admission)

    async def reservation(
        self, record: JobRecord, runner: PipelineRunner
    ) -> tuple[int, JobDeadline]:
        """The tokens that ``record`` reserves, once its rendered sources pass
        the checks of ``runner``'s prompt bounds (ADR 0156), and its deadline
        from the waves of its calls (ADR 0174).

        :func:`~katra.execution.measured_input` renders and checks the
        sources. A diagram whose reading is over the multiple, a prompt over a
        node's input limit, diagrams over the element or the part limit, text
        over the section limit, and a diagram with a node whose label has no
        ASCII name, each raise an
        :class:`~katra.prompt_bounds.InputRefused` before any model runs. A
        diagram reader that is not installed raises :class:`RunnerUnavailable`,
        because no job with a diagram can run.
        """
        try:
            measured = await measured_input(
                record.whole_sources(),
                runner.prompt_bounds,
                limits=self.limits,
                owner_id=record.owner_id,
            )
        except InputRefused as exc:
            logger.warning("job %s not admitted: %s", record.id, exc)
            raise
        except DiagramReaderMissing as exc:
            logger.error("cannot read a diagram of job %s: %s", record.id, exc)
            raise RunnerUnavailable() from None
        # The calls of ``extract`` and ``assert`` that this job makes, not
        # the widest job's.
        bounds = runner.prompt_bounds.with_calls(
            EXTRACT_NODE, measured.extract_calls
        ).with_calls(ASSERT_NODE, measured.assert_calls)
        frameworks = record.whole_frameworks()
        tokens = budgets.estimate(
            measured.input_bytes,
            frameworks,
            bounds.instruction_bytes() + measured.batch_bytes,
            bounds.calls_of(EXTRACT_NODE),
            bounds.calls_of(ASSERT_NODE),
        )
        deadline = JobDeadline.admitted(
            self.deadline, measured.waves, [f.name for f in frameworks]
        )
        logger.info(
            "job %s is admitted with a deadline of %.0fs", record.id, deadline.seconds
        )
        return tokens, deadline

    async def _fail_unstarted(self, job_id: str) -> None:
        """Fail the admitted job ``job_id`` that did not start. Log an error
        where ``fail_queued`` raises or moves no job. An error of
        ``fail_queued`` does not raise, so the caller gets the error of the
        check. Where ``fail_queued`` raises, or a second cancellation stops
        it, the job keeps its place until a restart."""
        try:
            failed = await self.store.fail_queued(job_id, "never_started")
        except Exception as error:  # noqa: BLE001 -- the check's error raises
            # The class name only: the message of an error can quote a value.
            logger.error(
                "job %s cannot start and did not fail (%s)",
                job_id,
                type(error).__name__,
            )
        else:
            if not failed:
                logger.error("job %s cannot start and did not fail", job_id)

    async def claim(self, *, start: Start, yields: ClaimYield) -> bool:
        """Give a free place to the oldest queued job and start it under this
        Deployment, through :meth:`admit`. False where no place is free, no
        job waits, or this app leaves the place to an older waiting job of the
        other app (ADR 0153). ``yields`` records that job and decides when the
        claim passes over it and starts the oldest job of this app
        (:class:`ClaimYield`).

        A claimed job that cannot run fails as ``never_started`` and settles
        to zero, so it gives its place back: another schema version wrote it,
        its record does not read, its Owner can no longer run one of its
        frameworks (:meth:`refuse_unrunnable`, ADR 0148), or this Deployment
        cannot build its runner. The log line names the reason and never a
        stored value. Any other error, such as a store error, tries to give
        the place back and raises, so the job waits for the next claim. Where
        the give-back fails too, the job keeps its place until a restart, and
        the log names the job.
        """
        pass_over = yields.passed_over()
        claimed = await self.store.claim(self.places, self.surface, pass_over=pass_over)
        yields.saw(claimed, pass_over)
        if claimed is None or isinstance(claimed, Yielded):
            return False
        job_id, owner_id = claimed
        try:
            await self._start_claimed(job_id, owner_id, start)
        except Exception:
            try:
                await self.store.give_back(job_id)
            except Exception as failed:  # noqa: BLE001 -- the start's error raises
                # The class name only: the message of an error can quote a value.
                logger.error(
                    "job %s keeps its place until a restart: the give-back failed (%s)",
                    job_id,
                    type(failed).__name__,
                )
            raise
        return True

    async def _start_claimed(self, job_id: str, owner_id: str, start: Start) -> None:
        """Start the claimed job ``job_id``, or fail it as never started."""
        reason = None
        try:
            envelope = await self.store.owned(job_id, owner_id)
            readable_job = envelope is not None and readable(envelope)
            record = await self.store.get(job_id) if readable_job else None
        except (CorruptObject, ValidationError) as unread:
            # The class name only: a parse error quotes the stored sources.
            reason = type(unread).__name__
            record = None
        if record is None:
            reason = reason or "this service cannot read the job"
        else:
            try:
                await self.admit(record, start=start, claimed=True)
            except (FrameworkNotCarried, RunnerUnavailable) as exc:
                reason = str(exc)
        if reason is None:
            return
        if await self.store.fail_queued(job_id, "never_started"):
            logger.warning("queued job %s never started: %s", job_id, reason)
        else:
            logger.error(
                "queued job %s cannot start and did not fail: %s", job_id, reason
            )

    @staticmethod
    def _refusing(rule: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run one answer rule, and raise its ``ValueError`` as a :class:`Refused`.

        The refusals a driver maps on their own pass through unchanged:
        :class:`~katra.answer_state.AlreadyResumed` and
        :class:`~katra.links.NoCatalogError` are conflicts, and
        the others are not ``ValueError`` at all. The ``ValueError`` that
        names the submitter's own choices is re-typed, so a driver maps it
        without catching every ``ValueError`` in reach.
        """
        try:
            return rule(*args, **kwargs)
        except (AlreadyResumed, NoCatalogError):
            raise
        except LineageConflict as exc:
            contradiction = (
                UnknownRef(capability=exc.part).key,
                UnknownRef(capability=exc.ancestor).key,
            )
            raise Refused(str(exc), contradiction) from exc
        except ValueError as exc:
            raise Refused(refusal_text(exc)) from exc
