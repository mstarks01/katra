"""The amount after ``--accept-cost`` limits the spend of each program that takes it.

:func:`accepting_modules` finds each such program in the source, so a new one
fails here until :data:`PROGRAMS` holds a row for it. That one check reads
source text. Every other test here runs the program itself, through its own
argument parser, with a stub in place of each model call.
"""

from __future__ import annotations

import ast
import json
import logging
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import quote

import pytest

from evals.adversarial import runner
from evals.critic_review import __main__ as critic_review
from evals.harness import (
    critic_replay,
    follow_up_policies,
    judge_replay,
    lane_replay,
    modes,
    question_prior,
    recritic_replay,
    run,
)
from katra import critic_round, frameworks
from katra.frameworks import PACKAGES
from katra.report import NodeRun, TokenUsage
from tests.source_tree import PYTHON, SHORTEST_REASON, module_name, parse, source_files
from tests.test_error_text import ERRORS, deployment_values, leaks, private_env
from tests.test_evals_judge_replay import _scripted as scripted_judge
from tests.test_evals_judge_replay import sweep  # noqa: F401  (fixture)
from tests.test_evals_lane_replay import finished, recorded  # noqa: F401  (fixture)
from tests.test_evals_run_grounds import case  # noqa: F401  (fixture)
from tests.test_target_batches import _stride_sized

pytestmark = pytest.mark.lint

CASE = "01-payments-checkout"

#: What each stubbed call reports. It costs more than :data:`CAP` on each route
#: that a program here calls, so no second call stays inside the cap.
USAGE = TokenUsage(prompt_tokens=2_000_000, total_tokens=2_000_000)
CAP = "1.00"
AMPLE = "1000"
NO_CLAIM = json.dumps({"claims": []})


@dataclass
class Setting:
    """What a program runs in: the test's fixtures, and each call it sent."""

    fixtures: pytest.FixtureRequest
    patch: pytest.MonkeyPatch
    folder: Path
    sent: list[str] = field(default_factory=list)
    #: The answer of each call in turn, where a test sets one: a text, or an
    #: error to raise. A later call answers with no claim.
    answers: list[str | Exception] = field(default_factory=list)

    def stub_node_call(self, module: ModuleType) -> None:
        """Answer each call of a replay with no claim, and report :data:`USAGE`."""

        def stub(_deployment, graph_node, _schema, spent, seen):
            async def call(_instruction, _turn) -> str:
                self.sent.append(graph_node)
                text = self.answers.pop(0) if self.answers else NO_CLAIM
                if isinstance(text, Exception):
                    raise text
                spent.append(None)
                seen.append(answered(text))
                return text

            return call

        self.patch.setattr(module, "node_call", stub)

    def raising(self, *_: Any) -> Callable[..., Any]:
        """A call that raises the next of ``answers``."""

        async def call(_instruction: str, _turn: Any) -> str:
            self.sent.append("raised")
            error = self.answers.pop(0)
            assert isinstance(error, Exception)
            raise error

        return call

    def critic_batches_of(self, size: int) -> None:
        """Cut the drafts of each critic into batches of ``size``, one call each."""
        stride = replace(PACKAGES["stride"], critic_batch_size=size)
        self.patch.setattr(critic_round, "PACKAGES", {**PACKAGES, "stride": stride})

    def archived_sweep(self) -> list[str]:
        """The arguments that name one archived case of a scripted sweep."""
        out, _ = self.fixtures.getfixturevalue("recorded")
        golden = self.fixtures.getfixturevalue("case")
        artifact = str(finished(out, golden.id).path)
        return [artifact, "--case", golden.id, "--framework", "stride"]


def answered(text: str) -> dict[str, Any]:
    """One entry of ``seen``, as ``node_call`` records a call."""
    return {
        "text": text,
        "responses": [],
        "usage": USAGE.model_dump(),
        "attempts": 1,
        "reasks": 0,
        "reported_charge_usd": None,
    }


def _sweep(setting: Setting, amount: str, *more: str) -> int:
    async def extraction(golden, _pipeline) -> modes.ExtractionResult:
        setting.sent.append(golden.id)
        if setting.answers:
            cause = setting.answers.pop(0)
            assert isinstance(cause, Exception)
            state = {"written": "before the fault"}
            raise modes.CaseFailure(cause, (), state=state, each_call_reported=False)
        called = NodeRun(
            node="extract",
            model="anthropic/claude-sonnet-5",
            requested_model="anthropic/claude-sonnet-5",
            duration_ms=0,
            usage=USAGE,
        )
        return modes.ExtractionResult(
            case_id=golden.id, extracted=golden.model, issues=(), node_runs=(called,)
        )

    setting.patch.setattr(modes, "run_extraction", extraction)
    cases = ["--case", CASE, "--case", "02-iot-fleet-telemetry"]
    return run.main(
        ["run", "--mode", "extraction", *cases, *more, f"--accept-cost={amount}"],
    )


