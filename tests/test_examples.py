"""Layer 2 of the examples' honesty mechanism: their logic actually runs.

The docs lint next door proves the prose shows *these* files. It cannot prove
the files are correct — a snippet that imports cleanly and mishandles a
rejection passes byte-equality perfectly happily — a quick start that tests
``isinstance(outcome, PipelineCompleted)`` and silently does nothing otherwise
is exactly the shape this catches.

So each example exposes ``async def main(engine)`` rather than building its own
engine, and this drives that seam with stub runners across all three outcomes.
No credentials, no models, no cost — which is what lets it run on every pull
request instead of weekly.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import re
import subprocess
import sys
from functools import partial, wraps

import pytest

from evals.harness.paths import REPO_ROOT
from katra import PipelineRejected, SourceLimits, graph
from katra.validation import ValidationIssue
from tests.factories import (
    NO_MODEL_NODES,
    StubPipelineRunner,
    sample_selection,
    stand_in_engine,
)

EXAMPLES = REPO_ROOT / "examples"

# Every example that embeds the engine, by module name. sync_docs.py is tooling,
# and walkthrough_offline.py drives the graph itself, so neither carries the
# main(engine) contract.
EXAMPLE_NAMES = ("embed", "embed_sync")


def load(name: str):
    """Import an example by path — examples/ is not an importable package."""
    spec = importlib.util.spec_from_file_location(name, EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RejectingRunner:
    """A runner whose input never survives the validity gate."""

    prompt_bounds = NO_MODEL_NODES

    async def run(self, job, on_node):
        await on_node("extract")
        return PipelineRejected(
            issues=[
                ValidationIssue(
                    code="too-many-elements",
                    message="181 elements exceeds the 150 cap",
                )
            ]
        )


class ExplodingRunner:
    """A runner that fails internally, the way an exhausted retry would."""

    prompt_bounds = NO_MODEL_NODES

    async def run(self, job, on_node):
        raise RuntimeError("the model gave up")


@pytest.fixture(params=EXAMPLE_NAMES)
def example(request):
    return load(request.param)


def test_every_example_exposes_the_injected_engine_contract(example):
    """``main(engine)`` is what makes the example testable without credentials."""
    assert asyncio.iscoroutinefunction(example.main)


# The shipped bounds; the examples are about the call shape, not the caps.
EXAMPLE_LIMITS = SourceLimits(max_total_bytes=100 * 1024, max_sources=10)

# Ample: no test here is exercising the deadline, and a tight one would make
# an unrelated slow run flake. The bound itself is covered in test_engine.py.
TEST_DEADLINE = 30.0


def test_the_example_reports_a_completed_run(example, capsys):
    engine = stand_in_engine(
        StubPipelineRunner(),
        limits=EXAMPLE_LIMITS,
        deadline_seconds=TEST_DEADLINE,
        frameworks=sample_selection(),
    )
    asyncio.run(example.main(engine))
    assert capsys.readouterr().out, "a completed run must print something"


def test_the_example_handles_a_rejection_without_raising(example, capsys):
    """The bug this whole mechanism exists to catch: silence on rejection."""
    engine = stand_in_engine(
        RejectingRunner(),
        limits=EXAMPLE_LIMITS,
        deadline_seconds=TEST_DEADLINE,
        frameworks=sample_selection(),
    )
    asyncio.run(example.main(engine))

    captured = capsys.readouterr()
    reported = captured.out + captured.err
    assert "too-many-elements" in reported, (
        "a rejection must be surfaced, not silently swallowed — the caller can "
        "act on it"
    )


def test_the_example_lets_an_internal_failure_propagate(example):
    """Fail closed: nothing partial is invented on the way out."""
    engine = stand_in_engine(
        ExplodingRunner(),
        limits=EXAMPLE_LIMITS,
        deadline_seconds=TEST_DEADLINE,
        frameworks=sample_selection(),
    )
    with pytest.raises(RuntimeError):
        asyncio.run(example.main(engine))


def test_the_sample_description_is_in_the_band_the_docs_promise():
    """``examples/orders.md`` is sized for the 8-20 element range.

    Element count needs a model, so it cannot be asserted here — the weekly live
    lane does that. What is decidable offline is the word budget the sample was
    written to, which is what keeps it from drifting into either a one-liner or
    a wall of text.
    """
    words = len((EXAMPLES / "orders.md").read_text(encoding="utf-8").split())
    assert 150 <= words <= 300, f"sample is {words} words, outside the 150-300 band"


def test_no_example_teaches_a_stub_runner():
    """#26 kept ``StubPipelineRunner`` an internal testing seam.

    It is fine here in ``tests/``. An ``examples/`` file injecting one would
    document a credential-free way to run the service through the side door,
    which is the ruling #26 made and #30 declined to reopen.
    """
    for name in EXAMPLE_NAMES:
        source = (EXAMPLES / f"{name}.py").read_text(encoding="utf-8")
        assert "StubPipelineRunner" not in source, name


WALKTHROUGH = "walkthrough_offline"

#: Runs the walkthrough as its command does, in a process that refuses each
#: connection and each name lookup.
_WITH_NO_NETWORK = """
import runpy, sys

