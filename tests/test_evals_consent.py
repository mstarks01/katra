"""The estimate gate: what it offers, and what it accepts as consent.

There is no ceiling here, so nothing tests one. What is tested is #334's
actual mechanism: every estimate carries one of five labels, an amount exists
exactly when one can be stated, acceptance is typing the amount back, and a
run that outspends what was accepted re-prompts a person or stops a script.

The one thing a test must never do is let a rote answer through, so the
refusals are asserted one by one: an enter, a ``y``, a nearly-right number.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from evals.harness import consent, instruction, modes, prices, run
from evals.harness.artifact import ARTIFACT_VERSION, RepoCommit, load_artifact
from evals.harness.consent import UNKNOWN_COST, ConsentRefused, Estimate, gate, hold
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.prices import UnitPrices
from evals.harness.provenance import RunProvenance
from katra.budgets import measured_tokens
from katra.identity import IDENTITY_VERSION, build_identity
from katra.model_tiers import TierSelection, charges_env_var_for
from katra.report import (
    NodeRun,
    TokenUsage,
)
from katra.sampling import TierSampling
from katra.vendors import VERTEX_LOCATION_VAR, ChargeMode, vendor_for
from tests.factories import SAMPLE_INSTRUCTIONS, sample_fingerprint

ARTIFACT_COMMIT = RepoCommit(commit="c" * 40, clean=True)

IDENTITY = {
    "repo_commit": "c" * 40,
    "corpus_digest": "d" * 64,
    "models": {"base": "openai/gpt-base", "strong": "openai/gpt-5.6"},
    "sampling": {"strong": {"temperature": 0.2}},
    "frameworks": ["stride"],
}
ROUTES = {"base": "openai/gpt-base", "strong": "openai/gpt-5.6"}


@pytest.fixture
def priced(monkeypatch):
    """A price map the tests own; ``mystery/model`` is the one it misses."""
    rates = {
        "openai/gpt-base": UnitPrices("openai/gpt-base", 1e-6, 4e-6, 1e-7),
        "openai/gpt-5.6": UnitPrices("openai/gpt-5.6", 2e-6, 8e-6, 2e-7),
    }
    monkeypatch.setattr(prices, "unit_prices", rates.get)
    monkeypatch.setattr(consent, "unit_prices", rates.get)
    return rates


#: One node per tier, so a test can weight the tiers against each other. The
#: estimate reprices these counts, so what they are matters and the recorded
#: cost beside them does not.
TIER_NODES = {"extract": "base", "critic": "strong"}


def artifact_document(usage, seed=1, cases=("01-a-case",), mode="end-to-end"):
    """One admissible artifact whose nodes carry the tiers ``ROUTES`` names.

    ``usage`` is ``{node: (prompt, cached, completion)}``. The borrowed
    estimate prices exactly these counts, so they are the whole point of the
    fixture. The recorded actual is not read for a guess.
    """
    tiers = {tier: TierSampling(temperature=0.2, seed=7) for tier in ROUTES}
    node_runs = {
        node: [
            {
                "node": node,
                "tier": tier,
                "requested_model": ROUTES[tier],
                "served_model": ROUTES[tier],
                "instruction_sha256": SAMPLE_INSTRUCTIONS,
                "generation_fingerprint": sample_fingerprint(ROUTES[tier], tiers[tier]),
            }
        ]
        for node, tier in TIER_NODES.items()
        if node in usage
    }
    provenance = RunProvenance.model_validate(
        {
            "identity_version": IDENTITY_VERSION,
            "build": dict(build_identity()),
            "sampling_config_version": 1,
            "tiers_config_version": 1,
            "sampling": tiers,
            "node_runs": node_runs,
        }
    )
    return {
        "artifact_version": ARTIFACT_VERSION,
        "mode": mode,
        "cases": list(cases),
        "mode_output": [{"case": case} for case in cases],
        "trusted": False,
        "structural_failures": [],
        "repo_commit": {"commit": "c" * 40, "clean": True},
        "corpus_digest": "d" * 64,
        "frameworks": ["stride"],
        "certification": {"verdict": "uncertified", "seed": seed},
        "node_usage": {
            node: {
                "prompt_tokens": prompt,
                "cached_prompt_tokens": cached,
                "completion_tokens": completion,
            }
            for node, (prompt, cached, completion) in usage.items()
        },
        "provenance": provenance.to_json(),
    }


#: Even weight across the two tiers, which most tests do not care about.
EVEN_USAGE = {"extract": (1000, 200, 300), "critic": (1000, 200, 300)}


def merged(
    root,
    name,
    identity,
    actual,
    sweeps=1,
    usage=None,
    recorded_prices=(),
    cases=("01-a-case",),
    mode="end-to-end",
    location=None,
):
    """A merged Baseline on disk: the manifest, and one artifact per sweep.

    The artifacts are what a borrowed estimate reads; the manifest's recorded
    actual answers only an exact-identity match. ``sweeps`` repeats the pair,
    which is what a Baseline gaining runs looks like. ``recorded_prices`` is
    what this Baseline was priced at when it ran, which the drift disclosure
    compares against the map of today. ``mode`` is the mode of each sweep.
    """
    directory = root / "evals" / "baselines" / name
    directory.mkdir(parents=True)
    entries = []
    for index in range(sweeps):
        filename = f"ada-{index:04d}.json"
        (directory / filename).write_text(
            json.dumps(
                artifact_document(
                    usage or EVEN_USAGE, seed=index, cases=cases, mode=mode
                )
            ),
            encoding="utf-8",
        )
        entries.append(
            {
                "artifact": filename,
                "submitted_by": "ada",
                "cost": {
                    "actual_usd": actual,
                    "unit_prices": [prices.to_json() for prices in recorded_prices],
                    "unpriced": [],
                    "fallbacks": {},
                    "vertex_location": location,
                },
            }
        )
    (directory / "baseline.json").write_text(
        json.dumps({"name": name, "identity": identity, "sweeps": entries}),
        encoding="utf-8",
    )
    return directory


def node(model="openai/gpt-5.6", completion=1000):
    return NodeRun(
        node="critic",
        model=model,
        requested_model=model,
        duration_ms=10,
        usage=TokenUsage(prompt_tokens=0, completion_tokens=completion),
    )


class StopSweep(Exception):
    """Ends a sweep after the gate; the run is not what the test reads."""


#: A Baseline that is not this run's configuration, so it lends its counts.
LENDER = {**IDENTITY, "repo_commit": "e" * 40}


class TestTheNodesThisRunFires:
    """The estimate prices only the nodes that this run sends to a model."""

    def test_a_lender_node_this_run_does_not_fire_adds_nothing(self, tmp_path, priced):
        merged(tmp_path / "both", "other", LENDER, actual=0.60)
        merged(
            tmp_path / "one",
            "other",
            LENDER,
            actual=0.60,
            usage={"extract": EVEN_USAGE["extract"]},
        )
        fired = {"extract": "base"}

        estimate = consent.estimate(IDENTITY, ROUTES, fired, tmp_path / "both")

        assert estimate.label == "estimated"
        assert estimate.amount_usd == pytest.approx(
            consent.estimate(IDENTITY, ROUTES, fired, tmp_path / "one").amount_usd
        )

    def test_a_fired_node_the_lender_holds_no_count_for_is_unpriced_and_named(
        self, tmp_path, priced
    ):
        merged(
            tmp_path,
            "other",
            LENDER,
            actual=0.60,
            usage={"critic": EVEN_USAGE["critic"]},
            mode="analysis",
        )

        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        assert estimate.label == "unpriced"
        assert estimate.amount_usd is None
        assert (
            "this run sends extract to a model, and other holds no count for it"
            in estimate.lines[-1]
        )

    def test_a_lender_that_lacks_a_node_gives_way_to_one_that_holds_each(
        self, tmp_path, priced
    ):
        merged(
            tmp_path,
            "closer",
            LENDER,
            actual=0.60,
            usage={"critic": EVEN_USAGE["critic"]},
            mode="analysis",
        )
        merged(tmp_path, "farther", {**LENDER, "corpus_digest": "f" * 64}, actual=0.60)

        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        assert estimate.label == "estimated"
        assert "borrowed from farther" in " ".join(estimate.lines)

    def test_an_exact_match_that_ran_other_nodes_is_not_a_recorded_number(
        self, tmp_path, priced
    ):
        """The identity names no mode, so a Baseline of the same identity
        whose sweeps ran a node that this run does not fire records another
        run's cost."""
        merged(tmp_path, "one", IDENTITY, actual=0.60)

        estimate = consent.estimate(IDENTITY, ROUTES, {"extract": "base"}, tmp_path)

        assert estimate.label == "estimated"

    def test_a_node_of_the_lender_graph_that_never_fired_counts_zero(
        self, tmp_path, priced
    ):
        """The re-ask is a node of the lender's graph, so a lender that
        recorded no call of it recorded that it fired on no case."""
        merged(tmp_path, "other", LENDER, actual=0.60, mode="analysis")
        fired = {"critic": "strong", "recritic_stride": "strong"}

        estimate = consent.estimate(IDENTITY, ROUTES, fired, tmp_path)

        assert estimate.label == "estimated"
        assert estimate.amount_usd == pytest.approx(
            consent.estimate(
                IDENTITY, ROUTES, {"critic": "strong"}, tmp_path
            ).amount_usd
        )

    @pytest.mark.parametrize(
        ("mode", "frameworks"),
        [
            *((mode, []) for mode in sorted(modes.MODE_ENTRIES)),
            ("end-to-end", ["stride"]),
        ],
    )
    def test_a_sweep_no_baseline_covers_takes_a_cap_in_each_mode(
        self, monkeypatch, capsys, tmp_path, mode, frameworks
    ):
        """Each merged Baseline ran the analysis mode over STRIDE with no pass,
        so none holds a count for each node of these runs. Each route has a
        price, so the amount caps the sweep."""

        def stop(*_args, no_estimate, **_kwargs):
            assert no_estimate
            raise StopSweep

        monkeypatch.setattr(run, "_run_mode", stop)
        argv = [
            "run",
            "--mode",
            mode,
            "--case",
            "01-payments-checkout",
            "--accept-cost",
            "0.50",
            "--out",
            str(tmp_path / "sweep.json"),
            *(f"--framework={name}" for name in frameworks),
        ]

        with pytest.raises(StopSweep):
            run.main(argv)

        printed = capsys.readouterr().out
        assert "[capped]" in printed
        assert "accepted $0.50 as a cap" in printed
        assert "sends analyze_stride_spoofing" not in printed
        if mode in ("extraction", "end-to-end"):
            assert "this run sends extract to a model" in printed

    @pytest.mark.parametrize(
        ("mode", "label"), [("extraction", "capped"), ("end-to-end", "unpriced")]
    )
    def test_a_tier_that_the_run_does_not_call_does_not_stop_the_cap(
        self, monkeypatch, capsys, tmp_path, mode, label
    ):
        """Extraction calls no node of the ``strong`` tier, whose model here has
        no price and reports no charge."""
        monkeypatch.setenv("KATRA_MODEL_STRONG_VENDOR", "openai")
        monkeypatch.setenv("KATRA_MODEL_STRONG_MODEL", "no-such-model")
        argv = ["run", "--mode", mode, "--case", "01-payments-checkout"]

        # $0 refuses on each label, so the gate ends the command.
        assert run.main([*argv, "--accept-cost", "0"]) == 1

        assert f"[{label}]" in capsys.readouterr().out

    def test_an_analysis_sweep_of_stride_stays_estimated(
        self, monkeypatch, capsys, tmp_path
    ):
        """The Baselines ran this mode, so each node it fires has a count."""

        def stop(*_args, no_estimate, **_kwargs):
            assert not no_estimate
            raise StopSweep

        monkeypatch.setattr(run, "_run_mode", stop)
        argv = [
            "run",
            "--mode",
            "analysis",
            "--case",
            "01-payments-checkout",
            "--framework=stride",
            "--accept-cost",
            "1000",
            "--out",
            str(tmp_path / "sweep.json"),
        ]

        with pytest.raises(StopSweep):
            run.main(argv)
        assert "[estimated]" in capsys.readouterr().out

        argv[argv.index("1000")] = "0.0001"
        assert run.main(argv) == 1
        assert "raise --accept-cost" in capsys.readouterr().err


