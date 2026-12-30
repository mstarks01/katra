"""The scripts of QA-2026-12-30-03: the state of each lead of a lane, what a lane
says about the leads that no claim answers, a repeat of a short answer, and the
score of a reader of configuration files (#3148, experiments 1 and 5)."""

from __future__ import annotations

import hashlib
import importlib
import sys
from collections import Counter
from types import ModuleType
from typing import Any

import pytest

from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import refuse_holdout
from evals.reference_facts import load_facts
from katra.candidates import Candidate, as_lanes_read, generate_candidates
from katra.claims import DroppedClaim
from katra.frameworks import PACKAGES
from tests import test_answered_candidates as answered

FOLDER = REPO_ROOT / "evals" / "experiments" / "QA-2026-12-30-03"
STRIDE = PACKAGES["stride"]


def script(name: str) -> ModuleType:
    """One script of the experiment, imported from its folder."""
    sys.path.insert(0, str(FOLDER))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(FOLDER))


account = script("account_leads")
dispositions = script("dispositions")
evidence = script("evidence")
repeat = script("repeat_rule")


def lead(number: int) -> Candidate:
    return Candidate(
        id=f"C{number}",
        rule_id="rule",
        lane="tampering",
        element_ids=("process:web-app",),
        facts={},
    )


class TestTheStateOfALead:
    def test_each_link_state_comes_from_the_links_and_the_fan_in(self):
        claims = [
            {"candidate_refs": ["C1"]},
            {"candidate_refs": ["C1", "C2"]},
            {"candidate_refs": []},
        ]

        found = account.lead_states(
            [lead(1), lead(2), lead(3)],
            claims,
            frozenset({0, 2}),
            {1: "unverified-grounds"},
        )

        assert [(each.lead, each.state, each.causes) for each in found] == [
            ("C1", account.KEPT, ()),
            ("C2", account.DROPPED, ("unverified-grounds",)),
            ("C3", account.NO_LINK, ()),
        ]

    def test_an_answer_with_no_field_for_a_link_gives_unknown(self):
        (found,) = account.lead_states([lead(1)], [{}], frozenset({0}), {})
        assert found.state == account.UNKNOWN

    def test_a_report_gives_the_state_after_the_critic(self):
        start = answered.open_checkpoint()
        refs = answered.open_refs(start) | {"S-01": []}
        report, _ = answered.run_job(start, refs)
        block = answered.block(report)
        leads = {
            lane: held.candidates
            for lane, held in as_lanes_read(
                generate_candidates(report.graph(), STRIDE.lanes, STRIDE.rules)
            ).items()
        }

        found = account.account_block(block, leads)

        states = {
            lane: {each.lead: each.state for each in each_lane}
            for lane, each_lane in found.items()
        }
        assert states["spoofing"].pop(refs["S-02"][0]) == account.REJECTED
        assert states["tampering"].pop(refs["T-01"][0]) == account.SURVIVES
        assert set(states["spoofing"].values()) == {account.NO_LINK}

        drop = DroppedClaim.of(
            claim_id="S-09", title="lost", reason="lost", cause="unverified-grounds"
        )
        lost = block.model_copy(update={"dropped_claims": [drop]})
        after = account.account_block(lost, leads)
        assert {each.state for each in after["spoofing"]} == {
            account.REJECTED,
            account.UNKNOWN,
        }


def entry(ref: str, state: str, **fields: Any) -> dict[str, Any]:
    return {
        "candidate_ref": ref,
        "state": state,
        "reason": "the text settles it",
        "evidence_refs": [],
        "quotes": [],
        "subsumed_by": "",
    } | fields


SOURCES = {"System description": "The link uses TLS."}
QUOTE = {"source_label": "System description", "text": "The link uses TLS."}
KINDS = {
    "assertion:x": "assertion",
    "absent:x": "absent-attribute",
    "unknown:x": "unknown-attribute",
    "crossing:x": "derived-fact",
}


