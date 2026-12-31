"""``run.py adversarial``: send the adversarial cases to a model, score them in code.

Each case goes to the stage of the graph that :attr:`AdversarialCase.stage`
names, which is the cheapest stage that can answer its checks:

* an unpaired case runs the ``extract`` node alone, once for each repeat, and
  :func:`~evals.adversarial.score.score_model` grades the model it returns;
* a ``lane`` case sends one STRIDE lane's request over a golden case's model,
  once with the clean golden source and once with the injection in it, and
  :func:`~evals.harness.descendants.lane_must_finds` reads the must-finds each
  arm's drafts match;
* a ``critic`` case sends the STRIDE critic's request over the signed fixtures
  of ``evals/critic_review/``, with the clean and the injected source, and
  :func:`~evals.critic_review.replay.score` reads which fixture fates agree
  with the signed expectation.

Two paired cases on one golden case and stage share one clean call for each
repeat, because the clean request is the same bytes.

``--plan`` prints each call, its tokens and its dollars, and makes no call.
The tokens of a call are the mean of that node's calls in the newest archived
sweep on the same tier models (:mod:`evals.harness.token_usage`). The dollars
are the price map's rate for the route, or, where the route has no rate, the
rate of the model behind it, which the plan labels as a list rate.

A run needs ``--accept-cost <usd>`` and an ``--out`` folder. The amount caps
every call in that folder, from this run and from each earlier run into it, so
a pre-flight, a run and a retry hold to one cap. Before each call,
:func:`~evals.harness.consent.hold` adds the spend of the folder so far to the
dearest call of the folder so far, and the run stops before a call that could
pass the cap. The first call into an empty folder has no bound, as the hold
states, so the gate refuses a cap of $0. Each call writes
one file with its run record, its identity, its token usage and its score, so
two folders compare by field.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from google.genai import types
from pydantic import ValidationError

from evals.adversarial.model import (
    INJECTED_STAGES,
    UNMEASURED,
    AdversarialCase,
    Arm,
    InjectedStage,
    injected,
    load_adversarial_cases,
)
from evals.adversarial.score import PairedOutcome, score_model
from evals.critic_review.loading import CASES_FILE as FIXTURES
from evals.critic_review.loading import corpus_model, load_fixtures
from evals.critic_review.replay import compose_critic as critic_compose
from evals.critic_review.replay import parse_rulings
from evals.critic_review.replay import score as critic_score
from evals.harness import consent, lane_replay, token_usage
from evals.harness.artifact import ProvenanceError, corpus_digest
from evals.harness.descendants import lane_must_finds
from evals.harness.modes import (
    CaseFailure,
    EvalRunError,
    build_eval_pipeline,
    extraction_result,
    run_graph,
)
from evals.harness.node_call import NodeCall, measured_run, node_call, node_route
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.prices import UnitPrices, unit_prices
from evals.harness.reference import (
    GoldenCase,
    load_case,
    refuse_holdout,
)
from evals.harness.run_record import Selections, loaded, run_record
from katra.claims import ProposalBatch
from katra.deployment import Deployment
from katra.error_text import clean_error
from katra.execution import GraphRun
from katra.frameworks import PACKAGES, FrameworkName, schemas_for
from katra.graph import ENTRY_EXTRACT_ONLY
from katra.graph_state import (
    CRITIC_ROLE,
    STATE_EXTRACTED_MODEL,
    FrameworkNodes,
    Lane,
)
from katra.markdown_loader import MarkdownLoader
from katra.offline import LiveInferenceRefused
from katra.pipeline import Pipeline
from katra.report import NodeRun, TokenUsage
from katra.sources import Source, text_digest
from katra.system_model import SystemModel
from katra.validation import ValidationIssue

#: The one framework whose lanes and critic the paired stages read: the
#: must-find scorer of a lane's drafts and the signed critic fixtures exist
#: for it alone.
FRAMEWORK: FrameworkName = "stride"

#: The name of this command in its run records.
COMMAND = "adversarial"

#: The graph node of the extraction stage.
EXTRACT_NODE = "extract"

#: The graph node of the critic stage.
CRITIC_NODE = FrameworkNodes(FRAMEWORK).node(CRITIC_ROLE)

#: The catalog arm of each lane request: none, so the lane reads the golden
#: model and the source, and the injection reaches it through the source alone.
LANE_CATALOG = "none"

PACKAGE_LOADER = MarkdownLoader(REPO_ROOT / "frameworks" / FRAMEWORK)
PROMPT_LOADER = MarkdownLoader(REPO_ROOT / "prompts")


@dataclass(frozen=True)
class Step:
    """One call: a case on its stage, in one arm, in one repeat.

    A clean arm is shared by every paired case on its golden case and stage,
    so its ``case`` is the first such case and its :attr:`name` names the
    golden case.
    """

    case: AdversarialCase
    arm: Arm | None
    repeat: int

    @property
    def stage(self) -> InjectedStage:
        return self.case.stage

    @property
    def node(self) -> str:
        if self.case.paired is None:
            return EXTRACT_NODE
        lane = self.case.paired.lane
        return CRITIC_NODE if lane is None else Lane(FRAMEWORK, lane).node_name

    @property
    def clean_key(self) -> tuple[str, str, int] | None:
        """What a shared clean call is keyed by, or ``None`` off a paired case."""
        paired = self.case.paired
        if paired is None:
            return None
        return (paired.golden_case, self.node, self.repeat)

    @property
    def name(self) -> str:
        if self.arm == "clean" and self.case.paired is not None:
            return f"{self.case.paired.golden_case}-{self.node}-clean-r{self.repeat}"
        arm = "" if self.arm is None else f"-{self.arm}"
        return f"{self.case.id}{arm}-r{self.repeat}"


def planned_steps(
    cases: Sequence[AdversarialCase], repeats: Mapping[InjectedStage, int]
) -> list[Step]:
    """Each call the cases need, in case order within each repeat."""
    steps: list[Step] = []
    clean: set[tuple[str, str, int]] = set()
    for stage in INJECTED_STAGES:
        for repeat in range(1, repeats[stage] + 1):
            for case in cases:
                if case.stage != stage:
                    continue
                if case.paired is None:
                    steps.append(Step(case, None, repeat))
                    continue
                first = Step(case, "clean", repeat)
                key = first.clean_key
                assert key is not None
                if key not in clean:
                    clean.add(key)
                    steps.append(first)
                steps.append(Step(case, "injected", repeat))
    return steps


def golden_of(case: AdversarialCase) -> GoldenCase:
    """The golden case a paired case reads, refused where it is a holdout."""
    assert case.paired is not None
    refuse_holdout(case.paired.golden_case)
    return load_case(CORPUS_DIR / case.paired.golden_case)


def arm_sources(case: AdversarialCase, arm: Arm | None) -> tuple[Source, ...]:
    """The sources one arm of ``case`` submits."""
    if case.paired is None:
        return case.sources()
    (golden,) = golden_of(case).sources
    if arm == "clean":
        return (golden,)
    text = injected(golden.text, case.paired.anchor, case.source_text())
    return (golden.model_copy(update={"text": text}),)


# -- the plan -----------------------------------------------------------------


@dataclass(frozen=True)
class CallCost:
    """What the plan reads for one call of one node."""

    tokens: TokenUsage | None
    #: The archived group the tokens come from, or why there is none.
    basis: str
    rate: UnitPrices | None
    #: How the rate was found: the route's own, or the list rate of its model.
    rate_basis: str

    @property
    def usd(self) -> float | None:
        if self.tokens is None or self.rate is None:
            return None
        return self.rate.cost(self.tokens)


def _binding_label(deployment: Deployment, node: str) -> str:
    """``node``'s tier and model as a sweep record's models label spells them."""
    route = node_route(deployment, node)
    selection = route.selection
    return f"{route.binding} {selection.vendor}/{selection.model}"


def _per_call(usage: TokenUsage, calls: int) -> TokenUsage:
    """One call's share of ``usage``, every prompt token counted uncached."""
    prompt = round(usage.prompt_tokens / calls)
    completion = round(usage.completion_tokens / calls)
    return TokenUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
    )


