"""What a follow-up report changed against the report its answers came from (#561).

A follow-up is matched to its earlier report by claim identity, never by prose
or by claim ID, so each case here changes the field the identity reads.
Deterministic, credential-free, and free of provider calls.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from katra.claim_identity import finding_key
from katra.claims import MitigatingRow, UnknownRef, Verdict
from katra.report_changes import report_changes
from katra.system_model import ModelIndex
from tests import test_webapp
from tests.factories import (
    WEB_OWNER,
    sample_analysis,
    sample_report,
    sample_threat,
    valid_model,
)
from tests.test_asvs import sample_asvs_claim
from tests.test_webapp_questions import seeded_client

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
    return {
        (c.claim_id, c.change, c.before, c.after) for c in report_changes(before, after)
    }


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

    assert report_changes(before, after) == ()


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
    flows = ModelIndex.of(valid_model()).flow_endpoints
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
