"""The web app starts a Linked Job from the report of a finished assessment, and
each page of the two jobs names the other one (#3182, ADR 0054)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from katra.claims import FrameworkName
from katra.frameworks import PACKAGES
from katra.job_answers import JobAnswers
from tests.factories import admit
from tests.test_administration import act_as
from tests.test_framework_restrictions import (  # noqa: F401
    MEMBER,
    as_administrator,
    as_member,
    restrict,
    tiers,
    web,
)
from tests.test_job_store import follow_up, linked
from tests.test_linked_framework import ADDED, FIRST, an_assessment
from tests.test_machine_accounts import SAME_ORIGIN
from tests.test_report_page import payloads_of, run_report_page


def in_flight(store, parent: str, *, adds: FrameworkName | None = None) -> str:
    """The ID of a running job that starts from ``parent``: its follow-up, or
    the Linked Job of ``adds``."""
    record = linked(parent, adds) if adds else follow_up(parent)
    record.owner_id = MEMBER
    record.transition("running")
    asyncio.run(admit(store, record))
    return record.id


def start(client, run: str, name: FrameworkName = ADDED, **body):
    return client.post(
        f"/add-framework/{run}",
        json={"framework": {"name": name}} | body,
        headers=SAME_ORIGIN,
    )


def payload(client, run: str, name: str):
    page = client.get(f"/report/{run}")
    assert page.status_code == 200, page.text
    return json.loads(payloads_of(page.text)[name])


@pytest.fixture
def assessed(web):  # noqa: F811
    """The app, logged in as a member with one finished assessment of
    ``FIRST``, its store and the ID of the job."""
    client, store = web
    as_member(client, store)
    _, parent = an_assessment(store=store, owner=MEMBER)
    return client, store, parent.id


@pytest.fixture
def added(assessed):
    """``assessed``, and the ID of the finished Linked Job of ``ADDED``."""
    client, store, parent = assessed
    started = start(client, parent)
    assert started.status_code == 200, started.text
    run = started.json()["run"]
    assert '"status":"completed"' in client.get(f"/events/{run}").text
    return client, store, parent, run


class TestTheStart:
    def test_it_starts_one_job_of_the_added_framework(self, added):
        _, store, parent, run = added
        job = asyncio.run(store.get(run))
        assert (job.adds, job.selection()) == (ADDED, (ADDED,))
        assert job.resumption.parent_id == parent
        assert job.owner_id == MEMBER

    def test_the_report_of_the_parent_keeps_its_bytes(self, assessed):
        client, _, parent = assessed
        before = client.get(f"/report/{parent}/export.json").content
        assert start(client, parent).status_code == 200
        assert client.get(f"/report/{parent}/export.json").content == before

    def test_a_second_start_is_refused(self, added):
        client, _, parent, _ = added
        refused = start(client, parent)
        assert refused.status_code == 409
        assert refused.json()["message"] == (
            "This framework was already added to this assessment."
        )


class TestTheRefusals:
    def test_another_member_reads_no_such_job(self, assessed):
        client, store, parent = assessed
        act_as(client, store, "mallory")
        assert start(client, parent).status_code == 404

    def test_a_post_of_another_origin_is_refused(self, assessed):
        client, store, parent = assessed
        refused = client.post(
            f"/add-framework/{parent}",
            json={"framework": {"name": ADDED}},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert refused.status_code == 403
        assert asyncio.run(store.additions(parent, MEMBER)).jobs == {}

    def test_a_framework_that_the_member_can_no_longer_run_is_refused(self, assessed):
        """The server checks the right, whatever the open page offers."""
        client, store, parent = assessed
        as_administrator(client)
        restrict(client, ADDED)
        as_member(client, store)
        assert start(client, parent).status_code == 422
        assert payload(client, parent, "framework_views") == []

    @pytest.mark.parametrize(
        ("body", "status"),
        [
            ({"framework": {}}, 400),
            ({"framework": {"name": ADDED}, "level": 1}, 400),
            ({"framework": {"name": "x" * 101}}, 400),
            ({"framework": {"name": "no-such-framework"}}, 422),
            ({"framework": {"name": ADDED, "options": {"level": 9}}}, 422),
            ({"framework": {"name": FIRST, "options": {"level": 1}}}, 400),
        ],
    )
    def test_a_body_that_names_no_framework_to_add_is_refused(
        self, assessed, body, status
    ):
        client, _, parent = assessed
        refused = client.post(
            f"/add-framework/{parent}", json=body, headers=SAME_ORIGIN
        )
        assert refused.status_code == status, refused.text

    def test_a_withheld_report_takes_no_framework(self, assessed, monkeypatch):
        client, _, parent = assessed
        monkeypatch.setattr(JobAnswers, "withheld", lambda self, record: object())
        assert start(client, parent).status_code == 409


class TestThePages:
    def test_the_view_offers_the_start_and_says_that_it_uses_model_calls(
        self, assessed
    ):
        client, _, parent = assessed
        parts = run_report_page(client.get(f"/report/{parent}").text)
        assert "This step uses model calls." in parts["framework-views"]
        assert "one follow-up" in parts["framework-views"]
        (view,) = payload(client, parent, "framework_views")
        assert (view["options"], view["refusal"]) == ({}, None)

    def test_each_page_links_the_other_one(self, added):
        client, _, parent, run = added
        assert payload(client, parent, "additions") == {ADDED: run}
        assert payload(client, parent, "adds") is None
        assert payload(client, run, "adds") == ADDED
        assert payload(client, run, "parent_run") == parent
        # It holds the facts of its own framework, so it shows no other view,
        # and no finding of its parent is one of its own.
        assert payload(client, run, "framework_views") == []
        assert payload(client, run, "changes") == {}
        parts = run_report_page(client.get(f"/report/{run}").text)
        assert "Open the report of the first analysis" in parts["framework-views"]
        assert "Added to" in parts["report-facts"]
        first = run_report_page(client.get(f"/report/{parent}").text)
        assert "added as its own analysis" in first["framework-views"]
        assert "uses model calls" not in first["framework-views"]

    def test_a_page_names_a_deleted_job_and_links_to_none(self, added):
        client, store, parent, run = added
        asyncio.run(store.delete(run, MEMBER))
        assert payload(client, parent, "additions") == {ADDED: None}
        text = run_report_page(client.get(f"/report/{parent}").text)["framework-views"]
        assert "That analysis was deleted" in text

    def test_a_linked_job_outlives_its_parent(self, added):
        client, store, parent, run = added
        asyncio.run(store.delete(parent, MEMBER))
        assert payload(client, run, "parent_run") is None
        text = run_report_page(client.get(f"/report/{run}").text)["framework-views"]
        assert "The report of the first analysis was deleted." in text

    def test_the_list_shows_one_analysis_with_both_reports(self, added):
        client, _, parent, run = added
        (row,) = client.get("/workspace/runs").json()
        assert {report["run"]: report["frameworks"] for report in row["reports"]} == {
            parent: [FIRST],
            run: [ADDED],
        }
        assert row["frameworks"] == [FIRST, ADDED]


def test_a_stop_ends_the_run_that_the_page_names_and_no_other(assessed, monkeypatch):
    """The follow-up of the first report and the Linked Job can run at one time,
    and each one has its own stop (ADR 0109)."""
    client, store, parent = assessed
    asked: list[str] = []

    async def stopped(self, job_ids):
        asked.extend(job_ids)
        return True

    monkeypatch.setattr("webapp.workspace.Workspace.stop", stopped)
    linked = in_flight(store, parent, adds=ADDED)
    follow_up = in_flight(store, parent)
    for named, ends in ((linked, linked), (follow_up, follow_up), (parent, follow_up)):
        asked.clear()
        answer = client.post(f"/workspace/runs/{named}/stop", headers=SAME_ORIGIN)
        assert answer.status_code == 202
        assert asked == [ends]
    (row,) = client.get("/workspace/runs").json()
    assert row["status"] == "running"


def test_a_fault_in_a_view_leaves_the_report_open(assessed, monkeypatch, view_faults):
    """A fault in the rules of a framework that did not run fails its own view.
    The page says so, and the log names the job, the framework and the type of
    the fault, with no text of it."""
    client, _, parent = assessed

    def broken(graph):
        raise RuntimeError("the submitted words")

    package = PACKAGES[ADDED]
    monkeypatch.setattr(
        "katra.framework_views.package_for",
        lambda name: replace(package, precondition=broken),
    )
    (view,) = payload(client, parent, "framework_views")
    assert view == {"framework": ADDED, "failed": True}
    parts = run_report_page(client.get(f"/report/{parent}").text)
    assert "could not compute" in parts["framework-views"]
    assert "uses model calls" not in parts["framework-views"]
    assert parts["analyses"]
    lines = [
        record.getMessage()
        for record in view_faults.records
        if record.name == "webapp.framework_views"
    ]
    assert len(lines) == 2
    assert all(
        f"job {parent}: the view of {ADDED} failed: RuntimeError" in line
        for line in lines
    )
    assert "submitted words" not in view_faults.text
