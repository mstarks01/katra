"""The critic rules on its drafts in batches of a fixed count (#2804).

Each test runs the real graph over scripted model replies. The critic node
makes one call for each batch of
:attr:`~katra.frameworks.FrameworkPackage.critic_batch_size` drafts, so
the output of one call does not grow with the number of drafts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from dataclasses import replace
from typing import ClassVar

import pytest
from google.genai import types
from pydantic import Field

from evals.harness.paths import REPO_ROOT
from katra import batch_calls, graph, graph_state
from katra import critic_round as critic_round_module
from katra.critic_round import MAX_CRITIC_BATCHES, critic_request
from katra.frameworks import PACKAGES, lane_calls
from katra.jobs import JobFailure, PipelineCompleted, failure_of
from katra.markdown_loader import MarkdownLoader
from katra.provider import GenerationResult
from katra.system_model import SystemModel
from tests.factories import (
    TEST_PLACE,
    RulingByIdLlm,
    adk_runner,
    claims_json,
    emitted,
    on_executed_adapter,
    on_ruling_by_id,
    sample_proposal,
    sample_ruling,
    scripted_usage,
    valid_model,
)
from tests.factories import scripted_pipeline as build
from tests.test_pipeline import job

NODES = graph_state.FrameworkNodes("stride")
CRITIC = NODES.node(graph_state.CRITIC_ROLE)
RECRITIC = NODES.node(graph_state.RECRITIC_ROLE)
SPOOFING = graph_state.Lane("stride", "spoofing").node_name
#: The job-wide rendered keys that both review prompts read.
SHARED_KEYS = (
    graph_state.STATE_SYSTEM_MODEL,
    graph_state.STATE_BOUNDARY_CROSSINGS,
    graph_state.STATE_INPUT_TEXT,
)

#: The STRIDE batch size.
SIZE = PACKAGES["stride"].critic_batch_size
#: Two full batches and one more draft.
COUNT = 2 * SIZE + 1
IDS = [f"S-{number:02d}" for number in range(1, COUNT + 1)]
RULINGS = {
    claim_id: sample_ruling(claim_id).model_dump(mode="json") for claim_id in IDS
}
BATCHES = [IDS[start : start + SIZE] for start in range(0, COUNT, SIZE)]


def drafted_pipeline():
    """The graph with the spoofing lane drafting :data:`IDS`."""
    proposals = [sample_proposal(claim_id, "spoofing") for claim_id in IDS]
    pipeline, _ = build(
        {"extract": emitted(valid_model()), SPOOFING: claims_json(*proposals)}
    )
    return pipeline


def drive(pipeline):
    visited: list[str] = []

    async def on_node(node: str) -> None:
        visited.append(node)

    outcome = asyncio.run(adk_runner(pipeline).run(job(), on_node))
    return outcome, visited


def quoted(instruction: str) -> list[str]:
    """Each draft ID that an instruction quotes, in order, once."""
    return list(dict.fromkeys(re.findall(r'"(S-\d\d)"', instruction)))


def test_the_critic_makes_one_call_for_each_batch_of_drafts():
    """Each call reads its own batch of drafts and no other, and every draft
    reaches the report."""
    pipeline = drafted_pipeline()
    critic = on_ruling_by_id(pipeline, CRITIC, RULINGS)

    outcome, visited = drive(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    assert len(critic.seen) == math.ceil(COUNT / SIZE) == 3
    assert [quoted(instruction) for instruction in critic.seen] == BATCHES
    (block,) = outcome.report.analyses
    assert [claim.id for claim in block.claims] == IDS
    assert RECRITIC not in visited
    assert visited.count(CRITIC) == 1


def test_the_node_row_sums_the_calls_of_its_batches():
    """The critic's row in the report meters every call of the node."""
    pipeline = drafted_pipeline()
    on_ruling_by_id(pipeline, CRITIC, RULINGS)

    outcome, _ = drive(pipeline)

    (row,) = [row for row in outcome.report.nodes if row.node == CRITIC]
    calls = len(BATCHES)
    assert row.usage.prompt_tokens == calls * scripted_usage().prompt_token_count
    assert row.attempts == calls


