"""Driving the real graph and stamping what each node execution presented.

These test :class:`~katra.execution.GraphExecutor` at its own
interface, because that is where stamping lives and both drivers — the
service and the eval harness — cross it. No Vertex endpoint is involved: each
LLM node is bound to a scripted stand-in that reports a ``model_version`` the
way a real provider does, so the served-build and execution-identity paths are
exercised without a live call.
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from google.adk.sessions import InMemorySessionService
from pydantic import ValidationError

from evals.harness.instruments import (
    charges_by_node,
    latency_by_node,
    usage_by_node,
)
from evals.harness.paths import REPO_ROOT
from katra import diagram_model, execution, extraction_gate, graph, graph_state
from katra.binding import fit_output_caps
from katra.deployment import Deployment
from katra.diagrams import DiagramRefusal
from katra.execution import (
    GraphExecutor,
    GraphFailed,
    GraphRun,
    _NodeFinish,
    seed_state,
)
from katra.frameworks import PACKAGES
from katra.frameworks.stride.record import STRIDE_CATEGORIES, DraftThreat
from katra.owner_slots import OwnerSlots
from katra.report import InputRef, Job, Report
from katra.sampling import (
    TierSampling,
    load_sampling,
)
from katra.sources import Source, render_sources
from tests.factories import (
    BASE_MODEL,
    DESCRIPTION_TEXT,
    HANG_SECONDS,
    STRONG_MODEL,
    TEST_PLACE,
    TEST_TIER_ENV,
    ChargedLlm,
    RetriedLlm,
    SilentLlm,
    SlowLlm,
    UnmeteredLlm,
    UpstreamNamingLlm,
    carrying,
    claims_json,
    emitted,
    package_answering,
    reading_source,
    repo_tiers,
    sample_fingerprint,
    sample_proposal,
    sample_ruling,
    sample_selection,
    scripted_pipeline,
    served_route,
    valid_model,
)

# This install's one package's own nodes: every per-framework role carries its
# framework, since two packages may declare a lane of the same name.
_STRIDE_NODES = graph_state.FrameworkNodes("stride")
CRITIC = _STRIDE_NODES.node(graph_state.CRITIC_ROLE)
RECRITIC = _STRIDE_NODES.node(graph_state.RECRITIC_ROLE)
ROUTER = _STRIDE_NODES.node(graph_state.ROUTER_ROLE)
#: This graph's node -> tier map, built for the selection above.
TIER_NODES = graph.tier_node_by_graph_node(("stride",))


DESCRIPTION = DESCRIPTION_TEXT


def happy_replies() -> dict[str, str]:
    """Extraction succeeds; spoofing drafts one threat; the critic confirms it."""
    return {
        "extract": emitted(valid_model()),
        # A category agent proposes — the critic's two rulings are not its to make.
        graph_state.Lane("stride", "spoofing").node_name: claims_json(
            sample_proposal("S-01", "spoofing")
        ),
        CRITIC: claims_json(sample_ruling("S-01")),
    }


def drive(pipeline, *, visited: list[str] | None = None, sources=None):
    """One Graph Run over the scripted pipeline."""

    async def on_node(node: str) -> None:
        if visited is not None:
            visited.append(node)

    async def scenario():
        executor = GraphExecutor(pipeline, app_name="stride-test")
        return await executor.run(
            sources if sources is not None else [Source.description(DESCRIPTION)],
            user_id="test-user",
            on_node=on_node,
        )

    return asyncio.run(scenario())


@pytest.fixture
def graph_run():
    pipeline, _ = scripted_pipeline(happy_replies())
    return drive(pipeline)


def by_node(run) -> dict:
    return {node_run.node: node_run for node_run in run.node_runs}


def test_the_run_carries_the_final_state_and_every_node_that_ran():
    visited: list[str] = []
    pipeline, _ = scripted_pipeline(happy_replies())
    run = drive(pipeline, visited=visited)

    assert graph_state.STATE_ANALYSIS in run.final_state
    assert [node_run.node for node_run in run.node_runs] == visited
    assert visited[0] == graph.EXTRACT_NODE
    assert visited[-1] == graph.ASSEMBLE_NODE


def test_node_runs_record_the_served_and_the_requested_model(graph_run):
    """``model`` is what answered; ``requested_model`` is what was asked for.

    Both are recorded and neither is compared — drift falls out of
    certification, not out of a comparison here.
    """
    nodes = by_node(graph_run)
    assert nodes[graph.EXTRACT_NODE].model == served_route(BASE_MODEL)
    assert nodes[graph.EXTRACT_NODE].requested_model == BASE_MODEL
    assert nodes[CRITIC].model == served_route(STRONG_MODEL)
    assert nodes[CRITIC].requested_model == STRONG_MODEL


def test_node_runs_record_the_binding_each_node_ran_on(graph_run):
    nodes = by_node(graph_run)
    assert nodes[graph.EXTRACT_NODE].binding == "base"
    assert nodes[CRITIC].binding == "strong"


def test_each_llm_row_carries_the_binding_the_deployment_gives_its_node(graph_run):
    """The report row and ``Deployment.binding_of`` read one rule."""
    deployment = Deployment.from_env(env=TEST_TIER_ENV)
    rows = [run for run in graph_run.node_runs if run.requested_model is not None]

    assert rows
    assert {run.node: run.binding for run in rows} == {
        run.node: deployment.binding_of(run.node) for run in rows
    }


def test_an_llm_node_with_no_binding_fails_the_run():
    """A graph built with no binding for an LLM node must not report it as
    code-only."""
    pipeline, _ = scripted_pipeline(happy_replies())

    with pytest.raises(KeyError):
        drive(dataclasses.replace(pipeline, node_bindings={}))


def test_a_deterministic_node_carries_no_model_and_no_fingerprint(graph_run):
    assemble = by_node(graph_run)[graph.ASSEMBLE_NODE]
    assert assemble.model is None
    assert assemble.requested_model is None
    assert assemble.binding is None
    assert assemble.execution_fingerprint is None


def test_a_node_with_no_served_build_carries_no_fingerprint():
    """Nothing honest to hash: better no identity than one keyed on a guess."""
    pipeline, _ = scripted_pipeline(happy_replies(), llm_class=SilentLlm)
    extract = by_node(drive(pipeline))[graph.EXTRACT_NODE]

    assert extract.model is None
    assert extract.execution_fingerprint is None
    # What was asked for is still known, and still recorded.
    assert extract.requested_model == BASE_MODEL


def test_node_runs_record_what_the_provider_says_each_call_cost(graph_run):
    """Each provider counter lands in its own vendor-neutral field.

    The scripted usage block carries five distinct values precisely so a
    transposed pair in the mapping fails here rather than being averaged away
    in a roll-up later.
    """
    critic = by_node(graph_run)[CRITIC]

    assert critic.usage is not None
    assert critic.usage.prompt_tokens == 1100
    assert critic.usage.cached_prompt_tokens == 700
    assert critic.usage.completion_tokens == 300
    # The number the accounting exists for: spent against max_output_tokens
    # and invisible in the emission that node produced.
    assert critic.usage.reasoning_tokens == 9000
    assert critic.usage.total_tokens == 10400


def test_a_deterministic_node_costs_nothing_and_records_nothing(graph_run):
    assert by_node(graph_run)[graph.ASSEMBLE_NODE].usage is None


def test_usage_is_recorded_even_when_the_served_build_is_not():
    """The two are independent: a missing build affects the fingerprint only."""
    pipeline, _ = scripted_pipeline(happy_replies(), llm_class=SilentLlm)
    extract = by_node(drive(pipeline))[graph.EXTRACT_NODE]

    assert extract.model is None
    assert extract.execution_fingerprint is None
    assert extract.usage is not None
    assert extract.usage.prompt_tokens == 1100


def test_a_node_records_what_its_provider_said_it_charged():
    """The figure travels beside the token counts, not instead of them.

    A vendor that reports a charge is priced from it; every other vendor is
    priced from the counts. A record that held one number could not say which
    of the two it was holding, so both are on the row.
    """
    pipeline, _ = scripted_pipeline(happy_replies(), llm_class=ChargedLlm)
    runs = by_node(drive(pipeline))

    extract = runs[graph.EXTRACT_NODE]
    assert extract.reported_charge_usd == pytest.approx(ChargedLlm.charge)
    assert extract.usage is not None


def test_a_node_whose_provider_reported_no_charge_records_none():
    """Most vendors state token counts and nothing else.

    ``None`` rather than zero: a call nobody priced and a call that cost nothing
    are different facts, and a zero here would read as the second.
    """
    pipeline, _ = scripted_pipeline(happy_replies())
    runs = by_node(drive(pipeline))

    assert runs[graph.EXTRACT_NODE].reported_charge_usd is None


def test_a_node_records_the_upstream_its_provider_named():
    """Evidence a gateway volunteers, recorded and never hashed."""
    pipeline, _ = scripted_pipeline(happy_replies(), llm_class=UpstreamNamingLlm)
    runs = by_node(drive(pipeline))

    extract = runs[graph.EXTRACT_NODE]
    assert extract.served_upstream == UpstreamNamingLlm.upstream
    assert (
        extract.execution_fingerprint
        == by_node(drive(pipeline))[graph.EXTRACT_NODE].execution_fingerprint
    )


def test_the_upstream_is_no_part_of_the_execution_fingerprint():
    """A provider renaming its own string must not move a blessed hash.

    Two runs of one configuration, one naming an upstream and one naming none,
    have to fingerprint identically — otherwise a manifest blesses a vocabulary
    nobody in this repository controls.
    """
    named, _ = scripted_pipeline(happy_replies(), llm_class=UpstreamNamingLlm)
    silent, _ = scripted_pipeline(happy_replies())

    with_upstream = by_node(drive(named))[graph.EXTRACT_NODE]
    without = by_node(drive(silent))[graph.EXTRACT_NODE]

    assert with_upstream.served_upstream == UpstreamNamingLlm.upstream
    assert without.served_upstream is None
    assert with_upstream.execution_fingerprint == without.execution_fingerprint


def test_a_retried_node_records_how_many_attempts_it_took():
    """The count is the only trace the failed attempts' prompts leave."""
    pipeline, _ = scripted_pipeline(happy_replies(), llm_class=RetriedLlm)
    runs = by_node(drive(pipeline))

    assert runs[graph.EXTRACT_NODE].attempts == 3
    assert runs[graph.EXTRACT_NODE].usage.prompt_tokens == 1100
    assert runs[graph.VALIDATE_NODE].attempts == 1


