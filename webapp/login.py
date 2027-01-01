"""The web app's access control: its route table, the one guard on the whole
app, the Setup Code, the passkey login and the Session cookies.

**The route table.** :data:`ROUTES` holds one row for each route, keyed by
method and path (ADR 0149). :func:`guard` is the one dependency of the whole
app. It reads the row of the matched route, and refuses a route with no row.
It refuses each write that the browser did not mark ``Sec-Fetch-Site:
same-origin`` (ADR 0141). Until the first ``administrator`` account exists,
it serves only the setup (ADR 0138). For a ``session`` row it reads the
Session and its Account, and runs :func:`~katra.authorization.authorize`. A
route reads its owner ID only from the grant
(:func:`~katra.authorization.granted_owner`).

**The Setup Code** (ADR 0138). :func:`open_setup_at_start` runs at each
start. With no administrator, and at a start with a ``KATRA_RECOVERY`` number
larger than the stored one, it stores the SHA-256 of a new code. The code is
``KATRA_SETUP_CODE``, or 256 random bits whose ``/setup#code=…`` link goes to
the log. It works for :data:`~katra.account_model.SETUP_CODE_LIFE`, and only
the code of a recovery works while an administrator can log in.

**The passkey login** (ADR 0151). The ``webauthn`` library makes the options
and checks each response. Each challenge is 32 new random bytes in a login
record that the store accepts once. The options require user verification and
a discoverable credential, and ask for no attestation.

**The Session** (ADR 0139). Two ``__Host-`` cookies carry the login:
``__Host-katra-login`` holds a login record ID for 10 minutes, and
``__Host-katra-session`` holds the session ID.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any, Literal, TypedDict

import webauthn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidJSONStructure,
    WebAuthnException,
)
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from katra.account_model import (
    LOGIN_RECORD_LIFE,
    MAX_ACCOUNT_NAME_CHARS,
    MAX_PASSKEYS,
    RECENT_LOGIN,
    SETUP_CODE_LIFE,
    AccountName,
    Actor,
    NewPasskey,
    PasskeyHolder,
    Role,
    SessionTimeouts,
    SessionView,
    TargetKind,
    secret_digest,
)
from katra.account_tables import AccountTables
from katra.audiences import AudienceStore
from katra.audit import AuditEntry, AuditRow, emit
from katra.authorization import (
    Caller,
    Family,
    Grant,
    NotFound,
    ReauthRequired,
    Refusal,
    RouteRow,
    Target,
    Verb,
    authorize,
    caller_of,
    confirm_login,
    held,
    record_refusal,
    refused_attempt,
    stream_check,
)
from katra.jobs import StreamClose
from katra.log_lines import REQUEST_ID
from katra.network import NetworkSettings
from katra.owner_files import FILE_GONE
from katra.passkeys import PasskeyAddRefusal, PasskeyLoginRefusal
from katra.rate_limit import LimitedRoute, RateLimiter, client_address
from webapp.page import (
    BRAND_MARK_PLACEHOLDER,
    BRAND_PLACEHOLDER,
    ICON_PATHS,
    LOGO_PATH,
    NOT_VALID,
    SIDEBAR,
    WORKSPACE_STYLE,
    Grants,
    RenderedPage,
    brand_mark,
    brand_of,
    client_scripts,
    display_name,
    escape,
    is_same_origin,
    model_body,
    render,
    response,
)

logger = logging.getLogger(__name__)

# pyasn1, which webauthn imports, gives its logger a plain-text handler. Its
# lines go up to the root handler instead, which writes JSON (ADR 0145).
logging.getLogger("pyasn1").handlers.clear()

#: The two cookies of a login (ADR 0139).
LOGIN_COOKIE = "__Host-katra-login"
SESSION_COOKIE = "__Host-katra-session"

#: The setting that holds an operator's own Setup Code, and its shortest length.
SETUP_CODE_VAR = "KATRA_SETUP_CODE"
MIN_SETUP_CODE_CHARS = 32
#: The setting whose larger number opens a recovery (ADR 0138).
RECOVERY_VAR = "KATRA_RECOVERY"

#: The algorithms a passkey may use (ADR 0151): ES256, EdDSA and RS256.
PASSKEY_ALGORITHMS = [
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.EDDSA,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]

#: The frame that closes an event stream whose Session ended (ADR 0139).
SESSION_ENDED_FRAME = 'event: session-ended\ndata: {"reason": "session-ended"}\n\n'

#: Why a request is refused, as the page reads it.
Reason = Literal["setup-required", "login-required", "session-ended", "reauth-required"]

#: Why the service refuses a confirm of a recent login (ADR 0139):
#: ``other-account`` names a login of another account than the Session that
#: asked for the confirm, or a Session that ended before the login.
ConfirmRefusal = Literal["other-account"]

#: Why the web app refuses a passkey login, as its ``login_refused`` Audit
#: Record states it. An account cause takes its word from
#: :data:`~katra.sessions.SessionEnd`. The store's login write gives each
#: :data:`~katra.passkeys.PasskeyLoginRefusal`: ``no-way-in`` names a passkey
#: that :func:`katra.passkeys._passkey_logs_in` refuses at that write, or that
#: is gone at that write.
LoginRefusal = Literal["no-web-login", ConfirmRefusal, PasskeyLoginRefusal]

_ID = "{run_id}"


def _work(
    method: str, path: str, verb: Verb, *, open_while_empty: bool = False
) -> tuple[tuple[str, str], RouteRow]:
    """The row of a route of one run, whose path names it ``run_id``."""
    return (method, path), RouteRow(
        credential="session",
        family="work",
        verb=verb,
        target="run_id",
        kind="job",
        open_while_empty=open_while_empty,
    )


#: The method, the path tail and the verb of each route of one target.
_CONTROL_ROUTES: tuple[tuple[str, str, Verb], ...] = (
    ("PUT", "", "change"),
    ("DELETE", "", "delete"),
    ("POST", "/aliases", "change"),
)


#: The method, the path and the verb of each route of an image file and the
#: review of its readings (ADR 0164).
_IMAGE_FILE_ROUTES: tuple[tuple[str, str, Verb], ...] = (
    ("GET", "/workspace/files/{file_id}/image", "read"),
    ("GET", "/files/{file_id}/reading", "read"),
    ("GET", "/workspace/files/{file_id}/readings", "read"),
    ("POST", "/workspace/files/{file_id}/read", "change"),
    ("POST", "/workspace/files/{file_id}/read-again", "change"),
    ("POST", "/workspace/files/{file_id}/readings", "change"),
    ("PUT", "/workspace/files/{file_id}/readings/{reading_id}", "change"),
    ("POST", "/workspace/files/{file_id}/readings/{reading_id}/confirm", "change"),
    ("DELETE", "/workspace/files/{file_id}/readings/{reading_id}", "change"),
)


#: The method and the path of each route of a reading of the analysis form
#: (ADR 0164).
_FORM_READING_ROUTES: tuple[tuple[str, str], ...] = (
    ("POST", "/workspace/readings"),
    ("GET", "/workspace/readings/{reading_id}"),
    ("POST", "/workspace/readings/{reading_id}/read"),
    ("POST", "/workspace/readings/{reading_id}/read-again"),
    ("PUT", "/workspace/readings/{reading_id}"),
    ("POST", "/workspace/readings/{reading_id}/confirm"),
    ("DELETE", "/workspace/readings/{reading_id}"),
)


#: The method, the path and the verb of each route of the Teams tab of the
#: Accounts and Teams page, and of ``/teams``, which leads to the tab.
_TEAM_ROUTES: tuple[tuple[str, str, Verb], ...] = (
    ("GET", "/teams", "read"),
    ("GET", "/teams/list", "read"),
    ("POST", "/teams", "change"),
    ("PUT", "/teams/{team_id}/name", "change"),
    ("PUT", "/teams/{team_id}/members/{owner_id}", "change"),
    ("DELETE", "/teams/{team_id}/members/{owner_id}", "change"),
    ("DELETE", "/teams/{team_id}", "change"),
)

#: The method, the path and the verb of each route of the Frameworks page, and
#: of ``/framework-access``, which leads to the page. A save that changes the
#: carried frameworks also checks ``settings.change`` (ADR 0171).
_RESTRICTION_ROUTES: tuple[tuple[str, str, Verb], ...] = (
    ("GET", "/frameworks", "read"),
    ("GET", "/frameworks/list", "read"),
    ("POST", "/frameworks/check", "change"),
    ("POST", "/frameworks", "change"),
    ("GET", "/framework-access", "read"),
)


#: The route table of the web app (ADR 0149). The table answers for each
#: route of the app, which ``tests/test_route_tables.py`` holds.
ROUTES: dict[tuple[str, str], RouteRow] = {
    ("GET", "/healthz"): RouteRow(credential="probe"),
    ("GET", "/setup"): RouteRow(credential="setup"),
    ("POST", "/setup/options"): RouteRow(credential="setup"),
    ("POST", "/setup/passkey"): RouteRow(credential="setup"),
    ("GET", "/login"): RouteRow(credential="none"),
    ("POST", "/login/options"): RouteRow(credential="none"),
    ("POST", "/login"): RouteRow(credential="login"),
    ("GET", "/login/sources"): RouteRow(credential="none"),
    ("POST", "/login/sources/{source_id}"): RouteRow(credential="none"),
    ("GET", "/login/callback"): RouteRow(credential="login"),
    ("POST", "/logout/backchannel/{source_id}"): RouteRow(credential="logout_token"),
    ("GET", "/logged-out"): RouteRow(credential="none"),
    ("GET", LOGO_PATH): RouteRow(credential="none"),
    **{("GET", path): RouteRow(credential="none") for path in ICON_PATHS.values()},
    ("POST", "/logout"): RouteRow(credential="session"),
    ("POST", "/account/confirm/options"): RouteRow(credential="session"),
    ("POST", "/account/confirm/oidc"): RouteRow(credential="session"),
    ("POST", "/account/passkeys/options"): RouteRow(
        credential="session", family="principals", verb="change", kind="account"
    ),
    ("POST", "/account/passkeys"): RouteRow(
        credential="session", family="principals", verb="change", kind="account"
    ),
    ("PUT", "/account/passkeys/{passkey_id}"): RouteRow(
        credential="session", family="principals", verb="change", kind="account"
    ),
    ("GET", "/account"): RouteRow(credential="session"),
    ("GET", "/account/detail"): RouteRow(credential="session"),
    ("DELETE", "/accounts/{owner_id}/passkeys/{passkey_id}"): RouteRow(
        credential="session",
        family="principals",
        verb="delete",
        target="owner_id",
        kind="account",
    ),
    ("GET", "/sessions"): RouteRow(credential="session"),
    ("GET", "/sessions/list"): RouteRow(credential="session"),
    ("DELETE", "/sessions/{session_id}"): RouteRow(
        credential="session", family="sessions", verb="delete", kind="account"
    ),
    ("DELETE", "/accounts/{owner_id}/sessions"): RouteRow(
        credential="session",
        family="sessions",
        verb="delete",
        target="owner_id",
        kind="account",
    ),
    ("DELETE", "/sessions"): RouteRow(
        credential="session", family="sessions", verb="delete"
    ),
    ("GET", "/"): RouteRow(credential="session", family="work", verb="create"),
    ("GET", "/example"): RouteRow(credential="session", family="work", verb="create"),
    ("POST", "/analyze"): RouteRow(credential="session", family="work", verb="create"),
    # The readings of the analysis form are part of the creation of a job.
    # Each one is the caller's own: the store reads it under the caller's
    # account (ADR 0164).
    **{
        (method, path): RouteRow(credential="session", family="work", verb="create")
        for method, path in _FORM_READING_ROUTES
    },
    ("GET", "/settings"): RouteRow(
        credential="session", family="settings", verb="read"
    ),
    ("POST", "/settings"): RouteRow(
        credential="session", family="settings", verb="change"
    ),
    ("POST", "/settings/check"): RouteRow(
        credential="session", family="settings", verb="change"
    ),
    ("GET", "/sign-in/sessions"): RouteRow(
        credential="session", family="settings", verb="read"
    ),
    ("POST", "/sign-in/sessions/check"): RouteRow(
        credential="session", family="settings", verb="change"
    ),
    ("POST", "/sign-in/sessions"): RouteRow(
        credential="session", family="settings", verb="change"
    ),
    ("POST", "/settings/vendors/{vendor}/test"): RouteRow(
        credential="session", family="settings", verb="change"
    ),
    ("DELETE", "/settings/secrets"): RouteRow(
        credential="session", family="settings", verb="delete"
    ),
    ("GET", "/accounts"): RouteRow(
        credential="session", family="accounts", verb="read"
    ),
    ("GET", "/accounts/list"): RouteRow(
        credential="session", family="accounts", verb="read"
    ),
    ("POST", "/accounts/machines"): RouteRow(
        credential="session", family="accounts", verb="create"
    ),
    ("POST", "/accounts/{owner_id}/api-keys"): RouteRow(
        credential="session", family="api_keys", verb="create"
    ),
    ("DELETE", "/accounts/{owner_id}/api-keys/{key_id}"): RouteRow(
        credential="session", family="api_keys", verb="delete"
    ),
    ("GET", "/accounts/{owner_id}"): RouteRow(
        credential="session", family="accounts", verb="read"
    ),
    ("GET", "/accounts/{owner_id}/detail"): RouteRow(
        credential="session", family="accounts", verb="read"
    ),
    ("PUT", "/accounts/{owner_id}/role"): RouteRow(
        credential="session", family="accounts.role", verb="change"
    ),
    ("PUT", "/accounts/{owner_id}/status"): RouteRow(
        credential="session", family="accounts.status", verb="change"
    ),
    ("DELETE", "/accounts/{owner_id}"): RouteRow(
        credential="session", family="accounts", verb="delete"
    ),
    ("PUT", "/accounts/{owner_id}/limits"): RouteRow(
        credential="session", family="accounts.limits", verb="change"
    ),
    ("POST", "/accounts/invitations"): RouteRow(
        credential="session", family="invitations", verb="create"
    ),
    ("DELETE", "/accounts/invitations/{invitation_id}"): RouteRow(
        credential="session", family="invitations", verb="delete"
    ),
    ("POST", "/accounts/{owner_id}/link-codes"): RouteRow(
        credential="session", family="link_codes", verb="create"
    ),
    ("DELETE", "/accounts/{owner_id}/link-codes/{link_code_id}"): RouteRow(
        credential="session", family="link_codes", verb="delete"
    ),
    ("GET", "/sign-in"): RouteRow(
        credential="session", family="identity_sources", verb="read"
    ),
    ("GET", "/identity-sources"): RouteRow(
        credential="session", family="identity_sources", verb="read"
    ),
    ("GET", "/identity-sources/list"): RouteRow(
        credential="session", family="identity_sources", verb="read"
    ),
    **{
        (method, path): RouteRow(
            credential="session", family="identity_sources", verb="change"
        )
        for method, path in (
            ("POST", "/identity-sources"),
            ("PUT", "/identity-sources/{source_id}"),
            ("PUT", "/identity-sources/{source_id}/status"),
            ("DELETE", "/identity-sources/{source_id}"),
            ("POST", "/identity-sources/{source_id}/test-login"),
        )
    },
    ("GET", "/link"): RouteRow(credential="none"),
    ("POST", "/link/options"): RouteRow(credential="none"),
    ("POST", "/link/passkey"): RouteRow(credential="login"),
    **{
        (method, path): RouteRow(credential="session", family="audit", verb="read")
        for method, path in (
            ("GET", "/audit"),
            ("GET", "/audit/records"),
            ("GET", "/audit/export.jsonl"),
            ("POST", "/audit/check"),
        )
    },
    **{
        (method, path): RouteRow(credential="session", family="teams", verb=verb)
        for method, path, verb in _TEAM_ROUTES
    },
    **{
        (method, path): RouteRow(
            credential="session", family="framework_restrictions", verb=verb
        )
        for method, path, verb in _RESTRICTION_ROUTES
    },
    ("GET", "/invitation"): RouteRow(credential="none"),
    ("POST", "/invitation/options"): RouteRow(credential="none"),
    ("POST", "/invitation/passkey"): RouteRow(credential="login"),
    ("POST", "/invitation/oidc"): RouteRow(credential="none"),
    ("GET", "/files"): RouteRow(credential="session", family="files", verb="create"),
    ("GET", "/workspace/files"): RouteRow(
        credential="session", family="files", verb="read", kind="account"
    ),
    ("POST", "/workspace/files"): RouteRow(
        credential="session", family="files", verb="create"
    ),
    ("DELETE", "/workspace/files/{file_id}"): RouteRow(
        credential="session",
        family="files",
        verb="delete",
        target="file_id",
        kind="file",
    ),
    ("POST", "/workspace/files/images"): RouteRow(
        credential="session", family="files", verb="create"
    ),
    **{
        (method, path): RouteRow(
            credential="session",
            family="files",
            verb=verb,
            target="file_id",
            kind="file",
        )
        for method, path, verb in _IMAGE_FILE_ROUTES
    },
    ("GET", "/controls"): RouteRow(
        credential="session", family="controls", verb="create"
    ),
    ("GET", "/workspace/controls"): RouteRow(
        credential="session", family="controls", verb="read", kind="account"
    ),
    ("POST", "/workspace/controls"): RouteRow(
        credential="session", family="controls", verb="create"
    ),
    **{
        (method, f"/workspace/controls/{{control_id}}{tail}"): RouteRow(
            credential="session",
            family="controls",
            verb=verb,
            target="control_id",
            kind="control",
        )
        for method, tail, verb in _CONTROL_ROUTES
    },
    ("GET", "/workspace/runs"): RouteRow(
        credential="session", family="work", verb="read", kind="account"
    ),
    **dict(
        (
            _work("GET", f"/workspace/runs/{_ID}", "read"),
            _work("DELETE", f"/workspace/runs/{_ID}", "delete"),
            _work("POST", f"/workspace/runs/{_ID}/stop", "stop", open_while_empty=True),
            _work("PUT", f"/workspace/runs/{_ID}/title", "change"),
            _work("POST", f"/answer/{_ID}", "change"),
            _work("POST", f"/amend/{_ID}", "change"),
            _work("POST", f"/add-framework/{_ID}", "change"),
            _work("GET", f"/events/{_ID}", "read"),
            _work("GET", f"/report/{_ID}", "read"),
            _work("GET", f"/report/{_ID}/export.md", "read"),
            _work("GET", f"/report/{_ID}/export.json", "read"),
            _work("GET", f"/report/{_ID}/export.csv", "read"),
            _work("POST", f"/correct/{_ID}", "change"),
        )
    ),
}

_WORDS: dict[Reason, str] = {
    "setup-required": "Finish the setup first.",
    "login-required": "Log in first.",
    "session-ended": "Your session ended. Log in again.",
    "reauth-required": "This action needs a recent login. Log in again.",
}


class Answer(Exception):
    """A response that the guard gives in place of the route's."""

    def __init__(self, answer: Response) -> None:
        self.answer = answer


