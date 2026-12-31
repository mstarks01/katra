"""Replay one framework's critic re-ask over a first pass with one injected fault.

This builds a re-ask from a first pass that holds no problem. It reads an
archived case's critic first pass from its report, which reconciles. It then
injects one fault of one shape (:data:`FaultShape`) on one draft:

* ``dropped`` — the draft has no ruling;
* ``duplicate-id`` — the draft has two rulings that differ in their reason;
* ``verdict-shape`` — the ruling is rejected for ``reasoning`` and still names
  its open facts;
* ``confirmed-ruled-out`` — the ruling confirms a draft that rules its unit
  out;
* ``unresolved-unknown`` — an open fact names an attribute its element does
  not have;
* ``refused-text`` — the ruling's reason holds a web address.

The round's own check must name exactly the problems :data:`PROBLEMS_BY_SHAPE` gives
the shape, or the command refuses the view before the call. The fault is on
one draft, so one batch holds every problem, and the re-ask sends one call. Its
request is :func:`~katra.critic_round.recritic_request` over the round's
:class:`~katra.critic_round.Reask`, and the answer is joined, merged and
checked by the round, as the graph's re-ask and second look do.
``tests/test_evals_recritic_replay.py`` holds the rebuilt request against the
one a real graph run sent, for each shape a STRIDE case can carry.

**The prompt files are today's.** The command prints both commits.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, TypedDict, assert_never, get_args

from google.adk.utils._schema_utils import validate_schema
from google.genai import types
from pydantic import ValidationError

from evals.harness import consent
from evals.harness.artifact import ProvenanceError, load_artifact, repo_commit
from evals.harness.assembly import ArchivedRulingError, rulings_from_report
from evals.harness.bundle import check_out
from evals.harness.critic_replay import (
    Archived,
    load_critic_call,
    round_of,
    shared_keys,
)
from evals.harness.modes import EvalRunError
from evals.harness.node_call import (
    HeldCalls,
    NodeCall,
    answers_file,
    batch_names,
    node_call,
    node_route,
    run_held,
    spent_line,
    write_stopped,
)
from evals.harness.paths import REPO_ROOT
from evals.harness.reference import CorpusError, refuse_holdout
from evals.harness.run_record import loaded, run_record_for
from katra.claims import (
    Claim,
    FrameworkName,
    Ruling,
    UnknownRef,
    UnreconciledKind,
    VerdictStatus,
)
from katra.critic_round import (
    Accepted,
    CriticRound,
    Reask,
    claims_of,
    recritic_request,
)
from katra.deployment import Deployment
from katra.frameworks import PACKAGES, schemas_for
from katra.graph_api import SystemGraph, graph_elements
from katra.graph_state import RECRITIC_ROLE, FrameworkNodes
from katra.markdown_loader import MarkdownLoader
from katra.system_model import all_attribute_names

#: One fault each, one for each kind of problem the round's check names.
FaultShape = Literal[
    "dropped",
    "duplicate-id",
    "verdict-shape",
    "confirmed-ruled-out",
    "unresolved-unknown",
    "refused-text",
]

#: The problems the round's check must name for each shape, in its order, each
#: on the faulted ID.
PROBLEMS_BY_SHAPE: Mapping[FaultShape, tuple[UnreconciledKind, ...]] = MappingProxyType(
    {
        "dropped": ("dropped",),
        "duplicate-id": ("duplicate-id",),
        "verdict-shape": ("verdict-shape",),
        "confirmed-ruled-out": ("verdict-shape",),
        "unresolved-unknown": ("unresolved-unknown",),
        "refused-text": ("refused-text",),
    }
)


@dataclass(frozen=True)
class FaultView:
    """One first pass with one injected fault, and the re-ask it routes to."""

    draft_id: str
    critic_round: CriticRound
    #: The first pass before the fault, accepted and assembled.
    clean: Accepted
    reask: Reask


def first_pass(archived: Archived) -> list[Ruling]:
    """The archived first pass, read from the case's report."""
    if archived.block is None:
        raise EvalRunError("the case wrote no report, so it holds no first pass")
    try:
        return rulings_from_report(archived.block, archived.drafts)
    except ArchivedRulingError as error:
        raise EvalRunError(str(error)) from error


def _with(ruling: Ruling, **fields: Any) -> Ruling:
    verdict = ruling.verdict.model_copy(update=fields)
    return ruling.model_copy(update={"verdict": verdict})


def _unknowns_with_a_foreign_attribute(
    ruling: Ruling, graph: SystemGraph
) -> list[UnknownRef]:
    """The ruling's open facts, the first on an element given an attribute it lacks.

    The attribute is the first of every element type's attributes that this
    element does not have, so the provider schema still admits it. ``graph``
    is the typed graph that the round reads.
    """
    elements = set(graph_elements(graph))
    unknowns = list(ruling.verdict.related_unknowns)
    for index, ref in enumerate(unknowns):
        if ref.element_id in elements and ref.attribute:
            own = graph.attribute_names(ref.element_id)
            foreign = next(
                (name for name in all_attribute_names() if name not in own), None
            )
            if foreign is None:
                raise EvalRunError(f"element {ref.element_id} has every attribute")
            unknowns[index] = ref.model_copy(update={"attribute": foreign})
            return unknowns
    raise EvalRunError(f"{ruling.id} names no attribute of an element")


