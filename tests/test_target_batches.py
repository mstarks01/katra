"""A STRIDE lane files claims on its targets in target batches of a fixed count (#2804).

A lane of a package with target batches makes one call for each target batch
where it has more than one. Each call reads the candidates that concern its
targets and a turn part that names them, and code keeps each proposal that
names no target of another batch alone.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncGenerator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from google.adk.agents import LlmAgent
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from katra import batch_calls, budgets, frameworks, graph
from katra.budgets import llm_calls_for
from katra.candidates import Candidate, CandidateSet
from katra.claims import FRAMEWORK_NAMES
from katra.compact import FULL_FORMAT
from katra.execution import seed_state
from katra.frameworks import (
    PACKAGES,
    FrameworkPackage,
    TargetBatches,
    lane_calls,
    target_batch_sizes,
    target_batches,
)
from katra.frameworks.stride import LANE_TARGET_TYPES, lane_targets
from katra.frameworks.stride.record import CATEGORY_LETTERS
from katra.jobs import JobFailure, PipelineCompleted, failure_of
from katra.markdown_loader import MarkdownLoader
from katra.model_size import MAX_ELEMENTS
from katra.report import FrameworkSelection
from katra.sources import Source
from katra.target_batches import (
    batch_candidates,
    batch_requests,
    batch_turn,
    candidates_text,
    is_target_stray,
    joined_proposals,
)
from tests.factories import (
    DESCRIPTION_TEXT,
    PROJECT_ROOT,
    TEST_PLACE,
    ScriptedExecutor,
    ScriptedLlm,
    adk_runner,
    emitted,
    on_executed_adapter,
    on_ruling_by_id,
    sample_proposal,
    sample_ruling,
    scripted_result,
    scripted_usage,
    served_build,
    valid_model,
)
from tests.factories import scripted_pipeline as build
from tests.test_pipeline import job, pair_job
from tests.test_regression_matrix import _text

STRIDE = PACKAGES["stride"]
NODES = graph.FrameworkNodes("stride")
SPOOFING = graph.Lane("stride", "spoofing")
ELEVATION = graph.Lane("stride", "elevation-of-privilege")
CUSTOMER = "entity:customer"
WEB_APP = "process:web-app"
STORE = "store:orders-db"


def test_a_target_batch_holds_at_most_its_size_of_targets_in_model_order():
    batches = TargetBatches(size=2, targets=lambda model, lane: ("a", "b", "c"))

    assert batches.batches(valid_model(), "spoofing") == [("a", "b"), ("c",)]
    assert batches.most_calls == math.ceil(MAX_ELEMENTS / 2)


def test_stride_lanes_analyze_the_types_that_the_reading_editor_names():
    """Each known element type selects the lanes whose letters the reading
    editor's table gives it, the letters that apply in one case included."""
    table = STRIDE.element_categories
    assert table is not None
    prefixes = {
        "external_entity": "entity",
        "process": "process",
        "data_store": "store",
    }
    for element_type, row in table.by_type.items():
        letters = {*row.letters, *row.conditional}
        lanes = {
            CATEGORY_LETTERS[lane]
            for lane, types in LANE_TARGET_TYPES.items()
            if prefixes[element_type] in types
        }
        assert lanes == letters, element_type


def test_the_targets_of_a_lane_are_its_elements_and_flows_in_model_order():
    model = valid_model()

    assert lane_targets(model, "spoofing") == (CUSTOMER, WEB_APP)
    assert lane_targets(model, "elevation-of-privilege") == (WEB_APP,)
    assert lane_targets(model, "tampering") == (
        WEB_APP,
        STORE,
        *(flow.id for flow in model.data_flows),
    )


def test_stride_cuts_its_lanes_and_asvs_does_not():
    """An ASVS lane rules on each requirement of its chapter at most once, so
    its output does not grow with the system."""
    assert target_batch_sizes() == {"stride": 15}
    assert lane_calls(STRIDE) == math.ceil(MAX_ELEMENTS / 15)
    assert lane_calls(PACKAGES["asvs"]) == 1
    assert target_batches(PACKAGES["asvs"], valid_model(), "authentication") == []


def _candidate(rule_id: str, *element_ids: str) -> Candidate:
    return Candidate(rule_id=rule_id, lane="spoofing", element_ids=element_ids)


