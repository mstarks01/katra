"""The Link Codes of the account tables (ADR 0144)."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import (
    delete,
    exists,
    insert,
    select,
    update,
)

from katra.account_model import (
    LINK_CODE_LIFE,
    IssuedLinkCode,
    LinkCodeView,
    LinkStart,
    NewPasskey,
    digest,
    new_token,
)
from katra.account_rows import (
    Transaction,
    account_of,
    link_code_open,
    link_code_serves,
    lock_install,
    logs_in,
    passkey_principals,
    tables,
)
from katra.accounts import AccountRefusal
from katra.audit import (
    Actor,
    AuditEntry,
    AuditRow,
)
from katra.audit_records import append
from katra.passkeys import (
    NoWayIn,
    PasskeyLimit,
    credential_ids,
    keep_new_passkey,
    passkeys_of,
    remove_passkeys,
    user_handle,
)
from katra.sessions import end_sessions, new_session


class LinkCodes:
    """The LinkCodes store of the account tables."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def make_link_code(
        self, owner_id: str, actor: Actor
    ) -> tuple[IssuedLinkCode, list[AuditRow]] | AccountRefusal:
        """Make a Link Code for the person account ``owner_id`` (ADR 0144).

        The code is 256 random bits, and the store keeps only its digest. It
        expires after :data:`~katra.account_model.LINK_CODE_LIFE`. A code registers a passkey on
        the account's passkey Principal, or binds the OIDC identity of a
        Machine Account (:func:`~katra.account_rows.link_code_serves`), so a person of another
        source gets no code. A disabled account deletes its codes, so it gets
        none either.
        """
        t = tables()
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
            if not await connection.scalar(select(link_code_serves(owner_id))):
                return "no-passkey-account"
            if row.disabled_at is not None:
                return "account-disabled"
            await connection.execute(delete(t.link_codes).where(~link_code_open(now)))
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
        machine = not account_of(row).web_login
        return IssuedLinkCode(code=code, view=view, machine=machine), [made]

    async def revoke_link_code(
        self, owner_id: str, code_digest: str, actor: Actor
    ) -> list[AuditRow] | None:
        """Delete the Link Code ``code_digest`` of ``owner_id``, with its Audit
        Record, or ``None`` where the account holds no such code. The delete
        also removes each registration that uses it."""
        t = tables()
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
        t = tables()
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
                        link_code_open(datetime.now(UTC)),
                        t.principals.c.id.in_(passkey_principals()),
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            return LinkStart(
                digest=row.digest,
                credential_ids=tuple(
                    await credential_ids(
                        connection, t.passkeys.c.principal_id == row.id
                    )
                ),
                account_name=row.name,
                user_handle=user_handle(row.sub),
                passkeys=await passkeys_of(connection, row.id),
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

        The bound of :data:`~katra.account_model.MAX_PASSKEYS` counts the passkeys left after the
        removal. ``ends`` is the digest of the caller's earlier session, which
        this login ends.
        """
        t = tables()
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
                            link_code_open(datetime.now(UTC)),
                            t.principals.c.id.in_(passkey_principals()),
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
                account = account_of(row)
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
                rows += await remove_passkeys(
                    connection,
                    (t.passkeys.c.principal_id == row.principal_id)
                    & t.passkeys.c.id.in_(list(remove)),
                    who,
                )
                passkey_id, added = await keep_new_passkey(
                    connection, row.principal_id, passkey, who
                )
                rows += added
                if not await logs_in(connection, row.principal_id, rp_id):
                    raise NoWayIn
                await connection.execute(
                    update(t.principals)
                    .where(t.principals.c.id == row.principal_id)
                    .values(last_login_at=datetime.now(UTC))
                )
                if ends is not None:
                    rows += await end_sessions(
                        connection, t.sessions.c.id_sha256 == ends, who, "new-login"
                    )
                token, more = await new_session(
                    connection, account, row.principal_id, passkey_id, label, who
                )
        except PasskeyLimit:
            return "passkey-limit"
        except NoWayIn:
            return "no-way-in"
        return token, rows + more


#: Why the store refuses the use of a Link Code (ADR 0144). ``no-way-in``
#: names an account whose passkey Principal :func:`~katra.account_rows.way_in` refuses.
LinkCodeRefusal = Literal["no-link-code", "has-account", "passkey-limit", "no-way-in"]
