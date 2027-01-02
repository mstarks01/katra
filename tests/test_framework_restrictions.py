"""Framework Restrictions and Teams, through the routes of the web app and of
``/v1`` (ADR 0148).

The ``web`` fixture logs the client in as the seeded administrator
``operator``. A test that acts as a member changes the session cookie
(:func:`~tests.test_administration.act_as`), and :func:`as_administrator`
changes it back.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from katra.account_model import (
    LAST_USE_INTERVAL,
    MAX_TEAM_MEMBERS,
    MAX_TEAMS,
    Actor,
    Audience,
    FrameworkAccess,
    LoginClaims,
    NewPasskey,
    OidcLogin,
    Role,
    SessionTimeouts,
    SourceSettings,
    secret_digest,
)
from katra.authorization import PERMISSIONS, Permission, runnable_frameworks
from katra.frameworks import PACKAGES
from katra.job_answers import JobAnswers
from katra.jobs import NEVER_STARTED_MESSAGE, JobRecord, Surface
from katra.sources import Source
from katra.sql_store import SqlJobStore
from katra.sql_store import accounts as accounts_table
from katra.sql_store import api_keys as api_keys_table
from katra.sql_store import audit_records as audit_records_table
from tests.factories import (
    SEEDING_BUDGET,
    WEB_OWNER,
    admit,
    in_thread,
    memory_store,
    sample_selection,
    seed_account,
    seed_login,
    seed_members,
    seed_teams,
    wait_until_ended,
)
from tests.oidc_provider import ENDPOINTS, ISSUER
from tests.test_administration import act_as
from tests.test_api import auth, make_client, one_framework, submission
from tests.test_job_store import new_record
from tests.test_login import rows, write
from tests.test_machine_accounts import SAME_ORIGIN, SECURE, events, make_machine
from tests.test_report_page import payloads_of
from tests.test_webapp import (  # noqa: F401
    CARRIED,
    COMPLETE_OPTIONS,
    posted,
    startup_for,
    tiers,
)
from tests.test_webapp_controls_page import body as control_body
from tests.test_webapp_questions import PausingRunner, shown_list
from webapp.login import ROUTES, SESSION_COOKIE
from webapp.main import create_app
from webapp.workspace import Workspace

#: The framework that the tests restrict, and the one that stays open.
RESTRICTED = CARRIED[-1]
OPEN = CARRIED[0]
#: A name that no package has.
UNKNOWN = "no-such-framework"
MEMBER = "priya"
#: The administrator who makes each Invitation and Link Code.
MAKER = Actor(owner_id="ada")
#: The first login of a person through an OIDC source.
OIDC_LOGIN = OidcLogin(
    sub="oidc-person",
    sid="provider-sid",
    amr=(),
    acr=None,
    name="Oidc Person",
    email=None,
    auth_time=None,
)


def app_over(tiers, store, carried=CARRIED):  # noqa: F811
    startup = replace(
        startup_for(tiers, PausingRunner(catalog=False)), carried_frameworks=carried
    )
    return create_app(startup, Workspace(store=store))


@pytest.fixture
def web(tiers):  # noqa: F811
    """The web app over a new store, whose stub runner pauses a job that
    asks, logged in as an administrator, and the store."""
    store = memory_store()
    with TestClient(app_over(tiers, store), base_url=SECURE) as client:
        yield client, store


def as_administrator(client) -> None:
    client.cookies.set(SESSION_COOKIE, client.administrator)


def as_member(client, store, owner_id: str = MEMBER) -> None:
    """Act as the member ``owner_id`` from now on; keep the administrator's
    cookie for :func:`as_administrator`."""
    client.administrator = getattr(
        client, "administrator", client.cookies[SESSION_COOKIE]
    )
    act_as(client, store, owner_id)


def save_access(client, access: dict):
    """A save of the Frameworks page that changes only restrictions."""
    revision = client.get("/frameworks/list").json()["revision"]
    return client.post(
        "/frameworks",
        json={"revision": revision, "restrictions": access},
        headers=SAME_ORIGIN,
    )


def restrict(client, name=RESTRICTED, teams=(), accounts=()):
    answer = save_access(
        client, {name: {"teams": list(teams), "accounts": list(accounts)}}
    )
    assert answer.status_code == 200, answer.text
    return answer.json()["frameworks"]


def sections(client) -> list[dict]:
    """The entry of each framework of the Frameworks page."""
    return client.get("/frameworks/list").json()["frameworks"]


def make_team(client, name: str = "Payments") -> str:
    made = client.post("/teams", json={"name": name}, headers=SAME_ORIGIN)
    assert made.status_code == 201, made.text
    return made.json()["id"]


def add_member(client, team_id: str, owner_id: str) -> None:
    added = client.put(f"/teams/{team_id}/members/{owner_id}", headers=SAME_ORIGIN)
    assert added.status_code == 200, added.text


def analyze(client, frameworks, questions: bool = False):
    return client.post(
        "/analyze",
        json=posted("A web app talks to a database.", frameworks)
        | {"questions": questions},
        headers=SAME_ORIGIN,
    )


def picked(client) -> list[str]:
    """The frameworks of the picker of the form page, in order."""
    return re.findall(r'name="framework" value="([^"]+)"', client.get("/").text)


def details(store, event: str) -> list[dict]:
    return [
        json.loads(row.detail)
        for row in rows(
            store,
            select(audit_records_table.c.detail).where(
                audit_records_table.c.event == event
            ),
        )
    ]


class TestTheFourPermissions:
    NAMES: tuple[Permission, ...] = (
        "framework_restrictions.read",
        "framework_restrictions.change",
        "teams.read",
        "teams.change",
    )

    @pytest.mark.parametrize("permission", NAMES)
    def test_only_an_administrator_holds_it(self, permission):
        assert PERMISSIONS[permission].roles == frozenset({"administrator"})

    def test_each_route_of_the_two_pages_has_the_install_scope(self):
        found = {
            permission
            for row in ROUTES.values()
            if row.family in ("framework_restrictions", "teams")
            for permission in row.permissions
            if row.kind is None
        }
        assert found == set(self.NAMES)
        assert all(
            row.kind is None
            for row in ROUTES.values()
            if row.family in ("framework_restrictions", "teams")
        )

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/teams/list"),
            ("POST", "/teams"),
            ("GET", "/frameworks/list"),
            ("POST", "/frameworks/check"),
            ("POST", "/frameworks"),
        ],
    )
    def test_a_member_is_refused(self, web, method, path):
        client, store = web
        as_member(client, store)
        refused = client.request(method, path, json={"name": "x"}, headers=SAME_ORIGIN)
        assert refused.status_code == 403, refused.text


class TestARestriction:
    def test_it_writes_an_audit_record_and_shows_in_its_section(self, web):
        client, store = web
        restrict(client)
        assert [
            (entry["name"], entry["display_name"], entry["restriction"])
            for entry in sections(client)
            if not entry["view"]
        ] == [
            (
                name,
                package.display_name,
                {"teams": [], "accounts": []} if name == RESTRICTED else None,
            )
            for name, package in PACKAGES.items()
        ]
        assert details(store, "restriction_changed") == [
            {
                "framework": RESTRICTED,
                "before": None,
                "after": {"teams": [], "accounts": []},
            }
        ]

    def test_the_same_audience_again_changes_nothing(self, web):
        client, store = web
        restrict(client)
        restrict(client)
        assert events(store).count("restriction_changed") == 1

    def test_an_empty_audience_leaves_it_to_administrators(self, web):
        client, store = web
        as_member(client, store)
        as_administrator(client)
        restrict(client, accounts=[MEMBER])
        restrict(client)
        as_member(client, store)
        assert picked(client) == [OPEN]
        as_administrator(client)
        assert picked(client) == list(CARRIED)

    def test_an_account_delete_leaves_it_restricted(self, web):
        """The delete removes the account's audience entry, by the foreign
        key, and leaves the restriction in place (ADR 0148)."""
        client, store = web
        as_member(client, store)
        as_member(client, store, "dana")
        as_administrator(client)
        restrict(client, accounts=[MEMBER])
        write(store, delete(accounts_table).where(accounts_table.c.owner_id == MEMBER))
        assert asyncio.run(store.audiences.restrictions()) == {
            RESTRICTED: Audience(teams=frozenset(), accounts=frozenset())
        }
        as_member(client, store, "dana")
        assert picked(client) == [OPEN]

    def test_only_remove_the_restriction_opens_it_again(self, web):
        client, store = web
        restrict(client)
        removed = save_access(client, {RESTRICTED: None})
        assert removed.status_code == 200, removed.text
        as_member(client, store)
        assert picked(client) == list(CARRIED)
        assert details(store, "restriction_removed") == [
            {"framework": RESTRICTED, "before": {"teams": [], "accounts": []}}
        ]

    def test_a_removal_of_no_restriction_writes_nothing(self, web):
        client, store = web
        answer = save_access(client, {RESTRICTED: None})
        assert answer.status_code == 200, answer.text
        assert "restriction_removed" not in events(store)

    def test_a_name_that_the_registry_does_not_hold_is_a_400(self, web):
        client, store = web
        answer = save_access(client, {UNKNOWN: {"teams": [], "accounts": []}})
        assert answer.status_code == 400
        assert asyncio.run(store.audiences.restrictions()) == {}

    @pytest.mark.parametrize(
        ("body", "status"),
        [
            ({"teams": ["no-team"], "accounts": []}, 422),
            ({"teams": [], "accounts": ["no-account"]}, 422),
            ({"teams": []}, 400),
            ({"teams": "x", "accounts": []}, 400),
        ],
    )
    def test_an_audience_that_names_nothing_is_refused(self, web, body, status):
        client, store = web
        answer = save_access(client, {RESTRICTED: body})
        assert answer.status_code == status, answer.text
        assert asyncio.run(store.audiences.restrictions()) == {}


class TestTheSubmissionCheck:
    def test_a_restricted_and_an_unknown_framework_get_one_422(self, web):
        client, store = web
        restrict(client)
        as_member(client, store)
        restricted = analyze(client, [RESTRICTED])
        unknown = client.post(
            "/analyze",
            json=posted("A web app.", [OPEN])
            | {"frameworks": [{"name": UNKNOWN, "options": {}}]},
            headers=SAME_ORIGIN,
        )
        assert (restricted.status_code, unknown.status_code) == (422, 422)
        said = restricted.json()["message"].replace(RESTRICTED, "X")
        assert said == unknown.json()["message"].replace(UNKNOWN, "X")
        assert said.endswith(f"it carries {OPEN}.") or f"it carries {OPEN}" in said

    def test_with_none_open_the_refusal_lists_no_framework(self, web):
        client, store = web
        for name in CARRIED:
            restrict(client, name)
        as_member(client, store)
        refused = analyze(client, [OPEN])
        assert refused.status_code == 422, refused.text
        assert refused.json()["message"] == (
            f"this install does not carry {OPEN};"
            " it carries no framework that you can run"
        )

    def test_an_administrator_runs_each_carried_framework(self, web):
        client, _ = web
        restrict(client)
        assert analyze(client, CARRIED).status_code == 200

    def test_an_account_in_the_audience_runs_it(self, web):
        client, store = web
        as_member(client, store)
        as_administrator(client)
        restrict(client, accounts=[MEMBER])
        as_member(client, store)
        assert analyze(client, [RESTRICTED]).status_code == 200

    def test_a_team_in_the_audience_admits_its_members(self, web):
        client, store = web
        as_member(client, store)
        as_administrator(client)
        team = make_team(client)
        add_member(client, team, MEMBER)
        restrict(client, teams=[team])
        as_member(client, store)
        assert picked(client) == list(CARRIED)
        assert analyze(client, [RESTRICTED]).status_code == 200
        as_member(client, store, "dana")
        assert picked(client) == [OPEN]


class _StoredRole:
    """A store that holds one account of ``role``, outside the audience of
    the one restriction, which closes :data:`RESTRICTED`."""

    def __init__(self, role: Role) -> None:
        self.role = role

    async def framework_access(self, owner_id: str) -> FrameworkAccess:
        closed = Audience(teams=frozenset(), accounts=frozenset())
        return FrameworkAccess(
            role=self.role, teams=frozenset(), restrictions={RESTRICTED: closed}
        )


class TestTheRoleThatDecides:
    """The stored role and the caller's role both decide (ADRs 0139, 0148)."""

    @pytest.mark.parametrize(
        ("stored", "caller", "runs_it"),
        [
            # A session that acts as a member gets a member's restrictions.
            ("administrator", "member", False),
            ("administrator", "administrator", True),
            # An administrator who continues a member's job: the Owner decides.
            ("member", "administrator", False),
            ("member", "member", False),
        ],
    )
    def test_each_pair(self, stored: Role, caller: Role, runs_it: bool):
        runnable = asyncio.run(
            runnable_frameworks(
                _StoredRole(stored), "someone", CARRIED, caller_role=caller
            )
        )
        assert (RESTRICTED in runnable) is runs_it
        assert OPEN in runnable