#: Candidates on each target of the spoofing lane, on both, and on an element
#: that is no target of the lane.
CANDIDATES = CandidateSet(
    lane="spoofing",
    questions={"R1": "one?", "R2": "two?", "R3": "three?", "R4": "four?"},
    candidates=(
        _candidate("R1", CUSTOMER),
        _candidate("R2", WEB_APP),
        _candidate("R3", CUSTOMER, WEB_APP),
        _candidate("R4", STORE),
    ),
)


def test_a_target_batch_reads_the_candidates_that_concern_its_targets():
    """A candidate on a target of the batch goes to it, and a candidate on no
    target of the lane goes to every batch."""
    kept = batch_candidates(CANDIDATES, (CUSTOMER,), (CUSTOMER, WEB_APP))

    assert [candidate.rule_id for candidate in kept.candidates] == ["R1", "R3", "R4"]
    assert kept.questions == {"R1": "one?", "R3": "three?", "R4": "four?"}


def _texts(turn: types.Content) -> list[str]:
    return [part.text or "" for part in turn.parts or []]


def _turn(*texts: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text) for text in texts])


def _one_target_a_batch(monkeypatch) -> None:
    monkeypatch.setattr(
        frameworks, "PACKAGES", {**PACKAGES, "stride": _stride_sized(1)}
    )


def test_each_candidate_of_the_lane_reaches_a_target_batch(monkeypatch):
    """The union of the candidates of the batches is the lane's candidates."""
    _one_target_a_batch(monkeypatch)
    key = SPOOFING.key("candidates")

    batches, requests = batch_requests(
        frameworks.PACKAGES["stride"],
        valid_model(),
        "spoofing",
        key,
        CANDIDATES,
        _turn("input"),
        None,
    )

    assert batches == [(CUSTOMER,), (WEB_APP,)]
    read = {
        (candidate.rule_id, candidate.element_ids)
        for request in requests
        for candidate in CandidateSet.model_validate_json(
            graph.unfence(request.rendered[key])
        ).candidates
    }
    assert read == {
        (candidate.rule_id, candidate.element_ids)
        for candidate in CANDIDATES.candidates
    }


def test_the_part_that_names_the_target_batch_sits_before_the_closing_part():
    batches = [(CUSTOMER,), (WEB_APP,)]

    closed = _texts(batch_turn(_turn("input", "closing"), "closing", 1, batches))
    open_ = _texts(batch_turn(_turn("input"), None, 0, batches))

    assert closed[0] == "input"
    assert closed[-1] == "closing"
    assert "target batch 2 of 2" in closed[1]
    assert WEB_APP in closed[1]
    assert CUSTOMER not in closed[1]
    assert open_[0] == "input"
    assert "target batch 1 of 2" in open_[1]


def test_code_keeps_the_proposals_on_the_targets_of_their_batch():
    """A proposal on a target of another batch alone is dropped with a mark.
    A proposal that names only elements outside the lane's targets stays, as
    the lane skills allow, and so does an entry with no element names, for the
    lane's schema to judge."""
    batches = [(CUSTOMER,), (WEB_APP,)]
    own = {"title": "own", "affected_element_ids": [CUSTOMER]}
    folded = {"title": "folded", "affected_element_ids": ["Process:Web-App"]}
    other = {"title": "other", "affected_element_ids": [WEB_APP]}
    through = {"title": "through", "affected_element_ids": [STORE]}
    unnamed = {"title": "unnamed", "affected_element_ids": []}

    kept, dropped = joined_proposals(
        "stride",
        "spoofing",
        batches,
        [[own, other, through, unnamed], [folded, "text"]],
    )

    assert kept == [own, through, unnamed, folded, "text"]
    (mark,) = dropped
    assert mark.claim_id == "stride:spoofing:target-batch-1-proposal-1"
    assert is_target_stray(mark.claim_id)
    assert not is_target_stray("S-01")
    assert mark.title == "other"
    assert "target batch 1 of 2" in mark.reason


@pytest.mark.parametrize("framework", FRAMEWORK_NAMES)
def test_the_stray_id_of_each_lane_of_the_registry_is_read(framework):
    """The ID that the join composes for each framework and lane of the
    registry reads as a stray, and an ID of another framework does not."""
    for lane in PACKAGES[framework].lanes:
        _, (mark,) = joined_proposals(
            framework,
            lane,
            [(CUSTOMER,), (WEB_APP,)],
            [[{"title": "other", "affected_element_ids": [WEB_APP]}], []],
        )
        assert is_target_stray(mark.claim_id), mark.claim_id
        assert not is_target_stray(mark.claim_id.replace(framework, "linddun", 1))
        assert not is_target_stray(mark.claim_id + "\n")


