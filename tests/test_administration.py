"""Invitations, members, the administrator's reads and the disable, through
the routes of the web app (ADRs 0137, 0143, 0149).

The ``web`` fixture logs the client in as the seeded administrator
``operator``. A test that acts as another account changes the session cookie
(:func:`act_as`).
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from katra.account_model import (
    MAX_ACCOUNT_NAME_CHARS,
    Actor,
    secret_digest,
)
from katra.invitations import Invitations
from katra.jobs import ACCOUNT_DISABLED_MESSAGE, JobFailure
from katra.sql_store import accounts as accounts_table
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import identity_sources as identity_sources_table
from katra.sql_store import invitations as invitations_table
from katra.sql_store import login_records as login_records_table
from katra.sql_store import passkeys as passkeys_table
from katra.sql_store import principals as principals_table
from katra.sql_store import sessions as sessions_table
from tests import test_machine_accounts
from tests.factories import in_thread, seed_login
from tests.passkeys import Authenticator
from tests.test_login import log_in, rows, write
from tests.test_machine_accounts import SAME_ORIGIN, events
from tests.test_webapp import tiers  # noqa: F401
from webapp.admin_pages import ADMIN_MENU, admin_menu
from webapp.login import SESSION_COOKIE

LINK = re.compile(r"http://localhost:\d+/invitation#code=([A-Za-z0-9_-]{43})")


#: The web app over a new store, logged in as the administrator ``operator``.
web = test_machine_accounts.web


def act_as(client, store, owner_id: str, role: str = "member") -> str:
    """Give ``owner_id`` an account of ``role`` with a seeded passkey and a
    new Session, and send its cookie from now on. Return the cookie value."""
    token = in_thread(seed_login(store, owner_id, role=role))
    client.cookies.set(SESSION_COOKIE, token)
    return token


def invite(client, role: str = "member", note: str | None = None) -> str:
    """Make an Invitation, and return its code."""
    body = {"role": role} if note is None else {"role": role, "note": note}
    made = client.post("/accounts/invitations", json=body, headers=SAME_ORIGIN)
    assert made.status_code == 201, made.text
    found = LINK.fullmatch(made.json()["link"])
    assert found, made.json()
    return found[1]


def options(client, code: str, name: str = "Priya"):
    return client.post(
        "/invitation/options", json={"code": code, "name": name}, headers=SAME_ORIGIN
    )


def register(client, started, device: Authenticator | None = None):
    device = Authenticator() if device is None else device
    return client.post(
        "/invitation/passkey",
        json={"credential": device.created(started.json())},
        headers=SAME_ORIGIN,
    )


def accept(client, code: str, name: str = "Priya") -> Authenticator:
    """Use the Invitation ``code`` with a new passkey, as a person with no
    session does, and return the passkey."""
    client.cookies.clear()
    started = options(client, code, name)
    assert started.status_code == 200, started.text
    device = Authenticator()
    finished = register(client, started, device)
    assert finished.status_code == 200, finished.text
    return device


def account_named(store, name: str):
    [row] = rows(store, select(accounts_table).where(accounts_table.c.name == name))
    return row


class TestAnInvitation:
    def test_its_link_shows_once_and_the_store_holds_a_digest(self, web):
        client, store = web
        made = client.post(
            "/accounts/invitations",
            json={"role": "member", "note": "Priya, new analyst"},
            headers=SAME_ORIGIN,
        )
        assert made.status_code == 201, made.text
        assert made.headers["cache-control"] == "no-store"
        code = LINK.fullmatch(made.json()["link"])[1]
        [row] = rows(store, select(invitations_table))
        assert row.digest == secret_digest(code)
        assert (row.role, row.note, row.created_by) == (
            "member",
            "Priya, new analyst",
            "operator",
        )
        listed = client.get("/accounts/list").json()["invitations"]
        assert [(item["role"], item["note"]) for item in listed] == [
            ("member", "Priya, new analyst")
        ]
        assert code not in client.get("/accounts/list").text
        assert "invitation_created" in events(store)

    def test_it_expires_after_7_days(self, web):
        client, store = web
        invite(client)
        [row] = rows(
            store,
            select(invitations_table.c.expires_at, invitations_table.c.created_at),
        )
        assert row.expires_at - row.created_at == timedelta(days=7)

    def test_it_needs_a_recent_login(self, web):
        client, store = web
        write(
            store,
            update(sessions_table).values(
                login_at=datetime.now(UTC) - timedelta(minutes=20)
            ),
        )
        made = client.post(
            "/accounts/invitations", json={"role": "member"}, headers=SAME_ORIGIN
        )
        assert (made.status_code, made.json()["reason"]) == (401, "reauth-required")
        assert rows(store, select(invitations_table)) == []

    @pytest.mark.parametrize(
        "body", [{}, {"role": "owner"}, {"role": "member", "note": "x" * 201}]
    )
    def test_a_body_with_no_role_of_the_set_is_refused(self, web, body):
        client, _ = web
        made = client.post("/accounts/invitations", json=body, headers=SAME_ORIGIN)
        assert made.status_code == 400

    def test_a_person_makes_an_account_with_its_role(self, web):
        client, store = web
        code = invite(client, role="administrator")
        accept(client, code, name="Priya")
        made = account_named(store, "Priya")
        assert (made.role, made.kind, made.disabled_at) == (
            "administrator",
            "person",
            None,
        )
        [principal] = rows(
            store,
            select(principals_table).where(
                principals_table.c.owner_id == made.owner_id
            ),
        )
        assert principal.link_method == "invitation"
        assert rows(store, select(invitations_table)) == []
        assert "account_created" in events(store)
        assert client.get("/accounts/list").status_code == 200

    def test_a_used_invitation_is_refused(self, web):
        client, store = web
        code = invite(client)
        accept(client, code)
        again = options(client, code, "Mallory")
        assert again.status_code == 400
        assert len(rows(store, select(accounts_table.c.owner_id))) == 2

    def test_two_registrations_of_one_invitation_make_one_account(self, web):
        """Two registrations start on one Invitation and finish one after
        the other: the second finds the Invitation gone. The test is
        sequential; it does not race the two transactions."""
        client, store = web
        code = invite(client)
        client.cookies.clear()
        first = options(client, code)
        first_cookie = dict(client.cookies)
        second = options(client, code, "Mallory")
        assert register(client, second).status_code == 200
        client.cookies.clear()
        client.cookies.update(first_cookie)
        assert register(client, first).status_code == 400
        names = sorted(row.name for row in rows(store, select(accounts_table.c.name)))
        assert names == ["Mallory", "operator"]

    def test_a_revoked_invitation_is_refused(self, web):
        client, store = web
        code = invite(client)
        [row] = rows(store, select(invitations_table.c.digest))
        admin = client.cookies[SESSION_COOKIE]
        client.cookies.clear()
        started = options(client, code)
        client.cookies.set(SESSION_COOKIE, admin)
        revoked = client.delete(
            f"/accounts/invitations/{row.digest}", headers=SAME_ORIGIN
        )
        assert revoked.status_code == 204, revoked.text
        assert "invitation_revoked" in events(store)
        assert rows(store, select(login_records_table)) == []
        assert register(client, started).status_code == 400
        assert options(client, code).status_code == 400
        assert len(rows(store, select(accounts_table.c.owner_id))) == 1

    def test_a_revoke_before_the_login_record_is_refused(self, web, monkeypatch):
        """A revoke commits after the start reads the Invitation and before
        it keeps the login record: the start answers the refusal of an
        Invitation that is not valid, not a server error."""
        client, store = web
        code = invite(client)
        opened = Invitations.open_invitation

        async def revoked_after_the_read(self, code):
            found = await opened(self, code)
            async with self._transaction(writes=True) as connection:
                await connection.execute(delete(invitations_table))
            return found

        monkeypatch.setattr(Invitations, "open_invitation", revoked_after_the_read)
        client.cookies.clear()
        refused = options(client, code)
        assert refused.status_code == 400, refused.text
        assert refused.json()["message"] == (
            "The invitation is not valid. Ask an administrator for a new one."
        )
        assert rows(store, select(login_records_table)) == []

    def test_its_registration_has_its_own_login_purpose(self, web):
        """An Invitation's login record is never a ``passkey`` record, so
        the passkey add of a session refuses it."""
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        code = invite(client)
        client.cookies.clear()
        started = options(client, code)
        [record] = rows(store, select(login_records_table.c.purpose))
        assert record.purpose == "invitation"
        client.cookies.set(SESSION_COOKIE, admin)
        added = client.post(
            "/account/passkeys",
            json={"credential": Authenticator().created(started.json())},
            headers=SAME_ORIGIN,
        )
        assert added.status_code == 400, added.text
        assert len(rows(store, select(passkeys_table))) == 1

    def test_a_login_record_with_no_name_is_refused(self, web):
        client, store = web
        code = invite(client)
        client.cookies.clear()
        started = options(client, code)
        write(store, update(login_records_table).values(name=None))
        refused = register(client, started)
        assert refused.status_code == 400, refused.text
        assert refused.json()["message"] == "The step expired. Start again."
        assert len(rows(store, select(accounts_table.c.owner_id))) == 1

    def test_the_page_reads_its_limits_from_the_list(self, web):
        """The Accounts and Teams page names the life of an Invitation and the
        recent-login window from the values that the list sends."""
        client, _ = web
        listed = client.get("/accounts/list").json()
        assert (listed["invitation_days"], listed["recent_login_minutes"]) == (7, 15)
        page = client.get("/accounts", headers={"Accept": "text/html"}).text
        assert "7 days" not in page
        assert "15 minutes" not in page

    def test_an_expired_invitation_is_refused(self, web):
        client, store = web
        code = invite(client)
        write(
            store,
            update(invitations_table).values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1)
            ),
        )
        client.cookies.clear()
        assert options(client, code).status_code == 400

    def test_an_invitation_for_a_principal_that_has_an_account_is_refused(self, web):
        """The seeded passkey of ``operator`` holds the credential ID
        ``b"operator"``: a registration of that passkey names a Principal
        that has an account."""
        client, store = web
        code = invite(client)
        client.cookies.clear()
        started = options(client, code)
        held = Authenticator(credential_id=b"operator")
        refused = register(client, started, held)
        assert refused.status_code == 409, refused.text
        assert len(rows(store, select(invitations_table))) == 1
        assert len(rows(store, select(accounts_table.c.owner_id))) == 1

    def test_the_invitation_page_opens_a_passkey_registration(self, web):
        client, _ = web
        client.cookies.clear()
        page = client.get("/invitation", headers={"Accept": "text/html"})
        assert page.status_code == 200
        assert "Make a passkey" in page.text
        assert f'maxlength="{MAX_ACCOUNT_NAME_CHARS}"' in page.text

    def test_the_new_passkey_logs_in(self, web):
        client, _ = web
        device = accept(client, invite(client))
        client.cookies.clear()
        assert log_in(client, device).status_code == 200

    @pytest.mark.parametrize(
        ("role", "status"), [("member", 400), ("administrator", 200)]
    )
    def test_a_passkey_logs_in_while_the_source_is_off_only_for_an_administrator(
        self, web, role, status
    ):
        """The passkey login reads :func:`katra.account_rows.way_in`, the rule
        that :func:`katra.account_rows.can_log_in` and the guard of ADR 0143
        read. A refusal names ``no-way-in``, not the word of a Machine
        Account."""
        client, store = web
        device = accept(client, invite(client, role=role))
        write(store, update(identity_sources_table).values(enabled=False))
        client.cookies.clear()
        assert log_in(client, device).status_code == status
        if status == 400:
            refused = rows(
                store, select(audit_records_table.c.event, audit_records_table.c.detail)
            )
            assert refused[-1].event == "login_refused"
            assert '"no-way-in"' in refused[-1].detail


@pytest.mark.member
class TestAMember:
    def test_each_administrative_route_refuses_a_member(self, web):
        client, _ = web
        for method, path in (
            ("get", "/accounts"),
            ("get", "/accounts/operator"),
            ("get", "/accounts/operator/detail"),
            ("post", "/accounts/invitations"),
            ("delete", "/accounts/invitations/" + "a" * 64),
            ("put", "/accounts/operator/role"),
            ("put", "/accounts/operator/status"),
            ("delete", "/accounts/operator"),
            ("get", "/settings"),
        ):
            answer = client.request(method, path, json={}, headers=SAME_ORIGIN)
            assert answer.status_code == 403, (method, path)

    def test_the_side_menu_has_no_settings_entry(self, web):
        client, _ = web
        page = client.get("/", headers={"Accept": "text/html"}).text
        assert 'href="/accounts"' not in page
        assert 'href="/settings"' not in page
        assert 'href="/files"' in page


#: Each administration page, with the path of its entry in the Settings menu.
ADMIN_PAGES = {
    "/settings": None,
    "/accounts": "/accounts",
    "/accounts/operator": "/accounts",
    "/sign-in": "/sign-in",
    "/frameworks": "/frameworks",
    "/audit": "/audit",
}


@pytest.mark.parametrize(("path", "current"), ADMIN_PAGES.items())
def test_each_administration_page_shows_the_settings_menu(web, path, current):
    """The page holds the one menu of ``ADMIN_MENU``, with only its own entry
    marked, and the sidebar holds Settings as its one administration entry."""
    client, _ = web
    page = client.get(path, headers={"Accept": "text/html"}).text
    assert admin_menu(current) in page
    sidebar = page[page.index('<nav id="sidebar-navigation"') :]
    sidebar = sidebar[: sidebar.index("</nav>")]
    admin_paths = {
        entry_path.partition("#")[0]
        for _, entries in ADMIN_MENU
        for _, entry_path in entries
    }
    assert [p for p in admin_paths if f'href="{p}"' in sidebar] == ["/settings"]
    assert page.count('aria-current="page"') == (current is not None)


def test_the_settings_menu_lists_frameworks_with_the_deployment():
    """Frameworks sets what an analysis covers, so it follows Analysis in the
    Deployment group, and People and access holds only the access pages."""
    labels = {group: [label for label, _ in entries] for group, entries in ADMIN_MENU}
    assert labels == {
        "Deployment": [
            "Models and vendors",
            "Analysis",
            "Frameworks",
            "Limits",
            "Brand",
            "Environment",
            "Diagram reader",
        ],
        "People and access": ["Accounts and Teams", "Sign-in"],
        "Records": ["Audit"],
    }


def test_each_entry_of_the_settings_menu_has_a_page():
    """Each entry of ``ADMIN_MENU`` that opens a page of its own is a key of
    ``ADMIN_PAGES``, and each other entry is a place on the Settings page."""
    paths = {path for _, entries in ADMIN_MENU for _, path in entries}
    pages = {path for path in paths if "#" not in path}
    assert pages == {current for current in ADMIN_PAGES.values() if current}
    assert {path.partition("#")[0] for path in paths - pages} == {"/settings"}


def test_teams_leads_to_the_teams_tab(web):
    client, _ = web
    moved = client.get("/teams", follow_redirects=False)
    assert (moved.status_code, moved.headers["location"]) == (
        308,
        "/accounts?tab=teams",
    )


def test_the_settings_menu_refuses_a_path_with_no_entry():
    with pytest.raises(ValueError, match="/nowhere"):
        admin_menu("/nowhere")


def _demote(client, owner_id: str):
    return client.put(
        f"/accounts/{owner_id}/role", json={"role": "member"}, headers=SAME_ORIGIN
    )


class TestARoleChange:
    def test_it_applies_at_the_next_request(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        bob = act_as(client, store, "bob")
        assert client.get("/accounts/list").status_code == 403
        client.cookies.set(SESSION_COOKIE, admin)
        promoted = client.put(
            "/accounts/bob/role", json={"role": "administrator"}, headers=SAME_ORIGIN
        )
        assert promoted.status_code == 200, promoted.text
        client.cookies.set(SESSION_COOKIE, bob)
        assert client.get("/accounts/list").status_code == 200
        assert "role_changed" in events(store)

    def test_it_needs_a_recent_login(self, web):
        client, store = web
        act_as(client, store, "bob", role="administrator")
        write(
            store,
            update(sessions_table).values(
                login_at=datetime.now(UTC) - timedelta(minutes=20)
            ),
        )
        refused = _demote(client, "operator")
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "reauth-required",
        )

    def test_the_last_administrator_keeps_the_role(self, web):
        client, store = web
        refused = _demote(client, "operator")
        assert refused.status_code == 409, refused.text
        assert "no administrator" in refused.json()["message"]
        assert account_role(store, "operator") == "administrator"

    def test_another_administrator_who_can_log_in_lets_it_pass(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "ada", role="administrator")
        client.cookies.set(SESSION_COOKIE, admin)
        assert _demote(client, "operator").status_code == 200
        assert account_role(store, "operator") == "member"

    def test_a_passkey_principal_with_no_passkey_does_not_count(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "ada", role="administrator")
        write(store, delete(passkeys_table).where(passkeys_table.c.id == "passkey-ada"))
        client.cookies.set(SESSION_COOKIE, admin)
        assert _demote(client, "operator").status_code == 409

    def test_a_passkey_of_another_host_does_not_count(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "ada", role="administrator")
        write(
            store,
            update(passkeys_table)
            .where(passkeys_table.c.id == "passkey-ada")
            .values(rp_id="katra.example.com"),
        )
        client.cookies.set(SESSION_COOKIE, admin)
        assert _demote(client, "operator").status_code == 409

    def test_a_disabled_administrator_does_not_count(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "ada", role="administrator")
        write(
            store,
            update(accounts_table)
            .where(accounts_table.c.owner_id == "ada")
            .values(disabled_at=datetime.now(UTC)),
        )
        client.cookies.set(SESSION_COOKIE, admin)
        assert _demote(client, "operator").status_code == 409

    def test_an_administrator_s_passkeys_count_while_the_passkey_source_is_off(
        self, web
    ):
        from katra.sql_store import identity_sources as identity_sources_table

        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "ada", role="administrator")
        write(store, update(identity_sources_table).values(enabled=False))
        client.cookies.set(SESSION_COOKIE, admin)
        assert _demote(client, "operator").status_code == 200

    def test_a_machine_account_keeps_the_member_role(self, web):
        from tests.test_machine_accounts import make_machine

        client, store = web
        owner_id = make_machine(client)
        refused = client.put(
            f"/accounts/{owner_id}/role",
            json={"role": "administrator"},
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 409
        assert account_role(store, owner_id) == "member"

    def test_an_unknown_account_is_not_found(self, web):
        client, _ = web
        assert _demote(client, "nobody").status_code == 404


def account_role(store, owner_id: str) -> str:
    [row] = rows(
        store,
        select(accounts_table.c.role).where(accounts_table.c.owner_id == owner_id),
    )
    return row.role


def _status(client, owner_id: str, enabled: bool):
    return client.put(
        f"/accounts/{owner_id}/status", json={"enabled": enabled}, headers=SAME_ORIGIN
    )


class TestADisable:
    def test_it_ends_the_sessions_and_refuses_the_logins_until_a_re_enable(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        device = accept(client, invite(client), name="Priya")
        priya = client.cookies[SESSION_COOKIE]
        owner_id = account_named(store, "Priya").owner_id
        client.cookies.set(SESSION_COOKIE, admin)
        assert _status(client, owner_id, enabled=False).status_code == 200
        assert "account_disabled" in events(store)
        assert (
            rows(
                store,
                select(sessions_table).where(sessions_table.c.owner_id == owner_id),
            )
            == []
        )
        client.cookies.set(SESSION_COOKIE, priya)
        ended = client.get("/workspace/runs")
        assert (ended.status_code, ended.json()["reason"]) == (401, "session-ended")
        client.cookies.clear()
        assert log_in(client, device).status_code == 400
        client.cookies.set(SESSION_COOKIE, admin)
        assert _status(client, owner_id, enabled=True).status_code == 200
        assert "account_enabled" in events(store)
        client.cookies.clear()
        assert log_in(client, device).status_code == 200

    def test_it_disables_the_api_keys_of_a_machine_account(self, web):
        """``/v1`` refuses a key of a disabled account
        (``tests/test_machine_accounts.py``); the disable reaches the key."""
        from tests.test_machine_accounts import issued, make_machine

        client, store = web
        owner_id = make_machine(client)
        key = issued(store, owner_id)
        assert _status(client, owner_id, enabled=False).status_code == 200
        check = asyncio.run(store.account_tables.machine_accounts.api_key(key))
        assert check.credential is not None
        assert check.credential.account.disabled_at is not None

    def test_a_running_job_runs_on(self, web):
        from tests.factories import admit
        from tests.test_job_store import new_record

        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        record = new_record("bob")
        record.transition("running")
        asyncio.run(admit(store, record))
        client.cookies.set(SESSION_COOKIE, admin)
        assert _status(client, "bob", enabled=False).status_code == 200
        assert asyncio.run(store.get(record.id)).status == "running"

    @pytest.mark.parametrize("enabled", [False, True])
    def test_a_disable_and_a_re_enable_need_a_recent_login(self, web, enabled):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        client.cookies.set(SESSION_COOKIE, admin)
        if enabled:
            assert _status(client, "bob", enabled=False).status_code == 200
        own = sessions_table.c.id_sha256 == secret_digest(admin)
        old = datetime.now(UTC) - timedelta(minutes=20)
        write(store, update(sessions_table).where(own).values(login_at=old))
        refused = _status(client, "bob", enabled=enabled)
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "reauth-required",
        )
        write(
            store, update(sessions_table).where(own).values(login_at=datetime.now(UTC))
        )
        assert _status(client, "bob", enabled=enabled).status_code == 200

    def test_it_fails_the_queued_jobs_of_the_account(self, web):
        from tests.factories import admit
        from tests.test_job_store import new_record

        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        record = new_record("bob")
        asyncio.run(admit(store, record))
        other = new_record("operator")
        asyncio.run(admit(store, other))
        client.cookies.set(SESSION_COOKIE, admin)
        assert _status(client, "bob", enabled=False).status_code == 200
        failed = asyncio.run(store.get(record.id))
        assert (failed.status, failed.error) == ("failed", ACCOUNT_DISABLED_MESSAGE)
        assert failed.failure == JobFailure(kind="account_disabled")
        assert asyncio.run(store.get(other.id)).status == "queued"

    def test_the_last_administrator_stays_enabled(self, web):
        client, store = web
        refused = _status(client, "operator", enabled=False)
        assert refused.status_code == 409
        [row] = rows(
            store,
            select(accounts_table.c.disabled_at).where(
                accounts_table.c.owner_id == "operator"
            ),
        )
        assert row.disabled_at is None
        assert len(rows(store, select(sessions_table))) == 1


def test_a_start_fails_the_queued_jobs_of_a_disabled_account(tiers):  # noqa: F811
    """ADR 0143: the start of the queued jobs fails each job of a disabled
    account, and starts no job of it."""
    from fastapi.testclient import TestClient

    from tests.factories import admit, memory_store
    from tests.test_job_store import new_record
    from tests.test_webapp import startup_for
    from webapp.main import create_app
    from webapp.workspace import Workspace

    store = memory_store()
    record = new_record("bob")
    asyncio.run(admit(store, record))
    write(
        store,
        update(accounts_table)
        .where(accounts_table.c.owner_id == "bob")
        .values(disabled_at=datetime.now(UTC)),
    )
    with TestClient(create_app(startup_for(tiers), Workspace(store=store))):
        failed = asyncio.run(store.get(record.id))
    assert (failed.status, failed.error) == ("failed", ACCOUNT_DISABLED_MESSAGE)


class TestTheGuardOnTwoConnections:
    """ADR 0143: the guard locks the ``install`` row before it counts, so two
    changes at once that would each leave no administrator cannot both
    pass. Only the ``postgres`` case runs the row lock of ``lock_install``:
    SQLite ignores ``FOR UPDATE``, and its write transaction holds the
    database's write lock instead."""

    @pytest.mark.parametrize(
        "database", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_two_demotions_at_once_leave_one_administrator(self, tmp_path, database):
        from katra.store_backends import build_store
        from tests.sql_stores import postgres_env, sql_env

        env = {"sqlite": sql_env, "postgres": postgres_env}[database](tmp_path)
        store = build_store(env)

        async def both():
            # Each step runs on this one loop, because an asyncpg pool keeps
            # its connections on the loop that opened them.
            try:
                for owner_id in ("ada", "bob"):
                    await seed_login(store, owner_id, role="administrator")
                return await asyncio.gather(
                    *(
                        store.account_tables.accounts.change_role(
                            owner_id, "member", actor=Actor(), rp_id="localhost"
                        )
                        for owner_id in ("ada", "bob")
                    )
                )
            finally:
                await store.close()

        results = in_thread(both())
        assert sorted(isinstance(result, list) for result in results) == [False, True]
        assert "no-administrator" in results


class TestTheAdministratorsReads:
    @pytest.mark.parametrize(
        "path", ["/workspace/runs", "/workspace/files", "/workspace/controls"]
    )
    def test_a_list_takes_the_account_parameter_with_a_record_first(self, web, path):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        client.cookies.set(SESSION_COOKIE, admin)
        listed = client.get(path, params={"account": "bob"})
        assert listed.status_code == 200, listed.text
        [read] = rows(
            store,
            select(audit_records_table.c.target_id, audit_records_table.c.detail).where(
                audit_records_table.c.event == "access_any"
            ),
        )
        assert read.target_id == "bob"

    @pytest.mark.parametrize(
        "path", ["/workspace/runs", "/workspace/files", "/workspace/controls"]
    )
    def test_a_member_s_list_of_another_account_reads_as_not_found(self, web, path):
        client, store = web
        act_as(client, store, "bob")
        assert client.get(path, params={"account": "operator"}).status_code == 404

    def test_the_list_holds_the_jobs_of_that_account(self, web):
        from tests.test_login import TestAnEndedSession

        client, store = web
        job = TestAnEndedSession().foreign_job(store)
        assert client.get("/workspace/runs").json() == []
        listed = client.get("/workspace/runs", params={"account": "bob"}).json()
        assert [row["run"] for row in listed] == [job]

    def test_a_failed_record_refuses_the_read(self, web, monkeypatch):
        from katra.audit_records import AuditRecords

        client, store = web
        act_as(client, store, "bob")
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, in_thread(seed_login(store, "operator")))

        async def broken(self, entry):
            raise OSError("the audit write failed")

        monkeypatch.setattr(AuditRecords, "audit", broken)
        with pytest.raises(OSError):
            client.get("/workspace/runs", params={"account": "bob"})

    def test_a_demotion_closes_the_stream_of_another_account_s_job(self, web):
        from katra.jobs import StreamClose
        from tests.test_login import TestAnEndedSession, stream_request
        from webapp.login import check_stream

        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        ada = act_as(client, store, "ada", role="administrator")
        job = TestAnEndedSession().foreign_job(store)
        request = stream_request(client, ada)
        assert asyncio.run(check_stream(request, job)) is None
        client.cookies.set(SESSION_COOKIE, admin)
        assert _demote(client, "ada").status_code == 200
        assert asyncio.run(check_stream(request, job)) == StreamClose(None)


