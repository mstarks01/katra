"""The ``install`` row and the setup of the first administrator
(ADRs 0138, 0154).

The store holds the Setup Code as its SHA-256 digest
(:func:`~katra.account_model.secret_digest`). A code stops working
:data:`~katra.account_model.SETUP_CODE_LIFE` after the start that opened it.
While an administrator can log in, only the code of a recovery works.
:func:`_live_code_digest` is the one reader of these rules.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import Row, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import SETUP_CODE_LIFE, InstallState, NewPasskey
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

#: The values of the ``install`` row with no Setup Code.
_NO_CODE: dict[str, Any] = {
    "setup_code_sha256": None,
    "setup_by_recovery": False,
    "setup_expires_at": None,
}


class Setup:
    """The Setup store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def install(self, rp_id: str) -> InstallState:
        """The recovery number, and the digest of the Setup Code that works
        now on the host ``rp_id``."""
        async with self._transaction() as connection:
            row = (await connection.execute(select(sql_tables().install))).one()
            return InstallState(
                recovery_number=row.recovery_number,
                setup_code_sha256=await _live_code_digest(connection, row, rp_id),
            )

    async def has_administrator(self, rp_id: str) -> bool:
        """Whether an account of a role of
        :data:`~katra.authorization.GUARDED_ROLES` can log in on the host
        ``rp_id`` (:func:`~katra.account_rows.can_log_in`)."""
        async with self._transaction() as connection:
            return await administrators(connection, rp_id) > 0

    async def open_setup(
        self, code_sha256: str, recovery_number: int | None
    ) -> tuple[list[AuditRow], datetime]:
        """Store the digest of a new Setup Code and its expiry, and with a
        recovery its number, in one transaction (ADR 0138). Return the audit
        rows and the expiry."""
        t = sql_tables()
        expires_at = datetime.now(UTC) + SETUP_CODE_LIFE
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
                return [], expires_at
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

    async def forget_dead_code(self, rp_id: str) -> None:
        """Delete the digest of a Setup Code that does not work now on the
        host ``rp_id``, so that no later change makes it work again."""
        t = sql_tables()
        async with self._transaction(writes=True) as connection:
            row = await _locked_install(connection)
            if await _live_code_digest(connection, row, rp_id) is None:
                await connection.execute(update(t.install).values(_NO_CODE))

    async def finish_setup(
        self,
        code_sha256: str,
        *,
        rp_id: str,
        name: str,
        user_handle: bytes,
        passkey: NewPasskey,
        actor: Actor,
        label: str,
    ) -> tuple[str, list[AuditRow]] | None:
        """Make the ``administrator`` account of the setup, its passkey
        Principal and passkey, and a Session, and delete the Setup Code
        digest, in one transaction (ADR 0138).

        ``None`` where ``code_sha256`` does not work now on the host
        ``rp_id``: another setup used the code first, the code expired, or an
        administrator can log in and no recovery opened the code. An account
        that a recovery made carries ``made_by_recovery``.
        """
        t = sql_tables()
        async with self._transaction(writes=True) as connection:
            held = await _locked_install(connection)
            if await _live_code_digest(connection, held, rp_id) != code_sha256:
                return None
            recovery = held.setup_by_recovery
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
            await connection.execute(update(t.install).values(_NO_CODE))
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


async def _locked_install(connection: AsyncConnection) -> Row[Any]:
    """The ``install`` row, locked until the transaction ends."""
    query = select(sql_tables().install).with_for_update()
    return (await connection.execute(query)).one()


async def _live_code_digest(
    connection: AsyncConnection, row: Row[Any], rp_id: str
) -> str | None:
    """The digest of the Setup Code of the ``install`` row ``row`` where the
    code works now, else ``None`` (ADR 0138). A code with no expiry or past
    its expiry does not work. While an administrator can log in on the host
    ``rp_id``, only the code of a recovery works."""
    if row.setup_expires_at is None or row.setup_expires_at <= datetime.now(UTC):
        return None
    if not row.setup_by_recovery and await administrators(connection, rp_id) > 0:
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
