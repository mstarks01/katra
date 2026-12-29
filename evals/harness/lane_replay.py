"""Replay one lane agent over the material a sweep captured for it (#1091).

A ``place`` loss says a rule led a lane to a reference's elements and the lane
drafted nothing there. Whether the lane read its lead badly or the lead arrived
badly is a question about one lane's request, and a sweep answers it at the
price of every case and every node. This asks it at the price of one call: it
rebuilds the request the lane made from ``<case>.lanes.json`` and sends that
request again, or a changed one. ``--plan`` sends many such calls under one
cap, and :func:`~evals.harness.consent.hold` runs before each call.

**The graph's readers, never a second copy.** The instruction is
:func:`~katra.graph.analyze_instruction`, and
:func:`~katra.node_requests.node_request` templates it over the
captured state keys and builds the user turn from ``prepare``'s captured
output, the way ADK does for the node. A lane in target batches sends one
request for each target batch, which
:func:`~katra.target_batches.batch_requests` builds from the captured model
and candidates, as the graph's lane callback does, and the answers join as
:func:`~katra.target_batches.joined_proposals` joins them. The answer parses
under the package's own proposal schema.
``tests/test_evals_lane_replay.py`` holds the rebuilt request against the one a
real graph run sent.

**The prompt files are today's.** The captured material is the run's, and the
instruction around it is read from this checkout. The command prints both
commits, and a replay across a prompt change measures that change. The run
record names each prompt and package file the run loaded, with its digest, so
a record from a changed tree still shows the text the lane read.

**One extra user part, on request.** ``--append`` sends a file's text as a
second part of the user turn, after the captured input. ADR 0030's measurement
tries its instruction this way, so both of its arms read the same prompt files.

**Today's ``prepare``, on request.** ``--prepare-today`` builds the lane's whole
request from the case instead of from a sweep: the real ``prepare`` node runs
offline over the case's blessed model, with no catalog or with the case's
signed facts as the assertion proposal. The two arms differ only in that
catalog, so a pair of replays measures what ``KATRA_ASSERTIONS`` can give a
lane when its pass writes exactly the signed rows (#1231). The lane's drafts
are then scored by :func:`~evals.harness.descendants.lane_must_finds`, for the
package that scores drafts by an action and a place. ``--system-model`` puts a
System Model file in place of the blessed model: the same elements, other
attribute values.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, get_args

from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from evals.harness import consent
from evals.harness.artifact import (
    EvalArtifact,
    ProvenanceError,
    corpus_digest,
    load_artifact,
    repo_commit,
)
from evals.harness.bundle import check_out, finished_file
from evals.harness.descendants import FRAMEWORK as SCORED
from evals.harness.descendants import lane_must_finds
from evals.harness.modes import EvalRunError, case_framework_options
from evals.harness.node_call import (
    NodeCall,
    NodeRoute,
    measured_run,
    node_call,
    node_route,
    spent_line,
)
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.printable import printable_line
from evals.harness.reference import (
    CorpusError,
    GoldenCase,
    case_graph,
    load_case,
    load_model_file,
    refuse_holdout,
)
from evals.harness.run_record import Selections, loaded, run_record_for
from evals.reference_facts import load_facts, signed_proposal
from katra.candidates import CandidateSet
from katra.claims import FrameworkName, ProposalBatch
from katra.critic_round import claims_of, rendered_request
from katra.deployment import Deployment
from katra.execution import GraphRun, seed_state
from katra.file_reads import read_json_object, read_text
from katra.frameworks import PACKAGES, lane_calls, package_for, schemas_for
from katra.graph import analyze_instruction, prepare_analysis, unfence
from katra.graph_api import RecordGraph, graph_elements
from katra.graph_state import (
    STATE_ASSERTION_PROPOSAL,
    STATE_EVIDENCE_CATALOG,
    STATE_FRAMEWORK_OPTIONS,
    STATE_SYSTEM_MODEL,
    STATE_VALID_MODEL,
    FrameworkNodes,
    GraphKeys,
    Lane,
    LaneArtifact,
)
from katra.markdown_loader import MarkdownLoader
from katra.node_requests import node_request
from katra.offline import LiveInferenceRefused
from katra.preparation import framework_lane_inputs
from katra.prompts import lane_closing
from katra.report import NodeRun
from katra.system_model import ELEMENT_GROUPS, SystemModel
from katra.target_batches import batch_requests, joined_proposals

#: What ``--prepare-today`` hands ``prepare`` as the catalog: none, which is a
#: job with ``KATRA_ASSERTIONS`` off, or the case's signed facts.
CatalogArm = Literal["none", "signed"]
CATALOG_ARMS: tuple[CatalogArm, ...] = get_args(CatalogArm)


def lane_of(framework: FrameworkName, name: str) -> Lane:
    """The lane ``name`` of ``framework``, or a refusal naming the real ones."""
    lanes = {lane.lane: lane for lane in FrameworkNodes(framework).lanes}
    if name not in lanes:
        raise EvalRunError(
            f"{framework} has no lane {name!r}; it has {', '.join(lanes)}"
        )
    return lanes[name]


def lanes_file(artifact: EvalArtifact, case_id: str) -> Path:
    """One case's ``<case>.lanes.json``, or a refusal saying why there is none.

    The file is found through :func:`~evals.harness.bundle.finished_file`, so
    a lost file of a finished case is refused by name. A failed case wrote no
    lane material, so it is refused too.
    """
    path = finished_file(artifact, case_id, "lanes")
    if path is None:
        raise EvalRunError(
            f"{case_id}: the artifact records the case as failed, so the sweep"
            " wrote no lane material for it"
        )
    return path


def material_at(path: Path) -> dict[str, Any]:
    """The lane material in one ``<case>.lanes.json``, or a refusal."""
    material = read_json_object(path, EvalRunError)
    if material.get("prepared") is None:
        raise EvalRunError(
            f"{path} carries no user turn; a lane's request without the input"
            " prepare handed it is not the request the lane made"
        )
    return material


def captured_lane(
    material: Mapping[str, Any], framework: FrameworkName, lane_name: str
) -> Mapping[LaneArtifact, str]:
    """One lane's captured artifacts in ``material``, keyed by placeholder, or a
    refusal.

    The one reader of a lane's artifacts in a lane capture.
    The capture holds each :data:`~katra.graph_state.LANE_ARTIFACTS` key
    and no other, as :meth:`~katra.graph_state.Lane.state` requires of
    what ``prepare`` writes, and each value is text.
    """
    lanes = material.get("lanes")
    framework_lanes = lanes.get(framework) if isinstance(lanes, Mapping) else None
    held = (
        framework_lanes.get(lane_name) if isinstance(framework_lanes, Mapping) else None
    )
    if not isinstance(held, Mapping):
        raise EvalRunError(f"the capture holds no {framework} lane {lane_name!r}")
    try:
        lane_of(framework, lane_name).state(held)
    except ValueError as error:
        raise EvalRunError(
            f"the {framework} lane {lane_name!r} capture is not a lane's state: {error}"
        ) from error
    unrendered = sorted(
        name for name, text in held.items() if not isinstance(text, str)
    )
    if unrendered:
        raise EvalRunError(
            f"the {framework} lane {lane_name!r} capture holds"
            f" {', '.join(unrendered)} as other than text"
        )
    artifacts: Mapping[LaneArtifact, str] = held
    return artifacts


@dataclass(frozen=True)
class SharedInput:
    """The shared keys a case's lanes were sent, as the sweep captured them."""

    #: Each element of the captured ``system_model``, by its ID, or ``None``
    #: where the key is refused.
    elements: Mapping[str, Mapping[str, Any]] | None
    #: The captured ``evidence_catalog`` table, or ``None`` where it is refused.
    evidence_catalog: str | None
    #: Why each refused key is refused, by its state key.
    refused: Mapping[str, str]


