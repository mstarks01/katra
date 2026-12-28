"""The repair pass may change what the issues named, and nothing else (#675 D01)."""

import json
from typing import get_args

import pytest

from katra.extraction_gate import (
    PassedExtraction,
    RefusedExtraction,
    judge_extraction,
)
from katra.system_model import (
    DroppedCitation,
    ExcerptRepair,
    SystemModel,
    dumped_ids,
    emitted_model,
    normalize_element_ids,
)
from katra.validation import (
    ValidationIssue,
    citation_faults,
    follow_new_ids,
    overlay_repair,
    refused_text_issues,
    repair_scope,
    shown_citations,
    with_old_ids,
)
from tests.factories import valid_model, valid_reading


def dump():
    return valid_model().model_dump(mode="json")


def with_id(answer, old, new):
    """``answer`` with the element ID ``old`` written as ``new`` in each
    place, the flow IDs included."""
    return json.loads(json.dumps(answer).replace(old, new))


def test_scope_is_the_elements_the_issues_name():
    issues = [
        ValidationIssue(code="invalid-reference", message="m", element_id="flow:a"),
        ValidationIssue(code="illegal-asset-tag", message="m", element_id="store:b"),
    ]
    assert repair_scope(issues) == ("elements", ["flow:a", "store:b"])


def test_an_issue_naming_no_element_makes_the_scope_the_whole_model():
    issues = [
        ValidationIssue(code="invalid-reference", message="m", element_id="flow:a"),
        ValidationIssue(code="no-trust-zones", message="m"),
    ]
    assert repair_scope(issues) == ("whole", [])


LOGIN = "flow:entity:customer>process:web-app>login"
STORE_ORDER = "flow:process:web-app>store:orders-db>store-order"
RETYPED_LOGIN = "flow:process:customer>process:web-app>login"
INTERNAL = "boundary:internal-network"


def drawn(index, element_type):
    """The reading, with its element ``index`` drawn as ``element_type``."""
    reading = valid_reading()
    elements = list(reading.elements)
    elements[index] = elements[index].model_copy(update={"type": element_type})
    return {"Whiteboard": reading.model_copy(update={"elements": tuple(elements)})}


def with_customer_as_process(answer):
    """``answer`` with the customer as a Process, its flow under its new ID."""
    repaired = with_id(answer, "entity:customer", "process:customer")
    customer = repaired["external_entities"].pop()
    del customer["kind"]
    repaired["processes"].append({**repaired["processes"][0], **customer})
    return repaired


def only(answer, *element_ids):
    """``answer`` with the elements ``element_ids`` alone."""
    return {
        group: [entry for entry in entries if entry.get("id") in element_ids]
        for group, entries in answer.items()
    }


def after_repair(answer, repaired, diagrams=None, merged=None):
    """The first gate on ``answer``, or on the model ``merged``, then the gate
    on ``repaired`` laid over it."""
    gate = {"sources": {}, "diagrams": diagrams or {}, "capabilities": ()}
    refused = judge_extraction(answer, merged, None, **gate)
    assert isinstance(refused, RefusedExtraction)
    passed = judge_extraction(repaired, None, refused.baseline, **gate)
    assert isinstance(passed, PassedExtraction)
    assert passed.repair is not None
    return passed


@pytest.mark.parametrize(
    ("flows", "restored"),
    [("returned", []), ("left out", []), ("changed", [RETYPED_LOGIN])],
)
def test_a_repair_that_corrects_a_type_keeps_the_flows(flows, restored):
    """The element has a new ID and the same name, so each flow through it
    moves to the new ID. The model holds one copy of the flow, as the first
    gate held it, and a change to it is put back and recorded."""
    answer = emitted_model(dump())
    repaired = with_customer_as_process(answer)
    if flows == "left out":
        repaired = only(repaired, "process:customer")
    elif flows == "changed":
        repaired["data_flows"][0]["protocol"] = "FTP"

    passed = after_repair(answer, repaired, drawn(0, "process"))

    assert {flow.id: flow.protocol for flow in passed.model.data_flows} == {
        RETYPED_LOGIN: "HTTPS",
        STORE_ORDER: "Postgres wire protocol",
    }
    assert passed.repair.restored == restored