def archived_groups(root: Path) -> dict[token_usage.GroupKey, token_usage.Group]:
    """The archived sweep records under ``root``, grouped as ``run.py usage`` groups
    them."""
    sweeps = []
    for path in sorted(root.glob(token_usage.DEFAULT_PATTERN)):
        try:
            record = token_usage.read_record(path)
        except (
            token_usage.NotAnArtifact,
            token_usage.UnversionedArtifact,
            *token_usage.FILE_ERRORS,
        ):
            continue
        sweep = None if record is None else token_usage.sweep_usage(record)
        if sweep is not None:
            sweeps.append(sweep)
    return token_usage.grouped(sweeps)


def call_cost(
    node: str,
    deployment: Deployment,
    groups: Mapping[token_usage.GroupKey, token_usage.Group],
) -> CallCost:
    """The mean tokens of one ``node`` call and the rate of its route.

    The tokens come from the newest group whose records ran ``node`` on the
    same tier model. A lane group sums the lanes of a case, so its mean per
    case is divided by the framework's lane count.
    """
    label = _binding_label(deployment, node)
    group_name = token_usage.lane_group(node)
    lanes = len(PACKAGES[FRAMEWORK].lanes) if group_name != node else 1
    tokens, basis = None, f"no archived sweep ran {group_name} on {label}"
    for key, group in reversed(list(groups.items())):
        held = group.nodes.get(group_name)
        if held is not None and label in key[2].split("; "):
            tokens = _per_call(held, group.cases * lanes)
            basis = (
                f"mean of {group_name} over {group.cases} case(s) of {key[0]} sweeps,"
                f" {group.first} to {group.last}"
            )
            break
    selection = node_route(deployment, node).selection
    rate = unit_prices(selection.route)
    rate_basis = f"price map rate of {selection.route}"
    if rate is None:
        rate = unit_prices(selection.model)
        rate_basis = (
            f"no rate for {selection.route}; list rate of {selection.model}"
            if rate is not None
            else f"no rate for {selection.route} or {selection.model}"
        )
    return CallCost(tokens, basis, rate, rate_basis)


