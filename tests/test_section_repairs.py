"""The repair of a merged model keeps what code wrote (#2804, ADR 0174)."""

from __future__ import annotations

import pytest

from katra import graph, graph_state
from katra.merge import assemble
from katra.system_model import (
    CODE_RECORD_FIELDS,
    DroppedCitation,
    DroppedStub,
    cited_element,
    emitted_model,
)
from katra.validation import (
    ValidationIssue,
    citation_faults,
    kept_excerpt_repairs,
    overlay_repair,
    parse_and_validate,
    shown_citations,
)
from tests.factories import valid_model
from tests.test_graph import FRAMEWORKS, KEYS, FakeContext
from tests.test_merge import _process, _store, _unit

SOURCES = {"Doc": "the API serves orders", "Other": "the API again and the DB rows"}


def _merged() -> dict:
    """A merged model with the zone that code wrote, an element with two
    citations, and a dropped stub."""
    one = _unit("Doc", processes=[_process("API", "the API serves orders")])
    two = _unit(
        "Other",
        processes=[_process("API", "the API again")],
        data_stores=[_store("DB", "the DB rows")],
    )
    model = assemble([one, two], {}).model(None)
    model.dropped_stubs = [
        DroppedStub(name="Ledger", element_type="store", label="Doc", flows=[])
    ]
    return model.model_dump(mode="json")


def test_a_whole_scope_repair_keeps_the_zone_the_records_and_each_citation():
    """D1: a repair of the whole model sees no code-written zone, and code
    puts the zone, its records and the citations it did not read back."""
    merged = _merged()
    merged["capabilities"] = [
        {
            "capability": "not-a-capability",
            "state": "present",
            "source_excerpt": "the API serves orders",
            "source_label": "Doc",
            "origin": "field",
            "basis": "a probe",
        }
    ]
    ctx = FakeContext(**{graph_state.STATE_MERGED_MODEL: merged})

    first = graph.validate_extraction(
        ctx, KEYS, FRAMEWORKS, emitted_model(merged), SOURCES
    )

    assert first.actions.route == graph.ROUTE_INVALID
    assert ctx.state[graph_state.STATE_REPAIR_BASELINE]["scope"] == "whole"
    assert merged["covering_zone"] in ctx.state[graph_state.STATE_PREVIOUS_MODEL]
    repaired = emitted_model(merged)
    repaired["trust_boundaries"] = [
        {**b, "kind": "network", "source_excerpt": "the API serves orders"}
        for b in repaired["trust_boundaries"]
    ]

    second = graph.validate_extraction(ctx, KEYS, FRAMEWORKS, repaired, SOURCES)

    assert second.actions.route == graph.ROUTE_VALID
    published = ctx.state[graph_state.STATE_VALID_MODEL]
    (zone,) = published["trust_boundaries"]
    assert zone == next(b for b in merged["trust_boundaries"])
    assert published["assumptions"] == merged["assumptions"]
    assert published["covering_zone"] == zone["id"]
    assert published["dropped_stubs"] == merged["dropped_stubs"]
    (api,) = published["processes"]
    assert len(api["citations"]) == 2


def test_an_elements_scope_repair_that_names_the_zone_gets_it_back_unchanged():
    previous = _merged()
    zone_id = previous["covering_zone"]
    repaired = {
        **previous,
        "trust_boundaries": [
            {**b, "kind": "network", "description": "rewritten"}
            for b in previous["trust_boundaries"]
        ],
    }

    restored, _ = overlay_repair(previous, repaired, "elements", [zone_id], {}, {})

    assert restored["trust_boundaries"] == previous["trust_boundaries"]
    assert restored["covering_zone"] == zone_id


@pytest.mark.parametrize("key", sorted(CODE_RECORD_FIELDS))
def test_a_model_answer_that_holds_a_code_record_is_refused(key):
    """D2: each key that code writes is refused on a model's answer."""
    answer = emitted_model(_merged()) | {key: [] if key != "covering_zone" else "x"}

    model, issues = parse_and_validate(answer, normalize_ids=True, answer=True)

    assert model is None
    assert [issue.code for issue in issues] == ["schema"]
    assert key in issues[0].message


#: The reviewer's probe of E1: a source, the first answer and the repair's.
SOURCE = (
    "Customers log in to the web app; customers log in from the browser."
    " The web app runs on Cloud Run, and orders are stored in Postgres."
    " The application sends every order to the queue."
)
FIRST = "aplication sends evry order"
REPAIRED = "applicaton sends every ordr"


def _probe(excerpt: str, *, fault: bool) -> dict:
    """A one-call answer whose web app quotes ``excerpt``. With ``fault``,
    the answer also places the web app in a zone that names no boundary."""
    model = emitted_model(valid_model().model_dump(mode="json"))
    model["processes"][0]["source_excerpt"] = excerpt
    if fault:
        model["processes"][0]["trust_zone"] = "boundary:nowhere"
    return model