@pytest.mark.parametrize("refused", [False, True])
def test_a_repair_that_corrects_a_type_keeps_the_citations(refused):
    """The citation that the repair did not read stays on the element of the
    new type. Where the gate refused that citation, code removes it and
    records it under the new ID."""
    first = dump()
    second = {"excerpt": "a second quote", "label": "Notes", "speaker": ""}
    first["external_entities"][0]["citations"].append(second)
    issues = [
        ValidationIssue(
            code="unverifiable-excerpt",
            message="m",
            element_id="entity:customer",
            citation=1,
        )
    ]
    judged = judge_extraction(
        {}, first, None, sources={}, diagrams=drawn(0, "process"), capabilities=()
    )
    assert isinstance(judged, RefusedExtraction)
    if refused:
        judged.baseline["refused"] = {
            element_id: [fault.model_dump(mode="json") for fault in faults]
            for element_id, faults in citation_faults(issues, first).items()
        }

    repaired = only(with_customer_as_process(emitted_model(dump())), "process:customer")
    passed = judge_extraction(
        repaired,
        None,
        judged.baseline,
        sources={},
        diagrams=drawn(0, "process"),
        capabilities=(),
    )

    assert isinstance(passed, PassedExtraction)
    customer = passed.model.get("process:customer")
    assert customer is not None
    held = [citation.excerpt for citation in customer.citations]
    records = [
        (record.element_id, record.citation, record.code)
        for record in passed.model.dropped_citations
    ]
    if refused:
        assert "a second quote" not in held
        assert records == [("process:customer", 1, "unverifiable-excerpt")]
    else:
        assert held[1:] == ["a second quote"]
        assert records == []


def test_the_gate_refuses_a_flow_that_ends_at_a_flow_through_a_moved_element():
    """A flow of the repair has the ID of a Process, and a second flow ends at
    that ID, so the second one derives an ID that the schema refuses. The gate
    refuses the repair and does not raise."""
    answer = emitted_model(dump())
    repaired = with_customer_as_process(answer)
    login, store_order = repaired["data_flows"]
    repaired["data_flows"] = [
        store_order | {"id": "process:ghost"},
        login | {"destination": "process:ghost"},
    ]
    gate = {"sources": {}, "diagrams": drawn(0, "process"), "capabilities": ()}

    refused = judge_extraction(answer, None, None, **gate)
    assert isinstance(refused, RefusedExtraction)
    second = judge_extraction(repaired, None, refused.baseline, **gate)

    assert isinstance(second, RefusedExtraction)


def test_each_reference_to_an_element_moves_with_its_id():
    """``with_old_ids`` writes another ID in each field that holds an element
    ID, and ``normalize_element_ids`` derives each one again. The model holds
    an entry in each list whose entries name an element, but ``answered``:
    code writes that list after the gate, from a person's answer."""
    model = valid_model()
    model.excerpt_repairs = [
        ExcerptRepair(
            element_id="process:web-app",
            citation=0,
            written="w",
            similarity=0.9,
            scan_complete=True,
        )
    ]
    model.dropped_citations = [
        DroppedCitation(
            element_id="process:web-app", citation=1, label="Notes", code="c"
        )
    ]
    empty = [
        name
        for name, field in SystemModel.model_fields.items()
        for entry in get_args(field.annotation)
        if {"id", "element_id"} & getattr(entry, "model_fields", {}).keys()
        and not getattr(model, name)
    ]
    assert empty == ["answered", "extracted_values"]
    before = model.model_dump(mode="json")
    other_ids = {element.id: f"{element.id}-x" for element in model.elements()}

    moved = with_old_ids(before, other_ids)

    assert not dumped_ids(before) & {
        value
        for entries in moved.values()
        if isinstance(entries, list)
        for entry in entries
        for value in entry.values()
        if isinstance(value, str)
    }
    assert normalize_element_ids(SystemModel.model_validate(moved)) == model


def test_a_repair_may_keep_either_of_two_elements_of_one_name():
    """The gate names each of the two elements, so the repair can remove the
    second one. The flow through the removed element goes with it."""
    answer = emitted_model(dump())
    cache = {**answer["data_stores"][0], "id": "store:web-app", "name": "Web App"}
    answer["data_stores"].append(cache)
    flow = {**answer["data_flows"][1], "name": "Cache", "destination": "store:web-app"}
    flow["id"] = "flow:process:web-app>store:web-app>cache"
    answer["data_flows"].append(flow)

    passed = after_repair(answer, only(answer, "process:web-app"), drawn(1, "unknown"))

    assert [store.id for store in passed.model.data_stores] == ["store:orders-db"]
    assert {flow.id for flow in passed.model.data_flows} == {LOGIN, STORE_ORDER}


