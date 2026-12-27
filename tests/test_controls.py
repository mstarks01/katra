"""The Control document (ADRs 0123, 0124 and 0127)."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from pydantic import ValidationError

from katra.analysis import CONTROL_ATTRIBUTES
from katra.capabilities import CAPABILITIES
from katra.controls import (
    ALIASES_FULL,
    ATTRIBUTE_STATEMENTS,
    MAX_CONTROL_ALIASES,
    MAX_CONTROL_FACTS,
    MAX_CONTROL_ROWS,
    PROTECTIVE_ATTRIBUTES,
    ROWS_FULL,
    Control,
    ControlDocument,
    ScopeType,
)
from katra.fact_answers import STORED
from katra.frameworks import PACKAGES
from katra.job_controls import CopiedControl
from katra.system_model import (
    CONTROL_VALUE_MAX_CHARS,
    ENDPOINT_PREFIXES,
    ElementPrefix,
    type_attribute_names,
)

CONTROL_ID = "control-" + "c" * 32


def fact(attribute: str = "encryption_at_rest", value: str = "AES-256") -> dict:
    return {"key": ["", attribute, "", "", "", ""], "value": value}


def row(unit: str = "V11.2", framework: str = "asvs", version: str = "5.0.0") -> dict:
    return {"framework": framework, "unit": unit, "version": version}


def document(**changed: Any) -> dict:
    return {
        "id": CONTROL_ID,
        "name": "Orders DB encrypted at rest",
        "scope": {"type": "store", "name": "Orders DB", "aliases": ["orders database"]},
        "facts": [fact()],
        "rows": [row()],
        **changed,
    }


def copied_control() -> CopiedControl:
    """The job's copy of :func:`document`."""
    held = ControlDocument.model_validate(document())
    return CopiedControl.of(Control.create(owner_id="alice", document=held))