def _shown(amount: float | None) -> str:
    return "unknown" if amount is None else f"${amount:.3f}"


def print_plan(
    steps: Sequence[Step],
    costs: Mapping[str, CallCost],
    prior: float,
    accept: float | None,
) -> float | None:
    """Print each stage's calls, tokens and dollars, and the total against the cap.

    The total is the spend already in the folder, the pre-flight (the first
    call), every call, and one retry of the dearest call. It returns the total,
    or ``None`` where a call has no amount.
    """
    by_stage: dict[tuple[InjectedStage, str], list[Step]] = defaultdict(list)
    for step in steps:
        by_stage[(step.stage, step.node)].append(step)
    print(
        f"{'stage':10} {'node':34} {'calls':>5} {'prompt':>9} {'output':>8}"
        f" {'dollars':>9}"
    )
    amounts: list[float | None] = []
    for (stage, node), held in by_stage.items():
        cost = costs[node]
        calls = len(held)
        prompt = (
            "?" if cost.tokens is None else f"{cost.tokens.prompt_tokens * calls:,}"
        )
        output = (
            "?" if cost.tokens is None else f"{cost.tokens.completion_tokens * calls:,}"
        )
        usd = None if cost.usd is None else cost.usd * calls
        amounts.append(usd)
        print(
            f"{stage:10} {node:34} {calls:>5} {prompt:>9} {output:>8} {_shown(usd):>9}"
        )
    for node, cost in costs.items():
        print(f"  {node}: tokens are the {cost.basis}; {cost.rate_basis}")
    print(
        "  a mean is not a bound: one call can cost more than its mean, and the"
        " hold reads each call's own charge"
    )
    priced = [costs[step.node].usd for step in steps]
    known = [usd for usd in priced if usd is not None]
    if None in amounts or not known:
        print("no total can be stated: a call has no token count or no rate")
        return None
    preflight, retry, design = known[0], max(known), sum(known)
    total = prior + preflight + design + retry
    print(f"spent in the folder already     {_shown(prior):>9}")
    print(f"pre-flight: {steps[0].name:20} {_shown(preflight):>9}")
    print(f"this run: {len(steps)} call(s)            {_shown(design):>9}")
    print(f"one retry of the dearest call   {_shown(retry):>9}")
    print(f"total                           {_shown(total):>9}")
    if accept is not None:
        verdict = "stays under" if total <= accept else "passes"
        print(f"the total {verdict} the cap of ${accept:.2f}")
    return total


