"""The Accounts of the account tables (ADRs 0142, 0143, 0149).

:class:`Accounts` reads the owner of an object for the check of each access,
lists the Accounts, and changes the role, the status and the Limit Override
of an Account. :func:`remove_account` deletes an Account in the transaction
of the account delete of the job store.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import Row, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import (
    Account,
    AccountDetail,
    LinkCodeView,
    PrincipalView,
    Role,
    TargetKind,
)
from katra.account_rows import (
    NoAdministrator,
    Transaction,
    account_of,
    keep_an_administrator,
    link_code_open,
    link_code_serves,
    lock_install,
    sql_tables,
    with_maker,
)
from katra.audit import Actor, AuditEntry, AuditRow
from katra.audit_records import append
from katra.budgets import NO_OVERRIDE, LimitOverride
from katra.code_revokes import revoke_codes_made_by, revoke_link_codes
from katra.passkeys import passkeys_of
from katra.sessions import end_sessions

#: The table and the key column of each kind of target, which
#: :meth:`Accounts.owner_of` reads. The table answers for every name of
#: :data:`~katra.account_model.TargetKind`.
OWNER_TABLES: dict[TargetKind, tuple[str, str]] = {
    "job": ("jobs", "id"),
    "control": ("controls", "id"),
    "file": ("owner_files", "id"),
    "account": ("accounts", "owner_id"),
}


class Accounts:
    """The Accounts store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def owner_of(self, kind: TargetKind, object_id: str) -> str | None:
        """The owner ID of the object ``object_id`` of ``kind``, or ``None``.

        **Only** :func:`katra.authorization._decide`, the decision of
        :func:`~katra.authorization.authorize`, **calls it** (ADR 0149).
        """
        t = sql_tables()
        table_name, key_name = OWNER_TABLES[kind]
        table = getattr(t, table_name)
        key = table.c[key_name]
        async with self._transaction() as connection:
            owner = await connection.scalar(
                select(table.c.owner_id).where(key == object_id)
            )
        return None if owner is None else str(owner)

    async def all_accounts(self) -> list[Account]:
        """Each Account of the install, by name."""
        t = sql_tables()
        async with self._transaction() as connection:
            found = await connection.execute(
                select(t.accounts).order_by(t.accounts.c.name, t.accounts.c.owner_id)
            )
            return [account_of(row) for row in found]

    async def account_detail(self, owner_id: str) -> AccountDetail | None:
        """The account ``owner_id`` as its page shows it, or ``None``."""
        t = sql_tables()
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
                        passkeys=await passkeys_of(connection, principal.id),
                    )
                )
            count = await connection.scalar(
                select(func.count())
                .select_from(t.sessions)
                .where(t.sessions.c.owner_id == owner_id)
            )
            code = t.link_codes.c
            made_by, joined = with_maker(t.link_codes)
            open_codes = await connection.execute(
                select(code.digest, code.created_at, code.expires_at, made_by)
                .select_from(joined)
                .where(code.owner_id == owner_id, link_code_open(datetime.now(UTC)))
                .order_by(code.created_at, code.digest)
            )
            codes = tuple(LinkCodeView(**held._mapping) for held in open_codes)
            takes_link_code = await connection.scalar(
                select(link_code_serves(owner_id))
            )
            jobs = await job_count(connection, owner_id)
        return AccountDetail(
            account=account_of(row),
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
        t = sql_tables()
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
        t = sql_tables()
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
        so the change applies at the next request. The change revokes each
        open Invitation and Link Code that the account made
        (:func:`revoke_codes_made_by`)."""
        t = sql_tables()
        which = t.accounts.c.owner_id == owner_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                row = (
                    await connection.execute(select(t.accounts).where(which))
                ).one_or_none()
                if row is None:
                    return "no-account"
                if not account_of(row).web_login:
                    return "machine-account"
                if row.role == role:
                    return []
                await connection.execute(
                    update(t.accounts).where(which).values(role=role)
                )
                await keep_an_administrator(connection, rp_id)
                revoked = await revoke_codes_made_by(
                    connection, owner_id, actor, "role-changed"
                )
                change = await append(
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
                return [*revoked, change]
        except NoAdministrator:
            return "no-administrator"

    async def set_enabled(
        self, owner_id: str, enabled: bool, *, actor: Actor, rp_id: str
    ) -> list[AuditRow] | AccountRefusal:
        """Disable or re-enable the account ``owner_id`` (ADR 0143).

        A disable deletes each session of the account, under the guard of an
        administrator who can log in. It revokes each open Link Code of the
        account, and each open Invitation and Link Code that the account made
        (:func:`revoke_codes_made_by`). The web app then fails each queued job
        of the account; the store touches no job. A re-enable restores the
        logins only.
        """
        t = sql_tables()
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
                revoked: list[AuditRow] = []
                if not enabled:
                    ended = await end_sessions(
                        connection,
                        t.sessions.c.owner_id == owner_id,
                        actor,
                        "account-disabled",
                    )
                    revoked = await revoke_link_codes(
                        connection,
                        (t.link_codes.c.owner_id == owner_id)
                        & link_code_open(datetime.now(UTC)),
                        actor,
                        "account-disabled",
                    )
                    revoked += await revoke_codes_made_by(
                        connection, owner_id, actor, "account-disabled"
                    )
                    await keep_an_administrator(connection, rp_id)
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
                return [*ended, *revoked, change]
        except NoAdministrator:
            return "no-administrator"


@dataclass(frozen=True)
class AccountDeletion:
    """What an account delete did: its Audit Records, and the number of
    objects that the store removed for each deleted job."""

    audit: list[AuditRow]
    removed: dict[str, int]


#: Why the store refuses a change of an account: ``no-administrator`` is the
#: refusal of the guard of ADR 0143.
#: ``no-passkey-account`` names a person account with no passkey Principal,
#: which a Link Code cannot serve (:func:`link_code_serves`).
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


def _override_columns() -> list[Any]:
    """The columns of ``accounts`` that hold the Limit Override."""
    t = sql_tables()
    return [t.accounts.c[name] for name in LimitOverride.model_fields]


def limit_override(row: Row[Any]) -> LimitOverride:
    """The Limit Override that the account row ``row`` holds. The store's
    admission and the account page both read the override through it."""
    return LimitOverride(
        **{name: row._mapping[name] for name in LimitOverride.model_fields}
    )


async def job_count(connection: AsyncConnection, owner_id: str) -> int:
    """How many jobs the account ``owner_id`` holds, of both apps: the typed
    job count of an account delete (ADR 0143). The account page shows it, and
    the delete compares the typed count with it."""
    t = sql_tables()
    count = await connection.scalar(
        select(func.count()).select_from(t.jobs).where(t.jobs.c.owner_id == owner_id)
    )
    return count or 0


async def remove_account(
    connection: AsyncConnection, owner_id: str, *, actor: Actor, rp_id: str, jobs: int
) -> list[AuditRow]:
    """Delete the row of the account ``owner_id``, and return the Audit
    Records: one for each session that ends, one for each open Link Code of
    the account, one for each open Invitation and Link Code that the account
    made (:func:`revoke_codes_made_by`), and the ``account_deleted`` record
    with the count of deleted jobs.

    The delete is hard. Each row that names the account by a ``CASCADE``
    foreign key goes with it, and ``usage_rows`` and ``audit_records`` keep
    the owner ID, because they have no foreign key. The caller runs it in the
    transaction of the account delete, after it locks the ``install`` row
    (:func:`lock_install`), and the guard of ADR 0143 then raises
    :class:`NoAdministrator` where no administrator can log in after it."""
    t = sql_tables()
    ended = await end_sessions(
        connection, t.sessions.c.owner_id == owner_id, actor, "account-deleted"
    )
    revoked = await revoke_link_codes(
        connection,
        (t.link_codes.c.owner_id == owner_id) & link_code_open(datetime.now(UTC)),
        actor,
        "account-deleted",
    )
    revoked += await revoke_codes_made_by(
        connection, owner_id, actor, "account-deleted"
    )
    await connection.execute(
        delete(t.accounts).where(t.accounts.c.owner_id == owner_id)
    )
    await keep_an_administrator(connection, rp_id)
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
    return [*ended, *revoked, change]
