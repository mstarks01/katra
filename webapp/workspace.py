"""The workspace of the web app: the jobs that this process holds, the tasks
that run them and the bound on them, and the form page that submits a new
analysis to them."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Collection, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TypeVar, get_args

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from katra import FrameworkName, FrameworkSelection
from katra.answer_state import ANSWER_LIMITS
from katra.assertions import FACET_ANSWERS
from katra.authorization import caller_of, granted_owner
from katra.frameworks import ElementCategories, framework_display_name, package_for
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
    EnvelopeRead,
    JobRecord,
    PipelineRunner,
    StopSignal,
    WorkStore,
    ended,
    execute_job,
    parent_of,
    readable,
)
from katra.sources import MAX_SYSTEM_NAME_CHARS
from katra.store_backends import audited_delete
from katra.system_model import ELEMENT_TYPE_NOUNS
from webapp.cell import Cell
from webapp.files_page import file_refusals
from webapp.image_files import SELECT_FROM_FILES, form_image_fields, upload_items
from webapp.job_refusals import NOT_STARTED, WorkspaceFull, refusal_message
from webapp.login import shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    brand_of,
    client_scripts,
    escape,
    render,
    response,
    script_json,
)
from webapp.page_words import FORM_WORDS, island_tables
from webapp.uploads import PAGE_SOURCE_LABELS, SOURCE_FORMATS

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

    def start(self, deadline_seconds: float, answers: JobAnswers, brand: str) -> Start:
        """What runs an admitted job on this process's event loop, under
        ``deadline_seconds``. A job keeps the runner, the deadline, the job
        operations and the display name ``brand`` that it got at admission,
        whatever the cell holds later."""

        def run(record: JobRecord, runner: PipelineRunner) -> None:
            stop = StopSignal()
            task = asyncio.create_task(
                self._run(answers, record, runner, deadline_seconds, stop, brand)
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
        brand: str,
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
                await self._continue(answers, record, deadline_seconds, brand)
        finally:
            if self._claims is not None:
                self._claims.wake()

    async def _continue(
        self,
        answers: JobAnswers,
        record: JobRecord,
        deadline_seconds: float,
        brand: str,
    ) -> None:
        """Continue the paused job ``record`` with no own answers, and store
        the page's words for a refusal, which leaves the job paused."""
        try:
            async with self.make_room(answers, record.owner_id, answering=record.id):
                await answers.continue_at_pause(
                    record.id,
                    record.owner_id,
                    start=self.start(deadline_seconds, answers, brand),
                )
        except Exception as refusal:
            words = refusal_message(refusal, brand)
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
            start=self.start(
                current.deadline_seconds, current.answers, cell.brand.name
            ),
            yields=yields,
        )

    def claims(self, cell: Cell) -> Claims:
        """The claims of free places on the Deployment of ``cell``. The end of
        each job of this process wakes them (ADR 0153)."""
        self._claims = Claims(partial(self.claim, cell))
        return self._claims

    async def fail_queued_of(self, owner_ids: Collection[str]) -> None:
        """Fail each queued job of the accounts ``owner_ids`` as
        ``account_disabled``: the disable of
        ADR 0143. A disable calls it, and the start calls it for each disabled
        account before it starts the queued jobs."""
        for job_id, owner_id in await self.store.queued():
            if owner_id in owner_ids and await self.store.fail_queued(
                job_id, "account_disabled"
            ):
                logger.warning("queued job %s failed: account-disabled", job_id)

    async def settled(self, job_id: str) -> None:
        """Wait for the task of ``job_id`` to end, where this process runs
        one. The task of a job that pauses for its Controls alone ends after
        the continue."""
        if (held := self._runs.get(job_id)) is not None:
            await asyncio.wait([held[0]])

    async def state(self, record: EnvelopeRead) -> JobState:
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
            held = [
                job
                for job in await self.store.owned_jobs(owner_id)
                if job.surface == "web"
            ]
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

    async def parent_of(self, record: EnvelopeRead) -> str | None:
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

    async def analysis_roots(self, records: Sequence[EnvelopeRead]) -> dict[str, str]:
        """The root of the analysis of each of ``records``, by job ID: the
        first job of its parent chain.

        ``records`` are every job of one owner. A parent that ``records`` do
        not hold, such as a deleted one, still names the root, so the group
        holds. Each record takes one read of its parent
        (:meth:`parent_of`), so the reads grow with the jobs, not with the
        jobs times the depth of a chain.
        """
        parents = {record.id: await self.parent_of(record) for record in records}
        roots: dict[str, str] = {}
        for record in records:
            path: list[str] = []
            current = record.id
            while current not in roots:
                parent = parents.get(current)
                if parent is None:
                    break
                path.append(current)
                current = parent
            root = roots.get(current, current)
            for job_id in path:
                roots[job_id] = root
            roots.setdefault(record.id, root)
        return roots

    async def analysis(self, job_id: str, owner_id: str) -> list[EnvelopeRead]:
        """Every job of the analysis that holds ``job_id``, oldest first, or
        none where ``owner_id`` holds no job ``job_id``. The group comes from
        the jobs of the job's owner. It reads only the store."""
        try:
            record = await owned_job(self.store, job_id, owner_id)
        except NoSuchJob:
            return []
        return await self._related(record)

    async def _related(self, record: EnvelopeRead) -> list[EnvelopeRead]:
        """Every job of the analysis that holds ``record``, oldest first."""
        records = await self.store.owned_jobs(record.owner_id)
        roots = await self.analysis_roots(records)
        group = roots.get(record.id, record.id)
        return [item for item in records if roots[item.id] == group]

    async def snapshots(
        self, answers: JobAnswers, owner_id: str
    ) -> list[dict[str, object]]:
        """Latest retained job per analysis of ``owner_id``, with its retained
        reports, newest first."""
        records = await self.store.owned_jobs(owner_id)
        roots = await self.analysis_roots(records)
        grouped: dict[str, list[EnvelopeRead]] = {}
        for record in records:
            grouped.setdefault(roots[record.id], []).append(record)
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
        record: EnvelopeRead,
        state: JobState,
        related: list[EnvelopeRead] | None = None,
    ) -> dict[str, object]:
        """Public workspace metadata; descriptions only on the detail route.
        ``state`` is the Job State of ``record``."""
        if related is None:
            related = await self._related(record)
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


