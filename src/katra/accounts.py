"""Accounts, their ways in and their Sessions, in the ``sql`` job store.

The account tables exist only in the ``sql`` store (#2428). :class:`AccountStore`
reads and writes them in the transactions of
:class:`~katra.sql_store.SqlJobStore`, so a change and its Audit Record commit
together (ADR 0145). Each method returns the audit rows it wrote, and the
caller writes their lines with :func:`~katra.audit.emit` after the commit.

The rules this module keeps:

* **The store holds a secret as its SHA-256 digest.** A Setup Code, a session ID, a
  login record ID and an API Key go to the browser or the log once; the store
  holds only :func:`digest` of each.
* **A login record is accepted once.** :meth:`AccountStore.take_login_record`
  deletes the row that it returns, in one transaction.
* **The sign count never goes down** (ADR 0151): :meth:`AccountStore.log_in`
  keeps the larger of the stored and the new count.
* **An account holds at most** :data:`MAX_SESSIONS` **sessions**: the login
  that makes one more ends the oldest.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import (
    ColumnElement,
    Row,
    case,
    delete,
    exists,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import (
    API_KEY_SHAPE,
    KEY_HINT_CHARS,
    LOGIN_RECORD_LIFE,
    MAX_API_KEYS,
    MAX_PASSKEYS,
    MAX_SESSIONS,
    Account,
    ApiSource,
    Credential,
    CredentialKind,
    InstallState,
    IssuedKey,
    KeyCheck,
    KeyDays,
    KeyView,
    LoginPurpose,
    LoginRecord,
    NewPasskey,
    PasskeyHolder,
    SessionTimeouts,
    SessionView,
    TargetKind,
    digest,
    key_expired,
    new_api_key,
    new_token,
)
from katra.audit import Actor, AuditEntry, AuditRow, audit_fields, chain_hash
from katra.auth import OidcSettings
from katra.errors import refusal_line

logger = logging.getLogger(__name__)

#: The table and the key column of each kind of target, which
#: :meth:`AccountStore.owner_of` reads. The table answers for every name of
#: :data:`~katra.account_model.TargetKind`.
OWNER_TABLES: dict[TargetKind, tuple[str, str]] = {
    "job": ("jobs", "id"),
    "control": ("controls", "id"),
    "file": ("owner_files", "id"),
    "account": ("accounts", "owner_id"),
}

Transaction = Callable[..., AbstractAsyncContextManager[AsyncConnection]]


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


async def append(connection: AsyncConnection, entry: AuditEntry) -> AuditRow:
    """Add ``entry`` to the chain, in the caller's write transaction.

    The lock on the ``install`` row makes two writers take turns on the
    chain. On SQLite the write transaction already holds the database's
    write lock.
    """
    t = _tables()
    head = (
        await connection.execute(
            select(t.install.c.audit_seq, t.install.c.audit_hash)
            .where(t.install.c.id == 1)
            .with_for_update()
        )
    ).one()
    seq = head.audit_seq + 1
    time = datetime.now(UTC)
    fields = audit_fields(seq, time, entry)
    digest = chain_hash(head.audit_hash, fields)
    await connection.execute(
        insert(t.audit_records).values(
            {**fields, "time": time, "prev_hash": head.audit_hash, "hash": digest}
        )
    )
    await connection.execute(
        update(t.install)
        .where(t.install.c.id == 1)
        .values(audit_seq=seq, audit_hash=digest)
    )
    return AuditRow(
        seq=seq, time=time, entry=entry, prev_hash=head.audit_hash, hash=digest
    )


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
        values: dict[str, Any] = {
            "setup_code_sha256": code_sha256,
            "setup_by_recovery": recovery_number is not None,
        }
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
        challenge: bytes,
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
            recovery = await connection.scalar(select(t.install.c.setup_by_recovery))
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
            await connection.execute(
                update(t.install).values(
                    setup_code_sha256=None, setup_by_recovery=False
                )
            )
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
        ends: str | None,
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
                    sign_count=case(
                        (t.passkeys.c.sign_count < new_sign_count, new_sign_count),
                        else_=t.passkeys.c.sign_count,
                    ),
                    last_used_at=now,
                )
            )
            await connection.execute(
                update(t.principals)
                .where(t.principals.c.id == holder.principal_id)
                .values(last_login_at=now)
            )
            rows = []
            if ends is not None:
                rows += await _end_sessions(
                    connection, t.sessions.c.id_sha256 == ends, actor, "new-login"
                )
            token, more = await _new_session(
                connection,
                holder.account,
                holder.principal_id,
                holder.passkey_id,
                label,
                actor,
            )
            return token, rows + more

    async def add_passkey(
        self, principal_id: str, passkey: NewPasskey, actor: Actor
    ) -> list[AuditRow] | None:
        """Keep a new passkey of the Principal ``principal_id``, with its
        Audit Record (ADR 0139), or ``None`` where the Principal already
        holds :data:`MAX_PASSKEYS` (ADR 0151). The count and the insert share
        one transaction, under a lock of the Principal's row."""
        t = _tables()
        async with self._transaction(writes=True) as connection:
            await connection.execute(
                select(t.principals.c.id)
                .where(t.principals.c.id == principal_id)
                .with_for_update()
            )
            count = await connection.scalar(
                select(func.count())
                .select_from(t.passkeys)
                .where(t.passkeys.c.principal_id == principal_id)
            )
            if (count or 0) >= MAX_PASSKEYS:
                return None
            passkey_id = await _insert_passkey(connection, principal_id, passkey)
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="passkey_added",
                        outcome="allowed",
                        actor=actor,
                        detail={"passkey_id": passkey_id},
                    ),
                )
            ]

    async def passkey_user(self, principal_id: str) -> tuple[bytes, list[bytes]]:
        """The WebAuthn user handle of the passkey Principal ``principal_id``,
        which is its ``sub``, and the credential ID of each of its passkeys."""
        t = _tables()
        async with self._transaction() as connection:
            sub = await connection.scalar(
                select(t.principals.c.sub).where(t.principals.c.id == principal_id)
            )
            held = (
                await connection.execute(
                    select(t.passkeys.c.credential_id).where(
                        t.passkeys.c.principal_id == principal_id
                    )
                )
            ).scalars()
            return bytes.fromhex(str(sub)), list(held)

    async def session(
        self, id_sha256: str, timeouts: SessionTimeouts, *, touch: bool = True
    ) -> tuple[SessionView | None, list[AuditRow]]:
        """The live Session of ``id_sha256``, with its Account as it is now
        and the settings revision, or ``None``, and the audit rows that the
        read wrote.

        **The one reader of "the session is live"** (ADR 0139). A session
        past the idle timeout or the lifetime of ``timeouts``, of a disabled
        account, or of
        an account with no web login, ends here, with an Audit Record.
        ``touch`` gives a live one a new last-use time; an event stream reads
        with ``touch=False``, so its reads do not keep the session alive.
        """
        t = _tables()
        key = t.sessions.c.id_sha256 == id_sha256
        now = datetime.now(UTC)
        revision = (
            select(t.install.c.settings_revision)
            .where(t.install.c.id == 1)
            .scalar_subquery()
            .label("settings_revision")
        )
        query = (
            select(t.sessions, *t.accounts.c, revision)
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
                return None, []
            account = _account(row)
            cause: SessionEnd | None = None
            if now - row.last_used_at > timeouts.idle:
                cause = "idle-timeout"
            elif now - row.login_at > timeouts.lifetime:
                cause = "lifetime"
            elif row.disabled_at is not None:
                cause = "account-disabled"
            elif not account.web_login:
                cause = "no-web-login"
            if cause is not None:
                rows = await _end_sessions(
                    connection, key, account.actor(None, None), cause
                )
                return None, rows
            if touch:
                await connection.execute(
                    update(t.sessions).where(key).values(last_used_at=now)
                )
        view = SessionView(
            id_sha256=id_sha256,
            account=account,
            principal_id=row.principal_id,
            passkey_id=row.passkey_id,
            login_at=row.login_at,
            last_used_at=now if touch else row.last_used_at,
            settings_revision=row.settings_revision,
        )
        return view, []

    async def end_session(self, id_sha256: str, actor: Actor) -> list[AuditRow]:
        """End the Session of ``id_sha256`` at its logout."""
        t = _tables()
        async with self._transaction(writes=True) as connection:
            return await _end_sessions(
                connection, t.sessions.c.id_sha256 == id_sha256, actor, "logout"
            )

    async def owner_of(self, kind: TargetKind, object_id: str) -> str | None:
        """The owner ID of the object ``object_id`` of ``kind``, or ``None``.

        **Only** :func:`katra.authorization._decide`, the decision of
        :func:`~katra.authorization.authorize`, **calls it** (ADR 0149).
        """
        t = _tables()
        table_name, key_name = OWNER_TABLES[kind]
        table = getattr(t, table_name)
        key = table.c[key_name]
        async with self._transaction() as connection:
            owner = await connection.scalar(
                select(table.c.owner_id).where(key == object_id)
            )
        return None if owner is None else str(owner)

    async def principal_credential(self, issuer: str, sub: str) -> Credential | None:
        """The Principal of ``sub`` on the enabled OIDC source of ``issuer``,
        with its Account, or ``None``. It makes nothing (ADR 0146)."""
        t = _tables()
        query = (
            select(t.principals.c.id.label("credential_id"), *t.accounts.c)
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
        if row is None:
            return None
        return Credential(kind="principal", id=row.credential_id, account=_account(row))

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
        usable = []
        for row in rows:
            try:
                settings = OidcSettings(
                    issuer=row.issuer, audience=row.api_audience, jwks_url=row.jwks_url
                )
            except ValidationError as refused:
                # A row that the verifier's settings refuse, such as a JWKS
                # URL that is not https, takes only its own source out of use.
                logger.error(
                    "the OIDC source of issuer %r is out of use: %s",
                    row.issuer,
                    refusal_line(refused.errors()),
                )
                continue
            usable.append(
                ApiSource(
                    issuer=settings.issuer,
                    audience=settings.audience,
                    jwks_url=settings.jwks_url,
                )
            )
        return usable

    async def all_accounts(self) -> list[Account]:
        """Each Account of the install, by name."""
        t = _tables()
        async with self._transaction() as connection:
            found = await connection.execute(
                select(t.accounts).order_by(t.accounts.c.name, t.accounts.c.owner_id)
            )
            return [_account(row) for row in found]

    async def api_keys(self) -> list[KeyView]:
        """Each API Key of the install, with no key and no digest."""
        t = _tables()
        key = t.api_keys.c
        async with self._transaction() as connection:
            found = await connection.execute(
                select(
                    key.id,
                    key.owner_id,
                    key.hint,
                    key.created_at,
                    key.expires_at,
                    key.last_used_at,
                ).order_by(key.expires_at, key.id)
            )
            return [KeyView(**row._mapping) for row in found]

    async def make_machine(self, name: str, actor: Actor) -> tuple[str, list[AuditRow]]:
        """Make a Machine Account with the ``member`` role and no Principal, so
        that no web login names it (ADR 0146). Return its owner ID."""
        t = _tables()
        owner_id = str(uuid4())
        async with self._transaction(writes=True) as connection:
            await connection.execute(
                insert(t.accounts).values(
                    owner_id=owner_id,
                    kind="machine",
                    role="member",
                    name=name,
                    made_by_recovery=False,
                    created_at=datetime.now(UTC),
                )
            )
            row = await append(
                connection,
                AuditEntry(
                    event="account_created",
                    outcome="allowed",
                    actor=actor,
                    target_kind="account",
                    target_id=owner_id,
                    detail={"kind": "machine", "role": "member"},
                ),
            )
        return owner_id, [row]

    async def issue_api_key(
        self, owner_id: str, *, days: KeyDays, actor: Actor
    ) -> tuple[IssuedKey, list[AuditRow]] | KeyRefusal:
        """**The one issuer of an API Key** (ADR 0151).

        The store keeps the SHA-256 of the key and its last
        :data:`~katra.account_model.KEY_HINT_CHARS` characters. The count and
        the insert share one transaction, under a lock of the account's row,
        so two creates at once cannot pass
        :data:`~katra.account_model.MAX_API_KEYS`.
        """
        t = _tables()
        now = datetime.now(UTC)
        async with self._transaction(writes=True) as connection:
            kind = await connection.scalar(
                select(t.accounts.c.kind)
                .where(t.accounts.c.owner_id == owner_id)
                .with_for_update()
            )
            if kind != "machine":
                return "no-machine-account"
            held = await connection.scalar(
                select(func.count())
                .select_from(t.api_keys)
                .where(t.api_keys.c.owner_id == owner_id)
            )
            if (held or 0) >= MAX_API_KEYS:
                return "key-limit"
            key = new_api_key()
            issued = IssuedKey(
                id=str(uuid4()),
                key=key,
                hint=key[-KEY_HINT_CHARS:],
                expires_at=now + timedelta(days=days),
            )
            await connection.execute(
                insert(t.api_keys).values(
                    id=issued.id,
                    digest=digest(key),
                    owner_id=owner_id,
                    hint=issued.hint,
                    expires_at=issued.expires_at,
                    created_at=now,
                )
            )
            row = await append(
                connection,
                AuditEntry(
                    event="api_key_created",
                    outcome="allowed",
                    actor=actor,
                    target_kind="account",
                    target_id=owner_id,
                    detail={"api_key_id": issued.id, "hint": issued.hint, "days": days},
                ),
            )
        return issued, [row]

    async def revoke_api_key(
        self, owner_id: str, key_id: str, actor: Actor
    ) -> list[AuditRow] | None:
        """Delete the API Key ``key_id`` of ``owner_id``, with its Audit Record,
        or ``None`` where the account holds no such key. A revoked key is then
        an unknown key."""
        t = _tables()
        which = (t.api_keys.c.id == key_id) & (t.api_keys.c.owner_id == owner_id)
        async with self._transaction(writes=True) as connection:
            hint = await connection.scalar(select(t.api_keys.c.hint).where(which))
            if hint is None:
                return None
            await connection.execute(delete(t.api_keys).where(which))
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="api_key_revoked",
                        outcome="allowed",
                        actor=actor,
                        target_kind="account",
                        target_id=owner_id,
                        detail={"api_key_id": key_id, "hint": hint},
                    ),
                )
            ]

    async def api_key(self, presented: str) -> KeyCheck:
        """**The one resolver of a presented API Key** (ADR 0151): its key row
        and Account, found by the SHA-256 of the key. It writes nothing."""
        if not API_KEY_SHAPE.fullmatch(presented):
            return KeyCheck(credential=None, expired=False)
        t = _tables()
        async with self._transaction() as connection:
            return await _key_check(
                connection, t.api_keys.c.digest == digest(presented)
            )

    async def credential_now(self, credential: Credential) -> Credential | None:
        """``credential`` with its Account as the store holds them now, or
        ``None`` where the key or the Principal is gone or the key expired. An
        event stream reads it before each batch."""
        t = _tables()
        async with self._transaction() as connection:
            if credential.kind == "api_key":
                check = await _key_check(connection, t.api_keys.c.id == credential.id)
                return None if check.expired else check.credential
            row = (
                await connection.execute(
                    select(*t.accounts.c)
                    .select_from(
                        t.principals.join(
                            t.accounts,
                            t.accounts.c.owner_id == t.principals.c.owner_id,
                        )
                    )
                    .where(t.principals.c.id == credential.id)
                )
            ).one_or_none()
        return None if row is None else replace(credential, account=_account(row))

    async def use_credential(
        self, credential: Credential, actor: Actor
    ) -> list[AuditRow]:
        """Store the time of this use of ``credential``. The first use writes
        an Audit Record; each later use writes nothing (ADR 0146).

        One ``UPDATE`` that matches only a row with no last use decides the
        first use, so two first uses at once write one record.
        """
        t = _tables()
        table_name, column_name = _LAST_USE[credential.kind]
        table = getattr(t, table_name)
        which = table.c.id == credential.id
        last = table.c[column_name]
        now = {column_name: datetime.now(UTC)}
        async with self._transaction(writes=True) as connection:
            first = await connection.execute(
                update(table).where(which, last.is_(None)).values(now)
            )
            if first.rowcount != 1:
                await connection.execute(update(table).where(which).values(now))
                return []
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="credential_used",
                        outcome="allowed",
                        actor=actor,
                        detail={"credential": credential.kind, "id": credential.id},
                    ),
                )
            ]


