"""Accounts, their ways in and their Sessions, in the ``sql`` job store.

The account tables exist only in the ``sql`` store (#2428). :class:`AccountStore`
reads and writes them in the transactions of
:class:`~katra.sql_store.SqlJobStore`, so a change and its Audit Record commit
together (ADR 0145). Each method returns the audit rows it wrote, and the
caller writes their lines with :func:`~katra.audit.emit` after the commit.

The rules this module keeps:

* **A secret is stored as its SHA-256 digest.** A Setup Code, a session ID and
  a login record ID go to the browser or the log once; the store holds only
  :func:`digest` of each.
* **A login record is accepted once.** :meth:`AccountStore.take_login_record`
  deletes the row that it returns, in one transaction.
* **The sign count never goes down** (ADR 0151): :meth:`AccountStore.log_in`
  keeps the larger of the stored and the new count.
* **An account holds at most** :data:`MAX_SESSIONS` **sessions**: the login
  that makes one more ends the oldest.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import Row, delete, exists, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.audit import Actor, AuditEntry, AuditRow, append

#: How long a Session lasts with no request, and in all (ADR 0139).
SESSION_IDLE = timedelta(hours=1)
SESSION_LIFETIME = timedelta(hours=8)
#: How many Sessions one account holds (ADR 0139).
MAX_SESSIONS = 10
#: How long a login record lasts: the life of ``__Host-katra-login``.
LOGIN_RECORD_LIFE = timedelta(minutes=10)
#: How old a login may be and still count as a recent login (ADR 0139).
RECENT_LOGIN = timedelta(minutes=15)

#: The kinds of object whose owner :meth:`AccountStore.owner_of` reads.
TargetKind = Literal["job", "control", "file", "account"]
#: What a login record is for.
LoginPurpose = Literal["setup", "login", "reauth"]
#: The two Roles (ADR 0149).
Role = Literal["administrator", "member"]
#: The two kinds of Account.
AccountKind = Literal["person", "machine"]

Transaction = Callable[..., AbstractAsyncContextManager[AsyncConnection]]


def digest(secret: str | bytes) -> str:
    """The SHA-256 of ``secret`` as hex: the one form in which the store
    holds a code or an ID that a person presents."""
    data = secret.encode() if isinstance(secret, str) else secret
    return hashlib.sha256(data).hexdigest()


def new_token() -> str:
    """A new 256-bit random value from the operating system, as URL-safe text."""
    return secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Account:
    """One Account, as a request reads it."""

    owner_id: str
    kind: AccountKind
    role: Role
    name: str
    email: str | None
    disabled_at: datetime | None
    made_by_recovery: bool

    def actor(self, client_address: str | None, request_id: str | None) -> Actor:
        """The account as the actor of an Audit Record."""
        return Actor(
            owner_id=self.owner_id,
            name=self.name,
            email=self.email,
            client_address=client_address,
            request_id=request_id,
        )


@dataclass(frozen=True)
class SessionView:
    """One live Session and its Account."""

    id_sha256: str
    account: Account
    principal_id: str
    passkey_id: str | None
    login_at: datetime
    last_used_at: datetime


@dataclass(frozen=True)
class LoginRecord:
    """One login in progress, which the browser holds by its ID."""

    purpose: LoginPurpose
    challenge: bytes | None
    name: str | None
    user_handle: bytes | None


@dataclass(frozen=True)
class NewPasskey:
    """A passkey that a registration verified."""

    credential_id: bytes
    public_key: bytes
    sign_count: int
    transports: Sequence[str]
    name: str
    rp_id: str


@dataclass(frozen=True)
class PasskeyHolder:
    """A stored passkey with its Principal and Account."""

    passkey_id: str
    public_key: bytes
    sign_count: int
    principal_id: str
    account: Account


@dataclass(frozen=True)
class InstallState:
    """The facts of the ``install`` row that a start reads."""

    recovery_number: int
    setup_code_sha256: str | None


def _account(row: Row[Any]) -> Account:
    return Account(
        owner_id=row.owner_id,
        kind=row.kind,
        role=row.role,
        name=row.name,
        email=row.email,
        disabled_at=row.disabled_at,
        made_by_recovery=row.made_by_recovery,
    )


def _tables() -> Any:
    """The tables of :mod:`katra.sql_store`, which imports this module."""
    from katra import sql_store

    return sql_store


class AccountStore:
    """The account tables of one ``sql`` store."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def audit(self, entry: AuditEntry) -> list[AuditRow]:
        """Write one Audit Record of an event that changes nothing else.

        It raises where the write fails, so the caller refuses the action
        (ADR 0145: no row, no action).
        """
        async with self._transaction(writes=True) as connection:
            return [await append(connection, entry)]

    async def install(self) -> InstallState:
        t = _tables()
        async with self._transaction() as connection:
            row = (
                await connection.execute(
                    select(t.install.c.recovery_number, t.install.c.setup_code_sha256)
                )
            ).one()
        return InstallState(
            recovery_number=row.recovery_number,
            setup_code_sha256=row.setup_code_sha256,
        )

    async def has_administrator(self, rp_id: str) -> bool:
        """Whether an enabled ``administrator`` account holds a passkey of
        the host ``rp_id`` (ADR 0154)."""
        t = _tables()
        query = select(
            exists()
            .select_from(
                t.accounts.join(
                    t.principals, t.principals.c.owner_id == t.accounts.c.owner_id
                ).join(t.passkeys, t.passkeys.c.principal_id == t.principals.c.id)
            )
            .where(
                t.accounts.c.role == "administrator",
                t.accounts.c.disabled_at.is_(None),
                t.passkeys.c.rp_id == rp_id,
            )
        )
        async with self._transaction() as connection:
            return bool(await connection.scalar(query))

    async def open_setup(
        self, code_sha256: str, recovery_number: int | None
    ) -> list[AuditRow]:
        """Store the digest of a new Setup Code, and with a recovery its number,
        in one transaction (ADR 0138)."""
        t = _tables()
        values: dict[str, Any] = {"setup_code_sha256": code_sha256}
        if recovery_number is not None:
            values["recovery_number"] = recovery_number
        async with self._transaction(writes=True) as connection:
            await connection.execute(
                update(t.install).where(t.install.c.id == 1).values(values)
            )
            if recovery_number is None:
                return []
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="recovery_started",
                        outcome="allowed",
                        actor=Actor(),
                        detail={"recovery_number": recovery_number},
                    ),
                )
            ]

    async def add_login_record(
        self,
        purpose: LoginPurpose,
        *,
        challenge: bytes | None = None,
        name: str | None = None,
        user_handle: bytes | None = None,
    ) -> str:
        """Keep a new login record, and return its ID for the cookie."""
        t = _tables()
        token = new_token()
        async with self._transaction(writes=True) as connection:
            await connection.execute(
                delete(t.login_records).where(
                    t.login_records.c.expires_at < datetime.now(UTC)
                )
            )
            await connection.execute(
                insert(t.login_records).values(
                    id_sha256=digest(token),
                    purpose=purpose,
                    challenge=challenge,
                    name=name,
                    user_handle=user_handle,
                    expires_at=datetime.now(UTC) + LOGIN_RECORD_LIFE,
                )
            )
        return token

    async def take_login_record(
        self, token: str, purpose: LoginPurpose
    ) -> LoginRecord | None:
        """The login record of ``token`` for ``purpose``, deleted in the same
        transaction, so its challenge is accepted once. ``None`` for an
        unknown, expired or other record."""
        t = _tables()
        key = t.login_records.c.id_sha256 == digest(token)
        async with self._transaction(writes=True) as connection:
            row = (
                await connection.execute(select(t.login_records).where(key))
            ).one_or_none()
            if row is None:
                return None
            await connection.execute(delete(t.login_records).where(key))
        if row.purpose != purpose or row.expires_at <= datetime.now(UTC):
            return None
        return LoginRecord(
            purpose=row.purpose,
            challenge=row.challenge,
            name=row.name,
            user_handle=row.user_handle,
        )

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
        setup used the code first. An account that a recovery made carries
        ``made_by_recovery``.
        """
        t = _tables()
        now = datetime.now(UTC)
        async with self._transaction(writes=True) as connection:
            held = await connection.scalar(
                select(t.install.c.setup_code_sha256).with_for_update()
            )
            if held != code_sha256:
                return None
            recovery = await connection.scalar(select(t.install.c.recovery_number))
            source_id = await _passkey_source(connection)
            owner_id = str(uuid4())
            principal_id = str(uuid4())
            await connection.execute(
                insert(t.accounts).values(
                    owner_id=owner_id,
                    kind="person",
                    role="administrator",
                    name=name,
                    made_by_recovery=bool(recovery),
                    created_at=now,
                )
            )
            await connection.execute(
                insert(t.principals).values(
                    id=principal_id,
                    owner_id=owner_id,
                    source_id=source_id,
                    sub=user_handle.hex(),
                    last_name=name,
                    linked_at=now,
                    link_method="setup",
                    last_login_at=now,
                )
            )
            passkey_id = await _insert_passkey(connection, principal_id, passkey)
            await connection.execute(update(t.install).values(setup_code_sha256=None))
            account = Account(
                owner_id=owner_id,
                kind="person",
                role="administrator",
                name=name,
                email=None,
                disabled_at=None,
                made_by_recovery=bool(recovery),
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
                        target_id=owner_id,
                        detail={"made_by_recovery": bool(recovery)},
                    ),
                )
            ]
            token, more = await _new_session(
                connection, account, principal_id, passkey_id, label, who
            )
        return token, rows + more

    async def passkey_holder(
        self, credential_id: bytes, rp_id: str
    ) -> PasskeyHolder | None:
        """The passkey of ``credential_id`` on the host ``rp_id``, with its
        Principal and Account, or ``None``."""
        t = _tables()
        query = (
            select(
                t.passkeys.c.id.label("passkey_id"),
                t.passkeys.c.public_key,
                t.passkeys.c.sign_count,
                t.principals.c.id.label("principal_id"),
                *t.accounts.c,
            )
            .select_from(
                t.passkeys.join(
                    t.principals, t.principals.c.id == t.passkeys.c.principal_id
                ).join(t.accounts, t.accounts.c.owner_id == t.principals.c.owner_id)
            )
            .where(
                t.passkeys.c.credential_id == credential_id,
                t.passkeys.c.rp_id == rp_id,
            )
        )
        async with self._transaction() as connection:
            row = (await connection.execute(query)).one_or_none()
        if row is None:
            return None
        return PasskeyHolder(
            passkey_id=row.passkey_id,
            public_key=row.public_key,
            sign_count=row.sign_count,
            principal_id=row.principal_id,
            account=_account(row),
        )

    async def log_in(
        self,
        holder: PasskeyHolder,
        new_sign_count: int,
        *,
        actor: Actor,
        label: str,
        ends: str | None = None,
    ) -> tuple[str, list[AuditRow]]:
        """Record a passkey login and make its Session, in one transaction.

        The stored sign count becomes the larger of the two counts, so an
        update never lowers it. ``ends`` is the digest of the caller's earlier
        session, which this login ends: each login makes a new session ID.
        """
        t = _tables()
        now = datetime.now(UTC)
        async with self._transaction(writes=True) as connection:
            await connection.execute(
                update(t.passkeys)
                .where(t.passkeys.c.id == holder.passkey_id)
                .values(
                    sign_count=func.max(t.passkeys.c.sign_count, new_sign_count)
                    if connection.dialect.name == "sqlite"
                    else func.greatest(t.passkeys.c.sign_count, new_sign_count),
                    last_used_at=now,
                )
            )
            await connection.execute(
                update(t.principals)
                .where(t.principals.c.id == holder.principal_id)
                .values(last_login_at=now)
            )
            if ends is not None:
                await connection.execute(
                    delete(t.sessions).where(t.sessions.c.id_sha256 == ends)
                )
            return await _new_session(
                connection,
                holder.account,
                holder.principal_id,
                holder.passkey_id,
                label,
                actor,
            )

    async def add_passkey(self, principal_id: str, passkey: NewPasskey) -> str:
        """Keep a new passkey of the Principal ``principal_id``."""
        async with self._transaction(writes=True) as connection:
            return await _insert_passkey(connection, principal_id, passkey)

    async def session(self, id_sha256: str) -> SessionView | None:
        """The live Session of ``id_sha256``, with its Account, or ``None``.

        A session past its idle timeout or its lifetime, or of a disabled
        account, ends here. A live one gets a new last-use time.
        """
        t = _tables()
        key = t.sessions.c.id_sha256 == id_sha256
        now = datetime.now(UTC)
        query = (
            select(t.sessions, *t.accounts.c)
            .select_from(
                t.sessions.join(
                    t.accounts, t.accounts.c.owner_id == t.sessions.c.owner_id
                )
            )
            .where(key)
        )
        async with self._transaction(writes=True) as connection:
            row = (await connection.execute(query)).one_or_none()
            if row is None:
                return None
            ended = (
                now - row.last_used_at > SESSION_IDLE
                or now - row.login_at > SESSION_LIFETIME
                or row.disabled_at is not None
            )
            if ended:
                await connection.execute(delete(t.sessions).where(key))
                return None
            await connection.execute(
                update(t.sessions).where(key).values(last_used_at=now)
            )
        return SessionView(
            id_sha256=id_sha256,
            account=_account(row),
            principal_id=row.principal_id,
            passkey_id=row.passkey_id,
            login_at=row.login_at,
            last_used_at=now,
        )

    async def end_session(self, id_sha256: str, entry: AuditEntry) -> list[AuditRow]:
        """Delete the Session of ``id_sha256`` and write ``entry`` with it."""
        t = _tables()
        async with self._transaction(writes=True) as connection:
            await connection.execute(
                delete(t.sessions).where(t.sessions.c.id_sha256 == id_sha256)
            )
            return [await append(connection, entry)]

    async def live_session(self, id_sha256: str) -> bool:
        """Whether the Session of ``id_sha256`` is still a row. It changes
        nothing, so an event stream reads it as often as it needs."""
        t = _tables()
        async with self._transaction() as connection:
            return (
                await connection.scalar(
                    select(t.sessions.c.id_sha256).where(
                        t.sessions.c.id_sha256 == id_sha256
                    )
                )
            ) is not None

    async def owner_of(self, kind: TargetKind, object_id: str) -> str | None:
        """The owner ID of the object ``object_id`` of ``kind``, or ``None``.

        **Only** :func:`katra.authorization.authorize` **calls it** (ADR 0149).
        """
        t = _tables()
        table, key = {
            "job": (t.jobs, t.jobs.c.id),
            "control": (t.controls, t.controls.c.id),
            "file": (t.owner_files, t.owner_files.c.id),
            "account": (t.accounts, t.accounts.c.owner_id),
        }[kind]
        async with self._transaction() as connection:
            owner = await connection.scalar(
                select(table.c.owner_id).where(key == object_id)
            )
        return None if owner is None else str(owner)

    async def principal_account(self, issuer: str, sub: str) -> Account | None:
        """The Account of the Principal of ``sub`` on the enabled OIDC source
        of ``issuer``, or ``None``. It makes nothing (ADR 0146)."""
        t = _tables()
        query = (
            select(*t.accounts.c)
            .select_from(
                t.identity_sources.join(
                    t.principals, t.principals.c.source_id == t.identity_sources.c.id
                ).join(t.accounts, t.accounts.c.owner_id == t.principals.c.owner_id)
            )
            .where(
                t.identity_sources.c.kind == "oidc",
                t.identity_sources.c.enabled.is_(True),
                t.identity_sources.c.issuer == issuer,
                t.principals.c.sub == sub,
            )
        )
        async with self._transaction() as connection:
            row = (await connection.execute(query)).one_or_none()
        return None if row is None else _account(row)

    async def api_sources(self) -> list[ApiSource]:
        """Each enabled OIDC source that has an API audience (ADR 0146)."""
        t = _tables()
        source = t.identity_sources.c
        async with self._transaction() as connection:
            rows = (
                await connection.execute(
                    select(source.issuer, source.api_audience, source.jwks_url).where(
                        source.kind == "oidc",
                        source.enabled.is_(True),
                        source.api_audience.is_not(None),
                    )
                )
            ).all()
        return [
            ApiSource(
                issuer=row.issuer, audience=row.api_audience, jwks_url=row.jwks_url
            )
            for row in rows
        ]


@dataclass(frozen=True)
class ApiSource:
    """An OIDC source whose tokens ``/v1`` accepts."""

    issuer: str
    audience: str
    jwks_url: str


async def _passkey_source(connection: AsyncConnection) -> str:
    """The ID of the one ``passkey`` source row, made at its first use."""
    t = _tables()
    held = await connection.scalar(
        select(t.identity_sources.c.id).where(t.identity_sources.c.kind == "passkey")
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


async def _insert_passkey(
    connection: AsyncConnection, principal_id: str, passkey: NewPasskey
) -> str:
    t = _tables()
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


async def _new_session(
    connection: AsyncConnection,
    account: Account,
    principal_id: str,
    passkey_id: str | None,
    label: str,
    actor: Actor,
) -> tuple[str, list[AuditRow]]:
    """Make a Session of ``account`` and write its login record; end the
    oldest sessions past :data:`MAX_SESSIONS`."""
    t = _tables()
    now = datetime.now(UTC)
    token = new_token()
    await connection.execute(
        insert(t.sessions).values(
            id_sha256=digest(token),
            owner_id=account.owner_id,
            principal_id=principal_id,
            passkey_id=passkey_id,
            login_at=now,
            last_used_at=now,
            browser_label=label,
        )
    )
    held = (
        await connection.execute(
            select(t.sessions.c.id_sha256)
            .where(t.sessions.c.owner_id == account.owner_id)
            .order_by(t.sessions.c.login_at.desc(), t.sessions.c.id_sha256)
        )
    ).all()
    rows = [
        await append(
            connection,
            AuditEntry(event="login", outcome="allowed", actor=actor),
        )
    ]
    for old in held[MAX_SESSIONS:]:
        await connection.execute(
            delete(t.sessions).where(t.sessions.c.id_sha256 == old.id_sha256)
        )
        rows.append(
            await append(
                connection,
                AuditEntry(
                    event="session_ended",
                    outcome="allowed",
                    actor=actor,
                    detail={"cause": "session-limit"},
                ),
            )
        )
    return token, rows
