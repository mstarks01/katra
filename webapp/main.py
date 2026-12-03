"""The lite first-run web app — route step 3.

Start it from a clone::

    uv run python webapp/main.py

Its Settings page sets the models and the keys.

It embeds the service in process: its jobs live in a service job store, and
:mod:`katra.job_answers` admits, stores and starts them for this
app as it does for ``/v1``. The store is the one the service's backend
settings select, and ``memory`` where ``KATRA_JOB_STORE`` is unset. It does
not go through the ``/v1`` HTTP surface, so it needs no bearer token and no
CORS, and it runs real models against real prose, because there is no
credential-free path here.
The local workspace provides description entry, grouped questions, and a bounded
session library of analyses and reports. Templates and native JavaScript keep
the frontend dependency-free; the engine remains the reader of answer rules.

The security posture is deliberate throughout:

* The Public Origin decides the network posture (ADR 0141).
  :func:`~katra.network.network_settings` reads the origin, the bind, the
  port, the TLS files and the trusted proxy list from the process
  environment, and a value that it refuses stops the start. By default the
  origin is ``http://localhost:8000`` and the bind is ``127.0.0.1``. The
  ``Host`` check accepts only the host of the origin, and each response of an
  ``https`` origin carries HSTS. Each route needs a Session that a passkey
  login starts (ADR 0139), and a program uses ``/v1``.
* No job input touches model identity. Tier, vendor, model and sampling come
  from the deployment's settings alone. A submission that selected a model
  would be control over what runs and what it costs (A01, LLM10). The Settings
  page changes the settings, and its save runs under the Session, the
  ``Host`` check and the ``Sec-Fetch-Site`` check of every writing route. The
  framework picker is a different thing: it selects which framework analyses the
  text, rather than which model does the analysing. It does change what a
  submission can spend, because each selected framework runs its own nodes. The
  job limits of each account bound that.
* The picker is an allowlist, checked server-side (A01). A submitted name must
  be one this install carries, and a submitted option must satisfy that
  package's own options model, both before an engine exists. The form's
  checkboxes decide nothing: the one submission
  (:meth:`~katra.job_answers.JobAnswers.submit`) re-derives the
  selection from the carried list, so an invented name, a repeated one and a
  reordered pair are refused or normalised rather than reaching the graph.
* The injection point is the whole trust boundary. A report carries the
  submitter's own prose, so every ``<`` is escaped to ``\u003c`` before the JSON
  enters the viewer's ``<script>`` block. Otherwise a description containing
  ``</script>`` closes it, and the rest parses as HTML (A05, LLM05). See
  :func:`~webapp.report_page.render_report`.
* Untrusted text never reaches ``innerHTML`` on any page. It renders as
  ``textContent``, or as constructed DOM nodes, so there is no escape helper to
  forget to call. An escape that a caller forgets fails silently, so no page
  uses one. This is the primary control, and the CSP
  below is defence in depth behind it. The form page is included: a source label
  and a validator message both carry submitter bytes onto it over SSE, and both
  land as text nodes. An uploaded transcript or diagram is a file only inside
  the browser: the page checks its size, decodes it as strict UTF-8 and refuses
  a control character before it keeps the text, and ``/analyze`` receives that
  text as a ``transcript`` or ``diagram`` source in the JSON body. No route takes a file, so
  no file name, content type or multipart body reaches the server.
  Server-side, the two f-string pages escape through
  :func:`~webapp.page.escape`, which is quote-safe, so where a value lands is
  not part of whether the escape is adequate.
* CSRF: each write route, except the back-channel logout, requires
  ``Sec-Fetch-Site: same-origin`` through :func:`~webapp.login.guard`. The header
  is browser-set and unspoofable from script, and it is checked before anything
  else, so a cross-origin caller cannot even start a run. The check is
  :func:`~webapp.page.is_same_origin`, which the two eval-side apps share
  through :func:`~webapp.page.refuse_cross_origin`. That is one spelling of the
  header name and the accepted value, rather than one per endpoint.
* No page here can be framed. Each policy closes ``frame-ancestors``, which does
  not fall back to ``default-src``, however total the rest of the policy reads.
  It is the control the origin check rests on rather than a second opinion about
  it: a press inside somebody else's frame reaches the app as same-origin,
  because it really does come from the app's own page.
* Bounded runs (LLM10). An account runs at most its running-job limit, and
  a submission over it is refused with a message. A submission over the
  install limit on running jobs waits ``queued`` for a free place (ADR 0142).
* A strict nonce CSP on every page. That is ``default-src 'none'`` with a
  per-response nonce for each inline block, and no ``'unsafe-inline'`` anywhere.
  That is why the viewer carries no ``style=""`` attributes and sets generated
  colours through ``element.style.*``, which is a CSSOM write CSP does not
  govern. No page loads an external resource or carries an ``on*=`` handler, so
  ``'none'`` breaks nothing. Each policy grants what its own page does and
  nothing else: the report page reaches only its own origin, to post to
  ``/answer/{run}`` and ``/correct/{run}``, the form page reaches only its own
  origin, through ``connect-src 'self'`` for ``/example``, ``/analyze``,
  ``/answer/{run}``, ``/amend/{run}``, ``/events/{run}`` and
  ``/workspace/runs``, the Settings page reaches only its own origin, to post
  to ``/settings`` and ``/settings/secrets``, and the diagnostic page runs no
  script, so it is granted no ``script-src`` at all. Each page declares what it does as a
  :class:`~webapp.page.Grants`, and the policy follows from the declaration
  rather than from a string this file keeps. A page and its policy are built
  together as a :class:`~webapp.page.RenderedPage` and served through
  :func:`~webapp.page.response`, so serving HTML without its header is
  unspellable rather than merely discouraged.
* ``nosniff``, ``no-referrer`` and ``no-store`` on every response, HTML or not,
  applied by :class:`~webapp.page.SecurityHeaders`. Content sniffing is what
  would let a browser treat ``/example``'s ``text/plain`` prose as something
  else, the referrer policy keeps a run id out of outbound ``Referer`` headers,
  and ``no-store`` keeps a page built by one process out of the cache a later
  process serves into.
"""

