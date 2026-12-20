"""The merge of the models of the parts of one job, and the join's decisions
(#2804, ADR 0174)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from katra.jobs import JobFailure, failure_of
from katra.merge import (
    MAX_ROSTER_ROWS,
    JoinAnswerError,
    JoinRosterLimit,
    StubError,
    Unit,
    assemble,
)
from katra.system_model import SystemModel, cited_model, normalize_element_ids
from webapp.page_words import failure_line


def _process(name: str, excerpt: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "id": f"process:{name.lower().replace(' ', '-')}",
        "name": name,
        "technology": "unknown",
        "trust_zone": "unknown",
        "exposure": "unknown",
        "interface_kind": "unknown",
        "source_excerpt": excerpt,
        "source_label": "Doc" if excerpt else "",
        **fields,
    }


def _store(name: str, excerpt: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "id": f"store:{name.lower().replace(' ', '-')}",
        "name": name,
        "technology": "unknown",
        "trust_zone": "unknown",
        "data_classification": "unknown",
        "encryption_at_rest": {"state": "unknown"},
        "source_excerpt": excerpt,
        "source_label": "Doc" if excerpt else "",
        **fields,
    }


def _flow(source: str, destination: str, name: str, excerpt: str) -> dict[str, Any]:
    return {
        "id": f"flow:{source}>{destination}>{name}",
        "name": name,
        "source": source,
        "destination": destination,
        "protocol": "unknown",
        "authentication": {"state": "unknown"},
        "data_description": "orders",
        "encryption_in_transit": {"state": "unknown"},
        "source_excerpt": excerpt,
        "source_label": "Doc",
    }


def _unit(label: str = "Doc", **groups: list[dict[str, Any]]) -> Unit:
    model = SystemModel.model_validate(cited_model(groups, answer=True))
    return Unit(normalize_element_ids(model, [label]), label)


def test_equal_values_stay_and_unknown_takes_the_other_value():
    first = _unit(processes=[_process("API", "the API", technology="Go")])
    second = _unit(processes=[_process("API", "the API again", exposure="internal")])

    assembly = assemble([first, second], {})
    (api,) = assembly.model(None).processes

    assert (api.technology, api.exposure) == ("Go", "internal")
    assert [c.excerpt for c in api.citations] == ["the API", "the API again"]


def test_two_values_give_unknown_and_keep_both_quotes():
    first = _unit(processes=[_process("API", "in Go", technology="Go")])
    second = _unit(processes=[_process("API", "in Rust", technology="Rust")])

    (api,) = assemble([first, second], {}).model(None).processes

    assert api.technology == "unknown"
    assert [c.excerpt for c in api.citations] == ["in Go", "in Rust"]


def test_one_speaker_who_corrects_their_own_statement_gives_the_later_value():
    said = {"source_speaker": "Priya"}
    first = _unit(
        processes=[_process("API", "it is internal", exposure="internal", **said)]
    )
    second = _unit(
        processes=[
            _process(
                "API", "no, it faces the internet", exposure="internet-facing", **said
            )
        ]
    )
    other = _unit(
        processes=[
            _process(
                "API",
                "it faces the internet",
                exposure="internet-facing",
                source_speaker="Dan",
            )
        ]
    )

    (corrected,) = assemble([first, second], {}).model(None).processes
    (disputed,) = assemble([first, other], {}).model(None).processes

    assert corrected.exposure == "internet-facing"
    assert disputed.exposure == "unknown"


def test_a_control_follows_its_state_and_a_lost_detail_goes_to_notes():
    first = _unit(
        data_stores=[
            _store(
                "Orders",
                "encrypted",
                encryption_at_rest={"state": "stated", "detail": "AES"},
            )
        ]
    )
    second = _unit(
        data_stores=[
            _store(
                "Orders",
                "not encrypted",
                encryption_at_rest={"state": "absent", "detail": "plain disk"},
            )
        ]
    )

    (store,) = assemble([first, second], {}).model(None).data_stores

    assert store.encryption_at_rest.state == "unknown"
    assert "AES" in store.notes and "plain disk" in store.notes


def test_tags_take_the_union_and_prose_keeps_its_labels():
    first = _unit(
        "One",
        processes=[_process("API", "a", assets=["pii"], description="Serves orders.")],
    )
    second = _unit(
        "Two",
        processes=[
            _process("API", "b", assets=["financial"], description="Takes cards.")
        ],
    )

    (api,) = assemble([first, second], {}).model(None).processes

    assert api.assets == ["pii", "financial"]
    assert api.description == "One: Serves orders.\nTwo: Takes cards."


def test_a_stub_takes_the_cited_element_of_its_slug():
    stub = _unit(
        processes=[_process("API", "the API")],
        data_stores=[_store("Orders DB")],
        data_flows=[
            _flow("process:api", "store:orders-db", "read", "the API reads it")
        ],
    )
    cited = _unit(
        external_entities=[], data_stores=[_store("Orders DB", "the orders DB")]
    )

    assembly = assemble([stub, cited], {})
    model = assembly.model(None)

    assert not assembly.stubs
    assert [s.citations[0].excerpt for s in model.data_stores] == ["the orders DB"]
    assert model.data_flows[0].destination == "store:orders-db"


def test_a_stub_that_holds_a_value_fails_its_batch():
    with pytest.raises(StubError, match="technology"):
        assemble([_unit(processes=[_process("API", technology="Go")])], {})


def test_the_join_matches_a_stub_and_drops_one_with_no_match():
    left = _unit(
        processes=[_process("Web", "the web app"), _process("Billing")],
        data_stores=[_store("Ledger")],
        data_flows=[
            _flow("process:web", "process:billing", "charge", "the web app charges"),
            _flow("process:web", "store:ledger", "write", "the web app writes"),
        ],
    )
    right = _unit(processes=[_process("Payments", "the payments service")])
    assembly = assemble([left, right], {})
    refs = assembly.refs()
    stubs = {f"s{n}": stub_id for n, stub_id in enumerate(assembly.stubs, 1)}
    by_id = {stub_id: ref for ref, stub_id in stubs.items()}

    model = assembly.model(
        {
            "stubs": [
                {"stub": by_id["process:billing"], "element": refs["process:payments"]},
                {"stub": by_id["store:ledger"], "element": "none"},
            ]
        }
    )

    assert [f.destination for f in model.data_flows] == ["process:payments"]
    (dropped,) = model.dropped_stubs
    assert (dropped.name, dropped.element_type, dropped.flows) == (
        "Ledger",
        "store",
        ["write"],
    )
    assert all(e.citations[0].excerpt for e in model.elements())


def test_the_join_answers_each_stub_once():
    left = _unit(
        processes=[_process("Web", "the web app"), _process("Billing")],
        data_flows=[_flow("process:web", "process:billing", "charge", "it charges")],
    )
    assembly = assemble([left, _unit(processes=[_process("Pay", "pay")])], {})

    with pytest.raises(JoinAnswerError, match="once"):
        assembly.model({"stubs": []})


def test_the_join_merges_one_thing_under_two_names():
    one = _unit("One", processes=[_process("Orders API", "the orders API")])
    two = _unit(
        "Two",
        processes=[
            _process("Order Service", "the order service"),
            _process("Mail", "mail"),
        ],
    )
    assembly = assemble([one, two], {})
    refs = assembly.refs()

    assert assembly.needs_join()
    model = assembly.model(
        {
            "same": [
                {
                    "elements": [
                        refs["process:orders-api"],
                        refs["process:order-service"],
                    ]
                }
            ]
        }
    )

    names = sorted(p.name for p in model.processes)
    assert names == ["Mail", "Orders API"]
    merged = next(p for p in model.processes if p.name == "Orders API")
    assert len(merged.citations) == 2
    assert "Order Service" in merged.notes


def test_a_group_of_two_types_is_refused():
    one = _unit(processes=[_process("A", "a")])
    two = _unit(data_stores=[_store("B", "b")])
    assembly = assemble([one, two], {})
    refs = assembly.refs()

    with pytest.raises(JoinAnswerError, match="two types"):
        assembly.model({"same": [{"elements": [refs["process:a"], refs["store:b"]]}]})


def test_the_join_chooses_a_type_and_code_writes_the_assumption():
    one = _unit("One", processes=[_process("Billing", "billing runs", technology="Go")])
    two = _unit("Two", data_stores=[_store("Billing", "billing holds rows")])
    assembly = assemble([one, two], {})
    (conflict,) = assembly.conflicts

    model = assembly.model({"conflicts": [{"conflict": "c1", "value": "b"}]})

    assert conflict.attribute == "element_type"
    assert not model.processes
    (store,) = model.data_stores
    assert [c.excerpt for c in store.citations] == [
        "billing runs",
        "billing holds rows",
    ]
    (assumption,) = model.assumptions
    assert (assumption.element_id, assumption.attribute) == (
        "store:billing",
        "element_type",
    )
    assert "One" in assumption.basis and "Two" in assumption.basis


def test_the_join_schema_states_each_ref_as_a_closed_set():
    one = _unit(processes=[_process("Billing", "a")])
    two = _unit(data_stores=[_store("Billing", "b")])
    schema = assemble([one, two], {}).join_schema()

    with pytest.raises(ValidationError):
        schema.model_validate({"conflicts": [{"conflict": "c9", "value": "a"}]})
    assert schema.model_validate({"conflicts": [{"conflict": "c1", "value": "a"}]})


def test_a_merge_needs_no_join_where_each_element_comes_from_one_part():
    one = _unit(processes=[_process("A", "a")])
    two = _unit(data_stores=[_store("B", "b")])

    assert not assemble([one, two], {}).needs_join()


@pytest.mark.parametrize("rows", [MAX_ROSTER_ROWS, MAX_ROSTER_ROWS + 1])
def test_the_roster_limit_admits_its_limit_and_refuses_one_more(rows):
    half = rows // 2
    one = _unit(processes=[_process(f"P{n}", f"p{n}") for n in range(half)])
    two = _unit(processes=[_process(f"Q{n}", f"q{n}") for n in range(rows - half)])

    if rows > MAX_ROSTER_ROWS:
        with pytest.raises(JoinRosterLimit):
            assemble([one, two], {})
    else:
        assert len(assemble([one, two], {}).roster) == rows


def test_a_roster_over_its_limit_fails_the_job_with_a_typed_failure():
    """The job stores the kind and no text of a model, and its page says what
    to change."""
    assert failure_of(RuntimeError("extract failed")) is None
    error = RuntimeError("the node failed")
    error.__cause__ = JoinRosterLimit(MAX_ROSTER_ROWS + 1)

    failure = failure_of(error)

    assert failure == JobFailure(kind="join_roster_limit")
    assert "Split the system" in failure_line(failure, "Katra", None)