def test_a_provider_that_meters_nothing_yields_no_usage_at_all():
    """An unmeasured call must not read as a free one."""
    pipeline, _ = scripted_pipeline(happy_replies(), llm_class=UnmeteredLlm)
    extract = by_node(drive(pipeline))[graph.EXTRACT_NODE]

    assert extract.model == served_route(BASE_MODEL)
    assert extract.usage is None


def test_usage_by_node_sums_a_nodes_executions(graph_run):
    """A sweep runs one node once per case; the question is what it all cost."""
    critic = by_node(graph_run)[CRITIC]
    twice = [critic, critic.model_copy()]

    totals = usage_by_node(twice)

    assert totals[CRITIC].reasoning_tokens == 18000
    assert totals[CRITIC].total_tokens == 20800


def test_usage_by_node_omits_what_was_never_measured(graph_run):
    """Absent, not zeroed — a node with no usage is not a node that cost nothing."""
    assert graph.ASSEMBLE_NODE not in usage_by_node(graph_run.node_runs)
    assert CRITIC in usage_by_node(graph_run.node_runs)


def test_charges_by_node_sums_what_the_providers_reported(graph_run):
    """The same question as the usage fold, over the figure a gateway has."""
    critic = by_node(graph_run)[CRITIC]
    charged = critic.model_copy(update={"reported_charge_usd": 0.002})

    totals = charges_by_node([charged, charged.model_copy()])

    assert totals[CRITIC] == pytest.approx(0.004)


