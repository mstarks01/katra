"""The typed graph API (ADR 0179): the adapter over the records, held against the
second implementation of ``tests/graph_memory.py`` and against the readers of
the records."""

from __future__ import annotations

from collections import OrderedDict
from functools import cache
from typing import cast, get_args, get_type_hints

import pytest

from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import load_corpus
from evals.reference_facts import facts_path, load_facts, reference_catalog
from katra import answer_effects, assertions
from katra.analysis import held_text
from katra.assertions import (
    REGISTRY,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    ProjectionOutcome,
    Qualifier,
    Subject,
    SubjectType,
    assertion_id,
    catalog_issues,
    graph_subject_type,
    place_identity,
    support_span,
)
from katra.capabilities import CAPABILITIES, CapabilityFact
from katra.claim_identity import row_controls
from katra.claims import Ground, UnknownRef
from katra.early_questions import early_questions
from katra.evidence import (
    graph_ground_places,
    ground_gloss,
    lead_topics,
    prepared_view,
    render_catalog,
)
from katra.execution import source_texts
from katra.fact_answers import FactAnswer, fact_line
from katra.frameworks import PACKAGES
from katra.graph_api import (
    ANY_SCOPE,
    RELATIONSHIPS,
    AssumedValue,
    AttributeValue,
    End,
    Node,
    NodeType,
    RecordGraph,
    SystemGraph,
    graph_element_names,
    graph_endpoint_nodes,
    graph_nodes,
)
from katra.jobs import Checkpoint
from katra.links import link_questions
from katra.sources import ANSWERS_LABEL
from katra.system_model import (
    Assumption,
    CapabilityStatement,
    Citation,
    ElementControl,
    ElementPrefix,
    SystemModel,
    control_from_text,
)
from katra.validation import ValidationIssue, validate
from tests import graph_memory
from tests.factories import applied_projection, sample_report, valid_model
from tests.graph_memory import MemoryElement, MemoryGraph, MemoryRecord, memory_record

LOGIN = "flow:entity:customer>process:web-app>login"
WEB_APP = "process:web-app"
TOKEN = "credential:session-token"
CLERK = "principal:clerk"


def test_a_node_type_is_a_closed_set_that_the_type_checker_reads():
    """``Node.type`` and the ``node_type`` of ``graph_nodes`` take the five
    element types and the subject types of the catalog, so ``mypy`` refuses
    another spelling. The second implementation holds the same sets."""
    assert get_args(NodeType) == (*get_args(ElementPrefix), *get_args(SubjectType))
    assert get_type_hints(Node)["type"] == NodeType
    assert get_type_hints(graph_nodes)["node_type"] == NodeType
    assert get_type_hints(MemoryElement)["type"] == ElementPrefix
    assert (
        get_type_hints(MemoryRecord)["subjects"]
        == tuple[tuple[str, SubjectType, str], ...]
    )


@cache
def corpus_inputs() -> dict[str, tuple[SystemModel, AssertionCatalog | None]]:
    """Each corpus case without a catalog, and each case with its reference
    catalog where it has one."""
    found: dict[str, tuple[SystemModel, AssertionCatalog | None]] = {}
    for case in load_corpus(CORPUS_DIR):
        found[f"{case.id}:no-catalog"] = (case.model, None)
        if facts_path(CORPUS_DIR / case.id).is_file():
            found[f"{case.id}:catalog"] = (
                case.model,
                reference_catalog(
                    load_facts(CORPUS_DIR / case.id),
                    case.model,
                    source_texts(case.sources),
                ),
            )
    return found


def record_graph(model: SystemModel, catalog: AssertionCatalog | None) -> RecordGraph:
    """The adapter over a record, with the prepared model of ``prepared_view``."""
    held = AssertionCatalog() if catalog is None else catalog
    return RecordGraph(model, catalog, prepared=prepared_view(model, held)[0])


def _subjects(*extra: Subject) -> list[Subject]:
    """A subject for each element of the shared valid model, then ``extra``."""
    held = []
    for element in valid_model().elements():
        subject_type = graph_subject_type(element.id)
        assert subject_type is not None
        held.append(Subject(id=element.id, type=subject_type, label=element.name))
    return [*held, *extra]


#: The label and the text of the Source that the rows of the fixtures quote.
NOTES = "Design notes"
NOTES_TEXT = (
    "The login uses TLS 1.2. The login uses TLS 1.3. The login takes an OAuth"
    " bearer token or a session token, and no login check. The web app is"
    " internal, and it is internet-facing. The clerk may read invoices. The"
    " token sits in a vault on the build host. We are not sure about the"
    " transport. The web app runs on the internet."
)


def row(
    subject: str, predicate: str, value: str, quote: str = "", **fields: object
) -> Assertion:
    """A stated row of the assertion pass with a span of ``quote``, or of the
    value where ``quote`` is empty. ``fields`` replaces any field."""
    base: dict[str, object] = {
        "basis": "stated",
        "origin": "assertion-pass",
        "support": [support_span(quote or value, NOTES, NOTES_TEXT)],
    }
    if value == "unknown":
        base["reason"] = "silent"
    return Assertion.model_validate(
        {"subject": subject, "predicate": predicate, "value": value} | base | fields
    )


#: The text of the answers Source that the answer rows of the fixtures quote.
ANSWERS_TEXT = (
    "- authentication: mutual TLS\n- transport: TLS 1.3\n- zone: internal network"
)


def answer(
    subject: str, predicate: str, value: str, quote: str = "", **fields: object
) -> Assertion:
    """A row of a submitter's answer, with its span of the answers Source.
    ``fields`` replaces any other field."""
    held = row(
        subject,
        predicate,
        value,
        origin="answer",
        support=[support_span(quote or value, ANSWERS_LABEL, ANSWERS_TEXT)],
    )
    return Assertion.model_validate(held.model_dump() | fields)


CREDENTIAL = Subject(id=TOKEN, type="credential", label="session token")
PRINCIPAL = Subject(id=CLERK, type="principal", label="clerk")
PLACED = row(
    WEB_APP, "network-membership", "boundary:internet", quote="runs on the internet"
)

#: The scope of a fact of the production environment.
PRODUCTION = [Qualifier(kind="environment", value="production")]

#: The hand-made catalogs over the shared valid model, by the shape each holds.
FIXTURES: dict[str, list[Assertion]] = {
    "conflicting Sources on a Data Flow": [
        row(LOGIN, "transport-encryption", "TLS 1.2"),
        row(LOGIN, "transport-encryption", "TLS 1.3"),
    ],
    "two spellings of one value beside another value": [
        row(LOGIN, "transport-encryption", "TLS 1.3", scope=PRODUCTION),
        row(LOGIN, "transport-encryption", "TLS 1.2", scope=PRODUCTION),
        answer(
            LOGIN,
            "transport-encryption",
            "tls 1.3",
            quote="TLS 1.3",
            scope=PRODUCTION,
        ),
    ],
    "an answer that repeats a value in another spelling": [
        row(LOGIN, "transport-encryption", "TLS 1.3"),
        row(LOGIN, "transport-encryption", "TLS 1.2"),
        answer(LOGIN, "transport-encryption", "tls 1.3", quote="TLS 1.3"),
    ],
    "two origins that spell one value in two ways": [
        row(LOGIN, "transport-encryption", "TLS 1.3"),
        row(
            LOGIN,
            "transport-encryption",
            "tls 1.3",
            quote="TLS 1.3",
            origin="reading",
        ),
    ],
    "an answer that adjudicates a conflict": [
        row(LOGIN, "authentication-mechanism", "OAuth bearer token"),
        row(LOGIN, "authentication-mechanism", "absent", quote="no login check"),
        answer(LOGIN, "authentication-mechanism", "mutual TLS"),
    ],
    "two predicates on one attribute": [
        row(LOGIN, "authentication-mechanism", "OAuth bearer token"),
        row(LOGIN, "credential-presented", TOKEN, quote="session token"),
    ],
    "a cross conflict": [
        row(LOGIN, "authentication-mechanism", "absent", quote="no login check"),
        row(LOGIN, "credential-presented", TOKEN, quote="session token"),
    ],
    "a scoped fact": [
        row(
            LOGIN,
            "transport-encryption",
            "TLS 1.3",
            scope=[Qualifier(kind="environment", value="production")],
        ),
    ],
    "an unresolved mention as an end": [
        row(
            CLERK,
            "authorization-grant",
            "may read invoices",
            scope=[
                Qualifier(kind="resource", value="the invoice tables"),
                Qualifier(kind="operation", value="read"),
            ],
        ),
        row(TOKEN, "credential-custody", "a vault on the build host"),
    ],
    "a rejected projection beside an accepted answer": [
        row(WEB_APP, "internet-exposure", "internal"),
        row(WEB_APP, "internet-exposure", "internet-facing"),
        answer(LOGIN, "authentication-mechanism", "mutual TLS"),
    ],
    "two projections that pass alone": [
        row(WEB_APP, "internet-exposure", "internal"),
        answer(LOGIN, "authentication-mechanism", "mutual TLS"),
    ],
    "an unknown with its reason": [
        row(
            LOGIN,
            "transport-encryption",
            "unknown",
            quote="We are not sure about the transport",
            reason="hedged",
        ),
    ],
    "a gate issue before the projection": [
        row(LOGIN, "transport-encryption", "TLS 1.3"),
    ],
    "an unchecked row over a lead": [
        PLACED,
        row(
            "store:orders-db",
            "storage-encryption",
            "AES-256",
            basis="inferred",
            support=[],
            premises=[assertion_id(PLACED)],
            explanation="the store sits in a placed zone",
        ),
    ],
}