async def guard_answer(request: Request, exc: Answer) -> Response:
    return exc.answer


def _refusal(status: int, reason: Reason) -> Answer:
    return Answer(
        JSONResponse({"message": _WORDS[reason], "reason": reason}, status_code=status)
    )


def _wants_page(request: Request) -> bool:
    return request.method == "GET" and "text/html" in request.headers.get("accept", "")


@dataclass
class Access:
    """What the guard reads, kept on ``app.state.access``."""

    tables: AccountTables
    #: The Teams and the Framework Restrictions (ADR 0148).
    audiences: AudienceStore
    network: NetworkSettings
    limiter: RateLimiter
    #: The session timeouts of the settings that the app read last.
    timeouts: SessionTimeouts
    #: What a request runs with the settings revision that it read with its
    #: session row: the web app builds a newer revision's cell (ADR 0153).
    on_revision: Callable[[int], Awaitable[None]] | None = None
    #: Whether an administrator can log in. It stays True once set: the guard
    #: of ADR 0143 refuses each change after which no administrator can log in.
    ready: bool = False

    @property
    def origin(self) -> str:
        """The Public Origin, which each passkey response must name."""
        return str(self.network.origin)

    @property
    def rp_id(self) -> str:
        """The passkey RP ID: the host of the Public Origin (ADR 0151)."""
        return self.network.origin.host

    async def is_ready(self) -> bool:
        if not self.ready:
            self.ready = await self.tables.setup.has_administrator(self.rp_id)
        return self.ready


