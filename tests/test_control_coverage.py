"""Which finding a Control row covers, decided in code (ADR 0172): the one
reader of coverage, the un-defer of a unit a row names, the block that keeps
each covered finding, and each row's outcome in the report's Controls section.
"""

from __future__ import annotations

import json
import random

import pytest
from pydantic import ValidationError

from katra import job_controls
from katra.claims import MAX_CLAIMS_PER_BATCH, MitigatingRow, QuoteCandidate
from katra.controls import Control, ControlDocument
from katra.critic_round import Accepted, CriticRound
from katra.fact_answers import FactAnswer
from katra.fact_writes import check_fact_answers
from katra.fan_in import fan_in, returned_to_deferred
from katra.frameworks import PACKAGES, FrameworkName
from katra.frameworks.asvs.record import (
    AsvsAnalysis,
    DraftRequirementRuling,
    RequirementProposal,
    RequirementProposals,
)
from katra.graph_api import RecordGraph, SystemGraph
from katra.job_controls import (
    ControlFact,
    ControlFacts,
    CopiedControl,
    FactState,
    applied_controls,
    control_answers,
    control_facts,
    controls_section,
    covered_units,
    covering_rows,
    fact_offer,
    facts_once,
    mitigated,
    mitigating_controls,
    refuse_disagreement,
    row_names,
    row_outcome,
    with_own_answers,
)
from katra.jobs import Checkpoint
from katra.question_kinds import QUESTION_KINDS
from katra.system_model import SystemModel
from tests.factories import (
    asvs_claim_id,
    asvs_draft,
    sample_analysis,
    sample_draft,
    sample_threat,
    valid_model,
)
from tests.test_webapp import run_viewer_helpers

DB_CONTROL = "control-" + "d" * 32
APP_CONTROL = "control-" + "a" * 32
ZONE_CONTROL = "control-" + "c" * 32
LOGIN_FLOW = "flow:entity:customer>process:web-app>login"


def _row(unit: str, framework: str = "asvs") -> dict:
    version = "5.0.0" if framework == "asvs" else "1.0"
    return {"framework": framework, "unit": unit, "version": version}


def _copied(control_id: str, scope: dict, rows: list[dict]) -> CopiedControl:
    document = ControlDocument.model_validate(
        {
            "id": control_id,
            "name": f"Control {control_id[-1]}",
            "scope": scope,
            "facts": [],
            "rows": rows,
        }
    )
    return CopiedControl.of(Control.create(owner_id="alice", document=document))


def _db(*rows: dict) -> CopiedControl:
    return _copied(DB_CONTROL, {"type": "store", "name": "Orders DB"}, list(rows))


def _app(*rows: dict) -> CopiedControl:
    return _copied(APP_CONTROL, {"type": "application", "name": ""}, list(rows))


def _zone(*rows: dict) -> CopiedControl:
    scope = {"type": "boundary", "name": "Internal Network"}
    return _copied(ZONE_CONTROL, scope, list(rows))


def _scope_graph(model: SystemModel) -> SystemGraph:
    return Checkpoint(system_model=model, assertions=None).scope_graph()


def _applied(*copies: CopiedControl, model: SystemModel | None = None):
    return applied_controls(copies, None, _scope_graph(model or valid_model()))


def _asvs_draft(requirement: str, *elements: str) -> DraftRequirementRuling:
    chapter = requirement.removeprefix("V").split(".")[0]
    lane = {"11": "cryptography", "6": "authentication"}[chapter]
    return asvs_draft(
        id=asvs_claim_id(requirement),
        chapter=lane,
        affected_element_ids=list(elements),
    )


def _covers(draft, *copies: CopiedControl, framework: FrameworkName = "asvs") -> set:
    rows = covering_rows(draft, PACKAGES[framework], _applied(*copies))
    return {(row.control, row.unit) for row in rows}


