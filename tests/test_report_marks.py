"""The marks a report shows beside a judgement that code cannot prove (ADR
0157), end to end
through a scripted job, and the report's own checks of them on load."""

from __future__ import annotations

import json
import logging
from collections import Counter
from functools import cache

import pytest

from evals.harness.bundle import read_report
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from katra import Report, graph, graph_state, reading_origins, report_marks
from katra.api import MAX_SOURCES_PER_BODY
from katra.assertions import assertion_id
from katra.basis import unbased_attributes, unbased_controls
from katra.claims import ClaimSources, Ground, MitigatingRow
from katra.graph_api import RecordGraph
from katra.grounding import meaning_moved
from katra.jobs import Checkpoint, JobRecord, PipelineCompleted, Resumption
from katra.model_size import MAX_ELEMENTS
from katra.pipeline import _seeded_state
from katra.readings import ElementType, TypedDfd
from katra.report_marks import (
    ADDED_BY_ANALYST,
    UNBASED_ATTRIBUTE,
    UNBASED_CONTROL,
    analyst_added,
    claim_sources,
    rest_only_lines,
    sources_line,
    unbased_attribute_line,
    unverified_line,
)
from katra.sources import ANSWERS_LABEL, DEFAULT_DESCRIPTION_LABEL, Source, text_digest
from katra.system_model import cited_report
from tests.factories import (
    DESCRIPTION_TEXT,
    claims_json,
    dfd_element,
    dfd_flow,
    reading_source,
    sample_draft,
    sample_proposal,
    sample_selection,
    valid_model,
    valid_reading,
)
from tests.factories import scripted_pipeline as build
from tests.graph_memory import MemoryGraph
from tests.test_framework_units import BASELINE_REPORTS
from tests.test_pipeline import block, happy_replies, job, run
from webapp.report_export import report_csv, report_markdown
from webapp.report_page import _marks_payload

SPOOFING = graph_state.Lane("stride", "spoofing").node_name
JOB_SOURCES = {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT}