from __future__ import annotations

import json
import logging
import logging.config
import os
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    get_args,
)

from fastapi import Depends, FastAPI, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
)

from katra import (
    ConfigError,
    FrameworkName,
)
from katra.account_model import (
    SESSION_IDLE_VAR,
    SESSION_LIFETIME_VAR,
    SessionTimeouts,
    session_timeouts,
)
from katra.answer_state import (
    ANSWER_LIMITS,
)
from katra.assertions import FACET_ANSWERS
from katra.audit import AuditEvent, emit
from katra.authorization import (
    granted_owner,
    held,
)
from katra.config_files import stored_secret
from katra.diagrams import install_reader, reader_fault
from katra.frameworks import package_for
from katra.log_lines import LOG_CONFIG, RequestIds
from katra.model_tiers import ModelTierConfig
from katra.network import HSTS, NetworkSettings, network_settings
from katra.rate_limit import RateLimiter
from katra.secret_key import (
    SECRET_OLD_KEY_FILE_VAR,
    LoadedKeys,
    SecretUnreadable,
    load_keys,
)
from katra.settings_rows import SettingsRows
from katra.settings_variables import build_revision, overridden
from katra.source_requests import SourceRequests
from katra.sources import (
    MAX_SYSTEM_NAME_CHARS,
)
from katra.store_backends import (
    store_lifespan,
)
from katra.system_model import ELEMENT_TYPE_NOUNS
from katra.vendors import (
    CREDENTIAL_MODE_NOTES,
    VendorName,
    missing_sdk,
    vendor_for,
)
from webapp.accounts_page import add_account_routes
from webapp.audiences_page import add_audience_routes
from webapp.audit_page import add_audit_routes, record_read
from webapp.cell import (
    Cell,
    CellEmpty,
    Startup,
    build_startup,
    not_built,
)
from webapp.controls_page import add_control_routes
from webapp.files_page import add_file_routes, file_refusals
from webapp.identity_sources import (
    OidcState,
    add_identity_source_routes,
    report_unreadable_secrets,
)
from webapp.job_refusals import add_refusal_handlers
from webapp.login import (
    Access,
    Answer,
    HostCheck,
    add_login_routes,
    answered,
    caller_of,
    guard,
    open_setup_at_start,
    recovery_number,
    route_row,
    setup_code,
    shown,
)
from webapp.oidc import SourceKeys
from webapp.oidc_login import add_oidc_login_routes
from webapp.own_account import add_own_account_routes
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    BodyUnread,
    Grants,
    RenderedPage,
    SecurityHeaders,
    body_unread,
    client_scripts,
    escape,
    json_body,
    json_message,
    render,
    response,
    script_json,
)
from webapp.page_words import (
    FORM_WORDS,
    island_tables,
)
from webapp.report_page import add_report_routes
from webapp.runs import add_run_routes
from webapp.settings_save import (
    MAX_SAVE_BYTES,
    Refusal,
    SaveConflict,
    Saved,
    SaveRefused,
    apply_save,
    parse_save,
)
from webapp.settings_view import (
    RESET_WORDS,
    build_app_store,
    lost_secrets,
    settings_view,
)
from webapp.uploads import PAGE_SOURCE_LABELS, SOURCE_FORMATS, UPLOAD_ACCEPT
from webapp.workspace import Workspace

if TYPE_CHECKING:
    from uvicorn import Config

logger = logging.getLogger("webapp")

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE = REPO_ROOT / "examples" / "orders.md"


#: The form page calls ``/example``, ``/analyze``, ``/answer/{run}``,
#: ``/amend/{run}``, ``/events/{run}`` and ``/workspace/runs``, so it needs its
#: own origin. ``form-action`` stays closed even though the page carries a
#: ``<form>`` — the submit handler is ``preventDefault()``-ed and posts through
#: fetch, so a navigation away from this form is something going wrong.
_FORM_GRANTS = Grants(script=True, style=True, connect=True)

#: The diagnostic page runs no script and makes no request: it is one style
#: block and static prose. A page that has nothing to authorise should not
#: carry the grant that would authorise one.
_DIAGNOSTIC_GRANTS = Grants(style=True)

#: The Settings page draws its table from the data in the page, and posts a
#: save to ``/settings``.
_SETTINGS_GRANTS = Grants(script=True, style=True, connect=True)

#: An administration page calls its own JSON routes, such as
#: ``/accounts/list`` and the routes that make a Machine Account.
_ACCOUNTS_GRANTS = Grants(script=True, style=True, connect=True)

