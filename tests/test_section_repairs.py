"""The repair of a merged model keeps what code wrote (#2804, ADR 0174)."""

from __future__ import annotations

import pytest

from katra import graph
from katra.compact import FULL_FORMAT
from katra.merge import assemble
from katra.system_model import (
    CODE_RECORD_FIELDS,
    DroppedStub,
    emitted_model,
)
from katra.validation import (
    parse_and_validate,
    restore_code_records,
    restore_unimplicated,
)
from tests.test_graph import KEYS, FakeContext
from tests.test_merge import _process, _store, _unit

SOURCES = {"Doc": "the API serves orders", "Other": "the API again and the DB rows"}


def _merged() -> dict:
    """A merged model with the zone that code wrote, an element with two
    citations, and a dropped stub."""
    one = _unit("Doc", processes=[_process("API", "the API serves orders")])
    two = _unit(
        "Other",
        processes=[_process("API", "the API again")],
        data_stores=[_store("DB", "the DB rows")],
    )
    model = assemble([one, two], {}).model(None)
    model.dropped_stubs = [
        DroppedStub(name="Ledger", element_type="store", label="Doc", flows=[])
    ]
    return model.model_dump(mode="json")


def test_a_whole_scope_repair_keeps_the_zone_the_records_and_each_citation():
    """D1: a repair of the whole model sees no code-written zone, and code
    puts the zone, its records and the citations it did not read back."""
    merged = _merged()
    merged["capabilities"] = [
        {
            "capability": "not-a-capability",
            "state": "present",
            "source_excerpt": "the API serves orders",
            "source_label": "Doc",
            "origin": "field",
            "basis": "a probe",
        }
    ]
    ctx = FakeContext(**{graph.STATE_MERGED_MODEL: merged})

    first = graph.validate_extraction(
        ctx, KEYS, emitted_model(merged), SOURCES, FULL_FORMAT
    )

    assert first.actions.route == graph.ROUTE_INVALID
    assert ctx.state[graph.STATE_REPAIR_BASELINE]["scope"] == "whole"
    assert merged["covering_zone"] not in ctx.state[graph.STATE_PREVIOUS_MODEL]
    repaired = emitted_model(merged)
    repaired["trust_boundaries"] = []
    repaired["assumptions"] = []

    second = graph.validate_extraction(ctx, KEYS, repaired, SOURCES, FULL_FORMAT)

    assert second.actions.route == graph.ROUTE_VALID
    published = ctx.state[graph.STATE_VALID_MODEL]
    (zone,) = published["trust_boundaries"]
    assert zone == next(b for b in merged["trust_boundaries"])
    assert published["covering_zone"] == zone["id"]
    assert published["dropped_stubs"] == merged["dropped_stubs"]
    (api,) = published["processes"]
    assert len(api["citations"]) == 2


def test_an_elements_scope_repair_that_names_the_zone_gets_it_back_unchanged():
    previous = _merged()
    zone_id = previous["covering_zone"]
    repaired = {
        **previous,
        "trust_boundaries": [
            {**b, "kind": "network", "description": "rewritten"}
            for b in previous["trust_boundaries"]
        ],
    }

    overlaid, _ = restore_unimplicated(previous, repaired, [zone_id], {})
    restored = restore_code_records(previous, overlaid, {})

    assert restored["trust_boundaries"] == previous["trust_boundaries"]
    assert restored["covering_zone"] == zone_id


@pytest.mark.parametrize("key", sorted(CODE_RECORD_FIELDS))
def test_a_model_answer_that_holds_a_code_record_is_refused(key):
    """D2: each key that code writes is refused on a model's answer."""
    answer = emitted_model(_merged()) | {key: [] if key != "covering_zone" else "x"}

    model, issues = parse_and_validate(answer, normalize_ids=True, answer=True)

    assert model is None
    assert [issue.code for issue in issues] == ["schema"]
    assert key in issues[0].message
