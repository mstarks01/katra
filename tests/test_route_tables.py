"""One route table for each app, one guard and one check (ADR 0149)."""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from katra import api
from katra.account_model import Account
from katra.authorization import (
    AWAITING_ROUTES,
    PERMISSIONS,
    Caller,
    Forbidden,
    NotFound,
    ReauthRequired,
    Target,
    authorize,
    route_permissions,
)
from tests.factories import memory_store, seed_account
from tests.test_api import make_client
from tests.test_webapp import startup_for, tiers  # noqa: F401
from webapp import login
from webapp.main import Workspace, create_app

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The ten permissions that need a recent login (#2432, ticket 1).
RECENT_LOGIN = {
    "identity_sources.change",
    "principals.change_own",
    "principals.delete_own",
    "principals.delete_any",
    "sessions.delete_own",
    "sessions.delete_any",
    "invitations.create",
    "link_codes.create",
    "api_keys.create",
    "accounts.role.change",
}


def routes(app) -> set[tuple[str, str]]:
    return {
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
        if method != "HEAD"
    }


def test_the_web_table_is_the_web_app_s_routes(tiers):  # noqa: F811
    app = create_app(startup_for(tiers), Workspace(store=memory_store()))
    assert routes(app) == set(login.ROUTES)


def test_the_v1_table_is_the_v1_app_s_routes():
    client, _ = make_client()
    assert routes(client.app) == set(api.ROUTES)


def test_each_permission_has_a_route_or_waits_for_its_ticket():
    used = route_permissions(login.ROUTES, api.ROUTES)
    assert set(PERMISSIONS) - used == AWAITING_ROUTES
    assert not AWAITING_ROUTES & used


def test_the_ten_permissions_need_a_recent_login():
    assert {name for name, row in PERMISSIONS.items() if row.recent_login} == (
        RECENT_LOGIN
    )


def test_each_v1_route_checks_an_own_permission():
    """A Machine Account is a member, so it holds no ``_any`` permission."""
    for row in api.ROUTES.values():
        for permission in row.permissions:
            assert "member" in PERMISSIONS[permission].roles or permission.endswith(
                "_any"
            )


def test_a_route_with_no_row_is_refused(tiers):  # noqa: F811
    app = create_app(startup_for(tiers), Workspace(store=memory_store()))

    @app.get("/unlisted")
    async def unlisted() -> dict:
        return {}

    from fastapi.testclient import TestClient

    response = TestClient(app, base_url="http://127.0.0.1:8000").get("/unlisted")
    assert response.status_code == 404


def _calls_owner_of(node: ast.AST) -> bool:
    match node:
        case ast.Call(func=ast.Attribute(attr="owner_of")):
            return True
    return False


@pytest.mark.lint
def test_only_authorize_reads_the_owner_of_a_target():
    found = []
    for root in ("src", "webapp"):
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for function in ast.walk(tree):
                if not isinstance(function, ast.AsyncFunctionDef | ast.FunctionDef):
                    continue
                if any(_calls_owner_of(node) for node in ast.walk(function)):
                    found.append((str(path.relative_to(REPO_ROOT)), function.name))
    assert found == [("src/katra/authorization.py", "authorize")]


class Checks:
    """The store reads of the check: two owners, each with one job."""

    def __init__(self) -> None:
        self.audit_rows: list = []

    async def owner_of(self, kind, object_id):
        return {"job-" + "a" * 32: "alice", "job-" + "b" * 32: "bob"}.get(object_id)

    async def audit(self, entry):
        self.audit_rows.append(entry)
        return []


def caller(role="member", login_at=None) -> Caller:
    return Caller(
        account=Account(
            owner_id="alice",
            kind="person",
            role=role,
            name="Alice",
            email=None,
            disabled_at=None,
            made_by_recovery=False,
        ),
        login_at=datetime.now(UTC) if login_at is None else login_at,
        client_address="127.0.0.1",
        request_id=None,
    )


ALICE_JOB = Target("job", "job-" + "a" * 32)
BOB_JOB = Target("job", "job-" + "b" * 32)


def test_an_own_object_gives_a_grant_of_its_owner():
    grant = asyncio.run(authorize(Checks(), caller(), "work", "read", ALICE_JOB))
    assert (grant.permission, grant.owner_id) == ("work.read_own", "alice")


def test_another_account_s_object_reads_as_not_found_for_a_member():
    with pytest.raises(NotFound):
        asyncio.run(authorize(Checks(), caller(), "work", "read", BOB_JOB))


def test_an_administrator_reads_it_with_an_audit_record_first():
    checks = Checks()
    grant = asyncio.run(
        authorize(checks, caller("administrator"), "work", "read", BOB_JOB)
    )
    assert (grant.permission, grant.owner_id) == ("work.read_any", "bob")
    [entry] = checks.audit_rows
    assert (entry.event, entry.target_id) == ("access_any", BOB_JOB.id)


def test_a_failed_audit_write_refuses_the_access():
    class Failing(Checks):
        async def audit(self, entry):
            raise RuntimeError("the audit table is down")

    with pytest.raises(RuntimeError):
        asyncio.run(
            authorize(Failing(), caller("administrator"), "work", "read", BOB_JOB)
        )


def test_a_member_is_forbidden_an_install_permission():
    with pytest.raises(Forbidden):
        asyncio.run(authorize(Checks(), caller(), "settings", "change", None))


def test_a_malformed_id_reads_as_not_found_before_the_store():
    class Spy(Checks):
        async def owner_of(self, kind, object_id):
            raise AssertionError("the store got a malformed ID")

    with pytest.raises(NotFound):
        asyncio.run(authorize(Spy(), caller(), "work", "read", Target("job", "x")))


def test_a_recent_login_permission_refuses_an_old_login():
    old = caller(login_at=datetime.now(UTC) - timedelta(minutes=16))
    own = Target("account", "alice")

    class Own(Checks):
        async def owner_of(self, kind, object_id):
            return "alice"

    with pytest.raises(ReauthRequired):
        asyncio.run(authorize(Own(), old, "principals", "change", own))
    fresh = asyncio.run(authorize(Own(), caller(), "principals", "change", own))
    assert fresh.permission == "principals.change_own"


def test_the_store_reads_each_owner_kind():
    store = memory_store()
    asyncio.run(seed_account(store, "alice"))
    assert asyncio.run(store.accounts.owner_of("account", "alice")) == "alice"
    assert asyncio.run(store.accounts.owner_of("job", "job-" + "c" * 32)) is None
