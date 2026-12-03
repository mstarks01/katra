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
* **One guard keeps an administrator who can log in** (ADR 0143). Each
  change that can take away the last one runs :func:`_keep_an_administrator`
  in its transaction, after it locks the ``install`` row, and the guard
  counts the accounts of :func:`can_log_in`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple, overload
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import (
    ColumnElement,
    Row,
    Select,
    and_,
    delete,
    exists,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import (
    API_KEY_SHAPE,
    INVITATION_LIFE,
    KEY_HINT_CHARS,
    LINK_CODE_LIFE,
    LOGIN_RECORD_LIFE,
    MAX_API_KEYS,
    MAX_PASSKEYS,
    MAX_SESSIONS,
    Account,
    AccountDetail,
    ApiSource,
    Credential,
    CredentialKind,
    InstallState,
    InvitationView,
    IssuedInvitation,
    IssuedKey,
    IssuedLinkCode,
    KeyCheck,
    KeyDays,
    KeyView,
    LinkCodeView,
    LinkMethod,
    LinkStart,
    LoginClaims,
    LoginPurpose,
    LoginRecord,
    MfaRule,
    NewPasskey,
    OidcHolder,
    OidcLogin,
    PasskeyHolder,
    PasskeyView,
    PrincipalView,
    Role,
    SessionRow,
    SessionTimeouts,
    SessionView,
    SourceRow,
    SourceSettings,
    TargetKind,
    digest,
    key_expired,
    login_role,
    mfa_met,
    new_api_key,
    new_token,
)
from katra.audit import (
    CHAIN_START,
    SERVICE,
    Actor,
    AuditEntry,
    AuditFilter,
    AuditRow,
    CheckStart,
    audit_fields,
    chain_hash,
    stored_fields,
    stored_row,
)
from katra.auth import OidcSettings
from katra.authorization import GUARDED_ROLES, PASSKEY_SOURCE_OFF_ROLES
from katra.budgets import NO_OVERRIDE, LimitOverride
from katra.errors import refusal_line
from katra.secret_key import key_id_of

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


#: The most rows of ``audit_records`` that one read of the chain check reads.
CHECK_BATCH = 1000

#: Opens one transaction that only reads.
Reader = Callable[[], AbstractAsyncContextManager[AsyncConnection]]


class _ChainRead(NamedTuple):
    """What one run of :func:`_first_break` read."""

    #: The first row that breaks the chain, or ``None``.
    broken: int | None
    #: The head that the ``install`` row held at the first read.
    head: int
    #: The break that the ``install`` row held at the first read.
    stored: int | None


async def _first_break(read: Reader) -> _ChainRead:
    """The first row of ``audit_records`` that breaks the chain, or ``None``,
    with the head and the stored break of the first read.

    The chain starts from the newest ``audit_swept`` row: the first row must
    follow the last row that the sweep deleted, and hold its hash. With no
    such row, it starts at row 1 and :data:`~katra.audit.CHAIN_START`. Each
    row must follow the row before it, hold its hash, and hash to its own
    ``hash``. The last row must be the head that the ``install`` row held at
    the first read, so a removed last row breaks the chain too. A row past
    that head came after the check started, and the check does not read it.

    Each call of ``read`` opens one transaction. The first reads the head,
    the stored break and the anchor; each next one reads at most
    :data:`CHECK_BATCH` rows.
    """
    t = _tables()
    records = t.audit_records
    async with read() as connection:
        head = (
            await connection.execute(
                select(
                    t.install.c.audit_seq,
                    t.install.c.audit_hash,
                    t.install.c.audit_break_seq,
                )
            )
        ).one()
        anchor = (
            await connection.execute(
                select(records.c.seq, records.c.detail)
                .where(
                    records.c.event == "audit_swept", records.c.seq <= head.audit_seq
                )
                .order_by(records.c.seq.desc())
                .limit(1)
            )
        ).one_or_none()
    seq, prev = 0, CHAIN_START
    found = _ChainRead(None, head.audit_seq, head.audit_break_seq)
    if anchor is not None:
        try:
            swept = json.loads(anchor.detail)
            seq, prev = int(swept["last_seq"]), str(swept["last_hash"])
        except (ValueError, TypeError, KeyError):
            return found._replace(broken=int(anchor.seq))
    terms = [records.c.seq <= head.audit_seq]
    while True:
        async with read() as connection:
            batch = (
                await connection.execute(
                    select(records)
                    .where(*terms)
                    .order_by(records.c.seq)
                    .limit(CHECK_BATCH)
                )
            ).all()
        for row in batch:
            seq += 1
            fields = stored_fields(row._mapping)
            if (row.seq, row.prev_hash, row.hash) != (
                seq,
                prev,
                chain_hash(prev, fields),
            ):
                return found._replace(broken=seq)
            prev = row.hash
        if len(batch) < CHECK_BATCH:
            break
        terms = [records.c.seq <= head.audit_seq, records.c.seq > seq]
    if (seq, prev) != (head.audit_seq, head.audit_hash):
        return found._replace(broken=seq + 1)
    return found


def _filtered(records: Any, where: AuditFilter) -> list[ColumnElement[bool]]:
    """The terms of ``where`` on the ``audit_records`` table."""
    terms = [records.c.time >= where.since]
    if where.until is not None:
        terms.append(records.c.time < where.until)
    if where.event is not None:
        terms.append(records.c.event == where.event)
    if where.outcome is not None:
        terms.append(records.c.outcome == where.outcome)
    if where.owner_id is not None:
        terms.append(records.c.owner_id == where.owner_id)
    return terms


@dataclass(frozen=True)
class OidcStart:
    """The values that the login record of an OIDC login keeps (ADR 0140)."""

    state: str
    nonce: str
    pkce_verifier: str
    source_id: str
    return_page: str | None = None
    #: The session that starts a test login.
    link_session: str | None = None

    def values(self) -> dict[str, str | None]:
        return {
            "state": self.state,
            "nonce": self.nonce,
            "pkce_verifier": self.pkce_verifier,
            "source_id": self.source_id,
            "return_page": self.return_page,
            "link_session": self.link_session,
        }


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

    async def audit_rows(self, where: AuditFilter, limit: int) -> list[AuditRow]:
        """The newest ``limit`` rows of ``audit_records`` that ``where``
        selects, in the order of the chain."""
        records = _tables().audit_records
        query = (
            select(records)
            .where(*_filtered(records, where))
            .order_by(records.c.seq.desc())
            .limit(limit)
        )
        async with self._transaction() as connection:
            found = (await connection.execute(query)).all()
        return [stored_row(row._mapping) for row in reversed(found)]

    async def audit_head(self) -> int:
        """The sequence number of the newest row of ``audit_records``."""
        t = _tables()
        async with self._transaction() as connection:
            head = await connection.execute(select(t.install.c.audit_seq))
        return int(head.scalar_one())

    async def audit_batch(
        self, where: AuditFilter, after: int, through: int, limit: int
    ) -> list[AuditRow]:
        """The first ``limit`` rows that ``where`` selects with a sequence
        number above ``after`` and at most ``through``, in the order of the
        chain, in one short read."""
        records = _tables().audit_records
        query = (
            select(records)
            .where(
                *_filtered(records, where),
                records.c.seq > after,
                records.c.seq <= through,
            )
            .order_by(records.c.seq)
            .limit(limit)
        )
        async with self._transaction() as connection:
            found = (await connection.execute(query)).all()
        return [stored_row(row._mapping) for row in found]

    async def sweep_audit(self, before: datetime) -> list[AuditRow]:
        """Delete each row of ``audit_records`` up to the newest row older
        than ``before``, and add the ``audit_swept`` row that holds the hash
        of the last deleted row (ADR 0145). **The one delete of the table.**

        A sweep with no row to delete writes nothing. The lock on the
        ``install`` row keeps each writer out until the sweep row commits.
        """
        t = _tables()
        records = t.audit_records
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            last = (
                await connection.execute(
                    select(records.c.seq, records.c.hash)
                    .where(records.c.time < before)
                    .order_by(records.c.seq.desc())
                    .limit(1)
                )
            ).one_or_none()
            if last is None:
                return []
            deleted = await connection.execute(
                delete(t.audit_records).where(records.c.seq <= last.seq)
            )
            swept = AuditEntry(
                event="audit_swept",
                outcome="allowed",
                actor=SERVICE,
                detail={
                    "deleted": deleted.rowcount,
                    "last_seq": last.seq,
                    "last_hash": last.hash,
                },
            )
            return [await append(connection, swept)]

    async def check_audit(
        self, actor: Actor, by: CheckStart
    ) -> tuple[int | None, list[AuditRow]]:
        """Check the full chain of ``audit_records`` (ADR 0145), and give the
        first row that breaks it, or ``None``, with the audit rows written.

        The check reads the chain in short reads that hold no lock
        (:func:`_first_break`), so a write does not wait for it. Only the
        sweep deletes a row, and each new row goes past the head that the
        reads end at, so the reads are exact unless a sweep ran during them.
        Where the reads find a break and an ``audit_swept`` row lies past
        their head, the check reads the chain again under the lock on the
        ``install`` row.

        The ``install`` row keeps the break, which the banner of each
        administration page reads (:meth:`audit_break`). A check of the
        sweep only sets it; a check from the Audit page also clears it, but
        only where it still holds the break of the first read. A
        break that differs from the stored one writes an
        ``audit_chain_broken`` row and a security log line; a break that
        stays writes neither.
        """
        first = await _first_break(self._transaction)
        broken = first.broken
        if broken is None and by == "sweep":
            return None, []
        t = _tables()
        async with self._transaction(writes=True) as connection:
            stored = await connection.scalar(
                select(t.install.c.audit_break_seq)
                .where(t.install.c.id == 1)
                .with_for_update()
            )
            if broken is not None:
                swept = await connection.scalar(
                    select(t.audit_records.c.seq)
                    .where(
                        t.audit_records.c.event == "audit_swept",
                        t.audit_records.c.seq > first.head,
                    )
                    .limit(1)
                )
                if swept is not None:
                    again = await _first_break(lambda: nullcontext(connection))
                    broken = again.broken
            if broken is None and by == "page" and stored != first.stored:
                return stored, []
            if broken is not None or by == "page":
                await connection.execute(
                    update(t.install)
                    .where(t.install.c.id == 1)
                    .values(audit_break_seq=broken)
                )
            if broken is None or broken == stored:
                return broken, []
            row = await append(
                connection,
                AuditEntry(
                    event="audit_chain_broken",
                    outcome="refused",
                    actor=actor,
                    detail={"seq": broken, "by": by},
                ),
            )
        logger.error(
            "the audit chain breaks at record %d: a row of audit_records changed"
            " or went missing outside the writer and the retention sweep",
            broken,
        )
        return broken, [row]

    async def audit_break(self) -> int | None:
        """The first row that the last chain check found broken, or ``None``."""
        t = _tables()
        async with self._transaction() as connection:
            return await connection.scalar(select(t.install.c.audit_break_seq))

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
        """Whether an account of a role of
        :data:`~katra.authorization.GUARDED_ROLES` can log in on the host
        ``rp_id`` (:func:`can_log_in`)."""
        async with self._transaction() as connection:
            return await _administrators(connection, rp_id) > 0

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
                        actor=SERVICE,
                        detail={"recovery_number": recovery_number},
                    ),
                )
            ]

    @overload
    async def add_login_record(
        self,
        purpose: LoginPurpose,
        *,
        challenge: bytes | None = None,
        name: str | None = None,
        user_handle: bytes | None = None,
        invitation_digest: None = None,
        link_code_digest: None = None,
        oidc: OidcStart | None = None,
    ) -> str: ...

    @overload
    async def add_login_record(
        self,
        purpose: LoginPurpose,
        *,
        challenge: bytes | None = None,
        name: str | None = None,
        user_handle: bytes | None = None,
        invitation_digest: str | None = None,
        link_code_digest: str | None = None,
        oidc: OidcStart | None = None,
    ) -> str | None: ...

    async def add_login_record(
        self,
        purpose: LoginPurpose,
        *,
        challenge: bytes | None = None,
        name: str | None = None,
        user_handle: bytes | None = None,
        invitation_digest: str | None = None,
        link_code_digest: str | None = None,
        oidc: OidcStart | None = None,
    ) -> str | None:
        """Keep a new login record, and return its ID for the cookie. An
        ``invitation`` record names the digest of its Invitation, and a
        ``link_code`` record the digest of its Link Code. An OIDC login keeps
        its protocol values (ADR 0140). ``None`` when the named Invitation or
        Link Code is gone: a revoke, an accept or an expiry sweep can commit
        after the caller reads it and before the insert.

        The delete of the expired records commits before the insert. The
        insert takes a share lock on the Invitation that it names, and a
        revoke or an accept deletes that Invitation under the ``install`` row
        (:func:`lock_install`), with each record that names it. With the
        delete and the insert in one transaction, the two writers can wait
        on each other in a cycle on PostgreSQL."""
        t = _tables()
        token = new_token()
        async with self._transaction(writes=True) as connection:
            await connection.execute(
                delete(t.login_records).where(
                    t.login_records.c.expires_at < datetime.now(UTC)
                )
            )
        try:
            async with self._transaction(writes=True) as connection:
                await connection.execute(
                    insert(t.login_records).values(
                        id_sha256=digest(token),
                        purpose=purpose,
                        challenge=challenge,
                        name=name,
                        user_handle=user_handle,
                        invitation_digest=invitation_digest,
                        link_code_digest=link_code_digest,
                        expires_at=datetime.now(UTC) + LOGIN_RECORD_LIFE,
                        **({} if oidc is None else oidc.values()),
                    )
                )
        except IntegrityError:
            # Only the foreign key of a named Invitation or Link Code can
            # fail here, when a revoke deletes it after the read.
            if invitation_digest is None and link_code_digest is None:
                raise
            return None
        return token

    async def take_login_record(
        self, token: str, purpose: LoginPurpose | Collection[LoginPurpose]
    ) -> LoginRecord | None:
        """The login record of ``token`` for ``purpose``, or for one of the
        purposes of a collection, deleted in the same transaction, so its
        challenge is accepted once. ``None`` for an unknown, expired or other
        record. Only the delete that removes the row returns it, so of two
        takes at once, one gets the record."""
        t = _tables()
        key = t.login_records.c.id_sha256 == digest(token)
        async with self._transaction(writes=True) as connection:
            row = (
                await connection.execute(
                    delete(t.login_records).where(key).returning(*t.login_records.c)
                )
            ).one_or_none()
        if row is None:
            return None
        purposes = {purpose} if isinstance(purpose, str) else set(purpose)
        if row.purpose not in purposes or row.expires_at <= datetime.now(UTC):
            return None
        return LoginRecord(
            purpose=row.purpose,
            challenge=row.challenge,
            name=row.name,
            user_handle=row.user_handle,
            invitation_digest=row.invitation_digest,
            link_code_digest=row.link_code_digest,
            state=row.state,
            nonce=row.nonce,
            pkce_verifier=row.pkce_verifier,
            source_id=row.source_id,
            link_session=row.link_session,
            return_page=row.return_page,
            started_at=row.expires_at - LOGIN_RECORD_LIFE,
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
        async with self._transaction(writes=True) as connection:
            held = await connection.scalar(
                select(t.install.c.setup_code_sha256).with_for_update()
            )
            if held != code_sha256:
                return None
            recovery = bool(
                await connection.scalar(select(t.install.c.setup_by_recovery))
            )
            account, principal_id, passkey_id = await _insert_person(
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
                    setup_code_sha256=None, setup_by_recovery=False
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
        (:func:`lock_install`), and then reads the passkey again. The store
        refuses a disabled account with ``account-disabled``, as the session
        reader names it (:func:`_end_cause`). It refuses with ``no-way-in`` a
        passkey that cannot log in now (:func:`_passkey_logs_in`) or that is
        gone at the write. It refuses with ``sign-count`` a new count that
        :func:`_sign_count_refused` refuses against the stored count. A
        refusal writes nothing. ``ends`` is the digest of the caller's
        earlier session, which this login ends: each login makes a new
        session ID.
        """
        t = _tables()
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
                rows += await _end_sessions(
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
            token, more = await _new_session(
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
        refuses a Principal that already holds :data:`MAX_PASSKEYS`.
        The count and the insert share one transaction, under a lock of the
        Principal's row. It locks the ``install`` row before the Principal's
        row, as a login does (:func:`lock_install`)."""
        t = _tables()
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                on_passkey_source = await connection.scalar(
                    select(
                        exists().where(
                            t.principals.c.id == principal_id,
                            t.principals.c.id.in_(_passkey_principals()),
                        )
                    )
                )
                if not on_passkey_source:
                    return "not-passkey-principal"
                return await _add_passkey(connection, principal_id, passkey, actor)
        except _PasskeyLimit:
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
        (:func:`can_log_in`). Each removal runs under the guard of an
        administrator who can log in (ADR 0143).
        """
        t = _tables()
        which = (t.passkeys.c.id == passkey_id) & t.passkeys.c.principal_id.in_(
            select(t.principals.c.id).where(t.principals.c.owner_id == owner_id)
        )
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                rows = await _remove_passkeys(connection, which, actor)
                if not rows:
                    return "no-passkey"
                if keep_a_way_in and not await connection.scalar(
                    select(can_log_in(rp_id)).where(t.accounts.c.owner_id == owner_id)
                ):
                    raise _NoWayIn
                await _keep_an_administrator(connection, rp_id)
                return rows
        except _NoWayIn:
            return "last-way-in"
        except NoAdministrator:
            return "no-administrator"

    async def rename_passkey(
        self, owner_id: str, passkey_id: str, name: str, actor: Actor
    ) -> list[AuditRow] | None:
        """Give the passkey ``passkey_id`` of the account ``owner_id`` the
        name ``name``, with its Audit Record, or ``None`` where the account
        holds no such passkey."""
        t = _tables()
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
        t = _tables()
        async with self._transaction() as connection:
            sub = await connection.scalar(
                select(t.principals.c.sub).where(
                    t.principals.c.id == principal_id,
                    t.principals.c.id.in_(_passkey_principals()),
                )
            )
            if sub is None:
                return None
            return _user_handle(str(sub)), await _credential_ids(
                connection, t.passkeys.c.principal_id == principal_id
            )

    async def passkey_credentials(self, owner_id: str) -> list[bytes]:
        """The credential ID of each passkey of the account ``owner_id``,
        which a confirm of a recent login allows (ADR 0139)."""
        t = _tables()
        async with self._transaction() as connection:
            return await _credential_ids(
                connection,
                t.passkeys.c.principal_id.in_(
                    select(t.principals.c.id).where(t.principals.c.owner_id == owner_id)
                ),
            )

    async def session(
        self,
        id_sha256: str,
        timeouts: SessionTimeouts,
        *,
        rp_id: str,
        touch: bool = True,
    ) -> tuple[SessionView | None, list[AuditRow]]:
        """The live Session of ``id_sha256``, with its Account as it is now
        and the settings revision, or ``None``, and the audit rows that the
        read wrote.

        A session that :func:`_end_cause` ends, ends here, with an Audit
        Record.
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
        query = _sessions(
            rp_id,
            revision,
            t.principals.c.source_id,
            _is_passkey_source().label("on_passkey_source"),
            t.identity_sources.c.mfa_rule,
        ).where(key)
        async with self._transaction(writes=True) as connection:
            row = (await connection.execute(query)).one_or_none()
            if row is None:
                return None, []
            account = _account(row)
            cause = _end_cause(row, account, timeouts, now)
            if cause is not None:
                # The read took no row lock, so the ``install`` row comes
                # before the session row, as in a disable.
                await lock_install(connection)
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
            recent_login_at=recent_login_at(
                row.login_at, row.auth_time, oidc=not row.on_passkey_source
            ),
            last_used_at=now if touch else row.last_used_at,
            settings_revision=row.settings_revision,
            on_passkey_source=bool(row.on_passkey_source),
            source_id=row.source_id,
            mfa_met=bool(row.on_passkey_source)
            or mfa_met(
                None if row.mfa_rule is None else MfaRule.from_json(row.mfa_rule),
                json.loads(row.amr) if row.amr else (),
                row.acr,
            ),
        )
        return view, []

    async def sessions_of(
        self, owner_id: str, timeouts: SessionTimeouts, *, rp_id: str
    ) -> tuple[list[SessionRow], list[AuditRow]]:
        """Each live Session of the account ``owner_id``, newest login first,
        and the audit rows of the sessions that the read ended: a session
        that :meth:`session` would end ends here too."""
        t = _tables()
        now = datetime.now(UTC)
        query = (
            _sessions(rp_id)
            .where(t.sessions.c.owner_id == owner_id)
            .order_by(t.sessions.c.login_at.desc(), t.sessions.c.id_sha256)
        )
        live, ended = [], []
        async with self._transaction(writes=True) as connection:
            for row in (await connection.execute(query)).all():
                account = _account(row)
                cause = _end_cause(row, account, timeouts, now)
                if cause is None:
                    live.append(
                        SessionRow(
                            id_sha256=row.id_sha256,
                            browser_label=row.browser_label,
                            login_at=row.login_at,
                            last_used_at=row.last_used_at,
                        )
                    )
                    continue
                # The read took no row lock, so the ``install`` row comes
                # before the session row, as in :meth:`session`.
                await lock_install(connection)
                ended += await _end_sessions(
                    connection,
                    t.sessions.c.id_sha256 == row.id_sha256,
                    account.actor(None, None),
                    cause,
                )
        return live, ended

    async def end_sessions_of(
        self,
        owner_id: str | None,
        *,
        keep: str,
        cause: SessionEnd,
        actor: Actor,
        session_id: str | None = None,
    ) -> list[AuditRow]:
        """End the sessions of the account ``owner_id``, or of the install
        where it is ``None``, except the session ``keep``: the caller's own.
        A ``session_id`` ends only that session of the account (ADR 0139)."""
        t = _tables()
        which = t.sessions.c.id_sha256 != keep
        if owner_id is not None:
            which &= t.sessions.c.owner_id == owner_id
        if session_id is not None:
            which &= t.sessions.c.id_sha256 == session_id
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            return await _end_sessions(connection, which, actor, cause)

    async def end_session(self, id_sha256: str, actor: Actor) -> list[AuditRow]:
        """End the Session of ``id_sha256`` at its logout. It locks the
        ``install`` row before the session row, as a disable does
        (:func:`lock_install`)."""
        t = _tables()
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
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
        query = _principal_credentials().where(
            t.identity_sources.c.issuer == issuer, t.principals.c.sub == sub
        )
        async with self._transaction() as connection:
            row = (await connection.execute(query)).one_or_none()
        if row is None:
            return None
        return Credential(kind="principal", id=row.credential_id, account=_account(row))

    async def api_sources(self) -> list[ApiSource]:
        """Each OIDC source that has an API audience (ADR 0146), on or off, so
        that the refusal of a valid token of a source that is off names the
        cause."""
        t = _tables()
        source = t.identity_sources.c
        async with self._transaction() as connection:
            rows = (
                await connection.execute(
                    select(
                        source.issuer,
                        source.api_audience,
                        source.jwks_url,
                        source.enabled,
                    ).where(
                        source.kind == "oidc",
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
                    enabled=bool(row.enabled),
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

    async def account_detail(self, owner_id: str) -> AccountDetail | None:
        """The account ``owner_id`` as its page shows it, or ``None``."""
        t = _tables()
        async with self._transaction() as connection:
            row = (
                await connection.execute(
                    select(t.accounts).where(t.accounts.c.owner_id == owner_id)
                )
            ).one_or_none()
            if row is None:
                return None
            found = (
                await connection.execute(
                    select(t.principals, t.identity_sources.c.name.label("source"))
                    .select_from(
                        t.principals.join(
                            t.identity_sources,
                            t.identity_sources.c.id == t.principals.c.source_id,
                        )
                    )
                    .where(t.principals.c.owner_id == owner_id)
                    .order_by(t.principals.c.linked_at, t.principals.c.id)
                )
            ).all()
            views = []
            for principal in found:
                views.append(
                    PrincipalView(
                        source_name=principal.source,
                        link_method=principal.link_method,
                        linked_at=principal.linked_at,
                        last_login_at=principal.last_login_at,
                        passkeys=await _passkeys_of(connection, principal.id),
                    )
                )
            count = await connection.scalar(
                select(func.count())
                .select_from(t.sessions)
                .where(t.sessions.c.owner_id == owner_id)
            )
            code = t.link_codes.c
            open_codes = await connection.execute(
                select(code.digest, code.created_at, code.expires_at)
                .where(code.owner_id == owner_id, _link_code_open(datetime.now(UTC)))
                .order_by(code.created_at, code.digest)
            )
            codes = tuple(LinkCodeView(**held._mapping) for held in open_codes)
            takes_link_code = await connection.scalar(
                select(_link_code_serves(owner_id))
            )
            jobs = await job_count(connection, owner_id)
        return AccountDetail(
            account=_account(row),
            created_at=row.created_at,
            principals=tuple(views),
            sessions=count or 0,
            link_codes=codes,
            takes_link_code=bool(takes_link_code),
            jobs=jobs,
        )

    async def limits(self, owner_id: str) -> LimitOverride:
        """The Limit Override of the account ``owner_id``. An ID that names no
        account has none."""
        t = _tables()
        async with self._transaction() as connection:
            row = (
                await connection.execute(
                    select(*_override_columns()).where(
                        t.accounts.c.owner_id == owner_id
                    )
                )
            ).one_or_none()
        return NO_OVERRIDE if row is None else limit_override(row)

    async def set_limits(
        self, owner_id: str, limits: LimitOverride, *, actor: Actor
    ) -> list[AuditRow] | AccountRefusal:
        """Replace the Limit Override of the account ``owner_id``, and write
        an Audit Record with the replaced values and the new values. The next
        admission of the account's work reads it. It locks the ``install``
        row before the account row, as a disable does (:func:`lock_install`)."""
        t = _tables()
        which = t.accounts.c.owner_id == owner_id
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            row = (
                await connection.execute(select(*_override_columns()).where(which))
            ).one_or_none()
            if row is None:
                return "no-account"
            held = limit_override(row)
            if held == limits:
                return []
            await connection.execute(
                update(t.accounts).where(which).values(limits.model_dump())
            )
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="limits_changed",
                        outcome="allowed",
                        actor=actor,
                        target_kind="account",
                        target_id=owner_id,
                        detail={"from": held.model_dump(), "to": limits.model_dump()},
                    ),
                )
            ]

    async def change_role(
        self, owner_id: str, role: Role, *, actor: Actor, rp_id: str
    ) -> list[AuditRow] | AccountRefusal:
        """Give the account ``owner_id`` the role ``role``, under the guard of
        an administrator who can log in (ADR 0143). A Machine Account keeps
        the ``member`` role (ADR 0146). Each request reads the account again,
        so the change applies at the next request."""
        t = _tables()
        which = t.accounts.c.owner_id == owner_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                row = (
                    await connection.execute(select(t.accounts).where(which))
                ).one_or_none()
                if row is None:
                    return "no-account"
                if not _account(row).web_login:
                    return "machine-account"
                if row.role == role:
                    return []
                await connection.execute(
                    update(t.accounts).where(which).values(role=role)
                )
                await _keep_an_administrator(connection, rp_id)
                return [
                    await append(
                        connection,
                        AuditEntry(
                            event="role_changed",
                            outcome="allowed",
                            actor=actor,
                            target_kind="account",
                            target_id=owner_id,
                            detail={"from": row.role, "to": role},
                        ),
                    )
                ]
        except NoAdministrator:
            return "no-administrator"

    async def set_enabled(
        self, owner_id: str, enabled: bool, *, actor: Actor, rp_id: str
    ) -> list[AuditRow] | AccountRefusal:
        """Disable or re-enable the account ``owner_id`` (ADR 0143).

        A disable deletes each session of the account, under the guard of an
        administrator who can log in. The web app then fails each queued job
        of the account; the store touches no job. A re-enable restores the
        logins only.
        """
        t = _tables()
        which = t.accounts.c.owner_id == owner_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                row = (
                    await connection.execute(select(t.accounts).where(which))
                ).one_or_none()
                if row is None:
                    return "no-account"
                if (row.disabled_at is None) == enabled:
                    return []
                await connection.execute(
                    update(t.accounts)
                    .where(which)
                    .values(disabled_at=None if enabled else datetime.now(UTC))
                )
                ended: list[AuditRow] = []
                if not enabled:
                    ended = await _end_sessions(
                        connection,
                        t.sessions.c.owner_id == owner_id,
                        actor,
                        "account-disabled",
                    )
                    # A Link Code of a disabled account is deleted (ADR 0144).
                    await connection.execute(
                        delete(t.link_codes).where(t.link_codes.c.owner_id == owner_id)
                    )
                    await _keep_an_administrator(connection, rp_id)
                change = await append(
                    connection,
                    AuditEntry(
                        event="account_enabled" if enabled else "account_disabled",
                        outcome="allowed",
                        actor=actor,
                        target_kind="account",
                        target_id=owner_id,
                        detail={} if enabled else {"sessions_ended": len(ended)},
                    ),
                )
                return [*ended, change]
        except NoAdministrator:
            return "no-administrator"

    async def invite(
        self,
        role: Role,
        note: str | None,
        actor: Actor,
        source_id: str | None,
    ) -> tuple[IssuedInvitation, list[AuditRow]] | InvitationTargetRefusal:
        """Make an Invitation of ``role`` on the source ``source_id`` (ADR
        0137): the passkey source, or an OIDC source for people with no group
        mapping. With no ``source_id``, the source is the OIDC source for
        people that is on where one is, and the passkey source otherwise
        (:func:`_invitation_target`).

        The code is 256 random bits, and the store keeps only its digest. The
        Invitation expires after :data:`INVITATION_LIFE`.
        """
        t = _tables()
        now = datetime.now(UTC)
        code = new_token()
        view = InvitationView(
            digest=digest(code),
            role=role,
            note=note,
            created_at=now,
            expires_at=now + INVITATION_LIFE,
        )
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            target = await _invitation_target(connection, source_id, role)
            if not isinstance(target, SourceRow):
                return target
            await connection.execute(
                delete(t.invitations).where(~_invitation_open(now))
            )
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
        """Each Invitation that has not expired, oldest first."""
        t = _tables()
        held = t.invitations.c
        async with self._transaction() as connection:
            found = await connection.execute(
                select(
                    held.digest, held.role, held.note, held.created_at, held.expires_at
                )
                .where(_invitation_open(datetime.now(UTC)))
                .order_by(held.created_at, held.digest)
            )
            return [InvitationView(**row._mapping) for row in found]

    async def open_invitation(self, code: str) -> str | None:
        """The digest of the Invitation of ``code``, where it has not expired
        and a passkey may accept it (:func:`_passkey_accepts`), or ``None``."""
        t = _tables()
        async with self._transaction() as connection:
            held = (
                await connection.execute(
                    select(t.invitations).where(
                        t.invitations.c.digest == digest(code),
                        _invitation_open(datetime.now(UTC)),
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
        t = _tables()
        which = t.invitations.c.digest == invitation_digest
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            role = await connection.scalar(select(t.invitations.c.role).where(which))
            if role is None:
                return None
            await connection.execute(delete(t.invitations).where(which))
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="invitation_revoked",
                        outcome="allowed",
                        actor=actor,
                        detail={"role": role},
                    ),
                )
            ]

    async def make_link_code(
        self, owner_id: str, actor: Actor
    ) -> tuple[IssuedLinkCode, list[AuditRow]] | AccountRefusal:
        """Make a Link Code for the person account ``owner_id`` (ADR 0144).

        The code is 256 random bits, and the store keeps only its digest. It
        expires after :data:`LINK_CODE_LIFE`. A code registers a passkey on
        the account's passkey Principal, or binds the OIDC identity of a
        Machine Account (:func:`_link_code_serves`), so a person of another
        source gets no code. A disabled account deletes its codes, so it gets
        none either.
        """
        t = _tables()
        now = datetime.now(UTC)
        code = new_token()
        view = LinkCodeView(
            digest=digest(code), created_at=now, expires_at=now + LINK_CODE_LIFE
        )
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            row = (
                await connection.execute(
                    select(t.accounts)
                    .where(t.accounts.c.owner_id == owner_id)
                    .with_for_update()
                )
            ).one_or_none()
            if row is None:
                return "no-account"
            if not await connection.scalar(select(_link_code_serves(owner_id))):
                return "no-passkey-account"
            if row.disabled_at is not None:
                return "account-disabled"
            await connection.execute(delete(t.link_codes).where(~_link_code_open(now)))
            await connection.execute(
                insert(t.link_codes).values(
                    digest=view.digest,
                    owner_id=owner_id,
                    expires_at=view.expires_at,
                    created_by=actor.owner_id,
                    created_at=now,
                )
            )
            made = await append(
                connection,
                AuditEntry(
                    event="link_code_created",
                    outcome="allowed",
                    actor=actor,
                    target_kind="account",
                    target_id=owner_id,
                    detail={"expires_at": view.expires_at.isoformat()},
                ),
            )
        machine = not _account(row).web_login
        return IssuedLinkCode(code=code, view=view, machine=machine), [made]

    async def revoke_link_code(
        self, owner_id: str, code_digest: str, actor: Actor
    ) -> list[AuditRow] | None:
        """Delete the Link Code ``code_digest`` of ``owner_id``, with its Audit
        Record, or ``None`` where the account holds no such code. The delete
        also removes each registration that uses it."""
        t = _tables()
        which = (t.link_codes.c.digest == code_digest) & (
            t.link_codes.c.owner_id == owner_id
        )
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            gone = await connection.execute(delete(t.link_codes).where(which))
            if gone.rowcount != 1:
                return None
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="link_code_revoked",
                        outcome="allowed",
                        actor=actor,
                        target_kind="account",
                        target_id=owner_id,
                    ),
                )
            ]

    async def open_link_code(self, code: str) -> LinkStart | None:
        """What the page of the Link Code ``code`` shows, where the code has
        not expired and its account has a passkey Principal, or ``None``."""
        t = _tables()
        async with self._transaction() as connection:
            row = (
                await connection.execute(
                    select(t.link_codes.c.digest, t.accounts.c.name, t.principals)
                    .select_from(
                        t.link_codes.join(
                            t.accounts,
                            t.accounts.c.owner_id == t.link_codes.c.owner_id,
                        ).join(
                            t.principals,
                            t.principals.c.owner_id == t.accounts.c.owner_id,
                        )
                    )
                    .where(
                        t.link_codes.c.digest == digest(code),
                        _link_code_open(datetime.now(UTC)),
                        t.principals.c.id.in_(_passkey_principals()),
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            return LinkStart(
                digest=row.digest,
                credential_ids=tuple(
                    await _credential_ids(
                        connection, t.passkeys.c.principal_id == row.id
                    )
                ),
                account_name=row.name,
                user_handle=_user_handle(row.sub),
                passkeys=await _passkeys_of(connection, row.id),
            )

    async def use_link_code(
        self,
        code_digest: str,
        *,
        passkey: NewPasskey,
        remove: Collection[str],
        actor: Actor,
        label: str,
        rp_id: str,
        ends: str | None,
    ) -> tuple[str, list[AuditRow]] | LinkCodeRefusal:
        """Register ``passkey`` on the passkey Principal of a Link Code's
        account, remove each passkey of ``remove`` that the Principal holds,
        delete the code and make a Session, in one transaction (ADRs 0144,
        0151).

        The bound of :data:`MAX_PASSKEYS` counts the passkeys left after the
        removal. ``ends`` is the digest of the caller's earlier session, which
        this login ends.
        """
        t = _tables()
        which = t.link_codes.c.digest == code_digest
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                row = (
                    await connection.execute(
                        select(t.accounts, t.principals.c.id.label("principal_id"))
                        .select_from(
                            t.link_codes.join(
                                t.accounts,
                                t.accounts.c.owner_id == t.link_codes.c.owner_id,
                            ).join(
                                t.principals,
                                t.principals.c.owner_id == t.accounts.c.owner_id,
                            )
                        )
                        .where(
                            which,
                            _link_code_open(datetime.now(UTC)),
                            t.principals.c.id.in_(_passkey_principals()),
                        )
                        .with_for_update()
                    )
                ).one_or_none()
                if row is None:
                    return "no-link-code"
                held = await connection.scalar(
                    select(
                        exists().where(
                            t.passkeys.c.credential_id == passkey.credential_id
                        )
                    )
                )
                if held:
                    return "has-account"
                account = _account(row)
                who = account.actor(actor.client_address, actor.request_id)
                await connection.execute(delete(t.link_codes).where(which))
                rows = [
                    await append(
                        connection,
                        AuditEntry(
                            event="link_code_used",
                            outcome="allowed",
                            actor=who,
                            target_kind="account",
                            target_id=account.owner_id,
                        ),
                    )
                ]
                rows += await _remove_passkeys(
                    connection,
                    (t.passkeys.c.principal_id == row.principal_id)
                    & t.passkeys.c.id.in_(list(remove)),
                    who,
                )
                passkey_id, added = await _add_passkey(
                    connection, row.principal_id, passkey, who
                )
                rows += added
                if not await _logs_in(connection, row.principal_id, rp_id):
                    raise _NoWayIn
                await connection.execute(
                    update(t.principals)
                    .where(t.principals.c.id == row.principal_id)
                    .values(last_login_at=datetime.now(UTC))
                )
                if ends is not None:
                    rows += await _end_sessions(
                        connection, t.sessions.c.id_sha256 == ends, who, "new-login"
                    )
                token, more = await _new_session(
                    connection, account, row.principal_id, passkey_id, label, who
                )
        except _PasskeyLimit:
            return "passkey-limit"
        except _NoWayIn:
            return "no-way-in"
        return token, rows + more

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
        t = _tables()
        now = datetime.now(UTC)
        which = t.invitations.c.digest == invitation_digest
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            invitation = (
                await connection.execute(
                    select(t.invitations)
                    .where(which, _invitation_open(now))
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
            account, principal_id, passkey_id = await _insert_person(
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
            token, more = await _new_session(
                connection, account, principal_id, passkey_id, label, who
            )
        return token, [made, *more]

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
            await lock_install(connection)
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
        :data:`~katra.account_model.MAX_API_KEYS`. It locks the ``install``
        row before the account row, as a disable does (:func:`lock_install`).
        """
        t = _tables()
        now = datetime.now(UTC)
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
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
            await lock_install(connection)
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
        ``None`` where the key or the Principal is gone, the key expired or
        the Principal's source is off (:func:`_principal_credentials`). An
        event stream reads it before each batch."""
        t = _tables()
        async with self._transaction() as connection:
            if credential.kind == "api_key":
                check = await _key_check(connection, t.api_keys.c.id == credential.id)
                return None if check.expired else check.credential
            row = (
                await connection.execute(
                    _principal_credentials().where(t.principals.c.id == credential.id)
                )
            ).one_or_none()
        return None if row is None else replace(credential, account=_account(row))

    async def use_credential(
        self, credential: Credential, actor: Actor
    ) -> list[AuditRow]:
        """Store the time of this use of ``credential``. The first use writes
        an Audit Record; each later use writes nothing (ADR 0146).

        One ``UPDATE`` that matches only a row with no last use decides the
        first use, so two first uses at once write one record. A first use
        locks the ``install`` row before that ``UPDATE``; a later use takes
        no ``install`` lock (:func:`lock_install`).
        """
        t = _tables()
        table_name, column_name = _LAST_USE[credential.kind]
        table = getattr(t, table_name)
        which = table.c.id == credential.id
        last = table.c[column_name]
        now = {column_name: datetime.now(UTC)}
        async with self._transaction(writes=True) as connection:
            if await connection.scalar(select(last).where(which)) is not None:
                await connection.execute(update(table).where(which).values(now))
                return []
            await lock_install(connection)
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

    async def secret_key_id(self) -> str | None:
        """The ID of the secret key that the store holds (ADR 0153)."""
        t = _tables()
        async with self._transaction() as connection:
            held = await connection.scalar(select(t.install.c.secret_key_id))
        return None if held is None else str(held)

    async def identity_sources(self) -> list[SourceRow]:
        """Each Identity Source of the install: the passkey source first,
        then each OIDC source by name."""
        async with self._transaction() as connection:
            return await _source_rows(connection)

    async def identity_source(self, source_id: str) -> SourceRow | None:
        """The Identity Source ``source_id``, or ``None``."""
        t = _tables()
        async with self._transaction() as connection:
            found = await _source_rows(connection, t.identity_sources.c.id == source_id)
        return found[0] if found else None

    async def test_claims(self, session_id: str) -> tuple[str, LoginClaims] | None:
        """The source and the claims of the last test login of the session
        ``session_id``, or ``None`` (ADR 0137)."""
        t = _tables()
        async with self._transaction() as connection:
            held = await connection.scalar(
                select(t.sessions.c.test_login_claims).where(
                    t.sessions.c.id_sha256 == session_id
                )
            )
        if held is None:
            return None
        found = json.loads(held)
        return found["source_id"], LoginClaims(
            groups=tuple(found["groups"]),
            amr=tuple(found["amr"]),
            acr=found["acr"],
        )

    async def confirm_source(
        self, source: SourceRow, session_id: str, claims: LoginClaims, actor: Actor
    ) -> list[AuditRow] | SourceTestRefusal:
        """Record a test login through ``source``, the row that the test
        login checked: confirm the source where it waits, and keep ``claims``
        in the session ``session_id`` only, never in the source row (ADRs
        0137, 0154). It makes no account. The store refuses a test login of
        a source row that changed after the read (:func:`_source_changed`), so
        it confirms only the client that the test login used."""
        t = _tables()
        source_id = source.id
        which = t.identity_sources.c.id == source_id
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            if await _source_changed(connection, source):
                return "source-changed"
            confirmed = await connection.execute(
                update(t.identity_sources)
                .where(which, t.identity_sources.c.confirmed_at.is_(None))
                .values(confirmed_at=datetime.now(UTC))
            )
            await connection.execute(
                update(t.sessions)
                .where(t.sessions.c.id_sha256 == session_id)
                .values(
                    test_login_claims=json.dumps(
                        {
                            "source_id": source_id,
                            "groups": list(claims.groups),
                            "amr": list(claims.amr),
                            "acr": claims.acr,
                        }
                    )
                )
            )
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="identity_source_tested",
                        outcome="allowed",
                        actor=actor,
                        detail={
                            "source_id": source_id,
                            "confirmed": confirmed.rowcount == 1,
                        },
                    ),
                )
            ]

    async def oidc_holder(
        self, source_id: str, sub: str, rp_id: str
    ) -> OidcHolder | None:
        """The Principal of ``sub`` on the OIDC source ``source_id``, with its
        Account and whether it logs in (:func:`way_in`), or ``None``."""
        t = _tables()
        query = (
            select(
                t.principals.c.id.label("principal_id"),
                way_in(rp_id).label("logs_in"),
                *t.accounts.c,
            )
            .select_from(
                t.principals.join(
                    t.accounts, t.accounts.c.owner_id == t.principals.c.owner_id
                ).join(
                    t.identity_sources,
                    t.identity_sources.c.id == t.principals.c.source_id,
                )
            )
            .where(t.principals.c.source_id == source_id, t.principals.c.sub == sub)
        )
        async with self._transaction() as connection:
            row = (await connection.execute(query)).one_or_none()
        if row is None:
            return None
        return OidcHolder(
            principal_id=row.principal_id,
            account=_account(row),
            logs_in=bool(row.logs_in),
        )

    async def log_in_oidc(
        self,
        holder: OidcHolder,
        login: OidcLogin,
        *,
        source: SourceRow,
        mapped_role: Role | None,
        actor: Actor,
        label: str,
        ends: str | None,
        rp_id: str,
    ) -> tuple[str, list[AuditRow]] | OidcLoginWriteRefusal:
        """Record an OIDC login of ``holder`` through ``source``, the row
        that the login checked, and make its Session, in one transaction.

        The store refuses a login whose source row changed after the read
        (:func:`_source_changed`), and a Principal that cannot log in now
        (:func:`way_in`). ``mapped_role`` is the role that the group mapping of
        ``source`` gives: the login sets the role and binds the account to
        ``source`` (ADR 0137). The directory decides the role, so the guard
        of ADR 0143 does not run: a change that leaves no ``administrator``
        who can log in is marked for an alert, with a ``WARNING`` line.
        ``ends`` is the digest of the caller's earlier session."""
        t = _tables()
        now = datetime.now(UTC)
        account = holder.account
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            if await _source_changed(connection, source):
                return "source-changed"
            disabled_at = await connection.scalar(
                select(t.accounts.c.disabled_at).where(
                    t.accounts.c.owner_id == account.owner_id
                )
            )
            if disabled_at is not None:
                return "account-disabled"
            if not await _logs_in(connection, holder.principal_id, rp_id):
                return "no-way-in"
            rows: list[AuditRow] = []
            if mapped_role is not None:
                await connection.execute(
                    update(t.accounts)
                    .where(t.accounts.c.owner_id == account.owner_id)
                    .values(role=mapped_role, bound_source_id=source.id)
                )
                if mapped_role != account.role:
                    detail = {
                        "from": account.role,
                        "to": mapped_role,
                        "by": "group-mapping",
                    }
                    if await _administrators(connection, rp_id) == 0:
                        detail["alert"] = "last-administrator"
                        logger.warning(
                            "alert: a group mapping took the administrator role"
                            " of account %s, and no administrator can log in",
                            account.owner_id,
                        )
                    rows.append(
                        await append(
                            connection,
                            AuditEntry(
                                event="role_changed",
                                outcome="allowed",
                                actor=actor,
                                target_kind="account",
                                target_id=account.owner_id,
                                detail=detail,
                            ),
                        )
                    )
                account = replace(account, role=mapped_role)
            await connection.execute(
                update(t.principals)
                .where(t.principals.c.id == holder.principal_id)
                .values(last_login_at=now, last_email=login.email, last_name=login.name)
            )
            if ends is not None:
                rows += await _end_sessions(
                    connection, t.sessions.c.id_sha256 == ends, actor, "new-login"
                )
            token, more = await _new_session(
                connection,
                account,
                holder.principal_id,
                None,
                label,
                actor,
                login=login,
            )
        return token, rows + more

    async def open_oidc_account(
        self,
        source: SourceRow,
        login: OidcLogin,
        *,
        role: Role,
        bind: bool,
        invitation_digest: str | None,
        mfa_ok: bool,
        actor: Actor,
        label: str,
        ends: str | None,
    ) -> tuple[str, list[AuditRow]] | OidcAccountRefusal:
        """Make the account of a first OIDC login, its Principal on
        ``source`` and a Session, in one transaction (ADR 0137). ``source``
        is the row that the login checked: the store refuses a source row
        that changed after the read (:func:`_source_changed`), and a source
        through which nobody logs in
        (:attr:`~katra.account_model.SourceRow.logs_people_in`).

        An Invitation (``invitation_digest``) gives the role and is deleted;
        an open source gives ``role``, and a mapped source (``bind``) gives
        ``role`` and binds the account. The store refuses a gone Invitation,
        an Invitation of another source, an Invitation on a mapped source,
        an identity that has an account, and an ``administrator`` account
        whose login did not meet the MFA rule of the source (``mfa_ok``).
        """
        try:
            return await self._open_oidc_account(
                source,
                login,
                role=role,
                bind=bind,
                invitation_digest=invitation_digest,
                mfa_ok=mfa_ok,
                actor=actor,
                label=label,
                ends=ends,
            )
        except _MfaRefused:
            return "mfa"

    async def _open_oidc_account(
        self,
        source: SourceRow,
        login: OidcLogin,
        *,
        role: Role,
        bind: bool,
        invitation_digest: str | None,
        mfa_ok: bool,
        actor: Actor,
        label: str,
        ends: str | None,
    ) -> tuple[str, list[AuditRow]] | OidcAccountRefusal:
        t = _tables()
        now = datetime.now(UTC)
        link_method: LinkMethod = "open_source"
        source_id = source.id
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            if await _source_changed(connection, source):
                return "source-changed"
            if not source.logs_people_in:
                return "no-way-in"
            if invitation_digest is not None:
                which = t.invitations.c.digest == invitation_digest
                invitation = (
                    await connection.execute(
                        select(t.invitations)
                        .where(which, _invitation_open(now))
                        .with_for_update()
                    )
                ).one_or_none()
                if bind or invitation is None or invitation.source_id != source_id:
                    return "no-invitation"
                await connection.execute(delete(t.invitations).where(which))
                role, link_method = invitation.role, "invitation"
            if login_role(role, mfa_ok) != role:
                # The delete of the Invitation rolls back with the refusal.
                raise _MfaRefused
            held = await connection.scalar(
                select(
                    exists().where(
                        t.principals.c.source_id == source_id,
                        t.principals.c.sub == login.sub,
                    )
                )
            )
            if held:
                return "has-account"
            account = Account(
                owner_id=str(uuid4()),
                kind="person",
                role=role,
                name=login.name or login.email or "OIDC account",
                email=login.email,
                disabled_at=None,
                made_by_recovery=False,
            )
            principal_id = str(uuid4())
            await connection.execute(
                insert(t.accounts).values(
                    owner_id=account.owner_id,
                    kind=account.kind,
                    role=role,
                    name=account.name,
                    email=account.email,
                    bound_source_id=source_id if bind else None,
                    made_by_recovery=False,
                    created_at=now,
                )
            )
            await connection.execute(
                insert(t.principals).values(
                    id=principal_id,
                    owner_id=account.owner_id,
                    source_id=source_id,
                    sub=login.sub,
                    last_email=login.email,
                    last_name=login.name,
                    linked_at=now,
                    link_method=link_method,
                    last_login_at=now,
                )
            )
            who = account.actor(actor.client_address, actor.request_id)
            rows = [
                await append(
                    connection,
                    AuditEntry(
                        event="account_created",
                        outcome="allowed",
                        actor=who,
                        target_kind="account",
                        target_id=account.owner_id,
                        detail={
                            "kind": "person",
                            "role": role,
                            "invitation": invitation_digest is not None,
                            "source_id": source_id,
                        },
                    ),
                )
            ]
            if ends is not None:
                rows += await _end_sessions(
                    connection, t.sessions.c.id_sha256 == ends, who, "new-login"
                )
            token, more = await _new_session(
                connection, account, principal_id, None, label, who, login=login
            )
        return token, rows + more

    async def invitation_source(self, code: str) -> tuple[str, SourceRow] | None:
        """The digest and the source of the open Invitation of ``code``, or
        ``None``."""
        t = _tables()
        async with self._transaction() as connection:
            row = (
                await connection.execute(
                    select(t.invitations.c.digest, t.invitations.c.source_id).where(
                        t.invitations.c.digest == digest(code),
                        _invitation_open(datetime.now(UTC)),
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            [source] = await _source_rows(
                connection, t.identity_sources.c.id == row.source_id
            )
        return row.digest, source

    async def end_provider_sessions(
        self, source_id: str, *, sid: str | None, sub: str | None, actor: Actor
    ) -> list[AuditRow]:
        """End the sessions of the source ``source_id`` that a back-channel
        logout names: each session with the ``sid``, and where the token holds
        a ``sub`` too, only the sessions of that ``sub``; with no ``sid``,
        each session of the ``sub`` (ADR 0139). A ``sid`` of another source
        never ends a session."""
        t = _tables()
        which = t.sessions.c.principal_id.in_(_principals_of(source_id))
        if sid is not None:
            which &= t.sessions.c.provider_sid == sid
        if sub is not None:
            which &= t.sessions.c.provider_sub == sub
        if sid is None and sub is None:
            return []
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            return await _end_sessions(connection, which, actor, "provider-logout")

    async def passkey_owners(self) -> frozenset[str]:
        """The owner ID of each account that holds a passkey Principal."""
        t = _tables()
        async with self._transaction() as connection:
            found = await connection.scalars(
                select(t.principals.c.owner_id).where(
                    t.principals.c.id.in_(_passkey_principals())
                )
            )
            return frozenset(found)

    async def link_machine(
        self, code: str, issuer: str, sub: str, actor: Actor
    ) -> list[AuditRow] | MachineLinkRefusal:
        """Bind the OIDC identity of ``issuer`` and ``sub`` to the Machine
        Account of the Link Code ``code``, and delete the code, in one
        transaction (ADR 0146). The identity's source is the enabled source of
        ``issuer`` that checks ``/v1`` tokens. A Machine Account holds one
        OIDC Principal, and an identity belongs to one account."""
        t = _tables()
        now = datetime.now(UTC)
        which = t.link_codes.c.digest == digest(code)
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            row = (
                await connection.execute(
                    select(t.accounts)
                    .select_from(
                        t.link_codes.join(
                            t.accounts,
                            t.accounts.c.owner_id == t.link_codes.c.owner_id,
                        )
                    )
                    .where(
                        which,
                        _link_code_open(now),
                        t.accounts.c.kind == "machine",
                        t.accounts.c.disabled_at.is_(None),
                    )
                    .with_for_update()
                )
            ).one_or_none()
            if row is None:
                return "no-link-code"
            source = t.identity_sources.c
            source_id = await connection.scalar(
                select(source.id).where(
                    source.kind == "oidc",
                    source.enabled.is_(True),
                    source.issuer == issuer,
                    source.api_audience.is_not(None),
                )
            )
            if source_id is None:
                return "no-link-code"
            taken = await connection.scalar(
                select(
                    exists().where(
                        t.principals.c.source_id == source_id,
                        t.principals.c.sub == sub,
                    )
                )
            )
            if taken:
                return "has-account"
            if await connection.scalar(
                select(exists().where(t.principals.c.owner_id == row.owner_id))
            ):
                return "has-principal"
            await connection.execute(delete(t.link_codes).where(which))
            principal_id = str(uuid4())
            await connection.execute(
                insert(t.principals).values(
                    id=principal_id,
                    owner_id=row.owner_id,
                    source_id=source_id,
                    sub=sub,
                    linked_at=now,
                    link_method="link_code",
                )
            )
            account = _account(row)
            who = account.actor(actor.client_address, actor.request_id)
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="link_code_used",
                        outcome="allowed",
                        actor=who,
                        target_kind="account",
                        target_id=row.owner_id,
                    ),
                ),
                await append(
                    connection,
                    AuditEntry(
                        event="principal_linked",
                        outcome="allowed",
                        actor=replace(who, issuer=issuer, sub=sub),
                        target_kind="account",
                        target_id=row.owner_id,
                        detail={"principal_id": principal_id, "source_id": source_id},
                    ),
                ),
            ]

    async def add_source(
        self,
        source_id: str,
        *,
        issuer: str,
        settings: SourceSettings,
        client_secret: bytes | None,
        endpoints: str | None,
        jwks_url: str,
        actor: Actor,
    ) -> list[AuditRow] | SourceRefusal:
        """Keep a new OIDC source whose discovery passed its checks (ADR 0144).

        Each new source is off. A source for people
        (:attr:`~katra.account_model.SourceRow.for_people`) stays unconfirmed
        until a test login. A source that only checks ``/v1`` tokens has no
        web login to test, so a turn-on alone puts it in use. The ciphertext of ``client_secret`` must carry the key ID that
        the store holds, and the first ciphertext writes it.
        """
        t = _tables()
        now = datetime.now(UTC)
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            if not await _key_matches(connection, client_secret):
                return "key-mismatch"
            taken = await connection.scalar(
                select(exists().where(t.identity_sources.c.issuer == issuer))
            )
            if taken:
                return "issuer-taken"
            await connection.execute(
                insert(t.identity_sources).values(
                    id=source_id,
                    kind="oidc",
                    issuer=issuer,
                    enabled=False,
                    client_secret=client_secret,
                    secret_changed_at=None if client_secret is None else now,
                    endpoints=endpoints,
                    jwks_url=jwks_url,
                    created_at=now,
                    **_settings_values(settings),
                )
            )
            await _write_group_roles(connection, source_id, settings.group_roles)
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="identity_source_created",
                        outcome="allowed",
                        actor=actor,
                        detail={
                            "source_id": source_id,
                            "issuer": issuer,
                            "client_secret": "set" if client_secret else "none",
                        },
                    ),
                )
            ]

    async def change_source(
        self,
        source_id: str,
        settings: SourceSettings,
        *,
        client_secret: bytes | None,
        endpoints: str | None,
        jwks_url: str,
        actor: Actor,
        rp_id: str,
    ) -> list[AuditRow] | SourceRefusal:
        """Change the OIDC source ``source_id``. A ``client_secret`` of
        ``None`` keeps the stored one (ADR 0150). The issuer never changes
        (ADR 0144). A new or another client ID makes a web client that no
        test login has confirmed: the source turns off and waits for a test
        login (ADR 0154), and its sessions whose Principal then logs in no
        more end, as at a turn-off. With no client ID, each session of the
        source ends, because no back-channel logout reaches it; the source
        stays on and checks /v1 tokens. The guard of ADR 0143 runs after the
        change."""
        t = _tables()
        which = t.identity_sources.c.id == source_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                held = await _source_rows(connection)
                row = next((item for item in held if item.id == source_id), None)
                if row is None or row.kind != "oidc":
                    return "no-source"
                if not await _key_matches(connection, client_secret):
                    return "key-mismatch"
                new_client = settings.client_id not in (None, row.client_id)
                values = _settings_values(settings) | {
                    "endpoints": endpoints,
                    "jwks_url": jwks_url,
                }
                if new_client:
                    values |= {"enabled": False, "confirmed_at": None}
                if client_secret is not None:
                    values |= {
                        "client_secret": client_secret,
                        "secret_changed_at": datetime.now(UTC),
                    }
                await connection.execute(
                    update(t.identity_sources).where(which).values(values)
                )
                await _write_group_roles(connection, source_id, settings.group_roles)
                ended: list[AuditRow] = []
                if new_client and row.enabled:
                    ended = await _end_sessions(
                        connection,
                        t.sessions.c.principal_id.in_(
                            _principals_of(source_id, ~way_in(rp_id))
                        ),
                        actor,
                        "no-way-in",
                    )
                elif settings.client_id is None and row.client_id is not None:
                    ended = await _end_sessions(
                        connection,
                        t.sessions.c.principal_id.in_(
                            _principals_of(source_id, ~way_in(rp_id))
                        ),
                        actor,
                        "no-web-client",
                    )
                await _keep_an_administrator(connection, rp_id)
                return [
                    *ended,
                    await append(
                        connection,
                        AuditEntry(
                            event="identity_source_changed",
                            outcome="allowed",
                            actor=actor,
                            detail={
                                "source_id": source_id,
                                "changes": _source_changes(row, settings),
                                "client_secret": "replaced"
                                if client_secret is not None
                                else "kept",
                            },
                        ),
                    ),
                ]
        except NoAdministrator:
            return "no-administrator"

    async def set_source_enabled(
        self, source_id: str, enabled: bool, *, actor: Actor, rp_id: str
    ) -> list[AuditRow] | SourceRefusal:
        """Turn the source ``source_id`` on or off (ADRs 0139, 0144, 0154).

        An OIDC source for people turns on only after its test login, and a
        source for people turns on only while no other one is on. A turn-off
        ends each session that came through the source and whose Principal
        then logs in no more (:func:`way_in`), under the guard of ADR 0143:
        the sessions of a passkey ``administrator`` account stay, because its
        passkeys log in also while the passkey source is off (ADR 0151).
        """
        t = _tables()
        which = t.identity_sources.c.id == source_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                held = await _source_rows(connection)
                row = next((item for item in held if item.id == source_id), None)
                if row is None:
                    return "no-source"
                if row.enabled == enabled:
                    return []
                if enabled and row.waits_for_test_login:
                    return "unconfirmed"
                if enabled and _another_for_people(held, row):
                    return "another-source-on"
                await connection.execute(
                    update(t.identity_sources).where(which).values(enabled=enabled)
                )
                ended: list[AuditRow] = []
                if not enabled:
                    ended = await _end_sessions(
                        connection,
                        t.sessions.c.principal_id.in_(
                            _principals_of(source_id, ~way_in(rp_id))
                        ),
                        actor,
                        "no-way-in",
                    )
                    await _keep_an_administrator(connection, rp_id)
                change = await append(
                    connection,
                    AuditEntry(
                        event="identity_source_enabled"
                        if enabled
                        else "identity_source_disabled",
                        outcome="allowed",
                        actor=actor,
                        detail={"source_id": source_id, "sessions_ended": len(ended)},
                    ),
                )
                return [*ended, change]
        except NoAdministrator:
            return "no-administrator"

    async def remove_source(
        self, source_id: str, *, actor: Actor, rp_id: str
    ) -> list[AuditRow] | SourceRefusal:
        """Remove the OIDC source ``source_id`` with its Principals, its
        Invitations and its group mapping. Each session that came through it
        ends first, under the guard of ADR 0143. An account that it bound
        becomes unbound and keeps its role (ADR 0144). The passkey source
        stays."""
        t = _tables()
        which = t.identity_sources.c.id == source_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                kind = await connection.scalar(
                    select(t.identity_sources.c.kind).where(which)
                )
                if kind is None:
                    return "no-source"
                if kind != "oidc":
                    return "passkey-source"
                ended = await _end_sessions(
                    connection,
                    t.sessions.c.principal_id.in_(_principals_of(source_id)),
                    actor,
                    "source-removed",
                )
                await connection.execute(delete(t.identity_sources).where(which))
                await _keep_an_administrator(connection, rp_id)
                gone = await append(
                    connection,
                    AuditEntry(
                        event="identity_source_removed",
                        outcome="allowed",
                        actor=actor,
                        detail={"source_id": source_id, "sessions_ended": len(ended)},
                    ),
                )
                return [*ended, gone]
        except NoAdministrator:
            return "no-administrator"


