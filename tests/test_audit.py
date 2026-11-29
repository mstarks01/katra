"""The Audit Record: a chained row and an OCSF line (ADR 0145)."""

from __future__ import annotations

import ast
import asyncio
import json
import logging
from pathlib import Path

import pytest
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

REPO_ROOT = Path(__file__).resolve().parents[1]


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


def _changes_the_audit_table(node: ast.AST) -> bool:
    """``update(audit_records)``, ``delete(audit_records)`` or SQL text that
    updates or deletes a row of the table."""
    match node:
        case ast.Call(
            func=ast.Name(id="update" | "delete"),
            args=[ast.Name(id="audit_records"), *_],
        ):
            return True
        case ast.Constant(value=str(text)):
            upper = text.upper()
            return "AUDIT_RECORDS" in upper and (
                "DELETE FROM" in upper or upper.lstrip().startswith("UPDATE")
            )
    return False


@pytest.mark.lint
def test_no_code_updates_or_deletes_an_audit_record():
    """Only the writer adds rows, and a database trigger refuses each update.
    The retention sweep of a later build is the only other writer."""
    found = []
    for root in ("src", "webapp"):
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            found += [
                f"{path.relative_to(REPO_ROOT)}:{node.lineno}"
                for node in ast.walk(tree)
                if _changes_the_audit_table(node)
            ]
    assert found == []
