"""Per-owner and global consumption budgets over a rolling window (#503)."""

from __future__ import annotations

import pytest

from katra.budgets import (
    estimate,
    llm_calls_for,
    measured_tokens,
    spent_tokens,
    tokens_of,
    widest_llm_calls,
)
from katra.compact import COMPACT_FORMAT, FULL_FORMAT
from katra.critic_round import MAX_CRITIC_BATCHES
from katra.frameworks import PACKAGES, lane_calls
from katra.jobs import Admission
from katra.report import (
    FrameworkSelection,
    NodeRun,
    Report,
    TokenUsage,
)
from katra.sections import assert_calls, extract_calls
from katra.sources import Source, render_sources
from tests.factories import sample_report
from tests.test_job_store import new_record


def metered_node(total: int) -> NodeRun:
    """One node execution the provider metered at ``total`` tokens."""
    return NodeRun(
        node="extract",
        duration_ms=10,
        usage=TokenUsage(prompt_tokens=total, total_tokens=total),
    )


def report_measuring(total: int) -> Report:
    """A complete report whose node runs measure ``total`` tokens between them."""
    return sample_report().model_copy(update={"nodes": [metered_node(total)]})


#: The most ``extract`` calls on the ``full`` transport (ADRs 0173, 0174).
FULL_CALLS = extract_calls(FULL_FORMAT)
#: The most ``assert`` calls on the ``full`` transport (ADR 0174).
ASSERT_CALLS = assert_calls(FULL_FORMAT)


class TestTheEstimate:
    def test_it_counts_every_call_the_selection_implies(self):
        # Derived from PACKAGES, so a framework registered tomorrow moves it
        # with no edit here -- the reason widest_fan_out() exists.
        one = [FrameworkSelection(name="stride", options={})]
        stride = PACKAGES["stride"]
        expected = (
            FULL_CALLS
            + 2
            + len(stride.lanes) * lane_calls(stride)
            + 2 * MAX_CRITIC_BATCHES
        )
        assert llm_calls_for(one, FULL_CALLS, 1) == expected

    def test_the_widest_job_counts_each_node_and_each_review_batch(self):
        """Held against the built graph, not a number: the count has one call
        for each LLM node of the widest job, the ``assert`` node included,
        and its most calls for each node in batches: each critic node, each
        re-ask node, each lane of a package with target batches, and
        ``extract``."""
        from katra.graph import batched_nodes
        from tests.factories import scripted_pipeline

        _, models = scripted_pipeline(
            {}, frameworks=tuple(PACKAGES), assertions=True, capability_reader=True
        )
        batched = batched_nodes(FULL_FORMAT)
        assert set(batched) <= set(models)
        assert widest_llm_calls(FULL_CALLS, ASSERT_CALLS) == (
            len(models) - len(batched) + sum(node.calls for node in batched.values())
        )

    def test_a_compact_deployment_reserves_one_extract_call(self):
        """The count follows the transport: ``extract`` answers in batches
        only on ``full``, so ``compact-v4`` counts one call for it."""
        from tests.factories import scripted_pipeline

        selection = [FrameworkSelection(name="stride", options={})]
        compact, _ = scripted_pipeline({}, extraction_format=COMPACT_FORMAT)
        full, _ = scripted_pipeline({})
        on_compact = compact.prompt_bounds.calls_of("extract")
        on_full = full.prompt_bounds.calls_of("extract")

        assert (on_compact, on_full) == (1, FULL_CALLS)
        assert extract_calls(COMPACT_FORMAT) == on_compact
        assert extract_calls(FULL_FORMAT) == on_full
        assert widest_llm_calls(on_full, 1) - widest_llm_calls(on_compact, 1) == (
            FULL_CALLS - 1
        )
        assert estimate(1_000, selection, 0, on_full, 1) - estimate(
            1_000, selection, 0, on_compact, 1
        ) == tokens_of(1_000 * (FULL_CALLS - 1))

    def test_naming_two_frameworks_costs_both(self):
        one = [FrameworkSelection(name="stride", options={})]
        both = [
            FrameworkSelection(name="stride", options={}),
            FrameworkSelection(name="asvs", options={}),
        ]
        assert llm_calls_for(both, FULL_CALLS, 1) > llm_calls_for(one, FULL_CALLS, 1)

    def test_a_longer_submission_reserves_more(self):
        selection = [FrameworkSelection(name="stride", options={})]
        small = render_sources([Source.description("one two three")])
        large = render_sources([Source.description(" ".join(["word"] * 500))])
        assert estimate(len(large), selection, 0, FULL_CALLS, 1) > estimate(
            len(small), selection, 0, FULL_CALLS, 1
        )

    def test_it_over_counts_rather_than_under(self):
        # A bound that must hold before anything is spent has to err upward: the
        # alternative is a gate that admits a job it cannot afford and finds out
        # at node nine.
        selection = [FrameworkSelection(name="stride", options={})]
        assert estimate(1_000, selection, 0, FULL_CALLS, 1) > 1_000

    def test_text_without_whitespace_reserves_by_its_size(self):
        # A tokenizer meters a whitespace-free blob near one token per byte, so
        # an estimate that counted words would admit it for almost nothing.
        selection = [FrameworkSelection(name="stride", options={})]
        dense = render_sources([Source.description("aZ9!@#" * 1666 + "aZ9!")])
        assert estimate(len(dense.encode()), selection, 0, FULL_CALLS, 1) >= tokens_of(
            10_000 * llm_calls_for(selection, FULL_CALLS, 1)
        )

    def test_each_instruction_byte_is_reserved(self):
        selection = [FrameworkSelection(name="stride", options={})]
        assert estimate(100, selection, 5_000, FULL_CALLS, 1) == tokens_of(
            100 * llm_calls_for(selection, FULL_CALLS, 1) + 5_000
        )