class TestTheAccountPage:
    def test_it_shows_the_account_and_marks_a_recovery_account(self, web):
        client, store = web
        write(
            store,
            update(accounts_table)
            .where(accounts_table.c.owner_id == "operator")
            .values(made_by_recovery=True),
        )
        page = client.get("/accounts/operator", headers={"Accept": "text/html"})
        assert page.status_code == 200
        detail = client.get("/accounts/operator/detail").json()
        assert detail["made_by_recovery"] is True
        assert detail["sessions"] == 1
        [principal] = detail["principals"]
        assert [passkey["name"] for passkey in principal["passkeys"]] == ["Seeded"]
        listed = client.get("/accounts/list").json()["accounts"]
        assert [row["made_by_recovery"] for row in listed] == [True]

    def test_an_unknown_account_is_not_found(self, web):
        client, _ = web
        assert client.get("/accounts/nobody/detail").status_code == 404

    def test_the_page_names_each_link_method_in_words(self):
        """The page's table of words holds one entry for each link method."""
        from pathlib import Path
        from typing import get_args

        from katra.account_model import LinkMethod

        script = Path(__file__).resolve().parents[1] / "webapp/static/account.js"
        table = re.search(r"const joined = \{(.*?)\};", script.read_text(), re.DOTALL)
        assert table, "account.js holds no table of link methods"
        keys = re.findall(r"^\s*(\w+):", table[1], re.MULTILINE)
        assert keys == list(get_args(LinkMethod))


