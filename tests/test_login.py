"""The setup, the passkey login and the Session, through the web app's routes
(ADRs 0138, 0139, 0151).

Each test drives the routes with a software authenticator
(:class:`tests.passkeys.Authenticator`). The client sends ``https`` requests to
``localhost``, so it sends the ``Secure`` cookies back, as a browser does on
``http://localhost``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from katra.account_model import digest
from katra.sql_store import accounts, audit_records, install, jobs, passkeys, sessions
from tests.factories import memory_store
from tests.passkeys import Authenticator
from tests.test_webapp import posted, startup_for, tiers  # noqa: F401
from webapp.login import LOGIN_COOKIE, SESSION_COOKIE
from webapp.main import Workspace, create_app

pytestmark = pytest.mark.no_login

SECURE = "https://localhost"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
CODE = "a-setup-code-of-at-least-32-characters"


def rows(store, query):
    async def read():
        async with store._transaction() as connection:
            return (await connection.execute(query)).all()

    return asyncio.run(read())


def write(store, statement):
    async def run():
        async with store._transaction(writes=True) as connection:
            await connection.execute(statement)

    asyncio.run(run())


@pytest.fixture
def started(tiers):  # noqa: F811
    """Start an app over a store, with ``env`` as its environment, and give
    its client; each client stops at the end of the test."""
    with ExitStack() as stack:

        def start(store=None, **env):
            store = memory_store() if store is None else store
            app = create_app(
                startup_for(tiers), Workspace(store=store), env={**os.environ, **env}
            )
            client = stack.enter_context(TestClient(app, base_url=SECURE))
            return client, store

        yield start


def set_up(client, name="Ada", code=CODE) -> Authenticator:
    """Finish the setup with a new passkey, and return the passkey."""
    device = Authenticator()
    options = client.post(
        "/setup/options", json={"code": code, "name": name}, headers=SAME_ORIGIN
    )
    assert options.status_code == 200, options.text
    finished = client.post(
        "/setup/passkey",
        json={"code": code, "credential": device.created(options.json())},
        headers=SAME_ORIGIN,
    )
    assert finished.status_code == 200, finished.text
    return device


def log_in(client, device, **asserted):
    options = client.post("/login/options", headers=SAME_ORIGIN)
    assert options.status_code == 200, options.text
    return client.post(
        "/login",
        json={"credential": device.asserted(options.json(), **asserted)},
        headers=SAME_ORIGIN,
    )


class TestTheFirstStart:
    def test_a_start_with_no_administrator_serves_only_the_setup(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        page = client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
        assert (page.status_code, page.headers["location"]) == (303, "/setup")
        api = client.get("/workspace/runs")
        assert (api.status_code, api.json()["reason"]) == (503, "setup-required")
        login = client.get(
            "/login", headers={"Accept": "text/html"}, follow_redirects=False
        )
        assert login.headers["location"] == "/setup"
        assert client.get("/setup").status_code == 200

    def test_a_generated_code_is_256_bits_in_the_log_and_a_digest_in_the_store(
        self, started, caplog
    ):
        with caplog.at_level(logging.WARNING, logger="webapp.login"):
            _, store = started()
        [link] = re.findall(r"/setup#code=([A-Za-z0-9_-]+)", caplog.text)
        assert len(link) == 43, "token_urlsafe(32) writes 32 bytes as 43 characters"
        [held] = rows(store, select(install.c.setup_code_sha256))
        assert held.setup_code_sha256 == hashlib.sha256(link.encode()).hexdigest()

    def test_a_short_setup_code_stops_the_start(self, tiers):  # noqa: F811
        with pytest.raises(ValueError, match="at least 32 characters"):
            create_app(
                startup_for(tiers),
                Workspace(store=memory_store()),
                env={"KATRA_SETUP_CODE": "x" * 31},
            )

    def test_a_wrong_code_is_refused(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        refused = client.post(
            "/setup/options",
            json={"code": "x" * 40, "name": "Eve"},
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 400


class TestTheSetup:
    def test_it_makes_the_administrator_and_deletes_the_code_digest(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        [account] = rows(store, select(accounts))
        assert (account.role, account.name, account.made_by_recovery) == (
            "administrator",
            "Ada",
            False,
        )
        assert rows(store, select(install.c.setup_code_sha256)) == [(None,)]
        assert client.get("/workspace/runs").status_code == 200

    def test_it_offers_a_second_passkey(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        second = Authenticator()
        options = client.post("/account/passkeys/options", headers=SAME_ORIGIN)
        added = client.post(
            "/account/passkeys",
            json={"credential": second.created(options.json()), "name": "Phone"},
            headers=SAME_ORIGIN,
        )
        assert added.status_code == 201, added.text
        assert len(rows(store, select(passkeys))) == 2
        second.user_handle = b"any"
        assert log_in(client, second).status_code == 200

    def test_a_used_code_does_not_work_again(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        again = client.post(
            "/setup/options", json={"code": CODE, "name": "Eve"}, headers=SAME_ORIGIN
        )
        assert again.status_code == 400


class TestRecovery:
    def recovered(self, started, store, number: str | None, caplog=None):
        env = {"KATRA_SETUP_CODE": CODE}
        if number is not None:
            env["KATRA_RECOVERY"] = number
        client, _ = started(store, **env)
        return client

    def test_a_larger_number_opens_one_recovery_and_marks_its_account(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        again = self.recovered(started, store, "1")
        assert rows(store, select(install.c.recovery_number)) == [(1,)]
        set_up(again, name="Grace")
        made = rows(store, select(accounts.c.name, accounts.c.made_by_recovery))
        assert sorted(made) == [("Ada", False), ("Grace", True)]

    def test_a_setup_that_no_recovery_opened_is_not_marked(self, started):
        """A recovery marks the account of its own code only: a later setup
        that a start with no administrator opens is a plain setup."""
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        set_up(self.recovered(started, store, "1"), name="Grace")
        write(store, update(accounts).values(role="member"))
        set_up(self.recovered(started, store, None), name="Hope")
        made = rows(store, select(accounts.c.name, accounts.c.made_by_recovery))
        assert sorted(made) == [("Ada", False), ("Grace", True), ("Hope", False)]

    @pytest.mark.parametrize("starts", [["1", "1"], ["2", "1"], ["1", None, "1"]])
    def test_a_number_that_is_not_larger_starts_nothing(self, started, caplog, starts):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        first, *later = starts
        set_up(self.recovered(started, store, first), name="Grace")
        before = rows(store, select(audit_records.c.event))
        with caplog.at_level(logging.WARNING, logger="webapp.login"):
            for number in later:
                self.recovered(started, store, number)
        assert rows(store, select(install.c.setup_code_sha256)) == [(None,)]
        assert rows(store, select(install.c.recovery_number)) == [(int(first),)]
        assert rows(store, select(audit_records.c.event)) == before
        if any(later):
            assert "recovery_ignored" in caplog.text


class TestThePasskeyLogin:
    def test_a_login_makes_a_session_with_the_two_host_cookies(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        client.cookies.clear()
        options = client.post("/login/options", headers=SAME_ORIGIN)
        login_cookie = options.headers["set-cookie"]
        assert login_cookie.startswith(f"{LOGIN_COOKIE}=")
        reply = client.post(
            "/login",
            json={"credential": device.asserted(options.json())},
            headers=SAME_ORIGIN,
        )
        assert reply.status_code == 200, reply.text
        cookie = next(
            line
            for line in reply.headers.get_list("set-cookie")
            if line.startswith(f"{SESSION_COOKIE}=")
        )
        for part in ("Secure", "HttpOnly", "Path=/", "SameSite=lax"):
            assert part in cookie
        assert "Max-Age" not in cookie
        for part in ("Secure", "HttpOnly", "Path=/", "SameSite=lax", "Max-Age=600"):
            assert part in login_cookie
        token = client.cookies[SESSION_COOKIE]
        [row] = [
            row
            for row in rows(store, select(sessions))
            if row.id_sha256 == digest(token)
        ]
        [held] = rows(store, select(passkeys.c.id))
        assert row.passkey_id == held.id

    def test_a_challenge_is_accepted_once(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        options = client.post("/login/options", headers=SAME_ORIGIN)
        credential = device.asserted(options.json())
        first = client.post(
            "/login", json={"credential": credential}, headers=SAME_ORIGIN
        )
        assert first.status_code == 200
        client.cookies.set(LOGIN_COOKIE, options.cookies[LOGIN_COOKIE])
        again = client.post(
            "/login", json={"credential": credential}, headers=SAME_ORIGIN
        )
        assert again.status_code == 400

    def test_a_login_needs_user_verification(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        assert log_in(client, device, verified=False).status_code == 400

    def test_a_count_that_does_not_grow_is_refused_with_an_audit_record(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        assert log_in(client, device).status_code == 200
        device.sign_count = 1
        assert log_in(client, device).status_code == 400
        refused = rows(
            store,
            select(audit_records.c.event, audit_records.c.detail).where(
                audit_records.c.event == "login_refused"
            ),
        )
        assert [row.event for row in refused] == ["login_refused"]
        assert "sign-count" in refused[0].detail

    def test_a_passkey_that_always_sends_zero_logs_in(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        device.sign_count = None
        assert log_in(client, device).status_code == 200
        assert log_in(client, device).status_code == 200
        assert rows(store, select(passkeys.c.sign_count)) == [(0,)]

    def test_a_count_that_grows_is_stored(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        device.sign_count = 7
        assert log_in(client, device).status_code == 200
        assert rows(store, select(passkeys.c.sign_count)) == [(7,)]

    def test_a_failed_audit_write_refuses_the_login(self, started, monkeypatch):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        client.cookies.clear()
        before = rows(store, select(sessions.c.id_sha256))

        async def fails(connection, entry):
            raise RuntimeError("the audit table is down")

        monkeypatch.setattr("katra.accounts.append", fails)
        with pytest.raises(RuntimeError):
            log_in(client, device)
        assert rows(store, select(sessions.c.id_sha256)) == before


class TestTheSession:
    def session_of(self, client, store):
        return digest(client.cookies[SESSION_COOKIE])

    @pytest.mark.parametrize(
        ("column", "age"),
        [
            ("last_used_at", timedelta(hours=1, minutes=1)),
            ("login_at", timedelta(hours=8, minutes=1)),
        ],
    )
    def test_the_idle_timeout_and_the_lifetime_end_it(self, started, column, age):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        key = self.session_of(client, store)
        write(
            store,
            update(sessions)
            .where(sessions.c.id_sha256 == key)
            .values({column: datetime.now(UTC) - age}),
        )
        ended = client.get("/workspace/runs")
        assert (ended.status_code, ended.json()["reason"]) == (401, "session-ended")

    def test_the_eleventh_session_ends_the_oldest(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        first = client.cookies[SESSION_COOKIE]
        for _ in range(10):
            client.cookies.clear()
            assert log_in(client, device).status_code == 200
        assert len(rows(store, select(sessions.c.id_sha256))) == 10
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, first)
        assert client.get("/workspace/runs").status_code == 401

    def test_logout_ends_the_session(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        token = client.cookies[SESSION_COOKIE]
        assert client.post("/logout", headers=SAME_ORIGIN).status_code == 200
        client.cookies.set(SESSION_COOKIE, token)
        refused = client.get("/workspace/runs")
        assert (refused.status_code, refused.json()["reason"]) == (401, "session-ended")
        events = [row.event for row in rows(store, select(audit_records.c.event))]
        assert events[-1] == "logout"

    def test_a_refused_submit_gets_session_ended(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        write(store, sessions.delete())
        refused = client.post(
            "/analyze", json=posted("A web app."), headers=SAME_ORIGIN
        )
        assert (refused.status_code, refused.json()["reason"]) == (401, "session-ended")

    def test_a_request_with_no_session_needs_a_login(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        client.cookies.clear()
        refused = client.get("/workspace/runs")
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "login-required",
        )
        page = client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
        assert page.headers["location"] == "/login"

    def test_a_write_that_needs_a_recent_login_gets_reauth_required(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        write(
            store,
            update(sessions).values(login_at=datetime.now(UTC) - timedelta(minutes=16)),
        )
        refused = client.post("/account/passkeys/options", headers=SAME_ORIGIN)
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "reauth-required",
        )


class TestTheRateLimit:
    def test_the_eleventh_refused_attempt_gets_429(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        for _ in range(10):
            refused = client.post(
                "/setup/options",
                json={"code": "x" * 40, "name": "E"},
                headers=SAME_ORIGIN,
            )
            assert refused.status_code == 400
        limited = client.post(
            "/setup/options", json={"code": CODE, "name": "Ada"}, headers=SAME_ORIGIN
        )
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) > 0


class TestAnEndedSession:
    def test_the_job_runs_on(self, tiers):  # noqa: F811
        from tests.test_webapp import HoldingRunner

        runner = HoldingRunner()
        store = memory_store()
        workspace = Workspace(store=store)
        app = create_app(
            startup_for(tiers, runner),
            workspace,
            env={**os.environ, "KATRA_SETUP_CODE": CODE},
        )
        with TestClient(app, base_url=SECURE) as client:
            set_up(client)
            started = client.post(
                "/analyze", json=posted("A web app."), headers=SAME_ORIGIN
            )
            assert started.status_code == 200, started.text
            run = started.json()["run"]
            assert client.post("/logout", headers=SAME_ORIGIN).status_code == 200
            deadline = time.monotonic() + 10
            while runner._gate is None:
                assert time.monotonic() < deadline, "the run never started"
                time.sleep(0.01)
            runner.release()
            assert client.portal is not None
            client.portal.call(workspace.settled, run)
        [(status,)] = rows(store, select(jobs.c.status))
        assert status == "completed"

    def test_the_stream_check_closes_with_session_ended(self, started):
        """The check that the event stream runs before each batch (ADR 0139).
        The test client gives the whole stream at once, so the check is
        driven here as the stream drives it."""
        from types import SimpleNamespace

        from webapp.login import SESSION_ENDED_FRAME, access, stream_check

        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        [session] = rows(store, select(sessions))
        caller_row = rows(store, select(accounts))[0]
        from katra.account_model import Account
        from katra.authorization import Caller

        request = SimpleNamespace(
            app=client.app,
            state=SimpleNamespace(
                session=SimpleNamespace(id_sha256=session.id_sha256),
                caller=Caller(
                    account=Account(
                        owner_id=caller_row.owner_id,
                        kind=caller_row.kind,
                        role=caller_row.role,
                        name=caller_row.name,
                        email=None,
                        disabled_at=None,
                        made_by_recovery=False,
                    ),
                    login_at=session.login_at,
                    client_address=None,
                    request_id=None,
                ),
            ),
        )
        assert access(request).accounts is not None
        missing = "job-" + "d" * 32
        assert asyncio.run(stream_check(request, missing)) == ""
        write(store, sessions.delete())
        assert asyncio.run(stream_check(request, missing)) == SESSION_ENDED_FRAME