def access(request: Request) -> Access:
    return request.app.state.access


def session_of(request: Request) -> SessionView:
    """The Session that the guard read for ``request`` and keeps on it: the
    one source of a route's Session."""
    session: SessionView = request.state.session
    return session


def _address(request: Request) -> str | None:
    """The client address of ``request`` under the trusted proxy list."""
    return client_address(request, access(request).network.proxies)


def client_actor(request: Request) -> Actor:
    """The address and the request ID of ``request``, as an actor with no
    account."""
    return Actor(client_address=_address(request), request_id=REQUEST_ID.get())


def _why_no_session(token: str | None) -> Reason:
    """A request that sent a session cookie lost its Session; one that sent
    none needs a login."""
    return "session-ended" if token else "login-required"


async def _session_caller(request: Request) -> Caller:
    """The Caller of the request's Session, or the refusal of a request with none."""
    token = request.cookies.get(SESSION_COOKIE)
    session = None
    if token:
        gate = access(request)
        session, ended = await gate.tables.sessions.session(
            secret_digest(token), gate.timeouts, rp_id=gate.rp_id
        )
        emit(ended)
    if session is None:
        if _wants_page(request):
            raise Answer(RedirectResponse("/login", status_code=303))
        raise _refusal(401, _why_no_session(token))
    request.state.session = session
    if (on_revision := access(request).on_revision) is not None:
        await on_revision(session.settings_revision)
    return Caller.of_session(session, client_actor(request))


#: The refusal of a missing target, by its kind. The table answers for every
#: name of :data:`~katra.account_model.TargetKind`.
NOT_FOUND: dict[TargetKind, str] = {
    "job": "This analysis is no longer available.",
    "control": "This Control is no longer in Controls.",
    "file": FILE_GONE,
    "account": "Not found.",
}


def row_of(method: str, path: str) -> RouteRow | None:
    """The row of :data:`ROUTES` of ``method`` on the route path ``path``.
    **The one lookup of the route table.**"""
    return ROUTES.get((method, path))


def route_row(request: Request) -> RouteRow | None:
    """The row of :data:`ROUTES` of the route that ``request`` matched."""
    route = request.scope.get("route")
    return row_of(request.method, getattr(route, "path", ""))


async def guard(request: Request) -> None:
    """**The one dependency of the whole app that reads the credential**
    (ADR 0149)."""
    row = route_row(request)
    if row is None:
        logger.error(
            "refused a route with no row: %s %r", request.method, request.url.path
        )
        raise Answer(JSONResponse({"message": "Not found."}, status_code=404))
    if row.is_probe:
        return
    if row.needs_same_origin(request.method) and not is_same_origin(request):
        # repr of the path, never the path: another site can send it.
        logger.warning(
            "refused a %s %r that was not same-origin",
            request.method,
            request.url.path,
        )
        raise Answer(
            JSONResponse(
                {"message": "This request did not come from the app's own page."},
                status_code=403,
            )
        )
    if row.credential == "setup":
        return
    if not await access(request).is_ready():
        if _wants_page(request):
            raise Answer(RedirectResponse("/setup", status_code=303))
        raise _refusal(503, "setup-required")
    if row.credential != "session":
        return
    caller = await _session_caller(request)
    request.state.caller = caller
    if row.family is None or row.verb is None:
        return
    target = row.target_of(
        request.path_params,
        caller.account.owner_id,
        request.query_params.get("account"),
    )
    request.state.grant = await check_permission(
        request, caller, row.family, row.verb, target
    )


async def check_permission(
    request: Request,
    caller: Caller,
    family: Family,
    verb: Verb,
    target: Target | None,
) -> Grant:
    """Run :func:`~katra.authorization.authorize` for ``caller`` and write
    its Audit Records, or raise the :class:`Answer` to its refusal. The guard
    calls it for the row of each route, and a route whose body asks for a
    second permission calls it again."""
    gate = access(request)
    try:
        grant = await authorize(gate.tables, caller, family, verb, target)
    except Refusal as refusal:
        emit(await record_refusal(gate.tables, gate.limiter, caller, target, refusal))
        if caller.needs_mfa_login and refusal.reason != "not-found":
            # An administrator page asks a session whose login did not meet
            # the MFA rule of its source for a new login (ADR 0139).
            if _wants_page(request):
                raise Answer(RedirectResponse("/login", status_code=303)) from None
            raise _refusal(401, "reauth-required") from None
        raise _answer_to(refusal, target) from None
    emit(list(grant.audit))
    return grant


