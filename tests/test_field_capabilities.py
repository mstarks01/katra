"""Capabilities a closed field of the model proves are written as present (ADR 0085)."""

from __future__ import annotations

import pytest

from katra import graph, graph_state
from katra.assertions import Assertion, AssertionCatalog, Subject
from katra.capabilities import CAPABILITIES
from katra.evidence import prepared_view
from katra.field_capabilities import (
    FIELD_CAPABILITIES,
    with_field_capabilities,
)
from katra.frameworks import readers_of_capabilities
from katra.sources import ANSWERS_LABEL
from katra.system_model import (
    UNKNOWN,
    Assumption,
    CapabilityStatement,
    DataFlow,
    ExternalEntity,
    control_from_text,
    emitted_model,
)
from katra.validation import validate
from tests.factories import valid_model
from tests.test_graph import FRAMEWORKS, KEYS, FakeContext

LOGIN = "flow:entity:customer>process:web-app>login"
STORE = "flow:process:web-app>store:orders-db>store-order"


def _model(**protocols):
    """The shared model, with no asset tags, no exposure and no person among
    its callers, and each named flow's protocol set."""
    model = valid_model()
    for element in model.elements():
        element.assets = []
    model.get("process:web-app").exposure = "internal"
    model.get("entity:customer").kind = "external-system"
    for flow_id, protocol in protocols.items():
        model.get(flow_id).protocol = protocol
    return model


def _written(model):
    return {
        statement.capability: statement
        for statement in with_field_capabilities(model).capabilities
    }


def test_the_example_rows_write_present_with_their_basis_and_a_quote_the_gate_accepts():
    model = valid_model()
    written = with_field_capabilities(model)
    statements = {s.capability: s for s in written.capabilities}
    assert set(statements) == {
        "browser-frontend",
        "tls-use",
        "cryptographic-operations",
        "cryptographic-keys",
        "sensitive-data",
        "external-facing-http-services",
    }
    assert {s.state for s in statements.values()} == {"present"}
    login = model.get(LOGIN)
    assert statements["tls-use"].source_excerpt == login.citations[0].excerpt
    assert statements["tls-use"].basis.startswith(f"{login.name}: ")
    assert statements["tls-use"].origin == "field"
    assert validate(written) == []
    (evidence,) = written.capability_facts()["tls-use"].evidence
    assert evidence.endswith(f"({statements['tls-use'].basis})")


@pytest.mark.parametrize(
    ("protocols", "expected"),
    [
        (
            {STORE: "TLS"},
            {"tls-client", "internal-tls-connections", "internal-services"},
        ),
        ({STORE: "HTTP"}, {"internal-http-connections", "internal-services"}),
        ({STORE: "gRPC"}, {"http2-messages"}),
        ({LOGIN: "gRPC"}, {"http2-messages", "http2-request-reception"}),
        ({LOGIN: "WSS"}, {"websocket"}),
        ({LOGIN: "SOAP over HTTP"}, {"xml-parsing"}),
    ],
)
def test_a_stated_protocol_proves_the_rows_its_family_and_its_ends_prove(
    protocols, expected
):
    written = set(_written(_model(**{LOGIN: "SFTP", STORE: "SFTP"} | protocols)))
    tls = {"tls-use", "cryptographic-operations", "cryptographic-keys"}
    assert written - tls == expected


def test_sensitive_tags_on_an_http_flow_prove_sensitive_requests():
    model = _model(**{LOGIN: "HTTP"})
    model.get(LOGIN).assets = ["credentials"]
    assert "sensitive-http-requests" in _written(model)
    model.get(LOGIN).protocol = "SFTP"
    assert "sensitive-http-requests" not in _written(model)


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        (["pii"], {"sensitive-data"}),
        (["secrets"], {"sensitive-data", "secret-assets"}),
        (["business-critical-data"], set()),
    ],
)
def test_a_tag_on_a_process_or_a_store_proves_what_it_names(tags, expected):
    model = _model(**{LOGIN: "SFTP", STORE: "SFTP"})
    model.get("store:orders-db").assets = tags
    assert (
        set(_written(model))
        - {
            "tls-use",
            "cryptographic-operations",
            "cryptographic-keys",
            "tls-client",
            "internal-tls-connections",
            "internal-services",
        }
        == expected
    )


def test_a_tag_on_an_external_entity_proves_nothing():
    model = _model(**{LOGIN: "plain text", STORE: "plain text"})
    model.get("entity:customer").assets = ["pii"]
    assert _written(model) == {}