def captured_shared(material: Mapping[str, Any]) -> SharedInput:
    """The captured ``system_model`` and ``evidence_catalog`` of a case, each read
    apart.

    A key the capture lacks, or a model that is not a JSON object, is refused
    on its own, and the other key is still read.
    """
    shared = material.get("shared")
    held = shared if isinstance(shared, Mapping) else {}
    refused: dict[str, str] = {}
    texts: dict[str, str] = {}
    for key in (STATE_SYSTEM_MODEL, STATE_EVIDENCE_CATALOG):
        if isinstance(text := held.get(key), str):
            texts[key] = text
        else:
            refused[key] = f"the capture holds no shared {key} text"
    elements = None
    if STATE_SYSTEM_MODEL in texts:
        try:
            model = json.loads(unfence(texts[STATE_SYSTEM_MODEL]))
        except (ValueError, RecursionError) as error:
            model = None
            refused[STATE_SYSTEM_MODEL] = (
                f"the captured system model is not JSON: {error}"
            )
        if isinstance(model, dict):
            elements = {
                element["id"]: element
                for group in ELEMENT_GROUPS
                if isinstance(collection := model.get(group), list)
                for element in collection
                if isinstance(element, dict) and isinstance(element.get("id"), str)
            }
        else:
            refused.setdefault(
                STATE_SYSTEM_MODEL, "the captured system model holds no JSON object"
            )
    return SharedInput(elements, texts.get(STATE_EVIDENCE_CATALOG), refused)