class HostCheck:
    """The ``Host`` check of the web app: a request must name the host of the
    Public Origin (ADR 0141). A route whose row takes the ``probe``
    credential passes with any host, so a platform's health check reaches
    ``/healthz`` by an address of its own.

    Pure ASGI, before the routing, so the check reads the row by the method
    and the path of the request. No forwarded header counts.
    """

    def __init__(self, app: ASGIApp, host: str) -> None:
        self._app = app
        self._checked = TrustedHostMiddleware(
            app, allowed_hosts=[host], www_redirect=False
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        row = row_of(scope.get("method", ""), scope.get("path", ""))
        if row is not None and row.is_probe:
            await self._app(scope, receive, send)
        else:
            await self._checked(scope, receive, send)


#: A link of the sidebar, with the path that it opens.
_LINK = re.compile(r'<a [^>]*?href="(/[^"?]*)[^"]*"[^>]*>.*?</a>', re.DOTALL)


def sidebar_for(sidebar: str, role: Role) -> str:
    """``sidebar`` with each link that ``role`` cannot follow left out: a link
    stays where the role holds a permission of the route table's row of the
    page it opens (ADR 0149), so a member sees no Settings link."""
    allowed = held(role)

    def kept(link: re.Match[str]) -> str:
        row = row_of("GET", link[1])
        if row is None or not row.permissions or row.permissions & allowed:
            return link[0]
        return ""

    return _LINK.sub(kept, sidebar)


def shown(page: RenderedPage, request: Request) -> RenderedPage:
    """``page`` with the sidebar of the caller: each link only where the
    caller's role holds the permission of the route that it opens (ADR 0149),
    and the display name and the mark of the brand (:func:`brand_mark`) in
    the link home."""
    role = caller_of(request).role
    brand = brand_of(request)
    sidebar = (
        sidebar_for(SIDEBAR, role)
        .replace(BRAND_PLACEHOLDER, escape(brand.name))
        .replace(BRAND_MARK_PLACEHOLDER, brand_mark(brand))
    )
    return RenderedPage(
        html=page.html.replace(SIDEBAR, sidebar),
        csp=page.csp,
    )


def _answer_to(refusal: Refusal, target: Target | None) -> Answer:
    """The page's answer to a refusal of :func:`~katra.authorization.authorize`."""
    if isinstance(refusal, NotFound):
        kind: TargetKind = "account" if target is None else target.kind
        return Answer(JSONResponse({"message": NOT_FOUND[kind]}, status_code=404))
    if isinstance(refusal, ReauthRequired):
        return _refusal(401, "reauth-required")
    return Answer(
        JSONResponse({"message": "Your role does not allow this."}, status_code=403)
    )


async def check_stream(request: Request, job_id: str) -> StreamClose | None:
    """The check of an event stream of this app, which
    :func:`~katra.jobs.event_frames` runs before each batch and at least each
    :data:`~katra.jobs.CHECK_SECONDS`: the Session and the Account as the
    store holds them now, with the MFA rule of the session's source
    (:func:`~katra.authorization.stream_check`)."""
    gate = access(request)
    caller = caller_of(request)

    async def caller_now() -> Caller | None:
        session = await live_session(request, session_of(request).id_sha256)
        if session is None:
            return None
        return Caller.of_session(session, caller.actor)

    return await stream_check(gate.tables, caller_now, job_id, gone=SESSION_ENDED_FRAME)


class RecentLoginFields(TypedDict):
    """The fields of :func:`recent_login_fields`."""

    recent_login_minutes: int
    confirm_login: bool
    login_account: str


def recent_login_fields(caller: Caller) -> RecentLoginFields:
    """The fields of the data of a page with a recent-login write, which its
    prompt and its words read (ADR 0139): the window in minutes, whether the
    page asks for a login at open, and the account of the session, which keys
    the spot that the page keeps across a provider login."""
    return RecentLoginFields(
        recent_login_minutes=RECENT_LOGIN // timedelta(minutes=1),
        confirm_login=confirm_login(caller),
        login_account=caller.account.owner_id,
    )


def browser_label(user_agent: str) -> str:
    """A short label such as "Firefox on Windows", for the ``browser_label``
    column of a Session row."""
    browsers = (("Edg/", "Edge"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"))
    systems = (
        ("Windows", "Windows"),
        ("Android", "Android"),
        ("iPhone", "iOS"),
        ("Mac OS", "macOS"),
        ("Linux", "Linux"),
    )
    browser = next((name for mark, name in browsers if mark in user_agent), None)
    if browser is None and "Safari/" in user_agent:
        browser = "Safari"
    system = next((name for mark, name in systems if mark in user_agent), None)
    return f"{browser or 'A browser'} on {system or 'an unknown system'}"


def _set_cookie(answer: Response, name: str, value: str, max_age: int | None) -> None:
    answer.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )


def set_login_cookie(answer: Response, token: str) -> None:
    """Set ``__Host-katra-login`` to the login record ``token`` for the life
    of the record."""
    _set_cookie(answer, LOGIN_COOKIE, token, int(LOGIN_RECORD_LIFE.total_seconds()))


def set_session_cookie(answer: Response, token: str) -> None:
    """Set ``__Host-katra-session`` to the session ``token``, with no
    ``Max-Age`` (ADR 0139)."""
    _set_cookie(answer, SESSION_COOKIE, token, None)


def _session_answer(token: str, rows: list[AuditRow], target: str) -> Response:
    emit(rows)
    answer = JSONResponse({"next": target})
    set_session_cookie(answer, token)
    answer.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True)
    return answer


def setup_code(env: Mapping[str, str]) -> str | None:
    """``KATRA_SETUP_CODE``, or ``None`` where it is unset. A code under
    :data:`MIN_SETUP_CODE_CHARS` characters stops the start."""
    code = env.get(SETUP_CODE_VAR, "")
    if not code:
        return None
    if len(code) < MIN_SETUP_CODE_CHARS:
        raise ValueError(
            f"{SETUP_CODE_VAR} must hold at least {MIN_SETUP_CODE_CHARS} characters"
        )
    return code


def recovery_number(env: Mapping[str, str]) -> int | None:
    """``KATRA_RECOVERY`` as a whole number, or ``None`` where it is unset. A
    value that is not a whole number stops the start."""
    value = env.get(RECOVERY_VAR, "").strip()
    if not value:
        return None
    if not value.isascii() or not value.isdigit() or len(value) > 18:
        raise ValueError(f"{RECOVERY_VAR} must be a whole number")
    return int(value)


async def open_setup_at_start(
    tables: AccountTables, rp_id: str, origin: str, env: Mapping[str, str]
) -> None:
    """Open the setup where the start needs one (ADRs 0138, 0154).

    A start with no administrator makes a new code and replaces the digest.
    A start with a ``KATRA_RECOVERY`` number larger than the stored one opens
    a recovery and stores the number in the same transaction. The code
    expires, and the log line gives its expiry. A start with a number that is
    not larger logs ``recovery_ignored``. A start with an administrator that
    opens no recovery deletes the digest of a code that does not work.
    """
    own_code = setup_code(env)
    number = recovery_number(env)
    state = await tables.setup.install(rp_id)
    recovery = number is not None and number > state.recovery_number
    if number is not None and not recovery:
        logger.warning(
            "recovery_ignored: %s=%d is not larger than the last recovery %d",
            RECOVERY_VAR,
            number,
            state.recovery_number,
        )
    if not recovery and await tables.setup.has_administrator(rp_id):
        await tables.setup.forget_dead_code(rp_id)
        return
    code = own_code if own_code is not None else secrets.token_urlsafe(32)
    rows, expiry = await tables.setup.open_setup(
        secret_digest(code), number if recovery else None
    )
    emit(rows)
    before = expiry.isoformat()
    if own_code is None:
        logger.warning(
            "open %s/setup#code=%s to finish the setup before %s", origin, code, before
        )
    else:
        logger.warning(
            "open %s/setup and give the code that %s holds before %s",
            origin,
            SETUP_CODE_VAR,
            before,
        )


class _SetupStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=256)
    name: AccountName


class _Credential(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential: dict[str, Any]


def _registration_options(
    request: Request,
    user_handle: bytes,
    name: str,
    challenge: bytes,
    excluded: Sequence[bytes],
) -> str:
    """The options of a passkey registration. The relying party is the host
    of the Public Origin, and a passkey dialog shows the name of the **Brand**
    as its name."""
    return webauthn.options_to_json(
        webauthn.generate_registration_options(
            rp_id=access(request).rp_id,
            rp_name=display_name(request),
            user_id=user_handle,
            user_name=name,
            user_display_name=name,
            challenge=challenge,
            attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            supported_pub_key_algs=PASSKEY_ALGORITHMS,
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=credential_id)
                for credential_id in excluded
            ],
        )
    )


def suggested_name(user_agent: str, transports: Sequence[str]) -> str:
    """The name that Katra gives a new passkey, which the person can change
    (#2425 D3): "Phone" for a passkey on another device over ``hybrid``,
    "Security key" over ``usb`` or ``nfc``, and the browser label of
    :func:`browser_label` otherwise. Each registration reads it."""
    if "hybrid" in transports:
        return "Phone"
    if {"usb", "nfc"} & set(transports):
        return "Security key"
    return browser_label(user_agent)