#: Why the store refuses to issue an API Key.
KeyRefusal = Literal["no-machine-account", "key-limit"]


@dataclass(frozen=True)
class AccountDeletion:
    """What an account delete did: its Audit Records, and the number of
    objects that the store removed for each deleted job."""

    audit: list[AuditRow]
    removed: dict[str, int]


#: Why the store refuses a change of an account: ``no-administrator`` is the
#: refusal of the guard of ADR 0143.
#: ``no-passkey-account`` names a person account with no passkey Principal,
#: which a Link Code cannot serve (:func:`_link_code_serves`).
#: ``jobs-in-flight`` and ``job-count`` refuse an account delete: a job of
#: the account runs or is queued, or the typed job count is not the
#: account's job count.
AccountRefusal = Literal[
    "no-account",
    "machine-account",
    "no-passkey-account",
    "account-disabled",
    "no-administrator",
    "jobs-in-flight",
    "job-count",
]

#: Why the store refuses the link of a Machine Account's OIDC identity
#: (ADR 0146): ``has-principal`` names a Machine Account that holds its one
#: OIDC Principal.
MachineLinkRefusal = Literal["no-link-code", "has-account", "has-principal"]

#: Why the store refuses to make an Invitation on a source (ADR 0137):
#: ``mapped-source`` is a source with a group mapping, and ``source-off`` a
#: ``member`` Invitation of the passkey source while it is off.
InvitationTargetRefusal = Literal["no-source", "mapped-source", "source-off"]