#: What a read of a job gives.
_Read = TypeVar("_Read")


async def job_or_none(read: Awaitable[_Read]) -> _Read | None:
    """What ``read`` gives, or ``None`` where the job does not exist or the
    caller's account does not own it (:class:`~katra.job_answers.NoSuchJob`).
    Each other refusal of ``read``, such as
    :class:`~katra.job_answers.UnreadableSchema`, passes through."""
    try:
        return await read
    except NoSuchJob:
        return None


def served(answers: JobAnswers, record: EnvelopeRead) -> bool:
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


UNNAMED_JOB_NAME = "Your system"


def name_of(record: EnvelopeRead) -> str:
    """The name each workspace view shows. The report shows its own
    ``system_name`` and never the title (ADR 0106)."""
    return record.title or record.system_name or UNNAMED_JOB_NAME


def _selection_of(record: EnvelopeRead) -> list[FrameworkSelection]:
    """The selection the record holds: none on an envelope that leaves it out."""
    if isinstance(record, JobRecord) and record.frameworks is not None:
        return record.frameworks
    return []


SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "orders.md"


#: The form page calls ``/example``, ``/analyze``, ``/answer/{run}``,
#: ``/amend/{run}``, ``/events/{run}``, ``/workspace/runs`` and the routes of
#: its diagram readings, so it needs its own origin. It shows the PNG of an
#: image from Files in the review of its reading, so it shows images of its own
#: origin. ``form-action`` stays closed even though the page carries a
#: ``<form>`` — the submit handler is ``preventDefault()``-ed and posts through
#: fetch, so a navigation away from this form is something going wrong.
_FORM_GRANTS = Grants(script=True, style=True, connect=True, image=True)


#: The form page's note for a store that a restart clears. A durable store
#: shows no note.
_MEMORY_STORE_NOTE = (
    "This app keeps your runs in memory, so a restart clears them."
    " To keep them, reset the job store on the Settings page."
)


_FORM_PAGE = (Path(__file__).parent / "workspace.html").read_text(encoding="utf-8")

#: The question toggle. Every install can pause: one with no catalog asks its
#: early questions and no link question.
_QUESTIONS_FIELD = """<p class="ask-option"><label><input type="checkbox" id="ask" name="ask" checked>
    Ask me questions to make the report better.</label></p>"""


def add_form_routes(app: FastAPI, cell: Cell, workspace: Workspace) -> None:
    """Add the form of a new analysis and its sample description to ``app``.
    The form reads the Deployment from ``cell`` and the job store of
    ``workspace``."""

    @app.get("/", response_class=HTMLResponse)
    async def form_page(request: Request) -> Response:
        """The form of a new analysis. The picker offers only the frameworks
        that the caller can run, with no note about the others (ADR 0148).
        With none, the page says so and its submit is disabled, so the Enter
        key submits nothing either."""
        current = cell.read()
        runnable = await current.answers.runnable(
            granted_owner(request), caller_role=caller_of(request).role
        )
        return response(
            shown(
                render(
                    _FORM_PAGE,
                    _FORM_GRANTS,
                    brand=brand_of(request),
                    script=client_scripts(
                        "dom.js",
                        "sidebar.js",
                        "service_answer.js",
                        "passkey.js",
                        "recent_login.js",
                        "confirm_dialog.js",
                        "workspace.js",
                        "answer_editor.js",
                        "question_list.js",
                        "text_file.js",
                        "form_controls.js",
                        "model_diagram.js",
                        "reading_editor.js",
                        "reading_review.js",
                        "form_diagrams.js",
                        "first_run.js",
                    ),
                    account=script_json(caller_of(request).account.owner_id),
                    answer_limits=script_json(dict(ANSWER_LIMITS)),
                    facet_answers=script_json(list(FACET_ANSWERS)),
                    form_words=script_json(island_tables(FORM_WORDS)),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                    frameworks=_framework_fields(runnable),
                    no_framework="" if runnable else _NO_FRAMEWORK,
                    go_state="" if runnable else _SUBMIT_OFF,
                    questions=_QUESTIONS_FIELD,
                    name_limit=str(MAX_SYSTEM_NAME_CHARS),
                    source_limit=str(current.answers.limits.max_total_bytes),
                    source_formats=SOURCE_FORMATS,
                    file_refusals=script_json(
                        file_refusals(
                            current.answers.limits.max_total_bytes,
                            current.max_owner_files,
                        )
                    ),
                    upload_items=upload_items(current),
                    select_from_files=SELECT_FROM_FILES,
                    diagram_images=script_json(form_image_fields(current)),
                    page_labels=script_json(PAGE_SOURCE_LABELS),
                    element_type_nouns=script_json(dict(ELEMENT_TYPE_NOUNS)),
                    store_note=""
                    if workspace.store.durable
                    else escape(_MEMORY_STORE_NOTE),
                ),
                request,
            )
        )

    @app.get("/example", response_class=PlainTextResponse)
    async def example() -> Response:
        """The sample description, read from the file the examples also run."""
        return PlainTextResponse(SAMPLE.read_text(encoding="utf-8"))


