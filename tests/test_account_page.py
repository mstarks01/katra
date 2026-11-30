"""The account page: passkeys, Sessions and Link Codes, through the routes of
the web app (ADRs 0139, 0144, 0151).

The ``web`` fixture logs the client in as the seeded administrator
``operator``. A person account with a real passkey comes from an Invitation
(:func:`person`).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from katra.account_model import digest
from katra.sql_store import link_codes, passkeys, principals, sessions
from tests import test_machine_accounts
from tests.passkeys import Authenticator
from tests.test_administration import accept, account_named, invite
from tests.test_login import log_in, rows, write
from tests.test_machine_accounts import SAME_ORIGIN, events, make_machine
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


def an_hour_ago(store) -> None:
    write(
        store,
        update(sessions).values(login_at=datetime.now(UTC) - timedelta(minutes=20)),
    )


class TestALinkCode:
    def test_its_link_shows_once_and_the_store_holds_a_digest(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        made = make_link_code(client, owner_id)
        assert made.status_code == 201, made.text
        assert made.headers["cache-control"] == "no-store"
        code = LINK.fullmatch(made.json()["link"])[1]
        [row] = rows(store, select(link_codes))
        assert (row.digest, row.owner_id, row.created_by) == (
            digest(code),
            owner_id,
            "operator",
        )
        assert row.expires_at - row.created_at == timedelta(days=7)
        detail = client.get(f"/accounts/{owner_id}/detail")
        assert [item["id"] for item in detail.json()["link_codes"]] == [row.digest]
        assert code not in detail.text
        assert "link_code_created" in events(store)

    def test_it_needs_a_recent_login(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        an_hour_ago(store)
        made = make_link_code(client, owner_id)
        assert (made.status_code, made.json()["reason"]) == (401, "reauth-required")
        assert rows(store, select(link_codes)) == []

    def test_a_member_cannot_make_one(self, web):
        client, store = web
        owner_id, device = person(client, store)
        client.cookies.clear()
        assert log_in(client, device).status_code == 200
        assert make_link_code(client, owner_id).status_code == 403

    def test_a_machine_account_and_an_unknown_account_get_none(self, web):
        client, store = web
        assert make_link_code(client, make_machine(client)).status_code == 409
        assert make_link_code(client, "nobody").status_code == 404
        assert rows(store, select(link_codes)) == []

    def test_an_administrator_revokes_it(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        link_code(client, owner_id)
        [row] = rows(store, select(link_codes.c.digest))
        revoked = client.delete(
            f"/accounts/{owner_id}/link-codes/{row.digest}", headers=SAME_ORIGIN
        )
        assert revoked.status_code == 204, revoked.text
        assert rows(store, select(link_codes)) == []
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
        assert [row.owner_id for row in rows(store, select(link_codes))] == [other_id]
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
            select(passkeys.c.id)
            .join(principals, principals.c.id == passkeys.c.principal_id)
            .where(principals.c.owner_id == owner_id),
        )
    ]


class TestTheUseOfALinkCode:
    def test_it_registers_a_passkey_and_removes_the_checked_ones(self, web):
        client, store = web
        owner_id, old = person(client, store)
        [old_id] = passkey_ids(store, owner_id)
        code = link_code(client, owner_id)
        started = open_link(client, code)
        assert started.status_code == 200, started.text
        assert started.json()["account"] == "Priya"
        assert [item["id"] for item in started.json()["passkeys"]] == [old_id]
        new = Authenticator()
        finished = finish_link(client, started, [old_id], new)
        assert finished.status_code == 200, finished.text
        [new_id] = passkey_ids(store, owner_id)
        assert new_id != old_id
        [session] = rows(store, select(sessions).where(sessions.c.owner_id == owner_id))
        assert session.passkey_id == new_id
        assert rows(store, select(link_codes)) == []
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
        named = rows(store, select(sessions).where(sessions.c.passkey_id == old_id))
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
            [row] = rows(store, select(link_codes.c.digest))
            client.delete(
                f"/accounts/{owner_id}/link-codes/{row.digest}", headers=SAME_ORIGIN
            )
        elif how == "expired":
            write(
                store,
                update(link_codes).values(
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
        assert len(rows(store, select(link_codes))) == 1

    def test_the_bound_counts_the_passkeys_left_after_the_removal(self, web):
        client, store = web
        owner_id, _ = person(client, store)
        [principal_id] = [
            row.id
            for row in rows(
                store, select(principals.c.id).where(principals.c.owner_id == owner_id)
            )
        ]
        for number in range(9):
            write(
                store,
                passkeys.insert().values(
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
