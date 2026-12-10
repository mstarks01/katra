"""The start rules of ADR 0152: which settings stop the start, and what each
role gets while the cell is empty.
"""

from __future__ import annotations

import asyncio
import os

import pytest
from fastapi.testclient import TestClient

from katra.errors import ConfigError
from katra.frameworks import PACKAGES
from katra.network import BIND_VAR, PUBLIC_ORIGIN_VAR, NetworkConfigError
from katra.secret_key import SecretKeyError
from katra.store_settings import StoreConfigError
from katra.vendors import VENDOR_NAMES
from tests.factories import in_thread, memory_store, seed_login
from tests.test_jobs import HangingRunner
from tests.test_login import CODE, SAME_ORIGIN, log_in, set_up
from tests.test_webapp import LOOPBACK, startup_for, tiers  # noqa: F401
from tests.test_webapp_cell import broken
from tests.test_webapp_questions import app_for, start
from webapp.login import SESSION_COOKIE
from webapp.main import create_app
from webapp.workspace import Workspace

#: The words of the plain page and of each refusal of a work route.
NOT_READY = "Katra is not ready"
#: What a work route says to a member while the cell is empty.
NOT_READY_WORDS = "Katra is not ready. Ask an administrator."


@pytest.fixture
def empty(tiers):  # noqa: F811
    """A client of an app whose cell is empty."""
    app = create_app(broken(tiers), Workspace(store=memory_store()))
    with TestClient(app, base_url=LOOPBACK) as client:
        yield client


def html(client, path):
    return client.get(path, headers={"Accept": "text/html"})


#: Each work route, which answers "not ready" while the cell is empty.
WORK_ROUTES = [
    ("GET", "/workspace/runs"),
    ("GET", "/workspace/files"),
    ("GET", "/workspace/controls"),
    ("POST", "/analyze"),
    ("POST", "/workspace/files"),
]


@pytest.mark.member
class TestAMember:
    @pytest.mark.parametrize("path", ["/", "/files", "/controls"])
    def test_gets_the_plain_page_with_log_out(self, empty, path):
        page = html(empty, path)
        assert page.status_code == 503
        assert NOT_READY in page.text
        assert "Ask an administrator" in page.text
        assert 'id="logout"' in page.text
        assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]

    @pytest.mark.parametrize("path", ["/frameworks", "/accounts"])
    def test_an_administration_page_is_forbidden(self, empty, path):
        """A member holds no permission of an administration page."""
        assert html(empty, path).status_code == 403

    def test_the_plain_page_names_no_vendor_no_variable_and_no_error(self, empty):
        text = html(empty, "/").text.lower()
        assert "katra_" not in text
        assert "no model" not in text
        for vendor in VENDOR_NAMES:
            assert vendor not in text, vendor

    @pytest.mark.parametrize(("method", "path"), WORK_ROUTES)
    def test_each_work_route_answers_not_ready(self, empty, method, path):
        answer = empty.request(method, path, json={}, headers=SAME_ORIGIN)
        assert answer.status_code == 503
        assert answer.json()["reason"] == "not-ready"
        assert "no model" not in answer.text

    def test_logout_works(self, empty):
        assert empty.post("/logout", headers=SAME_ORIGIN).status_code == 200

    @pytest.mark.parametrize(
        ("method", "path"), [("GET", "/workspace/runs"), ("POST", "/analyze")]
    )
    def test_a_cell_that_empties_after_the_check_answers_not_ready(
        self,
        tiers,  # noqa: F811
        method,
        path,
    ):
        """The cell empties between the ``ready`` check and the route's read
        of the cell: the route gives the same answer as ``ready``."""
        app = create_app(broken(tiers), Workspace(store=memory_store()))
        app.state.cell.empty = lambda: False
        with TestClient(app, base_url=LOOPBACK) as client:
            answer = client.request(method, path, json={}, headers=SAME_ORIGIN)
        assert answer.status_code == 503
        assert answer.json() == {"message": NOT_READY_WORDS, "reason": "not-ready"}


class TestAnAdministrator:
    @pytest.mark.parametrize(
        "path", ["/settings", "/accounts", "/audit", "/teams", "/frameworks"]
    )
    def test_gets_the_pages_that_read_only_the_store(self, empty, path):
        assert html(empty, path).status_code == 200

    @pytest.mark.parametrize(
        "path", ["/accounts", "/accounts/someone", "/audit", "/teams", "/frameworks"]
    )
    def test_an_administration_page_has_the_banner_to_the_settings_page(
        self, empty, path
    ):
        page = html(empty, path).text
        assert "The Deployment does not load" in page
        assert 'href="/settings"' in page

    def test_the_teams_list_reads_the_store(self, empty):
        assert empty.get("/teams/list").status_code == 200

    def test_the_frameworks_page_reads_the_settings_rows_and_the_store(self, empty):
        """The Frameworks page reads the carried frameworks from the settings
        rows, so an administrator can repair them while the Deployment does
        not load (ADR 0171)."""
        listed = empty.get("/frameworks/list")
        assert listed.status_code == 200, listed.text
        assert [entry["name"] for entry in listed.json()["frameworks"]] == list(
            PACKAGES
        )
        body = {"revision": listed.json()["revision"]}
        saved = empty.post(
            "/frameworks",
            json=body | {"restrictions": {name: None for name in PACKAGES}},
            headers=SAME_ORIGIN,
        )
        checked = empty.post(
            "/frameworks/check",
            json=body | {"carried": list(PACKAGES)},
            headers=SAME_ORIGIN,
        )
        assert saved.status_code == 200, saved.text
        # The check of the carried frameworks builds the Deployment, and
        # answers with the refusal of the build, never "not ready".
        assert checked.status_code in (200, 422), checked.text
        assert "not-ready" not in checked.text

    def test_the_form_page_gives_the_diagnostic(self, empty):
        page = html(empty, "/")
        assert page.status_code == 503
        assert "no model" in page.text

    @pytest.mark.parametrize(("method", "path"), WORK_ROUTES)
    def test_each_work_route_answers_not_ready(self, empty, method, path):
        answer = empty.request(method, path, json={}, headers=SAME_ORIGIN)
        assert answer.status_code == 503
        assert answer.json()["reason"] == "not-ready"

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/audit/records"),
            ("GET", "/audit/export.jsonl"),
            ("POST", "/audit/check"),
        ],
    )
    def test_the_audit_routes_read_only_the_store(self, empty, method, path):
        """The Audit page is an administration page, so its family is not one
        that needs the Deployment (ADR 0152)."""
        answer = empty.request(method, path, headers=SAME_ORIGIN)
        assert answer.status_code == 200, answer.text


