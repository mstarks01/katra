"""Route contracts for the /v1 job API: auth, ownership, lifecycle, SSE."""

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import ClassVar, get_args
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from katra import api
from katra.api import (
    _REFUSALS,
    BodyLimitMiddleware,
    create_app,
    max_body_bytes,
)
from katra.auth import AuthenticationError
from katra.budgets import BudgetPolicy, estimate
from katra.claims import FrameworkName
from katra.deployment import Deployment
from katra.engine import DEFAULT_CALLER
from katra.errors import MAX_RENDERED_ERRORS, ConfigError
from katra.jobs import (
    JOB_ID_PATTERN,
    RESTART_FAILURE_MESSAGE,
    AdmissionOutcome,
    JobRecord,
    JobStatus,
    NodeCallback,
    PipelineOutcome,
    PipelineRejected,
    RefusalOutcome,
)
from katra.json_shape import MAX_JSON_PARTS
from katra.parsing import ascii_int
from katra.pipeline import AdkPipelineRunner
from katra.principals import Identity
from katra.report import FrameworkSelection, Report
from katra.sources import Source, SourceLimits, render_sources
from katra.store_settings import StoreConfigError
from katra.validation import ValidationIssue
from katra.vendors import ProviderAuthError
from tests.factories import (
    DEFAULT_FRAMEWORKS,
    HANG_SECONDS,
    MISSING_JOB,
    NO_MODEL_NODES,
    SEEDING_BUDGET,
    TOKENS,
    LookupSpy,
    StubPipelineRunner,
    admit,
    assert_each_route_checks_the_job_id,
    identity_for,
    memory_store,
    reading_source,
    sample_selection,
    seed_machine,
    wait_until_ended,
)
from tests.memory_job_store import InMemoryJobStore
from tests.test_deployment import VERTEX_ENV
from tests.test_parsing import ISDIGIT_TRAPS


class FakeVerifier:
    """Each token in :data:`TOKENS` names its ``sub`` under the test issuer."""

    def verify(self, token: str, sources) -> Identity:
        try:
            return identity_for(TOKENS[token])
        except KeyError:
            raise AuthenticationError("invalid or expired credentials") from None


class RejectingRunner:
    prompt_bounds = NO_MODEL_NODES

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        return PipelineRejected(
            issues=[
                ValidationIssue(
                    code="no-trust-zones",
                    message="the model declares no Trust Boundary",
                )
            ]
        )


class FailingRunner:
    prompt_bounds = NO_MODEL_NODES

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        raise RuntimeError("db password hunter2 leaked in traceback")


def auth(token: str = "alice-token") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# Small enough that an over-budget body is a few hundred bytes rather than a
# hundred kilobytes, so the size tests stay readable.
TEST_LIMITS = SourceLimits(max_total_bytes=512, max_sources=3)
# Far above anything the stub runner takes: these tests are about the routes,
# not the deadline. The deadline's own behaviour is tested in ``test_jobs``.
TEST_DEADLINE_SECONDS = 30
# High enough that the route tests never trip the ceiling — the stub runner
# finishes each job before the next submission, but a test that submits several
# should not depend on that. The ceiling's own behaviour is tested below.
TEST_MAX_ACTIVE_JOBS = 100


def make_client(
    runner=None,
    store=None,
    limits: SourceLimits = TEST_LIMITS,
    max_active_jobs: int = TEST_MAX_ACTIVE_JOBS,
    install_running_jobs: int = 10,
    budget: BudgetPolicy = SEEDING_BUDGET,
    frameworks: Sequence[FrameworkName] = DEFAULT_FRAMEWORKS,
    raise_server_exceptions: bool = True,
    verifier=None,
) -> tuple[TestClient, InMemoryJobStore]:
    store = store if store is not None else memory_store(*TOKENS.values())
    app = create_app(
        store=store,
        runner=runner if runner is not None else StubPipelineRunner(),
        verifier=verifier if verifier is not None else FakeVerifier(),
        limits=limits,
        job_deadline_seconds=TEST_DEADLINE_SECONDS,
        wave_allowance_seconds=0.0,
        max_active_jobs=max_active_jobs,
        install_running_jobs=install_running_jobs,
        budget=budget,
        carried_frameworks=frameworks,
        carries_catalog=False,
    )
    return TestClient(app, raise_server_exceptions=raise_server_exceptions), store


def one_source(text: str = "a web app storing orders", **kwargs) -> list[dict]:
    return [{"kind": "description", "label": "Doc", "text": text} | kwargs]


def one_framework(name: str = "stride", **options) -> list[dict]:
    """The ``frameworks`` half of a submission body.

    Required and non-empty on every submission, with no default on the route,
    so a test about sources still has to say which frameworks it wants — see
    :func:`tests.factories.sample_selection` for why there is no default.
    """
    return [{"name": name, "options": options}]


def submission(**overrides) -> dict:
    """A complete, minimal submission body."""
    return {"sources": one_source(), "frameworks": one_framework()} | overrides


def submit(client: TestClient, token: str = "alice-token") -> str:
    response = client.post(
        "/v1/jobs",
        json=submission(),
        headers=auth(token),
    )
    assert response.status_code == 201
    return response.json()["job_id"]


def parse_sse(body: str) -> list[dict]:
    frames = []
    for block in body.strip().split("\n\n"):
        frame = {}
        for line in block.splitlines():
            field, _, value = line.partition(": ")
            frame[field] = value
        frame["data"] = json.loads(frame["data"])
        frames.append(frame)
    return frames


class TestInjectedBoundsMustBeStated:
    """An injected runner brings no config, so its bounds must be named.

    Reading a second configuration behind the caller's back is how an app comes
    to enforce bounds its deployment never chose — the same rule for what a job
    may carry, how long it may run, and how many a caller may have in flight.
    """

    def test_a_runner_without_a_deadline_is_refused(self):
        with pytest.raises(ConfigError, match="job_deadline_seconds"):
            create_app(
                store=memory_store(*TOKENS.values()),
                runner=StubPipelineRunner(),
                verifier=FakeVerifier(),
                limits=TEST_LIMITS,
                carried_frameworks=DEFAULT_FRAMEWORKS,
                carries_catalog=False,
            )

    def test_a_runner_without_limits_is_refused(self):
        with pytest.raises(ConfigError, match="limits"):
            create_app(
                store=memory_store(*TOKENS.values()),
                runner=StubPipelineRunner(),
                verifier=FakeVerifier(),
                job_deadline_seconds=TEST_DEADLINE_SECONDS,
                wave_allowance_seconds=0.0,
                max_active_jobs=TEST_MAX_ACTIVE_JOBS,
                install_running_jobs=10,
                carried_frameworks=DEFAULT_FRAMEWORKS,
                carries_catalog=False,
            )

    def test_a_runner_without_a_concurrency_ceiling_is_refused(self):
        with pytest.raises(ConfigError, match="max_active_jobs"):
            create_app(
                store=memory_store(*TOKENS.values()),
                runner=StubPipelineRunner(),
                verifier=FakeVerifier(),
                limits=TEST_LIMITS,
                job_deadline_seconds=TEST_DEADLINE_SECONDS,
                wave_allowance_seconds=0.0,
                carried_frameworks=DEFAULT_FRAMEWORKS,
                carries_catalog=False,
            )


class TestEveryCarriedPackageReachesARunner:
    """The job route looks a runner up by the record's framework names alone.

    #690 made that lookup validate each package's options over bare names, so
    a job naming a package whose options require a field — an ASVS level —
    could not build its graph at the route, and no test reached the seam.
    This one does, through the app the route reads, against an offline
    deployment: building the runner runs the build gates and no model.
    """

    def test_the_route_can_build_a_runner_for_every_carried_package(self):
        deployment = Deployment.from_env(env=VERTEX_ENV)
        app = create_app(
            deployment=deployment,
            store=memory_store(*TOKENS.values()),
            verifier=FakeVerifier(),
        )
        carried = tuple(deployment.carried_frameworks)

        runner = app.state.runner_for(carried)

        assert isinstance(runner, AdkPipelineRunner)
        # Memoized per selection: the second job naming the same frameworks
        # shares the graph the first one built.
        assert app.state.runner_for(carried) is runner


