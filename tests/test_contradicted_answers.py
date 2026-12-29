"""An open row the graph contradicts, or another row disputes, takes an answer.

The maintainer's ruling of 2026-11-18 on item 2 (#2270): a contradicted or
disputed row that reaches a graph field is asked as that attribute's Fact
Question, under the attribute key, and the attribute path writes the answer. A
disputed row with no graph field is asked under the key of its place, the
identity its row takes when it holds ``unknown``. Either key stays the same
across a resumed run, so the answer survives it.
"""

from __future__ import annotations

import json

import pytest

from evals.harness import early_policies, filler, follow_up_policies
from evals.harness.question_prior import replay_findings, report_findings
from katra import evidence
from katra.assertions import (
    ABSENT,
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Qualifier,
    Subject,
    assertion_id,
    place_identity,
    support_span,
)
from katra.claims import FrameworkAnalysis, UnknownRef, Verdict
from katra.fact_answers import FactAnswer
from katra.fact_writes import answered_model, check_fact_answers, fact_rows
from katra.graph_api import RecordGraph
from katra.jobs import Checkpoint
from katra.links import apply_answers
from katra.open_facts import open_attribute, source_states
from katra.questions import choices_of, fact_questions
from katra.report import Report
from katra.report_conditions import conditions, corrected_findings
from katra.sources import ANSWERS_LABEL
from katra.system_model import SystemModel, control_from_text, control_text
from tests.factories import sample_analysis, sample_report, sample_threat, valid_model
from tests.test_questions import PRINCIPAL, resume

LOGIN = "flow:entity:customer>process:web-app>login"
MECHANISM = Assertion(
    subject=LOGIN,
    predicate="authentication-mechanism",
    value="a hardware token",
    basis="inferred",
    origin="assertion-pass",
    explanation="the sign-in page asks for a hardware token",
)
CREDENTIAL = Assertion(
    subject=LOGIN,
    predicate="credential-presented",
    value="credential:client-cert",
    basis="inferred",
    origin="assertion-pass",
    explanation="the client presents a certificate",
)
SUBJECTS = [
    Subject(id=LOGIN, type="interaction", label="login"),
    Subject(id="credential:client-cert", type="credential", label="client cert"),
]
ATTRIBUTE_KEY = (LOGIN, "authentication", "", "", "", "")
ANSWER = FactAnswer(key=ATTRIBUTE_KEY, value="a hardware token")

REQUIRED = Assertion(
    subject=PRINCIPAL,
    predicate="mfa-requirement",
    value="required",
    basis="inferred",
    origin="assertion-pass",
    explanation="the policy names two factors",
)
NOT_REQUIRED = REQUIRED.model_copy(
    update={"value": ABSENT, "explanation": "the guide names a password only"}
)
PLACE_KEY = (
    "",
    "",
    assertion_id(REQUIRED.model_copy(update={"value": UNKNOWN})),
    "",
    "",
    "",
)


def compatible() -> AssertionCatalog:
    """Two rows that both state a control on the login flow."""
    return AssertionCatalog(subjects=SUBJECTS, entries=[MECHANISM, CREDENTIAL])


def disputed() -> AssertionCatalog:
    """Two rows that disagree about a principal's second factor."""
    return AssertionCatalog(
        subjects=[Subject(id=PRINCIPAL, type="principal", label="customer accounts")],
        entries=[REQUIRED, NOT_REQUIRED],
    )


def model_with(authentication: str) -> SystemModel:
    model = valid_model()
    for flow in model.data_flows:
        if flow.id == LOGIN:
            flow.authentication = control_from_text(authentication)
    return model


def waiting_on(ref: UnknownRef) -> list[FrameworkAnalysis]:
    """One finding that waits on ``ref``."""
    claim = sample_threat(
        "S-01",
        verdict=Verdict(
            status="needs-info",
            reason="The sources disagree about this.",
            related_unknowns=[ref],
        ),
    )
    return [sample_analysis([claim])]


