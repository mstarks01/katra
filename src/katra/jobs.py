"""Job lifecycle, persistence interface, and pipeline-runner interface.

This is the job side of the front-end API contract. It holds the ``queued ->
running -> completed | failed | rejected`` state machine, which refuses illegal
transitions. A start fails each running job and keeps each queued job. A job
over the install limit waits ``queued`` until a claim gives it a free place,
in either app (ADRs 0142, 0153). It holds an append-only per-job event log that
backs both the poll response and the SSE stream. It also holds two open seams:

* :class:`JobStore`. The API only ever talks to this interface. A deployment
  selects a backend with ``KATRA_JOB_STORE``, and :func:`~katra.store_backends.build_store`
  constructs it from its row of :data:`~katra.store_backends.JOB_STORES`. Each
  backend is a :class:`katra.sql_store.SqlJobStore`. The ``sql`` backend
  keeps jobs in a database and their sources and reports in an object store,
  so they live through a restart. The ``memory`` backend puts the same store
  on a SQLite database and an object root in a new private directory, which
  the process removes when it exits. :class:`InMemoryJobStore` is a
  dict-backed, non-durable store that only tests use. There is no default:
  :func:`~katra.store_backends.build_store` fails closed rather than choosing
  one for a deployment that did not.
* :class:`PipelineRunner`. The API runs jobs through this interface, and never
  against a graph directly.
  :class:`katra.pipeline.AdkPipelineRunner` is the implementation,
  and :class:`StubPipelineRunner` is the no-model stand-in that exercises the
  contract end to end.

A ``failed`` job stores only a generic error message. The service logs the
internal detail and never surfaces it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from itertools import chain
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    NamedTuple,
    Protocol,
    Self,
    TypeGuard,
    cast,
)
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from katra.answer_sets import (
    NO_ANSWERS,
    NO_SENT_ANSWERS,
    AnswerSet,
    HeldAnswerSet,
    HeldSentAnswers,
    SentAnswers,
)
from katra.assertion_use import assertion_use
from katra.assertions import AssertionRecord
from katra.budgets import BudgetPolicy, measured_tokens, spent_tokens
from katra.carried_renames import MAX_RENAMES, ElementRename, renamed
from katra.certification import CertifyResult
from katra.claims import FrameworkAnalysis, FrameworkName, UnknownKey
from katra.controls import (
    Control,
    ControlAdmission,
    ControlLimits,
    ControlReplacement,
    EvidenceRefusal,
)
from katra.execution import GraphFailed
from katra.fact_answers import MAX_HELD_FACTS, FactAnswer, SkipKey
from katra.job_controls import (
    ControlFacts,
    ControlResolution,
    CopiedControl,
    control_answers,
)
from katra.links import MAX_HELD_LINKS
from katra.owner_files import FileAdmission, OwnerFile
from katra.report import (
    SCHEMA_VERSION,
    FrameworkSelection,
    InputRef,
    Job,
    NodeRun,
    Report,
)
from katra.sources import Source
from katra.system_model import Process, SystemModel, TrustBoundary
from katra.validation import ValidationIssue

if TYPE_CHECKING:
    # Only a type: the account store reads the job tables of the sql store.
    from katra.accounts import AccountDeletion, AccountRefusal, AccountStore
    from katra.audit import Actor

logger = logging.getLogger(__name__)

#: The shape of every job ID :meth:`JobRecord.create` mints.
#: :meth:`~katra.job_answers.JobAnswers.owned` checks a requested ID
#: against it before the lookup (#1528).
JOB_ID_PATTERN = re.compile(r"job-[0-9a-f]{32}")

JobStatus = Literal[
    "queued",
    "running",
    "completed",
    "failed",
    "rejected",
    "awaiting-answers",
    "stopped",
]

# ``awaiting-answers`` ends the job's run: the job stopped after its assertion
# pass to ask a person, and holds its model and catalog. It is terminal for the
# lifecycle and for admission, so a job waiting on a person takes no in-flight
# slot and its tokens settle. Answering it starts a resumed job (#1252).
# ``stopped`` is a run that a person stopped (ADR 0109).
#: The app that submitted a job (#2428).
Surface = Literal["web", "v1"]


class Claimed(NamedTuple):
    """A claim gave a free place to this job of its own app."""

    job_id: str
    owner_id: str


class Yielded(NamedTuple):
    """A claim left a free place to this older waiting job of the other app."""

    job_id: str


TERMINAL_STATUSES: frozenset[JobStatus] = frozenset(
    {"completed", "failed", "rejected", "awaiting-answers", "stopped"}
)

_LEGAL_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    # A restart fails a job that never started (#1529).
    "queued": frozenset({"running", "failed"}),
    "running": TERMINAL_STATUSES,
    "completed": frozenset(),
    "failed": frozenset(),
    "rejected": frozenset(),
    "awaiting-answers": frozenset(),
    "stopped": frozenset(),
}

# The statuses of a resumed job that read none of its answers into a report.
# A resumed job in one of these does not lock its parent, so the parent takes
# answers again.
NON_LOCKING_STATUSES: frozenset[JobStatus] = frozenset(
    {"failed", "rejected", "stopped"}
)


def parent_of(record: JobRecord) -> str | None:
    """The parent of ``record``: the job it resumes, or the one its amendment replaces.

    **The one reader of "which job can this one lock".** A resumed job and a
    job an amendment started each lock their parent, so the parent takes no
    answers, while they are in flight or have a report (ADR 0072).
    """
    if record.resumption is not None:
        return record.resumption.parent_id
    return record.amends


def same_schema(version: str) -> bool:
    """Whether ``version`` is this service's ``SCHEMA_VERSION``, exactly.

    **The one comparison of schema versions** (#1532). A record that another
    version wrote can hold a shape this service cannot parse, so
    :func:`readable` asks this before a route parses a stored record.
    """
    return version == SCHEMA_VERSION


class UnreadableSchema(Exception):
    """This service cannot read the job's stored record (ADR 0095).

    Another schema version wrote it (#1532), or a stored part holds a value
    that a closed set of this service does not list. No migration rewrites
    it, so the owner must submit the job again.
    """

    def __init__(self, version: str) -> None:
        super().__init__(
            f"this service (schema version {SCHEMA_VERSION}) cannot read the"
            f" job, which was stored under schema version {version}; submit the"
            " job again"
        )


#: When an envelope holds a field of a record. ``always``: for a record of
#: any version. ``same-schema``: only where :func:`same_schema` accepts the
#: record's version, because the schema version covers the field's shape.
#: ``never``: the field is read by name, after :func:`same_schema`.
EnvelopeHold = Literal["always", "same-schema", "never"]

#: How an envelope holds each field of :class:`JobRecord`. A test checks the
#: keys against ``JobRecord.model_fields``, so each new field states its row.
RECORD_FIELDS: dict[str, EnvelopeHold] = {
    "id": "always",
    "owner_id": "always",
    "schema_version": "always",
    "sources": "never",
    "frameworks": "same-schema",
    "system_name": "always",
    "title": "always",
    "answers": "same-schema",
    "shown_early": "same-schema",
    "corrections": "same-schema",
    "draft": "same-schema",
    "revision": "always",
    "skipped_early": "same-schema",
    "resumption": "never",
    "amends": "always",
    "parent_revision": "always",
    "carried": "same-schema",
    "carried_renames": "same-schema",
    "controls": "never",
    "control_scopes": "same-schema",
    "control_facts": "same-schema",
    "ask_questions": "always",
    "continues_at_pause": "always",
    "assertion_pass": "always",
    "continue_refusal": "always",
    "checkpoint": "never",
    "status": "always",
    "created_at": "always",
    "updated_at": "always",
    "started_at": "always",
    "surface": "always",
    # The status route and the run stream serve the events, the issues and
    # the error for a record of any version. The schema version does not
    # cover their shapes.
    "events": "always",
    "validation_issues": "always",
    "error": "always",
    "report": "never",
    # The report route serves a report of any version, and the certification
    # gate reads this field first, so a withheld report stays withheld.
    "certification": "always",
    "reserved_tokens": "always",
    "measured_tokens": "always",
    "unreported_nodes": "same-schema",
}


def envelope_parts(schema_version: str) -> dict[str, object]:
    """What an envelope of a record of ``schema_version`` holds in place of
    each part it leaves out: the field's default, or ``None`` where the
    field has no default.

    **The one reader of "what does an envelope leave out"**, which both job
    stores ask. It reads :data:`RECORD_FIELDS`. So no envelope parses a part
    of another version, and the run list and the status route read a record
    of any version.
    """
    left_out = {"never"} if same_schema(schema_version) else {"never", "same-schema"}
    fields = JobRecord.model_fields
    return {
        name: None
        if fields[name].is_required()
        else fields[name].get_default(call_default_factory=True)
        for name, hold in RECORD_FIELDS.items()
        if hold in left_out
    }


# Stored on a failed job in place of any internal detail.
GENERIC_FAILURE_MESSAGE = "internal error while running the analysis pipeline"

# Stored on a job the deadline killed. Deliberately *not* the generic message:
# a deadline is an operational fact about this deployment's bounds, not a
# detail of how the pipeline is built, so saying it leaks nothing a caller
# could act on (OWASP A09) while "internal error" would send them to retry an
# identical submission against an identical bound. It names no node, no model
# and no elapsed time — those go to the log, where the operator reads them.
DEADLINE_FAILURE_MESSAGE = (
    "the analysis exceeded this service's time budget and was stopped"
)

# Stored on a job that was running when the service stopped. Like the
# deadline message, it names an operational fact and no internal detail. The
# service never runs the job again: that is a second paid run nobody approved.
RESTART_FAILURE_MESSAGE = (
    "the service restarted during the analysis; submit the job again"
)


# Stored on a claimed queued job that the service cannot run: the Deployment
# cannot build a runner for its selection, another schema version wrote it,
# or its record does not read (ADR 0153). The log line names the reason.
NEVER_STARTED_MESSAGE = (
    "the job never started, because this service cannot run it; submit the job again"
)

#: The error that the restart scan stores on a job of each status that it
#: fails (ADR 0154): a running job lost its run, and a queued job that names
#: no app waits in no queue, so no claim starts it.
RESTART_ERRORS: dict[JobStatus, str] = {
    "running": RESTART_FAILURE_MESSAGE,
    "queued": NEVER_STARTED_MESSAGE,
}

#: The error of a queued job whose account an administrator disabled
#: (ADR 0143): the error names the disable. A job holds no error code.
ACCOUNT_DISABLED_MESSAGE = "the job never started, because its account is disabled"


class StatusMoved(Exception):
    """A save that the stored status of its job refuses: a start or another
    writer moved the job after the save read it, or the save writes one end
    state over another (ADR 0154). ``stored`` is the status that the store
    holds as text: a :data:`JobStatus`, a status that this service does not
    list, or ``None`` where a delete removed the job. The store writes
    nothing, so nothing settles the job twice."""

    def __init__(self, job_id: str, stored: str | None) -> None:
        if stored is None:
            message = f"the store holds no job {job_id}"
        elif stored not in _LEGAL_TRANSITIONS:
            message = (
                f"the store holds job {job_id} as {stored!r}, a status this"
                " service does not list"
            )
        else:
            message = f"the store holds job {job_id} as {stored}"
        super().__init__(message)
        self.stored = stored


class InvalidTransitionError(ValueError):
    """A job was asked to move along an edge the lifecycle does not have."""


#: What one event in a job's log records: a status change or a finished node.
EventKind = Literal["status", "node"]


class JobEvent(BaseModel):
    """One entry in a job's append-only event log.

    ``seq`` is 1-based and dense (event N sits at ``events[N - 1]``), which is
    what lets the SSE endpoint resume from a ``Last-Event-ID`` by slicing.
    """

    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=1)
    kind: EventKind
    at: datetime
    status: JobStatus | None = None
    node: str | None = None

    @model_validator(mode="after")
    def _check_payload_matches_kind(self) -> Self:
        if self.kind == "status" and (self.status is None or self.node is not None):
            raise ValueError("a status event carries exactly a status")
        if self.kind == "node" and (self.node is None or self.status is not None):
            raise ValueError("a node event carries exactly a node name")
        return self

    def sse_frame(self) -> str:
        """The event as one server-sent frame: ``seq`` as the id, the kind as
        the event name, and the rest as data. :func:`event_frames` writes it."""
        return self.framed(
            self.model_dump_json(exclude={"seq", "kind"}, exclude_none=True)
        )

    def framed(self, data: str) -> str:
        """One server-sent frame of the event with ``data`` as its data."""
        return f"id: {self.seq}\nevent: {self.kind}\ndata: {data}\n\n"


class Checkpoint(BaseModel):
    """A run's **Valid System Model** and gated assertion record: what ``prepare`` reads.

    Held by a job that paused after its assertion pass, and copied onto a job
    resumed from it or from a finished report.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    system_model: SystemModel
    #: ``None`` where the run built no assertion catalog: its answers can then
    #: be about attributes and subjects, and never about a link or a row.
    assertions: AssertionRecord | None


class Resumption(BaseModel):
    """What a job resumed from an earlier one starts from (#1252).

    The parent's checkpoint, copied onto the new job at submission rather than
    read from the parent at run time: the job then carries everything its run
    needs, and a store that no longer holds the parent cannot change what the
    job was admitted to run.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    parent_id: str
    checkpoint: Checkpoint
    #: True where the job resumes from a finished report's answers: the one
    #: follow-up. Its own report is final (ADR 0054).
    follow_up: bool
    #: The parent's certification verdict. The resumed report rests on the
    #: model and catalog the parent's run built, so its own verdict is combined
    #: with this one.
    certification: CertifyResult | None = None


def completed_nodes(events: Sequence[JobEvent]) -> list[str]:
    """The name of the node of each node event of ``events``, in order."""
    return [event.node for event in events if event.node is not None]


def is_follow_up(resumption: Resumption | None) -> TypeGuard[Resumption]:
    """Whether a job resumed as a report's one follow-up, so its report is
    final (ADR 0054)."""
    return resumption is not None and resumption.follow_up


class JobRecord(BaseModel):
    """Everything the service knows about one job.

    ``owner_id`` is the owner ID of the **Account** that owns the job;
    every read is checked against it. The record never leaves the service — API
    responses are separate views that expose only what each route contracts.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    id: str
    owner_id: str
    # The ``SCHEMA_VERSION`` of the service that created this record. It
    # covers each part :func:`envelope_parts` names, and :func:`same_schema`
    # reads it before a route parses any of them (#1532). No default, so a
    # record that does not state its version fails to load.
    schema_version: str
    # ``None`` only on an envelope (:meth:`JobStore.owned`), which leaves out
    # each part that the schema version covers. A route reads the sources by
    # name, with :meth:`JobStore.sources`, after :func:`same_schema`.
    sources: Annotated[list[Source], Field(min_length=1)] | None
    # What this job asked to be analysed under, in the order its report's blocks
    # will carry. Required and non-empty here as well as on the wire: the record
    # is what the runner is selected by and what the report's own ``job.frameworks``
    # is stamped from, so a record with no selection would name a graph that
    # cannot be built. No default, for the reason ``config/frameworks.toml``
    # carries none — a defaulted selection makes one submission mean different
    # things on two installs. ``None`` only on an envelope of a record of
    # another schema version (:func:`envelope_parts`).
    frameworks: Annotated[list[FrameworkSelection], Field(min_length=1)] | None
    system_name: str | None = None
    # The name that the owner gave the analysis in the web app's workspace.
    # Only :meth:`JobStore.set_title` writes it after admission, and a save
    # keeps the stored value. The report never reads it (ADR 0106).
    title: str | None = None
    # The submitter's answers to an earlier report's link questions and open
    # facts. They are also composed into the answers Source, which is what an
    # answer's row quotes; these are what ``prepare`` writes the rows from. See
    # :mod:`katra.links` and :mod:`katra.questions`. One
    # request carries at most MAX_FACT_ANSWERS; a job holds every save's
    # (ADR 0070). A waiting job holds only its own answers, so a save that
    # unticks a Control takes the Control's facts away. A Resumed Job holds
    # what its run writes: its own answers over each Control fact (ADR 0125).
    answers: HeldAnswerSet = NO_ANSWERS
    # Every early question the pause presented, answered or not. The report
    # reads it to say what became of a follow-up question before the analysis.
    shown_early: list[UnknownKey] = Field(
        default_factory=list, max_length=MAX_HELD_FACTS
    )
    # A final report's corrections: answers its owner changed after the run,
    # kept beside the answers the run read. No model reads them (ADR 0054).
    corrections: list[FactAnswer] = Field(
        default_factory=list, max_length=MAX_HELD_FACTS
    )
    # A finished report's draft answers: what its follow-up saved in batches
    # and has not run, with its shares as sent. The run composes them with
    # what it is sent (ADR 0070).
    draft: HeldSentAnswers = NO_SENT_ANSWERS
    # How many saves a waiting job, drafts a finished report, or corrections a
    # final report has made. A save, a continue or a correction names the
    # revision it read, so a page left open on an earlier revision cannot write
    # over a later one.
    revision: int = 0
    # Every early question and link question a waiting job's submitter
    # skipped for now and has not answered since. The list does not show it again.
    skipped_early: list[SkipKey] = Field(
        default_factory=list, max_length=MAX_HELD_FACTS + MAX_HELD_LINKS
    )
    # Set on a job resumed from a finished one: its run starts at ``prepare``
    # from these, and runs no extraction and no assertion pass.
    resumption: Resumption | None = None
    # Set on a job an amendment started (ADR 0072): the paused job whose
    # description it extracts again with the amendment added. It locks that
    # job as a resumed job does.
    amends: str | None = None
    # The parent job's revision this job's answers were composed from.
    # Admission refuses the job where a save moved it since, so a batch saved
    # in another tab never misses the run in silence (ADR 0070).
    parent_revision: int | None = None
    # The answers this job carries from an earlier job: the paused job its
    # amendment extracts again (ADR 0072), or the job a new analysis names
    # (ADR 0079). Its question set takes each one whose fact it still asks,
    # and lists the rest. The extraction never reads them.
    carried: HeldAnswerSet = NO_ANSWERS
    # The owner's renames of the elements the carried answers name (ADR 0116):
    # each maps an earlier element to an element of this job's model.
    carried_renames: list[ElementRename] = Field(
        default_factory=list, max_length=MAX_RENAMES
    )
    # The job's copy of each Control its submission named (ADR 0127): the
    # object ``<owner-id>/<job-id>/controls.json``, which the store writes
    # once. A route reads it by name, with :meth:`JobStore.controls`.
    controls: list[CopiedControl] = Field(default_factory=list)
    # The resolution of each copy that a pause save stated (ADR 0124), or
    # ``None`` where no save stated one and each copy takes its default.
    control_scopes: list[ControlResolution] | None = None
    # The facts each applied Control writes, with each fact's state (ADR
    # 0125), as a pause save or the Resumed Job stated them, or ``None``
    # where no save stated them yet.
    control_facts: list[ControlFacts] | None = None
    # Whether this job stops after its assertion pass to ask a person, and
    # waits for the answers. Off unless a submission asks for it, so an
    # autonomous run never waits.
    ask_questions: bool = False
    # Whether the service continues this job at its pause at once, with no
    # own answers (ADR 0125): its submission named Controls and asked no
    # questions, and the pause is where the Controls write their facts.
    continues_at_pause: bool = False
    # Whether the analysis that this job belongs to runs the assertion pass:
    # the deployment's setting when a job that extracts its model is admitted.
    # A Resumed Job copies it from the job it resumes, though its own graph
    # holds no pass. The progress line counts the stages of the run by it (ADR 0129).
    assertion_pass: bool
    # Why the service's continue of this job at its pause was refused, in the
    # page's words (ADR 0125), or ``None``. Only
    # :meth:`JobStore.set_continue_refusal` writes it, and the admission of a
    # job that names this one as its parent clears it.
    # ``test_a_continue_refusal_lands_only_on_the_owners_job_and_a_save_keeps_it``
    # and ``test_a_child_s_admission_clears_the_parent_s_continue_refusal``
    # check both.
    continue_refusal: str | None = None
    # What a paused job holds while it waits: the answers resume from it.
    checkpoint: Checkpoint | None = None
    status: JobStatus = "queued"
    created_at: datetime
    updated_at: datetime
    # When the job took a place in the install limit (ADR 0142): at its
    # admission where a place was free, else at the claim of a free place.
    # ``None`` while the job waits in the queue. Only the store writes it,
    # and the job deadline starts at it.
    started_at: datetime | None = None
    # The app that submitted the job: the web app or ``/v1``. Only the web
    # app's jobs count for the bound on the jobs that the web app keeps.
    surface: Surface | None = None
    events: list[JobEvent] = Field(default_factory=list)
    validation_issues: list[ValidationIssue] = Field(default_factory=list)
    error: str | None = None
    report: Report | None = None
    # The certification verdict for this run, or None if the job produced no
    # report. It lives on the record rather than on the report because every
    # derived report field recomputes *from the report* and this one cannot —
    # it depends on a mutable, deployment-local manifest. The report is
    # portable; the manifest is not. Operator-only: no route exposes it.
    certification: CertifyResult | None = None
    # The two halves of this job's charge against its owner's window budget.
    # ``reserved_tokens`` is what admission held before anything was spent, from
    # the submission and the selection alone. ``measured_tokens`` replaces it
    # once the job is terminal, and is ``None`` until then — which is what makes
    # a window's total a scan over records rather than a counter something has
    # to remember to decrement. See :mod:`katra.budgets`.
    reserved_tokens: int = Field(default=0, ge=0)
    measured_tokens: int | None = Field(default=None, ge=0)
    # What the graph ran on a job that finished without a report. A rejected
    # input still paid for extraction and repair, and the report that would
    # normally carry that measurement does not exist, so it is kept here and
    # settled from. A failed job's runs are what finished before a node
    # raised, which is a floor on its spend.
    unreported_nodes: list[NodeRun] = Field(default_factory=list)

    @classmethod
    def create(
        cls,
        *,
        owner_id: str,
        sources: Sequence[Source],
        frameworks: Sequence[FrameworkSelection],
        system_name: str | None = None,
        title: str | None = None,
        answers: AnswerSet = NO_ANSWERS,
        shown_early: Sequence[UnknownKey] = (),
        skipped_early: Sequence[SkipKey] = (),
        resumption: Resumption | None = None,
        amends: str | None = None,
        parent_revision: int | None = None,
        carried: AnswerSet = NO_ANSWERS,
        controls: Sequence[CopiedControl] = (),
        control_scopes: Sequence[ControlResolution] | None = None,
        control_facts: Sequence[ControlFacts] | None = None,
        ask_questions: bool = False,
        continues_at_pause: bool = False,
        assertion_pass: bool,
        reserved_tokens: int = 0,
    ) -> Self:
        """A fresh queued job with its initial status event recorded."""
        now = datetime.now(UTC)
        record = cls(
            id=f"job-{uuid4().hex}",
            owner_id=owner_id,
            schema_version=SCHEMA_VERSION,
            sources=list(sources),
            frameworks=list(frameworks),
            system_name=system_name,
            title=title,
            answers=answers,
            shown_early=list(shown_early),
            skipped_early=list(skipped_early),
            resumption=resumption,
            amends=amends,
            parent_revision=parent_revision,
            carried=carried,
            controls=list(controls),
            control_scopes=None if control_scopes is None else list(control_scopes),
            control_facts=None if control_facts is None else list(control_facts),
            ask_questions=ask_questions,
            continues_at_pause=continues_at_pause,
            assertion_pass=assertion_pass,
            created_at=now,
            updated_at=now,
            reserved_tokens=reserved_tokens,
        )
        record._append_event(kind="status", status="queued")
        return record

    def whole_frameworks(self) -> list[FrameworkSelection]:
        """The selection of a record this service can parse. Raises
        :class:`ValueError` on an envelope of a record of another schema
        version, which leaves it out."""
        if self.frameworks is None:
            raise ValueError(f"job {self.id} is of schema {self.schema_version}")
        return self.frameworks

    def whole_sources(self) -> list[Source]:
        """The sources of a whole record. Raises :class:`ValueError` on an
        envelope, which leaves them out."""
        if self.sources is None:
            raise ValueError(f"job {self.id} is an envelope, which holds no sources")
        return self.sources

    def pauses(self) -> bool:
        """Whether this job's run stops after the assertion pass, to ask a
        person or to continue at once.

        A resumed job never pauses: it is the run that answers came back to.
        """
        stops = self.ask_questions or self.continues_at_pause
        return stops and self.resumption is None

    def pauses_to_ask(self) -> bool:
        """Whether this job's run stops to ask a person: a job that pauses
        only so that the service continues it at once asks nobody."""
        return self.ask_questions and self.pauses()

    def waits_to_continue(self) -> bool:
        """Whether this job waits at its pause for the continue the service
        makes at once (ADR 0125)."""
        return self.continues_at_pause and self.status == "awaiting-answers"

    def final(self) -> bool:
        """Whether this job's report is final: the one follow-up wrote it (ADR 0054)."""
        return is_follow_up(self.resumption)

    def held_answers(self) -> AnswerSet:
        """Every answer this job holds, each later one over the earlier.

        **The one reader of what a new analysis carries**, whether a
        submission names this job (ADR 0079) or an amendment starts from it
        (ADR 0072). A final report's corrections lie over a report's draft,
        the draft over the answers the job's run read or its pause saved, and
        those over each fact the job's Controls write, and those over every
        answer the job carried under its renames, a dropped one included.
        Nothing is checked here: the job that carries them checks each one
        against its own questions.
        """
        corrected = AnswerSet(facts=tuple(self.corrections))
        carried = renamed(self.carried, self.carried_renames)
        return corrected.over(
            self.draft.written().over(self.written_answers().over(carried))
        )

    def written_answers(self) -> AnswerSet:
        """The answers this job's run writes: its answers over each fact its
        Controls write (ADR 0125). A Resumed Job's answers hold each Control
        fact already, and the result is its answers."""
        return self.answers.over(control_answers(self.control_facts or []))

    def selection(self) -> tuple[FrameworkName, ...]:
        """This job's frameworks by name, in selection order.

        What a runner is looked up by. The options ride on the record and on the
        report's ``job`` block; they are job data rather than graph shape, so
        two jobs selecting the same frameworks with different options share one
        built graph.
        """
        return tuple(selection.name for selection in self.whole_frameworks())

    def transition(self, new_status: JobStatus) -> None:
        """Move to ``new_status``, refusing edges outside the lifecycle.

        Reaching a terminal state also **settles this job's token charge**: the
        reservation admission held is replaced by what the run measured, so the
        owner's window shows what happened rather than what was feared. It
        happens here rather than at each of the four terminal call sites because
        this is the single funnel into a terminal state — a reservation a path
        forgot to settle would hold budget until the window rolled past it.

        **A job nothing measured keeps its reservation.** Settling it to zero
        would free the whole estimate for a run that had already reached node
        nine and paid for every call on the way, which turns the token budget
        into a bound any failing job clears: a caller whose submissions outrun
        the deadline would spend without limit while their window read empty.
        On the deadline path the graph is cancelled before it returns its node
        runs, and the reservation is the only figure the service holds. It
        over-counts, which is the direction a bound that must hold before
        anything is spent has to err in, and the window rolls past it either
        way.

        **A failed job settles to the larger of the two.** A node that raised
        leaves the runs that finished before it, which is a floor on the spend
        and not the spend, so the reservation stays where it is larger and the
        floor replaces it where the floor is larger.

        **A job that never ran settles to zero.** A ``queued`` job that fails
        ran no model, so its reservation goes (ADR 0142).
        """
        if new_status not in _LEGAL_TRANSITIONS[self.status]:
            raise InvalidTransitionError(
                f"job {self.id} cannot move from {self.status!r} to {new_status!r}"
            )
        never_ran = self.status == "queued"
        self.status = new_status
        if never_ran and new_status in TERMINAL_STATUSES:
            self.measured_tokens = 0
        elif new_status in TERMINAL_STATUSES:
            measured = self.spent_tokens()
            if measured is not None and new_status == "failed":
                measured = max(measured, self.reserved_tokens)
            if measured is not None:
                self.measured_tokens = measured
        self._append_event(kind="status", status=new_status)

    def spent_tokens(self) -> int | None:
        """What this job's node runs measured, or ``None`` if nothing measured them.

        A completed job reads its report's node runs; a rejected one reads the
        runs the graph returned before the validity gate refused its output.
        Both are a real measurement, so both settle — including to zero, where a
        provider declined to meter every call. A failed job reads the runs that
        finished before a node raised.

        ``None`` means no node run reached this record at all, which is a
        different fact from a measured zero and is why the two are not one value:
        a job that ran out of time is unmeasured rather than free.
        """
        nodes = self.report.nodes if self.report is not None else self.unreported_nodes
        if not nodes:
            return None
        return measured_tokens(nodes)

    def record_node(self, node: str) -> None:
        """Log completion of one pipeline node."""
        self._append_event(kind="node", node=node)

    def _append_event(
        self,
        *,
        kind: EventKind,
        status: JobStatus | None = None,
        node: str | None = None,
    ) -> None:
        now = datetime.now(UTC)
        self.events.append(
            JobEvent(
                seq=len(self.events) + 1, kind=kind, at=now, status=status, node=node
            )
        )
        self.updated_at = now


class UnreadableRecord(BaseModel):
    """A stored job whose envelope does not parse (ADR 0095).

    A stored part can hold a value that a closed set of this service does not
    list, such as an issue code, a status or an event kind. The store then
    returns this in place of the envelope: the columns that parse, and no
    part. No value becomes another member, and no migration rewrites the row.
    :func:`readable` refuses it, as it refuses a record of another schema
    version.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    owner_id: str
    schema_version: str
    system_name: str | None
    title: str | None
    created_at: datetime
    updated_at: datetime
    #: ``None`` where the stored status is not a :data:`JobStatus`.
    status: JobStatus | None
    #: The job's charge, which the token budgets read (ADR 0095).
    reserved_tokens: int
    measured_tokens: int | None
    #: The app that submitted the job, which the web app's count bound reads.
    surface: Surface | None


#: What an envelope read returns: the envelope, or the record it cannot parse.
Envelope = JobRecord | UnreadableRecord


def readable(record: Envelope) -> TypeGuard[JobRecord]:
    """Whether this service can read every part of the stored ``record``.

    **The one rule of a readable record**, which each route asks before it
    parses a stored record. A record of another schema version and an
    :class:`UnreadableRecord` are unreadable, and each such route refuses
    them with :class:`UnreadableSchema`.
    """
    return isinstance(record, JobRecord) and same_schema(record.schema_version)


def ended(record: Envelope) -> bool:
    """Whether the job of ``record`` has ended: its status is terminal, or
    :func:`readable` refuses it, whatever its stored status (ADR 0095).

    **The one reader of "has this job ended"**. Admission counts a job in
    flight only where it has not ended, and a delete and the retention sweep
    take only a job that has. No stored status changes.
    """
    return not readable(record) or record.status in TERMINAL_STATUSES


# What one admission attempt did.
#
# Four bound refusals rather than one, because they clear at different times
# and a caller needs to know which: ``at_ceiling`` clears when one of their jobs
# finishes, ``over_rate`` and ``over_owner_budget`` clear as the window rolls
# past their older jobs, and ``over_global_budget`` is a deployment-wide bound
# that no action of theirs will clear. ``duplicate`` says the store already
# holds this job id, which the API mints itself, so it reports a defect rather
# than a caller error. ``parent_missing`` says the owner holds no job under
# the ID that the record's parent names: a delete removed it after the caller
# read it.
# ``resumed_already`` says another job already resumes or amends the parent
# and locks it. ``parent_stale`` says a save changed the parent's revision
# after the caller read it, so the caller reads the questions again.
# ``account_disabled`` says a disable of the owner's account landed after the
# caller's check and before the job row (ADR 0143).
#
# ``RefusalOutcome`` is every outcome that refuses a submission a caller can
# make, so each one has an answer the caller reads. It leaves out ``admitted``,
# which refuses nothing, and ``duplicate``, which no caller can cause.
RefusalOutcome = Literal[
    "at_ceiling",
    "over_rate",
    "over_owner_budget",
    "over_global_budget",
    "resumed_already",
    "parent_stale",
    "parent_missing",
    "account_disabled",
]
AdmissionOutcome = Literal["admitted", "duplicate", RefusalOutcome]


@dataclass(frozen=True)
class Admission:
    """The result of one :meth:`JobStore.reserve` call.

    ``active`` is how many of the reserving owner's jobs the store observed in
    flight *before* this one, so an ``at_ceiling`` refusal can quote the number
    it refused against. It counts only the owner named on the record, so no
    outcome here describes another caller's activity.

    A backend failure is not an outcome. It raises, and the API's unhandled-error
    handler turns it into an opaque ``500`` — a store that cannot answer must not
    be read as a store that said no.
    """

    outcome: AdmissionOutcome
    active: int
    #: Tokens the reserving owner has committed inside the window, before this
    #: job. Measured where a job of theirs has finished, reserved where it has
    #: not. Zero on every outcome the budget did not decide.
    owner_tokens: int = 0
    #: The same total across every owner. It is the *only* field here that
    #: describes activity beyond the caller, and the API never puts it in a
    #: response — a caller learning the deployment's load learns about other
    #: callers. It goes to the operator's log.
    global_tokens: int = 0
    #: Whether the admitted job waits in the queue for a free place in the
    #: install limit (ADR 0142). It describes no other caller: the page and
    #: ``/v1`` give only the job's own status, ``queued``. ``False`` on each
    #: outcome but ``admitted``.
    waits: bool = False
    #: The running-job limit and the owner's token bound that the admission
    #: applied: the account's Limit Override, else the install value. Zero on
    #: each outcome that :func:`check_bounds` did not decide.
    ceiling: int = 0
    max_owner_tokens: int = 0


# Why a :meth:`JobStore.delete` changed nothing. ``absent`` says the job is
# missing or another owner's. ``in_flight`` says the job has not
# :func:`ended`. ``child`` says a job that resumes or amends it holds a slot
# (ADR 0107). ``changed`` says its last update is not before
# ``updated_before``.
DeleteRefusalReason = Literal["absent", "in_flight", "child", "changed"]


@dataclass(frozen=True)
class DeleteRefusal:
    """What :meth:`JobStore.delete` answers where it changed nothing.

    ``child_id`` names the child that keeps the job, and only the reason
    ``child`` carries one.
    """

    reason: DeleteRefusalReason
    child_id: str | None = None

    def __post_init__(self) -> None:
        if (self.reason == "child") != (self.child_id is not None):
            raise ValueError("only the reason child names a child_id")


class JobStore(Protocol):
    """Persistence seam for job records; the real backend is a deferred decision.

    :meth:`reserve` is the seam the per-caller concurrency ceiling is enforced
    through, and it lives here rather than in process state on purpose: a counter
    beside the API would be per-instance no matter what backend a deployment
    configured, so behind two instances the effective ceiling would silently be
    double the configured number and would reset on every deploy — precisely the
    defect :func:`~katra.store_backends.build_store` fails closed over. Asked of the store instead, the
    ceiling is exactly as shared as the deployment's storage is, and a shared
    backend makes it a shared ceiling with no change at the call site.

    **Counting and creating is one operation, not two.** The protocol exposes no
    unconditional create and no bare count, because a caller holding both writes
    the check-then-act race by hand: two submissions that each read the count
    before either inserts both pass a ceiling of one. Handing a backend a single
    method makes the atomicity requirement a signature rather than a paragraph an
    implementer can miss.

    **Every bound admission enforces is enforced by that one call.** The
    concurrency ceiling, the per-owner rate, the per-owner token budget and
    the deployment's global token budget all read state the insert then changes,
    so splitting any of them out would put the race back — one bound at a time.

    **No call creates an owner.** The record's owner is an Account that
    exists before its first job (#2428), and every read by an owner ID that
    owns nothing answers as for a missing job.

    **The app calls :meth:`startup_check` before the restart scan.** A store
    checks there what it needs to serve, such as its schema revision and its
    object store, and raises where it cannot serve, so the app stops before
    it takes a request.

    **The app calls :meth:`close` when it stops.** A store closes the
    connections of its database there. Its object store stays open. A closed
    store stays usable: its next call opens the connections that it needs.
    """

    #: Whether the store keeps its jobs through a restart. Each store states
    #: it, and the protocol gives no default, so a new store cannot read as
    #: durable because it said nothing.
    durable: bool

    async def startup_check(self) -> None: ...

    async def close(self) -> None: ...

    async def reserve(
        self,
        record: JobRecord,
        *,
        ceiling: int,
        budget: BudgetPolicy,
        places: int,
    ) -> Admission:
        """Check every bound of :func:`check_bounds` and insert ``record``, as
        one step. ``places`` is the install limit on running jobs. An admitted
        job with a free place gets ``started_at``; one with none waits
        ``queued`` (ADR 0142)."""
        ...

    async def get(self, job_id: str) -> JobRecord | None: ...

    async def owned(self, job_id: str, owner_id: str) -> Envelope | None:
        """The record ``owner_id`` owns, as an envelope, or ``None``.

        An envelope leaves out each part that the schema version covers, as
        :func:`envelope_parts` names them. So an envelope reads a record of any
        version, and a route reads those parts after :func:`readable`
        accepts the record. Where the envelope does not parse, the store
        returns an :class:`UnreadableRecord`.
        """
        ...

    async def sources(self, job_id: str, owner_id: str) -> list[Source] | None: ...

    async def controls(self, job_id: str, owner_id: str) -> list[CopiedControl] | None:
        """The owned job's copy of its Controls, empty where it names none, or
        ``None`` where the owner holds no such job."""
        ...

    async def report_json(
        self, job_id: str, owner_id: str
    ) -> dict[str, Any] | None: ...

    async def report(self, job_id: str, owner_id: str) -> Report | None: ...

    async def checkpoint(self, job_id: str, owner_id: str) -> Checkpoint | None: ...

    async def resumption(self, job_id: str, owner_id: str) -> Resumption | None: ...

    async def resumed_by(self, job_id: str, owner_id: str) -> str | None: ...

    async def events_after(
        self, job_id: str, seen: int
    ) -> tuple[JobStatus, list[JobEvent]] | None: ...

    async def save(self, record: JobRecord) -> None:
        """Write ``record`` over the job it names.

        A report is written once, and a save never clears or replaces it. A
        save only appends events, and never writes an envelope. A save keeps
        the stored title and the stored continue refusal. :func:`check_save`
        raises :class:`ValueError` where a save breaks one of these rules, and
        the store writes nothing. A save that changes the status raises
        :class:`StatusMoved` where the move is no edge of the lifecycle
        (:func:`check_status_save`, ADR 0154), so a job that a later start
        failed never ends or settles again. The write
        requires the status that the save read, so a save raises
        :class:`StatusMoved` also where a start or another writer moved the
        job between the read and the write.
        """
        ...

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
    ) -> bool: ...

    async def save_corrections(
        self,
        job_id: str,
        owner_id: str,
        corrections: Sequence[FactAnswer],
        revision: int,
    ) -> bool: ...

    async def save_draft(
        self,
        job_id: str,
        owner_id: str,
        draft: SentAnswers,
        revision: int,
    ) -> bool: ...

    async def set_title(self, job_id: str, owner_id: str, title: str | None) -> bool:
        """Write the workspace title of the owned job (ADR 0106).

        False where the job is missing or another owner's, and nothing
        changes. The revision and ``updated_at`` stay as they are, so a
        rename makes no saved answer stale.
        """
        ...

    async def set_continue_refusal(
        self, job_id: str, owner_id: str, refusal: str
    ) -> bool:
        """Keep why the service's continue of the owned job was refused
        (ADR 0125). False where the job is missing or another owner's, and
        nothing changes. The revision and ``updated_at`` stay as they are."""
        ...

    async def owned_jobs(self, owner_id: str) -> list[Envelope]:
        """Every job of the owner, as envelopes, oldest first. A job whose
        envelope does not parse is an :class:`UnreadableRecord`, so no row
        stops the list."""
        ...

    async def delete(
        self, job_id: str, owner_id: str, *, updated_before: datetime | None = None
    ) -> int | DeleteRefusal:
        """Delete the owned job's content and keep its usage row (ADR 0066).

        The number of objects the delete removed, or a :class:`DeleteRefusal`
        where nothing changed: the job is missing, another owner's, or not
        :func:`ended`, or a job that resumes or amends it holds a slot
        (ADR 0107). The delete checks the child under the lock that admission
        takes on the parent, so a delete and the admission of a child never
        both land. Where ``updated_before`` is set, a job whose last update is
        not before it is refused too. The store checks it in the step that
        deletes, so a job that changed after the retention sweep listed it
        stays.
        """
        ...

    async def expired(self, before: datetime) -> list[tuple[str, str]]:
        """The ID and the owner ID of each job that has :func:`ended` and was
        last updated before ``before``, oldest update first. The retention
        sweep deletes these (#1530)."""
        ...

    async def sweep_orphans(self, before: datetime, stop: asyncio.Event) -> int:
        """Delete each object last written before ``before`` that no job row
        names, and return how many the store removed (ADR 0065).

        A row names an object of its own job only: the sources always, and
        the report only where the row holds the report's digest. A usage row
        names no object. The sweep never deletes an object that a row names,
        and never a key that the service does not write. The sweep reads
        ``stop`` before each delete, and ends when it is set.
        """
        ...

    async def fail_running(self, surface: Surface) -> list[str]:
        """Fail each running job, and each queued job that names no app,
        oldest first, and return the IDs. Each other queued job stays
        queued. A queued job of the app ``surface`` gives up the place that it
        holds, because no task of that app runs it, and a queued job of the
        other app keeps its place. A job that another writer moves
        after the read stays as that writer stored it (ADR 0154)."""
        ...

    async def claim(
        self, places: int, surface: Surface, *, pass_over: str | None
    ) -> Claimed | Yielded | None:
        """Give a free place in the install limit ``places`` to the oldest
        waiting job of both apps where the app ``surface`` submitted it.
        Where the oldest waiting job is of the other app, give
        :class:`Yielded` with its ID and start nothing, so that app starts it
        at its next claim. Where that job is ``pass_over``, give the place to
        the oldest waiting job of the app ``surface`` instead: the caller
        waited long enough for the other app (ADR 0153). Give ``None`` where
        no place is free or no job of this app waits. The places are for the
        whole install, and each app claims only its own jobs, because only
        that app can continue them. A store with accounts locks the
        ``install`` row first and skips each job of a disabled account (ADR
        0143)."""
        ...

    async def give_back(self, job_id: str) -> None:
        """Take back the place of the job ``job_id`` while it is still
        ``queued``, so a later claim gives the place again. A claim calls it
        where the start of the claimed job raises."""
        ...

    async def queued(self) -> list[tuple[str, str]]:
        """The ID and the owner of each queued job, oldest first."""
        ...

    async def fail_queued(self, job_id: str, error: str) -> bool:
        """Fail the queued job ``job_id`` with ``error``, and give whether it
        failed. A job of any schema version fails, and a job that is no
        longer queued stays as it is (ADR 0154)."""
        ...


class WorkStore(JobStore, Protocol):
    """A :class:`JobStore` that also keeps each owner's Owner Files and
    Controls: the store of both apps. Only the ``sql`` store is one, because
    the owner of each file and Control is an Account (#2428).
    """

    #: The account tables of the store, which hold each account's Limit
    #: Override (ADR 0142).
    accounts: AccountStore

    async def add_file(
        self,
        file: OwnerFile,
        text: str,
        *,
        limit: int,
    ) -> FileAdmission:
        """Keep the Owner File ``file`` and its ``text`` (ADR 0118).

        **Counting and adding is one step**, as admission is, so two uploads
        cannot both pass ``limit``. The count comes first: an owner who holds
        ``limit`` files gets ``over_limit``. A name that the owner already
        uses gets ``name_in_use``. ``file.sha256`` must be the digest of
        ``text``, or the call raises and keeps nothing.
        """
        ...

    async def owned_files(self, owner_id: str) -> list[OwnerFile]:
        """Every Owner File of the owner, the newest first."""
        ...

    async def file_text(
        self, file_id: str, owner_id: str
    ) -> tuple[OwnerFile, str] | None:
        """The owned Owner File and its text, or ``None``.

        ``None`` too where the file is another owner's, so an ID tells
        nothing about another owner. A text whose digest does not match its
        row raises.
        """
        ...

    async def delete_file(self, file_id: str, owner_id: str) -> bool:
        """Delete the owned Owner File and its text, and keep nothing.

        False where the owner holds no such file. A job that used the file
        keeps its own copy, so a delete changes no job.
        """
        ...

    async def add_control(
        self,
        control: Control,
        texts: Mapping[str, str],
        *,
        limits: ControlLimits,
    ) -> ControlAdmission | EvidenceRefusal:
        """Keep the Control ``control`` and the text of each evidence file it
        lists, by evidence ID (ADR 0127).

        The evidence passes :func:`~katra.controls.control_refusal`
        before the store writes anything. **Counting and adding is one step**,
        as in :meth:`add_file`: an owner who holds ``limits.max_controls``
        Controls gets ``over_limit``, a scope whose alias names another
        Control's scope gets ``alias_in_use``
        (:func:`~katra.controls.names_another_scope`), and a name
        that the owner already uses gets ``name_in_use``. A text that does not
        fit the evidence list raises (:func:`~katra.controls.check_texts`) and
        keeps nothing, and
        so does a Control ID that the store holds, whoever its owner is.
        """
        ...

    async def list_controls(self, owner_id: str) -> list[Control]:
        """Every Control of the owner, the latest save first."""
        ...

    async def get_control(self, control_id: str, owner_id: str) -> Control | None:
        """The owned Control, or ``None``, also where the Control is another
        owner's, so an ID tells nothing about another owner."""
        ...

    async def replace_control(
        self,
        control: Control,
        texts: Mapping[str, str],
        *,
        limits: ControlLimits,
        expected_updated_at: datetime,
    ) -> ControlReplacement | EvidenceRefusal:
        """Replace the owner's Control of ``control``'s ID in place, and keep no
        earlier version.

        ``texts`` holds the text of each evidence file that the store does not
        hold yet. The checks are those of :meth:`add_control` but the count,
        and a Control that the owner does not hold is ``absent``.
        ``expected_updated_at`` is the ``updated_at`` of the Control the
        caller read: where a save changed it since, the replace is ``stale``
        and changes nothing, so of two edits that read one version only the
        first lands. The store
        removes each evidence file that the new document no longer lists.
        """
        ...

    async def delete_control(self, control_id: str, owner_id: str) -> bool:
        """Delete the owned Control and each evidence file, and keep nothing.

        False where the owner holds no such Control. A job that applied the
        Control keeps its own copy, so a delete changes no job.
        """
        ...

    async def read_evidence(
        self, control_id: str, evidence_id: str, owner_id: str
    ) -> str | None:
        """The text of one evidence file of the owned Control, or ``None``
        where the owner holds no such Control or the Control lists no such
        file. A text whose digest does not match the document raises.
        """
        ...

    async def delete_account(
        self, owner_id: str, *, typed_jobs: int, actor: Actor, rp_id: str
    ) -> AccountDeletion | AccountRefusal:
        """Delete the account ``owner_id`` and its work (ADRs 0143, 0154).

        ``typed_jobs`` is the typed job count: the delete refuses ``job-count``
        where it is not the account's job count, and ``jobs-in-flight`` while
        a job of the account runs or is queued. Each deleted job keeps its
        usage row (ADR 0066). The guard of ADR 0143 refuses
        ``no-administrator``. Nothing changes on a refusal.
        """
        ...


def stored_report(report: Report) -> bytes:
    """The report as a store holds it: its JSON, as UTF-8."""
    return report.model_dump_json().encode()


def object_digest(data: bytes) -> str:
    """The SHA-256 digest of an object's stored bytes. **The one digest rule**
    of a stored object: a store writes it and checks a read against it."""
    return hashlib.sha256(data).hexdigest()


def report_digest(report: Report) -> str:
    """The digest of the report's stored JSON."""
    return object_digest(stored_report(report))


def check_status_save(record: JobRecord, stored: str) -> None:
    """Raise :class:`StatusMoved` where a save of ``record`` over the stored
    status ``stored`` is no edge of the lifecycle (ADR 0154).

    A save keeps the status or moves it along :data:`_LEGAL_TRANSITIONS`. So
    an end state needs ``running``, except ``queued -> failed`` for a job that
    never started, and a job that a later start failed stays failed. A
    stored status that the table does not list refuses each save.
    """
    if stored not in _LEGAL_TRANSITIONS:
        raise StatusMoved(record.id, stored)
    edges = _LEGAL_TRANSITIONS[cast(JobStatus, stored)]
    if record.status != stored and record.status not in edges:
        raise StatusMoved(record.id, stored)


def check_save(
    record: JobRecord, report_sha256: str | None, events: Sequence[JobEvent]
) -> None:
    """Raise :class:`ValueError` where saving ``record`` breaks the contract of
    :meth:`JobStore.save`.

    ``report_sha256`` is the digest of the report the store holds, or ``None``
    where it holds no report, and ``events`` is the events it holds. An
    envelope leaves out parts that the job holds, so a save of one raises.
    """
    if record.sources is None:
        raise ValueError(f"job {record.id} is an envelope, which a save never writes")
    if report_sha256 is not None and (
        record.report is None or report_digest(record.report) != report_sha256
    ):
        raise ValueError(f"job {record.id} holds a report, written once")
    if record.events[: len(events)] != list(events):
        raise ValueError(f"job {record.id} holds events, appended to only")


@dataclass(frozen=True)
class UsageRow:
    """What admission still reads of a deleted job (ADR 0066).

    A delete removes a job's content and keeps this row, so an owner cannot
    delete jobs to reset the rate limit, the token budgets or the rule that a
    job takes one follow-up. No read serves it, and the job reads as missing.
    """

    job_id: str
    owner_id: str
    created_at: datetime
    reserved_tokens: int
    measured_tokens: int | None
    status: JobStatus
    parent_id: str | None


def _parent_id(row: JobRecord | UsageRow) -> str | None:
    return parent_of(row) if isinstance(row, JobRecord) else row.parent_id


def holds_a_slot(job: Envelope | UsageRow) -> bool:
    """Whether ``job`` holds one of its owner's in-flight slots: it has not
    :func:`ended`. A usage row holds none, because a store deletes only a job
    that has ended. A store also keeps a job whose child holds a slot
    (ADR 0107)."""
    return not isinstance(job, UsageRow) and not ended(job)


def holds_a_place(job: Envelope) -> bool:
    """Whether ``job`` holds a place in the install limit on running jobs: it
    has not :func:`ended`, and a place went to it at its admission or at a
    claim (ADR 0142). A queued job that waits holds none. The ``sql`` store
    counts the same rule in SQL, and the store contract tests hold the two
    together."""
    return isinstance(job, JobRecord) and not ended(job) and job.started_at is not None


def locks_its_parent(child: Envelope | UsageRow) -> bool:
    """True where the resumed job ``child`` locks its parent: the parent takes
    no answers.

    **The one reader of "does a resumed job lock its parent".** A child locks
    its parent while it has not :func:`ended`, and after it ended in a status
    that read its answers into a report. An unreadable child has ended, so its
    stored status locks only where it is terminal, and a usage row keeps the
    stored status of the job it held (ADR 0095). Each job store asks it.
    """
    if holds_a_slot(child):
        return True
    status = child.status
    return status in TERMINAL_STATUSES and status not in NON_LOCKING_STATUSES


def check_bounds(
    record: JobRecord,
    held: Iterable[Envelope | UsageRow],
    *,
    ceiling: int,
    budget: BudgetPolicy,
    places: int,
    running: int,
    waiting: int,
) -> Admission:
    """Check ``record`` against the four admission bounds, over the jobs ``held``,
    then against the install limit.

    **The one reader of the bounds.** Each store calls it inside its own
    atomic step, after it settles the duplicate and the
    parent, and inserts the record only where this admits it. ``held`` is
    every job the store counts: its records and its usage rows. A store can
    leave out a terminal job that started before the window, because no bound
    counts it. It passes each job of the record's owner that its stored
    status leaves in flight as an envelope, so :func:`ended` reads it, and it
    can pass every other job as a usage row.

    **The bounds run cheapest-first, and the order is the answer a caller
    gets.** A submission over several of them hears about the concurrency
    ceiling before the rate, and the rate before either budget, because that
    is the order in which they clear: a job of theirs finishing, then the
    window rolling, then the window rolling further. Telling a caller about
    the bound that clears soonest is the one that helps them.

    **The install limit queues and never refuses** (ADR 0142). ``places`` is
    the install limit on running jobs, ``running`` is how many jobs of every
    owner and of both apps hold a place now, and ``waiting`` is how many
    queued jobs of both apps a claim can still give a place. A job that passes
    the four bounds is admitted with ``waits`` while the running jobs and the
    waiting jobs of both apps fill every place. The store keeps the job
    ``queued`` until a claim of its app gives it a place. A claim gives a free
    place to the oldest waiting job of both apps, so the jobs start in the
    order of submission across both apps. Where the other app does not start
    that job in :data:`~katra.job_answers.YIELD_SECONDS`, a claim of this app
    passes over it for :data:`~katra.job_answers.YIELD_SECONDS`
    (:class:`~katra.job_answers.ClaimYield`).
    """
    since = budget.window_start()
    held = list(held)
    mine = [job for job in held if job.owner_id == record.owner_id]
    applied = partial(
        Admission, ceiling=ceiling, max_owner_tokens=budget.max_tokens_per_window
    )

    active = sum(1 for job in mine if holds_a_slot(job))
    if active >= ceiling:
        return applied(outcome="at_ceiling", active=active)

    started = sum(1 for job in mine if job.created_at >= since)
    if started >= budget.max_jobs_per_window:
        return applied(outcome="over_rate", active=active)

    owner_tokens = spent_tokens(
        (job.reserved_tokens, job.measured_tokens)
        for job in mine
        if job.created_at >= since
    )
    if owner_tokens + record.reserved_tokens > budget.max_tokens_per_window:
        return applied(
            outcome="over_owner_budget", active=active, owner_tokens=owner_tokens
        )

    global_tokens = spent_tokens(
        (job.reserved_tokens, job.measured_tokens)
        for job in held
        if job.created_at >= since
    )
    outcome: AdmissionOutcome = "admitted"
    if global_tokens + record.reserved_tokens > budget.global_max_tokens_per_window:
        outcome = "over_global_budget"
    return applied(
        outcome=outcome,
        active=active,
        owner_tokens=owner_tokens,
        global_tokens=global_tokens,
        waits=outcome == "admitted" and running + waiting >= places,
    )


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

    async def startup_check(self) -> None:
        """Nothing to check: this store needs no schema and no object store."""

    async def close(self) -> None:
        """Nothing to release: this store holds no connection."""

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
            if self._resumed_by(parent) is not None:
                return Admission(outcome="resumed_already", active=0)
            if parent_record.revision != record.parent_revision:
                return Admission(outcome="parent_stale", active=0)

        records = self._records.values()
        admission = check_bounds(
            record,
            self._rows(),
            ceiling=ceiling,
            budget=budget,
            places=places,
            running=sum(1 for held in records if holds_a_place(held)),
            waiting=sum(1 for held in records if _waits(held)),
        )
        if admission.outcome == "admitted":
            if parent is not None:
                self._records[parent].continue_refusal = None
            started_at = None if admission.waits else datetime.now(UTC)
            self._records[record.id] = record.model_copy(
                deep=True, update={"started_at": started_at}
            )
        return admission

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
        check_save(record, digest, held.events)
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

    async def owned_jobs(self, owner_id: str) -> list[Envelope]:
        """Every job of the owner, as envelopes, oldest first.

        A deleted job is not listed: its usage row is admission's to read.
        This store holds each record as it parsed it, so it holds no
        :class:`UnreadableRecord`.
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
        """Fail each running job with :data:`RESTART_FAILURE_MESSAGE`.

        The restart scan (#1529, ADR 0154). A running job at startup has no
        run left to finish it. Each failed job keeps its full charge and gets
        a status event, as :meth:`JobRecord.transition` settles it. A queued
        job waits for its start, and a terminal job, which includes one in
        ``awaiting-answers``, stays as it is. A queued job that names no app
        fails with :data:`NEVER_STARTED_MESSAGE`. Returns the IDs of the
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
            error = RESTART_ERRORS[record.status]
            record.transition("failed")
            record.error = error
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
        """:meth:`JobStore.claim`. This store keeps no account."""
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
        """:meth:`JobStore.give_back`."""
        record = self._records.get(job_id)
        if record is not None and record.status == "queued":
            record.started_at = None

    async def fail_queued(self, job_id: str, error: str) -> bool:
        record = self._records.get(job_id)
        if record is None or record.status != "queued":
            return False
        record.transition("failed")
        record.error = error
        return True


@dataclass(frozen=True)
class StreamClose:
    """The end of an event stream that its check decides, with the last frame
    it sends, or ``None`` where it sends none."""

    last_frame: str | None


#: How long an event stream waits before it asks the store for new events.
POLL_SECONDS = 0.2


async def event_frames(
    store: JobStore,
    job_id: str,
    seen: int = 0,
    *,
    gone: Callable[[], Awaitable[bool]] | None = None,
    frame: Callable[[JobEvent], str | None] = JobEvent.sse_frame,
    check: Callable[[], Awaitable[StreamClose | None]],
) -> AsyncIterator[str]:
    """The job's events past ``seen``, as server-sent frames, as the store
    records them. ``frame`` writes the frame of one event, or gives ``None``
    for an event that gets no frame.

    **The one reader of "when does a job's stream end".** It ends when the job
    reaches a terminal status, when the store holds no such job, when the
    store cannot read the job (ADR 0095), when ``gone`` says the client
    left, or when ``check`` refuses. A job that emits nothing sends nothing,
    so a send to a client that left never fails: ``gone`` is how such a
    stream ends and gives its slot back.

    ``check`` runs before each batch of events (ADR 0149). It gives ``None``
    to go on, or the :class:`StreamClose` that ends the stream.
    """
    while True:
        if (close := await check()) is not None:
            if close.last_frame is not None:
                yield close.last_frame
            return
        try:
            progress = await store.events_after(job_id, seen)
        except UnreadableSchema:
            return
        if progress is None:
            return
        status, events = progress
        for event in events:
            seen = event.seq
            if (written := frame(event)) is not None:
                yield written
        if status in TERMINAL_STATUSES or (gone is not None and await gone()):
            return
        await asyncio.sleep(POLL_SECONDS)


@dataclass(frozen=True)
class PipelineCompleted:
    """The pipeline produced a report, and the runner certified it.

    ``certification`` is ``None`` only where no gate was configured — the
    offline stand-ins, which have no manifest to certify against.
    """

    report: Report
    certification: CertifyResult | None = None


@dataclass(frozen=True)
class PipelineRejected:
    """The input failed the validity gate after the repair pass.

    ``nodes`` is what the graph ran before it rejected. A rejected job builds no
    report, so the measurement the report would have carried is here instead —
    extraction and repair were paid for whether or not their output validated,
    and a rejection that settled to zero would hand a caller those calls free.
    """

    issues: list[ValidationIssue]
    nodes: list[NodeRun] = field(default_factory=list)


@dataclass(frozen=True)
class PipelineAwaiting:
    """The run stopped after its assertion pass to ask a person.

    ``checkpoint`` is what the answers resume from. ``nodes`` is what the run
    spent, for the reason :class:`PipelineRejected` carries it: no report exists
    to carry the measurement, and a pause that settled to zero would hand a
    caller the extraction and the assertion pass free.
    """

    checkpoint: Checkpoint
    nodes: list[NodeRun] = field(default_factory=list)
    #: The verdict over the head's nodes; ``None`` where no gate is configured.
    certification: CertifyResult | None = None


PipelineOutcome = PipelineCompleted | PipelineRejected | PipelineAwaiting

# Called after each pipeline node completes, with the node's name.
NodeCallback = Callable[[str], Awaitable[None]]


class PipelineRunner(Protocol):
    """Execution seam for the ADK analysis graph."""

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome: ...


class StubPipelineRunner:
    """Stand-in runner: walks a few named nodes, returns an empty valid report.

    It answers the job's selection with one empty block per framework, because
    the envelope refuses a report whose blocks are not the job's frameworks in
    order — and that check is exactly the contract this stand-in exists to
    exercise. Each block is the package's own block type, because the envelope
    reads each block back as that type: a neutral block would be a report that
    a store which parses its reports again refuses. The block holds no claim,
    so it still asserts nothing about the system.

    The node names are the shared half of the topology only. A stub that spelled
    per-framework node names would be inventing graph structure it never built.
    """

    nodes: tuple[str, ...] = ("extract", "validate", "prepare", "assemble")

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        for node in self.nodes:
            await on_node(node)
        return PipelineCompleted(report=self._stub_report(job))

    def _stub_report(self, job: JobRecord) -> Report:
        model = SystemModel(
            processes=[
                Process(
                    id="process:stub-system",
                    name="Stub System",
                    technology="unknown",
                    trust_zone="boundary:system",
                    exposure="unknown",
                    interface_kind="non-web",
                )
            ],
            trust_boundaries=[
                TrustBoundary(id="boundary:system", name="System", kind="other")
            ],
        )
        return Report(
            job=Job(
                id=job.id,
                created_at=job.created_at,
                completed_at=datetime.now(UTC),
                frameworks=list(job.whole_frameworks()),
            ),
            # Built through the same constructor the real runner uses: two
            # independent digest computations is how a fixture comes to carry
            # an InputRef production would never produce.
            input=InputRef.of(
                system_name=job.system_name or "Stub System",
                sources=job.whole_sources(),
            ),
            nodes=[NodeRun(node=node, duration_ms=0) for node in self.nodes],
            system_model=model,
            boundary_crossings=model.boundary_crossings(),
            elements_analyzed=len(model.elements()),
            analyses=[
                self._stub_block(selection) for selection in job.whole_frameworks()
            ],
        )

    def _stub_block(self, selection: FrameworkSelection) -> FrameworkAnalysis:
        # The version comes from the registered package rather than from a
        # literal: this stand-in runs in the build it is stubbing, and a report
        # carrying a version no package here declares is a fixture nothing could
        # be checked against.
        from katra.frameworks import (
            option_fields,
            package_for,
            schemas_for,
        )

        package = package_for(selection.name)
        block = schemas_for(selection.name).block
        return block(
            framework=selection.name,
            framework_version=package.version,
            disclaimer=(
                f"Stub run: no {selection.name} analysis was performed and this"
                " block asserts nothing about the system."
            ),
            # The scope the pipeline states for a run that raised no claim.
            scope=block.scope_entries(
                lanes=package.lanes, claims=(), options=selection.options
            ),
            # A stub runs no fan-in, so no quote check ran.
            quotes_checked=False,
            summary=block.summarize([], []),
            **option_fields(block, selection.options),
        )


#: How long one store call that starts or ends a run may take. A call that
#: hangs past it counts as a failed call, so a finished run always ends its
#: job. The calls of a run between those two run under the job deadline.
STORE_TIMEOUT_SECONDS = 60.0

_LEFT_TO_THE_RESTART_SCAN = "job %s stays as stored until the restart scan fails it"


async def _store_outcome(store: JobStore, record: JobRecord) -> bool:
    """Save ``record``, or fail the stored job where the save fails. True
    where ``record`` was saved.

    The fallback reads the job as stored, gives it the node runs that
    ``record`` measured, and fails it. So the job keeps its full charge, and
    its event log gains one status event. It never changes ``record``, which
    can hold a completed transition and its event. Where the store refuses
    the fallback too, the job stays as stored, and the restart scan fails it.
    Neither path runs the runner again.
    """
    try:
        async with asyncio.timeout(STORE_TIMEOUT_SECONDS):
            await store.save(record)
    except StatusMoved as moved:
        logger.warning(
            "job %s did not store its %s record: %s; nothing written",
            record.id,
            record.status,
            moved,
        )
        return False
    except Exception:
        logger.exception(
            "job %s could not store its %s record", record.id, record.status
        )
    else:
        return True
    try:
        async with asyncio.timeout(STORE_TIMEOUT_SECONDS):
            stored = await store.get(record.id)
            if stored is not None and stored.status not in TERMINAL_STATUSES:
                stored.unreported_nodes = (
                    record.report.nodes
                    if record.report is not None
                    else record.unreported_nodes
                )
                stored.transition("failed")
                stored.error = record.error or GENERIC_FAILURE_MESSAGE
                await store.save(stored)
    except Exception:
        logger.exception(_LEFT_TO_THE_RESTART_SCAN, record.id)
    return False


class StopSignal:
    """A person's request to stop one job's run, which :func:`execute_job` reads.

    A request ends the run's deadline scope at once, so a stop takes the path
    of the deadline: the graph is cancelled, and the job stores no report
    and keeps its reservation. A request that comes after the run returned
    changes nothing, and the job ends as its run did (ADR 0109).
    """

    def __init__(self) -> None:
        self.requested = False
        self._scope: asyncio.Timeout | None = None

    def request(self) -> None:
        """Stop the run now, or at its start where it has not started."""
        self.requested = True
        self._expire()

    def bind(self, scope: asyncio.Timeout | None) -> None:
        """Make ``scope`` the deadline scope that a request ends, or none."""
        self._scope = scope
        if self.requested:
            self._expire()

    def _expire(self) -> None:
        scope = self._scope
        if scope is not None and not scope.expired():
            scope.reschedule(asyncio.get_running_loop().time())


async def execute_job(
    store: JobStore,
    runner: PipelineRunner,
    job_id: str,
    *,
    deadline_seconds: float,
    stop: StopSignal | None = None,
) -> None:
    """Drive one queued job through the runner to a terminal state, under a deadline.

    Runner exceptions become a ``failed`` job carrying only the generic
    message — the exception itself is logged, never stored or surfaced.

    The deadline starts at the job's ``started_at``, when it took its place
    in the install limit (ADR 0142). A job that holds no place does not run:
    it stays ``queued`` for a claim.

    ``deadline_seconds`` bounds the whole run rather than any one call, which is
    the only place the bound can hold: the per-request timeout is multiplied by
    the retry count, and again by the number of LLM stages on the graph's
    longest path, so without it a job's tail is a product of numbers nobody
    chose. It is a required keyword rather than a defaulted one — a default here
    would be a deployment inheriting a deadline it never picked, which is what
    ``job_deadline_ms`` in ``config/resilience.toml`` exists to prevent.

    Expiry cancels the graph, so the in-flight provider calls are dropped rather
    than left to finish into a job nobody is waiting on. What the run had
    already completed is logged by node name: a deadline that keeps firing at
    the same node is the evidence that sizes ``timeout_ms``, and it is not
    recoverable from the record, whose event log the caller can see but the
    operator's alert cannot.

    A partial run is never a partial report. The deadline path stores no
    ``report`` at all — every lane of every framework the job selected is what
    makes the output that method's answer, and one that stopped halfway is a
    different method rather than a shorter answer. The envelope enforces the
    same rule from the other side: a block missing from ``analyses`` is refused
    rather than served as a report the caller has to notice is short.

    A request on ``stop`` ends the run on the same path, and the job ends
    ``stopped``. A caller with no stop control passes none.

    Each save that starts or ends the run goes through :func:`_store_outcome`,
    so a store failure there fails the job and never leaves it ``running``
    after its worker stops.
    """
    stop = StopSignal() if stop is None else stop
    try:
        async with asyncio.timeout(STORE_TIMEOUT_SECONDS):
            record = await store.get(job_id)
    except Exception:
        logger.exception(_LEFT_TO_THE_RESTART_SCAN, job_id)
        return
    if record is None:
        logger.error("job %s vanished before execution", job_id)
        return
    started = record.started_at
    if started is None:
        logger.error("job %s holds no place, so it waits for a claim", job_id)
        return

    record.transition("running")
    if not await _store_outcome(store, record):
        return

    async def on_node(node: str) -> None:
        record.record_node(node)
        await store.save(record)

    # The deadline starts when the job took its place, so a wait in the queue
    # takes none of it (ADR 0142).
    left = deadline_seconds - (datetime.now(UTC) - started).total_seconds()
    try:
        async with asyncio.timeout(left) as scope:
            stop.bind(scope)
            try:
                outcome = await runner.run(record, on_node)
            finally:
                stop.bind(None)
    except TimeoutError:
        elapsed = (datetime.now(UTC) - started).total_seconds()
        completed = completed_nodes(record.events)
        if stop.requested:
            logger.info(
                "job %s stopped by its owner after %.1fs; nodes completed: %s",
                job_id,
                elapsed,
                completed or "none",
            )
            record.transition("stopped")
            await _store_outcome(store, record)
            return
        logger.error(
            "job %s exceeded the %.0fs deadline after %.1fs; nodes completed: %s",
            job_id,
            deadline_seconds,
            elapsed,
            completed or "none",
        )
        record.transition("failed")
        record.error = DEADLINE_FAILURE_MESSAGE
        await _store_outcome(store, record)
        return
    except Exception as error:
        logger.exception("job %s failed in the pipeline", job_id)
        # The node runs first, for the settling reason below.
        if isinstance(error, GraphFailed):
            record.unreported_nodes = list(error.node_runs)
        record.transition("failed")
        record.error = GENERIC_FAILURE_MESSAGE
        await _store_outcome(store, record)
        return

    try:
        _attach(record, outcome)
    except ValidationError:
        # The record checks what it is given: a report that does not answer
        # the job's selection, or does not match its own model, is refused.
        # That is this service's defect and never the caller's. The job ends
        # ``failed`` rather than staying ``running``, so it frees its slot and
        # its stream ends; the refusal goes to the log, never to the record.
        logger.exception("job %s refused its outcome from the runner", job_id)
        record.transition("failed")
        record.error = GENERIC_FAILURE_MESSAGE
    await _store_outcome(store, record)


def _attach(record: JobRecord, outcome: PipelineOutcome) -> None:
    """Attach a run's outcome to its record and move it to the terminal status."""
    if isinstance(outcome, PipelineCompleted):
        # The report first, then the transition: settling reads the report, and
        # a transition that ran before it was attached would settle to zero and
        # give a caller a completed job for free.
        record.report = outcome.report
        record.certification = outcome.certification
        record.transition("completed")
        # One line per job, because the job store keeps no history to read
        # these figures from later. Counts only: no source text, no claim.
        use = assertion_use(outcome.report)
        if use is not None:
            logger.info(
                "job %s assertion use: %s", record.id, json.dumps(use.to_json())
            )
    elif isinstance(outcome, PipelineAwaiting):
        # The node runs first, for the settling reason below.
        record.checkpoint = outcome.checkpoint
        record.certification = outcome.certification
        record.unreported_nodes = outcome.nodes
        record.transition("awaiting-answers")
    else:
        # The node runs first, for the reason the report goes first above:
        # settling reads them, and a transition that ran before they were
        # attached would settle a rejection to zero and give a caller the
        # extraction and repair it paid for free.
        record.unreported_nodes = outcome.nodes
        record.transition("rejected")
        record.validation_issues = outcome.issues