#: Why the store refuses the use of an Invitation (ADR 0137).
InvitationRefusal = Literal["no-invitation", "has-account"]

#: Why an OIDC login write refuses after it reads the source row again:
#: ``source-changed`` is a source row that changed after the login read it,
#: and ``no-way-in`` a Principal or a source through which nobody logs in now.
OidcRereadRefusal = Literal["source-changed", "no-way-in"]

#: Why the store refuses the login of a known OIDC identity: each
#: :data:`OidcRereadRefusal`, and ``account-disabled`` for a disabled account,
#: with the word of :data:`SessionEnd`.
OidcLoginWriteRefusal = Literal["account-disabled", OidcRereadRefusal]

#: Why the store refuses a test login: its source row changed after the read.
SourceTestRefusal = Literal["source-changed"]

#: Why the store refuses the account of a first OIDC login: ``mfa`` is an
#: ``administrator`` login that did not meet the MFA rule (ADR 0137), and
#: the store also gives each :data:`OidcRereadRefusal`.
OidcAccountRefusal = Literal["no-invitation", "has-account", "mfa", OidcRereadRefusal]


class _MfaRefused(Exception):
    """The login of a new ``administrator`` account did not meet the MFA
    rule. It rolls back the transaction of the account."""


#: Why the store refuses the use of a Link Code (ADR 0144). ``no-way-in``
#: names an account whose passkey Principal :func:`way_in` refuses.
LinkCodeRefusal = Literal["no-link-code", "has-account", "passkey-limit", "no-way-in"]