def inject(
    drafts: Sequence[Claim],
    graph: SystemGraph,
    rulings: list[Ruling],
    draft_id: str,
    shape: FaultShape,
) -> list[Ruling]:
    """``rulings`` with one fault of ``shape`` on ``draft_id``. ``graph`` is
    the typed graph that the round reads."""
    index, ruling = next(
        (index, ruling) for index, ruling in enumerate(rulings) if ruling.id == draft_id
    )
    before, after = rulings[:index], rulings[index + 1 :]
    if shape == "dropped":
        changed = []
    elif shape == "duplicate-id":
        second = f"{ruling.verdict.reason} A second ruling.".strip()
        changed = [ruling, _with(ruling, reason=second)]
    elif shape == "verdict-shape":
        if not ruling.verdict.related_unknowns:
            raise EvalRunError(f"{draft_id} names no open fact")
        changed = [_with(ruling, rejected_because="reasoning")]
    elif shape == "confirmed-ruled-out":
        draft = next(draft for draft in drafts if draft.id == draft_id)
        if not type(draft).excludes(draft):
            raise EvalRunError(f"{draft_id} does not rule its unit out")
        changed = [_with(ruling, rejected_because=None, related_unknowns=[])]
    elif shape == "unresolved-unknown":
        unknowns = _unknowns_with_a_foreign_attribute(ruling, graph)
        changed = [_with(ruling, related_unknowns=unknowns)]
    elif shape == "refused-text":
        reason = f"{ruling.verdict.reason} See https://example.com/notes.".strip()
        changed = [_with(ruling, reason=reason)]
    else:
        assert_never(shape)
    return [*before, *changed, *after]


def fault_view(archived: Archived, draft_id: str, shape: FaultShape) -> FaultView:
    """The re-ask one injected fault routes to, or a refusal.

    Refused where the first pass before the fault does not reconcile, or
    where the check names anything but the problems :data:`PROBLEMS_BY_SHAPE`
    gives the shape, on the faulted ID.
    """
    if draft_id not in {draft.id for draft in archived.drafts}:
        raise EvalRunError(f"no draft {draft_id}")
    critic_round = round_of(archived)
    rulings = first_pass(archived)
    clean = critic_round.first(_emitted(rulings, archived.framework))
    if not isinstance(clean, Accepted):
        raise EvalRunError(
            "the first pass before the fault does not reconcile: "
            + "; ".join(clean.messages)
        )
    faulty = inject(archived.drafts, critic_round.graph, rulings, draft_id, shape)
    outcome = critic_round.first(_emitted(faulty, archived.framework))
    if isinstance(outcome, Accepted):
        raise EvalRunError(f"the {shape} fault on {draft_id} gives no problem")
    named = [(problem.kind, problem.claim_id) for problem in outcome.problems]
    if named != [(kind, draft_id) for kind in PROBLEMS_BY_SHAPE[shape]]:
        raise EvalRunError(
            f"the {shape} fault on {draft_id} does not give the"
            f" problems {list(PROBLEMS_BY_SHAPE[shape])}: {outcome.messages}"
        )
    return FaultView(draft_id, critic_round, clean, outcome)


def stored(raw: str, framework: FrameworkName) -> list[Any]:
    """The rulings in ``raw`` as the graph stores a critic's answer.

    ADK's own reader writes the node's output key, so ``previous_review`` holds
    the bytes the graph would hold.
    """
    return claims_of(validate_schema(schemas_for(framework).rulings, raw))


def _emitted(rulings: list[Ruling], framework: FrameworkName) -> list[Any]:
    answer = {"claims": [ruling.model_dump(mode="json") for ruling in rulings]}
    return stored(json.dumps(answer), framework)


async def compose(
    archived: Archived,
    reask: Reask,
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
) -> tuple[str, types.Content]:
    """The instruction and the user turn the recritic node sends for ``reask``.

    The one call is the call of the batch that holds the faulted draft.
    """
    (request,) = (
        await recritic_request(
            package_loader,
            prompt_loader,
            FrameworkNodes(archived.framework),
            shared_keys(archived),
            round_of(archived),
            reask,
        )
    ).values()
    return request


class StatusChange(TypedDict):
    """The draft's verdict before the fault, and after the repair."""

    answered: VerdictStatus
    #: ``None`` where the merged set still does not reconcile.
    repaired: VerdictStatus | None


class Repair(TypedDict):
    """What one re-ask answer did to one fault view."""

    problems: list[str]
    answer: str
    schema_error: str | None
    remaining: list[dict[str, Any]]
    unbriefed: list[dict[str, Any]]
    status: StatusChange


