"""Session workspace boundaries, using only the offline engine fixture."""

import asyncio
import logging
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from katra.budgets import MAX_KEPT_JOBS
from katra.jobs import JobRecord
from katra.sources import MAX_SYSTEM_NAME_CHARS, Source
from katra.sql_store import sessions as sessions_table
from tests import test_webapp_questions as web
from tests.factories import (
    HANG_SECONDS,
    in_thread,
    memory_store,
    sample_selection,
    seed_login,
)
from tests.test_login import write
from tests.test_webapp import BREAKOUT, LOOPBACK, SAME_ORIGIN, posted
from webapp.login import SESSION_COOKIE
from webapp.progress import STEP_WORDS, run_stages
from webapp.workspace import UNNAMED_JOB_NAME, Workspace

tiers = web.tiers


@pytest.mark.parametrize(
    "name",
    [
        "x" * (MAX_SYSTEM_NAME_CHARS + 1),
        "Orders\nforged line",
        "Orders\u202egnirdrO",
        [],
        42,
    ],
)
def test_invalid_names_do_not_claim_a_run(tiers, name):
    """A name the shared rule refuses, or one that is not text, starts nothing.

    A blank or absent name is not here: the rule reads it as no name, and
    ``tests/test_system_name_readers.py`` holds that against the other doors.
    """
    with web.client_for(tiers, web.PausingRunner()) as client:
        response = client.post(
            "/analyze", json=posted("System") | {"name": name}, headers=SAME_ORIGIN
        )
        assert response.status_code == 400
        assert client.get("/workspace/runs").json() == []


def test_reopen_keeps_questions_revision_and_related_report(tiers):
    with web.client_for(tiers, web.PausingRunner()) as client:
        response = client.post(
            "/analyze",
            json=posted("Private system description")
            | {"name": BREAKOUT, "questions": True},
            headers=SAME_ORIGIN,
        )
        run = response.json()["run"]
        paused = web.shown_list(client, run)
        listing = client.get("/workspace/runs")
        assert "no-store" in listing.headers["cache-control"]
        assert "Private system description" not in listing.text
        assert listing.json()[0]["name"] == BREAKOUT
        assert listing.json()[0]["created_at"]
        detail = client.get(f"/workspace/runs/{run}").json()
        assert detail["questions"] == paused
        assert detail["description"] == "Private system description"
        saved = client.post(
            f"/answer/{run}",
            json={"save": True, "links": [web.LINK], "revision": 0},
            headers=SAME_ORIGIN,
        )
        assert saved.status_code == 200
        assert client.get(f"/workspace/runs/{run}").json()["questions"]["revision"] == 1
        resumed = client.post(
            f"/answer/{run}", json={"links": [], "revision": 1}, headers=SAME_ORIGIN
        )
        child = resumed.json()["run"]
        client.get(f"/events/{child}")
        rows = client.get("/workspace/runs").json()
        assert len(rows) == 1
        assert rows[0]["name"] == BREAKOUT
        report = rows[0]["reports"][0]
        assert set(report) == {"run", "name", "generated_at", "frameworks"}
        assert report["run"] == child
        assert report["name"] == BREAKOUT
        assert report["generated_at"]
        assert client.get(f"/workspace/runs/{run}").json()["run"] == child


def test_workspace_missing_run_and_cross_origin_write(tiers):
    with web.client_for(tiers, web.PausingRunner()) as client:
        assert client.get("/workspace/runs/missing").status_code == 404
        assert (
            client.post(
                "/analyze", json=posted("System") | {"name": "Name"}
            ).status_code
            == 403
        )
        assert client.get("/workspace/runs").json() == []


def test_a_run_in_progress_answers_with_its_progress_line_on_each_read(tiers):
    runner = web.HeldAfterExtract()
    with web.client_for(tiers, runner) as client:
        body = posted("A web app talks to a database.") | {"questions": True}
        run = client.post("/analyze", json=body, headers=SAME_ORIGIN).json()["run"]
        deadline = time.monotonic() + HANG_SECONDS
        while not (detail := client.get(f"/workspace/runs/{run}").json())["progress"][
            "seq"
        ]:
            assert time.monotonic() < deadline, detail
            time.sleep(0.01)
        line = detail["progress"]
        assert line == {
            "stage": 1,
            "count": len(run_stages("to-questions", assertion_pass=True)),
            "words": STEP_WORDS["extract"]["to-questions"],
            "seq": line["seq"],
        }
        again = client.get(f"/workspace/runs/{run}").json()
        assert again["progress"] == line, "A read must not consume progress"
        runner.release.set()
        client.get(f"/events/{run}")
        assert "progress" not in client.get(f"/workspace/runs/{run}").json()