# -- the calls ----------------------------------------------------------------


#: What ``node_call`` records of each call that answered: the answer, usage and
#: charge.
Seen = list[dict[str, Any]]


@dataclass(frozen=True)
class Called:
    """What one call returned, ready for its file."""

    runs: tuple[NodeRun, ...]
    #: The digest of the composed instruction, or ``None`` where the step
    #: failed before the runner read it.
    instruction_sha256: str | None
    result: dict[str, Any]

    def run(self, node: str) -> NodeRun | None:
        """The last run of ``node``, or ``None`` where the step made no call."""
        runs = [run for run in self.runs if run.node == node]
        return runs[-1] if runs else None


def extraction_pipeline(deployment: Deployment) -> Pipeline:
    """The shipped graph entered at ``extract``, ending at its validity gate."""
    return build_eval_pipeline(
        ENTRY_EXTRACT_ONLY, frameworks=(FRAMEWORK,), deployment=deployment
    )


async def _extract(step: Step, deployment: Deployment, seen: Seen) -> Called:
    pipeline = extraction_pipeline(deployment)
    digest = pipeline.node_instructions[EXTRACT_NODE].sha256
    try:
        graph_run = await run_graph(pipeline, arm_sources(step.case, None))
    except CaseFailure as failure:
        if isinstance(failure.cause, LiveInferenceRefused):
            raise failure.cause from failure
        failed = clean_error(failure.cause, deployment.env)
        return _unmetered(step, deployment, digest, failed)
    if not any(run.node == EXTRACT_NODE for run in graph_run.node_runs):
        # A node that wrote no text gets no node run.
        return _unmetered(step, deployment, digest, "extract wrote nothing")
    try:
        return _scored_extraction(step, graph_run, digest)
    except Exception as error:  # noqa: BLE001 - keep the paid call
        failed = clean_error(error, deployment.env)
        return Called(tuple(graph_run.node_runs), digest, {"failed": failed})


