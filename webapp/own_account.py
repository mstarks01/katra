"""The routes of the caller's own account page and of the Sessions page
(ADRs 0139, 0151).

A person reads the passkeys and the sessions of the person's own account.
Each end of a session needs a recent login (ADR 0139). The end of the
sessions of one account checks ``sessions.delete_own`` for the caller's own
account and ``sessions.delete_any`` for another, so an administrator ends the
sessions of any account; the end of each session of the install checks
``sessions.delete_any``. Each end keeps the caller's own session.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, ValidationError

from katra.account_model import MAX_PASSKEY_NAME_CHARS, MAX_PASSKEYS, PasskeyName
from katra.accounts import SessionEnd
from katra.audit import emit
from katra.authorization import Caller, granted_owner, held
from webapp.accounts_page import MAX_ACCOUNTS_BODY_BYTES
from webapp.login import access, recent_login_fields
from webapp.page import json_body, json_message


class _NewName(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: PasskeyName


def _ended_by(request: Request, owner_id: str | None) -> SessionEnd:
    """The cause of an end that the caller asked for: ``person-ended`` for the
    caller's own account, ``administrator-ended`` for another or for the
    install."""
    caller: Caller = request.state.caller
    if owner_id == caller.account.owner_id:
        return "person-ended"
    return "administrator-ended"


def add_own_account_routes(app: FastAPI) -> None:
    """Add the JSON routes of the Sessions page to ``app``."""

    @app.get("/account/detail")
    async def own_detail(request: Request) -> Response:
        """The caller's own account, as its page shows it: its passkeys, the
        passkey of this session, and the number of other sessions."""
        caller: Caller = request.state.caller
        gate = access(request)
        detail = await gate.accounts.account_detail(caller.account.owner_id)
        if detail is None:
            return json_message(404, "No account has this ID.")
        live, ended = await gate.accounts.sessions_of(
            caller.account.owner_id, gate.timeouts, rp_id=gate.rp_id
        )
        emit(ended)
        session = request.state.session
        return JSONResponse(
            {
                "owner_id": caller.account.owner_id,
                "name": caller.account.name,
                "role": caller.account.role,
                "passkeys": [
                    {
                        "id": passkey.id,
                        "name": passkey.name,
                        "created_at": passkey.created_at.isoformat(),
                        "last_used_at": None
                        if passkey.last_used_at is None
                        else passkey.last_used_at.isoformat(),
                        "current": passkey.id == session.passkey_id,
                    }
                    for principal in detail.principals
                    for passkey in principal.passkeys
                ],
                # The page offers passkeys only to a session of the passkey
                # source. A passkey login does not go through the provider of
                # an OIDC session (ADRs 0151, 0154).
                "on_passkey_source": session.on_passkey_source,
                "max_passkeys": MAX_PASSKEYS,
                "max_name_chars": MAX_PASSKEY_NAME_CHARS,
                "other_sessions": sum(
                    one.id_sha256 != session.id_sha256 for one in live
                ),
                **recent_login_fields(caller),
            }
        )

    @app.put("/account/passkeys/{passkey_id}")
    async def rename_passkey(passkey_id: str, request: Request) -> Response:
        """Give one of the caller's passkeys a new name (#2425 D3)."""
        try:
            body = _NewName.model_validate(
                await json_body(request, MAX_ACCOUNTS_BODY_BYTES)
            )
        except ValidationError:
            return json_message(
                400,
                f"Send a name of 1 to {MAX_PASSKEY_NAME_CHARS} characters on one line.",
            )
        caller: Caller = request.state.caller
        rows = await access(request).accounts.rename_passkey(
            granted_owner(request), passkey_id, body.name, caller.actor
        )
        if rows is None:
            return json_message(404, "Your account has no passkey with this ID.")
        emit(rows)
        return Response(status_code=204)

    @app.get("/sessions/list")
    async def session_list(request: Request) -> Response:
        """Each live session of the caller's account, newest login first, and
        which one is the caller's."""
        caller: Caller = request.state.caller
        gate = access(request)
        live, ended = await gate.accounts.sessions_of(
            caller.account.owner_id, gate.timeouts, rp_id=gate.rp_id
        )
        emit(ended)
        mine = request.state.session.id_sha256
        return JSONResponse(
            {
                "owner_id": caller.account.owner_id,
                "sessions": [
                    {
                        "id": one.id_sha256,
                        "browser_label": one.browser_label,
                        "login_at": one.login_at.isoformat(),
                        "last_used_at": one.last_used_at.isoformat(),
                        "current": one.id_sha256 == mine,
                    }
                    for one in live
                ],
                # The page shows the end of each session of the install only
                # where the caller's role holds its permission.
                "end_install": "sessions.delete_any" in held(caller.role),
                **recent_login_fields(caller),
            }
        )

    @app.delete("/sessions/{session_id}")
    async def end_one(session_id: str, request: Request) -> Response:
        """End one session of the caller's account."""
        caller: Caller = request.state.caller
        owner = granted_owner(request)
        rows = await access(request).accounts.end_sessions_of(
            owner,
            keep=request.state.session.id_sha256,
            cause=_ended_by(request, owner),
            actor=caller.actor,
            session_id=session_id,
        )
        if not rows:
            return json_message(404, "Your account has no other session with this ID.")
        emit(rows)
        return Response(status_code=204)

    @app.delete("/accounts/{owner_id}/sessions")
    async def end_of_account(request: Request) -> Response:
        """End each session of one account, except the caller's own."""
        return await _end(request, granted_owner(request))

    @app.delete("/sessions")
    async def end_of_install(request: Request) -> Response:
        """End each session of the install, except the caller's own."""
        return await _end(request, None)


async def _end(request: Request, owner_id: str | None) -> Response:
    caller: Caller = request.state.caller
    rows = await access(request).accounts.end_sessions_of(
        owner_id,
        keep=request.state.session.id_sha256,
        cause=_ended_by(request, owner_id),
        actor=caller.actor,
    )
    emit(rows)
    return JSONResponse({"ended": len(rows)})
