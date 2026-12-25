"""The typed graph API (ADR 0179): the adapter over the records, held against the
second implementation of ``tests/graph_memory.py`` and against the readers of
the records."""

from __future__ import annotations

from functools import cache

import pytest

from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import load_corpus
from evals.reference_facts import facts_path, load_facts, reference_catalog
from katra import assertions
from katra.analysis import held_text
from katra.assertions import (
    REGISTRY,
    Assertion,
    AssertionCatalog,
    Qualifier,
    Subject,
    assertion_id,
    catalog_issues,
    graph_subject_type,
    support_span,
)
from katra.claims import Ground
from katra.evidence import (
    ground_gloss,
    ground_places,
    lead_topics,
    prepared_view,
    render_catalog,
)
from katra.execution import source_texts
from katra.graph_api import (
    RELATIONSHIPS,
    AttributeValue,
    End,
    RecordGraph,
    SystemGraph,
)
from katra.sources import ANSWERS_LABEL
from katra.system_model import Assumption, ModelIndex, SystemModel, control_from_text
from katra.validation import ValidationIssue, validate
from tests import graph_memory
from tests.factories import valid_model
from tests.graph_memory import MemoryGraph, memory_record

LOGIN = "flow:entity:customer>process:web-app>login"
WEB_APP = "process:web-app"
TOKEN = "credential:session-token"
CLERK = "principal:clerk"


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


def answer(subject: str, predicate: str, value: str, quote: str = "") -> Assertion:
    """A row of a submitter's answer, with its span of the answers Source."""
    return row(
        subject,
        predicate,
        value,
        origin="answer",
        support=[support_span(quote or value, ANSWERS_LABEL, ANSWERS_TEXT)],
    )


CREDENTIAL = Subject(id=TOKEN, type="credential", label="session token")
PRINCIPAL = Subject(id=CLERK, type="principal", label="clerk")
PLACED = row(
    WEB_APP, "network-membership", "boundary:internet", quote="runs on the internet"
)

