"""The OIDC login of the web app (ADRs 0137, 0139, 0140, 0154).

**A login through a source.** The start keeps ``state``, ``nonce``, the PKCE
verifier and the source in a login record that is used once and lasts 10
minutes; Katra does not use ``request.session``. The callback checks the
``state``, the RFC 9207 ``iss``, the code exchange and the ID Token, then:

* a known identity logs in where its Principal is a way in
  (:func:`katra.account_rows.way_in`);
* an unknown identity gets a ``member`` account on an open source, the role of
  its group on a mapped source, and the role of its Invitation through an
  Invitation; an invitation-only source refuses it with the plain page and
  stores nothing about it;
* a mapped source sets the role at each login, refuses a token with no mapped
  group and binds the account;
* the MFA rule of the source refuses an ``administrator`` login that fails it.

**A test login** starts from an administrator's session, which the login
record keeps. The callback runs :func:`~katra.authorization.authorize` again
for that session and refuses where it ended or lost
``identity_sources.change``. It confirms the source, makes no account, and
keeps the group claim, ``amr`` and ``acr`` in that session only.

**A recent login** of an OIDC session goes through the provider with
``prompt=login`` and ``max_age=0``, and the callback refuses an ``auth_time``
that is absent or more than 60 seconds earlier than the login record.

**The back-channel logout** of each source ends only that source's sessions
that match the token's ``sid``, or its ``sub``. It is the one route of the
web app in the exemption from the ``Sec-Fetch-Site`` check (ADR 0141).
"""

from __future__ import annotations

import asyncio
import logging
import re
from html import escape
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from katra.account_model import (
    LoginClaims,
    LoginPurpose,
    LoginRecord,
    OidcLogin,
    Role,
    SourceRow,
    mfa_lowers,
    mfa_met,
    secret_digest,
)
from katra.audit import AuditEntry, emit
from katra.authorization import Caller, Refusal, authorize, held
from katra.characters import plain_name
from katra.identity_sources import OidcAccountRefusal, OidcLoginWriteRefusal
from katra.log_lines import REQUEST_ID
from katra.login_records import OidcStart
from webapp import oidc
from webapp.identity_sources import oidc_state, redirect_uri, source_client
from webapp.login import (
    LOGIN_COOKIE,
    NO_INVITATION,
    SESSION_COOKIE,
    ConfirmRefusal,
    access,
    browser_label,
    client_actor,
    count_login_start,
    limited,
    live_session,
    panel_head,
    refused_attempt_counted,
    session_of,
    session_owner,
    set_login_cookie,
    set_session_cookie,
)
from webapp.page import (
    NOT_VALID,
    Grants,
    brand_of,
    form_body,
    json_message,
    model_body,
    render,
    response,
)
from webapp.settings_page import SIGN_IN_PATH

logger = logging.getLogger(__name__)

#: The purposes of a login record that the callback takes.
# partial: a passkey response or the setup ends each other purpose
OIDC_PURPOSES: tuple[LoginPurpose, ...] = ("oidc", "invitation", "test_login", "reauth")
#: A return page: a path of this app, with no host, query or fragment. A
#: second slash at the start would name another host.
_RETURN_PAGE = re.compile(r"/(?!/)[A-Za-z0-9/_-]{0,200}")
#: The most values of a group claim that a login reads.
MAX_GROUPS = 200
#: The most characters of an ID Token's ``sid``. The session keeps the
#: ``sid`` unchanged, so that a logout token matches it; a longer one
#: refuses the login.
MAX_SID_CHARS = 1024
#: The most bytes of a back-channel logout request.
MAX_LOGOUT_BYTES = 16 * 1024
#: The most bytes of the body of a login start: one code or one page path.
MAX_START_BODY_BYTES = 16 * 1024

#: What the refusal page and the logged-out page do: an inline style and
#: nothing else. Neither page runs a script or fetches, so each policy holds
#: no ``script-src`` and no ``connect-src``, and keeps
#: ``frame-ancestors 'none'``.
_PLAIN_PAGE = Grants(style=True)