class TestTheOneReaderOfCoverage:
    """A row covers a finding only on the finest unit, and only where the
    Control's scope names an element or a trust boundary of the finding or is
    the whole application."""

    def test_a_row_on_the_requirement_covers_a_finding_on_the_named_element(self):
        draft = _asvs_draft("V11.2.1", "store:orders-db")

        assert _covers(draft, _db(_row("V11.2.1"))) == {(DB_CONTROL, "V11.2.1")}

    @pytest.mark.parametrize("unit", ["V11", "V11.2"])
    def test_a_row_on_a_chapter_or_a_section_covers_no_finding(self, unit):
        draft = _asvs_draft("V11.2.1", "store:orders-db")

        assert _covers(draft, _db(_row(unit))) == set()

    def test_a_finding_outside_the_named_scope_is_not_covered(self):
        draft = _asvs_draft("V11.2.1", "process:web-app")

        assert _covers(draft, _db(_row("V11.2.1"))) == set()

    def test_a_finding_on_no_element_is_outside_a_named_scope(self):
        assert _covers(_asvs_draft("V11.2.1"), _db(_row("V11.2.1"))) == set()

    @pytest.mark.parametrize("elements", [(), ("process:web-app",)])
    def test_a_whole_application_control_covers_a_finding_on_any_element(
        self, elements
    ):
        draft = _asvs_draft("V11.2.1", *elements)

        assert _covers(draft, _app(_row("V11.2.1"))) == {(APP_CONTROL, "V11.2.1")}

    def test_a_whole_application_row_on_a_chapter_covers_no_finding(self):
        draft = _asvs_draft("V11.2.1", "process:web-app")

        assert _covers(draft, _app(_row("V11"))) == set()

    def test_a_zone_covers_a_ticked_element_and_the_boundary_itself(self):
        on_element = _asvs_draft("V11.2.1", "store:orders-db")
        on_boundary = _asvs_draft("V11.2.1", "boundary:internal-network")
        outside = _asvs_draft("V11.2.1", "entity:customer")
        zone = _zone(_row("V11.2.1"))

        assert _covers(on_element, zone) == {(ZONE_CONTROL, "V11.2.1")}
        assert _covers(on_boundary, zone) == {(ZONE_CONTROL, "V11.2.1")}
        assert _covers(outside, zone) == set()

    def test_a_row_of_another_framework_covers_no_finding(self):
        draft = _asvs_draft("V11.2.1", "store:orders-db")

        assert _covers(draft, _db(_row("information-disclosure", "stride"))) == set()

    def test_a_stride_row_covers_a_threat_in_its_lane_only(self):
        threat = sample_draft("I-01", "information-disclosure")
        rows = (_row("information-disclosure", "stride"), _row("spoofing", "stride"))

        assert _covers(threat, _app(*rows), framework="stride") == {
            (APP_CONTROL, "information-disclosure")
        }

    def test_two_controls_on_one_finding_are_two_rows(self):
        draft = _asvs_draft("V11.2.1", "store:orders-db")

        assert _covers(draft, _db(_row("V11.2.1")), _app(_row("V11.2.1"))) == {
            (DB_CONTROL, "V11.2.1"),
            (APP_CONTROL, "V11.2.1"),
        }


#: For each package, a draft on one finest unit and on the elements given,
#: with that unit.
DRAFTS_ON = {
    "stride": lambda *elements: (
        sample_draft("T-01", "tampering", affected_element_ids=list(elements)),
        "tampering",
    ),
    "asvs": lambda *elements: (_asvs_draft("V11.2.1", *elements), "V11.2.1"),
}


def test_the_draft_table_names_each_package():
    assert set(DRAFTS_ON) == set(PACKAGES)


@pytest.mark.parametrize("framework", sorted(PACKAGES))
class TestEachPackage:
    """The rule reads only ``units`` and ``control_unit_of``, so each package
    takes each case of the scope."""

    def test_an_element_scope_covers_a_finding_on_its_element(self, framework):
        draft, unit = DRAFTS_ON[framework]("store:orders-db")
        rows = _db(_row(unit, framework))

        assert _covers(draft, rows, framework=framework) == {(DB_CONTROL, unit)}

    def test_an_element_scope_misses_a_finding_on_another_element(self, framework):
        draft, unit = DRAFTS_ON[framework]("process:web-app")
        rows = _db(_row(unit, framework))

        assert _covers(draft, rows, framework=framework) == set()

    def test_a_whole_application_control_covers_a_finding_anywhere(self, framework):
        draft, unit = DRAFTS_ON[framework]("process:web-app")
        rows = _app(_row(unit, framework))

        assert _covers(draft, rows, framework=framework) == {(APP_CONTROL, unit)}