#: The fixture with a conflict inside one group and a cross conflict at one
#: subject and scope.
GROUP_AND_CROSS = "a conflict inside a group beside a cross conflict"
FIXTURES[GROUP_AND_CROSS] = [
    row(LOGIN, "authentication-mechanism", "OAuth bearer token"),
    row(LOGIN, "authentication-mechanism", "absent", quote="no login check"),
    row(LOGIN, "credential-presented", TOKEN, quote="session token"),
]

#: The fixture where a conflict inside a group and a cross conflict at that
#: group hold the same values.
SAME_VALUES = "a conflict inside a group and a cross conflict with one set of values"
FIXTURES[SAME_VALUES] = [
    row(LOGIN, "content-validation-validates", "absent", quote="no login check"),
    row(LOGIN, "content-validation-validates", "yes", quote="The login takes"),
    row(LOGIN, "content-validation", "absent", quote="no login check"),
]

#: The fixture with a row that a person checked.
CHECKED = "a row that a person checked"
FIXTURES[CHECKED] = [
    row(
        LOGIN,
        "transport-encryption",
        "TLS 1.3",
        assessment="supported",
        assessor="alice",
    )
]

#: The fixture whose model holds an issue of the gate on purpose.
INVALID_MODEL = "a gate issue before the projection"

#: The fixture whose model states that a Data Flow has no encryption in
#: transit, beside an unchecked row that states one.
STORE_ORDER = "flow:process:web-app>store:orders-db>store-order"
CONTRADICTED = "a row that the model contradicts"
FIXTURES[CONTRADICTED] = [row(STORE_ORDER, "transport-encryption", "TLS 1.3")]

#: A row of a submitter's answer and a row of the assertion pass with one
#: assertion ID, at two places. At the Data Flow the answer comes first, and at
#: the process the answer comes last.
SPOKEN = answer(LOGIN, "transport-encryption", "tls 1.3", quote="TLS 1.3")
WRITTEN = row(LOGIN, "transport-encryption", "TLS 1.3")
ZONE = "boundary:internal-network"
INFERRED_ZONE = row(
    WEB_APP,
    "network-membership",
    ZONE,
    basis="inferred",
    support=[],
    premises=[assertion_id(WRITTEN)],
    explanation="the login uses TLS inside the network",
)
ANSWERED_ZONE = answer(WEB_APP, "network-membership", ZONE, quote="internal network")

#: The fixture with two observations of one assertion. The validity gate
#: refuses it (``duplicate-assertion``), so the tests build it without the gate.
SHARED_ID = "two observations of one assertion"
FIXTURES[SHARED_ID] = [SPOKEN, WRITTEN, INFERRED_ZONE, ANSWERED_ZONE]

#: A row of a Source that an answer superseded, the answer that disagrees with
#: it at its place, and a row of a Source that no answer superseded.
SUPERSEDED = row(LOGIN, "transport-encryption", "TLS 1.2")
OVERRULING = answer(LOGIN, "transport-encryption", "TLS 1.3")
STANDING = row(LOGIN, "transport-encryption", "TLS 1.3")


#: The scope of a fact of the test environment.
TEST = [Qualifier(kind="environment", value="test")]

#: The fixtures with a settled value for production, and a fact of the test
#: environment that is open, by the state of the group.
OPEN_ELSEWHERE = {
    "conflicting": "a settled scope beside a conflict in another scope",
    "unknown": "a settled scope beside an unknown in another scope",
}
FIXTURES[OPEN_ELSEWHERE["conflicting"]] = [
    row(LOGIN, "transport-encryption", "TLS 1.3", scope=PRODUCTION),
    row(LOGIN, "transport-encryption", "TLS 1.3", scope=TEST),
    row(LOGIN, "transport-encryption", "TLS 1.2", scope=TEST),
]
FIXTURES[OPEN_ELSEWHERE["unknown"]] = [
    row(LOGIN, "transport-encryption", "TLS 1.3", scope=PRODUCTION),
    row(LOGIN, "transport-encryption", "unknown", quote="transport", scope=TEST),
]


def fixture(name: str) -> tuple[SystemModel, AssertionCatalog]:
    model = valid_model()
    if name == INVALID_MODEL:
        model.assumptions.append(
            Assumption(
                assumption="the orders store encrypts at rest",
                element_id="store:orders-db",
                attribute="encryption_at_rest",
                basis="inferred",
            )
        )
    if name == CONTRADICTED:
        (flow,) = (flow for flow in model.data_flows if flow.id == STORE_ORDER)
        flow.encryption_in_transit = ElementControl(state="absent")
    return model, AssertionCatalog(
        subjects=_subjects(CREDENTIAL, PRINCIPAL), entries=FIXTURES[name]
    )


def answers(graph: SystemGraph, model: SystemModel, catalog: AssertionCatalog | None):
    """What each member gives on each element attribute and each catalog place."""
    found: dict[object, object] = {
        "nodes": graph.nodes(),
        "relationships": graph.relationships(),
        "crossings": graph.crossings(),
        "through paths": graph.through_paths(),
        "subject nodes": graph.subject_nodes(),
        "assumed zones": graph.assumed_zones(),
        "assumptions": graph.assumed_values(),
        "capability states": graph.capability_states(),
        "capability facts": graph.capability_facts(),
        "held open": graph.held_open_attributes(),
        "contradicted": graph.contradicted(),
        "conflicts": graph.conflicts(),
        "evidence": list(graph.evidence().items()),
    }
    for element in model.elements():
        found[element.id, "assets"] = graph.assets(element.id)
        found[element.id, "held assets"] = graph.held_assets(element.id)
        found[element.id, "citations"] = graph.citations(element.id)
        found[element.id, "quoted citations"] = graph.quoted_citations(element.id)
        found[element.id, "attribute names"] = graph.attribute_names(element.id)
        found[element.id, "reaches"] = graph.reachable_from(element.id)
        found[element.id, "flow ends"] = graph.flow_ends(element.id)
        found[element.id, "flows at"] = graph.flows_at(element.id)
        for name in type(element).model_fields:
            try:
                found[element.id, name] = graph.attribute(element.id, name)
            except TypeError:
                continue
    for entry in [] if catalog is None else catalog.entries:
        place = (entry.subject, entry.predicate)
        scope = tuple((held.kind, held.value) for held in entry.scope)
        found[place] = graph.facts(*place, scope=ANY_SCOPE)
        found[*place, "unscoped"] = graph.facts(*place, scope=())
        found[*place, scope] = graph.facts(*place, scope=scope)
        found["observations", assertion_id(entry)] = graph.observations(
            assertion_id(entry)
        )
    found["observations", "assertion:none"] = graph.observations("assertion:none")
    found["observations"] = graph.observations()
    return found


