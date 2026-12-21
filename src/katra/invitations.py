"""The Invitations of the account tables (ADR 0137)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import Row, delete, exists, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import (
    INVITATION_LIFE,
    InvitationView,
    IssuedInvitation,
    NewPasskey,
    Role,
    SourceRow,
    new_token,
    secret_digest,
)
from katra.account_rows import (
    Transaction,
    invitation_open,
    lock_install,
    sql_tables,
    with_maker,
)
from katra.audit import Actor, AuditEntry, AuditRow
from katra.audit_records import append
from katra.authorization import PASSKEY_SOURCE_OFF_ROLES
from katra.code_revokes import may_make, revoke_invitations
from katra.identity_sources import source_rows
from katra.passkeys import insert_person
from katra.sessions import new_session


class Invitations:
    """The Invitations store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def invite(
        self,
        role: Role,
        note: str | None,
        actor: Actor,
        source_id: str | None,
    ) -> tuple[IssuedInvitation, list[AuditRow]] | NewInvitationRefusal:
        """Make an Invitation of ``role`` on the source ``source_id`` (ADR
        0137): the passkey source, or an OIDC source for people with no group
        mapping. With no ``source_id``, the source is the OIDC source for
        people that is on where one is, and the passkey source otherwise
        (:func:`_invitation_target`).

        The store refuses the write where ``actor`` may no longer make an
        Invitation (:func:`~katra.code_revokes.may_make`). The code is 256
        random bits, and the store keeps only its digest. The Invitation
        expires after :data:`INVITATION_LIFE`.
        """
        t = sql_tables()
        now = datetime.now(UTC)
        code = new_token()
        view = InvitationView(
            digest=secret_digest(code),
            role=role,
            note=note,
            created_at=now,
            expires_at=now + INVITATION_LIFE,
            made_by=actor.name,
        )
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            if not await may_make(connection, actor.owner_id, "invitations.create"):
                return "no-create-permission"
            target = await _invitation_target(connection, source_id, role)
            if not isinstance(target, SourceRow):
                return target
            await connection.execute(delete(t.invitations).where(~invitation_open(now)))
            await connection.execute(
                insert(t.invitations).values(
                    digest=view.digest,
                    role=role,
                    note=note,
                    source_id=target.id,
                    expires_at=view.expires_at,
                    created_by=actor.owner_id,
                    created_at=now,
                )
            )
            row = await append(
                connection,
                AuditEntry(
                    event="invitation_created",
                    outcome="allowed",
                    actor=actor,
                    detail={"role": role, "expires_at": view.expires_at.isoformat()},
                ),
            )
        return IssuedInvitation(code=code, view=view), [row]

    async def invitations(self) -> list[InvitationView]:
        """Each Invitation that has not expired, oldest first, with the name
        of the account that made it."""
        t = sql_tables()
        held = t.invitations.c
        made_by, joined = with_maker(t.invitations)
        async with self._transaction() as connection:
            found = await connection.execute(
                select(
                    held.digest,
                    held.role,
                    held.note,
                    held.created_at,
                    held.expires_at,
                    made_by,
                )
                .select_from(joined)
                .where(invitation_open(datetime.now(UTC)))
                .order_by(held.created_at, held.digest)
            )
            return [InvitationView(**row._mapping) for row in found]

    async def open_invitation(self, code: str) -> str | None:
        """The digest of the Invitation of ``code``, where it has not expired
        and a passkey may accept it (:func:`_passkey_accepts`), or ``None``."""
        t = sql_tables()
        async with self._transaction() as connection:
            held = (
                await connection.execute(
                    select(t.invitations).where(
                        t.invitations.c.digest == secret_digest(code),
                        invitation_open(datetime.now(UTC)),
                    )
                )
            ).one_or_none()
            if held is None or not await _passkey_accepts_row(connection, held):
                return None
        return str(held.digest)

    async def revoke_invitation(
        self, invitation_digest: str, actor: Actor
    ) -> list[AuditRow] | None:
        """Delete the Invitation ``invitation_digest``, with its Audit Record,
        or ``None`` where no Invitation has the digest. The delete also
        removes each login record that uses it."""
        which = sql_tables().invitations.c.digest == invitation_digest
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            rows = await revoke_invitations(
                connection, which, actor, "administrator-revoked"
            )
        return rows or None

    async def accept_invitation(
        self,
        invitation_digest: str,
        *,
        name: str,
        user_handle: bytes,
        passkey: NewPasskey,
        actor: Actor,
        label: str,
    ) -> tuple[str, list[AuditRow]] | InvitationRefusal:
        """Make the account of an Invitation, its passkey Principal, its
        passkey and a Session, and delete the Invitation, in one transaction
        (ADR 0137).

        The store refuses an Invitation that is gone or expired, or that a
        passkey may not accept (:func:`_passkey_accepts`), and a passkey
        whose Principal already has an account.
        """
        t = sql_tables()
        now = datetime.now(UTC)
        which = t.invitations.c.digest == invitation_digest
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            invitation = (
                await connection.execute(
                    select(t.invitations)
                    .where(which, invitation_open(now))
                    .with_for_update()
                )
            ).one_or_none()
            if invitation is None or not await _passkey_accepts_row(
                connection, invitation
            ):
                return "no-invitation"
            held = await connection.scalar(
                select(
                    exists().where(t.passkeys.c.credential_id == passkey.credential_id)
                )
            )
            if held:
                return "has-account"
            account, principal_id, passkey_id = await insert_person(
                connection,
                source_id=invitation.source_id,
                role=invitation.role,
                name=name,
                user_handle=user_handle,
                passkey=passkey,
                link_method="invitation",
                made_by_recovery=False,
            )
            await connection.execute(delete(t.invitations).where(which))
            who = account.actor(actor.client_address, actor.request_id)
            made = await append(
                connection,
                AuditEntry(
                    event="account_created",
                    outcome="allowed",
                    actor=who,
                    target_kind="account",
                    target_id=account.owner_id,
                    detail={"kind": "person", "role": account.role, "invitation": True},
                ),
            )
            token, more = await new_session(
                connection, account, principal_id, passkey_id, label, who
            )
        return token, [made, *more]

    async def invitation_source(self, code: str) -> tuple[str, SourceRow] | None:
        """The digest and the source of the open Invitation of ``code``, or
        ``None``."""
        t = sql_tables()
        async with self._transaction() as connection:
            row = (
                await connection.execute(
                    select(t.invitations.c.digest, t.invitations.c.source_id).where(
                        t.invitations.c.digest == secret_digest(code),
                        invitation_open(datetime.now(UTC)),
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            [source] = await source_rows(
                connection, t.identity_sources.c.id == row.source_id
            )
        return row.digest, source


#: Why the store refuses to make an Invitation on a source (ADR 0137):
#: ``mapped-source`` is a source with a group mapping, and ``source-off`` a
#: ``member`` Invitation of the passkey source while it is off.
InvitationTargetRefusal = Literal["no-source", "mapped-source", "source-off"]

#: Why the store refuses to make an Invitation: a refusal of its source, or
#: ``no-create-permission``, a maker that may no longer make an Invitation
#: (:func:`~katra.code_revokes.may_make`).
NewInvitationRefusal = Literal[InvitationTargetRefusal, "no-create-permission"]


#: Why the store refuses the use of an Invitation (ADR 0137).
InvitationRefusal = Literal["no-invitation", "has-account"]


async def _invitation_target(
    connection: AsyncConnection, source_id: str | None, role: Role
) -> SourceRow | InvitationTargetRefusal:
    """The source of a new Invitation of ``role``: ``source_id``, or with no
    ``source_id``, the OIDC source for people that is on, or else the passkey
    source. A source that is not for people is refused, and so is a source
    with a group mapping (ADR 0137: the mapping gives the role, and an
    Invitation would override it). A ``member`` Invitation of the passkey
    source while it is off is refused: then only a passkey ``administrator``
    logs in through it (ADR 0151)."""
    held = await source_rows(connection)
    if source_id is None:
        on = [
            row for row in held if row.kind == "oidc" and row.for_people and row.enabled
        ]
        row = on[0] if on else next(item for item in held if item.kind == "passkey")
    else:
        found = next((item for item in held if item.id == source_id), None)
        if found is None or not found.for_people:
            return "no-source"
        row = found
    if row.group_claim is not None:
        return "mapped-source"
    if row.kind == "passkey" and not _passkey_accepts(row, role):
        return "source-off"
    return row


def _passkey_accepts(source: SourceRow, role: Role) -> bool:
    """Whether a passkey may accept an Invitation of ``role`` on ``source``:
    the source is the passkey source, and for a ``member`` Invitation it is
    on. An Invitation of an OIDC source admits only through its provider
    (ADR 0137), and while the passkey source is off only a role of
    :data:`~katra.authorization.PASSKEY_SOURCE_OFF_ROLES` logs in through it
    (ADR 0151)."""
    return source.kind == "passkey" and (
        source.enabled or role in PASSKEY_SOURCE_OFF_ROLES
    )


async def _passkey_accepts_row(
    connection: AsyncConnection, invitation: Row[Any]
) -> bool:
    """:func:`_passkey_accepts` for a stored ``invitations`` row."""
    [source] = await source_rows(
        connection, sql_tables().identity_sources.c.id == invitation.source_id
    )
    return _passkey_accepts(source, invitation.role)