#: Why the store refuses the removal of a passkey (ADR 0151): ``last-way-in``
#: is a person's removal after which the account cannot log in, and
#: ``no-administrator`` the refusal of the guard of ADR 0143.
PasskeyRefusal = Literal["no-passkey", "last-way-in", "no-administrator"]

#: Why the store refuses a passkey login. ``account-disabled`` takes the word
#: of :data:`SessionEnd`.
PasskeyLoginRefusal = Literal["sign-count", "account-disabled", "no-way-in"]

#: Why the store refuses to keep a new passkey of a Principal.
PasskeyAddRefusal = Literal["not-passkey-principal", "passkey-limit"]


#: Why the store refuses a change of an Identity Source.
#: ``another-source-on`` is the limit of one source for people (ADR 0154);
#: ``unconfirmed`` is an OIDC source for people with no test login (ADR 0144).
SourceRefusal = Literal[
    "no-source",
    "passkey-source",
    "issuer-taken",
    "key-mismatch",
    "unconfirmed",
    "another-source-on",
    "no-administrator",
]


def _another_for_people(rows: Collection[SourceRow], source: SourceRow) -> bool:
    """Whether ``source`` is a source for people and another source for
    people of ``rows`` is on (ADR 0154)."""
    return source.for_people and any(
        row.enabled and row.for_people and row.id != source.id for row in rows
    )


