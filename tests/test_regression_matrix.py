"""The regression matrix's scripted-graph rows (#2273).

Each test runs the real graph over scripted model replies and takes a
``fault`` flag: with the fault the graph meets the failure, and without it the
same run is the comparison arm. So each test proves the fault is what the
assertion detects, not a snapshot of what the run happens to emit.
The area files that ``docs/agents/regression-matrix.md`` names list each row with its
provenance and contract, and ``test_doc_reference_lints`` holds each test they name to
the tree.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest
from google.genai import types

from evals.harness import fan_in_accounting
from katra import critic_round as critic_round_module
from katra import fan_in as fan_in_module
from katra import graph, graph_state
from katra.assertions import CatalogProposal
from katra.critic import CriticOutputError
from katra.execution import AnswerFailureKind
from katra.frameworks import PACKAGES, FrameworkName, reads_capabilities, schemas_for
from katra.graph_api import RecordGraph
from katra.jobs import JobFailure, PipelineCompleted, failure_of
from tests.factories import (
    EMPTY_CLAIMS,
    SCRIPTED_FRAMEWORKS,
    TEST_PLACE,
    ScriptedExecutor,
    adk_runner,
    emitted,
    on_executed_adapter,
    on_ruling_by_id,
    scripted_result,
    valid_model,
)
from tests.factories import scripted_pipeline as build
from tests.test_pipeline import pair_job


def _two_drafts(framework: FrameworkName) -> tuple[dict, str]:
    """The fixture lane's emission with a second draft beside the first, and
    the ID the second draft composes to."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    key_field = schemas_for(framework).key_field
    emission = json.loads(fixture.proposal)
    emission["claims"].append(
        {
            **emission["claims"][0],
            key_field: fixture.second_key,
            "title": "A second scripted draft",
        }
    )
    second_id = PACKAGES[framework].compose_id(fixture.lane, fixture.second_key)
    return emission, second_id


def _replies(framework: FrameworkName, critic: str, recritic: str) -> dict[str, str]:
    """One package's run: its one lane drafts, and both review passes answer."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    nodes = graph_state.FrameworkNodes(framework)
    return {
        "extract": emitted(valid_model()),
        graph_state.Lane(framework, fixture.lane).node_name: fixture.proposal,
        nodes.node(graph_state.CRITIC_ROLE): critic,
        nodes.node(graph_state.RECRITIC_ROLE): recritic,
    }


def _run(framework: FrameworkName, replies: dict[str, str]):
    pipeline, _ = build(replies, frameworks=(framework,))
    return _drive(framework, pipeline)


def _drive(framework: FrameworkName, pipeline: graph.Pipeline):
    visited: list[str] = []

    async def on_node(node: str) -> None:
        visited.append(node)

    outcome = asyncio.run(adk_runner(pipeline).run(pair_job((framework,)), on_node))
    return outcome, visited


@pytest.mark.parametrize("fault", [True, False])
@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_a_first_pass_that_drops_the_draft_is_repaired_by_the_re_ask(framework, fault):
    """First-pass failure and bounded repair: the critic rules on nothing, the
    re-ask rules on the draft, and the report keeps the claim and says the
    first pass did not reconcile."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    critic = EMPTY_CLAIMS if fault else fixture.ruling
    outcome, visited = _run(framework, _replies(framework, critic, fixture.ruling))

    assert isinstance(outcome, PipelineCompleted)
    (block,) = outcome.report.analyses
    assert [claim.id for claim in block.all_claims()] == [fixture.claim_id]
    recritic = graph_state.FrameworkNodes(framework).node(graph_state.RECRITIC_ROLE)
    assert (recritic in visited) is fault
    assert bool(block.unreconciled_rulings) is fault


@pytest.mark.parametrize("fault", [True, False])
@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_a_re_ask_that_still_drops_the_draft_fails_the_job(framework, fault):
    """Terminal failure: the bounded repair runs once, and a second pass that
    still rules on nothing ends the job, naming the draft in the error, and
    the job stores a typed failure that names the framework and the node."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    recritic = EMPTY_CLAIMS if fault else fixture.ruling
    replies = _replies(framework, EMPTY_CLAIMS, recritic)

    if fault:
        with pytest.raises(Exception, match=fixture.claim_id) as caught:
            _run(framework, replies)
        chain = []
        error: BaseException | None = caught.value
        while error is not None:
            chain.append(error)
            error = error.__cause__ or error.__context__
        assert any(isinstance(link, CriticOutputError) for link in chain)
        assert failure_of(caught.value) == JobFailure(
            kind="critic_unreconciled",
            framework=framework,
            node=graph_state.FrameworkNodes(framework).node(graph_state.RECRITIC_ROLE),
        )
    else:
        outcome, _ = _run(framework, replies)
        assert isinstance(outcome, PipelineCompleted)


@pytest.mark.parametrize("fault", [True, False])
@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_an_invalid_proposal_costs_only_itself(framework, fault):
    """Preservation of unaffected records: an entry that fails its schema is
    dropped with the reason, and the valid draft beside it is ruled on."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    replies = _replies(framework, fixture.ruling, fixture.ruling)
    if fault:
        emission = json.loads(fixture.proposal)
        emission["claims"].append({"title": ""})
        replies[graph_state.Lane(framework, fixture.lane).node_name] = json.dumps(
            emission
        )

    outcome, _ = _run(framework, replies)

    assert isinstance(outcome, PipelineCompleted)
    (block,) = outcome.report.analyses
    assert [claim.id for claim in block.all_claims()] == [fixture.claim_id]
    reasons = [mark.reason for mark in block.dropped_claims]
    assert len(reasons) == int(fault)
    assert all(reason.startswith("fails the proposal schema") for reason in reasons)


