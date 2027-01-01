"""The `/v1` job API: the only production surface the front-end calls.

* ``POST /v1/jobs`` — submit an ordered list of sources, bounded in UTF-8 bytes
  and in count by this deployment's config, together with the frameworks to
  analyse them under. The framework list is required and non-empty, is drawn
  from what this install carries, and has no default on any path. The route
  returns a job handle. An owner may hold only ``max_active_jobs`` jobs in
  flight at once. The service refuses a submission past that with a 429 rather
  than queueing it, because a queued job still holds the caller's place in the
  provider quota, and a refusal is the only answer that sheds the load (OWASP
  LLM10).
* ``GET /v1/jobs/{id}`` — the canonical poll: status, per-node progress,
  timestamps and error info. Never the report.
* ``GET /v1/jobs/{id}/events`` — the same progression as SSE, resumable through
  ``Last-Event-ID``.
* ``GET /v1/jobs/{id}/report`` — the full report once the job completes, and a
  409 before that.
* ``GET /healthz`` — unauthenticated, for Cloud Run probes.

Every error body is RFC 9457 ``application/problem+json``. Every `/v1` route
requires a bearer value: an API Key of a Machine Account (ADR 0151), or a
verified token whose source and ``sub`` name a **Principal** of a Machine
Account. That Machine Account's owner ID owns each job (ADR 0146).
Job reads are owner-only, and return 404 rather than 403 for a non-owner, so
nobody can enumerate job IDs. A valid token with no Machine Account gets 403,
and the service creates no Principal and no Account.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import Counter
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING, Annotated, Any, Literal, TypeVar
from uuid import uuid4

import anyio.to_thread
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Receive, Scope, Send

from katra.account_model import Account, Actor, Credential, is_api_key
from katra.answer_state import (
    SourcesOverLimit,
)
from katra.audit import AuditEntry, emit
from katra.auth import AuthenticationError, SourceOff, SourceVerifier, TokenVerifier
from katra.authorization import (
    Caller,
    NotFound,
    ReauthRequired,
    Refusal,
    RouteRow,
    Verb,
    authorize,
    bounded_record,
    caller_of,
    granted_owner,
    record_refusal,
    refused_attempt,
    stream_check,
)
from katra.brand import DEFAULT_BRAND, Brand
from katra.budgets import BudgetPolicy
from katra.claims import UNKNOWN_KEY_FIELDS, FrameworkName
from katra.controls import (
    CONTROL_ROW_FIELD_MAX_CHARS,
    MAX_CONTROL_ALIASES,
    MAX_CONTROL_FACTS,
    MAX_CONTROL_ROWS,
    ControlRow,
)
from katra.deployment import Deployment, FrameworkNotCarried
from katra.errors import ConfigError, shown_errors
from katra.fact_answers import FACT_VALUE_MAX_CHARS
from katra.frameworks import PACKAGES
from katra.graph import ENTRY_EXTRACT
from katra.job_answers import (
    Claims,
    ClaimYield,
    JobAnswers,
    JobDataMissing,
    JobSaveConflict,
    NoCatalog,
    NoSuchJob,
    NotAdmitted,
    NotCompleted,
    Refused,
    RunnerUnavailable,
    Start,
    Started,
    Submission,
    UnreadableSchema,
    Withheld,
)
from katra.job_deadline import DeadlinePolicy
from katra.jobs import (
    Admission,
    DeleteRefusal,
    EnvelopeRead,
    JobFailure,
    JobRecord,
    JobStatus,
    JobStore,
    PipelineRunner,
    RefusalOutcome,
    WorkStore,
    event_frames,
    execute_job,
)
from katra.json_shape import excess
from katra.links import (
    MAX_LINK_ANSWERS,
    LinkAnswer,
    NoCatalogError,
)
from katra.log_lines import REQUEST_ID, BrandLines, RequestIds
from katra.network import trusted_proxies
from katra.parsing import ascii_int
from katra.prompt_bounds import InputRefused
from katra.rate_limit import LimitedRoute, RateLimiter, client_address
from katra.secret_key import LoadedKeys, load_keys
from katra.selection import SelectionError
from katra.settings_variables import build_revision
from katra.sources import (
    MAX_LABEL_CHARS,
    LimitRung,
    Source,
    SourceLimits,
    clean_system_name,
)
from katra.store_backends import (
    audited_delete,
    build_store,
    requested_cause,
    store_lifespan,
)
from katra.system_model import ELEMENT_ID_MAX_CHARS
from katra.validation import ValidationIssue

if TYPE_CHECKING:
    # The account tables are SQLAlchemy code, which the ``sql`` extra brings.
    from katra.account_tables import AccountTables

logger = logging.getLogger(__name__)

# The raw-body guard is **derived** from the deployment's byte budget rather
# than configured beside it: it exists only to refuse an absurd payload before
# the JSON is parsed, and doubling the budget leaves ample room for framing and
# escaping. It is not the contract — the budget is (OWASP LLM10). Enforced by
# :class:`BodyLimitMiddleware`, which counts what arrives rather than trusting
# what was declared.
_BODY_SLACK = 2


def max_body_bytes(limits: SourceLimits) -> int:
    """The raw-body guard of a deployment whose byte budget is ``limits``.

    **The one reader of the guard.** :class:`BodyLimitMiddleware` enforces it
    on ``/v1``, and the web app's ``_job_body`` enforces it on each job route.
    ``tests/test_one_reader_lints.py`` refuses a second reader.
    """
    return limits.max_total_bytes * _BODY_SLACK


#: The slowest body that a body read waits for, in bytes a second.
BODY_MIN_RATE = 32 * 1024
#: The seconds that each body read gets in addition to its rate.
BODY_GRACE_SECONDS = 10.0
#: The ``/v1`` detail of a body that does not arrive in its time.
BODY_LATE_DETAIL = "request body did not arrive in time"


def body_seconds(limit: int) -> float:
    """How long a body read waits for a body of at most ``limit`` bytes: the
    time of ``limit`` bytes at :data:`BODY_MIN_RATE`, and
    :data:`BODY_GRACE_SECONDS`.

    **The one reader of the time limit.** :class:`BodyLimitMiddleware` applies
    it on ``/v1``, and the web app's ``read_body`` applies it on each write
    route. ``tests/test_one_reader_lints.py`` refuses a second reader.
    """
    return BODY_GRACE_SECONDS + limit / BODY_MIN_RATE


#: The most bytes one character takes in UTF-8.
_UTF8_MAX_BYTES = 4
#: The room for the keys, quotes and commas around one item of a Control save:
#: a name, an alias, a fact or a row.
_ITEM_FRAMING_BYTES = 256


def max_control_body_bytes() -> int:
    """The raw-body guard of a Control save: the guard of a job whose sources
    are each field of a Control at its bound, in 4-byte characters, with room
    for the framing of each item.

    The web app's ``control_body`` enforces it, and
    ``tests/test_one_reader_lints.py`` refuses another caller.
    """
    labels = 2 + MAX_CONTROL_ALIASES
    fact_chars = FACT_VALUE_MAX_CHARS + len(UNKNOWN_KEY_FIELDS) * ELEMENT_ID_MAX_CHARS
    chars = (
        labels * MAX_LABEL_CHARS
        + MAX_CONTROL_FACTS * fact_chars
        + MAX_CONTROL_ROWS * len(ControlRow.model_fields) * CONTROL_ROW_FIELD_MAX_CHARS
    )
    whole = SourceLimits(max_total_bytes=chars * _UTF8_MAX_BYTES, max_sources=1)
    items = labels + MAX_CONTROL_FACTS + MAX_CONTROL_ROWS
    return max_body_bytes(whole) + items * _ITEM_FRAMING_BYTES


#: How many event streams one account may hold open at once in one app. Each
#: stream polls the store until its job is terminal, and a job that waits on
#: answers is not, so a stream can stay open for as long as its caller keeps
#: it. A page follows one job at a time; eight leaves room for a few tabs and a
#: reconnect.
MAX_EVENT_STREAMS_PER_ACCOUNT = 8

#: How long a ``Last-Event-ID`` may be. The shape itself is
#: :func:`~katra.parsing.ascii_int`'s question, and this is the
#: caller's own bound: an event sequence is a counter, so 18 digits is past any
#: run this service could produce. Anything else resumes from the start, which
#: is what a missing header does too.
_LAST_EVENT_ID_DIGITS = 18

#: How long a ``Content-Length`` may be. Nineteen digits covers any byte count
#: an HTTP body can state; a longer one is a client trying something rather
#: than a request this service could serve.
_CONTENT_LENGTH_DIGITS = 19

# The rungs of the input ladder, mapped to what HTTP calls them. An empty
# list is a malformed request rather than an oversized one: a job with no input
# is the wrong *shape*, and 413 would quote a byte count against a cap nobody
# came near. A repeated label is the same kind of wrong — malformed at any size,
# so 422 rather than a budget status. Per-source well-formedness never reaches
# here: a bad source fails body validation, which FastAPI answers with 422 too.
_STATUS_BY_RUNG: dict[LimitRung, int] = {
    "empty": 400,
    "duplicate-label": 422,
    "count": 413,
    "total": 413,
}

_bearer_scheme = HTTPBearer(auto_error=False)

_SUBMIT_PATH = "/v1/jobs"


class BodyLimitMiddleware:
    """Refuse an over-sized request body, declared or not, on every POST route.

    Every POST route is capped, not a named one. FastAPI reads and parses a
    body before it resolves the route's dependencies, and authentication is a
    dependency, so an uncapped route buffers whatever an anonymous caller sends
    before it answers 401. A cap keyed to one path would leave the other routes
    open in exactly that way.

    Pure ASGI rather than a ``@app.middleware("http")`` function because the
    bound has to sit on the **receive channel**: a ``Content-Length`` check
    alone would let a chunked request through, because it carries no
    ``Content-Length`` at all, so this counts what arrives. A declared length is
    a claim; counting what arrives is the check (OWASP LLM10).

    Both halves are kept. The declared length is answered before a single byte
    is read, which is what lets an honest client be refused cheaply; the running
    count is what makes the bound true for a client that declares nothing or
    declares a lie.

    The body is drained here and replayed to the app rather than counted as the
    app pulls it, because a guard that raises out of ``receive`` does not get to
    write the response: FastAPI wraps any exception escaping its body parse in a
    400 ``There was an error parsing the body``, so the refusal would arrive as
    the wrong status with the cap unmentioned. Draining does no work a POST route
    does not already do — the JSON body is buffered whole to be parsed — and
    the buffer is bounded by the cap it enforces.

    The drain ends at :func:`body_seconds` of the cap, and a body that does
    not arrive in that time gets a 408. So a slow sender cannot hold a
    connection and its buffer for a long time, also before authentication.

    A body in the cap with too many JSON parts or too many keys is refused too,
    before FastAPI parses it on the event loop
    (:func:`~katra.json_shape.excess`).

    The cap is the deployment's byte budget with slack, not the budget itself:
    this exists only to refuse an absurd payload before the JSON is parsed, and
    :class:`~katra.sources.SourceLimits` remains the contract.
    """

    def __init__(self, app, *, max_bytes: Callable[[], int]) -> None:
        """``max_bytes`` reads the cap of the Deployment that the app holds
        now."""
        self._app = app
        self._cap = max_bytes

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self._app(scope, receive, send)
            return

        if self._declared_over_cap(scope):
            await self._refuse(scope, receive, send)
            return

        cap = self._cap()
        body = bytearray()
        disconnected = False
        try:
            async with asyncio.timeout(body_seconds(cap)):
                while len(body) <= cap:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        disconnected = True
                        break
                    body += message.get("body", b"")
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await _problem_response(408, BODY_LATE_DETAIL)(scope, receive, send)
            return
        if len(body) > cap:
            await self._refuse(scope, receive, send)
            return

        drained = bytes(body)
        if (held := await anyio.to_thread.run_sync(excess, drained)) is not None:
            refusal = _problem_response(413, f"request body holds {held}")
            await refusal(scope, receive, send)
            return
        await self._app(scope, _replay(drained, disconnected, receive), send)

    def _declared_over_cap(self, scope) -> bool:
        for name, value in scope.get("headers", ()):
            if name == b"content-length":
                # Not ``str.isdigit``: it passes shapes ``int`` refuses, so a
                # header a client controls would reach a 500 instead of a
                # decision.
                declared = ascii_int(
                    value.decode("latin-1").strip(),
                    max_digits=_CONTENT_LENGTH_DIGITS,
                )
                return declared is not None and declared > self._cap()
        return False

    async def _refuse(self, scope, receive, send) -> None:
        response = _problem_response(
            413, f"request body exceeds the {self._cap()} byte limit"
        )
        await response(scope, receive, send)


def _replay(body: bytes, disconnected: bool, receive):
    """A receive channel that hands the drained body over exactly once.

    After it, the app falls through to the original channel, so a disconnect
    arriving later still reaches whoever is watching for one.
    """
    delivered = False

    async def replayed():
        nonlocal delivered
        if disconnected:
            return {"type": "http.disconnect"}
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replayed


class FrameworkRequest(BaseModel):
    """One framework a submission asks for, and the options it carries.

    ``options`` is declared as a free-form object here and validated against the
    named package's own ``options`` model one rung later, in the route. Two
    reasons it is not typed at this layer: the shape depends on the name in the
    same object, which Pydantic would need a discriminated union of every
    registered package to express; and *which* packages exist is a property of
    the deployment rather than of the wire schema, so a build that carries one
    framework would otherwise publish a body schema that a build carrying two
    does not.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    options: dict[str, Any] = Field(default_factory=dict)