async def compose_lane(
    material: dict[str, Any],
    framework: FrameworkName,
    lane_name: str,
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
) -> tuple[str, types.Content]:
    """The instruction and the user turn one lane was sent, rebuilt.

    The turn ends with the package's lane closing, as the graph's callback adds
    it, so ``--append`` comes after that.
    """
    lane = lane_of(framework, lane_name)
    state = {
        **material["shared"],
        **lane.state(captured_lane(material, framework, lane_name)),
    }
    template = analyze_instruction(
        package_loader, prompt_loader, package_for(framework), lane
    )
    return await node_request(
        template, state, material["prepared"], lane_closing(package_loader, framework)
    )


async def compose_batches(
    material: dict[str, Any],
    framework: FrameworkName,
    lane_name: str,
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
) -> tuple[list[tuple[str, ...]], list[tuple[str, types.Content]]]:
    """The target batches of one lane and the request of each, rebuilt, or
    neither where the lane made one call.

    The batches come from the typed graph of the captured model and from the
    captured candidates,
    through :func:`~katra.target_batches.batch_requests`, the function the
    graph's lane callback calls.
    """
    package = package_for(framework)
    if lane_calls(package) == 1:
        return [], []
    lane = lane_of(framework, lane_name)
    artifacts = captured_lane(material, framework, lane_name)
    _, turn = await compose_lane(
        material, framework, lane_name, package_loader, prompt_loader
    )
    batches, requests = batch_requests(
        package,
        RecordGraph.of_projected(captured_model(material), None),
        lane_name,
        lane.key("candidates"),
        captured_candidates(artifacts, lane_name),
        turn,
        lane_closing(package_loader, framework),
    )
    state = {**material["shared"], **lane.state(artifacts)}
    template = analyze_instruction(package_loader, prompt_loader, package, lane)
    return batches, [
        await rendered_request(template, state, request) for request in requests
    ]


def captured_candidates(
    artifacts: Mapping[LaneArtifact, str], lane_name: str
) -> CandidateSet:
    """The Candidate set that a captured lane read, or a refusal.

    The one reader of the captured Candidates. An archived set whose Candidates
    hold no ID reads too, and no proposal of its run names one.
    """
    try:
        return CandidateSet.model_validate_json(unfence(artifacts["candidates"]))
    except ValidationError as error:
        raise EvalRunError(
            f"the {lane_name} lane's captured candidates are not a candidate set:"
            f" {error.error_count()} error(s)"
        ) from error


