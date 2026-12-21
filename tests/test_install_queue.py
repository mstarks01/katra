"""The install limit on running jobs and the queue, through the routes of
both apps (ADRs 0142, 0143, 0153, 0154).

A job over the install limit waits ``queued`` with no place. Each app gives
a free place to the oldest waiting job at its start, every
``CLAIM_SECONDS``, and at once when one of its own jobs ends.
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from evals.harness.paths import REPO_ROOT
from katra import job_answers
from katra.account_model import Actor
from katra.budgets import MAX_KEPT_JOBS, LimitOverride
from katra.jobs import ACCOUNT_DISABLED_MESSAGE
from katra.sql_store import accounts as accounts_table
from katra.sql_store import controls as controls_table
from katra.sql_store import jobs as jobs_table
from katra.sql_store import owner_files as owner_files_table
from katra.store_backends import expire_jobs
from tests import test_machine_accounts
from tests.factories import (
    HANG_SECONDS,
    GatedRunner,
    admit,
    in_thread,
    memory_store,
    wait_until_ended,
)
from tests.test_administration import act_as
from tests.test_api import auth, make_client, submission
from tests.test_job_store import new_record
from tests.test_login import write
from tests.test_machine_accounts import SAME_ORIGIN, SECURE, events
from tests.test_webapp import posted, startup_for, tiers  # noqa: F401
from webapp.login import SESSION_COOKIE
from webapp.main import create_app
from webapp.workspace import Workspace

#: The web app over a new store, logged in as the administrator ``operator``.
web = test_machine_accounts.web


def web_app(tiers, store, runner=None, places: int = 1) -> TestClient:  # noqa: F811
    """The web app over ``store`` with an install limit of ``places``."""
    startup = startup_for(tiers, runner)
    assert startup.settings is not None
    startup = replace(startup, settings=replace(startup.settings, places=places))
    return TestClient(create_app(startup, Workspace(store=store)), base_url=SECURE)


def analyze(client) -> str:
    started = client.post(
        "/analyze",
        json=posted("A web app talks to a database.", ("stride",)),
        headers=SAME_ORIGIN,
    )
    assert started.status_code == 200, started.text
    return started.json()["run"]


def holder(store, owner: str = "dave") -> object:
    """A running job of ``owner`` that holds a place and that no task runs."""
    record = new_record(owner)
    record.transition("running")
    in_thread(admit(store, record))
    return record


def end(store, record) -> None:
    """End the running job ``record`` as another writer does."""
    record.transition("rejected")
    in_thread(store.save(record))


class TestTheWebApp:
    def test_a_job_over_the_limit_waits_and_the_page_says_so(self, tiers):  # noqa: F811
        store = memory_store()
        with web_app(tiers, store) as client:
            holder(store)
            run = analyze(client)
            shown = client.get(f"/workspace/runs/{run}").json()
            listed = client.get("/workspace/runs").json()
        stored = in_thread(store.get(run))
        assert (stored.status, stored.started_at, stored.surface) == (
            "queued",
            None,
            "web",
        )
        assert shown["status"] == "waiting"
        assert [row["status"] for row in listed] == ["waiting"]

    def test_the_end_of_a_job_starts_the_oldest_waiting_job_at_once(
        self,
        tiers,  # noqa: F811
        monkeypatch,
    ):
        # Only the wake of the end can start the job inside the test.
        monkeypatch.setattr(job_answers, "CLAIM_SECONDS", 3600)
        store = memory_store()
        runner = GatedRunner()
        with web_app(tiers, store, runner) as client:
            admin = client.cookies[SESSION_COOKIE]
            first = analyze(client)
            act_as(client, store, "bob")
            older = analyze(client)
            act_as(client, store, "carol")
            younger = analyze(client)
            client.cookies.set(SESSION_COOKIE, admin)
            assert in_thread(store.get(older)).started_at is None
            runner.gate.set()
            assert wait_until_ended(store, first).status == "completed"
            assert wait_until_ended(store, older).status == "completed"
            assert wait_until_ended(store, younger).status == "completed"
        assert (
            in_thread(store.get(older)).started_at
            < in_thread(store.get(younger)).started_at
        )

    def test_a_place_that_another_writer_frees_is_claimed_at_the_next_pass(
        self,
        tiers,  # noqa: F811
        monkeypatch,
    ):
        monkeypatch.setattr(job_answers, "CLAIM_SECONDS", 0.05)
        store = memory_store()
        with web_app(tiers, store) as client:
            held = holder(store)
            run = analyze(client)
            end(store, held)
            assert wait_until_ended(store, run).status == "completed"

    def test_a_waiting_job_survives_a_restart_and_starts_after_it(self, tiers):  # noqa: F811
        store = memory_store()
        with web_app(tiers, store) as client:
            holder(store)
            run = analyze(client)
        assert in_thread(store.get(run)).status == "queued"
        # The restart fails the holder's job, which no task runs, and so
        # frees its place.
        with web_app(tiers, store):
            assert wait_until_ended(store, run).status == "completed"

    def test_a_job_of_a_disabled_account_is_never_claimed(self, tiers):  # noqa: F811
        """The claim reads ``disabled_at`` after it locks the ``install``
        row, so a disable that committed before it keeps the job queued for
        the fail of ADR 0143."""
        store = memory_store()
        with web_app(tiers, store) as client:
            held = holder(store)
            act_as(client, store, "bob")
            run = analyze(client)
        write(
            store,
            update(accounts_table)
            .where(accounts_table.c.owner_id == "bob")
            .values(disabled_at=new_record().created_at),
        )
        end(store, held)
        assert in_thread(store.claim(1, "web", pass_over=None)) is None
        with web_app(tiers, store):
            failed = in_thread(store.get(run))
        assert (failed.status, failed.error, failed.measured_tokens) == (
            "failed",
            ACCOUNT_DISABLED_MESSAGE,
            0,
        )


class TestV1:
    def test_a_job_over_the_limit_is_201_queued_and_starts_when_a_place_is_free(
        self, monkeypatch
    ):
        monkeypatch.setattr(job_answers, "CLAIM_SECONDS", 0.05)
        store = memory_store("alice")
        client, _ = make_client(store=store, install_running_jobs=1)
        with client:
            held = holder(store)
            answer = client.post("/v1/jobs", json=submission(), headers=auth())
            assert answer.status_code == 201, answer.text
            job = answer.json()["job_id"]
            assert answer.json()["status"] == "queued"
            assert in_thread(store.get(job)).surface == "v1"
            assert (
                client.get(f"/v1/jobs/{job}", headers=auth()).json()["status"]
                == "queued"
            )
            end(store, held)
            assert wait_until_ended(store, job).status == "completed"

    def test_the_end_of_a_job_starts_the_oldest_waiting_job_at_once(self, monkeypatch):
        # Only the wake of the end can start the second job inside the test.
        monkeypatch.setattr(job_answers, "CLAIM_SECONDS", 3600)
        store = memory_store("alice", "bob")
        client, _ = make_client(store=store, install_running_jobs=1)
        with client:
            holder(store)
            first, waiting = [
                client.post("/v1/jobs", json=submission(), headers=auth(token)).json()[
                    "job_id"
                ]
                for token in ("alice-token", "bob-token")
            ]
        # The restart fails the holder's job, and its first pass claims the
        # one free place. A submitted job runs in its request, so only a
        # claimed job runs while the test reads the queue.
        runner = GatedRunner()
        client, _ = make_client(runner=runner, store=store, install_running_jobs=1)
        with client:
            assert in_thread(store.get(first)).started_at is not None
            assert in_thread(store.get(waiting)).started_at is None
            runner.gate.set()
            assert wait_until_ended(store, first).status == "completed"
            assert wait_until_ended(store, waiting).status == "completed"

    def test_one_pass_starts_a_waiting_job_for_each_free_place(self, monkeypatch):
        # Only the pass at the start can start the jobs inside the test.
        monkeypatch.setattr(job_answers, "CLAIM_SECONDS", 3600)
        store = memory_store("alice", "bob")
        client, _ = make_client(store=store, install_running_jobs=2)
        with client:
            holder(store)
            holder(store, "carol")
            waiting = [
                client.post("/v1/jobs", json=submission(), headers=auth(token)).json()[
                    "job_id"
                ]
                for token in ("alice-token", "bob-token")
            ]
        assert [in_thread(store.get(job)).status for job in waiting] == ["queued"] * 2
        # The restart fails each holder's job, which no task runs, and so
        # frees two places for one pass.
        client, _ = make_client(store=store, install_running_jobs=2)
        with client:
            for job in waiting:
                assert wait_until_ended(store, job).status == "completed"

    @pytest.mark.parametrize("token", ["alice-token"])
    def test_an_account_limit_refuses_before_the_queue(self, token):
        store = memory_store("alice")
        client, _ = make_client(store=store, max_active_jobs=1, install_running_jobs=1)
        with client:
            holder(store)
            holder(store, "alice")
            answer = client.post("/v1/jobs", json=submission(), headers=auth(token))
        assert answer.status_code == 429, answer.text


def set_limits(client, owner_id: str, **limits):
    return client.put(f"/accounts/{owner_id}/limits", json=limits, headers=SAME_ORIGIN)


#: The scripts of the web app.
STATIC = REPO_ROOT / "webapp/static"


class TestALimitOverrideOnThePage:
    def test_the_page_has_one_field_for_each_limit(self):
        """The table ``limitFields`` of the page of one account names each
        limit of a Limit Override, so a save sends each limit."""
        script = (STATIC / "account.js").read_text(encoding="utf-8")
        table = script[script.index("const limitFields = {") :]
        table = table[: table.index("};")]
        assert set(re.findall(r"(\w+): \"limit-", table)) == set(
            LimitOverride.model_fields
        )

    def test_an_administrator_sets_and_clears_it_with_an_audit_record(self, web):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        client.cookies.set(SESSION_COOKIE, admin)
        assert set_limits(client, "bob", max_running_jobs=5).json() == {"changed": True}
        detail = client.get("/accounts/bob/detail").json()
        assert detail["limits"] == {
            "max_jobs_per_window": None,
            "max_tokens_per_window": None,
            "max_running_jobs": 5,
            "max_kept_jobs": None,
        }
        assert detail["limit_ranges"] == {
            "max_jobs_per_window": {"min": 1, "max": 100_000},
            "max_tokens_per_window": {"min": 1, "max": 10**12},
            "max_running_jobs": {"min": 1, "max": 100},
            "max_kept_jobs": {"min": 1, "max": MAX_KEPT_JOBS},
        }
        assert "limits_changed" in events(store)
        assert set_limits(client, "bob").json() == {"changed": True}
        assert (
            client.get("/accounts/bob/detail").json()["limits"]["max_running_jobs"]
            is None
        )

    @pytest.mark.parametrize(
        "body",
        [
            {"max_running_jobs": 0},
            {"max_running_jobs": 101},
            {"max_kept_jobs": "5"},
            {"global_max_tokens_per_window": 10},
        ],
    )
    def test_a_value_out_of_its_range_is_refused(self, web, body):
        client, store = web
        admin = client.cookies[SESSION_COOKIE]
        act_as(client, store, "bob")
        client.cookies.set(SESSION_COOKIE, admin)
        refused = client.put("/accounts/bob/limits", json=body, headers=SAME_ORIGIN)
        assert refused.status_code == 400, refused.text
        assert "leave the field empty for the install value" in refused.text
        assert "limits_changed" not in events(store)

    def test_an_unknown_account_is_404(self, web):
        client, _ = web
        assert set_limits(client, "nobody", max_running_jobs=2).status_code == 404

    def test_a_member_cannot_set_one(self, web):
        client, store = web
        act_as(client, store, "bob")
        refused = set_limits(client, "bob", max_running_jobs=50)
        assert refused.status_code == 403, refused.text


class TestTheCountBound:
    """The web app keeps ``max_jobs`` jobs of each account, counts only its
    own jobs, and a Limit Override replaces the number (ADR 0142)."""

    def test_it_counts_only_web_jobs_and_an_override_replaces_it(self, tiers):  # noqa: F811
        store = memory_store()
        app = create_app(startup_for(tiers), Workspace(store=store, max_jobs=2))
        with TestClient(app, base_url=SECURE) as client:
            v1_job = terminal_v1(store, "operator")
            first, second, third = (finished(client, store) for _ in range(3))
            assert held_ids(store) == {v1_job, second, third}
            assert in_thread(store.get(first)) is None
            made = in_thread(
                store.account_tables.accounts.set_limits(
                    "operator", LimitOverride(max_kept_jobs=3), actor=Actor()
                )
            )
            assert made
            fourth = finished(client, store)
            assert held_ids(store) == {v1_job, second, third, fourth}

    def test_two_submissions_at_once_keep_the_bound(self):
        """Each submission of one account waits until the submission before
        it releases the lock of the account, so two cannot both count the
        same free place."""
        store = memory_store()
        workspace = Workspace(store=store, max_jobs=2)
        contended = asyncio.Event()

        class ObservedLock(asyncio.Lock):
            async def acquire(self) -> Literal[True]:
                if self.locked():
                    contended.set()
                return await super().acquire()

        workspace._account_locks = defaultdict(ObservedLock)
        first = new_record("operator")
        for status in ("running", "rejected"):
            first.transition(status)
        in_thread(admit(store, first))

        async def submit(inside: asyncio.Event, other: asyncio.Event) -> None:
            async with workspace.make_room(None, "operator"):
                inside.set()
                waits = [
                    asyncio.create_task(event.wait()) for event in (other, contended)
                ]
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                for wait in waits:
                    wait.cancel()
                await admit(store, new_record("operator"))

        async def both() -> None:
            one, two = asyncio.Event(), asyncio.Event()
            # The timeout fails the test when a submission waits for the lock forever.
            await asyncio.wait_for(
                asyncio.gather(submit(one, two), submit(two, one)), timeout=HANG_SECONDS
            )

        asyncio.run(both())
        assert len(held_ids(store)) == 2
        assert in_thread(store.get(first.id)) is None


def finished(client, store) -> str:
    """A web job of the client's account, run to its end."""
    run = analyze(client)
    wait_until_ended(store, run)
    return run