class TestReconciliation:
    def test_a_live_job_charges_its_reservation(self):
        assert spent_tokens([(500, None)]) == 500

    def test_a_finished_job_charges_what_it_measured(self):
        assert spent_tokens([(500, 120)]) == 120

    def test_a_measurement_may_exceed_its_reservation(self):
        # The estimate is not a cap on the run, only on admission. A job that
        # cost more than expected charges what it cost.
        assert spent_tokens([(100, 900)]) == 900

    def test_nothing_accumulates_so_nothing_double_counts(self):
        # The window total is a scan over records, so re-reading it cannot add a
        # job twice and cannot fall below zero however a job ended.
        charges = [(500, None), (500, 0), (200, 50)]
        assert spent_tokens(charges) == spent_tokens(charges) == 550

    def test_an_unmetered_run_settles_to_zero_not_to_its_reservation(self):
        # Leaving the reservation standing would charge a caller forever for a
        # job whose cost nobody knows, since a terminal job never reports again.
        unmetered = [NodeRun(node="extract", duration_ms=10)] * 2
        assert measured_tokens(unmetered) == 0

    def test_a_terminal_transition_settles_what_the_run_measured(self):
        rec = new_record(reserved=900)
        assert rec.measured_tokens is None
        rec.transition("running")
        assert rec.measured_tokens is None, "a running job still holds its reservation"
        rec.unreported_nodes = [metered_node(120)]
        rec.transition("rejected")
        assert rec.measured_tokens == 120

    @pytest.mark.parametrize("terminal", ["completed", "rejected"])
    def test_every_measured_terminal_state_settles(self, terminal):
        # transition() is the single funnel, so no path that has a measurement
        # can forget to apply it.
        rec = new_record(reserved=900)
        rec.transition("running")
        rec.unreported_nodes = [metered_node(70)]
        if terminal == "completed":
            rec.report = report_measuring(70)
        rec.transition(terminal)
        assert rec.measured_tokens == 70

    def test_a_job_nothing_measured_keeps_its_reservation(self):
        # The gap this closes. A job killed on the deadline has already paid for
        # every node it reached, so settling it to zero would free the whole
        # estimate and make the token budget a bound any failing job clears.
        rec = new_record(reserved=900)
        rec.transition("running")
        rec.transition("failed")
        assert rec.measured_tokens is None
        assert spent_tokens([(rec.reserved_tokens, rec.measured_tokens)]) == 900

    def test_a_job_that_never_ran_settles_to_zero(self):
        # A queued job that fails before it starts ran no model, so its
        # reservation goes (ADR 0142).
        rec = new_record(reserved=900)
        rec.transition("failed")
        assert rec.measured_tokens == 0

    def test_a_rejected_job_still_pays_for_the_nodes_that_ran(self):
        # Extraction and repair ran before the validity gate refused their
        # output. A rejection is the submitter's fault and still costs tokens.
        rec = new_record(reserved=900)
        rec.transition("running")
        rec.unreported_nodes = [metered_node(40), metered_node(35)]
        rec.transition("rejected")
        assert rec.measured_tokens == 75


def test_the_admission_result_carries_no_other_subjects_activity():
    """Every field on `Admission` but one describes the caller.

    `global_tokens` is the exception, is the only one, and is what the API
    withholds from the response and puts in the operator's log instead.
    `waits` says only that every place of the install limit is held, which
    names no caller and no count (ADR 0142).
    """
    fields = set(Admission.__dataclass_fields__)
    assert fields == {
        "outcome",
        "active",
        "owner_tokens",
        "global_tokens",
        "waits",
        "ceiling",
        "max_owner_tokens",
    }


def test_a_report_settles_to_what_its_nodes_measured():
    from katra.report import NodeRun

    usages = [
        TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        TokenUsage(prompt_tokens=20, completion_tokens=5, total_tokens=25),
        None,
    ]
    runs = [NodeRun(node=f"n{i}", duration_ms=1, usage=u) for i, u in enumerate(usages)]
    assert measured_tokens(runs) == 40


def test_a_retried_node_is_charged_the_prompt_it_sent_each_failed_attempt():
    # The provider meters only the attempt that answered, so the two that
    # failed before it are settled at the prompt they carried: 15 + 2 * 10.
    from katra.report import NodeRun

    usage = TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    retried = NodeRun(node="n", duration_ms=1, usage=usage, attempts=3)
    assert measured_tokens([retried]) == 35
    assert measured_tokens([NodeRun(node="n", duration_ms=1, attempts=3)]) == 0


def test_each_override_takes_the_range_of_the_setting_it_replaces():
    """A Limit Override admits the values that its Deployment Setting admits
    (ADR 0142), so no override holds a value the install could not."""
    from katra.budgets import LimitOverride
    from katra.resilience import numeric_bounds

    replaced = {
        "max_jobs_per_window": "max_jobs_per_window",
        "max_tokens_per_window": "max_tokens_per_window",
        "max_running_jobs": "max_active_jobs",
    }
    schema = LimitOverride.model_json_schema()["properties"]
    for field, setting in replaced.items():
        [held] = [shape for shape in schema[field]["anyOf"] if shape["type"] != "null"]
        least, _, most = numeric_bounds(setting)
        assert (held["minimum"], held["maximum"]) == (least, most), field
