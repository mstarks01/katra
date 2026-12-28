"""The re-ask replay injects one fault and rebuilds the re-ask.

Two claims are tested offline. The round's check names exactly the injected
fault, the problems ``PROBLEMS_BY_SHAPE`` gives the shape on the faulted
draft, for each shape. And the re-ask request rebuilt from an archive equals
the one a scripted graph run sent, instruction and user turn, byte for byte.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import get_args

import pytest

from evals.harness import critic_replay, modes, recritic_replay
from evals.harness.bundle import write_failures, write_reports
from evals.harness.modes import EvalRunError
from evals.harness.paths import REPO_ROOT
from evals.harness.run_record import loaded, recorded_path
from katra.claims import (
    SETTLED_UNRECONCILED_KINDS,
    ProposedVerdict,
    Ruling,
    UnknownRef,
    UnreconciledKind,
)
from katra.critic import review_issues
from katra.frameworks import PACKAGES
from katra.graph_api import RecordGraph, graph_elements
from katra.markdown_loader import MarkdownLoader
from tests import test_evals_run_grounds as grounds
from tests.eval_factories import PRICED_ROUTE, stub_route
from tests.factories import asvs_draft, valid_model
from tests.test_evals_critic_replay import failed
from tests.test_evals_lane_replay import (  # noqa: F401  (fixtures)
    finished,
    record_requests,
    recorded,
)
from tests.test_evals_run_grounds import case  # noqa: F401  (fixture)

PACKAGE = PACKAGES["stride"]
#: The pipeline builder as the module defines it, before a sweep replaces it.
BUILD_EVAL_PIPELINE = modes.build_eval_pipeline
PACKAGE_LOADER = MarkdownLoader(REPO_ROOT / "frameworks" / "stride")
PROMPT_LOADER = MarkdownLoader(REPO_ROOT / "prompts")
SHAPES = get_args(recritic_replay.FaultShape)
#: The shapes a STRIDE first pass can carry: no STRIDE draft rules its unit out.
STRIDE_SHAPES = [shape for shape in SHAPES if shape != "confirmed-ruled-out"]

#: The sentence of each shape's first problem, as the round's check words it.
WORDS = {
    "dropped": "critic dropped draft",
    "duplicate-id": "is used by 2 drafts",
    "verdict-shape": "is rejected for reasoning but also names open facts",
    "confirmed-ruled-out": "excludes its unit and is ruled confirmed",
    "unresolved-unknown": "which element",
    "refused-text": "holds a web address or an e-mail address",
}


def sent_and_rebuilt(seen, archived, reask):
    """The turns sent with the rebuilt instruction, or None, and the rebuilt turn."""
    instruction, turn = asyncio.run(
        recritic_replay.compose(archived, reask, PACKAGE_LOADER, PROMPT_LOADER)
    )
    return dict(seen).get(instruction), turn


@pytest.fixture
def archived(recorded, case):  # noqa: F811
    out, _ = recorded
    return critic_replay.load_critic_call(finished(out, case.id), case.id, "stride")


@pytest.fixture
def open_facts(monkeypatch, archived):
    """Give every archived ruling one open fact and a reason.

    The scripted sweep confirms each draft with no reason, and a
    ``verdict-shape`` or an ``unresolved-unknown`` fault needs a ruling that
    names an open fact and gives a reason.
    """
    element_id = graph_elements(archived.graph)[0]
    fact = UnknownRef(
        element_id=element_id,
        attribute=archived.graph.attribute_names(element_id)[0],
    )
    real = recritic_replay.rulings_from_report

    def with_a_fact(block, drafts):
        return [
            ruling.model_copy(
                update={
                    "verdict": ruling.verdict.model_copy(
                        update={"related_unknowns": [fact], "reason": "open"}
                    )
                }
            )
            for ruling in real(block, drafts)
        ]

    monkeypatch.setattr(recritic_replay, "rulings_from_report", with_a_fact)


def test_each_shape_states_its_problems():
    assert set(recritic_replay.PROBLEMS_BY_SHAPE) == set(SHAPES) == set(WORDS)


def test_the_shapes_cover_each_kind_a_live_check_names():
    """A kind the check gains needs a shape, or the replay cannot measure it.

    ``unbriefed-change`` is the merge's mark, and code settles the kinds in
    ``SETTLED_UNRECONCILED_KINDS`` without a re-ask, so no re-ask is asked to
    repair any of them.
    """
    named = {
        kind for kinds in recritic_replay.PROBLEMS_BY_SHAPE.values() for kind in kinds
    }
    live = set(get_args(UnreconciledKind))
    assert named == live - {"unbriefed-change"} - SETTLED_UNRECONCILED_KINDS


@pytest.mark.parametrize("shape", STRIDE_SHAPES)
@pytest.mark.usefixtures("open_facts")
def test_each_fault_gives_its_problems_on_its_draft(archived, shape):
    for draft in archived.drafts[:2]:
        view = recritic_replay.fault_view(archived, draft.id, shape)

        assert [(each.kind, each.claim_id) for each in view.reask.problems] == [
            (kind, draft.id) for kind in recritic_replay.PROBLEMS_BY_SHAPE[shape]
        ]
        assert WORDS[shape] in view.reask.problems[0].message
        implicated = [] if shape == "duplicate-id" else [draft.id]
        assert [item["id"] for item in view.reask.unreconciled] == implicated


def test_a_draft_that_keeps_its_unit_cannot_be_confirmed_ruled_out(archived):
    draft = archived.drafts[0].id

    with pytest.raises(EvalRunError, match="does not rule its unit out"):
        recritic_replay.fault_view(archived, draft, "confirmed-ruled-out")


def test_a_confirmed_exclusion_is_the_one_fault_on_an_asvs_draft():
    """No case archive holds an ASVS first pass, so the draft is the check's own."""
    draft = asvs_draft(direction="excluded")
    ruled = Ruling(
        id=draft.id,
        verdict=ProposedVerdict(rejected_because="evidence", reason="not applicable"),
    )
    graph = RecordGraph.of_projected(valid_model(), None)
    faulty = recritic_replay.inject(
        [draft], graph, [ruled], draft.id, "confirmed-ruled-out"
    )

    problems = review_issues([draft], faulty, graph, ruled_in=())
    assert [(each.kind, each.claim_id) for each in problems.problems] == [
        ("verdict-shape", draft.id)
    ]
    assert WORDS["confirmed-ruled-out"] in problems.messages[0]