class TestARecordedEstimateAtAnotherLocation:
    """A recorded actual stands only at the Vertex location it recorded."""

    @pytest.fixture(autouse=True)
    def by_location(self, monkeypatch, priced):
        monkeypatch.setattr(
            consent,
            "location_priced",
            lambda models: [model for model in models if model == "openai/gpt-5.6"],
        )
        monkeypatch.setenv(VERTEX_LOCATION_VAR, "us")

    def test_the_recorded_location_of_the_run_is_a_recorded_number(self, tmp_path):
        merged(tmp_path, "one", IDENTITY, actual=0.60, location="us")
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)
        assert estimate.label == "recorded"
        assert estimate.amount_usd == pytest.approx(0.60)

    @pytest.mark.parametrize("location", ["global", None])
    def test_another_or_no_recorded_location_is_priced_again(self, tmp_path, location):
        merged(tmp_path, "one", IDENTITY, actual=0.60, location=location)
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)
        assert estimate.label == "estimated"
        assert estimate.amount_usd != pytest.approx(0.60)
        assert "priced again at this run's location" in " ".join(estimate.lines)

    def test_a_run_with_no_location_is_priced_again(self, tmp_path, monkeypatch):
        monkeypatch.delenv(VERTEX_LOCATION_VAR)
        merged(tmp_path, "one", IDENTITY, actual=0.60, location="us")
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)
        assert estimate.label == "estimated"
        assert "because this run sets no location" in " ".join(estimate.lines)

    def test_the_drift_line_names_the_location_difference(
        self, tmp_path, priced, monkeypatch
    ):
        recorded = UnitPrices("openai/gpt-5.6", 1e-6, 4e-6, 1e-7)
        merged(
            tmp_path,
            "other",
            {**IDENTITY, "repo_commit": "e" * 40},
            actual=0.60,
            recorded_prices=[recorded],
            location="global",
        )
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)
        assert (
            "at the location global; this run's location us prices it at"
            in " ".join(estimate.lines)
        )


class TestAServedBuildWithAPremium:
    """A route with no premium can serve a build with one, and a recorded
    estimate asks about the served build too."""

    ROUTE = "vertex_ai/claude-opus-latest"
    SERVED = "vertex_ai/claude-opus-5-5@default"

    def test_the_pair_is_a_route_without_and_a_build_with_a_premium(self):
        assert not prices.priced_by_location(self.ROUTE)
        assert prices.priced_by_location(self.SERVED)

    def test_a_served_build_with_a_premium_is_priced_again(
        self, tmp_path, priced, monkeypatch
    ):
        monkeypatch.setenv(VERTEX_LOCATION_VAR, "us")
        served = UnitPrices(self.SERVED, 5e-6, 2.5e-5, 5e-7)
        merged(
            tmp_path,
            "one",
            IDENTITY,
            actual=0.60,
            recorded_prices=[served],
            location="global",
        )
        routes = {**ROUTES, "strong": self.ROUTE}
        estimate = consent.estimate(IDENTITY, routes, TIER_NODES, tmp_path)
        assert estimate.label != "recorded"
        assert "priced again at this run's location" in " ".join(estimate.lines)


