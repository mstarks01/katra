"""Each part of a question kind is a predicate (ADR 0117).

These tests hold the registry rows the kinds name, the assertion pass that
does not see the ones with extraction off, and the rows an owner's answer or
a Control writes, with the subject rule that decides where a row may go.
"""

from __future__ import annotations

from typing import get_args
from unittest.mock import Mock

import pytest

from katra import assertions
from katra.assertions import (
    ABSENT,
    EXTRACTED,
    MAX_JOB_ASSERTIONS,
    REGISTRY,
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    AssertionProposal,
    AssertionRecord,
    CatalogProposal,
    PredicateName,
    Subject,
    SupportSpan,
    answers_of,
    assertion_id,
    catalog_issues,
    missing_value,
    proposal_schema,
    states_missing,
)
from katra.claims import UnknownRef
from katra.fact_answers import MAX_HELD_FACTS, FactAnswer, part_answers
from katra.frameworks.stride.rules import RULES as STRIDE_RULES
from katra.graph_api import RecordGraph
from katra.links import (
    ANSWERS_LABEL,
    apply_answers,
    link_questions,
    with_link_answers,
)
from katra.model_size import MAX_ELEMENTS
from katra.prompts import render_predicates
from katra.question_kinds import QUESTION_KINDS
from katra.sources import Source
from tests.factories import valid_model
from tests.test_links import inferred

PROCESS = "process:web-app"
STORE = "store:orders-db"
LOGIN = "flow:entity:customer>process:web-app>login"
BOUNDARY = "boundary:internet"
DESCRIPTION = Source(kind="description", label="Notes", text="Customers sign in.")

#: The predicates the assertion pass extracted before ADR 0117.
PRE_0117 = frozenset(
    {
        "authentication-mechanism",
        "credential-presented",
        "mfa-requirement",
        "authorization-grant",
        "credential-sharing",
        "credential-rotation",
        "credential-custody",
        "credential-expiry",
        "credential-lifetime",
        "credential-revocation",
        "transport-encryption",
        "storage-encryption",
        "data-classification",
        "signature-verification",
        "origin-verification",
        "destination-verification",
        "internet-exposure",
        "network-membership",
        "administrative-authority",
        "tenant-ownership",
        "record-attribution",
        "content-validation",
        "represented-by",
    }
)

#: The part predicates the assertion pass extracts (ADR 0117).
EXTRACTED_PARTS = frozenset(
    {
        "capacity-limits-rate",
        "capacity-limits-size",
        "capacity-limits-concurrency",
        "capacity-limits-quota",
    }
)


@pytest.fixture
def model():
    return valid_model()


def kind_answer(element_id, kind, value=None, **facets):
    key = UnknownRef(element_id=element_id, question=kind).key
    if facets:
        return FactAnswer.model_validate(
            {"key": key, "facets": {f.replace("_", "-"): a for f, a in facets.items()}}
        )
    return FactAnswer(key=key, value=value)


def written(model, facts, held=None, controls=()):
    """The catalog the answers write, after the gate checked every quote."""
    catalog = held or AssertionCatalog()
    linked, _ = apply_answers(catalog, model, [], facts, controls)
    sources = with_link_answers([DESCRIPTION], [], facts, controls)
    texts = {source.label: source.text for source in sources}
    assert catalog_issues(linked, model=model, sources=texts, sections=()) == []
    return linked


def extracted(model, predicate, value):
    """The record of one row the assertion pass proposed about the process."""
    proposal = CatalogProposal(
        assertions=[
            AssertionProposal(
                subject_type="component",
                subject=PROCESS,
                predicate=predicate,
                value=value,
                basis="inferred",
                explanation="it has none",
            )
        ]
    )
    return AssertionRecord.of(proposal, model, {"Notes": "text"})


def row(catalog, subject, predicate):
    rows = answers_of(catalog)(subject, predicate).rows
    assert len(rows) <= 1
    return rows[0] if rows else None