def test_an_unresolved_unknown_names_an_attribute_that_the_graph_denies_the_element():
    """The fault gives the open fact an attribute that the typed graph of the
    round does not give the element, so the round's check names it."""
    flow = "flow:entity:customer>process:web-app>login"
    ruled = Ruling(
        id="d1",
        verdict=ProposedVerdict(
            reason="open",
            related_unknowns=[UnknownRef(element_id=flow, attribute="authentication")],
        ),
    )
    graph = RecordGraph.of_projected(valid_model(), None)

    (faulty,) = recritic_replay.inject([], graph, [ruled], "d1", "unresolved-unknown")

    (ref,) = faulty.verdict.related_unknowns
    assert ref.element_id == flow
    assert ref.attribute not in graph.attribute_names(flow)


@pytest.mark.parametrize("shape", STRIDE_SHAPES)
@pytest.mark.usefixtures("open_facts")
def test_each_fault_view_sends_the_graphs_re_ask(
    monkeypatch,
    archived,
    case,  # noqa: F811
    shape,
):
    """A graph run whose critic emits the faulted first pass sends this re-ask.

    The archive's own sweep put its pipeline in place of the builder, so the
    builder is restored before a second sweep builds its own.
    """
    draft = archived.drafts[0].id
    view = recritic_replay.fault_view(archived, draft, shape)
    monkeypatch.setattr(modes, "build_eval_pipeline", BUILD_EVAL_PIPELINE)
    seen = record_requests(monkeypatch)

    grounds.sweep(
        monkeypatch,
        case,
        None,
        critic_first=[json.dumps({"claims": view.reask.emitted})],
    )

    sent, turn = sent_and_rebuilt(seen, archived, view.reask)
    assert sent == [turn], "no node sent this re-ask"


def answer(view, draft_id, **verdict) -> str:
    """The re-ask's answer: the faulted draft's ruling with the first pass's
    reason before the fault, with changes."""
    (ruling,) = (
        ruling
        for ruling in view.critic_round.canonical(view.reask.emitted)
        if ruling["id"] == draft_id
    )
    clean = view.clean
    reason = next(
        claim.verdict.reason
        for claim in (*clean.claims, *clean.rejected)
        if claim.id == draft_id
    )
    ruling["verdict"] |= {"reason": reason, **verdict}
    return json.dumps({"claims": [ruling]})


def test_a_repair_that_drops_the_address_leaves_no_problem(archived):
    draft = archived.drafts[0].id
    view = recritic_replay.fault_view(archived, draft, "refused-text")

    result = recritic_replay.repair(view, answer(view, draft))

    assert (result["schema_error"], result["remaining"], result["unbriefed"]) == (
        None,
        [],
        [],
    )
    assert result["status"]["repaired"] == result["status"]["answered"]


