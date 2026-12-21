"""The Audit Record: a chained row and an OCSF line (ADR 0145)."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import contextmanager

import pytest
from sqlalchemy import select

from katra import log_lines
from katra.audit import (
    ENCODERS,
    OCSF_CLASSES,
    SERVICE,
    Actor,
    AuditEntry,
    AuditEvent,
    AuditFilter,
    chain_hash,
    emit,
)
from katra.brand import BRAND_NAME_VAR, DEFAULT_BRAND, DEFAULT_NAME, Brand
from katra.log_lines import JsonLines
from katra.sql_store import audit_records as audit_records_table
from katra.store_backends import build_store
from tests.factories import memory_store
from tests.sql_stores import sql_env


def written(store, *entries: AuditEntry):
    rows = []
    for entry in entries:
        rows += asyncio.run(store.account_tables.audit_records.audit(entry))
    return rows


def held(store):
    async def read():
        async with store._transaction() as connection:
            return (
                await connection.execute(select(audit_records_table).order_by("seq"))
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


@contextmanager
def app_brand(brand: Brand):
    """The lines written inside name ``brand`` as the app's Brand."""
    token = log_lines.LINE_BRAND.set(lambda: brand)
    try:
        yield
    finally:
        log_lines.LINE_BRAND.reset(token)


def test_the_line_names_the_stored_product_as_the_product_and_the_service():
    """Each name of the service in an OCSF event is the product name that the
    row stores, whatever Brand the formatter of the lines holds."""
    store = memory_store()
    swept = AuditEntry(event="audit_swept", outcome="allowed", actor=SERVICE)
    rows = written(store, ENTRY, swept)

    records = [
        logging.makeLogRecord({log_lines.AUDIT_EVENT: ENCODERS["ocsf"](row)})
        for row in rows
    ]
    for brand in (DEFAULT_BRAND, Brand("Acme Security", None)):
        with app_brand(brand):
            login, sweep = (
                json.loads(JsonLines().format(record)) for record in records
            )

        name = DEFAULT_NAME
        assert login["metadata"]["product"] == {"name": name, "vendor_name": name}
        assert login["service"] == {"name": name}
        assert sweep["actor"] == {"app_name": name}
        assert sweep["src_endpoint"] == {"svc_name": name}


def test_the_writer_hashes_each_column_but_the_two_hashes():
    """The writer and the check read the hashed fields in two places: the
    writer names them, and the check takes each stored column but the two
    hashes. The two sets are one set."""
    from datetime import UTC, datetime

    from katra.audit import audit_fields

    hashed = audit_fields(1, datetime.now(UTC), DEFAULT_NAME, ENTRY)
    assert set(hashed) == {column.name for column in audit_records_table.c} - {
        "prev_hash",
        "hash",
    }


def test_each_event_has_an_ocsf_class():
    from typing import get_args

    assert set(OCSF_CLASSES) == set(get_args(AuditEvent))


def test_each_event_has_one_group_of_the_event_filter():
    """The event filter of the Audit page gives each event one group, names
    no other key, and shows no empty group."""
    from typing import get_args

    from webapp.audit_page import EVENT_GROUPS, event_groups

    assert set(EVENT_GROUPS) == set(get_args(AuditEvent))
    assert all(events for _, events in event_groups(DEFAULT_NAME))


def test_each_event_has_one_label():
    """The Audit page shows a label for each event, and the table names no key
    that is not an event."""
    from typing import get_args

    from webapp.audit_page import EVENT_LABELS

    assert set(EVENT_LABELS) == set(get_args(AuditEvent))
    assert all(label.strip() for label in EVENT_LABELS.values())


class _At:
    """A stand-in for ``datetime`` whose ``now`` is ``when``, so a test fixes
    the time that a module reads."""

    def __init__(self, when):
        self._when = when

    def now(self, tz=None):
        return self._when


@contextmanager
def at_time(monkeypatch, when):
    """Inside the block, the one writer gives each row the time ``when``."""
    import katra.audit_records

    with monkeypatch.context() as patched:
        patched.setattr(katra.audit_records, "datetime", _At(when))
        yield


def written_at(store, monkeypatch, when, *entries: AuditEntry):
    """Write ``entries`` through the one writer, each at the time ``when``."""
    with at_time(monkeypatch, when):
        return written(store, *entries)