def asked(analyses, model, catalog, earlier=()):
    return [
        question.key
        for question in fact_questions(
            analyses, RecordGraph.of_extracted(model, catalog), earlier
        )
    ]


class TestAContradictedRow:
    """Two compatible rows beside an extracted ``none``: the graph contradicts
    them, so a finding on one waits on the login's authentication."""

    REF = UnknownRef(assertion=assertion_id(MECHANISM))

    def test_it_is_asked_as_the_graph_attribute(self):
        keys = asked(waiting_on(self.REF), model_with("none"), compatible())

        assert keys == [ATTRIBUTE_KEY]

    def test_the_card_names_the_same_fact(self):
        cards = conditions(
            waiting_on(self.REF),
            RecordGraph.of_extracted(model_with("none"), compatible()),
            (),
            (),
            (),
        )

        assert [key for key, _, _ in cards["stride/S-01"]] == [ATTRIBUTE_KEY]

    def test_the_answer_is_admitted(self):
        check_fact_answers([ANSWER], model_with("none"), compatible())

    def test_an_attribute_no_row_holds_open_takes_no_answer(self):
        """The neighbour: the graph states the control the rows state."""
        try:
            check_fact_answers([ANSWER], model_with("session cookie"), compatible())
        except ValueError as error:
            assert "is stated, so it takes no answer" in str(error)
        else:
            raise AssertionError("an answer to a stated attribute was admitted")

    def test_the_sources_do_not_state_the_fact(self):
        """A contradicted row is no statement of the sources, so a Control or
        a question-kind answer may write it (ADR 0125)."""
        states = source_states(
            RecordGraph.of_extracted(model_with("none"), compatible())
        )
        assert not states(LOGIN, "authentication-mechanism")

    def test_a_correction_reaches_the_finding(self):
        corrected = ANSWER.model_copy(update={"value": "a client certificate"})

        reached = corrected_findings(
            waiting_on(self.REF),
            [ANSWER],
            [corrected],
            RecordGraph.of_extracted(model_with("none"), compatible()),
            (),
        )

        assert reached == ("stride/S-01",)


class TestAnUnknownRowAtAnUnknownField:
    """An unscoped row that leaves the fact open, at a field that reads
    ``unknown``: one fact, asked once, under the attribute key (#2307 A1)."""

    ROW = MECHANISM.model_copy(
        update={
            "value": UNKNOWN,
            "reason": "silent",
            "explanation": "the notes do not say",
        }
    )
    REF = UnknownRef(assertion=assertion_id(ROW))
    FIELD = UnknownRef(element_id=LOGIN, attribute="authentication")

    def catalog(self, row=ROW):
        return AssertionCatalog(subjects=SUBJECTS, entries=[row])

    def test_a_finding_on_the_row_is_asked_as_the_attribute(self):
        keys = asked(waiting_on(self.REF), model_with("unknown"), self.catalog())

        assert keys == [ATTRIBUTE_KEY]

    def test_findings_on_the_row_and_the_field_ask_once(self):
        analyses = [
            sample_analysis(
                [
                    sample_threat(
                        "S-01",
                        verdict=Verdict(
                            status="needs-info",
                            reason="The sources leave this open.",
                            related_unknowns=[self.REF, self.FIELD],
                        ),
                    )
                ]
            )
        ]

        assert asked(analyses, model_with("unknown"), self.catalog()) == [ATTRIBUTE_KEY]

    def test_the_card_names_the_attribute(self):
        cards = conditions(
            waiting_on(self.REF),
            RecordGraph.of_extracted(model_with("unknown"), self.catalog()),
            (),
            (),
            (),
        )

        assert [key for key, _, _ in cards["stride/S-01"]] == [ATTRIBUTE_KEY]

    def test_the_attribute_answer_is_admitted(self):
        check_fact_answers([ANSWER], model_with("unknown"), self.catalog())

    def test_a_scoped_row_keeps_its_place(self):
        """A narrower scope than the attribute is not the attribute's fact."""
        scoped = self.ROW.model_copy(
            update={"scope": [Qualifier(kind="principal", value="shoppers")]}
        )
        ref = UnknownRef(assertion=assertion_id(scoped))

        keys = asked(waiting_on(ref), model_with("unknown"), self.catalog(scoped))

        assert keys == [ref.key]

    def test_a_field_that_states_a_value_keeps_the_row_s_place(self):
        """The field is no open fact, so the attribute takes no answer."""
        keys = asked(waiting_on(self.REF), model_with("session cookie"), self.catalog())

        assert keys == [self.REF.key]