def graphs(name: str) -> tuple[RecordGraph, MemoryGraph]:
    model, catalog = fixture(name)
    return record_graph(model, catalog), MemoryGraph(memory_record(model, catalog))


@pytest.mark.parametrize("name", sorted(set(FIXTURES) - {INVALID_MODEL, SHARED_ID}))
def test_each_fixture_is_a_record_that_the_gates_accept(name):
    """The two implementations read a record that production can hold."""
    model, catalog = fixture(name)
    sources = {NOTES: NOTES_TEXT, ANSWERS_LABEL: ANSWERS_TEXT}

    assert not catalog_issues(catalog, model=model, sources=sources, sections=())
    assert not validate(model)


class TestTheTwoImplementationsAgree:
    @pytest.mark.parametrize("name", sorted(corpus_inputs()))
    def test_on_each_corpus_case(self, name):
        model, catalog = corpus_inputs()[name]

        assert answers(record_graph(model, catalog), model, catalog) == answers(
            MemoryGraph(memory_record(model, catalog)), model, catalog
        )

    @pytest.mark.parametrize("name", sorted(FIXTURES))
    def test_on_each_fixture(self, name):
        model, catalog = fixture(name)

        assert answers(record_graph(model, catalog), model, catalog) == answers(
            MemoryGraph(memory_record(model, catalog)), model, catalog
        )


@pytest.mark.parametrize("name", sorted(corpus_inputs()))
def test_the_effective_value_of_each_attribute_is_the_prepared_model(name):
    """The adapter reads each attribute of the prepared model that it is given."""
    model, catalog = corpus_inputs()[name]
    projected = model if catalog is None else prepared_view(model, catalog)[0]
    graph = record_graph(model, catalog)

    for element in projected.elements():
        for attribute in type(element).model_fields:
            try:
                expected = held_text(getattr(element, attribute))
            except TypeError:
                continue
            assert graph.attribute(element.id, attribute).value == expected


def _projected(name: str) -> tuple[SystemModel, AssertionCatalog | None]:
    model, catalog = corpus_inputs()[name]
    held = AssertionCatalog() if catalog is None else catalog
    return prepared_view(model, held)[0], catalog


def _outcomes(name: str) -> list[ProjectionOutcome]:
    """The outcome of each projection of the case, as ``prepare`` records it."""
    return record_graph(*corpus_inputs()[name]).projection_outcomes()


class TestTheGraphOfAProjectedModel:
    @pytest.mark.parametrize("name", sorted(corpus_inputs()))
    def test_the_two_implementations_agree(self, name):
        projected, catalog = _projected(name)
        outcomes = _outcomes(name)

        assert answers(
            RecordGraph.of_projected(projected, catalog, outcomes), projected, catalog
        ) == answers(
            MemoryGraph.of_projected(projected, catalog, outcomes), projected, catalog
        )

    @pytest.mark.parametrize("name", sorted(corpus_inputs()))
    def test_each_attribute_is_the_attribute_of_the_extracted_model(self, name):
        """The value, the extracted value, and each projection with its status
        and its gate codes are those of the graph of the extracted model."""
        model, catalog = corpus_inputs()[name]
        projected, _ = _projected(name)
        outcomes = _outcomes(name)

        def held(graph: SystemGraph) -> list[object]:
            found = answers(graph, projected, catalog).values()
            return [value for value in found if isinstance(value, AttributeValue)]

        extracted = held(record_graph(model, catalog))
        assert extracted
        assert held(RecordGraph.of_projected(projected, catalog, outcomes)) == extracted

    @pytest.mark.parametrize("graph_of", [RecordGraph, MemoryGraph])
    def test_a_projection_with_no_record_has_no_status(self, graph_of):
        """A caller that holds no record of the projections gets each
        projection, and its status is not available."""
        model, catalog = fixture("two projections that pass alone")
        projected = prepared_view(model, catalog)[0]

        found = graph_of.of_projected(projected, catalog).attribute(
            LOGIN, "authentication"
        )

        assert found.projection.value == "mutual TLS"
        assert (found.projection.status, found.projection.gate_codes) == (None, ())


@pytest.mark.parametrize("graph", graphs("conflicting Sources on a Data Flow"))
def test_two_sources_that_disagree_are_each_disputed(graph):
    found = graph.facts(LOGIN, "transport-encryption", scope=())

    assert found.state == "conflicting"
    assert [entry.disputed for entry in found.observations] == [True, True]
    assert graph.attribute(LOGIN, "encryption_in_transit").projection.reason == (
        "several-values"
    )


@pytest.mark.parametrize("graph", graphs("an answer that adjudicates a conflict"))
def test_an_answer_settles_the_rows_that_agree_with_it(graph):
    found = graph.facts(LOGIN, "authentication-mechanism", scope=())

    assert [(entry.value, entry.settled) for entry in found.observations] == [
        ("OAuth bearer token", True),
        ("absent", False),
        ("mutual TLS", True),
    ]
    assert graph.attribute(LOGIN, "authentication").value == "mutual TLS"


@pytest.mark.parametrize("graph", graphs(CHECKED))
def test_an_observation_names_who_assessed_its_row(graph):
    (found,) = graph.observations()

    assert (found.assessment, found.assessor) == ("supported", "alice")


@pytest.mark.parametrize("graph", graphs("two predicates on one attribute"))
def test_two_predicates_on_one_attribute_each_read_alone(graph):
    mechanism = graph.facts(LOGIN, "authentication-mechanism", scope=())
    credential = graph.facts(LOGIN, "credential-presented", scope=())

    assert [entry.value for entry in mechanism.settled] == ["OAuth bearer token"]
    assert [entry.value for entry in credential.settled] == [TOKEN]
    projection = graph.attribute(LOGIN, "authentication").projection
    assert (projection.reason, projection.status) == ("compatible", "held-back")


@pytest.mark.parametrize("graph", graphs("a cross conflict"))
def test_a_cross_conflict_disputes_both_predicates(graph):
    assert (
        graph.facts(LOGIN, "authentication-mechanism", scope=()).state == "conflicting"
    )
    assert graph.facts(LOGIN, "credential-presented", scope=()).state == "conflicting"
    assert graph.attribute(LOGIN, "authentication").projection.reason == (
        "cross-conflict"
    )


@pytest.mark.parametrize("graph", graphs(GROUP_AND_CROSS))
def test_a_conflict_inside_a_group_and_a_cross_conflict_are_two_records(graph):
    """Each record names its own original predicate (ADR 0180, section 8, rule
    3), and holds the disputed observations of its group."""
    _, catalog = fixture(GROUP_AND_CROSS)
    mechanism = tuple(assertion_id(entry) for entry in catalog.entries[:2])

    assert [
        (each.kind, each.predicate, each.values, each.observations)
        for each in graph.conflicts()
    ] == [
        (
            "group",
            "authentication-mechanism",
            ("OAuth bearer token", "absent"),
            mechanism,
        ),
        ("cross", "authentication-mechanism", ("absent", TOKEN), mechanism),
        (
            "cross",
            "credential-presented",
            ("absent", TOKEN),
            (assertion_id(catalog.entries[2]),),
        ),
    ]
    assert {
        (each.subject, each.scope, each.scope_key) for each in graph.conflicts()
    } == {(LOGIN, (), "any")}


@pytest.mark.parametrize("graph", graphs(SAME_VALUES))
def test_a_group_record_and_a_cross_record_with_one_set_of_values_stay_two(graph):
    assert [(each.kind, each.predicate, each.values) for each in graph.conflicts()] == [
        ("cross", "content-validation", ("absent", "yes")),
        ("cross", "content-validation-validates", ("absent", "yes")),
        ("group", "content-validation-validates", ("absent", "yes")),
    ]