#: The plain page of a ``member`` while the cell is empty runs only the
#: sidebar script, for "Log out".
_NOT_READY_GRANTS = Grants(script=True, style=True, connect=True)

#: What a work route says to a ``member`` while the cell is empty.
_NOT_READY_WORDS = "Katra is not ready. Ask an administrator."


#: The form page's note for a store that a restart clears. A durable store
#: shows no note.
_MEMORY_STORE_NOTE = (
    "This app keeps your runs in memory, so a restart clears them."
    " To keep them, reset the job store on the Settings page."
)


def _refused_save(found: Sequence[Refusal]) -> JSONResponse:
    return JSONResponse(
        {
            "message": "The settings were not saved.",
            "errors": [{"key": item.key, "message": item.message} for item in found],
        },
        status_code=422,
    )


_RELOAD_MESSAGE = (
    "The settings changed after this page loaded. Reload the page, then make"
    " the change again."
)


async def _rotate_key(settings: SettingsRows, keys: LoadedKeys) -> None:
    """Re-encrypt each stored secret from the key of
    ``KATRA_SECRET_OLD_KEY_FILE`` to the current key where the start loads
    both (ADR 0150). A secret that fails its check
    stops the change, which then changes nothing, and the start goes on."""
    if keys.old is None or keys.current is None:
        return
    try:
        rotated = await settings.rotate(keys.old, keys.current)
    except SecretUnreadable:
        logger.error(
            "the key change did not run: a stored secret fails its check under"
            " the old key, so nothing changed"
        )
        return
    emit(rotated)
    if rotated:
        logger.warning(
            "each stored secret is now under the new key; remove %s",
            SECRET_OLD_KEY_FILE_VAR,
        )