def test_a_flow_to_an_external_system_proves_a_separate_service_connection():
    model = _model()
    model.external_entities.append(
        ExternalEntity(
            id="entity:stripe",
            name="Stripe",
            kind="external-system",
            trust_zone="boundary:internet",
            citations=list(model.get(LOGIN).citations),
        )
    )
    model.data_flows.append(
        model.get(LOGIN).model_copy(
            update={
                "id": "flow:process:web-app>entity:stripe>pay",
                "name": "pay",
                "source": "process:web-app",
                "destination": "entity:stripe",
                "protocol": UNKNOWN,
            }
        )
    )
    assert "separate-service-connections" in _written(model)


def test_an_internet_facing_web_process_proves_an_external_http_service():
    model = _model()
    process = model.get("process:web-app")
    process.exposure = "internet-facing"
    assert "external-facing-http-services" in _written(model)
    process.interface_kind = "non-web"
    assert "external-facing-http-services" not in _written(model)


def test_a_stated_encryption_at_rest_proves_encryption_and_an_assumed_one_does_not():
    model = _model()
    model.get("store:orders-db").encryption_at_rest = control_from_text("AES-256 (KMS)")
    assert "encryption" in _written(model)
    model.assumptions.append(
        Assumption(
            assumption="the database is encrypted",
            element_id="store:orders-db",
            attribute="encryption_at_rest",
            basis="the model inferred it",
        )
    )
    assert "encryption" not in _written(model)


@pytest.mark.parametrize("protocol", ["HTTP and HTTPS", "HTTPS without TLS 1.3"])
def test_a_plain_sibling_or_a_negation_proves_no_tls(protocol):
    assert "tls-use" not in _written(_model(**{LOGIN: protocol}))


@pytest.mark.parametrize(
    "protocols",
    [
        {LOGIN: "HTTPS, not HTTP/2"},
        {LOGIN: "HTTP without WebSocket"},
        {LOGIN: "SFTP, no SOAP"},
        {STORE: "SFTP, not HTTP"},
        {LOGIN: "HTTPS; doesn't use WebSocket"},
        {LOGIN: "HTTPS; doesn\u2019t use WebSocket"},
        {LOGIN: "HTTP/1.1, never HTTP/2"},
        {LOGIN: "HTTP/1.1 rather than HTTP/2"},
        {LOGIN: "REST instead of gRPC"},
    ],
)
def test_a_negated_protocol_proves_no_row_of_its_family(protocols):
    model = _model(**{LOGIN: "SFTP", STORE: "SFTP"} | protocols)
    model.get(LOGIN).assets = ["credentials"]
    tls = {"tls-use", "cryptographic-operations", "cryptographic-keys"}
    assert set(_written(model)) - tls - {"sensitive-data", "secret-assets"} == set()


def test_an_assumed_protocol_proves_nothing():
    model = _model(**{LOGIN: "HTTPS"})
    model.assumptions.append(
        Assumption(
            assumption="the login is HTTPS",
            element_id=LOGIN,
            attribute="protocol",
            basis="the model inferred it",
        )
    )
    assert "tls-use" not in _written(model)


def test_a_capability_a_statement_names_is_left_as_it_is():
    model = _model(**{LOGIN: "HTTPS"})
    answer = CapabilityStatement(
        capability="tls-use",
        state="absent",
        source_excerpt="no",
        source_label=ANSWERS_LABEL,
        origin="answer",
    )
    model.capabilities.append(answer)
    assert _written(model)["tls-use"] == answer


def test_a_proof_with_no_quote_writes_nothing():
    model = _model(**{LOGIN: "HTTPS"})
    login: DataFlow = model.get(LOGIN)
    login.citations[0].excerpt = ""
    assert "tls-use" not in _written(model)


def test_every_row_names_a_capability_of_the_table_once():
    names = [row.capability for row in FIELD_CAPABILITIES]
    assert len(names) == len(set(names))
    assert set(names) <= set(CAPABILITIES)
    assert all(row.basis and not row.basis.endswith(".") for row in FIELD_CAPABILITIES)


def test_each_package_that_reads_capabilities_reads_each_row():
    """The rows run for each job, so a row that a selected package does not
    read could make a parent Capability present for that package."""
    readers = readers_of_capabilities()
    each = frozenset().union(*readers.values())
    unread = {
        row.capability: sorted(each - readers[row.capability])
        for row in FIELD_CAPABILITIES
        if readers[row.capability] != each
    }
    assert unread == {}, (
        "ADR 0182, rule 6: a package reads Capabilities and does not read these"
        " field rows. Build the filter of that rule, so that a job writes and"
        " resolves only the keys that its selected packages read"
    )