TITLE = "My orders board"


def _workspace_client(tiers, runner=None):
    from webapp.workspace import Workspace

    workspace = Workspace(store=memory_store())
    runner = web.PausingRunner() if runner is None else runner
    client = TestClient(
        web.app_for(tiers, runner, workspace=workspace), base_url=LOOPBACK
    )
    return client, workspace


def _paused_with_child(client) -> tuple[str, str]:
    """A paused run, and the Resumed Job its continue started, run to its end."""
    paused = web._paused(client)
    resumed = client.post(
        f"/answer/{paused}", json={"links": [], "revision": 0}, headers=SAME_ORIGIN
    )
    assert resumed.status_code == 200, resumed.text
    child = resumed.json()["run"]
    assert web.ran(client, child) == "completed"
    return paused, child


def _rename(client, run: str, title, headers=SAME_ORIGIN):
    return client.put(
        f"/workspace/runs/{run}/title", json={"title": title}, headers=headers
    )


class TestTheDelete:
    def test_it_removes_every_job_of_the_analysis(self, tiers, caplog):
        client, _ = _workspace_client(tiers)
        with client:
            paused, child = _paused_with_child(client)
            other = web._completed(client)
            with caplog.at_level(logging.INFO, logger="katra.store_backends"):
                deleted = client.delete(
                    f"/workspace/runs/{paused}", headers=SAME_ORIGIN
                )
            assert deleted.status_code == 204, deleted.text
            assert [run["run"] for run in client.get("/workspace/runs").json()] == [
                other
            ]
            assert client.get(f"/workspace/runs/{child}").status_code == 404
            assert client.get(f"/report/{child}").status_code == 404
        assert [line.split()[2] for line in caplog.messages] == [child, paused]
        assert all("cause owner" in line for line in caplog.messages)

    def test_it_keeps_each_jobs_usage_row(self, tiers):
        client, workspace = _workspace_client(tiers)
        with client:
            run = web._completed(client)
            assert (
                client.delete(f"/workspace/runs/{run}", headers=SAME_ORIGIN).status_code
                == 204
            )
        assert run in asyncio.run(usage_ids(workspace.store))

    def test_it_deletes_a_paused_analysis(self, tiers):
        client, _ = _workspace_client(tiers)
        with client:
            paused = web._paused(client)
            assert (
                client.delete(
                    f"/workspace/runs/{paused}", headers=SAME_ORIGIN
                ).status_code
                == 204
            )
            assert client.get("/workspace/runs").json() == []

    def test_it_refuses_an_analysis_that_runs_and_deletes_nothing(self, tiers):
        from tests.test_webapp_store import queued_run

        client, workspace = _workspace_client(tiers)
        with client:
            web._completed(client)
            queued = queued_run(workspace.store)
            refused = client.delete(f"/workspace/runs/{queued}", headers=SAME_ORIGIN)
            assert refused.status_code == 409, refused.text
            assert queued in {
                run["run"] for run in client.get("/workspace/runs").json()
            }

    def test_a_missing_run_and_a_cross_origin_delete_change_nothing(self, tiers):
        client, _ = _workspace_client(tiers)
        with client:
            run = web._completed(client)
            assert (
                client.delete(
                    "/workspace/runs/job-missing", headers=SAME_ORIGIN
                ).status_code
                == 404
            )
            assert client.delete(f"/workspace/runs/{run}").status_code == 403
            assert (
                client.delete(f"/workspace/runs/{run}", headers=CROSS_SITE).status_code
                == 403
            )
            assert [item["run"] for item in client.get("/workspace/runs").json()] == [
                run
            ]


CROSS_SITE = {"Sec-Fetch-Site": "cross-site"}


def _stop(client, run: str, headers=SAME_ORIGIN):
    return client.post(f"/workspace/runs/{run}/stop", headers=headers)