class TestHealthAndAuth:
    def test_healthz_is_unauthenticated(self):
        client, _ = make_client()
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("post", "/v1/jobs"),
            ("get", "/v1/jobs/job-x"),
            ("get", "/v1/jobs/job-x/events"),
            ("get", "/v1/jobs/job-x/report"),
        ],
    )
    def test_v1_routes_require_bearer_token(self, method, path):
        client, _ = make_client()
        response = getattr(client, method)(path)
        assert response.status_code == 401
        assert response.headers["content-type"] == "application/problem+json"
        assert response.headers["www-authenticate"] == "Bearer"

    def test_bad_token_is_401(self):
        client, _ = make_client()
        response = client.get("/v1/jobs/job-x", headers=auth("forged-token"))
        assert response.status_code == 401


class TestARefusedSubmissionIsCheap:
    """A refusal happens while dependencies are being solved, before a
    `JobRecord` exists -- so the ceiling, the rate and both token budgets count
    nothing about it.

    So a refusal must stay cheap. Without a bound, 200 KB of empty objects
    under `BodyLimitMiddleware`'s cap makes Pydantic validate every element and
    the handler render every complaint. That measured 2.2 seconds of event loop
    and an 8.5 MB response, at 43 times the request. The admission machinery
    cannot see it, because admission is downstream of here.
    """

    ROOMY: ClassVar[SourceLimits] = SourceLimits(
        max_total_bytes=102_400, max_sources=10
    )

    def _client(self):
        return make_client(limits=self.ROOMY)

    def _flood(self, count: int) -> dict:
        body = submission()
        body["sources"] = [{}] * count
        return body

    def test_more_sources_than_the_schema_allows_is_refused_at_once(self):
        client, store = self._client()

        response = client.post("/v1/jobs", json=self._flood(5_000), headers=auth())

        assert response.status_code == 422
        assert len(response.content) < 4_000, "the refusal must not amplify the request"
        assert not asyncio.run(store.owned_jobs("alice")), (
            "nothing reached admission, which is the point"
        )

    def test_a_422_names_the_first_problems_and_says_how_many_more(self):
        client, _ = make_client()

        errors = client.post("/v1/jobs", json=self._flood(80), headers=auth()).json()[
            "errors"
        ]

        assert len(errors) <= MAX_RENDERED_ERRORS + 1
        assert "more problems not shown" in errors[-1]["msg"]

    def test_a_body_within_the_bound_still_reaches_the_route_ladder(self):
        """The deployment's own `max_sources` is the real limit, and it must
        still be the one a caller is told about."""
        client, _ = self._client()

        response = client.post("/v1/jobs", json=self._flood(50), headers=auth())

        assert response.status_code == 422
        assert "sources" in response.text


class TestSystemNameIsBoundedLikeALabel:
    """It reaches the report a consumer renders, so this entry point refuses
    more than a bad length.

    A Source label refuses these categories and the token sub refuses them
    too. The system name refuses the same categories.
    """

    @pytest.mark.parametrize(
        "name",
        [
            "Orders\nCRITICAL forged",
            "Orders\u2028second line",
            "Orders\u202egnirdrO",
            "Orders\u200bhidden",
        ],
    )
    def test_a_name_a_renderer_reads_as_structure_is_refused(self, name):
        client, _ = make_client()

        response = client.post(
            "/v1/jobs", json=submission(system_name=name), headers=auth()
        )

        assert response.status_code == 422

    def test_an_ordinary_name_still_passes(self):
        client, _ = make_client()

        response = client.post(
            "/v1/jobs", json=submission(system_name="Orders API"), headers=auth()
        )

        assert response.status_code == 201