def captured_model(material: Mapping[str, Any]) -> SystemModel:
    """The elements of the System Model that a case's lanes read, from the
    captured shared ``system_model``, or a refusal.

    The lanes read the model without each element's quote, and a capability
    the model states from a field carries no quote either, so only the
    element groups are read. The targets of a lane are elements.
    """
    shared = material.get("shared")
    text = shared.get(STATE_SYSTEM_MODEL) if isinstance(shared, Mapping) else None
    if not isinstance(text, str):
        raise EvalRunError(f"the capture holds no shared {STATE_SYSTEM_MODEL} text")
    try:
        captured = json.loads(unfence(text))
        return SystemModel.model_validate(
            {group: captured.get(group) or [] for group in ELEMENT_GROUPS}
        )
    except (ValueError, RecursionError, AttributeError) as error:
        raise EvalRunError(
            f"the captured system model holds no elements a lane read: {error}"
        ) from error


def fresh_leads(
    material: dict[str, Any],
    case: GoldenCase,
    framework: FrameworkName,
    lane_name: str,
    package_loader: MarkdownLoader,
) -> dict[str, Any]:
    """``material`` with one lane's leads, scope, notes and cases rebuilt today.

    The captured leads are the rules of the day the sweep ran. A replay that
    measures a rule change needs the lead the graph would send now, so this
    rebuilds the lane's four inputs from the case's blessed model through
    :func:`~katra.preparation.framework_lane_inputs`, the function the
    prepare node calls. The shared inputs stay as captured. It reads the
    blessed model, so it is exact for an analysis-mode sweep, where the lanes
    read that model, with the assertion layer off.
    """
    nodes = FrameworkNodes(framework)
    inputs = framework_lane_inputs(
        nodes,
        case.graph(),
        case.declaration(framework).options,
        package_loader,
    )
    lanes = {**material["lanes"], framework: dict(material["lanes"][framework])}
    lanes[framework][lane_name] = dict(inputs.artifacts[lane_name])
    return {**material, "lanes": lanes}


@dataclass(frozen=True)
class PreparedToday:
    """What today's ``prepare`` wrote for one case: the lanes' material, the
    state, and each file its loaders held, for a run record."""

    material: dict[str, Any]
    state: dict[str, Any]
    inputs: dict[Path, Selections]


def prepare_today(
    case: GoldenCase, framework: FrameworkName, arm: str
) -> PreparedToday:
    """Every lane input today's ``prepare`` writes over the case's model: the
    blessed one, or the file that :func:`with_system_model` put in its place.

    The real node over a plain session, seeded by
    :func:`~katra.execution.seed_state` as a graph run is, with the
    case's options. On the ``signed`` arm the case's signed facts are the
    assertion proposal, and ``prepare`` resolves and gates them itself, as it
    does an ``assert`` node's. The material is read through
    :meth:`~katra.execution.GraphRun.lane_material`, the reader a
    sweep's lane capture uses.
    """
    if arm not in CATALOG_ARMS:
        raise EvalRunError(
            f"unknown catalog arm {arm!r}; use {', '.join(CATALOG_ARMS)}"
        )
    valid_model = case.model.model_dump(mode="json")
    extra = STATE_FRAMEWORK_OPTIONS.entry(
        case_framework_options(case)
    ) | STATE_VALID_MODEL.entry(valid_model)
    if arm == "signed":
        facts = load_facts(CORPUS_DIR / case.id)
        extra |= STATE_ASSERTION_PROPOSAL.entry(
            signed_proposal(facts).model_dump(mode="json")
        )
    ctx = SimpleNamespace(state=seed_state(case.sources, extra))
    domains = MarkdownLoader(REPO_ROOT / "domains")
    package = MarkdownLoader(REPO_ROOT / "frameworks" / framework)
    event = prepare_analysis(
        valid_model,
        ctx,
        GraphKeys.of([framework]),
        [framework],
        domains,
        {framework: package},
        assertions=arm == "signed",
    )
    run = GraphRun(final_state=ctx.state, node_runs=[], prepared=event.output)
    return PreparedToday(
        run.lane_material([framework]), ctx.state, loaded((domains, package))
    )