#: How many sources a body may carry before the schema refuses it, whatever a
#: deployment's ``max_sources`` says. Far above any configured value — the
#: shipped one is ten — because it is not that limit: it is the point past
#: which validating the body costs more than reading it.
MAX_SOURCES_PER_BODY = 100


class JobSubmission(BaseModel):
    """Body of ``POST /v1/jobs``.

    ``sources`` carries a **structural** bound here and the deployment's real
    one at the route. Pydantic answers the first rung of the ladder — is each
    source well-formed? — and the route answers the rest, because the count and
    byte budgets are this deployment's config rather than a property of the
    schema.

    The structural bound exists because the first rung is not free. Without it
    Pydantic validated every element a body held and the error handler rendered
    every complaint it made, so 200 KB of empty objects — under
    ``BodyLimitMiddleware``'s cap — cost 2.2 seconds of event loop and an 8.5 MB
    response, and no admission bound saw any of it: the refusal happens while
    dependencies are being solved, before a ``JobRecord`` exists, so the
    ceiling, the rate and both token budgets count nothing. A caller could hold
    the loop with well under one request a second.

    ``frameworks`` is **required and non-empty**, with no default anywhere on
    the path. The schema requires the field, and
    :func:`~katra.selection.resolve_names` refuses an empty list, so
    the web app and this route give one sentence. A submission that names none
    is refused rather than analysed under whatever this install happens to
    carry: a default set would make one body mean different things on two
    installs, and the caller would read no sign of it. Which names are
    acceptable is again the deployment's, so an unknown or uncarried name is
    refused by the route rather than by this schema.

    The order of the list decides nothing. The report's analysis blocks follow
    the order of ``config/frameworks.toml``, whatever order the submission
    listed (ADR 0102). :func:`~katra.selection.resolve_selection`
    puts the selection in that order.
    """

    model_config = ConfigDict(extra="forbid")

    # Upper bound only. An empty list is the input ladder's second rung and the
    # route answers it with a 400 and a sentence; a `min_length` here would take
    # that refusal off the ladder and give back a schema dump instead.
    sources: list[Source] = Field(max_length=MAX_SOURCES_PER_BODY)
    # Bounded by the number of frameworks this build knows: a valid selection
    # names each at most once (a repeat is refused downstream), so no legitimate
    # request exceeds it, and the schema refuses an over-long list before the
    # route's per-name work runs. The bound tracks the registry, so a new
    # package raises it with no edit here.
    frameworks: list[FrameworkRequest] = Field(max_length=len(PACKAGES))
    #: Read by :func:`~katra.sources.clean_system_name`, the same
    #: rule the in-process engine and the web app apply, so the entry points
    #: accept and refuse the same names. It reaches the report a consumer
    #: renders, so a control, format or bidirectional character is refused: none
    #: has a reading a person wants and each has one a renderer might.
    #:
    #: No ``min_length`` or ``max_length`` beside it. The rule trims first and
    #: measures what is left, so a schema bound on the untrimmed value would
    #: refuse a padded name the rule accepts — two readers of one bound, which
    #: is what this field exists to avoid. The body as a whole stays bounded by
    #: ``BodyLimitMiddleware``.
    system_name: str | None = None
    #: Link answers. ``/v1`` refuses a list that is not empty, because a
    #: Machine Account's job takes no answer (ADR 0146).
    links: list[LinkAnswer] = Field(default_factory=list, max_length=MAX_LINK_ANSWERS)
    #: Stop after the assertion pass, publish the questions, and wait for a
    #: person to answer them; the report then offers its one follow-up. Off by
    #: default, so an autonomous caller's job never waits and its report asks
    #: nothing (#1252). Strict, as ``save`` is: ``"yes"`` asks nothing. The
    #: web app's form reads this field; ``/v1`` refuses ``true`` (ADR 0146).
    questions: bool = Field(default=False, strict=True)
    #: An earlier job of the caller's whose answers this job carries, and
    #: whose questions take each one they still ask (ADR 0079). It needs
    #: ``questions``: a job that does not pause never reads what it carries.
    #: The web app's form reads this field; ``/v1`` refuses it (ADR 0146).
    answers_from: str | None = Field(default=None, max_length=64)

    @field_validator("system_name")
    @classmethod
    def _clean_system_name(cls, value: str | None) -> str | None:
        return clean_system_name(value)