class TestTheAnswerSurvivesAResumedRun:
    """The attribute key names no row, so a second run finds the answer."""

    def runs(self):
        first = resume(
            Checkpoint(
                system_model=model_with("none"),
                assertions=AssertionRecord(proposed=2, catalog=compatible()),
            ),
            [ANSWER],
        )
        second = resume(
            Checkpoint(system_model=first.system_model, assertions=first.assertions),
            earlier=[ANSWER],
        )
        return first, second

    def test_the_model_holds_the_answer_after_each_run(self):
        for report in self.runs():
            (login,) = [f for f in report.system_model.data_flows if f.id == LOGIN]
            assert control_text(login.authentication) == ANSWER.value

    def test_the_second_run_places_the_answer(self):
        _, second = self.runs()

        codes = [issue.code for issue in second.assertions.issues]
        assert "unmatched-answer" not in codes

    def test_the_answer_leaves_no_open_attribute(self):
        """After the second run the attribute states the answer, and no row
        holds it open, so it takes no question."""
        _, second = self.runs()

        graph = RecordGraph.of_projected(second.system_model, second.assertions.catalog)
        assert not open_attribute(graph, LOGIN, "authentication")


class TestADisputedRowWithNoGraphField:
    """Two rows disagree about a principal's second factor, which no graph
    field holds: the question is asked under the key of the place."""

    REF = UnknownRef(assertion=assertion_id(REQUIRED))
    ANSWER = FactAnswer(key=PLACE_KEY, value="required")

    def test_it_is_asked_under_the_key_of_its_place(self):
        keys = asked(waiting_on(self.REF), valid_model(), disputed())

        assert keys == [PLACE_KEY]

    def test_the_answer_is_admitted(self):
        check_fact_answers([self.ANSWER], valid_model(), disputed())

    def test_the_answer_survives_a_resumed_run(self):
        first = resume(
            Checkpoint(
                system_model=valid_model(),
                assertions=AssertionRecord(proposed=2, catalog=disputed()),
            ),
            [self.ANSWER],
        )
        second = resume(
            Checkpoint(system_model=first.system_model, assertions=first.assertions),
            earlier=[self.ANSWER],
        )

        for report in (first, second):
            catalog = report.assertions.catalog
            rows = [
                (row.value, row.origin)
                for row in catalog.entries
                if row.predicate == "mfa-requirement"
            ]
            assert rows == [
                ("required", "assertion-pass"),
                ("required", "answer"),
            ]
            assert [row.value for row in catalog.superseded] == [ABSENT]
            codes = [issue.code for issue in report.assertions.issues]
            assert "unmatched-answer" not in codes
            assert "superseded-without-answer" not in codes
            assert "duplicate-assertion" not in codes


class TestAnAnswerToADisputedPlace:
    """The answer is a new row at the place. Each row of a Source stays, and
    the answer supersedes each one that disagrees with it, whatever the
    catalog order."""

    @staticmethod
    def written(catalog, value):
        line = f"Customer accounts: {value}."
        span = support_span(line, ANSWERS_LABEL, line)
        answer = FactAnswer(key=PLACE_KEY, value=value)
        return fact_rows(catalog, valid_model(), [answer], [span], ())[:2]

    def test_the_side_that_disagrees_is_superseded_in_either_order(self):
        """The side that repeats the answer is a second observation of the
        answer's assertion, and stays in the entries."""
        for entries in ([REQUIRED, NOT_REQUIRED], [NOT_REQUIRED, REQUIRED]):
            catalog = disputed().model_copy(update={"entries": entries})
            written, issues = self.written(catalog, ABSENT)

            rows = [(row.value, row.origin) for row in written.entries]
            assert rows == [
                (NOT_REQUIRED.value, NOT_REQUIRED.origin),
                (ABSENT, "answer"),
            ]
            assert written.superseded == [REQUIRED]
            assert issues == []

    def test_the_answer_keeps_no_explanation_of_a_source_row(self):
        written, _ = self.written(disputed(), "required")

        (row,) = [row for row in written.entries if row.origin == "answer"]
        assert row.explanation == ""


