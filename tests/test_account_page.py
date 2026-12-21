"""The account page: passkeys, Sessions and Link Codes, through the routes of
the web app (ADRs 0139, 0144, 0151).

The ``web`` fixture logs the client in as the seeded administrator
``operator``. A person account with a real passkey comes from an Invitation
(:func:`person`).
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from katra.account_model import secret_digest
from katra.link_codes import LinkCodes
from katra.passkeys import Passkeys
from katra.sql_store import accounts as accounts_table
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import invitations as invitations_table
from katra.sql_store import link_codes as link_codes_table
from katra.sql_store import login_records as login_records_table
from katra.sql_store import passkeys as passkeys_table
from katra.sql_store import principals as principals_table
from katra.sql_store import sessions as sessions_table
from tests import test_machine_accounts
from tests.factories import seed_machine
from tests.passkeys import Authenticator, text64
from tests.test_administration import accept, account_named, invite
from tests.test_login import log_in, rows, write
from tests.test_machine_accounts import SAME_ORIGIN, events, make_key, make_machine
from tests.test_webapp import tiers  # noqa: F401
from webapp.login import SESSION_COOKIE

LINK = re.compile(r"http://localhost:\d+/link#code=([A-Za-z0-9_-]{43})")

#: The web app over a new store, logged in as the administrator ``operator``.
web = test_machine_accounts.web


def person(client, store, name: str = "Priya") -> tuple[str, Authenticator]:
    """A ``member`` account of ``name`` from an Invitation, with one passkey.
    The client keeps the administrator's cookie. Return the owner ID and the
    passkey."""
    admin = client.cookies[SESSION_COOKIE]
    device = accept(client, invite(client), name=name)
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, admin)
    return account_named(store, name).owner_id, device


def make_link_code(client, owner_id: str):
    return client.post(f"/accounts/{owner_id}/link-codes", headers=SAME_ORIGIN)


def link_code(client, owner_id: str) -> str:
    made = make_link_code(client, owner_id)
    assert made.status_code == 201, made.text
    found = LINK.fullmatch(made.json()["link"])
    assert found, made.json()
    return found[1]


def targets(store, event: str) -> list[tuple[str | None, str | None]]:
    """The target of each Audit Record of ``event``."""
    return [
        (row.target_kind, row.target_id)
        for row in rows(
            store,
            select(
                audit_records_table.c.target_kind, audit_records_table.c.target_id
            ).where(audit_records_table.c.event == event),
        )
    ]


def an_hour_ago(store) -> None:
    write(
        store,
        update(sessions_table).values(
            login_at=datetime.now(UTC) - timedelta(minutes=20)
        ),
    )


class TestALinkCode:
    def test_its_link_shows_once_and_the_store_holds_a_digest(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        made = make_link_code(client, owner_id)
        assert made.status_code == 201, made.text
        assert made.headers["cache-control"] == "no-store"
        code = LINK.fullmatch(made.json()["link"])[1]
        [row] = rows(store, select(link_codes_table))
        assert (row.digest, row.owner_id, row.created_by) == (
            secret_digest(code),
            owner_id,
            "operator",
        )
        assert row.expires_at - row.created_at == timedelta(days=7)
        # A person's code leaves only in its link (maintainer ruling R3).
        assert set(made.json()) == {"link", "id", "expires_at"}
        detail = client.get(f"/accounts/{owner_id}/detail")
        assert [item["id"] for item in detail.json()["link_codes"]] == [row.digest]
        assert code not in detail.text
        assert "link_code_created" in events(store)
        assert targets(store, "link_code_created") == [("account", owner_id)]

    def test_it_needs_a_recent_login(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        an_hour_ago(store)
        made = make_link_code(client, owner_id)
        assert (made.status_code, made.json()["reason"]) == (401, "reauth-required")
        assert rows(store, select(link_codes_table)) == []

    def test_a_member_cannot_make_one(self, web):
        client, store = web
        owner_id, device = person(client, store)
        client.cookies.clear()
        assert log_in(client, device).status_code == 200
        assert make_link_code(client, owner_id).status_code == 403

    def test_a_machine_account_gets_one_for_its_oidc_identity(self, web):
        """A Machine Account's Link Code binds its OIDC identity through
        ``POST /v1/account/link`` (ADR 0146); the code leaves the service
        also as a bare code for the program."""
        client, store = web
        owner_id = make_machine(client)
        made = make_link_code(client, owner_id)
        assert made.status_code == 201, made.text
        assert set(made.json()) == {"link", "code", "id", "expires_at"}
        assert made.json()["link"].endswith(made.json()["code"])
        assert client.get(f"/accounts/{owner_id}/detail").json()["takes_link_code"]
        assert [row.owner_id for row in rows(store, select(link_codes_table))] == [
            owner_id
        ]

    def test_an_unknown_account_gets_none(self, web):
        client, store = web
        assert make_link_code(client, "nobody").status_code == 404
        assert rows(store, select(link_codes_table)) == []

    def test_a_person_with_no_passkey_principal_gets_none(self, web):
        """A person who logs in through an OIDC source has a Principal, but no
        passkey Principal, so a Link Code of the account could never be used."""
        client, store = web
        owner_id, _ = person(client, store)
        write(
            store,
            delete(principals_table).where(principals_table.c.owner_id == owner_id),
        )
        asyncio.run(seed_machine(store, "priya-oidc", owner_id=owner_id))
        kind = select(accounts_table.c.kind).where(
            accounts_table.c.owner_id == owner_id
        )
        assert [row.kind for row in rows(store, kind)] == ["person"]
        refused = make_link_code(client, owner_id)
        assert refused.status_code == 409, refused.text
        assert "no passkey login" in refused.json()["message"]
        assert rows(store, select(link_codes_table)) == []
        assert (
            client.get(f"/accounts/{owner_id}/detail").json()["takes_link_code"]
            is False
        )
        assert client.get("/accounts/operator/detail").json()["takes_link_code"] is True

    def test_an_administrator_revokes_it(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        link_code(client, owner_id)
        [row] = rows(store, select(link_codes_table.c.digest))
        revoked = client.delete(
            f"/accounts/{owner_id}/link-codes/{row.digest}", headers=SAME_ORIGIN
        )
        assert revoked.status_code == 204, revoked.text
        assert rows(store, select(link_codes_table)) == []
        assert "link_code_revoked" in events(store)
        again = client.delete(
            f"/accounts/{owner_id}/link-codes/{row.digest}", headers=SAME_ORIGIN
        )
        assert again.status_code == 404

    def test_a_disable_deletes_the_link_codes_of_the_account(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        other_id, _ = person(client, store, "Sam")
        link_code(client, owner_id)
        link_code(client, other_id)
        disabled = client.put(
            f"/accounts/{owner_id}/status", json={"enabled": False}, headers=SAME_ORIGIN
        )
        assert disabled.status_code == 200, disabled.text
        assert [row.owner_id for row in rows(store, select(link_codes_table))] == [
            other_id
        ]
        disabled_account = client.get(f"/accounts/{owner_id}/detail").json()
        assert disabled_account["link_codes"] == []
        assert make_link_code(client, owner_id).status_code == 409


def open_link(client, code: str):
    """The first step of a Link Code, as a person with no session takes it."""
    client.cookies.clear()
    return client.post("/link/options", json={"code": code}, headers=SAME_ORIGIN)


def finish_link(client, started, remove=(), device: Authenticator | None = None):
    device = Authenticator() if device is None else device
    return client.post(
        "/link/passkey",
        json={
            "credential": device.created(started.json()["options"]),
            "remove": list(remove),
        },
        headers=SAME_ORIGIN,
    )


def passkey_ids(store, owner_id: str) -> list[str]:
    return [
        row.id
        for row in rows(
            store,
            select(passkeys_table.c.id)
            .join(
                principals_table, principals_table.c.id == passkeys_table.c.principal_id
            )
            .where(principals_table.c.owner_id == owner_id),
        )
    ]


class TestTheUseOfALinkCode:
    def test_a_revoke_before_the_login_record_is_refused(self, web, monkeypatch):
        """A revoke commits after the start reads the Link Code and before
        it keeps the login record: the start answers the refusal of a Link
        Code that is not valid, not a server error."""
        client, store = web
        owner_id, _ = person(client, store)
        code = link_code(client, owner_id)
        opened = LinkCodes.open_link_code

        async def revoked_after_the_read(self, code):
            found = await opened(self, code)
            async with self._transaction(writes=True) as connection:
                await connection.execute(delete(link_codes_table))
            return found

        monkeypatch.setattr(LinkCodes, "open_link_code", revoked_after_the_read)
        refused = open_link(client, code)
        assert refused.status_code == 400, refused.text
        assert refused.json()["message"] == (
            "The Link Code is not valid. Ask an administrator for a new one."
        )
        assert rows(store, select(login_records_table)) == []

    def test_it_registers_a_passkey_and_removes_the_checked_ones(self, web):
        client, store = web
        owner_id, old = person(client, store)
        [old_id] = passkey_ids(store, owner_id)
        code = link_code(client, owner_id)
        started = open_link(client, code)
        assert started.status_code == 200, started.text
        assert started.json()["account"] == "Priya"
        assert [item["id"] for item in started.json()["passkeys"]] == [old_id]
        # The options step does not know the checked set, so it excludes each
        # passkey of the account: a device cannot replace one in place.
        excluded = started.json()["options"]["excludeCredentials"]
        assert [item["id"] for item in excluded] == [text64(old.credential_id)]
        new = Authenticator()
        finished = finish_link(client, started, [old_id], new)
        assert finished.status_code == 200, finished.text
        [new_id] = passkey_ids(store, owner_id)
        assert new_id != old_id
        [session] = rows(
            store, select(sessions_table).where(sessions_table.c.owner_id == owner_id)
        )
        assert session.passkey_id == new_id
        assert rows(store, select(link_codes_table)) == []
        written = events(store)
        for event in ("link_code_used", "passkey_removed", "passkey_added"):
            assert event in written
        client.cookies.clear()
        assert log_in(client, new).status_code == 200
        assert log_in(client, old).status_code == 400

    def test_an_unchecked_passkey_and_its_sessions_stay(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        [old_id] = passkey_ids(store, owner_id)
        started = open_link(client, link_code(client, owner_id))
        assert finish_link(client, started).status_code == 200
        assert old_id in passkey_ids(store, owner_id)
        assert len(passkey_ids(store, owner_id)) == 2
        named = rows(
            store, select(sessions_table).where(sessions_table.c.passkey_id == old_id)
        )
        assert len(named) == 1

    def test_it_removes_no_passkey_of_another_account(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        other_id, _ = person(client, store, "Sam")
        [other_key] = passkey_ids(store, other_id)
        started = open_link(client, link_code(client, owner_id))
        assert finish_link(client, started, [other_key]).status_code == 200
        assert passkey_ids(store, other_id) == [other_key]

    @pytest.mark.parametrize("how", ["used", "revoked", "expired", "disabled"])
    def test_a_code_that_is_gone_is_refused(self, web, how):
        client, store = web
        owner_id, _ = person(client, store)
        admin = client.cookies[SESSION_COOKIE]
        code = link_code(client, owner_id)
        started = open_link(client, code)
        client.cookies.set(SESSION_COOKIE, admin)
        if how == "used":
            assert finish_link(client, open_link(client, code)).status_code == 200
        elif how == "revoked":
            [row] = rows(store, select(link_codes_table.c.digest))
            client.delete(
                f"/accounts/{owner_id}/link-codes/{row.digest}", headers=SAME_ORIGIN
            )
        elif how == "expired":
            write(
                store,
                update(link_codes_table).values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=1)
                ),
            )
        else:
            client.put(
                f"/accounts/{owner_id}/status",
                json={"enabled": False},
                headers=SAME_ORIGIN,
            )
        client.cookies.clear()
        assert finish_link(client, started).status_code == 400
        assert open_link(client, code).status_code == 400
        assert len(passkey_ids(store, owner_id)) == (2 if how == "used" else 1)

    def test_each_refused_code_counts_in_the_login_row(self, web):
        client, _ = web
        for _ in range(10):
            assert open_link(client, "x" * 43).status_code == 400
        limited = open_link(client, "x" * 43)
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) > 0

    def test_a_refused_registration_counts_in_the_login_row(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        admin = client.cookies[SESSION_COOKIE]
        for _ in range(10):
            client.cookies.set(SESSION_COOKIE, admin)
            assert open_link(client, link_code(client, owner_id)).status_code == 200
            refused = client.post(
                "/link/passkey",
                json={"credential": {"id": "x", "response": {}}, "remove": []},
                headers=SAME_ORIGIN,
            )
            assert refused.status_code == 400
        assert open_link(client, "y" * 43).status_code == 429

    def test_a_passkey_that_another_account_holds_is_refused(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        _, held = person(client, store, "Sam")
        started = open_link(client, link_code(client, owner_id))
        held_again = Authenticator(credential_id=held.credential_id)
        assert finish_link(client, started, (), held_again).status_code == 409
        assert len(rows(store, select(link_codes_table))) == 1

    def test_the_bound_counts_the_passkeys_left_after_the_removal(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        [principal_id] = [
            row.id
            for row in rows(
                store,
                select(principals_table.c.id).where(
                    principals_table.c.owner_id == owner_id
                ),
            )
        ]
        for number in range(9):
            write(
                store,
                passkeys_table.insert().values(
                    id=f"extra-{number}",
                    principal_id=principal_id,
                    credential_id=f"extra-{number}".encode(),
                    public_key=b"seeded",
                    sign_count=0,
                    transports="[]",
                    name="Extra",
                    rp_id="localhost",
                    created_at=datetime.now(UTC),
                ),
            )
        admin = client.cookies[SESSION_COOKIE]
        started = open_link(client, link_code(client, owner_id))
        assert finish_link(client, started).status_code == 409
        client.cookies.set(SESSION_COOKIE, admin)
        started = open_link(client, link_code(client, owner_id))
        assert finish_link(client, started, ["extra-0"]).status_code == 200
        assert len(passkey_ids(store, owner_id)) == 10


def remove(client, owner_id: str, passkey_id: str):
    return client.delete(
        f"/accounts/{owner_id}/passkeys/{passkey_id}", headers=SAME_ORIGIN
    )


def as_person(client, device: Authenticator) -> None:
    """Log in with ``device`` in place of the administrator."""
    client.cookies.clear()
    assert log_in(client, device).status_code == 200


def add_passkey(client) -> Authenticator:
    """Register a new passkey on the caller's account."""
    options = client.post("/account/passkeys/options", headers=SAME_ORIGIN)
    device = Authenticator()
    added = client.post(
        "/account/passkeys",
        json={"credential": device.created(options.json())},
        headers=SAME_ORIGIN,
    )
    assert added.status_code == 201, added.text
    return device