class JobHandle(BaseModel):
    """The answer to a submission: the new job, its status, and the count of
    emoji that its sources lost (:attr:`~katra.job_answers.Started.removed_emoji`)."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    status: JobStatus
    removed_emoji: NonNegativeInt


class NodeCompletion(BaseModel):
    """One finished pipeline node, as shown in the poll response."""

    model_config = ConfigDict(extra="forbid")

    node: str
    at: datetime


class JobStatusView(BaseModel):
    """The poll response: lightweight, never embeds the report."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    #: ``unreadable`` where a stored part of the job does not parse (ADR
    #: 0095). It is no status of the lifecycle, and no stored job holds it.
    status: JobStatus | Literal["unreadable"]
    created_at: datetime
    updated_at: datetime
    progress: list[NodeCompletion]
    validation_issues: list[ValidationIssue] | None = None
    error: str | None = None
    failure: JobFailure | None = None


def _answers(request: Request) -> JobAnswers:
    """The job answer operations this app serves, under its deployment's bounds.

    Built from the app's state on each request rather than held once, so a
    setting the state holds is read where it is, and a test that replaces
    one replaces what the routes read.
    """
    return _answers_of(request.app)


def _answers_of(app: FastAPI) -> JobAnswers:
    """The job answer operations of ``app``, from its state now."""
    state = app.state
    return JobAnswers(
        store=state.store,
        runner_for=state.runner_for,
        limits=state.limits,
        ceiling=state.max_active_jobs,
        budget=state.budget,
        places=state.install_running_jobs,
        deadline=DeadlinePolicy(
            state.job_deadline_seconds, state.wave_allowance_seconds
        ),
        carried_frameworks=state.carried_frameworks,
        audiences=state.store.audiences,
        carries_catalog=state.carries_catalog,
        gate=state.certification,
        surface="v1",
    )


def _starter(request: Request, background_tasks: BackgroundTasks) -> Start:
    """Schedules an admitted job's run as this request's background task."""
    run = _run_of(request.app)

    def start(record: JobRecord, runner: PipelineRunner) -> None:
        background_tasks.add_task(run, record, runner)

    return start