def test_a_repair_that_keeps_the_address_still_fails(archived):
    draft = archived.drafts[0].id
    view = recritic_replay.fault_view(archived, draft, "refused-text")

    result = recritic_replay.repair(
        view, answer(view, draft, reason="See https://example.com/notes.")
    )

    assert [problem["kind"] for problem in result["remaining"]] == ["refused-text"]
    assert result["status"]["repaired"] is None


def test_a_change_to_a_ruling_no_problem_named_is_unbriefed(archived):
    draft, other = (each.id for each in archived.drafts[:2])
    view = recritic_replay.fault_view(archived, draft, "refused-text")
    repaired = json.loads(answer(view, draft))["claims"]
    changed = json.loads(answer(view, other, reason="changed"))["claims"]

    result = recritic_replay.repair(view, json.dumps({"claims": repaired + changed}))

    assert [problem["kind"] for problem in result["unbriefed"]] == ["unbriefed-change"]
    assert result["remaining"] == []


def test_an_answer_outside_the_contract_is_kept_and_refused(archived):
    draft = archived.drafts[0].id
    view = recritic_replay.fault_view(archived, draft, "refused-text")

    result = recritic_replay.repair(view, json.dumps({"threats": []}))

    assert "Extra inputs are not permitted" in result["schema_error"]
    assert result["answer"] == json.dumps({"threats": []})


@pytest.mark.parametrize("as_stored", [True, False])
def test_the_re_ask_request_is_rebuilt_byte_for_byte(
    monkeypatch,
    case,  # noqa: F811
    tmp_path,
    as_stored,
):
    """The critic drops the spoofing draft, so the graph sends the re-ask.

    The positive check reads the answer as sent rather than as ADK stores it, and
    the graph never sent that request.
    """
    dropped = json.dumps(
        {
            "claims": [
                grounds.scripted_ruling(case, category)
                for category in grounds.STRIDE_CATEGORIES
                if category != "spoofing"
            ]
        }
    )
    seen = record_requests(monkeypatch)
    run = grounds.sweep(monkeypatch, case, None, critic_first=[dropped])
    out = tmp_path / "artifact.json"
    write_reports(str(out), "analysis", run.runs)
    write_failures(str(out), run.failed_states)
    archived = critic_replay.load_critic_call(failed(out, case.id), case.id, "stride")
    emitted = (
        recritic_replay.stored(dropped, "stride")
        if as_stored
        else json.loads(dropped)["claims"]
    )
    reask = critic_replay.round_of(archived).first(emitted)

    sent, turn = sent_and_rebuilt(seen, archived, reask)

    if not as_stored:
        assert sent is None
        return
    assert sent == [turn], "no node sent this re-ask"


def test_the_command_writes_the_repair_after_its_record(
    recorded,  # noqa: F811
    case,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    """One scripted re-ask that repairs the fault, through the command."""
    out, _ = recorded
    artifact = finished(out, case.id)
    archived = critic_replay.load_critic_call(artifact, case.id, "stride")
    draft = archived.drafts[0].id
    view = recritic_replay.fault_view(archived, draft, "refused-text")

    def scripted(deployment, graph_node, schema, spent, seen):
        async def call(instruction, turn):
            spent.append(0.01)
            return answer(view, draft)

        return call

    monkeypatch.setattr(recritic_replay, "node_call", scripted)
    stub_route(monkeypatch, recritic_replay)
    written = tmp_path / "repair.json"
    args = argparse.Namespace(
        artifact=artifact.path,
        case=case.id,
        framework="stride",
        draft=draft,
        fault="refused-text",
        accept_cost="unknown",
        out=written,
    )

    assert recritic_replay.command_recritic_replay(args) == 0

    held = json.loads(written.read_text(encoding="utf-8"))
    assert held["record"]["command"] == "recritic-replay"
    assert held["call"]["route"] == PRICED_ROUTE.selection.route
    assert held["call"]["sampling"] == PRICED_ROUTE.sampling.model_dump(mode="json")
    assert {one["path"] for one in held["record"]["inputs"]} == {
        recorded_path(path)
        for path in (
            artifact.path,
            *archived.files,
            *loaded((PACKAGE_LOADER, PROMPT_LOADER)),
        )
    }
    assert (held["draft"], held["fault"]) == (draft, "refused-text")
    assert (held["remaining"], held["unbriefed"]) == ([], [])


def test_a_draft_id_that_names_no_draft_is_refused(archived):
    with pytest.raises(EvalRunError, match="no draft X-99"):
        recritic_replay.fault_view(archived, "X-99", "dropped")