@pytest.mark.parametrize("graph", graphs("an answer that adjudicates a conflict"))
def test_a_group_that_an_answer_adjudicates_gives_no_record(graph):
    assert graph.conflicts() == ()


@pytest.mark.parametrize("graph", graphs("a scoped fact"))
def test_a_scoped_fact_keeps_its_scope_and_qualifies_the_attribute(graph):
    production = (("environment", "production"),)
    (found,) = graph.facts(LOGIN, "transport-encryption", scope=production).observations
    attribute = graph.attribute(LOGIN, "encryption_in_transit")

    assert found.scope == production
    assert attribute.value == (
        "unknown; stated only for part of what this carries:"
        " TLS 1.3 (environment production)"
    )
    assert attribute.reading == "unverified"


@pytest.mark.parametrize("graph", graphs("an unresolved mention as an end"))
def test_a_mention_keeps_its_wording_and_names_no_node(graph):
    grant, custody = graph.relationships()[-2:]

    assert [end.wording for end in grant.ends] == [None, "the invoice tables"]
    assert grant.ends == (
        End("holder", CLERK, None),
        End("resource", None, "the invoice tables"),
    )
    assert custody.ends == (
        End("kept-credential", TOKEN, None),
        End("place", None, "a vault on the build host"),
    )


@pytest.mark.parametrize(
    "graph", graphs("a rejected projection beside an accepted answer")
)
def test_a_rejected_projection_shows_its_codes_and_the_answer_applies(graph):
    """A qualified ``exposure`` on an attribute with an Assumption fails the
    gate, so only that projection is rejected. The accepted answer applies."""
    exposure = graph.attribute(WEB_APP, "exposure")
    authentication = graph.attribute(LOGIN, "authentication")

    assert exposure.value == "internet-facing"
    assert exposure.projection.status == "rejected"
    assert exposure.projection.gate_codes == ("assumption-on-unknown",)
    assert authentication.projection.status == "applied"
    assert authentication.projection.gate_codes == ()
    assert (authentication.extracted, authentication.value) == (
        "session cookie",
        "mutual TLS",
    )
    assert [
        entry.value
        for entry in graph.facts(LOGIN, "authentication-mechanism", scope=()).settled
    ] == ["mutual TLS"]


def _refuses_the_two_together(model: SystemModel) -> list[ValidationIssue]:
    """The validity gate, with one more issue where ``exposure`` reads
    ``internal`` and the login takes mutual TLS."""
    found = validate(model)
    exposure = {process.id: process.exposure for process in model.processes}
    authentication = {flow.id: flow.authentication for flow in model.data_flows}
    together = exposure[WEB_APP] == "internal" and (
        held_text(authentication[LOGIN]) == "mutual TLS"
    )
    if together:
        found.append(
            ValidationIssue(code="invalid-reference", message="the two together")
        )
    return found


def test_projections_that_pass_alone_and_fail_together_are_each_rejected(
    monkeypatch,
):
    """The gate reads the projections that pass alone, together. An issue
    there rejects each of them, so the model keeps what extraction wrote."""
    monkeypatch.setattr(assertions, "validate", _refuses_the_two_together)
    monkeypatch.setattr(graph_memory, "validate", _refuses_the_two_together)

    for graph in graphs("two projections that pass alone"):
        for element_id, attribute in ((WEB_APP, "exposure"), (LOGIN, "authentication")):
            found = graph.attribute(element_id, attribute)
            assert found.projection.status == "rejected"
            assert found.projection.gate_codes == ("invalid-reference",)
            assert found.value == found.extracted


@pytest.mark.parametrize("graph", graphs("two projections that pass alone"))
def test_projections_that_pass_alone_and_together_each_apply(graph):
    assert graph.attribute(WEB_APP, "exposure").value == "internal"
    assert graph.attribute(LOGIN, "authentication").value == "mutual TLS"


@pytest.mark.parametrize("graph", graphs("a gate issue before the projection"))
def test_a_gate_issue_before_the_projection_rejects_each_projection(graph):
    """ADR 0180, section 8, rule 6: the model held the issue before."""
    encryption = graph.attribute(LOGIN, "encryption_in_transit")

    assert encryption.projection.status == "rejected"
    assert encryption.projection.gate_codes == ("assumption-on-unknown",)
    assert encryption.value == encryption.extracted


@pytest.mark.parametrize("graph", graphs("an unknown with its reason"))
def test_an_unknown_keeps_its_reason(graph):
    (found,) = graph.facts(LOGIN, "transport-encryption", scope=()).observations

    assert (found.value, found.reason, found.settled) == ("unknown", "hedged", False)
    assert graph.attribute(LOGIN, "encryption_in_transit").projection.status == (
        "qualified"
    )


@pytest.mark.parametrize("graph", graphs("an unchecked row over a lead"))
def test_an_unchecked_row_does_not_close_a_lead(graph):
    """ADR 0041: an unchecked row writes a qualified ``unknown`` over an
    attribute that does not read ``stated``."""
    stored = graph.attribute("store:orders-db", "encryption_at_rest")

    assert stored.value == (
        "unknown; the sources state this and no reviewer has checked it: AES-256"
    )


def _reviewed(value: str, quote: str = "", **fields: object) -> Assertion:
    """A row about the encryption of the store order that a person supported."""
    quote = quote or ("transport" if value in ("unknown", "absent") else "")
    checked = {"assessment": "supported", "assessor": "alice"}
    return row(STORE_ORDER, "transport-encryption", value, quote, **checked, **fields)


#: An unchecked row that states a control.
UNCHECKED = row(STORE_ORDER, "transport-encryption", "TLS 1.3")
GUARDED = "unknown; the sources state this and no reviewer has checked it: TLS 1.3"
TWO_VALUES = "unknown; the sources state values that cannot all hold: "


@pytest.mark.parametrize("held", ["absent", "unknown"])
@pytest.mark.parametrize(
    ("entries", "status", "value"),
    [
        pytest.param([UNCHECKED], "guarded", GUARDED, id="no review"),
        pytest.param(
            [UNCHECKED, _reviewed("unknown")],
            "guarded",
            GUARDED,
            id="a supported unknown",
        ),
        pytest.param(
            [UNCHECKED, _reviewed("unknown", scope=PRODUCTION)],
            "guarded",
            GUARDED,
            id="a supported unknown of another scope",
        ),
        pytest.param(
            [UNCHECKED, _reviewed("TLS 1.2")],
            "qualified",
            f"{TWO_VALUES}TLS 1.2; TLS 1.3",
            id="support for another value",
        ),
        pytest.param(
            [UNCHECKED, _reviewed("TLS 1.3", scope=PRODUCTION)],
            "qualified",
            "unknown; stated only for part of what this carries: TLS 1.3; TLS 1.3"
            " (environment production)",
            id="support for another scope",
        ),
        pytest.param(
            [UNCHECKED, _reviewed("absent")],
            "qualified",
            f"{TWO_VALUES}TLS 1.3; none",
            id="support for the opposite",
        ),
        pytest.param(
            [UNCHECKED, _reviewed("tls 1.3", quote="TLS 1.3", origin="reading")],
            "applied",
            "TLS 1.3",
            id="support for the value from another origin",
        ),
        pytest.param([_reviewed("TLS 1.3")], "applied", "TLS 1.3", id="a review"),
    ],
)
def test_only_support_for_the_value_and_the_scope_closes_a_lead(
    held, entries, status, value
):
    """ADR 0041: a review closes a lead only with the value that the
    projection writes. The status says what happened to that value."""
    model = valid_model()
    (flow,) = (flow for flow in model.data_flows if flow.id == STORE_ORDER)
    flow.encryption_in_transit = ElementControl(state=held)
    if (held, status) == ("absent", "guarded"):
        value = "none"

    for graph in _both(model, _catalog(*entries)):
        found = graph.attribute(STORE_ORDER, "encryption_in_transit")
        assert (found.projection.status, found.value) == (status, value)


