"""The gates of an extraction: a model's answer against a validated
**System Model** (:mod:`katra.extraction_gate`)."""

from __future__ import annotations

import json
from typing import get_args

import pytest
from pydantic import ValidationError

from evals.harness.paths import CORPUS_DIR
from katra.extraction_gate import (
    PassedExtraction,
    RefusedExtraction,
    judge_extraction,
    parse_extraction,
)
from katra.graph_state import RepairBaseline
from katra.report import ModelRepair
from katra.system_model import (
    UNKNOWN,
    EmittedSystemModel,
    Process,
    SystemModel,
    ZonedElement,
    emitted_model,
    normalize_element_ids,
)
from katra.validation import ValidationIssue, parse_and_validate
from tests.factories import emitted, valid_model
from tests.test_validation import codes

CORPUS_MODELS = sorted(CORPUS_DIR.glob("*/model.json"))


def answer() -> dict:
    """``valid_model()`` as a model writes it, with the three quote fields."""
    return emitted_model(valid_model().model_dump(mode="json"))


def gated(payload: object) -> tuple[SystemModel | None, list[ValidationIssue]]:
    return parse_extraction(payload, sources={}, diagrams={}, archived=False)


def test_an_answer_reaches_the_validated_model_with_its_derived_ids():
    model, issues = gated(answer())

    assert issues == []
    assert model == normalize_element_ids(valid_model())


@pytest.mark.parametrize("path", CORPUS_MODELS, ids=lambda p: p.parent.name)
def test_every_blessed_corpus_model_passes_as_a_model_s_answer(path):
    """The corpus holds each control as an archived string, so the archive
    reader reads it first, and the gate then takes the shape a model writes."""
    archived, _ = parse_and_validate(
        json.loads(path.read_text(encoding="utf-8")), archived=True
    )
    assert archived is not None

    model, issues = gated(json.loads(emitted(archived)))

    assert codes(issues) == []
    assert model is not None
    assert [e.id for e in model.elements()] == [e.id for e in archived.elements()]


def test_parallel_flows_between_one_pair_both_survive():
    """Two interactions between the same endpoints stay two interactions, so a
    read and a write never become one arrow."""
    payload = answer()
    payload["data_flows"].append(
        dict(
            payload["data_flows"][1],
            id="flow:read",
            name="Read Order",
            operations="read",
        )
    )

    model, issues = gated(payload)

    assert codes(issues) == []
    assert model is not None
    assert [flow.id for flow in model.data_flows] == [
        "flow:entity:customer>process:web-app>login",
        "flow:process:web-app>store:orders-db>store-order",
        "flow:process:web-app>store:orders-db>read-order",
    ]


#: One flow source: the extra elements (group, name, slug), the endpoint as
#: (the group whose type it carries, slug), and the element ID it must resolve
#: to, or ``None`` for a dangling endpoint.
SLUG_RULE_CASES = {
    "one-element-carries-the-slug": ((), ("processes", "customer"), "entity:customer"),
    "the-right-type": ((), ("external_entities", "customer"), "entity:customer"),
    "no-element-carries-the-slug": ((), ("processes", "ghost"), None),
    "two-elements-carry-the-slug": (
        (("data_stores", "Customer", "customer"),),
        ("processes", "customer"),
        None,
    ),
    "an-unzoned-element-carries-the-slug": ((), ("processes", "internet"), None),
    "a-type-no-endpoint-has": ((), ("trust_boundaries", "customer"), None),
    "the-endpoint-two-elements-arrived-with": (
        (
            ("processes", "Batch Worker", "customer"),
            ("processes", "Report Worker", "customer"),
        ),
        ("processes", "customer"),
        None,
    ),
}


def _id(group: str, slug: str) -> str:
    element_type = get_args(EmittedSystemModel.model_fields[group].annotation)[0]
    return f"{element_type.id_prefix}:{slug}"


@pytest.mark.parametrize("case", SLUG_RULE_CASES)
def test_an_endpoint_follows_the_one_element_with_its_slug(case):
    """ADR 0089: a mistyped endpoint follows one element or stays dangling."""
    extras, endpoint, expected = SLUG_RULE_CASES[case]
    payload = answer()
    for group, name, slug in extras:
        payload[group].append(dict(payload[group][0], name=name, id=_id(group, slug)))
    payload["data_flows"][0]["source"] = _id(*endpoint)

    model, issues = gated(payload)

    assert model is not None
    source = model.data_flows[0].source
    named = {element.id for element in model.elements()}
    assert (source if source in named else None) == expected
    assert ("invalid-reference" in codes(issues)) is (expected is None)


@pytest.mark.parametrize(
    ("name", "refused"),
    [("!!!", True), ("数据库", True), ("İ", False), ("K", False)],
)
def test_the_gate_refuses_a_name_with_no_slug(name, refused):
    """``İ`` and the Kelvin sign have no ASCII letter, and each still slugs."""
    payload = answer()
    payload["processes"][0]["name"] = name

    model, issues = gated(payload)

    assert model is not None
    found = [(issue.code, issue.field) for issue in issues]
    assert (("empty-slug", "name") in found) is refused