def _verified_passkey(
    credential: dict[str, Any], challenge: bytes, request: Request
) -> NewPasskey | None:
    """The passkey of a registration response, with its suggested name, or
    ``None`` where the library refuses it."""
    gate = access(request)
    try:
        verified = webauthn.verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=gate.rp_id,
            expected_origin=gate.origin,
            require_user_verification=True,
            supported_pub_key_algs=PASSKEY_ALGORITHMS,
        )
    except (WebAuthnException, ValueError, KeyError):
        logger.info("refused a passkey registration")
        return None
    sent = credential.get("response", {}).get("transports", [])
    transports = [item for item in sent if isinstance(item, str)][:8]
    return NewPasskey(
        credential_id=verified.credential_id,
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
        transports=transports,
        name=suggested_name(request.headers.get("user-agent", ""), transports),
        rp_id=gate.rp_id,
    )


def _too_many(wait: int, message: str) -> Answer:
    """The ``429`` of a limiter row, with ``Retry-After``."""
    return Answer(
        JSONResponse(
            {"message": message}, status_code=429, headers={"Retry-After": str(wait)}
        )
    )


async def limited(request: Request, route: LimitedRoute = "login") -> None:
    """Refuse a step of a login while the address has used its refused
    attempts of the ``route`` row (ADR 0151)."""
    wait = access(request).limiter.retry_after(route, _address(request))
    if wait is not None:
        raise _too_many(wait, "Too many refused attempts. Try again later.")


def count_or_refuse(
    request: Request, route: LimitedRoute, caller: str | None, message: str
) -> None:
    """Count one call of ``caller`` on the ``route`` row of the limiter, or
    refuse it past the row's bound with the ``429`` of ``message`` (ADR
    0151). A refused call counts nothing."""
    limiter = access(request).limiter
    wait = limiter.retry_after(route, caller)
    if wait is not None:
        raise _too_many(wait, message)
    limiter.hit(route, caller)


def count_login_start(request: Request) -> None:
    """Count the start of a login on the ``login_options`` row, or refuse it
    past the row's bound. Each start adds a login record, so the starts of
    one address have a bound of their own (ADR 0151)."""
    count_or_refuse(
        request,
        "login_options",
        _address(request),
        "Too many logins started. Try again later.",
    )


async def refused_attempt_counted(
    request: Request, message: str, route: LimitedRoute = "login"
) -> Response:
    """Count one refused attempt of the ``route`` row, and answer it. The
    refusal that fills a window writes the summary Audit Record (ADR 0145).

    A route that a page of another site can reach with no login record never
    counts on the ``login`` row, so that no such page can lock the logins of
    a visitor's address."""
    gate = access(request)
    emit(await refused_attempt(gate.tables, gate.limiter, route, client_actor(request)))
    return JSONResponse({"message": message}, status_code=400)


#: The most bytes that a body of a login route holds. A passkey response is
#: a few kilobytes.
MAX_LOGIN_BODY_BYTES = 64 * 1024