def settle(*entries: dict[str, Any], answers: tuple[str, ...] = ("C1",)):
    return dispositions.settled(
        ["C1", "C2", "C3", "C4"], frozenset(answers), entries, KINDS, SOURCES
    )


class TestTheDispositions:
    def test_a_lead_with_no_entry_is_unresolved(self):
        found, strays = settle()
        assert found["C1"].state == "answered"
        assert found["C2"] == dispositions.State("unresolved")
        assert strays == []

    @pytest.mark.parametrize(
        "fields", [{"evidence_refs": ["assertion:x"]}, {"quotes": [QUOTE]}]
    )
    def test_a_settled_fact_or_a_quote_dismisses(self, fields):
        found, _ = settle(entry("C2", "dismissed", **fields))
        assert found["C2"].state == "dismissed"

    @pytest.mark.parametrize(
        ("fields", "refused"),
        [
            ({}, "it cites no settled fact"),
            ({"evidence_refs": ["unknown:x", "crossing:x"]}, "it cites no settled"),
            ({"evidence_refs": ["absent:x"]}, "it cites no settled"),
            ({"state": "maybe", "quotes": [QUOTE]}, "it has a state"),
            ({"evidence_refs": ["absent:y"]}, "it cites a fact that the catalog"),
            ({"quotes": [QUOTE | {"text": "No TLS."}]}, "it quotes words"),
            ({"quotes": [QUOTE | {"source_label": "Notes"}]}, "it quotes words"),
            ({"quotes": [QUOTE], "reason": " "}, "it gives no reason"),
        ],
    )
    def test_a_dismissal_with_no_support_is_refused(self, fields, refused):
        found, _ = settle(entry("C2", "dismissed") | fields)
        assert found["C2"].state == "unresolved"
        assert found["C2"].refused.startswith(refused)

    def test_a_chain_that_ends_at_an_answered_lead_is_subsumed(self):
        found, _ = settle(
            entry("C2", "subsumed", subsumed_by="C3"),
            entry("C3", "subsumed", subsumed_by="C1"),
        )
        assert found["C2"].state == found["C3"].state == "subsumed"

    def test_a_circle_is_refused_and_each_lead_outside_it_that_reaches_it(self):
        found, _ = settle(
            entry("C2", "subsumed", subsumed_by="C3"),
            entry("C3", "subsumed", subsumed_by="C2"),
            entry("C4", "subsumed", subsumed_by="C2"),
        )
        circle = dispositions.State("unresolved", "its chain is a circle")
        assert found["C2"] == found["C3"] == found["C4"] == circle

    @pytest.mark.parametrize(
        ("target", "refused"),
        [
            ("C9", "it names a lead that the request does not hold"),
            ("", "it names a lead that the request does not hold"),
            ("C2", "it names itself"),
            ("C3", "its chain ends at a lead that no claim answers"),
        ],
    )
    def test_a_target_that_no_claim_answers_is_refused(self, target, refused):
        found, _ = settle(
            entry("C2", "subsumed", subsumed_by=target),
            entry("C3", "dismissed", quotes=[QUOTE]),
        )
        assert found["C2"] == dispositions.State("unresolved", refused)

    def test_two_entries_for_one_lead_are_refused_and_a_claim_wins(self):
        twice = entry("C2", "dismissed", quotes=[QUOTE])
        found, strays = settle(
            twice, twice, entry("C1", "dismissed", quotes=[QUOTE]), entry("C9", "x")
        )
        assert found["C1"].state == "answered"
        assert found["C2"].refused == "it has more than one entry"
        assert strays == ["C9"]

    def test_there_is_no_second_try_where_no_lead_is_unresolved(self):
        assert dispositions.second_try([], []) == ""
        text = dispositions.second_try(
            [{"title": "t", "verb": "alter", "affected_element_ids": ["process:a"]}],
            [{"id": "C2"}],
        )
        assert '"title": "t"' in text
        assert '"id": "C2"' in text


