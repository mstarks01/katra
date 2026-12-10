"""Teams and Framework Restrictions, in the ``sql`` job store (ADR 0148).

:class:`AudienceStore` reads and writes the ``teams``, ``team_members``,
``framework_restrictions``, ``restriction_teams`` and ``restriction_accounts``
tables in the transactions of :class:`~katra.sql_store.SqlJobStore`, so a
change and its Audit Record commit together (ADR 0145). Each change returns
the audit rows that it wrote, and the caller writes their lines with
:func:`~katra.audit.emit` after the commit.

Each change first locks the ``install`` row (:func:`~katra.account_rows.lock_install`).
So two administrators who change one Team or one audience at once take turns,
and a Team that a change finds stays until the change commits.

A restriction is keyed by the framework name as a plain string. The store
never compares the name with the frameworks that the install carries, so a
record of a framework that the install no longer carries stays and loads.
Only a ``None`` change of :func:`write_restrictions` deletes a restriction: a Team
delete, an account delete or an empty audience leaves it in place.

:func:`write_restrictions` writes the changes of the restrictions in the
transaction of its caller, so the save of the Frameworks page writes them in
the transaction of the carried frameworks (ADR 0171).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import (
    MAX_TEAM_MEMBERS,
    MAX_TEAMS,
    Audience,
    FrameworkAccess,
    TeamView,
)
from katra.account_rows import Transaction, lock_install, sql_tables
from katra.audit import Actor, AuditEntry, AuditEvent, AuditRow
from katra.audit_records import append

#: Why the store refuses a change of the restrictions: an audience names a
#: Team or an account that the store does not hold.
RestrictionRefusal = Literal["no-team", "no-account"]
#: Why the store refuses a change of a Team or an audience.
AudienceRefusal = Literal[
    RestrictionRefusal, "name-in-use", "team-limit", "member-limit"
]

#: The changes of the restrictions of one save, by framework name: the new
#: audience of a restriction, or ``None`` to remove the restriction.
RestrictionChanges = Mapping[str, Audience | None]


class RestrictionRefused(Exception):
    """A change of a restriction that the store refuses. It ends the
    transaction of the change, so the transaction writes nothing."""

    def __init__(self, refusal: RestrictionRefusal) -> None:
        super().__init__(refusal)
        self.refusal = refusal


async def _restrictions(connection: AsyncConnection) -> dict[str, Audience]:
    """Each Framework Restriction, by its framework name."""
    t = sql_tables()
    names = await connection.scalars(select(t.framework_restrictions.c.framework))
    teams: dict[str, set[str]] = {name: set() for name in names}
    accounts: dict[str, set[str]] = {name: set() for name in teams}
    for framework, team_id in await connection.execute(select(t.restriction_teams)):
        teams[framework].add(team_id)
    for framework, owner_id in await connection.execute(select(t.restriction_accounts)):
        accounts[framework].add(owner_id)
    return {
        name: Audience(teams=frozenset(teams[name]), accounts=frozenset(accounts[name]))
        for name in teams
    }


def audience_detail(audience: Audience | None) -> dict[str, list[str]] | None:
    """An audience as its Audit Record and the Frameworks page give it, or
    ``None`` for no restriction."""
    if audience is None:
        return None
    return {"teams": sorted(audience.teams), "accounts": sorted(audience.accounts)}


async def _missing(
    connection: AsyncConnection, column: Any, wanted: Collection[str]
) -> bool:
    """Whether a value of ``wanted`` names no row of ``column``'s table."""
    if not wanted:
        return False
    found = set(await connection.scalars(select(column).where(column.in_(wanted))))
    return found != set(wanted)


async def _restriction_refusal(
    connection: AsyncConnection, changes: RestrictionChanges
) -> RestrictionRefusal | None:
    """Why ``changes`` cannot apply: an audience names a Team or an account
    that the store does not hold."""
    t = sql_tables()
    audiences = [audience for audience in changes.values() if audience is not None]
    teams = {team for audience in audiences for team in audience.teams}
    accounts = {owner for audience in audiences for owner in audience.accounts}
    if await _missing(connection, t.teams.c.id, teams):
        return "no-team"
    if await _missing(connection, t.accounts.c.owner_id, accounts):
        return "no-account"
    return None