class TestSubmit:
    def test_submit_returns_handle_and_location(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json=submission(system_name="Orders"),
            headers=auth(),
        )
        assert response.status_code == 201
        body = response.json()
        assert body["status"] == "queued"
        assert response.headers["location"] == f"/v1/jobs/{body['job_id']}"

    def test_the_handle_counts_the_emoji_removed_from_the_sources(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json=submission(
                sources=one_source("Locked \U0001f512 \U0001f44d\U0001f3fd")
            ),
            headers=auth(),
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body == {
            "job_id": body["job_id"],
            "status": "queued",
            "removed_emoji": 2,
        }

    def test_a_transcript_and_a_document_submit_together(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json=submission(
                sources=[
                    {"kind": "description", "label": "Doc", "text": "a web app"},
                    {
                        "kind": "transcript",
                        "label": "Kickoff call",
                        "text": "Ana: it writes to Postgres.",
                    },
                ]
            ),
            headers=auth(),
        )
        assert response.status_code == 201

    def test_the_old_description_shape_is_refused(self):
        # Hard cutover: an integrator finds out at the boundary, not by having
        # their prose silently ignored.
        client, _ = make_client()
        response = client.post(
            "/v1/jobs", json={"description": "a web app"}, headers=auth()
        )
        assert response.status_code == 422

    def test_missing_sources_is_422_problem(self):
        client, _ = make_client()
        response = client.post("/v1/jobs", json={}, headers=auth())
        assert response.status_code == 422
        body = response.json()
        assert response.headers["content-type"] == "application/problem+json"
        assert body["status"] == 422
        assert any("sources" in error["loc"] for error in body["errors"])

    def test_unknown_field_rejected(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json=submission(model_tier="pro"),
            headers=auth(),
        )
        assert response.status_code == 422


class TestOwnerFilesAreNotOnV1:
    """ADR 0119: ``/v1`` has no Files, and refuses a caller's copy."""

    def test_a_source_that_names_an_owner_file_is_400(self):
        client, _ = make_client()
        forged = {
            "kind": "transcript",
            "label": "Forged",
            "text": "Ana: hi",
            "owner_file_id": "file-" + "a" * 32,
        }
        response = client.post(
            "/v1/jobs",
            json=submission(sources=[*one_source(), forged]),
            headers=auth(),
        )
        assert response.status_code == 400
        assert "owner_file_id" in response.json()["detail"]

    def test_a_source_that_carries_a_reading_is_400(self):
        """ADR 0162: only the service sets a Source's reading."""
        client, _ = make_client(
            limits=SourceLimits(max_total_bytes=100 * 1024, max_sources=3)
        )
        forged = reading_source().model_dump(mode="json")
        response = client.post(
            "/v1/jobs",
            json=submission(sources=[*one_source(), forged]),
            headers=auth(),
        )
        assert response.status_code == 400
        assert "reading" in response.json()["detail"]

    def test_a_readings_key_is_422(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json=submission(readings=["reading-" + "a" * 32]),
            headers=auth(),
        )
        assert response.status_code == 422

    def test_an_owner_files_key_is_422(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json=submission(owner_files=["file-" + "a" * 32]),
            headers=auth(),
        )
        assert response.status_code == 422


class TestInputLadder:
    """Five rungs, shape before size (#52)."""

    @pytest.mark.parametrize(
        "bad_source",
        [
            {"kind": "voicemail", "label": "Call", "text": "hi"},
            {"kind": "description", "label": "", "text": "hi"},
            {"kind": "description", "label": "Doc", "text": ""},
            {"kind": "description", "label": "two\nlines", "text": "hi"},
            {"kind": "description", "label": "Doc"},
            {"kind": "description", "label": "Doc", "text": "hi", "authority": "x"},
            {"kind": "diagram", "label": "Seq", "text": "sequenceDiagram\n  a->>b: hi"},
        ],
    )
    def test_rung_one_a_malformed_source_is_422(self, bad_source):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs", json=submission(sources=[bad_source]), headers=auth()
        )
        assert response.status_code == 422

    def test_rung_two_an_empty_list_is_400(self):
        # Not 413: a job with no input is the wrong shape, and quoting a byte
        # count of zero against a cap would explain nothing.
        client, _ = make_client()
        response = client.post("/v1/jobs", json=submission(sources=[]), headers=auth())
        assert response.status_code == 400
        assert response.headers["content-type"] == "application/problem+json"
        assert "at least one source" in response.json()["detail"]

    def test_rung_three_a_repeated_label_is_422_naming_the_positions(self):
        # A label is the citation key every source_excerpt names. Two sources
        # sharing one both resolve against the gate's label set, so the report
        # would cite 'Notes' with no way to say which 'Notes' it quoted.
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json=submission(
                sources=[
                    {"kind": "description", "label": "Notes", "text": "one"},
                    {"kind": "transcript", "label": "Notes", "text": "two"},
                ]
            ),
            headers=auth(),
        )
        assert response.status_code == 422
        assert response.headers["content-type"] == "application/problem+json"
        detail = response.json()["detail"]
        assert "unique" in detail
        assert "sources[1] repeats the label of sources[0]" in detail
        assert "Notes" not in detail

    def test_a_repeated_label_is_refused_at_any_size(self):
        # Not a budget question: two tiny sources are nowhere near either cap,
        # so this rung has to sit above them rather than beside them.
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json={
                "sources": [
                    {"kind": "description", "label": "Doc", "text": "a"},
                    {"kind": "description", "label": "Doc", "text": "b"},
                ]
            },
            headers=auth(),
        )
        assert response.status_code == 422

    def test_distinct_labels_are_accepted(self):
        # Guards the guard: the check must not reject an ordinary multi-source
        # job, which is the shape the whole N-sources contract exists for.
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            json=submission(
                sources=[
                    {"kind": "description", "label": "Doc", "text": "a"},
                    {"kind": "transcript", "label": "Call", "text": "b"},
                ]
            ),
            headers=auth(),
        )
        assert response.status_code == 201

    def test_rung_four_too_many_sources_is_413_naming_the_count(self):
        client, _ = make_client()
        sources = [
            {"kind": "description", "label": f"Doc {n}", "text": "x"}
            for n in range(TEST_LIMITS.max_sources + 1)
        ]
        response = client.post(
            "/v1/jobs", json=submission(sources=sources), headers=auth()
        )
        assert response.status_code == 413
        detail = response.json()["detail"]
        assert str(TEST_LIMITS.max_sources) in detail
        assert str(len(sources)) in detail

    def test_rung_five_over_budget_names_no_culprit_but_breaks_it_down(self):
        # There is no per-source cap, so nothing here is individually too big:
        # the overspend belongs to the sum, and the caller gets the arithmetic
        # to decide what to cut.
        client, _ = make_client()
        half = TEST_LIMITS.max_total_bytes // 2
        response = client.post(
            "/v1/jobs",
            json=submission(
                sources=[
                    {"kind": "description", "label": "Doc", "text": "a" * half},
                    {"kind": "transcript", "label": "Call", "text": "b" * half},
                    {"kind": "transcript", "label": "Standup", "text": "c" * half},
                ]
            ),
            headers=auth(),
        )
        assert response.status_code == 413
        detail = response.json()["detail"]
        assert str(TEST_LIMITS.max_total_bytes) in detail
        for at in range(3):
            assert f"sources[{at}] {half} bytes" in detail
        assert "Doc" not in detail

    def test_shape_is_checked_before_size(self):
        # A submission that is both malformed and over-count hears about the
        # malformed source, which is the one it can actually act on. Kept small
        # enough that the pre-parse body guard is not what answers.
        client, _ = make_client()
        sources = [
            {"kind": "voicemail", "label": f"S{n}", "text": "x"}
            for n in range(TEST_LIMITS.max_sources + 1)
        ]
        response = client.post(
            "/v1/jobs", json=submission(sources=sources), headers=auth()
        )
        assert response.status_code == 422

    def test_an_absurd_body_is_refused_before_it_is_parsed(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs",
            content=b'{"sources": []}',
            headers=auth()
            | {
                "content-type": "application/json",
                "content-length": str(max_body_bytes(TEST_LIMITS) * 2),
            },
        )
        assert response.status_code == 413
        assert "request body" in response.json()["detail"]

    def test_an_undeclared_body_is_counted_rather_than_trusted(self):
        # A chunked request carries no content-length, so a check that reads
        # only the header sees nothing to compare and lets the whole payload
        # through. Streaming the body from a generator makes httpx send it
        # chunked.
        client, _ = make_client()
        over_cap = max_body_bytes(TEST_LIMITS) * 2

        def chunks():
            sent = 0
            while sent < over_cap:
                yield b"x" * 256
                sent += 256

        response = client.post(
            "/v1/jobs",
            content=chunks(),
            headers=auth() | {"content-type": "application/json"},
        )
        assert response.status_code == 413
        assert "request body" in response.json()["detail"]

    def test_an_undeclared_body_under_the_cap_still_reaches_the_route(self):
        # The other half: counting must not refuse a chunked request that is
        # simply small. This one is well-formed and under budget, so it is the
        # route that answers, not the guard.
        client, _ = make_client()
        body = json.dumps(
            submission(
                sources=[{"kind": "description", "label": "Doc", "text": "a system"}]
            )
        ).encode()

        response = client.post(
            "/v1/jobs",
            content=iter([body]),
            headers=auth() | {"content-type": "application/json"},
        )
        assert response.status_code == 201


class TestPoll:
    def test_completed_job_shows_progress_never_report(self):
        client, _ = make_client()
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}", headers=auth())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "completed"
        assert [p["node"] for p in body["progress"]] == list(StubPipelineRunner.nodes)
        assert "report" not in body
        assert "validation_issues" not in body
        assert "error" not in body

    def test_rejected_job_embeds_validation_issues(self):
        client, _ = make_client(runner=RejectingRunner())
        job_id = submit(client)
        body = client.get(f"/v1/jobs/{job_id}", headers=auth()).json()
        assert body["status"] == "rejected"
        assert [issue["code"] for issue in body["validation_issues"]] == [
            "no-trust-zones"
        ]

    def test_failed_job_shows_generic_error_only(self):
        client, _ = make_client(runner=FailingRunner())
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}", headers=auth())
        body = response.json()
        assert body["status"] == "failed"
        assert "hunter2" not in response.text
        assert body["error"] == "internal error while running the analysis pipeline"

    def test_a_failed_model_call_shows_its_kind_and_place(self):
        """The poll response holds the failure that the record stores, and no
        text of the provider."""
        from tests.factories import FailedCallRunner

        client, _ = make_client(runner=FailedCallRunner())
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}", headers=auth())
        assert response.json()["failure"] == {
            "kind": "network",
            "place": {
                "binding": "strong",
                "vendor": "anthropic",
                "model": "fake-strong-001",
                "host": "api.anthropic.com",
            },
        }
        assert "hunter2" not in response.text

    def test_a_model_not_served_shows_the_saved_location_in_its_place(self):
        """A row that addresses a location names it in the place. A row that
        addresses none has no ``location`` key."""
        from dataclasses import replace

        from katra.retry import FailureKind
        from tests.factories import TEST_PLACE, FailedCallRunner

        located = replace(
            TEST_PLACE,
            vendor="bedrock",
            host="bedrock-runtime.us-east-1.amazonaws.com",
            location="us-east-1",
        )
        bodies = []
        for place in (located, TEST_PLACE):
            runner = FailedCallRunner(FailureKind.MODEL_NOT_SERVED, place)
            client, _ = make_client(runner=runner)
            job_id = submit(client)
            response = client.get(f"/v1/jobs/{job_id}", headers=auth())
            bodies.append(response.json()["failure"])
        place = {"binding": "strong", "model": "fake-strong-001"}
        assert bodies == [
            {
                "kind": "model_not_served",
                "place": {
                    **place,
                    "vendor": "bedrock",
                    "host": "bedrock-runtime.us-east-1.amazonaws.com",
                    "location": "us-east-1",
                },
            },
            {
                "kind": "model_not_served",
                "place": {**place, "vendor": "anthropic", "host": "api.anthropic.com"},
            },
        ]

    def test_a_critic_that_did_not_reconcile_shows_its_framework_and_node(self):
        """The poll response names the kind, the framework and the re-ask node,
        and no draft ID or other text of the model."""
        from tests.factories import CriticFailedRunner

        client, _ = make_client(runner=CriticFailedRunner())
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}", headers=auth())
        assert response.json()["failure"] == {
            "kind": "critic_unreconciled",
            "framework": "stride",
            "node": "recritic_stride",
        }
        assert "hunter2" not in response.text

    def test_a_critic_over_its_batch_limit_shows_its_framework_node_and_count(self):
        from tests.factories import BatchLimitRunner

        client, _ = make_client(runner=BatchLimitRunner())
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}", headers=auth())
        assert response.json()["failure"] == {
            "kind": "critic_batch_limit",
            "framework": "stride",
            "node": "critic_stride",
            "draft_count": 201,
        }

    def test_a_failed_model_answer_shows_its_kind_and_node(self):
        """The poll response names the kind and the place of the node whose
        answer ended the run, and no text of the model."""
        from tests.factories import AnswerFailedRunner

        client, _ = make_client(runner=AnswerFailedRunner("truncated"))
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}", headers=auth())
        assert response.json()["failure"] == {
            "kind": "truncated",
            "place": {
                "node": "analyze_stride_spoofing",
                "binding": "strong",
                "vendor": "anthropic",
                "model": "fake-strong-001",
                "host": "api.anthropic.com",
            },
        }
        assert "hunter2" not in response.text

    def test_unknown_job_is_404_problem(self):
        client, _ = make_client()
        response = client.get("/v1/jobs/job-missing", headers=auth())
        assert response.status_code == 404
        assert response.headers["content-type"] == "application/problem+json"


