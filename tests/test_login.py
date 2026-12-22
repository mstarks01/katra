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
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from katra.account_model import secret_digest
from katra.brand import DEFAULT_NAME
from katra.jobs import StreamClose
from katra.sql_store import accounts as accounts_table
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import install
from katra.sql_store import jobs as jobs_table
from katra.sql_store import passkeys as passkeys_table
from katra.sql_store import sessions as sessions_table
from tests.factories import GatedRunner, another_writer, memory_store
from tests.passkeys import Authenticator, bytes64
from tests.test_webapp import _island, posted, startup_for, tiers  # noqa: F401
from webapp.login import LOGIN_COOKIE, SESSION_COOKIE
from webapp.main import create_app
from webapp.workspace import Workspace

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


def set_up(client, name="Ada", code=CODE, device=None) -> Authenticator:
    """Finish the setup with ``device``, or a new passkey, and return the
    passkey."""
    device = Authenticator() if device is None else device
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
        [account] = rows(store, select(accounts_table))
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
            json={"credential": second.created(options.json())},
            headers=SAME_ORIGIN,
        )
        assert added.status_code == 201, added.text
        assert len(rows(store, select(passkeys_table))) == 2
        second.user_handle = b"any"
        assert log_in(client, second).status_code == 200

    def test_a_used_code_does_not_work_again(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        again = client.post(
            "/setup/options", json={"code": CODE, "name": "Eve"}, headers=SAME_ORIGIN
        )
        assert again.status_code == 400


def expire_code(store, left: timedelta = timedelta(0)) -> None:
    """Set the expiry of the stored Setup Code to ``left`` from now."""
    write(store, update(install).values(setup_expires_at=datetime.now(UTC) + left))


def start_setup(client, code=CODE, name="Eve"):
    return client.post(
        "/setup/options", json={"code": code, "name": name}, headers=SAME_ORIGIN
    )


def finish_setup(client, options, device=None, code=CODE):
    device = Authenticator() if device is None else device
    return client.post(
        "/setup/passkey",
        json={"code": code, "credential": device.created(options.json())},
        headers=SAME_ORIGIN,
    )


class TestTheExpiryOfASetupCode:
    """Each Setup Code works for 24 hours after the start that opened it, and
    a restart gives a new code or a new life (ADR 0138)."""

    @pytest.mark.parametrize("own_code", [False, True])
    def test_the_log_names_the_expiry_of_a_day(self, started, caplog, own_code):
        with caplog.at_level(logging.WARNING, logger="webapp.login"):
            started(**({"KATRA_SETUP_CODE": CODE} if own_code else {}))
        [expiry] = re.findall(
            r"open \S+/setup.* before (\S+)$", caplog.text, re.MULTILINE
        )
        left = datetime.fromisoformat(expiry) - datetime.now(UTC)
        assert timedelta(hours=23, minutes=59) < left <= timedelta(hours=24)

    def test_it_works_until_its_expiry_and_not_after(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        expire_code(store, timedelta(minutes=1))
        assert start_setup(client).status_code == 200
        expire_code(store)
        assert start_setup(client).status_code == 400

    def test_an_expiry_between_the_two_steps_refuses_the_setup(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        options = start_setup(client)
        expire_code(store)
        assert finish_setup(client, options).status_code == 400
        assert rows(store, select(accounts_table)) == []

    def test_the_expired_setup_answers_one_page_that_asks_for_a_restart(self, started):
        """The guard sends each page to ``/setup`` while no administrator can
        log in, so ``/setup`` answers a page there and never redirects."""
        client, store = started(KATRA_SETUP_CODE=CODE)
        expire_code(store)
        page = client.get("/", headers={"Accept": "text/html"})
        assert (page.status_code, page.url.path) == (503, "/setup")
        assert [hop.headers["location"] for hop in page.history] == ["/setup"]
        assert "works for 24 hours" in page.text
        assert "Restart" in page.text

    def test_a_restart_gives_a_fixed_code_a_new_life(self, started):
        _, store = started(KATRA_SETUP_CODE=CODE)
        expire_code(store)
        again, _ = started(store, KATRA_SETUP_CODE=CODE)
        set_up(again)

    def test_a_restart_gives_a_new_random_code(self, started, caplog):
        with caplog.at_level(logging.WARNING, logger="webapp.login"):
            _, store = started()
            expire_code(store)
            again, _ = started(store)
        first, second = re.findall(r"/setup#code=([A-Za-z0-9_-]+)", caplog.text)
        assert start_setup(again, first).status_code == 400
        set_up(again, code=second)

    def test_a_stored_code_with_no_expiry_does_not_work(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        write(store, update(install).values(setup_expires_at=None))
        assert start_setup(client).status_code == 400
        assert client.get("/setup").status_code == 503

    @pytest.mark.parametrize(
        "database", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_of_two_finishes_at_once_one_makes_the_administrator(
        self, tmp_path, database
    ):
        from katra.account_model import Actor, NewPasskey
        from katra.store_backends import build_store
        from tests.factories import in_thread
        from tests.sql_stores import postgres_env, sql_env

        env = {"sqlite": sql_env, "postgres": postgres_env}[database](tmp_path)
        store = build_store(env)
        setup = store.account_tables.setup

        def finish(number: int):
            return setup.finish_setup(
                secret_digest(CODE),
                rp_id="localhost",
                name=f"Person {number}",
                user_handle=bytes([number]) * 32,
                passkey=NewPasskey(
                    credential_id=bytes([number]) * 16,
                    public_key=b"key",
                    sign_count=0,
                    transports=[],
                    name="Key",
                    rp_id="localhost",
                ),
                actor=Actor(),
                label="Browser",
            )

        async def run():
            try:
                await setup.open_setup(secret_digest(CODE), None)
                return await asyncio.gather(finish(1), finish(2))
            finally:
                await store.close()

        assert sorted(made is None for made in in_thread(run())) == [False, True]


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
        made = rows(
            store, select(accounts_table.c.name, accounts_table.c.made_by_recovery)
        )
        assert sorted(made) == [("Ada", False), ("Grace", True)]

    def test_a_setup_that_no_recovery_opened_is_not_marked(self, started):
        """A recovery marks the account of its own code only: a later setup
        that a start with no administrator opens is a plain setup."""
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        set_up(self.recovered(started, store, "1"), name="Grace")
        write(store, update(accounts_table).values(role="member"))
        set_up(self.recovered(started, store, None), name="Hope")
        made = rows(
            store, select(accounts_table.c.name, accounts_table.c.made_by_recovery)
        )
        assert sorted(made) == [("Ada", False), ("Grace", True), ("Hope", False)]

    def test_a_recovery_code_expires_after_a_day_and_the_log_says_when(
        self, started, caplog
    ):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="webapp.login"):
            again = self.recovered(started, store, "1")
        [expiry] = re.findall(r"/setup and give the code .* before (\S+)$", caplog.text)
        left = datetime.fromisoformat(expiry) - datetime.now(UTC)
        assert timedelta(hours=23, minutes=59) < left <= timedelta(hours=24)
        assert again.get("/setup").status_code == 200

        write(
            store,
            update(install).values(
                setup_expires_at=datetime.now(UTC) - timedelta(seconds=1)
            ),
        )

        refused = again.post(
            "/setup/options", json={"code": CODE, "name": "Eve"}, headers=SAME_ORIGIN
        )
        assert refused.status_code == 400
        page = again.get("/setup", follow_redirects=False)
        assert (page.status_code, page.headers["location"]) == (303, "/login")

    def test_an_expiry_between_the_two_steps_refuses_the_setup(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        again = self.recovered(started, store, "1")
        device = Authenticator()
        options = again.post(
            "/setup/options", json={"code": CODE, "name": "Eve"}, headers=SAME_ORIGIN
        )
        write(
            store,
            update(install).values(
                setup_expires_at=datetime.now(UTC) - timedelta(seconds=1)
            ),
        )

        finished = again.post(
            "/setup/passkey",
            json={"code": CODE, "credential": device.created(options.json())},
            headers=SAME_ORIGIN,
        )

        assert finished.status_code == 400
        assert [name for (name,) in rows(store, select(accounts_table.c.name))] == [
            "Ada"
        ]

    def test_a_restart_with_the_same_number_keeps_the_code(self, started):
        """The code of a recovery works while an administrator can log in, and
        a restart inside its life leaves it."""
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        self.recovered(started, store, "1")
        expiry = rows(store, select(install.c.setup_expires_at))
        for number in ("1", None):
            again = self.recovered(started, store, number)
            assert again.get("/setup").status_code == 200
        assert rows(store, select(install.c.setup_expires_at)) == expiry
        set_up(again, name="Grace")

    def test_a_restart_after_its_expiry_deletes_the_digest(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        self.recovered(started, store, "1")
        expire_code(store)
        self.recovered(started, store, "1")
        assert rows(store, select(install.c.setup_code_sha256)) == [(None,)]

    @pytest.mark.parametrize("starts", [["1", "1"], ["2", "1"], ["1", None, "1"]])
    def test_a_number_that_is_not_larger_starts_nothing(self, started, caplog, starts):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        first, *later = starts
        set_up(self.recovered(started, store, first), name="Grace")
        before = rows(store, select(audit_records_table.c.event))
        with caplog.at_level(logging.WARNING, logger="webapp.login"):
            for number in later:
                self.recovered(started, store, number)
        assert rows(store, select(install.c.setup_code_sha256)) == [(None,)]
        assert rows(store, select(install.c.recovery_number)) == [(int(first),)]
        assert rows(store, select(audit_records_table.c.event)) == before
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
            for row in rows(store, select(sessions_table))
            if row.id_sha256 == secret_digest(token)
        ]
        [held] = rows(store, select(passkeys_table.c.id))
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
            select(audit_records_table.c.event, audit_records_table.c.detail).where(
                audit_records_table.c.event == "login_refused"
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
        assert rows(store, select(passkeys_table.c.sign_count)) == [(0,)]

    def test_a_count_that_grows_is_stored(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        device.sign_count = 7
        assert log_in(client, device).status_code == 200
        assert rows(store, select(passkeys_table.c.sign_count)) == [(7,)]

    def test_a_failed_audit_write_refuses_the_login(self, started, monkeypatch):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        client.cookies.clear()
        before = rows(store, select(sessions_table.c.id_sha256))

        async def fails(connection, entry):
            raise RuntimeError("the audit table is down")

        monkeypatch.setattr("katra.sessions.append", fails)
        with pytest.raises(RuntimeError):
            log_in(client, device)
        assert rows(store, select(sessions_table.c.id_sha256)) == before


class TestTwoLoginsAtOnce:
    """Two logins that run at once (#2464). Each test puts the write of the
    other login between the read of this login and its write."""

    @pytest.mark.parametrize(
        "database", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_a_take_whose_delete_removes_nothing_gets_no_record(
        self, tmp_path, database
    ):
        """A take of a login record that another take deleted first gets
        ``None``: only the delete that removes the row returns the
        challenge (ADR 0151)."""
        from sqlalchemy import event

        from katra.store_backends import build_store
        from tests.factories import in_thread
        from tests.sql_stores import postgres_env, sql_env

        env = {"sqlite": sql_env, "postgres": postgres_env}[database](tmp_path)
        store = build_store(env)
        other_take = []

        def take_first(conn, cursor, statement, *rest) -> None:
            """The other take deletes the row before this take's delete."""
            if other_take or not re.match(r"DELETE FROM login_records\b", statement):
                return
            other_take.append(statement)
            cursor.execute("DELETE FROM login_records")

        async def run():
            try:
                token = await store.account_tables.login_records.add_login_record(
                    "passkey", challenge=b"c" * 32
                )
                event.listen(
                    store._engine.sync_engine, "before_cursor_execute", take_first
                )
                return await store.account_tables.login_records.take_login_record(
                    token, "passkey"
                )
            finally:
                await store.close()

        assert in_thread(run()) is None
        assert other_take

    def test_a_count_that_another_login_stored_first_is_refused(
        self, started, monkeypatch
    ):
        """Two logins with two challenges read the stored count before
        either writes. The store refuses the login whose count is not larger
        than the count that the other stored, and the web app writes an
        Audit Record (ADR 0151)."""
        from katra.passkeys import Passkeys

        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        read = Passkeys.passkey_holder
        held = []

        async def read_once(self, credential_id, rp_id):
            if not held:
                held.append(await read(self, credential_id, rp_id))
            return held[0]

        monkeypatch.setattr(Passkeys, "passkey_holder", read_once)
        client.cookies.clear()
        device.sign_count = 7
        assert log_in(client, device).status_code == 200
        client.cookies.clear()
        device.sign_count = 6
        assert log_in(client, device).status_code == 400
        assert rows(store, select(passkeys_table.c.sign_count)) == [(7,)]
        refused = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "login_refused"
            ),
        )
        assert ["sign-count" in row.detail for row in refused] == [True]
        assert len(rows(store, select(sessions_table.c.id_sha256))) == 2


class TestTheSession:
    def session_of(self, client, store):
        return secret_digest(client.cookies[SESSION_COOKIE])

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
            update(sessions_table)
            .where(sessions_table.c.id_sha256 == key)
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
        assert len(rows(store, select(sessions_table.c.id_sha256))) == 10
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
        events = [row.event for row in rows(store, select(audit_records_table.c.event))]
        assert events[-1] == "logout"

    def test_a_refused_submit_gets_session_ended(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        write(store, sessions_table.delete())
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
            update(sessions_table).values(
                login_at=datetime.now(UTC) - timedelta(minutes=16)
            ),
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


def stream_request(client, token: str):
    """The request of an open event stream of the Session ``token``, as the
    guard leaves it: the Session's ID and the actor of the request that
    opened the stream. The test client gives a whole stream at once, so a
    test drives the check as the stream drives it."""
    from types import SimpleNamespace

    from katra.account_model import Actor

    return SimpleNamespace(
        app=client.app,
        state=SimpleNamespace(
            session=SimpleNamespace(id_sha256=secret_digest(token)),
            caller=SimpleNamespace(actor=Actor(client_address="127.0.0.1")),
        ),
    )


class TestAnEndedSession:
    def test_the_job_runs_on(self, tiers):  # noqa: F811
        runner = GatedRunner()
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
            # The gate holds the run until the session has ended.
            runner.gate.set()
            assert client.portal is not None
            client.portal.call(workspace.settled, run)
        [(status,)] = rows(store, select(jobs_table.c.status))
        assert status == "completed"

    def foreign_job(self, store) -> str:
        """A job of another account, admitted to ``store``, which ended."""
        from tests.factories import admit
        from tests.test_job_store import new_record

        record = new_record("bob")
        record.transition("running")
        record.transition("rejected")
        asyncio.run(admit(store, record))
        return record.id

    def test_an_ended_session_closes_the_stream(self, started):
        from webapp.login import SESSION_ENDED_FRAME, check_stream

        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        request = stream_request(client, client.cookies[SESSION_COOKIE])
        job = self.foreign_job(store)
        assert asyncio.run(check_stream(request, job)) is None
        write(store, sessions_table.delete())
        assert asyncio.run(check_stream(request, job)) == StreamClose(
            SESSION_ENDED_FRAME
        )

    def test_a_disable_closes_the_stream(self, started):
        from webapp.login import SESSION_ENDED_FRAME, check_stream

        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        request = stream_request(client, client.cookies[SESSION_COOKIE])
        job = self.foreign_job(store)
        write(store, update(accounts_table).values(disabled_at=datetime.now(UTC)))
        assert asyncio.run(check_stream(request, job)) == StreamClose(
            SESSION_ENDED_FRAME
        )

    def test_a_role_change_closes_the_stream_of_another_account_s_job(self, started):
        from webapp.login import check_stream

        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        request = stream_request(client, client.cookies[SESSION_COOKIE])
        job = self.foreign_job(store)
        assert asyncio.run(check_stream(request, job)) is None
        write(store, update(accounts_table).values(role="member"))
        assert asyncio.run(check_stream(request, job)) == StreamClose(None)

    def test_a_long_stream_of_another_account_s_job_writes_one_record(self, started):
        """ADR 0145: an event stream is one request, so its opening check
        writes the one Audit Record of the access; the check before each
        batch writes none."""
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        job = self.foreign_job(store)
        assert client.get(f"/events/{job}").status_code == 200
        reads = rows(
            store,
            select(audit_records_table.c.event).where(
                audit_records_table.c.event == "access_any"
            ),
        )
        assert len(reads) == 1
        from webapp.login import check_stream

        request = stream_request(client, client.cookies[SESSION_COOKIE])
        for _ in range(20):
            assert asyncio.run(check_stream(request, job)) is None
        assert (
            len(
                rows(
                    store,
                    select(audit_records_table.c.event).where(
                        audit_records_table.c.event == "access_any"
                    ),
                )
            )
            == 1
        )

    def test_a_stream_check_reads_while_another_writer_holds_the_lock(self, started):
        """A stream check reads the Session while another connection holds
        the SQLite write lock, so open streams never make the job saves of
        other accounts wait for the lock (#2504)."""
        from webapp.login import check_stream

        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        request = stream_request(client, client.cookies[SESSION_COOKIE])
        job = self.foreign_job(store)
        with another_writer(store):
            assert asyncio.run(check_stream(request, job)) is None

    def test_a_stream_check_ends_a_timed_out_session_with_one_record(self, started):
        """The check takes the write lock only to end a session, and it reads
        the row again under the lock: two checks of one timed-out session
        write one Audit Record."""
        from webapp.login import SESSION_ENDED_FRAME, check_stream

        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        request = stream_request(client, client.cookies[SESSION_COOKIE])
        job = self.foreign_job(store)
        write(
            store,
            update(sessions_table).values(
                last_used_at=datetime.now(UTC) - timedelta(hours=2)
            ),
        )

        async def both():
            return await asyncio.gather(
                check_stream(request, job), check_stream(request, job)
            )

        assert asyncio.run(both()) == [StreamClose(SESSION_ENDED_FRAME)] * 2
        assert rows(store, select(sessions_table)) == []
        ended = [row for row in events(store) if row[0] == "session_ended"]
        assert ended == [("session_ended", '{"cause": "idle-timeout"}')]


class TestTheLastUseOfASession:
    """A page read writes the last use of its Session only where the stored
    one is a minute old or older, so most page reads take no write lock of
    the database."""

    def read(self, client):
        gate = client.app.state.access
        view, _ = asyncio.run(
            gate.tables.sessions.session(
                secret_digest(client.cookies[SESSION_COOKIE]),
                gate.timeouts,
                rp_id=gate.rp_id,
            )
        )
        return view

    def test_a_page_read_of_a_fresh_session_reads_while_another_writer_holds_the_lock(
        self, started
    ):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        with another_writer(store):
            assert self.read(client) is not None

    @pytest.mark.parametrize(
        ("age", "written"),
        [(timedelta(seconds=30), False), (timedelta(minutes=2), True)],
    )
    def test_a_read_writes_a_last_use_a_minute_old_or_older(
        self, started, age, written
    ):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        stored = datetime.now(UTC) - age
        write(store, update(sessions_table).values(last_used_at=stored))
        view = self.read(client)
        [session] = rows(store, select(sessions_table))
        assert (session.last_used_at != stored) is written
        assert view.last_used_at == session.last_used_at


class TestTheEventFrames:
    def test_the_check_runs_before_each_batch_and_each_30_seconds(self, monkeypatch):
        """ADR 0139: the stream reads the session before each batch of events
        and every 30 seconds, never at each poll with no new event (#2504).
        Each read of the stand-in store gives the batch and the clock of its
        row."""
        from katra.jobs import CHECK_SECONDS, JobEvent, event_frames

        now = datetime.now(UTC)
        node = JobEvent(seq=1, kind="node", at=now, node="extract")
        done = JobEvent(seq=2, kind="status", at=now, status="completed")
        script = [
            ([node], 0.0),
            ([], 1.0),
            ([], CHECK_SECONDS + 0.5),
            ([], CHECK_SECONDS + 1.0),
            ([done], CHECK_SECONDS + 1.5),
        ]
        clock = [0.0]
        reads, checks = [], []

        class Store:
            async def events_after(self, job_id, seen):
                batch, clock[0] = script[len(reads)]
                reads.append(seen)
                return ("completed" if batch == [done] else "running"), batch

        async def check():
            checks.append(len(reads))

        async def stays():
            return False

        monkeypatch.setattr("katra.jobs.POLL_SECONDS", 0)
        monkeypatch.setattr("katra.jobs.monotonic", lambda: clock[0])

        async def read():
            frames = event_frames(Store(), "j", gone=stays, check=check)
            return [frame async for frame in frames]

        frames = asyncio.run(read())
        assert checks == [1, 3, 5]
        assert frames[0].startswith("id: 1") and frames[-1].startswith("id: 2")


def events(store) -> list[tuple[str, str]]:
    """Each Audit Record's event and detail, in the order of the chain."""
    return [
        (row.event, row.detail)
        for row in rows(
            store,
            select(audit_records_table.c.event, audit_records_table.c.detail).order_by(
                audit_records_table.c.seq
            ),
        )
    ]


class TestTheRecordsOfASession:
    def test_each_session_end_and_a_passkey_add_write_a_record(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        assert log_in(client, device).status_code == 200
        options = client.post("/account/passkeys/options", headers=SAME_ORIGIN)
        added = client.post(
            "/account/passkeys",
            json={"credential": Authenticator().created(options.json())},
            headers=SAME_ORIGIN,
        )
        assert added.status_code == 201, added.text
        write(
            store,
            update(sessions_table).values(
                last_used_at=datetime.now(UTC) - timedelta(hours=2)
            ),
        )
        assert client.get("/workspace/runs").status_code == 401
        written = events(store)
        assert ("session_ended", '{"cause": "new-login"}') in written
        assert ("passkey_added", written[-2][1]) == written[-2]
        assert written[-1] == ("session_ended", '{"cause": "idle-timeout"}')

    def test_a_logout_writes_its_record(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        client.post("/logout", headers=SAME_ORIGIN)
        assert events(store)[-1] == ("logout", '{"cause": "logout"}')
        [owner] = [
            row.owner_id for row in rows(store, select(accounts_table.c.owner_id))
        ]
        [record] = rows(
            store,
            select(
                audit_records_table.c.target_kind, audit_records_table.c.target_id
            ).where(audit_records_table.c.event == "logout"),
        )
        assert (record.target_kind, record.target_id) == ("account", owner)


class TestTheAccountPasskeys:
    def test_each_passkey_of_an_account_has_one_user_handle(self, started):
        """One WebAuthn user handle for each account: its passkey Principal's
        ``sub``. Each passkey that the account holds is excluded."""
        from katra.sql_store import principals as principals_table

        client, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        options = client.post("/account/passkeys/options", headers=SAME_ORIGIN).json()
        [(sub,)] = rows(store, select(principals_table.c.sub))
        assert bytes64(options["user"]["id"]) == bytes.fromhex(sub)
        assert [bytes64(item["id"]) for item in options["excludeCredentials"]] == [
            device.credential_id
        ]

    def test_a_response_that_is_no_registration_is_a_counted_400(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        options = client.post(
            "/setup/options", json={"code": CODE, "name": "Ada"}, headers=SAME_ORIGIN
        )
        assert options.status_code == 200
        refused = client.post(
            "/setup/passkey",
            json={"code": CODE, "credential": {"id": "x", "response": {}}},
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 400


class TestTheBounds:
    def test_the_thirty_first_login_start_of_an_address_gets_429(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        for _ in range(30):
            assert client.post("/login/options", headers=SAME_ORIGIN).status_code == 200
        limited = client.post("/login/options", headers=SAME_ORIGIN)
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) > 0

    def test_a_full_window_writes_one_summary_record(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        for _ in range(12):
            client.post(
                "/setup/options",
                json={"code": "x" * 40, "name": "E"},
                headers=SAME_ORIGIN,
            )
        assert [event for event, _ in events(store)].count("rate_limited") == 1

    @pytest.mark.parametrize("count", [1, 12])
    def test_a_refusal_of_a_known_caller_writes_a_bounded_record(self, started, count):
        """ADR 0145: a refusal writes a row once the service knows the
        caller, and at most 10 rows for each address and window."""
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        write(store, update(accounts_table).values(role="member"))
        for _ in range(count):
            assert client.get("/settings").status_code == 403
        refused = [
            detail for event, detail in events(store) if event == "access_refused"
        ]
        assert refused == ['{"reason": "forbidden"}'] * min(count, 10)

    def test_the_refusals_past_the_bound_write_one_summary_record(self, started):
        """ADR 0145: past the bound of the ``access`` row, one summary Audit
        Record records the window, by the rule of the login path."""
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        write(store, update(accounts_table).values(role="member"))
        for _ in range(25):
            assert client.get("/settings").status_code == 403
        written = [
            row for row in events(store) if row[0] in {"access_refused", "rate_limited"}
        ]
        assert written == [("access_refused", '{"reason": "forbidden"}')] * 10 + [
            ("rate_limited", '{"route": "access"}')
        ]


class TestAnAdministratorDelete:
    def test_it_logs_the_cause_administrator(self, started, caplog):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        job = TestAnEndedSession().foreign_job(store)
        with caplog.at_level(logging.INFO):
            deleted = client.delete(f"/workspace/runs/{job}", headers=SAME_ORIGIN)
        assert deleted.status_code == 204, deleted.text
        assert f"deleted job {job} of owner bob: cause administrator" in caplog.text


class TestThePasskeyBound:
    """ADR 0151: an account holds at most 10 passkeys."""

    def options(self, client):
        return client.post("/account/passkeys/options", headers=SAME_ORIGIN)

    def register(self, client, options):
        return client.post(
            "/account/passkeys",
            json={"credential": Authenticator().created(options.json())},
            headers=SAME_ORIGIN,
        )

    def test_the_tenth_is_kept_and_the_options_of_an_eleventh_refused(self, started):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        for _ in range(9):
            assert self.register(client, self.options(client)).status_code == 201
        assert len(rows(store, select(passkeys_table.c.id))) == 10
        refused = self.options(client)
        assert refused.status_code == 409
        assert "at most 10 passkeys" in refused.json()["message"]
        assert len(rows(store, select(passkeys_table.c.id))) == 10

    def test_a_registration_that_starts_below_the_bound_is_refused_past_it(
        self, started
    ):
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        for _ in range(8):
            assert self.register(client, self.options(client)).status_code == 201
        early = self.options(client)
        early_cookie = early.cookies[LOGIN_COOKIE]
        assert self.register(client, self.options(client)).status_code == 201
        client.cookies.set(LOGIN_COOKIE, early_cookie)
        refused = self.register(client, early)
        assert refused.status_code == 409
        assert len(rows(store, select(passkeys_table.c.id))) == 10


class TestTheRelyingParty:
    """A passkey dialog shows the name of the Brand, and the RP ID is the host
    of the Public Origin, whatever the name (ADR 0151, #2727)."""

    def options(self, client):
        options = client.post("/account/passkeys/options", headers=SAME_ORIGIN)
        assert options.status_code == 200, options.text
        return options.json()["rp"]

    def rename(self, client, name):
        revision = _island(client.get("/settings").text, "settings")["revision"]
        saved = client.post(
            "/settings",
            json={"revision": revision, "changes": {"brand.name": name}},
            headers=SAME_ORIGIN,
        )
        assert saved.status_code == 200, saved.text

    def test_a_rename_keeps_the_rp_id_and_each_passkey_logs_in(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        device = set_up(client)
        before = self.options(client)["id"]

        self.rename(client, "Acme Security")

        assert before == self.options(client)["id"] == "localhost"
        assert log_in(client, device).status_code == 200

    def test_a_registration_after_a_rename_sends_the_new_name(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        assert self.options(client)["name"] == DEFAULT_NAME

        self.rename(client, "Acme Security")

        assert self.options(client)["name"] == "Acme Security"