def test_charges_by_node_omits_a_node_whose_provider_reported_nothing(graph_run):
    """Absent, not zero — which is every node on a vendor that states no charge.

    Most vendors report token counts alone, so a zeroed entry here would read
    as a free call on nearly every run this repository makes.
    """
    assert charges_by_node(graph_run.node_runs) == {}


def test_latency_by_node_sums_and_keeps_the_slowest(graph_run):
    """The mean is not the number a timeout is set from, so both are kept."""
    critic = by_node(graph_run)[CRITIC]
    faster = critic.model_copy(update={"duration_ms": 10})
    slower = critic.model_copy(update={"duration_ms": 90})

    folded = latency_by_node([faster, slower])[CRITIC]

    assert folded.executions == 2
    assert folded.total_ms == 100
    assert folded.mean_ms == 50
    assert folded.slowest_ms == 90


def test_latency_by_node_counts_the_deterministic_nodes_too(graph_run):
    """Where usage omits them, latency must not: their seconds are real."""
    latency = latency_by_node(graph_run.node_runs)

    assert graph.ASSEMBLE_NODE in latency
    assert latency[graph.ASSEMBLE_NODE].executions == 1


def test_latency_by_node_charges_a_slow_model_to_its_own_node():
    """The fold is only worth reading if the duration lands on the right node."""
    pipeline, _ = scripted_pipeline(happy_replies(), llm_class=SlowLlm)
    latency = latency_by_node(drive(pipeline).node_runs)

    assert latency[graph.EXTRACT_NODE].total_ms >= 50
    assert latency[graph.ASSEMBLE_NODE].total_ms < 50


def test_every_llm_node_fingerprint_recomputes_from_what_the_run_recorded(graph_run):
    """The hash is derivable from the identity the node itself carries.

    Every input comes off the run: the two routes and the instruction digest
    from the row, the sampling from the pipeline's clear block, the build map
    from the install that produced it. A hash a reader cannot rebuild from the
    artifact is an assertion rather than evidence.
    """
    pipeline, _ = scripted_pipeline(happy_replies())
    tiers = repo_tiers()

    for node_run in graph_run.node_runs:
        canonical = TIER_NODES.get(node_run.node)
        if canonical is None:  # deterministic FunctionNode
            assert node_run.execution_fingerprint is None
            assert node_run.instruction_sha256 is None
            continue
        tier = tiers.binding_of(canonical)
        clear = pipeline.tier_sampling[tier].model_dump()
        assert node_run.instruction_sha256 == pipeline.instruction_sha256
        expected = sample_fingerprint(
            node_run.model,
            TierSampling(**clear),
            requested=node_run.requested_model,
            instructions=node_run.instruction_sha256,
        )
        assert node_run.execution_fingerprint == expected


def test_base_and_strong_nodes_get_different_identities(graph_run):
    """Different served build and tier sampling → distinct execution identities."""
    nodes = by_node(graph_run)
    extract_fp = nodes[graph.EXTRACT_NODE].execution_fingerprint
    critic_fp = nodes[CRITIC].execution_fingerprint

    assert extract_fp and critic_fp and extract_fp != critic_fp

    sampling = fit_output_caps(
        load_sampling(REPO_ROOT / "config" / "sampling.toml", env={}), repo_tiers()
    )
    critic_run = nodes[CRITIC]
    assert critic_fp == sample_fingerprint(
        served_route(STRONG_MODEL),
        sampling.for_binding("strong"),
        requested=critic_run.requested_model,
        instructions=critic_run.instruction_sha256,
    )


def test_durations_are_measured_from_the_last_predecessor(graph_run):
    """Never negative, and never the whole run's elapsed time for a late node."""
    nodes = by_node(graph_run)
    assert all(node_run.duration_ms >= 0 for node_run in graph_run.node_runs)
    # assemble runs last, so measuring from the run's start rather than from its
    # predecessor would make it the longest node in the graph.
    assert nodes[graph.ASSEMBLE_NODE].duration_ms <= max(
        node_run.duration_ms for node_run in graph_run.node_runs
    )


def test_a_repeated_node_is_timed_against_the_predecessor_that_preceded_it():
    """Each execution measures from the predecessor finish *before* it.

    Unreachable through :meth:`run` — the graph cannot loop, so no node name
    repeats in a drive — which is why this drives ``_node_runs`` directly with
    a finish sequence that repeats. Resolving predecessors against a name-keyed
    map of every finish gives the first ``validate`` the *second* ``extract``'s
    time, dating it after its own finish, and the clamp then reports 0 ms with
    nothing saying the number is wrong.
    """
    pipeline, _ = scripted_pipeline(happy_replies())
    executor = GraphExecutor(pipeline, app_name="stride-test")
    looped = [
        _NodeFinish(node=graph.EXTRACT_NODE, at=1.0, served_model=None),
        _NodeFinish(node=graph.VALIDATE_NODE, at=2.0, served_model=None),
        _NodeFinish(node=graph.EXTRACT_NODE, at=3.0, served_model=None),
        _NodeFinish(node=graph.VALIDATE_NODE, at=4.0, served_model=None),
    ]

    runs = executor._node_runs(looped, 0.0)

    validates = [run for run in runs if run.node == graph.VALIDATE_NODE]
    assert [run.duration_ms for run in validates] == [1000, 1000]


