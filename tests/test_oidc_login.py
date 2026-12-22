"""The OIDC login through the routes of the web app, against the local
provider of :mod:`tests.oidc_provider` (ADRs 0137, 0139, 0140, 0151, 0154).

The seeded administrator ``operator`` holds a passkey and a session. Each
test that logs a person in clears the cookies first, as a new browser does.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import UTC, datetime
from typing import get_args

import pytest
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm, OKPAlgorithm, RSAAlgorithm
from sqlalchemy import delete, select, update

import webapp.oidc_login
from katra.account_model import Actor, NewPasskey, Role, SourceSettings
from katra.account_rows import can_log_in
from katra.identity_sources import IdentitySources
from katra.invitations import Invitations, _passkey_accepts
from katra.passkeys import Passkeys
from katra.rate_limit import LIMITS
from katra.sql_store import accounts as accounts_table
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import identity_sources as identity_sources_table
from katra.sql_store import invitations as invitations_table
from katra.sql_store import login_records as login_records_table
from katra.sql_store import passkeys as passkeys_table
from katra.sql_store import principals as principals_table
from katra.sql_store import sessions as sessions_table
from tests import test_identity_sources
from tests.factories import in_thread, memory_store, seed_login
from tests.oidc_provider import ISSUER, FakeProvider
from tests.passkeys import Authenticator
from tests.test_administration import options, register
from tests.test_framework_restrictions import (
    OPEN,
    RESTRICTED,
    analyze,
    picked,
    restrict,
)
from tests.test_identity_sources import add_source, listed, oidc_rows, source_body
from tests.test_login import CODE, finish_setup, log_in, rows, start_setup, write
from tests.test_machine_accounts import SAME_ORIGIN, SECURE
from tests.test_webapp import startup_for, tiers  # noqa: F401
from webapp.login import SESSION_COOKIE
from webapp.main import create_app
from webapp.workspace import Workspace

#: The fixtures of the Identity sources tests: the local provider, a
#: settings directory of the test's own, and the web app over both.
provider = test_identity_sources.provider
settings_dir = test_identity_sources.settings_dir
web = test_identity_sources.web


def passkey_source_id(store) -> str:
    [row] = rows(
        store,
        select(identity_sources_table.c.id).where(
            identity_sources_table.c.kind == "passkey"
        ),
    )
    return row.id


def set_enabled(client, source_id: str, enabled: bool):
    return client.put(
        f"/identity-sources/{source_id}/status",
        json={"enabled": enabled},
        headers=SAME_ORIGIN,
    )


def turn(store, source_id: str, *, enabled: bool) -> None:
    """Write the state of a source with no guard."""
    write(
        store,
        update(identity_sources_table)
        .where(identity_sources_table.c.id == source_id)
        .values(enabled=enabled),
    )


def run_test_login(client, idp, source_id: str, sub: str = "admin-at-idp", **claims):
    started = client.post(
        f"/identity-sources/{source_id}/test-login", headers=SAME_ORIGIN
    )
    assert started.status_code == 200, started.text
    back = idp.authorize(started.json()["next"], sub, claims=claims)
    return client.get(back, follow_redirects=False)


def source_for_people(client, store, idp, **changes) -> str:
    """Add an OIDC source, confirm it by a test login, turn the passkey
    source off and turn the new source on. Return its ID."""
    made = add_source(client, **changes)
    assert made.status_code == 201, made.text
    source_id = made.json()["id"]
    assert run_test_login(client, idp, source_id).status_code == 303
    assert set_enabled(client, passkey_source_id(store), False).status_code == 200
    turned = set_enabled(client, source_id, True)
    assert turned.status_code == 200, turned.text
    return source_id


def person_login(client, idp, source_id: str, sub: str = "alice", **claims):
    """A login of ``sub`` through the source, from a new browser."""
    client.cookies.clear()
    started = client.post(f"/login/sources/{source_id}", headers=SAME_ORIGIN)
    assert started.status_code == 200, started.text
    back = idp.authorize(started.json()["next"], sub, claims=claims)
    return client.get(back, follow_redirects=False)


def account_of(store, sub: str):
    found = rows(
        store,
        select(accounts_table)
        .join(
            principals_table, principals_table.c.owner_id == accounts_table.c.owner_id
        )
        .where(principals_table.c.sub == sub),
    )
    return found[0] if found else None


class TestTheTestLogin:
    def test_it_confirms_the_source_and_makes_no_account(self, web, provider):
        client, store = web
        source_id = add_source(client).json()["id"]
        answer = run_test_login(
            client, provider, source_id, groups=["katra-admins"], acr="urn:gold"
        )
        assert answer.status_code == 303
        assert answer.headers["location"] == f"/sign-in#{source_id}"
        [row] = oidc_rows(store)
        assert row.confirmed_at is not None
        assert row.enabled is False
        assert account_of(store, "admin-at-idp") is None
        assert len(rows(store, select(accounts_table))) == 1
        [shown] = [item for item in listed(client) if item["id"] == source_id]
        assert shown["test_login"] == {
            "groups": ["katra-admins"],
            "amr": ["pwd", "mfa"],
            "acr": "urn:gold",
        }
        assert "katra-admins" not in json.dumps(
            [dict(item._mapping) for item in rows(store, select(audit_records_table))],
            default=str,
        )

    def test_a_new_source_stays_off_until_its_test_login(self, web, provider):
        client, store = web
        source_id = add_source(client).json()["id"]
        set_enabled(client, passkey_source_id(store), False)
        refused = set_enabled(client, source_id, True)
        assert refused.status_code == 409
        assert "test login" in refused.json()["message"]

    def test_a_session_that_ended_before_the_callback_confirms_nothing(
        self, web, provider
    ):
        client, store = web
        source_id = add_source(client).json()["id"]
        started = client.post(
            f"/identity-sources/{source_id}/test-login", headers=SAME_ORIGIN
        )
        write(store, sessions_table.delete())
        back = provider.authorize(started.json()["next"], "admin-at-idp")
        answer = client.get(back, follow_redirects=False)
        # The end of the session also deletes the login record that names it.
        assert answer.status_code in (400, 403)
        assert oidc_rows(store)[0].confirmed_at is None
        assert len(rows(store, select(accounts_table))) == 1

    def test_a_session_that_lost_the_permission_confirms_nothing(self, web, provider):
        client, store = web
        source_id = add_source(client).json()["id"]
        started = client.post(
            f"/identity-sources/{source_id}/test-login", headers=SAME_ORIGIN
        )
        write(store, update(accounts_table).values(role="member"))
        back = provider.authorize(started.json()["next"], "admin-at-idp")
        assert client.get(back, follow_redirects=False).status_code == 403
        assert oidc_rows(store)[0].confirmed_at is None

    def test_another_client_id_makes_the_source_wait_for_a_test_login(
        self, web, provider
    ):
        client, store = web
        operator = client.cookies[SESSION_COOKIE]
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        alice = account_of(store, "alice")
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, operator)
        changed = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(
                issuer=None, client_secret="", client_id="katra-web-2", admits="open"
            ),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 200, changed.text
        [row] = oidc_rows(store)
        assert (row.enabled, row.confirmed_at) == (False, None)
        assert not rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )
        assert client.get("/login/sources").json() == {"sources": []}

    def test_no_client_id_ends_the_web_sessions_and_keeps_the_source_on(
        self, web, provider
    ):
        """With no client ID, no back-channel logout reaches the source's
        sessions, so they end; the source still checks /v1 tokens."""
        client, store = web
        operator = client.cookies[SESSION_COOKIE]
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        alice = account_of(store, "alice")
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, operator)
        changed = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(
                issuer=None,
                client_secret="",
                client_id=None,
                logs_people_in=False,
                api_audience="katra-api",
            ),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 200, changed.text
        [row] = oidc_rows(store)
        assert (row.client_id, row.enabled) == (None, True)
        assert not rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )
        ended = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "session_ended",
                audit_records_table.c.target_id == alice.owner_id,
            ),
        )
        assert ended
        assert all("no-web-client" in row.detail for row in ended)

    def test_no_client_id_on_the_source_of_the_only_administrator_is_refused(
        self, web, provider
    ):
        """An edit that removes the client ID leaves no administrator who can
        log in on the web, so the guard refuses it (ADR 0143)."""
        client, store = web
        guard = TestTheAdministratorGuard()
        source_id = guard.only_administrator(client, store, provider)
        root = account_of(store, "root")
        before = rows(
            store,
            select(sessions_table.c.id_sha256).where(
                sessions_table.c.owner_id == root.owner_id
            ),
        )
        assert before
        refused = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(
                issuer=None,
                client_secret="",
                client_id=None,
                logs_people_in=False,
                api_audience="katra-api",
            ),
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 409, refused.text
        assert "no administrator" in refused.json()["message"]
        [row] = oidc_rows(store)
        assert (row.enabled, row.client_id) == (True, "katra-web")
        after = rows(
            store,
            select(sessions_table.c.id_sha256).where(
                sessions_table.c.owner_id == root.owner_id
            ),
        )
        assert after == before


class TestOneSourceForPeople:
    def test_an_oidc_source_turns_on_only_while_the_passkey_source_is_off(
        self, web, provider
    ):
        client, store = web
        source_id = add_source(client).json()["id"]
        run_test_login(client, provider, source_id)
        refused = set_enabled(client, source_id, True)
        assert refused.status_code == 409
        assert "one source for people" in refused.json()["message"]
        assert set_enabled(client, passkey_source_id(store), False).status_code == 200
        assert set_enabled(client, source_id, True).status_code == 200
        again = set_enabled(client, passkey_source_id(store), True)
        assert again.status_code == 409

    def test_a_source_that_only_checks_v1_tokens_has_no_such_limit(self, web):
        client, store = web
        made = add_source(
            client,
            issuer=ISSUER,
            logs_people_in=False,
            client_id=None,
            client_secret=None,
            api_audience="katra-api",
        )
        assert made.status_code == 201, made.text
        assert set_enabled(client, made.json()["id"], True).status_code == 200
        on = [row for row in rows(store, select(identity_sources_table)) if row.enabled]
        assert {row.kind for row in on} == {"passkey", "oidc"}


class TestAFirstLogin:
    def test_an_open_source_makes_a_member_account(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        answer = person_login(client, provider, source_id, "alice")
        assert answer.status_code == 303, answer.text
        assert answer.headers["location"] == "/"
        made = account_of(store, "alice")
        assert (made.role, made.name, made.email) == (
            "member",
            "Alice Example",
            "alice@example.test",
        )
        [principal] = rows(
            store, select(principals_table).where(principals_table.c.sub == "alice")
        )
        assert principal.link_method == "open_source"
        assert client.get("/workspace/runs").status_code == 200
        [session] = rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == made.owner_id),
        )
        assert (json.loads(session.amr), session.acr) == (["pwd", "mfa"], "urn:mfa")

    def test_an_invitation_only_source_refuses_an_unknown_identity(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider)
        before = len(rows(store, select(audit_records_table)))
        answer = person_login(client, provider, source_id, "stranger")
        assert answer.status_code == 403
        assert "did not log you in" in answer.text
        assert account_of(store, "stranger") is None
        written = rows(store, select(audit_records_table))[before:]
        assert all(row.sub != "stranger" for row in written)
        assert "stranger" not in json.dumps(
            [dict(row._mapping) for row in written], default=str
        )

    def test_an_invitation_admits_the_identity_with_its_role(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider)
        made = client.post(
            "/accounts/invitations", json={"role": "administrator"}, headers=SAME_ORIGIN
        )
        assert made.status_code == 201, made.text
        code = made.json()["link"].split("#code=")[1]
        [row] = rows(store, select(invitations_table))
        assert row.source_id == source_id
        client.cookies.clear()
        started = client.post(
            "/invitation/oidc", json={"code": code}, headers=SAME_ORIGIN
        )
        assert started.status_code == 200, started.text
        back = provider.authorize(started.json()["next"], "priya")
        assert client.get(back, follow_redirects=False).status_code == 303
        assert account_of(store, "priya").role == "administrator"
        assert rows(store, select(invitations_table)) == []

    def test_a_refused_login_keeps_the_invitation(self, web, provider, monkeypatch):
        """The identity gets its account after the callback reads it and
        before the write: the store refuses the login with ``has-account``,
        and the Invitation stays for the person it names."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        made = client.post(
            "/accounts/invitations", json={"role": "member"}, headers=SAME_ORIGIN
        )
        assert made.status_code == 201, made.text
        code = made.json()["link"].split("#code=")[1]
        person_login(client, provider, source_id, "priya")

        async def read_before_the_first_login(self, source_id, sub, rp_id):
            return None

        monkeypatch.setattr(IdentitySources, "oidc_holder", read_before_the_first_login)
        client.cookies.clear()
        started = client.post(
            "/invitation/oidc", json={"code": code}, headers=SAME_ORIGIN
        )
        back = provider.authorize(started.json()["next"], "priya")

        assert client.get(back, follow_redirects=False).status_code == 403
        assert len(rows(store, select(invitations_table))) == 1

    def test_a_revoke_before_the_login_record_is_refused(
        self, web, provider, monkeypatch
    ):
        """A revoke commits after the start reads the Invitation and before
        it keeps the login record: the start answers the refusal of an
        Invitation that is not valid, not a server error."""
        client, store = web
        source_for_people(client, store, provider)
        made = client.post(
            "/accounts/invitations", json={"role": "member"}, headers=SAME_ORIGIN
        )
        code = made.json()["link"].split("#code=")[1]
        found_by = Invitations.invitation_source

        async def revoked_after_the_read(self, code):
            found = await found_by(self, code)
            async with self._transaction(writes=True) as connection:
                await connection.execute(delete(invitations_table))
            return found

        monkeypatch.setattr(Invitations, "invitation_source", revoked_after_the_read)
        client.cookies.clear()
        refused = client.post(
            "/invitation/oidc", json={"code": code}, headers=SAME_ORIGIN
        )
        assert refused.status_code == 400, refused.text
        assert refused.json()["message"] == (
            "The invitation is not valid. Ask an administrator for a new one."
        )
        assert rows(store, select(login_records_table)) == []