class TestTheSplit:
    def test_a_covered_claim_leaves_the_claims_with_its_rows(self):
        covered = sample_threat("S-01", "spoofing")
        open_ = sample_threat("T-01", "tampering")
        controls = _applied(_app(_row("spoofing", "stride")))

        split = mitigated([covered, open_], PACKAGES["stride"], controls)

        assert split.uncovered == [open_]
        assert split.covered == [covered]
        assert split.rows == [
            MitigatingRow(claim_id="S-01", control=APP_CONTROL, unit="spoofing")
        ]

    def test_a_row_names_only_its_own_unit_for_the_undefer(self):
        controls = _applied(_db(_row("V11"), _row("V6.2.1")), _app(_row("V11.2.2")))

        assert covered_units(PACKAGES["asvs"], controls) == {"V11", "V6.2.1", "V11.2.2"}


class TestTheBlock:
    """A covered finding sits in ``mitigated_claims`` and in no other array,
    and each one has a row."""

    def _block(self, **fields):
        return sample_analysis([], **fields)

    def test_a_mitigated_claim_with_its_row_is_a_valid_block(self):
        block = self._block(
            mitigated_claims=[sample_threat()],
            mitigating_rows=[
                MitigatingRow(claim_id="S-01", control=APP_CONTROL, unit="spoofing")
            ],
        )

        assert block.block_issues({LOGIN_FLOW}) == []
        assert block.claims == []
        assert block.summary.claim_count == 0

    def test_a_mitigated_claim_with_no_row_is_refused(self):
        block = self._block(mitigated_claims=[sample_threat()])

        assert block.block_issues({LOGIN_FLOW}) == [
            "mitigated claim 'S-01' has no mitigating row"
        ]

    def test_a_row_on_no_mitigated_claim_is_refused(self):
        block = self._block(
            mitigating_rows=[
                MitigatingRow(claim_id="S-09", control=APP_CONTROL, unit="spoofing")
            ]
        )

        assert any("S-09" in issue for issue in block.block_issues({LOGIN_FLOW}))

    def test_one_claim_in_two_arrays_is_refused(self):
        block = sample_analysis(
            [sample_threat()],
            mitigated_claims=[sample_threat()],
            mitigating_rows=[
                MitigatingRow(claim_id="S-01", control=APP_CONTROL, unit="spoofing")
            ],
        )

        assert any(
            "appears more than once" in issue
            for issue in block.block_issues({LOGIN_FLOW})
        )


class TestTheRowOutcome:
    @pytest.mark.parametrize(
        ("fields", "outcome"),
        [
            ({"ticked": False, "covers": True, "finest": True}, "left-out"),
            ({"ticked": True, "covers": True, "finest": True}, "mitigates"),
            ({"ticked": True, "covers": False, "finest": False}, "wider-unit"),
            ({"ticked": True, "covers": False, "finest": True}, "not-reached"),
        ],
    )
    def test_each_outcome(self, fields, outcome):
        assert row_outcome(**fields, on_unit=True) == outcome

    def test_a_row_with_no_finding_on_its_unit(self):
        assert (
            row_outcome(ticked=True, covers=False, finest=True, on_unit=False)
            == "no-finding"
        )

    def _section(self, copy: CopiedControl, block):
        [entry] = controls_section(
            [copy], None, None, _scope_graph(valid_model()), [block]
        )
        return {row.unit: row for row in entry.rows}

    def test_the_section_lists_the_findings_a_row_covers(self):
        block = sample_analysis(
            [],
            mitigated_claims=[sample_threat()],
            mitigating_rows=[
                MitigatingRow(claim_id="S-01", control=APP_CONTROL, unit="spoofing")
            ],
        )

        rows = self._section(
            _app(_row("spoofing", "stride"), _row("tampering", "stride")), block
        )

        assert (rows["spoofing"].outcome, rows["spoofing"].findings) == (
            "mitigates",
            ["S-01"],
        )
        assert rows["spoofing"].meaning.startswith("Mitigates: you state")
        assert (rows["tampering"].outcome, rows["tampering"].findings) == (
            "no-finding",
            [],
        )

    def test_a_finding_outside_the_scope_reads_not_reached(self):
        rows = self._section(
            _db(_row("spoofing", "stride")), sample_analysis([sample_threat()])
        )

        assert rows["spoofing"].outcome == "not-reached"
        assert rows["spoofing"].meaning.startswith("Not reached")

    def test_a_left_out_row_names_the_version_the_analysis_ran(self):
        """The sentence names the version the report holds, not the version
        a later build carries."""
        old = _row("tampering", "stride") | {"version": "0.9"}
        block = sample_analysis([]).model_copy(update={"framework_version": "0.8"})

        row = self._section(_db(_row("spoofing", "stride"), old), block)["tampering"]

        assert (row.outcome, row.meaning) == (
            "left-out",
            (
                "Left out: this row names version 0.9 of"
                f" {PACKAGES['stride'].display_name}, and the analysis ran"
                " version 0.8, so the service did not read it."
            ),
        )

    def test_the_section_leaves_out_a_row_of_a_framework_not_run(self):
        rows = self._section(
            _db(_row("spoofing", "stride"), _row("V11.2.1")), sample_analysis([])
        )

        assert list(rows) == ["spoofing"]