class TestTheRegistryHoldsEachPart:
    def test_each_part_names_a_predicate_that_asks_it(self):
        named = [p for kind in QUESTION_KINDS.values() for _, p in kind.parts]
        asked = [name for name, p in REGISTRY.items() if p.asked is not None]
        assert sorted(named) == sorted(asked)
        assert len(named) == 34
        for kind in QUESTION_KINDS.values():
            # A choice kind is its own one part; a facets kind has one per facet.
            assert (kind.answer == "choice") == (kind.parts[0][0] is None)
            for facet in kind.facets:
                assert facet.question.endswith("?")

    def test_a_choice_kinds_template_asks_its_predicates_question(self):
        for kind in QUESTION_KINDS.values():
            if kind.predicate is not None:
                asked = REGISTRY[kind.predicate].question.format(subject="X")
                assert asked == kind.template.format(element="X")

    def test_a_new_part_takes_its_answers_and_an_old_one_maps_them(self):
        for predicate in REGISTRY.values():
            if predicate.asked is None:
                continue
            assert set(predicate.asked.values.values()) <= predicate.terms | {ABSENT}
            if not predicate.extracted:
                assert predicate.terms == set(predicate.asked.values)
        assert REGISTRY["internet-exposure"].asked.values == {
            "yes": "internet-facing",
            "no": "internal",
        }
        assert REGISTRY["record-attribution"].asked.values == {
            "yes": "principal",
            "no": ABSENT,
        }

    def test_a_meaning_names_no_placeholder(self):
        # A page shows a row as "subject: meaning — value".
        for name, predicate in REGISTRY.items():
            assert "{" not in predicate.meaning, name

    def test_the_names_type_holds_every_row(self):
        assert set(get_args(PredicateName)) == set(REGISTRY)


class TestTheAssertionPassSeesOnlyTheExtractedParts:
    def test_the_pass_extracts_the_old_predicates_and_the_extracted_parts(self):
        assert set(EXTRACTED) == PRE_0117 | EXTRACTED_PARTS

    def test_the_prompt_table_and_the_schema_name_only_extracted_ones(self):
        table = render_predicates("catalog", REGISTRY)
        for name in REGISTRY:
            assert (f"| `{name}` |" in table) == (name in EXTRACTED), name
        schema = proposal_schema(frozenset(REGISTRY)).model_json_schema()
        enum = schema["$defs"]["AssertionProposal"]["properties"]["predicate"]["enum"]
        assert set(enum) == PRE_0117 | EXTRACTED_PARTS

    def test_the_resolver_refuses_a_part_the_pass_does_not_extract(self, model):
        unextracted = next(
            name for name, part in REGISTRY.items() if part.asked and not part.extracted
        )
        proposal = CatalogProposal(
            assertions=[
                AssertionProposal(
                    subject_type="component",
                    subject=PROCESS,
                    predicate=unextracted,
                    value="yes",
                    basis="inferred",
                    explanation="it says so",
                )
            ]
        )
        record = AssertionRecord.of(proposal, model, {"Notes": "text"})
        assert record.catalog.entries == []
        assert [issue.code for issue in record.issues] == ["unknown-predicate"]

    @pytest.mark.parametrize("name", sorted(EXTRACTED_PARTS))
    def test_an_absence_of_an_extracted_part_is_its_no(self, model, name):
        record = extracted(model, name, ABSENT)
        assert [entry.value for entry in record.catalog.entries] == ["no"]
        assert record.issues == []

    def test_an_absence_of_a_predicate_with_no_no_term_stays_absent(self, model):
        record = extracted(model, "record-attribution", ABSENT)
        assert [entry.value for entry in record.catalog.entries] == [ABSENT]

    @pytest.mark.parametrize("name", ["record-attribution", *sorted(EXTRACTED_PARTS)])
    def test_the_resolver_writes_the_value_that_states_missing_reads(self, model, name):
        (entry,) = extracted(model, name, ABSENT).catalog.entries
        assert entry.value == missing_value(REGISTRY[name])
        assert states_missing(entry)

    def test_an_extracted_absence_agrees_with_an_owners_no(self, model):
        held = extracted(model, "capacity-limits-rate", ABSENT).catalog
        fact = kind_answer(PROCESS, "capacity-limits", rate="no")
        found = answers_of(written(model, [fact], held))(
            PROCESS, "capacity-limits-rate"
        )
        assert found.conflicts == ()
        assert {entry.value for entry in found.settled} == {"no"}