def _run_of(
    app: FastAPI,
) -> Callable[[JobRecord, PipelineRunner], Coroutine[Any, Any, None]]:
    """What runs one job of ``app`` under its deadline. The end of the run
    wakes the claims of free places (ADR 0153)."""
    store: JobStore = app.state.store
    deadline: float = app.state.job_deadline_seconds

    async def run(record: JobRecord, runner: PipelineRunner) -> None:
        try:
            await execute_job(store, runner, record.id, deadline_seconds=deadline)
        finally:
            app.state.claims.wake()

    return run


def _claim_starter(app: FastAPI) -> Start:
    """Runs a claimed job as a task on the event loop. The app holds the
    task until it ends, so it is not collected mid-flight."""
    run = _run_of(app)
    tasks: set[asyncio.Task[None]] = app.state.runs

    def start(record: JobRecord, runner: PipelineRunner) -> None:
        task = asyncio.create_task(run(record, runner))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    return start


async def _claim(app: FastAPI, yields: ClaimYield) -> bool:
    """Give a free place to the oldest queued job, and start it under the
    Deployment of the newest settings revision. A revision that does not
    build starts nothing, and each job stays queued."""
    await _refresh(app)
    if app.state.runner_for is _no_runner:
        return False
    return await _answers_of(app).claim(start=_claim_starter(app), yields=yields)


def _started(started: Started) -> JSONResponse:
    """``201`` with the :class:`JobHandle` of the new job and where to read it."""
    handle = JobHandle(
        job_id=started.job_id,
        status=started.status,
        removed_emoji=started.removed_emoji,
    )
    return JSONResponse(
        handle.model_dump(mode="json"),
        status_code=201,
        headers={"Location": f"/v1/jobs/{started.job_id}"},
    )


async def _servable_report(
    request: Request, job_id: str, owner_id: str
) -> dict[str, Any]:
    """The report payload this caller may read, or the refusal that withholds it."""
    answers = _answers(request)
    record = await answers.envelope(job_id, owner_id)
    answers.servable(record)
    store: JobStore = request.app.state.store
    payload = await store.report_json(job_id, owner_id)
    if payload is None:
        await answers.missing(record, "report")
    return payload


