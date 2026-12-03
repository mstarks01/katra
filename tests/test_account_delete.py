"""The account delete, through the routes of the web app (ADRs 0143, 0154).

The ``web`` fixture logs the client in as the seeded administrator
``operator``. The account ``bob`` holds the work that a delete removes.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from katra.account_model import Actor, digest
from katra.audit import AuditEntry
from katra.sql_store import accounts as accounts_table
from katra.sql_store import api_keys, usage_rows
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import controls as controls_table
from katra.sql_store import jobs as jobs_table
from katra.sql_store import link_codes as link_codes_table
from katra.sql_store import owner_files as owner_files_table
from katra.sql_store import principals as principals_table
from katra.sql_store import sessions as sessions_table
from tests import test_identity_sources, test_machine_accounts, test_machine_link
from tests.factories import admit, in_thread, seed_login
from tests.test_administration import act_as
from tests.test_job_store import CONTROL_LIMITS, control, new_record, owner_file
from tests.test_login import rows, write
from tests.test_machine_accounts import SAME_ORIGIN, events
from tests.test_oidc_login import account_of, person_login, source_for_people
from tests.test_webapp import tiers  # noqa: F401
from webapp.login import SESSION_COOKIE

#: The web app over a new store, logged in as the administrator ``operator``.
web = test_machine_accounts.web

#: The fixtures of the OIDC tests: the local provider, a settings directory of
#: the test's own, the web app over both, and a Machine Account ``ci`` beside
#: an OIDC source that checks ``/v1`` tokens.
provider = test_identity_sources.provider
settings_dir = test_identity_sources.settings_dir
oidc_web = test_identity_sources.web
linked = test_machine_link.linked


def delete_account(client, owner_id: str, typed: object):
    return client.request(
        "DELETE", f"/accounts/{owner_id}", json={"jobs": typed}, headers=SAME_ORIGIN
    )


def seed_work(store, owner_id: str = "bob") -> list[str]:
    """Give ``owner_id`` two finished jobs, one Owner File and one Control,
    and return the job IDs."""
    job_ids = []
    for _ in range(2):
        record = new_record(owner_id)
        record.transition("running")
        record.transition("completed")
        asyncio.run(admit(store, record))
        job_ids.append(record.id)
    file, text = owner_file(owner_id)
    assert asyncio.run(store.add_file(file, text, limit=100)) == "added"
    held, texts = control(owner_id)
    added = asyncio.run(store.add_control(held, texts, limits=CONTROL_LIMITS))
    assert added == "added", added
    return job_ids


def object_keys(store) -> list[str]:
    async def listed() -> list[str]:
        return [key async for key, _ in store._objects.list()]

    return asyncio.run(listed())


def owned_by(store, table, owner_id: str = "bob") -> list:
    return rows(store, select(table).where(table.c.owner_id == owner_id))


class TestAnAccountDelete:
    def test_it_deletes_the_work_and_keeps_each_usage_row(self, web, caplog):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        job_ids = seed_work(store)
        client.cookies.set(SESSION_COOKIE, admin)
        caplog.set_level(logging.INFO, logger="katra.store_backends")
        deleted = delete_account(client, "bob", 2)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"session_ended": False}
        for table in (
            accounts_table,
            jobs_table,
            owner_files_table,
            controls_table,
            sessions_table,
        ):
            assert owned_by(store, table) == [], table.name
        assert sorted(row.job_id for row in owned_by(store, usage_rows)) == sorted(
            job_ids
        )
        assert [key for key in object_keys(store) if key.startswith("bob/")] == []
        lines = [record.getMessage() for record in caplog.records]
        for job_id in job_ids:
            assert any(
                job_id in line and "cause account-delete" in line for line in lines
            ), lines

    def test_each_audit_record_keeps_the_owner_id(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        bob = Actor(owner_id="bob", name="Bob")
        asyncio.run(
            store.account_tables.audit_records.audit(
                AuditEntry(event="login", outcome="allowed", actor=bob)
            )
        )
        client.cookies.set(SESSION_COOKIE, admin)
        before = owned_by(store, audit_records_table)
        assert delete_account(client, "bob", 0).status_code == 200
        assert owned_by(store, audit_records_table) == before
        [record] = rows(
            store,
            select(audit_records_table).where(
                audit_records_table.c.event == "account_deleted"
            ),
        )
        assert (record.owner_id, record.target_id, json.loads(record.detail)) == (
            "operator",
            "bob",
            {"jobs": 0, "sessions_ended": 1},
        )

    def test_it_ends_the_sessions_of_the_account(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        bob = act_as(client, store, "bob")
        client.cookies.set(SESSION_COOKIE, admin)
        assert delete_account(client, "bob", 0).status_code == 200
        client.cookies.set(SESSION_COOKIE, bob)
        ended = client.get("/workspace/runs")
        assert (ended.status_code, ended.json()["reason"]) == (401, "session-ended")

    @pytest.mark.parametrize("typed", [1, 3, "2", None, -1, True])
    def test_a_wrong_job_count_deletes_nothing(self, web, typed):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        seed_work(store)
        client.cookies.set(SESSION_COOKIE, admin)
        refused = delete_account(client, "bob", typed)
        assert refused.status_code in (400, 409), refused.text
        assert len(owned_by(store, accounts_table)) == 1
        assert len(owned_by(store, jobs_table)) == 2
        assert "account_deleted" not in events(store)

    def test_the_refusal_of_a_wrong_count_names_the_count(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        seed_work(store)
        client.cookies.set(SESSION_COOKIE, admin)
        refused = delete_account(client, "bob", 1)
        assert refused.status_code == 409
        assert "not the account's job count" in refused.json()["message"]

    @pytest.mark.parametrize(
        ("status", "surface"),
        [("queued", "web"), ("queued", "v1"), ("running", "web")],
    )
    def test_it_refuses_while_a_job_of_the_account_runs_or_is_queued(
        self, web, status, surface
    ):
        """A queued job of either app stops the delete (ADR 0153)."""
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        record = new_record("bob", surface=surface)
        if status == "running":
            record.transition("running")
        asyncio.run(admit(store, record))
        client.cookies.set(SESSION_COOKIE, admin)
        refused = delete_account(client, "bob", 1)
        assert refused.status_code == 409, refused.text
        assert "runs or waits" in refused.json()["message"]
        assert asyncio.run(store.get(record.id)).status == status
        assert len(owned_by(store, accounts_table)) == 1

    def test_a_paused_job_does_not_stop_it(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        record = new_record("bob")
        record.transition("running")
        record.transition("awaiting-answers")
        asyncio.run(admit(store, record))
        client.cookies.set(SESSION_COOKIE, admin)
        assert delete_account(client, "bob", 1).status_code == 200
        assert [row.job_id for row in owned_by(store, usage_rows)] == [record.id]

    def test_the_last_administrator_is_not_deleted(self, web):
        client, store = web
        refused = delete_account(client, "operator", 0)
        assert refused.status_code == 409
        assert "no administrator" in refused.json()["message"]
        assert len(owned_by(store, accounts_table, "operator")) == 1
        assert len(rows(store, select(sessions_table))) == 1

    def test_an_administrator_can_delete_the_own_account(self, web):
        client, store = web
        in_thread(seed_login(store, "ada", role="administrator"))
        deleted = delete_account(client, "operator", 0)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["session_ended"] is True
        assert owned_by(store, accounts_table, "operator") == []
        ended = client.get("/workspace/runs")
        assert ended.status_code == 401

    def test_it_needs_a_recent_login(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        client.cookies.set(SESSION_COOKIE, admin)
        own = sessions_table.c.id_sha256 == digest(admin)
        old = datetime.now(UTC) - timedelta(minutes=20)
        write(store, update(sessions_table).where(own).values(login_at=old))
        refused = delete_account(client, "bob", 0)
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "reauth-required",
        )
        assert len(owned_by(store, accounts_table)) == 1

    def test_an_unknown_account_is_not_found(self, web):
        client, _ = web
        assert delete_account(client, "nobody", 0).status_code == 404

    def test_a_member_cannot_delete_an_account(self, web):
        client, store = web
        act_as(client, store, "bob")
        assert delete_account(client, "operator", 0).status_code == 403
        assert len(owned_by(store, accounts_table, "operator")) == 1

    def test_the_account_page_reads_the_job_count(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        seed_work(store)
        client.cookies.set(SESSION_COOKIE, admin)
        assert client.get("/accounts/bob/detail").json()["jobs"] == 2

    def test_the_page_states_that_a_disable_keeps_the_work(self, web):
        client, _ = web
        page = client.get("/accounts/operator", headers={"Accept": "text/html"})
        assert "A disable keeps the work" in page.text


class TestAnOidcAccountDelete:
    """The delete of an account that logs in through an OIDC source removes
    each row that ticket 8 adds for it (ADRs 0143, 0146)."""

    def test_it_removes_the_principal_and_the_sessions_of_an_oidc_person(
        self, oidc_web, provider
    ):
        client, store = oidc_web
        operator = client.cookies[SESSION_COOKIE]
        source_id = source_for_people(client, store, provider, admits="open")
        assert person_login(client, provider, source_id, "alice").status_code == 303
        alice = account_of(store, "alice").owner_id
        assert owned_by(store, sessions_table, alice)
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, operator)
        deleted = delete_account(client, alice, 0)
        assert deleted.status_code == 200, deleted.text
        for table in (accounts_table, principals_table, sessions_table):
            assert owned_by(store, table, alice) == [], table.name
        assert account_of(store, "alice") is None

    def test_an_oidc_administrator_keeps_a_way_in_for_the_guard(
        self, oidc_web, provider
    ):
        """The guard counts an administrator who logs in through an OIDC
        source as it counts a passkey administrator."""
        client, store = oidc_web
        operator = client.cookies[SESSION_COOKIE]
        source_id = source_for_people(client, store, provider, admits="open")
        assert person_login(client, provider, source_id, "alice").status_code == 303
        alice = account_of(store, "alice").owner_id
        own = accounts_table.c.owner_id == alice
        write(store, update(accounts_table).where(own).values(role="administrator"))
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, operator)
        deleted = delete_account(client, "operator", 0)
        assert deleted.status_code == 200, deleted.text
        assert owned_by(store, accounts_table, "operator") == []

    def test_it_removes_the_oidc_binding_of_a_machine_account(self, linked):
        client, store, provider = linked
        bearer = test_machine_link.token(provider)
        code = test_machine_link.code_for(store)
        assert test_machine_link.link(client, bearer, code).status_code == 201
        test_machine_link.code_for(store)
        issued = in_thread(
            store.account_tables.machine_accounts.issue_api_key(
                "ci", days=30, actor=Actor()
            )
        )
        assert isinstance(issued, tuple), issued
        assert owned_by(store, api_keys, "ci")
        in_thread(seed_login(store, "operator"))
        deleted = in_thread(
            store.delete_account("ci", typed_jobs=0, actor=Actor(), rp_id="localhost")
        )
        assert not isinstance(deleted, str), deleted
        for table in (accounts_table, principals_table, link_codes_table, api_keys):
            assert owned_by(store, table, "ci") == [], table.name
        bound = select(principals_table).where(principals_table.c.sub == "ci-client")
        assert rows(store, bound) == []