class TestTheStopOfARunningJob:
    """The stop of a running job stays open while the cell is empty, because
    the job spends paid model calls until it ends (the maintainer's ruling
    on #2437)."""

    def started(self, tiers):  # noqa: F811
        """A client, its app and a running job, with the cell then empty."""
        workspace = Workspace(store=memory_store())
        app = app_for(tiers, HangingRunner(), workspace=workspace)
        client = TestClient(app, base_url=LOOPBACK)
        return client, app, workspace

    def empty_the_cell(self, app, workspace, tiers):  # noqa: F811
        cell = app.state.cell
        store = workspace.store
        cell.swap(
            broken(tiers), cell.env, store, store.audiences, (cell.revision or 0) + 1
        )
        assert cell.empty()

    def test_the_owner_stops_it(self, tiers):  # noqa: F811
        client, app, workspace = self.started(tiers)
        with client:
            run = start(client, questions=False)
            self.empty_the_cell(app, workspace, tiers)
            stopped = client.post(f"/workspace/runs/{run}/stop", headers=SAME_ORIGIN)
            assert stopped.status_code == 204, stopped.text
            assert asyncio.run(workspace.store.get(run)).status == "stopped"

    def test_a_member_of_another_account_gets_no_such_run(self, tiers):  # noqa: F811
        client, app, workspace = self.started(tiers)
        with client:
            run = start(client, questions=False)
            self.empty_the_cell(app, workspace, tiers)
            own = client.cookies[SESSION_COOKIE]
            other = in_thread(
                seed_login(
                    app.state.access.tables.accounts, "someone-else", role="member"
                )
            )
            client.cookies.set(SESSION_COOKIE, other)
            refused = client.post(f"/workspace/runs/{run}/stop", headers=SAME_ORIGIN)
            assert refused.status_code == 404
            assert refused.json() == {
                "message": "This analysis is no longer available."
            }
            client.cookies.set(SESSION_COOKIE, own)
            # The runner task sets "running" on its own schedule, so the
            # refused stop leaves the job either "queued" or "running".
            status = asyncio.run(workspace.store.get(run)).status
            assert status in ("queued", "running")

    @pytest.mark.parametrize(("method", "tail"), [("DELETE", ""), ("GET", "/events/")])
    def test_the_delete_and_the_event_stream_stay_refused(
        self,
        tiers,  # noqa: F811
        method,
        tail,
    ):
        client, app, workspace = self.started(tiers)
        with client:
            run = start(client, questions=False)
            self.empty_the_cell(app, workspace, tiers)
            path = f"/events/{run}" if tail else f"/workspace/runs/{run}"
            answer = client.request(method, path, headers=SAME_ORIGIN)
            assert answer.status_code == 503
            assert answer.json()["reason"] == "not-ready"


@pytest.mark.no_login
class TestTheStart:
    """Only the store, the network, the secret key file, the Setup Code and
    ``KATRA_RECOVERY`` stop the start (ADR 0152; ``KATRA_RECOVERY`` is the
    fifth)."""

    def start(self, tiers, **env):  # noqa: F811
        return create_app(startup_for(tiers), env={**os.environ, **env})

    @pytest.mark.parametrize(
        ("env", "error"),
        [
            ({"KATRA_JOB_STORE": "postgres"}, StoreConfigError),
            ({"KATRA_SECRET_KEY_FILE": "/nonexistent/secret.key"}, SecretKeyError),
            (
                {PUBLIC_ORIGIN_VAR: "https://katra.example.com", BIND_VAR: "::"},
                NetworkConfigError,
            ),
            ({"KATRA_SETUP_CODE": "short"}, ValueError),
            ({"KATRA_RECOVERY": "soon"}, ValueError),
        ],
    )
    def test_each_of_the_five_stops_it(self, tiers, env, error):  # noqa: F811
        with pytest.raises(error):
            self.start(tiers, **env)

    def test_a_bad_other_setting_empties_the_cell_and_an_administrator_logs_in(
        self,
    ):
        app = create_app(
            workspace=Workspace(store=memory_store()),
            env={**os.environ, "KATRA_SETUP_CODE": CODE, "KATRA_TIMEOUT_MS": "soon"},
        )
        with TestClient(app, base_url="https://localhost") as client:
            device = set_up(client)
            client.cookies.clear()
            assert log_in(client, device).status_code == 200
            assert html(client, "/settings").status_code == 200
            assert app.state.cell.current is None
            assert isinstance(app.state.cell.error(), ConfigError)