class TestOwnership:
    def test_non_owner_reads_are_404_matching_missing(self):
        client, _ = make_client()
        job_id = submit(client, "alice-token")
        for path in (
            f"/v1/jobs/{job_id}",
            f"/v1/jobs/{job_id}/report",
            f"/v1/jobs/{job_id}/events",
        ):
            foreign = client.get(path, headers=auth("bob-token"))
            missing = client.get(
                path.replace(job_id, "job-missing"), headers=auth("bob-token")
            )
            assert foreign.status_code == 404
            assert foreign.json() == missing.json()


class IssuerVerifier:
    """Each token names one identity, from the issuer the token names."""

    IDENTITIES: ClassVar[dict[str, Identity]] = {
        "one-token": Identity(issuer="https://one.example", sub="alice"),
        "two-token": Identity(issuer="https://two.example", sub="alice"),
        "local-token": Identity.local(DEFAULT_CALLER),
    }

    def verify(self, token: str, sources) -> Identity:
        try:
            return self.IDENTITIES[token]
        except KeyError:
            raise AuthenticationError("invalid or expired credentials") from None


class TestMachineAccounts:
    """``/v1`` serves only a Machine Account, which a token's Principal names
    on an OIDC source (ADR 0146)."""

    PATHS = ("", "/report", "/events")

    def test_a_known_account_reads_a_foreign_job_as_a_missing_one(self):
        client, _ = make_client()
        job_id = submit(client, "alice-token")
        submit(client, "bob-token")
        for path in self.PATHS:
            foreign = client.get(f"/v1/jobs/{job_id}{path}", headers=auth("bob-token"))
            missing = client.get(
                f"/v1/jobs/job-missing{path}", headers=auth("bob-token")
            )
            assert foreign.status_code == 404
            assert foreign.json() == missing.json()

    @pytest.mark.parametrize(
        ("method", "path"), [("post", "/v1/jobs"), ("get", "/v1/jobs/job-x")]
    )
    @pytest.mark.parametrize("token", ["one-token", "local-token"])
    def test_a_token_with_no_account_gets_403_and_makes_nothing(
        self, method, path, token
    ):
        client, store = make_client(verifier=IssuerVerifier())
        before = asyncio.run(account_rows(store))
        response = client.request(method, path, headers=auth(token), json=submission())
        assert response.status_code == 403
        assert "ask an administrator" in response.json()["detail"]
        assert asyncio.run(account_rows(store)) == before

    def test_a_token_of_a_persons_account_gets_403(self):
        store = memory_store()
        asyncio.run(seed_machine(store, "dave"))
        asyncio.run(make_person(store, "dave"))
        client, _ = make_client(store=store)
        response = client.post(
            "/v1/jobs", headers=auth("dave-token"), json=submission()
        )
        assert response.status_code == 403
        assert "ask an administrator" in response.json()["detail"]


async def account_rows(store) -> tuple[int, int]:
    """How many accounts and Principals ``store`` holds."""
    from sqlalchemy import func, select

    from katra.sql_store import accounts as accounts_table
    from katra.sql_store import principals as principals_table

    async with store._transaction() as connection:
        return (
            await connection.scalar(select(func.count()).select_from(accounts_table)),
            await connection.scalar(select(func.count()).select_from(principals_table)),
        )


async def make_person(store, owner_id: str) -> None:
    """Make the Machine Account ``owner_id`` a person's account."""
    from sqlalchemy import update

    from katra.sql_store import accounts as accounts_table

    async with store._transaction(writes=True) as connection:
        await connection.execute(
            update(accounts_table)
            .where(accounts_table.c.owner_id == owner_id)
            .values(kind="person")
        )


class TestReport:
    def test_completed_job_returns_self_contained_report(self):
        client, _ = make_client()
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}/report", headers=auth())
        assert response.status_code == 200
        report = Report.model_validate(response.json())
        assert report.job.id == job_id
        assert "owner" not in response.text
        assert "alice" not in response.text

    def test_queued_job_report_is_409(self):
        store = memory_store(*TOKENS.values())
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description("an app")],
            frameworks=sample_selection(),
        )
        asyncio.run(admit(store, record))
        client, _ = make_client(store=store)
        response = client.get(f"/v1/jobs/{record.id}/report", headers=auth())
        assert response.status_code == 409
        assert response.headers["content-type"] == "application/problem+json"

    @pytest.mark.parametrize("runner", [RejectingRunner(), FailingRunner()])
    def test_unfinishable_job_report_is_409(self, runner):
        client, _ = make_client(runner=runner)
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}/report", headers=auth())
        assert response.status_code == 409


def seed(store: InMemoryJobStore, subject: str, status: JobStatus) -> JobRecord:
    """Park a job of ``subject``'s in ``status`` directly in the store.

    Submitting through the route cannot leave a job in flight: ``BackgroundTasks``
    runs the stub to completion before ``TestClient`` returns, so every submitted
    job is already terminal by the time the next one is sent.
    """
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id=subject,
        sources=[Source.description("an app")],
        frameworks=sample_selection(),
    )
    record.surface = "v1"
    if status != "queued":
        record.transition("running")
    if status not in ("queued", "running"):
        record.transition(status)
    asyncio.run(admit(store, record))
    return record