REFUSED = {
    "connect", "getaddrinfo", "gethostbyaddr", "gethostbyname", "sendmsg", "sendto"
}

def refuse(event, args):
    if event.startswith("socket.") and event.split(".")[1] in REFUSED:
        raise RuntimeError(f"the walkthrough used the network: {event} {args}")

sys.addaudithook(refuse)
runpy.run_path(sys.argv[1], run_name="__main__")
"""


def test_the_offline_walkthrough_repairs_the_fault_and_reports_the_corrected_flow():
    """It runs with no credential, no network and an empty environment. The
    gate refuses the planted fault, one repair follows, and the corrected flow
    is the one in the report."""
    run = subprocess.run(
        [sys.executable, "-c", _WITH_NO_NETWORK, EXAMPLES / f"{WALKTHROUGH}.py"],
        env={"KATRA_OFFLINE": "1", "PYTHONPATH": str(REPO_ROOT / "src")},
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    trace, report = run.stdout.split("Report: ")
    assert trace.startswith(
        "The model answers are scripted. They say nothing about a live model.\n"
    )
    assert re.findall(r"^(\S+)(?: \(6 lanes\))?: ", trace, re.MULTILINE) == [
        "extract",
        "validate",
        "repair",
        "revalidate",
        "prepare",
        "analyze_stride_*",
        "join_stride",
        "merge_stride",
        "critic_stride",
        "router_stride",
        "assemble",
    ]
    assert "    flow destination 'process:login-service' does not reference" in trace
    assert report.splitlines() == [
        "the sign-in flow goes to process:web-shop",
        "S-01 [confirmed] A stolen password opens a customer account",
    ]


def test_each_stage_of_the_walkthrough_names_its_owner(monkeypatch, capsys):
    """The trace pairs each node with the function that the node called, and
    each model node with the prompt that its instruction holds. A critic that
    drops a ruling is asked again, and the trace shows both extra stages."""
    walkthrough = load(WALKTHROUGH)
    stride, ruling = walkthrough.STRIDE, {"claims": [walkthrough.RULING]}
    monkeypatch.setitem(walkthrough.ANSWERS, stride.node("critic"), {"claims": []})
    monkeypatch.setitem(walkthrough.ANSWERS, stride.node("recritic"), ruling)
    functions = {
        stage: owner for stage, owner in walkthrough.OWNERS.items() if callable(owner)
    }
    called = {}

    def recorded(owner, *args, **kwargs):
        context = inspect.signature(owner).bind(*args, **kwargs).arguments["ctx"]
        called[context.node.name] = owner
        return owner(*args, **kwargs)

    for owner in set(functions.values()):
        monkeypatch.setattr(
            graph, owner.__name__, wraps(owner)(partial(recorded, owner))
        )
    asyncio.run(walkthrough.main())

    assert called == functions
    trace = capsys.readouterr().out
    assert "\nrecritic_stride: " in trace
    assert "\nrereview_stride: " in trace

    agents = walkthrough.scripted_pipeline().model_agents()
    for stage, prompt in walkthrough.OWNERS.items():
        if str(prompt).startswith("prompts/"):
            node = walkthrough.SPOOFING if stage == walkthrough.LANES else stage
            opening = (REPO_ROOT / prompt).read_text(encoding="utf-8").splitlines()[0]
            assert opening in agents[node].instruction.splitlines(), stage


def test_the_walkthrough_runs_where_a_reader_corrects_the_planted_fault(
    monkeypatch, capsys
):
    """The gate passes the first answer, so the trace shows no repair."""
    walkthrough = load(WALKTHROUGH)
    corrected = walkthrough.sign_in_flow("process:web-shop")
    monkeypatch.setitem(walkthrough.EXTRACTED, "data_flows", [corrected])
    asyncio.run(walkthrough.main())
    trace = capsys.readouterr().out
    assert "\nprepare: " in trace
    assert "\nrepair: " not in trace


def test_each_function_of_the_reading_map_resolves():
    """``examples/README.md`` maps each stage to the code that owns it."""
    text = (EXAMPLES / "README.md").read_text(encoding="utf-8")
    section = text.split("## The offline walkthrough")[1].split("\n## ")[0]
    named = re.findall(r"`(katra\.\w+)\.(\w+)`", section)
    assert len(named) >= 10
    for module, name in named:
        assert hasattr(importlib.import_module(module), name), f"{module}.{name}"
    for prompt in re.findall(r"`(prompts/[\w-]+\.md)`", section):
        assert (REPO_ROOT / prompt).is_file(), prompt