class TestThePicker:
    def test_a_member_sees_only_what_the_member_can_run(self, web):
        client, store = web
        restrict(client)
        as_member(client, store)
        page = client.get("/").text
        assert picked(client) == [OPEN]
        assert 'id="no-framework"' not in page
        assert '<button type="submit" id="go" class="primary">' in page

    def test_with_none_open_the_page_says_so_and_offers_no_submit(self, web):
        client, store = web
        for name in CARRIED:
            restrict(client, name)
        as_member(client, store)
        page = client.get("/").text
        assert picked(client) == []
        assert 'id="no-framework"' in page
        # A hidden submit still submits by Enter; a disabled one does not.
        assert (
            '<div class="entry-actions">'
            '<button type="submit" id="go" class="primary" disabled>'
            in page.split('id="no-framework"')[1]
        )


class TestARunFromAPausedJob:
    def paused(self, web) -> tuple:
        """A paused job of the member, whose framework then gets restricted."""
        client, store = web
        as_member(client, store)
        started = analyze(client, CARRIED, questions=True)
        assert started.status_code == 200, started.text
        run = started.json()["run"]
        client.get(f"/events/{run}")
        as_administrator(client)
        restrict(client)
        as_member(client, store)
        return client, run

    def test_an_answer_that_starts_a_run_is_refused(self, web):
        client, run = self.paused(web)
        refused = client.post(
            f"/answer/{run}", json={"revision": 0}, headers=SAME_ORIGIN
        )
        assert refused.status_code == 422, refused.text
        message = refused.json()["message"]
        assert f"does not carry {RESTRICTED}" in message
        assert f"it carries {OPEN}" in message

    def test_an_amendment_is_refused(self, web):
        client, run = self.paused(web)
        refused = client.post(
            f"/amend/{run}", json={"text": "a CDN", "revision": 0}, headers=SAME_ORIGIN
        )
        assert refused.status_code == 422, refused.text

    def test_a_save_still_works(self, web):
        client, run = self.paused(web)
        key = shown_list(client, run)["early_questions"][0]["key"]
        saved = client.post(
            f"/answer/{run}",
            json={
                "links": [],
                "facts": [{"key": key, "value": "unknown"}],
                "save": True,
                "revision": 0,
            },
            headers=SAME_ORIGIN,
        )
        assert saved.status_code == 200, saved.text

    def test_the_owner_still_reads_it(self, web):
        client, run = self.paused(web)
        assert client.get(f"/workspace/runs/{run}").status_code == 200


