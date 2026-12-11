"""The Deployment Settings that the Settings page edits, as rows of the job
store (ADRs 0150, 0153, 0154).

Each row of ``deployment_settings`` is keyed by its variable and holds a
value, or for a vendor key a ciphertext (:mod:`katra.secret_key`). The row
:data:`~katra.brand.LOGO_ROW` holds the logo, which is not a variable. The
``install`` row holds one revision number for all of them and the ID of the
secret key. :class:`SettingsRows` reads and writes them in the transactions
of :class:`~katra.sql_store.SqlJobStore`, so a change and its Audit Record
commit together.

The rules this module keeps:

* **A save names the revision that it read.** The transaction refuses it
  with :class:`SettingsConflict` where the revision changed, and otherwise
  increases the revision by one.
* **The first ciphertext writes the key ID.** Each later ciphertext write
  reads the stored key ID in its transaction and refuses with
  :class:`KeyMismatch` where it is not the ID of the encrypting key.
* **A save writes its other rows in its own transaction.** The save of the
  Frameworks page writes the carried frameworks and the restrictions
  together, or neither (ADR 0171).
* **A key change and a reset each run in one transaction** and write one
  Audit Record.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_rows import Transaction, sql_tables
from katra.audit import SERVICE, Actor, AuditEntry, AuditRow, brand_changed
from katra.audit_records import append, name_in_force
from katra.brand import LOGO_ROW
from katra.secret_key import (
    CIPHERTEXT_FIELD,
    CLIENT_SECRET_FIELD,
    SecretKey,
    decrypt,
    encrypt,
    key_id_of,
)

#: Other rows that one save writes in the transaction of the settings rows,
#: with their Audit Records (ADR 0171).
AlsoWrites = Callable[[AsyncConnection], Awaitable[list[AuditRow]]]


class SettingsConflict(Exception):
    """The settings revision changed after the caller read it."""


class KeyMismatch(Exception):
    """A ciphertext write whose key is not the key whose ID the store holds,
    or a write of the ciphertexts of more than one key."""


@dataclass(frozen=True)
class StoredSettings:
    """The settings rows of one revision, and the stored key ID."""

    revision: int
    #: The value of each row that holds no secret, by its variable.
    values: Mapping[str, str]
    #: The ciphertext of each row that holds a secret, by its variable.
    ciphertexts: Mapping[str, bytes]
    key_id: str | None
    #: The row of the logo (:data:`~katra.brand.LOGO_ROW`), which ``values``
    #: does not hold, or ``None``.
    logo: str | None


async def _locked_install(connection: AsyncConnection) -> Any:
    t = sql_tables()
    return (
        await connection.execute(
            select(t.install.c.settings_revision, t.install.c.secret_key_id)
            .where(t.install.c.id == 1)
            .with_for_update()
        )
    ).one()


class SettingsRows:
    """The settings rows of one ``sql`` store."""

    def __init__(self, transaction: Transaction) -> None:
        self._transaction = transaction

    async def revision(self) -> int:
        t = sql_tables()
        async with self._transaction() as connection:
            revision = await connection.scalar(select(t.install.c.settings_revision))
        if revision is None:
            raise RuntimeError("the store holds no install row")
        return int(revision)

    async def read(self) -> StoredSettings:
        """The rows, the revision and the key ID, from one transaction. The
        logo row goes to ``logo`` and not to ``values``."""
        t = sql_tables()
        async with self._transaction() as connection:
            head = (
                await connection.execute(
                    select(t.install.c.settings_revision, t.install.c.secret_key_id)
                )
            ).one()
            found = (await connection.execute(select(t.deployment_settings))).all()
        return StoredSettings(
            revision=head.settings_revision,
            values={
                row.key: row.value
                for row in found
                if row.value is not None and row.key != LOGO_ROW
            },
            ciphertexts={
                row.key: row.ciphertext for row in found if row.ciphertext is not None
            },
            key_id=head.secret_key_id,
            logo=next((row.value for row in found if row.key == LOGO_ROW), None),
        )

    async def save(
        self,
        revision: int,
        changes: Mapping[str, str | bytes | None],
        *,
        entry: AuditEntry | None,
        also: AlsoWrites | None = None,
    ) -> tuple[int, list[AuditRow]]:
        """Write ``changes`` and increase the revision, in one transaction,
        with the Audit Record ``entry``. Give the new revision and the rows.
        Where the changes change the product name in force, a
        ``brand_changed`` record with the actor of ``entry`` comes before
        ``entry``, so each record of the save stores the new name and follows
        the record of the change. A save with no ``entry`` writes no Audit
        Record, also no ``brand_changed`` record.

        A text value writes a value, a ``bytes`` value writes a ciphertext,
        and ``None`` deletes the row. Empty ``changes`` write no row and keep
        the revision. ``also`` writes other rows of one save in the same
        transaction, after the settings rows, and gives their Audit Records;
        an exception from it rolls back the whole transaction (ADR 0171).

        It raises :class:`SettingsConflict` where the stored revision is not
        ``revision``, and :class:`KeyMismatch` where the key ID that a
        ciphertext carries is not the stored one, or the ciphertexts carry
        more than one key ID. The first ciphertext writes the key ID that it
        carries.
        """
        t = sql_tables()
        table = t.deployment_settings
        key_ids = {
            key_id_of(value) for value in changes.values() if isinstance(value, bytes)
        }
        if len(key_ids) > 1:
            raise KeyMismatch()
        audit: list[AuditRow] = []
        async with self._transaction(writes=True) as connection:
            head = await _locked_install(connection)
            if head.settings_revision != revision:
                raise SettingsConflict()
            if changes:
                before = await name_in_force(connection)
                install_values: dict[str, Any] = {"settings_revision": revision + 1}
                for key_id in key_ids:
                    if head.secret_key_id is None:
                        install_values["secret_key_id"] = key_id
                    elif head.secret_key_id != key_id:
                        raise KeyMismatch()
                await connection.execute(
                    delete(table).where(table.c.key.in_(sorted(changes)))
                )
                written = [
                    {
                        "key": key,
                        "value": value if isinstance(value, str) else None,
                        "ciphertext": value if isinstance(value, bytes) else None,
                    }
                    for key, value in changes.items()
                    if value is not None
                ]
                if written:
                    await connection.execute(insert(table), written)
                await connection.execute(
                    update(t.install).where(t.install.c.id == 1).values(install_values)
                )
                revision += 1
                after = await name_in_force(connection)
                if entry is not None:
                    if after != before:
                        change = brand_changed(before, after, entry.actor)
                        audit.append(await append(connection, change))
                    audit.append(await append(connection, entry))
            if also is not None:
                audit += await also(connection)
        return revision, audit

    async def rotate(self, old: SecretKey, new: SecretKey) -> list[AuditRow]:
        """Re-encrypt each stored secret from ``old`` to ``new`` and write the
        new key ID, in one transaction with one Audit Record (ADR 0150). A
        store whose key ID is not the ID of ``old`` changes nothing. The
        settings revision stays."""
        t = sql_tables()
        settings, sources = t.deployment_settings, t.identity_sources
        async with self._transaction(writes=True) as connection:
            head = await _locked_install(connection)
            if head.secret_key_id != old.key_id:
                return []
            rows = (
                await connection.execute(
                    select(settings.c.key, settings.c.ciphertext).where(
                        settings.c.ciphertext.is_not(None)
                    )
                )
            ).all()
            for key, sealed in rows:
                plaintext = decrypt(old, key, CIPHERTEXT_FIELD, sealed)
                await connection.execute(
                    update(settings)
                    .where(settings.c.key == key)
                    .values(ciphertext=encrypt(new, key, CIPHERTEXT_FIELD, plaintext))
                )
            secrets = (
                await connection.execute(
                    select(sources.c.id, sources.c.client_secret).where(
                        sources.c.client_secret.is_not(None)
                    )
                )
            ).all()
            for source_id, sealed in secrets:
                plaintext = decrypt(old, source_id, CLIENT_SECRET_FIELD, sealed)
                await connection.execute(
                    update(sources)
                    .where(sources.c.id == source_id)
                    .values(
                        client_secret=encrypt(
                            new, source_id, CLIENT_SECRET_FIELD, plaintext
                        )
                    )
                )
            await connection.execute(
                update(t.install)
                .where(t.install.c.id == 1)
                .values(secret_key_id=new.key_id)
            )
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="secret_key_rotated",
                        outcome="allowed",
                        actor=SERVICE,
                        detail={"count": len(rows) + len(secrets)},
                    ),
                )
            ]

    async def reset_secrets(self, actor: Actor) -> list[AuditRow]:
        """Delete each vendor key and each client secret and the key ID, and
        increase the revision, in one transaction with one Audit Record
        (ADR 0153). The record names each cleared setting and holds no
        value."""
        t = sql_tables()
        settings, sources = t.deployment_settings, t.identity_sources
        async with self._transaction(writes=True) as connection:
            head = await _locked_install(connection)
            keys = (
                await connection.scalars(
                    select(settings.c.key)
                    .where(settings.c.ciphertext.is_not(None))
                    .order_by(settings.c.key)
                )
            ).all()
            await connection.execute(
                delete(settings).where(settings.c.ciphertext.is_not(None))
            )
            cleared = await connection.execute(
                update(sources)
                .where(sources.c.client_secret.is_not(None))
                .values(client_secret=None, secret_changed_at=None)
            )
            await connection.execute(
                update(t.install)
                .where(t.install.c.id == 1)
                .values(
                    secret_key_id=None, settings_revision=head.settings_revision + 1
                )
            )
            return [
                await append(
                    connection,
                    AuditEntry(
                        event="secrets_reset",
                        outcome="allowed",
                        actor=actor,
                        detail={
                            "vendor_keys": list(keys),
                            "client_secrets": cleared.rowcount,
                        },
                    ),
                )
            ]