def test_an_administrator_s_amendment_makes_a_job_of_the_owner(tiers):  # noqa: F811
    """ADR 0149: a job that an administrator starts from another account's
    job belongs to that account, so it counts against that account's
    limits."""
    from tests.factories import seed_account
    from tests.test_amendments import _amend
    from tests.test_pause import waiting
    from tests.test_webapp_questions import seeded_client

    client, store = seeded_client(tiers)
    with client:
        in_thread(seed_account(store, "bob"))
        job = waiting(store, owner="bob")
        amended = _amend(client, job)
        assert amended.status_code == 200, amended.text
        child = asyncio.run(store.get(amended.json()["run"]))
    assert child.owner_id == "bob"
    assert "access_any" in events(store)


def test_an_administrator_s_amendment_counts_against_the_owner_s_limits(
    tiers,  # noqa: F811
):
    """ADR 0149: the admission counts the owner's jobs, not the
    administrator's. ``bob`` holds his one slot with a running job, so the
    administrator's amendment of his paused job is refused."""
    from tests.factories import admit, seed_account
    from tests.test_amendments import _amend
    from tests.test_job_store import new_record
    from tests.test_pause import waiting
    from tests.test_webapp_questions import seeded_client

    client, store = seeded_client(tiers)
    with client:
        in_thread(seed_account(store, "bob"))
        job = waiting(store, owner="bob")
        busy = new_record("bob")
        busy.transition("running")
        asyncio.run(admit(store, busy))
        refused = _amend(client, job)
    assert refused.status_code == 409, refused.text
    assert refused.json()["message"] == (
        "This account runs or queues as many analyses as its limit allows."
        " Wait for one to finish."
    )
    assert len(asyncio.run(store.owned_jobs("bob"))) == 2