def waiting(store, owner_id: str, surface: Surface) -> JobRecord:
    """A job of ``owner_id`` that waits in the queue of the app ``surface``
    for a place, with the framework ``OPEN``."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id=owner_id,
        sources=[Source.description("a web app storing orders")],
        frameworks=sample_selection([OPEN]),
    )
    record.surface = surface

    async def seed() -> None:
        await seed_account(store, owner_id)
        admission = await store.reserve(
            record, ceiling=10, budget=SEEDING_BUDGET, places=0
        )
        assert admission.waits, admission

    in_thread(seed())
    return record


def viewed(client, run: str) -> list[str]:
    """The frameworks whose views the report page of ``run`` shows."""
    page = client.get(f"/report/{run}")
    assert page.status_code == 200, page.text
    views = json.loads(payloads_of(page.text)["framework_views"])
    return [view["framework"] for view in views]


class TestTheViewsOfAReport:
    def finished(self, client) -> str:
        """A finished job of the caller that selected ``OPEN`` alone."""
        run = analyze(client, [OPEN]).json()["run"]
        assert '"status":"completed"' in client.get(f"/events/{run}").text
        return run

    def test_a_report_shows_no_view_of_a_framework_its_reader_cannot_run(self, web):
        client, store = web
        as_member(client, store)
        run = self.finished(client)
        before = viewed(client, run)
        as_administrator(client)
        restrict(client)
        as_member(client, store)
        assert before == [name for name in CARRIED if name != OPEN]
        assert viewed(client, run) == [name for name in before if name != RESTRICTED]

    def test_a_reader_with_no_right_to_the_job_gets_no_view(self, web):
        client, store = web
        as_member(client, store)
        run = self.finished(client)
        as_administrator(client)
        as_member(client, store, "mallory")
        refused = client.get(f"/report/{run}")
        assert refused.status_code == 404
        assert "framework_views" not in refused.text

    def test_a_withheld_report_gives_no_view(self, web, monkeypatch):
        client, store = web
        as_member(client, store)
        run = self.finished(client)
        monkeypatch.setattr(JobAnswers, "withheld", lambda self, record: object())
        refused = client.get(f"/report/{run}")
        assert refused.status_code == 404
        assert "framework_views" not in refused.text


def restrict_to(store, owner_id: str) -> None:
    """Restrict ``OPEN`` to the account ``owner_id``."""
    audience = Audience(teams=frozenset(), accounts=frozenset({owner_id}))
    asyncio.run(store.audiences.change_restrictions({OPEN: audience}, Actor()))


class TestAQueuedJob:
    """The check runs when a run starts (ADR 0148): a claim of a free place
    starts a queued job (ADR 0153). A job whose Owner can no longer run its
    framework never starts, and it gives its place to the next job."""

    def test_a_job_whose_framework_is_restricted_never_starts(self, tiers):  # noqa: F811
        store = memory_store()
        refused = waiting(store, MEMBER, "web")
        allowed = waiting(store, "bob", "web")
        restrict_to(store, "bob")
        startup = startup_for(tiers)
        assert startup.settings is not None
        startup = replace(
            startup,
            carried_frameworks=CARRIED,
            settings=replace(startup.settings, places=1),
        )
        with TestClient(create_app(startup, Workspace(store=store)), base_url=SECURE):
            assert wait_until_ended(store, allowed.id).status == "completed"
        stored = asyncio.run(store.get(refused.id))
        assert (stored.status, stored.error, stored.measured_tokens) == (
            "failed",
            NEVER_STARTED_MESSAGE,
            0,
        )

    def test_a_v1_job_whose_framework_is_restricted_never_starts(self):
        store = memory_store("alice", "bob")
        refused = waiting(store, "alice", "v1")
        allowed = waiting(store, "bob", "v1")
        restrict_to(store, "bob")
        client, _ = make_client(store=store, frameworks=CARRIED, install_running_jobs=1)
        with client:
            assert wait_until_ended(store, allowed.id).status == "completed"
        stored = asyncio.run(store.get(refused.id))
        assert (stored.status, stored.error, stored.measured_tokens) == (
            "failed",
            NEVER_STARTED_MESSAGE,
            0,
        )


def controls_page(client):
    page = client.get("/controls").text
    return json.loads(
        re.search(r'id="controls_page"[^>]*>(.*?)</script>', page, re.DOTALL)[1]
    )


def a_row(framework, unit):
    version = PACKAGES[framework].version if framework in PACKAGES else "1.0"
    return {"framework": framework, "unit": unit, "version": version}


#: A unit of each framework.
UNIT = {OPEN: PACKAGES[OPEN].units[0].id, RESTRICTED: PACKAGES[RESTRICTED].units[0].id}
OTHER_UNIT = PACKAGES[RESTRICTED].units[1].id


def add_control(client, *rows: dict):
    return client.post(
        "/workspace/controls", json=control_body(rows=list(rows)), headers=SAME_ORIGIN
    )


class TestTheControlsEditor:
    """ADR 0148: a new row names only a framework that the owner can run, and
    an old row of a framework that the owner lost stays editable."""

    def test_a_new_row_offers_only_what_the_owner_can_run(self, web):
        client, store = web
        restrict(client)
        as_member(client, store)
        data = controls_page(client)
        assert data["runnable"] == [OPEN]
        assert set(data["units"]) == {OPEN}

    def test_a_member_cannot_save_a_new_row_of_a_restricted_framework(self, web):
        client, store = web
        restrict(client)
        as_member(client, store)
        restricted = add_control(client, a_row(RESTRICTED, UNIT[RESTRICTED]))
        unknown = add_control(client, a_row(UNKNOWN, "V1"))
        assert (restricted.status_code, unknown.status_code) == (400, 400)
        assert restricted.json()["message"] == (
            f"this install does not carry {RESTRICTED}; it carries {OPEN}"
        )
        assert unknown.json()["message"] == (
            f"this install does not carry {UNKNOWN}; it carries {OPEN}"
        )
        assert add_control(client, a_row(OPEN, UNIT[OPEN])).status_code == 201

    def test_an_administrator_saves_a_row_of_a_restricted_framework(self, web):
        client, _ = web
        restrict(client)
        added = add_control(client, a_row(RESTRICTED, UNIT[RESTRICTED]))
        assert added.status_code == 201, added.text

    def test_an_old_row_stays_editable_and_keeps_its_labels(self, web):
        client, store = web
        as_member(client, store)
        added = add_control(client, a_row(RESTRICTED, UNIT[RESTRICTED]))
        assert added.status_code == 201, added.text
        held = added.json()
        as_administrator(client)
        restrict(client)
        as_member(client, store)
        data = controls_page(client)
        assert set(data["units"]) == {OPEN, RESTRICTED}
        assert [unit["id"] for unit in data["units"][RESTRICTED]["units"]] == [
            UNIT[RESTRICTED]
        ]
        edit = control_body(name="Renamed", rows=held["rows"]) | {
            "updated_at": held["updated_at"]
        }
        renamed = client.put(
            f"/workspace/controls/{held['id']}", json=edit, headers=SAME_ORIGIN
        )
        assert renamed.status_code == 200, renamed.text
        grown = edit | {
            "rows": [*held["rows"], a_row(RESTRICTED, OTHER_UNIT)],
            "updated_at": renamed.json()["updated_at"],
        }
        refused = client.put(
            f"/workspace/controls/{held['id']}", json=grown, headers=SAME_ORIGIN
        )
        assert refused.status_code == 400
        assert refused.json()["message"] == (
            f"this install does not carry {RESTRICTED}; it carries {OPEN}"
        )


class TestARestrictionThatOutlivesItsFramework:
    def test_it_loads_and_applies_again_when_the_framework_comes_back(
        self,
        tiers,  # noqa: F811
    ):
        store = memory_store()
        app = app_over(tiers, store)
        with TestClient(app, base_url=SECURE) as client:
            restrict(client)
        with TestClient(app_over(tiers, store, (OPEN,)), base_url=SECURE) as client:
            listed = [entry for entry in sections(client) if not entry["view"]]
            assert [entry["name"] for entry in listed] == list(PACKAGES)
            assert RESTRICTED in asyncio.run(store.audiences.restrictions())
        with TestClient(app_over(tiers, store), base_url=SECURE) as client:
            as_member(client, store)
            assert picked(client) == [OPEN]

    def test_a_name_that_no_package_spells_still_loads(self):
        store = memory_store()
        empty = Audience(teams=frozenset(), accounts=frozenset())
        asyncio.run(store.audiences.change_restrictions({UNKNOWN: empty}, Actor()))
        assert asyncio.run(store.audiences.restrictions()) == {UNKNOWN: empty}


class TestATeam:
    def test_an_administrator_makes_renames_and_fills_it(self, web):
        client, store = web
        machine = make_machine(client)
        as_member(client, store)
        as_administrator(client)
        team = make_team(client)
        renamed = client.put(
            f"/teams/{team}/name", json={"name": "Security"}, headers=SAME_ORIGIN
        )
        assert renamed.status_code == 200, renamed.text
        add_member(client, team, MEMBER)
        add_member(client, team, machine)
        [listed] = client.get("/teams/list").json()["teams"]
        assert (listed["name"], sorted(listed["members"])) == (
            "Security",
            sorted([MEMBER, machine]),
        )
        removed = client.delete(f"/teams/{team}/members/{MEMBER}", headers=SAME_ORIGIN)
        assert removed.status_code == 204
        for event in (
            "team_created",
            "team_renamed",
            "team_member_added",
            "team_member_removed",
        ):
            assert event in events(store), event

    def test_a_name_in_use_is_a_409(self, web):
        client, _ = web
        make_team(client)
        again = client.post("/teams", json={"name": "Payments"}, headers=SAME_ORIGIN)
        assert again.status_code == 409

    def test_the_last_team_under_the_limit_is_made_and_the_next_is_a_409(self, web):
        client, store = web
        asyncio.run(seed_teams(store, MAX_TEAMS - 1))
        make_team(client)
        refused = client.post("/teams", json={"name": "One more"}, headers=SAME_ORIGIN)
        assert refused.status_code == 409
        assert f"at most {MAX_TEAMS} Teams" in refused.json()["message"]
        assert len(client.get("/teams/list").json()["teams"]) == MAX_TEAMS

    def test_the_last_member_under_the_limit_is_added_and_the_next_is_a_409(self, web):
        client, store = web
        team = make_team(client)
        asyncio.run(seed_members(store, team, MAX_TEAM_MEMBERS - 1))
        add_member(client, team, WEB_OWNER)
        asyncio.run(seed_account(store, MEMBER))
        refused = client.put(f"/teams/{team}/members/{MEMBER}", headers=SAME_ORIGIN)
        assert refused.status_code == 409
        assert f"at most {MAX_TEAM_MEMBERS} accounts" in refused.json()["message"]
        [listed] = client.get("/teams/list").json()["teams"]
        assert len(listed["members"]) == MAX_TEAM_MEMBERS

    @pytest.mark.parametrize("name", ["", "a\nb", "x" * 201])
    def test_a_name_that_is_not_a_plain_line_is_a_400(self, web, name):
        client, _ = web
        refused = client.post("/teams", json={"name": name}, headers=SAME_ORIGIN)
        assert refused.status_code == 400

    def test_an_unknown_team_or_account_is_a_404(self, web):
        client, _ = web
        team = make_team(client)
        assert (
            client.put(f"/teams/{team}/members/nobody", headers=SAME_ORIGIN).status_code
            == 404
        )
        assert (
            client.put(
                "/teams/no-team/members/operator", headers=SAME_ORIGIN
            ).status_code
            == 404
        )

    def test_its_list_names_the_frameworks_whose_audience_names_it(self, web):
        client, _ = web
        team = make_team(client)
        restrict(client, teams=[team])
        [listed] = client.get("/teams/list").json()["teams"]
        assert listed["frameworks"] == [
            {"name": RESTRICTED, "display_name": PACKAGES[RESTRICTED].display_name}
        ]

    def test_a_delete_leaves_the_framework_restricted(self, web):
        client, store = web
        as_member(client, store)
        as_administrator(client)
        team = make_team(client)
        add_member(client, team, MEMBER)
        restrict(client, teams=[team])
        deleted = client.delete(f"/teams/{team}", headers=SAME_ORIGIN)
        assert deleted.status_code == 204, deleted.text
        [entry] = [entry for entry in sections(client) if entry["name"] == RESTRICTED]
        assert entry["restriction"] == {"teams": [], "accounts": []}
        [detail] = details(store, "team_deleted")
        assert detail["frameworks"] == [RESTRICTED]
        as_member(client, store)
        assert picked(client) == [OPEN]


class TestTwoChangesAtOnce:
    """Two administrators who change one audience or one Team at once take
    turns on the lock of the ``install`` row (ADR 0149). Only the
    ``postgres`` case runs the row lock: SQLite's write transaction holds
    the database's write lock instead."""

    @pytest.mark.parametrize(
        "database", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_each_change_lands_and_none_raises(self, tmp_path, database):
        from katra.store_backends import build_store
        from tests.sql_stores import postgres_env, sql_env

        env = {"sqlite": sql_env, "postgres": postgres_env}[database](tmp_path)
        store = build_store(env)
        audiences = store.audiences

        async def at_once():
            # Each step runs on this one loop, because an asyncpg pool keeps
            # its connections on the loop that opened them.
            try:
                await seed_login(store, MEMBER, role="member")
                team_id, _ = await audiences.make_team("Payments", Actor())
                each = [
                    Audience(teams=frozenset({team_id}), accounts=frozenset()),
                    Audience(teams=frozenset(), accounts=frozenset({MEMBER})),
                ]
                set_both = await asyncio.gather(
                    *(
                        audiences.change_restrictions({RESTRICTED: audience}, Actor())
                        for audience in each
                    )
                )
                add_both = await asyncio.gather(
                    *(audiences.add_member(team_id, MEMBER, Actor()) for _ in each)
                )
                return set_both, add_both, await audiences.teams()
            finally:
                await store.close()

        set_both, add_both, [team] = in_thread(at_once())
        assert [len(written) for written in set_both] == [1, 1]
        assert sorted(len(written) for written in add_both) == [0, 1]
        assert team.members == (MEMBER,)

    @pytest.mark.parametrize(
        "database", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_two_writes_at_once_cannot_pass_a_limit_together(self, tmp_path, database):
        from katra.store_backends import build_store
        from tests.sql_stores import postgres_env, sql_env

        env = {"sqlite": sql_env, "postgres": postgres_env}[database](tmp_path)
        store = build_store(env)
        audiences = store.audiences

        async def at_once():
            try:
                await seed_teams(store, MAX_TEAMS - 1)
                await seed_members(store, "seed-0", MAX_TEAM_MEMBERS - 1)
                for owner_id in (MEMBER, WEB_OWNER):
                    await seed_account(store, owner_id)
                made = await asyncio.gather(
                    *(audiences.make_team(name, Actor()) for name in ("A", "B"))
                )
                added = await asyncio.gather(
                    *(
                        audiences.add_member("seed-0", owner_id, Actor())
                        for owner_id in (MEMBER, WEB_OWNER)
                    )
                )
                return made, added, await audiences.teams()
            finally:
                await store.close()

        made, added, teams = in_thread(at_once())
        assert sum(result == "team-limit" for result in made) == 1
        assert sum(result == "member-limit" for result in added) == 1
        assert len(teams) == MAX_TEAMS
        [seeded] = [team for team in teams if team.id == "seed-0"]
        assert len(seeded.members) == MAX_TEAM_MEMBERS

    @pytest.mark.postgres
    def test_a_key_issue_and_a_member_add_of_one_machine_account_both_land(
        self, tmp_path
    ):
        """A member add locks the ``install`` row, then its insert takes a
        share lock on the account row. A key issue locks the same account
        row, so it must take the ``install`` row first, or the two wait on
        each other."""
        from katra.store_backends import build_store
        from tests.sql_stores import postgres_env

        store = build_store(postgres_env(tmp_path))

        async def at_once():
            try:
                landed = []
                for round_ in range(5):
                    # A new account in each round keeps each issue under
                    # MAX_API_KEYS.
                    (
                        machine,
                        _,
                    ) = await store.account_tables.machine_accounts.make_machine(
                        f"ci-{round_}", Actor()
                    )
                    team_id, _ = await store.audiences.make_team(
                        f"CI {round_}", Actor()
                    )
                    landed.append(
                        await asyncio.gather(
                            store.account_tables.machine_accounts.issue_api_key(
                                machine, days=30, actor=Actor()
                            ),
                            store.audiences.add_member(team_id, machine, Actor()),
                        )
                    )
                return landed
            finally:
                await store.close()

        for issued, added in in_thread(at_once()):
            assert not isinstance(issued, str), issued
            assert len(added) == 1, added


class TestTheInstallRowComesFirst:
    """Each audited write locks the ``install`` row before its first write,
    so no two writers wait on each other in a cycle on PostgreSQL
    (:func:`~katra.account_rows.lock_install`). A claim locks it before the
    admission lock (ADR 0153). A later use of a credential writes no Audit
    Record and takes no ``install`` lock, because it runs on each ``/v1``
    request.

    SQLite renders no ``FOR UPDATE``, so the test reads the order of the
    statements: the first read of the ``install`` row comes before the first
    write. The test records the statements after the ``prepare`` step of
    each writer."""

    LOCK = re.compile(r"SELECT install\.\w+(, install\.\w+)*\s+FROM install\b")
    WRITE = re.compile(r"(INSERT|UPDATE|DELETE)\b")

    def statements(self, tmp_path, prepare, act, *, whole=False) -> list[str]:
        """The statements of ``act``, which takes the store's account tables,
        or with ``whole`` the whole store. ``prepare`` takes the account
        tables."""
        from sqlalchemy import event

        from katra.store_backends import build_store
        from tests.sql_stores import sql_env

        store = build_store(sql_env(tmp_path))
        assert isinstance(store, SqlJobStore)
        seen: list[str] = []

        def record(conn, cursor, statement, *rest) -> None:
            seen.append(statement)

        async def run() -> list[str]:
            try:
                token = await seed_login(store, MEMBER, role="member")
                await seed_account(store, "ada", role="administrator")
                acting = store if whole else store.account_tables
                machine, _ = await store.account_tables.machine_accounts.make_machine(
                    "ci", Actor()
                )
                ready = await prepare(store.account_tables, machine)
                event.listen(store._engine.sync_engine, "before_cursor_execute", record)
                await act(acting, secret_digest(token), machine, ready)
                return seen
            finally:
                await store.close()

        return in_thread(run())

    def first(self, pattern: re.Pattern[str], run: list[str]) -> int:
        return next(
            (at for at, sql in enumerate(run) if pattern.match(sql.lstrip())),
            len(run),
        )

    @staticmethod
    async def nothing(tables, machine):
        return None

    @staticmethod
    async def an_invitation(tables, machine) -> str:
        issued, _ = await tables.invitations.invite("member", None, MAKER, None)
        return issued.view.digest

    @staticmethod
    async def a_key(tables, machine) -> str:
        issued, _ = await tables.machine_accounts.issue_api_key(
            machine, days=30, actor=Actor()
        )
        return issued.id

    @staticmethod
    async def a_credential(tables, machine):
        issued, _ = await tables.machine_accounts.issue_api_key(
            machine, days=30, actor=Actor()
        )
        check = await tables.machine_accounts.api_key(issued.key)
        return check.credential

    @staticmethod
    async def a_credential_used_before_the_interval(tables, machine):
        """An API Key after its first use, whose stored last use is older
        than ``LAST_USE_INTERVAL``, so its next use stores the time."""
        credential = await TestTheInstallRowComesFirst.a_credential(tables, machine)
        assert await tables.machine_accounts.use_credential(credential, Actor())
        async with tables.machine_accounts._transaction(writes=True) as connection:
            await connection.execute(
                update(api_keys_table).values(
                    last_used_at=datetime.now(UTC) - 2 * LAST_USE_INTERVAL
                )
            )
        return credential

    @staticmethod
    async def a_link_code(tables, machine) -> str:
        issued, _ = await tables.link_codes.make_link_code(MEMBER, MAKER)
        return issued.view.digest

    @staticmethod
    async def a_passkey(tables, machine) -> str:
        holder = await tables.passkeys.passkey_holder(MEMBER.encode(), "localhost")
        return holder.passkey_id

    @staticmethod
    async def a_second_passkey(tables, machine) -> str:
        await seed_login(tables.accounts, "operator")
        await TestTheInstallRowComesFirst.add_a_passkey(tables, None, machine, None)
        return await TestTheInstallRowComesFirst.a_passkey(tables, machine)

    @staticmethod
    async def make_a_link_code(tables, session_id, machine, ready):
        assert not isinstance(
            await tables.link_codes.make_link_code(MEMBER, MAKER), str
        )

    @staticmethod
    async def revoke_the_link_code(tables, session_id, machine, code_digest):
        assert await tables.link_codes.revoke_link_code(MEMBER, code_digest, Actor())

    @staticmethod
    async def use_the_link_code(tables, session_id, machine, code_digest):
        passkey = NewPasskey(
            credential_id=b"linked",
            public_key=b"key",
            sign_count=0,
            transports=(),
            name="Linked",
            rp_id="localhost",
        )
        used = await tables.link_codes.use_link_code(
            code_digest,
            passkey=passkey,
            remove=(),
            actor=Actor(),
            label="A client",
            rp_id="localhost",
            ends=None,
        )
        assert not isinstance(used, str), used

    @staticmethod
    async def rename_the_passkey(tables, session_id, machine, passkey_id):
        assert await tables.passkeys.rename_passkey(
            MEMBER, passkey_id, "Renamed", Actor()
        )

    @staticmethod
    async def remove_the_passkey(tables, session_id, machine, passkey_id):
        removed = await tables.passkeys.remove_passkey(
            MEMBER, passkey_id, keep_a_way_in=True, actor=Actor(), rp_id="localhost"
        )
        assert isinstance(removed, list), removed

    @staticmethod
    async def end_the_sessions_of(tables, session_id, machine, ready):
        await tables.sessions.end_sessions_of(
            MEMBER, keep="", cause="administrator-ended", actor=Actor()
        )

    @staticmethod
    async def list_the_ended_sessions(tables, session_id, machine, ready):
        ended = SessionTimeouts(idle=timedelta(0), lifetime=timedelta(0), refused=())
        _, rows = await tables.sessions.sessions_of(MEMBER, ended, rp_id="localhost")
        assert rows

    @staticmethod
    async def use_the_credential(tables, session_id, machine, credential):
        await tables.machine_accounts.use_credential(credential, Actor())

    @staticmethod
    async def issue_a_key(tables, session_id, machine, ready):
        await tables.machine_accounts.issue_api_key(machine, days=30, actor=Actor())

    @staticmethod
    async def set_the_limits(tables, session_id, machine, ready):
        from katra.budgets import LimitOverride

        changed = await tables.accounts.set_limits(
            MEMBER, LimitOverride(max_running_jobs=2), actor=Actor()
        )
        assert changed, changed

    @staticmethod
    async def end_a_session_by_id(tables, session_id, machine, ready):
        await tables.sessions.end_session(session_id, Actor())

    @staticmethod
    async def log_in(tables, session_id, machine, ready):
        holder = await tables.passkeys.passkey_holder(MEMBER.encode(), "localhost")
        logged_in = await tables.passkeys.log_in(
            holder.passkey_id,
            1,
            actor=Actor(),
            label="A client",
            ends=session_id,
            rp_id="localhost",
        )
        assert isinstance(logged_in, tuple), logged_in

    @staticmethod
    async def end_a_session(tables, session_id, machine, ready):
        ended = SessionTimeouts(idle=timedelta(0), lifetime=timedelta(0), refused=())
        await tables.sessions.session(session_id, ended, rp_id="localhost")

    @staticmethod
    async def add_a_passkey(tables, session_id, machine, ready):
        passkey = NewPasskey(
            credential_id=b"second",
            public_key=b"key",
            sign_count=0,
            transports=(),
            name="Second",
            rp_id="localhost",
        )
        added = await tables.passkeys.add_passkey(
            f"principal-{MEMBER}", passkey, Actor()
        )
        assert isinstance(added, tuple), added

    @staticmethod
    async def make_a_machine(tables, session_id, machine, ready):
        await tables.machine_accounts.make_machine("deploy", Actor())

    @staticmethod
    async def invite(tables, session_id, machine, ready):
        await tables.invitations.invite("member", None, MAKER, None)

    @staticmethod
    async def accept_the_invitation(tables, session_id, machine, invitation):
        passkey = NewPasskey(
            credential_id=b"invited",
            public_key=b"key",
            sign_count=0,
            transports=(),
            name="Invited",
            rp_id="localhost",
        )
        accepted = await tables.invitations.accept_invitation(
            invitation,
            name="Invited",
            user_handle=b"invited",
            passkey=passkey,
            actor=Actor(),
            label="A client",
        )
        assert not isinstance(accepted, str), accepted

    @staticmethod
    async def revoke_the_invitation(tables, session_id, machine, invitation):
        assert await tables.invitations.revoke_invitation(invitation, Actor())

    @staticmethod
    async def revoke_the_key(tables, session_id, machine, key_id):
        assert await tables.machine_accounts.revoke_api_key(machine, key_id, Actor())

    @staticmethod
    async def an_administrator(tables, machine):
        """An administrator, in the account tables ``tables``."""
        await seed_login(tables.accounts, "operator")

    @staticmethod
    async def add_a_source(tables, source_id, *, client_id, issuer):
        settings = SourceSettings(
            name=source_id,
            client_id=client_id,
            token_endpoint_auth_method=None
            if client_id is None
            else "client_secret_post",
            api_audience="katra-api",
            admits="open",
            group_claim=None,
            group_roles={},
            mfa_rule=None,
        )
        added = await tables.identity_sources.add_source(
            source_id,
            issuer=issuer,
            settings=settings,
            client_secret=None,
            endpoints=None if client_id is None else ENDPOINTS,
            jwks_url=f"{issuer}/jwks",
            actor=Actor(),
        )
        assert isinstance(added, list), added

    @staticmethod
    async def a_source(tables, machine) -> str:
        """An OIDC source for people, which waits for its test login."""
        await TestTheInstallRowComesFirst.an_administrator(tables, machine)
        await TestTheInstallRowComesFirst.add_a_source(
            tables, "people", client_id="katra", issuer=ISSUER
        )
        return "people"

    @staticmethod
    async def an_api_source(tables, machine) -> str:
        """An OIDC source that only checks ``/v1`` tokens, turned on after its
        save, which keeps it off."""
        await TestTheInstallRowComesFirst.an_administrator(tables, machine)
        await TestTheInstallRowComesFirst.add_a_source(
            tables, "tokens", client_id=None, issuer=ISSUER
        )
        turned = await tables.identity_sources.set_source_enabled(
            "tokens", True, actor=Actor(), rp_id="localhost"
        )
        assert turned, turned
        return "tokens"

    @staticmethod
    async def a_source_in_use(tables, machine) -> str:
        """A source for people that a test login confirmed, turned on in
        place of the passkey source."""
        source_id = await TestTheInstallRowComesFirst.a_source(tables, machine)
        await TestTheInstallRowComesFirst.confirm_the_source(
            tables, "", machine, source_id
        )
        [passkey_source] = [
            row.id
            for row in await tables.identity_sources.identity_sources()
            if row.kind == "passkey"
        ]
        for which, enabled in ((passkey_source, False), (source_id, True)):
            turned = await tables.identity_sources.set_source_enabled(
                which, enabled, actor=Actor(), rp_id="localhost"
            )
            assert isinstance(turned, list) and turned, turned
        return source_id

    @staticmethod
    async def a_principal(tables, machine) -> str:
        """A source for people in use, with a Principal and a Session on it."""
        source_id = await TestTheInstallRowComesFirst.a_source_in_use(tables, machine)
        await TestTheInstallRowComesFirst.open_an_oidc_account(
            tables, None, machine, source_id
        )
        return source_id

    @staticmethod
    async def a_machine_link_code(tables, machine) -> str:
        await TestTheInstallRowComesFirst.an_api_source(tables, machine)
        made = await tables.link_codes.make_link_code(machine, MAKER)
        assert isinstance(made, tuple), made
        return made[0].code

    @staticmethod
    async def add_the_source(tables, session_id, machine, ready):
        await TestTheInstallRowComesFirst.add_a_source(
            tables, "added", client_id="katra", issuer="https://other.test"
        )

    @staticmethod
    async def change_the_source(tables, session_id, machine, source_id):
        settings = SourceSettings(
            name="Renamed",
            client_id="katra",
            token_endpoint_auth_method="client_secret_post",
            api_audience="katra-api",
            admits="open",
            group_claim=None,
            group_roles={},
            mfa_rule=None,
        )
        changed = await tables.identity_sources.change_source(
            source_id,
            settings,
            client_secret=None,
            endpoints=ENDPOINTS,
            jwks_url=f"{ISSUER}/jwks",
            actor=Actor(),
            rp_id="localhost",
        )
        assert isinstance(changed, list), changed

    @staticmethod
    async def turn_off_the_source(tables, session_id, machine, source_id):
        turned = await tables.identity_sources.set_source_enabled(
            source_id, False, actor=Actor(), rp_id="localhost"
        )
        assert turned, turned

    @staticmethod
    async def remove_the_source(tables, session_id, machine, source_id):
        removed = await tables.identity_sources.remove_source(
            source_id, actor=Actor(), rp_id="localhost"
        )
        assert isinstance(removed, list), removed

    @staticmethod
    async def confirm_the_source(tables, session_id, machine, source_id):
        claims = LoginClaims(groups=(), amr=(), acr=None)
        source = await tables.identity_sources.identity_source(source_id)
        confirmed = await tables.identity_sources.confirm_source(
            source, session_id, claims, Actor()
        )
        assert isinstance(confirmed, list), confirmed

    @staticmethod
    async def open_an_oidc_account(tables, session_id, machine, source_id):
        opened = await tables.identity_sources.open_oidc_account(
            await tables.identity_sources.identity_source(source_id),
            OIDC_LOGIN,
            role="member",
            bind=False,
            invitation_digest=None,
            mfa_ok=True,
            actor=Actor(),
            label="A client",
            ends=None,
        )
        assert isinstance(opened, tuple), opened

    @staticmethod
    async def log_in_through_the_source(tables, session_id, machine, source_id):
        holder = await tables.identity_sources.oidc_holder(
            source_id, OIDC_LOGIN.sub, "localhost"
        )
        logged_in = await tables.identity_sources.log_in_oidc(
            holder,
            OIDC_LOGIN,
            source=await tables.identity_sources.identity_source(source_id),
            mapped_role=None,
            actor=Actor(),
            label="A client",
            ends=session_id,
            rp_id="localhost",
        )
        assert isinstance(logged_in, tuple), logged_in

    @staticmethod
    async def end_the_provider_sessions(tables, session_id, machine, source_id):
        ended = await tables.sessions.end_provider_sessions(
            source_id, sid=OIDC_LOGIN.sid, sub=None, actor=Actor()
        )
        assert ended

    @staticmethod
    async def link_the_machine(tables, session_id, machine, code):
        linked = await tables.machine_accounts.link_machine(
            code, ISSUER, "ci-client", Actor()
        )
        assert isinstance(linked, list), linked

    @staticmethod
    async def change_the_role(tables, session_id, machine, ready):
        changed = await tables.accounts.change_role(
            MEMBER, "administrator", actor=Actor(), rp_id="localhost"
        )
        assert changed, changed

    @staticmethod
    async def disable_the_account(tables, session_id, machine, ready):
        disabled = await tables.accounts.set_enabled(
            MEMBER, False, actor=Actor(), rp_id="localhost"
        )
        assert disabled, disabled

    @staticmethod
    async def sweep_the_audit(tables, session_id, machine, ready):
        assert await tables.audit_records.sweep_audit(
            datetime.now(UTC) + timedelta(days=1)
        )

    @pytest.mark.parametrize(
        ("prepare", "act"),
        [
            (nothing, issue_a_key),
            (nothing, end_a_session_by_id),
            (nothing, log_in),
            (nothing, end_a_session),
            (nothing, add_a_passkey),
            (nothing, invite),
            (an_invitation, accept_the_invitation),
            (an_invitation, revoke_the_invitation),
            (a_key, revoke_the_key),
            (nothing, make_a_machine),
            (a_credential, use_the_credential),
            (nothing, make_a_link_code),
            (a_link_code, revoke_the_link_code),
            (a_link_code, use_the_link_code),
            (a_passkey, rename_the_passkey),
            (a_second_passkey, remove_the_passkey),
            (nothing, end_the_sessions_of),
            (nothing, list_the_ended_sessions),
            (nothing, add_the_source),
            (a_source, change_the_source),
            (an_api_source, turn_off_the_source),
            (a_source, remove_the_source),
            (a_source, confirm_the_source),
            (a_principal, log_in_through_the_source),
            (a_source_in_use, open_an_oidc_account),
            (a_principal, end_the_provider_sessions),
            (a_machine_link_code, link_the_machine),
            (an_administrator, change_the_role),
            (an_administrator, disable_the_account),
            (nothing, sweep_the_audit),
            (nothing, set_the_limits),
        ],
        ids=[
            "issue_api_key",
            "end_session",
            "log_in",
            "session",
            "add_passkey",
            "invite",
            "accept_invitation",
            "revoke_invitation",
            "revoke_api_key",
            "make_machine",
            "use_credential first use",
            "make_link_code",
            "revoke_link_code",
            "use_link_code",
            "rename_passkey",
            "remove_passkey",
            "end_sessions_of",
            "sessions_of",
            "add_source",
            "change_source",
            "set_source_enabled",
            "remove_source",
            "confirm_source",
            "log_in_oidc",
            "open_oidc_account",
            "end_provider_sessions",
            "link_machine",
            "change_role",
            "set_enabled",
            "sweep_audit",
            "set_limits",
        ],
    )
    def test_the_writer_locks_the_install_row_before_its_first_write(
        self, tmp_path, prepare, act
    ):
        run = self.statements(tmp_path, prepare, act)
        assert self.first(self.WRITE, run) < len(run), run
        assert self.first(self.LOCK, run) < self.first(self.WRITE, run), run

    def test_a_later_use_stores_its_time_and_takes_no_install_lock(self, tmp_path):
        run = self.statements(
            tmp_path,
            self.a_credential_used_before_the_interval,
            self.use_the_credential,
        )
        assert self.first(self.WRITE, run) < len(run), run
        assert self.first(self.LOCK, run) == len(run), run

    @staticmethod
    async def start_a_login(tables, session_id, machine, ready):
        await tables.login_records.add_login_record("login", challenge=b"challenge")

    def test_a_login_start_deletes_the_expired_records_in_a_transaction_of_its_own(
        self, tmp_path
    ):
        """The insert of a login record takes a share lock on the Invitation
        that it names. A revoke or an accept of that Invitation deletes it
        under the ``install`` row, and the cascade needs the expired record.
        The delete of the expired records commits first, so the start of a
        login holds no lock that such a writer waits on, and it takes no
        ``install`` lock."""
        run = self.statements(tmp_path, self.nothing, self.start_a_login)
        expired = self.first(re.compile(r"DELETE FROM login_records\b"), run)
        added = self.first(re.compile(r"INSERT INTO login_records\b"), run)
        assert expired < added < len(run), run
        assert any(sql.startswith("BEGIN") for sql in run[expired + 1 : added]), run
        assert self.first(self.LOCK, run) == len(run), run

    @staticmethod
    async def delete_the_account(store, session_id, machine, ready):
        deleted = await store.delete_account(
            MEMBER, typed_jobs=0, actor=Actor(), rp_id="localhost"
        )
        assert not isinstance(deleted, str), deleted

    def test_an_account_delete_locks_the_install_row_before_its_first_write(
        self, tmp_path
    ):
        """The account delete runs on the whole store, because it deletes the
        account's jobs and objects too."""
        run = self.statements(
            tmp_path, self.an_administrator, self.delete_the_account, whole=True
        )
        assert self.first(self.WRITE, run) < len(run), run
        assert self.first(self.LOCK, run) < self.first(self.WRITE, run), run

    def test_a_claim_locks_the_install_row_before_it_counts_the_places(self, tmp_path):
        """SQLite takes no admission lock, so the first read of a claim after
        the ``install`` row is the count of the places that jobs hold."""
        from sqlalchemy import event

        from katra.store_backends import build_store
        from tests.sql_stores import sql_env

        store = build_store(sql_env(tmp_path))
        assert isinstance(store, SqlJobStore)
        seen: list[str] = []

        def record(conn, cursor, statement, *rest) -> None:
            seen.append(statement)

        async def run() -> object:
            try:
                waiting = new_record("bob")
                await admit(store, waiting)
                await store.give_back(waiting.id)
                event.listen(store._engine.sync_engine, "before_cursor_execute", record)
                return await store.claim(1, "web", pass_over=None)
            finally:
                await store.close()

        assert in_thread(run()) is not None
        counted = self.first(re.compile(r"SELECT count\("), seen)
        written = self.first(self.WRITE, seen)
        assert written < len(seen), seen
        assert self.first(self.LOCK, seen) < counted < written, seen

    def test_a_claim_reads_the_oldest_waiting_job_of_both_apps_under_its_locks(
        self, tmp_path
    ):
        """The read of the oldest waiting job names no app, and it comes
        after the ``install`` row and before the start."""
        from sqlalchemy import event

        from katra.store_backends import build_store
        from tests.sql_stores import sql_env

        store = build_store(sql_env(tmp_path))
        assert isinstance(store, SqlJobStore)
        seen: list[str] = []

        def record(conn, cursor, statement, *rest) -> None:
            seen.append(statement)

        async def run() -> object:
            try:
                waiting = new_record("bob")
                await admit(store, waiting)
                await store.give_back(waiting.id)
                event.listen(store._engine.sync_engine, "before_cursor_execute", record)
                return await store.claim(1, "web", pass_over=None)
            finally:
                await store.close()

        assert in_thread(run()) is not None
        oldest = self.first(re.compile(r"SELECT jobs\.id, jobs\.owner_id"), seen)
        assert oldest < len(seen), seen
        assert "jobs.surface =" not in seen[oldest], seen[oldest]
        assert self.first(self.LOCK, seen) < oldest < self.first(self.WRITE, seen)


class TestAFirstLoginWrite:
    def test_a_source_that_logs_nobody_in_makes_no_account(self, tmp_path):
        """The write of a first OIDC login refuses a source through which
        nobody logs in now, also where the row did not change after the read
        (:attr:`~katra.account_model.SourceRow.logs_people_in`)."""
        from katra.store_backends import build_store
        from tests.sql_stores import sql_env

        store = build_store(sql_env(tmp_path))

        async def run():
            try:
                tables = store.account_tables
                source_id = await TestTheInstallRowComesFirst.a_source(tables, None)
                opened = await tables.identity_sources.open_oidc_account(
                    await tables.identity_sources.identity_source(source_id),
                    OIDC_LOGIN,
                    role="member",
                    bind=False,
                    invitation_digest=None,
                    mfa_ok=True,
                    actor=Actor(),
                    label="A client",
                    ends=None,
                )
                held = await tables.accounts.all_accounts()
                return opened, held
            finally:
                await store.close()

        opened, held = in_thread(run())
        assert opened == "no-way-in"
        assert [account.owner_id for account in held] == ["operator"]


class TestV1:
    """A Machine Account can be in a Team, so ``/v1`` uses the same check
    as the web app (ADR 0148)."""

    def client(self, store):
        client, _ = make_client(store=store, frameworks=CARRIED)
        return client

    def test_a_machine_account_outside_the_audience_gets_the_422(self):
        store = memory_store("alice")
        empty = Audience(teams=frozenset(), accounts=frozenset())
        asyncio.run(store.audiences.change_restrictions({RESTRICTED: empty}, Actor()))
        client = self.client(store)
        refused = client.post(
            "/v1/jobs",
            json=submission(
                frameworks=one_framework(RESTRICTED, **COMPLETE_OPTIONS[RESTRICTED])
            ),
            headers=auth(),
        )
        assert refused.status_code == 422, refused.text
        assert f"it carries {OPEN}" in refused.json()["detail"]

    def test_a_machine_account_in_a_team_of_the_audience_runs_it(self):
        store = memory_store("alice")
        made = asyncio.run(store.audiences.make_team("CI", Actor()))
        team_id, _ = made
        asyncio.run(store.audiences.add_member(team_id, "alice", Actor()))
        audience = Audience(teams=frozenset({team_id}), accounts=frozenset())
        asyncio.run(
            store.audiences.change_restrictions({RESTRICTED: audience}, Actor())
        )
        client = self.client(store)
        started = client.post(
            "/v1/jobs",
            json=submission(
                frameworks=one_framework(RESTRICTED, **COMPLETE_OPTIONS[RESTRICTED])
            ),
            headers=auth(),
        )
        assert started.status_code == 201, started.text
