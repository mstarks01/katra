"""One route table for each app, one guard and one check (ADR 0149)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Request
from fastapi.routing import APIRoute

from katra import api, authorization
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
    owns,
    route_permissions,
    scoped_permission,
)
from tests.factories import memory_store, seed_account
from tests.test_api import auth, make_client, submission
from tests.test_webapp import startup_for, tiers  # noqa: F401
from webapp import login
from webapp.main import create_app
from webapp.workspace import Workspace

#: The permissions that need a recent login: each change of a way in (#2432),
#: the reset of the lost secrets (ADR 0153), and each administrator action
#: that is not a read or a revoke (#2510).
RECENT_LOGIN = {
    "work.change_any",
    "work.delete_any",
    "controls.change_any",
    "controls.delete_any",
    "files.change_any",
    "files.delete_any",
    "settings.change",
    "settings.delete",
    "identity_sources.change",
    "principals.change_own",
    "principals.delete_own",
    "principals.delete_any",
    "sessions.delete_own",
    "sessions.delete_any",
    "invitations.create",
    "link_codes.create",
    "api_keys.create",
    "accounts.create",
    "accounts.role.change",
    # The disable and the re-enable, by the ruling of #2438.
    "accounts.status.change",
    # The account delete, which deletes the work (ADRs 0143, 0154).
    "accounts.delete",
    "framework_restrictions.change",
    "teams.change",
    "accounts.limits.change",
}

#: The actions that only revoke a credential that an administrator issued,
#: or stop a running job, which spends paid model calls until it ends.
REVOKES = {
    "invitations.delete",
    "link_codes.delete",
    "api_keys.delete",
    "work.stop_own",
    "work.stop_any",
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


def test_each_permission_that_needs_a_recent_login():
    assert {name for name, row in PERMISSIONS.items() if row.recent_login} == (
        RECENT_LOGIN
    )


def test_each_administrator_action_but_a_revoke_needs_a_recent_login():
    """Each permission that only an administrator holds needs a recent login,
    except a read and a revoke (#2510)."""
    for name, row in PERMISSIONS.items():
        verb = name.rsplit(".", 1)[1]
        if "member" in row.roles or verb.startswith("read"):
            continue
        assert row.recent_login is (name not in REVOKES), name


def test_the_effect_of_each_permission_agrees_with_its_verb():
    """A row is a ``read`` where its name's verb is ``read``, and a
    ``revoke`` only where its name is one of :data:`REVOKES`."""
    for name, row in PERMISSIONS.items():
        verb = name.rsplit(".", 1)[1]
        assert (row.effect == "read") is verb.startswith("read"), name
        assert (row.effect == "revoke") is (name in REVOKES), name


def test_the_end_of_each_session_of_the_install_checks_the_any_permission():
    """By the ruling of #2439: the end of the install's sessions ends the
    sessions of each account, so it checks ``sessions.delete_any``, and the
    spec's permission set holds no install form of the family."""
    assert login.ROUTES[("DELETE", "/sessions")].permissions == {"sessions.delete_any"}
    assert "sessions.delete" not in PERMISSIONS


def test_each_v1_route_checks_an_own_permission():
    """A Machine Account is a member, so it holds no ``_any`` permission."""
    for row in api.ROUTES.values():
        for permission in row.permissions:
            assert "member" in PERMISSIONS[permission].roles or permission.endswith(
                "_any"
            )


def test_only_the_stop_of_a_job_stays_open_while_the_cell_is_empty():
    """The one exception to the not-ready answer of ADR 0152, by the
    maintainer's ruling on #2437: a running job spends paid model calls
    until it ends."""
    assert {key for key, row in login.ROUTES.items() if row.open_while_empty} == {
        ("POST", "/workspace/runs/{run_id}/stop")
    }
    assert not any(row.open_while_empty for row in api.ROUTES.values())


class TestTheSameOriginExemption:
    """Each write of a browser page needs ``Sec-Fetch-Site: same-origin``. A
    browser does not attach a bearer token to a request by itself, and a
    machine client sends no such header, so no ``/v1`` write needs it
    (ADR 0141)."""

    def test_each_v1_write_is_exempt(self):
        writes = [
            row
            for (method, _), row in api.ROUTES.items()
            if method in authorization.WRITE_METHODS
        ]
        assert len(writes) == 3
        assert not any(
            row.needs_same_origin(method) for (method, _), row in api.ROUTES.items()
        )

    def test_each_web_write_but_the_back_channel_logout_needs_the_header(self):
        exempt = {
            (method, path)
            for (method, path), row in login.ROUTES.items()
            if method in authorization.WRITE_METHODS
            and not row.needs_same_origin(method)
        }
        assert exempt == {("POST", "/logout/backchannel/{source_id}")}

    def test_a_v1_write_with_no_header_or_a_cross_site_header_runs(self):
        client, _ = make_client()
        for headers in ({}, {"Sec-Fetch-Site": "cross-site"}):
            answer = client.post(
                "/v1/jobs", json=submission(), headers={**auth(), **headers}
            )
            assert answer.status_code == 201, headers

    def test_the_v1_guard_reads_the_table(self, monkeypatch):
        monkeypatch.setattr(
            authorization, "SAME_ORIGIN_EXEMPT", frozenset({"logout_token"})
        )
        client, _ = make_client(raise_server_exceptions=False)
        answer = client.post("/v1/jobs", json=submission(), headers=auth())
        assert answer.status_code == 500


def test_a_route_with_no_row_is_refused(tiers):  # noqa: F811
    app = create_app(startup_for(tiers), Workspace(store=memory_store()))

    @app.get("/unlisted")
    async def unlisted() -> dict:
        return {}

    from fastapi.testclient import TestClient

    response = TestClient(app, base_url="http://localhost:8000").get("/unlisted")
    assert response.status_code == 404


class Checks:
    """The store reads of the check: two owners, each with one job. One
    object stands for the store of the Accounts and of the Audit Records."""

    def __init__(self) -> None:
        self.audit_rows: list = []

    @property
    def accounts(self):
        return self

    @property
    def audit_records(self):
        return self

    async def owner_of(self, kind, object_id):
        return {"job-" + "a" * 32: "alice", "job-" + "b" * 32: "bob"}.get(object_id)

    async def audit(self, entry):
        self.audit_rows.append(entry)
        return []


def caller(role="member", recent_login_at=None) -> Caller:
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
        recent_login_at=datetime.now(UTC)
        if recent_login_at is None
        else recent_login_at,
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


@pytest.mark.parametrize(
    ("owner_id", "permission"),
    [("alice", "work.change_own"), ("bob", "work.change_any")],
)
def test_the_scope_of_a_permission_follows_the_owner(owner_id, permission):
    """The caller's own object takes the ``_own`` form, and an object of
    another account takes the ``_any`` form, whatever the caller's role."""
    for role in ("member", "administrator"):
        assert scoped_permission(caller(role), "work", "change", owner_id) == (
            permission
        )


@pytest.mark.parametrize(
    ("owner_id", "owned"), [("alice", True), ("bob", False), (None, False)]
)
def test_the_caller_owns_only_an_object_of_its_own_account(owner_id, owned):
    assert owns(caller(), owner_id) is owned


def test_a_family_with_no_scoped_form_has_no_scoped_permission():
    with pytest.raises(ValueError, match="no permission settings.change_own"):
        scoped_permission(caller(), "settings", "change", "alice")


def test_a_recent_login_permission_refuses_an_old_login():
    old = caller(recent_login_at=datetime.now(UTC) - timedelta(minutes=16))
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
    assert (
        asyncio.run(store.account_tables.accounts.owner_of("account", "alice"))
        == "alice"
    )
    assert (
        asyncio.run(store.account_tables.accounts.owner_of("job", "job-" + "c" * 32))
        is None
    )


def test_an_account_row_with_no_parameter_targets_the_caller():
    from katra.authorization import RouteRow, Target

    row = RouteRow(credential="token", family="work", verb="read", kind="account")
    assert row.target_of({}, "alice") == Target("account", "alice")
    job = RouteRow(
        credential="token", family="work", verb="read", target="job_id", kind="job"
    )
    assert job.target_of({"job_id": "job-x"}, "alice") == Target("job", "job-x")
    assert (
        RouteRow(credential="token", family="work", verb="create").target_of(
            {}, "alice"
        )
        is None
    )


def test_a_row_of_another_kind_with_no_parameter_is_refused():
    """Only the caller's own account is a target that no path names."""
    from katra.authorization import RouteRow

    with pytest.raises(ValueError, match="job target needs a path parameter"):
        RouteRow(credential="token", family="work", verb="read", kind="job")


def test_a_v1_row_of_the_caller_s_own_account_is_served(monkeypatch):
    """The ``/v1`` guard reads the target of a row with a kind and no path
    parameter from the caller, as the web app's guard does."""
    from katra.authorization import RouteRow
    from tests.factories import TOKENS
    from tests.test_api import auth

    client, _ = make_client()

    @client.app.get("/v1/own")
    async def own(request: Request) -> dict:
        return {"owner": request.state.grant.owner_id}

    monkeypatch.setitem(
        api.ROUTES,
        ("GET", "/v1/own"),
        RouteRow(credential="token", family="work", verb="read", kind="account"),
    )
    answer = client.get("/v1/own", headers=auth())
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"owner": TOKENS["alice-token"]}