class TestTheStop:
    def test_it_stops_a_running_analysis(self, tiers):
        from tests.test_jobs import HangingRunner

        runner = HangingRunner()
        client, workspace = _workspace_client(tiers, runner)
        with client:
            run = web.start(client, questions=False)
            stopped = _stop(client, run)
            assert stopped.status_code == 204, stopped.text
            assert runner.cancelled
            assert web.ran(client, run) == "stopped"
            assert "event: stopped" in client.get(f"/events/{run}").text
            assert client.get("/workspace/runs").json()[0]["status"] == "stopped"
            # A stopped analysis holds no slot, so a new one starts.
            second = web.start(client, questions=False)
            assert _stop(client, second).status_code == 204
        assert not workspace._runs

    def test_it_refuses_an_analysis_that_does_not_run(self, tiers):
        from tests.test_webapp_store import queued_run

        client, workspace = _workspace_client(tiers)
        with client:
            done = web._completed(client)
            assert _stop(client, done).status_code == 409
            # A job that no run of this process holds cannot be stopped here.
            queued = queued_run(workspace.store)
            assert _stop(client, queued).status_code == 409

    def test_a_missing_run_and_a_cross_origin_stop_change_nothing(self, tiers):
        from tests.test_jobs import HangingRunner

        client, _ = _workspace_client(tiers, HangingRunner())
        with client:
            run = web.start(client, questions=False)
            assert _stop(client, "job-missing").status_code == 404
            assert _stop(client, run, headers={}).status_code == 403
            assert _stop(client, run, headers=CROSS_SITE).status_code == 403
            assert client.get("/workspace/runs").json()[0]["status"] == "running"
            assert _stop(client, run).status_code == 204


class TestAnotherAccountsRunFromAStaleSession:
    """An administrator whose login is older than the recent-login window
    stops another account's running analysis, because a running job spends
    paid model calls until it ends (ADR 0152). Each other change of that
    analysis needs a recent login (ADR 0139)."""

    def run_of_another_account(self, client) -> str:
        """A running analysis of the client's account. The client's cookie
        then holds a stale administrator Session of a second account."""
        run = web.start(client, questions=False)
        accounts = client.app.state.access.tables.accounts
        client.cookies.set(
            SESSION_COOKIE, in_thread(seed_login(accounts, "second-administrator"))
        )
        write(
            accounts,
            update(sessions_table).values(
                login_at=datetime.now(UTC) - timedelta(minutes=20)
            ),
        )
        return run

    def test_the_stop_works(self, tiers):
        from tests.test_jobs import HangingRunner

        client, workspace = _workspace_client(tiers, HangingRunner())
        with client:
            run = self.run_of_another_account(client)
            stopped = _stop(client, run)
            assert stopped.status_code == 204, stopped.text
            assert asyncio.run(workspace.store.get(run)).status == "stopped"

    @pytest.mark.parametrize(
        ("method", "tail", "body"),
        [("PUT", "/title", {"title": "Renamed"}), ("DELETE", "", None)],
    )
    def test_a_rename_and_a_delete_are_refused(self, tiers, method, tail, body):
        from tests.test_jobs import HangingRunner

        client, workspace = _workspace_client(tiers, HangingRunner())
        with client:
            run = self.run_of_another_account(client)
            refused = client.request(
                method, f"/workspace/runs/{run}{tail}", json=body, headers=SAME_ORIGIN
            )
            assert (refused.status_code, refused.json()["reason"]) == (
                401,
                "reauth-required",
            )
            # The runner task sets "running" on its own schedule.
            job = asyncio.run(workspace.store.get(run))
            assert job.status in ("queued", "running")
            assert job.title is None