def test_an_unchecked_row_writes_over_a_stated_control():
    """The guard protects a lead only, and a stated control is no lead."""
    model = valid_model()
    (flow,) = (flow for flow in model.data_flows if flow.id == STORE_ORDER)
    flow.encryption_in_transit = ElementControl(state="stated", detail="TLS 1.2")

    for graph in _both(model, _catalog(UNCHECKED)):
        found = graph.attribute(STORE_ORDER, "encryption_in_transit")
        assert (found.projection.status, found.value) == ("applied", "TLS 1.3")


@pytest.mark.parametrize("state", sorted(OPEN_ELSEWHERE))
def test_a_lookup_reads_the_scope_that_it_names_and_no_other_one(state):
    """The settled production value, the open test fact and the unscoped fact
    that no row states each have their own state."""
    production, test = (("environment", "production"),), (("environment", "test"),)
    for graph in graphs(OPEN_ELSEWHERE[state]):
        found = {
            scope: graph.facts(LOGIN, "transport-encryption", scope=scope)
            for scope in (production, test, ())
        }

        assert {scope: group.state for scope, group in found.items()} == {
            production: "answered",
            test: state,
            (): "unasked",
        }
        assert [entry.value for entry in found[production].settled] == ["TLS 1.3"]
        assert found[test].settled == found[()].observations == ()
        for scope, group in found.items():
            assert {entry.scope for entry in group.observations} <= {scope}


def test_two_spellings_and_two_orders_of_a_scope_are_one_scope():
    held = [Qualifier(kind="environment", value="Production"), *TEST]
    entry = row(LOGIN, "transport-encryption", "TLS 1.3", scope=held)
    for graph in _both(valid_model(), _catalog(entry)):

        def rows(*scope, graph=graph):
            found = graph.facts(LOGIN, "transport-encryption", scope=scope)
            return len(found.observations)

        production, test = ("environment", "production "), ("environment", "test")
        assert rows(production, test) == rows(test, production) == 1
        assert rows(production) == rows(("principal", "production"), test) == 0
        assert rows(("environment", "")) == rows(("no-kind", "test")) == 0


@pytest.mark.parametrize("graph", graphs(OPEN_ELSEWHERE["conflicting"]))
def test_a_lookup_across_the_scopes_narrows_splits_and_adds(graph):
    found = graph.facts(LOGIN, "transport-encryption", scope=ANY_SCOPE)
    production, one, other = graph.observations()

    assert found.each_scope() == (production, one, other)
    assert found.settled.each_scope() == (production,)
    assert found.holding("TLS 1.3").each_scope() == (production,)
    assert {value: held.each_scope() for value, held in found.by_value().items()} == {
        "TLS 1.3": (production, one),
        "TLS 1.2": (other,),
    }
    assert (found.settled + found).each_scope() == (production, production, one, other)
    assert found
    assert not found.holding("TLS 1.2")


@pytest.mark.parametrize("graph", graphs(OPEN_ELSEWHERE["conflicting"]))
def test_a_lookup_with_no_scope_named_is_refused(graph):
    with pytest.raises(TypeError, match="scope"):
        graph.facts(LOGIN, "transport-encryption")


@pytest.mark.parametrize("graph", graphs(CONTRADICTED))
def test_a_row_that_the_model_contradicts_holds_its_attribute_open(graph):
    """The model states the opposite of a settled row, so the row is an open
    question and the stated absence is no fact."""
    (found,) = graph.observations()
    catalog = graph.evidence()

    assert found.settled
    assert graph.contradicted() == {found.id}
    assert graph.held_open_attributes() == {(STORE_ORDER, "encryption_in_transit")}
    assert catalog[found.id] == Ground(kind="unknown-assertion", assertion=found.id)
    assert f"absent:{STORE_ORDER}:encryption_in_transit" not in catalog


@pytest.mark.parametrize("graph", graphs("a scoped fact"))
def test_an_observation_names_its_place_its_scope_key_and_its_support(graph):
    (found,) = graph.observations()
    (entry,) = fixture("a scoped fact")[1].entries

    assert found.place == place_identity(entry)
    assert found.place.split("~")[2] == found.scope_key != "any"
    assert found.support == ((NOTES, "TLS 1.3"),)


@pytest.mark.parametrize("graph", graphs("two predicates on one attribute"))
def test_each_catalog_subject_is_a_subject_node_with_its_own_label(graph):
    """A subject whose ID is an Element ID is a subject node too, with the
    label of the subject and not the name of the element."""
    labels = {node.id: node.label for node in graph.subject_nodes()}

    assert labels[TOKEN] == "session token"
    assert LOGIN in labels
    assert TOKEN in {node.id for node in graph.nodes()}


def _stated(capability: str, state: str) -> CapabilityStatement:
    return CapabilityStatement.model_validate(
        {
            "capability": capability,
            "state": state,
            "source_excerpt": "stated by a test",
            "source_label": "description",
            "origin": "reader",
        }
    )


def test_two_statements_that_disagree_leave_a_capability_unknown():
    model = valid_model()
    model.capabilities = [
        _stated("oauth", "present"),
        _stated("oauth", "absent"),
        _stated("tls-use", "present"),
        _stated("tls-use", "present"),
    ]
    for graph in (record_graph(model, None), MemoryGraph(memory_record(model, None))):
        assert graph.capability_states() == {"oauth": "unknown", "tls-use": "present"}


def test_a_capability_fact_carries_the_quote_of_each_statement():
    """A fact whose statements agree carries the quote of each, and a field
    statement adds its basis. A fact whose statements disagree has none."""
    model = valid_model()
    field = _stated("tls-use", "present").model_copy(
        update={"origin": "field", "basis": "the login flow states TLS"}
    )
    model.capabilities = [
        _stated("oauth", "present"),
        _stated("oauth", "absent"),
        _stated("tls-use", "present"),
        field,
    ]
    for graph in (record_graph(model, None), MemoryGraph(memory_record(model, None))):
        assert graph.capability_facts() == {
            "oauth": CapabilityFact("oauth", "unknown"),
            "tls-use": CapabilityFact(
                "tls-use",
                "present",
                (
                    "description: stated by a test",
                    "description: stated by a test (the login flow states TLS)",
                ),
            ),
        }


def test_an_assumption_on_a_zone_names_its_element():
    model = valid_model()
    model.assumptions.append(
        Assumption(
            assumption="the web app is internal",
            element_id=WEB_APP,
            attribute="trust_zone",
            basis="inferred",
        )
    )
    for graph in (record_graph(model, None), MemoryGraph(memory_record(model, None))):
        assert graph.assumed_zones() == {WEB_APP}
        assert graph.attribute_names(WEB_APP) == (
            "technology",
            "trust_zone",
            "exposure",
            "interface_kind",
        )


def test_a_projection_of_an_inferred_row_adds_an_assumption_with_its_basis():
    model, catalog = fixture(SHARED_ID)
    named = assertion_id(INFERRED_ZONE)

    for graph in (
        record_graph(model, catalog),
        MemoryGraph(memory_record(model, catalog)),
    ):
        assert graph.assumed_values()[-1] == AssumedValue(
            WEB_APP,
            "trust_zone",
            f"inferred by the assertion pass from the sources ({named})",
        )
        assert graph.assumed_values()[: len(model.assumptions)] == tuple(
            AssumedValue(entry.element_id, entry.attribute, entry.basis)
            for entry in model.assumptions
        )


def test_a_citation_quotes_a_source_only_with_a_label_and_an_excerpt():
    model = valid_model()
    element = model.get(WEB_APP)
    assert element is not None
    element.citations += [Citation(label=NOTES), Citation(excerpt="no label")]
    element.assets = ["secrets", "pii", "secrets"]
    cited = tuple((one.label, one.excerpt) for one in element.citations)

    for graph in (record_graph(model, None), MemoryGraph(memory_record(model, None))):
        assert graph.citations(WEB_APP) == cited
        assert graph.quoted_citations(WEB_APP) == cited[:-2]
        assert graph.held_assets(WEB_APP) == ("secrets", "pii", "secrets")
        assert graph.assets(WEB_APP) == ("pii", "secrets")


