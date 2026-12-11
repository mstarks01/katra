"""The Audit page, its export and its chain check, through the routes of the
web app (ADR 0145).

The ``web`` fixture logs the client in as the seeded administrator
``operator``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from katra.audit import ENCODERS, Actor, AuditEntry, stored_row
from katra.brand import BRAND_NAME_VAR, DEFAULT_NAME
from katra.frameworks import PACKAGES
from katra.sql_store import audit_records as audit_records_table
from tests import test_machine_accounts
from tests.test_administration import act_as
from tests.test_audit import ENTRY, renamed, tampered, written, written_at
from tests.test_login import rows
from tests.test_machine_accounts import SAME_ORIGIN
from tests.test_webapp import tiers  # noqa: F401

#: The web app over a new store, logged in as the administrator ``operator``.
web = test_machine_accounts.web

#: The folder of the web app's pages and scripts.
WEBAPP = Path(__file__).resolve().parents[1] / "webapp"

#: Each route of the Audit page, with its method.
AUDIT_ROUTES = [
    ("GET", "/audit"),
    ("GET", "/audit/records"),
    ("GET", "/audit/export.jsonl"),
    ("POST", "/audit/check"),
]


def reads(store) -> list[dict]:
    """The detail of each ``audit_read`` row."""
    found = rows(
        store,
        select(audit_records_table.c.detail).where(
            audit_records_table.c.event == "audit_read"
        ),
    )
    return [json.loads(row.detail) for row in found]


def records(client, **query) -> dict:
    answer = client.get("/audit/records", params=query)
    assert answer.status_code == 200, answer.text
    return answer.json()


class TestTheGuard:
    @pytest.mark.parametrize(("method", "path"), AUDIT_ROUTES)
    def test_a_member_is_refused_and_writes_no_read(self, web, method, path):
        client, store = web
        act_as(client, store, "member-1")
        answer = client.request(method, path, headers=SAME_ORIGIN)
        assert answer.status_code == 403
        assert reads(store) == []

    @pytest.mark.parametrize(("method", "path"), AUDIT_ROUTES)
    def test_each_request_of_an_administrator_writes_a_row(self, web, method, path):
        client, store = web
        answer = client.request(method, path, headers=SAME_ORIGIN)
        assert answer.status_code == 200, answer.text
        [detail] = reads(store)
        assert detail["route"] == path

    def test_the_check_needs_a_same_origin_request(self, web):
        client, store = web
        assert client.post("/audit/check").status_code == 403
        assert reads(store) == []

    def test_the_page_holds_the_list_the_filters_and_the_check(self, web):
        client, _ = web
        page = client.get("/audit", headers={"Accept": "text/html"})
        assert 'id="audit-list"' in page.text
        assert 'id="audit-check"' in page.text
        assert 'id="audit-export"' in page.text

    def test_the_sidebar_links_the_audit_page_for_an_administrator_only(self, web):
        client, store = web
        assert 'href="/audit"' in client.get("/accounts").text
        act_as(client, store, "member-1")
        assert 'href="/audit"' not in client.get("/files").text


class TestTheList:
    def test_the_list_opens_on_the_last_24_hours(self, web, monkeypatch):
        client, store = web
        now = datetime.now(UTC)
        written_at(store, monkeypatch, now - timedelta(hours=25), ENTRY)
        [recent] = written(store, ENTRY)
        listed = records(client, event="login")
        assert [row["seq"] for row in listed["records"]] == [recent.seq]
        since = datetime.fromisoformat(listed["since"])
        assert (
            timedelta(hours=23, minutes=59)
            < now - since
            < timedelta(hours=24, minutes=1)
        )

    def test_the_filters_select_the_rows(self, web, monkeypatch):
        client, store = web
        now = datetime.now(UTC)
        [old] = written_at(store, monkeypatch, now - timedelta(days=3), ENTRY)
        written(
            store,
            AuditEntry(event="logout", outcome="allowed", actor=Actor(owner_id="b2")),
        )
        since = (now - timedelta(days=4)).isoformat()
        until = (now - timedelta(days=2)).isoformat()
        assert [
            row["seq"] for row in records(client, since=since, until=until)["records"]
        ] == [old.seq]
        assert {
            row["event"]
            for row in records(client, since=since, event="logout")["records"]
        } == {"logout"}
        assert {
            row["owner_id"]
            for row in records(client, since=since, account="a1")["records"]
        } == {"a1"}
        assert records(client, since=since, outcome="refused")["records"] == []

    def test_a_record_filter_selects_its_one_record_at_any_age(self, web, monkeypatch):
        client, store = web
        [old] = written_at(
            store, monkeypatch, datetime.now(UTC) - timedelta(days=3), ENTRY
        )
        written(store, ENTRY)
        listed = records(client, record=str(old.seq))
        assert [row["seq"] for row in listed["records"]] == [old.seq]
        assert listed["since"] is None
        assert records(client, record="2147483647")["records"] == []

    def test_a_record_filter_writes_its_read(self, web):
        client, store = web
        [row] = written(store, ENTRY)
        records(client, record=str(row.seq))
        assert reads(store) == [
            {"route": "/audit/records", "filter": {"record": row.seq}}
        ]

    def test_a_row_shows_its_fields_and_hashes(self, web):
        client, store = web
        [row] = written(store, ENTRY)
        [shown] = [
            listed for listed in records(client)["records"] if listed["seq"] == row.seq
        ]
        assert (shown["name"], shown["client_address"]) == ("Ada", "127.0.0.1")
        assert (shown["prev_hash"], shown["hash"]) == (row.prev_hash, row.hash)

    def test_a_row_shows_the_label_of_its_event_and_the_name_of_its_framework(
        self, web
    ):
        client, store = web
        [row] = written(
            store,
            AuditEntry(
                event="restriction_removed",
                outcome="allowed",
                actor=Actor(owner_id="a1"),
                detail={"framework": "asvs"},
            ),
        )
        [shown] = [
            listed for listed in records(client)["records"] if listed["seq"] == row.seq
        ]
        assert (shown["event"], shown["event_label"]) == (
            "restriction_removed",
            "Framework Restriction removed",
        )
        assert shown["framework_name"] == PACKAGES["asvs"].display_name

    @pytest.mark.parametrize(
        "query",
        [
            {"since": "yesterday"},
            {"since": "2026-11-01T00:00:00"},
            {"event": "drop_table"},
            {"outcome": "maybe"},
            {"account": "a b"},
            {"extra": "1"},
            {"event": ["login", "logout"]},
            {"record": ""},
            {"record": "abc"},
            {"record": "0"},
            {"record": "-1"},
            {"record": "+1"},
            {"record": " 1"},
            {"record": "01"},
            {"record": "1.0"},
            {"record": "1_000"},
            {"record": "\u0661"},
            {"record": "1\n"},
            {"record": "2147483648"},
            {"record": ["1", "2"]},
        ],
    )
    def test_a_filter_that_is_not_valid_is_refused(self, web, query):
        client, store = web
        answer = client.get("/audit/records", params=query)
        assert answer.status_code == 400
        assert "message" in answer.json()
        assert reads(store) == [{"route": "/audit/records", "reason": "bad-filter"}]

    def test_the_form_has_a_field_for_each_key_of_the_query(self):
        """``FIELDS`` in ``audit.js`` maps each key of the server's query to
        its form field, so the form shows and sends each filter of a URL."""
        from webapp.audit_page import _Query

        script = (WEBAPP / "static/audit.js").read_text(encoding="utf-8")
        page = (WEBAPP / "audit.html").read_text(encoding="utf-8")
        fields = dict(re.findall(r'\["(\w+)", "(filter-[\w-]+)"', script))
        assert set(fields) == set(_Query.model_fields)
        assert all(f'id="{field}"' in page for field in fields.values())


class TestTheExport:
    def test_the_export_gives_the_filtered_rows_through_the_ocsf_encoder(self, web):
        client, store = web
        written(store, ENTRY, ENTRY)
        answer = client.get("/audit/export.jsonl", params={"event": "login"})
        assert answer.status_code == 200
        assert answer.headers["content-type"].startswith("application/jsonl")
        assert "attachment" in answer.headers["content-disposition"]
        lines = [json.loads(line) for line in answer.text.splitlines()]
        held = rows(
            store,
            select(audit_records_table)
            .where(audit_records_table.c.event == "login")
            .order_by(audit_records_table.c.seq),
        )
        assert lines == [
            json.loads(json.dumps(ENCODERS["ocsf"](stored_row(row._mapping))))
            for row in held
        ]
        assert lines[1]["unmapped"]["prev_hash"] == lines[0]["unmapped"]["hash"]

    def test_the_export_names_the_product_of_each_record_at_its_write(self, web):
        """A record from before a rename keeps the name before the rename."""
        client, store = web
        written(store, ENTRY)
        renamed(store, "Acme Security")
        written(store, ENTRY)
        answer = client.get("/audit/export.jsonl", params={"event": "login"})
        names = [
            json.loads(line)["metadata"]["product"]["name"]
            for line in answer.text.splitlines()
        ]
        assert names[-2:] == [DEFAULT_NAME, "Acme Security"]

    def test_the_export_gives_the_one_record_of_a_record_filter(self, web):
        client, store = web
        [row, _] = written(store, ENTRY, ENTRY)
        answer = client.get("/audit/export.jsonl", params={"record": row.seq})
        [line] = answer.text.splitlines()
        assert json.loads(line)["unmapped"]["hash"] == row.hash

    def test_the_export_reads_the_rows_in_batches(self, web, monkeypatch):
        import webapp.audit_page

        client, store = web
        written(store, ENTRY, ENTRY, ENTRY, ENTRY, ENTRY)
        whole = client.get("/audit/export.jsonl", params={"event": "login"}).text
        batches = []
        read = store.account_tables.audit_records.audit_batch

        async def counted(*args, **kwargs):
            found = await read(*args, **kwargs)
            batches.append(len(found))
            return found

        monkeypatch.setattr(webapp.audit_page, "EXPORT_BATCH", 2)
        monkeypatch.setattr(store.account_tables.audit_records, "audit_batch", counted)
        answer = client.get("/audit/export.jsonl", params={"event": "login"})
        assert answer.text == whole
        assert len(whole.splitlines()) == 5
        assert batches == [2, 2, 1, 0]

    def test_the_export_ends_at_the_head_it_read_first(self, web, monkeypatch):
        """A row written while the export streams is past its head."""
        import webapp.audit_page

        client, store = web
        written(store, ENTRY, ENTRY, ENTRY)
        read = store.account_tables.audit_records.audit_batch
        later = []

        async def write_then_read(*args, **kwargs):
            if not later:
                later.extend(
                    row.seq
                    for row in await store.account_tables.audit_records.audit(ENTRY)
                )
            return await read(*args, **kwargs)

        monkeypatch.setattr(webapp.audit_page, "EXPORT_BATCH", 2)
        monkeypatch.setattr(
            store.account_tables.audit_records, "audit_batch", write_then_read
        )
        answer = client.get("/audit/export.jsonl", params={"event": "login"})
        assert len(answer.text.splitlines()) == 3


class TestTheChainCheck:
    def test_a_check_of_an_unchanged_chain_finds_no_break(self, web):
        client, store = web
        written(store, ENTRY)
        answer = client.post("/audit/check", headers=SAME_ORIGIN)
        assert answer.json() == {"broken_at": None}

    def test_a_changed_row_shows_a_banner_to_each_administrator(self, web, caplog):
        client, store = web
        [row] = written(store, ENTRY)
        tampered(store, row.seq, account_name="Mallory")
        with caplog.at_level("ERROR"):
            answer = client.post("/audit/check", headers=SAME_ORIGIN)
        assert answer.json() == {"broken_at": row.seq}
        assert any("audit chain breaks" in line.getMessage() for line in caplog.records)
        assert "audit_chain_broken" in [
            found.event for found in rows(store, select(audit_records_table.c.event))
        ]
        for path in ("/audit", "/accounts", "/settings"):
            page = client.get(path, headers={"Accept": "text/html"}).text
            assert f"record {row.seq}" in page, path
        act_as(client, store, "admin-2", role="administrator")
        assert f"record {row.seq}" in client.get("/accounts").text

    def test_a_second_check_while_one_runs_is_refused(self, web, monkeypatch):
        import asyncio

        client, store = web
        second = []

        async def slow(actor, by):
            if not second:
                second.append(None)
                second[0] = await asyncio.to_thread(
                    client.post, "/audit/check", headers=SAME_ORIGIN
                )
            return None, []

        monkeypatch.setattr(store.account_tables.audit_records, "check_audit", slow)
        assert client.post("/audit/check", headers=SAME_ORIGIN).status_code == 200
        [refused] = second
        assert refused.status_code == 409
        assert "message" in refused.json()
        assert reads(store) == [
            {"route": "/audit/check"},
            {"route": "/audit/check", "reason": "check-running"},
        ]


class TestTheBrandChange:
    """A change of the product name writes a ``brand_changed`` Audit Record
    (#2734)."""

    def changes(self, app) -> list[tuple[str, dict]]:
        return [
            (row.entry.actor.owner_id, dict(row.entry.detail))
            for row in app.records()
            if row.entry.event == "brand_changed"
        ]

    def test_a_save_of_a_new_name_writes_the_change_and_the_settings(self, tmp_path):
        from tests.test_settings_save import App, save

        app = App(tmp_path)
        with app.client:
            saved = save(app.client, {"brand.name": "Acme Security"})
        assert saved.status_code == 200, saved.text
        events = [
            row.entry.event
            for row in app.records()
            if row.entry.event in ("brand_changed", "settings_changed")
        ]
        assert events == ["brand_changed", "settings_changed"]
        [(owner_id, detail)] = self.changes(app)
        assert owner_id is not None, "the administrator who saved"
        assert detail == {"old": DEFAULT_NAME, "new": "Acme Security"}

    def test_a_start_with_another_name_writes_one_change(self, tmp_path):
        """A record of a start under the default name, then a start on the
        same database with another name in the process environment."""
        from katra.store_backends import build_store
        from tests.sql_stores import sql_env
        from tests.test_settings_env import key_in
        from tests.test_settings_save import App

        database = tmp_path / "database"
        database.mkdir(mode=0o700)
        env = sql_env(database)
        written(build_store(env), ENTRY)
        process = {BRAND_NAME_VAR: "Acme Security"}
        key_in(tmp_path)
        app = App(tmp_path, store=build_store({**env, **process}), **process)
        with app.client:
            assert self.changes(app) == [
                (None, {"old": DEFAULT_NAME, "new": "Acme Security"})
            ]
            # The writer and the cell read one name in force.
            assert app.app.state.cell.brand.name == app.records()[-1].product

    def test_a_start_with_the_default_name_writes_none(self, tmp_path):
        from tests.test_settings_save import App

        app = App(tmp_path)
        written(app.store, ENTRY)
        with app.client:
            assert self.changes(app) == []