def _zoneless(model: dict) -> dict:
    """``model`` with no zone and each element unplaced: an issue that names
    no element, so the repair is of the whole model."""
    unplaced = {
        group: [{**e, "trust_zone": "unknown"} for e in model[group]]
        for group in ("external_entities", "processes", "data_stores")
    }
    return model | unplaced | {"trust_boundaries": []}


def _first_record(ctx: FakeContext, first: dict, repaired: dict) -> list[str]:
    """The ``written`` of each excerpt repair of the web app after the two
    gates."""
    sources = {"System description": SOURCE}
    issued = graph.validate_extraction(ctx, KEYS, FRAMEWORKS, first, sources)
    assert issued.actions.route == graph.ROUTE_INVALID
    assert [
        r["written"]
        for r in ctx.state[graph_state.STATE_REPAIR_BASELINE]["model"][
            "excerpt_repairs"
        ]
    ] == [FIRST]
    graph.validate_extraction(ctx, KEYS, FRAMEWORKS, repaired, sources)
    published = ctx.state[graph_state.STATE_VALID_MODEL]
    return [
        r["written"]
        for r in published["excerpt_repairs"]
        if r["element_id"] == "process:web-app"
    ]


def test_an_elements_scope_repair_keeps_the_repairs_record_of_a_one_call_job():
    """E1, the probe on the elements scope: the report holds the record of
    the repair's gate, which describes the final excerpt."""
    ctx = FakeContext()

    written = _first_record(
        ctx, _probe(FIRST, fault=True), _probe(REPAIRED, fault=False)
    )

    assert ctx.state[graph_state.STATE_MODEL_REPAIR]["scope"] == "elements"
    assert written == [REPAIRED]


def test_a_whole_scope_repair_keeps_the_repairs_record_of_a_one_call_job():
    """E1, the probe on the whole scope."""
    ctx = FakeContext()

    written = _first_record(
        ctx, _zoneless(_probe(FIRST, fault=False)), _probe(REPAIRED, fault=False)
    )

    assert ctx.state[graph_state.STATE_MODEL_REPAIR]["scope"] == "whole"
    assert written == [REPAIRED]


def test_the_one_reader_keeps_a_first_record_whose_citation_is_unchanged():
    previous = valid_model().model_dump(mode="json")
    record = {
        "element_id": "process:web-app",
        "citation": 0,
        "written": FIRST,
        "similarity": 0.9,
        "scan_complete": True,
    }
    previous["excerpt_repairs"] = [record]
    changed = {
        **previous,
        "processes": [
            {
                **previous["processes"][0],
                "citations": [
                    {**previous["processes"][0]["citations"][0], "excerpt": "another"}
                ],
            }
        ],
    }

    assert kept_excerpt_repairs(previous, {}, previous) == [record]
    assert kept_excerpt_repairs(previous, {}, changed) == []


def test_a_refused_citation_that_the_repair_did_not_read_is_removed_with_a_record():
    """E2, the probe: [refused 0, good 1, refused 2]. The repair reads 0 and
    writes it again, code keeps 1 and removes 2."""
    previous = valid_model().model_dump(mode="json")
    process = previous["processes"][0]
    good = process["citations"][0]
    bad = {"excerpt": "no such words", "label": "System description", "speaker": ""}
    process["citations"] = [bad, good, {**bad, "excerpt": "other words"}]
    issues = [
        ValidationIssue(
            code="unverifiable-excerpt",
            message="m",
            element_id="process:web-app",
            field="source_excerpt",
            citation=index,
        )
        for index in (0, 2)
    ]
    written = {**good, "excerpt": "the web app runs on Cloud Run"}
    repaired = {**previous, "processes": [{**process, "citations": [written]}]}

    restored = overlay_repair(
        previous,
        repaired,
        "whole",
        [],
        shown_citations(issues),
        citation_faults(issues, previous),
    )[0]

    assert restored["processes"][0]["citations"] == [written, good]
    (dropped,) = restored["dropped_citations"]
    assert (dropped["element_id"], dropped["citation"], dropped["code"]) == (
        "process:web-app",
        2,
        "unverifiable-excerpt",
    )


def test_each_refused_citation_is_the_typed_record_of_its_removal():
    """``citation_faults`` gives a :class:`DroppedCitation` for each citation
    that the citation rule refuses, with the label that the citation holds."""
    previous = valid_model().model_dump(mode="json")
    citation = previous["processes"][0]["citations"][0]
    issue = ValidationIssue(
        code="unverifiable-excerpt",
        message="m",
        element_id="process:web-app",
        field="source_excerpt",
        citation=0,
    )

    assert citation_faults([issue], previous) == {
        "process:web-app": [
            DroppedCitation(
                element_id="process:web-app",
                citation=0,
                label=citation["label"],
                code="unverifiable-excerpt",
            )
        ]
    }