@pytest.mark.parametrize("fault", [True, False])
@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_a_re_ask_keeps_the_first_pass_ruling_it_was_not_asked_to_change(
    framework, fault
):
    """Preservation across the re-ask: the first pass drops the second draft,
    and a re-ask that also changes the first draft's ruling keeps the first
    pass's ruling and records the unbriefed change."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    emission, second_id = _two_drafts(framework)
    (ruling,) = json.loads(fixture.ruling)["claims"]
    changed = {**ruling, "verdict": {"reason": "r", "rejected_because": "reasoning"}}
    replies = _replies(
        framework,
        json.dumps({"claims": [ruling]}),
        json.dumps(
            {"claims": [changed if fault else ruling, {**ruling, "id": second_id}]}
        ),
    )
    replies[graph_state.Lane(framework, fixture.lane).node_name] = json.dumps(emission)

    outcome, _ = _run(framework, replies)

    assert isinstance(outcome, PipelineCompleted)
    (block,) = outcome.report.analyses
    assert sorted(claim.id for claim in block.claims) == sorted(
        [fixture.claim_id, second_id]
    )
    unbriefed = [
        mark.claim_id
        for mark in block.unreconciled_rulings
        if mark.kind == "unbriefed-change"
    ]
    assert unbriefed == ([fixture.claim_id] if fault else [])


@pytest.mark.parametrize("fault", [True, False])
@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_a_proposal_the_fan_in_drops_silently_is_unexplained(
    monkeypatch, framework, fault
):
    """The fan-in loses a draft and records no reason. The accounting must
    name it, against a count taken from the lane's own emission."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    emission, second_id = _two_drafts(framework)
    stored = {fixture.lane: schemas_for(framework).proposals.model_validate(emission)}
    emitted_count = len(emission["claims"])
    if fault:
        real = fan_in_module.join_drafts

        def loses_the_first(*args, **kwargs):
            joined = real(*args, **kwargs)
            return joined._replace(drafts=joined.drafts[1:])

        monkeypatch.setattr(fan_in_module, "join_drafts", loses_the_first)

    package = PACKAGES[framework]
    merged = fan_in_module.fan_in(
        stored, package, RecordGraph.of_projected(valid_model(), None), {}
    )
    row = fan_in_accounting.account("case", stored, package, merged, ())

    assert len(row.proposals) == emitted_count
    assert row.unexplained == ((fixture.claim_id,) if fault else ())
    assert second_id in row.kept


@pytest.mark.parametrize("fault", [True, False])
@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_each_batch_of_drafts_gets_its_own_critic_call(framework, fault, monkeypatch):
    """With one draft in each batch, two drafts make two critic calls, and each
    call reads its own draft alone. Where the critic drops the second draft,
    the one re-ask call reads the second batch alone; else no re-ask runs."""
    monkeypatch.setattr(
        critic_round_module,
        "PACKAGES",
        {
            name: replace(package, critic_batch_size=1)
            for name, package in PACKAGES.items()
        },
    )
    fixture = SCRIPTED_FRAMEWORKS[framework]
    nodes = graph_state.FrameworkNodes(framework)
    emission, second_id = _two_drafts(framework)
    replies = _replies(framework, fixture.ruling, fixture.ruling)
    replies[graph_state.Lane(framework, fixture.lane).node_name] = json.dumps(emission)
    pipeline, _ = build(replies, frameworks=(framework,))
    (ruling,) = json.loads(fixture.ruling)["claims"]
    rulings = {fixture.claim_id: ruling, second_id: {**ruling, "id": second_id}}
    dropped = frozenset({second_id}) if fault else frozenset()
    critic = on_ruling_by_id(
        pipeline, nodes.node(graph_state.CRITIC_ROLE), rulings, drop=dropped
    )
    recritic = on_ruling_by_id(pipeline, nodes.node(graph_state.RECRITIC_ROLE), rulings)

    outcome, _ = _drive(framework, pipeline)

    def read(instruction: str) -> list[str]:
        return [claim_id for claim_id in rulings if f'"{claim_id}"' in instruction]

    assert isinstance(outcome, PipelineCompleted)
    (block,) = outcome.report.analyses
    assert sorted(claim.id for claim in block.all_claims()) == sorted(rulings)
    assert [read(instruction) for instruction in critic.seen] == [
        [fixture.claim_id],
        [second_id],
    ]
    assert [read(instruction) for instruction in recritic.seen] == (
        [[second_id]] if fault else []
    )