class TestTheTitle:
    def test_it_names_the_analysis_and_a_blank_title_removes_it(self, tiers):
        client, workspace = _workspace_client(tiers)
        with client:
            paused, child = _paused_with_child(client)
            renamed = _rename(client, child, f"  {TITLE}  ")
            assert renamed.status_code == 200, renamed.text
            assert renamed.json() == {"title": TITLE}
            [row] = client.get("/workspace/runs").json()
            assert (row["name"], row["title"]) == (TITLE, TITLE)
            assert {report["name"] for report in row["reports"]} == {TITLE}
            assert client.get(f"/workspace/runs/{child}").json()["name"] == TITLE
            for job in (paused, child):
                assert asyncio.run(workspace.store.get(job)).title == TITLE
            assert _rename(client, paused, "   ").json() == {"title": None}
            [row] = client.get("/workspace/runs").json()
            assert (row["name"], row["title"]) == (UNNAMED_JOB_NAME, None)

    def test_it_moves_no_revision(self, tiers):
        client, workspace = _workspace_client(tiers)
        with client:
            paused = web._paused(client)
            before = asyncio.run(workspace.store.get(paused))
            assert _rename(client, paused, TITLE).status_code == 200
            after = asyncio.run(workspace.store.get(paused))
            assert (after.revision, after.updated_at) == (
                before.revision,
                before.updated_at,
            )
            saved = client.post(
                f"/answer/{paused}",
                json={"save": True, "links": [web.LINK], "revision": before.revision},
                headers=SAME_ORIGIN,
            )
            assert saved.status_code == 200, saved.text

    def test_a_resumed_job_and_an_amendment_copy_it(self, tiers):
        client, workspace = _workspace_client(tiers, web.PausingRunner(catalog=False))
        with client:
            paused = web._paused(client)
            assert _rename(client, paused, TITLE).status_code == 200
            amended = client.post(
                f"/amend/{paused}",
                json={"text": web.AMENDMENT, "revision": 0},
                headers=SAME_ORIGIN,
            )
            amendment = amended.json()["run"]
            assert web.ran(client, amendment) == "awaiting-answers"
            resumed = client.post(
                f"/answer/{amendment}",
                json={"links": [], "revision": 0},
                headers=SAME_ORIGIN,
            )
            child = resumed.json()["run"]
            web.ran(client, child)
            for job in (amendment, child):
                assert asyncio.run(workspace.store.get(job)).title == TITLE

    def test_it_stays_when_the_root_job_is_deleted(self, tiers):
        client, workspace = _workspace_client(tiers)
        with client:
            paused, child = _paused_with_child(client)
            assert _rename(client, child, TITLE).status_code == 200
            owner = asyncio.run(workspace.store.get(paused)).owner_id
            assert isinstance(asyncio.run(workspace.store.delete(paused, owner)), int)
            [row] = client.get("/workspace/runs").json()
            assert row["name"] == TITLE

    def test_the_report_keeps_its_system_name(self, tiers):
        client, _ = _workspace_client(tiers)
        with client:
            started = client.post(
                "/analyze",
                json=posted("A web app.") | {"name": "Orders API"},
                headers=SAME_ORIGIN,
            )
            run = started.json()["run"]
            web.ran(client, run)
            assert _rename(client, run, TITLE).status_code == 200
            page = client.get(f"/report/{run}").text
        assert "Orders API" in page
        assert TITLE not in page

    @pytest.mark.parametrize(
        ("body", "status", "message"),
        [
            (
                {"title": "x" * (MAX_SYSTEM_NAME_CHARS + 1)},
                422,
                f"The title exceeds {MAX_SYSTEM_NAME_CHARS} characters.",
            ),
            ({"title": "a\nb"}, 422, "The title carries a line break."),
            ({"title": 42}, 400, None),
            ({}, 400, None),
            ([], 400, None),
        ],
    )
    def test_a_refused_title_keeps_the_old_one(self, tiers, body, status, message):
        """A title the name rule refuses answers 422 with the rule's reason
        (#2008). A body with no text title answers 400."""
        client, _ = _workspace_client(tiers)
        with client:
            run = web._completed(client)
            assert _rename(client, run, TITLE).status_code == 200
            refused = client.put(
                f"/workspace/runs/{run}/title", json=body, headers=SAME_ORIGIN
            )
            assert refused.status_code == status, refused.text
            if message is not None:
                assert refused.json()["message"] == message
            assert client.get("/workspace/runs").json()[0]["title"] == TITLE

    def test_a_titled_row_keeps_the_system_name_for_the_filter(self, tiers):
        """The filter reads the system name that a title hides (#2008)."""
        client, _ = _workspace_client(tiers)
        with client:
            started = client.post(
                "/analyze",
                json=posted("A web app talks to a database.")
                | {"questions": False, "name": "Orders"},
                headers=SAME_ORIGIN,
            )
            run = started.json()["run"]
            assert web.ran(client, run) == "completed"
            assert _rename(client, run, TITLE).status_code == 200
            [row] = client.get("/workspace/runs").json()
            assert (row["name"], row["system_name"]) == (TITLE, "Orders")

    def test_a_missing_run_and_a_cross_origin_rename_change_nothing(self, tiers):
        client, _ = _workspace_client(tiers)
        with client:
            run = web._completed(client)
            assert _rename(client, "job-missing", TITLE).status_code == 404
            assert _rename(client, run, TITLE, headers={}).status_code == 403
            assert _rename(client, run, TITLE, headers=CROSS_SITE).status_code == 403
            assert client.get("/workspace/runs").json()[0]["title"] is None


class AdmitsAChildOnDelete:
    """A store that admits a follow-up of a job when the route deletes that
    job, as an answer in another tab would between the route's check and its
    delete."""

    def __init__(self, store) -> None:
        self._store = store
        self.child: str | None = None

    def __getattr__(self, name: str):
        return getattr(self._store, name)

    async def delete(self, job_id, owner_id, **cutoff):
        from tests.factories import SEEDING_BUDGET
        from tests.test_job_store import follow_up

        if self.child is None:
            child = follow_up(job_id).model_copy(update={"owner_id": owner_id})
            admission = await self._store.reserve(
                child, ceiling=100, budget=SEEDING_BUDGET, places=100
            )
            assert admission.outcome == "admitted", admission
            self.child = child.id
        return await self._store.delete(job_id, owner_id, **cutoff)