class TestTheRestartScan:
    """#1529 and ADR 0154: the app fails each running job before it takes a
    request, and keeps each queued job that ``/v1`` submitted for a claim."""

    def test_a_running_job_at_startup_reads_as_failed(self):
        store = memory_store(*TOKENS.values())
        running = seed(store, "alice", "running").id
        client, _ = make_client(store=store)
        with client:
            failed = client.get(f"/v1/jobs/{running}", headers=auth()).json()
        assert (failed["status"], failed["error"]) == (
            "failed",
            RESTART_FAILURE_MESSAGE,
        )
        assert failed["failure"]["kind"] == "service_restarted"

    def test_a_queued_job_at_startup_starts_when_a_place_is_free(self):
        """ADR 0154 as amended by #2440: the start keeps each queued job and
        starts it under its own Deployment."""
        store = memory_store(*TOKENS.values())
        queued = seed(store, "alice", "queued").id
        client, _ = make_client(store=store, max_active_jobs=1)
        with client:
            wait_until_ended(store, queued)
            ended = client.get(f"/v1/jobs/{queued}", headers=auth()).json()
        assert ended["status"] == "completed"


def completed_days_ago(store: InMemoryJobStore, days: int) -> str:
    """The ID of alice's completed job whose last update was ``days`` days ago."""
    record = seed(store, "alice", "completed")
    record.updated_at = datetime.now(UTC) - timedelta(days=days)
    asyncio.run(store.save(record))
    return record.id


class TestTheRetentionSweep:
    """#1530: the app reads ``KATRA_RETENTION_DAYS`` at startup, and the
    sweep deletes each expired job."""

    def test_a_value_that_is_not_a_period_stops_the_startup_first(self, monkeypatch):
        monkeypatch.setenv("KATRA_RETENTION_DAYS", "0")
        store = memory_store(*TOKENS.values())
        job = seed(store, "alice", "queued").id
        client, _ = make_client(store=store)
        with (
            pytest.raises(StoreConfigError, match="KATRA_RETENTION_DAYS"),
            client,
        ):
            pass
        assert asyncio.run(store.get(job)).status == "queued"

    def test_unset_keeps_every_job(self, monkeypatch):
        monkeypatch.delenv("KATRA_RETENTION_DAYS", raising=False)
        store = memory_store(*TOKENS.values())
        job = completed_days_ago(store, 10_000)
        client, _ = make_client(store=store)
        with client:
            assert client.get(f"/v1/jobs/{job}", headers=auth()).status_code == 200

    def test_the_sweep_starts_with_the_app(self, monkeypatch):
        monkeypatch.setenv("KATRA_RETENTION_DAYS", "30")
        store = memory_store(*TOKENS.values())
        expired = completed_days_ago(store, 31)
        kept = completed_days_ago(store, 29)
        client, _ = make_client(store=store)
        deadline = time.monotonic() + HANG_SECONDS
        with client:
            while (
                client.get(f"/v1/jobs/{expired}", headers=auth()).status_code != 404
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            assert client.get(f"/v1/jobs/{expired}", headers=auth()).status_code == 404
            assert client.get(f"/v1/jobs/{kept}", headers=auth()).status_code == 200


class TestTheAnswerRoutesAreTheWebApps:
    """A job's questions, answers, amendments, corrections and changes are
    routes of the web app only: a Machine Account's job asks nothing, so it
    has no follow-up to compare (ADR 0146)."""

    @pytest.mark.parametrize(
        ("method", "tail"),
        [
            ("GET", "/questions"),
            ("GET", "/changes"),
            ("POST", "/answers"),
            ("POST", "/amendments"),
            ("POST", "/corrections"),
        ],
    )
    def test_each_answers_404_on_an_own_job(self, method, tail):
        client, _ = make_client()
        job_id = submit(client)
        response = client.request(
            method, f"/v1/jobs/{job_id}{tail}", headers=auth(), json={}
        )
        assert response.status_code == 404


class TestTheJobIdCheck:
    """Each route that takes a job ID checks its shape before the lookup (#1686)."""

    def test_each_route_answers_a_malformed_id_as_a_missing_job_before_the_store(
        self,
    ):
        store = LookupSpy(*TOKENS.values())
        client, _ = make_client(store=store)
        foreign = submit(client, "alice-token")
        submit(client, "bob-token")
        assert_each_route_checks_the_job_id(
            client,
            store,
            parameter="job_id",
            foreign=foreign,
            bodies={},
            headers=auth("bob-token"),
        )

    def test_every_minted_id_has_the_shape_each_route_checks(self):
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description("an app")],
            frameworks=sample_selection(),
        )
        assert JOB_ID_PATTERN.fullmatch(record.id)


class TestDelete:
    """``DELETE /v1/jobs/{id}`` removes a terminal job and keeps its usage
    (ADR 0066)."""

    def test_a_deleted_job_reads_as_missing_on_each_route(self):
        client, _ = make_client()
        job_id = submit(client)
        response = client.delete(f"/v1/jobs/{job_id}", headers=auth())
        assert response.status_code == 204
        assert response.content == b""
        for method, path, body in (
            ("get", "", None),
            ("get", "/report", None),
            ("get", "/events", None),
            ("delete", "", None),
        ):
            deleted, missing = (
                client.request(
                    method, f"/v1/jobs/{job}{path}", headers=auth(), json=body
                )
                for job in (job_id, MISSING_JOB)
            )
            assert deleted.status_code == 404, (method, path)
            assert deleted.json() == missing.json()

    @pytest.mark.parametrize("status", ["queued", "running"])
    def test_a_job_in_flight_is_409_and_stays(self, status):
        store = memory_store(*TOKENS.values())
        record = seed(store, "alice", status)
        client, _ = make_client(store=store)
        response = client.delete(f"/v1/jobs/{record.id}", headers=auth())
        assert response.status_code == 409
        assert response.headers["content-type"] == "application/problem+json"
        assert client.get(f"/v1/jobs/{record.id}", headers=auth()).status_code == 200

    def test_a_job_whose_child_is_in_flight_is_409_and_stays(self):
        """The store keeps a parent whose child holds a slot (ADR 0107)."""
        from tests.test_job_store import follow_up

        client, store = make_client()
        job_id = submit(client)
        owner_id = asyncio.run(store.get(job_id)).owner_id
        child = follow_up(job_id).model_copy(update={"owner_id": owner_id})
        admission = asyncio.run(
            store.reserve(child, ceiling=100, budget=SEEDING_BUDGET, places=100)
        )
        assert admission.outcome == "admitted", admission
        response = client.delete(f"/v1/jobs/{job_id}", headers=auth())
        assert response.status_code == 409
        assert response.headers["content-type"] == "application/problem+json"
        assert child.id in response.json()["detail"]
        assert client.get(f"/v1/jobs/{job_id}", headers=auth()).status_code == 200

    def test_another_owner_cannot_delete_a_job(self):
        client, _ = make_client()
        job_id = submit(client, "alice-token")
        submit(client, "bob-token")
        assert (
            client.delete(f"/v1/jobs/{job_id}", headers=auth("bob-token")).status_code
            == 404
        )
        assert client.get(f"/v1/jobs/{job_id}", headers=auth()).status_code == 200

    def test_a_deleted_job_still_counts_toward_the_rate(self):
        one_a_window = BudgetPolicy(
            window_seconds=3600,
            max_jobs_per_window=1,
            max_tokens_per_window=10**9,
            global_max_tokens_per_window=10**9,
        )
        client, _ = make_client(budget=one_a_window)
        job_id = submit(client)
        assert client.delete(f"/v1/jobs/{job_id}", headers=auth()).status_code == 204
        response = client.post("/v1/jobs", json=submission(), headers=auth())
        assert response.status_code == 429

    def test_a_delete_writes_one_log_line_with_no_content(self, caplog):
        client, _ = make_client()
        job_id = submit(client)
        with caplog.at_level(logging.INFO):
            client.delete(f"/v1/jobs/{job_id}", headers=auth())
        [line] = [line for line in caplog.messages if line.startswith("deleted")]
        assert line == (
            f"deleted job {job_id} of owner alice: cause owner, 2 object(s) removed"
        )


