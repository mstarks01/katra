"""A job that asks questions pauses after its assertion pass and waits (#1252).

With the per-job toggle on, the run stops after the catalog, holds its model
and catalog, and ends in ``awaiting-answers``. The job then waits for a person
for as long as it takes, taking no in-flight slot. Answering it, or asking to
continue without answers, starts a resumed job from what it holds. An
autonomous run, with the toggle off, never pauses.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from katra import extraction_gate, graph
from katra.api import MAX_EVENT_STREAMS_PER_ACCOUNT
from katra.assertions import AssertionRecord
from katra.frameworks import PACKAGES
from katra.jobs import (
    TERMINAL_STATUSES,
    Checkpoint,
    JobRecord,
    PipelineAwaiting,
    Resumption,
    execute_job,
)
from katra.pipeline import AdkPipelineRunner, entry_of
from katra.report import NodeRun
from katra.sources import Source
from tests.factories import (
    DESCRIPTION_TEXT,
    HANG_SECONDS,
    NO_MODEL_NODES,
    WEB_OWNER,
    adk_runner,
    emitted,
    memory_store,
    sample_selection,
    scripted_pipeline,
    valid_model,
)
from tests.memory_job_store import InMemoryJobStore
from tests.test_api import admit, auth, submission
from tests.test_links import catalog_client
from tests.test_resume import (
    LINK,
    PRINCIPAL,
    parent_catalog,
    recorded_entries,
    web_recorded_entries,
)
from tests.test_webapp import (  # noqa: F401
    LOOPBACK,
    SAME_ORIGIN,
    startup_for,
    tiers,
)
from tests.test_webapp_questions import seeded_client, start
from webapp.main import create_app


def asking_job(
    owner_id: str = "alice",
    ask_questions: bool = True,
    resumption: Resumption | None = None,
) -> JobRecord:
    return JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id=owner_id,
        sources=[Source.description(DESCRIPTION_TEXT)],
        frameworks=sample_selection(),
        ask_questions=ask_questions,
        resumption=resumption,
    )


def held() -> Checkpoint:
    return Checkpoint(
        system_model=valid_model(),
        assertions=AssertionRecord(proposed=1, catalog=parent_catalog()),
    )


class TestThePausedRun:
    """The real head-only graph, with scripted models."""

    def test_the_run_stops_after_the_catalog_and_holds_it(self):
        pipeline, _ = scripted_pipeline(
            {
                "extract": emitted(valid_model()),
                graph.ASSERT_NODE: json.dumps({"assertions": []}),
            },
            entry=graph.ENTRY_HEAD_ONLY,
            assertions=True,
        )
        record = asking_job()
        record.transition("running")
        visited: list[str] = []

        async def on_node(node: str) -> None:
            visited.append(node)

        outcome = asyncio.run(adk_runner(pipeline).run(record, on_node))

        assert isinstance(outcome, PipelineAwaiting)
        assert outcome.checkpoint.system_model == extraction_gate.after_gate(
            valid_model()
        )
        assert graph.ASSERT_NODE in visited
        assert graph.PREPARE_NODE not in visited
        assert outcome.nodes

    def test_a_head_with_no_catalog_pass_stops_after_the_gate(self):
        """A deployment that builds no catalog still pauses, for early questions."""
        pipeline, _ = scripted_pipeline(
            {"extract": emitted(valid_model())},
            entry=graph.ENTRY_HEAD_ONLY,
        )
        record = asking_job()
        record.transition("running")
        visited: list[str] = []

        async def on_node(node: str) -> None:
            visited.append(node)

        outcome = asyncio.run(adk_runner(pipeline).run(record, on_node))

        assert isinstance(outcome, PipelineAwaiting)
        assert outcome.checkpoint.system_model == extraction_gate.after_gate(
            valid_model()
        )
        assert outcome.checkpoint.assertions is None
        assert graph.PAUSE_NODE in visited
        assert graph.ASSERT_NODE not in visited
        assert graph.CATALOG_NODE not in visited


class TestTheWait:
    def test_a_paused_run_ends_in_awaiting_answers_with_its_checkpoint(self):
        class Pausing:
            prompt_bounds = NO_MODEL_NODES

            async def run(self, job, on_node):
                return PipelineAwaiting(
                    checkpoint=held(),
                    nodes=[NodeRun(node="extract", model="m", duration_ms=10)],
                )

        store = InMemoryJobStore()
        record = asking_job()
        asyncio.run(admit(store, record))
        asyncio.run(execute_job(store, Pausing(), record.id, deadline_seconds=30))
        waiting = asyncio.run(store.get(record.id))

        assert waiting.status == "awaiting-answers"
        assert waiting.checkpoint == held()
        assert waiting.measured_tokens is not None

    def test_a_waiting_job_is_terminal_and_moves_no_further(self):
        assert "awaiting-answers" in TERMINAL_STATUSES
        record = asking_job()
        record.transition("running")
        record.transition("awaiting-answers")
        with pytest.raises(ValueError):
            record.transition("running")

    def test_a_resumed_job_never_pauses(self):
        resumed = asking_job(
            resumption=Resumption(follow_up=False, parent_id="p", checkpoint=held())
        )
        assert asking_job().pauses()
        assert not resumed.pauses()
        assert not asking_job(ask_questions=False).pauses()


def waiting(store, owner="alice", checkpoint=True) -> str:
    record = asking_job(owner_id=owner)
    record.transition("running")
    record.checkpoint = held() if checkpoint else None
    record.transition("awaiting-answers")
    asyncio.run(admit(store, record))
    return record.id


def web_entries(tiers, catalog: bool) -> tuple[TestClient, list[str]]:  # noqa: F811
    """The web app, and the graph entry that runs each job it starts."""
    client = TestClient(
        create_app(startup_for(tiers, catalog=catalog)), base_url=LOOPBACK
    )
    return client, web_recorded_entries(client)


class TestTheRoutes:
    def test_a_submission_with_questions_runs_the_head_only(self, tiers):  # noqa: F811
        client, entries = web_entries(tiers, catalog=True)
        start(client, questions=True)
        assert entries == [graph.ENTRY_HEAD_ONLY]

    def test_an_autonomous_submission_never_pauses(self):
        client, _ = catalog_client()
        entries = recorded_entries(client)
        client.post("/v1/jobs", json=submission(), headers=auth())
        assert entries == [graph.ENTRY_EXTRACT]

    def test_questions_pause_a_job_where_no_catalog_is_built(self, tiers):  # noqa: F811
        client, entries = web_entries(tiers, catalog=False)
        start(client, questions=True)
        assert entries == [graph.ENTRY_HEAD_ONLY]

    def test_a_waiting_job_serves_its_questions_from_its_checkpoint(
        self,
        tiers,  # noqa: F811
    ):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        response = client.get(f"/workspace/runs/{job}")
        assert response.status_code == 200
        (question,) = response.json()["questions"]["link_questions"]
        assert question["principal"] == "customer accounts"

    def test_answers_resume_a_waiting_job_from_its_checkpoint(
        self,
        tiers,  # noqa: F811
    ):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        entries = web_recorded_entries(client)
        response = client.post(
            f"/answer/{job}",
            json={"links": [LINK.model_dump()], "revision": 0},
            headers=SAME_ORIGIN,
        )
        assert response.status_code == 200, response.text
        child = asyncio.run(store.get(response.json()["run"]))
        assert child.resumption.parent_id == job
        assert child.resumption.checkpoint == held()
        assert entries == [graph.ENTRY_RESUME]

    def test_no_answers_continues_a_waiting_job(self, tiers):  # noqa: F811
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        response = client.post(
            f"/answer/{job}", json={"links": [], "revision": 0}, headers=SAME_ORIGIN
        )
        assert response.status_code == 200, response.text
        child = asyncio.run(store.get(response.json()["run"]))
        assert child.answers.links == ()
        assert [source.kind for source in child.sources] == ["description"]

    def test_a_waiting_job_takes_no_in_flight_slot(self):
        """A person may leave several jobs waiting and still submit."""
        client, store = catalog_client()
        for _ in range(3):
            waiting(store)
        store_ceiling = client.app.state.max_active_jobs
        record = asking_job()
        from tests.test_api import SEEDING_BUDGET

        admission = asyncio.run(
            store.reserve(
                record,
                ceiling=min(store_ceiling, 1),
                budget=SEEDING_BUDGET,
                places=100,
            )
        )
        assert admission.outcome == "admitted"

    @pytest.mark.member
    def test_another_caller_s_waiting_job_is_not_found(self, tiers):  # noqa: F811
        """A member reads only the member's own jobs; an administrator may
        read another account's job (ADR 0145)."""
        client, store = seeded_client(tiers)
        job = waiting(store, owner="bob")
        assert client.get(f"/workspace/runs/{job}").status_code == 404
        answered = client.post(
            f"/answer/{job}", json={"links": [], "revision": 0}, headers=SAME_ORIGIN
        )
        assert answered.status_code == 404