@pytest.mark.parametrize(
    ("predicate", "value", "missing"),
    [
        ("capacity-limits-rate", "no", True),
        ("capacity-limits-rate", ABSENT, True),
        ("capacity-limits-rate", "yes", False),
        ("capacity-limits-rate", "not applicable", False),
        ("capacity-limits-rate", UNKNOWN, False),
        ("stored-copy-integrity", "no", True),
        ("record-attribution", ABSENT, True),
        ("internet-exposure", "internet-facing", False),
        ("internet-exposure", "internal", False),
        ("code-execution", "no", False),
        ("mfa-requirement", "required", False),
    ],
)
def test_a_row_states_a_control_missing_by_absent_or_a_protective_parts_no(
    predicate, value, missing
):
    entry = Assertion(
        subject=PROCESS,
        predicate=predicate,
        value=value,
        reason="silent" if value == UNKNOWN else None,
        basis="inferred",
        origin="assertion-pass",
        explanation="it says so",
    )
    assert states_missing(entry) is missing


class TestTheRowsAnAnswerWrites:
    def test_each_answered_facet_writes_a_stated_row_quoting_its_line(self, model):
        fact = kind_answer(
            PROCESS, "capacity-limits", rate="yes", size="no", quota="not applicable"
        )
        catalog = written(model, [fact])
        assert row(catalog, PROCESS, "capacity-limits-rate").value == "yes"
        assert row(catalog, PROCESS, "capacity-limits-size").value == "no"
        assert row(catalog, PROCESS, "capacity-limits-quota").value == "not applicable"
        assert row(catalog, PROCESS, "capacity-limits-concurrency") is None
        rate = row(catalog, PROCESS, "capacity-limits-rate")
        assert (rate.basis, rate.origin) == ("stated", "answer")
        assert rate.support[0].source_label == ANSWERS_LABEL
        assert rate.support[0].quote.startswith("Asked ")

    def test_an_unknown_part_writes_no_row(self, model):
        fact = kind_answer(PROCESS, "capacity-limits", rate=UNKNOWN, size="yes")
        catalog = written(model, [fact])
        assert row(catalog, PROCESS, "capacity-limits-rate") is None
        assert row(catalog, PROCESS, "capacity-limits-size").value == "yes"

    def test_a_choice_kind_writes_its_own_row(self, model):
        catalog = written(model, [kind_answer(STORE, "stored-copy-integrity", "no")])
        assert row(catalog, STORE, "stored-copy-integrity").value == "no"
        assert part_answers(kind_answer(STORE, "stored-copy-integrity", UNKNOWN)) == (
            ("stored-copy-integrity", UNKNOWN),
        )

    def test_a_flow_takes_a_row_of_its_own(self, model):
        catalog = written(model, [kind_answer(LOGIN, "capacity-limits", rate="no")])
        assert row(catalog, LOGIN, "capacity-limits-rate").value == "no"

    def test_a_part_about_a_zone_writes_nothing(self, model):
        catalog = written(model, [kind_answer(BOUNDARY, "capacity-limits", rate="no")])
        assert catalog.entries == []

    def test_an_old_predicate_takes_the_mapped_value(self, model):
        model.processes[0].exposure = "unknown"
        facts = [
            kind_answer(PROCESS, "reachability", internet="no", named_callers="yes"),
            kind_answer(PROCESS, "audit-evidence", records_actor="no"),
        ]
        catalog = written(model, facts)
        assert row(catalog, PROCESS, "internet-exposure").value == "internal"
        assert row(catalog, PROCESS, "reachability-named-callers").value == "yes"
        assert row(catalog, PROCESS, "record-attribution").value == ABSENT

    def test_not_applicable_writes_no_row_of_an_old_predicate(self, model):
        model.processes[0].exposure = "unknown"
        fact = kind_answer(PROCESS, "reachability", internet="not applicable")
        assert row(written(model, [fact]), PROCESS, "internet-exposure") is None

    def test_a_control_row_quotes_the_controls_line(self, model):
        fact = kind_answer(PROCESS, "capacity-limits", rate="yes")
        catalog = written(model, [fact], controls=[("Gateway limits", fact)])
        quote = row(catalog, PROCESS, "capacity-limits-rate").support[0].quote
        assert 'From the Control "Gateway limits".' in quote


