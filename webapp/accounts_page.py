"""The routes of the Accounts page: the Machine Accounts and their API Keys
(ADRs 0146, 0151).

Each route checks an administrative permission of the ``install`` scope
(ADR 0149), so its account ID is a path parameter and not the target of a
grant. The store refuses an account ID that names no Machine Account.

A new API Key leaves the service once, in the body of the create response.
No other response, no log line and no Audit Record holds it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import get_args

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from katra.account_model import (
    DEFAULT_KEY_DAYS,
    KEY_WARNING,
    MAX_API_KEYS,
    KeyDays,
)
from katra.audit import emit
from katra.authorization import Caller
from katra.sources import plain_name
from webapp.login import access
from webapp.page import json_body

#: The most bytes that a body of an Accounts route holds.
MAX_ACCOUNTS_BODY_BYTES = 16 * 1024
#: The most characters of a Machine Account's name.
MAX_ACCOUNT_NAME_CHARS = 200

_NO_MACHINE = "No Machine Account has this ID."


class _NewMachine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=MAX_ACCOUNT_NAME_CHARS)

    @field_validator("name")
    @classmethod
    def _plain(cls, value: str) -> str:
        value = plain_name(value.strip())
        if not value:
            raise ValueError("is empty")
        return value


class _NewKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    days: KeyDays = DEFAULT_KEY_DAYS


def _message(status: int, message: str) -> JSONResponse:
    return JSONResponse({"message": message}, status_code=status)


async def _read(request: Request, model: type[BaseModel]) -> BaseModel | None:
    """The body of an Accounts route, or ``None`` where it is not valid."""
    try:
        return model.model_validate(await json_body(request, MAX_ACCOUNTS_BODY_BYTES))
    except ValidationError:
        return None


def add_account_routes(app: FastAPI) -> None:
    """Add the JSON routes of the Accounts page to ``app``."""

    @app.get("/accounts/list")
    async def account_list(request: Request) -> Response:
        """Each account, and each API Key with its hint and no key. A key
        that expires in the next ``KEY_WARNING`` is marked ``expiring``."""
        store = access(request).accounts
        now = datetime.now(UTC)
        return JSONResponse(
            {
                "accounts": [
                    {
                        "owner_id": account.owner_id,
                        "name": account.name,
                        "kind": account.kind,
                        "role": account.role,
                        "disabled": account.disabled_at is not None,
                    }
                    for account in await store.all_accounts()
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
                        "expiring": key.expiring(now),
                    }
                    for key in await store.api_keys()
                ],
                "key_days": list(get_args(KeyDays)),
                "default_key_days": DEFAULT_KEY_DAYS,
                "max_keys": MAX_API_KEYS,
                "warning_days": KEY_WARNING.days,
            }
        )

    @app.post("/accounts/machines")
    async def make_machine(request: Request) -> Response:
        """Make a Machine Account with the ``member`` role (ADR 0146)."""
        body = await _read(request, _NewMachine)
        if not isinstance(body, _NewMachine):
            return _message(
                400,
                f"Give a name of 1 to {MAX_ACCOUNT_NAME_CHARS} characters on one line.",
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
        body = await _read(request, _NewKey)
        if not isinstance(body, _NewKey):
            days = ", ".join(str(days) for days in get_args(KeyDays))
            return _message(400, f"A key expires after {days} days.")
        caller: Caller = request.state.caller
        made = await access(request).accounts.issue_api_key(
            owner_id, days=body.days, actor=caller.actor
        )
        match made:
            case "no-machine-account":
                return _message(404, _NO_MACHINE)
            case "key-limit":
                return _message(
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
            return _message(404, "This API Key is no longer held.")
        emit(rows)
        return Response(status_code=204)
