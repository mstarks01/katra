"""The fan-in accounting: each proposal a lane emitted, given its fate.

The fixtures run the shipped fan-in. Each negative fixture has a valid
neighbour that stays accounted.
"""

from __future__ import annotations

import json

import pytest

from evals.harness import fan_in_accounting
from evals.harness.artifact import load_artifact
from evals.harness.bundle import reports_dir
from evals.harness.run import main
from katra.candidates import CandidateSet
from katra.claims import QuoteCandidate
from katra.fan_in import fan_in
from katra.frameworks import PACKAGES, TEXT_PACKAGES, schemas_for
from katra.frameworks.requirement import RequirementProposal
from katra.graph_api import RecordGraph
from katra.report import Report
from katra.target_batches import joined_proposals
from tests.factories import sample_proposal, valid_model
from tests.test_evals_descendants import archive  # noqa: F401  (fixture)
from tests.test_evals_run_grounds import case  # noqa: F401  (fixture)
from tests.test_fan_in import CROSSING, LABEL, SOURCES, batches

STRIDE = PACKAGES["stride"]

ASVS = PACKAGES["asvs"]


def _accounted(stride_batches, sources=SOURCES):
    merged = fan_in(
        stride_batches, STRIDE, RecordGraph.of_projected(valid_model(), None), sources
    )
    return fan_in_accounting.account("case", stride_batches, STRIDE, merged, ())


def test_every_package_has_a_stored_batch_type():
    assert set(fan_in_accounting.ARCHIVED_BATCHES) == set(TEXT_PACKAGES)
    for name, batch in fan_in_accounting.ARCHIVED_BATCHES.items():
        assert issubclass(batch, schemas_for(name).proposals)


def test_two_drafts_an_agent_numbered_alike_are_two_drafts():
    row = _accounted(
        batches(
            spoofing=[sample_proposal("S-01"), sample_proposal("S-01")],
            tampering=[sample_proposal("T-01", "tampering")],
        )
    )

    assert sorted(row.proposals) == ["S-01", "S-02", "T-01"]
    assert row.kept == ("S-01", "S-02", "T-01")
    assert row.dropped == ()
    assert (row.unexplained, row.accounted) == ((), 3)


def test_a_proposal_the_target_batch_join_dropped_is_accounted():
    """A proposal that the join of a lane's target batches dropped is a
    proposal the lane emitted, and its mark is its fate."""
    stride_batches = batches(spoofing=[sample_proposal("S-01")])
    merged = fan_in(
        stride_batches, STRIDE, RecordGraph.of_projected(valid_model(), None), SOURCES
    )
    (stray,) = joined_proposals(
        "stride",
        "spoofing",
        [("entity:customer",), ("process:web-app",)],
        [[{"title": "other", "affected_element_ids": ["process:web-app"]}], []],
        CandidateSet(lane="spoofing"),
    )[1]

    row = fan_in_accounting.account("case", stride_batches, STRIDE, merged, [stray])

    assert sorted(row.proposals) == sorted(["S-01", stray.claim_id])
    assert (stray.claim_id, stray.reason) in row.dropped
    assert row.unexplained == ()


def test_an_invalid_proposal_is_dropped_and_its_neighbour_kept():
    valid = sample_proposal("S-01").model_dump(mode="json")
    stored = {"spoofing": {"claims": [valid, {**valid, "title": ""}]}}
    lanes = {
        lane: schemas_for("stride").proposals.model_validate(raw)
        for lane, raw in stored.items()
    }

    row = _accounted(lanes)

    assert row.kept == ("S-01",)
    [(claim_id, reason)] = row.dropped
    assert claim_id == "stride:spoofing:proposal-1" and reason.startswith(
        "fails the proposal schema at title"
    )
    assert (row.unexplained, row.accounted) == ((), 2)