def test_an_llm_nodes_latency_is_charged_to_that_node():
    """The node that waited is the node whose duration shows the wait.

    ADK builds an LlmAgent's response event *before* the request goes out, and
    ``_finalize_model_response_event`` copies that timestamp onto the event it
    yields — so ``event.timestamp`` marks when the call was issued, not when it
    came back. Stamping from it charges every model's latency to whichever node
    runs next: a 58-second critic reads as 19 ms on ``critic`` and 58,035 ms on
    the ``router`` FunctionNode after it. The executor stamps observation time
    instead.

    This is the only test that can see the difference. Every other stand-in
    answers in ~0 ms, which reads identically under both rules.
    """
    pipeline, _ = scripted_pipeline(happy_replies(), llm_class=SlowLlm)
    nodes = by_node(drive(pipeline))

    # The LLM nodes waited; the deterministic nodes that follow them did not.
    assert nodes[graph.EXTRACT_NODE].duration_ms >= 40
    assert nodes[graph.VALIDATE_NODE].duration_ms < 40
    assert nodes[CRITIC].duration_ms >= 40
    assert nodes[ROUTER].duration_ms < 40


class TestARefusedFramework:
    """The run-time precondition gate, driven through the graph.

    **Tested here rather than as a function.** Driving ``prepare`` alone proves
    the predicate; only a drive proves the *topology*, which is the part that can
    drop a block or run a lane agent the gate meant to stop. Every test swaps
    STRIDE's total precondition for one that refuses, because a gate whose only
    exerciser always answers ``satisfied`` proves nothing.
    """

    def run(self, monkeypatch, result):
        carrying(monkeypatch, package_answering(result))
        pipeline, models = scripted_pipeline(happy_replies())
        visited: list[str] = []
        return drive(pipeline, visited=visited), visited, models

    def test_no_lane_agent_and_no_critic_runs(self, monkeypatch):
        """The whole point: a framework that will not run costs no model call."""
        _, visited, models = self.run(monkeypatch, "refuted")

        assert graph.PREPARE_NODE in visited
        assert graph.ASSEMBLE_NODE in visited
        assert not [node for node in visited if node.startswith("analyze_")]
        assert CRITIC not in visited
        assert models[CRITIC].seen == []

    def test_the_refusal_is_not_a_job_failure(self, monkeypatch):
        """A refusal is an answer about the system, not a defect in the run."""
        run, _, _ = self.run(monkeypatch, "refuted")

        assert graph_state.STATE_ANALYSIS in run.final_state
        assert graph_state.STATE_REJECTION not in run.final_state

    @pytest.mark.parametrize("result", ["refuted", "undecidable"])
    def test_the_block_survives_with_its_reason(self, monkeypatch, result):
        """The envelope's own check needs the block; the reader needs the reason."""
        run, _, _ = self.run(monkeypatch, result)
        block = graph.result_of(run.final_state).analyses[0]

        assert block.framework == "stride"
        assert block.claims == []
        assert block.summary.claim_count == 0
        assert [entry.unit for entry in block.scope] == list(STRIDE_CATEGORIES)
        assert all(entry.reason for entry in block.scope)

    def test_a_satisfied_precondition_still_runs_the_whole_subgraph(self, monkeypatch):
        """The unchanged case: the swap changes nothing when the answer is yes."""
        run, visited, _ = self.run(monkeypatch, "satisfied")
        block = graph.result_of(run.final_state).analyses[0]

        assert CRITIC in visited
        assert [claim.id for claim in block.claims] == ["S-01"]
        assert block.scope == []


def test_a_question_of_a_rule_folder_is_no_template(monkeypatch):
    """A question reaches a lane as a value, so a placeholder in it stays text."""
    stride = PACKAGES["stride"]
    rules = tuple(
        replace(rule, question="Does {input_text} show {system_model}?")
        for rule in stride.rules
    )
    carrying(monkeypatch, replace(stride, rules=rules))
    pipeline, models = scripted_pipeline(happy_replies())

    drive(pipeline)

    asked = "\n".join(
        text
        for name, model in models.items()
        if name.startswith("analyze_")
        for text in model.seen
    )
    assert "Does {input_text} show {system_model}?" in asked


def test_extract_only_entry_stamps_just_the_one_node():
    """Mode 1's graph: one LLM node, and an identity for it all the same."""
    # Only the one node this graph has. The extract-only entry leaves out every
    # framework's subgraph, so scripting a lane agent here would be scripting a
    # node that does not exist — which the fixture refuses rather than ignores.
    pipeline, _ = scripted_pipeline(
        {graph.EXTRACT_NODE: happy_replies()[graph.EXTRACT_NODE]},
        entry=graph.ENTRY_EXTRACT_ONLY,
    )
    run = drive(pipeline)

    assert [node_run.node for node_run in run.node_runs] == [graph.EXTRACT_NODE]
    assert run.node_runs[0].execution_fingerprint is not None


