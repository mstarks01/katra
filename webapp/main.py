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
  port, the TLS files, the TLS termination and the trusted proxy list from
  the process environment, and a value that it refuses stops the start. By
  default the origin is ``http://localhost:8000`` and the bind is
  ``127.0.0.1``. The ``Host`` check accepts only the host of the origin,
  and each response of an ``https`` origin carries HSTS. Each route needs a
  Session that a passkey login starts (ADR 0139), and a program uses
  ``/v1``.
* No job input touches model identity. Tier, vendor, model and sampling come
  from the deployment's settings alone. A submission that selected a model
  would be control over what runs and what it costs (A01, LLM10). The Settings
  page changes the settings, and its save runs under the Session, the
  ``Host`` check and the ``Sec-Fetch-Site`` check of every writing route. The
  framework picker is a different thing: it selects which framework analyses the
  text, rather than which model does the analysing. It does change what a
  submission can spend, because each selected framework runs its own nodes. The
  job limits of each account bound that.
* The picker is an allow list, checked server-side (A01). A submitted name must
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
  uses one. This is the primary control, and the CSP below is defence in depth
  behind it. The form page is included: a source label and a validator message
  both carry submitter bytes onto it over SSE, and both land as text nodes. An
  uploaded transcript or diagram is a file only inside the browser: the page
  checks its size, decodes it as strict UTF-8 and refuses a control character
  before it keeps the text, and ``/analyze`` receives that text as a
  ``transcript`` or ``diagram`` source in the JSON body. No route takes a file,
  so no file name, content type or multipart body reaches the server.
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
  to ``/settings``, ``/settings/check`` and ``/settings/secrets``, and the
  not-ready page and the diagnostic page reach only their own origin, for
  "Log out" in the sidebar.
  Each page declares what it does as a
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

import asyncio
import logging
import logging.config
import os
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import Depends, FastAPI, Request

from katra import ConfigError
from katra.account_model import session_timeouts
from katra.cargo_build import NO_CARGO, build_program
from katra.diagrams import install_reader, reader_fault
from katra.host_needs import (
    Need,
    build_needs,
    diagram_needs,
    image_needs,
    reader_status,
    start_warning,
)
from katra.image_reading import Decoder
from katra.images import DECODER, decode_image
from katra.install_paths import DEFAULT_IMAGE_DECODER_DIR, DEFAULT_RULE_ENGINE_DIR
from katra.log_lines import LOG_CONFIG, BrandLines, RequestIds
from katra.network import HSTS, NetworkSettings, network_settings
from katra.rate_limit import RateLimiter
from katra.rego_rules import RULE_ENGINE, RULE_ENGINE_FLAGS
from katra.secret_key import load_keys
from katra.source_requests import SourceRequests
from katra.store_backends import store_lifespan
from katra.view_frameworks import log_view_faults
from webapp.accounts_page import add_account_routes
from webapp.admin_pages import add_admin_page_routes
from webapp.analysis_form import add_form_routes
from webapp.audiences_page import add_audience_routes
from webapp.audit_page import add_audit_routes
from webapp.cell import Cell, Startup, build_startup, not_built
from webapp.controls_page import add_control_routes
from webapp.deployment_settings import DeploymentSettings, add_settings_routes
from webapp.files_page import add_file_routes
from webapp.frameworks_page import add_frameworks_routes
from webapp.identity_sources import OidcState, add_identity_source_routes
from webapp.image_files import add_image_file_routes
from webapp.job_refusals import add_refusal_handlers
from webapp.login import (
    Access,
    Answer,
    HostCheck,
    add_login_routes,
    guard,
    guard_answer,
    open_setup_at_start,
    recovery_number,
    route_row,
    setup_code,
)
from webapp.not_ready_page import add_not_ready_handler, not_ready
from webapp.oidc import LogoutTokenIds, SourceKeys
from webapp.oidc_login import add_oidc_login_routes
from webapp.own_account import add_own_account_routes
from webapp.page import BodyUnread, SecurityHeaders, body_unread
from webapp.report_page import add_report_routes
from webapp.runs import add_run_routes
from webapp.settings_view import build_app_store
from webapp.sign_in_page import add_sign_in_routes
from webapp.workspace import Workspace

if TYPE_CHECKING:
    from uvicorn import Config

logger = logging.getLogger("webapp")


