"""The Audit Records of the account tables (ADR 0145).

:func:`append` is the one writer of ``audit_records``. Each store method that
changes the account tables writes its records with it, in the transaction of
the change, so a change and its Audit Record commit together, and returns the
rows. The caller writes their lines with :func:`~katra.audit.emit` after the
commit.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import UTC, datetime
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from katra.account_rows import Transaction, lock_install, sql_tables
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

logger = logging.getLogger(__name__)


async def append(connection: AsyncConnection, entry: AuditEntry) -> AuditRow:
    """Add ``entry`` to the chain, in the caller's write transaction.

    The lock on the ``install`` row makes two writers take turns on the
    chain. On SQLite the write transaction already holds the database's
    write lock.
    """
    t = sql_tables()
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
    t = sql_tables()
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
    terms: list[ColumnElement[bool]] = []
    if where.since is not None:
        terms.append(records.c.time >= where.since)
    if where.until is not None:
        terms.append(records.c.time < where.until)
    if where.event is not None:
        terms.append(records.c.event == where.event)
    if where.outcome is not None:
        terms.append(records.c.outcome == where.outcome)
    if where.owner_id is not None:
        terms.append(records.c.owner_id == where.owner_id)
    if where.seq is not None:
        terms.append(records.c.seq == where.seq)
    return terms


class AuditRecords:
    """The AuditRecords store of the account tables."""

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
        records = sql_tables().audit_records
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
        t = sql_tables()
        async with self._transaction() as connection:
            head = await connection.execute(select(t.install.c.audit_seq))
        return int(head.scalar_one())

    async def audit_batch(
        self, where: AuditFilter, after: int, through: int, limit: int
    ) -> list[AuditRow]:
        """The first ``limit`` rows that ``where`` selects with a sequence
        number above ``after`` and at most ``through``, in the order of the
        chain, in one short read."""
        records = sql_tables().audit_records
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
        t = sql_tables()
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
        t = sql_tables()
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
        t = sql_tables()
        async with self._transaction() as connection:
            return await connection.scalar(select(t.install.c.audit_break_seq))