def test_the_link_question_s_principal_is_the_catalog_s():
    """The fixture's principal is the one the paused catalog holds."""
    assert PRINCIPAL in {subject.id for subject in parent_catalog().subjects}


class TestTheEventStreamCap:
    """A stream stays open until its job is terminal, so each app bounds how
    many streams one account holds open (#2504).

    Driven at the ASGI level: the test client waits for a whole body, so it
    cannot hold a stream open. Both disconnect paths are driven, because under
    ASGI 2.4 a disconnect raises before a background task runs.
    """

    @staticmethod
    def queued(store, subject="alice") -> str:
        record = asking_job(owner_id=subject)
        asyncio.run(admit(store, record))
        return record.id

    @staticmethod
    async def open_stream(app, path, headers, spec):
        """Open one stream; return its status, its first body, a way to
        leave, and its task."""
        started, gone = asyncio.Event(), asyncio.Event()
        status, body = [], []
        requested = False

        async def receive():
            nonlocal requested
            if not requested:
                requested = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            # A server of ASGI 2.4 raises on a send after the client left; an
            # older server drops the message.
            if gone.is_set():
                if spec == "2.4":
                    raise OSError("the client left")
                return
            if message["type"] == "http.response.start":
                status.append(message["status"])
            elif not started.is_set():
                body.append(message.get("body", b""))
                started.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": spec},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 1),
            "server": ("localhost", 8000),
        }
        task = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(started.wait(), HANG_SECONDS)
        return status[0], body[0], gone, task

    async def cap_holds(self, app, mine, theirs, spec):
        """Fill the cap with ``mine``, see the next stream refused and one of
        ``theirs`` served; then leave each stream and fill the cap again."""
        path, headers = mine
        held = [
            await self.open_stream(app, path, headers, spec)
            for _ in range(MAX_EVENT_STREAMS_PER_ACCOUNT)
        ]
        assert [status for status, _, _, _ in held] == [200] * len(held)
        refused, words, _, done = await self.open_stream(app, path, headers, spec)
        assert refused == 429
        await asyncio.wait_for(done, HANG_SECONDS)
        assert (
            f"{MAX_EVENT_STREAMS_PER_ACCOUNT} event streams are open" in words.decode()
        )
        other = await self.open_stream(app, *theirs, spec)
        assert other[0] == 200
        await self.leave([*held, other])
        again = [
            await self.open_stream(app, path, headers, spec)
            for _ in range(MAX_EVENT_STREAMS_PER_ACCOUNT)
        ]
        assert [status for status, _, _, _ in again] == [200] * len(again)
        await self.leave(again)

    @staticmethod
    async def leave(streams):
        for _, _, gone, stream in streams:
            gone.set()
            # Under ASGI 2.4 the closing frame goes to a client that left,
            # and a server handles the disconnect that raises.
            with contextlib.suppress(ClientDisconnect, OSError):
                await asyncio.wait_for(stream, HANG_SECONDS)

    @pytest.mark.parametrize("spec", ["2.0", "2.4"])
    def test_a_subject_past_the_cap_is_refused_and_every_slot_comes_back(self, spec):
        client, store = catalog_client()
        mine = self.queued(store)
        theirs = self.queued(store, subject="bob")

        def stream(job, token):
            path = f"/v1/jobs/{job}/events"
            bearer = f"Bearer {token}".encode()
            return path, [(b"host", b"testserver"), (b"authorization", bearer)]

        asyncio.run(
            self.cap_holds(
                client.app,
                stream(mine, "alice-token"),
                stream(theirs, "bob-token"),
                spec,
            )
        )

    @pytest.mark.parametrize("spec", ["2.0", "2.4"])
    @pytest.mark.parametrize("read", ["own", "other"])
    def test_a_web_account_past_the_cap_is_refused_and_every_slot_comes_back(
        self,
        spec,
        read,
        tiers,  # noqa: F811
    ):
        """The web app's stream takes a slot of the caller's account, as the
        ``/v1`` stream does (#2504). An administrator who reads Bob's job
        takes its own slots, so Bob still opens a stream of his job."""
        from tests.factories import in_thread, seed_login
        from webapp.login import SESSION_COOKIE
        from webapp.workspace import Workspace

        store = memory_store()
        app = create_app(startup_for(tiers), Workspace(store=store))
        with TestClient(app, base_url=LOOPBACK) as client:
            mine = self.queued(store, subject=WEB_OWNER)
            theirs = self.queued(store, subject="bob")
            bob = in_thread(seed_login(store.account_tables.accounts, "bob"))

            def stream(job, token):
                cookie = f"{SESSION_COOKIE}={token}".encode()
                return f"/events/{job}", [
                    (b"host", b"localhost:8000"),
                    (b"cookie", cookie),
                ]

            client.portal.call(
                self.cap_holds,
                app,
                stream(
                    mine if read == "own" else theirs, client.cookies[SESSION_COOKIE]
                ),
                stream(theirs, bob),
                spec,
            )