def repair(view: FaultView, raw: str) -> Repair:
    """What the re-ask's answer did, merged and checked as the second look does.

    ``schema_error`` is why an answer outside the rulings schema was not read.
    ``remaining`` is every problem the merged set still has, and ``unbriefed``
    is each ruling the re-ask changed that no problem named. The statuses are the
    draft's verdict before the fault, and after the repair.
    """
    result = Repair(
        problems=view.reask.messages,
        answer=raw,
        schema_error=None,
        remaining=[],
        unbriefed=[],
        status=StatusChange(answered=_status(view.clean, view.draft_id), repaired=None),
    )
    batches = view.critic_round.batches()
    (index,) = [
        index
        for index, batch in enumerate(batches)
        if view.draft_id in {draft.id for draft in batch.drafts}
    ]
    try:
        reply = stored(raw, view.critic_round.framework)
        joined, _ = view.critic_round.joined_replies({index: reply})
        merged, unbriefed = view.critic_round.merge(view.reask.first, joined)
    except ValidationError as error:
        result["schema_error"] = str(error)
        return result
    outcome = view.critic_round.outcome(merged)
    result["unbriefed"] = [problem.model_dump(mode="json") for problem in unbriefed]
    if isinstance(outcome, Accepted):
        result["status"]["repaired"] = _status(outcome, view.draft_id)
    else:
        result["remaining"] = [
            problem.model_dump(mode="json") for problem in outcome.problems
        ]
    return result


def _status(accepted: Accepted, draft_id: str) -> VerdictStatus:
    return next(
        claim.verdict.status
        for claim in (*accepted.claims, *accepted.rejected)
        if claim.id == draft_id
    )


async def replay(
    archived: Archived,
    view: FaultView,
    call: NodeCall,
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
) -> Repair:
    """The re-ask sent once, and what its answer repaired."""
    instruction, turn = await compose(
        archived, view.reask, package_loader, prompt_loader
    )
    return repair(view, await call(instruction, turn))


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "artifact", type=Path, help="the sweep whose first pass to read"
    )
    parser.add_argument("--case", required=True, help="the case the critic ran on")
    parser.add_argument(
        "--framework", required=True, choices=sorted(PACKAGES), help="the package"
    )
    parser.add_argument("--draft", required=True, help="the draft to put the fault on")
    parser.add_argument(
        "--fault", required=True, choices=get_args(FaultShape), help="the fault"
    )
    parser.add_argument(
        "--accept-cost",
        required=True,
        help="required: the dollars you accept for the call, or 'unknown' to"
        " accept a cost nobody states. The one call runs with no bound, as the"
        " first call of every held run does, so a cap of $0 refuses",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="also write the problems sent, the answer and what it repaired here."
        " A call that raises writes the route and the error",
    )


def command_recritic_replay(args: argparse.Namespace) -> int:
    """Send one re-ask over one injected fault and check the repair."""
    package_loader = MarkdownLoader(REPO_ROOT / "frameworks" / args.framework)
    prompt_loader = MarkdownLoader(REPO_ROOT / "prompts")
    try:
        refuse_holdout(args.case)
        check_out(args.out)
        artifact = load_artifact(args.artifact)
        archived = load_critic_call(artifact, args.case, args.framework)
        view = fault_view(archived, args.draft, args.fault)
        record = run_record_for(
            [args.out],
            "recritic-replay",
            {
                "case": args.case,
                "framework": args.framework,
                "draft": args.draft,
                "fault": args.fault,
            },
            {
                **{path: {} for path in (artifact.path, *archived.files)},
                **loaded((package_loader, prompt_loader)),
            },
        )
        node = FrameworkNodes(args.framework).node(RECRITIC_ROLE)
        deployment = Deployment.from_env()
        route = node_route(deployment, node)
        accepted = consent.gate(
            consent.replay_estimate([route.selection], deployment.tiers),
            args.accept_cost,
            None,
        )
    except (CorpusError, EvalRunError, ProvenanceError, FileNotFoundError) as error:
        print(error, file=sys.stderr)
        return 1
    except consent.ConsentRefused as refusal:
        print(refusal, file=sys.stderr)
        return 1
    print(
        f"material from {artifact.commit.commit}; prompt files from"
        f" {repo_commit().commit}"
    )
    spent: list[float | None] = []
    seen: list[dict[str, Any]] = []
    paid = node_call(
        deployment,
        node,
        schemas_for(args.framework).rulings,
        spent,
        seen,
    )
    held = HeldCalls(accepted, batch_names(1), deployment.env)
    call = held.wrap(paid, seen, route.selection.route, node)
    result, stopped = run_held(
        held, lambda: replay(archived, view, call, package_loader, prompt_loader)
    )
    if result is None:
        assert stopped is not None
        return write_stopped(args.out, record, route, seen, spent, stopped)
    if args.out is not None:
        repaired = {"draft": args.draft, "fault": args.fault, **result}
        args.out.write_text(
            answers_file(record, route, seen, repaired), encoding="utf-8"
        )
    if result["schema_error"] is not None:
        print(f"the answer was not read: {result['schema_error']}")
    print(
        f"{args.draft} {args.fault}:"
        f" {len(result['remaining'])} problems remain,"
        f" {len(result['unbriefed'])} unbriefed changes; status"
        f" {result['status']['answered']} -> {result['status']['repaired']}"
    )
    print(spent_line(spent))
    return 0
