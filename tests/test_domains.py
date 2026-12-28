"""Domain pack selection: which reference material a System Model earns."""

import pytest

from evals.harness.paths import REPO_ROOT
from katra.domains import (
    DETECTORS,
    pack_evidence,
    select_domain_packs,
)
from katra.graph_api import RecordGraph
from katra.system_model import (
    DataFlow,
    DataStore,
    ElementControl,
    Process,
    SystemModel,
    TrustBoundary,
    make_flow_id,
)


def model_with(*, processes=(), stores=(), flows=(), boundaries=()):
    return SystemModel(
        processes=list(processes),
        data_stores=list(stores),
        data_flows=list(flows),
        trust_boundaries=list(boundaries)
        or [TrustBoundary(id="boundary:z", name="Z", kind="network")],
    )


def process(name, technology="python", zone="boundary:z"):
    return Process(
        id=f"process:{name}",
        name=name,
        technology=technology,
        trust_zone=zone,
        exposure="internal",
        interface_kind="non-web",
    )


def store(name, technology):
    return DataStore(
        id=f"store:{name}",
        name=name,
        technology=technology,
        trust_zone="boundary:z",
        data_classification="internal",
        encryption_at_rest=ElementControl(state="unknown"),
    )


def flow(label, **overrides):
    fields = {
        "protocol": "HTTPS",
        "authentication": {"state": "stated", "detail": "workload identity"},
        "data_description": "records",
        "encryption_in_transit": {"state": "stated", "detail": "TLS 1.3"},
        "operations": "unknown",
    }
    fields.update(overrides)
    return DataFlow(
        id=make_flow_id("process:a", "process:b", label),
        name=label,
        source="process:a",
        destination="process:b",
        **fields,
    )


class TestDetection:
    def test_http_terms_select_the_api_pack(self):
        model = model_with(processes=[process("a"), process("b")], flows=[flow("call")])
        assert "http-api" in select_domain_packs(RecordGraph.of_projected(model, None))

    def test_database_technology_selects_the_database_pack(self):
        model = model_with(stores=[store("orders", "Cloud SQL Postgres")])
        assert select_domain_packs(RecordGraph.of_projected(model, None)) == (
            "databases",
        )

    def test_oauth_in_authentication_selects_the_identity_pack(self):
        model = model_with(
            processes=[process("a"), process("b")],
            flows=[
                flow(
                    "login",
                    authentication=ElementControl(
                        state="stated", detail="OIDC via the broker"
                    ),
                    protocol="tcp",
                )
            ],
        )
        assert "oauth-oidc" in select_domain_packs(
            RecordGraph.of_projected(model, None)
        )

    def test_a_tenant_boundary_selects_multi_tenancy_without_the_word(self):
        """The model states multi-tenancy in its own vocabulary; prose is optional."""
        model = model_with(
            boundaries=[TrustBoundary(id="boundary:t", name="Cust A", kind="tenant")]
        )
        assert select_domain_packs(RecordGraph.of_projected(model, None)) == (
            "multi-tenant-saas",
        )

    def test_terms_match_on_word_boundaries(self):
        """``sso`` must not fire on ``lasso``, or selection is noise."""
        model = model_with(processes=[process("lasso", technology="lasso runtime")])
        assert "oauth-oidc" not in select_domain_packs(
            RecordGraph.of_projected(model, None)
        )

    def test_an_unremarkable_model_earns_nothing(self):
        model = model_with(processes=[process("batch", technology="a shell script")])
        assert select_domain_packs(RecordGraph.of_projected(model, None)) == ()


class TestSelection:
    def test_each_pack_with_evidence_is_selected(self):
        """No count cuts the selection: a model that earns each pack gets each
        one, the pack with the most matching elements first."""
        model = model_with(
            processes=[process("api", technology="FastAPI over HTTPS")],
            stores=[store("orders", "Postgres")],
            flows=[
                flow(
                    "login",
                    authentication=ElementControl(
                        state="stated", detail="OAuth bearer token"
                    ),
                )
            ],
            boundaries=[TrustBoundary(id="boundary:t", name="T", kind="tenant")],
        )
        graph = RecordGraph.of_projected(model, None)
        assert pack_evidence(graph) == {
            "http-api": 2,
            "oauth-oidc": 1,
            "multi-tenant-saas": 1,
            "databases": 1,
        }
        assert select_domain_packs(graph) == tuple(DETECTORS)

    def test_the_best_evidenced_pack_is_first(self):
        model = model_with(
            stores=[store(f"s{n}", "Postgres") for n in range(3)],
            processes=[process("api", technology="FastAPI")],
        )
        assert (
            select_domain_packs(RecordGraph.of_projected(model, None))[0] == "databases"
        )

    def test_ties_break_on_declaration_order(self):
        model = model_with(
            processes=[process("api", technology="FastAPI")],
            stores=[store("cache", "Redis")],
        )
        order = list(DETECTORS)
        selected = select_domain_packs(RecordGraph.of_projected(model, None))
        assert [order.index(pack) for pack in selected] == sorted(
            order.index(pack) for pack in selected
        )

    def test_selection_is_stable_across_calls(self):
        model = model_with(
            processes=[process("api", technology="FastAPI over HTTPS")],
            stores=[store("orders", "Postgres")],
        )
        assert select_domain_packs(
            RecordGraph.of_projected(model, None)
        ) == select_domain_packs(RecordGraph.of_projected(model, None))


@pytest.mark.parametrize("pack", sorted(DETECTORS))
def test_every_detector_names_a_pack_that_exists(pack):

    # The shared root: a pack describes a technology rather than a framework,
    # so every carried framework's lanes may earn it (ADR 0011).
    domains = REPO_ROOT / "domains"
    assert (domains / f"{pack}.md").is_file()
