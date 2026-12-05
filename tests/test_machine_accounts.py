"""Machine Accounts and API Keys, through the Accounts routes of the web app
and through ``/v1`` (ADRs 0146, 0151)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from katra.account_model import Actor
from katra.identity_sources import OidcLoginWriteRefusal
from katra.rate_limit import LIMITS
from katra.sessions import SessionEnd
from katra.sql_store import accounts as accounts_table
from katra.sql_store import api_keys
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import identity_sources as identity_sources_table
from katra.sql_store import jobs as jobs_table
from katra.sql_store import principals as principals_table
from katra.sql_store import sessions as sessions_table
from tests.factories import TEST_ISSUER, memory_store, seed_login, seed_machine
from tests.test_api import auth, make_client, seed, submission, submit
from tests.test_login import CODE, log_in, rows, set_up, started, write  # noqa: F401
from tests.test_webapp import startup_for, tiers  # noqa: F401
from webapp.login import SESSION_COOKIE, LoginRefusal
from webapp.main import create_app
from webapp.workspace import Workspace

SECURE = "https://localhost"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
KEY_SHAPE = re.compile(r"katra_api_[a-z2-7]{52}")


def events(store) -> list[str]:
    return [row.event for row in rows(store, select(audit_records_table.c.event))]


def issued(store, owner_id: str, days: int = 90) -> str:
    """A new API Key of the Machine Account ``owner_id``, through the store's
    one issuer."""
    made = asyncio.run(
        store.account_tables.machine_accounts.issue_api_key(
            owner_id, days=days, actor=Actor()
        )
    )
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


def make_key(client, owner_id: str, days: int = 90) -> dict:
    made = client.post(
        f"/accounts/{owner_id}/api-keys", json={"days": days}, headers=SAME_ORIGIN
    )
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
        [row] = [row for row in listed(client)["accounts"] if not row["web_login"]]
        assert (row["owner_id"], row["name"], row["role"]) == (
            owner_id,
            "ci-pipeline",
            "member",
        )
        assert "account_created" in events(store)

    def test_a_session_of_a_machine_account_ends_at_its_first_request(self, web):
        """A Machine Account has no web login (ADR 0146): a Session row that
        names one, such as one that a bound Principal would start, ends."""
        client, store = web
        owner_id = make_machine(client)
        token = client.portal.call(partial(seed_login, store, owner_id, role="member"))
        client.cookies.set(SESSION_COOKIE, token)
        refused = client.get("/workspace/runs")
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "session-ended",
        )
        assert (
            rows(
                store,
                select(sessions_table).where(sessions_table.c.owner_id == owner_id),
            )
            == []
        )

    def test_an_administrator_opens_the_accounts_page(self, web):
        client, _ = web
        page = client.get("/accounts", headers={"Accept": "text/html"})
        assert page.status_code == 200
        assert 'id="accounts-list"' in page.text
        assert "Create a Machine Account" in page.text

    @pytest.mark.parametrize("name", ["", " ", "a\nb", "x" * 201])
    def test_a_name_that_is_not_plain_is_refused(self, web, name):
        client, _ = web
        made = client.post(
            "/accounts/machines", json={"name": name}, headers=SAME_ORIGIN
        )
        assert made.status_code == 400

    @pytest.mark.parametrize(
        "body", [{"name": "x" * 201}, {"name": "build bot", "role": "administrator"}]
    )
    def test_the_message_is_true_for_each_refused_body(self, web, body):
        """A name over its bound and an extra key beside a valid name get one
        message, and it asks for only a name."""
        client, _ = web
        made = client.post("/accounts/machines", json=body, headers=SAME_ORIGIN)
        assert made.status_code == 400
        assert made.json()["message"].startswith("Send only a name of 1 to 200")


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

    @pytest.mark.parametrize("days", [30, 90, 365])
    def test_a_key_takes_30_90_or_365_days(self, web, days):
        client, store = web
        before = datetime.now(UTC)
        make_key(client, make_machine(client), days)
        [row] = rows(store, select(api_keys.c.expires_at, api_keys.c.created_at))
        assert row.expires_at - row.created_at == timedelta(days=days)
        assert row.created_at >= before

    @pytest.mark.parametrize(
        "body",
        [{"days": 0}, {"days": 60}, {"days": 366}, {"days": "90"}, {"days": None}, {}],
    )
    def test_another_life_or_none_is_refused(self, web, body):
        """The page always sends a life, so the route refuses a body with none."""
        client, _ = web
        owner_id = make_machine(client)
        made = client.post(
            f"/accounts/{owner_id}/api-keys", json=body, headers=SAME_ORIGIN
        )
        assert made.status_code == 400
        assert made.json()["message"] == "A key expires after 30, 90 or 365 days."

    def test_a_third_key_is_refused(self, web):
        client, store = web
        owner_id = make_machine(client)
        make_key(client, owner_id)
        make_key(client, owner_id)
        third = client.post(
            f"/accounts/{owner_id}/api-keys", json={"days": 90}, headers=SAME_ORIGIN
        )
        assert third.status_code == 409
        assert len(rows(store, select(api_keys))) == 2

    def test_a_person_s_account_gets_no_key(self, web):
        client, store = web
        made = client.post(
            "/accounts/operator/api-keys", json={"days": 90}, headers=SAME_ORIGIN
        )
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

    def test_an_expired_key_is_not_one_that_expires_soon(self, web):
        client, store = web
        owner_id = make_machine(client)
        made = make_key(client, owner_id)
        write(
            store,
            update(api_keys).values(expires_at=datetime.now(UTC) - timedelta(days=1)),
        )
        [row] = listed(client)["keys"]
        assert (row["id"], row["expiring"], row["expired"]) == (
            made["id"],
            False,
            True,
        )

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
            update(sessions_table).values(
                login_at=datetime.now(UTC) - timedelta(minutes=20)
            ),
        )
        made = client.post(
            f"/accounts/{owner_id}/api-keys", json={"days": 90}, headers=SAME_ORIGIN
        )
        assert (made.status_code, made.json()["reason"]) == (401, "reauth-required")


class TestV1WithAnApiKey:
    def test_a_disable_after_the_token_check_refuses_the_submission(self, monkeypatch):
        """A disable that lands after the token check and before the job row
        refuses the job: the admission transaction reads ``disabled_at``, so
        no job of a disabled account escapes the disable's fail of its
        queued jobs (ADR 0143)."""
        client, store = make_client()
        key = issued(store, "alice")
        reserve = store.reserve

        async def disabled_first(record, **bounds):
            async with store._transaction(writes=True) as connection:
                await connection.execute(
                    update(accounts_table)
                    .where(accounts_table.c.owner_id == "alice")
                    .values(disabled_at=datetime.now(UTC))
                )
            return await reserve(record, **bounds)

        monkeypatch.setattr(store, "reserve", disabled_first)
        response = client.post("/v1/jobs", json=submission(), headers=auth(key))
        assert response.status_code == 403
        assert rows(store, select(jobs_table.c.id)) == []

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
        asyncio.run(
            store.account_tables.machine_accounts.revoke_api_key(
                "alice", row.id, Actor()
            )
        )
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
            select(audit_records_table).where(
                audit_records_table.c.event == "credential_refused"
            ),
        )
        assert (row.owner_id, row.outcome) == ("alice", "refused")
        assert "key-expired" in row.detail

    def test_a_key_of_a_disabled_account_is_refused_with_a_record(self):
        client, store = make_client()
        key = issued(store, "alice")
        write(
            store,
            update(accounts_table)
            .where(accounts_table.c.owner_id == "alice")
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
            select(principals_table.c.last_login_at).where(
                principals_table.c.owner_id == "alice"
            ),
        )
        assert row.last_login_at is not None

    def test_a_token_of_a_person_s_account_writes_a_record(self):
        store = memory_store("dave")
        write(
            store,
            update(accounts_table)
            .where(accounts_table.c.owner_id == "dave")
            .values(kind="person"),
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

    def test_a_submission_that_carries_answers_gets_422(self):
        """A carry needs the questions, which a Machine Account's job never
        asks; the route refuses the body before it reads the earlier job."""
        client, store = make_client()
        earlier = client.post("/v1/jobs", json=submission(), headers=auth())
        response = client.post(
            "/v1/jobs",
            json=submission(answers_from=earlier.json()["job_id"]),
            headers=auth(),
        )
        assert response.status_code == 422
        assert "answers_from" in response.json()["detail"]
        assert len(asyncio.run(store.owned_jobs("alice"))) == 1

    def test_a_submission_with_link_answers_gets_422(self):
        client, store = make_client()
        link = {"principal": "customer accounts", "element": "entity:customer"}
        response = client.post(
            "/v1/jobs", json=submission(links=[link]), headers=auth()
        )
        assert response.status_code == 422
        assert "no links" in response.json()["detail"]
        assert not asyncio.run(store.owned_jobs("alice"))


class TestTheCheckOfAnOpenStream:
    """An event stream of ``/v1`` reads its credential again before each
    batch (ADR 0149), so a revoke or an expiry reaches it."""

    def held(self, store, key: str):
        credential = asyncio.run(
            store.account_tables.machine_accounts.api_key(key)
        ).credential
        assert credential is not None
        return credential

    def test_an_expiry_ends_the_credential(self):
        store = memory_store("alice")
        credential = self.held(store, issued(store, "alice"))
        assert (
            asyncio.run(
                store.account_tables.machine_accounts.credential_now(credential)
            )
            == credential
        )
        write(store, update(api_keys).values(expires_at=datetime.now(UTC)))
        assert (
            asyncio.run(
                store.account_tables.machine_accounts.credential_now(credential)
            )
            is None
        )

    def test_a_revoke_ends_the_credential(self):
        store = memory_store("alice")
        credential = self.held(store, issued(store, "alice"))
        asyncio.run(
            store.account_tables.machine_accounts.revoke_api_key(
                "alice", credential.id, Actor()
            )
        )
        assert (
            asyncio.run(
                store.account_tables.machine_accounts.credential_now(credential)
            )
            is None
        )

    def test_a_principal_keeps_its_account_as_it_is_now(self):
        store = memory_store("alice")
        credential = asyncio.run(
            store.account_tables.machine_accounts.principal_credential(
                TEST_ISSUER, "alice"
            )
        )
        assert credential is not None
        write(store, update(accounts_table).values(disabled_at=datetime.now(UTC)))
        now = asyncio.run(
            store.account_tables.machine_accounts.credential_now(credential)
        )
        assert now is not None and now.account.disabled_at is not None

    def test_a_turn_off_of_its_source_refuses_a_principal(self):
        """The stream check refuses a Principal whose source is off, as
        ``/v1`` refuses a new request with ``source-off`` (ADR 0154)."""
        store = memory_store("alice")
        credential = asyncio.run(
            store.account_tables.machine_accounts.principal_credential(
                TEST_ISSUER, "alice"
            )
        )
        assert credential is not None
        write(store, update(identity_sources_table).values(enabled=False))
        assert (
            asyncio.run(
                store.account_tables.machine_accounts.credential_now(credential)
            )
            is None
        )


@pytest.mark.no_login
def test_a_passkey_of_a_machine_account_does_not_log_in(started):  # noqa: F811
    """The passkey login refuses a Machine Account, as the Session reader
    does (ADR 0146)."""
    client, store = started(KATRA_SETUP_CODE=CODE)
    device = set_up(client)
    write(store, update(accounts_table).values(role="member", kind="machine"))
    client.cookies.clear()
    before = rows(store, select(sessions_table.c.id_sha256))
    refused = log_in(client, device)
    assert refused.status_code == 400
    assert rows(store, select(sessions_table.c.id_sha256)) == before
    assert (
        "no-web-login" in rows(store, select(audit_records_table.c.detail))[-1].detail
    )


@pytest.mark.no_login
def test_a_passkey_of_a_disabled_account_is_refused_with_the_session_word(
    started,  # noqa: F811
):
    """A login refusal and a Session end name the cause of an account with
    one word each."""
    client, store = started(KATRA_SETUP_CODE=CODE)
    device = set_up(client)
    write(store, update(accounts_table).values(disabled_at=datetime.now(UTC)))
    client.cookies.clear()
    refused = log_in(client, device)
    assert refused.status_code == 400
    detail = rows(store, select(audit_records_table.c.detail))[-1].detail
    assert '"account-disabled"' in detail
    login_only = {"sign-count", "source-changed"}
    for refusal in (LoginRefusal, OidcLoginWriteRefusal):
        assert set(get_args(refusal)) - login_only <= set(get_args(SessionEnd))


class TestTheV1RateLimitSummary:
    def test_the_refusal_that_fills_a_window_writes_one_summary(self):
        client, store = make_client()
        for _ in range(LIMITS["v1"].calls + 3):
            client.get("/v1/jobs/job-x", headers=auth("forged-token"))
        summaries = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "rate_limited"
            ),
        )
        assert [row.detail for row in summaries] == ['{"route": "v1"}']


class TestTheFirstUseIsRecordedOnce:
    def test_two_first_uses_at_once_write_one_record(self):
        store = memory_store("alice")
        key = issued(store, "alice")
        credential = asyncio.run(
            store.account_tables.machine_accounts.api_key(key)
        ).credential

        async def both():
            return await asyncio.gather(
                store.account_tables.machine_accounts.use_credential(
                    credential, Actor()
                ),
                store.account_tables.machine_accounts.use_credential(
                    credential, Actor()
                ),
            )

        written = asyncio.run(both())
        assert sorted(len(rows_) for rows_ in written) == [0, 1]


class TestTheLastUseOfACredential:
    """A later use of a ``/v1`` credential writes its last use only where the
    stored one is a minute old or older, so most ``/v1`` requests take no
    write lock of the database."""

    def used(self, store):
        """The API Key of ``alice`` after its first use, and the store's
        Machine Accounts."""
        machine = store.account_tables.machine_accounts
        credential = asyncio.run(machine.api_key(issued(store, "alice"))).credential
        assert asyncio.run(machine.use_credential(credential, Actor()))
        return credential, machine

    def test_a_later_use_reads_while_another_writer_holds_the_lock(self):
        import sqlite3

        store = memory_store("alice")
        credential, machine = self.used(store)
        writer = sqlite3.connect(
            store._engine.url.database, isolation_level=None, timeout=0
        )
        try:
            writer.execute("BEGIN IMMEDIATE")
            assert asyncio.run(machine.use_credential(credential, Actor())) == []
        finally:
            writer.close()

    @pytest.mark.parametrize(
        ("age", "written"),
        [(timedelta(seconds=30), False), (timedelta(minutes=2), True)],
    )
    def test_a_use_writes_a_last_use_a_minute_old_or_older(self, age, written):
        store = memory_store("alice")
        credential, machine = self.used(store)
        stored = datetime.now(UTC) - age
        write(store, update(api_keys).values(last_used_at=stored))
        assert asyncio.run(machine.use_credential(credential, Actor())) == []
        [row] = rows(store, select(api_keys.c.last_used_at))
        assert (row.last_used_at != stored) is written


class TestAnOpenV1Stream:
    """An open ``/v1`` event stream reads its credential before each batch
    (ADR 0149)."""

    @pytest.mark.parametrize("end", ["revoke", "expiry", "turn-off"])
    def test_a_revoke_an_expiry_or_a_turn_off_closes_the_stream_of_a_running_job(
        self, monkeypatch, end
    ):
        """A revoke or an expiry of an API Key, or a turn-off of the source of
        a Principal's token (ADR 0154), closes the stream."""
        client, store = make_client()
        key = issued(store, "alice")
        record = seed(store, "alice", "running")
        [key_row] = rows(store, select(api_keys.c.id))
        read = store.events_after
        reads = []

        async def events_after(job_id, seen):
            """The store's read, which ends the credential after the first
            batch went out, as an administrator does while the stream is
            open. A third read means the stream stayed open, and the job then
            ends."""
            reads.append(seen)
            if len(reads) == 2:
                if end == "revoke":
                    await store.account_tables.machine_accounts.revoke_api_key(
                        "alice", key_row.id, Actor()
                    )
                else:
                    ends = {
                        "expiry": update(api_keys).values(expires_at=datetime.now(UTC)),
                        "turn-off": update(identity_sources_table).values(
                            enabled=False
                        ),
                    }
                    async with store._transaction(writes=True) as connection:
                        await connection.execute(ends[end])
            if len(reads) > 2:
                return "failed", []
            return await read(job_id, seen)

        monkeypatch.setattr(store, "events_after", events_after)
        monkeypatch.setattr("katra.jobs.POLL_SECONDS", 0)
        # The check of a stream with no new events is due at once.
        monkeypatch.setattr("katra.jobs.CHECK_SECONDS", 0)
        credential = auth() if end == "turn-off" else auth(key)
        response = client.get(f"/v1/jobs/{record.id}/events", headers=credential)
        assert response.status_code == 200
        assert '"running"' in response.text
        assert len(reads) == 2