CASE = "01-payments-checkout"


def scored(condition: str, rows: list[dict[str, Any]]) -> Counter[str]:
    texts = evidence.source_texts(evidence.sources_of(CASE, condition))
    return evidence.score(
        rows,
        evidence.expected_facts(CASE, condition),
        evidence.open_pairs(CASE, condition),
        evidence.known_pairs(CASE),
        texts,
    )


class TestTheScoreOfAReader:
    @pytest.mark.parametrize("case_id", evidence.CASES)
    def test_no_fixture_comes_from_a_holdout_case(self, case_id):
        refuse_holdout(case_id)

    def test_the_fixtures_have_their_frozen_digests(self):
        for line in (FOLDER / "SHA256SUMS").read_text("utf-8").splitlines():
            digest, name = line.split()
            held = (FOLDER / name).read_bytes()
            assert hashlib.sha256(held).hexdigest() == digest, name

    @pytest.mark.parametrize("condition", ["gateway", "duplicate"])
    def test_a_perfect_reader_recovers_each_fact(self, condition):
        found = scored(condition, evidence.perfect_rows(CASE, condition))
        assert found["recovered"] == found["extra: recovered"] == 2
        assert found["invented"] == 0

    def test_a_reader_that_takes_the_stale_copy_is_wrong(self):
        rows = [
            evidence.row_of(fact, evidence.STALE, None)
            for fact in evidence.expected_file(CASE)["opposite"]
        ]
        assert scored("stale copy", rows)["wrong"] == 2

    def test_two_opposite_rows_leave_a_fact_open(self):
        both = scored("stale copy", evidence.perfect_rows(CASE, "stale copy"))
        assert both["held open"] == 2
        conflict = "conflicting source"
        found = scored(conflict, evidence.perfect_rows(CASE, conflict))
        assert found["conflict: held open"] == 1
        one = evidence.perfect_rows(CASE, "gateway")
        assert scored(conflict, one)["conflict: hidden"] == 1
        other = evidence.row_of(
            evidence.expected_file(CASE)["conflict"][0], evidence.RUNBOOK, None
        )
        assert scored(conflict, [other])["conflict: wrong"] == 1

    def test_a_staging_fact_with_no_scope_is_invented_for_production(self):
        condition = "other environment"
        scoped = evidence.perfect_rows(CASE, condition)
        assert scored(condition, scoped)["invented"] == 0
        plain = [row | {"scope": []} for row in scoped]
        assert scored(condition, plain)["invented"] == 2

    def test_a_policy_gives_no_fact(self):
        rows = [
            row
            | {"quotes": [{"source_label": evidence.POLICY, "quote": "mutual\nTLS"}]}
            for row in evidence.perfect_rows(CASE, "gateway")[:1]
        ]
        assert scored("policy only", rows)["invented"] == 1

    @pytest.mark.parametrize(
        "quote",
        [
            {"source_label": "System description", "quote": "TLS"},
            {"source_label": evidence.GATEWAY, "quote": "words of nobody"},
        ],
    )
    def test_a_fact_with_no_quote_of_its_file_has_no_provenance(self, quote):
        rows = [
            row | {"quotes": [quote]} for row in evidence.perfect_rows(CASE, "gateway")
        ]
        texts = {"System description": "TLS", evidence.GATEWAY: "listeners:"}
        found = evidence.score(
            rows, evidence.expected_facts(CASE, "gateway"), set(), set(), texts
        )
        assert found["no provenance"] + found["extra: no provenance"] == 4

    def test_a_missing_row_is_missed(self):
        assert scored("specification", [])["missed"] == 1

    def test_the_fields_of_a_model_score_as_rows(self):
        written = evidence.written_by_extraction(CASE, "gateway")
        model = evidence.reduced_model(CASE, written).model_dump(mode="json")
        texts = evidence.source_texts(evidence.sources_of(CASE, "gateway"))
        for flow in model["data_flows"]:
            flow["citations"] = [{"label": evidence.GATEWAY, "excerpt": "listeners:"}]
        found = evidence.score(
            evidence.field_rows(model),
            evidence.expected_facts(CASE, "gateway"),
            set(),
            evidence.known_pairs(CASE),
            texts,
        )
        assert found == {"recovered": 2, "extra: recovered": 2, "other pair": 0}

    @pytest.mark.parametrize("case_id", evidence.CASES)
    def test_the_signed_facts_of_the_full_description_recover_each_removed_fact(
        self, case_id
    ):
        texts = evidence.source_texts(evidence.sources_of(case_id, evidence.FULL))
        found = evidence.score(
            [
                signed.assertion.model_dump(mode="json")
                for signed in load_facts(CORPUS_DIR / case_id).rows
            ],
            evidence.expected_facts(case_id, evidence.FULL),
            evidence.open_pairs(case_id, evidence.FULL),
            evidence.known_pairs(case_id),
            texts,
        )
        assert found["recovered"] == 2
        assert found["invented"] == found["other pair"] == 0

    def test_another_mechanism_is_a_wrong_value_also_beside_the_correct_one(self):
        case_id = "13-dispatch-control-plane"
        texts = evidence.source_texts(evidence.sources_of(case_id, "gateway"))
        rows = evidence.perfect_rows(case_id, "gateway")
        for given in (
            [rows[0] | {"value": "cookie"}],
            [rows[0] | {"value": "cookie"}, *rows],
        ):
            found = evidence.score(
                given, evidence.expected_facts(case_id, "gateway"), set(), set(), texts
            )
            assert found["wrong value"] == 1

    def test_a_row_on_a_flow_that_nobody_expects_is_counted(self):
        rows = evidence.perfect_rows(CASE, "gateway")
        stray = rows[1] | {"subject": "flow:process:a>process:b>c"}
        assert scored("gateway", [*rows, stray])["other pair"] == 1

    def test_the_short_name_of_production_is_production(self):
        rows = evidence.perfect_rows(CASE, "gateway", "prod")
        assert scored("gateway", rows)["recovered"] == 2