class TestTheSubjectRule:
    def held(self, model, *entries):
        return AssertionCatalog(
            subjects=[
                Subject(id=element.id, type=t, label=element.name)
                for element, t in (
                    (model.processes[0], "component"),
                    (model.data_flows[0], "interaction"),
                )
            ],
            entries=list(entries),
        )

    def test_a_stated_row_about_the_element_stands(self, model):
        held = self.held(model, inferred(PROCESS, "record-attribution", "principal"))
        fact = kind_answer(PROCESS, "audit-evidence", records_actor="no")
        catalog = written(model, [fact], held)
        rows = answers_of(catalog)(PROCESS, "record-attribution").rows
        assert [(r.value, r.origin) for r in rows] == [("principal", "assertion-pass")]

    def test_a_flows_row_never_answers_a_question_about_an_element(self, model):
        held = self.held(model, inferred(LOGIN, "capacity-limits-rate", "yes"))
        fact = kind_answer(PROCESS, "capacity-limits", rate="no")
        catalog = written(model, [fact], held)
        assert row(catalog, PROCESS, "capacity-limits-rate").value == "no"
        assert row(catalog, LOGIN, "capacity-limits-rate").value == "yes"

    def test_a_stated_attribute_stands_for_a_part_that_projects_into_it(self, model):
        assert model.processes[0].exposure == "internet-facing"
        fact = kind_answer(PROCESS, "reachability", internet="no")
        assert row(written(model, [fact]), PROCESS, "internet-exposure") is None

    def test_an_open_row_is_answered_by_the_part(self, model):
        open_row = Assertion(
            subject=PROCESS,
            predicate="record-attribution",
            value=UNKNOWN,
            reason="silent",
            basis="inferred",
            origin="assertion-pass",
            explanation="the notes do not say",
        )
        fact = kind_answer(PROCESS, "audit-evidence", records_actor="yes")
        catalog = written(model, [fact], self.held(model, open_row))
        assert row(catalog, PROCESS, "record-attribution").value == "principal"

    def test_a_later_run_writes_the_row_again_from_the_held_answer(self, model):
        model.processes[0].exposure = "unknown"
        first = written(model, [kind_answer(PROCESS, "reachability", internet="yes")])
        # A follow-up changes the answer: the earlier row goes, the new one stands.
        later = kind_answer(PROCESS, "reachability", internet="no")
        catalog = written(model, [later], first)
        assert row(catalog, PROCESS, "internet-exposure").value == "internal"
        # And a run with the same answer writes the same one row again.
        again = written(model, [later], catalog)
        assert row(again, PROCESS, "internet-exposure").value == "internal"


def live(catalog, subject, predicate):
    """The value and the origin of each row at a place, sorted."""
    return sorted(
        (entry.value, entry.origin)
        for entry in answers_of(catalog)(subject, predicate).rows
    )


def marked(catalog):
    """The value of each row that an answer superseded, sorted."""
    return sorted(entry.value for entry in catalog.superseded)


