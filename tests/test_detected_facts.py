"""What the extraction read, listed for review at the pause (#2029 package 8)."""

from __future__ import annotations

from katra.detected_facts import detected_facts
from katra.graph_api import RecordGraph
from tests.factories import WEB_OWNER, valid_model
from tests.test_pause import waiting
from tests.test_webapp_questions import seeded_client, tiers  # noqa: F401


def _element(element_id: str) -> dict:
    listed = detected_facts(RecordGraph.of_projected(valid_model(), None))
    return next(p for p in listed if p["element"] == element_id)


def _facts(element_id: str) -> dict:
    return {f["attribute"]: f for f in _element(element_id)["facts"]}


def test_a_stated_fact_is_listed_and_an_open_one_is_not():
    store = _facts("store:orders-db")
    assert store["technology"]["value"] == "Cloud SQL Postgres"
    assert store["assets"]["value"] == "business-critical-data, pii"
    assert "encryption_at_rest" not in store, "an open fact is asked, not listed"
    assert _element("store:orders-db")["citations"] == [
        {"excerpt": "orders are stored in Postgres", "label": "System description"}
    ]


def test_an_inferred_value_carries_its_basis():
    process = _facts("process:web-app")
    assert (
        process["exposure"]["inferred"]
        == "customers reach it directly from the browser"
    )
    assert process["technology"]["inferred"] == ""


def test_a_flow_names_its_ends_and_a_zone_is_named():
    flow = valid_model().data_flows[0]
    facts = _facts(flow.id)
    names = {e.id: e.name for e in valid_model().elements()}
    assert facts["source"]["value"] == names[flow.source]
    assert facts["destination"]["value"] == names[flow.destination]
    zone = _facts("process:web-app")["trust_zone"]["value"]
    assert zone == names["boundary:internal-network"]


def test_only_a_waiting_job_sends_them(tiers):  # noqa: F811
    client, store = seeded_client(tiers)
    job = waiting(store, owner=WEB_OWNER)
    read = client.get(f"/workspace/runs/{job}").json()["questions"]
    assert [p["element"] for p in read["detected_facts"]] == [
        e.id for e in valid_model().elements()
    ]
