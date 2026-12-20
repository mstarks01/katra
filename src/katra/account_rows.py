"""The rows and the rules that each area of the account tables reads.

The account tables exist only in the ``sql`` store (#2428). Each area of them
has its own store class. This module holds what more than one area reads:

* the tables (:func:`sql_tables`), the transaction factory
  (:data:`Transaction`) and the :class:`~katra.account_model.Account` of a
  row (:func:`account_of`);
* the ``install`` lock (:func:`lock_install`);
* the way in of a Principal (:func:`way_in`, :func:`can_log_in`,
  :func:`logs_in`, :func:`passkey_of_host`, :func:`is_passkey_source`,
  :func:`passkey_principals`, :func:`principals_of`);
* the expiry of an Invitation (:func:`invitation_open`) and of a Link Code
  (:func:`link_code_open`), and the accounts that a Link Code serves
  (:func:`link_code_serves`);
* the guard of ADR 0143 (:func:`keep_an_administrator`).

* **One guard keeps an administrator who can log in** (ADR 0143). Each
  change that can take away the last one runs :func:`keep_an_administrator`
  in its transaction, after it locks the ``install`` row, and the guard
  counts the accounts of :func:`can_log_in`.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Row, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import Account
from katra.authorization import GUARDED_ROLES, PASSKEY_SOURCE_OFF_ROLES

Transaction = Callable[..., AbstractAsyncContextManager[AsyncConnection]]


def account_of(row: Row[Any]) -> Account:
    """The :class:`~katra.account_model.Account` of a row that holds the
    columns of ``accounts``."""
    return Account(
        owner_id=row.owner_id,
        kind=row.kind,
        role=row.role,
        name=row.name,
        email=row.email,
        disabled_at=row.disabled_at,
        made_by_recovery=row.made_by_recovery,
    )


def sql_tables() -> Any:
    """The tables of :mod:`katra.sql_store`, which imports this module."""
    from katra import sql_store

    return sql_store


def principals_of(source_id: str, condition: ColumnElement[bool] | None = None) -> Any:
    """The IDs of the Principals of ``source_id`` for which ``condition``
    holds, as a subquery over each Principal with its source and account."""
    t = sql_tables()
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


def invitation_open(now: datetime) -> ColumnElement[bool]:
    """Whether an ``invitations`` row has not expired at ``now`` (ADR 0137).
    Each store read of an Invitation calls it, and the expiry lint of
    ``tests/test_one_reader_lints.py`` lists each compare of an expiry."""
    return sql_tables().invitations.c.expires_at > now


def link_code_open(now: datetime) -> ColumnElement[bool]:
    """Whether a ``link_codes`` row has not expired at ``now`` (ADR 0144).
    Each store read of a Link Code calls it, and the expiry lint of
    ``tests/test_one_reader_lints.py`` lists each compare of an expiry."""
    return sql_tables().link_codes.c.expires_at > now


def with_maker(codes: Any) -> tuple[Any, Any]:
    """The name of the account that made each row of the code table
    ``codes``, as the column ``made_by``, and the join that reads it. The
    name is ``None`` where no account made the row."""
    accounts = sql_tables().accounts
    return accounts.c.name.label("made_by"), codes.outerjoin(
        accounts, accounts.c.owner_id == codes.c.created_by
    )


class NoAdministrator(Exception):
    """The guard refused a change: after it, no administrator could log in.
    It rolls back the transaction of the change."""


def passkey_of_host(rp_id: str) -> ColumnElement[bool]:
    """Whether a ``passkeys`` row belongs to the host ``rp_id``: only such a
    passkey logs in or counts for the guard (ADR 0154). It is the one reader
    of the host of a stored passkey, as
    ``tests/test_one_reader_lints.py`` holds."""
    return sql_tables().passkeys.c.rp_id == rp_id


def can_log_in(rp_id: str) -> ColumnElement[bool]:
    """Whether an account can log in (ADR 0143), as a condition on an
    ``accounts`` row: a Principal of the account is a way in
    (:func:`way_in`). The guard of ADR 0143 counts the accounts of
    :data:`~katra.authorization.GUARDED_ROLES` that it holds for."""
    t = sql_tables()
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
    t = sql_tables()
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
                is_passkey_source(),
                or_(
                    source.enabled.is_(True),
                    account.role.in_(sorted(PASSKEY_SOURCE_OFF_ROLES)),
                ),
                held,
            ),
        ),
    )


def is_passkey_source() -> ColumnElement[bool]:
    """Whether an ``identity_sources`` row is the passkey source (ADR 0151).
    Each SQL read of the rule calls it, and
    ``test_sql_reads_the_passkey_source_rule_through_one_helper`` refuses
    another compare of a source kind with ``"passkey"``."""
    return sql_tables().identity_sources.c.kind == "passkey"


async def administrators(connection: AsyncConnection, rp_id: str) -> int:
    """How many accounts of a role of
    :data:`~katra.authorization.GUARDED_ROLES` can log in
    (:func:`can_log_in`)."""
    t = sql_tables()
    count = await connection.scalar(
        select(func.count())
        .select_from(t.accounts)
        .where(t.accounts.c.role.in_(sorted(GUARDED_ROLES)), can_log_in(rp_id))
    )
    return count or 0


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
    t = sql_tables()
    await connection.execute(
        select(t.install.c.id).where(t.install.c.id == 1).with_for_update()
    )


async def role_and_disabled_at(
    connection: AsyncConnection, owner_id: str
) -> Row[Any] | None:
    """The ``role`` and the ``disabled_at`` of the account ``owner_id``, or
    ``None`` where no account row holds it. A caller reads it after
    :func:`lock_install`, in its write transaction."""
    t = sql_tables()
    return (
        await connection.execute(
            select(t.accounts.c.role, t.accounts.c.disabled_at).where(
                t.accounts.c.owner_id == owner_id
            )
        )
    ).one_or_none()


async def keep_an_administrator(connection: AsyncConnection, rp_id: str) -> None:
    """**The guard of ADR 0143**: raise :class:`NoAdministrator`, which rolls
    back the change, where no account of a role of
    :data:`~katra.authorization.GUARDED_ROLES` can log in after it.
    The caller locks the ``install`` row (:func:`lock_install`) before its
    first read."""
    if await administrators(connection, rp_id) == 0:
        raise NoAdministrator


def passkey_principals() -> Any:
    """The IDs of the Principals of the passkey source, as a subquery."""
    t = sql_tables()
    return (
        select(t.principals.c.id)
        .join(t.identity_sources, t.identity_sources.c.id == t.principals.c.source_id)
        .where(is_passkey_source())
    )


def link_code_serves(owner_id: str) -> ColumnElement[bool]:
    """Whether a Link Code can serve the account ``owner_id``: a person
    account that holds a Principal of the passkey source, whose code opens a
    passkey registration (ADR 0151), or a Machine Account, whose code binds an
    OIDC identity through ``POST /v1/account/link`` (ADR 0146). It is the one
    rule of which account a Link Code serves."""
    t = sql_tables()
    passkey_principal = exists().where(
        t.principals.c.owner_id == owner_id,
        t.principals.c.id.in_(passkey_principals()),
    )
    machine = exists().where(
        t.accounts.c.owner_id == owner_id, t.accounts.c.kind == "machine"
    )
    return or_(passkey_principal, machine)


async def logs_in(connection: AsyncConnection, principal_id: str, rp_id: str) -> bool:
    """Whether the Principal ``principal_id`` logs in to its account
    (:func:`way_in`)."""
    t = sql_tables()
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
