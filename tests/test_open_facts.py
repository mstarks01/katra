"""The open facts a report's conditional findings rest on, grouped for a reader.

Held against real archived reports, because the shapes that matter — a finding
waiting on several facts, a free-text subject cited by many findings, a flow
named by its endpoints — are the ones the critic actually writes.
"""

from __future__ import annotations

import re

import pytest

from evals.harness.bundle import read_report
from evals.harness.paths import REPO_ROOT
from katra.assertions import Subject
from katra.claims import UnknownRef
from katra.evidence import evidence_catalog
from katra.graph_api import RecordGraph
from katra.open_facts import (
    ASSET_WORDS,
    element_names,
    gaps,
    label_of,
    reference_labels,
)
from katra.system_model import CORE_ASSET_TAGS, control_from_text, control_text
from tests.factories import valid_model
from tests.test_evidence import assertions, row

REPORTS = sorted(REPO_ROOT.glob("evals/baselines/6bff717-*/*.reports/*.report.json"))


@pytest.fixture(scope="module", params=REPORTS[:4], ids=lambda path: path.name[:2])
def report(request):
    return read_report(request.param)


def _needs_info(block):
    return [claim for claim in block.claims if claim.verdict.status == "needs-info"]


def test_the_archive_is_there_to_read():
    assert len(REPORTS) >= 4


def test_a_flow_reads_as_its_two_endpoints(report):
    from katra.report_conditions import conditions

    names = {element.id: element.name for element in report.system_model.elements()}
    flows = {flow.id: flow for flow in report.system_model.data_flows}
    graph = RecordGraph.of_extracted(report.system_model, None)
    cards = conditions(report.analyses, graph, [], [], ())
    for card in cards.values():
        for key, label, _ in card:
            if key[0] in flows:
                flow = flows[key[0]]
                source = names[flow.source]
                destination = names[flow.destination]
                assert source in label and destination in label
                assert label.index(source) < label.index(destination)
                assert "→" not in label
                assert label.endswith("?"), "a fact reads as the question it asks"


def test_a_flow_authentication_question_names_the_initiator():
    from katra.claims import UnknownRef
    from tests.factories import valid_model

    model = valid_model()
    flow = model.data_flows[0]
    graph = RecordGraph.of_projected(model, None)
    names = element_names(graph)
    assert label_of(
        UnknownRef(element_id=flow.id, attribute="authentication"), names, graph
    ) == (
        f"When {names[flow.source]} initiates a connection to "
        f"{names[flow.destination]}, what authentication, if any, is used?"
    )


def test_two_free_text_questions_are_two_facts():
    """A subject is part of an open fact's identity (#1225).

    Without it every free-text question keyed as ``("", "", "")``, so a report
    grouped all of them under whichever it met first.
    """
    from katra.claims import UnknownRef

    first = UnknownRef(subject="whether queries are parameterized")
    second = UnknownRef(subject="whether an authorization policy is documented")
    assert first.key != second.key


@pytest.mark.parametrize("path", REPORTS, ids=lambda path: path.name[:2])
def test_every_free_text_subject_is_its_own_fact(path):
    from katra.report_conditions import conditions

    report = read_report(path)
    for block in report.analyses:
        subjects = {
            ref.subject
            for claim in _needs_info(block)
            for ref in claim.verdict.related_unknowns
            if ref.subject and not ref.names_an_element and not ref.assertion
        }
        graph = RecordGraph.of_extracted(report.system_model, None)
        cards = conditions(report.analyses, graph, [], [], ())
        asked = {
            key[3]
            for claim in _needs_info(block)
            for key, _, _ in cards[f"{block.framework}/{claim.id}"]
            if key[3]
        }
        assert asked == subjects


def test_every_asset_tag_has_its_words():
    assert set(ASSET_WORDS) == CORE_ASSET_TAGS


def test_an_attribute_a_model_names_reads_as_words():
    model = valid_model()
    flow = model.data_flows[0]
    graph = RecordGraph.of_projected(model, None)
    labels = reference_labels(graph)
    assert labels["encryption_in_transit"] == "encryption in transit"
    assert labels["pii"] == "personal data"
    name = element_names(graph)[flow.id]
    assert labels[f"{flow.id}.authentication"] == f"{name}: authentication"
    assert (
        labels[f"authentication: {control_text(flow.authentication)}"]
        == f"authentication: {control_text(flow.authentication)}"
    )


