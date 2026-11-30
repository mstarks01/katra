"""The Audit Record: a chained row in ``audit_records`` and an OCSF line (ADR 0145).

:func:`katra.accounts.append` is **the one writer of** ``audit_records``. It
runs inside the caller's write transaction, so a change and its row commit
together. It locks the one ``install`` row, reads the hash of the row before,
and adds the new row with the SHA-256 of that hash and the row's own fields. A
database trigger refuses each ``UPDATE`` of the table, and
``tests/test_audit_lints.py`` fails on any other statement that changes it.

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
    "account_disabled",
    "account_enabled",
]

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
    # Account Change (3001): other, for a way in and a role; enable; disable.
    "invitation_created": (3001, 3, 99),
    "invitation_revoked": (3001, 3, 99),
    "link_code_created": (3001, 3, 99),
    "link_code_revoked": (3001, 3, 99),
    "link_code_used": (3001, 3, 99),
    "role_changed": (3001, 3, 99),
    "account_enabled": (3001, 3, 2),
    "account_disabled": (3001, 3, 5),
}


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
        "severity_id": 1 if allowed else 3,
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
