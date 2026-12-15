"""The Identity Sources of the account tables, and the OIDC login
(ADRs 0137, 0140, 0154)."""

from __future__ import annotations

import json
import logging
from collections.abc import Collection, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import ColumnElement, delete, exists, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_model import (
    Account,
    LinkMethod,
    LoginClaims,
    MfaRule,
    OidcHolder,
    OidcLogin,
    Role,
    SourceRow,
    SourceSettings,
    mfa_lowers,
)
from katra.account_rows import (
    NoAdministrator,
    Transaction,
    account_of,
    administrators,
    invitation_open,
    is_passkey_source,
    keep_an_administrator,
    lock_install,
    logs_in,
    principals_of,
    sql_tables,
    way_in,
)
from katra.audit import Actor, AuditEntry, AuditRow
from katra.audit_records import append
from katra.code_revokes import revoke_codes_made_by
from katra.secret_key import key_id_of
from katra.sessions import end_sessions, new_session

logger = logging.getLogger(__name__)


class IdentitySources:
    """The IdentitySources store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def secret_key_id(self) -> str | None:
        """The ID of the secret key that the store holds (ADR 0153)."""
        t = sql_tables()
        async with self._transaction() as connection:
            held = await connection.scalar(select(t.install.c.secret_key_id))
        return None if held is None else str(held)

    async def identity_sources(self) -> list[SourceRow]:
        """Each Identity Source of the install: the passkey source first,
        then each OIDC source by name."""
        async with self._transaction() as connection:
            return await source_rows(connection)

    async def identity_source(self, source_id: str) -> SourceRow | None:
        """The Identity Source ``source_id``, or ``None``."""
        t = sql_tables()
        async with self._transaction() as connection:
            found = await source_rows(connection, t.identity_sources.c.id == source_id)
        return found[0] if found else None

    async def test_claims(self, session_id: str) -> tuple[str, LoginClaims] | None:
        """The source and the claims of the last test login of the session
        ``session_id``, or ``None`` (ADR 0137)."""
        t = sql_tables()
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
        t = sql_tables()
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
        t = sql_tables()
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
            account=account_of(row),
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
        who can log in is marked for an alert, with a ``WARNING`` line. A
        role change revokes each open Invitation and Link Code that the account made
        and may no longer make (:func:`~katra.code_revokes.revoke_codes_made_by`).
        The store reads the role and the disable of the account after the
        install lock, and compares ``mapped_role`` with that role, never with
        the role of ``holder``.
        ``ends`` is the digest of the caller's earlier session."""
        t = sql_tables()
        now = datetime.now(UTC)
        account = holder.account
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            if await _source_changed(connection, source):
                return "source-changed"
            held = (
                await connection.execute(
                    select(t.accounts.c.role, t.accounts.c.disabled_at).where(
                        t.accounts.c.owner_id == account.owner_id
                    )
                )
            ).one_or_none()
            if held is not None and held.disabled_at is not None:
                return "account-disabled"
            if held is None or not await logs_in(
                connection, holder.principal_id, rp_id
            ):
                return "no-way-in"
            rows: list[AuditRow] = []
            if mapped_role is not None:
                await connection.execute(
                    update(t.accounts)
                    .where(t.accounts.c.owner_id == account.owner_id)
                    .values(role=mapped_role, bound_source_id=source.id)
                )
                if mapped_role != held.role:
                    detail = {
                        "from": held.role,
                        "to": mapped_role,
                        "by": "group-mapping",
                    }
                    if await administrators(connection, rp_id) == 0:
                        detail["alert"] = "last-administrator"
                        logger.warning(
                            "alert: a group mapping took the administrator role"
                            " of account %s, and no administrator can log in",
                            account.owner_id,
                        )
                    rows += await revoke_codes_made_by(
                        connection, account.owner_id, actor, "role-changed"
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
                rows += await end_sessions(
                    connection, t.sessions.c.id_sha256 == ends, actor, "new-login"
                )
            token, more = await new_session(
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

        An Invitation (``invitation_digest``) gives the role, and the login
        that makes the account deletes it. An open source gives ``role``, and
        a mapped source (``bind``) gives ``role`` and binds the account. The
        store refuses a gone Invitation, an Invitation of another source, an
        Invitation on a mapped source, an identity that has an account, and
        an ``administrator`` account whose login did not meet the MFA rule of
        the source (``mfa_ok``).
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
        t = sql_tables()
        now = datetime.now(UTC)
        link_method: LinkMethod = "open_source"
        source_id = source.id
        async with self._transaction(writes=True) as connection:
            await lock_install(connection)
            if await _source_changed(connection, source):
                return "source-changed"
            if not source.logs_people_in:
                return "no-way-in"
            which = t.invitations.c.digest == invitation_digest
            if invitation_digest is not None:
                invitation = (
                    await connection.execute(
                        select(t.invitations)
                        .where(which, invitation_open(now))
                        .with_for_update()
                    )
                ).one_or_none()
                if bind or invitation is None or invitation.source_id != source_id:
                    return "no-invitation"
                role, link_method = invitation.role, "invitation"
            if mfa_lowers(role, mfa_ok):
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
            # Only a login that makes its account uses the Invitation.
            if invitation_digest is not None:
                await connection.execute(delete(t.invitations).where(which))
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
                rows += await end_sessions(
                    connection, t.sessions.c.id_sha256 == ends, who, "new-login"
                )
            token, more = await new_session(
                connection, account, principal_id, None, label, who, login=login
            )
        return token, rows + more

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
        t = sql_tables()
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
        stays on, checks /v1 tokens and holds no client secret. The guard of
        ADR 0143 runs after the change."""
        t = sql_tables()
        which = t.identity_sources.c.id == source_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                held = await source_rows(connection)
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
                secret_change: SecretChange = (
                    "kept" if row.client_secret is not None else "none"
                )
                if client_secret is not None:
                    secret_change = "replaced"
                    values |= {
                        "client_secret": client_secret,
                        "secret_changed_at": datetime.now(UTC),
                    }
                elif settings.client_id is None and row.client_secret is not None:
                    # A source with no client ID holds no client secret and no
                    # time of a change (the check token_source_holds_no_secret).
                    secret_change = "removed"
                    values |= {"client_secret": None, "secret_changed_at": None}
                await connection.execute(
                    update(t.identity_sources).where(which).values(values)
                )
                await _write_group_roles(connection, source_id, settings.group_roles)
                ended: list[AuditRow] = []
                if new_client and row.enabled:
                    ended = await end_sessions(
                        connection,
                        t.sessions.c.principal_id.in_(
                            principals_of(source_id, ~way_in(rp_id))
                        ),
                        actor,
                        "no-way-in",
                    )
                elif settings.client_id is None and row.client_id is not None:
                    ended = await end_sessions(
                        connection,
                        t.sessions.c.principal_id.in_(
                            principals_of(source_id, ~way_in(rp_id))
                        ),
                        actor,
                        "no-web-client",
                    )
                await keep_an_administrator(connection, rp_id)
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
                                "client_secret": secret_change,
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
        t = sql_tables()
        which = t.identity_sources.c.id == source_id
        try:
            async with self._transaction(writes=True) as connection:
                await lock_install(connection)
                held = await source_rows(connection)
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
                    ended = await end_sessions(
                        connection,
                        t.sessions.c.principal_id.in_(
                            principals_of(source_id, ~way_in(rp_id))
                        ),
                        actor,
                        "no-way-in",
                    )
                    await keep_an_administrator(connection, rp_id)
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
        t = sql_tables()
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
                ended = await end_sessions(
                    connection,
                    t.sessions.c.principal_id.in_(principals_of(source_id)),
                    actor,
                    "source-removed",
                )
                await connection.execute(delete(t.identity_sources).where(which))
                await keep_an_administrator(connection, rp_id)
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


#: What an edit does to the client secret of a source, in its Audit Record.
SecretChange = Literal["replaced", "removed", "kept", "none"]

#: Why an OIDC login write refuses after it reads the source row again:
#: ``source-changed`` is a source row that changed after the login read it,
#: and ``no-way-in`` a Principal or a source through which nobody logs in now.
OidcRereadRefusal = Literal["source-changed", "no-way-in"]


#: Why the store refuses the login of a known OIDC identity: each
#: :data:`OidcRereadRefusal`, and ``account-disabled`` for a disabled account,
#: with the word of :data:`~katra.sessions.SessionEnd`.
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


async def _source_changed(connection: AsyncConnection, source: SourceRow) -> bool:
    """Whether the stored row of ``source`` changed after a login or a test
    login read it. The login reads the row before it sends requests to the
    provider. A turn-off, an edit or a removal can commit between the read
    and the write (ADRs 0139, 0154). The caller locks the ``install`` row
    first, and refuses the login."""
    t = sql_tables()
    stored = await source_rows(connection, t.identity_sources.c.id == source.id)
    return stored != [source]


async def _key_matches(connection: AsyncConnection, ciphertext: bytes | None) -> bool:
    """Whether ``ciphertext`` carries the key ID that the store holds; the
    first ciphertext writes its key ID (ADR 0153). The caller locks the
    ``install`` row first."""
    if ciphertext is None:
        return True
    t = sql_tables()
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
    t = sql_tables()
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


async def source_rows(
    connection: AsyncConnection, which: ColumnElement[bool] | None = None
) -> list[SourceRow]:
    """Each ``identity_sources`` row that ``which`` selects, with its group
    mapping: the passkey source first, then by name."""
    t = sql_tables()
    source = t.identity_sources.c
    query = select(t.identity_sources).order_by(
        ~is_passkey_source(), source.name, source.id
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
