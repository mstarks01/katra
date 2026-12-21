"""The Sessions of the account tables (ADR 0139).

* **The store holds a session ID as its SHA-256 digest.** The session ID
  goes to the browser once.
* **An account holds at most** :data:`~katra.account_model.MAX_SESSIONS`
  **sessions**: the login that makes one more ends the oldest.
* :func:`end_sessions` is the one writer of a session end, and
  :func:`_end_cause` the one reader of "the session is live".
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import ColumnElement, Row, Select, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import (
    MAX_SESSIONS,
    Account,
    MfaRule,
    OidcLogin,
    SessionRow,
    SessionTimeouts,
    SessionView,
    last_use_due,
    mfa_met,
    new_token,
    secret_digest,
)
from katra.account_rows import (
    Transaction,
    account_of,
    is_passkey_source,
    lock_install,
    principals_of,
    sql_tables,
    way_in,
)
from katra.audit import Actor, AuditEntry, AuditRow
from katra.audit_records import append


class Sessions:
    """The Sessions store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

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
        ``touch`` gives a live one a new last-use time where
        :func:`~katra.account_model.last_use_due` says so; an event stream
        reads with ``touch=False``, so its reads do not keep the session
        alive. A read of a live session that writes no last use writes
        nothing, so on SQLite it never waits for the write lock of the
        database. The write of the last use and the end of a session each
        take the lock in a transaction of their own. The end reads the row
        again under the lock, so two reads of one ended session write one
        Audit Record.
        """
        t = sql_tables()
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
            is_passkey_source().label("on_passkey_source"),
            t.identity_sources.c.mfa_rule,
        ).where(key)
        async with self._transaction() as connection:
            row = (await connection.execute(query)).one_or_none()
        if row is None:
            return None, []
        cause = _end_cause(row, account_of(row), timeouts, now)
        touched = touch and cause is None and last_use_due(row.last_used_at, now)
        if touched:
            async with self._transaction(writes=True) as connection:
                await connection.execute(
                    update(t.sessions).where(key).values(last_used_at=now)
                )
        if cause is not None:
            row, ended = await self._end_if_due(query, key, timeouts, now)
            if row is None:
                return None, ended
        view = SessionView(
            id_sha256=id_sha256,
            account=account_of(row),
            principal_id=row.principal_id,
            passkey_id=row.passkey_id,
            login_at=row.login_at,
            recent_login_at=recent_login_at(
                row.login_at, row.auth_time, oidc=not row.on_passkey_source
            ),
            last_used_at=now if touched else row.last_used_at,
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

    async def _end_if_due(
        self,
        query: Select[Any],
        key: ColumnElement[bool],
        timeouts: SessionTimeouts,
        now: datetime,
    ) -> tuple[Row[Any] | None, list[AuditRow]]:
        """End the session of ``key`` under the write lock where it still
        ends at ``now``, and give the audit rows. A session that another
        read ended writes none, and one that is live again gives its row of
        ``query``."""
        async with self._transaction(writes=True) as connection:
            # The ``install`` row comes before the session row, as in a
            # disable.
            await lock_install(connection)
            row = (await connection.execute(query)).one_or_none()
            if row is None:
                return None, []
            account = account_of(row)
            cause = _end_cause(row, account, timeouts, now)
            if cause is None:
                return row, []
            return None, await end_sessions(
                connection, key, account.actor(None, None), cause
            )

    async def sessions_of(
        self, owner_id: str, timeouts: SessionTimeouts, *, rp_id: str
    ) -> tuple[list[SessionRow], list[AuditRow]]:
        """Each live Session of the account ``owner_id``, newest login first,
        and the audit rows of the sessions that the read ended: a session
        that :meth:`session` would end ends here too."""
        t = sql_tables()
        now = datetime.now(UTC)
        query = (
            _sessions(rp_id)
            .where(t.sessions.c.owner_id == owner_id)
            .order_by(t.sessions.c.login_at.desc(), t.sessions.c.id_sha256)
        )
        live, ended = [], []
        async with self._transaction(writes=True) as connection:
            for row in (await connection.execute(query)).all():
                account = account_of(row)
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
                ended += await end_sessions(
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
        t = sql_tables()
        which = t.sessions.c.id_sha256 != keep
        if owner_id is not None:
            which &= t.sessions.c.owner_id == owner_id
        if session_id is not None:
            which &= t.sessions.c.id_sha256 == session_id
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            return await end_sessions(connection, which, actor, cause)

    async def end_session(self, id_sha256: str, actor: Actor) -> list[AuditRow]:
        """End the Session of ``id_sha256`` at its logout. It locks the
        ``install`` row before the session row, as a disable does
        (:func:`lock_install`)."""
        t = sql_tables()
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            return await end_sessions(
                connection, t.sessions.c.id_sha256 == id_sha256, actor, "logout"
            )

    async def end_provider_sessions(
        self, source_id: str, *, sid: str | None, sub: str | None, actor: Actor
    ) -> list[AuditRow]:
        """End the sessions of the source ``source_id`` that a back-channel
        logout names: each session with the ``sid``, and where the token holds
        a ``sub`` too, only the sessions of that ``sub``; with no ``sid``,
        each session of the ``sub`` (ADR 0139). A ``sid`` of another source
        never ends a session."""
        t = sql_tables()
        which = t.sessions.c.principal_id.in_(principals_of(source_id))
        if sid is not None:
            which &= t.sessions.c.provider_sid == sid
        if sub is not None:
            which &= t.sessions.c.provider_sub == sub
        if sid is None and sub is None:
            return []
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            return await end_sessions(connection, which, actor, "provider-logout")


async def new_session(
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
    t = sql_tables()
    now = datetime.now(UTC)
    token = new_token()
    await connection.execute(
        insert(t.sessions).values(
            id_sha256=secret_digest(token),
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
        rows += await end_sessions(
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
    t = sql_tables()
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


async def end_sessions(
    connection: AsyncConnection,
    which: ColumnElement[bool],
    actor: Actor,
    cause: SessionEnd,
) -> list[AuditRow]:
    """Delete the sessions that ``which`` selects, with one Audit Record for
    each that names the session's account as its target (ADR 0139). The one
    writer of a session end."""
    t = sql_tables()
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