class TestSourceRendering:
    """The executor is where a job becomes prompt bytes (#54).

    The render rule itself is tested in ``test_sources`` against the pure
    function. What can only be seen here is the wiring: that the executor calls
    it, and that no caller can hand the graph text of their own instead.
    """

    def test_what_extraction_sees_is_the_rendered_sources(self):
        sources = [
            Source.description(
                f"{DESCRIPTION_TEXT} A web app storing orders.", label="Doc"
            ),
            Source.transcript("Ana: it writes to Postgres.", label="Kickoff call"),
        ]
        # The scripted models must cite labels this job carries: the gate checks
        # each element's excerpt citation, and the draft fan-in checks each
        # finding's quote against the source it names.
        proposal = sample_proposal(
            "S-01",
            "spoofing",
            quotes=[{"text": "a web app storing orders", "source_label": "Doc"}],
            evidence_refs=[],
        )
        replies = happy_replies() | {
            "extract": emitted(valid_model("Doc")),
            graph_state.Lane("stride", "spoofing").node_name: claims_json(proposal),
        }
        pipeline, models = scripted_pipeline(replies)

        drive(pipeline, sources=sources)

        assert render_sources(sources) in models[graph.EXTRACT_NODE].seen[0]

    def test_the_sources_are_read_off_the_event_loop(self, monkeypatch):
        # A diagram read is a subprocess that blocks its thread, and on the
        # loop's thread it stops each other request of the service.
        pipeline, _ = scripted_pipeline(happy_replies())
        threads = []

        def seeding(*args):
            threads.append(threading.get_ident())
            return seed_state(*args)

        monkeypatch.setattr(execution, "seed_state", seeding)

        async def scenario():
            await GraphExecutor(pipeline, app_name="stride-test").run(
                [Source.description(DESCRIPTION_TEXT)], user_id="test-user"
            )
            return threading.get_ident()

        loop_thread = asyncio.run(scenario())

        assert threads and loop_thread not in threads

    @staticmethod
    def held_reads(monkeypatch):
        """A run of an owner whose diagram read waits in its thread, the event
        that lets each read end, a semaphore that counts each started read, and
        the started reads."""
        pipeline, _ = scripted_pipeline(happy_replies())
        release = threading.Event()
        reading = threading.Semaphore(0)
        in_flight: list[int] = []

        def seeding(sources, extra_state):
            in_flight.append(threading.get_ident())
            reading.release()
            release.wait(HANG_SECONDS)
            return seed_state([Source.description(DESCRIPTION_TEXT)], extra_state)

        monkeypatch.setattr(execution, "seed_state", seeding)

        async def run(owner):
            await GraphExecutor(pipeline, app_name="stride-test").run(
                [Source(kind="diagram", label="d", text="flowchart LR\n  a --> b\n")],
                user_id=owner,
            )

        return run, release, reading, in_flight

    def test_a_cancelled_run_holds_its_read_token_until_the_thread_ends(
        self, monkeypatch
    ):
        # The deadline and the stop control cancel a run with a native cancel.
        # The read thread and its Node process continue, so the token must too:
        # a third read may start only when one of the two threads ends.
        run, release, reading, in_flight = self.held_reads(monkeypatch)

        async def scenario():
            limiter = execution._DIAGRAM_READS
            total = int(limiter.total_tokens)
            cancelled = [asyncio.create_task(run(f"o{n}")) for n in range(total)]
            for _ in cancelled:
                await asyncio.to_thread(reading.acquire)
            for task in cancelled:
                task.cancel()
            await asyncio.wait(cancelled)
            held_after_cancel = limiter.borrowed_tokens
            later = asyncio.create_task(run("later"))
            await asyncio.sleep(0.3)
            threads_while_held = len(in_flight)
            release.set()
            await later
            return held_after_cancel, threads_while_held, limiter.borrowed_tokens

        held_after_cancel, threads_while_held, held_at_end = asyncio.run(scenario())

        assert held_after_cancel == 2
        assert threads_while_held == 2
        assert held_at_end == 0

    def test_a_run_cancelled_as_it_takes_a_free_token_returns_it(self, monkeypatch):
        # The limiter grants a free token and then yields once. A cancel that
        # arrives at that yield must leave no token held. The one started read
        # shows that the run took its token before the cancel.
        run, release, _, in_flight = self.held_reads(monkeypatch)
        release.set()

        async def scenario():
            task = asyncio.create_task(run("o"))
            await asyncio.sleep(0)
            task.cancel()
            (ended,), _ = await asyncio.wait([task])
            await asyncio.sleep(0.3)
            return ended.cancelled(), execution._DIAGRAM_READS.borrowed_tokens

        assert asyncio.run(scenario()) == (True, 0)
        assert len(in_flight) == 1

    def test_a_run_cancelled_in_the_queue_starts_no_read(self, monkeypatch):
        run, release, reading, in_flight = self.held_reads(monkeypatch)

        async def scenario():
            limiter = execution._DIAGRAM_READS
            first = [
                asyncio.create_task(run(f"o{n}"))
                for n in range(int(limiter.total_tokens))
            ]
            for _ in first:
                await asyncio.to_thread(reading.acquire)
            queued = asyncio.create_task(run("queued"))
            await asyncio.sleep(0.1)
            queued.cancel()
            await asyncio.wait([queued])
            # The cancel returned the slot of its owner too.
            slot = execution._OWNER_DIAGRAM_READS.of("queued").borrowed_tokens
            release.set()
            await asyncio.gather(*first)
            await asyncio.sleep(0.1)
            return slot, len(in_flight), limiter.borrowed_tokens

        assert asyncio.run(scenario()) == (0, 2, 0)

    def test_the_reads_of_one_owner_hold_one_token_together(self, monkeypatch):
        """An owner reads diagrams for one admission or one run at a time, so
        its other reads leave a token to another owner. A cancelled caller's
        read keeps the slot of its owner until its thread ends."""
        run, release, reading, in_flight = self.held_reads(monkeypatch)

        async def scenario():
            limiter = execution._DIAGRAM_READS
            first = asyncio.create_task(run("busy"))
            await asyncio.to_thread(reading.acquire)
            first.cancel()
            await asyncio.wait([first])
            waiting = [asyncio.create_task(run("busy")) for _ in range(3)]
            await asyncio.sleep(0.1)
            held_by_one = limiter.borrowed_tokens
            other = asyncio.create_task(run("other"))
            read_of_other = await asyncio.to_thread(
                reading.acquire, timeout=HANG_SECONDS
            )
            release.set()
            await asyncio.gather(other, *waiting)
            return held_by_one, read_of_other

        assert asyncio.run(scenario()) == (1, True)
        assert len(in_flight) == 5

    def test_the_slots_of_the_owners_end_with_their_holders(self):
        """The map holds an entry only for an owner whose work holds or waits
        for its slot, so it does not grow with each owner that ever read."""

        async def scenario():
            slots = OwnerSlots()
            async with slots.of("a"):
                assert slots.of("a").borrowed_tokens == 1
                async with slots.of("b"):
                    held = len(slots._slots)
            return held, len(slots._slots)

        assert asyncio.run(scenario()) == (2, 0)

    @pytest.mark.parametrize(
        "source", [Source.description(DESCRIPTION_TEXT), reading_source()]
    )
    def test_sources_that_no_parser_reads_take_no_reader_token(self, source):
        """The admission and the run of a job wait for a token only where
        Mermaid's parser reads one of its Sources. A confirmed image reading
        is a diagram that no parser reads."""

        async def scenario():
            limiter = execution._DIAGRAM_READS
            holders = [object() for _ in range(int(limiter.total_tokens))]
            for holder in holders:
                limiter.acquire_on_behalf_of_nowait(holder)
            try:
                async with asyncio.timeout(HANG_SECONDS):
                    return await execution.seed_off_the_loop(
                        [source], None, owner_id="o"
                    )
            finally:
                for holder in holders:
                    limiter.release_on_behalf_of(holder)

        assert graph_state.STATE_INPUT_TEXT in asyncio.run(scenario())

    def test_the_diagrams_of_one_job_share_one_time_limit(self, monkeypatch):
        """Each diagram gets the time that the earlier ones left. Where the
        time ends, no later diagram is read, and the refusal names the diagram
        that took the most of it."""
        clock = [0.0]
        given = []

        def reading(text, *, seconds):
            given.append(seconds)
            took = min(float(text), seconds)
            clock[0] += took
            late = took < float(text)
            return DiagramRefusal(refused="r", cause="timeout" if late else "reader")

        monkeypatch.setattr(
            execution, "time", SimpleNamespace(monotonic=lambda: clock[0])
        )
        monkeypatch.setattr(execution, "read_diagram", reading)
        limit = execution.READ_TIMEOUT_SECONDS
        texts = {"small": 1, "slow": limit - 3, "last": 9, "unread": 1}
        readings = execution.read_diagrams(
            [
                Source.model_construct(kind="diagram", label=label, text=str(text))
                for label, text in texts.items()
            ]
        )

        assert given == [limit, limit - 1, 2]
        assert {label: r.cause for label, r in readings.items()} == {
            "small": "reader",
            "slow": "reader",
            "last": "timeout",
            "unread": "timeout",
        }
        assert readings["last"].slowest == readings["unread"].slowest == "slow"

    def test_seeding_the_input_text_directly_is_refused(self):
        # Seeding raw text is what would let the service and the eval harness
        # show one job to a model differently, so it is inexpressible.
        pipeline, _ = scripted_pipeline(happy_replies())
        executor = GraphExecutor(pipeline, app_name="stride-test")

        async def scenario():
            return await executor.run(
                [Source.description("text")],
                user_id="test-user",
                extra_state={graph_state.STATE_INPUT_TEXT: "text of my own"},
            )

        with pytest.raises(ValueError, match=graph_state.STATE_INPUT_TEXT):
            asyncio.run(scenario())

    def test_other_state_still_seeds(self):
        # Mode 2 injects an already-blessed model at a later entry point.
        pipeline, _ = scripted_pipeline(happy_replies())
        executor = GraphExecutor(pipeline, app_name="stride-test")

        async def scenario():
            return await executor.run(
                [Source.description(DESCRIPTION_TEXT)],
                user_id="test-user",
                extra_state={
                    graph_state.STATE_VALID_MODEL: valid_model().model_dump(mode="json")
                },
            )

        run = asyncio.run(scenario())
        assert graph_state.STATE_VALID_MODEL in run.final_state


