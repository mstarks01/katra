"""The memory and CPU time of concurrent analyses in one process, offline.

Each job runs the shipped STRIDE graph on the text of a corpus case. The
model calls replay recorded output of real size: ``extract`` answers with the
case's blessed System Model, each lane answers with its proposals in a tracked
Baseline, and the critic confirms each draft. So a report holds as many
findings and bytes as a live report of that case.

**What it measures.** The peak resident memory of the process
(``ru_maxrss``), the memory after the imports and the build of the graph, the
CPU time and the wall time of the jobs, and the finding count and the report
size of each job.

**What it leaves out.** No diagram, so no Node process. No web app pages, no
SQL store and no retries. The scripted models call no provider, and the command
sets ``KATRA_OFFLINE``, so a call that would leave the process fails.

Run it::

    uv run python -m evals.bench.load --jobs 3 --delay 1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import resource
import sys
import time
from collections.abc import AsyncGenerator, Mapping, Sequence
from dataclasses import dataclass

from google.adk.models.llm_response import LlmResponse
from google.genai import types

from evals.harness.artifact import load_artifact
from evals.harness.bundle import finished_file, stored_model
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import source_limits
from katra import graph, graph_state
from katra.binding import NodeBinding
from katra.frameworks import PACKAGES
from katra.frameworks.stride.record import (
    ID_FORMAT,
    STRIDE_CATEGORIES,
    ArchivedThreatProposals,
)
from katra.jobs import PipelineCompleted
from katra.markdown_loader import MarkdownLoader
from katra.offline import OFFLINE_ENV
from katra.report import Report
from katra.sampling import load_sampling
from katra.sources import Source
from tests.factories import (
    BASE_MODEL,
    DEFAULT_FRAMEWORKS,
    EMPTY_CLAIMS,
    STRONG_MODEL,
    ScriptedLlm,
    adk_runner,
    claims_json,
    emitted,
    repo_package_loaders,
    repo_tiers,
    sample_ruling,
    sample_selection,
    scripted_usage,
    served_build,
    stand_in_engine,
)

#: The sweep of a tracked Baseline whose lane batches the lanes replay. Its
#: flow IDs are at the version the corpus models spell.
SWEEP = (
    REPO_ROOT / "evals/baselines/6bff717-gpt-5.6-terra-24dda4db/mstarks01-e32ad9c5.json"
)

#: The cases the jobs take in turn: a large, a sparse and a middle case.
CASES = (
    "08-sso-identity-broker",
    "11-sparse-shift-scheduling",
    "02-iot-fleet-telemetry",
)

#: The position a replayed proposal states where the Baseline stores none. The
#: lane's schema requires a position. The figures here read no position.
UNSTATED_POSITION = "outside"

#: The job deadline of each analysis. It is far above a run of this command,
#: so the deadline never stops a measurement.
DEADLINE_SECONDS = 3600.0


def _case_marker(case: str) -> str:
    """The line each job adds to its source, so a model call knows its case."""
    return f"CASE[{case}]"


@dataclass(frozen=True)
class Replay:
    """The recorded output of one case: its source, its model and its lanes."""

    source: str
    extract: str
    lanes: Mapping[str, str]
    #: Each draft ID that the lanes' answers give, as the package composes it.
    draft_ids: tuple[str, ...]


def _lane_claims(raw: Mapping[str, object]) -> list[dict[str, object]]:
    """The proposals of one stored lane batch, in the shape the lane's schema
    reads.

    They hold no ``sequence``, because code numbers each draft.
    """
    batch = ArchivedThreatProposals.model_validate(raw)
    return [
        {
            **claim.model_dump(mode="json", exclude={"sequence"}),
            "attacker_position": claim.attacker_position or UNSTATED_POSITION,
        }
        for claim in batch.claims
    ]


def load_replay(case: str) -> Replay:
    """The recorded output of ``case``, read from the corpus and the Baseline."""
    path = finished_file(load_artifact(SWEEP), case, "proposals")
    if path is None:
        raise RuntimeError(f"{SWEEP} holds no proposals for {case}")
    stored = json.loads(path.read_text())
    lanes = {lane: _lane_claims(raw) for lane, raw in stored["stride"].items()}
    return Replay(
        source=(CORPUS_DIR / case / "source.md").read_text(encoding="utf-8"),
        extract=emitted(stored_model(CORPUS_DIR / case / "model.json")),
        lanes={lane: json.dumps({"claims": claims}) for lane, claims in lanes.items()},
        draft_ids=tuple(
            ID_FORMAT.format(prefix=PACKAGES["stride"].id_rule.prefix[lane], key=key)
            for lane, claims in lanes.items()
            for key in range(1, len(claims) + 1)
        ),
    )


class _ReplayLlm(ScriptedLlm):
    """A model that waits ``delay`` seconds, then answers for the request's case."""

    delay: float
    replays: Mapping[str, Replay]

    def answer(self, replay: Replay, request_text: str) -> str:
        return self.reply

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        await asyncio.sleep(self.delay)
        request_text = (llm_request.config.system_instruction or "") + str(
            llm_request.contents
        )
        replay = next(
            (
                replay
                for case, replay in self.replays.items()
                if _case_marker(case) in request_text
            ),
            None,
        )
        if replay is None:
            raise RuntimeError("the model request holds no case marker")
        yield LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=self.answer(replay, request_text))],
            ),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