def test_an_element_that_keeps_its_id_keeps_its_flows():
    """The repair takes an invisible character out of the name, which does
    not change the ID, and leaves the flows out."""
    repaired = emitted_model(dump())
    answer = emitted_model(dump())
    answer["processes"][0]["name"] = "Web App\U000e0100"

    passed = after_repair(answer, only(repaired, "process:web-app"))

    assert passed.model.data_flows == valid_model().data_flows


def test_a_renamed_trust_boundary_keeps_its_members_and_its_citations():
    """The added trust boundary cites a quote of the lost one, so each element of
    the zone moves to its new ID. The citation that the repair did not read
    stays, and an excerpt repair names the new ID."""
    first = with_id(dump(), INTERNAL, "boundary:www-shop-example")
    zone = next(z for z in first["trust_boundaries"] if "www" in z["id"])
    zone["name"] = "www.shop.example"
    zone["citations"].append({"excerpt": "a second quote", "label": "B", "speaker": ""})
    first["excerpt_repairs"] = [
        {
            "element_id": zone["id"],
            "citation": 1,
            "written": "a 2nd quote",
            "similarity": 0.9,
            "scan_complete": True,
        }
    ]

    passed = after_repair({}, only(emitted_model(dump()), INTERNAL), merged=first)

    model = passed.model
    assert [element.trust_zone for element in model.zoned_elements()] == [
        element.trust_zone for element in valid_model().zoned_elements()
    ]
    kept = model.get(INTERNAL)
    assert kept is not None
    assert len(kept.citations) == 2
    assert [repair.element_id for repair in model.excerpt_repairs] == [INTERNAL]
    assert model.dropped_citations == []


def test_another_element_with_the_same_quote_takes_no_flows():
    """The repair removes the refused element and adds another one of its type
    that cites the same quote. That is no evidence of one element, so the
    flows of the removed element go with it."""
    first = emitted_model(dump())
    answer = with_id(first, "process:web-app", "process:www-shop-example")
    answer["processes"][0]["name"] = "www.shop.example"
    worker = {**first["processes"][0], "id": "process:worker", "name": "Worker"}
    repaired = only(first) | {"processes": [worker]}

    passed = after_repair(answer, repaired)

    assert [process.id for process in passed.model.processes] == ["process:worker"]
    assert passed.model.data_flows == []


def test_each_citation_that_a_rename_loses_is_recorded():
    """The repair gives the element a new name and reads its first citation.
    Code cannot tell that the two are one element, so it records the
    citation that the repair did not read, under the ID before the repair."""
    first = with_id(dump(), "process:web-app", "process:www-shop-example")
    first["processes"][0]["name"] = "www.shop.example"
    second = {"excerpt": "orders are stored", "label": "Notes", "speaker": ""}
    first["processes"][0]["citations"].append(second)

    passed = after_repair({}, emitted_model(dump()), merged=first)

    assert len(passed.model.processes[0].citations) == 1
    assert [record.model_dump() for record in passed.model.dropped_citations] == [
        {
            "element_id": "process:www-shop-example",
            "citation": 1,
            "label": "Notes",
            "code": "element-removed",
        }
    ]


def test_a_repair_of_refused_text_in_a_name_passes_the_gate():
    """The repair takes the address out of the name, so the ID changes, and
    the repair writes each flow through the element under its new ID."""
    repaired = emitted_model(dump())
    answer = with_id(repaired, "process:web-app", "process:www-shop-example")
    answer["processes"][0]["name"] = "www.shop.example"

    refused = judge_extraction(
        answer, None, None, sources={}, diagrams={}, capabilities=()
    )
    assert isinstance(refused, RefusedExtraction)
    passed = judge_extraction(
        repaired, None, refused.baseline, sources={}, diagrams={}, capabilities=()
    )

    assert isinstance(passed, PassedExtraction)
    assert {flow.id for flow in passed.model.data_flows} == {
        "flow:entity:customer>process:web-app>login",
        "flow:process:web-app>store:orders-db>store-order",
    }