def create_app(
    startup: Startup | None = None,
    workspace: Workspace | None = None,
    env: Mapping[str, str] | None = None,
    build: Callable[[Mapping[str, str]], Startup] = build_startup,
    sources: SourceRequests | None = None,
) -> FastAPI:
    """The ASGI app.

    The collaborators are injectable so the offline lane can drive the app
    without credentials: ``startup`` supplies a stub runner, ``workspace``
    lets a test bound the jobs held or hand the app a store of its own, and
    ``env`` replaces the process environment, ``build`` replaces
    :func:`~webapp.cell.build_startup` for the startup and for each save, and
    ``sources`` replaces the request function of the Identity Sources
    (ADR 0140).

    The process environment gives the store settings, the secret key files
    and the Setup Code (ADR 0153). A secret key file that the app cannot use
    stops the start (:func:`~katra.secret_key.load_keys`). The Deployment
    reads the settings rows of the store under the process environment
    (:func:`~katra.settings_variables.settings_env`).

    The app builds the store and the workspace first, from the process
    environment, before the Deployment and without it (ADR 0093). Without a
    ``workspace``, it builds its store with
    :func:`~webapp.settings_view.build_app_store` from the service's backend
    settings, and an unusable setting raises, also where the Deployment then
    fails to build. Where ``KATRA_JOB_STORE`` is unset, the store is
    ``sql`` on SQLite in the data directory, which the app makes and
    migrates, so a first run needs no setting and keeps its runs
    (ADR 0111). The app logs the store class it built. At startup, before the app
    takes a request, the app always runs
    :func:`~katra.store_backends.store_lifespan` over the store, as
    the service does.

    At its start, the app re-encrypts the stored secrets where it loads an old
    key beside the current key (ADR 0150), builds the cell of the stored
    settings revision, fails each queued job of a disabled account (ADR 0143),
    and gives each free place to the oldest queued job. While it serves, it
    claims a free place every 5 seconds and at once when one of its jobs ends
    (ADR 0153).

    The app holds what the routes run on in one :class:`~webapp.cell.Cell`, as
    ``app.state.cell``. Each request with a Session reads the settings
    revision, and a newer revision builds the cell again, once. A save on the
    Settings page that passes replaces it (ADRs 0093, 0153).
    """
    process_env = os.environ if env is None else env
    # A short KATRA_SETUP_CODE, a KATRA_RECOVERY that is no number and a
    # secret key file that the service cannot use stop the start (ADRs 0138,
    # 0150).
    setup_code(process_env)
    recovery_number(process_env)
    keys = load_keys(process_env)
    network = network_settings(process_env)
    if workspace is None:
        store = build_app_store(process_env)
        logger.info("job store: %s", type(store).__name__)
        workspace = Workspace(store=store)
    tables = workspace.store.account_tables
    audiences = workspace.store.audiences
    settings = workspace.store.settings
    cell = Cell(
        None if startup is None else startup.current(workspace.store, audiences),
        not_built(None) if startup is None else startup,
        process_env,
    )
    gate = Access(
        tables=tables,
        audiences=audiences,
        network=network,
        limiter=RateLimiter(),
        timeouts=session_timeouts(process_env),
        on_revision=lambda revision: load(revision),
    )

    def apply_timeouts(rows: Mapping[str, str]) -> None:
        """Hold the session timeouts of ``rows`` under the process
        environment. A value outside its range takes the strictest value and
        writes an error line (ADR 0152)."""
        gate.timeouts = session_timeouts(overridden(process_env, rows))
        for var in gate.timeouts.refused:
            logger.error(
                "%s is outside its range, so each session takes the strictest"
                " value; correct it on the Settings page",
                var,
            )

    async def load(revision: int) -> None:
        """Build the cell of the stored revision where ``revision`` is newer
        than the cell's, once for each revision, under the cell's lock
        (:func:`~katra.settings_variables.build_revision`). A revision that does
        not build empties the cell (ADR 0153)."""
        nonlocal keys
        if cell.revision is None and startup is not None:
            # An injected startup holds the revision of its first read, and
            # the session timeouts of the rows of that revision.
            stored = await settings.read()
            cell.revision = stored.revision
            apply_timeouts(stored.values)
        if cell.revision is not None and revision <= cell.revision:
            return
        async with cell.lock:
            result = await build_revision(
                settings,
                process_env,
                keys,
                build,
                after=cell.revision,
                error_of=lambda built: built.error,
            )
            if result is None:
                return
            apply_timeouts(result.values)
            keys = result.keys
            built = (
                result.built if result.built is not None else not_built(result.error)
            )
            cell.swap(built, result.env, workspace.store, audiences, result.revision)

    async def not_ready(request: Request, _: Exception | None = None) -> Response:
        """The answer of a route that needs the Deployment while the cell is
        empty (ADR 0152): ``503``. A page answers a caller whose role holds
        ``settings.read`` with the diagnostic page, because that page shows
        the faults of the Settings and sends the caller to the Settings page.
        It answers each other caller with the plain page. Each other route
        answers with the reason ``not-ready``, and its message names the error
        only for a caller whose role holds ``settings.read``. A page is a
        route whose response class is HTML. The plain page and the plain
        message name no vendor, no variable and no error. :func:`ready` and a
        route that finds the cell empty at its read both answer with it."""
        reads_settings = "settings.read" in held(caller_of(request).role)
        route = request.scope.get("route")
        if getattr(route, "response_class", None) is HTMLResponse:
            page = (
                diagnostic_page(cell.startup, cell.env)
                if reads_settings
                else render(
                    _NOT_READY_PAGE,
                    _NOT_READY_GRANTS,
                    script=client_scripts("sidebar.js"),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                )
            )
            return response(shown(page, request), status_code=503)
        words = (
            f"Katra is not ready: {cell.error()}. Repair it on the Settings page."
            if reads_settings
            else _NOT_READY_WORDS
        )
        return JSONResponse({"message": words, "reason": "not-ready"}, status_code=503)

    async def ready(request: Request) -> None:
        """Refuse a route that needs the Deployment while the cell is empty
        (:attr:`~katra.authorization.RouteRow.needs_deployment`). It runs
        after :func:`~webapp.login.guard`."""
        row = route_row(request)
        if cell.empty() and row is not None and row.needs_deployment:
            raise Answer(await not_ready(request))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with store_lifespan(workspace.store, process_env, "web"):
            await open_setup_at_start(tables, gate.rp_id, gate.origin, process_env)
            await _rotate_key(settings, keys)
            await report_unreadable_secrets(tables, keys)
            await load(await settings.revision())
            await workspace.fail_queued_of(
                {
                    account.owner_id
                    for account in await tables.accounts.all_accounts()
                    if account.disabled_at is not None
                }
            )
            async with workspace.claims(cell).running():
                yield

    app = FastAPI(
        title="Katra",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
        dependencies=[Depends(guard), Depends(ready)],
    )
    app.state.cell = cell
    app.state.access = gate

    def keep_keys(made: LoadedKeys) -> None:
        nonlocal keys
        keys = made

    requests = sources if sources is not None else SourceRequests()
    app.state.oidc = OidcState(
        requests=requests,
        source_keys=SourceKeys(requests),
        keys=lambda: keys,
        keep_keys=keep_keys,
    )
    app.exception_handler(Answer)(answered)
    add_login_routes(app)
    add_account_routes(app, workspace.fail_queued_of, workspace.store)
    add_own_account_routes(app)
    add_audit_routes(app)
    add_audience_routes(app, lambda: cell.read().answers.carried_frameworks)
    add_identity_source_routes(app)
    add_oidc_login_routes(app)
    app.add_middleware(HostCheck, host=network.allowed_host)
    app.add_middleware(SecurityHeaders, hsts=HSTS if network.hsts else None)
    app.add_middleware(RequestIds)
    add_refusal_handlers(app)
    app.exception_handler(CellEmpty)(not_ready)
    app.exception_handler(BodyUnread)(body_unread)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """The health check: no credential, no ``Host`` check and no check of
        a dependency (ADR 0141)."""
        return {"status": "ok"}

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
                    script=client_scripts(
                        "sidebar.js",
                        "service_answer.js",
                        "workspace.js",
                        "answer_editor.js",
                        "question_list.js",
                        "text_file.js",
                        "form_controls.js",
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
                    upload_accept=UPLOAD_ACCEPT,
                    page_labels=script_json(PAGE_SOURCE_LABELS),
                    element_type_nouns=script_json(dict(ELEMENT_TYPE_NOUNS)),
                    store_note=""
                    if workspace.store.durable
                    else escape(_MEMORY_STORE_NOTE),
                ),
                request,
            )
        )

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page(request: Request) -> Response:
        """The Settings page. It serves also where the Deployment did not
        build, with the error in a banner."""
        data = settings_view(process_env, await settings.read(), keys, cell.error())
        return response(
            shown(
                render(
                    _SETTINGS_PAGE,
                    _SETTINGS_GRANTS,
                    script=client_scripts(
                        "sidebar.js", "service_answer.js", "settings.js"
                    ),
                    settings=script_json(data),
                    banners=admin_banners(
                        gate.timeouts,
                        cell_empty=False,
                        audit_break=await tables.audit_records.audit_break(),
                        pending_sources=await pending_sources(),
                    ),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                ),
                request,
            )
        )

    @app.post("/settings")
    async def save_settings(request: Request) -> Response:
        """Check a save, write it and swap the cell (ADRs 0093, 0153).

        :func:`~webapp.settings_save.apply_save` runs the save under the lock
        and swaps the cell to the Deployment that its check built. A refused
        save is a 422 that holds one message for each refusal, and a revision
        that moved is a 409; each of them changes nothing. The response holds
        the new page data.
        """
        nonlocal keys
        try:
            save = parse_save(await json_body(request, MAX_SAVE_BYTES))
        except ValueError:
            return json_message(
                400,
                "Expected a JSON object with a 'revision' number, a 'changes'"
                " object and a 'remove' list.",
            )

        def swap(built: Startup, revision: int) -> None:
            cell.swap(built, process_env, workspace.store, audiences, revision)

        try:
            outcome = await apply_save(
                cell.lock,
                settings,
                save,
                process_env=process_env,
                keys=keys,
                actor=caller_of(request).actor,
                build=build,
                swap=swap,
            )
        except OSError as exc:
            logger.error("the secret key could not be made: %s", exc)
            return json_message(
                500, f"The secret key could not be made: {exc.strerror}"
            )
        match outcome:
            case SaveConflict():
                return json_message(409, _RELOAD_MESSAGE)
            case SaveRefused(found):
                return _refused_save(found)
            case Saved(revision, saved_keys, audit):
                keys = saved_keys
                emit(audit)
                logger.info(
                    "settings saved at revision %d: %s",
                    revision,
                    ", ".join([*save.changes, *save.remove]),
                )
                stored = await settings.read()
                apply_timeouts(stored.values)
                return JSONResponse(
                    {"settings": settings_view(process_env, stored, keys, None)}
                )

    @app.delete("/settings/secrets")
    async def reset_secrets(request: Request) -> Response:
        """Clear each vendor key and each client secret, and the stored key ID,
        where no loaded key matches the stored key ID (ADRs 0153, 0154). The
        body types :data:`RESET_WORDS`, and the route's permission needs a
        recent login."""
        body = await json_body(request, MAX_SAVE_BYTES)
        if not isinstance(body, dict) or body.get("confirm") != RESET_WORDS:
            return json_message(400, f"Type '{RESET_WORDS}' to confirm the reset.")
        if not lost_secrets(await settings.read(), keys):
            return json_message(
                409, "A loaded key matches the stored key ID, so no secret is lost."
            )
        emit(await settings.reset_secrets(caller_of(request).actor))
        logger.warning("the lost secrets were reset")
        await load(await settings.revision())
        data = settings_view(process_env, await settings.read(), keys, cell.error())
        return JSONResponse({"settings": data})

    @app.get("/example", response_class=PlainTextResponse)
    async def example() -> Response:
        """The sample description, read from the file the examples also run."""
        return PlainTextResponse(SAMPLE.read_text(encoding="utf-8"))

    async def pending_sources() -> int:
        """How many new identity sources for people wait for a test login."""
        return sum(
            1
            for source in await tables.identity_sources.identity_sources()
            if source.waits_for_test_login
        )

    async def admin_page(template: str, *scripts: str, **fields: str) -> RenderedPage:
        """An administration page with its banners (ADRs 0144, 0145, 0152),
        which reads its data from its own JSON routes."""
        return render(
            template,
            _ACCOUNTS_GRANTS,
            script=client_scripts("sidebar.js", "service_answer.js", *scripts),
            banners=admin_banners(
                gate.timeouts,
                cell_empty=cell.empty(),
                audit_break=await tables.audit_records.audit_break(),
                pending_sources=await pending_sources(),
            ),
            workspace_style=WORKSPACE_STYLE,
            sidebar=SIDEBAR,
            theme=THEME_SCRIPT,
            **fields,
        )

    @app.get("/identity-sources", response_class=HTMLResponse)
    async def identity_sources_page(request: Request) -> Response:
        """The Identity sources page (ADRs 0137, 0144). It reads the sources
        from ``/identity-sources/list``."""
        return response(
            shown(
                await admin_page(
                    _IDENTITY_SOURCES_PAGE,
                    "passkey.js",
                    "recent_login.js",
                    "identity_sources.js",
                ),
                request,
            )
        )

    @app.get("/accounts", response_class=HTMLResponse)
    async def accounts_page(request: Request) -> Response:
        """The Accounts page: each account, and the API Keys of each Machine
        Account (ADRs 0146, 0151)."""
        return response(
            shown(
                await admin_page(
                    _ACCOUNTS_PAGE, "passkey.js", "recent_login.js", "accounts.js"
                ),
                request,
            )
        )

    @app.get("/audit", response_class=HTMLResponse)
    async def audit_page(request: Request) -> Response:
        """The Audit page: the Audit Records of the last 24 hours, its filters,
        the export and the chain check (ADR 0145). The page reads the rows
        from ``/audit/records``."""
        await record_read(request)
        events = script_json(list(get_args(AuditEvent)))
        return response(
            shown(await admin_page(_AUDIT_PAGE, "audit.js", events=events), request)
        )

    @app.get("/accounts/{owner_id}", response_class=HTMLResponse)
    async def account_page(owner_id: str, request: Request) -> Response:
        """The page of one account: its role, its ways in, its sessions and
        the disable (ADRs 0137, 0143). The page holds the escaped account ID,
        and reads the account from ``/accounts/{owner_id}/detail``."""
        return response(
            shown(
                await admin_page(
                    _ACCOUNT_PAGE,
                    "passkey.js",
                    "recent_login.js",
                    "account.js",
                    owner=escape(owner_id),
                ),
                request,
            )
        )

    def own_page(
        template: str, script: str
    ) -> Callable[[Request], Awaitable[Response]]:
        """A page of the caller's own account, which reads its data from a
        JSON route of :mod:`webapp.own_account`."""

        async def page(request: Request) -> Response:
            return response(
                shown(
                    render(
                        template,
                        _ACCOUNTS_GRANTS,
                        script=client_scripts(
                            "sidebar.js",
                            "service_answer.js",
                            "passkey.js",
                            "recent_login.js",
                            script,
                        ),
                        workspace_style=WORKSPACE_STYLE,
                        sidebar=SIDEBAR,
                        theme=THEME_SCRIPT,
                    ),
                    request,
                )
            )

        return page

    app.get("/account", response_class=HTMLResponse)(
        own_page(_OWN_ACCOUNT_PAGE, "own_account.js")
    )
    app.get("/sessions", response_class=HTMLResponse)(
        own_page(_SESSIONS_PAGE, "sessions.js")
    )

    @app.get("/teams", response_class=HTMLResponse)
    async def teams_page(request: Request) -> Response:
        """The Teams page: each Team and its members (ADR 0148)."""
        return response(shown(await admin_page(_TEAMS_PAGE, "teams.js"), request))

    @app.get("/framework-access", response_class=HTMLResponse)
    async def framework_access_page(request: Request) -> Response:
        """The Framework access page: one card for each carried framework,
        with its audience (ADR 0148, #2426 D6)."""
        return response(
            shown(
                await admin_page(_FRAMEWORK_ACCESS_PAGE, "framework_access.js"),
                request,
            )
        )

    add_file_routes(app, cell, workspace.store)
    add_control_routes(app, cell, workspace.store)

    add_run_routes(app, cell, workspace)
    add_report_routes(app, cell, workspace)

    return app