class _LastBatchFirst(RulingByIdLlm):
    """A critic whose call on a later batch answers sooner."""

    answered: list[str] = Field(default_factory=list)

    async def generate_content_async(self, llm_request, stream=False):
        ids = quoted(llm_request.config.system_instruction or "")
        await asyncio.sleep(0.01 * (COUNT - IDS.index(ids[0])))
        async for response in super().generate_content_async(llm_request, stream):
            self.answered.append(ids[0])
            yield response


def test_the_rulings_join_in_draft_order_whatever_order_the_calls_end_in(
    monkeypatch,
):
    """The answer of the last batch arrives first, and each call rules in the
    reverse of its draft order. The joined answer holds the batches in draft
    order, each batch's rulings as its call wrote them."""
    pipeline = drafted_pipeline()
    agent = pipeline.model_agents()[CRITIC]
    critic = _LastBatchFirst(
        model=agent.canonical_model.model, rulings=dict(reversed(RULINGS.items()))
    )
    agent.model = critic
    reviewed: list[list[str]] = []
    route = graph.route_review

    def kept(valid_model, ctx, keys, nodes):
        answer = ctx.state.get(nodes.key("reviewed"))
        reviewed.append([ruling["id"] for ruling in answer["claims"]])
        return route(valid_model, ctx, keys, nodes)

    monkeypatch.setattr(graph, "route_review", kept)

    outcome, _ = drive(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    assert critic.answered == [batch[0] for batch in reversed(BATCHES)]
    assert reviewed == [[i for batch in BATCHES for i in reversed(batch)]]


def test_only_the_batch_that_did_not_reconcile_gets_the_re_ask():
    """The critic drops one draft of the second batch. The one re-ask call
    reads that batch alone, and the report holds every draft."""
    pipeline = drafted_pipeline()
    on_ruling_by_id(pipeline, CRITIC, RULINGS, drop=frozenset({"S-15"}))
    recritic = on_ruling_by_id(pipeline, RECRITIC, RULINGS)

    outcome, visited = drive(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    assert len(recritic.seen) == 1
    assert quoted(recritic.seen[0]) == BATCHES[1]
    (block,) = outcome.report.analyses
    assert [claim.id for claim in block.claims] == IDS
    assert [(m.kind, m.claim_id) for m in block.unreconciled_rulings] == [
        ("dropped", "S-15")
    ]
    assert visited.count(RECRITIC) == 1


def test_a_batch_that_fails_after_the_re_ask_ends_the_job_on_the_re_ask_node():
    """The re-ask drops the draft again, and the job's typed failure names the
    framework and the re-ask node."""
    pipeline = drafted_pipeline()
    on_ruling_by_id(pipeline, CRITIC, RULINGS, drop=frozenset({"S-15"}))
    on_ruling_by_id(pipeline, RECRITIC, RULINGS, drop=frozenset({"S-15"}))

    with pytest.raises(Exception, match="dropped draft 'S-15'") as caught:
        drive(pipeline)

    assert failure_of(caught.value) == JobFailure(
        kind="critic_unreconciled", framework="stride", node=RECRITIC
    )


def test_a_ruling_on_a_draft_of_another_batch_is_dropped_and_marked():
    """Each call also rules on S-15, which only the second batch holds. Only
    the second batch's ruling counts, and the report marks the other two."""
    stray = sample_ruling(
        "S-15", verdict={"rejected_because": "reasoning", "reason": "stray"}
    ).model_dump(mode="json")
    pipeline = drafted_pipeline()
    on_ruling_by_id(
        pipeline,
        CRITIC,
        {key: value for key, value in RULINGS.items() if key != "S-15"},
        extra=[stray],
    )

    outcome, visited = drive(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    assert RECRITIC not in visited
    (block,) = outcome.report.analyses
    assert "S-15" in [claim.id for claim in block.rejected_claims]
    assert [(m.kind, m.claim_id) for m in block.unreconciled_rulings] == [
        ("invented", "S-15"),
        ("invented", "S-15"),
    ]


class _ByBatch:
    """An executor that rules on each draft its request quotes, and stops one
    batch's answer at the output limit where ``cut`` names its first draft."""

    def __init__(self, cut: str | None = None) -> None:
        self.cut = cut
        self.calls = 0

    async def generate(self, request) -> list[GenerationResult]:
        self.calls += 1
        ids = quoted(request.system_instruction or "")
        text = claims_json(*(sample_ruling(claim_id) for claim_id in ids))
        cap = request.sampling["max_output_tokens"]
        usage = scripted_usage().model_copy(update={"candidates_token_count": cap})
        return [
            GenerationResult(
                content=types.Content(role="model", parts=[types.Part(text=text)]),
                served_model="served",
                usage=usage,
                finish_reason="MAX_TOKENS" if ids[0] == self.cut else "STOP",
                reported_charge_usd=None,
                served_upstream=None,
                cache_write_tokens=None,
                schema_path=None,
                refusal_category=None,
            )
        ]


def test_each_call_of_a_batch_takes_the_share_of_cap_warning(caplog):
    """Each batch call passes through the node's adapter, so each one writes
    its own share-of-cap warning, and each names the critic node."""
    pipeline = drafted_pipeline()
    executor = _ByBatch()
    on_executed_adapter(pipeline, CRITIC, executor)

    with caplog.at_level(logging.WARNING, logger="katra.retry"):
        outcome, _ = drive(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "katra.retry" and "max_output_tokens" in record.getMessage()
    ]
    assert executor.calls == len(BATCHES)
    assert len(warnings) == len(BATCHES)
    assert all(f"node {CRITIC} " in warning for warning in warnings)


def test_a_batch_answer_cut_at_the_output_limit_fails_the_job_on_the_critic():
    """The second batch's answer stops at the output limit. The job's typed
    failure names the critic node and the place of its call."""
    pipeline = drafted_pipeline()
    on_executed_adapter(pipeline, CRITIC, _ByBatch(cut=BATCHES[1][0]))

    with pytest.raises(Exception) as caught:
        drive(pipeline)

    assert failure_of(caught.value) == JobFailure(
        kind="truncated", place=replace(TEST_PLACE, node=CRITIC)
    )


def test_each_rebuilt_batch_request_is_the_one_the_graph_sent(monkeypatch):
    """A replay renders each batch's request over the parked round, and each
    one is the request that the critic node sent for that batch, byte for
    byte."""
    pipeline = drafted_pipeline()
    critic = on_ruling_by_id(pipeline, CRITIC, RULINGS)
    rebuilt: list = []
    route = graph.route_review

    def kept(valid_model, ctx, keys, nodes):
        critic_round = graph._parked_round(
            keys.state(ctx), SystemModel.model_validate(valid_model), nodes
        )
        shared = {key: ctx.state[key] for key in SHARED_KEYS}
        rebuilt.extend(
            asyncio.run(
                critic_request(
                    MarkdownLoader(REPO_ROOT / "frameworks" / "stride"),
                    MarkdownLoader(REPO_ROOT / "prompts"),
                    nodes,
                    shared,
                    critic_round,
                )
            )
        )
        return route(valid_model, ctx, keys, nodes)

    monkeypatch.setattr(graph, "route_review", kept)

    outcome, _ = drive(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    assert len(rebuilt) == len(BATCHES)
    assert [instruction for instruction, _ in rebuilt] == critic.seen


def test_a_framework_over_its_batch_limit_fails_before_its_critic_runs(monkeypatch):
    """With a limit of two batches, 21 drafts need three. The job's typed
    failure names the framework, the critic node and the draft count, and the
    critic makes no call."""
    monkeypatch.setattr(critic_round_module, "MAX_CRITIC_BATCHES", 2)
    pipeline = drafted_pipeline()
    critic = on_ruling_by_id(pipeline, CRITIC, RULINGS)

    with pytest.raises(Exception, match="21 drafts") as caught:
        drive(pipeline)

    assert failure_of(caught.value) == JobFailure(
        kind="critic_batch_limit", framework="stride", node=CRITIC, draft_count=COUNT
    )
    assert critic.seen == []


class _Counted(RulingByIdLlm):
    """A critic that counts the calls it holds open at one time."""

    open_calls: list[int] = Field(default_factory=lambda: [0, 0])

    async def generate_content_async(self, llm_request, stream=False):
        self.open_calls[0] += 1
        self.open_calls[1] = max(self.open_calls)
        await asyncio.sleep(0.01)
        self.open_calls[0] -= 1
        async for response in super().generate_content_async(llm_request, stream):
            yield response


def test_at_most_the_widest_fan_out_of_batch_calls_run_at_once(monkeypatch):
    """With room for one call, the three batch calls run one at a time."""
    monkeypatch.setattr(batch_calls, "widest_fan_out", lambda: 1)
    pipeline = drafted_pipeline()
    agent = pipeline.model_agents()[CRITIC]
    critic = _Counted(model=agent.canonical_model.model, rulings=RULINGS)
    agent.model = critic

    outcome, _ = drive(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    assert len(critic.seen) == len(BATCHES)
    assert critic.open_calls[1] == 1


def test_the_reservation_counts_each_review_instruction_once_for_each_batch():
    """A review node sends its instruction once for each batch, so the
    admission counts it at the most batches, as it counts a lane in batches."""
    pipeline = drafted_pipeline()
    nodes = pipeline.prompt_bounds.nodes

    assert nodes[CRITIC].calls == nodes[RECRITIC].calls == MAX_CRITIC_BATCHES
    assert nodes[SPOOFING].calls == lane_calls(PACKAGES["stride"])
    assert (
        nodes[CRITIC].all_bytes()
        == nodes[CRITIC].instruction_bytes * MAX_CRITIC_BATCHES
    )
    assert pipeline.prompt_bounds.instruction_bytes() == sum(
        node.all_bytes() for node in nodes.values()
    )


class _JobCounted(RulingByIdLlm):
    """A critic that counts, with every other one, the calls held open at once."""

    open_calls: ClassVar[dict[str, int]] = {"now": 0, "most": 0}

    async def generate_content_async(self, llm_request, stream=False):
        counts = self.open_calls
        counts["now"] += 1
        counts["most"] = max(counts["most"], counts["now"])
        await asyncio.sleep(0.2)
        counts["now"] -= 1
        async for response in super().generate_content_async(llm_request, stream):
            yield response


@pytest.mark.parametrize("places", [1, 2])
def test_the_batch_calls_of_two_frameworks_share_the_places_of_their_job(
    monkeypatch, places
):
    """The critics of two frameworks hold no more calls at once than the job
    has places. Two places let both run together, so the two critics overlap."""
    from katra.frameworks import PACKAGES as ALL
    from tests.factories import SCRIPTED_FRAMEWORKS
    from tests.test_pipeline import pair_job

    monkeypatch.setattr(batch_calls, "widest_fan_out", lambda: places)
    monkeypatch.setattr(_JobCounted, "open_calls", {"now": 0, "most": 0})
    frameworks = tuple(sorted(ALL))
    replies = {"extract": emitted(valid_model())}
    for name in frameworks:
        fixture = SCRIPTED_FRAMEWORKS[name]
        replies[graph_state.Lane(name, fixture.lane).node_name] = fixture.proposal
    pipeline, _ = build(replies, frameworks=frameworks)
    for name in frameworks:
        fixture = SCRIPTED_FRAMEWORKS[name]
        (ruling,) = json.loads(fixture.ruling)["claims"]
        node = graph_state.FrameworkNodes(name).node(graph_state.CRITIC_ROLE)
        agent = pipeline.model_agents()[node]
        agent.model = _JobCounted(
            model=agent.canonical_model.model, rulings={fixture.claim_id: ruling}
        )

    async def on_node(node: str) -> None:
        return None

    outcome = asyncio.run(adk_runner(pipeline).run(pair_job(frameworks), on_node))

    assert isinstance(outcome, PipelineCompleted)
    assert _JobCounted.open_calls["most"] == places