def tampered(store, seq: int, **changes) -> None:
    """Change the row ``seq`` behind the writer's back: the trigger refuses an
    ``UPDATE``, so the test deletes the row and adds a changed copy."""
    from sqlalchemy import delete, insert

    async def run():
        async with store._transaction(writes=True) as connection:
            row = (
                await connection.execute(
                    select(audit_records_table).where(audit_records_table.c.seq == seq)
                )
            ).one()
            await connection.execute(
                delete(audit_records_table).where(audit_records_table.c.seq == seq)
            )
            await connection.execute(
                insert(audit_records_table).values({**row._mapping, **changes})
            )

    asyncio.run(run())


def checked(store, by="sweep"):
    return asyncio.run(store.account_tables.audit_records.check_audit(Actor(), by))


class TestTheChainCheck:
    def test_an_unchanged_chain_has_no_break(self):
        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY)
        assert checked(store) == (None, [])
        assert asyncio.run(store.account_tables.audit_records.audit_break()) is None

    def test_a_changed_row_breaks_the_chain_at_that_row(self, caplog):
        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY)
        tampered(store, 2, client_address="10.0.0.9")
        with caplog.at_level(logging.ERROR, logger="katra.audit_records"):
            broken, rows = checked(store, "page")
        assert broken == 2
        [row] = rows
        assert (row.entry.event, row.entry.outcome) == ("audit_chain_broken", "refused")
        assert row.entry.detail == {"seq": 2, "by": "page"}
        assert any("audit chain" in line.getMessage() for line in caplog.records)
        assert asyncio.run(store.account_tables.audit_records.audit_break()) == 2

    def test_a_removed_row_breaks_the_chain(self):
        from sqlalchemy import delete

        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY)

        async def remove(seq):
            async with store._transaction(writes=True) as connection:
                await connection.execute(
                    delete(audit_records_table).where(audit_records_table.c.seq == seq)
                )

        asyncio.run(remove(3))
        assert checked(store)[0] == 3, "the last row is gone"
        asyncio.run(remove(1))
        assert checked(store)[0] == 1, "the first row is gone"

    def test_a_clean_check_from_the_page_clears_the_banner(self):
        store = memory_store()
        written(store, ENTRY, ENTRY)
        tampered(store, 2, event="logout")
        assert checked(store)[0] == 2
        tampered(store, 2, event="login")
        assert checked(store, "page") == (None, [])
        assert asyncio.run(store.account_tables.audit_records.audit_break()) is None

    def test_a_clean_check_of_the_sweep_keeps_the_banner(self):
        """Only an administrator clears a break (ruling R2)."""
        store = memory_store()
        written(store, ENTRY, ENTRY)
        tampered(store, 2, event="logout")
        assert checked(store, "page")[0] == 2
        tampered(store, 2, event="login")
        assert checked(store, "sweep") == (None, [])
        assert asyncio.run(store.account_tables.audit_records.audit_break()) == 2

    def test_a_break_that_stays_writes_its_row_and_its_line_once(self, caplog):
        """A break writes its row again only where it moves (ruling R1)."""
        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY)
        tampered(store, 3, event="logout")
        with caplog.at_level(logging.ERROR, logger="katra.audit_records"):
            assert len(checked(store)[1]) == 1
            assert checked(store) == (3, [])
            assert checked(store, "page") == (3, [])
            tampered(store, 2, event="logout")
            broken, [row] = checked(store)
        assert broken == 2
        assert row.entry.detail == {"seq": 2, "by": "sweep"}
        assert (
            len([line for line in caplog.records if "chain" in line.getMessage()]) == 2
        )
        assert asyncio.run(store.account_tables.audit_records.audit_break()) == 2


def recorded(store, after=None):
    """An :class:`~katra.audit_records.AuditRecords` over the database of
    ``store`` that notes whether each transaction it opens writes.
    ``after(n)`` runs after the ``n``-th transaction ends."""
    from contextlib import asynccontextmanager

    from katra.audit_records import AuditRecords

    opened: list[bool] = []

    @asynccontextmanager
    async def transaction(*, writes=False):
        opened.append(writes)
        async with store._transaction(writes=writes) as connection:
            yield connection
        if after is not None:
            await after(len(opened))

    return AuditRecords(transaction), opened