class TestSessionCleanup:
    """A run's session goes when the run does, however the run ends.

    The session holds the rendered submission and every node's output, so a
    session the service kept would hold one job's text per job for the life of
    the process.
    """

    @staticmethod
    def _sessions(service) -> list[str]:
        async def scenario():
            listed = await service.list_sessions(
                app_name="stride-test", user_id="test-user"
            )
            return [session.id for session in listed.sessions]

        return asyncio.run(scenario())

    def test_a_completed_run_leaves_no_session(self):
        pipeline, _ = scripted_pipeline(happy_replies())
        service = InMemorySessionService()
        executor = GraphExecutor(
            pipeline, app_name="stride-test", session_service=service
        )

        async def scenario():
            await executor.run([Source.description(DESCRIPTION)], user_id="test-user")

        asyncio.run(scenario())
        assert self._sessions(service) == []

    def test_a_failed_run_leaves_no_session(self):
        pipeline, _ = scripted_pipeline(happy_replies() | {"extract": "not json"})
        service = InMemorySessionService()
        executor = GraphExecutor(
            pipeline, app_name="stride-test", session_service=service
        )

        async def scenario():
            await executor.run([Source.description(DESCRIPTION)], user_id="test-user")

        with pytest.raises(GraphFailed, match="Invalid JSON") as raised:
            asyncio.run(scenario())
        assert isinstance(raised.value.cause, ValueError)
        assert self._sessions(service) == []