#: The backtick spans in the archived claims that have no label: free words,
#: and a slug written without its element type.
UNLABELLED = {
    "audit",
    "audit log",
    "main",
    "unknown",
    "dispatch-requests",
    "live-job-status",
}


def test_every_other_backtick_span_in_the_archive_has_a_label():
    span = re.compile(r"`([^`\n]+)`")
    unlabelled = set()
    for path in REPORTS:
        report = read_report(path)
        catalog = report.assertion_catalog
        labels = reference_labels(
            RecordGraph.of_projected(report.system_model, catalog)
        )
        for block in report.analyses:
            for claim in block.claims:
                spans = span.findall(claim.model_dump_json())
                unlabelled |= {text for text in spans if text not in labels}
    assert unlabelled == UNLABELLED


def test_every_unstated_attribute_is_in_one_gap(report):
    graph = RecordGraph.of_projected(report.system_model, report.assertion_catalog)
    unstated = {
        (ground.element_id, ground.attribute)
        for ground in evidence_catalog(
            report.system_model, report.assertion_catalog
        ).values()
        if ground.kind == "unknown-attribute"
    }
    listed = [
        (element_id, gap.attribute)
        for gap in gaps(graph)
        for element_id in gap.element_ids
    ]
    assert sorted(listed) == sorted(unstated)
    counts = [len(gap.element_ids) for gap in gaps(graph)]
    assert counts == sorted(counts, reverse=True)


def test_a_gap_names_each_element_by_its_open_fact_key():
    (gap, *_) = gaps(RecordGraph.of_projected(valid_model(), None))
    (element, *_) = gap.to_json()["elements"]
    ref = UnknownRef(element_id=element["id"], attribute=gap.attribute)
    assert element["key"] == list(ref.key)


def _hidden_qualification():
    """A store whose field reads ``none`` under a row that a reviewer set
    aside, so the field hides its qualification."""
    store = "store:orders-db"
    rejected = row(
        subject=store,
        predicate="storage-encryption",
        value="AES-256",
        assessment="unsupported",
        explanation="the notes name AES-256",
    )
    catalog = assertions(
        rejected,
        subjects=(Subject(id=store, type="component", label="orders database"),),
    )
    model = valid_model()
    model.get(store).encryption_at_rest = control_from_text("none")
    return model, catalog


def test_a_field_that_hides_its_qualification_is_a_gap():
    """A reviewer set aside the row that qualifies the store's field, so the
    catalog offers the field as an unknown and the page lists it."""
    store = "store:orders-db"
    model, catalog = _hidden_qualification()

    def listed(held):
        return {
            (element_id, gap.attribute)
            for gap in gaps(RecordGraph.of_projected(model, held))
            for element_id in gap.element_ids
        }

    assert (store, "encryption_at_rest") in listed(catalog)
    assert (store, "encryption_at_rest") not in listed(None)


def _grant_catalog():
    from katra.assertions import (
        Assertion,
        AssertionCatalog,
        Qualifier,
        Subject,
    )

    subject = Subject(
        id="principal:support-administrators",
        type="principal",
        label="Support administrators",
    )
    row = Assertion(
        subject=subject.id,
        predicate="authorization-grant",
        value="refund orders",
        scope=[
            Qualifier(kind="resource", value="orders"),
            Qualifier(kind="operation", value="refund"),
        ],
        basis="inferred",
        origin="assertion-pass",
        explanation="the description says they refund orders",
    )
    return AssertionCatalog(subjects=[subject], entries=[row]), row


def _graph(catalog):
    return RecordGraph.of_projected(valid_model(), catalog)


def test_an_assertion_question_reads_as_its_predicate_question_never_its_reference():
    from katra.assertions import UNKNOWN, assertion_id

    catalog, row = _grant_catalog()
    expected = (
        "What may Support administrators do, and to which resource?"
        " (resource: orders; operation: refund)"
    )
    for identity in (
        assertion_id(row),
        assertion_id(row.model_copy(update={"value": UNKNOWN})),
    ):
        label = label_of(UnknownRef(assertion=identity), {}, _graph(catalog))
        assert label == expected
        assert "assertion:" not in label


def test_an_assertion_the_catalog_does_not_hold_has_no_reference_in_its_label():
    from katra.open_facts import UNWORDED_ASSERTION

    catalog, _ = _grant_catalog()
    identity = "assertion:authorization-grant~principal:customers~any~unknown"
    assert label_of(UnknownRef(assertion=identity), {}, _graph(catalog)) == (
        UNWORDED_ASSERTION
    )
    assert label_of(UnknownRef(assertion=identity), {}) == UNWORDED_ASSERTION