def test_a_draft_with_one_invented_reference_beside_a_real_one_is_kept():
    proposal = sample_proposal(
        "S-01", evidence_refs=[CROSSING, "crossing:flow:not-a-flow-in-this-model"]
    )

    row = _accounted(batches(spoofing=[proposal]))

    assert (row.kept, row.dropped, row.unexplained) == (("S-01",), (), ())


def test_a_lone_quote_on_a_source_the_job_lacks_drops_its_draft_only():
    lone = sample_proposal(
        "S-02",
        quotes=[{"text": "log in to the web app", "source_label": "no-such-source"}],
        evidence_refs=[],
    )

    row = _accounted(batches(spoofing=[sample_proposal("S-01"), lone]))

    assert row.kept == ("S-01",)
    [(claim_id, reason)] = row.dropped
    assert claim_id == "S-02" and "no-such-source" in reason
    assert row.unexplained == ()


def test_checked_quotes_count_as_verified_repaired_or_refused_never_unchecked():
    proposal = sample_proposal(
        "S-01",
        quotes=[
            {"text": "Customers log in to the web app", "source_label": LABEL},
            {"text": "a sentence the submitter never wrote", "source_label": LABEL},
        ],
        evidence_refs=[CROSSING],
    )

    row = _accounted(batches(spoofing=[proposal]))

    assert (
        row.quotes_verified,
        row.quotes_repaired,
        row.quotes_refused,
        row.quotes_unchecked,
    ) == (1, 0, 1, 0)


def test_a_quote_the_fan_in_did_not_check_is_unchecked_not_verified():
    proposal = sample_proposal(
        "S-01",
        quotes=[{"text": "invented source statement", "source_label": LABEL}],
        evidence_refs=[],
    )

    row = _accounted(batches(spoofing=[proposal]), sources={})

    assert row.kept == ("S-01",)
    assert (
        row.quotes_verified,
        row.quotes_repaired,
        row.quotes_refused,
        row.quotes_unchecked,
    ) == (0, 0, 0, 1)


def test_an_empty_batch_has_nothing_to_account():
    row = _accounted(batches(spoofing=[]))

    assert (row.proposals, row.kept, row.dropped, row.unexplained) == ((), (), (), ())


def test_a_deferred_proposal_is_accounted():
    lane = "encoding-and-sanitization"
    proposal = RequirementProposal(
        title="t",
        description="d",
        requirement="2.4",
        needs_evidence="code",
        direction="question",
        quotes=[QuoteCandidate(text="Shoppers sign in", source_label="note")],
    )
    stored = {lane: schemas_for("asvs").proposals(claims=[proposal])}
    merged = fan_in(stored, ASVS, RecordGraph.of_projected(valid_model(), None), {})

    row = fan_in_accounting.account("case", stored, ASVS, merged, ())

    assert row.deferred == ("v5.0.0-1.2.4",)
    assert (row.kept, row.unexplained, row.accounted) == ((), (), 1)


def test_a_proposal_the_output_loses_is_unexplained():
    stored = batches(
        spoofing=[sample_proposal("S-01")],
        tampering=[sample_proposal("T-01", "tampering")],
    )
    merged = fan_in(
        stored, STRIDE, RecordGraph.of_projected(valid_model(), None), SOURCES
    )
    lost = merged._replace(drafts=merged.drafts[1:])

    row = fan_in_accounting.account("case", stored, STRIDE, lost, ())

    assert row.unexplained == ("S-01",)
    assert row.kept == ("T-01",) and row.accounted == 1


def test_an_output_no_proposal_carries_is_extra():
    stored = batches(spoofing=[sample_proposal("S-01")])
    merged = fan_in(
        stored, STRIDE, RecordGraph.of_projected(valid_model(), None), SOURCES
    )
    extra = merged.drafts[0].model_copy(update={"id": "S-07"})
    grown = merged._replace(drafts=[*merged.drafts, extra])

    row = fan_in_accounting.account("case", stored, STRIDE, grown, ())

    assert (row.unexplained, row.extra, row.accounted) == ((), ("S-07",), 1)