def test_joined_proposals_needs_one_answer_for_each_batch():
    with pytest.raises(ValueError, match="1 lane answers for 2 batches"):
        joined_proposals("stride", "spoofing", [(CUSTOMER,), (WEB_APP,)], [[]])


def test_the_lane_callback_reads_the_candidates_that_prepare_rendered():
    """``prepare`` parks each lane's candidate set beside the text it renders
    into the lane's instruction, and the two are one set."""
    model = valid_model().model_dump(mode="json")
    extra = {
        graph.STATE_FRAMEWORK_OPTIONS: {"stride": {}},
        graph.STATE_VALID_MODEL: model,
    }
    ctx = SimpleNamespace(
        state=seed_state([Source.description(DESCRIPTION_TEXT)], extra)
    )
    loader = MarkdownLoader(PROJECT_ROOT / "frameworks" / "stride")

    graph.prepare_analysis(
        model,
        ctx,
        graph.GraphKeys.of(["stride"]),
        ["stride"],
        MarkdownLoader(PROJECT_ROOT / "domains"),
        {"stride": loader},
        assertions=False,
    )

    parked = ctx.state[NODES.key("candidate_sets")]
    assert set(parked) == set(STRIDE.lanes)
    for lane in NODES.lanes:
        rendered = ctx.state[lane.key("candidates")]
        assert (
            candidates_text(CandidateSet.model_validate(parked[lane.lane])) == rendered
        )


class _TargetLlm(ScriptedLlm):
    """A lane's model that files one claim on each target its turn names, and
    one claim on each other target of the spoofing lane. ``turns`` holds the
    text of each call's user turn."""

    reply: str = ""
    turns: list[str] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        turn = "\n".join(_texts(llm_request.contents[-1]))
        self.turns.append(turn)
        named = [target for target in (CUSTOMER, WEB_APP) if target in turn]
        claims = [_proposal(target) for target in named] + [
            _proposal(target) for target in (CUSTOMER, WEB_APP) if target not in named
        ]
        text = json.dumps({"claims": claims})
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=text)]),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


def _proposal(target: str) -> dict[str, Any]:
    proposal = sample_proposal("S-01", "spoofing", affected_element_ids=[target])
    return proposal.model_dump(mode="json", exclude={"sequence"})


def _stride_sized(size: int) -> FrameworkPackage:
    """The STRIDE package with target batches of ``size`` targets."""
    batches = STRIDE.target_batches
    assert batches is not None
    return replace(STRIDE, target_batches=replace(batches, size=size))


def _run(pipeline):
    return asyncio.run(adk_runner(pipeline).run(job(), lambda node: _noop()))


async def _noop() -> None:
    return None


