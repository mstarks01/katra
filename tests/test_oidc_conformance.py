"""The OpenID Foundation relying-party conformance suite against the OIDC
login (ADR 0140).

The suite runs in Docker as a provider that sends a bad response on purpose
for each test module of the Basic RP plan. For each module, this test makes
a new web app, adds the module's issuer as an OIDC source through the save
route (so the discovery check runs against the suite), logs a person in
through it, and checks that the login refuses each bad response and accepts
each good one. It then reads the suite's own status and result of the
module: a module that does not reach ``FINISHED`` fails the test, except a
module of :data:`UNFINISHED`, which states why.

The expected outcome of each module comes from the module's source at
release-v5.3.5 of the suite. A module that expects a refusal starts a timeout
at the token request and finishes when the client sends nothing more. A
module that expects a login finishes only at a UserInfo request, for the code
flow.

It runs only where ``KATRA_CONFORMANCE_SERVER`` names the suite's base URL,
which the ``OIDC conformance`` workflow sets. The suite serves a self-signed
certificate on a loopback address, so the client of this test does not check
the certificate; the address check of the transport still runs.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from katra.source_requests import SourceRequests
from katra.sql_store import identity_sources, principals
from tests.factories import memory_store
from tests.test_login import rows, write
from tests.test_machine_accounts import SAME_ORIGIN, SECURE
from tests.test_webapp import startup_for, tiers  # noqa: F401
from webapp.main import Workspace, create_app

SERVER = os.environ.get("KATRA_CONFORMANCE_SERVER", "")
PLAN = "oidcc-client-basic-certification-test-plan"
ALIAS = "katra"
CLIENT_ID = "katra-conformance-client"
CLIENT_SECRET = "katra-conformance-secret-of-the-ci-run"
#: The redirect URI of the app that the test client serves.
REDIRECT_URI = "http://localhost:8000/login/callback"
#: Each module whose provider answer the login must refuse. Each of these
#: modules finishes after a timeout with no further request. The suite allows
#: either outcome for ``idtoken-sig-none`` and then marks the module
#: ``SKIPPED``; the verifier refuses ``alg: none``. The suite also allows
#: either outcome for ``kid-absent-multiple-jwks``: the verifier refuses an ID
#: Token with no ``kid`` while the JWKS holds several signing keys
#: (``katra.auth``). Ruling R5 of #2441 can change it.
REFUSED = frozenset(
    {
        "oidcc-client-test-invalid-iss",
        "oidcc-client-test-missing-sub",
        "oidcc-client-test-invalid-aud",
        "oidcc-client-test-missing-iat",
        "oidcc-client-test-idtoken-sig-none",
        "oidcc-client-test-invalid-sig-rs256",
        "oidcc-client-test-nonce-invalid",
        "oidcc-client-test-kid-absent-multiple-jwks",
    }
)
#: Each module whose provider answer the login must accept.
ACCEPTED = frozenset(
    {
        "oidcc-client-test",
        "oidcc-client-test-kid-absent-single-jwks",
        "oidcc-client-test-idtoken-sig-rs256",
        "oidcc-client-test-userinfo-invalid-sub",
        "oidcc-client-test-scope-userinfo-claims",
        "oidcc-client-test-client-secret-basic",
    }
)
_NO_USERINFO = (
    "the module finishes only at a UserInfo request, and the login makes none;"
    " a UserInfo request at login waits for a ruling"
)
#: Each module that does not reach ``FINISHED``, and why.
UNFINISHED: dict[str, str] = {
    "oidcc-client-test": _NO_USERINFO,
    "oidcc-client-test-kid-absent-single-jwks": _NO_USERINFO,
    "oidcc-client-test-idtoken-sig-rs256": _NO_USERINFO,
    "oidcc-client-test-userinfo-invalid-sub": _NO_USERINFO,
    "oidcc-client-test-scope-userinfo-claims": _NO_USERINFO,
    "oidcc-client-test-client-secret-basic": _NO_USERINFO,
}
#: The results of the suite that fail the job.
FAILED_RESULTS = frozenset({"FAILED", "INTERRUPTED"})

pytestmark = pytest.mark.skipif(
    not SERVER, reason="KATRA_CONFORMANCE_SERVER names no conformance suite"
)


def _suite() -> httpx.Client:
    # The suite's own certificate is self-signed (see the module docstring).
    return httpx.Client(base_url=SERVER, verify=False, timeout=30.0)


def _plan(suite: httpx.Client) -> dict[str, Any]:
    variant = {
        "client_auth_type": "client_secret_basic",
        "response_type": "code",
        "response_mode": "default",
        "client_registration": "static_client",
        "request_type": "plain_http_request",
    }
    config = {
        "alias": ALIAS,
        "description": "Katra web app",
        "client": {
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "redirect_uri": REDIRECT_URI,
        },
    }
    made = suite.post(
        "api/plan",
        params={"planName": PLAN, "variant": json.dumps(variant)},
        json=config,
    )
    made.raise_for_status()
    return made.json()


def _status(suite: httpx.Client, module_id: str) -> dict[str, Any]:
    found = suite.get(f"api/info/{module_id}")
    found.raise_for_status()
    return found.json()


def _wait(suite: httpx.Client, module_id: str, states: set[str]) -> dict[str, Any]:
    info = _status(suite, module_id)
    for _ in range(60):
        if info.get("status") in states:
            break
        time.sleep(1)
        info = _status(suite, module_id)
    return info


def _source_requests() -> SourceRequests:
    return SourceRequests(
        lambda limits: httpx.HTTPTransport(verify=False, limits=limits)
    )


def _login(client: TestClient, store: Any, issuer: str) -> tuple[int, str]:
    """Add the module's issuer as a source for people, and log a person in
    through it. Return the status of the callback and the source's ID."""
    made = client.post(
        "/identity-sources",
        json={
            "name": "Conformance suite",
            "issuer": issuer,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "admits": "open",
        },
        headers=SAME_ORIGIN,
    )
    assert made.status_code == 201, made.text
    source_id = made.json()["id"]
    # The test login is one more authorization request, which a module of
    # the suite does not expect, so the rows of a confirmed source stand in.
    write(store, update(identity_sources).values(enabled=False))
    write(
        store,
        update(identity_sources)
        .where(identity_sources.c.id == source_id)
        .values(enabled=True, confirmed_at=identity_sources.c.created_at),
    )
    client.cookies.clear()
    started = client.post(f"/login/sources/{source_id}", headers=SAME_ORIGIN)
    assert started.status_code == 200, started.text
    with httpx.Client(verify=False, timeout=30.0) as browser:
        answer = browser.get(started.json()["next"], follow_redirects=False)
    back = urlsplit(answer.headers["location"])
    called = client.get(f"{back.path}?{back.query}", follow_redirects=False)
    return called.status_code, source_id