class TestTheShapeOfTheChainCheck:
    """The check reads the chain in short reads with no lock, so a write
    waits for no full scan (ADR 0145)."""

    @pytest.fixture(autouse=True)
    def two_rows_a_read(self, monkeypatch):
        import katra.audit_records

        monkeypatch.setattr(katra.audit_records, "CHECK_BATCH", 2)

    def test_a_clean_check_of_the_sweep_only_reads(self):
        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY, ENTRY, ENTRY)
        records, opened = recorded(store)
        assert asyncio.run(records.check_audit(Actor(), "sweep")) == (None, [])
        assert opened == [False] * 4, "the head, then three reads of two rows"

    def test_a_clean_check_of_the_page_writes_once_after_its_reads(self):
        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY, ENTRY, ENTRY)
        records, opened = recorded(store)
        assert asyncio.run(records.check_audit(Actor(), "page")) == (None, [])
        assert opened == [False] * 4 + [True]

    def test_a_row_written_during_the_check_is_past_the_head(self):
        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY)

        async def write(n):
            if n == 2:
                await store.account_tables.audit_records.audit(ENTRY)

        records, _ = recorded(store, write)
        assert asyncio.run(records.check_audit(Actor(), "page")) == (None, [])
        assert [row.seq for row in held(store)] == [1, 2, 3, 4]

    def test_a_sweep_during_the_check_is_no_break(self, monkeypatch):
        """The reads miss the rows that the sweep deleted; the check under the
        lock reads the chain again and finds it whole."""
        from datetime import UTC, datetime, timedelta

        store = memory_store()
        now = datetime.now(UTC)
        written_at(store, monkeypatch, now - timedelta(days=400), ENTRY, ENTRY)
        written(store, ENTRY)

        async def sweep(n):
            if n == 1:
                await store.account_tables.audit_records.sweep_audit(
                    now - timedelta(days=365)
                )

        records, _ = recorded(store, sweep)
        assert asyncio.run(records.check_audit(Actor(), "sweep")) == (None, [])
        assert asyncio.run(store.account_tables.audit_records.audit_break()) is None

    def test_a_break_that_stays_is_read_once(self, monkeypatch):
        """With no sweep between the reads and the lock, the reads are exact:
        the check takes the lock once and does not read the chain again."""
        import katra.audit_records

        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY, ENTRY, ENTRY)
        tampered(store, 3, event="logout")
        assert checked(store)[0] == 3
        scans = []
        scan = katra.audit_records._first_break

        async def counted(read):
            scans.append(read)
            return await scan(read)

        monkeypatch.setattr(katra.audit_records, "_first_break", counted)
        records, opened = recorded(store)
        assert asyncio.run(records.check_audit(Actor(), "sweep")) == (3, [])
        assert opened == [False] * 3 + [True], "the head, two reads, the lock"
        assert len(scans) == 1

    def test_a_page_check_keeps_a_break_set_during_its_reads(self):
        """Another process stores a break after the reads of a clean check from
        the page; that check does not clear it."""
        from sqlalchemy import update

        from katra.sql_store import install

        store = memory_store()
        written(store, ENTRY, ENTRY, ENTRY)

        async def store_a_break(n):
            if n == 3:
                async with store._transaction(writes=True) as connection:
                    await connection.execute(update(install).values(audit_break_seq=2))

        records, _ = recorded(store, store_a_break)
        assert asyncio.run(records.check_audit(Actor(), "page")) == (2, [])
        assert asyncio.run(store.account_tables.audit_records.audit_break()) == 2


class TestTheRetentionSweep:
    def test_the_sweep_deletes_the_old_rows_and_keeps_the_last_hash(self, monkeypatch):
        from datetime import UTC, datetime, timedelta

        store = memory_store()
        now = datetime.now(UTC)
        old = written_at(store, monkeypatch, now - timedelta(days=400), ENTRY, ENTRY)
        [new] = written(store, ENTRY)
        [swept] = asyncio.run(
            store.account_tables.audit_records.sweep_audit(now - timedelta(days=365))
        )
        assert swept.entry.event == "audit_swept"
        assert swept.entry.detail == {
            "deleted": 2,
            "last_seq": old[-1].seq,
            "last_hash": old[-1].hash,
        }
        assert [row.seq for row in held(store)] == [new.seq, swept.seq]
        assert checked(store) == (None, []), "the check starts from the sweep row"

    def test_a_sweep_with_nothing_to_delete_writes_no_row(self):
        from datetime import UTC, datetime, timedelta

        store = memory_store()
        written(store, ENTRY)
        assert (
            asyncio.run(
                store.account_tables.audit_records.sweep_audit(
                    datetime.now(UTC) - timedelta(days=365)
                )
            )
            == []
        )
        assert len(held(store)) == 1

    def test_a_second_sweep_starts_the_check_from_the_newest_sweep_row(
        self, monkeypatch
    ):
        from datetime import UTC, datetime, timedelta

        store = memory_store()
        now = datetime.now(UTC)
        written_at(store, monkeypatch, now - timedelta(days=500), ENTRY)
        written_at(store, monkeypatch, now - timedelta(days=400), ENTRY)
        asyncio.run(
            store.account_tables.audit_records.sweep_audit(now - timedelta(days=450))
        )
        asyncio.run(
            store.account_tables.audit_records.sweep_audit(now - timedelta(days=365))
        )
        assert checked(store) == (None, [])