class TestAnInvitationOfThePasskeySource:
    @pytest.mark.parametrize(
        ("role", "status"), [("member", 409), ("administrator", 201)]
    )
    def test_a_member_invitation_needs_the_source_on(self, web, provider, role, status):
        """While the passkey source is off, only a passkey administrator logs
        in through it (ADR 0151), so a member Invitation there admits nobody."""
        client, store = web
        source_for_people(client, store, provider)
        made = client.post(
            "/accounts/invitations",
            json={"role": role, "source_id": passkey_source_id(store)},
            headers=SAME_ORIGIN,
        )
        assert made.status_code == status, made.text

    def test_a_member_invitation_admits_nobody_after_the_source_turns_off(
        self, web, provider
    ):
        """The Invitation and its started registration are older than the
        turn-off; the store refuses the account at the end of the passkey
        step."""
        client, store = web
        made = client.post(
            "/accounts/invitations", json={"role": "member"}, headers=SAME_ORIGIN
        )
        assert made.status_code == 201, made.text
        code = made.json()["link"].split("#code=")[1]
        operator = dict(client.cookies)
        client.cookies.clear()
        started = options(client, code)
        assert started.status_code == 200, started.text
        browser = dict(client.cookies)
        client.cookies.clear()
        client.cookies.update(operator)
        source_for_people(client, store, provider)
        before = rows(store, select(accounts_table))
        client.cookies.clear()
        client.cookies.update(browser)
        assert register(client, started).status_code == 400
        assert options(client, code).status_code == 400
        assert rows(store, select(accounts_table)) == before
        assert len(rows(store, select(invitations_table))) == 1


class TestAnInvitationOfAnOidcSource:
    def test_a_passkey_cannot_use_it(self, web, provider):
        """The account of the Invitation logs in through the provider, so
        the passkey steps refuse its code (ADR 0137)."""
        client, store = web
        source_id = source_for_people(client, store, provider)
        made = client.post(
            "/accounts/invitations", json={"role": "member"}, headers=SAME_ORIGIN
        )
        assert made.status_code == 201, made.text
        code = made.json()["link"].split("#code=")[1]
        client.cookies.clear()
        assert options(client, code).status_code == 400
        found = rows(
            store,
            select(principals_table).where(principals_table.c.source_id == source_id),
        )
        assert found == []