def _config_proposal() -> RequirementProposals:
    proposal = RequirementProposal(
        title="Orders DB encryption is not stated",
        description="Whether the store encrypts at rest is a deployed setting.",
        requirement="2.1",
        direction_and_kind="question-config",
        affected_element_ids=["store:orders-db"],
        quotes=[QuoteCandidate(text="orders are stored in Postgres", source_label="d")],
    )
    return RequirementProposals(claims=[proposal])


class TestTheUnDefer:
    """A row un-defers the unit it names. A kept draft a row covers is
    mitigated, and a kept draft no row covers goes back to the deferred set
    with its kind."""

    def _merged(self, covered):
        return fan_in(
            {"cryptography": _config_proposal()},
            PACKAGES["asvs"],
            RecordGraph.of_projected(valid_model(), None),
            {},
            covered=covered,
        )

    def test_a_named_config_proposal_becomes_a_draft(self):
        merged = self._merged({"V11.2.1"})

        assert [draft.id for draft in merged.drafts] == ["v5.0.0-11.2.1"]
        assert merged.deferred == {}
        assert merged.undeferred == {"V11.2.1": "config"}

    def test_with_no_row_the_proposal_stays_deferred(self):
        merged = self._merged(frozenset())

        assert merged.drafts == []
        assert merged.deferred == {"V11.2.1": "config"}
        assert merged.undeferred == {}

    def _ruled(self, verdict: dict, copy: CopiedControl):
        merged = self._merged({"V11.2.1"})
        [draft] = merged.drafts
        critic_round = CriticRound.of(
            "asvs",
            RecordGraph.of_projected(valid_model(), None),
            merged.drafts,
            merged.marks,
            quotes_checked=merged.quotes_checked,
            ruled_in=(),
        )
        outcome = critic_round.first([{"id": draft.id, "verdict": verdict}])
        assert isinstance(outcome, Accepted)
        split = mitigated(outcome.claims, PACKAGES["asvs"], _applied(copy))
        back = returned_to_deferred(
            split.uncovered,
            outcome.rejected,
            merged.undeferred,
            PACKAGES["asvs"].record,
        )
        return split, outcome, back

    def _scope(self, claims, deferred):
        return {
            entry.unit: entry
            for entry in AsvsAnalysis.scope_entries(
                lanes=["cryptography"],
                claims=claims,
                options={"level": 3},
                deferred=deferred,
                refusal=None,
                ruled_out={},
                ruled_in={},
            )
        }

    def test_a_kept_draft_a_row_covers_is_mitigated_and_rules_its_unit(self):
        split, _, (claims, returned, deferred) = self._ruled(
            {"reason": "open"}, _db(_row("V11.2.1"))
        )

        assert [claim.id for claim in split.covered] == ["v5.0.0-11.2.1"]
        assert (claims, returned, deferred) == ([], [], {})
        assert "V11.2.1" not in self._scope(split.covered, deferred)

    def test_a_kept_draft_no_row_covers_goes_back_with_its_kind(self):
        other = _copied(
            DB_CONTROL, {"type": "process", "name": "Web App"}, [_row("V11.2.1")]
        )
        split, _, (claims, returned, deferred) = self._ruled({"reason": "open"}, other)

        assert (split.covered, claims) == ([], [])
        assert deferred == {"V11.2.1": "config"}
        [entry] = returned
        assert (entry.claim_id, entry.unit, entry.needs) == (
            "v5.0.0-11.2.1",
            "V11.2.1",
            "config",
        )
        scope = self._scope([], deferred)["V11.2.1"]
        assert (scope.state, scope.needs) == ("needs-other-evidence", "config")

    def test_a_draft_rejected_at_step_one_leaves_its_unit_deferred(self):
        """A rejection that does not rule on the unit leaves it open, and the
        job still carries no evidence of its kind."""
        split, outcome, (claims, returned, deferred) = self._ruled(
            {"rejected_because": "reasoning", "reason": "It misreads V11.2.1."},
            _db(_row("V11.2.1")),
        )

        assert (split.covered, claims, returned) == ([], [], [])
        assert deferred == {"V11.2.1": "config"}
        scope = self._scope(outcome.rejected, deferred)["V11.2.1"]
        assert (scope.state, scope.needs) == ("needs-other-evidence", "config")