def _lane_replay(setting: Setting, amount: str) -> int:
    setting.stub_node_call(lane_replay)
    plan = setting.folder / "plan.jsonl"
    lines = [
        json.dumps({"case": CASE, "lane": lane, "prepare_today": "none"})
        for lane in ("spoofing", "tampering")
    ]
    plan.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = setting.folder / "out"
    out.mkdir()
    named = ["--framework", "stride", "--plan", str(plan), "--out", str(out)]
    return run.main(["lane-replay", *named, f"--accept-cost={amount}"])


def _critic_replay(setting: Setting, amount: str, *more: str) -> int:
    archived = setting.archived_sweep()
    setting.stub_node_call(critic_replay)
    setting.critic_batches_of(2)
    return run.main(["critic-replay", *archived, *more, f"--accept-cost={amount}"])


def _recritic_replay(setting: Setting, amount: str, *more: str) -> int:
    archived = setting.archived_sweep()
    setting.stub_node_call(recritic_replay)
    setting.critic_batches_of(2)
    fault = ["--draft", "S-01", "--fault", "refused-text"]
    named = [*archived, *fault, *more]
    return run.main(["recritic-replay", *named, f"--accept-cost={amount}"])


def _judge_replay(setting: Setting, amount: str) -> int:
    judged = setting.fixtures.getfixturevalue("sweep")
    stub = scripted_judge(USAGE.model_dump(), sent=setting.sent)
    if setting.answers:
        stub = setting.raising
    setting.patch.setattr(judge_replay, "selection_call", stub)
    out = str(setting.folder / "judged.json")
    named = [str(judged), "--out", out, "--judge", "anthropic/claude-opus-5"]
    return run.main(["judge-replay", *named, f"--accept-cost={amount}"])


def _adversarial(setting: Setting, amount: str) -> int:
    setting.stub_node_call(runner)
    named = ["--case", "09-false-assurance-mtls", "--out", str(setting.folder)]
    return run.main(["adversarial", *named, f"--accept-cost={amount}"])


def _critic_review(setting: Setting, amount: str, *more: str) -> int:
    setting.stub_node_call(critic_review)
    setting.critic_batches_of(4)
    return critic_review.main([*more, f"--accept-cost={amount}"])


#: Each module that declares ``--accept-cost``, with a run of its program on an
#: input that needs more than one paid step, except in :data:`ONE_STEP`.
PROGRAMS: Mapping[str, Callable[..., int]] = {
    "evals.adversarial.runner": _adversarial,
    "evals.critic_review.__main__": _critic_review,
    "evals.harness.critic_replay": _critic_replay,
    "evals.harness.judge_replay": _judge_replay,
    "evals.harness.lane_replay": _lane_replay,
    "evals.harness.recritic_replay": _recritic_replay,
    "evals.harness.run": _sweep,
}

#: Each program with no hold between its paid steps, with the reason.
ONE_STEP: Mapping[str, str] = {
    "evals.harness.recritic_replay": (
        "it puts the fault on one draft, so one batch holds each problem and the"
        " command sends one call. The hold gives a first call no bound"
    ),
}


def accepting_modules() -> set[str]:
    """Each module that the project runs whose source holds the option's name."""
    return {
        module_name(path)
        for path in source_files(*PYTHON)
        if any(
            isinstance(node, ast.Constant) and node.value == "--accept-cost"
            for node in ast.walk(parse(path))
        )
    }


@pytest.fixture
def setting(request, monkeypatch, tmp_path) -> Setting:
    return Setting(request, monkeypatch, tmp_path)


def test_each_program_that_takes_the_option_has_a_row():
    """This check reads source text, because no run can list the programs."""
    assert accepting_modules() == set(PROGRAMS)


def test_each_exemption_names_a_program_and_says_why():
    assert set(ONE_STEP) <= set(PROGRAMS)
    assert all(len(reason) >= SHORTEST_REASON for reason in ONE_STEP.values())