class TestUserInfo:
    """Each login reads the provider's UserInfo endpoint through the
    transport of the sources (maintainer ruling R4 of #2441)."""

    def test_a_userinfo_sub_that_differs_refuses_the_login(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        alice = account_of(store, "alice")
        provider.userinfo_changes = {"sub": "mallory"}
        answer = person_login(client, provider, source_id, "alice")
        assert answer.status_code == 403
        assert SESSION_COOKIE not in answer.cookies
        refused = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "login_refused",
                audit_records_table.c.owner_id == alice.owner_id,
            ),
        )
        assert [json.loads(row.detail) for row in refused] == [
            {"reason": "userinfo-sub"}
        ]

    def test_a_first_login_with_a_userinfo_sub_that_differs_makes_no_account(
        self, web, provider
    ):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        provider.userinfo_changes = {"sub": "mallory"}
        answer = person_login(client, provider, source_id, "alice")
        assert answer.status_code == 403
        assert account_of(store, "alice") is None

    def test_the_account_takes_the_name_and_the_email_of_userinfo(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        provider.userinfo_changes = {
            "name": "Alice Userinfo",
            "email": "alice@userinfo.test",
        }
        answer = person_login(
            client, provider, source_id, "alice", name=None, email=None
        )
        assert answer.status_code == 303, answer.text
        made = account_of(store, "alice")
        assert (made.name, made.email) == ("Alice Userinfo", "alice@userinfo.test")

    def test_the_id_token_gives_a_value_that_userinfo_lacks(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        provider.userinfo_changes = {"name": None, "email": None}
        assert person_login(client, provider, source_id, "alice").status_code == 303
        made = account_of(store, "alice")
        assert (made.name, made.email) == ("Alice Example", "alice@example.test")

    def test_a_userinfo_request_that_fails_refuses_the_login(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        provider.userinfo_status = 500
        answer = person_login(client, provider, source_id, "alice")
        assert answer.status_code == 403
        assert SESSION_COOKIE not in answer.cookies
        assert account_of(store, "alice") is None

    def test_a_test_login_with_a_userinfo_sub_that_differs_is_refused(
        self, web, provider
    ):
        """A test login confirms no source whose UserInfo names another
        subject."""
        client, store = web
        source_id = add_source(client).json()["id"]
        provider.userinfo_changes = {"sub": "mallory"}
        answer = run_test_login(client, provider, source_id)
        assert answer.status_code == 403
        [row] = oidc_rows(store)
        assert row.confirmed_at is None

    @pytest.mark.parametrize(
        "shape",
        [
            "no sub",
            "a sub of a number",
            "a signed JWT",
            "no access token",
            "nested",
            "a nested token answer",
        ],
    )
    def test_each_unusable_userinfo_answer_refuses_the_login(
        self, web, provider, shape
    ):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        if shape == "no sub":
            provider.userinfo_changes = {"sub": None}
        elif shape == "a sub of a number":
            provider.userinfo_changes = {"sub": 5}
        elif shape == "a signed JWT":
            provider.raw["/userinfo"] = ("application/jwt", b"eyJh.eyJz.c2ln")
        elif shape == "no access token":
            provider.token_changes = {"access_token": None}
        elif shape == "a nested token answer":
            # Authlib parses the token answer with its own JSON call.
            provider.raw["/token"] = ("application/json", b"[" * 200_000)
        else:
            provider.raw["/userinfo"] = ("application/json", b"[" * 200_000)
        answer = person_login(client, provider, source_id, "alice")
        assert answer.status_code == 403
        assert SESSION_COOKIE not in answer.cookies
        assert account_of(store, "alice") is None

    def test_a_login_to_a_source_that_turned_off_sends_no_request(
        self, web, provider, caplog, monkeypatch
    ):
        """The callback reads the state of the source before the code
        exchange and the UserInfo request. The refusal writes its log line
        and counts on the login row, as each other refusal of the callback
        does."""
        counted = []

        async def count(request, message):
            counted.append(message)

        monkeypatch.setattr("webapp.oidc_login.refused_attempt_counted", count)
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        client.cookies.clear()
        started = client.post(f"/login/sources/{source_id}", headers=SAME_ORIGIN)
        back = provider.authorize(started.json()["next"], "alice")
        write(
            store,
            update(identity_sources_table)
            .where(identity_sources_table.c.id == source_id)
            .values(enabled=False),
        )
        provider.seen.clear()
        with caplog.at_level("INFO", logger="webapp.oidc_login"):
            answer = client.get(back, follow_redirects=False)
        assert answer.status_code == 403
        assert provider.paths() == []
        assert counted == [""]
        assert "refused an OIDC callback: the source is off" in caplog.text
        assert account_of(store, "alice") is None

    def test_a_source_with_no_userinfo_endpoint_reads_the_id_token(self, web, provider):
        client, store = web
        provider.metadata_changes = {"userinfo_endpoint": None}
        source_id = source_for_people(client, store, provider, admits="open")
        provider.userinfo_status = 500
        answer = person_login(client, provider, source_id, "alice")
        assert answer.status_code == 303, answer.text
        assert "/userinfo" not in provider.paths()
        assert account_of(store, "alice").email == "alice@example.test"


def _jwk(algorithm, private_key, **fields) -> dict:
    """The public JWK of ``private_key`` that ``algorithm`` writes, with
    ``fields``."""
    return {**algorithm.to_jwk(private_key.public_key(), as_dict=True), **fields}


class TestAnIdTokenWithNoKid:
    """The JWKS of ``oidcc-client-test-kid-absent-single-jwks`` at
    release-v5.3.5 of the conformance suite: one RSA signing key, three
    signing keys of other families, all with ``use: sig`` and no ``kid`` or
    ``alg``, and two encryption keys with a ``kid``. The token is RS256 with no
    ``kid``. OpenID Connect Core 1.0 section 10.1 tells a provider to send a
    ``kid`` where its JWKS holds several keys. The key client takes the key for
    a token with no ``kid`` only where one signing key has an accepted
    algorithm, because then no other key can verify the token (maintainer
    ruling R5 of #2441)."""

    @staticmethod
    def _suite_keys() -> list[dict]:
        return [
            _jwk(ECAlgorithm, ec.generate_private_key(ec.SECP256R1()), use="sig"),
            _jwk(ECAlgorithm, ec.generate_private_key(ec.SECP256K1()), use="sig"),
            _jwk(OKPAlgorithm, ed25519.Ed25519PrivateKey.generate(), use="sig"),
            _jwk(
                RSAAlgorithm,
                rsa.generate_private_key(public_exponent=65537, key_size=2048),
                use="enc",
                alg="RSA-OAEP",
                kid="enc-rsa",
            ),
            _jwk(
                ECAlgorithm,
                ec.generate_private_key(ec.SECP256R1()),
                use="enc",
                alg="ECDH-ES",
                kid="enc-ec",
            ),
        ]

    def test_it_logs_in_with_the_one_rsa_signing_key(self, web, provider):
        client, store = web
        source_id = add_source(client).json()["id"]
        provider.kid = None
        provider.key_changes = {"alg": None}
        provider.extra_keys = self._suite_keys()
        answer = run_test_login(client, provider, source_id)
        assert answer.status_code == 303, answer.text
        [row] = oidc_rows(store)
        assert row.confirmed_at is not None

    def test_a_second_rsa_signing_key_refuses_it(self, web, provider):
        client, store = web
        source_id = add_source(client).json()["id"]
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        provider.kid = None
        provider.key_changes = {"alg": None}
        provider.extra_keys = [
            *self._suite_keys(),
            _jwk(RSAAlgorithm, other, use="sig"),
        ]
        answer = run_test_login(client, provider, source_id)
        assert answer.status_code == 403
        [row] = oidc_rows(store)
        assert row.confirmed_at is None


class TestAMappedSource:
    def mapped(self, client, store, provider) -> str:
        return source_for_people(
            client,
            store,
            provider,
            group_claim="groups",
            group_roles={"katra-admins": "administrator", "katra-users": "member"},
        )

    def test_it_sets_the_role_at_each_login_and_binds_the_account(self, web, provider):
        client, store = web
        source_id = self.mapped(client, store, provider)
        person_login(client, provider, source_id, "bob", groups=["katra-users"])
        made = account_of(store, "bob")
        assert (made.role, made.bound_source_id) == ("member", source_id)
        person_login(client, provider, source_id, "bob", groups=["katra-admins"])
        assert account_of(store, "bob").role == "administrator"

    @pytest.mark.parametrize("named", [False, True])
    def test_it_takes_no_invitation(self, web, provider, named):
        """A group mapping gives the role, so an Invitation there would
        override it (ADR 0137): the default source and a named one refuse."""
        client, store = web
        source_id = self.mapped(client, store, provider)
        body = {"role": "administrator"} | ({"source_id": source_id} if named else {})
        made = client.post("/accounts/invitations", json=body, headers=SAME_ORIGIN)
        assert made.status_code == 409, made.text
        assert rows(store, select(invitations_table)) == []

    def test_an_invitation_made_before_the_mapping_admits_nobody(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider)
        made = client.post(
            "/accounts/invitations", json={"role": "administrator"}, headers=SAME_ORIGIN
        )
        code = made.json()["link"].split("#code=")[1]
        mapped = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(
                issuer=None,
                client_secret="",
                group_claim="groups",
                group_roles={"katra-users": "member"},
            ),
            headers=SAME_ORIGIN,
        )
        assert mapped.status_code == 200, mapped.text
        client.cookies.clear()
        started = client.post(
            "/invitation/oidc", json={"code": code}, headers=SAME_ORIGIN
        )
        back = provider.authorize(
            started.json()["next"], "mallory", claims={"groups": ["katra-users"]}
        )
        assert client.get(back, follow_redirects=False).status_code == 403
        assert account_of(store, "mallory") is None

    def test_a_role_change_revokes_the_codes_the_account_made(self, web, provider):
        client, store = web
        source_id = self.mapped(client, store, provider)
        person_login(client, provider, source_id, "bob", groups=["katra-admins"])
        made = client.post(
            "/accounts/invitations",
            json={"role": "administrator", "source_id": passkey_source_id(store)},
            headers=SAME_ORIGIN,
        )
        assert made.status_code == 201, made.text
        person_login(client, provider, source_id, "bob", groups=["katra-users"])
        assert account_of(store, "bob").role == "member"
        assert rows(store, select(invitations_table)) == []
        [revoked] = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "invitation_revoked"
            ),
        )
        assert json.loads(revoked.detail) == {
            "role": "administrator",
            "cause": "role-changed",
        }

    def test_the_login_compares_the_mapped_role_with_the_role_in_its_write(
        self, web, provider, monkeypatch
    ):
        """The login reads the role of the account in its write transaction,
        after the install lock. A promotion that commits after the read of
        the holder thus counts as the role that the mapping changes, and the
        login revokes each code that the account made as an
        ``administrator``."""
        client, store = web
        source_id = self.mapped(client, store, provider)
        person_login(client, provider, source_id, "bob", groups=["katra-users"])
        bob = account_of(store, "bob").owner_id
        passkeys = passkey_source_id(store)
        tables = store.account_tables
        read = IdentitySources.oidc_holder

        async def then_promote(*args, **kwargs):
            found = await read(*args, **kwargs)
            promoted = await tables.accounts.change_role(
                bob, "administrator", actor=Actor(), rp_id="localhost"
            )
            assert isinstance(promoted, list), promoted
            made = await tables.invitations.invite(
                "administrator", None, Actor(owner_id=bob), passkeys
            )
            assert isinstance(made, tuple), made
            return found

        monkeypatch.setattr(IdentitySources, "oidc_holder", then_promote)
        answer = person_login(
            client, provider, source_id, "bob", groups=["katra-users"]
        )
        assert answer.status_code == 303, answer.text
        assert account_of(store, "bob").role == "member"
        assert rows(store, select(invitations_table)) == []
        changes = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "role_changed",
                audit_records_table.c.target_id == bob,
            ),
        )
        assert json.loads(changes[-1].detail) == {
            "from": "administrator",
            "to": "member",
            "by": "group-mapping",
        }

    def test_a_token_with_no_mapped_group_is_refused(self, web, provider):
        client, store = web
        source_id = self.mapped(client, store, provider)
        answer = person_login(client, provider, source_id, "eve", groups=["other"])
        assert answer.status_code == 403
        assert account_of(store, "eve") is None