def test_an_answer_of_one_scope_does_not_speak_for_the_fact_with_no_scope():
    """An answer to a scoped open row writes a row of that scope. The attribute
    is settled with no scope, so the scoped answer row does not open it."""
    scoped = MECHANISM.model_copy(
        update={
            "value": UNKNOWN,
            "reason": "silent",
            "scope": [Qualifier(kind="environment", value="staging")],
        }
    )
    held = AssertionCatalog(subjects=SUBJECTS, entries=[scoped])
    place = FactAnswer(key=("", "", assertion_id(scoped), "", "", ""), value="a token")
    model = answered_model(model_with("unknown"), [ANSWER])
    written, issues = apply_answers(held, model, [], [place, ANSWER])
    graph = RecordGraph.of_extracted(model, written)

    assert issues == []
    assert [(row.origin, row.scope) for row in written.entries] == [
        ("answer", scoped.scope)
    ]
    assert source_states(graph)(LOGIN, "authentication-mechanism")


def test_a_scoped_disagreement_is_asked_at_its_place():
    """A scoped row states a narrower fact than the attribute, so a scoped
    disagreement is asked at its place, not as the graph attribute."""
    backups = [Qualifier(kind="resource", value="backups")]
    first = MECHANISM.model_copy(update={"value": ABSENT, "scope": backups})
    second = MECHANISM.model_copy(update={"scope": backups, "explanation": "b"})
    catalog = AssertionCatalog(subjects=SUBJECTS, entries=[first, second])
    ref = UnknownRef(assertion=assertion_id(first))

    keys = asked(waiting_on(ref), model_with("none"), catalog)

    place = assertion_id(first.model_copy(update={"value": UNKNOWN}))
    assert keys == [("", "", place, "", "", "")]


def test_every_row_at_a_routed_attribute_asks_one_fact():
    """An unknown row beside a disagreement on the same attribute asks the
    same fact, so a finding on either waits on the one attribute key."""
    absent = MECHANISM.model_copy(update={"value": ABSENT, "explanation": "none"})
    silent = MECHANISM.model_copy(
        update={"value": UNKNOWN, "reason": "silent", "explanation": ""}
    )
    catalog = AssertionCatalog(subjects=SUBJECTS, entries=[MECHANISM, absent, silent])
    analyses = [
        sample_analysis(
            [
                sample_threat(
                    claim,
                    verdict=Verdict(
                        status="needs-info",
                        reason="The sources disagree about this.",
                        related_unknowns=[UnknownRef(assertion=assertion_id(row))],
                    ),
                )
                for claim, row in (("S-01", MECHANISM), ("S-02", silent))
            ]
        )
    ]

    assert asked(analyses, model_with("none"), catalog) == [ATTRIBUTE_KEY]


def test_a_hidden_qualification_asks_one_fact(refused_projection):
    """Where the gate refuses the projection, a scoped row qualifies a
    field that still states a value; an unknown row there and the field
    itself are one fact, asked once as the attribute."""
    silent = MECHANISM.model_copy(
        update={"value": UNKNOWN, "reason": "silent", "explanation": ""}
    )
    backups = MECHANISM.model_copy(
        update={"scope": [Qualifier(kind="resource", value="backups")]}
    )
    catalog = AssertionCatalog(subjects=SUBJECTS, entries=[silent, backups])
    analyses = [
        sample_analysis(
            [
                sample_threat(
                    claim,
                    verdict=Verdict(
                        status="needs-info",
                        reason="The sources leave this open.",
                        related_unknowns=[ref],
                    ),
                )
                for claim, ref in (
                    ("S-01", UnknownRef(assertion=assertion_id(silent))),
                    ("S-02", UnknownRef(element_id=LOGIN, attribute="authentication")),
                )
            ]
        )
    ]

    assert asked(analyses, model_with("a password"), catalog) == [ATTRIBUTE_KEY]