class _CountedStream(StreamingResponse):
    """A stream that gives its slot back however it ends.

    Released around the whole response rather than in the generator: a client
    that leaves before the first frame never starts the generator, and under
    ASGI 2.4 a disconnect raises before a background task runs.
    """

    def __init__(self, release: Callable[[], None], *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


class StreamsFull(Exception):
    """The account of a new event stream already holds
    :data:`MAX_EVENT_STREAMS_PER_ACCOUNT` open streams in the app."""


class EventStreams:
    """The event streams that each account holds open in one app."""

    def __init__(self) -> None:
        self._open: Counter[str] = Counter()

    def stream(
        self,
        caller: Caller,
        frames: AsyncIterator[str],
        *,
        headers: Mapping[str, str],
    ) -> StreamingResponse:
        """The response of ``frames``, which holds one stream of the account
        of ``caller`` until it ends, or :class:`StreamsFull` where the account
        holds the cap. **The one reader of the cap**
        :data:`MAX_EVENT_STREAMS_PER_ACCOUNT`: the event streams of ``/v1``
        and of the web app call it."""
        owner_id = caller.account.owner_id
        if self._open[owner_id] >= MAX_EVENT_STREAMS_PER_ACCOUNT:
            raise StreamsFull(
                f"{MAX_EVENT_STREAMS_PER_ACCOUNT} event streams are open for this"
                " account; close one first"
            )
        self._open[owner_id] += 1
        return _CountedStream(
            partial(self._release, owner_id),
            frames,
            media_type="text/event-stream",
            headers=headers,
        )

    def _release(self, owner_id: str) -> None:
        self._open[owner_id] -= 1
        if self._open[owner_id] <= 0:
            del self._open[owner_id]


def _problem_response(
    status_code: int,
    detail: str,
    headers: Mapping[str, str] | None = None,
    **extensions: Any,
) -> JSONResponse:
    """An RFC 9457 ``application/problem+json`` response."""
    body = {
        "type": "about:blank",
        "title": HTTPStatus(status_code).phrase,
        "status": status_code,
        "detail": detail,
        **extensions,
    }
    return JSONResponse(
        body,
        status_code=status_code,
        headers=headers,
        media_type="application/problem+json",
    )


def _unauthorized(
    detail: str = "valid bearer credentials are required",
) -> HTTPException:
    return HTTPException(
        status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"}
    )


_JOB = "{job_id}"

#: The method, the path tail and the verb of each route of one target.
_JOB_ROUTES: tuple[tuple[str, str, Verb], ...] = (
    ("GET", "", "read"),
    ("DELETE", "", "delete"),
    ("GET", "/report", "read"),
    ("GET", "/events", "read"),
)


#: The route table of ``/v1`` (ADR 0149): each route, by method and path,
#: with its credential and the permission it checks. Each ``/v1`` route
#: checks one ``_own`` work permission, because a Machine Account holds no
#: ``_any`` permission (ADR 0146).
ROUTES: dict[tuple[str, str], RouteRow] = {
    ("GET", "/healthz"): RouteRow(credential="probe"),
    # The one route that a valid token with no Account reaches (ADR 0146).
    ("POST", "/v1/account/link"): RouteRow(credential="link_token"),
    ("POST", _SUBMIT_PATH): RouteRow(credential="token", family="work", verb="create"),
    **{
        (method, f"{_SUBMIT_PATH}/{_JOB}{tail}"): RouteRow(
            credential="token",
            family="work",
            verb=verb,
            target="job_id",
            kind="job",
        )
        for method, tail, verb in _JOB_ROUTES
    },
}


#: The rows of the rate limit that the link of a Machine Account reads: the
#: ``v1`` row counts a refused token and the ``login`` row a refused Link
#: Code (ADR 0151).
# partial: each other row counts no refused bearer token and no refused Link Code
_LINK_ROUTES: tuple[LimitedRoute, ...] = ("v1", "login")


class LinkBody(BaseModel):
    """The body of ``POST /v1/account/link``: the Link Code."""

    model_config = ConfigDict(extra="forbid", strict=True)

    code: str = Field(min_length=1, max_length=256)


_NO_ACCOUNT = (
    "this token belongs to no Machine Account; ask an administrator for a"
    " Machine Account to use the API"
)


def serves(account: Account) -> bool:
    """Whether ``/v1`` serves ``account``: an enabled account with no web
    login, which is a Machine Account (ADR 0146). The token check and the
    event stream's check both read it."""
    return not account.web_login and not account.disabled_at


def _account_tables(request: Request) -> AccountTables:
    return request.app.state.account_tables


async def _caller(request: Request, token: str | None) -> Caller:
    """The Machine Account of the bearer ``token`` (ADR 0146).

    ``token`` is an API Key where it has the key's prefix, and an OIDC JWT
    otherwise (ADR 0151). A token that does not verify, an unknown key and a
    revoked key get one ``401``, and each counts against the rate limit of
    its address. A request with no bearer gets the same ``401`` and counts
    nothing: it guesses at no credential, and a page of another site can send
    it from a visitor's address. The limit runs first, so each request from
    an address that the limit holds gets ``429``, a request with no bearer
    included. An expired key is a ``401`` with
    ``key-expired``, and a valid token of a source that is off is a ``401``
    with ``source-off``; each counts too. The refusal that fills a window
    writes the summary Audit Record (ADR 0145). A valid token whose Principal
    has no Account is a ``403``, and the service stores nothing about it. A
    known caller whose Account ``/v1`` does not serve, a person's or a
    disabled one, is a ``403`` with an Audit Record. ``/v1`` never makes a
    Principal or an Account. The first use of each key and each Principal
    writes an Audit Record; each other accepted request writes a log line
    only.
    """
    limiter: RateLimiter = request.app.state.limiter
    tables = _account_tables(request)
    actor = Actor(client_address=_client(request), request_id=REQUEST_ID.get())
    wait = limiter.retry_after("v1", actor.client_address)
    if wait is not None:
        raise HTTPException(
            status_code=429,
            detail="too many refused credentials; try again later",
            headers={"Retry-After": str(wait)},
        )

    async def refused(detail: str | None = None) -> HTTPException:
        emit(await refused_attempt(tables, limiter, "v1", actor))
        return _unauthorized() if detail is None else _unauthorized(detail)

    if token is None:
        raise _unauthorized()
    if is_api_key(token):
        check = await tables.machine_accounts.api_key(token)
        credential = check.credential
        if credential is None:
            # The log line names no part of the key (ADR 0151).
            logger.info("rejected an unknown API Key")
            raise await refused()
        if check.expired:
            await _refuse_known(request, credential, "key-expired")
            raise await refused("key-expired")
    else:
        try:
            found = await _principal(request, token)
        except SourceOff:
            raise await refused("source-off") from None
        except AuthenticationError:
            raise await refused() from None
        if found is None:
            logger.warning("refused a valid token that names no Machine Account")
            raise HTTPException(status_code=403, detail=_NO_ACCOUNT)
        credential = found
    if not serves(credential.account):
        await _refuse_known(request, credential, "not-served")
        raise HTTPException(status_code=403, detail=_NO_ACCOUNT)
    caller = Caller(
        account=credential.account,
        recent_login_at=None,
        client_address=actor.client_address,
        request_id=actor.request_id,
    )
    emit(await tables.machine_accounts.use_credential(credential, caller.actor))
    # ADR 0146: an accepted request writes a log line, not an Audit Record.
    logger.info(
        "accepted the %s of Machine Account %s",
        credential.kind,
        credential.account.owner_id,
    )
    request.state.credential = credential
    return caller


async def _principal(request: Request, token: str) -> Credential | None:
    """The Principal of the OIDC ``token`` with its Account, or ``None`` for a
    valid token whose Principal is unknown. It raises
    :class:`~katra.auth.AuthenticationError` for a token that does not
    verify."""
    tables = _account_tables(request)
    verifier: TokenVerifier = request.app.state.verifier
    sources = await tables.machine_accounts.api_sources()
    identity = await anyio.to_thread.run_sync(verifier.verify, token, sources)
    return await tables.machine_accounts.principal_credential(
        identity.issuer, identity.sub
    )


#: Why ``/v1`` refuses a known caller, as its Audit Record names it.
CredentialRefusal = Literal["key-expired", "not-served"]


def _client(request: Request) -> str | None:
    """The client address of ``request`` under the trusted proxy list of
    the process environment (ADR 0141)."""
    return client_address(request, request.app.state.proxies)


async def _refuse_known(
    request: Request, credential: Credential, reason: CredentialRefusal
) -> None:
    """Write the Audit Record of a refusal of a known caller (ADR 0145)."""
    account = credential.account
    entry = AuditEntry(
        event="credential_refused",
        outcome="refused",
        actor=account.actor(_client(request), REQUEST_ID.get()),
        detail={"reason": reason, "credential": credential.kind, "id": credential.id},
    )
    emit(
        await bounded_record(_account_tables(request), request.app.state.limiter, entry)
    )


async def _guard(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ],
) -> None:
    """**The one dependency of the whole app** (ADR 0149): it reads the row
    of the matched route, refuses a route with no row, and runs
    :func:`~katra.authorization.authorize` for each ``token`` row. A route
    reads its owner ID from the grant (:func:`granted_owner`)."""
    route = request.scope.get("route")
    row = ROUTES.get((request.method, getattr(route, "path", "")))
    if row is None:
        logger.error(
            "refused a route with no row: %s %r", request.method, request.url.path
        )
        raise HTTPException(status_code=404, detail="not found")
    if row.needs_same_origin(request.method):
        # The table exempts each ``/v1`` credential, so a row that needs the
        # header is a fault of the table.
        raise RuntimeError(
            f"the /v1 row of {request.method} {request.url.path!r} needs Sec-Fetch-Site"
        )
    if row.credential in ("none", "link_token") or row.is_probe:
        # A ``link_token`` route checks its token itself.
        return
    caller = await _caller(
        request, None if credentials is None else credentials.credentials
    )
    request.state.caller = caller
    # The settings revision, read with the token check (ADR 0153).
    await _refresh(request.app)
    target = row.target_of(request.path_params, caller.account.owner_id)
    if row.family is None or row.verb is None:
        raise RuntimeError(
            f"the token row of {request.method} {row} names no permission"
        )
    tables = _account_tables(request)
    try:
        grant = await authorize(tables, caller, row.family, row.verb, target)
    except Refusal as refusal:
        limiter: RateLimiter = request.app.state.limiter
        emit(await record_refusal(tables, limiter, caller, target, refusal))
        if isinstance(refusal, NotFound):
            raise NoSuchJob(target.id if target else "") from None
        if isinstance(refusal, ReauthRequired):
            raise HTTPException(status_code=401, detail="reauth-required") from None
        raise HTTPException(
            status_code=403, detail="the Machine Account's role does not allow this"
        ) from None
    emit(list(grant.audit))
    request.state.grant = grant


def _status_view(record: EnvelopeRead) -> JobStatusView:
    if not isinstance(record, JobRecord):
        return JobStatusView(
            job_id=record.id,
            status="unreadable",
            created_at=record.created_at,
            updated_at=record.updated_at,
            progress=[],
        )
    return JobStatusView(
        job_id=record.id,
        status=record.status,
        created_at=record.created_at,
        updated_at=record.updated_at,
        progress=[
            NodeCompletion(node=event.node, at=event.at)
            for event in record.events
            # ``node`` is non-None on every node event; JobEvent's validator
            # rejects the pairing that would make it None.
            if event.kind == "node" and event.node is not None
        ],
        validation_issues=record.validation_issues or None,
        error=record.error,
        failure=record.failure,
    )