_REFUSAL_PAGE = (
    panel_head("<!--brand--> did not log you in")
    + """<h1><!--brand--> did not log you in</h1>
<p class="muted"><!--brand--> could not log you in through this provider. If you need access, ask an
administrator of <!--brand-->.</p>
<p><a href="/login">Back to the login page</a></p></main>
</body></html>
"""
)

_LOGGED_OUT_PAGE = (
    panel_head("You logged out")
    + """<h1>You logged out of <!--brand--></h1>
<!--provider-->
<p><a href="/login">Log in again</a></p></main>
</body></html>
"""
)


def _refusal_page(
    request: Request, status: int = 403, *, ends_login: bool = True
) -> HTMLResponse:
    """The plain refusal page (ADR 0137). It names no reason and no person.
    It deletes the login cookie unless ``ends_login`` is false."""
    answer = response(
        render(_REFUSAL_PAGE, _PLAIN_PAGE, brand=brand_of(request)), status
    )
    if ends_login:
        answer.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True)
    return answer


def groups_of(claims: dict[str, Any], claim: str | None) -> tuple[str, ...]:
    """The values of the group claim ``claim``: a list of text, or one text
    value. Each other shape holds no group. The mapping and the test login
    call it."""
    if claim is None:
        return ()
    value = claims.get(claim)
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list):
        return tuple(item for item in value[:MAX_GROUPS] if isinstance(item, str))
    return ()


def mapped_role(source: SourceRow, groups: tuple[str, ...]) -> Role | None:
    """The role that the group mapping of ``source`` gives ``groups``: of the
    roles that the groups map to, the one that holds the most permissions
    (:func:`~katra.authorization.held`), so ``administrator`` wins over
    ``member``; ``None`` where no group maps to a role (ADR 0137)."""
    roles = {
        source.group_roles[group] for group in groups if group in source.group_roles
    }
    return max(roles, key=lambda role: (len(held(role)), role), default=None)


def _login_claims(source: SourceRow, claims: dict[str, Any]) -> LoginClaims:
    amr = claims.get("amr")
    acr = claims.get("acr")
    return LoginClaims(
        # A test login of a source with no mapping yet shows ``groups``, the
        # usual name of the claim, so the administrator sees what to map.
        groups=groups_of(claims, source.group_claim or "groups"),
        amr=tuple(item for item in amr if isinstance(item, str))
        if isinstance(amr, list)
        else (),
        acr=acr if isinstance(acr, str) else None,
    )


def _text(claims: dict[str, Any], name: str) -> str | None:
    """The text claim ``name`` on one line with no control character
    (:func:`~katra.characters.plain_name`), at most 200 characters, or ``None``
    for a claim that is absent, empty or of another shape."""
    value = claims.get(name)
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())[:200]
    try:
        return plain_name(text) or None
    except ValueError:
        return None


async def start_login(
    request: Request,
    source: SourceRow,
    purpose: LoginPurpose,
    *,
    invitation_digest: str | None = None,
    return_page: str | None = None,
    link_session: str | None = None,
    named: bool = False,
) -> Response:
    """Start a login through ``source``: a login record and the URL of the
    provider, with the source's name where ``named``. A recent login names
    the Session that asked for it (``link_session``). A source whose secret
    does not decrypt is refused before any redirect (ADR 0150)."""
    state = oidc_state(request)
    client = source_client(source, state.keys())
    if client is None or source.endpoints is None:
        return json_message(409, "This identity source is not available.")
    begun = await asyncio.to_thread(
        oidc.start,
        state.requests,
        oidc.endpoints_of(source.endpoints),
        client,
        redirect_uri(request),
        fresh=purpose == "reauth",
    )
    token = await access(request).tables.login_records.add_login_record(
        purpose,
        invitation_digest=invitation_digest,
        oidc=OidcStart(
            state=begun.state,
            nonce=begun.nonce,
            pkce_verifier=begun.verifier,
            source_id=source.id,
            return_page=return_page,
        ),
        link_session=link_session,
    )
    if token is None:
        return await refused_attempt_counted(request, NO_INVITATION)
    shown = {"next": begun.url} | ({"source": source.name} if named else {})
    answer = JSONResponse(shown)
    set_login_cookie(answer, token)
    return answer