def test_a_second_copy_of_a_kept_id_is_extra_and_its_proposal_accounted():
    stored = batches(
        spoofing=[sample_proposal("S-01")],
        tampering=[sample_proposal("T-01", "tampering")],
    )
    merged = fan_in(
        stored, STRIDE, RecordGraph.of_projected(valid_model(), None), SOURCES
    )
    doubled = merged._replace(drafts=[*merged.drafts, merged.drafts[0]])

    row = fan_in_accounting.account("case", stored, STRIDE, doubled, ())

    assert (row.unexplained, row.extra, row.accounted) == ((), ("S-01",), 2)


def test_an_archive_accounts_for_every_proposal(archive, case):  # noqa: F811
    sweep = fan_in_accounting.replay_artifact(load_artifact(archive), [case])

    (row,) = sweep.rows
    assert row.incompatible == "" and row.proposals
    assert row.accounted == len(row.proposals)
    assert row.unexplained == ()


def test_the_replay_reads_the_graph_that_the_report_gives(
    archive,  # noqa: F811
    case,  # noqa: F811
    monkeypatch,
):
    """The fan-in replay reads the graph that ``Report.graph`` gives for the
    stored Report, and builds no graph of its record."""
    given: list[object] = []
    read: list[object] = []
    graph = Report.graph

    def recorded(report):
        given.append(graph(report))
        return given[-1]

    def replayed(batches, package, held, *args, **kwargs):
        read.append(held)
        return fan_in(batches, package, held, *args, **kwargs)

    monkeypatch.setattr(Report, "graph", recorded)
    monkeypatch.setattr(fan_in_accounting, "fan_in", replayed)

    fan_in_accounting.replay_artifact(load_artifact(archive), [case])

    assert read
    assert all(any(held is one for one in given) for held in read)


def test_an_archive_whose_drafts_the_replay_does_not_rebuild_is_incompatible(
    archive,  # noqa: F811
    case,  # noqa: F811
):
    path = reports_dir(archive) / f"{case.id}.drafts.json"
    held = json.loads(path.read_text(encoding="utf-8"))
    held["stride"][0]["title"] = "a title the run never wrote"
    path.write_text(json.dumps(held), encoding="utf-8")

    (row,) = fan_in_accounting.replay_artifact(load_artifact(archive), [case]).rows

    assert row.incompatible.startswith("the replayed drafts differ")
    assert "1 changed" in row.incompatible
    assert row.accounted == 0


@pytest.mark.parametrize("kind", ["report", "drafts", "proposals"])
def test_a_missing_capture_is_named_and_fails_the_command(
    archive,  # noqa: F811
    case,  # noqa: F811
    kind,
    capsys,
):
    (reports_dir(archive) / f"{case.id}.{kind}.json").unlink()

    sweep = fan_in_accounting.replay_artifact(load_artifact(archive), [case])
    code = main(["fan-in", str(archive), "--case", case.id])

    [line] = sweep.capture_faults
    assert f"no {kind} file" in line and sweep.rows == []
    assert code == 1
    assert capsys.readouterr().out.splitlines()[-2].startswith("proposals: 0 inspected")


def test_the_command_prints_the_counts(archive, case, capsys):  # noqa: F811
    code = main(["fan-in", str(archive), "--case", case.id])

    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[-3].startswith("1 block(s), 0 incompatible;")
    assert lines[-2].startswith("proposals: ") and " 0 unexplained," in lines[-2]
    assert lines[-1].startswith("quotes on kept drafts: ")


