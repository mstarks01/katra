"""The link of a Machine Account's OIDC identity through a Link Code and
``POST /v1/account/link`` (ADR 0146), against the local provider."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import pytest
from sqlalchemy import insert, select, update

from katra import api
from katra.account_model import Actor
from katra.auth import SourceVerifier
from katra.rate_limit import LIMITS
from katra.sql_store import identity_sources as identity_sources_table
from katra.sql_store import link_codes as link_codes_table
from katra.sql_store import principals as principals_table
from tests.factories import memory_store, seed_account
from tests.oidc_provider import ISSUER, FakeProvider
from tests.test_api import auth, make_client
from tests.test_login import rows, write

AUDIENCE = "katra-api"


async def _seed(store) -> None:
    await seed_account(store, "ci", kind="machine")
    await seed_account(store, "priya", kind="person")
    await seed_account(store, "operator", role="administrator")
    async with store._transaction(writes=True) as connection:
        await connection.execute(
            insert(identity_sources_table).values(
                id="api-source",
                kind="oidc",
                admits="invitation",
                enabled=True,
                name="CI tokens",
                issuer=ISSUER,
                api_audience=AUDIENCE,
                jwks_url=f"{ISSUER}/jwks",
                created_at=datetime.now(UTC),
            )
        )


@pytest.fixture
def linked():
    provider = FakeProvider()
    store = memory_store()
    asyncio.run(_seed(store))
    client, _ = make_client(store=store, verifier=SourceVerifier(provider.requests()))
    return client, store, provider


def token(provider: FakeProvider, sub: str = "ci-client") -> str:
    now = int(time.time())
    return provider.sign(
        {"iss": ISSUER, "sub": sub, "aud": AUDIENCE, "iat": now, "exp": now + 300}
    )


def code_for(store, owner_id: str = "ci") -> str:
    made = asyncio.run(
        store.account_tables.link_codes.make_link_code(
            owner_id, Actor(owner_id="operator")
        )
    )
    assert isinstance(made, tuple), made
    return made[0].code


def link(client, bearer: str, code: str):
    return client.post("/v1/account/link", json={"code": code}, headers=auth(bearer))


def test_a_link_code_binds_the_token_to_the_machine_account(linked):
    client, store, provider = linked
    bearer = token(provider)
    assert client.get("/v1/jobs/job-0001", headers=auth(bearer)).status_code == 403
    answer = link(client, bearer, code_for(store))
    assert answer.status_code == 201, answer.text
    [principal] = rows(
        store, select(principals_table).where(principals_table.c.sub == "ci-client")
    )
    assert (principal.owner_id, principal.source_id, principal.link_method) == (
        "ci",
        "api-source",
        "link_code",
    )
    assert rows(store, select(link_codes_table)) == []
    assert client.get("/v1/jobs/job-0001", headers=auth(bearer)).status_code == 404


def test_a_code_works_once(linked):
    client, store, provider = linked
    code = code_for(store)
    assert link(client, token(provider), code).status_code == 201
    assert link(client, token(provider, "other"), code).status_code == 400


def test_a_link_code_of_a_person_does_not_bind_a_token(linked):
    client, store, provider = linked
    asyncio.run(_passkey_principal(store, "priya"))
    answer = link(client, token(provider), code_for(store, "priya"))
    assert answer.status_code == 400
    assert (
        rows(
            store, select(principals_table).where(principals_table.c.sub == "ci-client")
        )
        == []
    )


async def _passkey_principal(store, owner_id: str) -> None:
    from tests.factories import seed_login

    await seed_login(store, owner_id, role="member")


def test_an_identity_with_an_account_is_refused(linked):
    client, store, provider = linked
    assert link(client, token(provider), code_for(store)).status_code == 201
    asyncio.run(seed_account(store, "ci-2", kind="machine"))
    answer = link(client, token(provider), code_for(store, "ci-2"))
    assert answer.status_code == 409


def test_a_machine_account_holds_one_oidc_principal(linked):
    client, store, provider = linked
    assert link(client, token(provider), code_for(store)).status_code == 201
    answer = link(client, token(provider, "second"), code_for(store))
    assert answer.status_code == 409


def test_each_refused_code_counts_in_the_login_row(linked):
    """A refused Link Code counts in the ``login`` row of the limiter, as a
    refused Link Code of the web app does (ADR 0151). The ``v1`` row allows
    more refusals, so a count there lets an address try more codes."""
    client, _, provider = linked
    bearer = token(provider)
    for _ in range(LIMITS["login"].calls):
        assert link(client, bearer, "not-a-code").status_code == 400
    refused = link(client, bearer, "not-a-code")
    assert refused.status_code == 429, refused.text
    assert "Retry-After" in refused.headers


def test_a_token_that_does_not_verify_is_refused(linked):
    client, store, _ = linked
    other = FakeProvider()
    assert link(client, token(other), code_for(store)).status_code == 401
    assert link(client, "", code_for(store)).status_code == 401


def test_it_is_the_one_v1_route_that_a_token_with_no_account_reaches():
    reached = {key for key, row in api.ROUTES.items() if row.credential == "link_token"}
    assert reached == {("POST", "/v1/account/link")}


def _turn(store, enabled: bool) -> None:
    """Turn the source off with a write of its row, since the store has no
    administrator for the guard of a turn-off; turn it on through the
    store, as the page does."""
    if not enabled:
        write(store, update(identity_sources_table).values(enabled=False))
        return
    turned = asyncio.run(
        store.account_tables.identity_sources.set_source_enabled(
            "api-source", True, actor=Actor(), rp_id="localhost"
        )
    )
    assert isinstance(turned, list), turned


def test_a_token_of_a_source_that_is_off_is_refused_with_the_cause(linked):
    """A source that only checks ``/v1`` tokens is off at its save. A token
    that verifies against it gets a ``401`` that names the cause, and the
    turn-on lets the token in."""
    client, store, provider = linked
    assert link(client, token(provider), code_for(store)).status_code == 201
    _turn(store, False)
    refused = client.get("/v1/jobs/job-0001", headers=auth(token(provider)))
    assert (refused.status_code, refused.json()["detail"]) == (401, "source-off")
    refused = link(client, token(provider, "other"), code_for(store))
    assert (refused.status_code, refused.json()["detail"]) == (401, "source-off")
    _turn(store, True)
    assert (
        client.get("/v1/jobs/job-0001", headers=auth(token(provider))).status_code
        == 404
    )


def test_a_token_that_does_not_verify_on_a_source_that_is_off_learns_nothing(linked):
    client, store, _ = linked
    _turn(store, False)
    refused = link(client, token(FakeProvider()), code_for(store))
    assert refused.status_code == 401
    assert refused.json()["detail"] != "source-off"