def _principal_credentials() -> Select[Any]:
    """Each Principal of an OIDC source that is on, with its Account: the
    ``/v1`` credentials of a token. ``/v1`` refuses a token of a source that
    is off (ADR 0154). So a new request
    (:meth:`AccountStore.principal_credential`) and an open event stream
    (:meth:`AccountStore.credential_now`) each read this one query."""
    t = _tables()
    return (
        select(t.principals.c.id.label("credential_id"), *t.accounts.c)
        .select_from(
            t.identity_sources.join(
                t.principals, t.principals.c.source_id == t.identity_sources.c.id
            ).join(t.accounts, t.accounts.c.owner_id == t.principals.c.owner_id)
        )
        .where(
            t.identity_sources.c.kind == "oidc",
            t.identity_sources.c.enabled.is_(True),
        )
    )


async def _source_changed(connection: AsyncConnection, source: SourceRow) -> bool:
    """Whether the stored row of ``source`` changed after a login or a test
    login read it. The login reads the row before it sends requests to the
    provider. A turn-off, an edit or a removal can commit between the read
    and the write (ADRs 0139, 0154). The caller locks the ``install`` row
    first, and refuses the login."""
    t = _tables()
    stored = await _source_rows(connection, t.identity_sources.c.id == source.id)
    return stored != [source]