async def write_restrictions(
    connection: AsyncConnection, changes: RestrictionChanges, actor: Actor
) -> list[AuditRow]:
    """Apply ``changes`` in the transaction of ``connection``, and give the
    Audit Record of each restriction that changes.

    An audience makes the restriction where the framework has none, and an
    empty audience leaves the framework to administrators. ``None`` removes
    the restriction, which opens the framework to every account again: the
    one action that does so (ADR 0148). A change that leaves a framework as it
    is writes nothing. It raises :class:`RestrictionRefused` where an audience
    names a Team or an account that the store does not hold, so the caller's
    transaction writes nothing.
    """
    await lock_install(connection)
    if refusal := await _restriction_refusal(connection, changes):
        raise RestrictionRefused(refusal)
    restrictions = await _restrictions(connection)
    rows = []
    for framework in sorted(changes):
        before, after = restrictions.get(framework), changes[framework]
        if after is not None and after != before:
            row = await _set_audience(connection, framework, before, after, actor)
        elif after is None and before is not None:
            row = await _remove_restriction(connection, framework, before, actor)
        else:
            continue
        rows.append(row)
    return rows


async def _set_audience(
    connection: AsyncConnection,
    framework: str,
    before: Audience | None,
    audience: Audience,
    actor: Actor,
) -> AuditRow:
    t = sql_tables()
    if before is None:
        await connection.execute(
            insert(t.framework_restrictions).values(
                framework=framework, created_at=datetime.now(UTC)
            )
        )
    for table in (t.restriction_teams, t.restriction_accounts):
        await connection.execute(delete(table).where(table.c.framework == framework))
    if audience.teams:
        await connection.execute(
            insert(t.restriction_teams),
            [
                {"framework": framework, "team_id": team_id}
                for team_id in sorted(audience.teams)
            ],
        )
    if audience.accounts:
        await connection.execute(
            insert(t.restriction_accounts),
            [
                {"framework": framework, "owner_id": owner_id}
                for owner_id in sorted(audience.accounts)
            ],
        )
    return await _record(
        connection,
        "restriction_changed",
        actor,
        framework=framework,
        before=audience_detail(before),
        after=audience_detail(audience),
    )


async def _remove_restriction(
    connection: AsyncConnection, framework: str, before: Audience, actor: Actor
) -> AuditRow:
    t = sql_tables()
    await connection.execute(
        delete(t.framework_restrictions).where(
            t.framework_restrictions.c.framework == framework
        )
    )
    return await _record(
        connection,
        "restriction_removed",
        actor,
        framework=framework,
        before=audience_detail(before),
    )