#: The line of the form page where no framework is open to the caller.
_NO_FRAMEWORK = (
    '<p class="problem" id="no-framework" role="status">No framework is open'
    " to your account. Ask an administrator.</p>"
)

#: The attribute of the submit of the form page with no framework open. A
#: hidden submit still submits by the Enter key; a disabled one does not.
_SUBMIT_OFF = " disabled"


def _framework_fields(frameworks: Sequence[FrameworkName]) -> str:
    """The picker: a checkbox per framework that the caller can run, and a
    control per option.

    **Nothing here names a framework or an option.** The rows come from what
    this install carries and the controls from each package's own options
    model, so a package registered later gets its controls without an edit
    here — and a package that needs no options gets a bare checkbox, because
    an empty options model has no fields to walk.

    Every box starts unticked so the submitter chooses the analyses to run. The
    :func:`~katra.selection.resolve_selection` allow-list over the same
    frameworks is what rules on the answer, in
    :meth:`~katra.job_answers.JobAnswers.submit`.
    """
    rows = []
    for name in frameworks:
        options = "".join(
            _option_control(name, field, annotation)
            for field, annotation in _option_fields(name)
        )
        rows.append(
            f'<div class="pick"><label><input type="checkbox" name="framework"'
            f' value="{escape(name)}"> <b>{escape(name)}</b></label>'
            f'<span class="opts">{options}</span></div>'
        )
    return "\n".join(rows)


