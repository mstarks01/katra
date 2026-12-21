"""The session timeouts as Deployment Settings (ADRs 0139, 0152): their
ranges, the strictest value in place of a value outside its range, and the
banner of each administration page.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from katra.account_model import (
    SESSION_IDLE_VAR,
    SESSION_LIFETIME_VAR,
    secret_digest,
    session_timeouts,
)
from katra.brand import DEFAULT_NAME
from katra.sql_store import sessions as sessions_table
from tests.factories import memory_store
from tests.test_login import (  # noqa: F401
    CODE,
    SAME_ORIGIN,
    SECURE,
    set_up,
    started,
    write,
)
from tests.test_webapp import tiers  # noqa: F401
from webapp.admin_pages import admin_banners
from webapp.login import SESSION_COOKIE
from webapp.main import create_app
from webapp.workspace import Workspace

pytestmark = pytest.mark.no_login

#: The words of the banner of a timeout outside its range.
BANNER = "A session timeout is outside its range"


class TestTheValues:
    def test_the_defaults_are_one_hour_idle_and_eight_hours_in_all(self):
        timeouts = session_timeouts({})
        assert (timeouts.idle, timeouts.lifetime, timeouts.refused) == (
            timedelta(hours=1),
            timedelta(hours=8),
            (),
        )

    @pytest.mark.parametrize("value", ["", " "])
    def test_an_empty_value_takes_the_default(self, value):
        timeouts = session_timeouts(
            {SESSION_IDLE_VAR: value, SESSION_LIFETIME_VAR: value}
        )
        assert (timeouts.idle, timeouts.lifetime, timeouts.refused) == (
            timedelta(hours=1),
            timedelta(hours=8),
            (),
        )

    def test_a_value_in_its_range_applies(self):
        timeouts = session_timeouts({SESSION_IDLE_VAR: "5", SESSION_LIFETIME_VAR: "24"})
        assert (timeouts.idle, timeouts.lifetime) == (
            timedelta(minutes=5),
            timedelta(hours=24),
        )

    @pytest.mark.parametrize("value", ["4", "61", "ten", "-5", "1.5", "٥"])
    def test_an_idle_timeout_outside_its_range_takes_five_minutes(self, value):
        timeouts = session_timeouts({SESSION_IDLE_VAR: value})
        assert (timeouts.idle, timeouts.lifetime) == (
            timedelta(minutes=5),
            timedelta(hours=8),
        )
        assert timeouts.refused == (SESSION_IDLE_VAR,)

    @pytest.mark.parametrize("value", ["0", "25", "eight"])
    def test_a_lifetime_outside_its_range_takes_one_hour(self, value):
        timeouts = session_timeouts({SESSION_LIFETIME_VAR: value})
        assert timeouts.lifetime == timedelta(hours=1)
        assert timeouts.refused == (SESSION_LIFETIME_VAR,)


def age_session(client, store, column: str, age: timedelta) -> None:
    write(
        store,
        update(sessions_table)
        .where(
            sessions_table.c.id_sha256 == secret_digest(client.cookies[SESSION_COOKIE])
        )
        .values({column: datetime.now(UTC) - age}),
    )


class TestTheSessionReadsThem:
    def test_a_shorter_idle_timeout_ends_a_session(self, started):  # noqa: F811
        client, store = started(KATRA_SETUP_CODE=CODE, **{SESSION_IDLE_VAR: "10"})
        set_up(client)
        age_session(client, store, "last_used_at", timedelta(minutes=9))
        assert client.get("/workspace/runs").status_code == 200
        age_session(client, store, "last_used_at", timedelta(minutes=11))
        assert client.get("/workspace/runs").status_code == 401

    def test_a_shorter_lifetime_ends_a_session(self, started):  # noqa: F811
        client, store = started(KATRA_SETUP_CODE=CODE, **{SESSION_LIFETIME_VAR: "2"})
        set_up(client)
        age_session(client, store, "login_at", timedelta(hours=2, minutes=1))
        assert client.get("/workspace/runs").status_code == 401

    def test_a_saved_value_applies_at_the_next_request(self, started):  # noqa: F811
        client, store = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        saved = client.post(
            "/sign-in/sessions",
            json={
                "revision": 0,
                "changes": {"sessions.idle_minutes": "10"},
            },
            headers=SAME_ORIGIN,
        )
        assert saved.status_code == 200, saved.text
        age_session(client, store, "last_used_at", timedelta(minutes=11))
        assert client.get("/workspace/runs").status_code == 401


class TestAValueOutsideItsRange:
    def test_it_takes_the_strictest_value_logs_an_error_and_shows_a_banner(
        self,
        started,  # noqa: F811
        caplog,
    ):
        with caplog.at_level(logging.ERROR):
            client, store = started(KATRA_SETUP_CODE=CODE, **{SESSION_IDLE_VAR: "90"})
        assert SESSION_IDLE_VAR in caplog.text
        set_up(client)
        for path in ("/settings", "/accounts", "/accounts/someone"):
            page = client.get(path, headers={"Accept": "text/html"})
            assert BANNER in page.text, path
        age_session(client, store, "last_used_at", timedelta(minutes=6))
        assert client.get("/workspace/runs").status_code == 401

    def test_a_production_start_writes_the_error_line_once(self, caplog):
        """The start that builds the Deployment from the store reads the
        timeouts of the revision that it builds, once."""
        app = create_app(
            workspace=Workspace(store=memory_store()),
            env={**os.environ, "KATRA_SETUP_CODE": CODE, SESSION_IDLE_VAR: "90"},
        )
        with caplog.at_level(logging.ERROR), TestClient(app, base_url=SECURE):
            pass
        lines = [
            record
            for record in caplog.records
            if SESSION_IDLE_VAR in record.getMessage()
        ]
        assert len(lines) == 1, [record.getMessage() for record in lines]
        assert app.state.access.timeouts.refused == (SESSION_IDLE_VAR,)

    @pytest.mark.parametrize(
        ("env", "named", "not_named"),
        [
            ({SESSION_IDLE_VAR: "90"}, "5 minutes idle", "in all"),
            ({SESSION_LIFETIME_VAR: "25"}, "1 hour in all", "idle"),
        ],
    )
    def test_the_banner_names_only_the_refused_value_in_force(
        self,
        env,
        named,
        not_named,
    ):
        banner = admin_banners(
            session_timeouts(env),
            DEFAULT_NAME,
            engine="ready",
            audit_break=None,
            pending_sources=0,
        )
        assert named in banner
        assert not_named not in banner

    def test_the_break_banner_takes_only_a_number(self):
        from typing import Any, cast

        timeouts = session_timeouts({})
        banner = admin_banners(
            timeouts, DEFAULT_NAME, engine="ready", audit_break=7, pending_sources=0
        )
        assert "record 7:" in banner
        with pytest.raises(ValueError):
            admin_banners(
                timeouts,
                DEFAULT_NAME,
                engine="ready",
                audit_break=cast(Any, "<i>"),
                pending_sources=0,
            )

    def test_a_value_in_range_shows_no_banner(self, started):  # noqa: F811
        client, _ = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        assert BANNER not in client.get("/accounts").text

    def test_a_save_refuses_it(self, started):  # noqa: F811
        client, _ = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        refused = client.post(
            "/settings",
            json={"revision": 0, "changes": {"sessions.lifetime_hours": "25"}},
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 422
        [error] = refused.json()["errors"]
        assert error["key"] == "sessions.lifetime_hours"
        assert "1 to 24" in error["message"]