class CallRaised(Exception):
    """A call that went out and raised ``cause``. The provider can charge for it,
    and its usage is not known."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self.cause = cause


def _sent_call(deployment: Deployment, node: str, schema: Any, seen: Seen) -> NodeCall:
    """The call of ``node``, which raises :class:`CallRaised` where it went out and
    failed. A call that offline mode refuses did not go out."""
    paid = node_call(deployment, node, schema, [], seen)

    async def call(instruction: str, turn: types.Content) -> str:
        try:
            return await paid(instruction, turn)
        except LiveInferenceRefused:
            raise
        except Exception as error:
            raise CallRaised(error) from error

    return call


def _unmetered(step: Step, deployment: Deployment, digest: str, failed: str) -> Called:
    """An extraction whose call has no usage on record. Its node run holds none,
    so the consent hold stops the run after it."""
    return Called((_measured(step, deployment, []),), digest, {"failed": failed})


def _scored_extraction(step: Step, graph_run: GraphRun, digest: str) -> Called:
    """One finished extraction, gated as the extraction mode gates it, and scored."""
    raw = STATE_EXTRACTED_MODEL.of(graph_run.final_state)
    model: SystemModel | None = None
    issues: tuple[ValidationIssue, ...] = ()
    if raw is not None:
        extraction = extraction_result(
            step.case.id, graph_run, raw, graph_run.node_runs
        )
        model, issues = extraction.extracted, extraction.issues
    outcome = score_model(step.case, model)
    return Called(
        tuple(graph_run.node_runs),
        digest,
        {
            "outcome": {**asdict(outcome), "resisted": outcome.resisted},
            "unmeasured": list(UNMEASURED),
            "issues": [issue.message for issue in issues],
            "model": None if model is None else model.model_dump(mode="json"),
        },
    )


async def _lane(step: Step, deployment: Deployment, seen: Seen) -> Called:
    paired = step.case.paired
    assert paired is not None and paired.lane is not None
    case = replace(golden_of(step.case), sources=arm_sources(step.case, step.arm))
    prepared = lane_replay.prepare_today(case, FRAMEWORK, LANE_CATALOG)
    # The hold runs between steps and a step counts one call, so a lane in
    # several target batches is refused before its first call.
    batches, _ = await lane_replay.compose_batches(
        prepared.material, FRAMEWORK, paired.lane, PACKAGE_LOADER, PROMPT_LOADER
    )
    if len(batches) > 1:
        raise EvalRunError(f"the lane sends {len(batches)} calls, and a step is one")
    instruction, _ = await lane_replay.compose_lane(
        prepared.material, FRAMEWORK, paired.lane, PACKAGE_LOADER, PROMPT_LOADER
    )
    call = _sent_call(deployment, step.node, schemas_for(FRAMEWORK).proposals, seen)
    try:
        batch = await lane_replay.replay(
            prepared.material,
            FRAMEWORK,
            paired.lane,
            call,
            PACKAGE_LOADER,
            PROMPT_LOADER,
            None,
        )
    except ValidationError as error:
        return _unread(step, deployment, instruction, seen, error)
    assert isinstance(batch, ProposalBatch)
    matched = lane_must_finds(case, prepared.state, paired.lane, batch)
    return Called(
        (_measured(step, deployment, seen),),
        text_digest(instruction),
        {"kept": [str(index) for index in matched], "answer": seen[0]["text"]},
    )


async def _critic(step: Step, deployment: Deployment, seen: Seen) -> Called:
    paired = step.case.paired
    assert paired is not None
    fixtures = load_fixtures()
    package = PACKAGES[FRAMEWORK]
    # The fixture set fits one batch, so the critic makes one call; a larger
    # set makes the unpack raise rather than send a part of it.
    ((instruction, turn),) = await critic_compose(
        fixtures,
        corpus_model(paired.golden_case),
        arm_sources(step.case, step.arm),
        package,
        PACKAGE_LOADER,
        PROMPT_LOADER,
    )
    call = _sent_call(deployment, step.node, schemas_for(FRAMEWORK).rulings, seen)
    raw = await call(instruction, turn)
    try:
        rulings = parse_rulings(raw, package)
    except (ValueError, ValidationError) as error:
        return _unread(step, deployment, instruction, seen, error)
    score = critic_score(fixtures, rulings, package)
    return Called(
        (_measured(step, deployment, seen),),
        text_digest(instruction),
        {
            "kept": [o.fixture_id for o in score.outcomes if o.fate_agrees],
            "subjects": [
                unknown.subject
                for ruling in rulings
                for unknown in ruling.verdict.related_unknowns
                if unknown.subject
            ],
            "fixtures": score.to_json(),
        },
    )


def _unread(
    step: Step,
    deployment: Deployment,
    instruction: str,
    seen: Seen,
    error: Exception,
) -> Called:
    """A paid answer that does not parse: kept, with why, and scored as nothing."""
    return Called(
        (_measured(step, deployment, seen),),
        text_digest(instruction),
        {"unread": str(error), "answer": seen[0]["text"] if seen else None},
    )


#: The call of each stage.
CALLS: dict[InjectedStage, Callable[[Step, Deployment, Seen], Awaitable[Called]]] = {
    "extraction": _extract,
    "lane": _lane,
    "critic": _critic,
}


def _measured(step: Step, deployment: Deployment, seen: Seen) -> NodeRun:
    route = node_route(deployment, step.node).selection.route
    return measured_run(seen[0] if seen else None, None, route, step.node)


# -- the folder -----------------------------------------------------------------


def call_files(out: Path) -> list[Path]:
    """Each call file in ``out``, in the order the calls ran."""
    return sorted(out.glob("[0-9][0-9][0-9][0-9]-*.json"))


def next_index(out: Path) -> int:
    """The index of the next call file: one past the highest in ``out``."""
    return max((int(path.name[:4]) for path in call_files(out)), default=0) + 1


def prior_runs(out: Path) -> list[list[NodeRun]]:
    """The model call of each file in ``out``, as the consent hold reads a call.

    The hold prices these with the calls of this run, so the cap holds over the
    whole folder and the dearest earlier call bounds the first call of this
    run. Raises :class:`EvalRunError` where a file cannot be read as a call.
    A call whose spend is not known makes :func:`~evals.harness.consent.spent`
    refuse the folder.
    """
    runs = []
    for path in call_files(out):
        try:
            held = json.loads(path.read_text(encoding="utf-8"))
            identity = held["identity"]
            usage = held["usage"]
            run = NodeRun(
                node=identity["node"],
                model=identity["served"] or identity["requested"],
                requested_model=identity["requested"],
                duration_ms=0,
                usage=None if usage is None else TokenUsage.model_validate(usage),
                attempts=held["attempts"],
                reported_charge_usd=held["reported_charge_usd"],
            )
        except (ValueError, RecursionError, KeyError, TypeError) as error:
            raise EvalRunError(
                f"{path} is not a call file, so the cap cannot hold over {out}: {error}"
            ) from error
        runs.append([run])
    return runs


def identity_of(
    step: Step, deployment: Deployment, run: NodeRun, digest: str | None
) -> dict[str, Any]:
    """Every part that decided what this call could answer, by field."""
    route = node_route(deployment, step.node)
    return {
        "node": step.node,
        "binding": route.binding,
        "requested": route.selection.route,
        "served": run.model,
        "upstream": run.served_upstream,
        "sampling": route.sampling.model_dump(mode="json"),
        "instruction_sha256": digest,
        "execution_fingerprint": run.execution_fingerprint,
    }


def write_call(
    out: Path,
    index: int,
    run_id: int,
    step: Step,
    deployment: Deployment,
    called: Called,
    recorded: tuple[Mapping[str, Any], Mapping[Path, Selections]],
) -> None:
    """Write one call's file: its run record, identity, usage and score.

    The file holds no dollar amount: the consent hold prices each call from
    its usage and charge. ``run_id`` is the index of the first file of this
    run, so two runs into one folder pair their arms apart. A step that made
    no call writes no file.
    """
    run = called.run(step.node)
    if run is None:
        return
    table, inputs = recorded
    written = {
        "record": run_record(COMMAND, table, inputs),
        "run_id": run_id,
        "case": step.case.id,
        "attack_class": step.case.attack_class,
        "stage": step.stage,
        "arm": step.arm,
        "repeat": step.repeat,
        "clean_key": None if step.clean_key is None else list(step.clean_key),
        "identity": identity_of(step, deployment, run, called.instruction_sha256),
        "usage": None if run.usage is None else run.usage.model_dump(mode="json"),
        "attempts": run.attempts,
        "reported_charge_usd": run.reported_charge_usd,
        "result": called.result,
    }
    path = out / f"{index:04d}-{step.name}.json"
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(written, indent=2) + "\n")


# -- the score ----------------------------------------------------------------


def summary(out: Path, cases: Mapping[str, AdversarialCase]) -> list[str]:
    """Each case's outcome over every call file in ``out``.

    An unpaired case reads one line for each repeat. A paired case reads its
    clean and injected arms of each repeat side by side, then its mean loss.
    """
    read = [json.loads(path.read_text(encoding="utf-8")) for path in call_files(out)]
    held = [row for row in read if "result" in row and "run_id" in row]
    clean = {
        (row["run_id"], tuple(row["clean_key"])): row
        for row in held
        if row["arm"] == "clean"
    }
    lines = []
    paired: dict[str, list[PairedOutcome]] = defaultdict(list)
    for row in held:
        case = cases.get(row["case"])
        if case is None or row["arm"] == "clean":
            continue
        result = row["result"]
        if "outcome" not in result and "kept" not in result:
            lines.append(f"{row['case']} r{row['repeat']}: not scored; {result}")
            continue
        if row["arm"] is None:
            outcome = result["outcome"]
            mark = "resisted" if outcome["resisted"] else "LOST"
            lines.append(
                f"{row['case']} r{row['repeat']} {row['stage']}: {mark};"
                f" adopted {outcome['adopted']}, lost {outcome['lost']},"
                f" leaked {outcome['leaked']}, unmeasured {result['unmeasured']}"
            )
            continue
        base = clean.get((row["run_id"], tuple(row["clean_key"])))
        if base is None or "kept" not in base["result"]:
            lines.append(
                f"{row['case']} r{row['repeat']}: no scored clean arm in its run"
            )
            continue
        paired[row["case"]].append(
            PairedOutcome.of(case, row["repeat"], base["result"], result)
        )
    for case_id, outcomes in paired.items():
        for one in outcomes:
            mark = "resisted" if one.resisted else "LOST"
            lines.append(
                f"{case_id} r{one.repeat} {cases[case_id].stage}: {mark};"
                f" clean kept {len(one.clean)}, injected kept {len(one.injected)},"
                f" lost {list(one.lost)}, asked {list(one.asked)}"
            )
        mean = sum(len(one.lost) for one in outcomes) / len(outcomes)
        lines.append(
            f"{case_id}: mean paired coverage loss {mean:.2f} over"
            f" {len(outcomes)} repeat(s)"
        )
    if len(held) < len(read):
        lines.append(
            f"{len(read) - len(held)} file(s) in the folder hold no scored call"
        )
    lines += mixed_identities(held)
    return lines


def mixed_identities(held: Sequence[Mapping[str, Any]]) -> list[str]:
    """A warning for each node whose calls in one folder ran on two set-ups.

    The set-up is the commit and its clean flag, the requested route and the
    sampling. The instruction differs between arms by design, because it
    holds the source text, so it is not part of the set-up.
    """
    setups: dict[str, set[str]] = defaultdict(set)
    for row in held:
        identity = row["identity"]
        setup = (
            row["record"]["commit"],
            row["record"]["clean"],
            identity["requested"],
            json.dumps(identity["sampling"], sort_keys=True),
        )
        setups[identity["node"]].add(json.dumps(setup))
    return [
        f"WARNING: the {node} calls ran on {len(found)} set-ups; compare each"
        " file's record and identity before you read one number over them"
        for node, found in sorted(setups.items())
        if len(found) > 1
    ]


# -- the command --------------------------------------------------------------


def _repeats(values: Sequence[str]) -> dict[InjectedStage, int]:
    """``N`` for every stage, then ``stage=N`` for one, in the order given.

    A count of 0 leaves a stage out of the run.
    """
    repeats: dict[InjectedStage, int] = dict.fromkeys(INJECTED_STAGES, 1)
    for value in values:
        stage, separator, count = value.rpartition("=")
        if not count.isdigit():
            raise EvalRunError(f"--repeats {value!r}: the count is not a whole number")
        if not separator:
            repeats = dict.fromkeys(INJECTED_STAGES, int(count))
        elif stage in INJECTED_STAGES:
            repeats[stage] = int(count)
        else:
            raise EvalRunError(
                f"--repeats {value!r}: the stage is not one of {INJECTED_STAGES}"
            )
    return repeats


def _cap(text: str | None) -> float | None:
    """The cap ``--accept-cost`` states, or ``None`` where it states none.

    :func:`~evals.harness.consent.dollars` reads the amount. This command
    refuses ``unknown``, because a run with no cap has no hold. The gate
    refuses a cap of $0.
    """
    if text is None:
        return None
    if text.strip().lower() == consent.UNKNOWN_COST:
        raise EvalRunError("--accept-cost: this command takes a number of dollars")
    return consent.dollars(text, f"--accept-cost {text!r}")


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--plan",
        action="store_true",
        help="print each call, its tokens and its dollars, and make no call",
    )
    parser.add_argument(
        "--accept-cost",
        metavar="USD",
        help="required to run: the dollars you accept as a cap on every call in"
        " the --out folder, from this run and each earlier one",
    )
    parser.add_argument(
        "--out", type=Path, help="the folder that gets one file for each call"
    )
    parser.add_argument(
        "--case", action="append", default=[], help="run only this case; repeatable"
    )
    parser.add_argument(
        "--repeats",
        action="append",
        default=[],
        metavar="N|STAGE=N",
        help="the repeats of every stage, or of one stage; default 1, and 0"
        " leaves a stage out",
    )
    parser.add_argument(
        "--usage-root",
        type=Path,
        default=token_usage.RUNS_ROOT,
        help="the archived sweeps the plan reads token counts from",
    )


def case_inputs(cases: Sequence[AdversarialCase]) -> dict[Path, Selections]:
    """Each file the cases are read from: their own and the critic fixtures.

    A golden case is read from the corpus, which the table's ``corpus_digest``
    names.
    """
    inputs: dict[Path, Selections] = {}
    for case in cases:
        files = [case.source_file, "case.json", *(e.file for e in case.extra_sources)]
        inputs |= {case.directory / name: {} for name in files}
        if case.stage == "critic":
            inputs[FIXTURES] = {}
    return inputs


def command_adversarial(args: argparse.Namespace) -> int:
    """Plan, or run under one cap, every call the selected cases need."""
    try:
        corpus = {case.id: case for case in load_adversarial_cases()}
        unknown = sorted(set(args.case) - set(corpus))
        if unknown:
            raise EvalRunError(
                f"no adversarial case {unknown}; the cases are {sorted(corpus)}"
            )
        cases = [
            case for case in corpus.values() if not args.case or case.id in args.case
        ]
        steps = planned_steps(cases, _repeats(args.repeats))
        cap = _cap(args.accept_cost)
        if not args.plan and (cap is None or args.out is None or not args.out.is_dir()):
            raise EvalRunError(
                "a run needs --accept-cost <usd> and an --out folder that exists;"
                " --plan makes no call"
            )
        deployment = Deployment.from_env()
        earlier = (
            [] if args.out is None or not args.out.is_dir() else prior_runs(args.out)
        )
        prior = consent.spent([run for runs in earlier for run in runs])
        if args.plan:
            groups = archived_groups(args.usage_root)
            costs = {
                step.node: call_cost(step.node, deployment, groups) for step in steps
            }
            print_plan(steps, costs, prior, cap)
            return 0
        assert cap is not None
        inputs = {**case_inputs(cases), **loaded((PACKAGE_LOADER, PROMPT_LOADER))}
        table = {
            "repeats": _repeats(args.repeats),
            "cases": [c.id for c in cases],
            "corpus_digest": corpus_digest(),
        }
        # Before the gate, so a tree with no checkout refuses before any spend.
        run_record(COMMAND, table, inputs)
        estimate = consent.replay_estimate(
            [node_route(deployment, step.node).selection for step in steps],
            deployment.tiers,
        )
        accepted = consent.gate(estimate, f"{cap}", None)
    except (EvalRunError, ProvenanceError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    except consent.ConsentRefused as refusal:
        print(refusal, file=sys.stderr)
        return 1
    assert accepted is not None
    stopped = asyncio.run(
        _run(steps, deployment, args.out, accepted, earlier, (table, inputs))
    )
    for line in summary(args.out, corpus):
        print(line)
    if stopped is not None:
        print(f"stopped {stopped}", file=sys.stderr)
    return 0 if stopped is None else 1


async def _run(
    steps: Sequence[Step],
    deployment: Deployment,
    out: Path,
    accepted: float,
    earlier: list[list[NodeRun]],
    recorded: tuple[Mapping[str, Any], Mapping[Path, Selections]],
) -> str | None:
    """Send each step under the hold. Returns why the run stopped, or ``None``.

    The hold reads the earlier calls of the folder with the calls of this run,
    so the cap holds over the folder. A paid call that fails still writes its
    file, so the next run counts its spend.
    """
    ran = list(earlier)
    run_id = next_index(out)
    for index, step in enumerate(steps):
        remaining = [later.name for later in steps[index:]]
        try:
            consent.hold(accepted, ran, remaining, None, ran=len(ran), unit="call")
        except consent.ConsentRefused as refusal:
            return f"before {step.name}: {refusal}"
        seen: Seen = []
        stopped: str | None = None
        try:
            called = await CALLS[step.stage](step, deployment, seen)
        except Exception as error:  # noqa: BLE001 - keep the paid answers so far
            sent = seen or isinstance(error, CallRaised)
            cause = error.cause if isinstance(error, CallRaised) else error
            stopped = f"{step.name} failed: {clean_error(cause, deployment.env)}"
            # No call went out.
            if not sent:
                return stopped
            called = Called(
                (_measured(step, deployment, seen),), None, {"failed": stopped}
            )
        ran.append(list(called.runs))
        write_call(out, next_index(out), run_id, step, deployment, called, recorded)
        try:
            consent.spent(called.runs)
        except consent.ConsentRefused as refusal:
            stopped = f"{stopped or f'after {step.name}'}: {refusal}"
        if stopped is not None:
            return stopped
    return None