class TestTheEstimate:
    def test_an_exact_configuration_match_is_a_recorded_number(self, tmp_path, priced):
        merged(tmp_path, "one", IDENTITY, actual=0.60)
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)
        assert estimate.label == "recorded"
        assert estimate.amount_usd == pytest.approx(0.60)
        assert "exact configuration" in " ".join(estimate.lines)

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("unit_prices", [{"model": "m", "input_per_token": "0.1"}]),
            ("unpriced", "m"),
        ],
    )
    def test_a_manifest_of_the_wrong_shape_prices_nothing(
        self, tmp_path, priced, field, value
    ):
        """verify() names the fault; the gate reads past it and never raises."""
        directory = merged(tmp_path, "one", IDENTITY, actual=0.60)
        path = directory / "baseline.json"
        manifest = json.loads(path.read_text("utf-8"))
        manifest["sweeps"][0]["cost"][field] = value
        path.write_text(json.dumps(manifest), encoding="utf-8")

        assert (
            consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path).label != "recorded"
        )

    def test_another_baseline_lends_its_tokens_as_a_guess(self, tmp_path, priced):
        merged(tmp_path, "other", {**IDENTITY, "repo_commit": "e" * 40}, actual=0.60)
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)
        assert estimate.label == "estimated"
        assert estimate.amount_usd is not None
        assert "borrowed" in " ".join(estimate.lines)

    def test_a_lent_node_is_priced_at_the_tier_this_run_gives_it(
        self, tmp_path, priced
    ):
        """A lane key moves a node to another tier, and the lender's record of
        where the node ran does not price this run."""
        merged(tmp_path, "other", {**IDENTITY, "repo_commit": "e" * 40}, actual=0.60)
        moved = consent.estimate(
            IDENTITY, ROUTES, {**TIER_NODES, "critic": "base"}, tmp_path
        )
        both_base = consent.estimate(
            IDENTITY, {**ROUTES, "strong": ROUTES["base"]}, TIER_NODES, tmp_path
        )
        assert moved.amount_usd == pytest.approx(both_base.amount_usd)
        assert moved.amount_usd != pytest.approx(
            consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path).amount_usd
        )

    def test_the_borrowed_guess_does_not_move_with_the_lender_sweep_count(
        self, tmp_path, priced
    ):
        """The ratio is a property of the two configurations, not of run count.

        A lent actual is a mean over the lender's sweeps, so a divisor that
        counted every sweep's price rows divided a per-sweep number by a
        per-directory one: a ten-sweep Baseline lent a tenth of its own cost,
        and the contributor consented to that.
        """
        amounts = []
        for sweeps in (1, 2, 5, 10):
            root = tmp_path / f"root-{sweeps}"
            merged(
                root,
                "other",
                {**IDENTITY, "repo_commit": "e" * 40},
                actual=0.60,
                sweeps=sweeps,
            )
            amounts.append(
                consent.estimate(IDENTITY, ROUTES, TIER_NODES, root).amount_usd
            )

        assert amounts[0] is not None
        assert all(amount == pytest.approx(amounts[0]) for amount in amounts)

    def test_a_run_naming_fewer_cases_is_priced_per_case(self, tmp_path, priced):
        """A one-case run is priced per case, not at the lender's thirteen-case
        figure (#751). The lender's counts are a whole sweep's, so the named
        count takes the lender's mean per case."""
        thirteen = tuple(f"{index:02d}-case" for index in range(1, 14))
        merged(
            tmp_path,
            "other",
            {**IDENTITY, "repo_commit": "e" * 40},
            actual=0.60,
            cases=thirteen,
        )
        whole = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)
        one = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path, cases=1)
        all_named = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path, cases=13)

        assert whole.amount_usd is not None and one.amount_usd is not None
        assert one.amount_usd == pytest.approx(whole.amount_usd / 13)
        assert all_named.amount_usd == pytest.approx(whole.amount_usd)
        assert "1 of the lender's 13 cases" in " ".join(one.lines)
        assert "scaled" not in " ".join(all_named.lines)

    def test_a_run_naming_more_cases_than_the_lender_ran_scales_up(
        self, tmp_path, priced
    ):
        """The other direction of the same shape: a one-case pre-flight lending
        a whole sweep its own figure would quote a thirteenth of the spend."""
        merged(tmp_path, "other", {**IDENTITY, "repo_commit": "e" * 40}, actual=0.60)
        one = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path, cases=1)
        thirteen = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path, cases=13)

        assert one.amount_usd is not None and thirteen.amount_usd is not None
        assert thirteen.amount_usd == pytest.approx(one.amount_usd * 13)
        assert "13 of the lender's 1 cases" in " ".join(thirteen.lines)

    def test_a_dearer_route_for_this_run_makes_the_guess_dearer(
        self, tmp_path, priced, monkeypatch
    ):
        """The lender supplies counts; this run's own routes supply the prices."""
        merged(tmp_path, "other", {**IDENTITY, "repo_commit": "e" * 40}, actual=0.60)
        before = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path).amount_usd

        dearer = {
            **priced,
            "openai/gpt-5.6": UnitPrices("openai/gpt-5.6", 4e-6, 1.6e-5, 4e-7),
        }
        monkeypatch.setattr(consent, "unit_prices", dearer.get)
        after = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path).amount_usd

        assert before is not None and after is not None
        assert after > before

    def test_the_guess_follows_the_tier_that_carries_the_tokens(
        self, tmp_path, monkeypatch
    ):
        """Token mix decides the guess, which a ratio over unit prices cannot.

        The lender's base tier is dearer **per token** while its strong tier
        ran a thousand times as many. Making each route ten times dearer in
        turn must therefore move the estimate more for the strong one, because
        that is where the tokens are.

        A ratio that sums one rate per model and divides answers the
        opposite way round: it moves by +5.35 for the base route and +0.05 for
        the strong. The two methods disagree on the sign here, which makes this
        a test rather than a restatement.
        """
        usage = {"extract": (0, 0, 100), "critic": (0, 0, 100_000)}
        merged(
            tmp_path,
            "other",
            {**IDENTITY, "repo_commit": "e" * 40},
            actual=0.60,
            usage=usage,
        )

        def amount_at(base_out: float, strong_out: float) -> float:
            rates = {
                "openai/gpt-base": UnitPrices(
                    "openai/gpt-base", 0.0, base_out, 0.0, None
                ),
                "openai/gpt-5.6": UnitPrices(
                    "openai/gpt-5.6", 0.0, strong_out, 0.0, None
                ),
            }
            monkeypatch.setattr(consent, "unit_prices", rates.get)
            got = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path).amount_usd
            assert got is not None
            return got

        flat = amount_at(1e-4, 1e-6)
        dear_base = amount_at(1e-3, 1e-6)
        dear_strong = amount_at(1e-4, 1e-5)

        assert flat == pytest.approx(0.11)
        assert dear_strong - flat == pytest.approx(0.90)
        assert dear_base - flat == pytest.approx(0.09)
        assert dear_strong - flat > dear_base - flat

    def test_the_lender_is_chosen_for_what_it_ran_not_the_directory_order(
        self, tmp_path, priced
    ):
        """Token counts are counts of work, so the workload has to match.

        A selection naming fewer packages fires a lane agent for fewer lanes on
        every case. Lending its counts to a run that selected more understates
        by about that ratio, and sorting by directory name picks the lender by
        an accident of the commit hash its directory is named for.
        """
        mine = {**IDENTITY, "frameworks": ["stride", "asvs"]}
        merged(
            tmp_path,
            "aaa-stride-only",
            {**IDENTITY, "frameworks": ["stride"]},
            actual=0.10,
            usage={"extract": (0, 0, 1_000), "critic": (0, 0, 1_000)},
        )
        merged(
            tmp_path,
            "zzz-both",
            {**mine, "repo_commit": "e" * 40},
            actual=10.0,
            usage={"extract": (0, 0, 100_000), "critic": (0, 0, 100_000)},
        )

        estimate = consent.estimate(mine, ROUTES, TIER_NODES, tmp_path)

        assert "borrowed from zzz-both" in " ".join(estimate.lines)
        assert estimate.amount_usd == pytest.approx(1.2)

    def test_the_table_order_is_the_precedence_not_the_count(self, tmp_path, priced):
        """A mismatched selection never trades against a mismatched commit.

        Both candidates differ on exactly one component, so counting them ties
        and the name breaks it. The framework selection decides how many agents
        run and the commit only how long their instructions are, so the tie is
        wrong and ``COMPARABLE_ON``'s order settles it.
        """
        mine = {**IDENTITY, "frameworks": ["stride", "asvs"]}
        wrong_selection = {**IDENTITY, "frameworks": ["stride"]}
        wrong_commit = {**mine, "repo_commit": "e" * 40}

        by_selection = consent._mismatches(mine, wrong_selection)
        by_commit = consent._mismatches(mine, wrong_commit)

        # Counting ties them, which is the reading that got this wrong.
        assert sum(by_selection) == sum(by_commit) == 1
        # The table's order does not: sharing the selection wins outright.
        assert by_commit < by_selection

    def test_a_block_reordering_is_not_a_difference(self, tmp_path, priced):
        """``frameworks`` is a selection; its order is the report's, not work."""
        mine = {**IDENTITY, "frameworks": ["stride", "asvs"]}
        reordered = {**IDENTITY, "frameworks": ["asvs", "stride"]}

        assert consent._differences(mine, reordered) == ()

    def test_a_borrowed_number_names_what_the_lender_did_not_share(
        self, tmp_path, priced
    ):
        merged(
            tmp_path,
            "other",
            {**IDENTITY, "corpus_digest": "f" * 64},
            actual=0.60,
        )
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        joined = " ".join(estimate.lines)
        assert "not this configuration" in joined
        assert "different corpus" in joined

    def test_no_caveat_when_the_lender_shares_everything_that_matters(
        self, tmp_path, priced
    ):
        """Only the models differ, and the repricing is what answers for those."""
        merged(
            tmp_path,
            "other",
            {**IDENTITY, "models": {"base": "old/base", "strong": "old/strong"}},
            actual=0.60,
        )
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        assert "not this configuration" not in " ".join(estimate.lines)

    def test_no_merged_baseline_states_no_amount(self, tmp_path, priced):
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)
        assert estimate.label == "unpriced"
        assert estimate.amount_usd is None
        assert "no merged Baseline" in " ".join(estimate.lines)

    def test_a_baseline_that_cannot_be_repriced_is_not_called_absent(
        self, tmp_path, priced
    ):
        """A Baseline exists, but this run routes none of its nodes."""
        merged(tmp_path, "other", {**IDENTITY, "corpus_digest": "f" * 64}, actual=0.6)

        estimate = consent.estimate(IDENTITY, ROUTES, {}, tmp_path)

        joined = " ".join(estimate.lines)
        assert estimate.amount_usd is None
        assert "no merged Baseline" not in joined
        assert "no sweep of the 1 merged Baselines can be repriced" in joined

    def test_a_model_the_map_misses_states_no_amount(self, tmp_path, priced):
        routes = {**ROUTES, "strong": "mystery/model"}
        estimate = consent.estimate(IDENTITY, routes, TIER_NODES, tmp_path)
        assert estimate.label == "unpriced"
        assert estimate.amount_usd is None
        assert "no price for strong (mystery/model)" in " ".join(estimate.lines)

    def test_an_amount_exists_exactly_when_one_can_be_stated(self):
        """The invariant #334 forbids breaking: no zero standing in for no idea."""
        with pytest.raises(ValueError, match="disagree"):
            Estimate(label="unpriced", amount_usd=0.0, lines=())
        with pytest.raises(ValueError, match="disagree"):
            Estimate(label="estimated", amount_usd=None, lines=())