def test_a_control_rejection_is_no_verdict():
    """The critic has no control step, so no verdict names one."""
    with pytest.raises(ValidationError):
        sample_threat(
            verdict={"status": "rejected", "reason": "x", "rejected_because": "control"}
        )


def test_a_control_whose_fact_its_part_cannot_take_cannot_apply():
    # The answer check refuses a question about an element the model lacks,
    # and the refusal names the Control.
    wrong = FactAnswer(
        key=("store:nowhere", "", "", "", "audit-evidence", ""),
        facets={"records-actor": "yes"},
    )
    written = ControlFacts(
        control=DB_CONTROL,
        name="Audit",
        facts=[ControlFact(answer=wrong, state="written")],
    )
    with pytest.raises(ValueError, match="The Control “Audit” cannot apply:"):
        refuse_disagreement(
            [written],
            _scope_graph(valid_model()),
            lambda facts: check_fact_answers(facts, valid_model(), None, reopen=True),
        )


def _zone_controls(count: int, elements: int):
    """``count`` Controls that state the same facts of one zone, in two
    orders, and a model with ``elements`` processes in that zone."""
    zone = "boundary:zone"
    base = valid_model()
    model = base.model_copy(
        update={
            "trust_boundaries": [
                base.trust_boundaries[0].model_copy(update={"id": zone, "name": "Zone"})
            ],
            "processes": [
                base.processes[0].model_copy(
                    update={
                        "id": f"process:p{at}",
                        "name": f"P{at}",
                        "trust_zone": zone,
                    }
                )
                for at in range(elements)
            ],
            "data_flows": [],
        }
    )
    facts = [
        {"key": ["", "", "", "", name, ""]}
        | (
            {"value": kind.protects}
            if kind.answer == "choice"
            else {"facets": {facet.id: facet.protects for facet in kind.facets}}
        )
        for name, kind in QUESTION_KINDS.items()
        if kind.answer != "text"
    ]
    copies = [
        CopiedControl(
            document=ControlDocument.model_validate(
                {
                    "id": f"control-{at:032x}",
                    "name": f"C{at}",
                    "scope": {"type": "boundary", "name": "Zone"},
                    "facts": facts if at % 2 else facts[::-1],
                    "rows": [],
                }
            ),
            rows=[],
        )
        for at in range(count)
    ]
    return copies, model, len(facts)


def test_the_work_of_a_pause_grows_with_the_distinct_facts():
    """Controls that state one fact share its object on each element, so each
    Control stays a writer of each fact, and the answer check, the page and
    the row of the waiting job read each fact of each element once."""
    copies, model, kinds = _zone_controls(count=6, elements=5)
    distinct = kinds * 5
    graph = RecordGraph.of_extracted(model, None)
    entries = with_own_answers(
        control_facts(copies, None, graph, _scope_graph(model)), []
    )
    checked = []

    refuse_disagreement(
        entries,
        _scope_graph(model),
        lambda written: checked.extend(fact.key for fact in written),
    )

    assert [len(entry.writes()) for entry in entries] == [distinct] * 6
    assert len(checked) == len(set(checked)) == distinct
    facts, stated_by = fact_offer(entries, _scope_graph(model))
    assert len(facts) == distinct
    assert [sorted(at) for at in stated_by.values()] == [list(range(distinct))] * 6
    kept = facts_once(entries)
    assert [len(entry.facts) for entry in kept] == [distinct, 0, 0, 0, 0, 0]