class TestAdmissionOutcomes:
    """Every outcome the store can answer has one answer here, and only one starts a
    job."""

    def test_the_table_and_the_literal_agree(self):
        """A new outcome is placed on purpose: a status with its message, or a defect.

        Without this, a new outcome would fall through the refusal table.
        The route fails closed on anything that is not an admission, so the
        fall-through is a 500 rather than a started job, but a refusal that
        deserves its status would still be answered as a defect.
        """
        assert set(_REFUSALS) == set(get_args(RefusalOutcome))
        assert set(get_args(AdmissionOutcome)) - set(get_args(RefusalOutcome)) == {
            "admitted",
            "duplicate",
        }

    def test_an_outcome_the_table_does_not_know_starts_no_job(self, caplog):
        client, store = make_client(raise_server_exceptions=False)
        real = store.reserve

        async def forged(record, **bounds):
            admission = await real(record, **bounds)
            return replace(admission, outcome="unforeseen")

        store.reserve = forged
        with caplog.at_level(logging.ERROR):
            response = client.post("/v1/jobs", json=submission(), headers=auth())

        assert response.status_code == 500
        assert response.json()["detail"] == "an internal error occurred"
        assert "was not admitted: unforeseen" in caplog.text
        # No task ran: a scheduled one completes before the client returns and
        # leaves the record terminal, so the reserved record is still queued.
        [record] = asyncio.run(store.owned_jobs("alice"))
        assert record.status == "queued"

    def test_a_runner_that_cannot_be_built_holds_no_reservation(self):
        """The lookup runs before the reservation, so a raise holds no slot."""
        client, _ = make_client(max_active_jobs=1, raise_server_exceptions=False)
        working = client.app.state.runner_for

        def broken(selection):
            raise RuntimeError("no graph for this selection")

        client.app.state.runner_for = broken
        refused = client.post("/v1/jobs", json=submission(), headers=auth())
        client.app.state.runner_for = working
        admitted = client.post("/v1/jobs", json=submission(), headers=auth())

        assert refused.status_code == 500
        # With a ceiling of one, a held slot would answer this with a 429.
        assert admitted.status_code == 201

    def test_a_missing_credential_is_a_503_that_names_no_setting(self, caplog):
        """A runner build that needs a credential raises a ConfigError, which
        names an environment variable: the log gets it, and the caller does not."""
        client, _ = make_client(max_active_jobs=1)
        working = client.app.state.runner_for

        def unconfigured(selection, entry):
            raise ProviderAuthError(
                "vendor 'anthropic' needs KATRA_ANTHROPIC_API_KEY_FILE; it is unset"
            )

        client.app.state.runner_for = unconfigured
        with caplog.at_level(logging.ERROR):
            refused = client.post("/v1/jobs", json=submission(), headers=auth())
        client.app.state.runner_for = working
        admitted = client.post("/v1/jobs", json=submission(), headers=auth())

        assert refused.status_code == 503
        assert refused.headers["content-type"] == "application/problem+json"
        assert "KATRA_ANTHROPIC_API_KEY_FILE" not in refused.text
        assert "KATRA_ANTHROPIC_API_KEY_FILE" in caplog.text
        # No slot is held, so the ceiling of one still admits the next job.
        assert admitted.status_code == 201


class TestConcurrencyCeiling:
    """The one bound that is per caller rather than per job (#113).

    Every other bound the route enforces is about one submission — its shape,
    its bytes, its duration. A caller who respects all of them and simply keeps
    submitting spends the deployment's whole provider quota, because each
    accepted job fans out the lanes of every framework it runs on the
    ``strong`` tier (OWASP LLM10).
    """

    @pytest.mark.parametrize("status", ["queued", "running"])
    def test_a_submission_at_the_ceiling_is_refused(self, status):
        store = memory_store(*TOKENS.values())
        for _ in range(2):
            seed(store, "alice", status)
        client, _ = make_client(store=store, max_active_jobs=2)
        response = client.post("/v1/jobs", json=submission(), headers=auth())
        assert response.status_code == 429
        assert response.headers["content-type"] == "application/problem+json"
        assert "2" in response.json()["detail"]

    def test_a_refusal_queues_nothing(self):
        # A refusal that still created the record would be a queue with extra
        # steps: the caller's place in the provider quota would be held anyway.
        # Asked through a fresh reservation, because the store has no bare count.
        store = memory_store(*TOKENS.values())
        seed(store, "alice", "running")
        client, _ = make_client(store=store, max_active_jobs=1)
        client.post("/v1/jobs", json=submission(), headers=auth())
        probe = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description("an app")],
            frameworks=sample_selection(),
        )
        assert asyncio.run(admit(store, probe)).active == 1

    def test_below_the_ceiling_a_submission_is_accepted(self):
        store = memory_store(*TOKENS.values())
        seed(store, "alice", "running")
        client, _ = make_client(store=store, max_active_jobs=2)
        response = client.post("/v1/jobs", json=submission(), headers=auth())
        assert response.status_code == 201

    def test_terminal_jobs_do_not_hold_a_slot(self):
        # The ceiling is self-clearing: the end of one job is what admits the
        # next one, which is why it needs no window and no timer.
        store = memory_store(*TOKENS.values())
        for _ in range(5):
            seed(store, "alice", "completed")
        client, _ = make_client(store=store, max_active_jobs=1)
        response = client.post("/v1/jobs", json=submission(), headers=auth())
        assert response.status_code == 201

    def test_the_ceiling_is_per_subject_not_per_service(self):
        # One noisy token must not lock every other caller out — that would be
        # the unbounded-consumption problem inverted, not solved.
        store = memory_store(*TOKENS.values())
        seed(store, "alice", "running")
        client, _ = make_client(store=store, max_active_jobs=1)
        response = client.post("/v1/jobs", json=submission(), headers=auth("bob-token"))
        assert response.status_code == 201

    def test_the_input_ladder_outranks_the_ceiling(self):
        # The ladder runs first, because the ceiling is enforced by the call
        # that inserts the record and that call needs the record (#505). So a
        # submission that breaches a rung *and* sits on the ceiling hears about
        # the rung. Both answers refuse it and neither runs a model, which is
        # why the atomicity is worth the ordering.
        store = memory_store(*TOKENS.values())
        seed(store, "alice", "running")
        client, _ = make_client(store=store, max_active_jobs=1)
        response = client.post("/v1/jobs", json=submission(sources=[]), headers=auth())
        assert response.status_code == 400

    def test_a_well_formed_submission_at_the_ceiling_is_still_429(self):
        # The ordering above does no harm to a caller who sent a valid
        # request: past the ladder, the ceiling is the only thing left to
        # refuse them, and it does.
        store = memory_store(*TOKENS.values())
        seed(store, "alice", "running")
        client, _ = make_client(store=store, max_active_jobs=1)
        response = client.post("/v1/jobs", json=submission(), headers=auth())
        assert response.status_code == 429

    def test_a_refusal_is_logged(self, caplog):
        # A 429 nobody recorded makes the bound observable only to the caller it
        # refused; an operator cannot tell a client needing a larger share from
        # the consumption the ceiling exists to stop.
        store = memory_store(*TOKENS.values())
        seed(store, "alice", "running")
        client, _ = make_client(store=store, max_active_jobs=1)
        with caplog.at_level(logging.WARNING, logger="katra.api"):
            client.post("/v1/jobs", json=submission(), headers=auth())
        assert "alice" in caplog.text
        assert "at_ceiling" in caplog.text

    def test_an_unauthenticated_submission_is_still_401(self):
        # The ceiling is per subject, so it cannot be consulted before there is
        # one. Auth stays the outermost gate.
        store = memory_store(*TOKENS.values())
        seed(store, "alice", "running")
        client, _ = make_client(store=store, max_active_jobs=1)
        response = client.post("/v1/jobs", json=submission())
        assert response.status_code == 401