@pytest.mark.parametrize(
    ("flows", "restored"),
    [
        ("changed", ["flow:entity:customer>process:web-app>login"]),
        ("left out", []),
    ],
)
def test_a_repair_of_refused_text_in_the_notes_keeps_the_flows(flows, restored):
    """The ID of the element does not change, so its flows stay out of the
    scope: a flow that the repair changed is put back and recorded, and a flow
    that the repair left out stays."""
    answer = emitted_model(dump())
    answer["processes"][0]["notes"] = "see www.shop.example"
    repaired = emitted_model(dump())
    if flows == "changed":
        repaired["data_flows"][0]["protocol"] = "FTP"
    else:
        repaired["data_flows"] = []

    refused = judge_extraction(
        answer, None, None, sources={}, diagrams={}, capabilities=()
    )
    assert isinstance(refused, RefusedExtraction)
    passed = judge_extraction(
        repaired, None, refused.baseline, sources={}, diagrams={}, capabilities=()
    )

    assert isinstance(passed, PassedExtraction)
    assert passed.model.data_flows == valid_model().data_flows
    assert passed.repair is not None
    assert passed.repair.restored == restored


def test_refused_text_in_an_assumption_leaves_the_flows_out_of_scope():
    """The issue names the element of the Assumption, whose name holds no
    refused text."""
    model = valid_model()
    model.assumptions[0].basis = "see www.shop.example"
    issues = refused_text_issues(model)

    assert repair_scope(issues) == (
        "elements",
        [model.assumptions[0].element_id],
    )


def test_two_things_the_text_names_alike_survive_the_repair():
    """The shape #1040 is about, end to end through both halves of the rule.

    Two distinct processes arrive under one name, so both carry one ID and the
    gate reports ``duplicate-id`` against it. ``prompts/extract.md`` rule 3
    says to put the text's own distinguishing word in front of each, and
    this is what lets the repair that does so through: both elements land, and
    the flow between them points at the names the repair gave.
    """
    previous = dump()
    twin = {**previous["processes"][0], "name": "scheduler"}
    previous["processes"] = [
        {**twin, "id": "process:scheduler", "exposure": "internet-facing"},
        {**twin, "id": "process:scheduler", "exposure": "internal"},
    ]
    previous["data_flows"] = [
        {
            **previous["data_flows"][0],
            "id": "flow:process:scheduler>process:scheduler>hand-job",
            "source": "process:scheduler",
            "destination": "process:scheduler",
            "name": "hand job",
        }
    ]
    repaired = {
        **previous,
        "processes": [
            {
                **twin,
                "id": "process:seattle-scheduler",
                "name": "Seattle scheduler",
                "exposure": "internet-facing",
            },
            {
                **twin,
                "id": "process:dublin-scheduler",
                "name": "Dublin scheduler",
                "exposure": "internal",
            },
        ],
        "data_flows": [
            {
                **previous["data_flows"][0],
                "id": "flow:process:seattle-scheduler>process:dublin-scheduler>hand-job",
                "source": "process:seattle-scheduler",
                "destination": "process:dublin-scheduler",
            }
        ],
    }
    issues = [
        ValidationIssue(
            code="duplicate-id", message="m", element_id="process:scheduler"
        )
    ]

    _, implicated = repair_scope(issues)
    old_ids, free = follow_new_ids(previous, repaired, implicated)
    merged, restored = overlay_repair(
        previous, repaired, "elements", {*implicated, *free}, {}, {}
    )

    assert old_ids == {}
    assert [process["id"] for process in merged["processes"]] == [
        "process:seattle-scheduler",
        "process:dublin-scheduler",
    ]
    assert [flow["source"] for flow in merged["data_flows"]] == [
        "process:seattle-scheduler"
    ]
    assert restored == []


def test_an_uncited_change_is_put_back_and_named():
    previous = dump()
    repaired = dump()
    repaired["processes"][0]["technology"] = "rewritten while I was here"

    merged, restored = overlay_repair(
        previous,
        repaired,
        "elements",
        ["flow:entity:customer>process:web-app>login"],
        {},
        {},
    )

    assert (
        merged["processes"][0]["technology"] == previous["processes"][0]["technology"]
    )
    assert restored == ["process:web-app"]


def test_a_cited_change_is_kept():
    previous = dump()
    repaired = dump()
    repaired["processes"][0]["technology"] = "corrected"

    merged, restored = overlay_repair(
        previous, repaired, "elements", ["process:web-app"], {}, {}
    )

    assert merged["processes"][0]["technology"] == "corrected"
    assert restored == []


def test_an_element_the_patch_leaves_out_stays_unless_it_is_cited():
    """A cited element left out is deleted; an uncited one is in place, unnamed."""
    previous = dump()
    repaired = dump()
    repaired["data_flows"] = []

    merged, restored = overlay_repair(
        previous,
        repaired,
        "elements",
        ["flow:entity:customer>process:web-app>login"],
        {},
        {},
    )

    assert [flow["id"] for flow in merged["data_flows"]] == [
        "flow:process:web-app>store:orders-db>store-order"
    ]
    assert restored == []