def test_a_refusal_with_no_client_address_writes_no_row():
    """The limiter cannot count a request with no address, so its refusal
    goes only to the log."""
    from katra.authorization import record_refusal
    from katra.rate_limit import RateLimiter

    checks = Checks()
    anonymous = caller()
    anonymous = Caller(
        account=anonymous.account,
        recent_login_at=anonymous.recent_login_at,
        client_address=None,
        request_id=None,
    )
    for _ in range(20):
        written = asyncio.run(
            record_refusal(checks, RateLimiter(), anonymous, BOB_JOB, NotFound("x"))
        )
        assert written == []
    assert checks.audit_rows == []


@pytest.mark.parametrize(
    ("table", "closed"),
    [
        ("ID_PATTERNS", "TargetKind"),
        ("NOT_FOUND", "TargetKind"),
        ("OWNER_TABLES", "TargetKind"),
        ("LIMITS", "LimitedRoute"),
        ("PERMISSIONS", "Permission"),
        ("_REFUSED", "AccountRefusal"),
        ("_INVITATION_REFUSED", "NewInvitationRefusal"),
        ("_PASSKEY_REFUSED", "PasskeyRefusal"),
        ("_PASSKEY_ADD_REFUSED", "PasskeyAddRefusal"),
        ("_SOURCE_REFUSED", "SourceRefusal"),
        ("REFUSED", "AudienceRefusal"),
    ],
)
def test_each_table_answers_for_its_closed_set(table, closed):
    """A table keyed by a Literal holds one row for each member of it."""
    from typing import get_args

    from katra import account_model, accounts, authorization, rate_limit
    from katra.accounts import AccountRefusal
    from katra.audiences import AudienceRefusal
    from katra.identity_sources import SourceRefusal
    from katra.invitations import NewInvitationRefusal
    from katra.passkeys import PasskeyAddRefusal, PasskeyRefusal
    from webapp import accounts_page, audiences_page, identity_sources
    from webapp import login as web_login

    homes = {
        "ID_PATTERNS": authorization,
        "NOT_FOUND": web_login,
        "OWNER_TABLES": accounts,
        "LIMITS": rate_limit,
        "PERMISSIONS": authorization,
        "_REFUSED": accounts_page,
        "_INVITATION_REFUSED": accounts_page,
        "_PASSKEY_REFUSED": accounts_page,
        "_PASSKEY_ADD_REFUSED": web_login,
        "_SOURCE_REFUSED": identity_sources,
        "REFUSED": audiences_page,
    }
    sets = {
        "TargetKind": account_model.TargetKind,
        "LimitedRoute": rate_limit.LimitedRoute,
        "Permission": authorization.Permission,
        "AccountRefusal": AccountRefusal,
        "NewInvitationRefusal": NewInvitationRefusal,
        "PasskeyRefusal": PasskeyRefusal,
        "PasskeyAddRefusal": PasskeyAddRefusal,
        "SourceRefusal": SourceRefusal,
        "AudienceRefusal": AudienceRefusal,
    }
    assert set(getattr(homes[table], table)) == set(get_args(sets[closed]))


