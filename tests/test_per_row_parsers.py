"""The parser of each table that a ``str`` field names a key of.

A stored row holds the key as a ``str``, so a row with a key the table does
not hold still loads. The parser gives a key the table holds back as the
table's ``Literal``. A check refuses any other key on that row alone, with
the code and message it states, and a label shows the key as written.
"""

from __future__ import annotations

import pytest

from katra.answer_forms import (
    CONTROL_SUGGESTIONS,
    answer_choices,
    answer_form,
)
from katra.assertions import (
    REGISTRY,
    catalog_issues,
    parse_predicate,
    quarantine,
)
from katra.capabilities import CAPABILITIES, parse_capability_key
from katra.claims import UnknownRef
from katra.fact_answers import FactAnswer, answer_facets
from katra.graph_api import RecordGraph
from katra.open_facts import group_of, label_of
from katra.question_kinds import QUESTION_KINDS, parse_question_kind
from katra.sources import ANSWERS_LABEL
from katra.system_model import CapabilityStatement, SystemModel
from katra.validation import validate
from tests.test_assertions import FLOW, SOURCES, catalog, gate_model, stated

ELEMENT = "process:storefront-api"


class TestEachParserGivesTheTableKey:
    """A key the table holds comes back as itself, and any other as ``None``."""

    @pytest.mark.parametrize(
        ("parse", "table"),
        [
            (parse_predicate, REGISTRY),
            (parse_capability_key, CAPABILITIES),
            (parse_question_kind, QUESTION_KINDS),
        ],
    )
    def test_each_key_parses_and_no_other_does(self, parse, table):
        assert [parse(key) for key in table] == list(table)
        assert parse("vibes") is None
        assert parse("") is None


class TestAnUnregisteredPredicateIsRefusedOnItsRow:
    def test_the_gate_names_the_row(self):
        held = catalog([stated(), stated(predicate="vibes")])

        issues = catalog_issues(held, model=gate_model(), sources=SOURCES, sections=())

        refused = [issue for issue, _ in issues if issue.code == "unknown-predicate"]
        assert [(issue.message, issue.subject) for issue in refused] == [
            ("'vibes' is not a registered predicate", FLOW)
        ]

    def test_quarantine_sets_that_row_aside_and_keeps_the_rest(self):
        held = catalog([stated(), stated(predicate="vibes")])

        kept, removed = quarantine(
            held, catalog_issues(held, model=gate_model(), sources=SOURCES, sections=())
        )

        assert [entry.predicate for entry in kept.entries] == [
            "authentication-mechanism"
        ]
        assert [(row.identity, row.codes) for row in removed] == [
            ("", ["unknown-predicate"])
        ]


class TestAnUnknownCapabilityIsRefusedOnItsStatement:
    def statement(self, capability):
        return CapabilityStatement(
            capability=capability,
            state="present",
            source_excerpt="yes",
            source_label=ANSWERS_LABEL,
            origin="answer",
        )

    def test_the_gate_names_the_statement(self):
        model = SystemModel(capabilities=[self.statement("telepathy")])

        refused = [
            (issue.message, issue.field)
            for issue in validate(model)
            if issue.code == "invalid-reference"
        ]

        assert refused == [
            (
                f"capability 'telepathy' is not one of {sorted(CAPABILITIES)}",
                "capabilities",
            )
        ]

    def test_a_known_capability_passes_the_gate(self):
        model = SystemModel(capabilities=[self.statement("cookies")])

        assert "invalid-reference" not in {issue.code for issue in validate(model)}

    def test_a_label_reads_the_question_or_the_key(self):
        names: dict[str, str] = {}

        assert label_of(UnknownRef(capability="cookies"), names) == (
            CAPABILITIES["cookies"].question
        )
        assert label_of(UnknownRef(capability="telepathy"), names) == "telepathy"


class TestAnUnknownQuestionKindReadsAsWritten:
    def test_a_label_and_a_group_read_the_kind_or_the_name(self):
        known = UnknownRef(element_id=ELEMENT, question="capacity-limits")
        unknown = UnknownRef(element_id=ELEMENT, question="vibes")

        assert label_of(known, {}) == QUESTION_KINDS["capacity-limits"].template.format(
            element=ELEMENT
        )
        assert group_of(known)[0] == "capacity-limits"
        assert label_of(unknown, {}) == "vibes"
        assert group_of(unknown) == ("vibes", "vibes")

    def test_an_unknown_kind_has_no_facets_and_no_choices(self):
        key = UnknownRef(element_id=ELEMENT, question="vibes").key

        assert answer_facets(key) == ()
        assert (
            answer_choices(key, RecordGraph.of_projected(SystemModel(), None)) is None
        )

    def test_a_facet_answer_to_an_unknown_kind_is_refused(self):
        key = UnknownRef(element_id=ELEMENT, question="vibes").key

        with pytest.raises(ValueError, match="facets answer only a question kind"):
            FactAnswer.model_validate({"key": key, "facets": {"rate": "yes"}})

    def test_a_known_kind_reads_its_facets(self):
        key = UnknownRef(element_id=ELEMENT, question="capacity-limits").key

        assert answer_facets(key) == QUESTION_KINDS["capacity-limits"].facets


class TestAnAttributeReadsItsAnswerTables:
    @pytest.mark.parametrize("attribute", sorted(CONTROL_SUGGESTIONS))
    def test_a_control_attribute_offers_its_suggestions(self, attribute):
        key = UnknownRef(element_id=ELEMENT, attribute=attribute).key

        form = answer_form(key, RecordGraph.of_projected(SystemModel(), None))

        assert form.suggestions == CONTROL_SUGGESTIONS[attribute]
        assert form.kind == "control"

    def test_another_attribute_offers_none(self):
        key = UnknownRef(element_id=ELEMENT, attribute="protocol").key

        form = answer_form(key, RecordGraph.of_projected(SystemModel(), None))

        assert form.suggestions == ()
        assert form.kind == "text"

    def test_the_trust_zone_offers_the_model_s_boundaries(self):
        model = gate_model()
        element = model.elements()[0]
        key = UnknownRef(element_id=element.id, attribute="trust_zone").key

        assert answer_choices(key, RecordGraph.of_projected(model, None)) == tuple(
            boundary.id for boundary in model.trust_boundaries
        )
