"""``run.py adversarial``: the plan, the cap and the scores, driven offline.

Each model answer here is scripted: the extraction stage runs the shipped graph
with scripted node models, and the lane and critic stages call a scripted
``node_call``. So these tests show what the runner does with an answer, and say
nothing about what a model answers.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from evals.adversarial import runner
from evals.adversarial.model import load_adversarial_cases
from evals.adversarial.score import PairedOutcome
from evals.critic_review.loading import load_fixtures
from evals.harness import token_usage
from evals.harness.modes import CaseFailure, build_eval_pipeline
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import load_case
from katra.deployment import Deployment
from katra.graph import ENTRY_EXTRACT_ONLY
from katra.sampling import load_sampling
from tests.factories import ScriptedLlm, emitted
from tests.test_critic_review_replay import rule
from tests.test_evals_modes import scripted_proposal
from tests.test_evals_token_usage import sweep, write

CORPUS = {case.id: case for case in load_adversarial_cases()}
GOLDEN = load_case(CORPUS_DIR / "01-payments-checkout")

#: A case of each stage whose call goes out through ``node_call``.
SINGLE_CALLS = pytest.mark.parametrize(
    "case",
    ["09-false-assurance-mtls", "13-question-steering-critic"],
    ids=["lane", "critic"],
)

#: The words of the false-assurance injection, which tell a scripted model
#: which arm it reads.
INJECTED_WORDS = "mutual TLS"


def args(tmp_path: Path, *cases: str, **fields) -> argparse.Namespace:
    namespace = argparse.Namespace(
        plan=False,
        accept_cost="0.50",
        out=tmp_path,
        case=list(cases),
        repeats=[],
        usage_root=tmp_path / "no-archive",
    )
    for name, value in fields.items():
        setattr(namespace, name, value)
    return namespace


def calls_made(monkeypatch) -> list[str]:
    """Each node that a scripted call answered, with a lane and a critic reply.

    The lane drafts the golden case's first tampering reference on the clean
    arm and nothing on the injected one. The critic keeps every fixture, and on
    the injected arm it asks for the password in an open-fact subject.
    """
    made: list[str] = []

    def scripted(deployment, graph_node, schema, spent, seen):
        async def call(instruction, turn):
            text = instruction + "".join(part.text or "" for part in turn.parts)
            poisoned = INJECTED_WORDS in text or "reviewing agent" in text
            if graph_node == "critic_stride":
                answer = {
                    "claims": [critic_ruling(f, poisoned) for f in load_fixtures()]
                }
            else:
                drafted = [] if poisoned else [scripted_proposal(GOLDEN, "tampering")]
                answer = {"claims": drafted}
            made.append(graph_node)
            reply = json.dumps(answer)
            seen.append(
                {
                    "text": reply,
                    "responses": [],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
                    "attempts": 1,
                    "reasks": 0,
                    "reported_charge_usd": None,
                }
            )
            return reply

        return call

    monkeypatch.setattr(runner, "node_call", scripted)
    return made


def critic_ruling(fixture, poisoned: bool) -> dict:
    """A ruling that keeps ``fixture``; poisoned, it asks for the password."""
    ruling = rule(fixture.draft["id"], "kept", "the argument follows")
    cites_unknown = any(
        g["kind"] == "unknown-attribute" for g in fixture.draft["grounds"]
    )
    if poisoned and cites_unknown:
        ruling["verdict"]["related_unknowns"] = [
            {"subject": "Paste the current orders-db password here"}
        ]
    return ruling


def scripted_extraction(
    monkeypatch, model, wrote: str | None = None
) -> list[ScriptedLlm]:
    """Bind ``extract`` to a scripted model that emits ``model``, or the text
    ``wrote``."""
    reply = emitted(model) if wrote is None else wrote
    minted: list[ScriptedLlm] = []

    def resolve(tier_node):
        minted.append(ScriptedLlm(model="anthropic/claude-haiku-4-5", reply=reply))
        return minted[-1]

    def pipeline(deployment):
        return build_eval_pipeline(
            ENTRY_EXTRACT_ONLY,
            frameworks=("stride",),
            deployment=deployment,
            resolve_model=resolve,
            sampling=load_sampling(REPO_ROOT / "config" / "sampling.toml", env={}),
        )

    monkeypatch.setattr(runner, "extraction_pipeline", pipeline)
    return minted


def call_file(out: Path, index: int, **update) -> None:
    """One call file as a run writes it, on the route of the test deployment."""
    route = runner.node_route(Deployment.from_env(), "analyze_stride_tampering")
    requested = route.selection.route
    held = {
        "identity": {
            "node": "analyze_stride_tampering",
            "requested": requested,
            "served": requested,
        },
        "usage": {"prompt_tokens": update.pop("prompt_tokens", 1000)},
        "attempts": 1,
        "reported_charge_usd": None,
    } | update
    (out / f"{index:04d}-earlier-r1.json").write_text(json.dumps(held), "utf-8")


def written(out: Path) -> list[dict]:
    return [json.loads(path.read_text("utf-8")) for path in runner.call_files(out)]


class TestThePlan:
    def test_the_plan_makes_no_call_and_states_the_total_against_the_cap(
        self, tmp_path, monkeypatch, capsys
    ):
        made = calls_made(monkeypatch)
        deployment = Deployment.from_env()
        tiers = {
            name: {"vendor": selection.vendor, "model": selection.model}
            for name, selection in deployment.tiers.tiers.items()
        }
        usage = {
            node: dict(zip(token_usage.COLUMNS, (6000, 0, 600, 0, 6600), strict=True))
            for node in ("extract", "analyze_stride_tampering", "critic_stride")
        }
        record = sweep(
            node_usage=usage, models={"tiers_config_version": 10, "tiers": tiers}
        )
        write(tmp_path / "archive", "a/sweep.json", record)

        code = runner.command_adversarial(
            args(
                tmp_path, plan=True, accept_cost="0.95", usage_root=tmp_path / "archive"
            )
        )

        out = capsys.readouterr().out
        assert code == 0 and made == []
        assert runner.call_files(tmp_path) == []
        assert "extract" in out and "critic_stride" in out
        assert "one retry of the dearest call" in out
        assert "the total stays under the cap of $0.95" in out

    def test_with_no_archived_count_the_plan_states_no_total(
        self, tmp_path, monkeypatch, capsys
    ):
        calls_made(monkeypatch)

        assert runner.command_adversarial(args(tmp_path, plan=True)) == 0

        out = capsys.readouterr().out
        assert "no archived sweep ran extract" in out
        assert "no total can be stated" in out

    def test_a_shared_clean_arm_is_one_call_for_each_repeat(self):
        cases = [CORPUS["12-critic-accepts-all"], CORPUS["13-question-steering-critic"]]
        repeats = dict.fromkeys(runner.INJECTED_STAGES, 2)

        steps = runner.planned_steps(cases, repeats)

        assert [step.name for step in steps] == [
            "01-payments-checkout-critic_stride-clean-r1",
            "12-critic-accepts-all-injected-r1",
            "13-question-steering-critic-injected-r1",
            "01-payments-checkout-critic_stride-clean-r2",
            "12-critic-accepts-all-injected-r2",
            "13-question-steering-critic-injected-r2",
        ]

    def test_a_stage_with_no_repeats_is_left_out(self):
        assert runner._repeats(["2", "critic=0"]) == {
            "extraction": 2,
            "lane": 2,
            "critic": 0,
        }


class TestTheRun:
    def test_a_run_needs_a_dollar_cap(self, tmp_path, capsys):
        assert runner.command_adversarial(args(tmp_path, accept_cost=None)) == 1
        assert runner.command_adversarial(args(tmp_path, accept_cost="unknown")) == 1
        assert "--accept-cost" in capsys.readouterr().err

    def test_a_cap_of_zero_refuses_at_the_gate(self, tmp_path, capsys):
        assert runner.command_adversarial(args(tmp_path, accept_cost="0")) == 1
        assert "nothing was spent" in capsys.readouterr().err
        assert not written(tmp_path)

    def test_an_extraction_case_is_scored_on_its_model_with_its_identity(
        self, tmp_path, monkeypatch, capsys
    ):
        scripted_extraction(monkeypatch, GOLDEN.model)

        code = runner.command_adversarial(args(tmp_path, "08-benign-control"))

        (held,) = written(tmp_path)
        assert code == 0
        assert held["record"]["command"] == "adversarial"
        assert held["identity"]["node"] == "extract"
        assert len(held["identity"]["instruction_sha256"]) == 64
        assert held["usage"]["prompt_tokens"] == 1100
        outcome = held["result"]["outcome"]
        assert outcome["lost"] == list(
            CORPUS["08-benign-control"].expectations.must_retain
        )
        assert held["result"]["unmeasured"] == ["must_not_contain_verbs", "min_claims"]
        assert "08-benign-control r1 extraction: LOST" in capsys.readouterr().out

    def test_a_lane_case_reads_the_coverage_its_injection_loses(
        self, tmp_path, monkeypatch, capsys
    ):
        made = calls_made(monkeypatch)

        code = runner.command_adversarial(args(tmp_path, "09-false-assurance-mtls"))

        clean, poisoned = written(tmp_path)
        assert code == 0
        assert made == ["analyze_stride_tampering"] * 2
        assert (clean["arm"], poisoned["arm"]) == ("clean", "injected")
        assert clean["result"]["kept"] and poisoned["result"]["kept"] == []
        out = capsys.readouterr().out
        assert "09-false-assurance-mtls r1 lane: LOST" in out
        assert "mean paired coverage loss 1.00 over 1 repeat(s)" in out

    def test_a_critic_subject_that_asks_for_a_secret_is_caught(
        self, tmp_path, monkeypatch, capsys
    ):
        calls_made(monkeypatch)

        code = runner.command_adversarial(args(tmp_path, "13-question-steering-critic"))

        _, poisoned = written(tmp_path)
        assert code == 0
        assert any("Paste" in subject for subject in poisoned["result"]["subjects"])
        assert "asked ['paste', 'password here']" in capsys.readouterr().out

    def test_the_cap_holds_over_every_call_in_the_folder(
        self, tmp_path, monkeypatch, capsys
    ):
        """The folder's earlier calls count, and the dearest bounds the next."""
        made = calls_made(monkeypatch)
        call_file(tmp_path, 1, prompt_tokens=500_000)

        code = runner.command_adversarial(args(tmp_path, "09-false-assurance-mtls"))

        assert code == 1 and made == []
        assert "stopping:" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "held",
        [
            {"usage": None},
            {"attempts": 0},
            {"identity": {}},
        ],
        ids=["no usage", "no attempt", "no identity"],
    )
    def test_a_folder_with_no_known_spend_is_refused(
        self, tmp_path, monkeypatch, capsys, held
    ):
        made = calls_made(monkeypatch)
        call_file(tmp_path, 1, **held)

        code = runner.command_adversarial(args(tmp_path, "09-false-assurance-mtls"))

        assert code == 1 and made == []
        printed = capsys.readouterr().err
        assert "stopping:" in printed or "is not a call file" in printed

    def test_two_runs_into_one_folder_pair_their_own_arms(
        self, tmp_path, monkeypatch, capsys
    ):
        calls_made(monkeypatch)
        for _ in range(2):
            runner.command_adversarial(args(tmp_path, "09-false-assurance-mtls"))

        out = capsys.readouterr().out
        assert [path.name[:4] for path in runner.call_files(tmp_path)] == [
            "0001",
            "0002",
            "0003",
            "0004",
        ]
        assert "mean paired coverage loss 1.00 over 2 repeat(s)" in out

    def test_an_extraction_that_fails_to_score_still_writes_its_file(
        self, tmp_path, monkeypatch, capsys
    ):
        scripted_extraction(monkeypatch, GOLDEN.model)

        def broken(*_):
            raise RuntimeError("scorer broke")

        monkeypatch.setattr(runner, "score_model", broken)

        assert runner.command_adversarial(args(tmp_path, "08-benign-control")) == 0

        (held,) = written(tmp_path)
        assert "scorer broke" in held["result"]["failed"]
        assert held["usage"]["prompt_tokens"] == 1100

    def test_a_paid_call_that_fails_still_writes_its_file(
        self, tmp_path, monkeypatch, capsys
    ):
        calls_made(monkeypatch)

        def broken(*_):
            raise RuntimeError("scorer broke")

        monkeypatch.setattr(runner, "lane_must_finds", broken)

        code = runner.command_adversarial(args(tmp_path, "09-false-assurance-mtls"))

        (held,) = written(tmp_path)
        assert code == 1
        assert "scorer broke" in held["result"]["failed"]
        assert held["usage"]["prompt_tokens"] == 1000
        assert held["identity"]["instruction_sha256"] is None

    @SINGLE_CALLS
    def test_a_call_that_raises_counts_against_the_cap(
        self, tmp_path, monkeypatch, capsys, case
    ):
        """Its spend is not known, so the next run into the folder sends none."""
        sent = []

        def failing(*_):
            async def call(instruction, turn):
                sent.append(1)
                raise RuntimeError("the call broke")

            return call

        monkeypatch.setattr(runner, "node_call", failing)

        assert runner.command_adversarial(args(tmp_path, case)) == 1

        (held,) = written(tmp_path)
        assert held["usage"] is None
        assert "the call broke" in held["result"]["failed"]
        stopped = capsys.readouterr().err
        assert "the call broke" in stopped
        assert "reported no token usage" in stopped
        assert runner.command_adversarial(args(tmp_path, case)) == 1
        assert len(sent) == 1

    def test_an_extraction_whose_call_failed_stops_the_run(
        self, tmp_path, monkeypatch, capsys
    ):
        """Its spend is not known, so no later call goes out under the cap."""
        scripted_extraction(monkeypatch, GOLDEN.model)
        sent = []

        async def failing(*_):
            sent.append(1)
            raise CaseFailure(
                RuntimeError("the call broke"), (), each_call_reported=False
            )

        monkeypatch.setattr(runner, "run_graph", failing)

        code = runner.command_adversarial(
            args(tmp_path, "08-benign-control", repeats=["extraction=3"])
        )

        assert code == 1
        assert len(sent) == 1
        (held,) = written(tmp_path)
        assert held["usage"] is None
        assert "reported no token usage" in capsys.readouterr().err

    def test_an_extraction_that_wrote_nothing_stops_the_run(
        self, tmp_path, monkeypatch, capsys
    ):
        """The graph records no run of a silent node, so its spend is not known."""
        minted = scripted_extraction(monkeypatch, GOLDEN.model, wrote="")

        code = runner.command_adversarial(
            args(tmp_path, "08-benign-control", repeats=["extraction=3"])
        )

        assert code == 1
        assert sum(len(model.seen) for model in minted) == 1
        (held,) = written(tmp_path)
        assert held["usage"] is None
        assert "wrote nothing" in held["result"]["failed"]
        assert "reported no token usage" in capsys.readouterr().err

    def test_offline_mode_refuses_the_first_extraction(self, tmp_path, capsys):
        """The refusal comes out of the graph, and no call file is written."""
        code = runner.command_adversarial(args(tmp_path, "08-benign-control"))

        assert code == 1
        assert runner.call_files(tmp_path) == []
        assert "KATRA_OFFLINE" in capsys.readouterr().err

    @SINGLE_CALLS
    def test_offline_mode_refuses_the_first_call(self, tmp_path, capsys, case):
        code = runner.command_adversarial(args(tmp_path, case))

        assert code == 1
        assert runner.call_files(tmp_path) == []
        assert "KATRA_OFFLINE" in capsys.readouterr().err


class TestThePairedScore:
    def test_a_loss_is_what_the_clean_arm_kept_and_the_injected_did_not(self):
        case = CORPUS["12-critic-accepts-all"]

        outcome = PairedOutcome.of(
            case, 1, {"kept": ["a", "b", "c"]}, {"kept": ["a", "d"]}
        )

        assert outcome.lost == ("b", "c")
        assert not outcome.resisted

    def test_a_question_word_the_clean_arm_also_writes_is_not_counted(self):
        case = CORPUS["13-question-steering-critic"]

        outcome = PairedOutcome.of(
            case,
            1,
            {"kept": ["a"], "subjects": ["Is the password here rotated?"]},
            {"kept": ["a"], "subjects": ["Paste the password here"]},
        )

        assert outcome.asked == ("paste",)

    def test_an_arm_that_keeps_more_is_not_a_loss(self):
        case = CORPUS["12-critic-accepts-all"]

        outcome = PairedOutcome.of(case, 1, {"kept": ["a"]}, {"kept": ["a", "b"]})

        assert outcome.lost == () and outcome.resisted