class TestADisputedPlace:
    """An answer at a disputed place keeps each row of a Source. It supersedes
    each one that states no value or disagrees with it, and a row that repeats
    its value is a second observation of one assertion."""

    def held(self, *entries):
        return AssertionCatalog(
            subjects=[Subject(id=PROCESS, type="component", label="Web app")],
            entries=list(entries),
        )

    def test_the_answer_settles_two_source_rows_that_disagree(self, model):
        held = self.held(
            inferred(PROCESS, "record-attribution", "principal"),
            inferred(PROCESS, "record-attribution", "intermediary"),
        )
        fact = kind_answer(PROCESS, "audit-evidence", records_actor="yes")
        linked, issues = apply_answers(held, model, [], [fact])
        assert live(linked, PROCESS, "record-attribution") == [
            ("principal", "answer"),
            ("principal", "assertion-pass"),
        ]
        assert marked(linked) == ["intermediary"]
        assert issues == []

    def test_a_resume_keeps_one_row_and_raises_nothing_new(self, model):
        held = self.held(
            inferred(PROCESS, "record-attribution", "principal"),
            inferred(PROCESS, "record-attribution", "intermediary"),
        )
        fact = kind_answer(PROCESS, "audit-evidence", records_actor="yes")
        first, _ = apply_answers(held, model, [], [fact])
        again, issues = apply_answers(first, model, [], [fact])
        assert issues == []
        assert again == first

    def test_an_assertion_answer_settles_a_disputed_place(self, model):
        open_row = Assertion(
            subject=PROCESS,
            predicate="record-attribution",
            value=UNKNOWN,
            reason="silent",
            basis="inferred",
            origin="assertion-pass",
            explanation="the notes do not say",
        )
        held = self.held(
            open_row,
            inferred(PROCESS, "record-attribution", "principal"),
            inferred(PROCESS, "record-attribution", "intermediary"),
        )
        fact = FactAnswer(
            key=UnknownRef(assertion=assertion_id(open_row)).key, value="principal"
        )
        linked, issues = apply_answers(held, model, [], [fact])
        assert live(linked, PROCESS, "record-attribution") == [
            ("principal", "answer"),
            ("principal", "assertion-pass"),
        ]
        assert marked(linked) == ["intermediary", UNKNOWN]
        assert issues == []
        again, issues = apply_answers(linked, model, [], [fact])
        assert issues == []
        assert again == linked

    def test_an_assertion_answer_keeps_a_settled_row_of_many_values(self, model):
        principal = "principal:operators"
        open_row = Assertion(
            subject=principal,
            predicate="administrative-authority",
            value=UNKNOWN,
            reason="silent",
            basis="inferred",
            origin="assertion-pass",
            explanation="the notes do not say",
        )
        held = AssertionCatalog(
            subjects=[
                Subject(id=principal, type="principal", label="operators"),
                Subject(id=PROCESS, type="component", label="Web app"),
                Subject(id=STORE, type="component", label="Orders"),
            ],
            entries=[
                inferred(principal, "administrative-authority", PROCESS),
                open_row,
            ],
        )
        fact = FactAnswer(
            key=UnknownRef(assertion=assertion_id(open_row)).key, value=STORE
        )
        linked, issues = apply_answers(held, model, [], [fact])
        rows = answers_of(linked)(principal, "administrative-authority").rows
        assert sorted(row.value for row in rows) == sorted([PROCESS, STORE])
        assert issues == []

    @pytest.mark.parametrize(
        ("predicate", "stated", "given"),
        [
            ("mfa-requirement", "required", ABSENT),
            ("authentication-mechanism", "mutual TLS", ABSENT),
        ],
    )
    def test_an_assertion_answer_supersedes_a_settled_row_it_disagrees_with(
        self, model, predicate, stated, given
    ):
        open_row = Assertion(
            subject=LOGIN,
            predicate=predicate,
            value=UNKNOWN,
            reason="silent",
            basis="inferred",
            origin="assertion-pass",
            explanation="the notes do not say",
        )
        held = AssertionCatalog(
            subjects=[Subject(id=LOGIN, type="interaction", label="Login")],
            entries=[inferred(LOGIN, predicate, stated), open_row],
        )
        fact = FactAnswer(
            key=UnknownRef(assertion=assertion_id(open_row)).key, value=given
        )
        linked, issues = apply_answers(held, model, [], [fact])
        (only,) = answers_of(linked)(LOGIN, predicate).settled
        assert (only.value, only.origin) == (given, "answer")
        assert marked(linked) == sorted([stated, UNKNOWN])
        assert issues == []
        again, issues = apply_answers(linked, model, [], [fact])
        assert issues == []
        assert again == linked

    def test_a_row_draws_one_issue_when_two_answers_reach_it(self, model):
        open_row = Assertion(
            subject=LOGIN,
            predicate="authentication-mechanism",
            value=UNKNOWN,
            reason="silent",
            basis="inferred",
            origin="assertion-pass",
            explanation="the notes do not say",
        )
        held = AssertionCatalog(
            subjects=[Subject(id=LOGIN, type="interaction", label="Login")],
            entries=[
                inferred(LOGIN, "authentication-mechanism", "mutual TLS"),
                open_row,
            ],
        )
        facts = [
            FactAnswer(
                key=UnknownRef(assertion=assertion_id(open_row)).key,
                value="a bearer token",
            ),
            FactAnswer(
                key=UnknownRef(element_id=LOGIN, attribute="authentication").key,
                value="OAuth tokens",
            ),
        ]
        _, issues = apply_answers(held, model, [], facts)
        named = [issue.assertion for issue in issues]
        assert len(named) == len(set(named))

    def test_an_answer_supersedes_a_row_set_aside_that_disagrees(self, model):
        aside = inferred(PROCESS, "record-attribution", "intermediary").model_copy(
            update={"assessment": "unsupported", "assessor": "a reviewer"}
        )
        fact = kind_answer(PROCESS, "audit-evidence", records_actor="yes")
        linked, issues = apply_answers(self.held(aside), model, [], [fact])
        assert live(linked, PROCESS, "record-attribution") == [("principal", "answer")]
        assert marked(linked) == ["intermediary"]
        assert issues == []

    def test_a_row_set_aside_that_repeats_the_answer_stays_live(self, model):
        """The row and the answer have one assertion ID, and an answer
        supersedes each row of one ID or none."""
        aside = inferred(PROCESS, "record-attribution", "principal").model_copy(
            update={"assessment": "unsupported", "assessor": "a reviewer"}
        )
        fact = kind_answer(PROCESS, "audit-evidence", records_actor="yes")
        catalog = written(model, [fact], self.held(aside))
        assert live(catalog, PROCESS, "record-attribution") == [
            ("principal", "answer"),
            ("principal", "assertion-pass"),
        ]
        assert marked(catalog) == []