def with_system_model(case: GoldenCase, path: Path) -> GoldenCase:
    """``case`` with the System Model at ``path`` in place of its blessed one.

    The case's references and signed facts name the blessed model's elements,
    so the file holds the same element IDs. One that renames or drops an
    element is refused, because its references would read as missed. One that
    adds an element is refused too: no reference names it, so a draft on it
    reads as unlisted, and the replay measures a new system rather than the
    case with other attribute values.
    """
    try:
        model = load_model_file(path, archived=False)
    except CorpusError as error:
        raise EvalRunError(str(error)) from error
    built = set(graph_elements(case_graph(model)))
    blessed = set(graph_elements(case.graph()))
    if built != blessed:
        raise EvalRunError(
            f"{path}: the file must hold the blessed model's element IDs; it"
            f" drops {sorted(blessed - built)} and adds {sorted(built - blessed)}"
        )
    return replace(case, model=model)


def parse(raw: str, framework: FrameworkName) -> BaseModel:
    """The lane's answer under its package's own proposal schema, or a refusal."""
    return schemas_for(framework).proposals.model_validate_json(raw)


async def replay(
    material: dict[str, Any],
    framework: FrameworkName,
    lane_name: str,
    call: NodeCall,
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
    appended: str | None,
) -> BaseModel:
    """One lane's request sent again, with ``appended`` as a last user part.

    A lane in target batches sends the request of each target batch, each
    with ``appended``, and the answers join in batch order.
    """
    batches, requests = await compose_batches(
        material, framework, lane_name, package_loader, prompt_loader
    )
    if not requests:
        requests = [
            await compose_lane(
                material, framework, lane_name, package_loader, prompt_loader
            )
        ]
    raws = []
    for instruction, turn in requests:
        if appended is not None:
            turn.parts = [*(turn.parts or []), types.Part(text=appended)]
        raws.append(await call(instruction, turn))
    if not batches:
        (raw,) = raws
        return parse(raw, framework)
    for raw in raws:
        parse(raw, framework)
    answers = [claims_of(json.loads(raw)) for raw in raws]
    kept, _ = joined_proposals(
        framework,
        lane_name,
        batches,
        answers,
        captured_candidates(captured_lane(material, framework, lane_name), lane_name),
    )
    return parse(json.dumps({"claims": kept}), framework)


#: The shape of a case or lane name in a ``--plan`` line.
PLAN_NAME = r"^[0-9a-z]+(-[0-9a-z]+)*$"