#: The line of the form page where no framework is open to the caller.
_NO_FRAMEWORK = (
    '<p class="problem" id="no-framework" role="status">No framework is open'
    " to your account. Ask an administrator.</p>"
)

#: The attribute of the submit of the form page with no framework open. A
#: hidden submit still submits by the Enter key; a disabled one does not.
_SUBMIT_OFF = " disabled"


def categories_json(table: ElementCategories) -> dict[str, object]:
    """A package's table of element categories in the shape that the reading
    editor (``reading_editor.js``) takes."""
    return {
        "categories": [asdict(category) for category in table.categories],
        "types": {kind: asdict(row) for kind, row in table.by_type.items()},
    }


def _categories_attribute(table: ElementCategories | None) -> str:
    """The ``data-element-categories`` attribute of the box of a package, with
    the package's table as JSON, or nothing where the package has no table.
    The review step of the form (``form_diagrams.js``) reads it."""
    if table is None:
        return ""
    return f' data-element-categories="{escape(json.dumps(categories_json(table)))}"'


def _framework_fields(frameworks: Sequence[FrameworkName]) -> str:
    """The picker: a checkbox per framework that the caller can run, and a
    control per option.

    Each box shows the display name of its framework and sends the registry
    name.

    **Nothing here names a framework or an option.** The rows come from what
    this install carries and the controls from each package's own options
    model, so a package registered later gets its controls without an edit
    here — and a package that needs no options gets a bare checkbox, because
    an empty options model has no fields to walk.

    Every box starts unticked so the submitter chooses the analyses to run. The
    :func:`~katra.selection.resolve_selection` allow list over the same
    frameworks is what rules on the answer, in
    :meth:`~katra.job_answers.JobAnswers.submit`.

    The box of a package with element categories carries its table in
    ``data-element-categories`` (:func:`_categories_attribute`).
    """
    rows = []
    for name in frameworks:
        options = "".join(
            option_control(name, field, annotation)
            for field, annotation in _option_fields(name)
        )
        categories = _categories_attribute(package_for(name).element_categories)
        rows.append(
            f'<div class="pick"><label><input type="checkbox" name="framework"'
            f' value="{escape(name)}"{categories}>'
            f" <b>{escape(framework_display_name(name))}</b></label>"
            f'<span class="opts">{options}</span></div>'
        )
    return "\n".join(rows)


def _option_fields(name: FrameworkName) -> list[tuple[str, object]]:
    """One ``(field, annotation)`` per option the named package declares."""
    return [
        (field, spec.annotation)
        for field, spec in package_for(name).options.model_fields.items()
    ]


def option_control(name: FrameworkName, field: str, annotation: object) -> str:
    """One option's ``<select>``, its choices read off the field's own type.

    **A closed set is the only option this app can render.** A package declares
    its options as a Pydantic model and this walks the declaration, so the
    choices offered and the choices accepted are one source rather than two
    that drift. A field annotated as anything but a ``Literal`` raises rather
    than rendering a control that cannot be filled in — the same fail-loud
    :func:`~webapp.report_page.render_report` takes when its template has no
    block to inject into.

    Each choice carries its **JSON** in ``value``, and the page parses it back
    before posting. A level is ``Literal[1, 2, 3]``, so a control posting the
    string ``"1"`` would hand the options model a value of the wrong type and
    turn a filled-in form into a 400.
    """
    choices = get_args(annotation)
    if not choices:
        raise RuntimeError(
            f"framework {name!r} declares option {field!r} as {annotation!r},"
            " which is not a closed set of choices this form can offer"
        )
    rendered = "".join(
        f'<option value="{escape(json.dumps(choice))}">{escape(str(choice))}</option>'
        for choice in choices
    )
    return (
        f'<label> {escape(field)} <select data-framework="{escape(name)}"'
        f' data-option="{escape(field)}">{rendered}</select></label>'
    )