def test_the_graph_of_an_extracted_model_reads_the_prepared_model():
    model, catalog = fixture("two projections that pass alone")

    assert answers(RecordGraph.of_extracted(model, catalog), model, catalog) == (
        answers(record_graph(model, catalog), model, catalog)
    )
    assert answers(RecordGraph.of_extracted(model, None), model, None) == (
        answers(RecordGraph.of_projected(model, None), model, None)
    )


def _two_records() -> tuple[SystemModel, AssertionCatalog, AssertionRecord]:
    model, catalog = fixture("two projections that pass alone")
    return (
        model,
        catalog,
        AssertionRecord(proposed=len(catalog.entries), catalog=catalog),
    )


def test_a_checkpoint_gives_the_graph_of_its_extracted_model():
    model, catalog, record = _two_records()
    held = Checkpoint(system_model=model, assertions=record)

    assert answers(held.graph(), model, catalog) == answers(
        RecordGraph.of_extracted(model, catalog), model, catalog
    )
    assert answers(held.graph(), model, catalog) != answers(
        RecordGraph.of_projected(model, catalog), model, catalog
    )
    assert answers(held.scope_graph(), model, None) == answers(
        RecordGraph.of_projected(model, None), model, None
    )


def test_a_report_gives_the_graph_of_its_projected_model():
    model, catalog, record = _two_records()
    report = sample_report().model_copy(
        update={"system_model": model, "assertions": record}
    )

    assert answers(report.graph(), model, catalog) == answers(
        RecordGraph.of_projected(model, catalog), model, catalog
    )
    assert answers(report.graph(), model, catalog) != answers(
        RecordGraph.of_extracted(model, catalog), model, catalog
    )
    assert answers(Checkpoint.of_report(report).scope_graph(), model, None) == answers(
        RecordGraph.of_projected(model, None), model, None
    )


def test_a_data_flow_is_a_relationship_and_the_subject_of_a_fact():
    graph = record_graph(*fixture("conflicting Sources on a Data Flow"))
    flow = graph.relationships()[0]

    assert (flow.id, flow.type, [end.role for end in flow.ends]) == (
        LOGIN,
        "data-flow",
        ["source", "destination"],
    )
    assert len(graph.facts(flow.id, "transport-encryption", scope=()).observations) == 2


def _both(model: SystemModel, catalog: AssertionCatalog) -> list[SystemGraph]:
    return [record_graph(model, catalog), MemoryGraph(memory_record(model, catalog))]


def _corrected() -> tuple[SystemModel, AssertionCatalog]:
    model, catalog = fixture("an unchecked row over a lead")
    catalog.entries.append(
        answer(
            WEB_APP,
            "network-membership",
            "boundary:internal-network",
            quote="internal network",
        )
    )
    return model, catalog


@pytest.mark.parametrize("graph", _both(*_corrected()))
def test_an_answer_that_corrects_the_second_end_keeps_the_relationship_id(graph):
    """A one-valued reference holds only its subject in the ID (ADR 0181)."""
    (placed,) = [
        found for found in graph.relationships() if found.type == "network-membership"
    ]

    assert [end.node for end in placed.ends] == [
        WEB_APP,
        "boundary:internet",
        "boundary:internal-network",
    ]
    assert len(placed.observations) == 2


@pytest.mark.parametrize("graph", _both(*_corrected()))
def test_a_relationship_names_its_settled_rows_apart(graph):
    """The row that the answer corrects stays visible, and is not settled."""
    (placed,) = [
        found for found in graph.relationships() if found.type == "network-membership"
    ]

    assert placed.settled == ((placed.observations[1], "answer"),)


@pytest.mark.parametrize(
    "graph",
    _both(
        valid_model(),
        AssertionCatalog(
            subjects=_subjects(),
            entries=[
                row(WEB_APP, "network-membership", zone, quote="runs on the internet")
                for zone in ("boundary:internet", "boundary:internal-network")
            ],
        ),
    ),
)
def test_a_disputed_row_of_a_relationship_is_visible_and_not_settled(graph):
    (placed,) = [
        found for found in graph.relationships() if found.type == "network-membership"
    ]

    assert (len(placed.observations), len(placed.ends)) == (2, 3)
    assert placed.settled == ()


def _one_assertion_of_two_origins() -> tuple[SystemModel, AssertionCatalog]:
    """Two rows of one assertion ID, of which a reviewer set the first aside."""
    given = row(
        WEB_APP, "network-membership", "boundary:internet", quote="runs on the internet"
    )
    aside = {"assessment": "unsupported", "assessor": "a reviewer"}
    return valid_model(), AssertionCatalog(
        subjects=_subjects(),
        entries=[
            given.model_copy(update=aside),
            given.model_copy(update={"origin": "reading"}),
        ],
    )


@pytest.mark.parametrize("graph", _both(*_one_assertion_of_two_origins()))
def test_a_settled_row_is_named_apart_from_the_other_row_of_its_assertion(graph):
    (placed,) = [
        found for found in graph.relationships() if found.type == "network-membership"
    ]
    identity = placed.observations[0]

    assert placed.observations == (identity, identity)
    assert placed.settled == ((identity, "reading"),)


SECOND = Subject(id="credential:bearer-token", type="credential", label="bearer token")


@pytest.mark.parametrize(
    "graph",
    _both(
        valid_model(),
        AssertionCatalog(
            subjects=_subjects(CREDENTIAL, SECOND),
            entries=[
                row(LOGIN, "credential-presented", TOKEN, quote="session token"),
                row(LOGIN, "credential-presented", SECOND.id, quote="bearer token"),
            ],
        ),
    ),
)
def test_two_presented_credentials_are_two_relationships(graph):
    """A many-valued reference holds its value in the ID (ADR 0181)."""
    presented = [
        found for found in graph.relationships() if found.type == "credential-presented"
    ]

    assert len({found.id for found in presented}) == 2


def test_each_declared_identity_agrees_with_the_value_kind_and_the_multiplicity():
    """ADR 0181: the value is in the ID only for a reference with several values,
    and each reference predicate is a relationship predicate."""
    references = {name for name, held in REGISTRY.items() if held.value == "reference"}

    assert references <= set(RELATIONSHIPS)
    for name, shape in RELATIONSHIPS.items():
        held = REGISTRY[name]
        assert shape.end_in_id == (
            held.value == "reference" and held.multiplicity == "many"
        ), name
        assert (shape.end == "resource") == ("resource" in held.requires), name


def test_the_gate_accepts_two_rows_of_two_origins_with_one_assertion_id():
    """An answer row and a row of a Source that state one value are two
    observations of one assertion (ADR 0180, section 2)."""
    model, catalog = fixture(SHARED_ID)
    sources = {NOTES: NOTES_TEXT, ANSWERS_LABEL: ANSWERS_TEXT}

    codes = {
        issue.code
        for issue, _ in catalog_issues(
            catalog, model=model, sources=sources, sections=()
        )
    }

    assert "duplicate-assertion" not in codes


@pytest.mark.parametrize("graph", graphs(SHARED_ID))
def test_each_observation_of_one_assertion_comes_in_record_order(graph):
    assert [
        (found.origin, found.value)
        for found in graph.observations(assertion_id(WRITTEN))
    ] == [("answer", "tls 1.3"), ("assertion-pass", "TLS 1.3")]
    assert graph.observations("assertion:none") == ()


def test_each_observation_of_the_job_comes_in_record_order():
    """The form with no assertion ID gives each row, each row of one ID too."""
    _, catalog = fixture(SHARED_ID)

    for graph in graphs(SHARED_ID):
        assert [found.id for found in graph.observations()] == [
            assertion_id(entry) for entry in catalog.entries
        ]


@pytest.mark.parametrize("graph", graphs("two predicates on one attribute"))
def test_two_predicates_behind_one_attribute_are_two_observations(graph):
    """Experiment 28: each predicate behind ``authentication`` stays its own
    observation, and each projects into the attribute. The row controls keep
    the present mapping of each row to the attribute."""
    found = graph.observations()

    assert [(each.predicate, each.attribute) for each in found] == [
        ("authentication-mechanism", "authentication"),
        ("credential-presented", "authentication"),
    ]
    assert row_controls(graph) == dict.fromkeys(
        (each.id for each in found), "authentication"
    )