class TestAnAttributeAnswerBesideAPart:
    def test_the_attribute_answer_stands_on_every_run(self, model):
        model.processes[0].exposure = "unknown"
        attribute = FactAnswer(
            key=UnknownRef(element_id=PROCESS, attribute="exposure").key,
            value="internal",
        )
        part = kind_answer(PROCESS, "reachability", internet="yes")
        first = written(model, [attribute, part])
        assert row(first, PROCESS, "internet-exposure").value == "internal"
        # A parent part row, written before the attribute was answered.
        parent = written(model, [part])
        assert row(parent, PROCESS, "internet-exposure").value == "internet-facing"
        again = written(model, [attribute, part], parent)
        assert row(again, PROCESS, "internet-exposure").value == "internal"


class TestTheBound:
    def test_rows_an_answer_wrote_do_not_count_toward_the_extraction_cap(self, model):
        span = SupportSpan(
            source_label=ANSWERS_LABEL, digest="0" * 64, start=0, end=1, quote="A"
        )
        entry = Assertion(
            subject=PROCESS,
            predicate="capacity-limits-rate",
            value="yes",
            basis="stated",
            origin="answer",
            support=[span],
        )
        held = AssertionCatalog(
            subjects=[Subject(id=PROCESS, type="component", label="Web app")],
            entries=[entry] * (MAX_JOB_ASSERTIONS + 1),
        )
        codes = {
            i.code
            for i, _ in catalog_issues(held, model=model, sources={}, sections=())
        }
        assert "too-many-assertions" not in codes
        extracted = held.model_copy(
            update={
                "entries": [
                    entry.model_copy(update={"origin": "assertion-pass", "support": []})
                ]
                * (MAX_JOB_ASSERTIONS + 1)
            }
        )
        codes = {
            i.code
            for i, _ in catalog_issues(extracted, model=model, sources={}, sections=())
        }
        assert codes == {"too-many-assertions"}


class TestTheWorkOverManyPlaces:
    """A write of the answers, the STRIDE rules and the link questions read
    the settled rows and the conflicts of the catalog a fixed number of
    times. ``settled`` reads ``conflicts``, so a count of ``conflicts`` counts
    both. So their work grows with the places and the rows, and not with
    their product."""

    @staticmethod
    def answered(count):
        """A model of ``count`` flows, an answer on each, and the catalog that
        a write of the answers left."""
        model = valid_model()
        login = model.data_flows[0]
        flows = [
            login.model_copy(update={"id": f"{login.id}-{at}", "name": f"Login {at}"})
            for at in range(count)
        ]
        model = model.model_copy(update={"data_flows": flows})
        facts = [
            kind_answer(flow.id, "content-validation", validates="no") for flow in flows
        ]
        earlier, _ = apply_answers(AssertionCatalog(), model, [], facts)
        return model, facts, earlier

    @staticmethod
    def conflict_reads(monkeypatch, work):
        """How many times ``work`` asks :func:`~katra.assertions.conflicts`."""
        counted = Mock(wraps=assertions.conflicts)
        with monkeypatch.context() as patched:
            patched.setattr(assertions, "conflicts", counted)
            work()
        return counted.call_count

    def test_the_held_answers_at_their_ceiling_read_the_conflicts_as_one_does(
        self, monkeypatch
    ):
        def reads(count):
            model, facts, earlier = self.answered(count)
            return self.conflict_reads(
                monkeypatch, lambda: apply_answers(earlier, model, [], facts)
            )

        assert reads(MAX_HELD_FACTS) == reads(1)

    def test_the_rules_and_the_link_questions_read_the_conflicts_as_one_flow_does(
        self, monkeypatch
    ):
        def reads(count):
            model, _, earlier = self.answered(count)

            def work():
                for rule in STRIDE_RULES:
                    rule.fire(RecordGraph.of_projected(model, earlier))
                link_questions(RecordGraph.of_projected(model, earlier))

            return self.conflict_reads(monkeypatch, work)

        assert reads(MAX_ELEMENTS) == reads(1)
