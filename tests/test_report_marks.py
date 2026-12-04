"""The marks a report shows beside a thin judgement (ADR 0156), end to end
through a scripted job, and the report's own checks of them on load."""

from __future__ import annotations

import pytest

from katra import Report, graph
from katra.basis import unbased_controls
from katra.claims import ClaimSources
from katra.jobs import Checkpoint, Resumption
from katra.pipeline import _seeded_state
from katra.report_marks import (
    UNBASED_CONTROL,
    claim_sources,
    rest_only_lines,
    sources_line,
)
from katra.sources import DEFAULT_DESCRIPTION_LABEL
from tests.factories import (
    DESCRIPTION_TEXT,
    claims_json,
    sample_proposal,
    valid_model,
)
from tests.factories import scripted_pipeline as build
from tests.test_pipeline import block, happy_replies, job, run
from webapp.report_export import report_csv, report_markdown

SPOOFING = graph.Lane("stride", "spoofing").node_name


def report_of(replies: dict[str, str]) -> Report:
    pipeline, _ = build(replies)
    outcome, _ = run(pipeline, job())
    return outcome.report


class TestAControlNoSourceStates:
    """A stated control whose cited Source shares no word with it is a mark
    beside its attribute (:func:`~katra.basis.unbased_controls`)."""

    def test_the_report_carries_each_flag_of_the_gate(self):
        report = report_of(happy_replies())
        expected = unbased_controls(
            valid_model(), {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT}
        )
        assert expected
        assert report.unbased_controls == expected

    def test_the_markdown_export_shows_each_flag(self):
        report = report_of(happy_replies())
        text = report_markdown("Order Service", report, [])
        assert (
            f"{UNBASED_CONTROL}: none of tls, 1.3 appears in System description."
            in (text)
        )

    def test_a_flag_on_a_value_the_model_does_not_state_fails_the_load(self):
        report = report_of(happy_replies())
        payload = report.model_dump(mode="json")
        payload["unbased_controls"][0]["value"] = "a value nobody wrote"
        with pytest.raises(ValueError, match="does not state"):
            Report.model_validate(payload)

    def test_a_resumed_run_starts_from_the_flags_of_its_checkpoint(self):
        flags = unbased_controls(
            valid_model(), {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT}
        )
        record = job()
        held = Checkpoint(
            system_model=valid_model(), assertions=None, unbased_controls=flags
        )
        record.resumption = Resumption(
            parent_id="parent", checkpoint=held, follow_up=False
        )
        seeded = _seeded_state(record)
        assert seeded[graph.STATE_UNBASED_CONTROLS] == [
            flag.model_dump(mode="json") for flag in flags
        ]

    def test_a_head_only_drive_hands_its_flags_to_the_checkpoint(self):
        flags = unbased_controls(
            valid_model(), {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT}
        )
        state = {
            graph.STATE_VALID_MODEL: valid_model().model_dump(mode="json"),
            graph.STATE_UNBASED_CONTROLS: [
                flag.model_dump(mode="json") for flag in flags
            ],
        }
        _, _, held = graph.paused_at(state)
        assert held == flags


class TestTheSourcesOfEachClaim:
    """Each claim says which Sources it rests on, and each Source that some
    findings rest on alone gets one line. Neither is a warning."""

    def test_a_quote_names_its_source(self):
        report = report_of(happy_replies())
        assert block(report).claim_sources == [
            ClaimSources(claim_id="S-01", quoted=[DEFAULT_DESCRIPTION_LABEL], cited=[])
        ]

    def test_a_claim_with_no_quote_names_the_source_of_its_cited_element(self):
        proposal = sample_proposal("S-01", "spoofing", quotes=[])
        report = report_of(happy_replies() | {SPOOFING: claims_json(proposal)})
        [sources] = block(report).claim_sources
        assert (sources.quoted, sources.cited) == ([], [DEFAULT_DESCRIPTION_LABEL])
        assert sources_line(sources) == (
            f"Based on: element cited from {DEFAULT_DESCRIPTION_LABEL}"
        )

    def test_each_source_some_findings_rest_on_alone_gets_one_line(self):
        report = report_of(happy_replies())
        found = block(report)
        assert rest_only_lines(found.claims, found.claim_sources) == [
            f"1 finding rests only on {DEFAULT_DESCRIPTION_LABEL}"
        ]

    def test_the_exports_show_the_line_of_each_claim(self):
        report = report_of(happy_replies())
        line = f"Based on: {DEFAULT_DESCRIPTION_LABEL}"
        assert f"  - {line}" in report_markdown("Order Service", report, [])
        assert line in report_csv(report, [])

    def test_sources_the_grounds_do_not_give_fail_the_load(self):
        report = report_of(happy_replies())
        payload = report.model_dump(mode="json")
        payload["analyses"][0]["claim_sources"][0]["quoted"] = ["Another source"]
        with pytest.raises(ValueError, match="claim_sources"):
            Report.model_validate(payload)

    def test_the_reader_is_the_one_the_assembly_ran(self):
        report = report_of(happy_replies())
        found = block(report)
        assert found.claim_sources == claim_sources(
            found.all_claims(), report.system_model, report.assertion_catalog
        )