def test_the_prefix_of_the_subject_id_decides_the_attribute():
    """A subject ID whose prefix names no element type projects into no
    attribute. A ``flow:`` subject that the model does not hold projects into
    the attribute of a Data Flow."""
    inferred = {"basis": "inferred", "support": [], "explanation": "a test row"}
    catalog = _catalog(
        row(CLERK, "authentication-mechanism", "OAuth bearer token", **inferred),
        row(
            "flow:nowhere", "authentication-mechanism", "OAuth bearer token", **inferred
        ),
    )

    for graph in _both(valid_model(), catalog):
        assert [found.attribute for found in graph.observations()] == [
            None,
            "authentication",
        ]


def test_an_element_type_without_the_attribute_takes_no_projection():
    """``authentication-mechanism`` projects into ``authentication`` on a Data
    Flow, and into nothing on a process."""
    model = valid_model()
    catalog = _catalog(row(WEB_APP, "authentication-mechanism", "OAuth bearer token"))

    for graph in _both(model, catalog):
        (found,) = graph.observations()
        assert found.attribute is None


def test_an_observation_states_the_control_missing_by_its_predicate():
    """``absent`` states the control missing, and so does the "no" of a part
    that protects on "yes"."""
    model = valid_model()
    catalog = _catalog(
        row(LOGIN, "authentication-mechanism", "absent", quote="no login check"),
        row(LOGIN, "transport-encryption", "TLS 1.3"),
        row(
            WEB_APP,
            "capacity-limits-rate",
            "no",
            basis="inferred",
            support=[],
            explanation="nothing limits the request rate",
        ),
    )

    for graph in _both(model, catalog):
        assert [found.states_missing for found in graph.observations()] == [
            True,
            False,
            True,
        ]


def _reversed(catalog: AssertionCatalog) -> AssertionCatalog:
    return catalog.model_copy(update={"entries": catalog.entries[::-1]})


def test_a_place_and_a_topic_read_each_row_of_one_assertion():
    """Each row of one assertion ID has the subject, the predicate and the
    value of the ID, so the places and the topic do not depend on the order."""
    model, catalog = fixture(SHARED_ID)
    ground = Ground(kind="unknown-assertion", assertion=assertion_id(WRITTEN))
    evidence = {ground.assertion: ground}

    for held in (catalog, _reversed(catalog)):
        graph = RecordGraph.of_projected(model, held)
        assert graph_ground_places(ground, graph) == frozenset({LOGIN})
        assert lead_topics(evidence, held) == frozenset(
            {f"{LOGIN}.transport-encryption"}
        )


def test_a_cited_assertion_shows_each_observation_with_its_origin():
    """ADR 0180, section 1: a citation resolves to the assertion."""
    model, catalog = fixture(SHARED_ID)
    ground = Ground(kind="assertion", assertion=assertion_id(WRITTEN))
    about = f"on `{LOGIN}` — unchecked"

    gloss = ground_gloss(ground, RecordGraph.of_projected(model, catalog))

    assert gloss == (
        f"`transport-encryption` stated `tls 1.3` {about} (answer);"
        f" `transport-encryption` stated `TLS 1.3` {about} (assertion-pass)"
    )
    assert gloss in render_catalog(
        {ground.assertion: ground}, RecordGraph.of_projected(model, catalog)
    )


def test_a_contradiction_reads_each_row_of_one_assertion():
    """The answer drives the value, whichever row of the ID comes last."""
    model, catalog = fixture(SHARED_ID)
    (login,) = (flow for flow in model.data_flows if flow.id == LOGIN)
    login.encryption_in_transit = control_from_text("none")

    for held in (catalog, _reversed(catalog)):
        (found,) = assertions.contradictions(held, model)
        assert found.values == ("tls 1.3",)


def test_a_projection_reads_each_row_of_one_assertion():
    """An inferred row adds the Assumption, though an answer of the same
    assertion ID comes after it (rule 8 of the projection). The basis of the
    Assumption names the ID once."""
    model, catalog = fixture(SHARED_ID)

    projected, _ = applied_projection(model, catalog)

    (assumed,) = (
        found
        for found in projected.assumptions
        if (found.element_id, found.attribute) == (WEB_APP, "trust_zone")
    )
    assert assumed.basis.count(assertion_id(ANSWERED_ZONE)) == 1


def _catalog(*entries: Assertion) -> AssertionCatalog:
    """A catalog of ``entries`` over the shared valid model."""
    return AssertionCatalog(
        subjects=_subjects(CREDENTIAL, PRINCIPAL), entries=list(entries)
    )


@pytest.mark.parametrize(
    ("entries", "superseded"),
    [
        pytest.param([STANDING], [SUPERSEDED], id="no answer"),
        pytest.param(
            [answer(LOGIN, "transport-encryption", "TLS 1.2", quote="transport")],
            [SUPERSEDED],
            id="an answer that agrees",
        ),
        pytest.param(
            [
                answer(
                    LOGIN,
                    "transport-encryption",
                    "TLS 1.3",
                    scope=[Qualifier(kind="environment", value="production")],
                )
            ],
            [SUPERSEDED],
            id="an answer at another scope",
        ),
        pytest.param(
            [answer(LOGIN, "transport-encryption", "TLS 1.2", quote="transport")],
            [OVERRULING],
            id="an answer row beside an answer that disagrees",
        ),
        pytest.param(
            [OVERRULING, SUPERSEDED],
            [SUPERSEDED],
            id="a row of the same assertion ID in the entries",
        ),
    ],
)
def test_the_gate_refuses_a_superseded_row_that_no_answer_supersedes(
    entries, superseded
):
    """An answer supersedes a row of a Source at its place that disagrees with
    it. The gate refuses each other superseded row."""
    sources = {NOTES: NOTES_TEXT, ANSWERS_LABEL: ANSWERS_TEXT}
    catalog = _catalog(*entries).model_copy(update={"superseded": superseded})

    codes = {
        issue.code
        for issue, _ in catalog_issues(
            catalog, model=valid_model(), sources=sources, sections=()
        )
    }

    assert "superseded-without-answer" in codes


@pytest.mark.parametrize("graph", graphs("a scoped fact"))
def test_a_data_flow_gives_its_ends_and_an_element_its_data_flows(graph):
    """Each lookup reads the Data Flows of the model, in model order."""
    flows = [flow for flow in valid_model().data_flows]
    at_web_app = tuple(
        flow.id for flow in flows if WEB_APP in (flow.source, flow.destination)
    )

    assert graph.flow_ends(LOGIN) == next(
        (flow.source, flow.destination) for flow in flows if flow.id == LOGIN
    )
    assert graph.flow_ends(WEB_APP) is None
    assert graph.flows_at(WEB_APP) == at_web_app and len(at_web_app) > 1
    assert graph.flows_at("process:nowhere") == ()


def _probes(model):
    """Grounds that each ground check can refuse: each attribute of each
    element as an unknown and as an absence, an element that the model does
    not hold, an attribute that the element does not have, each flow as a
    crossing, each element name in lower case as an absence, and an assertion
    that no row has."""
    from katra.claims import Ground
    from katra.system_model import attribute_names

    grounds = [Ground(kind="assertion", assertion="assertion:none")]
    grounds.append(
        Ground(
            kind="unknown-attribute",
            element_id="process:nowhere",
            attribute="technology",
        )
    )
    for element in model.elements():
        grounds.append(Ground(kind="absent-element", term=element.name.lower()))
        grounds.append(
            Ground(kind="unknown-attribute", element_id=element.id, attribute="name")
        )
        for attribute in attribute_names(element):
            for kind in ("unknown-attribute", "absent-attribute"):
                grounds.append(
                    Ground(kind=kind, element_id=element.id, attribute=attribute)
                )
    grounds += [
        Ground(kind="derived-fact", flow_id=flow.id) for flow in model.data_flows
    ]
    return grounds