class TestTheDriftDisclosure:
    """#331: the estimate names a price that moved since the Baseline ran.

    The repo pins litellm exactly, so the map moves when somebody bumps the
    pin and every older Baseline drifts at once. A CI check would fail honest
    history the day after; this is disclosed to the one person it bears on.
    """

    RECORDED = (UnitPrices("openai/gpt-5.6", 1e-6, 4e-6, 1e-7, None),)

    def test_a_moved_price_is_named_with_both_figures(self, tmp_path, priced):
        merged(
            tmp_path,
            "one",
            IDENTITY,
            actual=0.60,
            recorded_prices=self.RECORDED,
        )
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        drift = [line for line in estimate.lines if "the price map now says" in line]
        assert len(drift) == 1
        assert "openai/gpt-5.6" in drift[0]
        assert "$1.00 in / $4.00 out" in drift[0]  # what the Baseline recorded
        assert "$2.00 in / $8.00 out" in drift[0]  # what the map says today

    def test_a_moved_cache_rate_shows_as_its_own_figure(self, tmp_path, priced):
        """The line prints every rate the comparison reads, cache rate included.

        A Baseline whose map states no cache rate carries ``None``
        there; one recorded as ``0.0`` differs from a map that says
        ``None``. Either way the line has to show where the difference is,
        not two equal input/output pairs.
        """
        known = priced["openai/gpt-5.6"]
        recorded = UnitPrices(
            known.model, known.input_per_token, known.output_per_token, None
        )
        merged(tmp_path, "one", IDENTITY, actual=0.60, recorded_prices=(recorded,))
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        (drift,) = [line for line in estimate.lines if "the price map now says" in line]
        assert "no cache rate" in drift
        assert f"${known.cache_read_per_token * 1e6:.2f} cached" in drift

    def test_an_unmoved_price_says_nothing(self, tmp_path, priced):
        merged(
            tmp_path,
            "one",
            IDENTITY,
            actual=0.60,
            recorded_prices=(priced["openai/gpt-5.6"],),
        )
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        assert not [line for line in estimate.lines if "price map now" in line]

    def test_the_borrowed_path_discloses_its_lender_drift_too(self, tmp_path, priced):
        """The line names the Baseline it calibrated from, whichever path found it."""
        merged(
            tmp_path,
            "other",
            {**IDENTITY, "repo_commit": "e" * 40},
            actual=0.60,
            recorded_prices=self.RECORDED,
        )
        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        assert estimate.label == "estimated"
        assert any("the price map now says" in line for line in estimate.lines)


class TestTypedAcceptance:
    def stated(self, amount=4.80):
        return Estimate(label="estimated", amount_usd=amount, lines=())

    def test_typing_the_amount_accepts(self, capsys):
        assert gate(self.stated(), None, lambda _: "4.80") == pytest.approx(4.80)

    def test_a_dollar_sign_is_tolerated(self):
        assert gate(self.stated(), None, lambda _: "$4.80") == pytest.approx(4.80)

    @pytest.mark.parametrize("rote", ["", " ", "y", "yes", "Y", "\n"])
    def test_no_rote_answer_ever_proceeds(self, rote):
        """The whole point: a habit cannot spend money for you."""
        with pytest.raises(ConsentRefused, match="not"):
            gate(self.stated(), None, lambda _: rote)

    def test_a_nearly_right_number_is_refused(self):
        with pytest.raises(ConsentRefused):
            gate(self.stated(), None, lambda _: "4.8")
        with pytest.raises(ConsentRefused):
            gate(self.stated(), None, lambda _: "48.00")

    def test_an_unpriced_estimate_is_accepted_by_naming_the_unknown(self):
        estimate = Estimate(label="unpriced", amount_usd=None, lines=())
        assert gate(estimate, None, lambda _: UNKNOWN_COST) is None
        with pytest.raises(ConsentRefused):
            gate(estimate, None, lambda _: "0")

    def test_the_prompt_carries_the_amount(self):
        asked = []
        gate(self.stated(), None, lambda prompt: asked.append(prompt) or "4.80")
        assert "4.80" in asked[0]


class TestTheScriptFlag:
    def stated(self, amount=4.80):
        return Estimate(label="estimated", amount_usd=amount, lines=())

    def test_a_number_at_or_over_the_estimate_proceeds(self):
        assert gate(self.stated(), "5", ask=None) == pytest.approx(5.0)
        assert gate(self.stated(), "4.80", ask=None) == pytest.approx(4.80)

    def test_a_number_under_the_estimate_refuses(self):
        with pytest.raises(ConsentRefused, match="raise --accept-cost"):
            gate(self.stated(), "1.00", ask=None)

    def test_unknown_does_not_answer_a_stated_estimate(self):
        with pytest.raises(ConsentRefused, match="does not answer"):
            gate(self.stated(), UNKNOWN_COST, ask=None)

    def test_a_number_does_not_answer_an_unpriced_estimate(self):
        estimate = Estimate(label="unpriced", amount_usd=None, lines=())
        with pytest.raises(ConsentRefused, match="answers nothing"):
            gate(estimate, "50", ask=None)
        assert gate(estimate, UNKNOWN_COST, ask=None) is None

    def test_a_value_that_is_neither_refuses(self):
        with pytest.raises(ConsentRefused, match="neither a number"):
            gate(self.stated(), "cheap", ask=None)


class TestTheHold:
    def test_a_run_inside_what_was_accepted_continues(self, priced):
        assert hold(10.0, [[node(completion=1000)]], ["02"], None, ran=1) == 10.0

    def test_a_script_that_outspends_its_acceptance_stops(self, priced):
        with pytest.raises(ConsentRefused, match="no hand here"):
            hold(0.001, [[node(completion=1_000_000)]], ["02", "03"], None, ran=1)

    def test_the_stop_names_the_spend_and_the_cases_not_run(self, priced, capsys):
        with pytest.raises(ConsentRefused):
            hold(0.001, [[node(completion=1_000_000)]], ["02", "03"], None, ran=1)
        printed = capsys.readouterr().out
        assert "02, 03" in printed
        assert "2 case(s) have not run" in printed

    def test_a_person_may_accept_the_larger_amount_and_continue(self, priced):
        executions = [node(completion=1_000_000)]
        so_far = consent.spent(executions)
        projected = so_far * 2  # one case ran, one remains, at the same rate
        accepted = hold(
            0.001, [executions], ["02"], lambda _: f"{projected:.2f}", ran=1
        )
        assert accepted == pytest.approx(projected)

    def test_a_person_who_declines_stops_the_sweep(self, priced):
        with pytest.raises(ConsentRefused):
            hold(0.001, [[node(completion=1_000_000)]], ["02"], lambda _: "", ran=1)

    def test_an_accepted_unknown_has_nothing_to_measure_against(self, priced):
        """Accepting ``unknown`` is a real acceptance, so the hold never fires."""
        assert hold(None, [[node(completion=1_000_000)]], ["02"], None, ran=1) is None

    def test_the_re_prompt_offers_the_whole_sweep_and_not_the_sunk_spend(self, priced):
        """One overrun adds one prompt, not one at every case that follows.

        Accepting what is already spent puts the run over its own figure again
        on the very next case. The offer is the projection instead, so the
        amount in force covers the cases still to run.
        """
        executions = [node(completion=1_000_000)]
        so_far = consent.spent(executions)
        offered: list[str] = []

        def answer(prompt: str) -> str:
            offered.append(prompt)
            return prompt.split("(")[1].split(")")[0]

        accepted = hold(0.001, [executions], ["02", "03", "04"], answer, ran=1)

        assert accepted == pytest.approx(so_far * 4)
        assert accepted is not None and accepted > so_far
        # The next boundary, at the same rate, is inside the new figure.
        assert (
            hold(accepted, [executions, executions], ["03", "04"], None, ran=2)
            == accepted
        )

    def test_a_bigger_denominator_projects_a_smaller_amount(self, priced):
        """Why a skipped case must never count toward ``ran``.

        The rate is the spend over the cases that produced it. Counting a case
        that spent nothing divides by a larger number and offers less than the
        sweep will cost — the one direction a consent gate must not err in. The
        sweep loop therefore passes ``position - len(skipped)``.
        """
        executions = [node(completion=1_000_000)]
        offered: list[float] = []

        def answer(prompt: str) -> str:
            typed = prompt.split("(")[1].split(")")[0]
            offered.append(float(typed))
            return typed

        hold(0.001, [executions], ["02", "03"], answer, ran=1)
        hold(0.001, [executions], ["02", "03"], answer, ran=2)

        assert offered[0] > offered[1]

    def test_a_run_with_nothing_recorded_yet_offers_what_it_spent(self, priced):
        """``ran`` at zero has no rate to project from, so the spend stands."""
        executions = [node(completion=1_000_000)]
        so_far = consent.spent(executions)
        accepted = hold(0.001, [executions], ["02"], lambda _: f"{so_far:.2f}", ran=0)
        assert accepted == pytest.approx(so_far)


