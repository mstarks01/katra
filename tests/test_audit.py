"""The Audit Record: a chained row and an OCSF line (ADR 0145)."""

from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import select

from katra.audit import (
    OCSF_CLASSES,
    Actor,
    AuditEntry,
    AuditEvent,
    chain_hash,
    emit,
)
from katra.log_lines import JsonLines
from katra.sql_store import audit_records
from tests.factories import memory_store


def written(store, *entries: AuditEntry):
    rows = []
    for entry in entries:
        rows += asyncio.run(store.accounts.audit(entry))
    return rows


def held(store):
    async def read():
        async with store._transaction() as connection:
            return (
                await connection.execute(select(audit_records).order_by("seq"))
            ).all()

    return asyncio.run(read())


ENTRY = AuditEntry(
    event="login",
    outcome="allowed",
    actor=Actor(owner_id="a1", name="Ada", client_address="127.0.0.1"),
)


def test_each_row_holds_the_hash_of_the_row_before_it():
    store = memory_store()
    first, second = written(store, ENTRY, ENTRY)
    assert first.prev_hash == "0" * 64, "the install row starts the chain"
    assert second.prev_hash == first.hash
    rows = held(store)
    assert [row.seq for row in rows] == [1, 2]
    for row in rows:
        fields = {
            name: getattr(row, name)
            for name in row._mapping
            if name not in {"prev_hash", "hash"}
        }
        fields["time"] = row.time.isoformat()
        assert chain_hash(row.prev_hash, fields) == row.hash


def test_the_line_is_an_ocsf_event_with_the_time_first(caplog):
    store = memory_store()
    rows = written(store, ENTRY)
    with caplog.at_level(logging.INFO, logger="katra.audit"):
        emit(rows)
    [record] = caplog.records
    line = json.loads(JsonLines().format(record))
    assert next(iter(line)) == "time_dt"
    assert line["metadata"]["version"] == "1.10.0"
    assert line["class_uid"] == 3002
    assert line["unmapped"]["hash"] == rows[0].hash
    assert line["actor"]["user"]["uid"] == "a1"


def test_each_event_has_an_ocsf_class():
    from typing import get_args

    assert set(OCSF_CLASSES) == set(get_args(AuditEvent))