@pytest.mark.parametrize("amount", ["0", "-1", "inf", "banana"])
@pytest.mark.parametrize("name", sorted(PROGRAMS))
def test_an_amount_the_gate_refuses_sends_no_call(name, amount, setting, capsys):
    """The gate reads the amount, so it refuses each value that is no cap."""
    assert PROGRAMS[name](setting, amount) == 1
    assert setting.sent == []
    refusal = capsys.readouterr().err
    assert any(
        words in refusal
        for words in ("nothing was spent", "neither a number", "not an amount of money")
    )


@pytest.mark.parametrize("name", sorted(set(PROGRAMS) - set(ONE_STEP)))
def test_the_amount_stops_the_program_between_two_paid_steps(name, setting, capsys):
    """The first step passes the cap, so the hold refuses the second. A script
    reads the stop from the exit code."""
    assert PROGRAMS[name](setting, CAP) == 1

    assert len(setting.sent) == 1
    printed = capsys.readouterr()
    assert f"pass ${CAP} accepted" in printed.out + printed.err


@pytest.mark.parametrize("name", sorted(PROGRAMS))
def test_an_ample_amount_runs_each_paid_step(name, setting):
    """The positive check for the stop, and the proof of each exemption: the
    input needs more than one step, or the program sends one call."""
    PROGRAMS[name](setting, AMPLE)

    assert (len(setting.sent) == 1) == (name in ONE_STEP)
    assert setting.sent


@pytest.mark.parametrize("start", [_critic_replay, _critic_review])
def test_a_stopped_critic_run_writes_the_paid_answer_and_no_score(start, setting):
    """The file holds each paid answer and the reason, and nothing that a reader
    could take for the rulings of every draft."""
    out = setting.folder / "critic.json"

    assert start(setting, CAP, "--out", str(out)) == 1

    written = json.loads(out.read_text(encoding="utf-8"))
    assert written.keys() == {"record", "call", "stopped"}
    assert [each["usage"] for each in written["call"]["answers"]] == [
        USAGE.model_dump()
    ]
    assert "before call 2 of 3" in written["stopped"]


@pytest.mark.parametrize(
    ("second", "paid", "reason"),
    [
        (RuntimeError("down"), 1, "call 2 of 3 failed: RuntimeError: down"),
        ("no JSON", 2, "after call 2 of 3: JSONDecodeError"),
    ],
    ids=["a failed call", "an answer that does not parse"],
)
@pytest.mark.parametrize("start", [_critic_replay, _critic_review])
def test_a_critic_run_whose_second_call_fails_keeps_the_paid_answers(
    start, second, paid, reason, setting, capsys
):
    setting.answers = [NO_CLAIM, second]
    out = setting.folder / "critic.json"

    assert start(setting, AMPLE, "--out", str(out)) == 1

    written = json.loads(out.read_text(encoding="utf-8"))
    assert len(written["call"]["answers"]) == paid
    assert reason in written["stopped"]
    assert "spent:" in capsys.readouterr().out


def test_a_re_ask_whose_call_fails_writes_what_it_knows(setting, capsys):
    setting.answers = [RuntimeError("down")]
    out = setting.folder / "re-ask.json"

    assert _recritic_replay(setting, AMPLE, "--out", str(out)) == 1

    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["stopped"] == "call 1 of 1 failed: RuntimeError: down"
    assert written["call"]["route"]
    assert written["call"]["answers"] == []
    assert written["record"]["table"]["fault"] == "refused-text"
    assert "spent:" in capsys.readouterr().out


@pytest.mark.parametrize("reader", [question_prior, follow_up_policies])
def test_a_reader_of_rulings_refuses_a_stopped_replay_in_one_line(
    reader, setting, capsys
):
    """A stopped critic replay ruled on a part of the drafts, so no reader of
    its rulings counts it."""
    replays = setting.folder / "replays"
    replays.mkdir()
    out, _ = setting.fixtures.getfixturevalue("recorded")
    golden = setting.fixtures.getfixturevalue("case")
    ruled = replays / f"{golden.id}.rulings.json"
    assert _critic_replay(setting, CAP, "--out", str(ruled)) == 1
    argv = {
        question_prior: [
            *["question-prior", str(out), "--framework", "stride"],
            *["--replay", str(replays), "--out", str(setting.folder / "prior.json")],
        ],
        follow_up_policies: [
            *["follow-up-policies", "--root", str(out.parent)],
            *["--samples", str(replays), str(replays)],
        ],
    }[reader]
    capsys.readouterr()

    assert run.main(argv) == 1

    (line,) = capsys.readouterr().err.splitlines()
    assert str(ruled) in line
    assert "stopped" in line