class TestEvents:
    def test_stream_replays_full_progression_and_ends_terminal(self):
        client, _ = make_client()
        job_id = submit(client)
        response = client.get(f"/v1/jobs/{job_id}/events", headers=auth())
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = parse_sse(response.text)
        statuses = [f["data"]["status"] for f in frames if f["event"] == "status"]
        nodes = [f["data"]["node"] for f in frames if f["event"] == "node"]
        assert statuses == ["queued", "running", "completed"]
        assert nodes == list(StubPipelineRunner.nodes)
        assert frames[-1]["data"]["status"] == "completed"
        assert [int(f["id"]) for f in frames] == list(range(1, len(frames) + 1))

    def test_last_event_id_resumes_after_seen_events(self):
        client, _ = make_client()
        job_id = submit(client)
        response = client.get(
            f"/v1/jobs/{job_id}/events",
            headers=auth() | {"Last-Event-ID": "3"},
        )
        frames = parse_sse(response.text)
        assert [int(f["id"]) for f in frames] == list(range(4, 4 + len(frames)))
        assert frames[-1]["data"]["status"] == "completed"

    def test_a_last_event_id_int_would_refuse_replays_from_the_start(self):
        # ``str.isdigit`` passes a superscript that ``int`` raises on, and
        # ``int`` refuses a string past 4300 digits. Both spell a client header,
        # so neither may become a 500.
        client, _ = make_client()
        job_id = submit(client)
        for header in (b"\xb2", b"9" * 5000, b"-1", b""):
            response = client.get(
                f"/v1/jobs/{job_id}/events",
                headers=auth() | {b"last-event-id": header},
            )
            assert response.status_code == 200
            assert parse_sse(response.text)[0]["id"] == "1"


class TestFrameworksListIsBounded:
    """A frameworks list longer than the registry is refused before route work.

    The route de-duplicates the list with an O(n^2) scan, so an unbounded list
    would stall the event loop before any job record exists. The schema bound
    refuses it up front. A valid selection names each framework at most once, so
    no legitimate request is affected.
    """

    def test_a_repeated_framework_is_refused_and_named(self):
        client, _ = make_client()
        twice = [{"name": "stride"}, {"name": "stride"}]
        response = client.post(
            "/v1/jobs", json=submission(frameworks=twice), headers=auth()
        )
        assert response.status_code == 422
        assert "repeats stride" in response.json()["detail"]

    def test_an_empty_selection_is_refused_by_the_selection_rule(self):
        client, _ = make_client()
        response = client.post(
            "/v1/jobs", json=submission(frameworks=[]), headers=auth()
        )
        assert response.status_code == 422
        assert "a job must select at least one framework" in response.json()["detail"]

    def test_a_frameworks_list_longer_than_the_registry_is_refused(self):
        client, _ = make_client()
        over_long = [{"name": "stride"}, {"name": "asvs"}, {"name": "stride"}]
        response = client.post(
            "/v1/jobs", json=submission(frameworks=over_long), headers=auth()
        )
        assert response.status_code == 422


class TestBodyCapOnEveryPost:
    """The raw-body cap holds on every POST route, under any root_path.

    FastAPI parses a body before it resolves the route's dependencies, and
    authentication is one, so an uncapped POST route buffers what an anonymous
    caller sends before it answers 401. A cap keyed only to ``/v1/jobs`` would
    leave the answers route open in that way.
    """

    @staticmethod
    def _status_for(
        method: str, root_path: str, path: str, body: bytes, cap: int = 16
    ) -> int:
        async def inner(scope, receive, send):
            while True:
                message = await receive()
                if not message.get("more_body", False):
                    break
            await send({"type": "http.response.start", "status": 201, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        middleware = BodyLimitMiddleware(inner, max_bytes=lambda: cap)
        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "root_path": root_path,
            "headers": [],
        }
        sent: list[dict] = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            sent.append(message)

        asyncio.run(middleware(scope, receive, send))
        start = next(m for m in sent if m["type"] == "http.response.start")
        return start["status"]

    @pytest.mark.parametrize(
        ("root_path", "path"),
        [
            ("", "/v1/jobs"),
            ("/api", "/api/v1/jobs"),
            ("", "/v1/anything"),
        ],
    )
    def test_every_post_body_is_capped(self, root_path, path):
        assert self._status_for("POST", root_path, path, b"x" * 64) == 413

    def test_a_body_of_too_many_small_values_is_not_parsed(self):
        """A body in the cap whose parse would stop the event loop never
        reaches FastAPI, which parses it before authentication."""
        body = b"[" + b",".join([b"{}"] * MAX_JSON_PARTS) + b"]"
        assert self._status_for("POST", "", "/v1/jobs", body, len(body)) == 413
        text = b'{"a":"' + b"{,[" * MAX_JSON_PARTS + b'"}'
        assert self._status_for("POST", "", "/v1/jobs", text, len(text)) == 201

    def test_a_get_is_not_capped(self):
        assert self._status_for("GET", "", "/v1/jobs/abc", b"x" * 64) == 201

    def test_every_post_route_refuses_an_over_cap_body_before_authentication(self):
        """Driven through the real app, so a POST route added tomorrow is
        covered by the same test rather than by a path someone remembers."""
        client, _ = make_client()
        over_cap = b"x" * (max_body_bytes(TEST_LIMITS) * 2)
        paths = [
            route.path.replace("{job_id}", "abc")
            for route in client.app.routes
            if "POST" in getattr(route, "methods", ())
        ]
        assert "/v1/jobs" in paths
        for path in paths:
            response = client.post(
                path, content=over_cap, headers={"content-type": "application/json"}
            )
            assert response.status_code == 413, path


class StalledBody:
    """A request body that sends its first byte and then sends nothing
    more."""

    async def __aiter__(self):
        yield b"{"
        await asyncio.Event().wait()


class TestTheBodyTimeLimit:
    """Each POST body arrives in :func:`~katra.api.body_seconds` of the cap,
    or ``/v1`` answers a 408 problem before the route runs. A disconnect
    reaches the app, and the app answers nothing."""

    def test_every_post_route_refuses_a_late_body(self, monkeypatch):
        monkeypatch.setattr(api, "BODY_GRACE_SECONDS", 0.2)
        monkeypatch.setattr(api, "BODY_MIN_RATE", max_body_bytes(TEST_LIMITS) * 1_000)
        client, _ = make_client()
        paths = [
            route.path
            for route in client.app.routes
            if "POST" in getattr(route, "methods", ())
        ]
        assert "/v1/jobs" in paths

        async def sent(path: str) -> httpx.Response:
            transport = httpx.ASGITransport(app=client.app)
            async with (
                asyncio.timeout(HANG_SECONDS),
                httpx.AsyncClient(transport=transport, base_url="http://t") as http,
            ):
                return await http.post(
                    path,
                    content=StalledBody(),
                    headers=auth() | {"content-type": "application/json"},
                )

        for path in paths:
            response = asyncio.run(sent(path))
            assert response.status_code == 408, path
            assert response.headers["content-type"] == "application/problem+json"
            assert response.json()["detail"] == api.BODY_LATE_DETAIL

    def test_a_disconnect_reaches_the_app_with_no_answer(self):
        seen: list[dict] = []

        async def inner(scope, receive, send):
            seen.append(await receive())

        middleware = BodyLimitMiddleware(inner, max_bytes=lambda: 16)
        sent: list[dict] = []

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "POST", "headers": []}
        asyncio.run(middleware(scope, receive, send))
        assert (seen, sent) == ([{"type": "http.disconnect"}], [])