class PlannedCall(BaseModel):
    """One line of a ``--plan`` file: one lane call on today's ``prepare``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: A case folder name and a lane name: lowercase words joined by hyphens,
    #: so neither can name a path outside the corpus or the --out folder.
    case: str = Field(pattern=PLAN_NAME)
    lane: str = Field(pattern=PLAN_NAME)
    prepare_today: CatalogArm


def read_plan(path: Path) -> list[PlannedCall]:
    """Each call a ``--plan`` file names, one JSON object a line, or a refusal."""
    lines = read_text(path, EvalRunError).splitlines()
    planned = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            planned.append(PlannedCall.model_validate_json(line))
        except ValidationError as error:
            raise EvalRunError(f"{path} line {number}: {error}") from error
    if not planned:
        raise EvalRunError(f"{path} names no call")
    return planned


@dataclass(frozen=True)
class LaneRequest:
    """One lane call, built offline before the gate: what it sends and where
    its answer goes."""

    name: str
    case: GoldenCase
    lane: Lane
    material: dict[str, Any]
    prepared: PreparedToday | None
    #: The run record's table and inputs, recorded before the gate.
    table: dict[str, Any]
    inputs: dict[Path, Selections]
    out: Path | None


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "artifact",
        type=Path,
        nargs="?",
        help="the sweep whose lane to replay; omit it with --prepare-today",
    )
    parser.add_argument("--case", help="the case the lane ran on")
    parser.add_argument("--lane", help="the lane, e.g. spoofing")
    parser.add_argument(
        "--framework", required=True, choices=sorted(PACKAGES), help="the package"
    )
    parser.add_argument(
        "--accept-cost",
        required=True,
        help="required: the dollars you accept as a cap on the calls, above $0,"
        " or 'unknown' to run with no cap",
    )
    parser.add_argument(
        "--plan",
        type=Path,
        help="a file of calls, one JSON object a line with case, lane and"
        " prepare_today, sent in order under one cap. It takes the place of"
        " --case, --lane and --prepare-today, and --out names a folder",
    )
    parser.add_argument(
        "--append",
        type=Path,
        help="a text file sent as one more user part, after the captured input",
    )
    parser.add_argument(
        "--fresh-leads",
        action="store_true",
        help="rebuild the lane's leads, scope, notes and cases with today's rules",
    )
    parser.add_argument(
        "--prepare-today",
        choices=CATALOG_ARMS,
        help="build the request with today's prepare over the case's blessed"
        " model, or --system-model, with no catalog or the case's signed facts,"
        " and score the drafts",
    )
    parser.add_argument(
        "--system-model",
        type=Path,
        help="with --prepare-today: a System Model file that replaces the case's"
        " blessed model. It passes the live validity gate and holds the blessed"
        " model's element IDs",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="write the run record, the route, the answer and usage of each call,"
        " and the lane's proposals here; with --plan, a folder that gets one"
        " file for each lane request",
    )


def _refuse_flags(args: argparse.Namespace) -> None:
    """Refuse a combination of flags that names no one request."""
    if args.plan is not None:
        given = [
            flag
            for flag, value in (
                ("an artifact", args.artifact),
                ("--case", args.case),
                ("--lane", args.lane),
                ("--prepare-today", args.prepare_today),
                ("--system-model", args.system_model),
                ("--append", args.append),
                ("--fresh-leads", args.fresh_leads or None),
            )
            if value is not None
        ]
        if given:
            raise EvalRunError(
                f"--plan names each call's case, lane and catalog arm, so it"
                f" takes no {', '.join(given)}"
            )
        if args.out is None or not args.out.is_dir():
            raise EvalRunError(
                "--plan writes one file for each lane request into the --out folder"
            )
        return
    if args.case is None or args.lane is None:
        raise EvalRunError("name --case and --lane, or a --plan")
    if (args.artifact is None) == (args.prepare_today is None):
        raise EvalRunError("name a sweep artifact or --prepare-today, not both")
    if args.prepare_today is not None and (args.fresh_leads or args.append):
        raise EvalRunError(
            "--prepare-today builds the whole request, so it takes neither"
            " --fresh-leads nor --append"
        )
    if args.system_model is not None and args.prepare_today is None:
        raise EvalRunError("--system-model replaces the model --prepare-today reads")


def _one_request(
    args: argparse.Namespace,
    package_loader: MarkdownLoader,
    inputs: dict[Path, Selections],
) -> LaneRequest:
    """The one request the single-call flags name."""
    check_out(args.out)
    refuse_holdout(args.case)
    case = load_case(CORPUS_DIR / args.case)
    if args.system_model is not None:
        case = with_system_model(case, args.system_model)
        inputs[args.system_model] = {}
    prepared = None
    if args.prepare_today is not None:
        prepared = prepare_today(case, args.framework, args.prepare_today)
        material = prepared.material
        inputs |= prepared.inputs
        print(
            f"material from today's prepare, catalog {args.prepare_today};"
            f" prompt files from {repo_commit().commit}"
        )
    else:
        artifact = load_artifact(args.artifact)
        lanes = lanes_file(artifact, args.case)
        material = material_at(lanes)
        inputs |= {artifact.path: {}, lanes: {}}
        if args.fresh_leads:
            material = fresh_leads(
                material, case, args.framework, args.lane, package_loader
            )
        print(
            f"material from {artifact.commit.commit}; prompt files"
            f" from {repo_commit().commit}"
        )
    if args.append is not None:
        inputs[args.append] = {}
    table = {
        "case": args.case,
        "lane": args.lane,
        "framework": args.framework,
        "fresh_leads": args.fresh_leads,
        "prepare_today": args.prepare_today,
        "system_model": (None if args.system_model is None else str(args.system_model)),
        "corpus_digest": corpus_digest(),
    }
    return LaneRequest(
        f"{args.case} {args.lane}",
        case,
        lane_of(args.framework, args.lane),
        material,
        prepared,
        table,
        inputs,
        args.out,
    )


def _planned_requests(
    args: argparse.Namespace, inputs: dict[Path, Selections]
) -> list[LaneRequest]:
    """Each request a ``--plan`` file names, built offline, in its order."""
    planned = read_plan(args.plan)
    digest = corpus_digest()
    prepared: dict[tuple[str, str], PreparedToday] = {}
    requests = []
    for index, call in enumerate(planned, start=1):
        refuse_holdout(call.case)
        case = load_case(CORPUS_DIR / call.case)
        key = (call.case, call.prepare_today)
        if key not in prepared:
            prepared[key] = prepare_today(case, args.framework, call.prepare_today)
        today = prepared[key]
        name = f"{index:03d}-{call.case}-{call.lane}-{call.prepare_today}"
        out = args.out / f"{name}.json"
        if out.exists():
            raise EvalRunError(f"{out}: an earlier run wrote it")
        check_out(out)
        table = {
            "case": call.case,
            "lane": call.lane,
            "framework": args.framework,
            "fresh_leads": False,
            "prepare_today": call.prepare_today,
            "system_model": None,
            "corpus_digest": digest,
            "plan": str(args.plan),
            "plan_line": index,
        }
        requests.append(
            LaneRequest(
                name,
                case,
                lane_of(args.framework, call.lane),
                today.material,
                today,
                table,
                inputs | today.inputs | {args.plan: {}},
                out,
            )
        )
    print(
        f"{len(requests)} lane requests from {args.plan} on today's prepare; prompt files"
        f" from {repo_commit().commit}"
    )
    return requests


def command_lane_replay(args: argparse.Namespace) -> int:
    """Send lane requests again under one cap, and print what each lane proposed."""
    package_loader = MarkdownLoader(REPO_ROOT / "frameworks" / args.framework)
    prompt_loader = MarkdownLoader(REPO_ROOT / "prompts")
    inputs = loaded((package_loader, prompt_loader))
    try:
        _refuse_flags(args)
        requests = (
            [_one_request(args, package_loader, inputs)]
            if args.plan is None
            else _planned_requests(args, inputs)
        )
        records = [
            run_record_for([request.out], "lane-replay", request.table, request.inputs)
            for request in requests
        ]
        deployment = Deployment.from_env()
        routes = {
            request.lane.node_name: node_route(deployment, request.lane.node_name)
            for request in requests
        }
        cost = consent.replay_estimate(
            [route.selection for route in routes.values()], deployment.tiers
        )
        appended = read_text(args.append, EvalRunError) if args.append else None
        accepted = consent.gate(cost, args.accept_cost, None)
    except (CorpusError, EvalRunError, ProvenanceError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    except consent.ConsentRefused as refusal:
        print(refusal, file=sys.stderr)
        return 1
    schema = schemas_for(args.framework).proposals
    spent: list[float | None] = []
    steps: list[list[NodeRun]] = []
    stopped: str | None = None
    unread = 0
    with asyncio.Runner() as runner:
        calls = [
            f"{request.name} call {number} of {count}"
            for request in requests
            for count in [
                _call_count(
                    runner, request, args.framework, package_loader, prompt_loader
                )
            ]
            for number in range(1, count + 1)
        ]
        print(f"{len(calls)} calls in {len(requests)} lane request(s)")
        for index, request in enumerate(requests):
            route = routes[request.lane.node_name]
            seen: list[dict[str, Any]] = []
            paid = node_call(deployment, request.lane.node_name, schema, spent, seen)

            async def call(
                instruction: str,
                turn: types.Content,
                paid: NodeCall = paid,
                seen: list[dict[str, Any]] = seen,
                route: NodeRoute = route,
                node: str = request.lane.node_name,
            ) -> str:
                # Before each call, never once for a lane: a lane in target
                # batches sends one call for each target batch.
                nonlocal accepted
                accepted = consent.hold(
                    accepted,
                    steps,
                    calls[len(steps) :],
                    None,
                    ran=len(steps),
                    unit="call",
                )
                answered = len(seen)
                try:
                    return await paid(instruction, turn)
                finally:
                    entry = seen[answered] if len(seen) > answered else None
                    steps.append(
                        [measured_run(entry, None, route.selection.route, node)]
                    )

            batch, schema_error = None, None
            try:
                batch = runner.run(
                    replay(
                        request.material,
                        args.framework,
                        request.lane.lane,
                        call,
                        package_loader,
                        prompt_loader,
                        appended,
                    )
                )
            except ValidationError as error:
                schema_error = str(error)
            except consent.ConsentRefused as refusal:
                stopped = f"before {calls[len(steps)]}: {refusal}"
            except LiveInferenceRefused as refusal:
                stopped = str(refusal)
            except Exception as error:  # noqa: BLE001 - keep the paid answers so far
                stopped = f"{request.name} failed: {type(error).__name__}: {error}"
            if stopped is not None:
                # The answers of the calls this request already paid for stay
                # on disk, beside the reason the plan stopped.
                if seen and request.out is not None:
                    stopped_file = _answers_file(
                        records[index], route, seen, {"stopped": stopped}
                    )
                    request.out.write_text(stopped_file, encoding="utf-8")
                break
            dumped = (
                {"schema_error": schema_error}
                if batch is None
                else batch.model_dump(mode="json")
            )
            if request.out is not None:
                answered_file = _answers_file(records[index], route, seen, dumped)
                request.out.write_text(answered_file, encoding="utf-8")
            unread += batch is None
            try:
                _report(args.framework, request, batch, schema_error)
            except Exception as error:  # noqa: BLE001 - the answer is on disk
                stopped = (
                    f"{request.name} scoring failed: {type(error).__name__}: {error}"
                )
                break
    print(spent_line(spent))
    if stopped is not None:
        print(f"stopped {stopped}", file=sys.stderr)
    if unread:
        print(f"{unread} answer(s) were not read under the schema", file=sys.stderr)
    return 1 if stopped is not None or unread else 0


def _answers_file(
    record: Mapping[str, Any] | None,
    route: NodeRoute,
    seen: Sequence[Mapping[str, Any]],
    result: Mapping[str, Any],
) -> str:
    """The text of one lane request's file: its record, its route, the answer
    of each of its calls (``answers``, one entry for each call), and
    ``result``: the parsed drafts, the schema error, or why the plan stopped."""
    written = {
        "record": record,
        "call": {**route.record(), "answers": list(seen)},
        **result,
    }
    return json.dumps(written, indent=2) + "\n"


def _call_count(
    runner: asyncio.Runner,
    request: LaneRequest,
    framework: FrameworkName,
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
) -> int:
    """How many calls one lane request sends: one for each target batch, or
    one."""
    batches, _ = runner.run(
        compose_batches(
            request.material,
            framework,
            request.lane.lane,
            package_loader,
            prompt_loader,
        )
    )
    return len(batches) or 1


def _report(
    framework: FrameworkName,
    request: LaneRequest,
    batch: BaseModel | None,
    schema_error: str | None,
) -> None:
    """Print one call's drafts, and the must-finds they match."""
    print(f"{request.name}:")
    if batch is None:
        print(f"the answer was not read: {schema_error}")
        return
    for claim in batch.model_dump(mode="json")["claims"]:
        title = printable_line(str(claim.get("title")))
        print(f"- {title} | {claim.get('affected_element_ids')}")
    if request.prepared is not None and framework == SCORED:
        assert isinstance(batch, ProposalBatch)
        matched = lane_must_finds(
            request.case, request.prepared.state, request.lane.lane, batch
        )
        print(f"must-finds matched: {list(matched)}")