class TestThePersonRemovesAPasskey:
    def test_it_ends_the_sessions_of_the_passkey_and_keeps_the_others(self, web):
        client, store = web
        owner_id, first = person(client, store)
        as_person(client, first)
        second = add_passkey(client)
        [first_id, second_id] = passkey_ids(store, owner_id)
        mine = client.cookies[SESSION_COOKIE]
        as_person(client, second)
        removed = remove(client, owner_id, first_id)
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"session_ended": False, "other_sessions": 0}
        assert passkey_ids(store, owner_id) == [second_id]
        left = rows(
            store, select(sessions_table).where(sessions_table.c.owner_id == owner_id)
        )
        assert [row.passkey_id for row in left] == [second_id]
        client.cookies.set(SESSION_COOKIE, mine)
        assert client.get("/workspace/runs").json()["reason"] == "session-ended"
        assert "passkey_removed" in events(store)
        assert set(targets(store, "session_ended")) == {("account", owner_id)}

    def test_a_removal_of_the_passkey_of_this_session_ends_it(self, web):
        client, store = web
        owner_id, first = person(client, store)
        as_person(client, first)
        add_passkey(client)
        [first_id, _] = passkey_ids(store, owner_id)
        removed = remove(client, owner_id, first_id)
        assert removed.json()["session_ended"] is True
        assert client.get("/workspace/runs").status_code == 401

    def test_it_needs_a_recent_login(self, web):
        client, store = web
        owner_id, first = person(client, store)
        as_person(client, first)
        add_passkey(client)
        an_hour_ago(store)
        [first_id, _] = passkey_ids(store, owner_id)
        refused = remove(client, owner_id, first_id)
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "reauth-required",
        )
        assert len(passkey_ids(store, owner_id)) == 2

    def test_the_last_passkey_of_an_account_with_no_other_principal_stays(self, web):
        client, store = web
        owner_id, first = person(client, store)
        as_person(client, first)
        [first_id] = passkey_ids(store, owner_id)
        refused = remove(client, owner_id, first_id)
        assert refused.status_code == 409, refused.text
        assert passkey_ids(store, owner_id) == [first_id]

    def test_a_passkey_of_another_host_is_no_way_in(self, web):
        client, store = web
        owner_id, first = person(client, store)
        as_person(client, first)
        add_passkey(client)
        [first_id, second_id] = passkey_ids(store, owner_id)
        write(
            store,
            update(passkeys_table)
            .where(passkeys_table.c.id == second_id)
            .values(rp_id="old.example"),
        )
        assert remove(client, owner_id, first_id).status_code == 409
        assert remove(client, owner_id, second_id).status_code == 200

    def test_a_passkey_of_another_account_reads_as_not_found(self, web):
        client, store = web
        owner_id, first = person(client, store)
        other_id, _ = person(client, store, "Sam")
        [other_key] = passkey_ids(store, other_id)
        as_person(client, first)
        assert remove(client, other_id, other_key).status_code == 404
        assert remove(client, owner_id, other_key).status_code == 404
        assert passkey_ids(store, other_id) == [other_key]