def test_an_archived_draft_today_s_record_refuses_is_incompatible(
    archive,  # noqa: F811
    case,  # noqa: F811
):
    path = reports_dir(archive) / f"{case.id}.drafts.json"
    held = json.loads(path.read_text(encoding="utf-8"))
    del held["stride"][0]["title"]
    path.write_text(json.dumps(held), encoding="utf-8")

    (row,) = fan_in_accounting.replay_artifact(load_artifact(archive), [case]).rows

    assert row.incompatible.startswith("today's record refuses an archived draft")


def test_a_capture_that_is_not_json_is_named(archive, case):  # noqa: F811
    (reports_dir(archive) / f"{case.id}.proposals.json").write_text("{", "utf-8")

    sweep = fan_in_accounting.replay_artifact(load_artifact(archive), [case])

    [line] = sweep.capture_faults
    assert line.startswith(f"{case.id}: ")
    assert "invalid JSON" in line
    assert sweep.rows == []


def _rewrite_capture(archive, case, kind, rewrite):  # noqa: F811
    path = reports_dir(archive) / f"{case.id}.{kind}.json"
    path.write_text(json.dumps(rewrite(json.loads(path.read_text("utf-8")))), "utf-8")


def test_sources_the_artifact_records_under_another_digest_are_incompatible(
    archive,  # noqa: F811
    case,  # noqa: F811
):
    document = json.loads(archive.read_text(encoding="utf-8"))
    document["rendered_sources"] = {case.id: "0" * 64}
    archive.write_text(json.dumps(document), encoding="utf-8")

    (row,) = fan_in_accounting.replay_artifact(load_artifact(archive), [case]).rows

    assert row.incompatible == (
        "the artifact records the case's sources under another digest"
    )


def test_a_case_with_no_proposals_for_its_block_is_incompatible(
    archive,  # noqa: F811
    case,  # noqa: F811
):
    _rewrite_capture(archive, case, "proposals", lambda held: {})

    (row,) = fan_in_accounting.replay_artifact(load_artifact(archive), [case]).rows

    assert row.incompatible == "the archive holds no proposals"


def test_a_report_whose_dropped_claims_name_no_cause_is_incompatible(
    archive,  # noqa: F811
    case,  # noqa: F811
):
    """A report of a schema before 4.8 names no drop cause, so no reader can
    tell its target strays from its other drops, and the account says so."""

    def uncaused(held):
        held["analyses"][0]["dropped_claims"] = [
            {"claim_id": "S-09", "title": "dropped", "reason": "no reach"}
        ]
        return held

    _rewrite_capture(archive, case, "report", uncaused)

    (row,) = fan_in_accounting.replay_artifact(load_artifact(archive), [case]).rows

    assert row.incompatible == fan_in_accounting.NO_DROP_CAUSE


def test_a_batch_today_s_schema_refuses_is_incompatible(archive, case):  # noqa: F811
    def refuse(held):
        held["stride"]["spoofing"] = "not a batch"
        return held

    _rewrite_capture(archive, case, "proposals", refuse)

    (row,) = fan_in_accounting.replay_artifact(load_artifact(archive), [case]).rows

    assert "validation error" in row.incompatible


def test_a_capture_for_a_framework_the_report_lacks_is_named(archive, case):  # noqa: F811
    _rewrite_capture(archive, case, "proposals", lambda held: {**held, "asvs": {}})

    sweep = fan_in_accounting.replay_artifact(load_artifact(archive), [case])

    [line] = sweep.capture_faults
    assert "['asvs']" in line
    assert [row.incompatible for row in sweep.rows] == [""]


def test_a_sources_record_that_is_not_a_digest_per_case_is_refused(
    archive,  # noqa: F811
    case,  # noqa: F811
    capsys,
):
    document = json.loads(archive.read_text(encoding="utf-8"))
    document["rendered_sources"] = ["not", "a", "mapping"]
    archive.write_text(json.dumps(document), encoding="utf-8")

    code = main(["fan-in", str(archive), "--case", case.id])

    assert code == 1
    assert "rendered_sources is not a digest per case" in capsys.readouterr().err
