"""The ``install`` row and the setup of the first administrator
(ADRs 0138, 0154).

The store holds the Setup Code as its SHA-256 digest
(:func:`~katra.account_model.secret_digest`). The code of a recovery stops working
:data:`~katra.account_model.RECOVERY_CODE_LIFE` after the start that opened
it; :func:`_live_code_digest` is the one reader of that rule.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import Row, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import RECOVERY_CODE_LIFE, InstallState, NewPasskey
from katra.account_rows import (
    Transaction,
    administrators,
    is_passkey_source,
    sql_tables,
)
from katra.audit import SERVICE, Actor, AuditEntry, AuditRow
from katra.audit_records import append
from katra.passkeys import insert_person
from katra.sessions import new_session


class Setup:
    """The Setup store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def install(self) -> InstallState:
        t = sql_tables()
        async with self._transaction() as connection:
            row = (
                await connection.execute(
                    select(
                        t.install.c.recovery_number,
                        t.install.c.setup_code_sha256,
                        t.install.c.setup_expires_at,
                    )
                )
            ).one()
        return InstallState(
            recovery_number=row.recovery_number,
            setup_code_sha256=_live_code_digest(row),
        )

    async def has_administrator(self, rp_id: str) -> bool:
        """Whether an account of a role of
        :data:`~katra.authorization.GUARDED_ROLES` can log in on the host
        ``rp_id`` (:func:`~katra.account_rows.can_log_in`)."""
        async with self._transaction() as connection:
            return await administrators(connection, rp_id) > 0

    async def open_setup(
        self, code_sha256: str, recovery_number: int | None
    ) -> tuple[list[AuditRow], datetime | None]:
        """Store the digest of a new Setup Code, and with a recovery its number
        and its expiry, in one transaction (ADR 0138). Return the audit rows
        and the expiry, which only the code of a recovery has."""
        t = sql_tables()
        expires_at = (
            None if recovery_number is None else datetime.now(UTC) + RECOVERY_CODE_LIFE
        )
        values: dict[str, Any] = {
            "setup_code_sha256": code_sha256,
            "setup_by_recovery": recovery_number is not None,
            "setup_expires_at": expires_at,
        }
        if recovery_number is not None:
            values["recovery_number"] = recovery_number
        async with self._transaction(writes=True) as connection:
            await connection.execute(
                update(t.install).where(t.install.c.id == 1).values(values)
            )
            if recovery_number is None:
                return [], None
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="recovery_started",
                        outcome="allowed",
                        actor=SERVICE,
                        detail={"recovery_number": recovery_number},
                    ),
                )
            ], expires_at

    async def finish_setup(
        self,
        code_sha256: str,
        *,
        name: str,
        user_handle: bytes,
        passkey: NewPasskey,
        actor: Actor,
        label: str,
    ) -> tuple[str, list[AuditRow]] | None:
        """Make the ``administrator`` account of the setup, its passkey
        Principal and passkey, and a Session, and delete the Setup Code
        digest, in one transaction (ADR 0138).

        ``None`` where the store no longer holds ``code_sha256``: another
        setup used the code first, or the code expired. An account that a
        recovery made carries ``made_by_recovery``.
        """
        t = sql_tables()
        async with self._transaction(writes=True) as connection:
            held = (
                await connection.execute(
                    select(
                        t.install.c.setup_code_sha256, t.install.c.setup_expires_at
                    ).with_for_update()
                )
            ).one()
            if _live_code_digest(held) != code_sha256:
                return None
            recovery = bool(
                await connection.scalar(select(t.install.c.setup_by_recovery))
            )
            account, principal_id, passkey_id = await insert_person(
                connection,
                source_id=await _passkey_source(connection),
                role="administrator",
                name=name,
                user_handle=user_handle,
                passkey=passkey,
                link_method="setup",
                made_by_recovery=recovery,
            )
            await connection.execute(
                update(t.install).values(
                    setup_code_sha256=None,
                    setup_by_recovery=False,
                    setup_expires_at=None,
                )
            )
            who = account.actor(actor.client_address, actor.request_id)
            rows = [
                await append(
                    connection,
                    AuditEntry(
                        event="setup_completed",
                        outcome="allowed",
                        actor=who,
                        target_kind="account",
                        target_id=account.owner_id,
                        detail={"made_by_recovery": recovery},
                    ),
                )
            ]
            token, more = await new_session(
                connection, account, principal_id, passkey_id, label, who
            )
        return token, rows + more


def _live_code_digest(row: Row[Any]) -> str | None:
    """The Setup Code digest of the ``install`` row ``row``, or ``None`` where
    the code is past its expiry."""
    if row.setup_expires_at is not None and row.setup_expires_at <= datetime.now(UTC):
        return None
    return row.setup_code_sha256


async def _passkey_source(connection: AsyncConnection) -> str:
    """The ID of the one ``passkey`` source row, made at its first use."""
    t = sql_tables()
    held = await connection.scalar(
        select(t.identity_sources.c.id).where(is_passkey_source())
    )
    if held is not None:
        return str(held)
    source_id = str(uuid4())
    await connection.execute(
        insert(t.identity_sources).values(
            id=source_id,
            kind="passkey",
            admits="invitation",
            enabled=True,
            name="Passkey",
            created_at=datetime.now(UTC),
        )
    )
    return source_id
