"""What a follow-up report changed against the report its answers came from (#561).

A follow-up is matched to its earlier report by claim identity, never by prose
or by claim ID, so each case here changes the field the identity reads.
Deterministic, credential-free, and free of provider calls.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from collections import Counter

import pytest

from evals.harness.bundle import read_report
from evals.harness.identity import CaseFlows
from evals.harness.paths import REPO_ROOT
from evals.harness.reference import case_graph
from katra import report_changes as report_changes_module
from katra.brand import DEFAULT_BRAND
from katra.claim_identity import finding_key
from katra.claims import MitigatingRow, UnknownRef, Verdict
from katra.graph_api import RecordGraph
from katra.jobs import NO_ADDITIONS
from katra.report import Report
from katra.report_changes import FindingChange, report_changes
from tests import test_webapp
from tests.factories import (
    WEB_OWNER,
    report_state,
    sample_analysis,
    sample_report,
    sample_threat,
    valid_model,
)
from tests.test_asvs import _block, sample_asvs_claim
from tests.test_report_page import run_report_page
from tests.test_webapp_questions import seeded_client
from webapp.report_page import render_report


def changes(before: Report, after: Report) -> tuple[FindingChange, ...]:
    """The changes of ``after`` against ``before``, with the graph of ``after``."""
    graph = RecordGraph.of_projected(after.system_model, after.assertion_catalog)
    return report_changes(before, after, graph)


#: The shipped tier config, as the webapp tests build it.
tiers = test_webapp.tiers

NEEDS_INFO = Verdict(
    status="needs-info",
    reason="The sources do not state this.",
    related_unknowns=[
        UnknownRef(
            element_id=valid_model().data_flows[1].id, attribute="encryption_in_transit"
        )
    ],
)


def _moves(before, after):
    return {(c.claim_id, c.change, c.before, c.after) for c in changes(before, after)}


def test_a_finding_the_follow_up_confirmed_reads_as_changed():
    before = sample_report([sample_threat(verdict=NEEDS_INFO)])
    after = sample_report([sample_threat()])

    assert _moves(before, after) == {("S-01", "changed", "needs-info", "confirmed")}


def test_a_finding_matches_by_identity_and_not_by_its_claim_id():
    """The follow-up numbers its findings afresh, and the title may change."""
    before = sample_report([sample_threat("S-04", title="Old words")])
    after = sample_report([sample_threat("S-01", title="New words")])

    assert _moves(before, after) == {("S-01", "unchanged", "confirmed", "confirmed")}


def test_a_new_finding_and_a_lost_one_are_both_named():
    """Another verb at the same place is another finding."""
    before = sample_report([sample_threat("S-01", verdict=NEEDS_INFO)])
    after = sample_report([sample_threat("S-02", verb="impersonate")])

    assert _moves(before, after) == {
        ("S-02", "new", None, "confirmed"),
        ("S-01", "gone", "needs-info", None),
    }


def test_a_draft_rejected_both_times_is_not_reported_as_lost():
    rejected = Verdict(status="rejected", reason="r", rejected_because="evidence")
    before = sample_report([], rejected_threats=[sample_threat(verdict=rejected)])
    after = sample_report([])

    assert changes(before, after) == ()


def test_a_finding_a_control_covers_is_still_a_finding():
    """A covered finding sits in ``mitigated_claims``, and the comparison reads
    every array of a block."""
    before = sample_report([sample_threat()])
    covered = sample_analysis(
        [],
        mitigated_claims=[sample_threat()],
        mitigating_rows=[
            MitigatingRow(
                claim_id="S-01", control="control-" + "a" * 32, unit="spoofing"
            )
        ],
    )
    after = sample_report(analyses=[covered])

    assert _moves(before, after) == {("S-01", "unchanged", "confirmed", "confirmed")}


def test_a_catalog_claim_is_keyed_by_its_requirement():
    """An ASVS claim carries no verb: its identity is the requirement it rules on."""
    flows = CaseFlows.of_system_graph(case_graph(valid_model()))
    first = sample_asvs_claim("v5.0.0-6.2.1")
    same = sample_asvs_claim("v5.0.0-6.2.1").model_copy(update={"title": "Reworded"})
    other = sample_asvs_claim("v5.0.0-6.2.2")

    assert finding_key(first, flows) == finding_key(same, flows)
    assert finding_key(first, flows) != finding_key(other, flows)


def _completed(store, report, resumption=None, owner="alice"):
    """A completed job of ``owner``'s, holding ``report``."""
    import asyncio

    from katra.jobs import JobRecord
    from katra.sources import Source
    from tests.factories import admit, sample_selection

    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id=owner,
        sources=[Source.description("A web app talks to a database.")],
        frameworks=sample_selection(),
    )
    if resumption is not None:
        record.resumption = resumption
        # The revision the parent held when its answers were read, as the
        # answer route records it; admission refuses any other.
        record.parent_revision = 0
    record.transition("running")
    record.report = report
    record.transition("completed")
    asyncio.run(admit(store, record))
    return record.id