#: The hand-made catalogs over the shared valid model, by the shape each holds.
FIXTURES: dict[str, list[Assertion]] = {
    "conflicting Sources on a Data Flow": [
        row(LOGIN, "transport-encryption", "TLS 1.2"),
        row(LOGIN, "transport-encryption", "TLS 1.3"),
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

#: The fixture whose model holds an issue of the gate on purpose.
INVALID_MODEL = "a gate issue before the projection"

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
    return model, AssertionCatalog(
        subjects=_subjects(CREDENTIAL, PRINCIPAL), entries=FIXTURES[name]
    )


def answers(graph: SystemGraph, model: SystemModel, catalog: AssertionCatalog | None):
    """What each member gives on each element attribute and each catalog place."""
    found: dict[object, object] = {
        "nodes": graph.nodes(),
        "relationships": graph.relationships(),
        "projections": graph.projections(),
        "crossings": graph.crossings(),
        "through paths": graph.through_paths(),
    }
    for element in model.elements():
        found[element.id, "assets"] = graph.assets(element.id)
        found[element.id, "reaches"] = graph.reachable_from(element.id)
        for name in type(element).model_fields:
            try:
                found[element.id, name] = graph.attribute(element.id, name)
            except TypeError:
                continue
    for entry in [] if catalog is None else catalog.entries:
        found[entry.subject, entry.predicate] = graph.facts(
            entry.subject, entry.predicate
        )
        found["observations", assertion_id(entry)] = graph.observations(
            assertion_id(entry)
        )
    found["observations", "assertion:none"] = graph.observations("assertion:none")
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


class TestTheGraphOfAProjectedModel:
    @pytest.mark.parametrize("name", sorted(corpus_inputs()))
    def test_the_two_implementations_agree(self, name):
        projected, catalog = _projected(name)

        assert answers(
            RecordGraph.of_projected(projected, catalog), projected, catalog
        ) == answers(MemoryGraph.of_projected(projected, catalog), projected, catalog)

    @pytest.mark.parametrize("name", sorted(corpus_inputs()))
    @pytest.mark.parametrize("graph_of", [RecordGraph, MemoryGraph])
    def test_the_extracted_value_is_the_value(self, name, graph_of):
        projected, catalog = _projected(name)
        found = answers(graph_of.of_projected(projected, catalog), projected, catalog)

        values = [held for held in found.values() if isinstance(held, AttributeValue)]
        assert values
        assert all(held.extracted == held.value for held in values)

    @pytest.mark.parametrize("name", sorted(corpus_inputs()))
    def test_each_projection_is_the_projection_of_the_job(self, name):
        """The element, the attribute, the value, the reason and the
        observations of each projection are those of the graph of the
        extracted model."""
        model, catalog = corpus_inputs()[name]
        projected, _ = _projected(name)

        def held(graph: SystemGraph) -> list[tuple[object, ...]]:
            return [
                (each.element_id, each.attribute, each.value, each.reason)
                + (each.observations,)
                for each in graph.projections()
            ]

        assert held(RecordGraph.of_projected(projected, catalog)) == held(
            record_graph(model, catalog)
        )


@pytest.mark.parametrize("graph", graphs("conflicting Sources on a Data Flow"))
def test_two_sources_that_disagree_are_each_disputed(graph):
    found = graph.facts(LOGIN, "transport-encryption")

    assert found.state == "conflicting"
    assert [entry.disputed for entry in found.observations] == [True, True]
    assert graph.attribute(LOGIN, "encryption_in_transit").projection.reason == (
        "several-values"
    )


@pytest.mark.parametrize("graph", graphs("an answer that adjudicates a conflict"))
def test_an_answer_settles_the_rows_that_agree_with_it(graph):
    found = graph.facts(LOGIN, "authentication-mechanism")

    assert [(entry.value, entry.settled) for entry in found.observations] == [
        ("OAuth bearer token", True),
        ("absent", False),
        ("mutual TLS", True),
    ]
    assert graph.attribute(LOGIN, "authentication").value == "mutual TLS"


@pytest.mark.parametrize("graph", graphs("two predicates on one attribute"))
def test_two_predicates_on_one_attribute_each_read_alone(graph):
    mechanism = graph.facts(LOGIN, "authentication-mechanism")
    credential = graph.facts(LOGIN, "credential-presented")

    assert [entry.value for entry in mechanism.settled] == ["OAuth bearer token"]
    assert [entry.value for entry in credential.settled] == [TOKEN]
    assert graph.attribute(LOGIN, "authentication").projection.reason == "compatible"


@pytest.mark.parametrize("graph", graphs("a cross conflict"))
def test_a_cross_conflict_disputes_both_predicates(graph):
    assert graph.facts(LOGIN, "authentication-mechanism").state == "conflicting"
    assert graph.facts(LOGIN, "credential-presented").state == "conflicting"
    assert graph.attribute(LOGIN, "authentication").projection.reason == (
        "cross-conflict"
    )


@pytest.mark.parametrize("graph", graphs("a scoped fact"))
def test_a_scoped_fact_keeps_its_scope_and_qualifies_the_attribute(graph):
    (found,) = graph.facts(LOGIN, "transport-encryption").observations
    attribute = graph.attribute(LOGIN, "encryption_in_transit")

    assert found.scope == (("environment", "production"),)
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
        entry.value for entry in graph.facts(LOGIN, "authentication-mechanism").settled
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
    (found,) = graph.facts(LOGIN, "transport-encryption").observations

    assert (found.value, found.reason, found.settled) == ("unknown", "hedged", False)
    assert graph.attribute(LOGIN, "encryption_in_transit").projection.status == (
        "applied"
    )


@pytest.mark.parametrize("graph", graphs("an unchecked row over a lead"))
def test_an_unchecked_row_does_not_close_a_lead(graph):
    """ADR 0041: an unchecked row writes a qualified ``unknown`` over an
    attribute that does not read ``stated``."""
    stored = graph.attribute("store:orders-db", "encryption_at_rest")

    assert stored.value == (
        "unknown; the sources state this and no reviewer has checked it: AES-256"
    )


def test_a_data_flow_is_a_relationship_and_the_subject_of_a_fact():
    graph = record_graph(*fixture("conflicting Sources on a Data Flow"))
    flow = graph.relationships()[0]

    assert (flow.id, flow.type, [end.role for end in flow.ends]) == (
        LOGIN,
        "data-flow",
        ["source", "destination"],
    )
    assert len(graph.facts(flow.id, "transport-encryption").observations) == 2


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


def test_the_gate_refuses_two_rows_with_one_assertion_id():
    model, catalog = fixture(SHARED_ID)
    sources = {NOTES: NOTES_TEXT, ANSWERS_LABEL: ANSWERS_TEXT}

    codes = {
        issue.code
        for issue in catalog_issues(catalog, model=model, sources=sources, sections=())
    }

    assert "duplicate-assertion" in codes


@pytest.mark.parametrize("graph", graphs(SHARED_ID))
def test_each_observation_of_one_assertion_comes_in_record_order(graph):
    assert [
        (found.origin, found.value)
        for found in graph.observations(assertion_id(WRITTEN))
    ] == [("answer", "tls 1.3"), ("assertion-pass", "TLS 1.3")]
    assert graph.observations("assertion:none") == ()


def _reversed(catalog: AssertionCatalog) -> AssertionCatalog:
    return catalog.model_copy(update={"entries": catalog.entries[::-1]})


def test_a_place_and_a_topic_read_each_row_of_one_assertion():
    """Each row of one assertion ID has the subject, the predicate and the
    value of the ID, so the places and the topic do not depend on the order."""
    _, catalog = fixture(SHARED_ID)
    ground = Ground(kind="unknown-assertion", assertion=assertion_id(WRITTEN))
    evidence = {ground.assertion: ground}

    for held in (catalog, _reversed(catalog)):
        assert ground_places(ground, held) == frozenset({LOGIN})
        assert lead_topics(evidence, held) == frozenset(
            {f"{LOGIN}.transport-encryption"}
        )


def test_a_cited_assertion_shows_each_observation_with_its_origin():
    """ADR 0180, section 1: a citation resolves to the assertion."""
    model, catalog = fixture(SHARED_ID)
    ground = Ground(kind="assertion", assertion=assertion_id(WRITTEN))
    about = f"on `{LOGIN}` — unchecked"

    gloss = ground_gloss(ground, catalog, ModelIndex.of(model))

    assert gloss == (
        f"`transport-encryption` stated `tls 1.3` {about} (answer);"
        f" `transport-encryption` stated `TLS 1.3` {about} (assertion-pass)"
    )
    assert gloss in render_catalog({ground.assertion: ground}, catalog, model)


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

    projected, _ = assertions.apply_projection(model, catalog)

    (assumed,) = (
        found
        for found in projected.assumptions
        if (found.element_id, found.attribute) == (WEB_APP, "trust_zone")
    )
    assert assumed.basis.count(assertion_id(ANSWERED_ZONE)) == 1