@pytest.mark.parametrize("held", ["store:ledger", "process:ledger"])
def test_a_dropped_stub_record_goes_where_the_final_model_holds_it(held):
    """E3: by the stub's ID, or by the slug rule of ``follow_by_slug``."""
    previous = _merged()
    prefix = held.split(":")[0]
    element = (
        _store("Ledger", "the DB rows")
        if prefix == "store"
        else _process("Ledger", "the DB rows")
    )
    group = "data_stores" if prefix == "store" else "processes"
    repaired = {**previous, group: [*previous[group], cited_element(element)]}

    restored = overlay_repair(previous, repaired, "whole", [], {}, {})[0]

    assert restored["dropped_stubs"] == []


def test_a_dropped_stub_record_stays_beside_a_boundary_of_its_slug():
    """A stub follows only an element of an endpoint class by its slug, in
    the merge and in the repair, so a trust boundary named "Ledger" holds
    no stub."""
    previous = _merged()
    boundary = {**previous["trust_boundaries"][0], "name": "Ledger"}
    boundary["id"] = "boundary:ledger"
    repaired = {
        **previous,
        "trust_boundaries": [*previous["trust_boundaries"], boundary],
    }

    restored = overlay_repair(previous, repaired, "whole", [], {}, {})[0]

    assert [stub["name"] for stub in restored["dropped_stubs"]] == ["Ledger"]


def _three_citations(excerpts: list[str]) -> tuple[dict, dict]:
    """A one-call model whose web app quotes ``excerpts``, and the source."""
    previous = valid_model().model_dump(mode="json")
    label = previous["processes"][0]["citations"][0]["label"]
    previous["processes"][0]["citations"] = [
        {"excerpt": e, "label": label, "speaker": ""} for e in excerpts
    ]
    return previous, {label: SOURCE}


def _refused(previous: dict, *citations: int) -> dict:
    """The record of each refused citation of the process of ``previous``."""
    issues = [
        ValidationIssue(
            code="unverifiable-excerpt",
            message="m",
            element_id="process:web-app",
            field="source_excerpt",
            citation=citation,
        )
        for citation in citations
    ]
    return citation_faults(issues, previous)


def test_a_record_keeps_its_citation_after_an_earlier_citation_is_dropped():
    """G1, the probe: [refused 0, refused 1, snapped 2]. The repair reads 0,
    code drops 1, and the record of the snap moves to the final index of
    its citation."""
    previous, _ = _three_citations(["no such words", "other words", "the queue"])
    snap = {
        "element_id": "process:web-app",
        "citation": 2,
        "written": "the queu",
        "similarity": 0.9,
        "scan_complete": True,
    }
    previous["excerpt_repairs"] = [snap]
    written = {**previous["processes"][0]["citations"][0], "excerpt": "the web app"}
    repaired = {
        **previous,
        "excerpt_repairs": [],
        "processes": [{**previous["processes"][0], "citations": [written]}],
    }
    refused = _refused(previous, 0, 1)

    result, _ = overlay_repair(
        previous,
        repaired,
        "elements",
        ["process:web-app"],
        {"process:web-app": 0},
        refused,
    )

    assert [c["excerpt"] for c in result["processes"][0]["citations"]] == [
        "the web app",
        "the queue",
    ]
    assert result["excerpt_repairs"] == [{**snap, "citation": 1}]


def test_one_dropped_citation_is_recorded_once_on_the_elements_scope():
    """G2, the probe: the one overlay writes one record of each drop."""
    previous, _ = _three_citations(["no such words", "the web app", "other words"])
    written = {**previous["processes"][0]["citations"][0], "excerpt": "the web app"}
    repaired = {
        **previous,
        "processes": [{**previous["processes"][0], "citations": [written]}],
    }
    refused = _refused(previous, 0, 2)

    result, _ = overlay_repair(
        previous,
        repaired,
        "elements",
        ["process:web-app"],
        {"process:web-app": 0},
        refused,
    )

    assert [d["citation"] for d in result["dropped_citations"]] == [2]


def test_a_named_element_whose_citation_the_repair_left_keeps_its_record():
    """The keep half: the repair names the element and leaves its quote, so
    the first-gate record of that quote stays."""
    previous = valid_model().model_dump(mode="json")
    record = {
        "element_id": "process:web-app",
        "citation": 0,
        "written": "the web ap runs on Cloud Run",
        "similarity": 0.9,
        "scan_complete": True,
    }
    previous["excerpt_repairs"] = [record]
    repaired = {**previous, "excerpt_repairs": []}
    repaired["processes"] = [{**previous["processes"][0], "technology": "Go"}]

    result, _ = overlay_repair(
        previous, repaired, "elements", ["process:web-app"], {}, {}
    )

    assert result["excerpt_repairs"] == [record]