#: The permission of each route with no target, in both route tables. A route
#: with no target checks the bare form of its family and verb, or the ``_any``
#: form where the family has no bare form.
INSTALL_PERMISSIONS = {
    ("DELETE", "/accounts/{owner_id}"): "accounts.delete",
    ("DELETE", "/accounts/invitations/{invitation_id}"): "invitations.delete",
    ("DELETE", "/accounts/{owner_id}/api-keys/{key_id}"): "api_keys.delete",
    ("DELETE", "/accounts/{owner_id}/link-codes/{link_code_id}"): "link_codes.delete",
    ("DELETE", "/identity-sources/{source_id}"): "identity_sources.change",
    ("DELETE", "/sessions"): "sessions.delete_any",
    ("DELETE", "/settings/secrets"): "settings.delete",
    ("DELETE", "/teams/{team_id}"): "teams.change",
    ("DELETE", "/teams/{team_id}/members/{owner_id}"): "teams.change",
    ("GET", "/"): "work.create",
    ("GET", "/accounts"): "accounts.read",
    ("GET", "/accounts/list"): "accounts.read",
    ("GET", "/accounts/{owner_id}"): "accounts.read",
    ("GET", "/accounts/{owner_id}/detail"): "accounts.read",
    ("GET", "/audit"): "audit.read",
    ("GET", "/audit/export.jsonl"): "audit.read",
    ("GET", "/audit/records"): "audit.read",
    ("GET", "/controls"): "controls.create",
    ("GET", "/example"): "work.create",
    ("GET", "/files"): "files.create",
    ("GET", "/framework-access"): "framework_restrictions.read",
    ("GET", "/frameworks"): "framework_restrictions.read",
    ("GET", "/frameworks/list"): "framework_restrictions.read",
    ("GET", "/identity-sources"): "identity_sources.read",
    ("GET", "/identity-sources/list"): "identity_sources.read",
    ("GET", "/sign-in"): "identity_sources.read",
    ("GET", "/sign-in/sessions"): "settings.read",
    ("GET", "/settings"): "settings.read",
    ("GET", "/teams"): "teams.read",
    ("GET", "/teams/list"): "teams.read",
    ("POST", "/accounts/invitations"): "invitations.create",
    ("POST", "/accounts/machines"): "accounts.create",
    ("POST", "/accounts/{owner_id}/api-keys"): "api_keys.create",
    ("POST", "/accounts/{owner_id}/link-codes"): "link_codes.create",
    ("POST", "/analyze"): "work.create",
    ("POST", "/workspace/readings"): "work.create",
    ("GET", "/workspace/readings/{reading_id}"): "work.create",
    ("POST", "/workspace/readings/{reading_id}/read"): "work.create",
    ("POST", "/workspace/readings/{reading_id}/read-again"): "work.create",
    ("PUT", "/workspace/readings/{reading_id}"): "work.create",
    ("POST", "/workspace/readings/{reading_id}/confirm"): "work.create",
    ("DELETE", "/workspace/readings/{reading_id}"): "work.create",
    ("POST", "/audit/check"): "audit.read",
    ("POST", "/frameworks"): "framework_restrictions.change",
    ("POST", "/frameworks/check"): "framework_restrictions.change",
    ("POST", "/identity-sources"): "identity_sources.change",
    ("POST", "/identity-sources/{source_id}/test-login"): "identity_sources.change",
    ("POST", "/sign-in/sessions"): "settings.change",
    ("POST", "/sign-in/sessions/check"): "settings.change",
    ("POST", "/settings"): "settings.change",
    ("POST", "/settings/check"): "settings.change",
    ("POST", "/settings/vendors/{vendor}/test"): "settings.change",
    ("POST", "/teams"): "teams.change",
    ("POST", "/workspace/controls"): "controls.create",
    ("POST", "/workspace/files"): "files.create",
    ("POST", "/workspace/files/images"): "files.create",
    ("PUT", "/accounts/{owner_id}/limits"): "accounts.limits.change",
    ("PUT", "/accounts/{owner_id}/role"): "accounts.role.change",
    ("PUT", "/accounts/{owner_id}/status"): "accounts.status.change",
    ("PUT", "/identity-sources/{source_id}"): "identity_sources.change",
    ("PUT", "/identity-sources/{source_id}/status"): "identity_sources.change",
    ("PUT", "/teams/{team_id}/members/{owner_id}"): "teams.change",
    ("PUT", "/teams/{team_id}/name"): "teams.change",
    ("POST", "/v1/jobs"): "work.create",
}


def test_each_route_with_no_target_checks_its_pinned_permission():
    """The check falls back to the ``_any`` form where a family has no bare
    form, with no error. The table shows each such permission, so a change
    to a family's forms shows here."""
    found = {
        key: permission
        for table in (login.ROUTES, api.ROUTES)
        for key, row in table.items()
        if row.family is not None and row.verb is not None and row.kind is None
        for permission in row.permissions
    }
    assert found == INSTALL_PERMISSIONS