def create_app(
    startup: Startup | None = None,
    workspace: Workspace | None = None,
    env: Mapping[str, str] | None = None,
    build: Callable[[Mapping[str, str]], Startup] = build_startup,
    sources: SourceRequests | None = None,
    image_decoder: Decoder = decode_image,
) -> FastAPI:
    """The ASGI app.

    The collaborators are injectable so the offline lane can drive the app
    without credentials: ``startup`` supplies a stub runner, ``workspace``
    lets a test bound the jobs held or hand the app a store of its own, and
    ``env`` replaces the process environment, ``build`` replaces
    :func:`~webapp.cell.build_startup` for the startup and for each save, and
    ``sources`` replaces the request function of the Identity Sources
    (ADR 0140), and ``image_decoder`` replaces the sandbox decode of an
    image.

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
    if network.plain_http_warning is not None:
        logger.warning("%s", network.plain_http_warning)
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
        on_revision=lambda revision: deployment_settings.load(revision),
    )
    deployment_settings = DeploymentSettings(
        rows=settings,
        process_env=process_env,
        keys=keys,
        cell=cell,
        gate=gate,
        build=build,
        startup=startup,
        store=workspace.store,
        audiences=audiences,
    )

    async def ready(request: Request) -> None:
        """Refuse a route that needs the Deployment while the cell is empty
        (:attr:`~katra.authorization.RouteRow.needs_deployment`). It runs
        after :func:`~webapp.login.guard`."""
        row = route_row(request)
        if cell.empty() and row is not None and row.needs_deployment:
            raise Answer(await not_ready(cell, request))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with store_lifespan(workspace.store, process_env, "web"):
            await open_setup_at_start(tables, gate.rp_id, gate.origin, process_env)
            # Apart from the Deployment, so no page loads one where none builds.
            await asyncio.to_thread(log_view_faults)
            await deployment_settings.start()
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
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
        dependencies=[Depends(guard), Depends(ready)],
    )
    app.state.cell = cell
    app.state.access = gate

    requests = sources if sources is not None else SourceRequests()
    app.state.oidc = OidcState(
        requests=requests,
        source_keys=SourceKeys(requests),
        logout_ids=LogoutTokenIds(),
        keys=deployment_settings.keys,
        keep_keys=deployment_settings.keep_keys,
    )
    app.exception_handler(Answer)(guard_answer)
    add_login_routes(app)
    add_account_routes(app, workspace.fail_queued_of, workspace.store)
    add_own_account_routes(app)
    add_audit_routes(app)
    add_audience_routes(app)
    add_identity_source_routes(app)
    add_oidc_login_routes(app)
    app.add_middleware(HostCheck, host=network.allowed_host)
    app.add_middleware(SecurityHeaders, hsts=HSTS if network.hsts else None)
    # Each log line of the app names the brand that the cell holds (#2726).
    app.add_middleware(BrandLines, brand=lambda: cell.brand)
    app.add_middleware(RequestIds)
    add_refusal_handlers(app)
    add_not_ready_handler(app, cell)
    app.exception_handler(BodyUnread)(body_unread)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """The health check: no credential, no ``Host`` check and no check of
        a dependency (ADR 0141)."""
        return {"status": "ok"}

    add_form_routes(app, cell, workspace)
    add_settings_routes(app, deployment_settings, gate)
    add_frameworks_routes(app, deployment_settings)
    add_sign_in_routes(app, deployment_settings)
    add_admin_page_routes(app, cell, gate)
    add_file_routes(app, cell, workspace.store)
    add_image_file_routes(app, cell, workspace.store, decode=image_decoder)
    add_control_routes(app, cell, workspace.store)

    add_run_routes(app, cell, workspace)
    add_report_routes(app, cell, workspace)

    return app


def prepare_programs() -> None:
    """Log the limits of the diagram reader on this host, prepare the
    diagram reader, the image decoder and the rule engine, then log one warning
    that names each unmet need of the host with its fix, where one is not met."""
    logger.info("%s", reader_status())
    unmet = {
        "image upload": prepare_image_decoder(),
        "the diagram reader": prepare_diagram_reader(),
        "analysis": prepare_rule_engine(),
    }
    if warning := start_warning(unmet):
        logger.warning("%s", warning)


def prepare_diagram_reader() -> tuple[Need, ...]:
    """Install the diagram reader's packages and build its bundle where the
    reader cannot read a valid flowchart, then read one again (ADR 0122).

    Where the second reading also fails, it logs a warning that names the
    fault, and it returns the unmet needs of the reader, so the app still
    starts: a job with no diagram does not need the reader.
    """
    if reader_fault() is None:
        return ()
    logger.info("installing and building the diagram reader")
    output = install_reader()
    fault = reader_fault()
    if fault is None:
        return ()
    logger.warning("the diagram reader cannot read a diagram Source: %s", fault)
    return diagram_needs(output)


def prepare_image_decoder() -> tuple[Need, ...]:
    """Build the image decoder (:func:`_build`), and give the unmet needs of
    image upload. The app starts also with no decoder, with image upload off."""
    output = _build("image decoder", DEFAULT_IMAGE_DECODER_DIR, DECODER)
    return image_needs(decoder_built=DECODER.is_file(), build_output=output)


def prepare_rule_engine() -> tuple[Need, ...]:
    """Build the rule engine (:func:`_build`), and give the unmet needs of its
    build. With no engine, the Deployment does not build, so the app serves the
    page that names the fault and runs no analysis (ADR 0187)."""
    output = _build(
        "rule engine", DEFAULT_RULE_ENGINE_DIR, RULE_ENGINE, *RULE_ENGINE_FLAGS
    )
    return build_needs(built=RULE_ENGINE.is_file(), build_output=output)


def _build(name: str, folder: Path, program: Path, *flags: str) -> str:
    """Build ``program`` where cargo is installed, so a program whose source
    changed is built again (ADR 0167), and give the output of a build that
    failed.

    Cargo builds only what changed. Where the build fails, it logs a warning
    that names the reason, and the app runs the program that it has, if any. An
    install with a program and no cargo, such as the container image, logs
    nothing.
    """
    built = program.is_file()
    if not built:
        logger.info("building the %s; a first build can take minutes", name)
    fault = build_program(folder, program, *flags)
    if fault is None:
        return ""
    if not built:
        logger.warning("the %s is not built: %s", name, fault.reason)
    elif fault != NO_CARGO:
        logger.warning(
            "the %s did not build again, so the app runs the one it has: %s",
            name,
            fault.reason,
        )
    return fault.output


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

    from katra.sandbox import set_not_dumpable

    # No other process of the user reads the environment or the memory of
    # the service, the diagram reader among them (ADR 0165).
    set_not_dumpable()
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
    prepare_programs()
    # At Ctrl+C the server shuts down, then sends the signal again, which
    # ends the process as a KeyboardInterrupt. uvicorn.run() catches it too.
    with suppress(KeyboardInterrupt):
        Server(server_config(web_app, network)).run()