def _principals_of(source_id: str, condition: ColumnElement[bool] | None = None) -> Any:
    """The IDs of the Principals of ``source_id`` for which ``condition``
    holds, as a subquery over each Principal with its source and account."""
    t = _tables()
    query = (
        select(t.principals.c.id)
        .select_from(
            t.principals.join(
                t.accounts, t.accounts.c.owner_id == t.principals.c.owner_id
            ).join(
                t.identity_sources,
                t.identity_sources.c.id == t.principals.c.source_id,
            )
        )
        .where(t.principals.c.source_id == source_id)
    )
    return query if condition is None else query.where(condition)


async def _key_matches(connection: AsyncConnection, ciphertext: bytes | None) -> bool:
    """Whether ``ciphertext`` carries the key ID that the store holds; the
    first ciphertext writes its key ID (ADR 0153). The caller locks the
    ``install`` row first."""
    if ciphertext is None:
        return True
    t = _tables()
    held = await connection.scalar(select(t.install.c.secret_key_id))
    key_id = key_id_of(ciphertext)
    if held is None:
        await connection.execute(
            update(t.install).where(t.install.c.id == 1).values(secret_key_id=key_id)
        )
        return True
    return bool(held == key_id)


def _settings_values(settings: SourceSettings) -> dict[str, Any]:
    """The columns of an ``identity_sources`` row that ``settings`` sets."""
    return {
        "name": settings.name,
        "client_id": settings.client_id,
        "token_endpoint_auth_method": settings.token_endpoint_auth_method,
        "api_audience": settings.api_audience,
        "admits": settings.admits,
        "group_claim": settings.group_claim,
        "mfa_rule": None if settings.mfa_rule is None else settings.mfa_rule.to_json(),
    }