def test_a_critic_review_writes_its_route_and_the_answer_of_each_call(setting):
    out = setting.folder / "critic.json"

    _critic_review(setting, AMPLE, "--out", str(out))

    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["call"]["route"]
    assert len(written["call"]["answers"]) == len(setting.sent) == 3
    assert "outcomes" in written


def test_a_critic_replay_writes_the_answer_of_each_call(setting):
    out, raw = setting.folder / "critic.json", setting.folder / "raw.json"

    _critic_replay(setting, AMPLE, "--out", str(out), "--raw", str(raw))

    written = json.loads(out.read_text(encoding="utf-8"))
    kept = json.loads(raw.read_text(encoding="utf-8"))
    assert len(setting.sent) == 3
    assert len(written["call"]["answers"]) == len(kept["answers"]) == 3
    assert kept["stopped"] is None


def test_an_adversarial_lane_of_several_calls_is_refused_before_the_first(
    setting, monkeypatch, capsys
):
    """A step of the adversarial run counts one call, so it sends one."""
    monkeypatch.setattr(
        frameworks, "PACKAGES", {**PACKAGES, "stride": _stride_sized(1)}
    )

    assert _adversarial(setting, AMPLE) == 1

    assert setting.sent == []
    assert "a step is one" in capsys.readouterr().err


#: The option that makes a program write its file, where its run above has none.
WRITES_WITH: Mapping[Callable[..., int], tuple[str, ...]] = {
    _sweep: ("--out",),
    _critic_replay: ("--out", "--raw"),
    _critic_review: ("--out",),
    _recritic_replay: ("--out",),
}


@pytest.mark.parametrize("vendor", sorted(ERRORS))
@pytest.mark.parametrize("name", sorted(PROGRAMS))
def test_no_file_or_line_of_a_failed_run_holds_a_private_value(
    name, vendor, setting, monkeypatch, capsys
):
    """The first paid call raises the error of each vendor in turn, with the
    values of the deployment in it. The reason of the stop still tells the fault."""
    env = private_env()
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    said = ERRORS[vendor]
    keys = " ".join(quote(value, safe="") for value in deployment_values(env))
    setting.answers = [RuntimeError(f"{said.text} {keys}")]
    start = PROGRAMS[name]
    files = [
        part
        for option in WRITES_WITH.get(start, ())
        for part in (option, str(setting.folder / f"failed{option}.json"))
    ]

    assert start(setting, AMPLE, *files) == 1

    printed = capsys.readouterr()
    written = {
        path.relative_to(setting.folder).as_posix(): path.read_text(encoding="utf-8")
        for path in setting.folder.rglob("*.json")
    }
    assert setting.sent
    for where, text in {**written, "terminal": printed.out + printed.err}.items():
        assert leaks(text, env) == [], where
    # An adversarial step whose first call raises writes no file.
    told = [printed.err] if start is _adversarial else list(written.values())
    assert any(said.kept[-1] in text for text in told)


def test_the_file_of_a_failed_extraction_call_holds_no_private_value(
    setting, monkeypatch
):
    """The adversarial run writes the cause of a graph that failed."""
    env = private_env()
    for var, value in env.items():
        monkeypatch.setenv(var, value)

    async def failing(*_: Any) -> None:
        cause = RuntimeError(ERRORS["vertex"].text)
        raise modes.CaseFailure(cause, (), each_call_reported=False)

    monkeypatch.setattr(runner, "run_graph", failing)
    named = ["--case", "08-benign-control", "--out", str(setting.folder)]

    assert run.main(["adversarial", *named, f"--accept-cost={AMPLE}"]) == 1

    (written,) = [path.read_text("utf-8") for path in setting.folder.glob("*.json")]
    assert "404 NOT_FOUND" in written
    assert leaks(written, env) == []


@pytest.mark.parametrize("name", sorted(PROGRAMS))
def test_each_program_logs_through_the_clean_lines(name, setting, monkeypatch):
    """The agent library logs a failed call with its traceback, and a person saves
    the terminal of a sweep in a file."""
    env = private_env()
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    configured: list[logging.Handler] = []
    monkeypatch.setattr(
        logging, "basicConfig", lambda handlers: configured.extend(handlers)
    )

    PROGRAMS[name](setting, "0")

    (handler,) = configured
    for said in ERRORS.values():
        try:
            raise RuntimeError(said.text)
        except RuntimeError:
            record = logging.LogRecord(
                "adk", logging.ERROR, "", 1, "failed", (), sys.exc_info()
            )
        line = handler.format(record)
        assert "Traceback" in line and said.kept[-1] in line
        assert leaks(line, env) == []
