"""The marks a report shows beside a judgement that code cannot prove (ADR
0157), end to end
through a scripted job, and the report's own checks of them on load."""

from __future__ import annotations

import json
import logging
from collections import Counter

import pytest

from katra import Report, graph
from katra.basis import unbased_attributes, unbased_controls
from katra.claims import ClaimSources
from katra.grounding import meaning_moved
from katra.jobs import Checkpoint, PipelineCompleted, Resumption
from katra.pipeline import _seeded_state
from katra.report_marks import (
    UNBASED_ATTRIBUTE,
    UNBASED_CONTROL,
    claim_sources,
    rest_only_lines,
    sources_line,
    unbased_attribute_line,
    unverified_line,
)
from katra.sources import DEFAULT_DESCRIPTION_LABEL, text_digest
from tests.factories import (
    DESCRIPTION_TEXT,
    claims_json,
    sample_proposal,
    valid_model,
)
from tests.factories import scripted_pipeline as build
from tests.source_tree import REPO_ROOT
from tests.test_framework_units import BASELINE_REPORTS
from tests.test_pipeline import block, happy_replies, job, run
from webapp.report_export import report_csv, report_markdown
from webapp.report_page import _marks_payload

SPOOFING = graph.Lane("stride", "spoofing").node_name
JOB_SOURCES = {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT}


def report_of(replies: dict[str, str]) -> Report:
    pipeline, _ = build(replies)
    outcome, _ = run(pipeline, job())
    assert isinstance(outcome, PipelineCompleted)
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
        _, _, held, _ = graph.paused_at(state)
        assert held == flags


class TestAValueNoSourceStates:
    """A stated ``technology`` or ``protocol`` whose cited Source shares no
    word with it, and that no Assumption covers, is a mark beside its
    attribute (:func:`~katra.basis.read_attributes`)."""

    def test_the_report_carries_each_flag_of_the_gate(self):
        report = report_of(happy_replies())
        expected = unbased_attributes(valid_model(), JOB_SOURCES)
        assert expected
        assert report.unbased_attributes == expected

    def test_the_markdown_export_shows_each_flag(self):
        report = report_of(happy_replies())
        text = report_markdown("Order Service", report, [])
        assert (
            f"protocol: HTTPS. {UNBASED_ATTRIBUTE}: none of https appears in"
            " System description." in text
        )

    def test_the_page_shows_each_flag_beside_its_attribute(self):
        report = report_of(happy_replies())
        [flag] = report.unbased_attributes
        assert {
            "element_id": flag.element_id,
            "attribute": "protocol",
            "line": unbased_attribute_line(flag),
        } in _marks_payload(report)["unbased"]

    def test_a_flag_on_a_value_the_model_does_not_state_fails_the_load(self):
        payload = report_of(happy_replies()).model_dump(mode="json")
        payload["unbased_attributes"][0]["value"] = "a value nobody wrote"
        with pytest.raises(ValueError, match="does not state"):
            Report.model_validate(payload)

    def test_a_flag_on_a_value_the_model_assumes_fails_the_load(self):
        payload = report_of(happy_replies()).model_dump(mode="json")
        flag = payload["unbased_attributes"][0]
        payload["system_model"]["assumptions"].append(
            {
                "assumption": "The login runs over HTTPS.",
                "element_id": flag["element_id"],
                "attribute": "protocol",
                "basis": "A browser login to a web app.",
            }
        )
        with pytest.raises(ValueError, match="one it assumes"):
            Report.model_validate(payload)

    def test_a_resumed_run_starts_from_the_flags_of_its_checkpoint(self):
        flags = unbased_attributes(valid_model(), JOB_SOURCES)
        record = job()
        held = Checkpoint(
            system_model=valid_model(), assertions=None, unbased_attributes=flags
        )
        record.resumption = Resumption(
            parent_id="parent", checkpoint=held, follow_up=False
        )
        seeded = _seeded_state(record)
        assert seeded[graph.STATE_UNBASED_ATTRIBUTES] == [
            flag.model_dump(mode="json") for flag in flags
        ]

    def test_a_head_only_drive_hands_its_flags_to_the_checkpoint(self):
        flags = unbased_attributes(valid_model(), JOB_SOURCES)
        state = {
            graph.STATE_VALID_MODEL: valid_model().model_dump(mode="json"),
            graph.STATE_UNBASED_ATTRIBUTES: [
                flag.model_dump(mode="json") for flag in flags
            ],
        }
        *_, held = graph.paused_at(state)
        assert held == flags

    def test_each_job_logs_two_counts_and_no_submitted_text(self, caplog):
        with caplog.at_level(logging.INFO, logger="katra.graph"):
            report_of(happy_replies())
        [line] = [
            record.getMessage()
            for record in caplog.records
            if "stated-attribute source check" in record.getMessage()
        ]
        assert line == "stated-attribute source check read 4 values and marked 1"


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