def test_the_gate_publishes_the_model_with_its_field_capabilities():
    """The statements are written after the gate, into the model the analysis
    reads, and never into what extraction emitted."""
    payload = emitted_model(valid_model().model_dump(mode="json"))
    ctx = FakeContext()
    event = graph.validate_extraction(ctx, KEYS, FRAMEWORKS, payload, source_texts={})
    assert event.actions.route == graph.ROUTE_VALID
    published = ctx.state[graph_state.STATE_VALID_MODEL]["capabilities"]
    assert "tls-use" in {statement["capability"] for statement in published}
    assert "capabilities" not in payload or payload["capabilities"] == []


def test_a_second_pass_writes_nothing_more():
    """A resumed or amended job passes the gate again."""
    once = with_field_capabilities(valid_model())
    assert with_field_capabilities(once) == once


def test_the_sensitive_rows_read_the_disclosure_tags_but_the_most_over_tagged():
    from katra.analysis import SENSITIVE_ASSET_TAGS
    from katra.field_capabilities import SECRET_TAGS, SENSITIVE_TAGS

    assert SENSITIVE_ASSET_TAGS - SENSITIVE_TAGS == {"business-critical-data"}
    assert SECRET_TAGS <= SENSITIVE_TAGS


WEB_APP = Subject(id="process:web-app", type="component", label="web app")


def _exposed(value):
    """The model a job's lanes read, where one row states the web app's exposure."""
    row = Assertion(
        subject=WEB_APP.id,
        predicate="internet-exposure",
        value=value,
        basis="inferred",
        origin="assertion-pass",
        explanation="the description says who can reach the web app",
    )
    return AssertionCatalog(subjects=[WEB_APP], entries=[row])


def test_a_projected_field_proves_the_capability_it_now_states():
    """The catalog projection runs after the gate, so a row the projection
    writes into a closed field proves what the field proves."""
    gated = with_field_capabilities(_model())
    model, applied, _ = prepared_view(gated, _exposed("internet-facing"))
    assert [projection.attribute for projection in applied] == ["exposure"]
    assert "external-facing-http-services" in {
        statement.capability for statement in model.capabilities
    }


def test_a_projected_field_takes_back_the_capability_it_no_longer_proves():
    gated = with_field_capabilities(valid_model())
    model, applied, _ = prepared_view(gated, _exposed("internal"))
    assert [projection.attribute for projection in applied] == ["exposure"]
    assert "external-facing-http-services" not in {
        statement.capability for statement in model.capabilities
    }
    assert validate(model) == []


def test_a_projection_leaves_a_statement_of_another_origin_as_it_is():
    gated = with_field_capabilities(_model())
    answer = CapabilityStatement(
        capability="external-facing-http-services",
        state="absent",
        source_excerpt="no",
        source_label=ANSWERS_LABEL,
        origin="answer",
    )
    gated.capabilities.append(answer)
    model, _, _ = prepared_view(gated, _exposed("internet-facing"))
    assert [
        statement
        for statement in model.capabilities
        if statement.capability == "external-facing-http-services"
    ] == [answer]


def test_a_second_projection_changes_nothing():
    """A report's model is projected already (``evidence.prepared_model``)."""
    once, _, _ = prepared_view(
        with_field_capabilities(_model()), _exposed("internet-facing")
    )
    twice, _, _ = prepared_view(once, _exposed("internet-facing"))
    assert twice == once


def test_a_person_reaching_a_web_process_proves_a_browser_frontend():
    """#2371: kind, interface and flow ends are closed fields."""
    model = _model()
    model.get("entity:customer").kind = "human"
    model.get("process:web-app").interface_kind = "web"

    assert "browser-frontend" in _written(model)


def test_a_machine_reaching_a_web_process_proves_none():
    model = _model()
    model.get("process:web-app").interface_kind = "web"

    assert "browser-frontend" not in _written(model)


def test_a_web_process_reaching_a_person_proves_none():
    """The person must start the flow: a response or a push proves nothing."""
    model = _model()
    model.get("entity:customer").kind = "human"
    model.get("process:web-app").interface_kind = "web"
    for flow in model.data_flows:
        if "entity:customer" in (flow.source, flow.destination):
            flow.source, flow.destination = flow.destination, flow.source

    assert "browser-frontend" not in _written(model)


def test_a_statement_quotes_the_first_quote_of_its_proving_element():
    """An element with several citations proves a row with its first quote:
    any one of them cites a Source that states the element (ADR 0174)."""
    model = _model(**{LOGIN: "HTTPS"})
    flow = model.get(LOGIN)
    first = flow.citations[0]
    flow.citations = [
        first.model_copy(update={"excerpt": ""}),
        first,
        first.model_copy(update={"excerpt": "the web app runs on Cloud Run"}),
    ]

    statement = _written(model)["tls-use"]

    assert (statement.source_excerpt, statement.source_label) == (
        first.excerpt,
        first.label,
    )