class TestThePausePathIsCertified:
    """The gate checks the head's nodes against the manifest, and a waiting job
    asks the gate before it serves its questions (#1294, item 1)."""

    FP = "a" * 64

    def gate(self, blessed=(), require_certified=True):
        from katra.certification import (
            MANIFEST_VERSION,
            BlessedManifest,
            CertificationGate,
        )

        return CertificationGate(
            manifest=BlessedManifest(
                version=MANIFEST_VERSION,
                tiers={"base": frozenset(blessed), "strong": frozenset(blessed)},
            ),
            binding_of=lambda _node: "base",
            require_certified=require_certified,
        )

    def paused(self, gate):
        pipeline, _ = scripted_pipeline(
            {
                "extract": emitted(valid_model()),
                graph.ASSERT_NODE: json.dumps({"assertions": []}),
            },
            entry=graph.ENTRY_HEAD_ONLY,
            assertions=True,
        )
        record = asking_job()
        record.transition("running")

        async def on_node(node: str) -> None:
            del node

        runner = AdkPipelineRunner(pipeline, certification=gate)
        return asyncio.run(runner.run(record, on_node))

    def test_the_head_is_certified_at_the_pause(self):
        outcome = self.paused(self.gate())
        assert isinstance(outcome, PipelineAwaiting)
        assert outcome.certification is not None
        assert not outcome.certification.certified
        head = {node.node for node in outcome.certification.uncertified}
        assert head == {graph.EXTRACT_NODE, graph.ASSERT_NODE}

    def test_a_head_the_manifest_blesses_is_certified(self):
        first = self.paused(self.gate())
        blessed = {node.fingerprint for node in first.certification.uncertified}
        outcome = self.paused(self.gate(blessed))
        assert outcome.certification.certified
        assert outcome.certification.complete

    @pytest.mark.parametrize("parent_certified", [True, False])
    def test_a_resumed_run_answers_for_its_parent_too(self, parent_certified):
        from katra.certification import CertifyResult, UncertifiedNode

        pipeline, _ = scripted_pipeline({}, entry=graph.ENTRY_RESUME)
        parent = (
            CertifyResult(certified=True)
            if parent_certified
            else CertifyResult(
                certified=False,
                uncertified=(UncertifiedNode(node="extract", fingerprint=self.FP),),
            )
        )
        job = asking_job(
            ask_questions=False,
            resumption=Resumption(
                follow_up=False,
                parent_id="job-parent",
                checkpoint=held(),
                certification=parent,
            ),
        )
        # The certifier reads a run's node and fingerprint and nothing else.
        runs = [
            NodeRun.model_construct(node=node, execution_fingerprint=self.FP)
            for node in pipeline.node_sampling
        ]
        runner = AdkPipelineRunner(pipeline, certification=self.gate({self.FP}))
        result = runner._certify(job, runs)
        assert result.certified is parent_certified
        assert result.complete

    def test_a_waiting_job_s_questions_and_answers_follow_the_gate(
        self,
        tiers,  # noqa: F811
    ):
        from katra.certification import CertifyResult, UncertifiedNode

        client, store = seeded_client(tiers)
        current = client.app.state.cell.current
        client.app.state.cell.current = replace(
            current, answers=replace(current.answers, gate=self.gate())
        )
        job = waiting(store, owner=WEB_OWNER)
        record = asyncio.run(store.get(job))
        record.certification = CertifyResult(
            certified=False,
            uncertified=(UncertifiedNode(node="extract", fingerprint=self.FP),),
        )
        asyncio.run(store.save(record))
        questions = client.get(f"/workspace/runs/{job}")
        answers = client.post(
            f"/answer/{job}", json={"links": [], "revision": 0}, headers=SAME_ORIGIN
        )
        assert questions.status_code == 409
        assert answers.status_code == 409
        assert "withheld" in questions.json()["message"]

    def test_the_resumed_job_carries_its_parent_s_verdict(self, tiers):  # noqa: F811
        from katra.certification import CertifyResult

        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        record = asyncio.run(store.get(job))
        record.certification = CertifyResult(certified=True)
        asyncio.run(store.save(record))
        response = client.post(
            f"/answer/{job}", json={"links": [], "revision": 0}, headers=SAME_ORIGIN
        )
        assert response.status_code == 200, response.text
        child = asyncio.run(store.get(response.json()["run"]))
        assert child.resumption.certification == CertifyResult(certified=True)


@pytest.mark.parametrize(
    "frameworks", [*((name,) for name in PACKAGES), tuple(PACKAGES)], ids=str
)
def test_the_pause_path_runs_the_graphs_two_sweeps_bless(frameworks):
    """A node's fingerprint binds its graph's instruction digest, so the pause
    path is blessed only by the sweeps whose graphs it runs. Architecture.md
    names them: the paused head is the ``heads`` sweep's graph, and the
    resumed run is the ``analysis`` sweep's."""
    from evals.harness.modes import MODE_ENTRIES

    assert MODE_ENTRIES["heads"] == graph.ENTRY_HEAD_ONLY
    assert entry_of(asking_job()) == graph.ENTRY_HEAD_ONLY
    resumed, _ = scripted_pipeline({}, entry=graph.ENTRY_RESUME, frameworks=frameworks)
    analysed, _ = scripted_pipeline(
        {}, entry=MODE_ENTRIES["analysis"], frameworks=frameworks
    )
    assert resumed.instruction_sha256 == analysed.instruction_sha256