class TestTheMfaRule:
    def stricter(self, store, source_id):
        """Give ``source_id`` an MFA rule that no test login meets."""
        write(
            store,
            update(identity_sources_table)
            .where(identity_sources_table.c.id == source_id)
            .values(mfa_rule=json.dumps({"claim": "amr", "values": ["hwk"]})),
        )

    def rule(self, client, source_id, values=("mfa",)):
        return client.put(
            f"/identity-sources/{source_id}",
            json=source_body(
                issuer=None,
                client_secret="",
                group_claim="groups",
                group_roles={"katra-admins": "administrator"},
                mfa_rule={"claim": "amr", "values": list(values)},
            ),
            headers=SAME_ORIGIN,
        )

    def test_a_new_rule_is_saved_only_after_a_login_that_passes_it(self, web, provider):
        client, store = web
        source_id = add_source(client).json()["id"]
        run_test_login(client, provider, source_id, amr=["pwd"])
        refused = self.rule(client, source_id)
        assert refused.status_code == 409
        assert oidc_rows(store)[0].mfa_rule is None
        run_test_login(client, provider, source_id, amr=["pwd", "mfa"])
        assert self.rule(client, source_id).status_code == 200
        assert json.loads(oidc_rows(store)[0].mfa_rule)["values"] == ["mfa"]

    def test_it_refuses_an_administrator_login_that_fails_it(self, web, provider):
        client, store = web
        source_id = add_source(client).json()["id"]
        run_test_login(client, provider, source_id)
        assert self.rule(client, source_id).status_code == 200
        set_enabled(client, passkey_source_id(store), False)
        set_enabled(client, source_id, True)
        refused = person_login(
            client, provider, source_id, "root", groups=["katra-admins"], amr=["pwd"]
        )
        assert refused.status_code == 403
        assert account_of(store, "root") is None
        passed = person_login(
            client, provider, source_id, "root", groups=["katra-admins"]
        )
        assert passed.status_code == 303
        assert account_of(store, "root").role == "administrator"

    def test_it_refuses_an_existing_administrator_whose_login_fails_it(
        self, web, provider
    ):
        client, store = web
        source_id = add_source(client).json()["id"]
        run_test_login(client, provider, source_id)
        assert self.rule(client, source_id).status_code == 200
        set_enabled(client, passkey_source_id(store), False)
        set_enabled(client, source_id, True)
        made = person_login(
            client, provider, source_id, "root", groups=["katra-admins"]
        )
        assert made.status_code == 303
        root = account_of(store, "root")
        before = len(rows(store, select(sessions_table)))
        refused = person_login(
            client, provider, source_id, "root", groups=["katra-admins"], amr=["pwd"]
        )
        assert refused.status_code == 403
        assert len(rows(store, select(sessions_table))) == before
        [last] = rows(
            store,
            select(audit_records_table.c.event, audit_records_table.c.detail)
            .order_by(audit_records_table.c.seq.desc())
            .limit(1),
        )
        assert (last.event, json.loads(last.detail)) == (
            "login_refused",
            {"reason": "mfa"},
        )
        assert account_of(store, "root").role == root.role == "administrator"

    def test_a_session_that_fails_a_stricter_rule_acts_as_a_member(self, web, provider):
        client, store = web
        source_id = add_source(client).json()["id"]
        run_test_login(client, provider, source_id)
        assert self.rule(client, source_id).status_code == 200
        set_enabled(client, passkey_source_id(store), False)
        set_enabled(client, source_id, True)
        operator = client.cookies[SESSION_COOKIE]
        person_login(client, provider, source_id, "root", groups=["katra-admins"])
        root = client.cookies[SESSION_COOKIE]
        assert client.get("/accounts/list").status_code == 200
        # A stricter rule: the login of the session no longer meets it.
        client.cookies.set(SESSION_COOKIE, operator)
        self.stricter(store, source_id)
        client.cookies.set(SESSION_COOKIE, root)
        refused = client.get("/accounts/list")
        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "reauth-required",
        )
        page = client.get(
            "/accounts", headers={"Accept": "text/html"}, follow_redirects=False
        )
        assert (page.status_code, page.headers["location"]) == (303, "/login")
        assert client.get("/workspace/runs").status_code == 200

    def test_a_stricter_rule_closes_a_stream_of_another_account_s_job(
        self, web, provider
    ):
        """The check of an open event stream reads the MFA rule of the
        session's source again, so an administrator session that no longer
        meets it acts as a member and its stream on another account's job
        closes with no frame (ADR 0139)."""
        from katra.jobs import StreamClose
        from tests.test_login import TestAnEndedSession, stream_request
        from webapp.login import check_stream

        client, store = web
        source_id = add_source(client).json()["id"]
        run_test_login(client, provider, source_id)
        assert self.rule(client, source_id).status_code == 200
        set_enabled(client, passkey_source_id(store), False)
        set_enabled(client, source_id, True)
        person_login(client, provider, source_id, "root", groups=["katra-admins"])
        job = TestAnEndedSession().foreign_job(store)
        request = stream_request(client, client.cookies[SESSION_COOKIE])
        assert asyncio.run(check_stream(request, job)) is None
        self.stricter(store, source_id)
        assert asyncio.run(check_stream(request, job)) == StreamClose(None)

    def test_a_session_that_fails_a_stricter_rule_runs_no_restricted_framework(
        self, web, provider
    ):
        """An administrator session that fails the MFA rule acts as a member,
        so a Framework Restriction applies to it: the picker leaves the
        framework out and a submission of it gets the 422 (ADRs 0139, 0148)."""
        client, store = web
        source_id = add_source(client).json()["id"]
        run_test_login(client, provider, source_id)
        assert self.rule(client, source_id).status_code == 200
        set_enabled(client, passkey_source_id(store), False)
        set_enabled(client, source_id, True)
        operator = client.cookies[SESSION_COOKIE]
        person_login(client, provider, source_id, "root", groups=["katra-admins"])
        root = client.cookies[SESSION_COOKIE]
        client.cookies.set(SESSION_COOKIE, operator)
        restrict(client)
        self.stricter(store, source_id)
        client.cookies.set(SESSION_COOKIE, root)
        assert RESTRICTED not in picked(client)
        assert OPEN in picked(client)
        refused = analyze(client, [RESTRICTED])
        assert refused.status_code == 422, refused.text

    def test_a_promotion_does_not_raise_a_session_that_failed_the_rule(
        self, web, provider
    ):
        client, store = web
        source_id = add_source(client, admits="open").json()["id"]
        run_test_login(client, provider, source_id)
        assert (
            client.put(
                f"/identity-sources/{source_id}",
                json=source_body(
                    issuer=None,
                    client_secret="",
                    admits="open",
                    mfa_rule={"claim": "amr", "values": ["mfa"]},
                ),
                headers=SAME_ORIGIN,
            ).status_code
            == 200
        )
        set_enabled(client, passkey_source_id(store), False)
        set_enabled(client, source_id, True)
        person_login(client, provider, source_id, "dana", amr=["pwd"])
        dana = account_of(store, "dana")
        assert dana.role == "member"
        write(
            store,
            update(accounts_table)
            .where(accounts_table.c.owner_id == dana.owner_id)
            .values(role="administrator"),
        )
        assert client.get("/accounts/list").status_code == 401


