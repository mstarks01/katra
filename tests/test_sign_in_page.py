"""The Sign-in page: the "Logs people in" switch of an OIDC source, the
recent login of each write, and the session timeouts, which save through the
check and the confirmation of a Settings save.

The source tests use the ``web`` fixture of
:mod:`tests.test_identity_sources`, and the timeout tests the settings app of
:class:`~tests.test_settings_save.App`.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select, update

from katra.account_model import SESSION_IDLE_VAR, SESSION_LIFETIME_VAR
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import identity_sources as identity_sources_table
from tests import test_identity_sources
from tests.oidc_provider import CLIENT_ID, CLIENT_SECRET
from tests.test_identity_sources import add_source, oidc_rows, source_body
from tests.test_login import rows, write
from tests.test_settings_save import App, age_the_sessions
from tests.test_webapp import SAME_ORIGIN, tiers  # noqa: F401
from tests.test_webapp_settings import page_data
from webapp.admin_pages import ADMIN_MENU
from webapp.settings_page import PARTS, SECTIONS, SETTINGS
from webapp.sign_in_page import SESSION_KEYS

provider = test_identity_sources.provider
settings_dir = test_identity_sources.settings_dir
web = test_identity_sources.web

#: The body of a new source that only checks ``/v1`` tokens.
TOKEN_ONLY = {
    "logs_people_in": False,
    "client_id": None,
    "client_secret": None,
    "api_audience": "katra-api",
}


class TestTheSwitch:
    """The server reads ``logs_people_in``, never an empty client ID, and
    checks each combination whatever the page sends."""

    def test_off_makes_a_source_that_only_checks_tokens(self, web):
        client, store = web
        made = add_source(client, **TOKEN_ONLY)
        assert made.status_code == 201, made.text
        [row] = oidc_rows(store)
        assert (row.client_id, row.client_secret, row.api_audience) == (
            None,
            None,
            "katra-api",
        )

    @pytest.mark.parametrize(
        "login_field",
        [
            {"client_secret": CLIENT_SECRET},
            {"client_id": CLIENT_ID},
            {"admits": "open"},
            {"group_claim": "groups", "group_roles": {"admins": "administrator"}},
            {"mfa_rule": {"claim": "amr", "values": ["mfa"]}},
        ],
        ids=["secret", "client id", "open", "group mapping", "mfa rule"],
    )
    def test_off_refuses_each_field_of_a_login(self, web, login_field):
        client, store = web
        refused = add_source(client, **(TOKEN_ONLY | login_field))
        assert refused.status_code == 400, refused.text
        assert "only checks /v1 tokens takes no" in refused.json()["message"]
        assert oidc_rows(store) == []

    def test_off_needs_an_api_audience(self, web):
        client, store = web
        refused = add_source(client, **(TOKEN_ONLY | {"api_audience": None}))
        assert refused.status_code == 400, refused.text
        assert "needs an API audience" in refused.json()["message"]
        assert oidc_rows(store) == []

    def test_on_needs_a_client_id(self, web):
        client, store = web
        refused = add_source(client, client_id=None, client_secret=None)
        assert refused.status_code == 400, refused.text
        assert "logs people in needs a client ID" in refused.json()["message"]
        assert oidc_rows(store) == []

    def test_a_body_with_no_switch_is_refused(self, web):
        """The server reads the use of a source only from ``logs_people_in``."""
        client, store = web
        body = source_body(**TOKEN_ONLY)
        del body["logs_people_in"]
        refused = client.post("/identity-sources", json=body, headers=SAME_ORIGIN)
        assert refused.status_code == 400, refused.text
        assert oidc_rows(store) == []

    def test_off_refuses_a_client_file(self, web):
        """A client file holds a client ID and a secret."""
        client, store = web
        refused = client.post(
            "/identity-sources",
            json={
                "name": "Google",
                "logs_people_in": False,
                "api_audience": "katra-api",
                "client_file": test_identity_sources.google_file(),
            },
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 400, refused.text
        assert oidc_rows(store) == []

    def test_an_edit_refuses_a_secret_on_a_source_that_goes_off(self, web):
        client, store = web
        source_id = add_source(client).json()["id"]
        refused = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(
                issuer=None, **(TOKEN_ONLY | {"client_secret": "another-secret"})
            ),
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 400, refused.text
        [row] = oidc_rows(store)
        assert row.client_id == CLIENT_ID

    def test_off_removes_the_stored_client_secret(self, web):
        """A source that only checks ``/v1`` tokens holds no client secret, so
        an edit that turns the switch off removes it."""
        client, store = web
        source_id = add_source(client).json()["id"]
        changed = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(issuer=None, **TOKEN_ONLY),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 200, changed.text
        [row] = oidc_rows(store)
        assert (row.client_id, row.client_secret, row.secret_changed_at) == (
            None,
            None,
            None,
        )
        [detail] = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "identity_source_changed"
            ),
        )
        assert json.loads(detail.detail)["client_secret"] == "removed"

    def test_off_after_a_reset_of_the_lost_secrets_clears_the_time(self, web):
        """A reset clears the secret and keeps the time of its change; a
        turn-off then clears the time too."""
        client, store = web
        source_id = add_source(client).json()["id"]
        write(store, update(identity_sources_table).values(client_secret=None))
        changed = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(issuer=None, **TOKEN_ONLY),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 200, changed.text
        [row] = oidc_rows(store)
        assert (row.client_id, row.secret_changed_at) == (None, None)

    @pytest.mark.parametrize(
        ("first", "edit", "word"),
        [
            ({}, {"client_secret": ""}, "kept"),
            ({}, {"client_secret": "another-secret"}, "replaced"),
            ({}, TOKEN_ONLY, "removed"),
            (TOKEN_ONLY, TOKEN_ONLY | {"name": "Renamed"}, "none"),
        ],
        ids=["kept", "replaced", "removed", "none"],
    )
    def test_the_audit_record_names_the_secret_change(self, web, first, edit, word):
        client, store = web
        source_id = add_source(client, **first).json()["id"]
        changed = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(issuer=None, **edit),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 200, changed.text
        [detail] = rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == "identity_source_changed"
            ),
        )
        assert json.loads(detail.detail)["client_secret"] == word

    def test_an_edit_refuses_a_login_source_with_no_client_id(self, web):
        client, store = web
        source_id = add_source(client, **TOKEN_ONLY).json()["id"]
        refused = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(
                issuer=None, client_id=None, client_secret="", api_audience="katra-api"
            ),
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 400, refused.text
        assert "logs people in needs a client ID" in refused.json()["message"]
        assert oidc_rows(store)[0].client_id is None


#: Each write of the Sign-in page, with the body that it would accept.
WRITES = [
    ("POST", "/identity-sources", source_body()),
    ("PUT", "/identity-sources/{source_id}", source_body(issuer=None)),
    ("PUT", "/identity-sources/{source_id}/status", {"enabled": True}),
    ("DELETE", "/identity-sources/{source_id}", None),
    ("POST", "/identity-sources/{source_id}/test-login", None),
    (
        "POST",
        "/sign-in/sessions/check",
        {"revision": 0, "changes": {"sessions.idle_minutes": "10"}},
    ),
    (
        "POST",
        "/sign-in/sessions",
        {"revision": 0, "changes": {"sessions.idle_minutes": "10"}},
    ),
]


@pytest.mark.parametrize(("method", "path", "body"), WRITES, ids=lambda x: str(x))
def test_each_write_needs_a_recent_login(web, method, path, body):
    """Each change of the page needs a login in the last 15 minutes
    (ADR 0139)."""
    client, store = web
    source_id = add_source(client).json()["id"]
    age_the_sessions(store)
    refused = client.request(
        method,
        path.replace("{source_id}", source_id),
        json=body,
        headers=SAME_ORIGIN,
    )
    assert refused.status_code == 401, refused.text
    assert refused.json()["reason"] == "reauth-required"
    assert len(oidc_rows(store)) == 1


def sessions(client) -> dict:
    answer = client.get("/sign-in/sessions")
    assert answer.status_code == 200, answer.text
    return answer.json()


def save(client, path="/sign-in/sessions", **body):
    body.setdefault("revision", sessions(client)["revision"])
    return client.post(path, json=body, headers=SAME_ORIGIN)


class TestTheSessionTimeouts:
    def test_the_keys_are_the_settings_of_the_sessions_part(self):
        assert set(SESSION_KEYS) == {
            key for key, setting in SETTINGS.items() if setting.part == "sessions"
        }

    def test_the_data_holds_each_timeout_with_its_range(self, tmp_path):
        app = App(tmp_path, **{SESSION_LIFETIME_VAR: "4"})
        data = sessions(app.client)
        idle, lifetime = data["timeouts"]
        assert (idle["key"], idle["min"], idle["max"], idle["unit"]) == (
            "sessions.idle_minutes",
            5,
            60,
            "minutes",
        )
        assert idle["source"] == "default"
        assert (lifetime["source"], lifetime["value"], lifetime["variable"]) == (
            "process",
            "4",
            SESSION_LIFETIME_VAR,
        )
        assert data["revision"] == app.stored().revision

    def test_the_check_writes_nothing_and_the_save_writes_the_row(self, tmp_path):
        app = App(tmp_path)
        before = app.stored()
        checked = save(
            app.client,
            "/sign-in/sessions/check",
            changes={"sessions.idle_minutes": "15"},
        )
        assert checked.status_code == 200, checked.text
        assert checked.json()["deletions"] == []
        assert app.stored() == before

        saved = save(app.client, changes={"sessions.idle_minutes": "15"})
        assert saved.status_code == 200, saved.text
        assert app.stored().values[SESSION_IDLE_VAR] == "15"
        assert app.changed()[-1] == {SESSION_IDLE_VAR: {"old": None, "new": "15"}}
        [idle, _] = saved.json()["sessions"]["timeouts"]
        assert (idle["value"], idle["source"]) == ("15", "page")

    def test_a_value_outside_its_range_is_refused_on_its_row(self, tmp_path):
        app = App(tmp_path)
        refused = save(app.client, changes={"sessions.lifetime_hours": "25"})
        assert refused.status_code == 422, refused.text
        [error] = refused.json()["errors"]
        assert error["key"] == "sessions.lifetime_hours"
        assert SESSION_LIFETIME_VAR not in app.stored().values

    def test_a_moved_revision_is_refused(self, tmp_path):
        app = App(tmp_path)
        stale = sessions(app.client)["revision"]
        assert save(app.client, changes={"sessions.idle_minutes": "15"}).is_success
        refused = save(
            app.client, revision=stale, changes={"sessions.idle_minutes": "20"}
        )
        assert refused.status_code == 409, refused.text
        assert app.stored().values[SESSION_IDLE_VAR] == "15"

    @pytest.mark.parametrize(
        "changes",
        [{"resilience.attempts": "2"}, {}],
        ids=["another setting", "no change"],
    )
    def test_a_save_takes_only_the_session_timeouts(self, tmp_path, changes):
        app = App(tmp_path)
        before = app.stored()
        refused = save(app.client, changes=changes)
        assert refused.status_code == 400, refused.text
        assert app.stored() == before

    def test_they_leave_the_settings_page_and_its_menu(self, tmp_path):
        """The Settings page draws no part of no section, and the menu takes
        its Deployment entries from the sections."""
        app = App(tmp_path)
        assert PARTS["sessions"].section is None
        assert "sessions" not in SECTIONS
        data = page_data(app.client.get("/settings"))
        assert "sessions" not in [section["id"] for section in data["sections"]]
        paths = [path for _, entries in ADMIN_MENU for _, path in entries]
        assert "/settings#sessions" not in paths
        assert "/sign-in" in paths

    def test_the_old_path_leads_to_the_page(self, tmp_path):
        app = App(tmp_path)
        moved = app.client.get("/identity-sources", follow_redirects=False)
        assert (moved.status_code, moved.headers["location"]) == (308, "/sign-in")