def test_a_lane_makes_one_call_for_each_target_batch(monkeypatch):
    """With one target in each batch, the spoofing lane makes one call for
    each of its two targets. Each call names its own target. The claim that a
    call files on the other target is dropped and recorded, and the two claims
    on their own targets reach the critic in batch order."""
    _one_target_a_batch(monkeypatch)
    pipeline, _ = build({"extract": emitted(valid_model())})
    agent = pipeline.model_agents()[SPOOFING.node_name]
    lane = _TargetLlm(model=agent.canonical_model.model)
    agent.model = lane
    rulings = {
        claim_id: sample_ruling(claim_id).model_dump(mode="json")
        for claim_id in ("S-01", "S-02")
    }
    on_ruling_by_id(pipeline, NODES.node(graph.CRITIC_ROLE), rulings)

    outcome = _run(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    assert sorted("target batch 1 of 2" in turn for turn in lane.turns) == [
        False,
        True,
    ]
    (block,) = outcome.report.analyses
    assert [(claim.id, claim.affected_element_ids) for claim in block.all_claims()] == [
        ("S-01", [CUSTOMER]),
        ("S-02", [WEB_APP]),
    ]
    assert sorted(mark.claim_id for mark in block.dropped_claims) == [
        "stride:spoofing:target-batch-1-proposal-1",
        "stride:spoofing:target-batch-2-proposal-1",
    ]
    (row,) = [row for row in outcome.report.nodes if row.node == SPOOFING.node_name]
    assert row.attempts == 2


def test_a_lane_with_one_target_batch_makes_one_call(monkeypatch):
    """The elevation lane has one target, so it makes one call, and its turn
    names no target batch."""
    _one_target_a_batch(monkeypatch)
    pipeline, _ = build({"extract": emitted(valid_model())})
    agent = pipeline.model_agents()[ELEVATION.node_name]
    lane = _TargetLlm(model=agent.canonical_model.model)
    agent.model = lane

    _run(pipeline)

    assert len(lane.turns) == 1
    assert "target batch" not in lane.turns[0]


@pytest.mark.parametrize("split", [True, False])
def test_a_call_that_writes_nothing_fails_the_lane_as_one_call_does(monkeypatch, split):
    """A target batch call whose answer holds no text ends the job with
    ``empty_answer`` at the lane, as the one call of a lane does."""
    if split:
        _one_target_a_batch(monkeypatch)
    pipeline, _ = build({"extract": emitted(valid_model())})
    answer = json.dumps({"claims": [_proposal(CUSTOMER)]})
    on_executed_adapter(
        pipeline,
        SPOOFING.node_name,
        ScriptedExecutor(scripted_result(_text("")), scripted_result(_text(answer))),
    )

    with pytest.raises(Exception) as caught:
        _run(pipeline)

    assert failure_of(caught.value) == JobFailure(
        kind="empty_answer", place=replace(TEST_PLACE, node=SPOOFING.node_name)
    )


class _CountedLlm(ScriptedLlm):
    """A lane's model that files nothing and counts, with every other one, the
    calls held open at once."""

    reply: str = '{"claims": []}'
    open_calls: ClassVar[dict[str, int]] = {"now": 0, "most": 0}

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        counts = self.open_calls
        counts["now"] += 1
        counts["most"] = max(counts["most"], counts["now"])
        await asyncio.sleep(0.1)
        counts["now"] -= 1
        async for response in super().generate_content_async(llm_request, stream):
            yield response


def test_a_job_never_holds_more_lane_calls_than_its_places(monkeypatch):
    """With both packages and split STRIDE lanes, the one-call lanes and the
    target batch calls together hold no more calls at once than the job has
    places (``widest_fan_out()``)."""
    places = 4
    _one_target_a_batch(monkeypatch)
    monkeypatch.setattr(batch_calls, "widest_fan_out", lambda: places)
    monkeypatch.setattr(_CountedLlm, "open_calls", {"now": 0, "most": 0})
    names = tuple(sorted(PACKAGES))
    pipeline, _ = build({"extract": emitted(valid_model())}, frameworks=names)
    lanes = [lane for name in names for lane in graph.FrameworkNodes(name).lanes]
    for lane in lanes:
        agent = pipeline.model_agents()[lane.node_name]
        agent.model = _CountedLlm(model=agent.canonical_model.model)

    async def on_node(node: str) -> None:
        return None

    outcome = asyncio.run(adk_runner(pipeline).run(pair_job(names), on_node))

    assert isinstance(outcome, PipelineCompleted)
    assert _CountedLlm.open_calls["most"] == places


def test_the_reservation_counts_each_stride_lane_at_its_most_target_batches(
    monkeypatch,
):
    """A STRIDE lane can make one call for each target batch of a model at the
    element limit, where a lane with no target batches makes one call."""
    stride = [FrameworkSelection(name="stride")]
    batched = llm_calls_for(stride, 1, 1)
    unbatched = replace(STRIDE, target_batches=None)
    monkeypatch.setattr(budgets, "PACKAGES", {**PACKAGES, "stride": unbatched})

    assert batched - llm_calls_for(stride, 1, 1) == len(STRIDE.lanes) * (
        lane_calls(STRIDE) - 1
    )


def test_the_admission_counts_a_stride_lane_at_its_most_target_batches():
    nodes = graph.batched_nodes(FULL_FORMAT)

    assert nodes[SPOOFING.node_name] == graph.BatchedNode(15, lane_calls(STRIDE))
    assert graph.Lane("asvs", PACKAGES["asvs"].lanes[0]).node_name not in nodes


def test_a_change_of_a_target_batch_size_moves_the_instruction_digest(monkeypatch):
    """The size decides which targets each lane call reads, so it is part of
    what the graph was told."""
    nodes = [LlmAgent(name=SPOOFING.node_name, model="fake", instruction="a")]
    before = graph.instruction_digest(nodes, {}, None)
    monkeypatch.setattr(
        frameworks, "PACKAGES", {**PACKAGES, "stride": _stride_sized(14)}
    )

    assert graph.instruction_digest(nodes, {}, None) != before