class TestADirtyTreeIsNamedBeforeTheSpend:
    """A sweep over uncommitted edits is legitimate, and cannot be contributed.

    ``TUNING.md``'s ordinary loop sweeps over uncommitted prompt edits, so the
    run must not refuse one. What it must not do either is let the money go and
    leave the contributor to discover at ``submit`` that the artifact can never
    become a Baseline — the identity needs a clean commit. So the fact rides in
    the block being accepted.
    """

    def gate_lines(self, clean, capsys):
        from dataclasses import replace

        estimate = Estimate(label="estimated", amount_usd=1.0, lines=("a line",))
        if clean is not True:
            estimate = replace(
                estimate, lines=(*estimate.lines, "never contributed as a Baseline")
            )
        gate(estimate, "1.00", ask=None)
        return capsys.readouterr().out

    def test_a_dirty_tree_says_so_in_the_accepted_block(self, capsys):
        assert "never contributed as a Baseline" in self.gate_lines(False, capsys)

    def test_a_clean_tree_says_nothing_extra(self, capsys):
        assert "never contributed as a Baseline" not in self.gate_lines(True, capsys)

    def test_the_note_is_a_seam_the_gate_reads(self):
        """The real wiring, not a grep: what command_run folds into the block."""
        from evals.harness.artifact import RepoCommit
        from evals.harness.run import _contribution_note

        clean = RepoCommit(commit="c" * 40, clean=True)
        dirty = RepoCommit(commit="c" * 40, clean=False)

        assert _contribution_note(clean) == ()
        assert "never contributed as a Baseline" in _contribution_note(dirty)[0]


class TestAStoppedSweepSaysSo:
    """A partial record must not read as a whole one (#334)."""

    def artifact(self, stopped, cases, payloads=()):
        from dataclasses import replace

        from evals.harness.artifact import build_artifact
        from evals.harness.instruments import ModeRun, Sweep
        from katra.certification import CertifyResult

        run = replace(
            ModeRun.empty(("stride",)),
            stopped_before=stopped,
            payloads=list(payloads),
        )
        return build_artifact(
            mode="end-to-end",
            cases=cases,
            models={},
            certification=CertifyResult(certified=False),
            trusted=False,
            sweep=Sweep(run=run),
            commit=ARTIFACT_COMMIT,
            corpus="d" * 64,
            rendered=dict.fromkeys(cases, "e" * 64),
            series=None,
            vertex_location=None,
        )

    def test_a_finished_sweep_stopped_nothing(self):
        assert self.artifact((), ["01", "02"])["stopped"] == []

    def test_a_stopped_sweep_names_the_cases_it_never_attempted(self):
        artifact = self.artifact(("02", "03"), ["01"])
        assert artifact["stopped"] == ["02", "03"]
        # And the cases it claims are only the ones that ran, which is what
        # makes it fail the Baseline full-corpus rule rather than pass it.
        assert artifact["cases"] == ["01"]

    def test_the_completion_block_carries_what_the_means_divide_by(self):
        """A mean over survivors reads like a mean over the corpus without it.

        Scoring iterates the cases that produced a report, so a sweep that lost
        three cases publishes the same shaped aggregate as one that lost none.
        These four counts are what separates them.
        """
        artifact = self.artifact(
            ("04",),
            ["01", "02", "03"],
            payloads=[
                {"case": "01"},
                {"case": "02", "run_failure": "the graph refused the model"},
                {"case": "03", "grounds_failure": {"kind": "groundless"}},
            ],
        )

        assert artifact["completion"] == {
            "attempted": 3,
            # `ModeRun.empty` scored nothing, which is the honest reading of a
            # sweep whose instruments never ran.
            "scored": 0,
            "failed": 2,
            "stopped_before": 1,
        }

    def test_the_case_that_stopped_the_sweep_is_counted_once(self):
        """Attempted and never-attempted partition the corpus, with no overlap.

        The case a provider fault stops on ran, and the provider billed what
        finished on it. So it belongs to the cases the sweep attempted and to
        the failures, and to ``stopped`` it does not: a case counted in both
        makes ``attempted`` short by one while ``failed`` still names it, and a
        billed case reads as one the sweep never reached.
        """
        artifact = self.artifact(
            ("03",),
            ["01", "02"],
            payloads=[
                {"case": "01"},
                {"case": "02", "run_failure": "RuntimeError('out of credit')"},
            ],
        )
        counts = artifact["completion"]

        assert "02" not in artifact["stopped"]
        assert counts["attempted"] + counts["stopped_before"] == 3
        assert counts["failed"] == 1


class TestTheSweepLoopPassesTheCasesThatRan:
    """The call site of :func:`hold`, driven with no provider.

    ``_run_mode`` reaches its seams through the ``modes`` module, so a sweep
    runs offline with those stubbed. What is under test is one expression:
    the loop passes ``position - len(skipped)``, because a case skipped under
    ``--framework`` spent nothing, and counting it divides the spend by a
    larger number and offers less than the sweep will cost.
    """

    class Stop(Exception):
        """Ends the sweep at the prompt; the tail is not what this tests."""

    def offer_at_the_hold(self, monkeypatch, selected):
        """Sweep cases that run or skip per ``selected``; return what was offered.

        Every case that runs spends the same amount, so the projection the
        hold offers is a plain multiple of one case and the arithmetic under
        test is legible in the assertion.
        """
        cases = [SimpleNamespace(id=f"{index:02d}") for index in range(len(selected))]

        monkeypatch.setattr(
            modes,
            "select_frameworks",
            lambda case, only=(): ("stride",) if selected[int(case.id)] else (),
        )
        monkeypatch.setattr(
            modes, "build_eval_pipeline", lambda *args, **kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            modes,
            "score_extraction",
            lambda case, result: SimpleNamespace(to_json=dict),
        )

        async def one_extraction(case, pipeline):
            return modes.ExtractionResult(
                case_id=case.id,
                extracted=None,
                issues=(),
                node_runs=(node(completion=1_000_000),),
            )

        monkeypatch.setattr(modes, "run_extraction", one_extraction)

        prompts: list[str] = []

        def ask(prompt: str) -> str:
            prompts.append(prompt)
            raise self.Stop

        with pytest.raises(self.Stop):
            asyncio.run(
                run._run_mode(
                    cases,
                    "extraction",
                    deployment=SimpleNamespace(),
                    accepted=0.0001,
                    no_estimate=False,
                    ask=ask,
                    only=(),
                    in_flight=1,
                    signed=None,
                    answers=None,
                )
            )
        return float(prompts[-1].split("(")[1].split(")")[0])

    def test_a_skipped_case_still_counts_among_the_cases_left(
        self, priced, monkeypatch, capsys
    ):
        """The two halves of the rate are counted differently, on purpose.

        A skipped case is kept out of ``ran``, because it produced none of the
        spend the rate divides. It is kept **in** the cases left to run,
        because over-counting there pushes the projection up, which is the safe
        direction for a figure somebody is about to accept.
        """
        printed = self.first_hold(
            monkeypatch, capsys, cases=4, in_flight=1, selected=[1, 1, 0, 1]
        )

        assert "3 case(s) have not run: 01, 02, 03" in printed

    def first_hold(self, monkeypatch, capsys, cases, in_flight, selected=None):
        """Sweep ``cases`` cases at a batch size; return what the first hold said.

        The hold prints what it has spent and which cases have not run, and
        asks only for the amount, so the fact under test is on stdout.

        Every case spends the same amount and the accepted figure covers none
        of it, so the hold fires at the first boundary it reaches. Which
        boundary that is, is the fact under test.
        """
        made = [SimpleNamespace(id=f"{index:02d}") for index in range(cases)]
        runs = [True] * cases if selected is None else selected
        monkeypatch.setattr(
            modes,
            "select_frameworks",
            lambda case, only=(): ("stride",) if runs[int(case.id)] else (),
        )
        monkeypatch.setattr(
            modes, "build_eval_pipeline", lambda *args, **kwargs: SimpleNamespace()
        )
        monkeypatch.setattr(
            modes,
            "score_extraction",
            lambda case, result: SimpleNamespace(to_json=dict),
        )

        async def one_extraction(case, pipeline):
            return modes.ExtractionResult(
                case_id=case.id,
                extracted=None,
                issues=(),
                node_runs=(node(completion=1_000_000),),
            )

        monkeypatch.setattr(modes, "run_extraction", one_extraction)
        prompts: list[str] = []

        def ask(prompt: str) -> str:
            prompts.append(prompt)
            raise self.Stop

        with pytest.raises(self.Stop):
            asyncio.run(
                run._run_mode(
                    made,
                    "extraction",
                    deployment=SimpleNamespace(),
                    accepted=0.0001,
                    no_estimate=False,
                    ask=ask,
                    in_flight=in_flight,
                    only=(),
                    signed=None,
                    answers=None,
                )
            )
        assert prompts, "the hold never fired"
        return capsys.readouterr().out

    def test_the_hold_runs_between_batches_rather_than_between_cases(
        self, priced, monkeypatch, capsys
    ):
        """The guarantee the batch knob weakens, stated as a test.

        One case at a time, the first hold sits after one case has run. Four at
        a time, it sits after four have — so a sweep may pass what was accepted
        by a batch rather than by a case, which is why the knob is off unless
        somebody asks for it.
        """
        one = self.first_hold(monkeypatch, capsys, cases=5, in_flight=1)
        four = self.first_hold(monkeypatch, capsys, cases=5, in_flight=4)

        assert "4 case(s) have not run: 01, 02, 03, 04" in one
        assert "1 case(s) have not run: 04" in four

    def test_a_skipped_case_does_not_dilute_the_rate(self, priced, monkeypatch):
        """Two cases skipped, then one that spends, with one still to run.

        One case produced the spend, so the offer is that spend plus one more
        case at the same rate. Counting the two skipped cases would divide by
        three and offer a third of a case instead.
        """
        one_case = consent.spent([node(completion=1_000_000)])

        offered = self.offer_at_the_hold(monkeypatch, [False, False, True, True])

        assert offered == pytest.approx(one_case * 2, rel=1e-3)
        assert offered > one_case * (1 + 1 / 3)  # what the diluted rate gave

    def test_no_skipped_case_leaves_the_rate_alone(self, priced, monkeypatch):
        """The subtraction is a no-op when the selection skips nothing."""
        one_case = consent.spent([node(completion=1_000_000)])

        offered = self.offer_at_the_hold(monkeypatch, [True, True, True])

        assert offered == pytest.approx(one_case * 3, rel=1e-3)