class AudienceStore:
    """The Teams and the Framework Restrictions of one ``sql`` store."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def framework_access(self, owner_id: str) -> FrameworkAccess | None:
        """The role and the Teams of the account ``owner_id`` and each
        restriction, read in one transaction, or ``None`` where the store
        holds no such account."""
        t = sql_tables()
        async with self._transaction() as connection:
            role = await connection.scalar(
                select(t.accounts.c.role).where(t.accounts.c.owner_id == owner_id)
            )
            if role is None:
                return None
            teams = await connection.scalars(
                select(t.team_members.c.team_id).where(
                    t.team_members.c.owner_id == owner_id
                )
            )
            return FrameworkAccess(
                role=role,
                teams=frozenset(teams),
                restrictions=await _restrictions(connection),
            )

    async def restrictions(self) -> dict[str, Audience]:
        """Each Framework Restriction, by its framework name."""
        async with self._transaction() as connection:
            return await _restrictions(connection)

    async def teams(self) -> list[TeamView]:
        """Each Team with its members, by name."""
        t = sql_tables()
        async with self._transaction() as connection:
            found = (
                await connection.execute(
                    select(t.teams.c.id, t.teams.c.name).order_by(
                        t.teams.c.name, t.teams.c.id
                    )
                )
            ).all()
            members: dict[str, list[str]] = {row.id: [] for row in found}
            for team_id, owner_id in await connection.execute(
                select(t.team_members.c.team_id, t.team_members.c.owner_id).order_by(
                    t.team_members.c.owner_id
                )
            ):
                members[team_id].append(owner_id)
        return [
            TeamView(id=row.id, name=row.name, members=tuple(members[row.id]))
            for row in found
        ]

    async def restriction_refusal(
        self, changes: RestrictionChanges
    ) -> RestrictionRefusal | None:
        """Why the store refuses ``changes``, or ``None``. It writes
        nothing: the check of a save on the Frameworks page reads it."""
        async with self._transaction() as connection:
            return await _restriction_refusal(connection, changes)

    async def change_restrictions(
        self, changes: RestrictionChanges, actor: Actor
    ) -> list[AuditRow] | RestrictionRefusal:
        """Write ``changes`` in one transaction (:func:`write_restrictions`), or
        give the refusal and write nothing."""
        try:
            async with self._transaction(writes=True) as connection:
                return await write_restrictions(connection, changes, actor)
        except RestrictionRefused as exc:
            return exc.refusal

    async def make_team(
        self, name: str, actor: Actor
    ) -> tuple[str, list[AuditRow]] | AudienceRefusal:
        """Make a Team with no member, and give its ID. The count and the
        insert share one transaction under the lock of the ``install`` row, so
        two makes at once cannot pass :data:`~katra.account_model.MAX_TEAMS`."""
        t = sql_tables()
        team_id = str(uuid4())
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                held = await connection.scalar(
                    select(func.count()).select_from(t.teams)
                )
                if (held or 0) >= MAX_TEAMS:
                    return "team-limit"
                await connection.execute(
                    insert(t.teams).values(
                        id=team_id, name=name, created_at=datetime.now(UTC)
                    )
                )
                row = await _record(
                    connection, "team_created", actor, team_id=team_id, name=name
                )
        except IntegrityError:
            return "name-in-use"
        return team_id, [row]

    async def rename_team(
        self, team_id: str, name: str, actor: Actor
    ) -> list[AuditRow] | AudienceRefusal:
        """Give the Team ``team_id`` the name ``name``."""
        t = sql_tables()
        which = t.teams.c.id == team_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                before = await connection.scalar(select(t.teams.c.name).where(which))
                if before is None:
                    return "no-team"
                if before == name:
                    return []
                await connection.execute(update(t.teams).where(which).values(name=name))
                return [
                    await _record(
                        connection,
                        "team_renamed",
                        actor,
                        team_id=team_id,
                        before=before,
                        after=name,
                    )
                ]
        except IntegrityError:
            return "name-in-use"

    async def add_member(
        self, team_id: str, owner_id: str, actor: Actor
    ) -> list[AuditRow] | AudienceRefusal:
        """Put the account ``owner_id``, a person or a Machine Account, in the
        Team ``team_id``. The count and the insert share one transaction under
        the lock of the ``install`` row, so two adds at once cannot pass
        :data:`~katra.account_model.MAX_TEAM_MEMBERS`."""
        t = sql_tables()
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            if await _missing(connection, t.teams.c.id, {team_id}):
                return "no-team"
            if await _missing(connection, t.accounts.c.owner_id, {owner_id}):
                return "no-account"
            held = await connection.scalar(
                select(t.team_members.c.owner_id).where(
                    t.team_members.c.team_id == team_id,
                    t.team_members.c.owner_id == owner_id,
                )
            )
            if held is not None:
                return []
            members = await connection.scalar(
                select(func.count())
                .select_from(t.team_members)
                .where(t.team_members.c.team_id == team_id)
            )
            if (members or 0) >= MAX_TEAM_MEMBERS:
                return "member-limit"
            await connection.execute(
                insert(t.team_members).values(team_id=team_id, owner_id=owner_id)
            )
            return [
                await _record(
                    connection,
                    "team_member_added",
                    actor,
                    team_id=team_id,
                    owner_id=owner_id,
                )
            ]

    async def remove_member(
        self, team_id: str, owner_id: str, actor: Actor
    ) -> list[AuditRow] | None:
        """Take the account ``owner_id`` out of the Team ``team_id``, or give
        ``None`` where the Team does not hold it."""
        t = sql_tables()
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            removed = await connection.execute(
                delete(t.team_members).where(
                    t.team_members.c.team_id == team_id,
                    t.team_members.c.owner_id == owner_id,
                )
            )
            if not removed.rowcount:
                return None
            return [
                await _record(
                    connection,
                    "team_member_removed",
                    actor,
                    team_id=team_id,
                    owner_id=owner_id,
                )
            ]

    async def delete_team(self, team_id: str, actor: Actor) -> list[AuditRow] | None:
        """Delete the Team ``team_id`` and its audience entries, or give
        ``None`` where no Team has the ID. Each restriction stays, also one
        whose audience the delete leaves empty. The Audit Record names each
        framework whose audience the delete changes."""
        t = sql_tables()
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            name = await connection.scalar(
                select(t.teams.c.name).where(t.teams.c.id == team_id)
            )
            if name is None:
                return None
            frameworks = await connection.scalars(
                select(t.restriction_teams.c.framework)
                .where(t.restriction_teams.c.team_id == team_id)
                .order_by(t.restriction_teams.c.framework)
            )
            changed = list(frameworks)
            await connection.execute(delete(t.teams).where(t.teams.c.id == team_id))
            return [
                await _record(
                    connection,
                    "team_deleted",
                    actor,
                    team_id=team_id,
                    name=name,
                    frameworks=changed,
                )
            ]


async def _record(
    connection: AsyncConnection, event: AuditEvent, actor: Actor, **detail: Any
) -> AuditRow:
    """The Audit Record of a change of a Team or a restriction. Neither is a
    target kind of :func:`~katra.authorization.authorize`, so the detail
    names the Team or the framework."""
    return await append(
        connection,
        AuditEntry(event=event, outcome="allowed", actor=actor, detail=detail),
    )
