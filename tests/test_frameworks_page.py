"""The one save of the Frameworks page (ADR 0171): the carried frameworks and
the restrictions save together, or neither saves.

Each test builds the app on a ``memory`` store that holds the settings rows
(:class:`~tests.test_settings_save.App`), and reads the HTTP surface and the
store.
"""

from __future__ import annotations

import asyncio

import pytest

from katra import audiences as audience_rows
from katra import view_frameworks
from katra.account_model import Audience
from katra.framework_config import CARRIED_VAR
from katra.frameworks import PACKAGES
from tests.test_settings_save import App, age_the_sessions
from tests.test_webapp import SAME_ORIGIN
from webapp import frameworks_page

#: The framework that the tests stop carrying, and the one that they restrict.
DROPPED, KEPT = list(PACKAGES)[:2]
EMPTY: dict[str, list[str]] = {"teams": [], "accounts": []}


def listed(client) -> dict:
    answer = client.get("/frameworks/list")
    assert answer.status_code == 200, answer.text
    return answer.json()


def post(client, path="/frameworks", **body):
    body.setdefault("revision", listed(client)["revision"])
    return client.post(path, json=body, headers=SAME_ORIGIN)


def restrictions(app) -> dict[str, Audience]:
    return asyncio.run(app.store.audiences.restrictions())


def events(app) -> list[str]:
    return [event for event, _ in app.audit()]


def carried_by_the_cell(app) -> tuple[str, ...]:
    """The carried frameworks of the Deployment that the cell holds."""
    return tuple(app.app.state.cell.read().answers.carried_frameworks)


class TestTheData:
    def test_it_lists_each_framework_and_the_carried_setting(self, tmp_path):
        """Framework parity: the data has one entry for each framework of
        ``PACKAGES``, and then one for each **View Framework**. The browser test
        ``test_the_frameworks_page_has_a_section_for_each_framework`` holds
        one section for each entry."""
        app = App(tmp_path)
        data = listed(app.client)
        assert [(entry["name"], entry["view"]) for entry in data["frameworks"]] == [
            *((name, False) for name in PACKAGES),
            *((name, True) for name in view_frameworks.VIEW_NAMES),
        ]
        assert data["carried"]["source"] == "file"
        assert data["carried"]["value"].split(",") == list(PACKAGES)
        assert data["revision"] == app.stored().revision

    def test_the_process_environment_locks_the_carried_setting(self, tmp_path):
        app = App(tmp_path, **{CARRIED_VAR: KEPT})
        carried = listed(app.client)["carried"]
        assert (carried["source"], carried["value"], carried["variable"]) == (
            "process",
            KEPT,
            CARRIED_VAR,
        )

    def test_the_old_path_leads_to_the_page(self, tmp_path):
        app = App(tmp_path)
        moved = app.client.get("/framework-access", follow_redirects=False)
        assert (moved.status_code, moved.headers["location"]) == (308, "/frameworks")