def _option_fields(name: FrameworkName) -> list[tuple[str, object]]:
    """One ``(field, annotation)`` per option the named package declares."""
    return [
        (field, spec.annotation)
        for field, spec in package_for(name).options.model_fields.items()
    ]


def _option_control(name: FrameworkName, field: str, annotation: object) -> str:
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


def admin_banners(
    timeouts: SessionTimeouts,
    *,
    cell_empty: bool,
    audit_break: int | None,
    pending_sources: int,
) -> str:
    """The banners of an administration page, as markup: one where a session
    timeout is outside its range, one where the Deployment does not load
    (ADR 0152), one where the last chain check found the Audit Record
    ``audit_break`` changed or missing (ADR 0145), and one while a new
    identity source waits for its test login, with the one action that keeps
    it (a Pending Change, ADR 0144). The Settings page shows the error of the
    Deployment in its own banner, so it gives ``cell_empty=False``."""
    banners = []
    if pending_sources:
        banners.append(
            f"New identity sources that wait for a test login: {pending_sources}."
            ' Run it on the <a href="/identity-sources">Identity sources page</a>.'
        )
    if timeouts.refused:
        hours = _minutes(timeouts.lifetime) // 60
        in_force = {
            SESSION_IDLE_VAR: f"{_minutes(timeouts.idle)} minutes idle",
            SESSION_LIFETIME_VAR: f"{hours} hour{'s' * (hours != 1)} in all",
        }
        values = " and ".join(in_force[var] for var in timeouts.refused)
        banners.append(
            "A session timeout is outside its range, so each session takes the"
            f" strictest value: {values}."
            f" Correct {escape(' and '.join(timeouts.refused))} on the"
            ' <a href="/settings">Settings page</a>.'
        )
    if cell_empty:
        banners.append(
            "The Deployment does not load, so no analysis can run. Repair it on"
            ' the <a href="/settings">Settings page</a>.'
        )
    if audit_break is not None:
        banners.append(
            f"The audit chain breaks at record {int(audit_break)}: a record changed"
            " or went missing outside Katra. Compare the records with the copy"
            ' in your log system, and check the chain again on the <a href="/audit">'
            "Audit page</a>."
        )
    return "".join(
        f'<div class="problem" role="status">{banner}</div>' for banner in banners
    )