def _source_changes(row: SourceRow, settings: SourceSettings) -> list[str]:
    """The name of each setting that ``settings`` changes on ``row``: an Audit
    Record names them and holds no group value."""
    before = {
        "name": row.name,
        "client_id": row.client_id,
        "token_endpoint_auth_method": row.token_endpoint_auth_method,
        "api_audience": row.api_audience,
        "admits": row.admits,
        "group_claim": row.group_claim,
        "group_roles": dict(row.group_roles),
        "mfa_rule": row.mfa_rule,
    }
    after = {
        "name": settings.name,
        "client_id": settings.client_id,
        "token_endpoint_auth_method": settings.token_endpoint_auth_method,
        "api_audience": settings.api_audience,
        "admits": settings.admits,
        "group_claim": settings.group_claim,
        "group_roles": dict(settings.group_roles),
        "mfa_rule": settings.mfa_rule,
    }
    return sorted(name for name in before if before[name] != after[name])


async def _write_group_roles(
    connection: AsyncConnection, source_id: str, group_roles: Mapping[str, Role]
) -> None:
    """Replace the group mapping of ``source_id`` with ``group_roles``."""
    t = _tables()
    await connection.execute(
        delete(t.group_roles).where(t.group_roles.c.source_id == source_id)
    )
    if group_roles:
        await connection.execute(
            insert(t.group_roles),
            [
                {"source_id": source_id, "group_value": value, "role": role}
                for value, role in group_roles.items()
            ],
        )


async def _source_rows(
    connection: AsyncConnection, which: ColumnElement[bool] | None = None
) -> list[SourceRow]:
    """Each ``identity_sources`` row that ``which`` selects, with its group
    mapping: the passkey source first, then by name."""
    t = _tables()
    source = t.identity_sources.c
    query = select(t.identity_sources).order_by(
        ~_is_passkey_source(), source.name, source.id
    )
    if which is not None:
        query = query.where(which)
    rows = (await connection.execute(query)).all()
    mapped: dict[str, dict[str, Role]] = {}
    for held in await connection.execute(select(t.group_roles)):
        mapped.setdefault(held.source_id, {})[held.group_value] = held.role
    return [
        SourceRow(
            id=row.id,
            kind=row.kind,
            name=row.name,
            enabled=row.enabled,
            admits=row.admits,
            issuer=row.issuer,
            client_id=row.client_id,
            client_secret=row.client_secret,
            secret_changed_at=row.secret_changed_at,
            token_endpoint_auth_method=row.token_endpoint_auth_method,
            endpoints=row.endpoints,
            api_audience=row.api_audience,
            jwks_url=row.jwks_url,
            group_claim=row.group_claim,
            group_roles=mapped.get(row.id, {}),
            mfa_rule=None if row.mfa_rule is None else MfaRule.from_json(row.mfa_rule),
            confirmed_at=row.confirmed_at,
            created_at=row.created_at,
        )
        for row in rows
    ]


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
    held = await _source_rows(connection)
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
    [source] = await _source_rows(
        connection, _tables().identity_sources.c.id == invitation.source_id
    )
    return _passkey_accepts(source, invitation.role)


class _PasskeyLimit(Exception):
    """The Principal already holds :data:`MAX_PASSKEYS`. It rolls back the
    transaction of the change."""


class _NoWayIn(Exception):
    """After the change, the account cannot log in (:func:`way_in`). It
    rolls back the transaction of the change."""


def _invitation_open(now: datetime) -> ColumnElement[bool]:
    """Whether an ``invitations`` row has not expired at ``now`` (ADR 0137).
    Each store read of an Invitation calls it, and the expiry lint of
    ``tests/test_one_reader_lints.py`` lists each compare of an expiry."""
    return _tables().invitations.c.expires_at > now


def _link_code_open(now: datetime) -> ColumnElement[bool]:
    """Whether a ``link_codes`` row has not expired at ``now`` (ADR 0144).
    Each store read of a Link Code calls it, and the expiry lint of
    ``tests/test_one_reader_lints.py`` lists each compare of an expiry."""
    return _tables().link_codes.c.expires_at > now


class NoAdministrator(Exception):
    """The guard refused a change: after it, no administrator could log in.
    It rolls back the transaction of the change."""


def passkey_of_host(rp_id: str) -> ColumnElement[bool]:
    """Whether a ``passkeys`` row belongs to the host ``rp_id``: only such a
    passkey logs in or counts for the guard (ADR 0154). It is the one reader
    of the host of a stored passkey, as
    ``tests/test_one_reader_lints.py`` holds."""
    return _tables().passkeys.c.rp_id == rp_id


def can_log_in(rp_id: str) -> ColumnElement[bool]:
    """Whether an account can log in (ADR 0143), as a condition on an
    ``accounts`` row: a Principal of the account is a way in
    (:func:`way_in`). The guard of ADR 0143 counts the accounts of
    :data:`~katra.authorization.GUARDED_ROLES` that it holds for."""
    t = _tables()
    principal = t.principals.c
    return (
        exists()
        .select_from(
            t.principals.join(
                t.identity_sources, t.identity_sources.c.id == principal.source_id
            )
        )
        .where(principal.owner_id == t.accounts.c.owner_id, way_in(rp_id))
    )


def way_in(rp_id: str) -> ColumnElement[bool]:
    """Whether a Principal logs in to its account (ADR 0143), as a condition
    on a ``principals`` row with its ``identity_sources`` row and the
    ``accounts`` row of its owner.

    It holds where the account is enabled and the Principal is on an enabled
    OIDC source with a client ID (the rule of
    :attr:`~katra.account_model.SourceRow.for_people`), or is a passkey
    Principal with at least one passkey of the host ``rp_id``
    (:func:`passkey_of_host`). The passkeys of an account of a role of
    :data:`~katra.authorization.PASSKEY_SOURCE_OFF_ROLES` count also while
    the passkey source is off.
    For a bound account, only the Principal on the binding source counts.
    """
    t = _tables()
    account, principal, source = t.accounts.c, t.principals.c, t.identity_sources.c
    held = (
        exists()
        .where(t.passkeys.c.principal_id == principal.id, passkey_of_host(rp_id))
        .correlate_except(t.passkeys)
    )
    return and_(
        account.disabled_at.is_(None),
        or_(
            account.bound_source_id.is_(None),
            principal.source_id == account.bound_source_id,
        ),
        or_(
            and_(
                source.kind == "oidc",
                source.enabled.is_(True),
                source.client_id.is_not(None),
            ),
            and_(
                _is_passkey_source(),
                or_(
                    source.enabled.is_(True),
                    account.role.in_(sorted(PASSKEY_SOURCE_OFF_ROLES)),
                ),
                held,
            ),
        ),
    )


def _is_passkey_source() -> ColumnElement[bool]:
    """Whether an ``identity_sources`` row is the passkey source (ADR 0151).
    Each SQL read of the rule calls it, and
    ``test_sql_reads_the_passkey_source_rule_through_one_helper`` refuses
    another compare of a source kind with ``"passkey"``."""
    return _tables().identity_sources.c.kind == "passkey"


def _passkey_logs_in(rp_id: str) -> ColumnElement[bool]:
    """Whether a passkey logs in (ADR 0151), as a condition on a
    ``principals`` row with its ``identity_sources`` row and the ``accounts``
    row of its owner: its Principal is on the passkey source and is a way in
    (:func:`way_in`). A passkey of a Principal on an OIDC source does not log
    in: a passkey login does not go through the provider, so a disable at
    the provider would not reach it (ADRs 0151, 0154)."""
    return and_(_is_passkey_source(), way_in(rp_id))


