"""The routes of the Accounts page and of the page of one account: the
Machine Accounts and their API Keys (ADRs 0146, 0151), the Invitations
(ADR 0137), the role, the disable and the delete (ADR 0143), and the Limit
Override (ADR 0142).

Each route checks an administrative permission of the ``install`` scope
(ADR 0149), so its account ID is a path parameter and not the target of a
grant. The store refuses an account ID that names no account of the kind the
route needs. A role change, a disable and a delete run under the guard of an
administrator who can log in, in the store's transaction.

A new API Key and a new Invitation code each leave the service once, in the
body of the create response. No other response, no log line and no Audit
Record holds them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import UTC, datetime
from typing import Annotated, TypeVar, get_args

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from katra.account_model import (
    DEFAULT_KEY_DAYS,
    INVITATION_LIFE,
    KEY_WARNING,
    LINK_CODE_LIFE,
    MAX_ACCOUNT_NAME_CHARS,
    MAX_API_KEYS,
    MAX_NOTE_CHARS,
    AccountName,
    KeyDays,
    Role,
)
from katra.accounts import AccountRefusal, InvitationTargetRefusal, PasskeyRefusal
from katra.audit import AuditRow, emit
from katra.authorization import PASSKEY_SOURCE_OFF_ROLES, Caller, granted_owner
from katra.budgets import LimitOverride
from katra.jobs import WorkStore
from katra.sources import plain_name
from katra.store_backends import audited_account_delete
from webapp.login import access, recent_login_fields
from webapp.page import json_body, json_message

#: The most bytes that a body of a route of an administration page holds.
MAX_ACCOUNTS_BODY_BYTES = 16 * 1024

_NO_MACHINE = "No Machine Account has this ID."


class _NewMachine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: AccountName


class _NewKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    days: KeyDays


class _NewInvitation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Role
    #: The source of the Invitation; none gives the source for people.
    source_id: Annotated[str, Field(max_length=64)] | None = None
    note: (
        Annotated[str, Field(max_length=MAX_NOTE_CHARS), AfterValidator(plain_name)]
        | None
    ) = None


class _NewRole(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Role


class _NewStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool


class _Delete(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    #: The typed job count (ADR 0143).
    jobs: Annotated[int, Field(ge=0)]


#: The answer to each refusal of a change of an account.
_REFUSED: dict[AccountRefusal, tuple[int, str]] = {
    "no-account": (404, "No account has this ID."),
    "machine-account": (409, "A Machine Account always has the member role."),
    "no-passkey-account": (
        409,
        "The account has no passkey login, so a Link Code cannot add a passkey.",
    ),
    "account-disabled": (409, "The account is disabled. Re-enable it first."),
    "jobs-in-flight": (
        409,
        (
            "A job of the account runs or waits in the queue, so Katra deleted"
            " nothing. Disable the account to fail its queued jobs, and delete"
            " it after its running jobs end."
        ),
    ),
    "job-count": (
        409,
        (
            "The typed job count is not the account's job count, so Katra"
            " deleted nothing. Load the page again and type the count that it"
            " shows."
        ),
    ),
    "no-administrator": (
        409,
        (
            "Katra refused the change: after it, no administrator could log in."
            " Give another account the administrator role first."
        ),
    ),
}


#: The answer to each refusal of the removal of a passkey.
_PASSKEY_REFUSED: dict[PasskeyRefusal, tuple[int, str]] = {
    "no-passkey": (404, "The account has no passkey with this ID."),
    "last-way-in": (
        409,
        (
            "This passkey is your only way in, so Katra keeps it. Add another"
            " passkey first."
        ),
    ),
    "no-administrator": _REFUSED["no-administrator"],
}

#: The refusal words of one store.
_Refusal = TypeVar("_Refusal", bound=str)


#: The message of each refusal of a new Invitation; each answers 409.
_INVITATION_REFUSED: dict[InvitationTargetRefusal, str] = {
    "no-source": "No identity source for people has this ID.",
    "mapped-source": (
        "This identity source cannot take an Invitation: a source with a"
        " group mapping gives the role itself."
    ),
    "source-off": (
        "The passkey source is off, so only a passkey administrator logs in"
        " through it. Invite through the source that is on."
    ),
}


def answer_change(
    made: list[AuditRow] | _Refusal, refused: Mapping[_Refusal, tuple[int, str]]
) -> Response:
    """The answer to a change on an administration page: whether it changed
    anything, or the status and the message of its refusal in ``refused``."""
    if isinstance(made, list):
        emit(made)
        return JSONResponse({"changed": bool(made)})
    status, message = refused[made]
    return json_message(status, message)


async def read_body(request: Request, model: type[BaseModel]) -> BaseModel | None:
    """The body of a route of an administration page, or ``None`` where it
    is not valid."""
    try:
        return model.model_validate(await json_body(request, MAX_ACCOUNTS_BODY_BYTES))
    except ValidationError:
        return None


def add_account_routes(
    app: FastAPI,
    fail_queued_of: Callable[[Collection[str]], Awaitable[None]],
    store: WorkStore,
) -> None:
    """Add the JSON routes of the Accounts page to ``app``."""

    @app.get("/accounts/list")
    async def account_list(request: Request) -> Response:
        """Each account, and each API Key with its hint and no key.

        An account states ``web_login``
        (:attr:`~katra.account_model.Account.web_login`), and the page reads it
        to tell a Machine Account from a person. The list marks a key that is
        still valid and expires in the next ``KEY_WARNING`` as ``expiring``,
        and a key past its expiry as ``expired``.
        """
        store = access(request).accounts
        now = datetime.now(UTC)
        passkey_off = not any(
            source.enabled
            for source in await store.identity_sources()
            if source.kind == "passkey"
        )
        passkey_owners = await store.passkey_owners() if passkey_off else frozenset()
        return JSONResponse(
            {
                "accounts": [
                    {
                        "owner_id": account.owner_id,
                        "name": account.name,
                        "web_login": account.web_login,
                        "role": account.role,
                        "disabled": account.disabled_at is not None,
                        "made_by_recovery": account.made_by_recovery,
                        # A passkey administrator account beside an OIDC
                        # source for people (ADR 0151).
                        "passkey_administrator": account.role
                        in PASSKEY_SOURCE_OFF_ROLES
                        and account.owner_id in passkey_owners,
                    }
                    for account in await store.all_accounts()
                ],
                "invitations": [
                    {
                        "id": invitation.digest,
                        "role": invitation.role,
                        "note": invitation.note,
                        "created_at": invitation.created_at.isoformat(),
                        "expires_at": invitation.expires_at.isoformat(),
                    }
                    for invitation in await store.invitations()
                ],
                "keys": [
                    {
                        "id": key.id,
                        "owner_id": key.owner_id,
                        "label": key.label,
                        "created_at": key.created_at.isoformat(),
                        "expires_at": key.expires_at.isoformat(),
                        "last_used_at": None
                        if key.last_used_at is None
                        else key.last_used_at.isoformat(),
                        "expired": key.expired(now),
                        "expiring": key.expiring(now),
                    }
                    for key in await store.api_keys()
                ],
                "key_days": list(get_args(KeyDays)),
                "default_key_days": DEFAULT_KEY_DAYS,
                "max_keys": MAX_API_KEYS,
                "warning_days": KEY_WARNING.days,
                "invitation_days": INVITATION_LIFE.days,
                "max_note_chars": MAX_NOTE_CHARS,
                "max_name_chars": MAX_ACCOUNT_NAME_CHARS,
                **recent_login_fields(request.state.caller),
            }
        )

    @app.post("/accounts/machines")
    async def make_machine(request: Request) -> Response:
        """Make a Machine Account with the ``member`` role (ADR 0146). One
        message answers each body that the model refuses."""
        body = await read_body(request, _NewMachine)
        if not isinstance(body, _NewMachine):
            return json_message(
                400,
                f"Send only a name of 1 to {MAX_ACCOUNT_NAME_CHARS} characters"
                " on one line.",
            )
        caller: Caller = request.state.caller
        owner_id, rows = await access(request).accounts.make_machine(
            body.name, caller.actor
        )
        emit(rows)
        return JSONResponse({"owner_id": owner_id}, status_code=201)

    @app.post("/accounts/{owner_id}/api-keys")
    async def make_key(owner_id: str, request: Request) -> Response:
        """Issue an API Key, and show it once (ADR 0151)."""
        body = await read_body(request, _NewKey)
        if not isinstance(body, _NewKey):
            *first, last = (str(days) for days in get_args(KeyDays))
            return json_message(
                400, f"A key expires after {', '.join(first)} or {last} days."
            )
        caller: Caller = request.state.caller
        made = await access(request).accounts.issue_api_key(
            owner_id, days=body.days, actor=caller.actor
        )
        match made:
            case "no-machine-account":
                return json_message(404, _NO_MACHINE)
            case "key-limit":
                return json_message(
                    409,
                    f"A Machine Account holds at most {MAX_API_KEYS} API Keys."
                    " Revoke one first.",
                )
        issued, rows = made
        emit(rows)
        return JSONResponse(
            {
                "id": issued.id,
                "key": issued.key,
                "hint": issued.hint,
                "expires_at": issued.expires_at.isoformat(),
            },
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/accounts/{owner_id}/api-keys/{key_id}")
    async def revoke_key(owner_id: str, key_id: str, request: Request) -> Response:
        """Revoke an API Key. The next request with it gets the refusal of an
        unknown key."""
        caller: Caller = request.state.caller
        rows = await access(request).accounts.revoke_api_key(
            owner_id, key_id, caller.actor
        )
        if rows is None:
            return json_message(404, "The account has no API Key with this ID.")
        emit(rows)
        return Response(status_code=204)

    @app.post("/accounts/invitations")
    async def make_invitation(request: Request) -> Response:
        """Make an Invitation, and show its link once (ADR 0137)."""
        body = await read_body(request, _NewInvitation)
        if not isinstance(body, _NewInvitation):
            return json_message(
                400,
                "Send a role, administrator or member, and an optional note of"
                f" at most {MAX_NOTE_CHARS} characters on one line.",
            )
        caller: Caller = request.state.caller
        gate = access(request)
        made = await gate.accounts.invite(
            body.role, body.note, caller.actor, body.source_id
        )
        if isinstance(made, str):
            return json_message(409, _INVITATION_REFUSED[made])
        issued, rows = made
        emit(rows)
        return JSONResponse(
            {
                "link": f"{gate.origin}/invitation#code={issued.code}",
                "id": issued.view.digest,
                "expires_at": issued.view.expires_at.isoformat(),
            },
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/accounts/invitations/{invitation_id}")
    async def revoke_invitation(invitation_id: str, request: Request) -> Response:
        """Revoke an Invitation. Its link then reads as an unknown code."""
        caller: Caller = request.state.caller
        rows = await access(request).accounts.revoke_invitation(
            invitation_id, caller.actor
        )
        if rows is None:
            return json_message(404, "No open Invitation has this ID.")
        emit(rows)
        return Response(status_code=204)

    @app.post("/accounts/{owner_id}/link-codes")
    async def make_link_code(owner_id: str, request: Request) -> Response:
        """Make a Link Code, and show its link once (ADR 0144)."""
        caller: Caller = request.state.caller
        gate = access(request)
        made = await gate.accounts.make_link_code(owner_id, caller.actor)
        if not isinstance(made, tuple):
            status, message = _REFUSED[made]
            return json_message(status, message)
        issued, rows = made
        emit(rows)
        body = {
            "link": f"{gate.origin}/link#code={issued.code}",
            "id": issued.view.digest,
            "expires_at": issued.view.expires_at.isoformat(),
        }
        if issued.machine:
            # The program of a Machine Account sends the bare code to
            # ``POST /v1/account/link`` (ADR 0146).
            body["code"] = issued.code
        return JSONResponse(
            body,
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/accounts/{owner_id}/link-codes/{link_code_id}")
    async def revoke_link_code(
        owner_id: str, link_code_id: str, request: Request
    ) -> Response:
        """Revoke a Link Code. Its link then reads as an unknown code."""
        caller: Caller = request.state.caller
        rows = await access(request).accounts.revoke_link_code(
            owner_id, link_code_id, caller.actor
        )
        if rows is None:
            return json_message(404, "The account has no open Link Code with this ID.")
        emit(rows)
        return Response(status_code=204)

    @app.delete("/accounts/{owner_id}/passkeys/{passkey_id}")
    async def remove_passkey(
        owner_id: str, passkey_id: str, request: Request
    ) -> Response:
        """Remove a passkey, and end each session that it started (ADR 0151).

        A person's removal of an own passkey keeps a way in. An
        administrator's removal of another account's passkey is direct, under
        the administrator guard. The answer states whether the caller's own
        session ended, and how many other sessions the account holds, so the
        page can offer to end them. Only a removal on the caller's own account
        can end the caller's session, since a session names a passkey of its
        own account.
        """
        caller: Caller = request.state.caller
        owner = granted_owner(request)
        gate = access(request)
        made = await gate.accounts.remove_passkey(
            owner,
            passkey_id,
            keep_a_way_in=owner == caller.account.owner_id,
            actor=caller.actor,
            rp_id=gate.rp_id,
        )
        if not isinstance(made, list):
            status, message = _PASSKEY_REFUSED[made]
            return json_message(status, message)
        emit(made)
        live, ended = await gate.accounts.sessions_of(
            owner, gate.timeouts, rp_id=gate.rp_id
        )
        emit(ended)
        mine = request.state.session.id_sha256
        own = owner == caller.account.owner_id
        return JSONResponse(
            {
                "session_ended": own and all(held.id_sha256 != mine for held in live),
                "other_sessions": sum(held.id_sha256 != mine for held in live),
            }
        )

    @app.get("/accounts/{owner_id}/detail")
    async def account_detail(owner_id: str, request: Request) -> Response:
        """One account, as its page shows it: its ways in and its sessions."""
        detail = await access(request).accounts.account_detail(owner_id)
        if detail is None:
            return json_message(404, "No account has this ID.")
        account = detail.account
        limits = await access(request).accounts.limits(owner_id)
        return JSONResponse(
            {
                "owner_id": account.owner_id,
                "name": account.name,
                "web_login": account.web_login,
                "role": account.role,
                "disabled": account.disabled_at is not None,
                "made_by_recovery": account.made_by_recovery,
                "created_at": detail.created_at.isoformat(),
                "sessions": detail.sessions,
                "link_codes": [
                    {
                        "id": code.digest,
                        "created_at": code.created_at.isoformat(),
                        "expires_at": code.expires_at.isoformat(),
                    }
                    for code in detail.link_codes
                ],
                "link_code_days": LINK_CODE_LIFE.days,
                "takes_link_code": detail.takes_link_code,
                "jobs": detail.jobs,
                "limits": limits.model_dump(),
                **recent_login_fields(request.state.caller),
                "principals": [
                    {
                        "source": principal.source_name,
                        "link_method": principal.link_method,
                        "linked_at": principal.linked_at.isoformat(),
                        "last_login_at": _time(principal.last_login_at),
                        "passkeys": [
                            {
                                "id": passkey.id,
                                "name": passkey.name,
                                "created_at": passkey.created_at.isoformat(),
                                "last_used_at": _time(passkey.last_used_at),
                            }
                            for passkey in principal.passkeys
                        ],
                    }
                    for principal in detail.principals
                ],
            }
        )

    @app.put("/accounts/{owner_id}/role")
    async def change_role(owner_id: str, request: Request) -> Response:
        """Change the role of an account (ADR 0143)."""
        body = await read_body(request, _NewRole)
        if not isinstance(body, _NewRole):
            return json_message(400, "Send a role: administrator or member.")
        caller: Caller = request.state.caller
        gate = access(request)
        return answer_change(
            await gate.accounts.change_role(
                owner_id, body.role, actor=caller.actor, rp_id=gate.rp_id
            ),
            _REFUSED,
        )

    @app.put("/accounts/{owner_id}/status")
    async def change_status(owner_id: str, request: Request) -> Response:
        """Disable or re-enable an account (ADR 0143). A disable fails each
        queued job of the account."""
        body = await read_body(request, _NewStatus)
        if not isinstance(body, _NewStatus):
            return json_message(400, "Send enabled: true or false.")
        caller: Caller = request.state.caller
        gate = access(request)
        made = await gate.accounts.set_enabled(
            owner_id, body.enabled, actor=caller.actor, rp_id=gate.rp_id
        )
        if isinstance(made, list) and not body.enabled:
            await fail_queued_of({owner_id})
        return answer_change(made, _REFUSED)

    @app.delete("/accounts/{owner_id}")
    async def delete_account(owner_id: str, request: Request) -> Response:
        """Delete an account and its work (ADRs 0143, 0154). The body holds
        the typed job count, and the delete refuses a count that is not the
        account's job count. Each deleted job keeps its usage row. The answer
        states whether the caller's own session ended."""
        body = await read_body(request, _Delete)
        if not isinstance(body, _Delete):
            return json_message(400, "Type the job count of the account.")
        caller: Caller = request.state.caller
        gate = access(request)
        deleted = await audited_account_delete(
            store,
            owner_id,
            typed_jobs=body.jobs,
            actor=caller.actor,
            rp_id=gate.rp_id,
        )
        if isinstance(deleted, str):
            status, message = _REFUSED[deleted]
            return json_message(status, message)
        emit(deleted.audit)
        return JSONResponse({"session_ended": owner_id == caller.account.owner_id})

    @app.put("/accounts/{owner_id}/limits")
    async def change_limits(owner_id: str, request: Request) -> Response:
        """Replace the Limit Override of an account (ADR 0142). A limit that
        the body leaves out or sends as null uses the install value."""
        body = await read_body(request, LimitOverride)
        if not isinstance(body, LimitOverride):
            return json_message(
                400,
                "Send each limit as a whole number in its range, or null for"
                " the install value.",
            )
        caller: Caller = request.state.caller
        return answer_change(
            await access(request).accounts.set_limits(
                owner_id, body, actor=caller.actor
            ),
            _REFUSED,
        )


def _time(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()