# What a caller is told for each refusal, keyed by outcome rather than branched
# on. Every message names the bound that stopped them and what clears it, and
# **none of them names another caller**: a global refusal reports the caller's
# own window and says the deployment is at its limit, because a figure covering
# every owner is activity a caller has no business reading. The operator's log
# carries it instead.
#
# A table because the machinery has one entry per bound, which is what
# ``AGENTS.md`` says to key — and because a missing key raises here rather than
# falling through to a message about the wrong bound. Each entry carries its
# status: a bound that clears with time is a 429, a job that already has its
# resumed job is a 409, a parent that a delete removed reads as a missing
# job, with its 404, and an account that a disable reached after the token
# check gets the 403 of the token check.
_REFUSALS: dict[RefusalOutcome, tuple[int, Callable[[Admission], str]]] = {
    "at_ceiling": (
        429,
        lambda admission: (
            f"this token already has {admission.active} jobs in flight; the"
            f" limit is {admission.ceiling}. Wait for one to reach a terminal state."
        ),
    ),
    "over_rate": (
        429,
        lambda admission: (
            "this token has started too many jobs in the current window."
            " Wait for the window to roll past your earlier jobs."
        ),
    ),
    "over_owner_budget": (
        429,
        lambda admission: (
            "this token has committed too many tokens in the current window."
            " Wait for the window to roll past your earlier jobs, or submit"
            " less text."
        ),
    ),
    "over_global_budget": (
        429,
        lambda admission: (
            "this deployment is at its consumption limit for the current"
            " window. Retry later; nothing you can do clears this one."
        ),
    ),
    "resumed_already": (
        409,
        lambda admission: (
            "this job's answers already started a job, whose ID the first"
            " answer returned; answer again only if that job fails"
        ),
    ),
    "already_added": (
        409,
        lambda admission: "this framework was already added to the job",
    ),
    "parent_stale": (
        409,
        lambda admission: (
            "the saved answers changed while this request read them; read the"
            " questions again"
        ),
    ),
    "parent_missing": (404, lambda admission: "job not found"),
    "account_disabled": (403, lambda admission: _NO_ACCOUNT),
}


#: Each typed refusal of :mod:`katra.job_answers` and of the answer
#: rules that both HTTP drivers answer by a table, with the status it answers
#: under. The first-run app reads this table too. The message is the refusal's
#: own.
JOB_REFUSAL_STATUS: dict[type[Exception], int] = {
    NoSuchJob: 404,
    NotCompleted: 409,
    NoCatalog: 400,
    Refused: 400,
    JobSaveConflict: 409,
    NoCatalogError: 409,
    UnreadableSchema: 409,
    JobDataMissing: 500,
    RunnerUnavailable: 503,
    FrameworkNotCarried: 422,
    InputRefused: 422,
}


def _invalid_body(errors: Sequence[Mapping[str, Any]]) -> JSONResponse:
    """The ``422`` that lists each place a body fails and what the rule said."""
    shown = [
        {"loc": error.place, "msg": error.message} for error in shown_errors(errors)
    ]
    return _problem_response(422, "request body is invalid", errors=shown)


async def _refusal_response(status: int, request: Request, exc: Exception):
    fields: dict[str, Any] = exc.fields() if isinstance(exc, Refused) else {}
    return _problem_response(status, str(exc), **fields)


T = TypeVar("T")


def _setting(
    value: T | None,
    deployment: Deployment | None,
    name: str,
    read: Callable[[Deployment], T],
) -> T:
    """One optional ``create_app`` setting: the caller's, else the deployment's.

    A caller who injects a runner instead of a deployment must state every
    setting, because reading a second configuration behind their back is how
    an app comes to enforce bounds its deployment never chose.
    """
    if value is not None:
        return value
    if deployment is None:
        raise ConfigError(
            f"create_app needs {name}= when it is given a runner instead of a"
            " deployment"
        )
    return read(deployment)


def _hold(
    state: Any,
    deployment: Deployment | None,
    *,
    limits: SourceLimits | None = None,
    job_deadline_seconds: float | None = None,
    wave_allowance_seconds: float | None = None,
    max_active_jobs: int | None = None,
    install_running_jobs: int | None = None,
    budget: BudgetPolicy | None = None,
    carried_frameworks: Sequence[FrameworkName] | None = None,
    carries_catalog: bool | None = None,
) -> None:
    """Hold each setting that the routes read on ``state``: the caller's,
    else the deployment's (:func:`_setting`)."""
    state.carried_frameworks = tuple(
        _setting(
            carried_frameworks,
            deployment,
            "carried_frameworks",
            lambda d: d.carried_frameworks,
        )
    )
    state.carries_catalog = _setting(
        carries_catalog, deployment, "carries_catalog", lambda d: d.carries_catalog
    )
    state.limits = _setting(
        limits, deployment, "limits", lambda d: d.resilience.source_limits()
    )
    state.job_deadline_seconds = _setting(
        job_deadline_seconds,
        deployment,
        "job_deadline_seconds",
        lambda d: d.job_deadline_seconds(),
    )
    state.wave_allowance_seconds = _setting(
        wave_allowance_seconds,
        deployment,
        "wave_allowance_seconds",
        lambda d: d.wave_allowance_seconds(),
    )
    state.max_active_jobs = _setting(
        max_active_jobs,
        deployment,
        "max_active_jobs",
        lambda d: d.resilience.max_active_jobs,
    )
    state.install_running_jobs = _setting(
        install_running_jobs,
        deployment,
        "install_running_jobs",
        lambda d: d.resilience.install_running_jobs,
    )
    state.budget = _setting(
        budget, deployment, "budget", lambda d: d.resilience.budget_policy()
    )


@dataclass
class _SettingsCell:
    """The keys, the settings revision and the **Brand** of the Deployment
    that ``/v1`` builds from the settings rows of its store (ADR 0153). Each
    log line of the app names the brand (:class:`~katra.log_lines.BrandLines`)."""

    keys: LoadedKeys
    revision: int | None = None
    brand: Brand = DEFAULT_BRAND
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