class TestTheAcceptedAmountIsTheAmountBilled:
    """The two readers of what a retry costs, tested against each other.

    Not each against its own expectation, because two readers tested apart
    can disagree: a sweep can then offer $9.75 against a $25.35 bill.
    """

    def _nodes(self, attempts):
        return [
            NodeRun(
                node=f"n{i}",
                model="claude-opus-4-5",
                requested_model="claude-opus-4-5",
                duration_ms=100,
                attempts=attempts,
                usage=TokenUsage(
                    prompt_tokens=10_000, completion_tokens=500, total_tokens=10_500
                ),
            )
            for i in range(26)
        ]

    @pytest.mark.parametrize("attempts", [1, 2, 3, 5])
    def test_consent_prices_the_tokens_the_budget_charges(self, attempts):
        nodes = self._nodes(attempts)

        billed = measured_tokens(nodes)
        priced = sum(usage.total_tokens for _, _, usage in consent._calls_of(nodes))

        assert priced == billed

    def test_a_retried_sweep_costs_more_than_an_unretried_one(self):
        """The property the equality above cannot show: that both moved."""
        assert consent.spent(self._nodes(3)) > consent.spent(self._nodes(1))


class TestAnAcceptedAmountIsAnAmountOfMoney:
    @pytest.mark.parametrize("flag", ["inf", "-inf", "nan", "Infinity", "-1"])
    def test_a_value_that_is_not_dollars_is_refused(self, flag):
        """`float()` takes all of these. `x > inf` and `x > nan` are False, so
        either satisfies any estimate and disables `hold` for the whole sweep."""
        offer = consent.Estimate(label="recorded", amount_usd=50.00, lines=())

        with pytest.raises(consent.ConsentRefused):
            consent._accept_from_flag(offer, flag)

    def test_a_real_amount_still_accepts(self):
        offer = consent.Estimate(label="recorded", amount_usd=50.00, lines=())

        assert consent._accept_from_flag(offer, "50.00") == 50.00


def repriced_sweep(directory, routes):
    """The repriced sweep that a test writes in ``directory``, or ``None``
    where it does not load or does not price."""
    artifact = consent._lender_artifact(directory, "sweep.json")
    return None if artifact is None else consent._reprice(artifact, routes)


class TestABorrowedMeanCountsTheCasesThatRan:
    def test_a_case_that_a_framework_selection_skipped_is_not_counted(
        self, tmp_path, priced
    ):
        """A ``--framework`` sweep lists a skipped case in ``cases``, and the
        skipped case spends nothing."""
        directory = tmp_path / "baseline"
        directory.mkdir()
        document = artifact_document(EVEN_USAGE, cases=("01-a-case", "02-b-case"))
        document["mode_output"] = [{"case": "01-a-case"}]
        (directory / "sweep.json").write_text(json.dumps(document), encoding="utf-8")
        routes = {node: ROUTES[tier] for node, tier in TIER_NODES.items()}

        repriced = repriced_sweep(directory, routes)

        assert repriced is not None
        assert repriced[1] == 1

    @pytest.mark.parametrize("mode_output", [None, [1], [{}]])
    def test_a_lender_whose_mode_output_does_not_read_is_not_priced(
        self, tmp_path, priced, mode_output
    ):
        directory = tmp_path / "baseline"
        directory.mkdir()
        document = artifact_document(EVEN_USAGE)
        document["mode_output"] = mode_output
        (directory / "sweep.json").write_text(json.dumps(document), encoding="utf-8")
        routes = {node: ROUTES[tier] for node, tier in TIER_NODES.items()}

        assert repriced_sweep(directory, routes) is None


class TestABorrowedArtifactStaysInsideItsBaseline:
    """`artifact` comes off a committed manifest, and a join is not a bound."""

    def test_an_absolute_artifact_name_is_refused(self, tmp_path):
        """`Path("/baselines/x") / "/etc/passwd"` is `/etc/passwd`: an absolute
        right-hand side replaces the left rather than extending it."""
        directory = tmp_path / "baseline"
        directory.mkdir()

        assert consent._lender_artifact(directory, "/etc/hostname") is None

    def test_a_traversing_artifact_name_is_refused(self, tmp_path):
        directory = tmp_path / "baseline"
        directory.mkdir()
        (tmp_path / "elsewhere.json").write_text("{}", encoding="utf-8")

        assert consent._lender_artifact(directory, "../elsewhere.json") is None


class TestASweepNamesTheCorpusItRead:
    """The artifact's corpus digest is the digest of ``--corpus``, not the default."""

    def test_a_sweep_digests_the_corpus_it_was_given(self, tmp_path, monkeypatch):
        import shutil

        corpus = tmp_path / "corpus"
        shutil.copytree(
            CORPUS_DIR / "01-payments-checkout",
            corpus / "01-payments-checkout",
        )
        digested = []

        class Digested(Exception):
            pass

        def record(corpus_dir=None):
            digested.append(corpus_dir)
            raise Digested

        monkeypatch.setattr(run, "corpus_digest", record)
        with pytest.raises(Digested):
            run.main(["run", "--mode", "extraction", "--corpus", str(corpus)])

        assert digested == [corpus]


#: A gateway route the test price map does not hold, whose vendor reports
#: the whole charge of each call under the ``direct`` arrangement.
GATEWAY = TierSelection(vendor="openrouter", model="anthropic/claude-opus-5")

#: A direct route the test price map does not hold, whose vendor reports no
#: charge.
UNPRICED_DIRECT = TierSelection(vendor="openai", model="gpt-5.6-luna")


def tiers_charged_directly() -> SimpleNamespace:
    """The one method of the tier config that :func:`consent.with_cap_label` reads."""
    return SimpleNamespace(
        charge_mode=lambda vendor: (
            ChargeMode.DIRECT if vendor_for(vendor).reports_charge else None
        )
    )


def unpriced() -> Estimate:
    return Estimate(label="unpriced", amount_usd=None, lines=())


def charged_node(charge, attempts=1):
    return NodeRun(
        node="judge",
        model=GATEWAY.route,
        requested_model=GATEWAY.route,
        duration_ms=10,
        attempts=attempts,
        reported_charge_usd=charge,
    )