def _minutes(span: timedelta) -> int:
    return int(span.total_seconds()) // 60


def diagnostic_page(state: Startup, env: Mapping[str, str]) -> RenderedPage:
    """The fail-closed page that replaces the form when config is unusable.

    Carries the raised message (safe by construction — these errors name the
    variable, never its value), the vendor the config selects, and that vendor's
    **full** required set with the unset ones marked. Presence only.

    There is no retry button, deliberately: an environment variable cannot
    change inside a running process. The page sends the user to the Settings
    page, whose save that passes fills the cell, and names a restart for a
    variable of the process environment.
    """
    return render(
        _DIAGNOSTIC_PAGE,
        _DIAGNOSTIC_GRANTS,
        message=escape(str(state.error)),
        vendors=_vendor_sections(state.tiers, env),
    )


def _vendor_sections(tiers: ModelTierConfig | None, env: Mapping[str, str]) -> str:
    """Each bound vendor's declared mode and required variables, set or unset.

    ``required_env_vars`` comes from the same registry entry that performs the
    check, so this cannot drift from what actually failed — and it lists the
    vendor's *whole* set, because ``Vendor._require`` raises on the first
    missing one and a reader would otherwise discover them one restart at a
    time.

    **Bound to the tiers a node points at.** A tier no node points at builds no
    adapter and needs no credential, so listing every tier would show a
    deployment whose unused ``review`` tier names a second vendor that vendor's
    variables marked NOT SET and its client library to install. None of it is
    needed, and the page is the one surface where being wrong about that sends
    an operator on a detour. ``ModelTierConfig.bound_vendors`` is the reader the
    build uses, so the two cannot disagree again.

    The mode is **reported, never resolved**. Under a mode that passes no
    credential material, the only way to find out whether an identity exists is
    to ask for one — which is a network call on page render, and it reaches the
    instance metadata service. So this page says what the deployment declared
    and what the platform has to supply, and leaves the answer to a run.

    The client library a vendor's provider needs is reported beside its
    variables, from the same table the build-time gate reads. Without that row
    the page would mark every variable "set" while the run still failed at bind
    time, which is exactly the drift this section exists not to have.
    """
    if tiers is None:
        # Covers both "the file is broken" and the ordinary first-run case where
        # it is fine but selects nothing. Which variables to set is a question
        # only a chosen vendor can answer, and guessing one here would reinstate
        # the privileged default the config deliberately does not ship.
        return (
            "<p>No vendor is selected yet, so there is nothing to report "
            "required variables for — which ones you need depends on which "
            "vendor you pick. Resolve the error above first.</p>"
        )
    sections = []
    for vendor in tiers.bound_vendors:
        mode = tiers.credential_mode(vendor)
        items = "\n".join(
            _env_var_item(var, _is_set(env, var))
            for var in vendor_for(vendor).required_env_vars(mode)
        )
        sections.append(
            f"<h3>{escape(vendor)}</h3>\n"
            f"<p>Credential mode: <code>{escape(mode.value)}</code>. "
            f"{escape(CREDENTIAL_MODE_NOTES[mode])}</p>\n"
            f"<ul>{items}{_sdk_item(vendor)}</ul>"
        )
    return "\n".join(sections)


def _sdk_item(vendor: VendorName) -> str:
    """One row for the client library this vendor needs, or nothing.

    A vendor whose provider needs no library gets no row: an empty statement
    reads as a missing one, and the section is a list of what an operator has
    to arrange.
    """
    sdk = vendor_for(vendor).sdk
    if sdk is None:
        return ""
    installed = missing_sdk(vendor) is None
    css_class, label = ("set", "installed") if installed else ("not", "NOT INSTALLED")
    return (
        f"<li><code>{escape(sdk.module)}</code> "
        f'<span class="{css_class}">{label}</span> — '
        f"<code>pip install katra[{escape(sdk.extra)}]</code></li>"
    )


