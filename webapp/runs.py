"""The routes of the runs of the workspace: the run list, the read, the stop,
the delete and the title of an analysis, the submission, the answers, the
amendment, the correction and the event stream of a run."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import nullcontext, suppress
from functools import partial
from typing import Annotated, Any, Literal, TypedDict

from fastapi import FastAPI, Request
from fastapi.responses import (
    JSONResponse,
    PlainTextResponse,
    Response,
)
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from katra import Source
from katra.answer_bodies import (
    BodyRefused,
    read_amendment,
    read_answers,
    read_corrections,
)
from katra.api import EventStreams, FrameworkRequest, JobSubmission, StreamsFull
from katra.authorization import caller_of, granted_owner, owns
from katra.characters import REFUSED_CHARACTER_KINDS
from katra.controls import CONTROL_ID, MAX_CONTROLS_CEILING
from katra.errors import refusal_text
from katra.job_answers import (
    DraftSaved,
    JobAnswers,
    NoSuchJob,
    NotCompleted,
    Started,
    Submission,
    UnreadableSchema,
    Withheld,
    built_off_loop,
)
from katra.job_controls import ControlScopeEntry, controls_used
from katra.job_state import run_origin
from katra.jobs import (
    DeleteRefusal,
    JobEvent,
    JobRecord,
    StreamClose,
    ended,
    event_frames,
)
from katra.readings import READING_ID
from katra.selection import SelectionError
from katra.sources import (
    MAX_SOURCES_CEILING,
    MAX_SYSTEM_NAME_CHARS,
    OWNER_FILE_ID,
    clean_system_name,
)
from katra.store_backends import audited_delete, requested_cause
from webapp.cell import Cell, Current
from webapp.job_refusals import REFUSAL_STATUS, refusal_key, refusal_words
from webapp.login import check_stream, count_or_refuse
from webapp.page import (
    display_name,
    fields_refusal,
    json_body,
    json_message,
    model_body,
)
from webapp.page_words import (
    FAILED_WORDS,
    READ_FROM_AN_IMAGE,
    FilesUsedNote,
    failure_line,
    issue_line,
)
from webapp.progress import progress_line, step_work
from webapp.report_page import draft_answers
from webapp.workspace import Workspace, job_or_none

_STILL_RUNNING = "This analysis is still running. Stop it, then delete it."


_NOT_RUNNING = "This analysis is not running."


#: The page's statement of :func:`~katra.sources.clean_system_name`.
#: A fixed sentence, so a refusal never echoes the name it refused.
_NAME_REFUSED = (
    f"Use an analysis name of at most {MAX_SYSTEM_NAME_CHARS} characters, on one"
    f" line, with no {REFUSED_CHARACTER_KINDS} characters."
)


def _as_v1(field: str) -> Any:
    """The field ``POST /v1/jobs`` declares, its bounds and strictness with it.

    Typed ``Any`` as :func:`pydantic.Field` is, so a model can take it as a
    default.
    """
    return JobSubmission.model_fields[field]


class _Submission(BaseModel):
    """The body of ``POST /analyze``, and the one statement of the keys it takes.

    Each field that ``POST /v1/jobs`` also takes is the field
    :class:`~katra.api.JobSubmission` declares, so a malformed value of
    such a field gets one sentence on both routes. ``POST /v1/jobs`` also
    refuses ``questions: true``, any ``answers_from`` and a ``links`` list
    that is not empty (ADR 0146). ``name`` is the form's ``system_name``;
    the route reads it with :func:`~katra.sources.clean_system_name`.
    """

    model_config = ConfigDict(extra="forbid")

    sources: list[Source] = _as_v1("sources")
    frameworks: list[FrameworkRequest] = _as_v1("frameworks")
    questions: bool = _as_v1("questions")
    answers_from: str | None = _as_v1("answers_from")
    name: str | None = None
    #: The Owner Files whose text the new job copies (ADR 0119). Only this
    #: route takes them: ``POST /v1/jobs`` has no Files.
    #: :meth:`~katra.job_answers.JobAnswers.owner_file_sources`
    #: refuses more of them than the deployment's source limit.
    owner_files: list[Annotated[str, Field(pattern=OWNER_FILE_ID)]] = Field(
        default_factory=list, max_length=MAX_SOURCES_CEILING
    )
    #: The confirmed readings that the new job takes as ``diagram`` Sources
    #: (ADR 0164). Only this route takes them: ``POST /v1/jobs`` has no
    #: image upload. :meth:`~katra.job_answers.JobAnswers.reading_sources`
    #: refuses more of them than the deployment's source limit.
    readings: list[Annotated[str, Field(pattern=READING_ID)]] = Field(
        default_factory=list, max_length=MAX_SOURCES_CEILING
    )
    #: The Controls the new job copies (ADR 0127). Only this route takes
    #: them: ``POST /v1/jobs`` has no Controls.
    controls: list[Annotated[str, Field(pattern=CONTROL_ID)]] = Field(
        default_factory=list, max_length=MAX_CONTROLS_CEILING
    )


class _AddedFramework(BaseModel):
    """The body of ``POST /add-framework/{run_id}``: the framework that the
    user adds and its options, under the bounds of
    :class:`~katra.api.FrameworkRequest`."""

    model_config = ConfigDict(extra="forbid")

    framework: FrameworkRequest


#: The ``control_scopes`` key of an ``/answer`` body (ADR 0124). Only this
#: route takes it: :class:`~katra.answer_bodies.AnswersSubmission` does not
#: declare the key.
_CONTROL_SCOPES: TypeAdapter[list[ControlScopeEntry]] = TypeAdapter(
    Annotated[list[ControlScopeEntry], Field(max_length=MAX_CONTROLS_CEILING)]
)


def _control_scopes(raw: object) -> list[ControlScopeEntry] | None:
    """Take ``control_scopes`` out of an ``/answer`` body, so the rest of the
    body is the one :func:`read_answers` reads. ``None`` where the body does
    not carry the key. Raises :class:`ValidationError` for a value of the
    wrong shape."""
    if not isinstance(raw, dict) or "control_scopes" not in raw:
        return None
    return _CONTROL_SCOPES.validate_python(raw.pop("control_scopes"))


async def _job_body(request: Request, current: Current) -> object:
    """A job route's body, read by :func:`json_body` under
    :meth:`~webapp.cell.Current.body_limit`."""
    return await json_body(request, current.body_limit())


async def _refusal_words(
    refused: BodyRefused, answers: JobAnswers, run_id: str, owner_id: str
) -> str:
    """The page's words for a refused body.

    A refusal that names a question of the run names it by its label, which
    means something on a page where its six-part key does not; the words
    are the rule's own, which name the submitter's choices, so they are safe
    to show. The run is read only for that label. Every other refusal is the
    reader's own sentence.
    """
    if refused.question is None:
        return str(refused)
    try:
        answerable = await answers.answerable(run_id, owner_id)
    except (NoSuchJob, NotCompleted, Withheld):
        return str(refused)
    question = refused.question
    label = await built_off_loop(
        answerable.record.owner_id,
        lambda: answerable.state().questions.label(question),
    )
    if label is None:
        return str(refused)
    return f'The answer to "{label}" was refused: {refused.reason}'


#: How a run's stream ends: the event of its last frame. ``first_run.js``
#: listens for each one.
EndFrame = Literal[
    "failed", "questions", "done", "rejected", "stopped", "continuing", "continued"
]


def _count_answer_post(request: Request) -> None:
    """Count one post of the caller's account on the ``answer_posts`` row of
    the limiter, or refuse it past the row's bound (ADR 0151). The row counts
    the account, not the address, so one account cannot spread its posts
    over many addresses."""
    count_or_refuse(
        request,
        "answer_posts",
        caller_of(request).account.owner_id,
        "Too many answers sent. Wait a minute, then send again.",
    )


def _owned_by_viewer(record: JobRecord, request: Request) -> bool:
    """Whether the account of ``request``'s caller owns ``record``. The page
    continues a pause that asks nothing only for its owner."""
    return owns(caller_of(request), record.owner_id)


def _failure_words(record: JobRecord, brand: str) -> str:
    """The words of a failed job on its pages: the words of the failure that
    it stores, or :data:`~webapp.page_words.FAILED_WORDS` where it stores
    none. An envelope of another schema version holds no selection, so its
    words name no step."""
    failure = record.failure
    if failure is None:
        return FAILED_WORDS
    frameworks = [selection.name for selection in record.frameworks or ()]
    node = None if failure.place is None else failure.place.node
    return failure_line(failure, brand, step_work(node, frameworks))


def _frame(event: EndFrame, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _running_line(
    workspace: Workspace, record: JobRecord
) -> Callable[[Sequence[JobEvent]], dict[str, object]]:
    """The progress line reader of ``record``, a job whose page status is
    ``running``."""
    state = await workspace.state(record)
    origin = await run_origin(workspace.store, record, continuing=state.continuing)
    return progress_line(record, state, origin)


async def _stream(
    workspace: Workspace,
    answers: JobAnswers,
    run_id: str,
    progress: Callable[[Sequence[JobEvent]], dict[str, object]] | None,
    *,
    owner_id: str,
    owned_by_viewer: bool,
    brand: str,
    check: Callable[[], Awaitable[StreamClose | None]],
    gone: Callable[[], Awaitable[bool]],
) -> AsyncIterator[str]:
    """Every status event the store records for the job, as it records them,
    then one frame for how it ended. Where ``progress`` is given, each node
    event gets a frame too: the progress line after that node, and no node
    name. The first frame is then the progress line before any node, so the
    bar of a Resumed Job starts at the stage where its parent stopped
    (:func:`webapp.progress.progress_line`).

    The store's event log is the one record of the run. The page acts on its
    end, so the last frame carries what the page shows for it: the questions
    a pause asks, where a report is, why a report is withheld, why a
    description was refused, or why a run failed. The questions frame says
    whether the viewer's account owns the job (``owned_by_viewer``): the page
    continues a pause that asks nothing only for its owner. The failed frame
    names the display name ``brand`` where the job stores a failure. A refusal
    of ``check``, or a client that left (``gone``), ends the stream with no such
    frame.
    """

    def frame(event: JobEvent) -> str | None:
        if event.node is None:
            return event.sse_frame()
        if progress is None:
            return None
        return event.framed(json.dumps(progress([event])))

    if progress is not None:
        yield f"event: node\ndata: {json.dumps(progress([]))}\n\n"
    refused = left = False

    async def checked() -> StreamClose | None:
        nonlocal refused
        last = await check()
        refused = last is not None
        return last

    async def leaves() -> bool:
        nonlocal left
        left = await gone()
        return left

    async for written in event_frames(
        workspace.store, run_id, gone=leaves, frame=frame, check=checked
    ):
        yield written
    if refused or left:
        return
    try:
        record = await job_or_none(answers.envelope(run_id, owner_id))
    except UnreadableSchema as refusal:
        words = refusal_words(refusal, brand)
        yield _frame("failed", {"message": words})
        return
    if record is None:
        return
    if record.waits_to_continue():
        # The service continues the job at once (ADR 0125). The page follows
        # the Resumed Job, or shows the pause with the refusal. A job that no
        # task of this process continues stays paused.
        if workspace.continues(record):
            line = await _running_line(workspace, record)
            yield _frame("continuing", line(record.events))
            await workspace.settled(run_id)
        child = await workspace.store.resumed_by(run_id, record.owner_id)
        if child is not None:
            yield _frame("continued", {"run": child})
            return
    status = record.status
    if status == "awaiting-answers":
        try:
            payload = await answers.questions(run_id, record.owner_id)
        except tuple(REFUSAL_STATUS) as refusal:
            # The response has started, so a refusal is a frame, never a status.
            words = refusal_words(refusal, brand)
            yield _frame("failed", {"message": words})
            return
        not_continued = refusal_key(await workspace.why_not_continued(record))
        yield _frame(
            "questions",
            {"run": run_id, "owned_by_viewer": owned_by_viewer}
            | payload
            | not_continued,
        )
    elif status == "completed":
        # The envelope read above refuses an unreadable record. The frame
        # names why a report is withheld, which
        # :func:`~webapp.workspace.served` does not give.
        try:
            answers.servable(record)
        except Withheld as refusal:
            words = refusal_words(refusal, brand)
            yield _frame("failed", {"message": words})
            return
        yield _frame("done", {})
    elif status == "rejected":
        issues = [
            {"code": issue.code, "message": issue_line(issue.message)}
            for issue in record.validation_issues
        ]
        yield _frame("rejected", {"issues": issues})
    elif status == "stopped":
        yield _frame("stopped", {})
    else:
        yield _frame("failed", {"message": _failure_words(record, brand)})


class FilesUsedEntry(TypedDict):
    """One Source that "Files used" lists: its label and its note."""

    label: str
    note: FilesUsedNote


def _listed_in_files_used(source: Source) -> bool:
    """Whether "Files used" lists ``source``: a copy of an Owner File
    (ADR 0119) or a Source of a confirmed reading (ADR 0162)."""
    return source.owner_file_id is not None or source.reading is not None


def _files_used(sources: Sequence[Source]) -> list[FilesUsedEntry]:
    """The label and the note of each Source that "Files used" lists, in the
    order of the job's own Sources, so a later edit or delete in Files changes
    nothing (ADRs 0119, 0162).

    A Source with a reading notes :data:`READ_FROM_AN_IMAGE`, whether it came
    from a Files image or a direct upload. A copy of a text Owner File notes
    its kind.
    """
    return [
        {
            "label": source.label,
            "note": READ_FROM_AN_IMAGE if source.reading is not None else source.kind,
        }
        for source in sources
        if _listed_in_files_used(source)
    ]


def add_run_routes(app: FastAPI, cell: Cell, workspace: Workspace) -> None:
    """Add the routes of the runs of the workspace to ``app``: the list, the
    read, the stop, the delete and the title of an analysis, the submission,
    the answers, the amendment, the correction and the event stream."""
    streams = EventStreams()

    def no_such_run() -> JSONResponse:
        return json_message(404, "This analysis is no longer available.")

    @app.get("/workspace/runs")
    async def workspace_runs(request: Request) -> Response:
        current = cell.read()
        return JSONResponse(
            await workspace.snapshots(current.answers, granted_owner(request))
        )

    @app.get("/workspace/runs/{run_id}")
    async def workspace_run(run_id: str, request: Request) -> Response:
        """One analysis as the page reopens it: its latest job, with its
        questions where it waits, and its failure where it stopped."""
        current = cell.read()
        answers = current.answers
        store = workspace.store
        record = await job_or_none(answers.owned(run_id, granted_owner(request)))
        if record is None:
            return no_such_run()
        owner_id = record.owner_id
        while (locker := await store.resumed_by(record.id, owner_id)) is not None:
            locked = await store.owned(locker, owner_id)
            if locked is None:
                break
            record = locked
        record = await job_or_none(answers.parsable(record.id, owner_id))
        if record is None:
            return no_such_run()
        state = await workspace.state(record)
        payload = await workspace.snapshot(answers, record, state)
        if state.page_status == "running":
            # A job that runs is a job of this process, so each node of its
            # events is a node of a graph of its selection.
            origin = await run_origin(
                workspace.store, record, continuing=state.continuing
            )
            payload["progress"] = progress_line(record, state, origin)(record.events)
        payload["selection"] = [
            {"name": selection.name, "options": dict(selection.options)}
            for selection in record.whole_frameworks()
        ]
        sources = await store.sources(record.id, owner_id)
        if sources is None:
            await answers.missing(record, "sources")
        # The page lists the copies of Owner Files and the readings under
        # "Files used", so their text stays out of the description.
        payload["description"] = "\n\n".join(
            source.text
            for source in sources
            if source.kind != "answers" and not _listed_in_files_used(source)
        )
        payload["files_used"] = _files_used(sources)
        # Read from the job's copy, so a later edit or delete of a Control
        # changes nothing here (ADR 0127).
        copies = await store.controls(record.id, owner_id)
        if copies is None:
            await answers.missing(record, "controls")
        # A waiting job's questions and its Controls' model come from one
        # read. A job that serves no model leaves its Controls pending.
        asked = None
        if record.status == "awaiting-answers":
            asked = await answers.answerable(
                record.id, owner_id, sources=sources, controls=copies
            )
        elif copies:
            with suppress(NotCompleted, Withheld):
                asked = await answers.answerable(
                    record.id, owner_id, sources=sources, controls=copies
                )
        payload["controls_used"] = controls_used(
            copies,
            record.control_scopes,
            None if asked is None else asked.checkpoint.scope_graph(),
        )
        # While the service continues a job at its pause, the page shows the
        # continue rather than the questions (ADR 0125).
        payload["continuing"] = state.continuing
        if payload["continuing"]:
            asked = None
        payload["error"] = record.error
        payload["failure"] = (
            _failure_words(record, display_name(request))
            if record.status == "failed"
            else None
        )
        payload["issues"] = [
            {"code": issue.code, "message": issue_line(issue.message)}
            for issue in record.validation_issues
        ]
        if asked is not None and record.status == "awaiting-answers":
            payload["questions"] = (
                {"run": record.id, "owned_by_viewer": _owned_by_viewer(record, request)}
                | await answers.payload_of(asked)
                | refusal_key(await workspace.why_not_continued(record))
            )
        return JSONResponse(payload)

    @app.delete("/workspace/runs/{run_id}")
    async def delete_analysis(run_id: str, request: Request) -> Response:
        """Delete every job of the analysis, the newest first, and keep each
        job's usage row (ADR 0066). Refused while a job of it has not ended.
        Where the store keeps a job partway, the ``409`` lists in ``deleted``
        the IDs of the jobs that the route deleted first (ADR 0107)."""
        group = await workspace.analysis(run_id, granted_owner(request))
        if not group:
            return no_such_run()
        if not all(ended(job) for job in group):
            return json_message(409, _STILL_RUNNING)
        deleted: list[str] = []
        caller = caller_of(request)
        for job in reversed(group):
            removed = await audited_delete(
                workspace.store,
                job.id,
                job.owner_id,
                requested_cause(caller, job.owner_id),
            )
            if not isinstance(removed, DeleteRefusal):
                deleted.append(job.id)
            elif removed.reason != "absent":
                # A job of the group started after the check above. The jobs
                # deleted before it stay deleted (ADR 0107).
                message = _STILL_RUNNING
                if deleted:
                    message += f" The app deleted {len(deleted)} of its jobs first."
                return JSONResponse(
                    {"message": message, "deleted": deleted}, status_code=409
                )
        return Response(status_code=204)

    @app.post("/workspace/runs/{run_id}/stop")
    async def stop_analysis(run_id: str, request: Request) -> Response:
        """Stop the run of ``run_id`` that has not ended, or of the job that
        continues it (ADR 0109). The analysis of an added framework is another
        run, and it goes on. The route answers ``204`` once the run ended,
        ``202`` where it still ends, and ``409`` where that run does not run.
        It needs no Deployment, so it stops a run while the cell is empty
        (ADR 0152)."""
        group = await workspace.analysis(run_id, granted_owner(request))
        if not group:
            return no_such_run()
        jobs = {job.id: job for job in group}
        job = jobs[run_id]
        while (later := await workspace.store.resumed_by(job.id, job.owner_id)) in jobs:
            job = jobs[later]
        if ended(job) or not await workspace.stop([job.id]):
            return json_message(409, _NOT_RUNNING)
        group = await workspace.analysis(job.id, granted_owner(request))
        stopped = all(ended(one) for one in group if one.id == job.id)
        return Response(status_code=204 if stopped else 202)

    @app.put("/workspace/runs/{run_id}/title")
    async def rename_analysis(run_id: str, request: Request) -> Response:
        """Write the title on every job of the analysis (ADR 0106). A blank
        title removes it, and the list shows the system name again."""
        current = cell.read()
        body = await _job_body(request, current)
        sent = body.get("title") if isinstance(body, dict) else None
        if not isinstance(sent, str):
            return json_message(400, _NAME_REFUSED)
        try:
            title = clean_system_name(sent)
        except ValueError as refused:
            # The reasons of the rule name a bound or a character class, never
            # the text it refused.
            return json_message(422, f"The title {refused}.")
        group = await workspace.analysis(run_id, granted_owner(request))
        if not group:
            return no_such_run()
        for job in group:
            await workspace.store.set_title(job.id, job.owner_id, title)
        return JSONResponse({"title": title})

    @app.post("/analyze")
    async def analyze(request: Request) -> Response:
        current = cell.read()
        answers = current.answers
        # A schema refusal says the sentence /v1 answers with: each field and
        # rule it names, and never a value the submitter sent.
        submission = await model_body(
            request,
            _Submission,
            current.body_limit(),
            fields_refusal(
                _Submission,
                "Expected a JSON body with a 'sources' list and a 'frameworks'"
                " list naming frameworks this install carries.",
                refusal_text,
            ),
        )
        try:
            name = clean_system_name(submission.name)
        except ValueError:
            return json_message(400, _NAME_REFUSED)
        # The steps are the one submission's (:meth:`JobAnswers.submit`); this
        # route maps a selection refusal to the page's status, and a handler
        # answers each other refusal. The room is made around the whole
        # submission, so a refused body deletes nothing.
        try:
            owner_id = granted_owner(request)
            async with workspace.make_room(owner_id):
                started = await answers.submit(
                    owner_id,
                    Submission(
                        sources=submission.sources,
                        frameworks=submission.frameworks,
                        system_name=name,
                        questions=submission.questions,
                        answers_from=submission.answers_from,
                        owner_files=submission.owner_files,
                        readings=submission.readings,
                        controls=submission.controls,
                    ),
                    start=workspace.start(
                        current.deadline_seconds, answers, display_name(request)
                    ),
                    caller_role=caller_of(request).role,
                )
        except SelectionError as exc:
            # The framework or option the refusal names, never a value sent.
            # A restricted framework and one that the install does not carry
            # get this one 422 (ADR 0148).
            return json_message(422, refusal_text(exc))
        return JSONResponse(
            {"run": started.job_id, "removed_emoji": started.removed_emoji}
        )

    @app.post("/answer/{run_id}")
    async def answer(run_id: str, request: Request) -> Response:
        """Answer a run's questions, and start the run that resumes from it.

        The run answered is a paused one or a finished one. The new run starts
        at ``prepare`` from what that run reached, so nothing is extracted
        again. An empty answer list continues a paused run without answers; a
        finished run has nothing to continue. A save answers with the
        new revision. ``control_scopes`` states the resolution of each Control
        a paused run copied (ADR 0124).
        """
        _count_answer_post(request)
        current = cell.read()
        answers = current.answers
        raw = await _job_body(request, current)
        try:
            control_scopes = _control_scopes(raw)
        except ValidationError as refused:
            return json_message(400, refusal_text(refused))
        try:
            submitted = read_answers(raw)
        except BodyRefused as refused:
            message = await _refusal_words(
                refused, answers, run_id, granted_owner(request)
            )
            if refused.over_a_bound:
                message += ". Save your answers in parts, then run the follow-up."
            return json_message(400, message)
        owner_id = granted_owner(request)
        # A save starts no job, so it needs no room.
        room = (
            nullcontext()
            if submitted.save
            else workspace.make_room(owner_id, answering=run_id)
        )
        async with room:
            outcome = await answers.answer(
                run_id,
                owner_id,
                submitted,
                start=workspace.start(
                    current.deadline_seconds, answers, display_name(request)
                ),
                caller_role=caller_of(request).role,
                control_scopes=control_scopes,
            )
        if isinstance(outcome, Started):
            return JSONResponse({"run": outcome.job_id})
        if isinstance(outcome, DraftSaved):
            # A draft runs nothing and uses no follow-up (ADR 0070).
            return JSONResponse(
                {
                    "saved": True,
                    "revision": outcome.revision,
                    "draft": draft_answers(outcome.draft),
                }
            )
        # A save runs no model: the answers go onto the paused run, and the
        # list is read again off the model with them in.
        return JSONResponse({"run": run_id} | await answers.questions(run_id, owner_id))

    @app.post("/amend/{run_id}")
    async def amend(run_id: str, request: Request) -> Response:
        """Extract a paused run's description again with an amendment (ADR 0072).

        The new run reads the paused run's sources with the amendment added,
        pauses again, and carries the paused run's answers.
        """
        _count_answer_post(request)
        current = cell.read()
        answers = current.answers
        try:
            amendment = read_amendment(await _job_body(request, current))
        except BodyRefused as refused:
            return json_message(400, str(refused))
        owner_id = granted_owner(request)
        async with workspace.make_room(owner_id, answering=run_id):
            started = await answers.amend(
                run_id,
                owner_id,
                amendment.text,
                revision=amendment.revision,
                start=workspace.start(
                    current.deadline_seconds, answers, display_name(request)
                ),
                caller_role=caller_of(request).role,
            )
        return JSONResponse(
            {"run": started.job_id, "removed_emoji": started.removed_emoji}
        )

    @app.post("/add-framework/{run_id}")
    async def add_framework(run_id: str, request: Request) -> Response:
        """Start the **Linked Job** that analyses a finished run under a
        framework that the run did not select (ADR 0054). The run keeps its
        report, its answers and its own follow-up."""
        _count_answer_post(request)
        current = cell.read()
        answers = current.answers
        added = await model_body(
            request,
            _AddedFramework,
            current.body_limit(),
            fields_refusal(
                _AddedFramework,
                "Expected a JSON body with a 'framework' to add.",
                refusal_text,
            ),
        )
        owner_id = granted_owner(request)
        try:
            async with workspace.make_room(owner_id, answering=run_id):
                started = await answers.add_framework(
                    run_id,
                    owner_id,
                    added.framework,
                    start=workspace.start(
                        current.deadline_seconds, answers, display_name(request)
                    ),
                    caller_role=caller_of(request).role,
                )
        except SelectionError as exc:
            # As at ``/analyze``: a restricted framework and one that the
            # install does not carry get this one 422 (ADR 0148).
            return json_message(422, refusal_text(exc))
        return JSONResponse({"run": started.job_id})

    @app.get("/events/{run_id}")
    async def events(run_id: str, request: Request) -> Response:
        """The job's status events, as the store records them, until the job
        reaches a terminal status, with the progress line after each node
        event of a job that has not ended."""

        def no_stream() -> Response:
            return PlainTextResponse("no such run", status_code=404)

        current = cell.read()
        record = await job_or_none(
            current.answers.envelope(run_id, granted_owner(request))
        )
        if record is None:
            return no_stream()
        frames = _stream(
            workspace,
            current.answers,
            run_id,
            # A job that ended before this request can be a record of an
            # earlier build, with node names that no graph holds.
            None if ended(record) else await _running_line(workspace, record),
            owner_id=record.owner_id,
            owned_by_viewer=_owned_by_viewer(record, request),
            brand=display_name(request),
            check=partial(check_stream, request, run_id),
            gone=request.is_disconnected,
        )
        try:
            return streams.stream(
                caller_of(request),
                frames,
                headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
            )
        except StreamsFull as full:
            return json_message(429, str(full))

    @app.post("/correct/{run_id}")
    async def correct(run_id: str, request: Request) -> Response:
        """Correct a final report's answers, and run nothing (ADR 0054)."""
        _count_answer_post(request)
        current = cell.read()
        answers = current.answers
        try:
            corrections = read_corrections(await _job_body(request, current))
        except BodyRefused as refused:
            return json_message(
                400,
                await _refusal_words(refused, answers, run_id, granted_owner(request)),
            )
        corrected = await answers.correct(
            run_id,
            granted_owner(request),
            corrections.facts,
            revision=corrections.revision,
        )
        return JSONResponse({"run": corrected.job_id})
