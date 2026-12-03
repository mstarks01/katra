"""The passkeys of the account tables, and the passkey login (ADR 0151).

* **The sign count never goes down**: :meth:`Passkeys.log_in` keeps the
  larger of the stored and the new count.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import (
    ColumnElement,
    Row,
    Select,
    and_,
    delete,
    exists,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import (
    MAX_PASSKEYS,
    Account,
    LinkMethod,
    NewPasskey,
    PasskeyHolder,
    PasskeyView,
    Role,
)
from katra.account_rows import (
    NoAdministrator,
    Transaction,
    account_of,
    can_log_in,
    is_passkey_source,
    keep_an_administrator,
    lock_install,
    passkey_of_host,
    passkey_principals,
    tables,
    way_in,
)
from katra.audit import (
    Actor,
    AuditEntry,
    AuditRow,
)
from katra.audit_records import append
from katra.sessions import end_sessions, new_session

logger = logging.getLogger(__name__)


class Passkeys:
    """The Passkeys store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def passkey_holder(
        self, credential_id: bytes, rp_id: str
    ) -> PasskeyHolder | None:
        """The passkey of ``credential_id`` on the host ``rp_id``, with its
        Principal and Account, or ``None``."""
        t = tables()
        query = _passkey_holders(rp_id).where(
            t.passkeys.c.credential_id == credential_id
        )
        async with self._transaction() as connection:
            row = (await connection.execute(query)).one_or_none()
        return None if row is None else _passkey_holder_of(row)

    async def log_in(
        self,
        passkey_id: str,
        new_sign_count: int,
        *,
        actor: Actor,
        label: str,
        ends: str | None,
        rp_id: str,
    ) -> tuple[str, list[AuditRow]] | PasskeyLoginRefusal:
        """Record a login of the passkey ``passkey_id`` and make its Session,
        in one transaction.

        It locks the ``install`` row before each other row, as a disable does
        (:func:`~katra.account_rows.lock_install`), and then reads the passkey again. The store
        refuses a disabled account with ``account-disabled``, as the session
        reader names it (:func:`~katra.sessions._end_cause`). It refuses with ``no-way-in`` a
        passkey that cannot log in now (:func:`_passkey_logs_in`) or that is
        gone at the write. It refuses with ``sign-count`` a new count that
        :func:`_sign_count_refused` refuses against the stored count. A
        refusal writes nothing. ``ends`` is the digest of the caller's
        earlier session, which this login ends: each login makes a new
        session ID.
        """
        t = tables()
        now = datetime.now(UTC)
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            row = (
                await connection.execute(
                    _passkey_holders(rp_id).where(t.passkeys.c.id == passkey_id)
                )
            ).one_or_none()
            if row is not None and row.disabled_at is not None:
                return "account-disabled"
            if row is None or not row.passkey_logs_in:
                return "no-way-in"
            holder = _passkey_holder_of(row)
            if _sign_count_refused(holder.sign_count, new_sign_count):
                return "sign-count"
            await connection.execute(
                update(t.passkeys)
                .where(t.passkeys.c.id == passkey_id)
                .values(sign_count=new_sign_count, last_used_at=now)
            )
            await connection.execute(
                update(t.principals)
                .where(t.principals.c.id == holder.principal_id)
                .values(last_login_at=now)
            )
            rows = []
            if ends is not None:
                rows += await end_sessions(
                    connection, t.sessions.c.id_sha256 == ends, actor, "new-login"
                )
            alert = not holder.source_enabled
            if alert:
                # The passkey source is off, so this account is a passkey
                # administrator account. The store marks each login of it
                # for an alert (ADR 0151).
                logger.warning(
                    "alert: the passkey administrator account %s logged in"
                    " while the passkey source is off",
                    holder.account.owner_id,
                )
            token, more = await new_session(
                connection,
                holder.account,
                holder.principal_id,
                passkey_id,
                label,
                actor,
                detail={"alert": "passkey-administrator"} if alert else None,
            )
            return token, rows + more

    async def add_passkey(
        self, principal_id: str, passkey: NewPasskey, actor: Actor
    ) -> tuple[str, list[AuditRow]] | PasskeyAddRefusal:
        """Keep a new passkey of the Principal ``principal_id``, and return
        its ID with its Audit Record (ADR 0139). The store refuses a
        Principal that is not on the passkey source. A passkey login does not
        go through the provider, so a disable, a group mapping or an MFA rule
        of the provider does not reach it (ADRs 0151, 0154). The store also
        refuses a Principal that already holds :data:`~katra.account_model.MAX_PASSKEYS`.
        The count and the insert share one transaction, under a lock of the
        Principal's row. It locks the ``install`` row before the Principal's
        row, as a login does (:func:`~katra.account_rows.lock_install`)."""
        t = tables()
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                on_passkey_source = await connection.scalar(
                    select(
                        exists().where(
                            t.principals.c.id == principal_id,
                            t.principals.c.id.in_(passkey_principals()),
                        )
                    )
                )
                if not on_passkey_source:
                    return "not-passkey-principal"
                return await keep_new_passkey(connection, principal_id, passkey, actor)
        except PasskeyLimit:
            return "passkey-limit"

    async def remove_passkey(
        self,
        owner_id: str,
        passkey_id: str,
        *,
        keep_a_way_in: bool,
        actor: Actor,
        rp_id: str,
    ) -> list[AuditRow] | PasskeyRefusal:
        """Remove the passkey ``passkey_id`` of the account ``owner_id``, and
        end each session that names it (ADR 0151).

        With ``keep_a_way_in``, the removal of a person's own passkey, the
        store refuses a removal after which the account cannot log in
        (:func:`~katra.account_rows.can_log_in`). Each removal runs under the guard of an
        administrator who can log in (ADR 0143).
        """
        t = tables()
        which = (t.passkeys.c.id == passkey_id) & t.passkeys.c.principal_id.in_(
            select(t.principals.c.id).where(t.principals.c.owner_id == owner_id)
        )
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                rows = await remove_passkeys(connection, which, actor)
                if not rows:
                    return "no-passkey"
                if keep_a_way_in and not await connection.scalar(
                    select(can_log_in(rp_id)).where(t.accounts.c.owner_id == owner_id)
                ):
                    raise NoWayIn
                await keep_an_administrator(connection, rp_id)
                return rows
        except NoWayIn:
            return "last-way-in"
        except NoAdministrator:
            return "no-administrator"

    async def rename_passkey(
        self, owner_id: str, passkey_id: str, name: str, actor: Actor
    ) -> list[AuditRow] | None:
        """Give the passkey ``passkey_id`` of the account ``owner_id`` the
        name ``name``, with its Audit Record, or ``None`` where the account
        holds no such passkey."""
        t = tables()
        which = (t.passkeys.c.id == passkey_id) & t.passkeys.c.principal_id.in_(
            select(t.principals.c.id).where(t.principals.c.owner_id == owner_id)
        )
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            renamed = await connection.execute(
                update(t.passkeys).where(which).values(name=name)
            )
            if renamed.rowcount != 1:
                return None
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="passkey_renamed",
                        outcome="allowed",
                        actor=actor,
                        target_kind="account",
                        target_id=owner_id,
                        detail={"passkey_id": passkey_id},
                    ),
                )
            ]

    async def passkey_user(self, principal_id: str) -> tuple[bytes, list[bytes]] | None:
        """The WebAuthn user handle of the passkey Principal ``principal_id``,
        which is its ``sub``, and the credential ID of each of its passkeys,
        or ``None`` for a Principal that is not on the passkey source."""
        t = tables()
        async with self._transaction() as connection:
            sub = await connection.scalar(
                select(t.principals.c.sub).where(
                    t.principals.c.id == principal_id,
                    t.principals.c.id.in_(passkey_principals()),
                )
            )
            if sub is None:
                return None
            return user_handle(str(sub)), await credential_ids(
                connection, t.passkeys.c.principal_id == principal_id
            )

    async def passkey_credentials(self, owner_id: str) -> list[bytes]:
        """The credential ID of each passkey of the account ``owner_id``,
        which a confirm of a recent login allows (ADR 0139)."""
        t = tables()
        async with self._transaction() as connection:
            return await credential_ids(
                connection,
                t.passkeys.c.principal_id.in_(
                    select(t.principals.c.id).where(t.principals.c.owner_id == owner_id)
                ),
            )

    async def passkey_owners(self) -> frozenset[str]:
        """The owner ID of each account that holds a passkey Principal."""
        t = tables()
        async with self._transaction() as connection:
            found = await connection.scalars(
                select(t.principals.c.owner_id).where(
                    t.principals.c.id.in_(passkey_principals())
                )
            )
            return frozenset(found)