class TestAnAnswerBesideAnOpenRow:
    """The answer at a disputed place supersedes the unknown row there and
    each side that disagrees with it, and an answer the writer drops names
    itself."""

    SILENT = REQUIRED.model_copy(
        update={"value": UNKNOWN, "reason": "silent", "explanation": ""}
    )

    def test_the_open_row_and_the_side_that_disagrees_are_superseded(self):
        """The answer also supersedes the row at its place that states no
        value (the maintainer's ruling of 2026-12-25 on #2990)."""
        catalog = disputed().model_copy(
            update={"entries": [self.SILENT, REQUIRED, NOT_REQUIRED]}
        )
        written, _ = TestAnAnswerToADisputedPlace.written(catalog, "required")

        assert written.superseded == [self.SILENT, NOT_REQUIRED]

    @pytest.mark.parametrize(("value", "named"), [(ABSENT, True), ("a card", False)])
    def test_an_answer_at_an_answered_attribute(self, value, named):
        """An answer that denies the answer to the attribute writes no row, and
        an issue names it. Another mechanism writes its row."""
        silent = MECHANISM.model_copy(
            update={"value": UNKNOWN, "reason": "silent", "explanation": ""}
        )
        catalog = AssertionCatalog(subjects=SUBJECTS, entries=[silent])
        place = FactAnswer(
            key=("", "", place_identity(silent), "", "", ""), value=value
        )
        spans = [
            support_span(text, ANSWERS_LABEL, text)
            for text in ("Login: a hardware token.", f"Login: {value}.")
        ]

        written, issues, displaced = fact_rows(
            catalog, model_with("unknown"), [ANSWER, place], spans, ()
        )

        assert [issue.code for issue in issues] == ["unmatched-answer"] * named
        assert [found.holder for found in displaced] == spans[:1] * named
        assert [row.value for row in written.entries if row.origin == "answer"] == (
            [] if named else [value]
        )


def test_a_later_answer_writes_over_the_earlier_answer_at_its_place():
    """An earlier answer row and a source row that disputes it share a place;
    the later answer writes over the earlier one, whatever the catalog order,
    so the place holds one answer row."""
    said = "Customer accounts: required."
    earlier = REQUIRED.model_copy(
        update={
            "origin": "answer",
            "basis": "stated",
            "explanation": "",
            "support": [support_span(said, ANSWERS_LABEL, said)],
        }
    )
    catalog = disputed().model_copy(update={"entries": [NOT_REQUIRED, earlier]})

    written, _ = TestAnAnswerToADisputedPlace.written(catalog, "required")

    rows = [(row.value, row.origin) for row in written.entries]
    assert rows == [("required", "answer")]
    assert written.superseded == [NOT_REQUIRED]


