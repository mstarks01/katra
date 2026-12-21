"""The Machine Accounts, their API Keys and the ``/v1`` credentials of the
account tables (ADRs 0146, 0151).

The store holds an API Key as its SHA-256 digest.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import (
    ColumnElement,
    Select,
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
    MAX_API_KEYS,
    ApiSource,
    Credential,
    CredentialKind,
    IssuedKey,
    KeyCheck,
    KeyDays,
    KeyView,
    key_expired,
    last_use_due,
    new_api_key,
    secret_digest,
)
from katra.account_rows import (
    Transaction,
    account_of,
    link_code_open,
    lock_install,
    sql_tables,
)
from katra.audit import Actor, AuditEntry, AuditRow
from katra.audit_records import append
from katra.auth import OidcSettings
from katra.errors import refusal_line

logger = logging.getLogger(__name__)


class MachineAccounts:
    """The MachineAccounts store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def principal_credential(self, issuer: str, sub: str) -> Credential | None:
        """The Principal of ``sub`` on the enabled OIDC source of ``issuer``,
        with its Account, or ``None``. It makes nothing (ADR 0146)."""
        t = sql_tables()
        query = _principal_credentials().where(
            t.identity_sources.c.issuer == issuer, t.principals.c.sub == sub
        )
        async with self._transaction() as connection:
            row = (await connection.execute(query)).one_or_none()
        if row is None:
            return None
        return Credential(
            kind="principal", id=row.credential_id, account=account_of(row)
        )

    async def api_sources(self) -> list[ApiSource]:
        """Each OIDC source that has an API audience (ADR 0146), on or off, so
        that the refusal of a valid token of a source that is off names the
        cause."""
        t = sql_tables()
        source = t.identity_sources.c
        async with self._transaction() as connection:
            rows = (
                await connection.execute(
                    select(
                        source.issuer,
                        source.api_audience,
                        source.jwks_url,
                        source.client_id,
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
                    issuer=row.issuer,
                    audience=row.api_audience,
                    jwks_url=row.jwks_url,
                    web_client_id=row.client_id,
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
                    web_client_id=settings.web_client_id,
                    enabled=bool(row.enabled),
                )
            )
        return usable

    async def api_keys(self) -> list[KeyView]:
        """Each API Key of the install, with no key and no digest."""
        t = sql_tables()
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
        t = sql_tables()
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
        t = sql_tables()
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
                    digest=secret_digest(key),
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
        t = sql_tables()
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
        t = sql_tables()
        async with self._transaction() as connection:
            return await _key_check(
                connection, t.api_keys.c.digest == secret_digest(presented)
            )

    async def credential_now(self, credential: Credential) -> Credential | None:
        """``credential`` with its Account as the store holds them now, or
        ``None`` where the key or the Principal is gone, the key expired or
        the Principal's source is off (:func:`_principal_credentials`). An
        event stream reads it before each batch and at least each
        :data:`~katra.jobs.CHECK_SECONDS`."""
        t = sql_tables()
        async with self._transaction() as connection:
            if credential.kind == "api_key":
                check = await _key_check(connection, t.api_keys.c.id == credential.id)
                return None if check.expired else check.credential
            row = (
                await connection.execute(
                    _principal_credentials().where(t.principals.c.id == credential.id)
                )
            ).one_or_none()
        return None if row is None else replace(credential, account=account_of(row))

    async def use_credential(
        self, credential: Credential, actor: Actor
    ) -> list[AuditRow]:
        """Store the time of this use of ``credential`` where
        :func:`~katra.account_model.last_use_due` says so. The first use
        writes an Audit Record; each later use writes no record (ADR 0146),
        and a later use that the rule passes over writes nothing and takes no
        write lock of the database.

        One ``UPDATE`` that matches only a row with no last use decides the
        first use, so two first uses at once write one record. A first use
        locks the ``install`` row before that ``UPDATE``; a later use takes
        no ``install`` lock (:func:`lock_install`).
        """
        t = sql_tables()
        table_name, column_name = _LAST_USE[credential.kind]
        table = getattr(t, table_name)
        which = table.c.id == credential.id
        last = table.c[column_name]
        used_at = datetime.now(UTC)
        async with self._transaction() as connection:
            stored = await connection.scalar(select(last).where(which))
        if not last_use_due(stored, used_at):
            return []
        values = {column_name: used_at}
        async with self._transaction(writes=True) as connection:
            if await connection.scalar(select(last).where(which)) is not None:
                await connection.execute(update(table).where(which).values(values))
                return []
            await lock_install(connection)
            first = await connection.execute(
                update(table).where(which, last.is_(None)).values(values)
            )
            if first.rowcount != 1:
                await connection.execute(update(table).where(which).values(values))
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

    async def link_machine(
        self, code: str, issuer: str, sub: str, actor: Actor
    ) -> list[AuditRow] | MachineLinkRefusal:
        """Bind the OIDC identity of ``issuer`` and ``sub`` to the Machine
        Account of the Link Code ``code``, and delete the code, in one
        transaction (ADR 0146). The identity's source is the enabled source of
        ``issuer`` that checks ``/v1`` tokens. A Machine Account holds one
        OIDC Principal, and an identity belongs to one account."""
        t = sql_tables()
        now = datetime.now(UTC)
        which = t.link_codes.c.digest == secret_digest(code)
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
                        link_code_open(now),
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
            account = account_of(row)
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


#: Why the store refuses to issue an API Key.
KeyRefusal = Literal["no-machine-account", "key-limit"]


#: Why the store refuses the link of a Machine Account's OIDC identity
#: (ADR 0146): ``has-principal`` names a Machine Account that holds its one
#: OIDC Principal.
MachineLinkRefusal = Literal["no-link-code", "has-account", "has-principal"]


def _principal_credentials() -> Select[Any]:
    """Each Principal of an OIDC source that is on, with its Account: the
    ``/v1`` credentials of a token. ``/v1`` refuses a token of a source that
    is off (ADR 0154). So a new request
    (:meth:`MachineAccounts.principal_credential`) and an open event stream
    (:meth:`MachineAccounts.credential_now`) each read this one query."""
    t = sql_tables()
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
    t = sql_tables()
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
            kind="api_key", id=row.credential_id, account=account_of(row)
        ),
        expired=key_expired(row.expires_at, datetime.now(UTC)),
    )