class TestAQuoteThatFailsItsCheck:
    """A quote the check does not find leaves the claim's grounds, and its
    mark keeps the words and the Source it named."""

    INVENTED = "we never got round to MFA"

    def report(self) -> Report:
        proposal = sample_proposal(
            "S-01",
            "spoofing",
            quotes=[
                {"text": self.INVENTED, "source_label": DEFAULT_DESCRIPTION_LABEL},
                {
                    "text": "Customers log in to the web app",
                    "source_label": DEFAULT_DESCRIPTION_LABEL,
                },
            ],
        )
        return report_of(happy_replies() | {SPOOFING: claims_json(proposal)})

    def test_the_quote_leaves_the_grounds_and_the_mark_keeps_it(self):
        found = block(self.report())
        [claim] = found.claims
        assert self.INVENTED not in [ground.text for ground in claim.grounds]
        assert [
            (mark.claim_id, mark.text, mark.source_label)
            for mark in found.unverified_grounds
        ] == [("S-01", self.INVENTED, DEFAULT_DESCRIPTION_LABEL)]

    def test_the_exports_show_the_mark_beside_the_claim(self):
        report = self.report()
        [mark] = block(report).unverified_grounds
        line = unverified_line(mark)
        assert f"  - {line}" in report_markdown("Order Service", report, [])
        assert line in report_csv(report, [])

    def test_an_archived_block_reads_in_today_s_shape(self):
        """A block written before schema 4.2 kept the quote in the grounds and
        held its index. The load removes the quote and copies it into the
        mark, and moves each repaired quote's index to its new place."""
        archived = json.loads(ARCHIVED.read_text(encoding="utf-8"))
        [raw] = archived["analyses"]
        [old] = raw["unverified_grounds"]
        claim = next(one for one in raw["claims"] if one["id"] == old["claim_id"])
        refused, after = claim["grounds"][old["index"] : old["index"] + 2]
        raw["repaired_quotes"] = [
            {
                "claim_id": claim["id"],
                "index": old["index"] + 1,
                "written": "the agent's words",
                "similarity": 0.9,
                "moved": list(meaning_moved("the agent's words", after["text"])),
                "scan_complete": True,
            }
        ]

        [found] = Report.model_validate(archived).analyses

        [mark] = found.unverified_grounds
        kept = next(one for one in found.claims if one.id == old["claim_id"])
        assert (mark.text, mark.source_label) == (
            refused["text"],
            refused["source_label"],
        )
        assert len(kept.grounds) == len(claim["grounds"]) - 1
        assert not any(mark.copies(ground) for ground in kept.grounds)
        [repair] = found.repaired_quotes
        assert kept.grounds[repair.index].text == after["text"]


#: A tracked Baseline report whose block holds a quote that failed its check,
#: in the shape of schema 3.0.
ARCHIVED = (
    REPO_ROOT
    / "evals/baselines/d4edd64-gpt-5.6-terra-fd1c49af/mstarks01-ab5d72fb.reports"
    / "08-sso-identity-broker.report.json"
)