class TestARecentLogin:
    def test_it_sends_prompt_login_and_max_age_zero(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        asked = client.post("/account/confirm/options", headers=SAME_ORIGIN)
        assert asked.json() == {"provider": True}
        started = client.post(
            "/account/confirm/oidc", json={"page": "/accounts"}, headers=SAME_ORIGIN
        )
        assert started.status_code == 200, started.text
        back = provider.authorize(started.json()["next"], "alice")
        assert provider.last_authorization["prompt"] == "login"
        assert provider.last_authorization["max_age"] == "0"
        answer = client.get(back, follow_redirects=False)
        assert (answer.status_code, answer.headers["location"]) == (303, "/accounts")

    @pytest.mark.parametrize("who", ["bob", "carol"])
    def test_it_refuses_another_identity_and_keeps_the_session(
        self, web, provider, who
    ):
        """The confirm record holds the session that asked for it, so an
        identity of another account, or a new identity, does not log in, and
        the session stays."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "bob")
        person_login(client, provider, source_id, "alice")
        session = client.cookies.get(SESSION_COOKIE)
        started = client.post(
            "/account/confirm/oidc", json={"page": "/"}, headers=SAME_ORIGIN
        )
        back = provider.authorize(started.json()["next"], who)

        assert client.get(back, follow_redirects=False).status_code == 403
        assert client.cookies.get(SESSION_COOKIE) == session
        assert account_of(store, "carol") is None
        assert client.get("/account/detail").status_code == 200

    @pytest.mark.parametrize("page", ["//intranet", "https://evil.test/", "/a?b"])
    def test_a_return_page_that_leaves_the_app_returns_home(self, web, provider, page):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        started = client.post(
            "/account/confirm/oidc", json={"page": page}, headers=SAME_ORIGIN
        )
        back = provider.authorize(started.json()["next"], "alice")
        answer = client.get(back, follow_redirects=False)
        assert (answer.status_code, answer.headers["location"]) == (303, "/")

    def test_a_name_claim_with_a_line_break_is_kept_on_one_line(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "zoe", name="Zoe\nadmin: yes")
        assert "\n" not in account_of(store, "zoe").name

    @pytest.mark.parametrize("auth_time", [None, "old"])
    def test_it_refuses_an_absent_or_old_auth_time(self, web, provider, auth_time):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        started = client.post(
            "/account/confirm/oidc", json={"page": "/"}, headers=SAME_ORIGIN
        )
        old = int(time.time()) - 120
        back = provider.authorize(
            started.json()["next"],
            "alice",
            claims={"auth_time": None if auth_time is None else old},
        )
        assert client.get(back, follow_redirects=False).status_code == 403

    @pytest.mark.parametrize(
        ("auth_time", "status"), [("now", 200), ("old", 401), (None, 401)]
    )
    def test_a_login_counts_as_recent_from_its_auth_time(
        self, web, provider, auth_time, status
    ):
        """A provider session logs a person in with no prompt: the ID Token's
        ``auth_time``, not the time of the callback, says when the person
        last gave a credential (ADR 0140)."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        times = {"now": int(time.time()), "old": int(time.time()) - 3600}
        person_login(
            client, provider, source_id, "alice", auth_time=times.get(auth_time)
        )
        alice = account_of(store, "alice")
        ended = client.delete(
            f"/accounts/{alice.owner_id}/sessions", headers=SAME_ORIGIN
        )
        assert ended.status_code == status, ended.text
        if status == 401:
            assert ended.json()["reason"] == "reauth-required"

    def test_a_confirm_through_the_provider_makes_an_old_login_recent(
        self, web, provider
    ):
        """The way back from ``reauth-required``: the confirm sends the person
        through the provider, and the new ``auth_time`` counts."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(
            client, provider, source_id, "alice", auth_time=int(time.time()) - 3600
        )
        alice = account_of(store, "alice")
        path = f"/accounts/{alice.owner_id}/sessions"
        assert client.delete(path, headers=SAME_ORIGIN).status_code == 401
        started = client.post(
            "/account/confirm/oidc", json={"page": "/"}, headers=SAME_ORIGIN
        )
        assert started.status_code == 200, started.text
        back = provider.authorize(
            started.json()["next"], "alice", claims={"auth_time": int(time.time())}
        )
        assert client.get(back, follow_redirects=False).status_code == 303
        assert client.delete(path, headers=SAME_ORIGIN).status_code == 200


class TestTheLoginStarts:
    """Each start of an OIDC login adds a login record, so the starts of one
    address share the ``login_options`` bound (ADR 0151)."""

    def starts_past_the_bound(self, client, path, body) -> int:
        """The status of the first start that is not 200, within one more
        start than the bound."""
        for _ in range(LIMITS["login_options"].calls + 1):
            started = client.post(path, json=body, headers=SAME_ORIGIN)
            if started.status_code != 200:
                return started.status_code
        return 200

    def test_the_recent_login_counts_each_start(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        status = self.starts_past_the_bound(
            client, "/account/confirm/oidc", {"page": "/"}
        )
        assert status == 429

    def test_the_invitation_counts_each_start(self, web, provider):
        client, store = web
        source_for_people(client, store, provider)
        made = client.post(
            "/accounts/invitations", json={"role": "member"}, headers=SAME_ORIGIN
        )
        code = made.json()["link"].split("#code=")[1]
        client.cookies.clear()
        status = self.starts_past_the_bound(client, "/invitation/oidc", {"code": code})
        assert status == 429


class TestTheCallbackRefuses:
    @pytest.mark.parametrize(
        ("claims", "iss"),
        [
            ({"nonce": "another-nonce"}, ISSUER),
            ({"nonce": "n\u00e9"}, ISSUER),
            ({"nonce": "\ud800"}, ISSUER),
            ({"iss": "https://idp.test/other"}, ISSUER),
            ({"aud": "another-client"}, ISSUER),
            ({"azp": "another-client"}, ISSUER),
            ({"exp": 1}, ISSUER),
            ({}, "https://evil.test"),
            ({}, "https://idp.t\u00e9st"),
            ({}, None),
        ],
    )
    def test_a_bad_answer_logs_nobody_in(self, web, provider, claims, iss):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        client.cookies.clear()
        started = client.post(f"/login/sources/{source_id}", headers=SAME_ORIGIN)
        back = provider.authorize(
            started.json()["next"], "mallory", claims=claims, iss=iss
        )
        answer = client.get(back, follow_redirects=False)
        assert answer.status_code == 403
        assert account_of(store, "mallory") is None

    def test_a_wrong_state_logs_nobody_in(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        client.cookies.clear()
        started = client.post(f"/login/sources/{source_id}", headers=SAME_ORIGIN)
        back = provider.authorize(started.json()["next"], "mallory")
        answer = client.get(back.replace("state=", "state=x"), follow_redirects=False)
        assert answer.status_code == 400
        assert account_of(store, "mallory") is None

    def test_a_wrong_state_does_not_cancel_the_login(self, web, provider):
        """A link from another site with a wrong state leaves the login
        record and its cookie, so the provider's own callback still logs the
        person in."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        client.cookies.clear()
        started = client.post(f"/login/sources/{source_id}", headers=SAME_ORIGIN)
        back = provider.authorize(started.json()["next"], "alice")

        forged = client.get("/login/callback?state=x", follow_redirects=False)

        assert forged.status_code == 400
        assert client.get(back, follow_redirects=False).status_code == 303
        assert account_of(store, "alice") is not None

    def test_a_callback_that_matches_no_login_counts_nothing(self, web, provider):
        """A page of another site can send such a callback from a visitor's
        address, so it must not lock the logins of the address (ADR 0151)."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        client.cookies.clear()
        for _ in range(LIMITS["login"].calls + 1):
            forged = client.get("/login/callback?state=x", follow_redirects=False)
            assert forged.status_code == 400
        assert person_login(client, provider, source_id, "alice").status_code == 303

    def test_a_callback_with_no_login_cookie_reads_no_login_record(
        self, web, monkeypatch
    ):
        """No row bounds these requests, so each one stays cheap: it takes no
        write lock of the store."""
        client, store = web
        client.cookies.clear()

        def refuse(**kwargs):
            raise AssertionError("the callback opened a transaction")

        monkeypatch.setattr(store.account_tables.login_records, "_transaction", refuse)
        answer = client.get("/login/callback?state=x", follow_redirects=False)
        assert answer.status_code == 400

    def test_a_refusal_of_a_matched_login_counts_in_the_login_row(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        for _ in range(LIMITS["login"].calls):
            refused = person_login(client, provider, source_id, "eve", nonce="another")
            assert refused.status_code == 403
        start = client.post(f"/login/sources/{source_id}", headers=SAME_ORIGIN)
        assert start.status_code == 429

    def test_a_login_record_is_used_once(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        client.cookies.clear()
        started = client.post(f"/login/sources/{source_id}", headers=SAME_ORIGIN)
        back = provider.authorize(started.json()["next"], "alice")
        login_cookie = dict(client.cookies)
        assert client.get(back, follow_redirects=False).status_code == 303
        client.cookies.clear()
        client.cookies.update(login_cookie)
        assert client.get(back, follow_redirects=False).status_code == 400


class TestTheBackChannelLogout:
    def logout(self, client, source_id, token, **headers):
        return client.post(
            f"/logout/backchannel/{source_id}",
            data={"logout_token": token},
            headers=headers,
        )

    def test_it_ends_the_matching_sessions_of_its_own_source(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice", sid="sid-1")
        alice = client.cookies[SESSION_COOKIE]
        person_login(client, provider, source_id, "bob", sid="sid-2")
        answer = self.logout(client, source_id, provider.logout_token(sid="sid-1"))
        assert answer.status_code == 200, answer.text
        assert answer.headers["cache-control"] == "no-store"
        client.cookies.set(SESSION_COOKIE, alice)
        assert client.get("/workspace/runs").status_code == 401
        assert "provider-logout" in json.dumps(
            [row.detail for row in rows(store, select(audit_records_table.c.detail))]
        )
        bob = account_of(store, "bob")
        assert rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == bob.owner_id),
        )

    def test_a_replayed_token_is_refused(self, web, provider):
        """The service keeps the ``jti`` of each accepted logout token until
        its ``exp``, so a second use of the token ends no later session."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice", sid="sid-1")
        token = provider.logout_token(sid="sid-1")
        assert self.logout(client, source_id, token).status_code == 200
        person_login(client, provider, source_id, "alice", sid="sid-1")

        assert self.logout(client, source_id, token).status_code == 400
        assert client.get("/workspace/runs").status_code == 200

    @pytest.mark.parametrize("known", [False, True])
    def test_its_refusals_count_on_a_row_that_no_login_reads(
        self, web, provider, known
    ):
        """A page of another site can send a logout token from a visitor's
        address. Its refusals have a bound, because each can cause a request
        to the provider, and they never lock a login (ADR 0151)."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        client.cookies.clear()
        target = source_id if known else "no-source"
        for _ in range(LIMITS["backchannel_logout"].calls):
            refused = self.logout(
                client, target, "x", **{"Sec-Fetch-Site": "cross-site"}
            )
            assert refused.status_code == 400
        assert self.logout(client, target, "x").status_code == 429
        assert person_login(client, provider, source_id, "alice").status_code == 303
        summaries = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "rate_limited"
            ),
        )
        assert [row.detail for row in summaries] == ['{"route": "backchannel_logout"}']

    def test_a_jti_that_is_not_text_is_refused(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        token = provider.logout_token(sid="sid-1", jti=7)
        assert self.logout(client, source_id, token).status_code == 400

    def test_a_sid_never_ends_a_session_of_another_source(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice", sid="shared-sid")
        other = FakeProvider(issuer="https://other.test", client_id="katra-web")
        write(
            store,
            update(sessions_table).values(provider_sid="shared-sid"),
        )
        token = other.logout_token(sid="shared-sid")
        assert self.logout(client, source_id, token).status_code == 400
        assert len(rows(store, select(sessions_table))) >= 2

    def test_a_valid_token_ends_no_session_of_another_source(self, web, provider):
        """A session of a second source holds the same ``sid``: a valid token
        of the first source leaves it (ADR 0139)."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice", sid="shared-sid")
        alice = account_of(store, "alice")
        write(
            store,
            identity_sources_table.insert().values(
                id="other-source",
                kind="oidc",
                admits="open",
                enabled=False,
                name="Another login",
                issuer="https://other.test",
                api_audience="katra-api",
                jwks_url="https://other.test/jwks",
                created_at=datetime.now(UTC),
            ),
        )
        write(
            store,
            update(principals_table)
            .where(principals_table.c.owner_id == alice.owner_id)
            .values(source_id="other-source"),
        )
        token = provider.logout_token(sub=None, sid="shared-sid")
        assert self.logout(client, source_id, token).status_code == 200
        assert rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )

    def test_a_long_sid_ends_its_session(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        sid = "s" * 250
        person_login(client, provider, source_id, "alice", sid=sid)
        token = provider.logout_token(sub=None, sid=sid)
        assert self.logout(client, source_id, token).status_code == 200
        alice = account_of(store, "alice")
        assert not rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )

    def test_a_sid_over_the_bound_logs_nobody_in(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        answer = person_login(client, provider, source_id, "alice", sid="s" * 2000)
        assert answer.status_code == 403
        assert account_of(store, "alice") is None

    def test_an_absent_typ_is_accepted(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        token = provider.logout_token(sub="alice", typ=None)
        assert self.logout(client, source_id, token).status_code == 200
        alice = account_of(store, "alice")
        assert not rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )

    @pytest.mark.parametrize(
        "changes",
        [{"typ": "JWT"}, {"nonce": "n"}, {"events": {}}, {"sub": None}],
    )
    def test_a_bad_token_ends_nothing(self, web, provider, changes):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        token = provider.logout_token(**changes)
        assert self.logout(client, source_id, token).status_code == 400
        alice = account_of(store, "alice")
        assert rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )


