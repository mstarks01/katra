"""The open Invitations and Link Codes that an account made end when an
administrator changes its role, disables it or deletes it, through the routes
of the web app (ADRs 0137, 0143, 0144).

The ``web`` fixture logs the client in as the seeded administrator
``operator``. The administrator ``bob`` makes the codes.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import select

from katra.account_model import Actor
from katra.accounts import Accounts
from katra.code_revokes import may_make
from katra.invitations import Invitations
from katra.link_codes import LinkCodes
from katra.sql_store import accounts as accounts_table
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import invitations as invitations_table
from katra.sql_store import link_codes as link_codes_table
from tests import test_machine_accounts
from tests.test_account_page import link_code, open_link, person
from tests.test_administration import act_as, invite, options
from tests.test_login import rows
from tests.test_machine_accounts import SAME_ORIGIN
from tests.test_webapp import tiers  # noqa: F401
from webapp.accounts_page import _INVITATION_REFUSED, _REFUSED
from webapp.login import NO_INVITATION, SESSION_COOKIE

#: The web app over a new store, logged in as the administrator ``operator``.
web = test_machine_accounts.web

#: Each change of ``bob`` that ends the codes it made, and the cause that
#: each revoke record gives.
CHANGES = {
    "demote": "role-changed",
    "disable": "account-disabled",
    "delete": "account-deleted",
}


def bob_makes_codes(client, store) -> tuple[str, str, str]:
    """``bob``, an administrator, makes an ``administrator`` Invitation and a
    Link Code of the person ``Priya``. The client keeps the cookie of
    ``operator``. Return the two codes and the owner ID of ``Priya``."""
    owner_id, _ = person(client, store)
    admin = client.cookies[SESSION_COOKIE]
    act_as(client, store, "bob", role="administrator")
    invitation = invite(client, role="administrator")
    code = link_code(client, owner_id)
    client.cookies.set(SESSION_COOKIE, admin)
    return invitation, code, owner_id


def change_bob(client, change: str):
    if change == "demote":
        return client.put(
            "/accounts/bob/role", json={"role": "member"}, headers=SAME_ORIGIN
        )
    if change == "disable":
        return client.put(
            "/accounts/bob/status", json={"enabled": False}, headers=SAME_ORIGIN
        )
    return client.request(
        "DELETE", "/accounts/bob", json={"jobs": 0}, headers=SAME_ORIGIN
    )


@pytest.mark.parametrize("change", CHANGES)
def test_an_invitation_of_the_account_admits_nobody(web, change):
    client, store = web
    invitation, _, _ = bob_makes_codes(client, store)
    kept = invite(client, role="member")
    assert change_bob(client, change).status_code == 200
    client.cookies.clear()
    refused = options(client, invitation)
    assert refused.status_code == 400, refused.text
    assert refused.json()["message"] == NO_INVITATION
    assert options(client, kept).status_code == 200
    assert [row.role for row in rows(store, select(invitations_table))] == ["member"]


@pytest.mark.parametrize("change", CHANGES)
def test_a_link_code_of_the_account_registers_nothing(web, change):
    client, store = web
    _, code, owner_id = bob_makes_codes(client, store)
    kept = link_code(client, owner_id)
    assert change_bob(client, change).status_code == 200
    refused = open_link(client, code)
    assert refused.status_code == 400, refused.text
    assert refused.json()["message"] == (
        "The Link Code is not valid. Ask an administrator for a new one."
    )
    assert open_link(client, kept).status_code == 200
    assert len(rows(store, select(link_codes_table))) == 1


@pytest.mark.parametrize("change", CHANGES)
def test_the_audit_chain_holds_each_revoke(web, change):
    client, store = web
    _, _, owner_id = bob_makes_codes(client, store)
    assert change_bob(client, change).status_code == 200
    records = rows(
        store,
        select(
            audit_records_table.c.event,
            audit_records_table.c.owner_id,
            audit_records_table.c.target_id,
            audit_records_table.c.detail,
        ).where(
            audit_records_table.c.event.in_(["invitation_revoked", "link_code_revoked"])
        ),
    )
    cause = CHANGES[change]
    assert sorted(
        (row.event, row.owner_id, row.target_id, json.loads(row.detail))
        for row in records
    ) == [
        (
            "invitation_revoked",
            "operator",
            None,
            {"role": "administrator", "cause": cause},
        ),
        ("link_code_revoked", "operator", owner_id, {"cause": cause}),
    ]
    checked = asyncio.run(
        store.account_tables.audit_records.check_audit(Actor(), "page")
    )
    assert checked == (None, [])


def test_the_account_pages_name_the_maker_of_each_open_code(web):
    client, store = web
    _, _, owner_id = bob_makes_codes(client, store)
    [bob] = rows(
        store, select(accounts_table.c.name).where(accounts_table.c.owner_id == "bob")
    )
    listed = client.get("/accounts/list").json()["invitations"]
    assert [item["made_by"] for item in listed] == [bob.name]
    detail = client.get(f"/accounts/{owner_id}/detail").json()
    assert [code["made_by"] for code in detail["link_codes"]] == [bob.name]


@pytest.mark.parametrize(
    ("method", "suffix", "body", "cause"),
    [
        ("PUT", "/status", {"enabled": False}, "account-disabled"),
        ("DELETE", "", {"jobs": 0}, "account-deleted"),
    ],
)
def test_a_disable_and_a_delete_record_each_link_code_of_the_account(
    web, method, suffix, body, cause
):
    client, store = web
    owner_id, _ = person(client, store)
    link_code(client, owner_id)
    path = f"/accounts/{owner_id}{suffix}"
    assert (
        client.request(method, path, json=body, headers=SAME_ORIGIN).status_code == 200
    )
    assert rows(store, select(link_codes_table)) == []
    [revoked] = rows(
        store,
        select(audit_records_table.c.target_id, audit_records_table.c.detail).where(
            audit_records_table.c.event == "link_code_revoked"
        ),
    )
    assert (revoked.target_id, json.loads(revoked.detail)) == (
        owner_id,
        {"cause": cause},
    )


#: Each change of ``bob`` that another administrator commits after the guard
#: of a request of ``bob`` and before its write, as a call on the store.
LATE_CHANGES = {
    "demote": lambda accounts, actor: accounts.change_role(
        "bob", "member", actor=actor, rp_id="localhost"
    ),
    "disable": lambda accounts, actor: accounts.set_enabled(
        "bob", False, actor=actor, rp_id="localhost"
    ),
}


def change_before(monkeypatch, store_class, method: str, change: str) -> None:
    """Run the ``change`` of ``bob`` in its own transaction before each call
    of ``method`` on ``store_class`` that ``bob`` makes, after the guard of
    the request."""
    write = getattr(store_class, method)

    async def late(self, *args):
        [actor] = [arg for arg in args if isinstance(arg, Actor)]
        if actor.owner_id == "bob":
            accounts = Accounts(self._transaction)
            changed = await LATE_CHANGES[change](accounts, Actor(owner_id="operator"))
            assert isinstance(changed, list), changed
        return await write(self, *args)

    monkeypatch.setattr(store_class, method, late)


def bobs_codes(store) -> list[str]:
    """The digest of each Invitation and Link Code that ``bob`` made."""
    return [
        row.digest
        for table in (invitations_table, link_codes_table)
        for row in rows(store, select(table).where(table.c.created_by == "bob"))
    ]


@pytest.mark.parametrize("change", LATE_CHANGES)
def test_an_invitation_write_after_a_change_of_its_maker_is_refused(
    web, monkeypatch, change
):
    """The write of an Invitation reads its maker in its transaction, and
    refuses a maker that no longer holds ``invitations.create``."""
    client, store = web
    act_as(client, store, "bob", role="administrator")
    change_before(monkeypatch, Invitations, "invite", change)
    refused = client.post(
        "/accounts/invitations", json={"role": "administrator"}, headers=SAME_ORIGIN
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["message"] == _INVITATION_REFUSED["no-create-permission"]
    assert bobs_codes(store) == []


@pytest.mark.parametrize("change", LATE_CHANGES)
def test_a_link_code_write_after_a_change_of_its_maker_is_refused(
    web, monkeypatch, change
):
    """The write of a Link Code reads its maker in its transaction, and
    refuses a maker that no longer holds ``link_codes.create``."""
    client, store = web
    owner_id, _ = person(client, store)
    act_as(client, store, "bob", role="administrator")
    change_before(monkeypatch, LinkCodes, "make_link_code", change)
    refused = client.post(f"/accounts/{owner_id}/link-codes", headers=SAME_ORIGIN)
    assert (refused.status_code, refused.json()["message"]) == (
        _REFUSED["no-create-permission"]
    )
    assert bobs_codes(store) == []


def test_the_rule_refuses_each_shape_of_a_maker_that_may_not_make_a_code(web):
    """:func:`may_make` refuses an actor with no account, a missing account,
    a role that does not hold the permission and a disabled account."""
    client, store = web
    for owner_id, role in [("bob", "administrator"), ("carol", "member")]:
        act_as(client, store, owner_id, role=role)
    act_as(client, store, "dave", role="administrator")
    transaction = store.account_tables.accounts._transaction

    async def answers() -> dict[str | None, list[bool]]:
        changed = await Accounts(transaction).set_enabled(
            "dave", False, actor=Actor(owner_id="operator"), rp_id="localhost"
        )
        assert isinstance(changed, list), changed
        async with transaction(writes=True) as connection:
            return {
                owner_id: [
                    await may_make(connection, owner_id, permission)
                    for permission in ("invitations.create", "link_codes.create")
                ]
                for owner_id in ("bob", "carol", "dave", "nobody", None)
            }

    assert asyncio.run(answers()) == {
        "bob": [True, True],
        "carol": [False, False],
        "dave": [False, False],
        "nobody": [False, False],
        None: [False, False],
    }