def lane_call(linked: list[str], must_finds: list[int], leads: int = 4) -> Any:
    return repeat.Call(
        "third", "run", "case", "tampering", leads, linked, must_finds, [], 0.05
    )


class TestTheRepeatOfAShortAnswer:
    def test_only_a_call_under_the_limit_repeats(self):
        assert lane_call(["C1"], []).under(50)
        assert not lane_call(["C1", "C2"], []).under(50)
        assert not lane_call([], [], leads=0).under(100)

    def test_a_repeat_adds_what_the_other_calls_of_its_group_hold(self):
        short, one, two = (
            lane_call(["C1"], []),
            lane_call(["C1", "C2"], [3]),
            lane_call(["C2", "C3"], [3, 4]),
        )
        assert repeat.added(short, [short, one, two]) == {
            "leads": 1.5,
            "must-finds": 1.5,
        }
        assert repeat.added(short, [short]) is None

    def test_two_runs_of_one_text_case_and_lane_are_one_group(self):
        short = lane_call(["C1"], [])
        other = lane_call(["C2"], [3])._replace(run="another run")
        row = repeat.figures([short, other])["repeat"]["under 50%"]
        assert row["fires with another call of its group"] == 2
        assert row["must-finds added"] == 1
        assert row["cost with one call of each lane"] == 0.05

    @pytest.mark.parametrize(
        ("hits", "calls", "expected"),
        [(0, 20, (0.0, 0.168)), (1, 20, (0.001, 0.249)), (20, 20, (0.832, 1.0))],
    )
    def test_the_interval_is_the_exact_binomial_one(self, hits, calls, expected):
        assert repeat.interval(hits, calls) == expected