#: Why the store refuses the removal of a passkey (ADR 0151): ``last-way-in``
#: is a person's removal after which the account cannot log in, and
#: ``no-administrator`` the refusal of the guard of ADR 0143.
PasskeyRefusal = Literal["no-passkey", "last-way-in", "no-administrator"]


#: Why the store refuses a passkey login. ``account-disabled`` takes the word
#: of :data:`~katra.sessions.SessionEnd`.
PasskeyLoginRefusal = Literal["sign-count", "account-disabled", "no-way-in"]


#: Why the store refuses to keep a new passkey of a Principal.
PasskeyAddRefusal = Literal["not-passkey-principal", "passkey-limit"]


class PasskeyLimit(Exception):
    """The Principal already holds :data:`~katra.account_model.MAX_PASSKEYS`. It rolls back the
    transaction of the change."""


class NoWayIn(Exception):
    """After the change, the account cannot log in (:func:`~katra.account_rows.way_in`). It
    rolls back the transaction of the change."""


def _passkey_logs_in(rp_id: str) -> ColumnElement[bool]:
    """Whether a passkey logs in (ADR 0151), as a condition on a
    ``principals`` row with its ``identity_sources`` row and the ``accounts``
    row of its owner: its Principal is on the passkey source and is a way in
    (:func:`~katra.account_rows.way_in`). A passkey of a Principal on an OIDC source does not log
    in: a passkey login does not go through the provider, so a disable at
    the provider would not reach it (ADRs 0151, 0154)."""
    return and_(is_passkey_source(), way_in(rp_id))