def add_login_routes(app: FastAPI) -> None:
    """Add the setup, login, logout and passkey routes to ``app``."""

    @app.get("/setup", response_class=HTMLResponse)
    async def setup_page(request: Request) -> Response:
        """The setup page while a Setup Code works. With no code that works,
        the login page where an administrator can log in, and else a page
        that asks for a restart, because the guard sends each page here."""
        gate = access(request)
        state = await gate.tables.setup.install(gate.rp_id)
        if state.setup_code_sha256 is None:
            if await gate.tables.setup.has_administrator(gate.rp_id):
                return RedirectResponse("/login", status_code=303)
            return response(
                render(
                    _NO_SETUP_CODE_PAGE,
                    Grants(style=True),
                    brand=brand_of(request),
                    hours=str(int(SETUP_CODE_LIFE.total_seconds() // 3600)),
                ),
                503,
            )
        return response(
            render(
                _SETUP_PAGE,
                _GRANTS,
                brand=brand_of(request),
                script=_PASSKEY_SCRIPT,
                name_chars=_NAME_CHARS,
            )
        )

    @app.post("/setup/options")
    async def setup_options(request: Request) -> Response:
        await limited(request)
        start = await model_body(request, _SetupStart, MAX_LOGIN_BODY_BYTES, NOT_VALID)
        gate = access(request)
        state = await gate.tables.setup.install(gate.rp_id)
        held_digest = state.setup_code_sha256
        if held_digest is None or not secrets.compare_digest(
            held_digest, secret_digest(start.code)
        ):
            return await refused_attempt_counted(
                request, "The setup code is not valid or it expired."
            )
        challenge = os.urandom(32)
        user_handle = os.urandom(32)
        token = await gate.tables.login_records.add_login_record(
            "setup", challenge=challenge, name=start.name, user_handle=user_handle
        )
        answer = Response(
            _registration_options(request, user_handle, start.name, challenge, ()),
            media_type="application/json",
        )
        _set_cookie(answer, LOGIN_COOKIE, token, int(LOGIN_RECORD_LIFE.total_seconds()))
        return answer

    @app.post("/setup/passkey")
    async def setup_passkey(request: Request) -> Response:
        await limited(request)
        body = await model_body(request, _SetupFinish, MAX_LOGIN_BODY_BYTES, NOT_VALID)
        gate = access(request)
        token = request.cookies.get(LOGIN_COOKIE, "")
        record = await gate.tables.login_records.take_login_record(token, "setup")
        if record is None or record.challenge is None or record.user_handle is None:
            return await refused_attempt_counted(
                request, "The setup step expired. Start again."
            )
        passkey = _verified_passkey(body.credential, record.challenge, request)
        if passkey is None:
            return await refused_attempt_counted(
                request, "The passkey was not accepted."
            )
        made = await gate.tables.setup.finish_setup(
            secret_digest(body.code),
            rp_id=gate.rp_id,
            name=record.name or "Administrator",
            user_handle=record.user_handle,
            passkey=passkey,
            actor=client_actor(request),
            label=browser_label(request.headers.get("user-agent", "")),
        )
        if made is None:
            return await refused_attempt_counted(
                request, "The setup code is not valid or it expired."
            )
        gate.ready = True
        session, rows = made
        return _session_answer(session, rows, "/")

    @app.get("/invitation", response_class=HTMLResponse)
    async def invitation_page(request: Request) -> Response:
        return response(
            render(
                _INVITATION_PAGE,
                _GRANTS,
                brand=brand_of(request),
                script=_PASSKEY_SCRIPT,
                name_chars=_NAME_CHARS,
            )
        )

    @app.post("/invitation/options")
    async def invitation_options(request: Request) -> Response:
        """The options of the passkey registration that an Invitation opens
        (ADR 0137). A refused code counts on the login row of the limiter."""
        await limited(request)
        start = await model_body(request, _SetupStart, MAX_LOGIN_BODY_BYTES, NOT_VALID)
        gate = access(request)
        invitation = await gate.tables.invitations.open_invitation(start.code)
        if invitation is None:
            return await refused_attempt_counted(request, NO_INVITATION)
        challenge = os.urandom(32)
        user_handle = os.urandom(32)
        token = await gate.tables.login_records.add_login_record(
            "invitation",
            challenge=challenge,
            name=start.name,
            user_handle=user_handle,
            invitation_digest=invitation,
        )
        if token is None:
            return await refused_attempt_counted(request, NO_INVITATION)
        answer = Response(
            _registration_options(request, user_handle, start.name, challenge, ()),
            media_type="application/json",
        )
        _set_cookie(answer, LOGIN_COOKIE, token, int(LOGIN_RECORD_LIFE.total_seconds()))
        return answer

    @app.post("/invitation/passkey")
    async def invitation_passkey(request: Request) -> Response:
        """Make the account of an Invitation with the new passkey, and log
        the person in."""
        await limited(request)
        body = await model_body(request, _Credential, MAX_LOGIN_BODY_BYTES, NOT_VALID)
        gate = access(request)
        record = await gate.tables.login_records.take_login_record(
            request.cookies.get(LOGIN_COOKIE, ""), "invitation"
        )
        if (
            record is None
            or record.challenge is None
            or record.name is None
            or record.user_handle is None
            or record.invitation_digest is None
        ):
            return await refused_attempt_counted(
                request, "The step expired. Start again."
            )
        passkey = _verified_passkey(body.credential, record.challenge, request)
        if passkey is None:
            return await refused_attempt_counted(
                request, "The passkey was not accepted."
            )
        made = await gate.tables.invitations.accept_invitation(
            record.invitation_digest,
            name=record.name,
            user_handle=record.user_handle,
            passkey=passkey,
            actor=client_actor(request),
            label=browser_label(request.headers.get("user-agent", "")),
        )
        match made:
            case "no-invitation":
                return await refused_attempt_counted(request, NO_INVITATION)
            case "has-account":
                return JSONResponse(
                    {"message": "This passkey has an account. Log in with it."},
                    status_code=409,
                )
        token, rows = made
        return _session_answer(token, rows, "/")

    @app.get("/link", response_class=HTMLResponse)
    async def link_page(request: Request) -> Response:
        return response(
            render(
                _LINK_PAGE,
                _GRANTS,
                brand=brand_of(request),
                script=_PASSKEY_SCRIPT,
            )
        )

    @app.post("/link/options")
    async def link_options(request: Request) -> Response:
        """The options of the passkey registration that a Link Code opens,
        with the account's name and each passkey that the person can check
        for removal (ADRs 0144, 0151). A refused code counts on the login row
        of the limiter.

        The options exclude each passkey of the account. The person checks
        the passkeys for removal after this step, and an authenticator that
        holds a passkey of the same user handle could otherwise replace it in
        place, so that a passkey the person kept stops working while its row
        stays.
        """
        await limited(request)
        start = await model_body(request, _LinkStart, MAX_LOGIN_BODY_BYTES, NOT_VALID)
        gate = access(request)
        opened = await gate.tables.link_codes.open_link_code(start.code)
        if opened is None:
            return await refused_attempt_counted(request, _NO_LINK_CODE)
        challenge = os.urandom(32)
        token = await gate.tables.login_records.add_login_record(
            "link_code",
            challenge=challenge,
            user_handle=opened.user_handle,
            link_code_digest=opened.digest,
        )
        if token is None:
            return await refused_attempt_counted(request, _NO_LINK_CODE)
        options = _registration_options(
            request,
            opened.user_handle,
            opened.account_name,
            challenge,
            opened.credential_ids,
        )
        answer = JSONResponse(
            {
                "options": json.loads(options),
                "account": opened.account_name,
                "passkeys": [
                    {
                        "id": passkey.id,
                        "name": passkey.name,
                        "last_used_at": None
                        if passkey.last_used_at is None
                        else passkey.last_used_at.isoformat(),
                    }
                    for passkey in opened.passkeys
                ],
            }
        )
        _set_cookie(answer, LOGIN_COOKIE, token, int(LOGIN_RECORD_LIFE.total_seconds()))
        return answer

    @app.post("/link/passkey")
    async def link_passkey(request: Request) -> Response:
        """Register the passkey of a Link Code, remove each checked passkey,
        and log the person in."""
        await limited(request)
        body = await model_body(request, _LinkFinish, MAX_LOGIN_BODY_BYTES, NOT_VALID)
        gate = access(request)
        record = await gate.tables.login_records.take_login_record(
            request.cookies.get(LOGIN_COOKIE, ""), "link_code"
        )
        if (
            record is None
            or record.challenge is None
            or record.link_code_digest is None
        ):
            return await refused_attempt_counted(
                request, "The step expired. Start again."
            )
        passkey = _verified_passkey(body.credential, record.challenge, request)
        if passkey is None:
            return await refused_attempt_counted(
                request, "The passkey was not accepted."
            )
        earlier = request.cookies.get(SESSION_COOKIE)
        made = await gate.tables.link_codes.use_link_code(
            record.link_code_digest,
            passkey=passkey,
            remove=body.remove,
            actor=client_actor(request),
            label=browser_label(request.headers.get("user-agent", "")),
            rp_id=gate.rp_id,
            ends=secret_digest(earlier) if earlier else None,
        )
        match made:
            case "no-link-code" | "no-way-in":
                return await refused_attempt_counted(request, _NO_LINK_CODE)
            case "has-account":
                return JSONResponse(
                    {"message": "This passkey has an account. Log in with it."},
                    status_code=409,
                )
            case "passkey-limit":
                return _passkey_bound()
        token, rows = made
        return _session_answer(token, rows, "/account#end-others")

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request) -> Response:
        return response(
            render(
                _LOGIN_PAGE,
                _GRANTS,
                brand=brand_of(request),
                script=_PASSKEY_SCRIPT,
            )
        )

    @app.post("/login/options")
    async def login_options(request: Request) -> Response:
        await limited(request)
        gate = access(request)
        count_login_start(request)
        challenge = os.urandom(32)
        token = await gate.tables.login_records.add_login_record(
            "login", challenge=challenge
        )
        options = webauthn.generate_authentication_options(
            rp_id=gate.rp_id,
            challenge=challenge,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        answer = Response(
            webauthn.options_to_json(options), media_type="application/json"
        )
        _set_cookie(answer, LOGIN_COOKIE, token, int(LOGIN_RECORD_LIFE.total_seconds()))
        return answer

    @app.post("/login")
    async def login(request: Request) -> Response:
        await limited(request)
        body = await model_body(request, _Credential, MAX_LOGIN_BODY_BYTES, NOT_VALID)
        gate = access(request)
        record = await gate.tables.login_records.take_login_record(
            request.cookies.get(LOGIN_COOKIE, ""), "login"
        )
        if record is None or record.challenge is None:
            return await refused_attempt_counted(
                request, "The login expired. Try again."
            )
        try:
            parsed = parse_authentication_credential_json(json.dumps(body.credential))
        except (InvalidJSONStructure, ValueError):
            return await refused_attempt_counted(
                request, "The passkey was not accepted."
            )
        holder = await gate.tables.passkeys.passkey_holder(parsed.raw_id, gate.rp_id)
        if holder is None:
            # Nothing names the caller yet, so only the log records it.
            logger.info("refused a passkey that no account holds")
            return await refused_attempt_counted(
                request, "The passkey was not accepted."
            )
        return await _log_in(
            request, holder, body.credential, record.challenge, record.link_session
        )

    @app.post("/logout")
    async def logout(request: Request) -> Response:
        session = session_of(request)
        caller = caller_of(request)
        emit(
            await access(request).tables.sessions.end_session(
                session.id_sha256, caller.actor
            )
        )
        answer = JSONResponse({"next": f"/logged-out?source={session.source_id}"})
        answer.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True)
        return answer

    @app.post("/account/passkeys/options")
    async def passkey_options(request: Request) -> Response:
        gate = access(request)
        caller = caller_of(request)
        challenge = os.urandom(32)
        # One WebAuthn user handle for each account: the passkey Principal's
        # ``sub``. Each passkey the account holds is excluded, so one device
        # does not register twice.
        user = await gate.tables.passkeys.passkey_user(session_of(request).principal_id)
        if user is None:
            return _not_passkey_principal()
        user_handle, credential_ids = user
        if len(credential_ids) >= MAX_PASSKEYS:
            return _passkey_bound()
        token = await gate.tables.login_records.add_login_record(
            "passkey", challenge=challenge
        )
        answer = Response(
            _registration_options(
                request, user_handle, caller.account.name, challenge, credential_ids
            ),
            media_type="application/json",
        )
        _set_cookie(answer, LOGIN_COOKIE, token, int(LOGIN_RECORD_LIFE.total_seconds()))
        return answer

    @app.post("/account/passkeys")
    async def add_passkey(request: Request) -> Response:
        body = await model_body(request, _Credential, MAX_LOGIN_BODY_BYTES, NOT_VALID)
        gate = access(request)
        record = await gate.tables.login_records.take_login_record(
            request.cookies.get(LOGIN_COOKIE, ""), "passkey"
        )
        if record is None or record.challenge is None:
            return JSONResponse(
                {"message": "The step expired. Try again."}, status_code=400
            )
        passkey = _verified_passkey(body.credential, record.challenge, request)
        if passkey is None:
            return JSONResponse(
                {"message": "The passkey was not accepted."}, status_code=400
            )
        caller = caller_of(request)
        added = await gate.tables.passkeys.add_passkey(
            session_of(request).principal_id, passkey, caller.actor
        )
        # The bound check of the options step does not stop two registrations
        # that start at once; the transaction of add_passkey does.
        if isinstance(added, str):
            return _PASSKEY_ADD_REFUSED[added]()
        passkey_id, rows = added
        emit(rows)
        # The page opens the rename of the new passkey (#2425 D3).
        return JSONResponse({"id": passkey_id}, status_code=201)

    @app.post("/account/confirm/options")
    async def confirm_options(request: Request) -> Response:
        """The options of the passkey login that confirms a recent login
        (ADR 0139). They allow only the passkeys of the session's account. The
        login record names this session, and ``POST /login`` refuses a
        passkey of another account, so the confirm cannot end this session
        and log in another account."""
        gate = access(request)
        caller = caller_of(request)
        if not session_of(request).on_passkey_source:
            # An OIDC session confirms through its provider
            # (``POST /account/confirm/oidc``).
            return JSONResponse({"provider": True})
        allowed = await gate.tables.passkeys.passkey_credentials(
            caller.account.owner_id
        )
        if not allowed:
            return JSONResponse(
                {"message": "Your account has no passkey."}, status_code=409
            )
        count_login_start(request)
        challenge = os.urandom(32)
        token = await gate.tables.login_records.add_login_record(
            "login", challenge=challenge, link_session=session_of(request).id_sha256
        )
        options = webauthn.generate_authentication_options(
            rp_id=gate.rp_id,
            challenge=challenge,
            user_verification=UserVerificationRequirement.REQUIRED,
            allow_credentials=[
                PublicKeyCredentialDescriptor(id=credential_id)
                for credential_id in allowed
            ],
        )
        answer = Response(
            webauthn.options_to_json(options), media_type="application/json"
        )
        _set_cookie(answer, LOGIN_COOKIE, token, int(LOGIN_RECORD_LIFE.total_seconds()))
        return answer


def _not_passkey_principal() -> JSONResponse:
    """The refusal of a passkey for a Principal of an OIDC source. A passkey
    login does not go through the provider, so a disable at the provider
    would not reach it (ADRs 0151, 0154)."""
    return JSONResponse(
        {"message": "Your account logs in through its provider and holds no passkey."},
        status_code=409,
    )


def _passkey_bound() -> JSONResponse:
    """The refusal of a passkey past :data:`MAX_PASSKEYS` (ADR 0151)."""
    return JSONResponse(
        {"message": f"An account holds at most {MAX_PASSKEYS} passkeys."},
        status_code=409,
    )


#: The answer of each refusal of a new passkey by the store.
_PASSKEY_ADD_REFUSED: dict[PasskeyAddRefusal, Callable[[], JSONResponse]] = {
    "not-passkey-principal": _not_passkey_principal,
    "passkey-limit": _passkey_bound,
}


#: The refusal of an Invitation code that is unknown, used, revoked or
#: expired: each reads the same.
NO_INVITATION = "The invitation is not valid. Ask an administrator for a new one."


#: The refusal of a Link Code that is unknown, used, revoked or expired: each
#: reads the same.
_NO_LINK_CODE = "The Link Code is not valid. Ask an administrator for a new one."


class _LinkStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=256)