class TestTheEvalReaders:
    """The instruments that read archived reports count a finding on a
    contradicted row as the fact it is asked as: the login's authentication
    (#2307 A2)."""

    LOGIN_AUTHENTICATION = UnknownRef(element_id=LOGIN, attribute="authentication")

    @staticmethod
    def report(*rows, together=False):
        """One report whose findings each wait on one of ``rows``, or one
        finding that waits on all of them ``together``."""
        groups = [rows] if together else [[row] for row in rows]
        threats = [
            sample_threat(
                f"S-0{number}",
                verdict=Verdict(
                    status="needs-info",
                    reason="The sources disagree about this.",
                    related_unknowns=[
                        UnknownRef(assertion=assertion_id(row)) for row in group
                    ],
                ),
            )
            for number, group in enumerate(groups, start=1)
        ]
        return sample_report(threats).model_copy(
            update={
                "system_model": model_with("none"),
                "assertions": AssertionRecord(proposed=2, catalog=compatible()),
            }
        )

    def test_the_prior_counts_the_attribute(self):
        found = report_findings(self.report(MECHANISM), "stride")

        assert found == [[self.LOGIN_AUTHENTICATION]]

    def test_the_prior_counts_a_replay_s_attribute(self, tmp_path):
        ruled = tmp_path / "case.rulings.json"
        ref = UnknownRef(assertion=assertion_id(MECHANISM)).model_dump(mode="json")
        ruled.write_text(
            json.dumps({"claims": [{"verdict": {"related_unknowns": [ref]}}]}),
            encoding="utf-8",
        )

        found = replay_findings(ruled, self.report())

        assert found == [[self.LOGIN_AUTHENTICATION]]

    def test_the_readers_read_the_model_of_a_report_as_projected(
        self, monkeypatch, tmp_path
    ):
        """A Report holds the model that ``prepare`` projected, so no reader
        projects its catalog into it again."""

        def refused(*args, **kwargs):
            raise AssertionError("a reader projected the catalog of a report again")

        monkeypatch.setattr(evidence, "prepared_view", refused)
        report = self.report(MECHANISM, CREDENTIAL)
        ruled = tmp_path / "case.rulings.json"
        ruled.write_text(json.dumps({"claims": []}), encoding="utf-8")

        report_findings(report, "stride")
        replay_findings(ruled, report)
        filler.rows([report])
        early_policies.report_needs(report)
        follow_up_policies.follow_up_readings("r", report, report)

    def test_the_readers_read_the_graph_that_the_report_gives(self, monkeypatch):
        """The early policies and the follow-up policies read a stored Report
        through ``Report.graph``, and build no graph of its record."""
        report = self.report(MECHANISM, CREDENTIAL)
        given: list[Report] = []
        graph = Report.graph

        def recorded(one):
            given.append(one)
            return graph(one)

        monkeypatch.setattr(Report, "graph", recorded)

        early_policies.report_needs(report)
        assert given == [report]
        given.clear()
        follow_up_policies.follow_up_readings("r", report, report)
        assert given and all(one is report for one in given)

    def test_the_filler_counts_a_pointer_at_the_attribute(self):
        (row,) = filler.rows([self.report(MECHANISM)])

        assert (row.pointers, row.ineligible) == (1, 0)

    def test_the_follow_up_order_asks_two_rows_as_one_fact(self):
        readings = follow_up_policies.follow_up_readings(
            "r", self.report(MECHANISM, CREDENTIAL)
        )

        whole = {
            reading.choices
            for reading in readings
            if reading.effort == "whole" and reading.budget is None
        }
        assert whole == {choices_of(ATTRIBUTE_KEY)}

    def test_the_early_policies_ask_two_rows_as_one_fact(self):
        needs = early_policies.report_needs(self.report(MECHANISM, CREDENTIAL))

        waited = {keys for _, keys in needs.findings.values()}
        assert waited == {frozenset({ATTRIBUTE_KEY})}

    def test_the_prior_counts_two_rows_at_one_attribute_once(self):
        report = self.report(MECHANISM, CREDENTIAL, together=True)

        assert report_findings(report, "stride") == [[self.LOGIN_AUTHENTICATION]]

    def test_a_replay_counts_two_rows_at_one_attribute_once(self, tmp_path):
        ruled = tmp_path / "case.rulings.json"
        refs = [
            UnknownRef(assertion=assertion_id(row)).model_dump(mode="json")
            for row in (MECHANISM, CREDENTIAL)
        ]
        ruled.write_text(
            json.dumps({"claims": [{"verdict": {"related_unknowns": refs}}]}),
            encoding="utf-8",
        )

        found = replay_findings(ruled, self.report())

        assert found == [[self.LOGIN_AUTHENTICATION]]

    def test_the_filler_counts_two_rows_at_one_attribute_once(self):
        (row,) = filler.rows([self.report(MECHANISM, CREDENTIAL, together=True)])

        assert row.pointers == 1