def _passkey_holders(rp_id: str) -> Select[Any]:
    """Each passkey of the host ``rp_id`` (:func:`passkey_of_host`) with its
    Principal, its Account, whether its source is on and whether it logs in
    (:func:`_passkey_logs_in`). :func:`_passkey_holder_of` reads each column
    except ``passkey_logs_in``, which the login write reads. The holder read and the
    login write each read this query."""
    t = _tables()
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
    """The :class:`PasskeyHolder` of a row of :func:`_passkey_holders`."""
    return PasskeyHolder(
        passkey_id=row.passkey_id,
        public_key=row.public_key,
        sign_count=row.sign_count,
        principal_id=row.principal_id,
        account=_account(row),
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


async def _administrators(connection: AsyncConnection, rp_id: str) -> int:
    """How many accounts of a role of
    :data:`~katra.authorization.GUARDED_ROLES` can log in
    (:func:`can_log_in`)."""
    t = _tables()
    count = await connection.scalar(
        select(func.count())
        .select_from(t.accounts)
        .where(t.accounts.c.role.in_(sorted(GUARDED_ROLES)), can_log_in(rp_id))
    )
    return count or 0


def _override_columns() -> list[Any]:
    """The columns of ``accounts`` that hold the Limit Override."""
    t = _tables()
    return [t.accounts.c[name] for name in LimitOverride.model_fields]


def limit_override(row: Row[Any]) -> LimitOverride:
    """The Limit Override that the account row ``row`` holds. The store's
    admission and the account page both read the override through it."""
    return LimitOverride(
        **{name: row._mapping[name] for name in LimitOverride.model_fields}
    )


async def lock_install(connection: AsyncConnection) -> None:
    """Lock the one ``install`` row, so two changes under the guard take
    turns (ADR 0143), and so do two changes of the Teams and the Framework
    Restrictions (ADR 0149). A claim of a free place reads each disable that
    committed before it (ADR 0153). On SQLite the write transaction already
    holds the database's write lock.

    **The lock order.** Each audited write locks the ``install`` row first,
    so no two writers wait on each other in a cycle on PostgreSQL. A write
    that takes a row lock before the ``install`` row can close a cycle: an
    insert takes a share lock on each row that its foreign keys name, and a
    writer under the ``install`` row can lock or insert the same row. A claim
    locks the ``install`` row before the admission lock.

    A later use of a credential (``use_credential`` after the first use)
    writes no Audit Record and takes no ``install`` lock, because it runs on
    each ``/v1`` request."""
    t = _tables()
    await connection.execute(
        select(t.install.c.id).where(t.install.c.id == 1).with_for_update()
    )


async def job_count(connection: AsyncConnection, owner_id: str) -> int:
    """How many jobs the account ``owner_id`` holds, of both apps: the typed
    job count of an account delete (ADR 0143). The account page shows it, and
    the delete compares the typed count with it."""
    t = _tables()
    count = await connection.scalar(
        select(func.count()).select_from(t.jobs).where(t.jobs.c.owner_id == owner_id)
    )
    return count or 0


async def remove_account(
    connection: AsyncConnection, owner_id: str, *, actor: Actor, rp_id: str, jobs: int
) -> list[AuditRow]:
    """Delete the row of the account ``owner_id``, and return the Audit
    Records: one for each session that ends, and the ``account_deleted``
    record with the count of deleted jobs.

    The delete is hard. Each row that names the account by a ``CASCADE``
    foreign key goes with it, and ``usage_rows`` and ``audit_records`` keep
    the owner ID, because they have no foreign key. The caller runs it in the
    transaction of the account delete, after it locks the ``install`` row
    (:func:`lock_install`), and the guard of ADR 0143 then raises
    :class:`NoAdministrator` where no administrator can log in after it."""
    t = _tables()
    ended = await _end_sessions(
        connection, t.sessions.c.owner_id == owner_id, actor, "account-deleted"
    )
    await connection.execute(
        delete(t.accounts).where(t.accounts.c.owner_id == owner_id)
    )
    await _keep_an_administrator(connection, rp_id)
    change = await append(
        connection,
        AuditEntry(
            event="account_deleted",
            outcome="allowed",
            actor=actor,
            target_kind="account",
            target_id=owner_id,
            detail={"jobs": jobs, "sessions_ended": len(ended)},
        ),
    )
    return [*ended, change]


async def _keep_an_administrator(connection: AsyncConnection, rp_id: str) -> None:
    """**The guard of ADR 0143**: raise :class:`NoAdministrator`, which rolls
    back the change, where no account of a role of
    :data:`~katra.authorization.GUARDED_ROLES` can log in after it.
    The caller locks the ``install`` row (:func:`lock_install`) before its
    first read."""
    if await _administrators(connection, rp_id) == 0:
        raise NoAdministrator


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
        select(t.identity_sources.c.id).where(_is_passkey_source())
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


async def _insert_person(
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
    t = _tables()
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


def _passkey_principals() -> Any:
    """The IDs of the Principals of the passkey source, as a subquery."""
    t = _tables()
    return (
        select(t.principals.c.id)
        .join(t.identity_sources, t.identity_sources.c.id == t.principals.c.source_id)
        .where(_is_passkey_source())
    )


def _link_code_serves(owner_id: str) -> ColumnElement[bool]:
    """Whether a Link Code can serve the account ``owner_id``: a person
    account that holds a Principal of the passkey source, whose code opens a
    passkey registration (ADR 0151), or a Machine Account, whose code binds an
    OIDC identity through ``POST /v1/account/link`` (ADR 0146). It is the one
    rule of which account a Link Code serves."""
    t = _tables()
    passkey_principal = exists().where(
        t.principals.c.owner_id == owner_id,
        t.principals.c.id.in_(_passkey_principals()),
    )
    machine = exists().where(
        t.accounts.c.owner_id == owner_id, t.accounts.c.kind == "machine"
    )
    return or_(passkey_principal, machine)


def _user_handle(sub: str) -> bytes:
    """The WebAuthn user handle of a passkey Principal, whose ``sub`` holds it
    as hex (:func:`_insert_person` writes it). Each reader of the handle
    calls it."""
    return bytes.fromhex(sub)


async def _credential_ids(
    connection: AsyncConnection, which: ColumnElement[bool]
) -> list[bytes]:
    """The credential ID of each passkey that ``which`` selects, oldest
    first."""
    t = _tables()
    key = t.passkeys.c
    held = await connection.execute(
        select(key.credential_id).where(which).order_by(key.created_at, key.id)
    )
    return list(held.scalars())


async def _passkeys_of(
    connection: AsyncConnection, principal_id: str
) -> tuple[PasskeyView, ...]:
    """Each passkey of the Principal ``principal_id``, oldest first."""
    t = _tables()
    key = t.passkeys.c
    held = await connection.execute(
        select(key.id, key.name, key.created_at, key.last_used_at)
        .where(key.principal_id == principal_id)
        .order_by(key.created_at, key.id)
    )
    return tuple(PasskeyView(**row._mapping) for row in held)


async def _logs_in(connection: AsyncConnection, principal_id: str, rp_id: str) -> bool:
    """Whether the Principal ``principal_id`` logs in to its account
    (:func:`way_in`)."""
    t = _tables()
    return bool(
        await connection.scalar(
            select(way_in(rp_id))
            .select_from(
                t.principals.join(
                    t.accounts, t.accounts.c.owner_id == t.principals.c.owner_id
                ).join(
                    t.identity_sources,
                    t.identity_sources.c.id == t.principals.c.source_id,
                )
            )
            .where(t.principals.c.id == principal_id)
        )
    )


async def _add_passkey(
    connection: AsyncConnection, principal_id: str, passkey: NewPasskey, actor: Actor
) -> tuple[str, list[AuditRow]]:
    """Keep a new passkey of the Principal ``principal_id`` with its Audit
    Record, and return its ID. It raises :class:`_PasskeyLimit` where the
    Principal already holds :data:`MAX_PASSKEYS` (ADR 0151). The count and the
    insert share the caller's transaction, under a lock of the Principal's
    row."""
    t = _tables()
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
        raise _PasskeyLimit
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


async def _remove_passkeys(
    connection: AsyncConnection, which: ColumnElement[bool], actor: Actor
) -> list[AuditRow]:
    """Delete the passkeys that ``which`` selects. Each session that names one
    ends first, and each removal writes its Audit Record (ADR 0151)."""
    t = _tables()
    removed = await connection.execute(
        select(t.passkeys.c.id, t.principals.c.owner_id)
        .join(t.principals, t.principals.c.id == t.passkeys.c.principal_id)
        .where(which)
    )
    rows = []
    for passkey_id, owner_id in removed.all():
        rows += await _end_sessions(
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
    *,
    login: OidcLogin | None = None,
    detail: Mapping[str, Any] | None = None,
) -> tuple[str, list[AuditRow]]:
    """Make a Session of ``account`` with the Audit Record of the login, and
    end the oldest sessions past :data:`MAX_SESSIONS`. The session of an
    OIDC ``login`` keeps its ``amr``, ``acr``, ``sid`` and ``sub``
    (ADR 0139). ``detail`` goes to the Audit Record of the login."""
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
            **(
                {}
                if login is None
                else {
                    "amr": json.dumps(list(login.amr)),
                    "acr": login.acr,
                    "provider_sid": login.sid,
                    "provider_sub": login.sub,
                    "auth_time": login.auth_time,
                }
            ),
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
            AuditEntry(
                event="login", outcome="allowed", actor=actor, detail=detail or {}
            ),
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


def recent_login_at(
    login_at: datetime, auth_time: datetime | None, *, oidc: bool
) -> datetime | None:
    """When the person of a session last gave a credential (ADRs 0139,
    0140). A passkey login gives one at ``login_at``. An OIDC login can pass
    with no prompt on a live provider session, so it counts from the ID
    Token's ``auth_time`` (never later than ``login_at``), and a token with
    no ``auth_time`` gives no time. The idle and lifetime timeouts read
    ``login_at``."""
    if not oidc:
        return login_at
    return None if auth_time is None else min(login_at, auth_time)


def _sessions(rp_id: str, *columns: Any) -> Select[Any]:
    """Each session with its Account, whether its Principal logs in
    (:func:`way_in`) and ``columns``: the rows that :func:`_end_cause`
    reads."""
    t = _tables()
    return select(
        t.sessions, *t.accounts.c, way_in(rp_id).label("logs_in"), *columns
    ).select_from(
        t.sessions.join(t.accounts, t.accounts.c.owner_id == t.sessions.c.owner_id)
        .join(t.principals, t.principals.c.id == t.sessions.c.principal_id)
        .join(t.identity_sources, t.identity_sources.c.id == t.principals.c.source_id)
    )


def _end_cause(
    row: Row[Any], account: Account, timeouts: SessionTimeouts, now: datetime
) -> SessionEnd | None:
    """Why the session of a row of :func:`_sessions` ends at ``now``, or
    ``None`` for a live one. **The one reader of "the session is live"**
    (ADR 0139): a session past the idle timeout or the lifetime of
    ``timeouts``, of a disabled account, of an account with no web login, or
    whose Principal cannot log in now (:func:`way_in`), ends. So a session
    ends at its next read after any change that removes the way in of its
    Principal, for example a move of its passkey to another host."""
    if now - row.last_used_at > timeouts.idle:
        return "idle-timeout"
    if now - row.login_at > timeouts.lifetime:
        return "lifetime"
    if account.disabled_at is not None:
        return "account-disabled"
    if not account.web_login:
        return "no-web-login"
    if not row.logs_in:
        return "no-way-in"
    return None


#: Why a Session ends.
SessionEnd = Literal[
    "logout",
    "new-login",
    "session-limit",
    "idle-timeout",
    "lifetime",
    "account-disabled",
    "no-web-login",
    "passkey-removed",
    "person-ended",
    "administrator-ended",
    "no-way-in",
    "source-removed",
    "provider-logout",
    "no-web-client",
    "account-deleted",
]


async def _end_sessions(
    connection: AsyncConnection,
    which: ColumnElement[bool],
    actor: Actor,
    cause: SessionEnd,
) -> list[AuditRow]:
    """Delete the sessions that ``which`` selects, with one Audit Record for
    each that names the session's account as its target (ADR 0139). The one
    writer of a session end."""
    t = _tables()
    ended = await connection.execute(
        select(t.sessions.c.id_sha256, t.sessions.c.owner_id).where(which)
    )
    rows = []
    for id_sha256, owner_id in ended.all():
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
                    target_kind="account",
                    target_id=owner_id,
                    detail={"cause": cause},
                ),
            )
        )
    return rows