class TestAnAdministratorRemovesAPasskey:
    def test_it_removes_the_last_passkey_directly_with_a_record(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        [only] = passkey_ids(store, owner_id)
        removed = remove(client, owner_id, only)
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"session_ended": False, "other_sessions": 0}
        assert client.get("/sessions/list").status_code == 200
        assert passkey_ids(store, owner_id) == []
        assert (
            rows(
                store,
                select(sessions_table).where(sessions_table.c.owner_id == owner_id),
            )
            == []
        )
        assert {"access_any", "passkey_removed"} <= set(events(store))
        assert targets(store, "passkey_removed") == [("account", owner_id)]
        assert set(targets(store, "session_ended")) == {("account", owner_id)}

    def test_it_is_under_the_administrator_guard(self, web, monkeypatch):
        """``operator`` cannot log in when its passkey is of another host. A
        session of such an account ends at its next read (ADR 0139). So the
        test moves the host after the read of ``operator``'s session and
        before the removal, and the guard refuses the removal of the only
        passkey of the other administrator."""
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        device = accept(client, invite(client, role="administrator"), name="Priya")
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, admin)
        owner_id = account_named(store, "Priya").owner_id
        removal = Passkeys.remove_passkey

        async def after_a_host_move(self, *args, **kwargs):
            async with store._transaction(writes=True) as connection:
                await connection.execute(
                    update(passkeys_table)
                    .where(passkeys_table.c.id == "passkey-operator")
                    .values(rp_id="old.example")
                )
            return await removal(self, *args, **kwargs)

        monkeypatch.setattr(Passkeys, "remove_passkey", after_a_host_move)
        [only] = passkey_ids(store, owner_id)
        refused = remove(client, owner_id, only)
        assert refused.status_code == 409, refused.text
        assert "no administrator" in refused.json()["message"]
        assert passkey_ids(store, owner_id) == [only]
        client.cookies.clear()
        assert log_in(client, device).status_code == 200