class TestOneSave:
    def test_it_changes_the_carried_set_and_a_restriction(self, tmp_path):
        app = App(tmp_path)
        before = app.stored().revision

        saved = post(app.client, carried=[KEPT], restrictions={KEPT: EMPTY})

        assert saved.status_code == 200, saved.text
        stored = app.stored()
        assert stored.values[CARRIED_VAR] == KEPT
        assert stored.revision == before + 1
        assert restrictions(app) == {KEPT: Audience(frozenset(), frozenset())}
        assert events(app)[-2:] == ["settings_changed", "restriction_changed"]
        assert carried_by_the_cell(app) == (KEPT,)
        data = saved.json()["frameworks"]
        assert data["carried"]["value"] == KEPT
        assert data["revision"] == before + 1

    def test_it_turns_on_a_view_framework_with_a_restriction(self, tmp_path):
        """A View Framework is off until an administrator carries it. Then no job
        can select it, and its restriction is the one of each framework."""
        (view, *_) = view_frameworks.VIEW_NAMES
        app = App(tmp_path)
        assert view not in listed(app.client)["carried"]["value"].split(",")

        saved = post(app.client, carried=[KEPT, view], restrictions={view: EMPTY})

        assert saved.status_code == 200, saved.text
        assert app.stored().values[CARRIED_VAR] == f"{KEPT},{view}"
        assert restrictions(app) == {view: Audience(frozenset(), frozenset())}
        assert app.app.state.cell.read().carried_views == (view,)
        assert carried_by_the_cell(app) == (KEPT,)

    def test_a_view_framework_alone_is_refused(self, tmp_path):
        app = App(tmp_path)
        refused = post(app.client, carried=[view_frameworks.VIEW_NAMES[0]])
        assert refused.status_code == 422, refused.text
        assert carried_by_the_cell(app) == tuple(PACKAGES)

    def test_a_refused_restriction_rolls_back_the_carried_set(self, tmp_path):
        """The restriction write runs after the settings rows in one
        transaction. A Team that the store does not hold refuses it, so the
        settings rows, the revision and the records stay as they were."""
        app = App(tmp_path)
        stored = app.stored()
        written = events(app)

        refused = post(
            app.client,
            carried=[KEPT],
            restrictions={KEPT: {"teams": ["no-team"], "accounts": []}},
        )

        assert refused.status_code == 422, refused.text
        assert app.stored() == stored
        assert restrictions(app) == {}
        assert events(app) == written
        assert carried_by_the_cell(app) == tuple(PACKAGES)

    def test_a_failure_after_the_restriction_write_rolls_back_both(
        self, tmp_path, monkeypatch
    ):
        app = App(tmp_path)
        stored = app.stored()
        written = events(app)

        async def fails_after_the_write(connection, changes, actor):
            await audience_rows.write_restrictions(connection, changes, actor)
            raise RuntimeError("the second write failed")

        monkeypatch.setattr(
            frameworks_page, "write_restrictions", fails_after_the_write
        )
        with pytest.raises(RuntimeError, match="the second write failed"):
            post(app.client, carried=[KEPT], restrictions={KEPT: EMPTY})

        assert app.stored() == stored
        assert restrictions(app) == {}
        assert events(app) == written
        assert carried_by_the_cell(app) == tuple(PACKAGES)

    def test_a_refused_carried_set_writes_no_restriction(self, tmp_path):
        app = App(tmp_path)
        refused = post(app.client, carried=[], restrictions={KEPT: EMPTY})
        assert refused.status_code == 422, refused.text
        assert restrictions(app) == {}
        assert CARRIED_VAR not in app.stored().values

    def test_a_stale_revision_writes_nothing(self, tmp_path):
        app = App(tmp_path)
        loaded = listed(app.client)["revision"]
        assert (
            post(app.client, restrictions={}, carried=[DROPPED, KEPT]).status_code
            == 200
        )
        stored = app.stored()
        written = events(app)

        stale = post(
            app.client, revision=loaded, carried=[KEPT], restrictions={KEPT: EMPTY}
        )

        assert stale.status_code == 409, stale.text
        assert app.stored() == stored
        assert restrictions(app) == {}
        assert events(app) == written

    def test_an_access_change_alone_keeps_the_settings_revision(self, tmp_path):
        app = App(tmp_path)
        before = app.stored()
        saved = post(app.client, restrictions={KEPT: EMPTY})
        assert saved.status_code == 200, saved.text
        assert app.stored() == before
        assert events(app)[-1] == "restriction_changed"

    def test_an_access_change_needs_a_recent_login(self, tmp_path):
        app = App(tmp_path)
        revision = listed(app.client)["revision"]
        age_the_sessions(app.store)
        refused = post(app.client, revision=revision, restrictions={KEPT: EMPTY})
        assert refused.status_code == 401, refused.text
        assert refused.json()["reason"] == "reauth-required"
        assert restrictions(app) == {}


class TestTheCheck:
    def test_it_lists_both_kinds_of_change_and_writes_nothing(self, tmp_path):
        app = App(tmp_path)
        post(app.client, restrictions={DROPPED: EMPTY})
        stored = app.stored()
        written = events(app)

        checked = post(
            app.client,
            "/frameworks/check",
            carried=[KEPT],
            restrictions={KEPT: EMPTY, DROPPED: None},
        )

        assert checked.status_code == 200, checked.text
        answer = checked.json()
        assert answer == {
            "deletions": [],
            "restrictions": [
                {"framework": KEPT, "before": None, "after": EMPTY},
                {"framework": DROPPED, "before": EMPTY, "after": None},
            ],
        }
        assert app.stored() == stored
        assert events(app) == written

    def test_it_leaves_out_a_change_that_the_store_holds(self, tmp_path):
        app = App(tmp_path)
        post(app.client, restrictions={KEPT: EMPTY})
        checked = post(
            app.client, "/frameworks/check", restrictions={KEPT: EMPTY, DROPPED: None}
        )
        assert checked.status_code == 200, checked.text
        assert checked.json()["restrictions"] == []

    def test_it_refuses_a_team_that_the_store_does_not_hold(self, tmp_path):
        app = App(tmp_path)
        refused = post(
            app.client,
            "/frameworks/check",
            restrictions={KEPT: {"teams": ["no-team"], "accounts": []}},
        )
        assert refused.status_code == 422, refused.text
        assert "No Team has this ID." in refused.json()["message"]