def graph_of_report(report: Report) -> RecordGraph:
    """The typed graph of ``report``, as each view of it builds."""
    return RecordGraph.of_projected(report.system_model, report.assertion_catalog)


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
            RecordGraph.of_projected(valid_model(), None),
            {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT},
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
            RecordGraph.of_projected(valid_model(), None),
            {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT},
        )
        record = job()
        held = Checkpoint(
            system_model=valid_model(), assertions=None, unbased_controls=flags
        )
        record.resumption = Resumption(
            parent_id="parent", checkpoint=held, follow_up=False
        )
        seeded = _seeded_state(record)
        assert seeded[graph_state.STATE_UNBASED_CONTROLS] == [
            flag.model_dump(mode="json") for flag in flags
        ]

    def test_a_head_only_drive_hands_its_flags_to_the_checkpoint(self):
        flags = unbased_controls(
            RecordGraph.of_projected(valid_model(), None),
            {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT},
        )
        state = {
            graph_state.STATE_VALID_MODEL: valid_model().model_dump(mode="json"),
            graph_state.STATE_UNBASED_CONTROLS: [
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
        expected = unbased_attributes(
            RecordGraph.of_projected(valid_model(), None), JOB_SOURCES
        )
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
        } in _marks_payload(report, graph_of_report(report))["unbased"]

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
        flags = unbased_attributes(
            RecordGraph.of_projected(valid_model(), None), JOB_SOURCES
        )
        record = job()
        held = Checkpoint(
            system_model=valid_model(), assertions=None, unbased_attributes=flags
        )
        record.resumption = Resumption(
            parent_id="parent", checkpoint=held, follow_up=False
        )
        seeded = _seeded_state(record)
        assert seeded[graph_state.STATE_UNBASED_ATTRIBUTES] == [
            flag.model_dump(mode="json") for flag in flags
        ]

    def test_a_head_only_drive_hands_its_flags_to_the_checkpoint(self):
        flags = unbased_attributes(
            RecordGraph.of_projected(valid_model(), None), JOB_SOURCES
        )
        state = {
            graph_state.STATE_VALID_MODEL: valid_model().model_dump(mode="json"),
            graph_state.STATE_UNBASED_ATTRIBUTES: [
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


def added(
    dfd: TypedDfd,
    elements: tuple[str, ...] = (),
    flows: tuple[int, ...] = (),
    boundaries: tuple[str, ...] = (),
) -> TypedDfd:
    """``dfd`` with the origin ``added`` on the named elements and trust
    boundaries and on the flows at the given positions."""

    def origin(item, chosen: bool):
        return item.model_copy(update={"origin": "added"}) if chosen else item

    return dfd.model_copy(
        update={
            "elements": tuple(
                origin(each, each.name in elements) for each in dfd.elements
            ),
            "trust_boundaries": tuple(
                origin(each, each.name in boundaries) for each in dfd.trust_boundaries
            ),
            "data_flows": tuple(
                origin(each, at in flows) for at, each in enumerate(dfd.data_flows)
            ),
        }
    )


def typed(dfd: TypedDfd, name: str, kind: ElementType) -> TypedDfd:
    """``dfd`` with the element ``name`` of the type ``kind``."""
    return dfd.model_copy(
        update={
            "elements": tuple(
                each.model_copy(update={"type": kind}) if each.name == name else each
                for each in dfd.elements
            )
        }
    )


def added_in(model, readings: list[TypedDfd]) -> list[str]:
    """The marks of :func:`analyst_added` on the typed graph of ``model``."""
    return analyst_added(RecordGraph.of_projected(model, None), readings)


LOGIN = "flow:entity:customer>process:web-app>login"
STORE_ORDER = "flow:process:web-app>store:orders-db>store-order"


class TestTheItemsTheAnalystAdded:
    """A report element or data flow is marked when exactly one item of the
    job's confirmed readings matches it and that item has the origin
    ``added`` (story 16). A missing mark is the safe error."""

    def test_an_added_element_marks_the_element_of_its_id(self):
        reading = added(valid_reading(), elements=("Web App",))
        assert added_in(valid_model(), [reading]) == ["process:web-app"]

    def test_an_item_the_reading_read_marks_nothing(self):
        assert added_in(valid_model(), [valid_reading()]) == []

    def test_an_added_trust_boundary_marks_the_boundary_of_its_id(self):
        reading = added(valid_reading(), boundaries=("Internet",))
        assert added_in(valid_model(), [reading]) == ["boundary:internet"]

    def test_the_match_calls_the_element_id_function(self, monkeypatch):
        called = []
        make = reading_origins.derive_node_id

        def spy(prefix, name):
            called.append(name)
            return make(prefix, name)

        monkeypatch.setattr(reading_origins, "derive_node_id", spy)
        reading = added(valid_reading(), elements=("Web App",))
        assert added_in(valid_model(), [reading]) == ["process:web-app"]
        assert "Web App" in called

    def test_an_added_element_of_an_unknown_type_marks_nothing(self):
        reading = added(valid_reading(), elements=("Web App",))
        elements = tuple(
            each.model_copy(update={"type": "unknown"})
            if each.name == "Web App"
            else each
            for each in reading.elements
        )
        reading = reading.model_copy(update={"elements": elements})
        assert added_in(valid_model(), [reading]) == []

    def test_an_id_that_two_items_carry_marks_nothing(self):
        first = added(valid_reading(), elements=("Web App",))
        assert added_in(valid_model(), [first, valid_reading()]) == []
        assert added_in(valid_model(), [first, first]) == []

    def test_a_read_item_of_another_type_and_one_name_blocks_the_mark(self):
        """The gate pairs a reading's element with a model element by its
        name, of any type, so a read item of that name may be the one the
        model holds."""
        added_app = added(valid_reading(), elements=("Web App",))
        for kind in ("unknown", "data_store"):
            read_app = typed(valid_reading(), "Web App", kind)
            assert added_in(valid_model(), [read_app, added_app]) == []

    def test_a_read_name_of_one_slug_in_the_same_reading_blocks_the_mark(self):
        reading = added(valid_reading(), elements=("Web App",))
        twin = dfd_element("web-app", "unknown", None)
        reading = TypedDfd.model_validate(
            reading.model_dump()
            | {"elements": [*reading.model_dump()["elements"], twin]}
        )
        assert added_in(valid_model(), [reading]) == []

    def test_a_read_flow_with_an_unknown_end_blocks_the_mark(self):
        read_app = typed(valid_reading(), "Web App", "unknown")
        added_login = added(valid_reading(), flows=(0,))
        assert added_in(valid_model(), [read_app, added_login]) == []

    def test_an_added_flow_of_another_end_type_marks_nothing(self):
        """The reading's own Element IDs of the ends must be the data flow's
        ends, though the gate pairs an end of another type by its name."""
        reading = typed(added(valid_reading(), flows=(0,)), "Web App", "data_store")
        assert added_in(valid_model(), [reading]) == []

    def test_an_added_flow_marks_the_flow_between_its_ends(self):
        reading = added(valid_reading(), flows=(0,))
        assert added_in(valid_model(), [reading]) == [LOGIN]

    def test_a_one_way_flow_marks_no_flow_the_other_way(self):
        reading = added(valid_reading(), flows=(0,))
        [login, order] = reading.data_flows
        turned = login.model_copy(
            update={"source": login.destination, "destination": login.source}
        )
        reading = reading.model_copy(update={"data_flows": (turned, order)})
        assert added_in(valid_model(), [reading]) == []
        both = turned.model_copy(update={"direction": "two_ways"})
        reading = reading.model_copy(update={"data_flows": (both, order)})
        assert added_in(valid_model(), [reading]) == [LOGIN]

    def test_a_flow_that_two_reading_flows_match_marks_nothing(self):
        reading = added(valid_reading(), flows=(0,))
        [login, order] = reading.data_flows
        twice = reading.model_copy(update={"data_flows": (login, login, order)})
        assert added_in(valid_model(), [twice]) == []

    def test_an_added_flow_that_two_report_flows_match_marks_neither(self):
        model = valid_model()
        [login, order] = model.data_flows
        second = login.model_copy(
            update={"id": f"{LOGIN}-again", "name": "Login again"}
        )
        model = model.model_copy(update={"data_flows": [login, second, order]})
        reading = added(valid_reading(), flows=(0,))
        assert added_in(model, [reading]) == []


def report_with_reading(dfd: TypedDfd) -> Report:
    """The report of a scripted job whose Sources are the description and a
    confirmed reading that holds ``dfd``."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="idp|user-1",
        sources=[Source.description(DESCRIPTION_TEXT), reading_source(dfd=dfd)],
        system_name="Order Service",
        frameworks=sample_selection(),
    )
    record.transition("running")
    pipeline, _ = build(happy_replies())
    outcome, _ = run(pipeline, record)
    assert isinstance(outcome, PipelineCompleted)
    return outcome.report


def test_the_mark_reads_each_reading_at_the_item_limits():
    """A job holds at most ``MAX_SOURCES_PER_BODY`` Sources, and a confirmed
    reading at most ``MAX_ELEMENTS`` items. The mark reads that many readings,
    and the added item of the last reading still marks."""
    elements = [dfd_element(f"Store {at}", "data_store", None) for at in range(75)]
    flows = [dfd_flow(f"Store {at}", f"Store {at + 1}", "copy") for at in range(74)]
    full = TypedDfd.model_validate(
        {
            "trust_boundaries": [],
            "elements": elements,
            "data_flows": flows,
            "end_marks": [],
            "added_elements": [],
            "open_groups": [],
        }
    )
    assert full.items() == MAX_ELEMENTS - 1
    readings = [full] * (MAX_SOURCES_PER_BODY - 1)
    readings.append(added(valid_reading(), elements=("Web App",)))
    assert added_in(valid_model(), readings) == ["process:web-app"]


class TestTheReportMarksWhatTheAnalystAdded:
    """The report carries each element and data flow that the analyst added
    to a confirmed reading in ``analyst_added``, a field that code reads,
    and each view of the report shows it as text."""

    def test_the_report_carries_each_added_element_and_flow(self):
        reading = added(valid_reading(), elements=("Web App",), flows=(1,))
        report = report_with_reading(reading)
        assert report.analyst_added == ["process:web-app", STORE_ORDER]

    def test_a_resumed_run_marks_from_the_readings_of_its_sources(self):
        """A resumed run seeds its readings from its Sources again, so its
        report carries the mark of the first run."""
        reading = added(valid_reading(), elements=("Web App",))
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="idp|user-1",
            sources=[Source.description(DESCRIPTION_TEXT), reading_source(dfd=reading)],
            system_name="Order Service",
            frameworks=sample_selection(),
            resumption=Resumption(
                follow_up=False,
                parent_id="job-parent",
                checkpoint=Checkpoint(system_model=valid_model(), assertions=None),
            ),
        )
        record.transition("running")
        pipeline, _ = build({}, entry=graph.ENTRY_RESUME)
        outcome, visited = run(pipeline, record)
        assert isinstance(outcome, PipelineCompleted)
        assert graph.EXTRACT_NODE not in visited
        assert outcome.report.analyst_added == ["process:web-app"]

    def test_a_job_with_no_reading_marks_nothing(self):
        assert report_of(happy_replies()).analyst_added == []

    def test_an_id_that_names_no_element_fails_the_load(self):
        payload = report_of(happy_replies()).model_dump(mode="json")
        payload["analyst_added"] = ["process:ghost"]
        with pytest.raises(ValueError, match="not an element"):
            Report.model_validate(payload)

    def test_the_markdown_export_shows_each_mark(self):
        report = report_with_reading(added(valid_reading(), elements=("Web App",)))
        text = report_markdown("Order Service", report, [])
        assert f"- Web App. {ADDED_BY_ANALYST}." in text

    def test_the_page_gets_the_words_of_the_mark(self):
        report = report_of(happy_replies())
        payload = _marks_payload(report, graph_of_report(report))
        assert payload["analyst_added"] == ADDED_BY_ANALYST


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
            found.all_claims(),
            RecordGraph.of_projected(report.system_model, report.assertion_catalog),
        )


def _ground_claims(model, catalog) -> list:
    """One draft for each ground of the Evidence Catalog of ``model``, for
    each probe ground of ``tests/test_graph_api.py``, and for a quote."""
    from katra.evidence import evidence_catalog
    from tests.test_graph_api import _probes

    grounds = [
        *evidence_catalog(model, catalog).values(),
        *_probes(model),
        Ground(kind="quote", text="a quote", source_label=DEFAULT_DESCRIPTION_LABEL),
    ]
    return [
        sample_draft(f"S-{index:02d}", grounds=[ground])
        for index, ground in enumerate(grounds, start=1)
    ]


@cache
def _graph_inputs() -> dict[str, tuple]:
    """Each projected corpus case of ``tests/test_graph_api.py``, and each
    hand-made fixture there."""
    from tests import test_graph_api as inputs

    found = {name: inputs._projected(name) for name in inputs.corpus_inputs()}
    return found | {name: inputs.fixture(name) for name in inputs.FIXTURES}


class TestTheSourcesOfAClaim:
    """The record graph and the memory graph give the same Sources of a
    claim, and the order of the places of a ground does not change them."""

    @pytest.mark.parametrize("name", sorted(_graph_inputs()))
    def test_each_graph_gives_the_same_sources(self, name):
        model, catalog = _graph_inputs()[name]
        claims = _ground_claims(model, catalog)

        found = claim_sources(claims, RecordGraph.of_projected(model, catalog))

        assert found == claim_sources(claims, MemoryGraph.of_projected(model, catalog))
        assert any(entry.quoted or entry.cited for entry in found)

    def test_the_order_of_the_places_of_a_ground_does_not_change_the_sources(
        self, monkeypatch
    ):
        """A ground can be about two places, such as the subject and the zone
        of a ``network-membership`` row. The places are a set, so the rule
        reads them in sorted order."""
        model = valid_model()
        [entity] = model.external_entities
        [process] = model.processes
        relabel = {entity.id: "Network notes", process.id: "Notes"}
        model = model.model_copy(
            update={
                kind: [
                    element.model_copy(
                        update={
                            "citations": [
                                citation.model_copy(
                                    update={"label": relabel[element.id]}
                                )
                                for citation in element.citations
                            ]
                        }
                    )
                ]
                for kind, element in (
                    ("external_entities", entity),
                    ("processes", process),
                )
            }
        )
        claims = [
            sample_draft(
                "S-01",
                grounds=[
                    Ground(
                        kind="unknown-attribute",
                        element_id=process.id,
                        attribute="technology",
                    )
                ],
            )
        ]

        def sources(order: list[str]) -> list[ClaimSources]:
            monkeypatch.setattr(
                report_marks, "graph_ground_places", lambda ground, graph: order
            )
            return claim_sources(claims, RecordGraph.of_projected(model, None))

        [entry] = sources([process.id, entity.id])
        assert entry.cited == ["Network notes", "Notes"]
        assert sources([entity.id, process.id]) == [entry]

    def test_an_assertion_ground_names_the_sources_of_each_row_of_its_id(self):
        """Two rows can state one assertion (ADR 0180, section 2). The ground
        names the Source of each row, in record order."""
        from tests.test_graph_api import SHARED_ID, SPOKEN, fixture

        model, catalog = fixture(SHARED_ID)
        claims = [
            sample_draft(
                "S-01",
                grounds=[Ground(kind="assertion", assertion=assertion_id(SPOKEN))],
            )
        ]
        expected = [ANSWERS_LABEL, "Design notes"]

        for graph_of in (RecordGraph, MemoryGraph):
            [entry] = claim_sources(claims, graph_of.of_projected(model, catalog))
            assert entry.quoted == expected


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

    @pytest.mark.parametrize("place", ["mitigated_claims", "rejected_claims"])
    def test_the_markdown_export_shows_the_mark_in_each_list_of_claims(self, place):
        report = self.report()
        found = block(report)
        row = MitigatingRow(claim_id="S-01", control="control-a", unit="spoofing")
        moved = found.model_copy(
            update={"claims": [], "mitigating_rows": [row], place: found.claims}
        )
        report = report.model_copy(update={"analyses": [moved]})
        [mark] = found.unverified_grounds
        assert f"  - {unverified_line(mark)}" in report_markdown("Service", report, [])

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

        [found] = Report.model_validate(cited_report(archived)).analyses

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
        for path in CORPUS_DIR.rglob("*")
        if path.is_file() and path.suffix in {".md", ".txt", ".vtt", ".mmd"}
        for text in [path.read_text(encoding="utf-8", errors="replace")]
    }
    claims: Counter[str] = Counter()
    refused: Counter[str] = Counter()
    reports = flagged = 0
    for path in sorted((REPO_ROOT / "evals/baselines").rglob("*.report.json")):
        report = read_report(path)
        sources = {ref.label: texts.get(ref.sha256) for ref in report.input.sources}
        if all(sources.values()):
            reports += 1
            flagged += bool(
                unbased_controls(
                    RecordGraph.of_projected(report.system_model, None), sources
                )
            )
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