async def _refresh(app: FastAPI) -> None:
    """Build the Deployment of the stored settings revision where it is newer
    than the one that ``app`` holds, once for each revision, under a lock
    (:func:`~katra.settings_variables.build_revision`).

    A first build that fails stops the start. A later revision that does not
    build refuses each new job. An app with an injected deployment or runner
    has no cell.
    """
    cell: _SettingsCell | None = app.state.settings_cell
    if cell is None:
        return
    settings = app.state.store.settings
    if cell.revision is not None and await settings.revision() <= cell.revision:
        return
    async with cell.lock:
        result = await build_revision(
            settings,
            os.environ,
            cell.keys,
            Deployment.from_env,
            after=cell.revision,
            error_of=lambda _: None,
        )
        if result is None:
            return
        cell.keys = result.keys
        cell.brand = result.brand
        if result.built is None:
            if cell.revision is None and result.error is not None:
                raise result.error
            app.state.runner_for = _no_runner
        else:
            app.state.runner_for = result.built.runner
            app.state.certification = result.built.gate
            _hold(app.state, result.built)
        cell.revision = result.revision


def _no_runner(selection: object, entry: object = ENTRY_EXTRACT) -> PipelineRunner:
    """The runner of a settings revision that does not build: none."""
    raise ConfigError("the settings revision of this service does not build")