class TestAGraphThatRaisesCarriesWhatRan:
    """A node that raises propagates with the node runs that finished before it.

    The provider billed every one of those, and the sweep priced the case at
    zero because nothing carried them out (#711). The raising node's own call
    is the one figure that never reaches the driver, so what comes out is a
    floor on the spend and is named as one.
    """

    def failing(self, replies):
        pipeline, _ = scripted_pipeline(replies)
        executor = GraphExecutor(pipeline, app_name="stride-test")

        async def scenario():
            await executor.run([Source.description(DESCRIPTION)], user_id="test-user")

        with pytest.raises(GraphFailed) as raised:
            asyncio.run(scenario())
        return raised.value

    def test_the_nodes_before_the_fault_ride_out(self):
        spoofing = graph_state.Lane("stride", "spoofing").node_name
        failed = self.failing(happy_replies() | {spoofing: "not json"})

        ran = [run.node for run in failed.node_runs]

        assert "extract" in ran
        assert spoofing not in ran, "the raising node's own call is not metered"
        assert isinstance(failed.cause, ValueError)

    def test_a_fault_on_the_first_node_carries_nothing(self):
        failed = self.failing(happy_replies() | {"extract": "not json"})

        assert failed.node_runs == ()

    def test_the_cause_is_the_exception_the_caller_would_have_caught(self):
        failed = self.failing(happy_replies() | {"extract": "not json"})

        assert failed.__cause__ is failed.cause
        assert "Invalid JSON" in str(failed)


class TestTheRunCompletesItself:
    """One reader turns a Graph Run into a Report, for the service and the harness.

    A driver that read the final state, stamped the re-ask count and called
    ``into_report`` itself would need every fix copied by hand (#709). Both
    drivers ask the run.
    """

    @staticmethod
    def job():
        now = datetime.now(UTC)
        return Job(
            id="job-1", created_at=now, completed_at=now, frameworks=sample_selection()
        )

    @staticmethod
    def input_ref():
        return InputRef.of(
            system_name="Test", sources=[Source.description(DESCRIPTION)]
        )

    def test_a_finished_run_reports_every_block_the_job_selected(self, graph_run):
        pipeline, _ = scripted_pipeline(happy_replies())

        report = graph_run.report(
            job=self.job(), input_ref=self.input_ref(), pipeline=pipeline
        )

        assert isinstance(report, Report)
        assert [block.framework for block in report.analyses] == ["stride"]
        assert report.job.revise_rounds == 0

    def test_a_run_that_extracts_names_its_format_and_its_strategy(self, graph_run):
        """The two provenance fields of a run whose graph extracts."""
        pipeline, _ = scripted_pipeline(happy_replies())

        report = graph_run.report(
            job=self.job(), input_ref=self.input_ref(), pipeline=pipeline
        )

        assert report.execution.extraction_format == "full"
        assert report.execution.extraction_strategy == "graph-first"

    def test_a_run_that_extracts_nothing_names_neither(self, graph_run):
        """The graph of a resumed job is seeded a model."""
        pipeline, _ = scripted_pipeline({}, entry=graph.ENTRY_RESUME)

        report = graph_run.report(
            job=self.job(), input_ref=self.input_ref(), pipeline=pipeline
        )

        assert report.execution.extraction_format is None
        assert report.execution.extraction_strategy is None

    def test_a_stored_report_of_the_compact_format_is_refused(self, graph_run):
        """The one extraction format is ``full`` (ADR 0175)."""
        pipeline, _ = scripted_pipeline(happy_replies())
        report = graph_run.report(
            job=self.job(), input_ref=self.input_ref(), pipeline=pipeline
        )
        stored = report.model_dump(mode="json")
        stored["execution"]["extraction_format"] = "compact-v4"

        with pytest.raises(ValidationError, match="extraction_format"):
            Report.model_validate(stored)

    def test_the_re_ask_count_is_stamped_from_the_runs_own_nodes(self, graph_run):
        """A driver that built the Job forgot the count; the run cannot."""
        pipeline, _ = scripted_pipeline(happy_replies())
        re_ask = graph_run.node_runs[-1].model_copy(
            update={
                "node": graph_state.FrameworkNodes("stride").node(
                    graph_state.RECRITIC_ROLE
                )
            }
        )
        run = GraphRun(
            final_state=graph_run.final_state, node_runs=[*graph_run.node_runs, re_ask]
        )

        report = run.report(
            job=self.job(), input_ref=self.input_ref(), pipeline=pipeline
        )

        assert isinstance(report, Report)
        assert report.job.revise_rounds == 1

    def test_a_run_that_reached_no_terminal_shape_is_the_drivers_to_name(self):
        pipeline, _ = scripted_pipeline(happy_replies())
        run = GraphRun(final_state={}, node_runs=[])

        with pytest.raises(graph.GraphProducedNothing):
            run.report(job=self.job(), input_ref=self.input_ref(), pipeline=pipeline)

    def test_the_drafts_read_back_as_the_packages_own_record(self, graph_run):
        (draft,) = graph_run.drafts_of("stride")

        assert isinstance(draft, DraftThreat)
        assert draft.id == "S-01"
        assert not hasattr(draft, "verdict")

    def test_a_framework_the_graph_never_fanned_in_has_no_drafts(self):
        run = GraphRun(final_state={}, node_runs=[])

        with pytest.raises(graph.GraphProducedNothing, match="no drafts"):
            run.drafts_of("stride")

    def test_the_proposals_are_each_lane_as_its_node_dumped_them(self, graph_run):
        proposals = graph_run.proposals_of("stride")

        assert set(proposals) == set(STRIDE_CATEGORIES)
        assert [claim["sequence"] for claim in proposals["spoofing"]["claims"]] == [1]
        assert proposals["tampering"]["claims"] == []