def _follow_up_of(parent_id):
    from katra.jobs import Checkpoint, Resumption

    return Resumption(
        parent_id=parent_id,
        checkpoint=Checkpoint(system_model=valid_model(), assertions=None),
        follow_up=True,
    )


def _changes(page: str) -> dict:
    """The ``changes`` island of a report page."""
    block = re.search(r'id="changes"[^>]*>(.*?)</script>', page, re.DOTALL)
    assert block is not None
    return json.loads(block.group(1))


class TestTheReportPage:
    """The web app's report page of a follow-up shows the comparison (#561).
    A report that is not a follow-up shows none:
    ``tests/test_webapp_questions.py::TestTheWholeFlow::test_a_follow_up_s_page_compares_it_with_the_report_before``.
    """

    def test_a_follow_up_lists_how_each_finding_moved(self, tiers):
        client, store = seeded_client(tiers)
        parent = _completed(
            store, sample_report([sample_threat(verdict=NEEDS_INFO)]), owner=WEB_OWNER
        )
        child = _completed(
            store,
            sample_report([sample_threat()]),
            _follow_up_of(parent),
            owner=WEB_OWNER,
        )

        response = client.get(f"/report/{child}")

        assert response.status_code == 200, response.text
        findings = _changes(response.text)["findings"]
        assert [(f["change"], f["before"], f["after"]) for f in findings] == [
            ("changed", "needs-info", "confirmed")
        ]

    def test_a_follow_up_whose_earlier_report_is_gone_shows_no_comparison(self, tiers):
        client, store = seeded_client(tiers)
        parent = _completed(store, sample_report([]), owner=WEB_OWNER)
        child = _completed(
            store, sample_report([]), _follow_up_of(parent), owner=WEB_OWNER
        )
        assert isinstance(asyncio.run(store.delete(parent, WEB_OWNER)), int)

        response = client.get(f"/report/{child}")

        assert response.status_code == 200, response.text
        assert _changes(response.text) == {}

    @pytest.mark.member
    def test_another_owner_reads_nothing(self, tiers):
        client, store = seeded_client(tiers)
        parent = _completed(store, sample_report([]), owner="bob")
        child = _completed(store, sample_report([]), _follow_up_of(parent), owner="bob")

        assert client.get(f"/report/{child}").status_code == 404


def test_two_mechanisms_under_one_key_are_matched_apart():
    """Two claims at one place resting on disjoint controls are two findings (ADR
    0060)."""
    from katra.claims import Ground

    flow = "flow:process:web-app>store:orders-db>store-order"
    store = "store:orders-db"

    def resting_on(threat_id, element, attribute, verdict=None):
        ground = Ground(
            kind="unknown-attribute", element_id=element, attribute=attribute
        )
        fields = {
            "category": "information-disclosure",
            "verb": "read",
            "affected_element_ids": [flow, store],
            "grounds": [ground],
        }
        if verdict is not None:
            fields["verdict"] = verdict
        return sample_threat(threat_id, **fields)

    before = sample_report(
        [
            resting_on("I-01", flow, "encryption_in_transit"),
            resting_on("I-02", store, "encryption_at_rest"),
        ]
    )
    after = sample_report([resting_on("I-01", store, "encryption_at_rest")])

    assert _moves(before, after) == {
        ("I-01", "unchanged", "confirmed", "confirmed"),
        ("I-01", "gone", "confirmed", None),
    }


REJECTED = Verdict(status="rejected", reason="r", rejected_because="evidence")


def _rows(before, after):
    """The rows of the comparison, with the merge field, as a multiset."""
    return Counter(
        (c.claim_id, c.change, c.before, c.after, c.merged)
        for c in changes(before, after)
    )


def test_a_split_gives_a_row_for_each_later_finding():
    """Two later findings tie for the one earlier finding (ADR 0183, rule 7)."""
    before = sample_report([sample_threat("S-01")])
    after = sample_report(
        [sample_threat("S-01")],
        rejected_threats=[sample_threat("S-02", verdict=REJECTED)],
    )

    assert _rows(before, after) == Counter(
        {
            ("S-01", "unchanged", "confirmed", "confirmed", False): 1,
            ("S-02", "changed", "confirmed", "rejected", False): 1,
        }
    )


def test_a_merge_whose_verdicts_all_agree_is_unchanged():
    before = sample_report([sample_threat("S-01"), sample_threat("S-02")])
    after = sample_report([sample_threat("S-01")])

    assert _rows(before, after) == Counter(
        {("S-01", "unchanged", None, "confirmed", True): 1}
    )