def create_app(
    *,
    deployment: Deployment | None = None,
    store: WorkStore | None = None,
    runner: PipelineRunner | None = None,
    verifier: TokenVerifier | None = None,
    limits: SourceLimits | None = None,
    job_deadline_seconds: float | None = None,
    wave_allowance_seconds: float | None = None,
    max_active_jobs: int | None = None,
    install_running_jobs: int | None = None,
    budget: BudgetPolicy | None = None,
    carried_frameworks: Sequence[FrameworkName] | None = None,
    carries_catalog: bool | None = None,
) -> FastAPI:
    """Build the service app; production defaults, injectable seams for tests.

    The runner and the gate the report route consults both come from one
    :class:`~katra.deployment.Deployment`, so the manifest a job was
    certified against and the one the route enforces are the same object by
    construction. An injected ``runner`` is a test stand-in and carries no
    gate — a report it produced was never certified, so there is nothing for
    the route to withhold on.

    **The runner is resolved per submission, not held as one object.** A graph is
    built for one framework selection, so the app holds a *function* from a
    selection to its runner and the deployment memoizes behind it: two jobs
    naming the same frameworks share one composed graph, and a selection nobody
    has asked for yet costs nothing. An injected runner serves every selection,
    because a stand-in that answers one is answering the seam rather than the
    graph.

    ``limits`` bounds what one job may carry, ``job_deadline_seconds`` and
    ``wave_allowance_seconds`` bound how long one may run, ``max_active_jobs``
    bounds how many one caller may have in flight, ``carried_frameworks`` is
    what a submission may select from, and ``carries_catalog`` says whether a
    job here builds an assertion catalog, which a link answer places a
    principal in. All six come from the deployment wherever there is one; a
    caller who injects a runner instead must state them, because reading a
    second configuration behind their back is how an app comes to enforce
    bounds its deployment never chose.

    At startup, before the app takes a request, the app runs
    :func:`~katra.store_backends.store_lifespan` over its store: it reads the
    retention setting, the store runs its startup check, and then the restart
    scan fails each running job in the store. The app then builds its
    Deployment from the settings rows and gives each free place to the
    oldest queued job. While it serves, it claims a free place every 5
    seconds and at once when one of its jobs ends (ADR 0153).
    """

    # No schema routes: the schema states the bounds and the source kinds a
    # caller may not send, and the three webapps close them too.
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with store_lifespan(app.state.store, os.environ, "v1"):
            await _refresh(app)
            async with app.state.claims.running():
                yield

    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
        dependencies=[Depends(_guard)],
    )
    store = store if store is not None else build_store()
    app.state.store = store
    app.state.account_tables = store.account_tables
    app.state.limiter = RateLimiter()
    # A trusted proxy list that the check refuses stops the start (ADR 0141).
    app.state.proxies = trusted_proxies(os.environ)
    app.state.event_streams = EventStreams()
    # The claims of free places, and the tasks of the jobs they start (ADR
    # 0153).
    app.state.claims = Claims(partial(_claim, app))
    app.state.runs = set()
    # With no deployment and no runner, the Deployment is the one that the
    # settings rows of the store build, at the start and at each newer
    # revision (ADR 0153).
    from_rows = runner is None and deployment is None
    cell = _SettingsCell(load_keys(os.environ)) if from_rows else None
    app.state.settings_cell = cell
    if runner is not None:
        app.state.runner_for = lambda selection, entry=ENTRY_EXTRACT: runner
        app.state.certification = None
    elif deployment is not None:
        app.state.runner_for = deployment.runner
        app.state.certification = deployment.gate
    if not from_rows:
        _hold(
            app.state,
            deployment,
            limits=limits,
            job_deadline_seconds=job_deadline_seconds,
            wave_allowance_seconds=wave_allowance_seconds,
            max_active_jobs=max_active_jobs,
            install_running_jobs=install_running_jobs,
            budget=budget,
            carried_frameworks=carried_frameworks,
            carries_catalog=carries_catalog,
        )
    app.state.verifier = verifier if verifier is not None else SourceVerifier()

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(request: Request, exc: StarletteHTTPException):
        return _problem_response(exc.status_code, str(exc.detail), exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        return _invalid_body(exc.errors())

    @app.exception_handler(Exception)
    async def _unhandled_error(request: Request, exc: Exception):
        error_id = uuid4().hex
        logger.exception("unhandled error %s", error_id)
        return _problem_response(500, "an internal error occurred", error_id=error_id)

    for refusal, status in JOB_REFUSAL_STATUS.items():
        app.add_exception_handler(refusal, partial(_refusal_response, status))

    @app.exception_handler(Withheld)
    async def _withheld(request: Request, exc: Withheld):
        # The body names the unblessed nodes and their hashes, never the
        # report's contents.
        return _problem_response(
            409,
            str(exc),
            uncertified_nodes=[node.to_json() for node in exc.result.uncertified],
            unexercised_tiers=list(exc.result.unexercised),
        )

    @app.exception_handler(NotAdmitted)
    async def _not_admitted(request: Request, exc: NotAdmitted):
        if exc.admission.outcome in _REFUSALS:
            status, message = _REFUSALS[exc.admission.outcome]
            return _problem_response(status, message(exc.admission))
        # A duplicate id, or an outcome the table does not answer, is this
        # service's defect and not something the caller can act on or
        # provoke: the API mints the id, and the store's outcomes are held
        # to the table by test. Fails closed: only an admission starts a job.
        logger.error("job was not admitted: %s", exc.admission.outcome)
        return _problem_response(500, "an internal error occurred")

    @app.exception_handler(SourcesOverLimit)
    async def _over_limit(request: Request, exc: SourcesOverLimit):
        return _problem_response(_STATUS_BY_RUNG[exc.breach.rung], str(exc))

    app.add_middleware(
        BodyLimitMiddleware, max_bytes=lambda: max_body_bytes(app.state.limits)
    )
    app.add_middleware(
        BrandLines, brand=lambda: DEFAULT_BRAND if cell is None else cell.brand
    )
    app.add_middleware(RequestIds)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/account/link", status_code=201)
    async def link_account(
        body: LinkBody,
        request: Request,
        credentials: Annotated[
            HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
        ],
    ) -> JSONResponse:
        """Bind the OIDC identity of the bearer token to the Machine Account
        of a Link Code (ADR 0146). The token needs no Account. A token that
        does not verify counts in the ``v1`` row of the rate limit of the
        address, a request with no bearer counts nothing, and a refused code
        counts in its ``login`` row, as each refused code does (ADR 0151). The
        route refuses an address that either row refuses."""
        limiter: RateLimiter = request.app.state.limiter
        tables = _account_tables(request)
        actor = Actor(client_address=_client(request), request_id=REQUEST_ID.get())
        wait = max(
            limiter.retry_after(route, actor.client_address) or 0
            for route in _LINK_ROUTES
        )
        if wait:
            raise HTTPException(
                status_code=429,
                detail="too many refused credentials; try again later",
                headers={"Retry-After": str(wait)},
            )
        if credentials is None:
            raise _unauthorized()
        bearer = credentials.credentials
        try:
            if is_api_key(bearer):
                raise AuthenticationError("an OIDC token is required")
            verifier: TokenVerifier = request.app.state.verifier
            identity = await anyio.to_thread.run_sync(
                verifier.verify, bearer, await tables.machine_accounts.api_sources()
            )
        except SourceOff:
            emit(await refused_attempt(tables, limiter, "v1", actor))
            raise _unauthorized("source-off") from None
        except AuthenticationError:
            emit(await refused_attempt(tables, limiter, "v1", actor))
            raise _unauthorized() from None
        made = await tables.machine_accounts.link_machine(
            body.code, identity.issuer, identity.sub, actor
        )
        if made == "no-link-code":
            emit(await refused_attempt(tables, limiter, "login", actor))
            raise HTTPException(
                status_code=400,
                detail="the Link Code is not valid; ask an administrator for a new one",
            )
        if isinstance(made, str):
            raise HTTPException(
                status_code=409,
                detail="this token or this Machine Account already has a link",
            )
        emit(made)
        return JSONResponse({"linked": True}, status_code=201)

    @app.post(_SUBMIT_PATH, status_code=201, response_model=JobHandle)
    async def submit_job(
        submission: JobSubmission,
        request: Request,
        background_tasks: BackgroundTasks,
        owner_id: str = Depends(granted_owner),
    ) -> JSONResponse:
        if (
            submission.questions
            or submission.answers_from is not None
            or submission.links
        ):
            # ADR 0146: no person answers the questions of a program, so its
            # job takes no answer: no carry and no link answer.
            raise HTTPException(
                status_code=422,
                detail="a Machine Account's job asks no questions and takes no"
                " answers; send questions false, no answers_from and no links",
            )
        # The route maps the refusals to their statuses; the steps are the
        # one submission's (:meth:`JobAnswers.submit`). A selection refusal
        # is a shape fault, so it takes the status the input ladder answers
        # shape faults with. Each other refusal is answered by a handler:
        # the source limits by rung, the typed refusals by the table.
        caller = caller_of(request)
        try:
            started = await _answers(request).submit(
                owner_id,
                Submission(
                    sources=submission.sources,
                    frameworks=submission.frameworks,
                    system_name=submission.system_name,
                    questions=submission.questions,
                    answers_from=submission.answers_from,
                ),
                start=_starter(request, background_tasks),
                caller_role=caller.role,
            )
        except SelectionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return _started(started)

    @app.get(
        "/v1/jobs/{job_id}",
        response_model=JobStatusView,
        response_model_exclude_none=True,
    )
    async def get_job(
        job_id: str, request: Request, owner_id: str = Depends(granted_owner)
    ) -> JobStatusView:
        record = await _answers(request).owned(job_id, owner_id)
        return _status_view(record)

    @app.delete("/v1/jobs/{job_id}", status_code=204)
    async def delete_job(
        job_id: str, request: Request, owner_id: str = Depends(granted_owner)
    ) -> Response:
        """Delete a job in a terminal status, and keep its usage (ADR 0066).

        ``204`` where the job is deleted, and each route then reads it as
        missing. ``409`` where the job is queued or running and has not
        :func:`~katra.jobs.ended`: an unreadable job has ended,
        whatever its stored status (ADR 0095). ``409`` too where a job that
        names it as its parent is in flight, and the store keeps it (ADR 0107).
        A missing job, another owner's job and an ID of another shape share
        one ``404``.
        """
        await _answers(request).owned(job_id, owner_id)
        store: JobStore = request.app.state.store
        caller = caller_of(request)
        removed = await audited_delete(
            store,
            job_id,
            owner_id,
            requested_cause(caller, owner_id),
        )
        if not isinstance(removed, DeleteRefusal):
            return Response(status_code=204)
        match removed.reason:
            case "absent":
                raise NoSuchJob(job_id)
            case "in_flight":
                detail = "the job is queued or running; delete it when it ends"
            case "child":
                detail = (
                    f"job {removed.child_id} continues this job and is queued or"
                    " running; delete this job when that job ends"
                )
            case "changed":
                raise AssertionError("the delete route sets no updated_before")
        raise HTTPException(status_code=409, detail=detail)

    @app.get("/v1/jobs/{job_id}/report")
    async def get_report(
        job_id: str, request: Request, owner_id: str = Depends(granted_owner)
    ) -> JSONResponse:
        return JSONResponse(await _servable_report(request, job_id, owner_id))

    @app.get("/v1/jobs/{job_id}/events")
    async def stream_events(
        job_id: str, request: Request, owner_id: str = Depends(granted_owner)
    ) -> StreamingResponse:
        await _answers(request).envelope(job_id, owner_id)
        last_event_id = request.headers.get("last-event-id", "")
        seen = ascii_int(last_event_id, max_digits=_LAST_EVENT_ID_DIGITS) or 0
        store: JobStore = request.app.state.store
        caller = caller_of(request)

        tables = _account_tables(request)

        credential: Credential = request.state.credential

        async def caller_now() -> Caller | None:
            """The credential and the Machine Account as the store holds them
            now: a revoke, an expiry, a disable, a role change or a delete
            reaches the open stream."""
            held = await tables.machine_accounts.credential_now(credential)
            if held is None or not serves(held.account):
                return None
            return replace(caller, account=held.account)

        frames = event_frames(
            store,
            job_id,
            seen,
            gone=request.is_disconnected,
            check=partial(stream_check, tables, caller_now, job_id, gone=None),
        )

        streams: EventStreams = request.app.state.event_streams
        try:
            return streams.stream(caller, frames, headers={"Cache-Control": "no-store"})
        except StreamsFull as full:
            raise HTTPException(status_code=429, detail=str(full)) from None

    return app