def _random_entries(rng: random.Random) -> list[ControlFacts]:
    """Controls that share some facts and state others in their own words: the
    same key with another detail, or with other facets of its kind."""
    kind = QUESTION_KINDS["audit-evidence"]
    states: dict[str, FactState] = {
        "store:a": "written",
        "store:b": "changed",
        "store:c": "stated",
    }
    pool = [
        ControlFact(
            answer=FactAnswer(
                key=(element, "encryption_at_rest", "", "", "", ""),
                value="AES-256",
                detail=detail,
            ),
            state=state,
            stated="KMS" if state == "stated" else "",
        )
        for element, state in states.items()
        for detail in ("", "d1", "d2")
    ]
    for detail in ("", "d1", "d2"):
        asked = rng.sample(kind.facets, rng.randint(1, len(kind.facets)))
        answer = FactAnswer.model_validate(
            {
                "key": ("store:a", "", "", "", "audit-evidence", ""),
                "facets": {facet.id: facet.protects for facet in asked},
                "detail": detail,
            }
        )
        pool.append(ControlFact(answer=answer, state="written"))

    def stated_by_one() -> list[ControlFact]:
        # A Control states each fact once.
        chosen = {fact.answer.key: fact for fact in rng.sample(pool, len(pool))}
        return rng.sample(list(chosen.values()), rng.randint(1, len(chosen)))

    return [
        ControlFacts(control=f"control-{at:032x}", name=f"C{at}", facts=stated_by_one())
        for at in range(rng.randint(1, 5))
    ]


def test_the_row_of_a_waiting_job_gives_the_answers_of_its_controls():
    """A new analysis reads the row, and a continue reads each Control. Both
    get each answer with the same value, facets and detail, in one order. The
    row holds each fact once."""
    rng = random.Random(7)
    for _ in range(500):
        entries = _random_entries(rng)
        kept = facts_once(entries)
        assert (
            control_answers(kept).model_dump_json()
            == control_answers(entries).model_dump_json()
        )
        keys = [fact.answer.key for entry in kept for fact in entry.facts]
        assert len(keys) == len(set(keys))


def test_the_section_reads_each_row_of_a_block_once_at_the_limits(monkeypatch):
    """The Controls section builds one index of a block, which holds no row
    of the block, and reads every row of every Control against it. The
    inputs are at the STRIDE claim bound (each lane at
    ``MAX_CLAIMS_PER_BATCH``), with 50 Controls of six rows that each cover
    every claim."""
    lanes = PACKAGES["stride"].lanes
    ids = [f"control-{index:032x}" for index in range(50)]
    copies = [
        _copied(
            control,
            {"type": "application", "name": ""},
            [_row(lane, "stride") for lane in lanes],
        )
        for control in ids
    ]
    threats = [
        sample_threat(f"S-{index:04d}")
        for index in range(len(lanes) * MAX_CLAIMS_PER_BATCH)
    ]
    rows = [
        MitigatingRow(claim_id=threat.id, control=control, unit="spoofing")
        for threat in threats
        for control in ids
    ]
    block = sample_analysis([], mitigated_claims=threats, mitigating_rows=rows)
    built = []
    index = job_controls._block_index
    monkeypatch.setattr(
        job_controls, "_block_index", lambda one: built.append(one) or index(one)
    )

    section = controls_section(copies, None, None, _scope_graph(valid_model()), [block])

    assert built == [block]
    assert sum(len(entry.rows) for entry in section) == len(ids) * len(lanes)
    assert len(section[0].rows[0].findings) == len(threats)


def test_the_page_and_the_exports_name_a_covering_row_alike():
    """``mitigating_controls`` and the report page's ``coveringNames`` read
    one join: each row by its Control and unit, an empty name for a row that
    the section does not hold, and no inherited property of a key."""
    copy = _app(_row("spoofing", "stride"))
    block = sample_analysis(
        [],
        mitigated_claims=[sample_threat()],
        mitigating_rows=[
            MitigatingRow(claim_id="S-01", control=control, unit=unit)
            for control, unit in (
                (APP_CONTROL, "spoofing"),
                (APP_CONTROL, "tampering"),
                ("constructor", "name"),
                (APP_CONTROL, "constructor"),
            )
        ],
    )
    section = controls_section([copy], None, None, _scope_graph(valid_model()), [block])
    exported = mitigating_controls(block, section)
    stride = PACKAGES["stride"].display_name
    assert exported == {
        "S-01": [f"Control a ({stride} spoofing (version 1.0))", "", "", ""]
    }

    rows = [row.model_dump() for row in block.mitigating_rows]
    names = row_names(section)["stride"]
    printed = run_viewer_helpers(
        "console.log(JSON.stringify(Object.fromEntries(coveringNames("
        f"{json.dumps(rows)}, {json.dumps(names)}))));"
    )
    assert printed == exported
