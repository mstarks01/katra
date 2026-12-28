"""The repair pass may change what the issues named, and nothing else (#675 D01)."""

import json
from typing import get_args

import pytest

from katra.extraction_gate import (
    PassedExtraction,
    RefusedExtraction,
    judge_extraction,
)
from katra.system_model import emitted_model
from katra.validation import (
    RENAMING_CODES,
    IssueCode,
    ValidationIssue,
    overlay_repair,
    refused_text_issues,
    repair_scope,
    shown_citations,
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
    assert repair_scope(issues, {}) == ("elements", ["flow:a", "store:b"])


def test_an_issue_naming_no_element_makes_the_scope_the_whole_model():
    issues = [
        ValidationIssue(code="invalid-reference", message="m", element_id="flow:a"),
        ValidationIssue(code="no-trust-zones", message="m"),
    ]
    assert repair_scope(issues, {}) == ("whole", [])


def test_a_named_element_brings_the_flows_through_it_into_scope():
    """#1040: a rename renames every flow through the element.

    A ``duplicate-id`` names the element and never its flows. The repair
    renames it, which re-derives every flow ID through it, and without this a
    flow is restored pointing at an element ID the rename replaces.
    """
    previous = dump()
    issues = [
        ValidationIssue(code="duplicate-id", message="m", element_id="process:web-app")
    ]

    scope, implicated = repair_scope(issues, previous)

    assert scope == "elements"
    assert implicated == [
        "flow:entity:customer>process:web-app>login",
        "flow:process:web-app>store:orders-db>store-order",
        "process:web-app",
    ]


def test_only_a_renaming_code_brings_the_flows_in():
    """An issue of any other code leaves the flows of its element pinned."""
    previous = dump()
    issues = [
        ValidationIssue(
            code="illegal-asset-tag", message="m", element_id="process:web-app"
        )
    ]

    assert repair_scope(issues, previous) == ("elements", ["process:web-app"])


def test_an_empty_slug_puts_the_flows_through_the_element_in_scope():
    """The repair of a name that slugs to empty gives the element a new ID."""
    previous = dump()
    issues = [
        ValidationIssue(code="empty-slug", message="m", element_id="process:web-app")
    ]

    scope, implicated = repair_scope(issues, previous)

    assert scope == "elements"
    assert len(implicated) > 1
    assert "process:web-app" in implicated


def test_every_renaming_code_is_a_real_issue_code():
    assert RENAMING_CODES <= set(get_args(IssueCode))


def test_a_flow_that_does_not_touch_the_named_element_stays_out_of_scope():
    previous = dump()
    issues = [
        ValidationIssue(code="duplicate-id", message="m", element_id="store:orders-db")
    ]

    _, implicated = repair_scope(issues, previous)

    assert "flow:entity:customer>process:web-app>login" not in implicated


@pytest.mark.parametrize(
    "flows",
    [
        None,
        "not a list",
        [None],
        [{"id": 1}],
        [{"no": "id"}],
        # An endpoint of any other shape names no element. These two are apart
        # from the rest: a list and a table raise ``TypeError`` on a set
        # membership test, so the guard has to drop them before the comparison
        # rather than let the comparison answer.
        [{"id": "flow:x", "source": ["process:web-app"], "destination": "store:db"}],
        [{"id": "flow:x", "source": {"a": 1}, "destination": "store:db"}],
    ],
)
def test_a_model_that_failed_the_schema_still_yields_a_scope(flows):
    """The model here is whatever extraction emitted, not a validated one."""
    issues = [
        ValidationIssue(code="duplicate-id", message="m", element_id="process:web-app")
    ]

    assert repair_scope(issues, {"data_flows": flows}) == (
        "elements",
        ["process:web-app"],
    )


def test_a_rename_keeps_its_flows_instead_of_dangling():
    """The round trip #1040 is about, through both halves of the rule.

    Renaming the element re-derives its flow IDs, so the repair returns each
    flow under a new ID. Unless the flows are in scope, the replaced entry
    comes back pointing at an element the model does not hold.
    """
    previous = dump()
    repaired = dump()
    repaired["processes"][0]["name"] = "Seattle web app"
    repaired["processes"][0]["id"] = "process:seattle-web-app"
    for flow in repaired["data_flows"]:
        flow["id"] = flow["id"].replace("process:web-app", "process:seattle-web-app")
        if flow["source"] == "process:web-app":
            flow["source"] = "process:seattle-web-app"
        if flow["destination"] == "process:web-app":
            flow["destination"] = "process:seattle-web-app"
    issues = [
        ValidationIssue(code="duplicate-id", message="m", element_id="process:web-app")
    ]

    _, implicated = repair_scope(issues, previous)
    merged, restored = overlay_repair(
        previous, repaired, "elements", implicated, {}, {}
    )

    endpoints = {
        endpoint
        for flow in merged["data_flows"]
        for endpoint in (flow["source"], flow["destination"])
    }
    assert "process:web-app" not in endpoints
    assert restored == []


def test_a_repair_of_a_type_that_differs_from_the_reading_passes_the_gate():
    """The repair gives the element the drawn type, so its ID changes, and the
    repair writes the flow through it under its new ID. The gate passes that
    repair with one copy of the flow."""
    elements = list(valid_reading().elements)
    elements[0] = elements[0].model_copy(update={"type": "process"})
    reading = valid_reading().model_copy(update={"elements": tuple(elements)})
    answer = emitted_model(dump())
    repaired = with_id(answer, "entity:customer", "process:customer")
    customer = repaired["external_entities"].pop()
    del customer["kind"]
    repaired["processes"].append({**repaired["processes"][0], **customer})

    refused = judge_extraction(
        answer, None, None, sources={}, diagrams={"Whiteboard": reading}
    )
    assert isinstance(refused, RefusedExtraction)
    passed = judge_extraction(
        repaired, None, refused.baseline, sources={}, diagrams={"Whiteboard": reading}
    )

    assert isinstance(passed, PassedExtraction)
    assert {flow.id for flow in passed.model.data_flows} == {
        "flow:process:customer>process:web-app>login",
        "flow:process:web-app>store:orders-db>store-order",
    }


def test_a_repair_of_refused_text_in_a_name_passes_the_gate():
    """The repair takes the address out of the name, so the ID changes, and
    the repair writes each flow through the element under its new ID."""
    repaired = emitted_model(dump())
    answer = with_id(repaired, "process:web-app", "process:www-shop-example")
    answer["processes"][0]["name"] = "www.shop.example"

    refused = judge_extraction(answer, None, None, sources={}, diagrams={})
    assert isinstance(refused, RefusedExtraction)
    passed = judge_extraction(repaired, None, refused.baseline, sources={}, diagrams={})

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

    refused = judge_extraction(answer, None, None, sources={}, diagrams={})
    assert isinstance(refused, RefusedExtraction)
    passed = judge_extraction(repaired, None, refused.baseline, sources={}, diagrams={})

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

    assert repair_scope(issues, model.model_dump(mode="json")) == (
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

    _, implicated = repair_scope(issues, previous)
    merged, restored = overlay_repair(
        previous, repaired, "elements", implicated, {}, {}
    )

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