class _LinkFinish(_Credential):
    #: The IDs of the account's passkeys that the person checked for removal.
    remove: list[Annotated[str, Field(max_length=64)]] = Field(
        default_factory=list, max_length=MAX_PASSKEYS
    )


class _SetupFinish(_Credential):
    code: str = Field(min_length=1, max_length=256)


async def _log_in(
    request: Request,
    holder: PasskeyHolder,
    credential: dict[str, Any],
    challenge: bytes,
    link_session: str | None,
) -> Response:
    """Check the assertion of ``holder``'s passkey, and make the Session.

    ``link_session`` is the Session that asked for a confirm of a recent
    login (ADR 0139). Only a passkey of that Session's account confirms it.

    The library gets a stored count of zero, so it never refuses a login for
    its count. The store's login write applies the rule of ADR 0151 against
    the count that it reads under its lock
    (:meth:`~katra.passkeys.Passkeys.log_in`), and decides whether the
    passkey logs in. Each refusal writes an Audit Record.
    """
    gate = access(request)
    actor = holder.account.actor(_address(request), REQUEST_ID.get())
    try:
        verified = webauthn.verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=gate.rp_id,
            expected_origin=gate.origin,
            credential_public_key=holder.public_key,
            credential_current_sign_count=0,
            require_user_verification=True,
        )
    except (InvalidAuthenticationResponse, InvalidJSONStructure, ValueError):
        logger.info(
            "refused a passkey assertion of account %s", holder.account.owner_id
        )
        return await refused_attempt_counted(request, "The passkey was not accepted.")
    if not holder.account.web_login:
        return await _refuse_passkey(request, holder, actor, "no-web-login")
    if link_session is not None and await session_owner(request, link_session) != (
        holder.account.owner_id
    ):
        return await _refuse_passkey(request, holder, actor, "other-account")
    earlier = request.cookies.get(SESSION_COOKIE)
    logged_in = await gate.tables.passkeys.log_in(
        holder.passkey_id,
        verified.new_sign_count,
        actor=actor,
        label=browser_label(request.headers.get("user-agent", "")),
        ends=secret_digest(earlier) if earlier else None,
        rp_id=gate.rp_id,
    )
    if isinstance(logged_in, str):
        return await _refuse_passkey(request, holder, actor, logged_in)
    token, rows = logged_in
    return _session_answer(token, rows, "/")


async def live_session(request: Request, id_sha256: str) -> SessionView | None:
    """The live Session ``id_sha256``, read with no new last-use time, or
    ``None``. The read ends a Session that timed out, with its Audit
    Record."""
    gate = access(request)
    session, ended = await gate.tables.sessions.session(
        id_sha256, gate.timeouts, rp_id=gate.rp_id, touch=False
    )
    emit(ended)
    return session


async def session_owner(request: Request, id_sha256: str) -> str | None:
    """The owner ID of the live Session ``id_sha256``, or ``None``."""
    session = await live_session(request, id_sha256)
    return None if session is None else session.account.owner_id


async def _refuse_passkey(
    request: Request, holder: PasskeyHolder, actor: Actor, reason: LoginRefusal
) -> Response:
    """Refuse a passkey login of ``holder`` for ``reason``, with its Audit
    Record, and count the refused attempt."""
    emit(
        await access(request).tables.audit_records.audit(
            AuditEntry(
                event="login_refused",
                outcome="refused",
                actor=actor,
                detail={"reason": reason, "passkey_id": holder.passkey_id},
            )
        )
    )
    return await refused_attempt_counted(request, "The passkey was not accepted.")


_GRANTS = Grants(script=True, style=True, connect=True)
#: The ``maxlength`` of the name field of the setup and the Invitation pages.
_NAME_CHARS = str(MAX_ACCOUNT_NAME_CHARS)

#: The head of a page of one centred panel, up to the open panel and the
#: product name: the login pages here and the two plain pages of an OIDC
#: login. ``<!--title-->`` names the page.
_PANEL_HEAD = (
    """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title><!--title--></title>
<style nonce="__CSP_NONCE__">"""
    + WORKSPACE_STYLE
    + """</style></head><body class="login-page" data-brand="<!--brand-->">
<main class="login-panel">
<p class="login-name"><!--brand--></p>
"""
)


def panel_head(title: str) -> str:
    """The head of a page of one centred panel, named ``title``. The page
    closes the ``<main>`` that the head opens."""
    return _PANEL_HEAD.replace("<!--title-->", title)


_SETUP_PAGE = (
    panel_head("Set up <!--brand-->")
    + """<p id="setup-step" class="step-count" aria-live="polite">Step 1 of 3</p>
<ol id="setup-steps" class="step-bar">
<li class="on" aria-current="step"><span class="sr-only">Your passkey</span></li>
<li><span class="sr-only">A second passkey</span></li>
<li><span class="sr-only">How other people log in</span></li>
</ol>
<h1>Set up <!--brand--></h1>
<form id="setup">
<label class="field-label" for="code">Setup code</label><input id="code" name="code" autocomplete="off" required>
<label class="field-label" for="name">Your name</label><input id="name" name="name" maxlength="<!--name_chars-->" required>
<button type="submit" class="primary">Make a passkey</button>
</form>
<section id="second" hidden>
<p>Your account is ready. Add a second passkey on another device, so that a lost device does not lock you out.</p>
<button id="add-second" type="button" class="primary">Add a second passkey</button>
<button id="skip" type="button">Skip</button>
</section>
<section id="people-source" hidden>
<p>Which source logs other people in?</p>
<button id="people-passkey" type="button">Passkeys, with an Invitation for each person</button>
<button id="people-oidc" type="button">An OIDC provider</button>
<p class="hint">Your passkeys keep working also when an OIDC provider logs other people in.</p>
</section>
<p id="error" class="error" role="alert"></p>
</main>
<script nonce="__CSP_NONCE__"><!--script--></script>
</body></html>
"""
)

_NO_SETUP_CODE_PAGE = (
    panel_head("Set up <!--brand-->")
    + """<h1>No setup code works now</h1>
<p>A setup code works for <!--hours--> hours after the start of <!--brand-->.</p>
<p>Restart <!--brand-->. The log of the new start tells you how to finish the setup.</p></main>
</body></html>
"""
)