class _Code(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: str = Field(min_length=1, max_length=256)


class _Page(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    page: str = Field(default="/", max_length=200)


def add_oidc_login_routes(app: FastAPI) -> None:
    """Add the OIDC login, callback, back-channel logout and logged-out
    routes to ``app``."""

    @app.get("/login/sources")
    async def login_sources(request: Request) -> Response:
        """The OIDC sources that log people in, which the login page shows
        before the passkey button (user story 8). A source whose client
        secret does not decrypt shows as unavailable (ADR 0150)."""
        keys = oidc_state(request).keys()
        return JSONResponse(
            {
                "sources": [
                    {
                        "id": source.id,
                        "name": source.name,
                        "available": source_client(source, keys) is not None,
                    }
                    for source in await access(
                        request
                    ).tables.identity_sources.identity_sources()
                    if source.logs_people_in
                ]
            }
        )

    @app.post("/login/sources/{source_id}")
    async def login_start(source_id: str, request: Request) -> Response:
        """Start a login through an OIDC source that logs people in."""
        await limited(request)
        count_login_start(request)
        source = await access(request).tables.identity_sources.identity_source(
            source_id
        )
        if source is None or not source.logs_people_in:
            return json_message(404, "No identity source logs people in here.")
        return await start_login(request, source, "oidc")

    @app.post("/invitation/oidc")
    async def invitation_start(request: Request) -> Response:
        """Start the login of an Invitation of an OIDC source. An Invitation
        of the passkey source answers 409 with ``passkey``, and the page asks
        for a name and a passkey."""
        await limited(request)
        count_login_start(request)
        body = await model_body(request, _Code, MAX_START_BODY_BYTES, NOT_VALID)
        found = await access(request).tables.invitations.invitation_source(body.code)
        if found is None:
            return await refused_attempt_counted(request, NO_INVITATION)
        invitation_digest, source = found
        if source.kind == "passkey":
            return JSONResponse({"passkey": True}, status_code=409)
        if not source.logs_people_in:
            return json_message(409, "This identity source is not available.")
        return await start_login(
            request,
            source,
            "invitation",
            invitation_digest=invitation_digest,
            named=True,
        )

    @app.post("/account/confirm/oidc")
    async def confirm_start(request: Request) -> Response:
        """Start the recent login of an OIDC session through its source, with
        ``prompt=login`` and ``max_age=0`` (ADRs 0139, 0140)."""
        count_login_start(request)
        body = await model_body(request, _Page, MAX_START_BODY_BYTES, NOT_VALID)
        page = body.page if _RETURN_PAGE.fullmatch(body.page) else "/"
        session = session_of(request)
        source = await access(request).tables.identity_sources.identity_source(
            session.source_id
        )
        if source is None or source.kind != "oidc" or not source.enabled:
            return json_message(409, "Your session has no provider to confirm with.")
        return await start_login(
            request, source, "reauth", return_page=page, link_session=session.id_sha256
        )

    @app.get("/login/callback", response_class=HTMLResponse)
    async def callback(request: Request) -> Response:
        """The redirect URI of each source. Only a callback with the state of
        the login takes its login record, so a link from another site with
        another state does not cancel an open login. A callback that matches
        no record counts nothing: a page of another site can send it from a
        visitor's address, and it guesses at no secret that a count protects.
        A refusal after a match counts on the ``login`` row (ADR 0151)."""
        await limited(request)
        gate = access(request)
        record = await gate.tables.login_records.take_login_record(
            request.cookies.get(LOGIN_COOKIE, ""),
            OIDC_PURPOSES,
            state=request.query_params.get("state", ""),
        )
        if record is None or record.source_id is None:
            return _refusal_page(request, 400, ends_login=False)
        source = await gate.tables.identity_sources.identity_source(record.source_id)
        # A source that is off gets no code exchange and no UserInfo request.
        # A test login runs on a source that is off.
        off = source is not None and not source.enabled
        if off and record.purpose != "test_login":
            logger.info("refused an OIDC callback: the source is off")
            await refused_attempt_counted(request, "")
            return _refusal_page(request)
        try:
            claims, info = await _checked_claims(request, record, source)
        except oidc.LoginFailed as failed:
            logger.info("refused an OIDC callback: %s", failed)
            await refused_attempt_counted(request, "")
            return _refusal_page(request)
        assert source is not None
        if record.purpose == "test_login":
            if _other_userinfo_sub(claims, info):
                logger.info("refused an OIDC callback: the UserInfo sub differs")
                await refused_attempt_counted(request, "")
                return _refusal_page(request)
            return await _test_login(request, record, source, claims)
        return await _person_login(request, record, source, claims, info)

    @app.post("/logout/backchannel/{source_id}")
    async def backchannel_logout(source_id: str, request: Request) -> Response:
        """End the sessions of this source that match the logout token's
        ``sid``, or its ``sub`` (ADR 0139). A refusal counts on the
        ``backchannel_logout`` row, which no login reads (ADR 0151)."""
        await limited(request, "backchannel_logout")
        gate = access(request)
        source = await gate.tables.identity_sources.identity_source(source_id)
        token = (await form_body(request, MAX_LOGOUT_BYTES)).get("logout_token")
        if (
            source is None
            or source.kind != "oidc"
            or source.client_id is None
            or source.issuer is None
            or source.jwks_url is None
            or not isinstance(token, str)
        ):
            await refused_attempt_counted(request, "", "backchannel_logout")
            return _no_store(400, {"error": "invalid_request"})
        keys = oidc_state(request).source_keys.of(source.jwks_url)
        try:
            claims = await asyncio.to_thread(
                oidc.logout_claims,
                keys,
                token,
                issuer=source.issuer,
                client_id=source.client_id,
            )
        except oidc.LoginFailed as failed:
            logger.info("refused a back-channel logout: %s", failed)
            await refused_attempt_counted(request, "", "backchannel_logout")
            return _no_store(400, {"error": "invalid_request"})
        if not oidc_state(request).logout_ids.first_use(claims):
            logger.info("refused a back-channel logout: the token was used before")
            await refused_attempt_counted(request, "", "backchannel_logout")
            return _no_store(400, {"error": "invalid_request"})
        emit(
            await gate.tables.sessions.end_provider_sessions(
                source_id,
                sid=claims.get("sid") if isinstance(claims.get("sid"), str) else None,
                sub=claims.get("sub") if isinstance(claims.get("sub"), str) else None,
                actor=client_actor(request),
            )
        )
        return _no_store(200, {})

    @app.get("/logged-out", response_class=HTMLResponse)
    async def logged_out(request: Request) -> Response:
        """The logged-out page. It links to the provider's
        ``end_session_endpoint`` of an OIDC source that logs people in, where
        one exists (ADR 0139)."""
        link = ""
        source_id = request.query_params.get("source", "")
        source = (
            await access(request).tables.identity_sources.identity_source(
                source_id[:64]
            )
            if source_id
            else None
        )
        if source is not None and source.logs_people_in and source.endpoints:
            end = oidc.endpoints_of(source.endpoints).end_session
            if end is not None and source.client_id is not None:
                parts = urlsplit(end)
                query = [*parse_qsl(parts.query), ("client_id", source.client_id)]
                href = urlunsplit(parts._replace(query=urlencode(query)))
                link = (
                    f'<p><a href="{escape(href, quote=True)}">Log out of'
                    f" {escape(source.name)} too</a></p>"
                )
        return response(
            render(
                _LOGGED_OUT_PAGE,
                _PLAIN_PAGE,
                brand=brand_of(request),
                provider=link,
            )
        )


def _no_store(status: int, body: dict[str, str]) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


async def _checked_claims(
    request: Request, record: LoginRecord, source: SourceRow | None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The checked claims of the callback's ID Token, and the claims of the
    UserInfo answer, or ``None`` for a source with no UserInfo endpoint
    (maintainer ruling R4 of #2441). It raises
    :class:`~webapp.oidc.LoginFailed`."""
    state = oidc_state(request)
    if (
        source is None
        or source.endpoints is None
        or source.issuer is None
        or source.jwks_url is None
    ):
        raise oidc.LoginFailed("the source is gone")
    client = source_client(source, state.keys())
    if client is None:
        raise oidc.LoginFailed("the source has no readable client secret")
    query = request.query_params
    if "error" in query:
        raise oidc.LoginFailed(f"the provider answered {query.get('error')!r}")
    endpoints = oidc.endpoints_of(source.endpoints)
    oidc.check_iss(endpoints, source.issuer, query.get("iss"))
    code = query.get("code")
    if not code or record.nonce is None or record.pkce_verifier is None:
        raise oidc.LoginFailed("the callback holds no code")
    tokens = await asyncio.to_thread(
        oidc.exchange,
        state.requests,
        endpoints,
        client,
        redirect_uri(request),
        code=code,
        verifier=record.pkce_verifier,
    )
    claims = await asyncio.to_thread(
        oidc.id_token_claims,
        state.source_keys.of(source.jwks_url),
        tokens.id_token,
        issuer=source.issuer,
        client_id=client.client_id,
        nonce=record.nonce,
        fresh_since=record.started_at if record.purpose == "reauth" else None,
    )
    info = await asyncio.to_thread(oidc.userinfo, state.requests, endpoints, tokens)
    return claims, info


def _other_userinfo_sub(claims: dict[str, Any], info: dict[str, Any] | None) -> bool:
    """Whether the UserInfo answer names another ``sub`` than the ID Token
    (OpenID Connect Core 1.0, section 5.3.2). The test login and the
    person's login read it."""
    return info is not None and info.get("sub") != claims["sub"]


def _profile(
    claims: dict[str, Any], info: dict[str, Any] | None, name: str
) -> str | None:
    """The text claim ``name`` of the UserInfo answer, or of the ID Token
    where UserInfo gives none."""
    return _text(info or {}, name) or _text(claims, name)


async def _test_login(
    request: Request, record: LoginRecord, source: SourceRow, claims: dict[str, Any]
) -> Response:
    """Confirm ``source`` for the session that started the test login, where
    that session still holds ``identity_sources.change`` (ADR 0140)."""
    gate = access(request)
    if record.link_session is None:
        return _refusal_page(request)
    session = await live_session(request, record.link_session)
    if session is None:
        return _refusal_page(request)
    caller = Caller.of_session(session, client_actor(request))
    try:
        await authorize(gate.tables, caller, "identity_sources", "change", None)
    except Refusal:
        return _refusal_page(request)
    confirmed = await gate.tables.identity_sources.confirm_source(
        source, session.id_sha256, _login_claims(source, claims), caller.actor
    )
    if isinstance(confirmed, str):
        logger.info("refused a test login: %s", confirmed)
        return _refusal_page(request)
    emit(confirmed)
    answer = RedirectResponse(f"{SIGN_IN_PATH}#{source.id}", status_code=303)
    answer.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True)
    return answer


#: Why the service refuses a person's OIDC login: the ``reason`` of its
#: ``login_refused`` Audit Record and of its log line.
OidcLoginRefusal = (
    Literal[
        "no-web-login",
        "no-mapped-group",
        "sid-too-long",
        "userinfo-sub",
        ConfirmRefusal,
    ]
    | OidcAccountRefusal
    | OidcLoginWriteRefusal
)


async def _refuse_login(
    request: Request, reason: OidcLoginRefusal, owner: Any = None
) -> HTMLResponse:
    """Refuse a person's login with the plain page. A known account gets a
    ``login_refused`` Audit Record (ADR 0145); an unknown identity leaves no
    record (ADR 0137)."""
    gate = access(request)
    if owner is not None:
        emit(
            await gate.tables.audit_records.audit(
                AuditEntry(
                    event="login_refused",
                    outcome="refused",
                    actor=owner.actor(
                        client_actor(request).client_address, REQUEST_ID.get()
                    ),
                    detail={"reason": reason},
                )
            )
        )
    logger.info("refused an OIDC login: %s", reason)
    await refused_attempt_counted(request, "")
    return _refusal_page(request)


async def _person_login(
    request: Request,
    record: LoginRecord,
    source: SourceRow,
    claims: dict[str, Any],
    info: dict[str, Any] | None,
) -> Response:
    """Log a person in through ``source``, or make the account of a first
    login (ADR 0137). The name and the email come from the UserInfo answer
    ``info``, or from the ID Token where UserInfo gives none."""
    gate = access(request)
    login_claims = _login_claims(source, claims)
    sid = claims.get("sid")
    if not isinstance(sid, str) or not sid:
        sid = None
    elif len(sid) > MAX_SID_CHARS:
        return await _refuse_login(request, "sid-too-long")
    login = OidcLogin(
        sub=str(claims["sub"]),
        sid=sid,
        amr=login_claims.amr,
        acr=login_claims.acr,
        name=_profile(claims, info, "name")
        or _profile(claims, info, "preferred_username"),
        email=_profile(claims, info, "email"),
        auth_time=oidc.auth_time(claims),
    )
    role: Role | None = None
    if source.group_claim is not None:
        role = mapped_role(source, groups_of(claims, source.group_claim))
        if role is None:
            return await _refuse_login(request, "no-mapped-group")
    actor = client_actor(request)
    label = browser_label(request.headers.get("user-agent", ""))
    earlier = request.cookies.get(SESSION_COOKIE)
    ends = secret_digest(earlier) if earlier else None
    holder = await gate.tables.identity_sources.oidc_holder(
        source.id, login.sub, gate.rp_id
    )
    met = mfa_met(source.mfa_rule, login.amr, login.acr)
    owner = None if holder is None else holder.account
    if _other_userinfo_sub(claims, info):
        return await _refuse_login(request, "userinfo-sub", owner)
    # A recent login confirms only the account of the Session that asked for
    # it (ADR 0139).
    if record.link_session is not None and (
        holder is None
        or await session_owner(request, record.link_session) != holder.account.owner_id
    ):
        return await _refuse_login(request, "other-account", owner)
    if holder is not None:
        account = holder.account
        reason: OidcLoginRefusal | None = None
        if account.disabled_at is not None:
            reason = "account-disabled"
        elif not account.web_login:
            reason = "no-web-login"
        elif not holder.logs_in:
            reason = "no-way-in"
        elif mfa_lowers(role or account.role, met):
            reason = "mfa"
        if reason is not None:
            return await _refuse_login(request, reason, account)
        logged_in = await gate.tables.identity_sources.log_in_oidc(
            holder,
            login,
            source=source,
            mapped_role=role,
            actor=account.actor(actor.client_address, actor.request_id),
            label=label,
            ends=ends,
            rp_id=gate.rp_id,
        )
        if isinstance(logged_in, str):
            return await _refuse_login(request, logged_in, account)
        token, rows = logged_in
    else:
        invitation = (
            record.invitation_digest if record.purpose == "invitation" else None
        )
        if invitation is None and source.admits != "open":
            return await _refuse_login(request, "no-invitation")
        made = await gate.tables.identity_sources.open_oidc_account(
            source,
            login,
            role=role or "member",
            bind=role is not None,
            invitation_digest=invitation,
            mfa_ok=met,
            actor=actor,
            label=label,
            ends=ends,
        )
        if isinstance(made, str):
            return await _refuse_login(request, made)
        token, rows = made
    emit(rows)
    page = record.return_page or "/"
    answer = RedirectResponse(page if _RETURN_PAGE.fullmatch(page) else "/", 303)
    set_session_cookie(answer, token)
    answer.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True)
    return answer