#: Why the store refuses to issue an API Key.
KeyRefusal = Literal["no-machine-account", "key-limit"]

#: The table and the last-use column of each kind of ``/v1`` credential. The
#: table answers for every name of
#: :data:`~katra.account_model.CredentialKind`.
_LAST_USE: dict[CredentialKind, tuple[str, str]] = {
    "api_key": ("api_keys", "last_used_at"),
    "principal": ("principals", "last_login_at"),
}


async def _key_check(
    connection: AsyncConnection, which: ColumnElement[bool]
) -> KeyCheck:
    """The API Key row that ``which`` selects, with its Account, and whether
    it expired (:func:`~katra.account_model.key_expired`)."""
    t = _tables()
    row = (
        await connection.execute(
            select(
                t.api_keys.c.id.label("credential_id"),
                t.api_keys.c.expires_at,
                *t.accounts.c,
            )
            .select_from(
                t.api_keys.join(
                    t.accounts, t.accounts.c.owner_id == t.api_keys.c.owner_id
                )
            )
            .where(which)
        )
    ).one_or_none()
    if row is None:
        return KeyCheck(credential=None, expired=False)
    return KeyCheck(
        credential=Credential(
            kind="api_key", id=row.credential_id, account=_account(row)
        ),
        expired=key_expired(row.expires_at, datetime.now(UTC)),
    )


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
    """Make a Session of ``account`` with the Audit Record of the login, and
    end the oldest sessions past :data:`MAX_SESSIONS`."""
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
        rows += await _end_sessions(
            connection,
            t.sessions.c.id_sha256 == old.id_sha256,
            actor,
            "session-limit",
        )
    return token, rows


#: Why a Session ends.
SessionEnd = Literal[
    "logout",
    "new-login",
    "session-limit",
    "idle-timeout",
    "lifetime",
    "account-disabled",
    "no-web-login",
]


async def _end_sessions(
    connection: AsyncConnection,
    which: ColumnElement[bool],
    actor: Actor,
    cause: SessionEnd,
) -> list[AuditRow]:
    """Delete the sessions that ``which`` selects, with one Audit Record for
    each (ADR 0139). The one writer of a session end."""
    t = _tables()
    ended = (
        await connection.execute(select(t.sessions.c.id_sha256).where(which))
    ).scalars()
    rows = []
    for id_sha256 in list(ended):
        await connection.execute(
            delete(t.sessions).where(t.sessions.c.id_sha256 == id_sha256)
        )
        rows.append(
            await append(
                connection,
                AuditEntry(
                    event="logout" if cause == "logout" else "session_ended",
                    outcome="allowed",
                    actor=actor,
                    detail={"cause": cause},
                ),
            )
        )
    return rows