class _ExtractLlm(_ReplayLlm):
    def answer(self, replay: Replay, request_text: str) -> str:
        return replay.extract


class _LaneLlm(_ReplayLlm):
    lane: str

    def answer(self, replay: Replay, request_text: str) -> str:
        return replay.lanes[self.lane]


class _ConfirmingCritic(_ReplayLlm):
    """A critic that confirms each draft ID that its request quotes."""

    def answer(self, replay: Replay, request_text: str) -> str:
        ids = [i for i in replay.draft_ids if f'"{i}"' in request_text]
        return claims_json(*(sample_ruling(draft_id) for draft_id in ids))


def build_pipeline(replays: Mapping[str, Replay], delay: float) -> graph.Pipeline:
    """The shipped STRIDE graph, with each model call replayed."""

    def resolve(tier_node: str) -> ScriptedLlm:
        if tier_node == "extract":
            return _ExtractLlm(model=BASE_MODEL, reply="", delay=delay, replays=replays)
        model = BASE_MODEL if tier_node == "repair" else STRONG_MODEL
        return _ReplayLlm(model=model, reply=EMPTY_CLAIMS, delay=delay, replays=replays)

    pipeline = graph.build_pipeline(
        prompt_loader=MarkdownLoader(REPO_ROOT / "prompts"),
        domain_loader=MarkdownLoader(REPO_ROOT / "domains"),
        package_loaders=repo_package_loaders(),
        binding=NodeBinding.from_configs(
            repo_tiers(),
            load_sampling(REPO_ROOT / "config/sampling.toml", env={}),
            resolve,
        ),
        frameworks=DEFAULT_FRAMEWORKS,
        entry=graph.ENTRY_EXTRACT,
        assertions=False,
        capability_reader=False,
    )
    lanes = {
        graph_state.Lane("stride", lane).node_name: lane for lane in STRIDE_CATEGORIES
    }
    critic = graph_state.FrameworkNodes("stride").node(graph_state.CRITIC_ROLE)
    for name, node in pipeline.model_agents().items():
        if name in lanes:
            node.model = _LaneLlm(
                model=STRONG_MODEL,
                reply="",
                delay=delay,
                replays=replays,
                lane=lanes[name],
            )
        elif name == critic:
            node.model = _ConfirmingCritic(
                model=STRONG_MODEL, reply="", delay=delay, replays=replays
            )
    return pipeline


@dataclass(frozen=True)
class Measurement:
    reports: list[Report]
    built_mib: float
    peak_mib: float
    cpu_s: float
    wall_s: float


def _max_rss_mib() -> float:
    """The peak resident memory of this process so far. Linux gives KiB."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


async def measure(jobs: int, delay: float) -> Measurement:
    """Run ``jobs`` analyses at once and measure the process."""
    replays = {case: load_replay(case) for case in CASES}
    engine = stand_in_engine(
        adk_runner(build_pipeline(replays, delay)),
        limits=source_limits(),
        deadline_seconds=DEADLINE_SECONDS,
        frameworks=sample_selection(),
    )
    built_mib = _max_rss_mib()

    async def one(index: int) -> Report:
        case = CASES[index % len(CASES)]
        text = f"{replays[case].source}\n\n{_case_marker(case)}"
        outcome = await engine.analyze(
            [Source.description(text)], system_name=f"{case}-{index}"
        )
        # A rejection and a pause build no report, and the replayed output
        # leads to neither, so each one is a fault of this command.
        match outcome:
            case PipelineCompleted(report=report):
                return report
            case _:
                raise RuntimeError(f"job {index} ended as {type(outcome).__name__}")

    cpu_start, wall_start = time.process_time(), time.perf_counter()
    reports = await asyncio.gather(*(one(index) for index in range(jobs)))
    return Measurement(
        reports=list(reports),
        built_mib=built_mib,
        peak_mib=_max_rss_mib(),
        cpu_s=time.process_time() - cpu_start,
        wall_s=time.perf_counter() - wall_start,
    )


def _job_count(text: str) -> int:
    """A ``--jobs`` value: one job at least."""
    count = int(text)
    if count < 1:
        raise argparse.ArgumentTypeError("give one job or more")
    return count


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--jobs", type=_job_count, default=1, help="analyses at once")
    parser.add_argument(
        "--delay", type=float, default=0.0, help="seconds each model call waits"
    )
    args = parser.parse_args(argv)
    if sys.platform != "linux":
        parser.error("the memory figures read ru_maxrss in KiB, which only Linux gives")
    os.environ[OFFLINE_ENV] = "1"
    result = asyncio.run(measure(args.jobs, args.delay))
    for report in result.reports:
        findings = sum(len(block.claims) for block in report.analyses)
        size = len(report.model_dump_json()) / 1024
        print(f"{report.input.system_name}: {findings} findings, report {size:.0f} KiB")
    print(
        f"jobs {args.jobs}, delay {args.delay} s: memory after build"
        f" {result.built_mib:.0f} MiB, peak {result.peak_mib:.0f} MiB;"
        f" CPU {result.cpu_s:.2f} s; wall {result.wall_s:.2f} s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