def test_a_child_started_during_the_delete_keeps_the_analysis(tiers):
    """The store keeps a parent whose child is in flight (ADR 0107), so the
    route answers 409 and the analysis stays whole."""
    from webapp.workspace import Workspace

    store = AdmitsAChildOnDelete(memory_store())
    client = TestClient(
        web.app_for(tiers, web.PausingRunner(), workspace=Workspace(store=store)),
        base_url=LOOPBACK,
    )
    with client:
        run = web._completed(client)
        refused = client.delete(f"/workspace/runs/{run}", headers=SAME_ORIGIN)
        assert refused.status_code == 409, refused.text
        assert refused.json()["deleted"] == []
        [row] = client.get("/workspace/runs").json()
        assert row["run"] == store.child
        assert asyncio.run(store.get(run)) is not None


class RefusesTheSecondDelete:
    """A store that keeps the second job the route deletes, as a child that
    an answer in another tab started would (ADR 0107)."""

    def __init__(self, store) -> None:
        self._store = store
        self._calls = 0

    def __getattr__(self, name: str):
        return getattr(self._store, name)

    async def delete(self, job_id, owner_id, **cutoff):
        from katra.jobs import DeleteRefusal

        self._calls += 1
        if self._calls == 2:
            return DeleteRefusal("child", "job-elsewhere")
        return await self._store.delete(job_id, owner_id, **cutoff)


def test_a_refusal_partway_names_the_jobs_the_route_deleted(tiers):
    """The jobs deleted before a refusal stay deleted, and the 409 names them."""
    from webapp.workspace import Workspace

    store = RefusesTheSecondDelete(memory_store())
    client = TestClient(
        web.app_for(tiers, web.PausingRunner(), workspace=Workspace(store=store)),
        base_url=LOOPBACK,
    )
    with client:
        paused, child = _paused_with_child(client)
        refused = client.delete(f"/workspace/runs/{paused}", headers=SAME_ORIGIN)
        assert refused.status_code == 409, refused.text
        assert refused.json()["deleted"] == [child]
        assert "deleted 1 of its jobs" in refused.json()["message"]
        assert asyncio.run(store.get(child)) is None
        assert asyncio.run(store.get(paused)) is not None


async def usage_ids(store) -> set[str]:
    """The job ID of each usage row that ``store`` keeps."""
    from sqlalchemy import select

    from katra.sql_store import usage_rows

    async with store._transaction() as connection:
        return set((await connection.execute(select(usage_rows.c.job_id))).scalars())


class _CountingStore:
    """The three reads that group the jobs of one owner, each counted."""

    def __init__(self, records):
        self.records = {record.id: record for record in records}
        self.reads = Counter()

    async def owned_jobs(self, owner_id):
        self.reads["owned_jobs"] += 1
        return list(self.records.values())

    async def owned(self, job_id, owner_id):
        self.reads["owned"] += 1
        return self.records.get(job_id)

    async def resumption(self, job_id, owner_id):
        self.reads["resumption"] += 1


def _chain(length):
    """``length`` jobs of one owner, each the amendment of the one before."""
    records, parent = [], None
    for _ in range(length):
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description("a web app storing orders")],
            frameworks=sample_selection(),
            amends=parent,
            parent_revision=0 if parent else None,
        )
        records.append(record)
        parent = record.id
    return records


class TestTheReadsOfOneAnalysis:
    """The group of a job is the root of its parent chain. The workspace reads
    the parent of each job once, so the reads grow with the kept jobs and not
    with the kept jobs times the depth of a chain."""

    def test_a_chain_at_the_kept_jobs_ceiling_reads_each_parent_once(self):
        records = _chain(MAX_KEPT_JOBS)
        store = _CountingStore(records)
        workspace = Workspace(store=store)

        group = asyncio.run(workspace.analysis(records[-1].id, "alice"))

        assert [record.id for record in group] == [record.id for record in records]
        assert store.reads["resumption"] == MAX_KEPT_JOBS
        assert store.reads["owned_jobs"] == 1
        assert store.reads["owned"] == 1

    def test_a_deleted_parent_still_names_the_root(self):
        first, deleted, last = _chain(3)
        workspace = Workspace(store=_CountingStore([first, last]))

        roots = asyncio.run(workspace.analysis_roots([first, last]))

        assert roots == {first.id: first.id, last.id: deleted.id}
