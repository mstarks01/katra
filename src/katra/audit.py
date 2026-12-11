"""The Audit Record: a chained row in ``audit_records`` and an OCSF line (ADR 0145).

:func:`katra.audit_records.append` is **the one writer of** ``audit_records``. It
runs inside the caller's write transaction, so a change and its row commit
together. It locks the one ``install`` row, reads the hash of the row before,
and adds the new row with the SHA-256 of that hash and the row's own fields. A
database trigger refuses each ``UPDATE`` of the table, and
``tests/test_audit_lints.py`` fails on any other statement that changes it.

The retention sweep (:meth:`katra.audit_records.AuditRecords.sweep_audit`) is the
one other statement that changes the table: it deletes the oldest rows and
adds a row that holds the hash of the last deleted row. The chain check
(:meth:`katra.audit_records.AuditRecords.check_audit`) starts from that row.

After the commit, :func:`emit` writes each row as one JSON line through the
encoder that :data:`ENCODERS` names. The table has one row, ``ocsf``, which
writes an OCSF 1.10.0 event with the Date/Time profile.

A row holds no token, cookie value, code, API Key or secret value.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from katra.account_model import Actor, TargetKind
from katra.log_lines import AUDIT_EVENT
from katra.sources import text_digest

logger = logging.getLogger("katra.audit")

#: Each event that writes an Audit Record.
AuditEvent = Literal[
    "setup_completed",
    "recovery_started",
    "login",
    "login_refused",
    "logout",
    "session_ended",
    "access_any",
    "access_refused",
    "rate_limited",
    "passkey_added",
    "passkey_removed",
    "passkey_renamed",
    "settings_changed",
    "brand_changed",
    "account_created",
    "api_key_created",
    "api_key_revoked",
    "credential_used",
    "credential_refused",
    "secret_key_rotated",
    "secrets_reset",
    "vendor_access_tested",
    "invitation_created",
    "invitation_revoked",
    "link_code_created",
    "link_code_revoked",
    "link_code_used",
    "role_changed",
    "limits_changed",
    "account_disabled",
    "account_enabled",
    "account_deleted",
    "audit_read",
    "audit_swept",
    "audit_chain_broken",
    "restriction_changed",
    "restriction_removed",
    "team_created",
    "team_renamed",
    "team_deleted",
    "team_member_added",
    "team_member_removed",
    "identity_source_created",
    "identity_source_changed",
    "identity_source_enabled",
    "identity_source_disabled",
    "identity_source_removed",
    "identity_source_tested",
    "client_secret_unreadable",
    "client_secret_changed_outside",
    "principal_linked",
]

#: What started a chain check: an administrator on the Audit page, or the
#: retention sweep.
CheckStart = Literal["page", "sweep"]

#: The ``prev_hash`` of the first row of a chain that no sweep shortened.
CHAIN_START = "0" * 64

#: Whether the service allowed the action.
AuditOutcome = Literal["allowed", "refused"]


@dataclass(frozen=True)
class AuditEntry:
    """One Audit Record before it has a place in the chain."""

    event: AuditEvent
    outcome: AuditOutcome
    actor: Actor
    target_kind: TargetKind | None = None
    target_id: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AuditFilter:
    """The rows that the Audit page lists and exports: each row from
    ``since`` and before ``until``, of the event, the outcome and the account,
    and with the sequence number ``seq``, where each is set."""

    since: datetime | None
    until: datetime | None
    event: AuditEvent | None
    outcome: AuditOutcome | None
    owner_id: str | None
    seq: int | None


@dataclass(frozen=True)
class AuditRow:
    """One row of ``audit_records``: an entry with its place in the chain,
    and the product name in force at its write (:attr:`product`)."""

    seq: int
    time: datetime
    #: The display name of the **Brand** in force at the write of the row
    #: (:func:`katra.audit_records.name_in_force`). Each OCSF line of the row
    #: names it as the product, the vendor and the service.
    product: str
    entry: AuditEntry
    prev_hash: str
    hash: str


def brand_changed(old: str, new: str, actor: Actor) -> AuditEntry:
    """The entry of a change of the product name in force, from ``old`` to
    ``new``. The name rule of :func:`katra.brand.name_refusal` keeps markup
    out of both names."""
    return AuditEntry(
        event="brand_changed",
        outcome="allowed",
        actor=actor,
        detail={"old": old, "new": new},
    )


def audit_fields(
    seq: int, time: datetime, product: str, entry: AuditEntry
) -> dict[str, Any]:
    """The row's own fields, as the hash reads them and the table stores them.
    The product name is one of them, so a change of a stored name breaks the
    chain."""
    actor = entry.actor
    return {
        "seq": seq,
        "time": time.astimezone(UTC).isoformat(),
        "product_name": product,
        "event": entry.event,
        "outcome": entry.outcome,
        "owner_id": actor.owner_id,
        "account_name": actor.name,
        "account_email": actor.email,
        "client_address": actor.client_address,
        "request_id": actor.request_id,
        "issuer": actor.issuer,
        "sub": actor.sub,
        "target_kind": entry.target_kind,
        "target_id": entry.target_id,
        "detail": json.dumps(dict(entry.detail), sort_keys=True),
    }


def stored_fields(row: Mapping[Any, Any]) -> dict[str, Any]:
    """The row's own fields as a stored row of ``audit_records`` holds them:
    each column but the two hashes, with the time as :func:`audit_fields`
    writes it. The chain check hashes these, so a change to any column
    breaks the chain."""
    fields = {
        name: value for name, value in row.items() if name not in ("prev_hash", "hash")
    }
    fields["time"] = row["time"].astimezone(UTC).isoformat()
    return fields


def stored_row(row: Mapping[Any, Any]) -> AuditRow:
    """The :class:`AuditRow` of a stored row of ``audit_records``."""
    return AuditRow(
        seq=row["seq"],
        time=row["time"],
        product=row["product_name"],
        entry=AuditEntry(
            event=row["event"],
            outcome=row["outcome"],
            actor=Actor(
                owner_id=row["owner_id"],
                name=row["account_name"],
                email=row["account_email"],
                client_address=row["client_address"],
                request_id=row["request_id"],
                issuer=row["issuer"],
                sub=row["sub"],
            ),
            target_kind=row["target_kind"],
            target_id=row["target_id"],
            detail=json.loads(row["detail"]),
        ),
        prev_hash=row["prev_hash"],
        hash=row["hash"],
    )


def chain_hash(prev_hash: str, fields: Mapping[str, Any]) -> str:
    """The SHA-256 of the hash before and the row's own fields, never of an
    encoded line."""
    body = json.dumps(dict(fields), sort_keys=True, separators=(",", ":"))
    return text_digest(f"{prev_hash}\n{body}")


#: Each OCSF class that the ``ocsf`` encoder writes: Account Change,
#: Authentication, Group Management, User Management, HTTP Activity and API
#: Activity.
OcsfClass = Literal[3001, 3002, 3006, 3007, 4002, 6003]

#: How the ``ocsf`` encoder classes each event: the class, its category and
#: the activity. The table answers for every name of :data:`AuditEvent`.
OCSF_CLASSES: dict[AuditEvent, tuple[OcsfClass, int, int]] = {
    # Account Change (3001): create.
    "setup_completed": (3001, 3, 1),
    # API Activity (6003): other. A recovery names no account.
    "recovery_started": (6003, 6, 99),
    # Authentication (3002): logon, logoff.
    "login": (3002, 3, 1),
    "login_refused": (3002, 3, 1),
    "logout": (3002, 3, 2),
    "session_ended": (3002, 3, 2),
    # API Activity (6003): read or update of another account's object.
    "access_any": (6003, 6, 99),
    "access_refused": (6003, 6, 99),
    # HTTP Activity (4002): other. A summary of the ``login`` or ``v1`` row
    # names no account; a summary of the ``access`` row names the caller.
    "rate_limited": (4002, 4, 99),
    # Account Change (3001): other.
    "passkey_added": (3001, 3, 99),
    "passkey_removed": (3001, 3, 99),
    "passkey_renamed": (3001, 3, 99),
    # API Activity (6003): update.
    "settings_changed": (6003, 6, 3),
    "brand_changed": (6003, 6, 3),
    "secret_key_rotated": (6003, 6, 3),
    # Account Change (3001): create, and other for a change of a credential.
    "account_created": (3001, 3, 1),
    "api_key_created": (3001, 3, 99),
    "api_key_revoked": (3001, 3, 99),
    # Authentication (3002): logon, by a ``/v1`` credential.
    "credential_used": (3002, 3, 1),
    "credential_refused": (3002, 3, 1),
    # API Activity (6003): delete.
    "secrets_reset": (6003, 6, 4),
    # API Activity (6003): read, for the access test of a vendor.
    "vendor_access_tested": (6003, 6, 2),
    # API Activity (6003): create and delete. An invitation names no account.
    "invitation_created": (6003, 6, 1),
    "invitation_revoked": (6003, 6, 4),
    # Account Change (3001): other, for a way in and a role; enable; disable;
    # delete.
    "link_code_created": (3001, 3, 99),
    "link_code_revoked": (3001, 3, 99),
    "link_code_used": (3001, 3, 99),
    "role_changed": (3001, 3, 99),
    "limits_changed": (3001, 3, 99),
    "account_enabled": (3001, 3, 2),
    "account_disabled": (3001, 3, 5),
    "account_deleted": (3001, 3, 6),
    # API Activity (6003): read of the records, delete by the sweep, and
    # other for a break of the chain.
    "audit_read": (6003, 6, 2),
    "audit_swept": (6003, 6, 4),
    "audit_chain_broken": (6003, 6, 99),
    # API Activity (6003): update, and delete for the removal of a
    # restriction (ADR 0148).
    "restriction_changed": (6003, 6, 3),
    "restriction_removed": (6003, 6, 4),
    # Group Management (3006): create, update, delete, add user, remove user.
    "team_created": (3006, 3, 6),
    "team_renamed": (3006, 3, 9),
    "team_deleted": (3006, 3, 5),
    "team_member_added": (3006, 3, 3),
    "team_member_removed": (3006, 3, 4),
    # API Activity (6003): create, update and delete of an Identity Source;
    # read for its test login.
    "identity_source_created": (6003, 6, 1),
    "identity_source_changed": (6003, 6, 3),
    "identity_source_enabled": (6003, 6, 3),
    "identity_source_disabled": (6003, 6, 3),
    "identity_source_removed": (6003, 6, 4),
    "identity_source_tested": (6003, 6, 2),
    # API Activity (6003): read, for a client secret that does not decrypt.
    "client_secret_unreadable": (6003, 6, 2),
    "client_secret_changed_outside": (6003, 6, 2),
    # User Management (3007): other, because no OCSF activity names a link of
    # an identity (ADR 0147).
    "principal_linked": (3007, 3, 99),
}


def _severity(entry: AuditEntry) -> int:
    """The OCSF severity of ``entry``: High (4) for an event that its detail
    marks for an alert, such as a login to a passkey administrator account
    while an OIDC source logs people in (ADR 0151); Medium (3) for a refusal;
    Informational (1) otherwise."""
    if entry.detail.get("alert"):
        return 4
    return 1 if entry.outcome == "allowed" else 3


#: The OCSF activity "Other". A line of this activity names its event in
#: ``activity_name``.
OTHER_ACTIVITY = 99

#: The actor of an event that the service starts itself: the retention
#: sweep, the start check of the client secrets and each command.
SERVICE = Actor()


def _present(**fields: Any) -> dict[str, Any]:
    """The fields of an OCSF object that have a value."""
    return {name: value for name, value in fields.items() if value is not None}


def _user(actor: Actor) -> dict[str, Any]:
    """The OCSF ``user`` of the account that acted."""
    return _present(uid=actor.owner_id, name=actor.name, email_addr=actor.email)


def _actor(row: AuditRow) -> dict[str, Any]:
    """The ``actor`` of an event: the account where the row names one, and
    the service for :data:`SERVICE`. A client that no account names is not
    an actor that OCSF can state, so the event has none."""
    actor = row.entry.actor
    if actor.owner_id is not None:
        return {"actor": {"user": _user(actor)}}
    if actor == SERVICE:
        return {"actor": {"app_name": row.product}}
    return {}


def _src_endpoint(row: AuditRow) -> dict[str, Any]:
    """The address of the client, or the service's own name where the row
    holds no client address: for :data:`SERVICE`, and for a client on a
    Unix socket. ``unmapped`` marks a line with no client address."""
    actor = row.entry.actor
    if actor.client_address is None:
        return {"svc_name": row.product}
    return {"ip": actor.client_address}


def _target_account(row: AuditRow) -> dict[str, Any]:
    """The account that an Account Change or a User Management event is
    about: the target, never the actor. ``tests/conftest.py`` checks the
    line of each row that the suite writes, so a writer with no account
    target fails there."""
    entry = row.entry
    if entry.target_kind != "account":
        return {}
    return {"user": {"uid": entry.target_id}}


def _authentication(row: AuditRow) -> dict[str, Any]:
    """The account that logs in or out, and the service it logs in to. The
    target account where the row names one, as when an administrator ends
    a session; the actor otherwise, as at a login."""
    entry = row.entry
    if entry.target_kind == "account":
        user = {"uid": entry.target_id}
    else:
        user = _user(entry.actor)
    return {"user": user, "service": {"name": row.product}}


def _group_management(row: AuditRow) -> dict[str, Any]:
    """The Team, with its name after the event, and the member that the
    event adds or removes."""
    detail = row.entry.detail
    name = detail.get("after", detail.get("name"))
    attributes: dict[str, Any] = {
        "group": _present(uid=detail.get("team_id"), name=name)
    }
    if "owner_id" in detail:
        attributes["user"] = {"uid": detail["owner_id"]}
    return attributes


def _http_activity(row: AuditRow) -> dict[str, Any]:
    """The request that the event counts."""
    return {"http_request": _present(uid=row.entry.actor.request_id)}


def _api_activity(row: AuditRow) -> dict[str, Any]:
    """The event as the operation, and the target as the resource."""
    entry = row.entry
    attributes: dict[str, Any] = {"api": {"operation": entry.event}}
    if entry.target_id is not None:
        attributes["resources"] = [
            _present(uid=entry.target_id, type=entry.target_kind)
        ]
    return attributes


#: The attributes of an event that its class requires beyond the shared
#: ones, by its class. The table answers for every name of
#: :data:`OcsfClass`.
OCSF_CLASS_ATTRIBUTES: dict[OcsfClass, Callable[[AuditRow], dict[str, Any]]] = {
    3001: _target_account,
    3002: _authentication,
    3006: _group_management,
    3007: _target_account,
    4002: _http_activity,
    6003: _api_activity,
}


def ocsf(row: AuditRow) -> dict[str, Any]:
    """The OCSF 1.10.0 event of ``row``, ``time_dt`` first.

    The product, the vendor and each name of the service in the event are
    the product name that the row stores (:attr:`AuditRow.product`): the
    line at the write and each later export of the row name one product.
    """
    class_uid, category_uid, activity_id = OCSF_CLASSES[row.entry.event]
    actor = row.entry.actor
    allowed = row.entry.outcome == "allowed"
    product = row.product
    return {
        "time_dt": row.time.astimezone(UTC).isoformat(),
        "time": int(row.time.timestamp() * 1000),
        "class_uid": class_uid,
        "category_uid": category_uid,
        "activity_id": activity_id,
        "type_uid": class_uid * 100 + activity_id,
        **({"activity_name": row.entry.event} if activity_id == OTHER_ACTIVITY else {}),
        "severity_id": _severity(row.entry),
        "status_id": 1 if allowed else 2,
        "status": "Success" if allowed else "Failure",
        "message": row.entry.event,
        "metadata": {
            "version": "1.10.0",
            "product": {"name": product, "vendor_name": product},
            "profiles": ["datetime"],
            "uid": str(row.seq),
            "correlation_uid": actor.request_id,
        },
        **_actor(row),
        "src_endpoint": _src_endpoint(row),
        **OCSF_CLASS_ATTRIBUTES[class_uid](row),
        "unmapped": {
            "seq": row.seq,
            "prev_hash": row.prev_hash,
            "hash": row.hash,
            "issuer": actor.issuer,
            "sub": actor.sub,
            "target_kind": row.entry.target_kind,
            "target_id": row.entry.target_id,
            "detail": dict(row.entry.detail),
            **({"no_client_address": True} if actor.client_address is None else {}),
        },
    }


#: The name of each line format of an audit row.
LineFormat = Literal["ocsf"]

#: Each line format, by name (ADR 0145). Another format is one more row.
ENCODERS: dict[LineFormat, Callable[[AuditRow], dict[str, Any]]] = {
    "ocsf": ocsf,
}


def emit(rows: list[AuditRow]) -> None:
    """Write each committed row as one line to the log stream. The JSON
    formatter writes the event itself as the line
    (:data:`~katra.log_lines.AUDIT_EVENT`)."""
    for row in rows:
        logger.info(
            "audit record %d: %s",
            row.seq,
            row.entry.event,
            extra={AUDIT_EVENT: ENCODERS["ocsf"](row)},
        )