class TestThePasskeySourceOffRule:
    """The rule of an Invitation and the SQL rule of a way in answer one
    question: which roles log in through the passkey source while it is off
    (ADR 0151). The test asks both for each role."""

    @pytest.mark.parametrize("role", get_args(Role))
    def test_the_invitation_rule_and_the_way_in_agree(self, role):
        store = memory_store()
        in_thread(seed_login(store, "person", role=role))
        write(
            store,
            update(identity_sources_table)
            .where(identity_sources_table.c.kind == "passkey")
            .values(enabled=False),
        )
        [source] = [
            row
            for row in in_thread(
                store.account_tables.identity_sources.identity_sources()
            )
            if row.kind == "passkey"
        ]
        [(logs_in,)] = rows(
            store,
            select(can_log_in("localhost")).where(
                accounts_table.c.owner_id == "person"
            ),
        )
        assert _passkey_accepts(source, role) is bool(logs_in)


class TestThePasskeyAdministrator:
    def test_it_logs_in_while_the_passkey_source_is_off_with_an_alert(
        self, web, provider, caplog
    ):
        client, store = web
        # The seeded Principal's ``sub`` becomes a WebAuthn user handle.
        write(
            store,
            update(principals_table)
            .where(principals_table.c.owner_id == "operator")
            .values(sub="00" * 16),
        )
        device = Authenticator()
        options = client.post("/account/passkeys/options", headers=SAME_ORIGIN)
        added = client.post(
            "/account/passkeys",
            json={"credential": device.created(options.json())},
            headers=SAME_ORIGIN,
        )
        assert added.status_code == 201, added.text
        source_for_people(client, store, provider)
        client.cookies.clear()
        with caplog.at_level("WARNING"):
            assert log_in(client, device).status_code == 200
        [last] = rows(
            store,
            select(audit_records_table.c.event, audit_records_table.c.detail)
            .where(audit_records_table.c.event == "login")
            .order_by(audit_records_table.c.seq.desc())
            .limit(1),
        )
        assert json.loads(last.detail) == {"alert": "passkey-administrator"}
        assert any("alert" in record.getMessage() for record in caplog.records)
        listed_accounts = client.get("/accounts/list").json()["accounts"]
        [operator] = [
            item for item in listed_accounts if item["owner_id"] == "operator"
        ]
        assert operator["passkey_administrator"] is True