class TestAChargedRoute:
    """A route with no price whose vendor reports each call's charge (#764)."""

    def test_a_route_that_reports_its_charge_makes_a_charged_estimate(self, priced):
        estimate = consent.with_cap_label(
            unpriced(), [GATEWAY], tiers_charged_directly()
        )

        assert estimate.label == "charged"
        assert "no estimate exists before the calls" in estimate.lines[-1]

    def test_a_route_that_reports_no_charge_stays_unpriced(self, priced):
        selections = [GATEWAY, UNPRICED_DIRECT]

        estimate = consent.with_cap_label(
            unpriced(), selections, tiers_charged_directly()
        )

        assert estimate.label == "unpriced"

    def test_a_stated_amount_stays_as_it_is(self, priced):
        """A real estimate keeps its label, whatever its routes report."""
        stated = Estimate(label="estimated", amount_usd=1.25, lines=("a line",))

        assert (
            consent.with_cap_label(stated, [GATEWAY], tiers_charged_directly())
            is stated
        )

    def test_a_priced_and_a_charged_route_make_a_charged_estimate(self, priced):
        """The note says how each of the two routes is counted."""
        priced_one = TierSelection(vendor="openai", model="gpt-5.6")

        estimate = consent.with_cap_label(
            unpriced(), [priced_one, GATEWAY], tiers_charged_directly()
        )

        assert estimate.label == "charged"
        assert "each call on openai/gpt-5.6 from the token usage" in estimate.lines[-1]
        assert f"each call on {GATEWAY.route} reports its charge" in estimate.lines[-1]

    def test_an_estimate_with_every_route_priced_is_capped(self, priced):
        priced_only = [TierSelection(vendor="openai", model="gpt-5.6")]

        estimate = consent.with_cap_label(
            unpriced(), priced_only, tiers_charged_directly()
        )

        assert estimate.label == "capped"

    def test_the_gate_takes_a_number_as_a_cap(self, priced, capsys):
        estimate = consent.with_cap_label(
            unpriced(), [GATEWAY], tiers_charged_directly()
        )

        assert gate(estimate, "1.50", ask=None) == pytest.approx(1.50)
        assert "No estimate exists before the calls" in capsys.readouterr().out
        assert gate(estimate, UNKNOWN_COST, ask=None) is None
        assert gate(estimate, None, lambda _: "$2.00") == pytest.approx(2.00)

    @pytest.mark.parametrize("amount", ["inf", "nan", "-1"])
    def test_the_gate_refuses_a_cap_that_is_not_money(self, priced, amount):
        estimate = consent.with_cap_label(
            unpriced(), [GATEWAY], tiers_charged_directly()
        )

        with pytest.raises(ConsentRefused, match="not an amount of money"):
            gate(estimate, amount, ask=None)

    def test_the_gate_refuses_a_number_for_a_route_that_reports_no_charge(self, priced):
        estimate = consent.with_cap_label(
            unpriced(), [UNPRICED_DIRECT], tiers_charged_directly()
        )

        with pytest.raises(ConsentRefused, match="answers nothing"):
            gate(estimate, "1.50", ask=None)

    def test_the_first_step_runs_on_the_cap_alone(self, priced):
        assert hold(1.0, [], ["c 1"], None, ran=0, unit="call") == 1.0

    def test_the_hold_stops_before_a_step_the_dearest_step_would_take_past_the_cap(
        self, priced
    ):
        steps = [[charged_node(0.30)], [charged_node(0.50)]]

        assert hold(1.30, steps, ["c 3"], None, ran=2, unit="call") == 1.30
        with pytest.raises(ConsentRefused, match="up to \\$0.50 for the next step"):
            hold(1.29, steps, ["c 3"], None, ran=2, unit="call")

    def test_a_served_build_with_no_price_is_priced_at_its_requested_route(
        self, priced
    ):
        """``price_calls`` falls back to the requested route, so such a run is
        priced from its tokens and needs no reported charge."""
        run = NodeRun(
            node="critic",
            model="openai/gpt-5.6-luna",
            requested_model="openai/gpt-5.6",
            duration_ms=10,
            usage=TokenUsage(prompt_tokens=0, completion_tokens=1000),
        )

        assert consent.spent([run]) > 0

    def test_a_retried_call_counts_its_charge_for_each_attempt(self, priced):
        assert consent.spent([charged_node(0.25, attempts=3)]) == pytest.approx(0.75)

    def test_a_call_that_reports_no_charge_stops_the_run(self, priced):
        with pytest.raises(ConsentRefused, match="reported no charge"):
            hold(5.0, [[charged_node(None)]], ["c 2"], None, ran=1, unit="call")


class TestACapOfZero:
    """A cap of $0 refuses at the gate, because the hold gives the first
    step no bound and so cannot keep that step inside $0."""

    @pytest.fixture(params=["charged", "capped"])
    def capped(self, request):
        if request.param == "charged":
            request.getfixturevalue("priced")
            return consent.with_cap_label(
                unpriced(), [GATEWAY], tiers_charged_directly()
            )
        return consent.replay_estimate(
            [TierSelection(vendor="anthropic", model="claude-sonnet-5")], None
        )

    @pytest.mark.parametrize("amount", ["0", "0.00", "-0"])
    def test_the_flag_refuses_a_cap_of_zero(self, capped, amount):
        with pytest.raises(ConsentRefused, match="nothing was spent"):
            gate(capped, amount, ask=None)

    @pytest.mark.parametrize("typed", ["0", "$0.00"])
    def test_a_typed_cap_of_zero_refuses(self, capped, typed):
        with pytest.raises(ConsentRefused, match="nothing was spent"):
            gate(capped, None, lambda _: typed)

    def test_the_smallest_positive_cap_still_caps(self, capped):
        assert gate(capped, "0.01", ask=None) == pytest.approx(0.01)


class TestAnAcceptanceOfZero:
    """An acceptance of $0 refuses at the gate on each label that takes a
    number, because the hold gives the first step no bound."""

    @pytest.fixture(params=["recorded", "estimated"])
    def free(self, request):
        return Estimate(label=request.param, amount_usd=0.0, lines=())

    @pytest.mark.parametrize("amount", ["0", "0.00", "-0"])
    def test_the_flag_refuses_zero_on_a_stated_estimate_of_zero(self, free, amount):
        with pytest.raises(ConsentRefused, match="nothing was spent"):
            gate(free, amount, ask=None)

    @pytest.mark.parametrize("typed", ["0.00", "$0.00"])
    def test_a_typed_zero_refuses_on_a_stated_estimate_of_zero(self, free, typed):
        with pytest.raises(ConsentRefused, match="cannot hold the first step"):
            gate(free, None, lambda _: typed)

    def test_an_amount_above_zero_accepts_a_stated_estimate_of_zero(self, free):
        assert gate(free, "0.01", ask=None) == pytest.approx(0.01)


#: Each merged Baseline whose every sweep has an ``unpriced`` list that names
#: a model, as the estimate reads the merged Baselines.
UNPRICED_BASELINES = sorted(
    directory.name
    for directory, manifest in consent._merged_baselines(REPO_ROOT)
    if all(sweep["cost"].get("unpriced") for sweep in manifest["sweeps"])
)


class TestAnUnpricedSweepRecordsNoCost:
    """A sweep whose ``unpriced`` list names a model gives no recorded
    actual, because ``actual_usd`` leaves out each call on that model."""

    def test_a_baseline_with_an_unpriced_sweep_is_not_a_recorded_number(
        self, tmp_path, priced
    ):
        directory = merged(tmp_path, "one", IDENTITY, actual=0.0)
        path = directory / "baseline.json"
        manifest = json.loads(path.read_text("utf-8"))
        manifest["sweeps"][0]["cost"]["unpriced"] = ["openai/gpt-5.6"]
        path.write_text(json.dumps(manifest), encoding="utf-8")

        estimate = consent.estimate(IDENTITY, ROUTES, TIER_NODES, tmp_path)

        assert estimate.label != "recorded"

    def test_the_tree_holds_a_sealed_unpriced_baseline(self):
        assert UNPRICED_BASELINES

    @pytest.mark.parametrize("name", UNPRICED_BASELINES)
    def test_a_sealed_unpriced_baseline_is_not_a_recorded_zero(self, name):
        directory = REPO_ROOT / "evals" / "baselines" / name
        manifest = json.loads((directory / "baseline.json").read_text("utf-8"))
        sweep = load_artifact(directory / manifest["sweeps"][0]["artifact"])
        identity = manifest["identity"]

        estimate = consent.estimate(
            identity,
            dict(identity["models"]),
            dict.fromkeys(sweep.block("node_usage"), "strong"),
            REPO_ROOT,
        )

        assert estimate.label != "recorded"
        assert estimate.amount_usd is None


class TestASweepOnAChargedRoute:
    """The sweep's own gate, through ``command_run``, with no provider."""

    class Stop(Exception):
        """Ends the sweep after the gate; the run is not what this tests."""

    def test_a_charged_sweep_refuses_a_cap_of_zero_before_the_run(
        self, monkeypatch, capsys, tmp_path
    ):
        monkeypatch.setenv("KATRA_MODEL_STRONG_VENDOR", "openrouter")
        monkeypatch.setenv("KATRA_MODEL_STRONG_MODEL", "anthropic/claude-opus-4.7")
        monkeypatch.setenv(charges_env_var_for("openrouter"), "direct")

        def stop(*_args, **_kwargs):
            raise self.Stop

        monkeypatch.setattr(run, "_run_mode", stop)
        argv = [
            "run",
            "--mode",
            "analysis",
            "--case",
            "01-payments-checkout",
            "--accept-cost",
            "0",
            "--out",
            str(tmp_path / "sweep.json"),
        ]

        assert run.main(argv) != 0
        assert "nothing was spent" in capsys.readouterr().err

    def test_a_charged_sweep_prints_its_label_and_takes_a_number(
        self, monkeypatch, capsys, tmp_path
    ):
        monkeypatch.setenv("KATRA_MODEL_STRONG_VENDOR", "openrouter")
        monkeypatch.setenv("KATRA_MODEL_STRONG_MODEL", "anthropic/claude-opus-4.7")
        monkeypatch.setenv(charges_env_var_for("openrouter"), "direct")

        def stop(*_args, **_kwargs):
            raise self.Stop

        monkeypatch.setattr(run, "_run_mode", stop)
        argv = [
            "run",
            "--mode",
            "analysis",
            "--case",
            "01-payments-checkout",
            "--accept-cost",
            "1.00",
            "--out",
            str(tmp_path / "sweep.json"),
        ]

        with pytest.raises(self.Stop):
            run.main(argv)

        printed = capsys.readouterr().out
        assert "[charged]" in printed
        assert "accepted $1.00 as a cap" in printed