def test_the_tracked_baselines_show_each_mark_at_its_measured_rate_or_below():
    """Honest reports keep each mark rare: at most 1.5% of a framework's
    claims lose a quote, and at most 1% of the reports carry a stated control
    that no word of its Source states (#2508 measured 1.5% and 2 of 298)."""
    texts = {
        text_digest(text): text
        for path in (REPO_ROOT / "evals/corpus").rglob("*")
        if path.is_file() and path.suffix in {".md", ".txt", ".vtt", ".mmd"}
        for text in [path.read_text(encoding="utf-8", errors="replace")]
    }
    claims: Counter[str] = Counter()
    refused: Counter[str] = Counter()
    reports = flagged = 0
    for path in sorted((REPO_ROOT / "evals/baselines").rglob("*.report.json")):
        report = Report.model_validate_json(path.read_text(encoding="utf-8"))
        sources = {ref.label: texts.get(ref.sha256) for ref in report.input.sources}
        if all(sources.values()):
            reports += 1
            flagged += bool(unbased_controls(report.system_model, sources))
        for found in report.analyses:
            claims[found.framework] += len(found.all_claims())
            refused[found.framework] += len(
                {mark.claim_id for mark in found.unverified_grounds}
            )
    assert reports and claims
    assert flagged <= reports / 100
    for framework, count in claims.items():
        assert refused[framework] <= count * 0.015, framework


@pytest.mark.parametrize(
    "broken",
    [
        {"claim_id": "S-99", "index": 0, "reason": "r"},
        {"claim_id": "S-02", "index": 99, "reason": "r"},
        {"claim_id": "S-02", "index": 4, "reason": "r"},
    ],
    ids=["no-claim", "past-the-grounds", "not-a-quote"],
)
def test_an_archived_mark_that_names_no_quote_fails_the_load(broken):
    """The archive reader refuses a mark it cannot place, as a load issue."""
    archived = json.loads(ARCHIVED.read_text(encoding="utf-8"))
    archived["analyses"][0]["unverified_grounds"].append(broken)
    with pytest.raises(ValueError, match="unverified ground"):
        Report.model_validate(archived)


def test_an_archived_block_of_an_unreadable_shape_fails_the_load():
    """A mark list that is not a list is a load issue, never a crash."""
    archived = json.loads(ARCHIVED.read_text(encoding="utf-8"))
    archived["analyses"][0]["unverified_grounds"].append(
        {"claim_id": "S-02", "index": 0, "reason": "r"}
    )
    [claim] = [one for one in archived["analyses"][0]["claims"] if one["id"] == "S-02"]
    claim["grounds"] = {"0": "not a list"}
    with pytest.raises(ValueError, match="unverified ground"):
        Report.model_validate(archived)


#: The tracked report files that hold a block in the shape before schema
#: 4.2: an ``UnverifiedGround`` with an ``index``, and the refused quote still
#: in the claim's grounds. These are the tracked reports that need
#: :meth:`~katra.claims.FrameworkAnalysis._archived_unverified` to load. When
#: this set is empty, remove each site that serves the pre-4.2 shape (search
#: for "before schema 4.2", "before 4.2" and "_archived_unverified"), this set
#: and this test.
OLD_SHAPE_REPORTS = frozenset(
    {
        (
            "evals/baselines/2198870-gpt-5.6-terra-6cd39a95/mstarks01-e5d71171.reports"
            "/11-sparse-shift-scheduling.report.json"
        ),
        (
            "evals/baselines/d4edd64-gpt-5.6-terra-fd1c49af/mstarks01-ab5d72fb.reports"
            "/08-sso-identity-broker.report.json"
        ),
        "evals/experiments/QA-2026-10-11-01/analysis.report.json",
        "evals/experiments/QA-2026-10-11-01/e2e.report.json",
    }
)


def test_the_old_mark_shape_is_held_by_exactly_the_named_reports():
    """Each tracked report under ``evals/`` that holds an indexed mark is
    named in :data:`OLD_SHAPE_REPORTS`, and each named report still holds
    one. An empty set means the pre-4.2 readers have no file left to read."""
    reports = [
        *BASELINE_REPORTS,
        *sorted((REPO_ROOT / "evals/experiments").rglob("*.report.json")),
    ]
    held = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in reports
        if any(
            "index" in mark
            for block in json.loads(path.read_text(encoding="utf-8"))["analyses"]
            for mark in block.get("unverified_grounds") or ()
        )
    }
    assert held == OLD_SHAPE_REPORTS, (
        f"tracked reports in the pre-4.2 shape: {sorted(held)}; named:"
        f" {sorted(OLD_SHAPE_REPORTS)}. Name each file that holds it, and"
        " drop each file that no longer does."
    )
    assert held, (
        "no tracked report holds the pre-4.2 shape: remove each site that serves"
        ' it (search for "before schema 4.2", "before 4.2" and'
        ' "_archived_unverified"), OLD_SHAPE_REPORTS and this test'
    )
