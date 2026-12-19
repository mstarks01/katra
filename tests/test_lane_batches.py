"""A STRIDE lane files claims on its subjects in batches of a fixed count (#2804).

A lane of a package with lane batches makes one call for each batch of
subjects where it has more than one batch. Each call reads the candidates and
the subjects of its batch, and code keeps each proposal that names a subject
of its batch.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import Any

import pytest
from google.adk.agents import LlmAgent
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from katra import budgets, frameworks, graph
from katra.budgets import llm_calls_for
from katra.candidates import Candidate, CandidateSet
from katra.frameworks import PACKAGES, FrameworkPackage, LaneBatches, lane_calls
from katra.frameworks.stride import LANE_SUBJECT_TYPES, lane_subjects
from katra.frameworks.stride.record import CATEGORY_LETTERS
from katra.jobs import PipelineCompleted
from katra.lane_batches import (
    batch_candidates,
    batch_turn,
    joined_proposals,
    subject_batches,
)
from katra.model_size import MAX_ELEMENTS
from katra.report import FrameworkSelection
from tests.factories import (
    ScriptedLlm,
    adk_runner,
    emitted,
    on_ruling_by_id,
    sample_proposal,
    sample_ruling,
    scripted_usage,
    served_build,
    valid_model,
)
from tests.factories import scripted_pipeline as build
from tests.test_pipeline import job

STRIDE = PACKAGES["stride"]
NODES = graph.FrameworkNodes("stride")
SPOOFING = graph.Lane("stride", "spoofing")
ELEVATION = graph.Lane("stride", "elevation-of-privilege")
CUSTOMER = "entity:customer"
WEB_APP = "process:web-app"


def test_a_batch_holds_at_most_its_size_of_subjects_in_model_order():
    batches = LaneBatches(size=2, subjects=lambda model, lane: ("a", "b", "c"))

    assert batches.batches(valid_model(), "spoofing") == [("a", "b"), ("c",)]
    assert batches.most_calls == math.ceil(MAX_ELEMENTS / 2)


def test_stride_lanes_rule_on_the_types_that_the_reading_editor_names():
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
            for lane, types in LANE_SUBJECT_TYPES.items()
            if prefixes[element_type] in types
        }
        assert lanes == letters, element_type


def test_the_subjects_of_a_lane_are_its_elements_and_flows_in_model_order():
    model = valid_model()

    assert lane_subjects(model, "spoofing") == (CUSTOMER, WEB_APP)
    assert lane_subjects(model, "elevation-of-privilege") == (WEB_APP,)
    assert lane_subjects(model, "tampering") == (
        WEB_APP,
        "store:orders-db",
        *(flow.id for flow in model.data_flows),
    )


def test_stride_cuts_its_lanes_and_asvs_does_not():
    """An ASVS lane rules on each requirement of its chapter at most once, so
    its output does not grow with the system."""
    assert STRIDE.lane_batches is not None
    assert STRIDE.lane_batches.size == 15
    assert lane_calls(STRIDE) == math.ceil(MAX_ELEMENTS / 15)
    assert PACKAGES["asvs"].lane_batches is None
    assert lane_calls(PACKAGES["asvs"]) == 1
    assert subject_batches(PACKAGES["asvs"], valid_model(), "authentication") == []


def test_a_batch_reads_the_candidates_that_name_one_of_its_subjects():
    candidates = CandidateSet(
        lane="spoofing",
        questions={"R1": "one?", "R2": "two?"},
        candidates=(
            Candidate(
                rule_id="R1",
                lane="spoofing",
                element_ids=(CUSTOMER,),
                facts={},
            ),
            Candidate(rule_id="R2", lane="spoofing", element_ids=(WEB_APP,), facts={}),
        ),
    )

    kept = batch_candidates(candidates, (CUSTOMER,))

    assert [candidate.rule_id for candidate in kept.candidates] == ["R1"]
    assert kept.questions == {"R1": "one?"}


def _turn(*texts: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text) for text in texts])


def _texts(turn: types.Content) -> list[str]:
    return [part.text or "" for part in turn.parts or []]


def test_the_part_that_names_the_batch_sits_before_the_closing_part():
    batches = [(CUSTOMER,), (WEB_APP,)]

    closed = _texts(batch_turn(_turn("input", "closing"), "closing", 1, batches))
    open_ = _texts(batch_turn(_turn("input"), None, 0, batches))

    assert closed[0] == "input"
    assert closed[-1] == "closing"
    assert "batch 2 of 2" in closed[1]
    assert WEB_APP in closed[1]
    assert CUSTOMER not in closed[1]
    assert open_[0] == "input"
    assert "batch 1 of 2" in open_[1]


def test_code_keeps_the_proposals_on_the_subjects_of_their_batch():
    """A proposal on the subject of another batch alone is dropped with a
    mark. A proposal that names only elements outside the lane's subjects
    stays, as the lane skills allow, and so does an entry with no element
    names, for the lane's schema to judge."""
    batches = [(CUSTOMER,), (WEB_APP,)]
    own = {"title": "own", "affected_element_ids": [CUSTOMER]}
    folded = {"title": "folded", "affected_element_ids": ["Process:Web-App"]}
    other = {"title": "other", "affected_element_ids": [WEB_APP]}
    through = {"title": "through", "affected_element_ids": ["store:orders-db"]}
    unnamed = {"title": "unnamed", "affected_element_ids": []}

    kept, dropped = joined_proposals(
        "stride",
        "spoofing",
        batches,
        [[own, other, through, unnamed], [folded, "text"]],
    )

    assert kept == [own, through, unnamed, folded, "text"]
    (mark,) = dropped
    assert mark.claim_id == "stride:spoofing:batch-1-proposal-1"
    assert mark.title == "other"
    assert "batch 1 of 2" in mark.reason