def test_a_deadline_in_a_node_body_returns_the_node_token(monkeypatch):
    # The deadline cancels the job task, and ADK cancels the node task in its
    # cleanup. The body holds one token while it runs. At the deadline the
    # token is back and the body is not at its end.
    started = threading.Event()
    release = threading.Event()
    ended = threading.Event()
    after_gate = extraction_gate.after_gate

    def held_body(model):
        started.set()
        release.wait(HANG_SECONDS)
        ended.set()
        return after_gate(model)

    monkeypatch.setattr(extraction_gate, "after_gate", held_body)
    pipeline, _ = scripted_pipeline(happy_replies())

    async def scenario():
        limiter = graph._NODE_THREADS
        held_by_the_body = None
        try:
            async with asyncio.timeout(HANG_SECONDS) as deadline:
                run = asyncio.ensure_future(
                    GraphExecutor(pipeline, app_name="stride-test").run(
                        [Source.description(DESCRIPTION_TEXT)], user_id="test-user"
                    )
                )
                await asyncio.to_thread(started.wait, HANG_SECONDS)
                held_by_the_body = limiter.borrowed_tokens
                deadline.reschedule(0)
                await run
        except TimeoutError:
            pass
        at_deadline = (held_by_the_body, limiter.borrowed_tokens, ended.is_set())
        release.set()
        await asyncio.to_thread(ended.wait, HANG_SECONDS)
        return at_deadline

    assert asyncio.run(scenario()) == (1, 0, False)
    assert ended.is_set()


class _NodeFailed(Exception):
    """The ``__context__`` that ADK gives the error of a failed node: it names
    the path of the node."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.error_node_path = path


class TestTheFailedAnswer:
    """Which error of a run is the failed answer of a model node."""

    LANE = graph_state.Lane("stride", "spoofing").node_name

    def agents(self, *, executed: bool = True):
        from tests.factories import ScriptedExecutor, on_executed_adapter

        pipeline, _ = scripted_pipeline(happy_replies())
        if executed:
            on_executed_adapter(pipeline, self.LANE, ScriptedExecutor())
        return pipeline.model_agents()

    def raised_in(self, error: Exception, node: str) -> Exception:
        error.__context__ = _NodeFailed(f"analysis_pipeline@1/{node}@1")
        return error

    def schema_error(self, schema) -> Exception:
        from pydantic import ValidationError

        try:
            schema.model_validate_json("not json")
        except ValidationError as error:
            return error
        raise AssertionError("the schema took text that is no JSON")

    def test_a_schema_error_of_the_node_s_output_schema_is_an_invalid_answer(self):
        agents = self.agents()
        error = self.raised_in(
            self.schema_error(agents[self.LANE].output_schema), self.LANE
        )

        failed = execution._answer_failure(error, agents)

        assert failed is not None
        assert failed.kind == "invalid_answer"
        assert failed.place == dataclasses.replace(TEST_PLACE, node=self.LANE)

    def test_a_schema_error_of_another_model_stays_general(self):
        """A check of the service code inside the node is no failed answer."""
        from katra.system_model import SystemModel

        error = self.raised_in(self.schema_error(SystemModel), self.LANE)

        assert execution._answer_failure(error, self.agents()) is None

    def test_a_schema_error_of_a_code_node_stays_general(self):
        agents = self.agents()
        error = self.raised_in(
            self.schema_error(agents[self.LANE].output_schema), "merge_stride"
        )

        assert execution._answer_failure(error, agents) is None

    def test_another_error_of_a_model_node_stays_general(self):
        """ADK raises a ``ValueError`` for a call of a tool that the node does
        not have; its message is the only sign, so it stays general."""
        error = self.raised_in(ValueError("Tool 'nope' not found."), self.LANE)

        assert execution._answer_failure(error, self.agents()) is None

    def test_a_node_with_no_place_stays_general(self):
        """An adapter with no place, as in a test, names nothing to store."""
        from katra.retry import TruncatedCompletionError

        error = self.raised_in(TruncatedCompletionError("cut", "{"), self.LANE)

        assert execution._answer_failure(error, self.agents(executed=False)) is None

    def test_a_silent_node_names_the_node_that_wrote_nothing(self):
        """The error comes from the code node that found the hole, and names
        the model node."""
        error = self.raised_in(
            graph.SilentNodeError("nothing was written", self.LANE), "merge_stride"
        )

        failed = execution._answer_failure(error, self.agents())

        assert failed is not None
        assert failed.kind == "empty_answer"
        assert failed.place.node == self.LANE

    def test_rows_that_give_no_model_of_the_diagrams_are_unmatched_rows(self):
        """The batch rows of ``extract`` hold text, so a fault of the rows is
        not an empty answer."""
        from tests.factories import ScriptedExecutor, on_executed_adapter

        pipeline, _ = scripted_pipeline(happy_replies())
        on_executed_adapter(pipeline, graph.EXTRACT_NODE, ScriptedExecutor())
        cause = diagram_model.DiagramAnswerError("no row for ['n1']")
        error = self.raised_in(graph.RowsAnswerError(cause), graph.EXTRACT_NODE)

        failed = execution._answer_failure(error, pipeline.model_agents())

        assert failed is not None
        assert failed.kind == "unmatched_rows"
        assert failed.place.node == graph.EXTRACT_NODE