def test_a_patch_of_the_cited_element_alone_keeps_the_rest_of_the_model():
    """In ``elements`` scope the repair emits only what the scope lists."""
    previous = dump()
    patch = {
        group: []
        for group in (
            "external_entities",
            "processes",
            "data_stores",
            "data_flows",
            "trust_boundaries",
        )
    }
    patch["data_stores"] = [{**previous["data_stores"][0], "technology": "corrected"}]
    patch["assumptions"] = []

    merged, restored = overlay_repair(
        previous, patch, "elements", ["store:orders-db"], {}, {}
    )

    assert merged["data_stores"][0]["technology"] == "corrected"
    for group in ("external_entities", "processes", "data_flows", "trust_boundaries"):
        assert merged[group] == previous[group]
    assert merged["assumptions"] == previous["assumptions"]
    assert restored == []


def test_an_added_element_is_kept():
    """A dangling reference is sometimes answered by the element it named."""
    previous = dump()
    repaired = dump()
    repaired["processes"].append(
        {**previous["processes"][0], "id": "process:new", "name": "New"}
    )

    merged, restored = overlay_repair(previous, repaired, "elements", [], {}, {})

    assert [process["id"] for process in merged["processes"]] == [
        "process:web-app",
        "process:new",
    ]
    assert restored == []


def test_an_assumption_follows_its_element():
    """A put-back element keeps its first-pass entry; a cited one takes the repair's."""
    previous = dump()
    repaired = dump()
    repaired["assumptions"] = []

    kept, _ = overlay_repair(previous, repaired, "elements", [], {}, {})
    cited, _ = overlay_repair(
        previous, repaired, "elements", ["process:web-app"], {}, {}
    )

    assert kept["assumptions"] == previous["assumptions"]
    assert cited["assumptions"] == []


def test_an_assumption_the_repair_writes_on_an_uncited_element_is_dropped():
    previous = dump()
    repaired = dump()
    repaired["assumptions"] = [
        {**previous["assumptions"][0], "assumption": "rewritten while I was here"}
    ]

    merged, _ = overlay_repair(
        previous, repaired, "elements", ["store:orders-db"], {}, {}
    )

    assert merged["assumptions"] == previous["assumptions"]


def test_an_assumption_repointed_off_a_dangling_id_is_kept():
    """``repair.md`` asks for the repoint, so the overlay keeps what it adds.

    The first pass put the assumption on an ID no element carries, so the
    scope names that ID and not the element the assumption was about. The
    element is put back, but it has no assumption of its own on that
    attribute, so the repaired one is new information and not an edit.
    """
    previous = dump()
    entry = previous["assumptions"][0]
    previous["assumptions"] = [{**entry, "element_id": "process:web"}]
    repaired = dump()
    repaired["assumptions"] = [entry]

    merged, _ = overlay_repair(previous, repaired, "elements", ["process:web"], {}, {})

    assert merged["assumptions"] == [entry]


@pytest.mark.parametrize("group", ["external_entities", "processes", "data_stores"])
def test_every_group_is_walked(group):
    previous = dump()
    repaired = dump()
    repaired[group][0]["name"] = "Renamed"

    _, restored = overlay_repair(previous, repaired, "elements", [], {}, {})

    assert restored == [previous[group][0]["id"]]


def test_the_repair_keeps_each_citation_it_did_not_read():
    """The repair reads the one citation that an issue names, and writes one
    quote back. The overlay puts it in that place and keeps the others."""
    previous = valid_model().model_dump(mode="json")
    process = previous["processes"][0]
    kept = {"excerpt": "the web app runs on Cloud Run", "label": "Doc", "speaker": ""}
    bad = {"excerpt": "a wrong quote", "label": "Doc", "speaker": ""}
    process["citations"] = [kept, bad]
    issues = [
        ValidationIssue(
            code="unverifiable-excerpt",
            message="m",
            element_id="process:web-app",
            field="source_excerpt",
            citation=1,
        )
    ]
    repaired = {"processes": [{**process, "citations": [{**bad, "excerpt": "fixed"}]}]}

    merged, _ = overlay_repair(
        previous, repaired, "elements", ["process:web-app"], shown_citations(issues), {}
    )

    assert merged["processes"][0]["citations"] == [kept, {**bad, "excerpt": "fixed"}]