def prepare_diagram_reader() -> None:
    """Install the diagram reader's packages where the reader cannot read a
    valid flowchart, then read one again (ADR 0122).

    Where the second reading also fails, it logs a warning that names the
    fault, and it returns, so the app still starts: a job with no diagram
    does not need the reader.
    """
    if reader_fault() is None:
        return
    logger.info("installing the diagram reader's packages")
    install_reader()
    if fault := reader_fault():
        logger.warning("the diagram reader cannot read a diagram Source: %s", fault)


def _is_set(env: Mapping[str, str], var: str) -> bool:
    """Whether ``env`` sets ``var``, or holds the stored secret of ``var``
    (:func:`~katra.config_files.stored_secret`)."""
    return stored_secret(env, var) is not None or bool(env.get(var, "").strip())


def _env_var_item(var: str, is_set: bool) -> str:
    """One variable's row — presence only, never the value (OWASP A09)."""
    css_class, label = ("set", "set") if is_set else ("not", "NOT SET")
    return (
        f'<li><code>{escape(var)}</code> <span class="{css_class}">{label}</span></li>'
    )


_STYLE = """
  :root { color-scheme: light dark; }
  body { font: 15px/1.55 system-ui, sans-serif; max-width: 46rem;
         margin: 3rem auto; padding: 0 1.25rem; }
  h1 { font-size: 20px; margin-bottom: .25rem; }
  h2 { font-size: 17px; margin-top: 1.75rem; }
  h3 { font-size: 15px; font-family: ui-monospace, monospace; margin-bottom: .3rem; }
  .sub { opacity: .7; margin-top: 0; }
  .problem { border-left: 3px solid #c00; padding: .5rem .75rem; margin: 1rem 0; }
  .not { color: #c00; font-weight: 600; }
  .set { opacity: .6; }
"""

_FORM_PAGE = (Path(__file__).parent / "workspace.html").read_text(encoding="utf-8")
_SETTINGS_PAGE = (Path(__file__).parent / "settings.html").read_text(encoding="utf-8")
_ACCOUNTS_PAGE = (Path(__file__).parent / "accounts.html").read_text(encoding="utf-8")
_IDENTITY_SOURCES_PAGE = (Path(__file__).parent / "identity_sources.html").read_text(
    encoding="utf-8"
)
_NOT_READY_PAGE = (Path(__file__).parent / "not_ready.html").read_text(encoding="utf-8")
_ACCOUNT_PAGE = (Path(__file__).parent / "account.html").read_text(encoding="utf-8")
_AUDIT_PAGE = (Path(__file__).parent / "audit.html").read_text(encoding="utf-8")
_TEAMS_PAGE = (Path(__file__).parent / "teams.html").read_text(encoding="utf-8")
_FRAMEWORK_ACCESS_PAGE = (Path(__file__).parent / "framework_access.html").read_text(
    encoding="utf-8"
)
_OWN_ACCOUNT_PAGE = (Path(__file__).parent / "own_account.html").read_text(
    encoding="utf-8"
)
_SESSIONS_PAGE = (Path(__file__).parent / "sessions.html").read_text(encoding="utf-8")

#: The question toggle. Every install can pause: one with no catalog asks its
#: early questions and no link question.
_QUESTIONS_FIELD = """<p class="ask-option"><label><input type="checkbox" id="ask" name="ask" checked>
    Ask me questions to make the report better.</label></p>"""

_DIAGNOSTIC_PAGE = (
    """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>First run — configuration problem</title><style nonce="__CSP_NONCE__">"""
    + _STYLE
    + """</style></head>
<body>
<h1>The engine could not start</h1>
<p class="sub">No analysis can run until this is fixed, so the form is not shown.</p>
<div class="problem"><code><!--message--></code></div>
<h2>What this vendor needs</h2>
<!--vendors-->
<p>Correct the setting on the <a href="/settings">Settings page</a>. A save
that passes starts the engine with no restart. A variable of the process
environment changes only at a restart: set it, then <b>restart the app</b> with
<code>uv run python webapp/main.py</code>.</p>
<p>The full setup is <code>docs/First-Run.md</code> step 2; the vendor tables are
in <code>docs/Configuration.md</code>, under "Models and vendors".</p>
</body></html>
"""
)


def server_config(app: FastAPI, network: NetworkSettings) -> Config:
    """The ``uvicorn`` configuration that serves ``app`` under ``network``.

    The server listens on the bind and the port, and serves TLS where
    ``network`` holds the context of the app's own TLS (ADR 0141). The
    ``uvicorn`` ``proxy_headers`` are off: no forwarded header sets the
    scheme, the host or the client address. No ``log_config``, so ``uvicorn``
    keeps the JSON handler of the root logger.
    """
    from uvicorn import Config

    tls = network.tls
    return Config(
        app,
        host=network.bind,
        port=network.port,
        proxy_headers=False,
        log_level="warning",
        log_config=None,
        ssl_context_factory=None if tls is None else lambda config, default: tls,
    )


if __name__ == "__main__":
    from uvicorn import Server

    logging.config.dictConfig(LOG_CONFIG)
    logging.captureWarnings(True)
    try:
        web_app = create_app()
    except (ConfigError, ValueError) as exc:
        logger.critical("the web app did not start: %s", exc)
        raise SystemExit(1) from None
    network = web_app.state.access.network
    logger.info(
        "web app: bind %s, port %d, Public Origin %s",
        network.bind,
        network.port,
        network.origin,
    )
    prepare_diagram_reader()
    Server(server_config(web_app, network)).run()