def test_joined_proposals_needs_one_answer_for_each_batch():
    with pytest.raises(ValueError, match="1 lane answers for 2 batches"):
        joined_proposals("stride", "spoofing", [(CUSTOMER,), (WEB_APP,)], [[]])


class _SubjectLlm(ScriptedLlm):
    """A lane's model that files one claim on each subject its turn names, and
    one claim on each other subject of the model's spoofing lane. ``turns`` holds the
    text of each call's user turn."""

    reply: str = ""
    turns: list[str] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        turn = "\n".join(_texts(llm_request.contents[-1]))
        self.turns.append(turn)
        named = [subject for subject in (CUSTOMER, WEB_APP) if subject in turn]
        claims = [_proposal(subject) for subject in named] + [
            _proposal(subject)
            for subject in (CUSTOMER, WEB_APP)
            if subject not in named
        ]
        text = json.dumps({"claims": claims})
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=text)]),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


def _proposal(subject: str) -> dict[str, Any]:
    proposal = sample_proposal("S-01", "spoofing", affected_element_ids=[subject])
    return proposal.model_dump(mode="json", exclude={"sequence"})


def _stride_sized(size: int) -> FrameworkPackage:
    """The STRIDE package with lane batches of ``size`` subjects."""
    batches = STRIDE.lane_batches
    assert batches is not None
    return replace(STRIDE, lane_batches=replace(batches, size=size))


def _one_subject_a_batch(monkeypatch) -> None:
    monkeypatch.setattr(
        frameworks, "PACKAGES", {**PACKAGES, "stride": _stride_sized(1)}
    )


def _run(pipeline):
    return asyncio.run(adk_runner(pipeline).run(job(), lambda node: _noop()))


async def _noop() -> None:
    return None


def test_a_lane_makes_one_call_for_each_batch_of_its_subjects(monkeypatch):
    """With one subject in each batch, the spoofing lane makes one call for
    each of its two subjects. Each call names its own subject. The claim that
    a call files on the other subject is dropped and recorded, and the two
    claims on their own subjects reach the critic in batch order."""
    _one_subject_a_batch(monkeypatch)
    pipeline, _ = build({"extract": emitted(valid_model())})
    agent = pipeline.model_agents()[SPOOFING.node_name]
    lane = _SubjectLlm(model=agent.canonical_model.model)
    agent.model = lane
    rulings = {
        claim_id: sample_ruling(claim_id).model_dump(mode="json")
        for claim_id in ("S-01", "S-02")
    }
    on_ruling_by_id(pipeline, NODES.node(graph.CRITIC_ROLE), rulings)

    outcome = _run(pipeline)

    assert isinstance(outcome, PipelineCompleted)
    assert len(lane.turns) == 2
    assert "batch 1 of 2" in lane.turns[0]
    assert "batch 2 of 2" in lane.turns[1]
    (block,) = outcome.report.analyses
    assert [(claim.id, claim.affected_element_ids) for claim in block.all_claims()] == [
        ("S-01", [CUSTOMER]),
        ("S-02", [WEB_APP]),
    ]
    assert sorted(mark.claim_id for mark in block.dropped_claims) == [
        "stride:spoofing:batch-1-proposal-1",
        "stride:spoofing:batch-2-proposal-1",
    ]
    (row,) = [row for row in outcome.report.nodes if row.node == SPOOFING.node_name]
    assert row.attempts == 2


def test_a_lane_with_one_batch_makes_one_call(monkeypatch):
    """The elevation lane has one subject, so it makes one call, and its turn
    names no batch."""
    _one_subject_a_batch(monkeypatch)
    pipeline, _ = build({"extract": emitted(valid_model())})
    agent = pipeline.model_agents()[ELEVATION.node_name]
    lane = _SubjectLlm(model=agent.canonical_model.model)
    agent.model = lane

    _run(pipeline)

    assert len(lane.turns) == 1
    assert "batch" not in lane.turns[0]


def test_the_reservation_counts_each_stride_lane_at_its_most_batches(monkeypatch):
    """A STRIDE lane can make one call for each batch of a model at the
    element limit, where a lane with no batches makes one call."""
    stride = [FrameworkSelection(name="stride")]
    batched = llm_calls_for(stride)
    unbatched = replace(STRIDE, lane_batches=None)
    monkeypatch.setattr(budgets, "PACKAGES", {**PACKAGES, "stride": unbatched})

    assert batched - llm_calls_for(stride) == len(STRIDE.lanes) * (
        lane_calls(STRIDE) - 1
    )


def test_the_admission_counts_a_stride_lane_at_its_most_batches():
    nodes = graph.batched_nodes()

    assert nodes[SPOOFING.node_name] == graph.BatchedNode(15, lane_calls(STRIDE))
    assert graph.Lane("asvs", PACKAGES["asvs"].lanes[0]).node_name not in nodes


def test_a_change_of_a_lane_batch_size_moves_the_instruction_digest(monkeypatch):
    """The size decides which subjects each lane call reads, so it is part of
    what the graph was told."""
    nodes = [LlmAgent(name=SPOOFING.node_name, model="fake", instruction="a")]
    before = graph.instruction_digest(nodes)
    monkeypatch.setattr(graph, "PACKAGES", {**PACKAGES, "stride": _stride_sized(14)})

    assert graph.instruction_digest(nodes) != before