_INVITATION_PAGE = (
    panel_head("Join <!--brand-->")
    + """<h1>Join <!--brand--></h1>
<section id="invitation-provider" hidden>
<p id="invitation-provider-rule"></p>
<button id="invitation-provider-go" type="button" class="primary"></button>
</section>
<form id="invitation" hidden>
<p class="muted">An administrator invited you. Give your name, then make a passkey on this device.</p>
<label class="field-label" for="name">Your name</label><input id="name" name="name" maxlength="<!--name_chars-->" required>
<button type="submit" class="primary">Make a passkey</button>
</form>
<p id="error" class="error" role="alert"></p>
</main>
<script nonce="__CSP_NONCE__"><!--script--></script>
</body></html>
"""
)

_LINK_PAGE = (
    panel_head("Add a passkey to your account")
    + """<h1>Add a passkey to your account</h1>
<form id="link">
<p id="link-account" class="muted"></p>
<fieldset id="link-old" hidden>
<legend>Your other passkeys</legend>
<p class="hint"><!--brand--> removes each checked passkey when the new one is saved, and ends each session that it started.</p>
<div id="link-passkeys"></div>
</fieldset>
<button type="submit" class="primary" disabled>Create a passkey</button>
</form>
<p id="error" class="error" role="alert"></p>
</main>
<script nonce="__CSP_NONCE__"><!--script--></script>
</body></html>
"""
)

_LOGIN_PAGE = (
    panel_head("Log in to <!--brand-->")
    + """<h1>Log in to <!--brand--></h1>
<div id="providers"></div>
<button id="login" type="button" class="primary">Log in with a passkey</button>
<p id="error" class="error" role="alert"></p>
</main>
<script nonce="__CSP_NONCE__"><!--script--></script>
</body></html>
"""
)

_PASSKEY_SCRIPT = (
    '"use strict";\n'
    + client_scripts("service_answer.js", "passkey.js")
    + r"""
const shown = (message) => { document.getElementById("error").textContent = message || ""; };
// Opens the place that `body` names, or throws the page's line for a `next`
// of another shape. `provider` allows the https URL of an identity provider.
const goTo = (body, provider = false) => {
  const next = nextOf(body, {provider});
  if (next === null) throw new Error(UNEXPECTED_ANSWER);
  location.assign(next);
};
const setup = document.getElementById("setup");
if (setup) {
  // Step `number` of the three of the setup: the count, which a screen
  // reader announces, and the bar.
  const step = (number) => {
    document.getElementById("setup-step").textContent = `Step ${number} of 3`;
    [...document.getElementById("setup-steps").children].forEach((item, at) => {
      item.classList.toggle("on", at < number);
      if (at === number - 1) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
    });
  };
  const fragment = new URLSearchParams(location.hash.slice(1));
  if (fragment.get("code")) {
    document.getElementById("code").value = fragment.get("code");
    history.replaceState(null, "", location.pathname);
  }
  setup.addEventListener("submit", async (event) => {
    event.preventDefault();
    shown("");
    const code = document.getElementById("code").value;
    try {
      const options = await passkeys.post("/setup/options",
        {code, name: document.getElementById("name").value});
      await passkeys.post("/setup/passkey", {code, credential: await passkeys.created(options)});
      setup.hidden = true;
      document.getElementById("second").hidden = false;
      step(2);
    } catch (error) { shown(error.message); }
  });
  // After the passkeys, the setup asks which source logs other people in.
  const askPeople = () => {
    document.getElementById("second").hidden = true;
    document.getElementById("people-source").hidden = false;
    step(3);
  };
  document.getElementById("add-second").addEventListener("click", async () => {
    try { await passkeys.add(); askPeople(); }
    catch (error) { shown(error.message); }
  });
  document.getElementById("skip").addEventListener("click", askPeople);
  document.getElementById("people-passkey").addEventListener("click", () => location.assign("/"));
  // An OIDC provider: the passkey source goes off, and the Sign-in page adds
  // the provider. An administrator's passkeys still log in.
  document.getElementById("people-oidc").addEventListener("click", async () => {
    try {
      const listedAnswer = await fetch("/identity-sources/list");
      if (!listedAnswer.ok) throw new Error(await messageOf(listedAnswer, "The change failed."));
      const listed = await jsonOf(listedAnswer);
      const passkeySource = Array.isArray(listed?.sources)
        ? listed.sources.find((source) => source.kind === "passkey") : null;
      if (!passkeySource) throw new Error("The change failed.");
      const answer = await fetch(`/identity-sources/${encodeURIComponent(passkeySource.id)}/status`,
        {method: "PUT", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({enabled: false})});
      if (!answer.ok) throw new Error(await messageOf(answer, "The change failed."));
      location.assign("/sign-in");
    } catch (error) { shown(error.message || "The change failed."); }
  });
}
const invitation = document.getElementById("invitation");
if (invitation) {
  const code = new URLSearchParams(location.hash.slice(1)).get("code") || "";
  history.replaceState(null, "", location.pathname);
  if (!code) shown("The link holds no invitation code. Open the link that you got.");
  // An Invitation of an OIDC source logs in through it; one of the passkey
  // source asks for a name and a passkey.
  (async () => {
    if (!code) return;
    const answer = await fetch("/invitation/oidc", {method: "POST",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({code})});
    const data = (await jsonOf(answer)) || {};
    if (answer.status === 409 && data.passkey) { invitation.hidden = false; return; }
    if (!answer.ok) { shown(refusalMessage(data) ?? "The invitation is not valid."); return; }
    const next = nextOf(data, {provider: true});
    if (typeof data.source !== "string" || next === null) {
      shown("The invitation is not valid.");
      return;
    }
    document.getElementById("invitation-provider-rule").textContent =
      `An administrator invited you. Log in through ${data.source} to make your account.`;
    const go = document.getElementById("invitation-provider-go");
    go.textContent = `Log in through ${data.source}`;
    go.addEventListener("click", () => location.assign(next));
    document.getElementById("invitation-provider").hidden = false;
  })();
  invitation.addEventListener("submit", async (event) => {
    event.preventDefault();
    shown("");
    try {
      const options = await passkeys.post("/invitation/options",
        {code, name: document.getElementById("name").value});
      goTo(await passkeys.post("/invitation/passkey", {credential: await passkeys.created(options)}));
    } catch (error) { shown(error.message); }
  });
}
const link = document.getElementById("link");
if (link) {
  const code = new URLSearchParams(location.hash.slice(1)).get("code") || "";
  history.replaceState(null, "", location.pathname);
  let started = null;
  (async () => {
    if (!code) { shown("The link holds no Link Code. Open the link that you got."); return; }
    try { started = await passkeys.post("/link/options", {code}); }
    catch (error) { shown(error.message); return; }
    if (typeof started?.account !== "string" || !Array.isArray(started.passkeys)) {
      shown(`${UNEXPECTED_ANSWER} Open the link again.`);
      return;
    }
    document.getElementById("link-account").textContent =
      `This Link Code adds a passkey to the account ${started.account}.`;
    const list = document.getElementById("link-passkeys");
    started.passkeys.forEach((passkey) => {
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = true;
      box.value = passkey.id;
      const used = passkey.last_used_at ? new Date(passkey.last_used_at).toLocaleDateString() : "never";
      label.append(box, ` ${passkey.name} · last used ${used}`);
      list.append(label);
    });
    document.getElementById("link-old").hidden = !started.passkeys.length;
    link.querySelector("button").disabled = false;
  })();
  link.addEventListener("submit", async (event) => {
    event.preventDefault();
    shown("");
    const remove = [...link.querySelectorAll("input:checked")].map((box) => box.value);
    try {
      goTo(await passkeys.post("/link/passkey",
        {credential: await passkeys.created(started.options,
          "Log in with it, or use another device."),
        remove}));
    } catch (error) { shown(error.message); }
  });
}
const providers = document.getElementById("providers");
if (providers) {
  // The identity providers first, and the passkey button below (user story 8).
  (async () => {
    const answer = await fetch("/login/sources");
    const listed = answer.ok ? await jsonOf(answer) : null;
    if (!Array.isArray(listed?.sources)) return;
    listed.sources.forEach((source) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = source.available
        ? `Log in with ${source.name}` : `${source.name} is not available`;
      button.disabled = !source.available;
      button.addEventListener("click", async () => {
        shown("");
        try { goTo(await passkeys.post(`/login/sources/${encodeURIComponent(source.id)}`), true); }
        catch (error) { shown(error.message); }
      });
      providers.append(button, document.createElement("br"));
    });
  })();
}
const login = document.getElementById("login");
if (login) {
  login.addEventListener("click", async () => {
    shown("");
    try {
      goTo(await passkeys.logIn());
    } catch (error) { shown(error.message); }
  });
}
"""
)