def listed_sessions(client) -> list[dict]:
    answer = client.get("/sessions/list")
    assert answer.status_code == 200, answer.text
    return answer.json()["sessions"]


def two_sessions(client, store) -> tuple[str, Authenticator, str]:
    """A person with two sessions of one passkey. The client holds the
    newer one. Return the owner ID, the passkey and the older cookie."""
    owner_id, device = person(client, store)
    as_person(client, device)
    older = client.cookies[SESSION_COOKIE]
    as_person(client, device)
    return owner_id, device, older


def live(store, owner_id: str | None = None) -> int:
    query = select(sessions_table.c.id_sha256)
    if owner_id is not None:
        query = query.where(sessions_table.c.owner_id == owner_id)
    return len(rows(store, query))


class TestTheSessionsPage:
    def test_it_lists_each_live_session_with_its_browser_label(self, web):
        client, store = web
        owner_id, _, older = two_sessions(client, store)
        write(
            store,
            update(sessions_table)
            .where(
                sessions_table.c.id_sha256
                != secret_digest(client.cookies[SESSION_COOKIE])
            )
            .where(sessions_table.c.id_sha256 != secret_digest(older))
            .values(last_used_at=datetime.now(UTC) - timedelta(hours=2)),
        )
        listed = listed_sessions(client)
        assert [item["current"] for item in listed] == [True, False]
        assert {item["browser_label"] for item in listed} == {
            "A browser on an unknown system"
        }
        assert live(store, owner_id) == 2
        assert ("session_ended") in events(store)
        page = client.get("/sessions", headers={"Accept": "text/html"})
        assert page.status_code == 200
        assert 'id="sessions-list"' in page.text

    def test_a_person_ends_one_session(self, web):
        client, store = web
        _, _, older = two_sessions(client, store)
        ended = client.delete(f"/sessions/{secret_digest(older)}", headers=SAME_ORIGIN)
        assert ended.status_code == 204, ended.text
        assert secret_digest(older) not in [
            item["id"] for item in listed_sessions(client)
        ]
        client.cookies.set(SESSION_COOKIE, older)
        assert client.get("/workspace/runs").json()["reason"] == "session-ended"

    def test_the_end_needs_a_recent_login(self, web):
        client, store = web
        owner_id, _, older = two_sessions(client, store)
        an_hour_ago(store)
        refused = client.delete(
            f"/sessions/{secret_digest(older)}", headers=SAME_ORIGIN
        )
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "reauth-required",
        )
        assert live(store, owner_id) == 3

    def test_a_session_of_another_account_is_not_found(self, web):
        client, store = web
        admin = secret_digest(client.cookies[SESSION_COOKIE])
        two_sessions(client, store)
        assert (
            client.delete(f"/sessions/{admin}", headers=SAME_ORIGIN).status_code == 404
        )
        assert (
            len(
                rows(
                    store,
                    select(sessions_table).where(sessions_table.c.id_sha256 == admin),
                )
            )
            == 1
        )

    def test_a_person_ends_each_other_session(self, web):
        client, store = web
        owner_id, _, _ = two_sessions(client, store)
        ended = client.delete(f"/accounts/{owner_id}/sessions", headers=SAME_ORIGIN)
        assert ended.status_code == 200, ended.text
        assert ended.json() == {"ended": 2}
        assert [item["current"] for item in listed_sessions(client)] == [True]