class TestTheAuditRetentionSetting:
    """``KATRA_AUDIT_RETENTION_DAYS`` keeps a row 365 days by default (ADR 0145)."""

    def test_unset_keeps_a_row_365_days(self):
        from katra.store_backends import audit_retention_days

        assert audit_retention_days({}) == 365

    def test_a_whole_number_of_days(self):
        from katra.store_backends import audit_retention_days

        assert audit_retention_days({"KATRA_AUDIT_RETENTION_DAYS": "30"}) == 30

    @pytest.mark.parametrize("value", ["", "0", "-1", "x", "36501"])
    def test_a_value_that_is_not_a_period_stops_the_start(self, value):
        from katra.store_backends import audit_retention_days
        from katra.store_settings import StoreConfigError

        with pytest.raises(StoreConfigError, match="KATRA_AUDIT_RETENTION_DAYS"):
            audit_retention_days({"KATRA_AUDIT_RETENTION_DAYS": value})


def swept_in_lifespan(store, env, done) -> None:
    """Run the store's lifespan until ``done(store)`` is true after a pass."""
    from katra.store_backends import store_lifespan

    async def run():
        async with store_lifespan(store, env, "web"):
            for _ in range(500):
                if await done(store):
                    return
                await asyncio.sleep(0.01)
        raise AssertionError("no sweep pass ended")

    asyncio.run(run())


class TestTheSweepOfTheLifespan:
    def test_a_pass_deletes_the_rows_past_the_audit_retention(self, monkeypatch):
        from datetime import UTC, datetime, timedelta

        store = memory_store()
        written_at(store, monkeypatch, datetime.now(UTC) - timedelta(days=40), ENTRY)
        written(store, ENTRY)

        async def swept(store):
            rows = await store.account_tables.audit_records.audit_rows(
                AuditFilter(
                    since=None,
                    until=None,
                    event=None,
                    outcome=None,
                    owner_id=None,
                    seq=None,
                ),
                10,
            )
            return [row.entry.event for row in rows] == ["login", "audit_swept"]

        swept_in_lifespan(store, {"KATRA_AUDIT_RETENTION_DAYS": "30"}, swept)

    def test_a_pass_checks_the_chain(self):
        store = memory_store()
        written(store, ENTRY, ENTRY)
        tampered(store, 1, event="logout")

        async def found(store):
            return await store.account_tables.audit_records.audit_break() == 1

        swept_in_lifespan(store, {}, found)


def settings_changed(actor: Actor = SERVICE) -> AuditEntry:
    return AuditEntry(
        event="settings_changed",
        outcome="allowed",
        actor=actor,
        detail={"changes": {}},
    )


def renamed(store, name: str, actor: Actor = SERVICE) -> list:
    """Save ``name`` as the stored display name, with its Audit Records."""
    settings = store.settings
    revision = asyncio.run(settings.revision())
    _, rows = asyncio.run(
        settings.save(revision, {BRAND_NAME_VAR: name}, entry=settings_changed(actor))
    )
    return rows


def noted(env: dict[str, str], **process_env: str) -> list:
    """The rows that the start of an app writes on the store of ``env``,
    built from a process environment that also holds ``process_env``."""
    store = build_store({**env, **process_env})
    try:
        return asyncio.run(store.account_tables.audit_records.note_brand())
    finally:
        asyncio.run(store.close())


