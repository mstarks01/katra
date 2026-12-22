"""The login records of the account tables (ADRs 0140, 0151).

A login record holds the challenge of a passkey login or the state of an OIDC
login between its start and its finish. The store gives its ID to the browser
once and holds only its SHA-256 digest.

* **A login record is accepted once.** :meth:`LoginRecords.take_login_record`
  deletes the row that it returns, in one transaction.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import overload

from sqlalchemy import delete, exists, insert, select
from sqlalchemy.exc import IntegrityError

from katra.account_model import (
    LOGIN_RECORD_LIFE,
    LoginPurpose,
    LoginRecord,
    new_token,
    secret_digest,
)
from katra.account_rows import Transaction, sql_tables


@dataclass(frozen=True)
class OidcStart:
    """The values that the login record of an OIDC login keeps (ADR 0140)."""

    state: str
    nonce: str
    pkce_verifier: str
    source_id: str
    return_page: str | None = None

    def values(self) -> dict[str, str | None]:
        return {
            "state": self.state,
            "nonce": self.nonce,
            "pkce_verifier": self.pkce_verifier,
            "source_id": self.source_id,
            "return_page": self.return_page,
        }


class LoginRecords:
    """The LoginRecords store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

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
        link_session: str | None = None,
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
        link_session: str | None = None,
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
        link_session: str | None = None,
    ) -> str | None:
        """Keep a new login record, and return its ID for the cookie. An
        ``invitation`` record names the digest of its Invitation, and a
        ``link_code`` record the digest of its Link Code. An OIDC login keeps
        its protocol values (ADR 0140). ``link_session`` names the Session
        that starts a test login or a confirm of a recent login. ``None``
        when the named Invitation or Link Code is gone: a revoke, an accept
        or an expiry sweep can commit after the caller reads it and before
        the insert.

        The delete of the expired records commits before the insert. The
        insert takes a share lock on the Invitation that it names, and a
        revoke or an accept deletes that Invitation under the ``install`` row
        (:func:`~katra.account_rows.lock_install`), with each record that
        names it. With the delete and the insert in one transaction, the two
        writers can wait on each other in a cycle on PostgreSQL."""
        t = sql_tables()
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
                        id_sha256=secret_digest(token),
                        purpose=purpose,
                        challenge=challenge,
                        name=name,
                        user_handle=user_handle,
                        invitation_digest=invitation_digest,
                        link_code_digest=link_code_digest,
                        link_session=link_session,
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
        self,
        token: str,
        purpose: LoginPurpose | Collection[LoginPurpose],
        *,
        state: str | None = None,
    ) -> LoginRecord | None:
        """The login record of ``token`` for ``purpose``, or for one of the
        purposes of a collection, deleted in the same transaction, so its
        challenge is accepted once. ``None`` for an unknown, expired or other
        record. Only the delete that removes the row returns it, so of two
        takes at once, one gets the record. With ``state``, only a record of
        that OIDC state matches, and a record of another state stays. A
        ``token`` that matches no record takes no write lock, because no
        rate limit bounds the callbacks that match none (ADR 0151)."""
        t = sql_tables()
        key = t.login_records.c.id_sha256 == secret_digest(token)
        if state is not None:
            key &= t.login_records.c.state == state
        async with self._transaction() as connection:
            if not await connection.scalar(select(exists().where(key))):
                return None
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