def refusal(**changed: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        ControlDocument.model_validate(document(**changed))
    return str(refused.value)


class TestTheDocument:
    def test_a_document_round_trips_through_its_json(self):
        held = ControlDocument.model_validate(document())
        assert ControlDocument.model_validate_json(held.model_dump_json()) == held

    def test_an_application_scope_needs_no_name(self):
        scope = {"type": "application", "name": "", "aliases": []}
        held = ControlDocument.model_validate(document(scope=scope, facts=[]))
        assert held.scope.model_dump() == scope

    @pytest.mark.parametrize("name", ["", "   "])
    def test_a_blank_name_is_refused(self, name):
        assert "Give the Control a name." in refusal(name=name)

    def test_a_flow_scope_is_refused(self):
        scope = {"type": "flow", "name": "Orders", "aliases": []}
        assert "scope.type" in refusal(scope=scope)

    @pytest.mark.parametrize("name", ["", "  "])
    def test_a_named_scope_with_no_name_is_refused(self, name):
        scope = {"type": "boundary", "name": name, "aliases": []}
        assert (
            "Name what the Control protects, or choose the whole application."
            in refusal(scope=scope)
        )

    def test_an_application_scope_with_a_name_is_refused(self):
        scope = {"type": "application", "name": "Shop", "aliases": []}
        assert "The whole application takes no name and no alias." in refusal(
            scope=scope
        )

    def test_a_scope_name_with_no_letter_or_digit_is_refused(self):
        scope = {"type": "process", "name": "!!!", "aliases": []}
        assert "“!!!” has no letter or digit" in refusal(scope=scope)

    def test_neither_a_fact_nor_a_row_is_refused(self):
        assert (
            "Add at least one fact or one row. A Control with neither changes"
            " nothing." in refusal(facts=[], rows=[])
        )

    def test_a_fact_or_a_row_alone_is_enough(self):
        ControlDocument.model_validate(document(rows=[]))
        ControlDocument.model_validate(document(facts=[]))

    def test_a_fact_twice_is_refused(self):
        twice = [fact(), fact(value="AES-128")]
        assert (
            "The fact “encryption_at_rest” appears twice. One Control writes one"
            " value for one fact." in refusal(facts=twice)
        )

    def test_a_fact_with_an_element_id_is_refused(self):
        placed = {"key": ["store:orders-db", "encryption_at_rest", "", "", "", ""]}
        assert "names no element" in refusal(facts=[{**placed, "value": "AES"}])

    def test_a_row_twice_is_refused(self):
        assert "The row V11.2 appears twice." in refusal(rows=[row(), row()])

    @pytest.mark.parametrize(
        ("framework", "unit", "reason"),
        [
            ("nist", "AC-2", "is not one this build carries"),
            ("asvs", "V99.1", "is not a unit of framework 'asvs'"),
            ("stride", "V11.2", "is not a unit of framework 'stride'"),
        ],
    )
    def test_a_row_outside_the_packages_set_is_refused(self, framework, unit, reason):
        assert reason in refusal(rows=[row(unit, framework)])

    def test_a_stored_row_reads_back_whatever_the_package_now_holds(self):
        """A later catalog can drop a unit, and the owner's record still reads."""
        held = ControlDocument.model_validate(
            document(rows=[row("V99.1")]), context=STORED
        )
        assert held.rows[0].unit == "V99.1"

    @pytest.mark.parametrize(
        "aliases",
        [["edge", "edge"], ["Orders DB"], ["orders-db"], ["edge", "Edge!"]],
    )
    def test_a_repeated_alias_is_refused(self, aliases):
        scope = {"type": "store", "name": "Orders DB", "aliases": aliases}
        assert "appears twice in what the Control protects" in refusal(scope=scope)

    def test_the_rows_take_a_fixed_bound(self):
        rows = [row(unit.id) for unit in PACKAGES["asvs"].units][: MAX_CONTROL_ROWS + 1]
        assert ControlDocument.model_validate(document(rows=rows[:-1]))
        assert ROWS_FULL in refusal(rows=rows)

    def test_a_fact_with_a_detail_is_refused(self):
        assert "takes no detail" in refusal(facts=[fact() | {"detail": "but not logs"}])

    def test_the_protective_attributes_are_the_control_attributes_of_a_scope(self):
        # Each control attribute that a scope's element holds is protective,
        # but data_classification, which describes the data.
        held = {
            attribute
            for element_type in ENDPOINT_PREFIXES
            for attribute in type_attribute_names(element_type)
        }
        assert set(PROTECTIVE_ATTRIBUTES) == (set(CONTROL_ATTRIBUTES) & held) - {
            "data_classification"
        }

    def test_the_facts_take_a_fixed_bound_before_their_kinds(self):
        # A part takes fewer legal facts than the bound, so the bound refuses a
        # long list before the kind rule reads a fact of it.
        facts = [
            {"key": ["", "", "", "", "", capability], "value": "yes"}
            for capability in list(CAPABILITIES)[: MAX_CONTROL_FACTS + 1]
        ]
        assert "facts\n  List should have at most" in refusal(facts=facts)

    @pytest.mark.parametrize(
        ("scope_type", "key", "message"),
        [
            ("application", "", "The whole application takes no fact."),
            ("store", "", "A Control states a protection:"),
            ("store", "technology", "A Control states a protection:"),
            ("store", "data_classification", "A Control states a protection:"),
        ],
    )
    def test_a_fact_that_describes_the_system_is_refused(
        self, scope_type, key, message
    ):
        # A Capability or a descriptive attribute says what the application
        # does, not what protects it.
        name = "" if scope_type == "application" else "Orders DB"
        scope = {"type": scope_type, "name": name, "aliases": []}
        held = ["", key, "", "", "", "" if key else "websocket"]
        assert message in refusal(scope=scope, facts=[{"key": held, "value": "yes"}])

    @pytest.mark.parametrize(
        ("attribute", "question", "answer"),
        [
            ("exposure", "", {"value": "internet-facing"}),
            ("encryption_at_rest", "", {"value": "unknown"}),
            ("encryption_at_rest", "", {"value": "none"}),
            ("encryption_at_rest", "", {"value": "not encrypted"}),
            ("encryption_at_rest", "", {"value": "TBD"}),
            ("", "physical-access", {"value": "yes"}),
            ("", "destination", {"value": "no"}),
            ("", "stored-copy-access", {"facets": {"encrypted": "no"}}),
            ("", "reachability", {"facets": {"internet": "yes"}}),
            ("", "update-process", {"facets": {"scheduled": "unknown"}}),
            ("", "update-process", {"facets": {"tested": "not applicable"}}),
        ],
    )
    def test_an_answer_that_states_no_protection_is_refused(
        self, attribute, question, answer
    ):
        # A Control states what protects the part. A harmful or an empty
        # answer states a weakness or nothing.
        fact = {"key": ["", attribute, "", "", question, ""], **answer}
        assert "A Control states only a protection." in refusal(facts=[fact])

    @pytest.mark.parametrize(
        ("attribute", "question", "answer"),
        [
            ("exposure", "", {"value": "internal"}),
            ("encryption_at_rest", "", {"value": "AES-256 by the KMS"}),
            ("", "physical-access", {"value": "no"}),
            ("", "destination", {"value": "yes"}),
            ("", "reachability", {"facets": {"internet": "no"}}),
            ("", "update-process", {"facets": {"scheduled": "yes", "tested": "yes"}}),
        ],
    )
    def test_a_protective_answer_is_kept(self, attribute, question, answer):
        fact = {"key": ["", attribute, "", "", question, ""], **answer}
        assert ControlDocument.model_validate(document(facts=[fact]))

    def test_a_value_longer_than_the_part_holds_is_refused(self):
        # The model's attribute holds CONTROL_VALUE_MAX_CHARS, so a longer
        # value would fail when the job writes it.
        fact = {"key": ["", "encryption_at_rest", "", "", "", ""]}
        held = "AES-256 " + "k" * (CONTROL_VALUE_MAX_CHARS - 8)
        assert ControlDocument.model_validate(document(facts=[fact | {"value": held}]))
        assert "the most the element holds" in refusal(
            facts=[fact | {"value": held + "k"}]
        )

    def test_each_protective_attribute_has_a_statement(self):
        assert set(ATTRIBUTE_STATEMENTS) == set(PROTECTIVE_ATTRIBUTES)

    def test_the_aliases_take_a_fixed_bound(self):
        aliases = [f"alias {at}" for at in range(MAX_CONTROL_ALIASES + 1)]
        scope = {"type": "store", "name": "Orders DB", "aliases": aliases[:-1]}
        assert ControlDocument.model_validate(document(scope=scope))
        assert ALIASES_FULL in refusal(scope={**scope, "aliases": aliases})


def test_a_document_with_no_name_key_is_refused():
    held = document()
    del held["name"]
    with pytest.raises(ValidationError, match="name\n  Field required"):
        ControlDocument.model_validate(held)


def test_the_scope_types_are_the_element_prefixes_but_a_flow():
    assert set(get_args(ScopeType)) == {"application"} | (
        set(get_args(ElementPrefix)) - {"flow"}
    )


def test_a_pause_save_ticks_at_most_one_model_of_elements():
    from katra.job_controls import ControlScopeEntry
    from katra.model_size import MAX_ELEMENTS

    ticked = [f"store:part-{n}" for n in range(MAX_ELEMENTS + 1)]
    assert ControlScopeEntry(control=CONTROL_ID, ticked=ticked[:-1])
    with pytest.raises(ValidationError):
        ControlScopeEntry(control=CONTROL_ID, ticked=ticked)