class TestATurnOff:
    def test_it_ends_the_sessions_of_the_source_and_keeps_the_administrator(
        self, web, provider
    ):
        client, store = web
        operator = client.cookies[SESSION_COOKIE]
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        alice = account_of(store, "alice")
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, operator)
        assert set_enabled(client, source_id, False).status_code == 200
        assert not rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )
        assert rows(
            store, select(sessions_table).where(sessions_table.c.owner_id == "operator")
        )
        assert "no-way-in" in json.dumps(
            [row.detail for row in rows(store, select(audit_records_table.c.detail))]
        )


class TestARemoval:
    def test_it_ends_the_sessions_of_the_source_and_its_principals(self, web, provider):
        client, store = web
        operator = client.cookies[SESSION_COOKIE]
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        alice = account_of(store, "alice")
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, operator)
        gone = client.delete(f"/identity-sources/{source_id}", headers=SAME_ORIGIN)
        assert gone.status_code == 200, gone.text
        assert oidc_rows(store) == []
        assert not rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )
        assert not rows(
            store,
            select(principals_table).where(principals_table.c.source_id == source_id),
        )
        assert "source-removed" in json.dumps(
            [row.detail for row in rows(store, select(audit_records_table.c.detail))]
        )

    def test_it_refuses_the_passkey_source(self, web):
        client, store = web
        refused = client.delete(
            f"/identity-sources/{passkey_source_id(store)}", headers=SAME_ORIGIN
        )
        assert refused.status_code == 409
        assert "Turn it off" in refused.json()["message"]
        assert passkey_source_id(store)


class TestTheAdministratorGuard:
    """The one administrator logs in through an OIDC source: no change of
    that source may leave the install with no administrator (ADR 0143)."""

    def only_administrator(self, client, store, provider, **group_roles) -> str:
        source_id = source_for_people(
            client,
            store,
            provider,
            group_claim="groups",
            group_roles={"katra-admins": "administrator", **group_roles},
        )
        person_login(client, provider, source_id, "root", groups=["katra-admins"])
        self.demote_operator(store)
        return source_id

    def demote_operator(self, store) -> None:
        write(
            store,
            update(accounts_table)
            .where(accounts_table.c.owner_id == "operator")
            .values(role="member"),
        )

    @pytest.mark.parametrize("change", ["remove", "turn-off", "new-client"])
    def test_it_refuses_a_change_that_leaves_no_administrator(
        self, web, provider, change
    ):
        client, store = web
        source_id = self.only_administrator(client, store, provider)
        path = f"/identity-sources/{source_id}"
        if change == "remove":
            refused = client.delete(path, headers=SAME_ORIGIN)
        elif change == "turn-off":
            refused = set_enabled(client, source_id, False)
        else:
            refused = client.put(
                path,
                json=source_body(
                    issuer=None,
                    client_secret="",
                    client_id="katra-web-2",
                    group_claim="groups",
                    group_roles={"katra-admins": "administrator"},
                ),
                headers=SAME_ORIGIN,
            )
        assert refused.status_code == 409, refused.text
        assert "no administrator" in refused.json()["message"]
        [row] = oidc_rows(store)
        assert (row.enabled, row.client_id) == (True, "katra-web")
        assert account_of(store, "root").role == "administrator"

    def test_a_mapping_that_demotes_the_last_administrator_is_allowed(
        self, web, provider, caplog
    ):
        """The directory decides the role, so the login of the last
        administrator without the administrator group demotes the account.
        The login writes a ``role_changed`` record marked for an alert, and
        a ``WARNING`` line."""
        client, store = web
        source_id = self.only_administrator(client, store, provider)
        root = account_of(store, "root")
        mapped = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(
                issuer=None,
                client_secret="",
                group_claim="groups",
                group_roles={"katra-admins": "administrator", "katra-users": "member"},
            ),
            headers=SAME_ORIGIN,
        )
        assert mapped.status_code == 200, mapped.text
        with caplog.at_level("WARNING", logger="katra.identity_sources"):
            answer = person_login(
                client, provider, source_id, "root", groups=["katra-users"]
            )
        assert answer.status_code == 303, answer.text
        assert account_of(store, "root").role == "member"
        [changed] = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "role_changed",
                audit_records_table.c.target_id == root.owner_id,
            ),
        )
        assert json.loads(changed.detail) == {
            "from": "administrator",
            "to": "member",
            "by": "group-mapping",
            "alert": "last-administrator",
        }
        [line] = [
            record
            for record in caplog.records
            if record.getMessage().startswith("alert:")
        ]
        assert line.levelname == "WARNING"
        assert root.owner_id in line.getMessage()

    @pytest.mark.parametrize("lost", ["role", "source"])
    def test_a_setup_code_stops_when_the_administrator_can_log_in_again(
        self,
        web,
        provider,
        tiers,  # noqa: F811
        lost,
    ):
        """A start with no administrator opens a Setup Code. The code stops,
        also between the two steps of the setup, when an administrator can
        log in again with no restart (ADR 0138)."""
        client, store = web
        source_id = self.only_administrator(
            client, store, provider, **{"katra-users": "member"}
        )
        if lost == "role":
            person_login(client, provider, source_id, "root", groups=["katra-users"])
            assert account_of(store, "root").role == "member"
        else:
            turn(store, source_id, enabled=False)
        app = create_app(
            startup_for(tiers),
            Workspace(store=store),
            env={**os.environ, "KATRA_SETUP_CODE": CODE},
            sources=provider.requests(),
        )
        again = TestClient(app, base_url=SECURE)
        # Each new test client makes "operator" an administrator.
        self.demote_operator(store)
        with again:
            options = start_setup(again)
            assert options.status_code == 200, options.text

            if lost == "role":
                person_login(
                    client, provider, source_id, "root", groups=["katra-admins"]
                )
                assert account_of(store, "root").role == "administrator"
            else:
                turn(store, source_id, enabled=True)

            before = rows(store, select(accounts_table.c.owner_id))
            assert finish_setup(again, options).status_code == 400
            assert start_setup(again).status_code == 400
            page = again.get("/setup", follow_redirects=False)
            assert (page.status_code, page.headers["location"]) == (303, "/login")
            assert rows(store, select(accounts_table.c.owner_id)) == before

    def test_a_demotion_that_leaves_an_administrator_has_no_alert(self, web, provider):
        client, store = web
        source_id = TestAMappedSource().mapped(client, store, provider)
        person_login(client, provider, source_id, "bob", groups=["katra-admins"])
        person_login(client, provider, source_id, "bob", groups=["katra-users"])
        bob = account_of(store, "bob")
        assert bob.role == "member"
        details = [
            json.loads(row.detail)
            for row in rows(
                store,
                select(audit_records_table.c.detail).where(
                    audit_records_table.c.event == "role_changed",
                    audit_records_table.c.target_id == bob.owner_id,
                ),
            )
        ]
        assert details and not any("alert" in detail for detail in details)