def test_the_login_passes_the_basic_rp_plan(tiers, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KATRA_SETTINGS_DIR", str(tmp_path))
    failures = []
    with _suite() as suite:
        plan = _plan(suite)
        for entry in plan["modules"]:
            module = entry["testModule"]
            if module not in REFUSED | ACCEPTED:
                failures.append(f"{module}: the plan holds a module with no outcome")
                continue
            created = suite.post(
                "api/runner",
                params={
                    "test": module,
                    "plan": plan["id"],
                    "variant": json.dumps(entry.get("variant") or {}),
                },
            )
            created.raise_for_status()
            module_id = created.json()["id"]
            _wait(suite, module_id, {"WAITING"})
            store = memory_store()
            app = create_app(
                startup_for(tiers), Workspace(store=store), sources=_source_requests()
            )
            with TestClient(app, base_url=SECURE) as client:
                status, source_id = _login(client, store, f"{SERVER}test/a/{ALIAS}/")
            refused = module in REFUSED
            logged_in = status == 303
            made_account = bool(
                rows(
                    store,
                    select(principals.c.id).where(principals.c.source_id == source_id),
                )
            )
            if refused == logged_in or (refused and made_account):
                failures.append(f"{module}: the callback answered {status}")
            if module in UNFINISHED:
                info = _status(suite, module_id)
            else:
                info = _wait(suite, module_id, {"FINISHED"})
                if info.get("status") != "FINISHED":
                    failures.append(
                        f"{module}: the module did not finish: {info.get('status')}"
                    )
            if info.get("result") in FAILED_RESULTS:
                failures.append(f"{module}: the suite's result is {info.get('result')}")
    assert failures == []