class TestTheProductName:
    """Each Audit Record stores the product name in force at its write
    (#2734)."""

    def test_each_row_keeps_the_name_of_its_write_across_a_rename(self):
        store = memory_store()
        written(store, ENTRY)
        renamed(store, "Acme Security")
        written(store, ENTRY)

        stored = [(row.event, row.product_name) for row in held(store)]
        assert stored == [
            ("login", DEFAULT_NAME),
            ("brand_changed", "Acme Security"),
            ("settings_changed", "Acme Security"),
            ("login", "Acme Security"),
        ]
        assert checked(store, "page") == (None, [])

    def test_a_changed_stored_name_breaks_the_chain_at_that_row(self):
        store = memory_store()
        written(store, ENTRY, ENTRY)
        tampered(store, 1, product_name="Acme Security")
        assert checked(store)[0] == 1

    def test_the_line_at_the_write_and_the_stored_row_name_one_product(self, caplog):
        """The line that the writer's rows give and the line of the row that
        the table stores are one line, while the app holds another Brand."""
        from katra.audit import stored_row

        store = memory_store()
        renamed(store, "Acme Security")
        rows = written(store, ENTRY)
        with caplog.at_level(logging.INFO, logger="katra.audit"):
            emit(rows)
        [record] = caplog.records
        with app_brand(Brand("Other Name", None)):
            live = json.loads(JsonLines().format(record))

        stored = ENCODERS["ocsf"](stored_row(held(store)[-1]._mapping))
        assert live == json.loads(json.dumps(stored))
        assert live["metadata"]["product"]["name"] == "Acme Security"

    def test_the_process_environment_overrides_the_stored_name(self):
        store = memory_store(**{BRAND_NAME_VAR: "Env Name"})
        renamed(store, "Acme Security")
        [row] = written(store, ENTRY)
        assert row.product == "Env Name"

    def test_two_stores_of_one_process_each_name_their_own_product(self):
        """Each store reads the override from the process environment that it
        was built from, so a second store changes no row of the first."""
        acme = memory_store(**{BRAND_NAME_VAR: "Acme Security"})
        other = memory_store(**{BRAND_NAME_VAR: "Other Name"})

        [first] = written(acme, ENTRY)
        [second] = written(other, ENTRY)
        [third] = written(acme, ENTRY)

        assert [row.product for row in (first, second, third)] == [
            "Acme Security",
            "Other Name",
            "Acme Security",
        ]

    def test_a_refused_override_reads_as_the_default_and_writes_no_line(self, caplog):
        store = memory_store(**{BRAND_NAME_VAR: "<b>Acme</b>"})
        with caplog.at_level(logging.ERROR, logger="katra.brand"):
            [row] = written(store, ENTRY)
        assert row.product == DEFAULT_NAME
        assert caplog.records == []

    def test_a_save_writes_the_change_before_its_settings_record(self):
        store = memory_store()
        admin = Actor(owner_id="a1", name="Ada")
        rows = renamed(store, "Acme Security", admin)

        assert [(row.entry.event, row.product) for row in rows] == [
            ("brand_changed", "Acme Security"),
            ("settings_changed", "Acme Security"),
        ]
        change = rows[0].entry
        assert change.actor == admin
        assert change.detail == {"old": DEFAULT_NAME, "new": "Acme Security"}

    def test_a_save_that_keeps_the_name_writes_no_change(self):
        store = memory_store()
        renamed(store, "Acme Security")
        rows = renamed(store, "Acme Security")
        assert [row.entry.event for row in rows] == ["settings_changed"]

    def test_a_save_under_an_override_writes_no_change(self):
        store = memory_store(**{BRAND_NAME_VAR: "Env Name"})
        rows = renamed(store, "Acme Security")
        assert [row.entry.event for row in rows] == ["settings_changed"]

    def test_a_start_with_another_name_writes_one_change(self, tmp_path):
        env = sql_env(tmp_path)
        store = build_store(env)
        written(store, ENTRY)

        [row] = noted(env, **{BRAND_NAME_VAR: "Env Name"})
        assert (row.entry.event, row.entry.actor, row.product) == (
            "brand_changed",
            SERVICE,
            "Env Name",
        )
        assert row.entry.detail == {"old": DEFAULT_NAME, "new": "Env Name"}
        assert noted(env, **{BRAND_NAME_VAR: "Env Name"}) == []
        assert checked(store, "page") == (None, [])

    def test_a_start_with_no_record_writes_none(self, tmp_path):
        env = sql_env(tmp_path)
        assert noted(env) == []
        assert noted(env, **{BRAND_NAME_VAR: "Env Name"}) == []
        assert held(build_store(env)) == []