def test_the_zoned_elements_are_the_zoned_union():
    """The gate walks ``zoned_elements()``, and the legal endpoint types come
    from the ``ZonedElement`` union; a type in one and not the other splits
    them."""
    walked = {type(element) for element in valid_model().zoned_elements()}

    assert walked == set(get_args(ZonedElement))


def test_a_trust_zone_that_names_another_element_type_is_refused():
    """The message names the element, so ``repair`` knows what to move."""
    payload = answer()
    payload["data_stores"][0]["trust_zone"] = "process:web-app"

    _, issues = gated(payload)

    assert codes(issues) == ["invalid-reference"]
    assert "process:web-app" in issues[0].message


def test_an_unplaced_component_passes():
    """``prompts/extract.md`` asks for ``unknown`` where no sentence places a
    component (ADR 0039)."""
    payload = answer()
    payload["data_stores"][0]["trust_zone"] = UNKNOWN

    model, issues = gated(payload)

    assert issues == []
    assert model is not None
    assert model.data_stores[0].trust_zone == UNKNOWN


def test_the_quote_fields_of_an_element_become_its_citation():
    """The three quote fields fill one citation, the speaker included."""
    payload = answer()
    process = payload["processes"][0]
    process["source_speaker"] = "Ana"

    model, _ = gated(payload)

    assert model is not None
    (citation,) = model.processes[0].citations
    assert (citation.excerpt, citation.label, citation.speaker) == (
        process["source_excerpt"],
        process["source_label"],
        "Ana",
    )


def test_a_schema_issue_names_the_row_it_came_from():
    payload = answer()
    payload["processes"][0]["exposure"] = "sort of"

    model, issues = gated(payload)

    assert model is None
    assert issues[0].message.startswith("processes.0.exposure")


def test_an_unknown_field_is_refused():
    """A field nobody reads is a fact silently dropped."""
    payload = answer()
    payload["processes"][0]["runtime"] = "python"

    model, issues = gated(payload)

    assert model is None
    assert codes(issues) == ["schema"]


def test_a_payload_that_is_not_an_object_fails_closed():
    model, issues = gated("half a jso")

    assert model is None
    assert issues


def test_the_id_fence_refuses_a_trailing_newline():
    """``$`` is the end of the string in the regex engine that pydantic uses by
    default. Python's ``re`` also takes it before a last newline, and a newline
    in an ID reaches a lane agent's Markdown table, so the test runs the
    fence."""
    with pytest.raises(ValidationError):
        Process(
            id="process:api\n",
            name="api",
            technology=UNKNOWN,
            trust_zone=UNKNOWN,
            exposure=UNKNOWN,
            interface_kind=UNKNOWN,
        )


def judged(
    payload: dict, baseline: RepairBaseline | None = None
) -> PassedExtraction | RefusedExtraction:
    return judge_extraction(
        payload, None, baseline, sources={}, diagrams={}, capabilities=()
    )


def with_a_flow_to_nowhere() -> dict:
    payload = answer()
    payload["data_flows"][0]["destination"] = "process:does-not-exist"
    return payload


def refused_flow() -> RefusedExtraction:
    refused = judged(with_a_flow_to_nowhere())
    assert isinstance(refused, RefusedExtraction)
    return refused


def test_a_passed_answer_carries_no_repair():
    passed = judged(answer())

    assert isinstance(passed, PassedExtraction)
    assert passed.repair is None


def test_a_repair_that_the_gate_refuses_keeps_its_record():
    """The record says what the repair changed, whichever way the gate ruled."""
    first = refused_flow()
    assert first.repair is None
    still_broken = with_a_flow_to_nowhere()
    still_broken["processes"][0]["technology"] = "rewritten"

    second = judged(still_broken, first.baseline)

    assert isinstance(second, RefusedExtraction)
    assert second.repair == ModelRepair(
        scope="elements",
        implicated=first.baseline["implicated"],
        restored=["process:web-app"],
    )


def test_a_repair_of_an_answer_that_did_not_parse_stands_alone():
    """The first answer gives no element and no code record to put back, so
    its shape decides nothing about the repair."""
    first = judged({"processes": "not a list", "covering_zone": "boundary:x"})
    assert isinstance(first, RefusedExtraction)

    passed = judged(answer(), first.baseline)

    assert isinstance(passed, PassedExtraction)
    assert passed.model.covering_zone is None


def test_a_repair_that_does_not_parse_is_refused_as_it_stands():
    """There is no model to lay over the first one, so there is no record."""
    unparsed = {"processes": "not a list"}

    refused = judged(unparsed, refused_flow().baseline)

    assert isinstance(refused, RefusedExtraction)
    assert refused.repair is None
    assert refused.baseline["model"] == {}
    assert refused.repair_scope == "`whole`"