def test_a_merge_whose_verdicts_differ_is_changed_with_no_verdict_before():
    before = sample_report(
        [sample_threat("S-01")],
        rejected_threats=[sample_threat("S-02", verdict=REJECTED)],
    )
    after = sample_report([sample_threat("S-01")])

    assert _rows(before, after) == Counter(
        {("S-01", "changed", None, "confirmed", True): 1}
    )


def test_an_ambiguous_group_gives_a_row_for_each_later_finding():
    """Two earlier and two later findings that tie pair none of them."""
    before = sample_report([sample_threat("S-01"), sample_threat("S-02")])
    after = sample_report([sample_threat("S-03"), sample_threat("S-04")])

    assert _rows(before, after) == Counter(
        {
            ("S-03", "ambiguous", None, None, False): 1,
            ("S-04", "ambiguous", None, None, False): 1,
        }
    )


def _at(claim_id, *elements):
    return sample_asvs_claim(claim_id).model_copy(
        update={"affected_element_ids": list(elements)}
    )


def test_a_catalog_claim_at_another_place_is_another_finding():
    """The key of a catalog Claim is its unit, and the places must share an
    element."""
    web, db = valid_model().processes[0].id, valid_model().data_stores[0].id
    before = sample_report(analyses=[_block(1, [_at("v5.0.0-6.2.1", web)])])
    moved = sample_report(analyses=[_block(1, [_at("v5.0.0-6.2.1", db)])])
    wider = sample_report(analyses=[_block(1, [_at("v5.0.0-6.2.1", web, db)])])

    assert _moves(before, moved) == {
        ("v5.0.0-6.2.1", "new", None, "confirmed"),
        ("v5.0.0-6.2.1", "gone", "confirmed", None),
    }
    assert _moves(before, wider) == {
        ("v5.0.0-6.2.1", "unchanged", "confirmed", "confirmed")
    }


def test_two_frameworks_may_use_one_claim_id():
    """A claim ID is unique only in its framework, so each block keeps its own
    finding."""
    asvs = _block(1, [sample_asvs_claim().model_copy(update={"id": "S-01"})])
    report = sample_report().model_copy(
        update={"analyses": [sample_analysis([sample_threat("S-01")]), asvs]}
    )

    assert {(c.framework, c.claim_id, c.change) for c in changes(report, report)} == {
        ("stride", "S-01", "unchanged"),
        ("asvs", "S-01", "unchanged"),
    }


def test_the_rows_are_the_same_in_each_order_of_the_claims():
    """No list position chooses a match (ADR 0183, rule 3)."""
    claims = [
        sample_threat("S-01", verdict=NEEDS_INFO),
        sample_threat("S-02"),
        sample_threat("S-03", verb="impersonate"),
    ]
    after = sample_report(
        [sample_threat("S-01"), sample_threat("S-02", verb="impersonate")]
    )
    found = {
        frozenset(_rows(sample_report(list(order)), after).items())
        for order in itertools.permutations(claims)
    }

    assert len(found) == 1


def test_the_place_test_moves_no_row_of_a_key_that_holds_its_place(monkeypatch):
    """A STRIDE key holds its endpoint targets, so two claims under one key
    share each element, and one place for every claim gives the same rows."""
    baselines = REPO_ROOT / "evals" / "baselines"
    before, after = (
        read_report(baselines / name / "01-payments-checkout.report.json")
        for name in (
            "6bff717-gpt-5.6-terra-24dda4db/mstarks01-e32ad9c5.reports",
            "d3f1898-gpt-5.6-terra-29929443/mstarks01-92560eb2.reports",
        )
    )
    placed = changes(before, after)
    monkeypatch.setattr(
        report_changes_module, "endpoint_targets", lambda *_: frozenset({"one"})
    )

    assert changes(before, after) == placed


def test_the_report_page_shows_the_merge_and_the_ambiguous_lines():
    before = sample_report(
        [sample_threat("S-01"), sample_threat("S-02", verb="impersonate")],
        rejected_threats=[
            sample_threat("S-03", verdict=REJECTED),
            sample_threat("S-04", verb="impersonate", verdict=REJECTED),
        ],
    )
    after = sample_report(
        [sample_threat("S-01"), sample_threat("S-05", verb="impersonate")],
        rejected_threats=[sample_threat("S-06", verb="impersonate", verdict=REJECTED)],
    )
    html = render_report(
        after,
        report_state(after),
        previous=before,
        parent=None,
        controls=(),
        recent_login=None,
        runnable=(),
        brand=DEFAULT_BRAND,
        adds=None,
        additions=NO_ADDITIONS,
    ).html

    text = run_report_page(html)["analyses"]

    assert "1 merged → Confirmed; 2 match unclear." in text