def _text(text: str) -> types.Content:
    return types.Content(role="model", parts=[types.Part(text=text)])


def _answers(kind: AnswerFailureKind, reply: str):
    """What the provider answers a node, so that its answer ends the run with
    ``kind``: one answer, or an answer and the answer to its re-ask."""
    return {
        "truncated": (scripted_result(_text(reply[:10]), "MAX_TOKENS"),),
        "content_filter": (scripted_result(_text(""), "SAFETY"),),
        "empty_answer": (scripted_result(_text("")),),
        "invalid_answer": (
            scripted_result(_text("not json")),
            scripted_result(_text("not json")),
        ),
    }[kind]


def _caught_failure(framework: FrameworkName, pipeline: graph.Pipeline):
    with pytest.raises(Exception) as caught:
        _drive(framework, pipeline)
    return failure_of(caught.value)


@pytest.mark.parametrize("fault", [True, False])
@pytest.mark.parametrize(
    "kind", ["truncated", "content_filter", "empty_answer", "invalid_answer"]
)
@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_a_lane_answer_that_ends_the_run_names_its_kind_and_place(
    framework, kind, fault
):
    """A lane answer that stops at the output limit or the content filter,
    that is empty, or that fails its schema after the re-ask, ends the job
    with a typed failure. The failure names the lane node and the place of
    its call. The same answer with no fault finishes the run."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    lane = graph_state.Lane(framework, fixture.lane).node_name
    replies = _replies(framework, fixture.ruling, fixture.ruling)
    pipeline, _ = build(replies, frameworks=(framework,))
    answers = (
        _answers(kind, fixture.proposal)
        if fault
        else (scripted_result(_text(fixture.proposal)),)
    )
    on_executed_adapter(pipeline, lane, ScriptedExecutor(*answers))

    if fault:
        assert _caught_failure(framework, pipeline) == JobFailure(
            kind=kind, place=replace(TEST_PLACE, node=lane)
        )
    else:
        outcome, _ = _drive(framework, pipeline)
        assert isinstance(outcome, PipelineCompleted)


#: Each model node that belongs to no one framework, with each framework whose
#: graph holds it and the pass that puts it in the graph. The graph holds the
#: capability reader only for a framework that applies its units by a rule
#: over capabilities.
_SHARED_NODES = [
    *(
        (node, framework, passes)
        for framework in sorted(PACKAGES)
        for node, passes in (
            (graph.EXTRACT_NODE, {}),
            (graph.ASSERT_NODE, {"assertions": True}),
        )
    ),
    *(
        (graph.CAPABILITIES_NODE, framework, {"capability_reader": True})
        for framework in sorted(PACKAGES)
        if reads_capabilities((framework,))
    ),
]


@pytest.mark.parametrize("fault", [True, False])
@pytest.mark.parametrize(("node", "framework", "passes"), _SHARED_NODES)
def test_a_shared_node_that_writes_nothing_names_its_place(
    node, framework, passes, fault
):
    """A model node that belongs to no one framework and writes nothing ends
    the job with ``empty_answer`` and its place. Its scripted answer finishes
    the run."""
    ruling = SCRIPTED_FRAMEWORKS[framework].ruling
    replies = _replies(framework, ruling, ruling)
    if passes.get("assertions"):
        replies[graph.ASSERT_NODE] = CatalogProposal(assertions=[]).model_dump_json()
    pipeline, models = build(replies, frameworks=(framework,), **passes)
    answers = (
        _answers("empty_answer", "")
        if fault
        else (scripted_result(_text(models[node].reply)),)
    )
    on_executed_adapter(pipeline, node, ScriptedExecutor(*answers))

    if fault:
        assert _caught_failure(framework, pipeline) == JobFailure(
            kind="empty_answer", place=replace(TEST_PLACE, node=node)
        )
    else:
        outcome, _ = _drive(framework, pipeline)
        assert isinstance(outcome, PipelineCompleted)


@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_a_failed_call_and_a_failed_answer_name_one_node(framework):
    """A failed call names its node by the label of its request, and a failed
    answer by the node path that ADK gives. The two rules name the same node."""
    from katra.provider import ProviderCallFailed
    from katra.retry import FailureKind, ProviderFailure

    class _CallFails:
        async def generate(self, request):
            raise ProviderCallFailed(
                ProviderFailure(
                    kind=FailureKind.NETWORK,
                    retryable=False,
                    retry_after_seconds=None,
                    detail="ConnectionError",
                )
            )

    fixture = SCRIPTED_FRAMEWORKS[framework]
    lane = graph_state.Lane(framework, fixture.lane).node_name
    replies = _replies(framework, fixture.ruling, fixture.ruling)
    places = []
    for executor in (
        _CallFails(),
        ScriptedExecutor(*_answers("truncated", fixture.proposal)),
    ):
        pipeline, _ = build(replies, frameworks=(framework,))
        on_executed_adapter(pipeline, lane, executor)
        failure = _caught_failure(framework, pipeline)
        assert failure is not None
        assert failure.place is not None
        places.append(failure.place.node)

    assert places == [lane, lane]
