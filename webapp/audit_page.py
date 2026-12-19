"""The routes of the Audit page: the list of the Audit Records, their export
and the chain check (ADR 0145).

The permission ``audit.read`` guards each route. Each request writes an
``audit_read`` Audit Record before it reads a row (:func:`record_read`), and
a request whose row does not write gets no answer. The list and the export
read one filter, from the query that the form or the page's URL states. With
no ``since`` and no ``record``, it starts 24 hours ago. The export gives
each row as one JSON line through the ``ocsf`` encoder, with the chain
hashes.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, get_args

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
)

from katra.audit import (
    ENCODERS,
    AuditEntry,
    AuditEvent,
    AuditFilter,
    AuditOutcome,
    AuditRow,
    emit,
)
from katra.authorization import ID_PATTERNS, caller_of
from katra.frameworks import framework_display_name
from webapp.login import access
from webapp.page import display_name, json_message

#: How far back the list and the export start where the filter sets no
#: ``since``.
DEFAULT_SPAN = timedelta(hours=24)
#: The most rows that one list holds: the newest ones of the filter.
MAX_LISTED = 500
#: The most rows that one read of the export reads.
EXPORT_BATCH = 500
#: The largest sequence number that the ``seq`` column holds in each store:
#: the largest 32-bit integer, because the column is an ``integer`` in
#: PostgreSQL.
MAX_RECORD = 2**31 - 1
#: A record filter as text: an Audit Record's sequence number in ASCII
#: digits, with no sign, no leading zero, no space and no separator.
_RECORD_TEXT = re.compile(r"[1-9][0-9]{0,9}")


#: Each group of the event filter on the Audit page, in the order of the page.
EventGroup = Literal[
    "Sign-in and sessions",
    "Passkeys",
    "Accounts and roles",
    "API Keys and credentials",
    "Invitations and Link Codes",
    "Teams",
    "Identity Sources",
    "Framework Restrictions",
    "Deployment Settings and secrets",
    "Access checks",
    "Audit Records",
]

#: The group of each event in the event filter. Inside a group, the filter
#: lists the events in the order of this table.
EVENT_GROUPS: dict[AuditEvent, EventGroup] = {
    "login": "Sign-in and sessions",
    "login_refused": "Sign-in and sessions",
    "logout": "Sign-in and sessions",
    "session_ended": "Sign-in and sessions",
    "passkey_added": "Passkeys",
    "passkey_renamed": "Passkeys",
    "passkey_removed": "Passkeys",
    "setup_completed": "Accounts and roles",
    "recovery_started": "Accounts and roles",
    "account_created": "Accounts and roles",
    "role_changed": "Accounts and roles",
    "limits_changed": "Accounts and roles",
    "account_disabled": "Accounts and roles",
    "account_enabled": "Accounts and roles",
    "account_deleted": "Accounts and roles",
    "api_key_created": "API Keys and credentials",
    "api_key_revoked": "API Keys and credentials",
    "credential_used": "API Keys and credentials",
    "credential_refused": "API Keys and credentials",
    "invitation_created": "Invitations and Link Codes",
    "invitation_revoked": "Invitations and Link Codes",
    "link_code_created": "Invitations and Link Codes",
    "link_code_revoked": "Invitations and Link Codes",
    "link_code_used": "Invitations and Link Codes",
    "team_created": "Teams",
    "team_renamed": "Teams",
    "team_deleted": "Teams",
    "team_member_added": "Teams",
    "team_member_removed": "Teams",
    "identity_source_created": "Identity Sources",
    "identity_source_changed": "Identity Sources",
    "identity_source_enabled": "Identity Sources",
    "identity_source_disabled": "Identity Sources",
    "identity_source_removed": "Identity Sources",
    "identity_source_tested": "Identity Sources",
    "client_secret_unreadable": "Identity Sources",
    "client_secret_changed_outside": "Identity Sources",
    "principal_linked": "Identity Sources",
    "restriction_changed": "Framework Restrictions",
    "restriction_removed": "Framework Restrictions",
    "settings_changed": "Deployment Settings and secrets",
    "brand_changed": "Deployment Settings and secrets",
    "secret_key_rotated": "Deployment Settings and secrets",
    "secrets_reset": "Deployment Settings and secrets",
    "vendor_access_tested": "Deployment Settings and secrets",
    "access_any": "Access checks",
    "access_refused": "Access checks",
    "rate_limited": "Access checks",
    "audit_read": "Audit Records",
    "audit_swept": "Audit Records",
    "audit_chain_broken": "Audit Records",
}


#: The label of each event on the Audit page, in the filter and in the list.
#: The option value and the query keep the event name. ``{brand}`` stands for
#: the display name; :func:`event_label` fills it.
EVENT_LABELS: dict[AuditEvent, str] = {
    "login": "Login",
    "login_refused": "Login refused",
    "logout": "Logout",
    "session_ended": "Session ended",
    "passkey_added": "Passkey added",
    "passkey_renamed": "Passkey renamed",
    "passkey_removed": "Passkey removed",
    "setup_completed": "Setup completed",
    "recovery_started": "Recovery started",
    "account_created": "Account created",
    "role_changed": "Role changed",
    "limits_changed": "Limit Override changed",
    "account_disabled": "Account disabled",
    "account_enabled": "Account enabled",
    "account_deleted": "Account deleted",
    "api_key_created": "API Key created",
    "api_key_revoked": "API Key revoked",
    "credential_used": "Credential used",
    "credential_refused": "Credential refused",
    "invitation_created": "Invitation created",
    "invitation_revoked": "Invitation revoked",
    "link_code_created": "Link Code created",
    "link_code_revoked": "Link Code revoked",
    "link_code_used": "Link Code used",
    "team_created": "Team created",
    "team_renamed": "Team renamed",
    "team_deleted": "Team deleted",
    "team_member_added": "Team member added",
    "team_member_removed": "Team member removed",
    "identity_source_created": "Identity Source created",
    "identity_source_changed": "Identity Source changed",
    "identity_source_enabled": "Identity Source enabled",
    "identity_source_disabled": "Identity Source disabled",
    "identity_source_removed": "Identity Source removed",
    "identity_source_tested": "Identity Source tested",
    "client_secret_unreadable": "Client secret unreadable",
    "client_secret_changed_outside": "Client secret changed outside {brand}",
    "principal_linked": "Principal linked",
    "restriction_changed": "Framework Restriction changed",
    "restriction_removed": "Framework Restriction removed",
    "settings_changed": "Deployment Settings changed",
    "brand_changed": "Brand name changed",
    "secret_key_rotated": "Secret key rotated",
    "secrets_reset": "Secrets reset",
    "vendor_access_tested": "Vendor connection tested",
    "access_any": "Access to another account's work",
    "access_refused": "Access refused",
    "rate_limited": "Rate limit reached",
    "audit_read": "Audit Records read",
    "audit_swept": "Audit Records swept",
    "audit_chain_broken": "Audit Record chain broken",
}


def event_label(event: AuditEvent, brand_name: str) -> str:
    """The label of ``event`` in the app of the display name ``brand_name``.
    The filter and the list read each label here."""
    return EVENT_LABELS[event].format(brand=brand_name)


def event_groups(
    brand_name: str,
) -> list[tuple[EventGroup, list[tuple[AuditEvent, str]]]]:
    """The groups of the event filter, each with its events and their labels
    (:func:`event_label`), in the order of :data:`EventGroup` and
    :data:`EVENT_GROUPS`."""
    return [
        (
            group,
            [
                (event, event_label(event, brand_name))
                for event, its_group in EVENT_GROUPS.items()
                if its_group == group
            ],
        )
        for group in get_args(EventGroup)
    ]


def _account_id(value: str) -> str:
    if not ID_PATTERNS["account"].fullmatch(value):
        raise ValueError("not an account ID")
    return value


def _record_text(value: object) -> object:
    if not isinstance(value, str) or not _RECORD_TEXT.fullmatch(value):
        raise ValueError("not a record number")
    return value


class _Query(BaseModel):
    """The filter of the list and of the export, as the query states it."""

    model_config = ConfigDict(extra="forbid")

    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    event: AuditEvent | None = None
    outcome: AuditOutcome | None = None
    account: Annotated[str, AfterValidator(_account_id)] | None = None
    record: (
        Annotated[int, BeforeValidator(_record_text), Field(le=MAX_RECORD)] | None
    ) = None


async def record_read(
    request: Request,
    detail: dict[str, Any] | None = None,
    *,
    outcome: AuditOutcome = "allowed",
) -> None:
    """Write the ``audit_read`` Audit Record of a request to the Audit page, or
    of a request whose Settings page data holds the last changes of its rows,
    with the route path and ``detail``. A write that fails raises, so the
    request gets no answer (ADR 0145: no row, no action)."""
    caller = caller_of(request)
    route = getattr(request.scope.get("route"), "path", request.url.path)
    entry = AuditEntry(
        event="audit_read",
        outcome=outcome,
        actor=caller.actor,
        detail={"route": route, **(detail or {})},
    )
    emit(await access(request).tables.audit_records.audit(entry))


async def _filter(request: Request) -> AuditFilter | None:
    """The filter of ``request``, after its Audit Record, or ``None`` where
    the query is not valid."""
    query = request.query_params
    try:
        if len(query.keys()) != len(query.multi_items()):
            raise ValueError("a filter twice")
        given = _Query.model_validate(dict(query))
    except (ValidationError, ValueError):
        await record_read(request, {"reason": "bad-filter"}, outcome="refused")
        return None
    since = given.since
    if since is None and given.record is None:
        since = datetime.now(UTC) - DEFAULT_SPAN
    where = AuditFilter(
        since=since,
        until=given.until,
        event=given.event,
        outcome=given.outcome,
        owner_id=given.account,
        seq=given.record,
    )
    await record_read(
        request, {"filter": given.model_dump(mode="json", exclude_none=True)}
    )
    return where


def _bad_filter() -> Response:
    return json_message(
        400,
        "Give each filter once: since and until as a time with its zone, an"
        " event and an outcome from their lists, an account ID, and a record"
        " number.",
    )


def _audit_row_fields(row: AuditRow, brand_name: str) -> dict[str, Any]:
    """One row as the list shows it, with the label of its event in the app
    of the display name ``brand_name`` and the display name of the framework that
    its detail names."""
    actor = row.entry.actor
    framework = row.entry.detail.get("framework")
    return {
        "seq": row.seq,
        "time": row.time.astimezone(UTC).isoformat(),
        "event": row.entry.event,
        "event_label": event_label(row.entry.event, brand_name),
        "framework_name": None
        if framework is None
        else framework_display_name(str(framework)),
        "outcome": row.entry.outcome,
        "owner_id": actor.owner_id,
        "name": actor.name,
        "email": actor.email,
        "client_address": actor.client_address,
        "request_id": actor.request_id,
        "issuer": actor.issuer,
        "sub": actor.sub,
        "target_kind": row.entry.target_kind,
        "target_id": row.entry.target_id,
        "detail": dict(row.entry.detail),
        "prev_hash": row.prev_hash,
        "hash": row.hash,
    }


def add_audit_routes(app: FastAPI) -> None:
    """Add the JSON routes of the Audit page to ``app``."""

    @app.get("/audit/records")
    async def audit_list(request: Request) -> Response:
        """The newest :data:`MAX_LISTED` rows of the filter, in the order of
        the chain, and whether the filter holds more."""
        where = await _filter(request)
        if where is None:
            return _bad_filter()
        found = await access(request).tables.audit_records.audit_rows(
            where, MAX_LISTED + 1
        )
        brand_name = display_name(request)
        return JSONResponse(
            {
                "since": None if where.since is None else where.since.isoformat(),
                "records": [
                    _audit_row_fields(row, brand_name) for row in found[-MAX_LISTED:]
                ],
                "more": len(found) > MAX_LISTED,
            }
        )

    @app.get("/audit/export.jsonl")
    async def audit_export(request: Request) -> Response:
        """Each row of the filter as one line of JSON Lines, through the
        ``ocsf`` encoder, with the chain hashes. The answer reads the rows in
        batches of :data:`EXPORT_BATCH`, each in its own short read, and
        writes each line as it goes. It ends at the head of the chain when
        the request came, so a row written while it streams is not in it."""
        where = await _filter(request)
        if where is None:
            return _bad_filter()
        tables = access(request).tables
        head = await tables.audit_records.audit_head()

        async def lines() -> AsyncIterator[str]:
            after = 0
            while batch := await tables.audit_records.audit_batch(
                where, after, head, EXPORT_BATCH
            ):
                for row in batch:
                    yield json.dumps(ENCODERS["ocsf"](row)) + "\n"
                after = batch[-1].seq

        return StreamingResponse(
            lines(),
            media_type="application/jsonl",
            headers={
                "Content-Disposition": 'attachment; filename="audit-records.jsonl"'
            },
        )

    checking = asyncio.Lock()

    @app.post("/audit/check")
    async def audit_check(request: Request) -> Response:
        """Check the full chain, and give the first row that breaks it, or
        ``null``. A new break writes its own Audit Record and a security log
        line (:meth:`~katra.audit_records.AuditRecords.check_audit`). One check
        runs at a time in the process: a request while one runs gets 409."""
        if checking.locked():
            await record_read(request, {"reason": "check-running"}, outcome="refused")
            return json_message(409, "A chain check runs now. Try again later.")
        async with checking:
            await record_read(request)
            caller = caller_of(request)
            broken, written = await access(request).tables.audit_records.check_audit(
                caller.actor, "page"
            )
        emit(written)
        return JSONResponse({"broken_at": broken})
