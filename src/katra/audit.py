"""The Audit Record: a chained row in ``audit_records`` and an OCSF line (ADR 0145).

:func:`katra.accounts.append` is **the one writer of** ``audit_records``. It
runs inside the caller's write transaction, so a change and its row commit
together. It locks the one ``install`` row, reads the hash of the row before,
and adds the new row with the SHA-256 of that hash and the row's own fields. A
database trigger refuses each ``UPDATE`` of the table, and
``tests/test_audit_lints.py`` fails on any other statement that changes it.

The retention sweep (:meth:`katra.accounts.AccountStore.sweep_audit`) is the
one other statement that changes the table: it deletes the oldest rows and
adds a row that holds the hash of the last deleted row. The chain check
(:meth:`katra.accounts.AccountStore.check_audit`) starts from that row.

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
    "account_created",
    "api_key_created",
    "api_key_revoked",
    "credential_used",
    "credential_refused",
    "secret_key_rotated",
    "secrets_reset",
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
    ``since``, before ``until`` where it is set, and of the event, the
    outcome and the account where each is set."""

    since: datetime
    until: datetime | None
    event: AuditEvent | None
    outcome: AuditOutcome | None
    owner_id: str | None


@dataclass(frozen=True)
class AuditRow:
    """One row of ``audit_records``: an entry with its place in the chain."""

    seq: int
    time: datetime
    entry: AuditEntry
    prev_hash: str
    hash: str


def audit_fields(seq: int, time: datetime, entry: AuditEntry) -> dict[str, Any]:
    """The row's own fields, as the hash reads them and the table stores them."""
    actor = entry.actor
    return {
        "seq": seq,
        "time": time.astimezone(UTC).isoformat(),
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


#: How the ``ocsf`` encoder classes each event: the class, its category and
#: the activity. The table answers for every name of :data:`AuditEvent`.
OCSF_CLASSES: dict[AuditEvent, tuple[int, int, int]] = {
    # Account Change (3001): create.
    "setup_completed": (3001, 3, 1),
    "recovery_started": (3001, 3, 99),
    # Authentication (3002): logon, logoff.
    "login": (3002, 3, 1),
    "login_refused": (3002, 3, 1),
    "logout": (3002, 3, 2),
    "session_ended": (3002, 3, 2),
    # API Activity (6003): read or update of another account's object.
    "access_any": (6003, 6, 99),
    "access_refused": (6003, 6, 99),
    "rate_limited": (3002, 3, 1),
    # Account Change (3001): other.
    "passkey_added": (3001, 3, 99),
    "passkey_removed": (3001, 3, 99),
    "passkey_renamed": (3001, 3, 99),
    # API Activity (6003): update.
    "settings_changed": (6003, 6, 3),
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
    # Account Change (3001): other, for a way in and a role; enable; disable;
    # delete.
    "invitation_created": (3001, 3, 99),
    "invitation_revoked": (3001, 3, 99),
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
    # Group Management (3006): create, other, delete, add user, remove user.
    "team_created": (3006, 3, 6),
    "team_renamed": (3006, 3, 99),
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
    # Account Change (3001): other, for a way in.
    "principal_linked": (3001, 3, 99),
}


def _severity(entry: AuditEntry) -> int:
    """The OCSF severity of ``entry``: High (4) for an event that its detail
    marks for an alert, such as a login to a passkey administrator account
    while an OIDC source logs people in (ADR 0151); Low (3) for a refusal;
    Informational (1) otherwise."""
    if entry.detail.get("alert"):
        return 4
    return 1 if entry.outcome == "allowed" else 3


def ocsf(row: AuditRow) -> dict[str, Any]:
    """The OCSF 1.10.0 event of ``row``, ``time_dt`` first."""
    class_uid, category_uid, activity_id = OCSF_CLASSES[row.entry.event]
    actor = row.entry.actor
    allowed = row.entry.outcome == "allowed"
    user = {
        name: value
        for name, value in (
            ("uid", actor.owner_id),
            ("name", actor.name),
            ("email_addr", actor.email),
        )
        if value is not None
    }
    return {
        "time_dt": row.time.astimezone(UTC).isoformat(),
        "time": int(row.time.timestamp() * 1000),
        "class_uid": class_uid,
        "category_uid": category_uid,
        "activity_id": activity_id,
        "type_uid": class_uid * 100 + activity_id,
        "severity_id": _severity(row.entry),
        "status_id": 1 if allowed else 2,
        "status": "Success" if allowed else "Failure",
        "message": row.entry.event,
        "metadata": {
            "version": "1.10.0",
            "product": {"name": "Katra", "vendor_name": "Katra"},
            "profiles": ["datetime"],
            "uid": str(row.seq),
            "correlation_uid": actor.request_id,
        },
        "actor": {"user": user},
        "src_endpoint": {"ip": actor.client_address},
        "unmapped": {
            "seq": row.seq,
            "prev_hash": row.prev_hash,
            "hash": row.hash,
            "issuer": actor.issuer,
            "sub": actor.sub,
            "target_kind": row.entry.target_kind,
            "target_id": row.entry.target_id,
            "detail": dict(row.entry.detail),
        },
    }


#: Each line format, by name (ADR 0145). Another format is one more row.
ENCODERS: dict[Literal["ocsf"], Callable[[AuditRow], dict[str, Any]]] = {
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