@pytest.mark.parametrize("name", sorted(corpus_inputs()))
def test_the_ground_check_passes_each_catalog_ground_and_refuses_a_probe(name):
    """Each ground of the Evidence Catalog of the typed graph passes the
    ground check, and the check refuses each other probe ground."""
    from katra.evidence import graph_ground_issues
    from tests.factories import sample_draft

    model, catalog = _projected(name)
    graph = RecordGraph.of_projected(model, catalog)
    offered = [*graph.evidence().values()]
    refused = [ground for ground in _probes(model) if ground not in offered]
    claims = [
        sample_draft(f"S-{index:02d}", grounds=[ground])
        for index, ground in enumerate([*offered, *refused], start=1)
    ]

    issues = graph_ground_issues(claims, graph)

    assert refused
    assert len(issues) == len(refused)
    for issue, claim in zip(issues, claims[len(offered) :], strict=True):
        assert issue.startswith(f"claim {claim.id!r} ")


@pytest.mark.parametrize("name", sorted(corpus_inputs()))
def test_the_questions_read_the_elements_of_the_extracted_model(name):
    """The typed graph gives the element IDs and names of the extracted model,
    in model order, so each link question offers each component of the model."""
    model, held = corpus_inputs()[name]
    graph = RecordGraph.of_extracted(model, held)
    zoned = tuple(element.id for element in model.zoned_elements())

    assert tuple(node.id for node in graph_endpoint_nodes(graph)) == zoned
    assert graph_element_names(graph) == {
        element.id: element.name for element in model.elements()
    }
    assert all(question.options == zoned for question in link_questions(graph))


def _capability_answer(capability: str, value: str) -> FactAnswer:
    return FactAnswer(key=UnknownRef(capability=capability).key, value=value)


def _possible_answers(graph: SystemGraph) -> list[FactAnswer]:
    """A "yes" to a capability that no statement names, and a "no" to the
    first capability that a statement names."""
    stated = list(graph.capability_facts())
    unstated = next(key for key in CAPABILITIES if key not in stated)
    return [_capability_answer(unstated, "yes")] + [
        _capability_answer(key, "no") for key in stated[:1]
    ]


def _not_capabilities(found: dict[object, object]) -> dict[object, object]:
    return {
        key: value
        for key, value in found.items()
        if key not in ("capability states", "capability facts")
    }


def _two_statements() -> SystemModel:
    model = valid_model()
    model.capabilities = [
        _stated("oauth", "present"),
        _stated("tls-use", "present"),
        _stated("tls-use", "absent"),
    ]
    return model


class TestASupposedStatement:
    @pytest.mark.parametrize("name", sorted(corpus_inputs()))
    def test_the_two_implementations_agree_on_each_corpus_case(self, name):
        model, catalog = corpus_inputs()[name]
        record = record_graph(model, catalog)
        memory = MemoryGraph(memory_record(model, catalog))

        for answer in _possible_answers(record):
            assert answers(record.supposed(answer), model, catalog) == answers(
                memory.supposed(answer), model, catalog
            )

    @pytest.mark.parametrize("name", sorted(corpus_inputs()))
    def test_only_the_capabilities_change_and_the_graph_stays(self, name):
        """Each member other than the two capability members gives what the
        graph gives, and the graph that the supposed graph comes from does not
        change."""
        model, catalog = corpus_inputs()[name]
        for graph in (
            record_graph(model, catalog),
            MemoryGraph(memory_record(model, catalog)),
        ):
            before = answers(graph, model, catalog)
            for answer in _possible_answers(graph):
                supposed = answers(graph.supposed(answer), model, catalog)
                assert _not_capabilities(supposed) == _not_capabilities(before)
            assert answers(graph, model, catalog) == before

    @pytest.mark.parametrize("value", ["yes", "no"])
    def test_the_answer_replaces_each_statement_of_its_capability(self, value):
        model = _two_statements()
        answer = _capability_answer("tls-use", value)
        state = "present" if value == "yes" else "absent"
        quote = f"{ANSWERS_LABEL}: {fact_line(answer)}"

        for graph in (
            record_graph(model, None),
            MemoryGraph(memory_record(model, None)),
        ):
            assert graph.supposed(answer).capability_facts() == {
                "oauth": CapabilityFact(
                    "oauth", "present", ("description: stated by a test",)
                ),
                "tls-use": CapabilityFact("tls-use", state, (quote,)),
            }
            assert graph.capability_states() == {
                "oauth": "present",
                "tls-use": "unknown",
            }

    @pytest.mark.parametrize(
        "answer",
        [
            _capability_answer("oauth", "yes"),
            _capability_answer("tls-use", "no"),
            _capability_answer("tls-use", "unknown"),
        ],
    )
    def test_the_facts_of_the_supposed_graph_follow_from_the_facts(self, answer):
        """Two graphs with equal capability facts and other statements give
        equal facts after one answer."""
        first, second = valid_model(), valid_model()
        first.capabilities = [
            _stated("oauth", "present"),
            _stated("oauth", "absent"),
            _stated("tls-use", "present"),
        ]
        second.capabilities = [
            _stated("tls-use", "present"),
            _stated("oauth", "absent"),
            _stated("oauth", "present"),
            _stated("oauth", "absent"),
        ]
        pairs = [
            (record_graph(first, None), record_graph(second, None)),
            (
                MemoryGraph(memory_record(first, None)),
                MemoryGraph(memory_record(second, None)),
            ),
        ]
        for one, other in pairs:
            assert dict(one.capability_facts()) == dict(other.capability_facts())
            assert dict(one.supposed(answer).capability_facts()) == dict(
                other.supposed(answer).capability_facts()
            )

    def test_an_answer_that_is_not_a_known_capability_answer_holds_the_statements(
        self,
    ):
        model = _two_statements()
        unknown = _capability_answer("tls-use", "unknown")

        for graph in (
            record_graph(model, None),
            MemoryGraph(memory_record(model, None)),
        ):
            assert graph.supposed(unknown).capability_facts() == (
                graph.capability_facts()
            )


@pytest.mark.parametrize("name", sorted(corpus_inputs()))
def test_the_effects_of_the_answers_agree_on_the_two_implementations(name, monkeypatch):
    """``capability_effects`` gives one table on the adapter and on the second
    implementation, for each capability question of each corpus case."""
    model, catalog = corpus_inputs()[name]
    frameworks = {"asvs": {"level": 3}}
    questions = [
        question
        for question in early_questions(
            RecordGraph.of_extracted(model, catalog), frameworks
        )
        if question.kind == "capability"
    ]

    def effects(graph: SystemGraph) -> dict[object, object]:
        monkeypatch.setattr(answer_effects, "_effects", OrderedDict())
        found = answer_effects.capability_effects(graph, frameworks, questions, ())
        return {key: effect.to_json() for key, effect in found.items()}

    record = effects(record_graph(model, catalog))
    assert record == effects(MemoryGraph(memory_record(model, catalog)))
    assert len(record) == len(questions)


#: The options of each Framework Package for a read of its open capabilities.
PACKAGE_OPTIONS: dict[str, dict[str, object]] = {"asvs": {"level": 3}, "stride": {}}


class _OnlyCapabilityFacts:
    """A graph that gives its capability facts, and fails on each other member."""

    def __init__(self, graph: SystemGraph) -> None:
        self._graph = graph

    def capability_facts(self) -> object:
        return self._graph.capability_facts()

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"open_capabilities read the member {name}")


def test_each_package_options_entry_names_a_package():
    assert PACKAGE_OPTIONS.keys() == PACKAGES.keys()


@pytest.mark.parametrize("name", sorted(corpus_inputs()))
def test_each_package_reads_only_the_capability_facts(name):
    """``open_capabilities`` of each Framework Package reads only the
    capability facts of the graph, so ``capability_effects`` keeps its table
    by them."""
    model, catalog = corpus_inputs()[name]
    graph = record_graph(model, catalog)

    for package, options in PACKAGE_OPTIONS.items():
        only = cast(SystemGraph, _OnlyCapabilityFacts(graph))
        assert PACKAGES[package].record.open_capabilities(only, options) == (
            PACKAGES[package].record.open_capabilities(graph, options)
        )