def terminal_v1(store, owner: str) -> str:
    """A finished job of ``owner`` that ``/v1`` submitted."""
    record = new_record(owner)
    record.surface = "v1"
    record.transition("running")
    record.transition("rejected")
    in_thread(admit(store, record))
    return record.id


def held_ids(store) -> set[str]:
    return {job.id for job in in_thread(store.owned_jobs("operator"))}


class TestRetention:
    def test_the_age_bound_deletes_no_control_and_no_owner_file(self, tiers):  # noqa: F811
        """Controls and Owner Files never expire (ADR 0142): the sweep reads
        only jobs."""
        from tests.test_job_store import add, save

        store = memory_store()
        file, _ = add(store, "bob")
        held = save(store, "bob")
        old = datetime.now(UTC) - timedelta(days=400)
        write(store, update(owner_files_table).values(created_at=old))
        write(store, update(controls_table).values(updated_at=old))
        paused = new_record("bob")
        paused.transition("running")
        paused.transition("awaiting-answers")
        in_thread(admit(store, paused))
        write(store, update(jobs_table).values(updated_at=old))
        in_thread(expire_jobs(store, 1, asyncio.Event()))
        assert in_thread(store.get(paused.id)) is None
        assert [item.id for item in in_thread(store.owned_files("bob"))] == [file.id]
        listed = in_thread(store.list_controls("bob"))
        assert [item.document.id for item in listed] == [held.document.id]