def _passkey_holders(rp_id: str) -> Select[Any]:
    """Each passkey of the host ``rp_id`` (:func:`~katra.account_rows.passkey_of_host`) with its
    Principal, its Account, whether its source is on and whether it logs in
    (:func:`_passkey_logs_in`). :func:`_passkey_holder_of` reads each column
    except ``passkey_logs_in``, which the login write reads. The holder read and the
    login write each read this query."""
    t = tables()
    return (
        select(
            t.passkeys.c.id.label("passkey_id"),
            t.passkeys.c.public_key,
            t.passkeys.c.sign_count,
            t.principals.c.id.label("principal_id"),
            _passkey_logs_in(rp_id).label("passkey_logs_in"),
            t.identity_sources.c.enabled.label("source_enabled"),
            *t.accounts.c,
        )
        .select_from(
            t.passkeys.join(
                t.principals, t.principals.c.id == t.passkeys.c.principal_id
            )
            .join(t.accounts, t.accounts.c.owner_id == t.principals.c.owner_id)
            .join(
                t.identity_sources, t.identity_sources.c.id == t.principals.c.source_id
            )
        )
        .where(passkey_of_host(rp_id))
    )


def _passkey_holder_of(row: Row[Any]) -> PasskeyHolder:
    """The :class:`~katra.account_model.PasskeyHolder` of a row of :func:`_passkey_holders`."""
    return PasskeyHolder(
        passkey_id=row.passkey_id,
        public_key=row.public_key,
        sign_count=row.sign_count,
        principal_id=row.principal_id,
        account=account_of(row),
        source_enabled=bool(row.source_enabled),
    )


def _sign_count_refused(stored: int, new: int) -> bool:
    """Whether the sign count rule refuses a passkey login (ADR 0151): the
    stored or the new count is above zero and the new count is not larger. A
    passkey that always sends zero logs in. The login write calls it with the
    count that it reads under the lock of the ``install`` row, so two logins
    at once read the count that the first stored.
    ``test_the_sign_count_rule_has_one_reader`` refuses another compare."""
    return (stored > 0 or new > 0) and new <= stored


async def insert_person(
    connection: AsyncConnection,
    *,
    source_id: str,
    role: Role,
    name: str,
    user_handle: bytes,
    passkey: NewPasskey,
    link_method: LinkMethod,
    made_by_recovery: bool,
) -> tuple[Account, str, str]:
    """Insert a ``person`` account, its passkey Principal on ``source_id``
    and its first passkey. Return the account, the Principal ID and the
    passkey ID."""
    t = tables()
    now = datetime.now(UTC)
    account = Account(
        owner_id=str(uuid4()),
        kind="person",
        role=role,
        name=name,
        email=None,
        disabled_at=None,
        made_by_recovery=made_by_recovery,
    )
    principal_id = str(uuid4())
    await connection.execute(
        insert(t.accounts).values(
            owner_id=account.owner_id,
            kind=account.kind,
            role=role,
            name=name,
            made_by_recovery=made_by_recovery,
            created_at=now,
        )
    )
    await connection.execute(
        insert(t.principals).values(
            id=principal_id,
            owner_id=account.owner_id,
            source_id=source_id,
            sub=user_handle.hex(),
            last_name=name,
            linked_at=now,
            link_method=link_method,
            last_login_at=now,
        )
    )
    return (
        account,
        principal_id,
        await _insert_passkey(connection, principal_id, passkey),
    )