class TestConsumptionBudgets:
    """The bound the concurrency ceiling cannot be (#503).

    A ceiling is self-clearing, so a caller who submits serially stays inside it
    forever while spending without limit. These are the bounds that stop that,
    seen from the HTTP surface.
    """

    TIGHT = BudgetPolicy(
        window_seconds=3600,
        max_jobs_per_window=2,
        max_tokens_per_window=1_000_000,
        global_max_tokens_per_window=2_000_000,
    )

    def test_serial_submissions_hit_the_rate_the_ceiling_never_would(self):
        # Each of these finishes before the next is sent -- BackgroundTasks runs
        # the stub to completion inside the request -- so every one of them
        # clears a ceiling of 1. The rate is what refuses the third.
        client, _ = make_client(max_active_jobs=1, budget=self.TIGHT)
        for _ in range(self.TIGHT.max_jobs_per_window):
            assert (
                client.post("/v1/jobs", json=submission(), headers=auth()).status_code
                == 201
            )
        response = client.post("/v1/jobs", json=submission(), headers=auth())
        assert response.status_code == 429
        assert response.headers["content-type"] == "application/problem+json"

    def test_the_rate_is_per_subject(self):
        client, _ = make_client(max_active_jobs=1, budget=self.TIGHT)
        for _ in range(self.TIGHT.max_jobs_per_window):
            client.post("/v1/jobs", json=submission(), headers=auth())
        other = client.post("/v1/jobs", json=submission(), headers=auth("bob-token"))
        assert other.status_code == 201

    def test_a_token_budget_refuses_a_submission_the_rate_would_admit(self):
        tiny = self.TIGHT.model_copy(update={"max_tokens_per_window": 1})
        client, _ = make_client(budget=tiny)
        response = client.post("/v1/jobs", json=submission(), headers=auth())
        assert response.status_code == 429
        assert "tokens" in response.json()["detail"]

    def test_a_global_refusal_names_no_other_caller(self):
        # The message says the deployment is at its limit and stops. A figure
        # covering every subject is activity this caller has no business
        # reading; the operator's log carries it.
        tiny = self.TIGHT.model_copy(update={"global_max_tokens_per_window": 1})
        client, _ = make_client(budget=tiny)
        detail = client.post("/v1/jobs", json=submission(), headers=auth()).json()[
            "detail"
        ]
        assert "this deployment is at its consumption limit" in detail
        assert "alice" not in detail and "bob" not in detail

    def test_every_refusal_names_what_clears_it(self):
        # A 429 that does not say what to wait for teaches a client to retry
        # immediately, which is the load the bound exists to shed.
        for update, expected in (
            ({"max_jobs_per_window": 1}, "window to roll"),
            ({"max_tokens_per_window": 1}, "window to roll"),
            ({"global_max_tokens_per_window": 1}, "Retry later"),
        ):
            client, _ = make_client(budget=self.TIGHT.model_copy(update=update))
            client.post("/v1/jobs", json=submission(), headers=auth())
            response = client.post("/v1/jobs", json=submission(), headers=auth())
            assert expected in response.json()["detail"], update

    def test_a_refusal_is_logged_with_the_figure_the_response_withholds(self, caplog):
        tiny = self.TIGHT.model_copy(update={"global_max_tokens_per_window": 1})
        store = memory_store()
        asyncio.run(seed_machine(store, "alice", owner_id=str(uuid4())))
        client, _ = make_client(budget=tiny, store=store)
        with caplog.at_level(logging.WARNING, logger="katra.api"):
            client.post("/v1/jobs", json=submission(), headers=auth())
        refusal = next(r for r in caplog.records if "refused" in r.getMessage())
        assert UUID(refusal.args[0]).version == 4, "a refusal names the owner ID"
        assert "alice" not in caplog.text, "and never the sub"
        assert "over_global_budget" in caplog.text
        assert "across the deployment" in caplog.text

    def test_a_refusal_queues_nothing(self):
        tiny = self.TIGHT.model_copy(update={"max_tokens_per_window": 1})
        client, store = make_client(budget=tiny)
        client.post("/v1/jobs", json=submission(), headers=auth())
        probe = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description("an app")],
            frameworks=sample_selection(),
        )
        assert asyncio.run(admit(store, probe)).active == 0

    def test_a_completed_job_charges_what_it_measured(self):
        # The stub runner reports no usage, so a completed job settles to zero
        # and frees its whole reservation. That is reconciliation, and it is
        # what stops the coarse estimate from being a hard cap.
        # Room for one reservation of this submission and not for two.
        rendered = render_sources([Source.description("a web app storing orders")])
        # The stub runner holds no extract node, so it reserves one call.
        one = estimate(
            len(rendered.encode()), [FrameworkSelection(name="stride")], 0, 1, 1
        )
        tiny = self.TIGHT.model_copy(update={"max_tokens_per_window": one * 3 // 2})
        client, _ = make_client(budget=tiny)
        first = client.post("/v1/jobs", json=submission(), headers=auth())
        assert first.status_code == 201
        second = client.post("/v1/jobs", json=submission(), headers=auth())
        assert second.status_code == 201


class TestAHeaderThatDoesNotSpellANumber:
    """``str.isdigit`` is the wrong guard for both headers.

    A client sets these. A shape that ``isdigit`` passes and ``int`` refuses
    would raise in ``int``, which is a 500 on a header the caller controls.
    """

    @pytest.mark.parametrize("declared", ISDIGIT_TRAPS)
    def test_a_content_length_that_is_not_a_number_is_no_claim_at_all(self, declared):
        """Read off the raw header bytes, which is where such a value arrives.

        An HTTP client will not send a non-ASCII header, but the middleware
        decodes with ``latin-1`` and a byte is a byte on the wire. The declared
        length is only the cheap half anyway — the running byte count is what
        makes the bound true — so a header that names no number must read as no
        claim rather than as a crash.
        """
        middleware = BodyLimitMiddleware(lambda *_: None, max_bytes=lambda: 1000)
        scope = {
            "type": "http",
            "headers": [(b"content-length", declared.encode("latin-1", "replace"))],
        }

        assert middleware._declared_over_cap(scope) is False

    def test_a_content_length_over_the_cap_is_still_refused_before_a_byte(self):
        # The repair must not close the fast path it guards.
        middleware = BodyLimitMiddleware(lambda *_: None, max_bytes=lambda: 1000)
        scope = {"type": "http", "headers": [(b"content-length", b"1001")]}

        assert middleware._declared_over_cap(scope) is True

    @pytest.mark.parametrize("last_event_id", ISDIGIT_TRAPS)
    def test_a_last_event_id_that_is_not_a_number_resumes_from_the_start(
        self, last_event_id
    ):
        # Which is what a missing header does too: the value names no event,
        # so there is nothing to resume after.
        assert ascii_int(last_event_id, max_digits=18) is None


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_the_service_serves_no_schema_route(path):
    """The service serves no schema route, because the schema states the
    bounds and the source kinds a caller may not send."""
    client, _ = make_client()
    assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    "bad",
    [
        {"jwks_url": "http://plain.example/jwks", "api_audience": "katra-api"},
        {"jwks_url": "https://plain.example/jwks", "api_audience": ""},
    ],
)
def test_a_source_row_the_verifier_refuses_takes_only_itself_out(bad, caplog):
    """The verifier's settings read each source row: a row that they refuse
    is out of use and logged, and each other source still serves."""
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from katra.sql_store import identity_sources as identity_sources_table

    store = memory_store(*TOKENS.values())

    async def add_bad():
        async with store._transaction(writes=True) as connection:
            await connection.execute(
                insert(identity_sources_table).values(
                    id="source-bad",
                    kind="oidc",
                    admits="invitation",
                    enabled=True,
                    name="Bad",
                    issuer="https://plain.example",
                    created_at=datetime.now(UTC),
                    **bad,
                )
            )

    asyncio.run(add_bad())
    with caplog.at_level(logging.ERROR):
        sources = asyncio.run(store.account_tables.machine_accounts.api_sources())
    assert [source.issuer for source in sources] == ["https://issuer.example"]
    assert "https://plain.example" in caplog.text
    client, _ = make_client(store=store)
    assert client.post("/v1/jobs", json=submission(), headers=auth()).status_code == 201