class TestAReplayEstimate:
    """#2400: a one-node replay states no amount, and a typed amount caps it."""

    def test_a_priced_route_is_capped_and_takes_a_number(self, capsys):
        estimate = consent.replay_estimate(
            [TierSelection(vendor="anthropic", model="claude-sonnet-5")], None
        )

        assert estimate.label == "capped"
        assert gate(estimate, "12.50", ask=None) == pytest.approx(12.50)
        assert "as a cap" in capsys.readouterr().out

    def test_a_route_that_reports_its_charge_is_charged(self, priced):
        estimate = consent.replay_estimate([GATEWAY], tiers_charged_directly())

        assert estimate.label == "charged"

    def test_a_route_with_no_price_and_no_charge_takes_only_unknown(self, priced):
        estimate = consent.replay_estimate([UNPRICED_DIRECT], tiers_charged_directly())

        with pytest.raises(ConsentRefused, match="answers nothing"):
            gate(estimate, "1.50", ask=None)
        assert gate(estimate, UNKNOWN_COST, ask=None) is None

    def test_a_priced_call_with_no_usage_stops_the_run(self, priced):
        run = NodeRun(
            node="critic",
            model="openai/gpt-5.6",
            requested_model="openai/gpt-5.6",
            duration_ms=10,
        )

        with pytest.raises(ConsentRefused, match="reported no token usage"):
            consent.spent([run])

    def test_a_priced_call_with_a_usage_of_zero_tokens_stops_the_run(self, priced):
        """LiteLLM writes zeros for a response with no usage block."""
        run = node().model_copy(update={"usage": TokenUsage()})

        with pytest.raises(ConsentRefused, match="reported no token usage"):
            consent.spent([run])

    def test_an_idle_lane_that_sent_no_call_stops_nothing(self, priced):
        """An idle lane's row names its requested route but no served build
        and no usage: no call went out, so it costs nothing."""
        run = NodeRun(
            node="spoofing_lane",
            requested_model="openai/gpt-5.6",
            binding="strong",
            duration_ms=0,
        )

        assert consent.spent([run]) == 0

    def test_a_call_with_usage_and_no_served_build_is_priced(self, priced):
        """A call went out, so its usage counts at the requested route."""
        run = NodeRun(
            node="critic",
            requested_model="openai/gpt-5.6",
            duration_ms=10,
            usage=TokenUsage(prompt_tokens=0, completion_tokens=1000),
        )

        assert consent.spent([run]) > 0

    def test_a_call_with_usage_and_no_served_build_on_a_charged_route_counts_its_charge(
        self, priced
    ):
        """Both readers take the run as a call, so its missing charge stops the run."""
        run = NodeRun(
            node="judge",
            requested_model=GATEWAY.route,
            duration_ms=10,
            usage=TokenUsage(prompt_tokens=0, completion_tokens=1000),
        )

        with pytest.raises(ConsentRefused, match="reported no charge"):
            consent.spent([run])
        charged = run.model_copy(update={"reported_charge_usd": 0.25})
        assert consent.spent([charged]) == pytest.approx(0.25)

    def test_a_call_with_a_charge_and_no_served_build_counts_its_charge(self, priced):
        """A charge with no usage and no build still marks a call that went out."""
        run = NodeRun(
            node="judge",
            requested_model=GATEWAY.route,
            duration_ms=10,
            reported_charge_usd=0.25,
        )

        assert consent.spent([run]) == pytest.approx(0.25)


class TestASweepUnderACap:
    """The sweep loop on a priced route under a typed amount, with no provider
    and no hand to ask. One output token costs $8e-6, so a million cost $8."""

    def sweep(self, monkeypatch, outcomes, accepted, in_flight=1, no_estimate=True):
        """Run one extraction case for each entry of ``outcomes``: the output
        tokens of a case that finishes, or the error that the case raises."""
        cases = [SimpleNamespace(id=f"{index:02d}") for index in range(len(outcomes))]
        monkeypatch.setattr(modes, "select_frameworks", lambda *_: ("stride",))
        monkeypatch.setattr(
            modes,
            "build_eval_pipeline",
            lambda *_args, **_kwargs: SimpleNamespace(
                node_sampling={}, frameworks=("stride",)
            ),
        )
        monkeypatch.setattr(
            modes, "score_extraction", lambda *_: SimpleNamespace(to_json=dict)
        )
        monkeypatch.setattr(instruction, "collect", lambda _: {})
        monkeypatch.setattr(run, "provenance_of", lambda *_args, **_kwargs: None)
        ran = []

        async def one_extraction(case, pipeline):
            ran.append(case.id)
            outcome = outcomes[int(case.id)]
            if isinstance(outcome, Exception):
                raise outcome
            return modes.ExtractionResult(
                case_id=case.id,
                extracted=None,
                issues=(),
                node_runs=(node(completion=outcome),),
            )

        monkeypatch.setattr(modes, "run_extraction", one_extraction)
        mode_run = asyncio.run(
            run._run_mode(
                cases,
                "extraction",
                deployment=SimpleNamespace(
                    binding_of=None,
                    tiers=SimpleNamespace(bindings=(), version=1),
                    sampling=None,
                ),
                accepted=accepted,
                no_estimate=no_estimate,
                ask=None,
                only=(),
                in_flight=in_flight,
                signed=None,
                answers=None,
            )
        )
        return ran, mode_run

    def test_it_stops_when_the_spend_and_the_dearest_step_pass_the_cap(
        self, priced, monkeypatch, capsys
    ):
        """$8 and then $16 are spent, and $24 and $16 more pass $39.99."""
        outcomes = [1_000_000, 2_000_000, 1_000_000, 1_000_000]

        ran, mode_run = self.sweep(monkeypatch, outcomes, accepted=39.99)

        assert ran == ["00", "01"]
        assert mode_run.stopped_before == ("02", "03")
        printed = capsys.readouterr().out
        assert "$24.00 spent and up to $16.00 for the next step pass" in printed

    def test_it_runs_the_next_case_where_the_sum_equals_the_cap(
        self, priced, monkeypatch
    ):
        outcomes = [1_000_000, 2_000_000, 1_000_000, 1_000_000]

        ran, _ = self.sweep(monkeypatch, outcomes, accepted=40.00)

        assert ran == ["00", "01", "02"]

    def test_a_batch_is_one_step(self, priced, monkeypatch):
        """Two cases at once spend $16 before the first hold reads a spend."""
        ran, mode_run = self.sweep(monkeypatch, [1_000_000] * 5, 20.00, in_flight=2)

        assert ran == ["00", "01"]
        assert mode_run.stopped_before == ("02", "03", "04")

    def failed(self, *completions, each_call_reported=False):
        """A case that failed after nodes with these output tokens reported."""
        return modes.CaseFailure(
            modes.EvalRunError("refused"),
            [node(completion=tokens) for tokens in completions],
            each_call_reported=each_call_reported,
        )

    def test_a_case_that_failed_in_its_graph_counts_at_the_dearest_known_step(
        self, priced, monkeypatch
    ):
        """$8, then a failure that counts $8: with $8 more it passes $23.99."""
        outcomes = [1_000_000, self.failed(), 1_000_000]

        ran, _ = self.sweep(monkeypatch, outcomes, accepted=23.99)
        assert ran == ["00", "01"]

        ran, _ = self.sweep(monkeypatch, outcomes, accepted=24.00)
        assert ran == ["00", "01", "02"]

    def test_an_error_that_carries_no_node_run_counts_the_same(
        self, priced, monkeypatch
    ):
        outcomes = [1_000_000, modes.EvalRunError("refused"), 1_000_000]

        ran, _ = self.sweep(monkeypatch, outcomes, accepted=23.99)

        assert ran == ["00", "01"]

    def test_a_failed_case_above_the_dearest_known_step_counts_its_own_calls(
        self, priced, monkeypatch
    ):
        """$8, then $16 that reported: with $16 more it passes $39.99."""
        outcomes = [1_000_000, self.failed(2_000_000), 1_000_000]

        ran, _ = self.sweep(monkeypatch, outcomes, accepted=39.99)
        assert ran == ["00", "01"]

        ran, _ = self.sweep(monkeypatch, outcomes, accepted=40.00)
        assert ran == ["00", "01", "02"]

    def test_a_case_whose_each_call_reported_counts_its_own_calls(
        self, priced, monkeypatch
    ):
        """Its report failed, and each of its calls reported: $8, then $8 more."""
        outcomes = [self.failed(1_000_000, each_call_reported=True), 1_000_000]

        ran, _ = self.sweep(monkeypatch, outcomes, accepted=16.00)

        assert ran == ["00", "01"]

    @pytest.mark.parametrize("in_flight", [1, 2])
    def test_a_sweep_with_no_known_spend_stops(
        self, priced, monkeypatch, capsys, in_flight
    ):
        """No finished step bounds what the failed case spent, also where a
        case beside it finished."""
        outcomes = [self.failed(1_000), 1_000_000, 1_000_000]

        ran, mode_run = self.sweep(monkeypatch, outcomes, 1000.00, in_flight)

        assert ran == ["00", "01"][:in_flight]
        assert mode_run.stopped_before == ("00", "01", "02")[in_flight:]
        assert "holds a case where a model call failed" in capsys.readouterr().out

    def test_a_stated_estimate_counts_a_failed_case_at_its_reported_calls(
        self, priced, monkeypatch
    ):
        """The first case failed, and the sweep runs on."""
        outcomes = [self.failed(), 1_000_000]

        ran, _ = self.sweep(monkeypatch, outcomes, accepted=50.00, no_estimate=False)

        assert ran == ["00", "01"]
