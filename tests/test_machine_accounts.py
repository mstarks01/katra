"""Machine Accounts and API Keys, through the Accounts routes of the web app
and through ``/v1`` (ADRs 0146, 0151)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from katra.account_model import Actor
from katra.sql_store import accounts, api_keys, audit_records, principals, sessions
from tests.factories import TEST_ISSUER, memory_store, seed_machine
from tests.test_api import auth, make_client, submission, submit
from tests.test_login import rows, write
from tests.test_webapp import startup_for, tiers  # noqa: F401
from webapp.main import Workspace, create_app

SECURE = "https://localhost"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
KEY_SHAPE = re.compile(r"katra_api_[a-z2-7]{52}")


def events(store) -> list[str]:
    return [row.event for row in rows(store, select(audit_records.c.event))]


def issued(store, owner_id: str, days: int = 90) -> str:
    """A new API Key of the Machine Account ``owner_id``, through the store's
    one issuer."""
    made = asyncio.run(store.accounts.issue_api_key(owner_id, days=days, actor=Actor()))
    assert isinstance(made, tuple), made
    return made[0].key


@pytest.fixture
def web(tiers):  # noqa: F811
    """The web app over a new store, logged in as an administrator, and the
    store."""
    store = memory_store()
    app = create_app(startup_for(tiers), Workspace(store=store))
    with TestClient(app, base_url=SECURE) as client:
        yield client, store


def make_machine(client, name: str = "ci-pipeline") -> str:
    made = client.post("/accounts/machines", json={"name": name}, headers=SAME_ORIGIN)
    assert made.status_code == 201, made.text
    return made.json()["owner_id"]


def make_key(client, owner_id: str, **body) -> dict:
    made = client.post(f"/accounts/{owner_id}/api-keys", json=body, headers=SAME_ORIGIN)
    assert made.status_code == 201, made.text
    return made.json()


def listed(client) -> dict:
    answer = client.get("/accounts/list")
    assert answer.status_code == 200, answer.text
    return answer.json()


class TestMachineAccounts:
    def test_an_administrator_makes_a_machine_account_with_the_member_role(self, web):
        client, store = web
        owner_id = make_machine(client)
        [row] = [row for row in listed(client)["accounts"] if row["kind"] == "machine"]
        assert (row["owner_id"], row["name"], row["role"]) == (
            owner_id,
            "ci-pipeline",
            "member",
        )
        assert "account_created" in events(store)

    def test_a_machine_account_has_no_way_in_to_the_web_app(self, web):
        """No Principal, so no passkey login names it, and no Session."""
        client, store = web
        owner_id = make_machine(client)
        assert (
            rows(store, select(principals).where(principals.c.owner_id == owner_id))
            == []
        )
        assert (
            rows(store, select(sessions).where(sessions.c.owner_id == owner_id)) == []
        )

    def test_the_accounts_page_lists_each_account(self, web):
        client, _ = web
        page = client.get("/accounts", headers={"Accept": "text/html"})
        assert page.status_code == 200
        assert "Create a Machine Account" in page.text

    @pytest.mark.parametrize("name", ["", " ", "a\nb", "x" * 201])
    def test_a_name_that_is_not_plain_is_refused(self, web, name):
        client, _ = web
        made = client.post(
            "/accounts/machines", json={"name": name}, headers=SAME_ORIGIN
        )
        assert made.status_code == 400


@pytest.mark.member
class TestAMemberSeesNoAccounts:
    def test_each_accounts_route_refuses_a_member(self, web):
        client, store = web
        asyncio.run(seed_machine(store, "robot"))
        for method, path in (
            ("get", "/accounts/list"),
            ("post", "/accounts/machines"),
            ("post", "/accounts/robot/api-keys"),
            ("delete", "/accounts/robot/api-keys/key-x"),
        ):
            answer = client.request(method, path, json={}, headers=SAME_ORIGIN)
            assert answer.status_code == 403, (method, path)

    def test_the_sidebar_has_no_accounts_link(self, web):
        client, _ = web
        page = client.get("/", headers={"Accept": "text/html"})
        assert 'href="/accounts"' not in page.text


class TestApiKeys:
    def test_a_key_is_the_prefix_and_52_base32_characters_and_the_store_holds_a_digest(
        self, web
    ):
        client, store = web
        made = make_key(client, make_machine(client))
        key = made["key"]
        assert KEY_SHAPE.fullmatch(key)
        [row] = rows(store, select(api_keys))
        assert row.digest == hashlib.sha256(key.encode()).hexdigest()
        assert row.hint == key[-4:] == made["hint"]

    def test_the_digest_is_unique(self):
        assert (
            any(
                index.unique and [column.name for column in index.columns] == ["digest"]
                for index in api_keys.indexes
            )
            or api_keys.c.digest.unique
        )

    @pytest.mark.parametrize(
        ("body", "days"), [({}, 90), ({"days": 30}, 30), ({"days": 365}, 365)]
    )
    def test_a_key_takes_30_90_or_365_days_and_90_by_default(self, web, body, days):
        client, store = web
        before = datetime.now(UTC)
        make_key(client, make_machine(client), **body)
        [row] = rows(store, select(api_keys.c.expires_at, api_keys.c.created_at))
        assert row.expires_at - row.created_at == timedelta(days=days)
        assert row.created_at >= before

    @pytest.mark.parametrize("days", [0, 60, 366, "90", None])
    def test_another_life_is_refused(self, web, days):
        client, _ = web
        owner_id = make_machine(client)
        made = client.post(
            f"/accounts/{owner_id}/api-keys", json={"days": days}, headers=SAME_ORIGIN
        )
        assert made.status_code == 400

    def test_a_third_key_is_refused(self, web):
        client, store = web
        owner_id = make_machine(client)
        make_key(client, owner_id)
        make_key(client, owner_id)
        third = client.post(
            f"/accounts/{owner_id}/api-keys", json={}, headers=SAME_ORIGIN
        )
        assert third.status_code == 409
        assert len(rows(store, select(api_keys))) == 2

    def test_a_person_s_account_gets_no_key(self, web):
        client, store = web
        made = client.post("/accounts/operator/api-keys", json={}, headers=SAME_ORIGIN)
        assert made.status_code == 404
        assert rows(store, select(api_keys)) == []

    def test_the_list_shows_the_hint_never_the_key(self, web):
        client, _ = web
        owner_id = make_machine(client)
        made = make_key(client, owner_id)
        page = client.get("/accounts/list")
        assert made["key"] not in page.text
        [key] = [row for row in page.json()["keys"] if row["owner_id"] == owner_id]
        assert key["label"] == f"katra_api_…{made['hint']}"
        assert key["last_used_at"] is None

    def test_the_list_marks_each_key_that_expires_in_the_next_14_days(self, web):
        client, store = web
        owner_id = make_machine(client)
        soon = make_key(client, owner_id)
        later = make_key(client, owner_id)
        write(
            store,
            update(api_keys)
            .where(api_keys.c.id == soon["id"])
            .values(expires_at=datetime.now(UTC) + timedelta(days=13)),
        )
        expiring = {row["id"]: row["expiring"] for row in listed(client)["keys"]}
        assert expiring == {soon["id"]: True, later["id"]: False}

    def test_a_revoke_removes_the_key_and_writes_a_record(self, web):
        client, store = web
        owner_id = make_machine(client)
        made = make_key(client, owner_id)
        path = f"/accounts/{owner_id}/api-keys/{made['id']}"
        assert client.delete(path, headers=SAME_ORIGIN).status_code == 204
        assert rows(store, select(api_keys)) == []
        assert client.delete(path, headers=SAME_ORIGIN).status_code == 404
        assert events(store).count("api_key_created") == 1
        assert events(store).count("api_key_revoked") == 1

    def test_a_key_create_needs_a_recent_login(self, web):
        client, store = web
        owner_id = make_machine(client)
        write(
            store,
            update(sessions).values(login_at=datetime.now(UTC) - timedelta(minutes=20)),
        )
        made = client.post(
            f"/accounts/{owner_id}/api-keys", json={}, headers=SAME_ORIGIN
        )
        assert (made.status_code, made.json()["reason"]) == (401, "reauth-required")


class TestV1WithAnApiKey:
    def test_a_key_submits_and_reads_the_machine_account_s_job(self):
        client, store = make_client()
        key = issued(store, "alice")
        job_id = submit(client, key)
        assert client.get(f"/v1/jobs/{job_id}", headers=auth(key)).status_code == 200
        assert (
            client.get(f"/v1/jobs/{job_id}", headers=auth("alice-token")).status_code
            == 200
        )
        assert (
            client.get(f"/v1/jobs/{job_id}", headers=auth("bob-token")).status_code
            == 404
        )

    def test_an_unknown_and_a_revoked_key_get_the_same_refusal(self):
        client, store = make_client()
        key = issued(store, "alice")
        [row] = rows(store, select(api_keys.c.id))
        asyncio.run(store.accounts.revoke_api_key("alice", row.id, Actor()))
        revoked = client.get("/v1/jobs/job-x", headers=auth(key))
        unknown = client.get("/v1/jobs/job-x", headers=auth("katra_api_" + "a" * 52))
        assert revoked.status_code == unknown.status_code == 401
        assert revoked.json() == unknown.json()
        assert revoked.headers["www-authenticate"] == "Bearer"

    def test_an_expired_key_gets_key_expired_and_a_record(self):
        client, store = make_client()
        key = issued(store, "alice")
        write(
            store,
            update(api_keys).values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1)
            ),
        )
        refused = client.get("/v1/jobs/job-x", headers=auth(key))
        assert (refused.status_code, refused.json()["detail"]) == (401, "key-expired")
        [row] = rows(
            store,
            select(audit_records).where(audit_records.c.event == "credential_refused"),
        )
        assert (row.owner_id, row.outcome) == ("alice", "refused")
        assert "key-expired" in row.detail

    def test_a_key_of_a_disabled_account_is_refused_with_a_record(self):
        client, store = make_client()
        key = issued(store, "alice")
        write(
            store,
            update(accounts)
            .where(accounts.c.owner_id == "alice")
            .values(disabled_at=datetime.now(UTC)),
        )
        assert client.get("/v1/jobs/job-x", headers=auth(key)).status_code == 403
        assert "credential_refused" in events(store)

    def test_the_first_use_writes_a_record_and_each_use_stores_the_time(self):
        client, store = make_client()
        key = issued(store, "alice")
        before = events(store)
        submit(client, key)
        submit(client, key)
        new = events(store)[len(before) :]
        assert new == ["credential_used"]
        [row] = rows(store, select(api_keys.c.last_used_at))
        assert row.last_used_at is not None

    def test_the_first_use_of_a_principal_writes_a_record(self):
        client, store = make_client()
        submit(client, "alice-token")
        submit(client, "alice-token")
        assert events(store).count("credential_used") == 1
        [row] = rows(
            store,
            select(principals.c.last_login_at).where(principals.c.owner_id == "alice"),
        )
        assert row.last_login_at is not None

    def test_a_token_of_a_person_s_account_writes_a_record(self):
        store = memory_store("dave")
        write(
            store,
            update(accounts).where(accounts.c.owner_id == "dave").values(kind="person"),
        )
        client, _ = make_client(store=store)
        assert (
            client.get("/v1/jobs/job-x", headers=auth("dave-token")).status_code == 403
        )
        assert "credential_refused" in events(store)

    def test_a_key_never_reaches_a_log_line_or_a_cookie(self, caplog, web):
        web_client, store = web
        owner_id = make_machine(web_client)
        with caplog.at_level(logging.DEBUG):
            key = make_key(web_client, owner_id)["key"]
            client, _ = make_client(store=store)
            response = client.post("/v1/jobs", json=submission(), headers=auth(key))
            assert response.status_code == 201
            write(store, update(api_keys).values(expires_at=datetime.now(UTC)))
            client.get("/v1/jobs/job-x", headers=auth(key))
        assert key not in caplog.text
        assert key[len("katra_api_") :] not in caplog.text
        assert "set-cookie" not in response.headers

    def test_a_submission_that_asks_questions_gets_422(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs", json=submission(questions=True), headers=auth()
        )
        assert response.status_code == 422
        assert response.headers["content-type"] == "application/problem+json"


class TestTheCheckOfAnOpenStream:
    """An event stream of ``/v1`` reads its credential again before each
    batch (ADR 0149), so a revoke or an expiry reaches it."""

    def held(self, store, key: str):
        credential = asyncio.run(store.accounts.api_key(key)).credential
        assert credential is not None
        return credential

    def test_an_expiry_ends_the_credential(self):
        store = memory_store("alice")
        credential = self.held(store, issued(store, "alice"))
        assert asyncio.run(store.accounts.credential_now(credential)) == credential
        write(store, update(api_keys).values(expires_at=datetime.now(UTC)))
        assert asyncio.run(store.accounts.credential_now(credential)) is None

    def test_a_revoke_ends_the_credential(self):
        store = memory_store("alice")
        credential = self.held(store, issued(store, "alice"))
        asyncio.run(store.accounts.revoke_api_key("alice", credential.id, Actor()))
        assert asyncio.run(store.accounts.credential_now(credential)) is None

    def test_a_principal_keeps_its_account_as_it_is_now(self):
        store = memory_store("alice")
        credential = asyncio.run(
            store.accounts.principal_credential(TEST_ISSUER, "alice")
        )
        assert credential is not None
        write(store, update(accounts).values(disabled_at=datetime.now(UTC)))
        now = asyncio.run(store.accounts.credential_now(credential))
        assert now is not None and now.account.disabled_at is not None