def test_a_reference_of_another_shape_has_no_reference_in_its_label():
    """A reference the ID decoder refuses is worded like one the catalog lacks."""
    from katra.open_facts import UNWORDED_ASSERTION

    catalog, _ = _grant_catalog()
    for identity in ("assertion:authorization-grant", "ground:anything"):
        assert label_of(UnknownRef(assertion=identity), {}, _graph(catalog)) == (
            UNWORDED_ASSERTION
        )


def test_every_predicate_asks_a_question_about_its_subject():
    from katra.assertions import REGISTRY

    for name, predicate in REGISTRY.items():
        assert predicate.question.count("{subject}") == 1, name
        assert predicate.question.endswith("?"), name


def test_assertions_share_one_group_and_subjects_share_another():
    from katra.open_facts import group_of

    assert group_of(UnknownRef(assertion="assertion:a~b~any~unknown")) == group_of(
        UnknownRef(assertion="assertion:c~d~any~unknown")
    )
    assert group_of(UnknownRef(subject="one")) == group_of(UnknownRef(subject="two"))
    assert group_of(UnknownRef(subject="one")) != group_of(
        UnknownRef(assertion="assertion:a~b~any~unknown")
    )


def test_a_report_names_each_assertion_it_cites_in_words():
    """An assertion ground showed its reference on the report (#1884): a stated
    row reads as its subject, meaning and value, an open row as its question."""
    from katra.assertions import UNKNOWN, AssertionCatalog, assertion_id

    catalog, row = _grant_catalog()
    open_row = row.model_copy(update={"value": UNKNOWN, "reason": "not-stated"})
    both = AssertionCatalog(subjects=catalog.subjects, entries=[row, open_row])
    labels = reference_labels(_graph(both))
    stated, asked = labels.get(assertion_id(row)), labels.get(assertion_id(open_row))
    assert stated == (
        "Support administrators: what this principal may do, to which resource"
        " — refund orders"
    )
    assert asked is not None
    assert asked.startswith("What may Support administrators do")


def test_two_predicates_behind_authentication_read_apart_and_take_its_route():
    """The typed graph gives each original predicate behind
    ``authentication`` apart, and each row takes the route of the attribute,
    because the attribute sends an answer to its fact (ADR 0180, section 4)."""
    from katra.fact_answers import key_ref
    from katra.open_facts import fact_routes
    from tests.test_evidence import COOKIE

    login = valid_model().data_flows[0].id
    catalog = assertions(
        row(subject=login, predicate="authentication-mechanism", value="absent"),
        row(subject=login, predicate="credential-presented", value=COOKIE.id),
    )
    graph = RecordGraph.of_extracted(valid_model(), catalog)
    mechanism = graph.facts(login, "authentication-mechanism", scope=()).observations
    credential = graph.facts(login, "credential-presented", scope=()).observations
    routes = fact_routes(graph)

    assert {row.predicate for row in mechanism} == {"authentication-mechanism"}
    assert {row.predicate for row in credential} == {"credential-presented"}
    assert {
        (key_ref(routes[row.id].key).element_id, key_ref(routes[row.id].key).attribute)
        for row in (*mechanism, *credential)
    } == {(login, "authentication")}
    assert all(row.disputed for row in (*mechanism, *credential))


def _records():
    """The record of each archived report, and of a field that hides its
    qualification."""
    for path in REPORTS:
        report = read_report(path)
        yield path.name[:2], (report.system_model, report.assertion_catalog)
    yield "hidden", _hidden_qualification()


@pytest.mark.parametrize(("name", "record"), list(_records()))
def test_a_held_open_value_reads_alike_from_the_model_and_the_graph(name, record):
    """The labels and the evidence table read the value that an open field
    still states from the typed graph (:func:`~katra.evidence.held_value`).
    It is the value that the field of the model states, where the field does
    not read unverified."""
    from katra.analysis import held_state, held_text
    from katra.evidence import held_value

    model, catalog = record
    graph = RecordGraph.of_projected(model, catalog)
    by_id = {element.id: element for element in model.elements()}
    grounds = evidence_catalog(model, catalog).values()

    held = [held_value(ground, graph) for ground in grounds]

    stated = [
        None
        if ground.kind != "unknown-attribute"
        or held_state(value := getattr(by_id[ground.element_id], ground.attribute))
        == "unverified"
        else held_text(value)
        for ground in grounds
    ]
    assert held == stated
    assert name != "hidden" or "none" in held