class TestTheLoggedOutPage:
    def test_it_links_to_the_providers_end_session_endpoint(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        person_login(client, provider, source_id, "alice")
        out = client.post("/logout", headers=SAME_ORIGIN)
        page = client.get(out.json()["next"])
        assert f"{ISSUER}/logout?client_id=katra-web" in page.text

    def test_the_plain_pages_carry_a_style_and_no_script(self, web, provider):
        """The refusal page and the logged-out page carry the app's style
        under the nonce of their policy. The policy grants no script and no
        fetch, and the pages carry no script."""
        client, store = web
        source_id = source_for_people(client, store, provider)
        refused = person_login(client, provider, source_id, "stranger")
        logged_out = client.get("/logged-out")
        for page in (refused, logged_out):
            directives = dict(
                part.split(" ", 1)
                for part in page.headers["Content-Security-Policy"].split("; ")
            )
            nonce = re.fullmatch(r"'nonce-([\w-]+)'", directives.pop("style-src"))
            assert nonce is not None
            assert directives == {
                "default-src": "'none'",
                "base-uri": "'none'",
                "form-action": "'none'",
                "frame-ancestors": "'none'",
            }
            assert f'<style nonce="{nonce[1]}">' in page.text
            assert "<script" not in page.text


def turn_off_after(monkeypatch, target, name: str, store, source_id: str) -> list[str]:
    """Patch ``name`` of ``target`` so that, after its read, an administrator
    turns the source ``source_id`` off: the turn-off commits between the read
    of a login and its write (#2464 F1). Return the list that records it."""

    read = getattr(target, name)
    turned: list[str] = []

    async def then_turn_off(*args, **kwargs):
        found = await read(*args, **kwargs)
        if not turned:
            ended = await store.account_tables.identity_sources.set_source_enabled(
                source_id, False, actor=Actor(), rp_id="localhost"
            )
            assert isinstance(ended, list), ended
            turned.append(source_id)
        return found

    monkeypatch.setattr(target, name, then_turn_off)
    return turned


class TestATurnOffDuringALogin:
    """A turn-off that commits while a login waits for the provider, or
    between the read of the login and its write, stops the login: the write
    reads the source and the Principal again (ADRs 0139, 0154)."""

    def test_a_first_login_makes_no_account(self, web, provider, monkeypatch):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        turned = turn_off_after(
            monkeypatch, webapp.oidc_login, "_checked_claims", store, source_id
        )
        answer = person_login(client, provider, source_id, "bob")
        assert turned
        assert answer.status_code == 403
        assert account_of(store, "bob") is None
        assert not rows(
            store, select(sessions_table).where(sessions_table.c.owner_id != "operator")
        )

    def test_a_known_identity_gets_no_session(self, web, provider, monkeypatch):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        assert person_login(client, provider, source_id, "alice").status_code == 303
        alice = account_of(store, "alice")
        turned = turn_off_after(
            monkeypatch, IdentitySources, "oidc_holder", store, source_id
        )
        answer = person_login(client, provider, source_id, "alice")
        assert turned
        assert answer.status_code == 403
        assert not rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )

    def test_a_disable_of_a_known_account_gets_no_session(
        self, web, provider, monkeypatch
    ):
        """A disable of the account between the read of the login and its
        write leaves the source row as it was. The write reads the account
        again, and names the cause with the word of the session reader."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        assert person_login(client, provider, source_id, "alice").status_code == 303
        alice = account_of(store, "alice")
        read = IdentitySources.oidc_holder

        async def then_disable(*args, **kwargs):
            found = await read(*args, **kwargs)
            async with store._transaction(writes=True) as connection:
                await connection.execute(
                    update(accounts_table)
                    .where(accounts_table.c.owner_id == alice.owner_id)
                    .values(disabled_at=datetime.now(UTC))
                )
            return found

        monkeypatch.setattr(IdentitySources, "oidc_holder", then_disable)
        write(
            store,
            delete(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )
        assert person_login(client, provider, source_id, "alice").status_code == 403
        assert not rows(
            store,
            select(sessions_table).where(sessions_table.c.owner_id == alice.owner_id),
        )
        refused = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "login_refused"
            ),
        )
        assert ["account-disabled" in row.detail for row in refused] == [True]

    def test_a_disable_of_a_passkey_account_gets_no_session(self, web, monkeypatch):
        """A disable of the account between the read of a passkey login and
        its write: the store refuses it with the word of the session
        reader."""
        client, store = web
        device = Authenticator()
        in_thread(seed_login(store, "priya", role="member"))
        write(
            store,
            update(passkeys_table)
            .where(passkeys_table.c.id == "passkey-priya")
            .values(credential_id=device.credential_id, public_key=device.public_key()),
        )
        read = Passkeys.passkey_holder

        async def then_disable(*args, **kwargs):
            found = await read(*args, **kwargs)
            async with store._transaction(writes=True) as connection:
                await connection.execute(
                    update(accounts_table)
                    .where(accounts_table.c.owner_id == "priya")
                    .values(disabled_at=datetime.now(UTC))
                )
            return found

        monkeypatch.setattr(Passkeys, "passkey_holder", then_disable)
        write(store, delete(sessions_table).where(sessions_table.c.owner_id == "priya"))
        client.cookies.clear()
        assert log_in(client, device).status_code == 400
        assert not rows(
            store, select(sessions_table).where(sessions_table.c.owner_id == "priya")
        )
        refused = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "login_refused"
            ),
        )
        assert ["account-disabled" in row.detail for row in refused] == [True]

    def test_a_passkey_member_gets_no_session(self, web, monkeypatch):
        client, store = web
        device = Authenticator()
        in_thread(seed_login(store, "priya", role="member"))
        write(
            store,
            update(passkeys_table)
            .where(passkeys_table.c.id == "passkey-priya")
            .values(credential_id=device.credential_id, public_key=device.public_key()),
        )
        turned = turn_off_after(
            monkeypatch, Passkeys, "passkey_holder", store, passkey_source_id(store)
        )
        client.cookies.clear()
        assert log_in(client, device).status_code == 400
        assert turned
        assert not rows(
            store, select(sessions_table).where(sessions_table.c.owner_id == "priya")
        )
        refused = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "login_refused"
            ),
        )
        assert ["no-way-in" in row.detail for row in refused] == [True]

    def test_a_session_whose_principal_cannot_log_in_now_ends_at_its_next_read(
        self, web, provider
    ):
        """A session whose Principal cannot log in now ends at its next
        request, whatever change took the way in: the session reader reads
        :func:`~katra.account_rows.way_in` (ADR 0139). The test turns the source
        off with no end of its sessions."""
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        assert person_login(client, provider, source_id, "alice").status_code == 303
        write(
            store,
            update(identity_sources_table)
            .where(identity_sources_table.c.id == source_id)
            .values(enabled=False),
        )
        assert client.get("/account/detail").status_code == 401
        ended = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "session_ended"
            ),
        )
        assert any("no-way-in" in row.detail for row in ended)


class TestATestLoginOfAChangedSource:
    def test_it_does_not_confirm_another_client(self, web, provider, monkeypatch):
        """A test login that checked client C1 does not confirm the source
        after an administrator saves client C2 (ADR 0154)."""
        client, store = web
        source_id = add_source(client).json()["id"]
        read = webapp.oidc_login._checked_claims

        async def then_change(*args, **kwargs):
            found = await read(*args, **kwargs)
            row = await store.account_tables.identity_sources.identity_source(source_id)
            changed = await store.account_tables.identity_sources.change_source(
                source_id,
                SourceSettings(
                    name=row.name,
                    client_id="katra-web-2",
                    token_endpoint_auth_method=row.token_endpoint_auth_method,
                    api_audience=row.api_audience,
                    admits=row.admits,
                    group_claim=row.group_claim,
                    group_roles=row.group_roles,
                    mfa_rule=row.mfa_rule,
                ),
                client_secret=None,
                endpoints=row.endpoints,
                jwks_url=row.jwks_url,
                actor=Actor(),
                rp_id="localhost",
            )
            assert isinstance(changed, list), changed
            return found

        monkeypatch.setattr(webapp.oidc_login, "_checked_claims", then_change)
        answer = run_test_login(client, provider, source_id)
        assert answer.status_code == 403
        [row] = oidc_rows(store)
        assert (row.client_id, row.confirmed_at) == ("katra-web-2", None)


class TestAPasskeyOfAnOidcPrincipal:
    """A Principal of an OIDC source holds no passkey, and a passkey of one
    does not log in. A passkey login does not go through the provider, so a
    disable at the provider would not reach it (ADRs 0151, 0154)."""

    @pytest.mark.parametrize("sub", ["deadbeef", "alice"])
    def test_its_registration_is_refused(self, web, provider, sub):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        assert person_login(client, provider, source_id, sub).status_code == 303
        refused = client.post("/account/passkeys/options", headers=SAME_ORIGIN)
        assert refused.status_code == 409
        assert client.get("/account/detail").json()["on_passkey_source"] is False

    @pytest.mark.parametrize("sub", ["deadbeef", "alice"])
    def test_the_store_keeps_no_passkey_of_it(self, web, provider, sub):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        assert person_login(client, provider, source_id, sub).status_code == 303
        [principal] = rows(
            store, select(principals_table.c.id).where(principals_table.c.sub == sub)
        )
        passkey = NewPasskey(
            credential_id=b"oidc",
            public_key=b"key",
            sign_count=0,
            transports=(),
            name="Phone",
            rp_id="localhost",
        )
        added = in_thread(
            store.account_tables.passkeys.add_passkey(principal.id, passkey, Actor())
        )
        assert added == "not-passkey-principal"
        assert not rows(
            store,
            select(passkeys_table).where(passkeys_table.c.principal_id == principal.id),
        )

    def test_a_passkey_session_is_on_the_passkey_source(self, web):
        client, _ = web
        assert client.get("/account/detail").json()["on_passkey_source"] is True

    def test_a_held_passkey_does_not_log_in(self, web, provider):
        client, store = web
        source_id = source_for_people(client, store, provider, admits="open")
        assert person_login(client, provider, source_id, "deadbeef").status_code == 303
        [principal] = rows(
            store,
            select(principals_table.c.id).where(principals_table.c.sub == "deadbeef"),
        )
        device = Authenticator(user_handle=bytes.fromhex("deadbeef"))
        write(
            store,
            passkeys_table.insert().values(
                id="passkey-of-oidc",
                principal_id=principal.id,
                credential_id=device.credential_id,
                public_key=device.public_key(),
                sign_count=0,
                transports="[]",
                name="Phone",
                rp_id="localhost",
                created_at=datetime.now(UTC),
            ),
        )
        client.cookies.clear()
        assert log_in(client, device).status_code == 400
        refused = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "login_refused"
            ),
        )
        assert ["no-way-in" in row.detail for row in refused] == [True]