class TestAnAdministratorEndsSessions:
    def test_of_one_account(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        other_id, _ = person(client, store, "Sam")
        ended = client.delete(f"/accounts/{owner_id}/sessions", headers=SAME_ORIGIN)
        assert ended.status_code == 200, ended.text
        assert live(store, owner_id) == 0
        assert live(store, other_id) == 1
        assert "access_any" in events(store)
        assert set(targets(store, "session_ended")) == {("account", owner_id)}

    def test_of_the_install_keeps_the_caller_s_session(self, web):
        client, store = web
        person(client, store)
        person(client, store, "Sam")
        ended = client.delete("/sessions", headers=SAME_ORIGIN)
        assert ended.status_code == 200, ended.text
        assert ended.json() == {"ended": 2}
        assert live(store) == 1
        assert client.get("/sessions/list").json()["end_install"] is True

    def test_each_end_needs_a_recent_login(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        an_hour_ago(store)
        for path in ("/sessions", f"/accounts/{owner_id}/sessions"):
            refused = client.delete(path, headers=SAME_ORIGIN)
            assert refused.json()["reason"] == "reauth-required"
        assert live(store) == 2

    def test_a_member_ends_no_session_of_another_account(self, web):
        client, store = web
        other_id, _ = person(client, store, "Sam")
        _, _, _ = two_sessions(client, store)
        assert client.delete("/sessions", headers=SAME_ORIGIN).status_code == 403
        assert client.get("/sessions/list").json()["end_install"] is False
        missing = client.delete(f"/accounts/{other_id}/sessions", headers=SAME_ORIGIN)
        assert missing.status_code == 404
        assert live(store, other_id) == 1


class TestThePersonsOwnPage:
    def test_it_lists_the_passkeys_and_marks_the_one_of_this_session(self, web):
        client, store = web
        owner_id, first = person(client, store)
        as_person(client, first)
        add_passkey(client)
        page = client.get("/account", headers={"Accept": "text/html"})
        assert page.status_code == 200
        assert 'id="passkeys"' in page.text
        detail = client.get("/account/detail").json()
        assert detail["owner_id"] == owner_id
        assert [item["current"] for item in detail["passkeys"]] == [True, False]
        assert ("account", owner_id) in targets(store, "passkey_added")
        assert (detail["max_passkeys"], detail["other_sessions"]) == (10, 1)

    def test_a_new_passkey_takes_the_suggested_name(self, web):
        """#2425 D3: the browser and the system name a passkey, a ``hybrid``
        transport names a phone and ``usb`` names a security key."""
        client, store = web
        _, first = person(client, store)
        as_person(client, first)
        options = client.post("/account/passkeys/options", headers=SAME_ORIGIN)
        response = Authenticator().created(options.json())
        response["response"]["transports"] = ["hybrid", "internal"]
        firefox = {
            **SAME_ORIGIN,
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0",
        }
        client.post("/account/passkeys", json={"credential": response}, headers=firefox)
        names = [
            item["name"] for item in client.get("/account/detail").json()["passkeys"]
        ]
        assert names == ["A browser on an unknown system", "Phone"]

    def test_a_person_renames_a_passkey(self, web):
        client, store = web
        owner_id, first = person(client, store)
        as_person(client, first)
        [passkey_id] = passkey_ids(store, owner_id)
        renamed = client.put(
            f"/account/passkeys/{passkey_id}",
            json={"name": "  Work laptop "},
            headers=SAME_ORIGIN,
        )
        assert renamed.status_code == 204, renamed.text
        [row] = rows(store, select(passkeys_table.c.name))[-1:]
        assert row.name == "Work laptop"
        assert "passkey_renamed" in events(store)
        assert targets(store, "passkey_renamed") == [("account", owner_id)]
        for name in ("", "a\nb", "x" * 101):
            refused = client.put(
                f"/account/passkeys/{passkey_id}",
                json={"name": name},
                headers=SAME_ORIGIN,
            )
            assert refused.status_code == 400

    def test_a_rename_of_another_account_s_passkey_is_refused(self, web):
        client, store = web
        other_id, _ = person(client, store, "Sam")
        [other_key] = passkey_ids(store, other_id)
        renamed = client.put(
            f"/account/passkeys/{other_key}", json={"name": "Mine"}, headers=SAME_ORIGIN
        )
        assert renamed.status_code == 404


class TestTheLoginPromptAtOpen:
    """ADR 0139: a page with a recent-login write asks for a login at open
    when less than 5 minutes of the window are left."""

    @pytest.mark.parametrize(
        ("minutes_ago", "asks"), [(9, False), (11, True), (20, True)]
    )
    def test_each_page_with_such_a_write_reads_the_rule(self, web, minutes_ago, asks):
        client, store = web
        owner_id, _ = person(client, store)
        write(
            store,
            update(sessions_table).values(
                login_at=datetime.now(UTC) - timedelta(minutes=minutes_ago)
            ),
        )
        for path in (
            "/account/detail",
            "/sessions/list",
            "/accounts/list",
            f"/accounts/{owner_id}/detail",
        ):
            data = client.get(path).json()
            assert (data["confirm_login"], data["recent_login_minutes"]) == (
                asks,
                15,
            ), path


def confirm_options(client):
    return client.post("/account/confirm/options", headers=SAME_ORIGIN)


class TestTheConfirmWithAPasskey:
    """The recent-login confirm offers only the passkeys of the session's
    account, so it cannot log in another account by mistake."""

    def test_its_options_allow_only_the_passkeys_of_the_account(self, web):
        client, store = web
        _, first = person(client, store)
        person(client, store, "Sam")
        as_person(client, first)
        second = add_passkey(client)
        options = confirm_options(client)
        assert options.status_code == 200, options.text
        allowed = [item["id"] for item in options.json()["allowCredentials"]]
        assert allowed == [
            text64(first.credential_id),
            text64(second.credential_id),
        ]
        confirmed = client.post(
            "/login",
            json={"credential": first.asserted(options.json())},
            headers=SAME_ORIGIN,
        )
        assert confirmed.status_code == 200, confirmed.text

    def test_the_server_refuses_a_passkey_of_another_account(self, web):
        """The confirm record holds the session that asked for it, so a
        passkey of another account does not log that account in, and the
        session stays."""
        client, store = web
        _, first = person(client, store)
        _, other = person(client, store, "Sam")
        as_person(client, first)
        session = client.cookies.get(SESSION_COOKIE)
        options = confirm_options(client).json()

        confirmed = client.post(
            "/login",
            json={"credential": other.asserted(options)},
            headers=SAME_ORIGIN,
        )

        assert confirmed.status_code == 400, confirmed.text
        assert client.cookies.get(SESSION_COOKIE) == session
        assert client.get("/account/detail").status_code == 200
        [refused] = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "login_refused"
            ),
        )
        assert '"other-account"' in refused.detail

    def test_it_needs_a_session(self, web):
        client, _ = web
        client.cookies.clear()
        assert confirm_options(client).status_code == 401


def test_each_revoke_works_from_a_stale_session(web):
    """A revoke needs no recent login, so an administrator revokes a leaked
    credential at once (#2510)."""
    client, store = web
    owner_id, _ = person(client, store)
    link_code(client, owner_id)
    invite(client)
    machine = make_machine(client)
    key = make_key(client, machine)
    [invitation] = rows(store, select(invitations_table.c.digest))
    [code] = rows(store, select(link_codes_table.c.digest))
    write(
        store,
        update(sessions_table).values(
            login_at=datetime.now(UTC) - timedelta(minutes=20)
        ),
    )

    for path in (
        f"/accounts/invitations/{invitation.digest}",
        f"/accounts/{owner_id}/link-codes/{code.digest}",
        f"/accounts/{machine}/api-keys/{key['id']}",
    ):
        revoked = client.delete(path, headers=SAME_ORIGIN)
        assert revoked.status_code == 204, (path, revoked.text)
