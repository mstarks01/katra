"""The revokes of Invitations and Link Codes (ADRs 0137, 0144).

:func:`revoke_invitations` and :func:`revoke_link_codes` are the one writer
of each revoke. An administrator revokes one code, and a change of an account
revokes each open Invitation and Link Code that the account made where the
account may no longer make it (:func:`revoke_codes_made_by`).
:func:`may_make` is the one reader of that rule, and the writer of each code
reads it too.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_rows import invitation_open, link_code_open, sql_tables
from katra.audit import Actor, AuditEntry, AuditRow
from katra.audit_records import append
from katra.authorization import PERMISSIONS

#: Why a code ends before its use: an administrator revokes it, or an
#: administrator changes the role of the account that made it, disables that
#: account or deletes it. A disable and a delete also revoke the Link Codes of
#: the account.
CodeRevoke = Literal[
    "administrator-revoked", "role-changed", "account-disabled", "account-deleted"
]

#: The permission that makes each kind of code.
CodePermission = Literal["invitations.create", "link_codes.create"]


async def may_make(
    connection: AsyncConnection, owner_id: str | None, permission: CodePermission
) -> bool:
    """Whether the account ``owner_id`` may make a code that ``permission``
    covers (ADRs 0137, 0144).

    The rule reads the account row in the caller's write transaction, after
    :func:`~katra.account_rows.lock_install`, so no change of the account
    commits between the read and the write. It refuses three shapes: no
    account row (also an actor with no account), a role that does not hold
    ``permission``, and a disabled account."""
    if owner_id is None:
        return False
    t = sql_tables()
    maker = (
        await connection.execute(
            select(t.accounts.c.role, t.accounts.c.disabled_at).where(
                t.accounts.c.owner_id == owner_id
            )
        )
    ).one_or_none()
    return (
        maker is not None
        and maker.disabled_at is None
        and maker.role in PERMISSIONS[permission].roles
    )


async def revoke_invitations(
    connection: AsyncConnection,
    which: ColumnElement[bool],
    actor: Actor,
    cause: CodeRevoke,
) -> list[AuditRow]:
    """Delete the Invitations that ``which`` selects, with one Audit Record
    for each. The delete also removes each login record that uses one."""
    t = sql_tables()
    held = await connection.execute(
        select(t.invitations.c.digest, t.invitations.c.role).where(which)
    )
    rows = []
    for invitation_digest, role in held.all():
        await connection.execute(
            delete(t.invitations).where(t.invitations.c.digest == invitation_digest)
        )
        rows.append(
            await append(
                connection,
                AuditEntry(
                    event="invitation_revoked",
                    outcome="allowed",
                    actor=actor,
                    detail={"role": role, "cause": cause},
                ),
            )
        )
    return rows


async def revoke_link_codes(
    connection: AsyncConnection,
    which: ColumnElement[bool],
    actor: Actor,
    cause: CodeRevoke,
) -> list[AuditRow]:
    """Delete the Link Codes that ``which`` selects, with one Audit Record for
    each that names the code's account as its target. The delete also
    removes each registration that uses one."""
    t = sql_tables()
    held = await connection.execute(
        select(t.link_codes.c.digest, t.link_codes.c.owner_id).where(which)
    )
    rows = []
    for code_digest, owner_id in held.all():
        await connection.execute(
            delete(t.link_codes).where(t.link_codes.c.digest == code_digest)
        )
        rows.append(
            await append(
                connection,
                AuditEntry(
                    event="link_code_revoked",
                    outcome="allowed",
                    actor=actor,
                    target_kind="account",
                    target_id=owner_id,
                    detail={"cause": cause},
                ),
            )
        )
    return rows


async def revoke_link_codes_of(
    connection: AsyncConnection, owner_id: str, actor: Actor, cause: CodeRevoke
) -> list[AuditRow]:
    """Revoke each open Link Code of the account ``owner_id``, in the
    caller's write transaction: a disable and a delete of the account call
    it."""
    t = sql_tables()
    which = (t.link_codes.c.owner_id == owner_id) & link_code_open(datetime.now(UTC))
    return await revoke_link_codes(connection, which, actor, cause)


async def revoke_codes_made_by(
    connection: AsyncConnection, owner_id: str, actor: Actor, cause: CodeRevoke
) -> list[AuditRow]:
    """Revoke each open Invitation and each open Link Code that the account
    ``owner_id`` made and may no longer make (:func:`may_make`), in the
    caller's write transaction. The caller calls it after its change of the
    account row. A delete calls it before the row goes, so for the cause
    ``account-deleted`` the account may make nothing. A code then admits
    nobody after its maker's change, and the change and the revokes commit or
    roll back together."""
    t = sql_tables()
    now = datetime.now(UTC)
    gone = cause == "account-deleted"
    rows = []
    if gone or not await may_make(connection, owner_id, "invitations.create"):
        rows += await revoke_invitations(
            connection,
            (t.invitations.c.created_by == owner_id) & invitation_open(now),
            actor,
            cause,
        )
    if gone or not await may_make(connection, owner_id, "link_codes.create"):
        rows += await revoke_link_codes(
            connection,
            (t.link_codes.c.created_by == owner_id) & link_code_open(now),
            actor,
            cause,
        )
    return rows