def user_handle(sub: str) -> bytes:
    """The WebAuthn user handle of a passkey Principal, whose ``sub`` holds it
    as hex (:func:`insert_person` writes it). Each reader of the handle
    calls it."""
    return bytes.fromhex(sub)


async def credential_ids(
    connection: AsyncConnection, which: ColumnElement[bool]
) -> list[bytes]:
    """The credential ID of each passkey that ``which`` selects, oldest
    first."""
    t = tables()
    key = t.passkeys.c
    held = await connection.execute(
        select(key.credential_id).where(which).order_by(key.created_at, key.id)
    )
    return list(held.scalars())


async def passkeys_of(
    connection: AsyncConnection, principal_id: str
) -> tuple[PasskeyView, ...]:
    """Each passkey of the Principal ``principal_id``, oldest first."""
    t = tables()
    key = t.passkeys.c
    held = await connection.execute(
        select(key.id, key.name, key.created_at, key.last_used_at)
        .where(key.principal_id == principal_id)
        .order_by(key.created_at, key.id)
    )
    return tuple(PasskeyView(**row._mapping) for row in held)


async def keep_new_passkey(
    connection: AsyncConnection, principal_id: str, passkey: NewPasskey, actor: Actor
) -> tuple[str, list[AuditRow]]:
    """Keep a new passkey of the Principal ``principal_id`` with its Audit
    Record, and return its ID. It raises :class:`PasskeyLimit` where the
    Principal already holds :data:`~katra.account_model.MAX_PASSKEYS` (ADR 0151). The count and the
    insert share the caller's transaction, under a lock of the Principal's
    row."""
    t = tables()
    owner_id = await connection.scalar(
        select(t.principals.c.owner_id)
        .where(t.principals.c.id == principal_id)
        .with_for_update()
    )
    count = await connection.scalar(
        select(func.count())
        .select_from(t.passkeys)
        .where(t.passkeys.c.principal_id == principal_id)
    )
    if (count or 0) >= MAX_PASSKEYS:
        raise PasskeyLimit
    passkey_id = await _insert_passkey(connection, principal_id, passkey)
    row = await append(
        connection,
        AuditEntry(
            event="passkey_added",
            outcome="allowed",
            actor=actor,
            target_kind="account",
            target_id=owner_id,
            detail={"passkey_id": passkey_id},
        ),
    )
    return passkey_id, [row]


async def remove_passkeys(
    connection: AsyncConnection, which: ColumnElement[bool], actor: Actor
) -> list[AuditRow]:
    """Delete the passkeys that ``which`` selects. Each session that names one
    ends first, and each removal writes its Audit Record (ADR 0151)."""
    t = tables()
    removed = await connection.execute(
        select(t.passkeys.c.id, t.principals.c.owner_id)
        .join(t.principals, t.principals.c.id == t.passkeys.c.principal_id)
        .where(which)
    )
    rows = []
    for passkey_id, owner_id in removed.all():
        rows += await end_sessions(
            connection, t.sessions.c.passkey_id == passkey_id, actor, "passkey-removed"
        )
        await connection.execute(
            delete(t.passkeys).where(t.passkeys.c.id == passkey_id)
        )
        rows.append(
            await append(
                connection,
                AuditEntry(
                    event="passkey_removed",
                    outcome="allowed",
                    actor=actor,
                    target_kind="account",
                    target_id=owner_id,
                    detail={"passkey_id": passkey_id},
                ),
            )
        )
    return rows


async def _insert_passkey(
    connection: AsyncConnection, principal_id: str, passkey: NewPasskey
) -> str:
    t = tables()
    passkey_id = str(uuid4())
    await connection.execute(
        insert(t.passkeys).values(
            id=passkey_id,
            principal_id=principal_id,
            credential_id=passkey.credential_id,
            public_key=passkey.public_key,
            sign_count=passkey.sign_count,
            transports=json.dumps(list(passkey.transports)),
            name=passkey.name,
            rp_id=passkey.rp_id,
            created_at=datetime.now(UTC),
        )
    )
    return passkey_id
