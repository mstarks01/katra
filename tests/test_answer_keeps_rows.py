"""An answer keeps the row of a Source that it supersedes (ADR 0180, section 5).

The writer moves each row that an answer supersedes to the list of superseded
rows of the catalog, with its value, and keeps each other row in the entries.
The answered model names each attribute that an answer settled, so no
projection writes it, and the gate accepts a superseded row behind it.
"""

from __future__ import annotations

import pytest

from katra.analysis import held_text
from katra.answer_sets import AnswerSet
from katra.assertions import (
    ABSENT,
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Qualifier,
    Subject,
    assertion_id,
    catalog_issues,
    place_identity,
    support_span,
    without,
)
from katra.evidence import prepared_view
from katra.fact_answers import FactAnswer
from katra.fact_writes import answered_model, fact_rows
from katra.graph import assertion_disclosure, preparation_inputs
from katra.graph_api import RecordGraph
from katra.jobs import Checkpoint
from katra.report import Report
from katra.sources import ANSWERS_LABEL
from katra.system_model import AnsweredAttribute, answered_places
from katra.validation import self_contained_issues, validate
from tests.factories import valid_model
from tests.graph_memory import MemoryGraph
from tests.test_answer_invariants import SOURCES, answer, checkpoint, tls
from tests.test_answer_state import DB_KEY, ENCRYPTED, TLS_KEY, _copied, waiting
from tests.test_questions import resume

LOGIN = "flow:entity:customer>process:web-app>login"
WEB_APP = "process:web-app"
INTERNAL = "boundary:internal-network"
INTERNET = "boundary:internet"
TOKEN = "credential:session-token"
SUBJECTS = [
    Subject(id=LOGIN, type="interaction", label="login"),
    Subject(id=WEB_APP, type="component", label="web app"),
    Subject(id=INTERNAL, type="zone", label="internal network"),
    Subject(id=INTERNET, type="zone", label="internet"),
    Subject(id=TOKEN, type="credential", label="session token"),
]


def source_row(subject: str, predicate: str, value: str) -> Assertion:
    return Assertion(
        subject=subject,
        predicate=predicate,
        value=value,
        basis="inferred",
        origin="assertion-pass",
        explanation="the notes say so",
    )


OAUTH = source_row(LOGIN, "authentication-mechanism", "OAuth")
TLS_13 = source_row(LOGIN, "transport-encryption", "TLS 1.3")
MEMBER = source_row(WEB_APP, "network-membership", INTERNAL)
BACKUPS = [Qualifier(kind="resource", value="backups")]
#: Two rows of a Source that disagree at one scoped place, so a question asks
#: the place.
DISPUTED = [
    TLS_13.model_copy(update={"scope": BACKUPS}),
    TLS_13.model_copy(update={"scope": BACKUPS, "value": ABSENT}),
]


def place_answer(value: str) -> FactAnswer:
    return FactAnswer(
        key=("", "", place_identity(DISPUTED[0]), "", "", ""), value=value
    )


def attribute_answer(element_id: str, attribute: str, value: str) -> FactAnswer:
    return FactAnswer(key=(element_id, attribute, "", "", "", ""), value=value)


def span(value: str):
    line = f"Answer: {value}."
    return support_span(line, ANSWERS_LABEL, line)


def written(rows, answers):
    """The catalog that ``answers`` write over ``rows``, and the model they
    answer."""
    return saved(AssertionCatalog(subjects=SUBJECTS, entries=list(rows)), answers)


def saved(catalog, answers):
    """The catalog that ``answers`` write over ``catalog``, and the model they
    answer."""
    model = answered_model(valid_model(), answers)
    held, issues, _ = fact_rows(
        catalog, model, answers, [span(a.value) for a in answers], ()
    )
    assert issues == []
    return held, model


def superseded_of(catalog) -> dict[str, bool]:
    """Whether each row of a Source is in the list of superseded rows."""
    return {
        **{
            assertion_id(entry): False
            for entry in catalog.entries
            if entry.origin != "answer"
        },
        **{assertion_id(entry): True for entry in catalog.superseded},
    }


def gate_codes(catalog, model) -> set[str]:
    return {
        issue.code
        for issue, _ in catalog_issues(catalog, model=model, sources={}, sections=())
    }


def effective(catalog, model, element_id: str, attribute: str) -> str:
    prepared, _, _ = prepared_view(model, catalog)
    return held_text(prepared.attribute_value(element_id, attribute))


class TestTheExamplesOfTheAdr:
    @pytest.mark.parametrize(
        ("row", "element_id", "attribute", "value", "superseded"),
        [
            (OAUTH, LOGIN, "authentication", "none", True),
            (OAUTH, LOGIN, "authentication", "mutual TLS", False),
            (MEMBER, WEB_APP, "trust_zone", INTERNET, True),
            (TLS_13, LOGIN, "encryption_in_transit", "TLS 1.2", False),
        ],
        ids=["none-over-oauth", "mutual-tls-beside-oauth", "zone", "tls-free-text"],
    )
    def test_an_attribute_answer(self, row, element_id, attribute, value, superseded):
        answer = attribute_answer(element_id, attribute, value)

        held, model = written([row], [answer])

        assert superseded_of(held) == {assertion_id(row): superseded}
        assert "superseded-without-answer" not in gate_codes(held, model)
        assert effective(held, model, element_id, attribute) == value

    def test_an_answer_to_the_row_supersedes_its_free_text(self):
        """The person saw the row and answered its place, here a place where
        the sources disagree."""
        held, model = written(DISPUTED, [place_answer("TLS 1.2")])

        assert superseded_of(held) == {assertion_id(row): True for row in DISPUTED}
        assert "superseded-without-answer" not in gate_codes(held, model)


class TestAnAnswerThatRepeatsARow:
    def test_both_rows_stay_and_the_gate_accepts_them(self):
        held, model = written(DISPUTED, [place_answer("TLS 1.3")])

        assert [(e.value, e.origin) for e in held.entries] == [
            ("TLS 1.3", "assertion-pass"),
            ("TLS 1.3", "answer"),
        ]
        assert held.superseded == [DISPUTED[1]]
        assert gate_codes(held, model) == set()
        graph = RecordGraph.of_projected(model, held)
        assert [
            found.origin for found in graph.observations(assertion_id(DISPUTED[0]))
        ] == ["assertion-pass", "answer"]


class TestAnAttributeOutsideTheEquivalentPairs:
    """An answer to an attribute writes a row of a predicate only for a pair of
    ``EQUIVALENT_FACTS`` (ADR 0180, section 4)."""

    MECHANISM = OAUTH.model_copy(update={"scope": BACKUPS})
    PRESENTED = source_row(LOGIN, "credential-presented", TOKEN).model_copy(
        update={"scope": BACKUPS}
    )

    @pytest.mark.parametrize("value", ["mutual TLS", "none"])
    @pytest.mark.parametrize(
        "rows",
        [
            [MECHANISM],
            [PRESENTED],
            [MECHANISM, PRESENTED],
            [PRESENTED, MECHANISM],
        ],
        ids=["mechanism", "credential", "mechanism-first", "credential-first"],
    )
    def test_the_scoped_rows_stay_and_the_answer_writes_no_row(self, rows, value):
        held, model = written(rows, [attribute_answer(LOGIN, "authentication", value)])

        assert (held.entries, held.superseded) == (rows, [])
        assert gate_codes(held, model) == set()
        assert effective(held, model, LOGIN, "authentication") == value


def sets_of(held, model):
    """The live rows, the superseded rows, the settled rows and the evidence of
    a catalog."""
    graph = RecordGraph.of_projected(model, held)
    return {
        "live": {(entry.origin, entry.value) for entry in held.entries},
        "superseded": {entry.value for entry in held.superseded},
        "settled": {
            (row.origin, row.value) for row in graph.observations() if row.settled
        },
        "evidence": set(graph.evidence()),
    }


class TestASecondIdenticalSave:
    ROWS = (TLS_13, TLS_13.model_copy(update={"value": "TLS 1.2"}))

    @staticmethod
    def reply(value):
        return FactAnswer(key=("", "", place_identity(TLS_13), "", "", ""), value=value)

    def test_a_revision_decides_from_the_current_answer_alone(self):
        """The row that the earlier answer wrote keeps no row of a Source
        live."""
        first, _ = written(self.ROWS, [self.reply("TLS 1.3")])

        revised, model = saved(first, [self.reply("TLS 1.2")])

        sets = sets_of(revised, model)
        assert sets == sets_of(*written(self.ROWS, [self.reply("TLS 1.2")]))
        assert sets["live"] == {("assertion-pass", "TLS 1.2"), ("answer", "TLS 1.2")}
        assert sets["superseded"] == {"TLS 1.3"}
        assert gate_codes(revised, model) == set()

    @pytest.mark.parametrize("value", ["TLS 1.2", "a VPN"])
    def test_the_same_save_and_a_reload_change_no_set(self, value):
        first, _ = written(self.ROWS, [self.reply("TLS 1.3")])
        revised, model = saved(first, [self.reply(value)])
        expected = sets_of(revised, model)

        again, model = saved(revised, [self.reply(value)])
        reloaded = AssertionCatalog.model_validate_json(again.model_dump_json())

        assert sets_of(again, model) == expected
        assert sets_of(reloaded, model) == expected
        assert sets_of(*saved(reloaded, [self.reply(value)])) == expected


PRODUCTION = [Qualifier(kind="environment", value="production")]
LIFETIME = source_row(TOKEN, "credential-lifetime", "30 days")


@pytest.mark.parametrize("graph_of", [RecordGraph, MemoryGraph])
class TestOneValueInTwoSpellings:
    """Two rows whose values the assertion ID reads as one value agree. The
    settle rules, the conflicts and the writer compare the values as the ID
    does, and each row keeps its own text."""

    @staticmethod
    def facts(held, model, row, graph_of):
        scope = tuple((held.kind, held.value) for held in row.scope)
        return graph_of.of_projected(model, held).facts(
            row.subject, row.predicate, scope=scope
        )

    @pytest.mark.parametrize("scope", [[], PRODUCTION], ids=["unscoped", "scoped"])
    @pytest.mark.parametrize("value", ["tls 1.3", " TLS   1.3 ", "`TLS 1.3`"])
    def test_the_answer_and_the_row_that_it_repeats_are_settled(
        self, value, scope, graph_of
    ):
        rows = [
            TLS_13.model_copy(update={"scope": scope}),
            TLS_13.model_copy(update={"scope": scope, "value": "TLS 1.2"}),
        ]
        answer = FactAnswer(
            key=("", "", place_identity(rows[0]), "", "", ""), value=value
        )

        held, model = written(rows, [answer])

        assert held.superseded == [rows[1]]
        assert gate_codes(held, model) == set()
        facts = self.facts(held, model, rows[0], graph_of)
        assert [(row.value, row.settled, row.disputed) for row in facts.settled] == [
            ("TLS 1.3", True, False),
            (answer.value, True, False),
        ]
        assert graph_of.of_projected(model, held).conflicts() == ()

    def test_a_different_value_still_disagrees(self, graph_of):
        """A conflict gives each value once, in the text of its first row."""
        rows = [
            TLS_13.model_copy(update={"scope": PRODUCTION, **changed})
            for changed in (
                {"value": "TLS 1.3"},
                {"value": "tls 1.3", "origin": "reading"},
                {"value": "TLS 1.2"},
            )
        ]
        catalog = AssertionCatalog(subjects=SUBJECTS, entries=rows)

        graph = graph_of.of_projected(valid_model(), catalog)

        (conflict,) = graph.conflicts()
        assert conflict.values == ("TLS 1.2", "TLS 1.3")
        assert [row.disputed for row in graph.observations()] == [True] * 3

    @pytest.mark.parametrize(
        ("row", "other"),
        [
            (source_row(TOKEN, "credential-rotation", "rotated"), "Rotated"),
            (MEMBER, "boundary:Internal-Network"),
        ],
        ids=["term", "reference"],
    )
    def test_a_term_and_a_reference_compare_exactly(self, row, other, graph_of):
        rows = [row, row.model_copy(update={"value": other})]
        catalog = AssertionCatalog(subjects=SUBJECTS, entries=rows)

        graph = graph_of.of_projected(valid_model(), catalog)

        assert len({assertion_id(each) for each in rows}) == 2
        assert [each.disputed for each in graph.observations()] == [True, True]


class TestTheEquivalentPair:
    INTERNAL_ROW = source_row(WEB_APP, "internet-exposure", "internal")
    SILENT = INTERNAL_ROW.model_copy(update={"value": UNKNOWN, "reason": "silent"})
    ASIDE = INTERNAL_ROW.model_copy(
        update={"assessment": "unsupported", "assessor": "a reviewer"}
    )

    @staticmethod
    def answers_of(held):
        return [
            (entry.subject, entry.predicate, entry.value, entry.scope)
            for entry in held.entries
            if entry.origin == "answer"
        ]

    @pytest.mark.parametrize("graph_of", [RecordGraph, MemoryGraph])
    @pytest.mark.parametrize("rows", [[], [SILENT], [INTERNAL_ROW]])
    @pytest.mark.parametrize("value", ["internal", "internet-facing"])
    def test_an_exposure_answer_is_an_observation_of_the_predicate_fact(
        self, value, rows, graph_of
    ):
        held, model = written(rows, [attribute_answer(WEB_APP, "exposure", value)])

        assert self.answers_of(held) == [(WEB_APP, "internet-exposure", value, [])]
        assert gate_codes(held, model) == set()
        facts = graph_of.of_projected(model, held).facts(
            WEB_APP, "internet-exposure", scope=()
        )
        assert facts.state == "answered"
        assert {row.value for row in facts.settled} == {value}

    @pytest.mark.parametrize("graph_of", [RecordGraph, MemoryGraph])
    def test_a_scoped_row_does_not_take_the_answer(self, graph_of):
        scoped = self.SILENT.model_copy(update={"scope": BACKUPS})

        held, model = written(
            [scoped], [attribute_answer(WEB_APP, "exposure", "internal")]
        )

        assert held.superseded == []
        facts = graph_of.of_projected(model, held).facts(
            WEB_APP, "internet-exposure", scope=()
        )
        assert [row.value for row in facts.observations] == ["internal"]
        assert [row.value for row in held.entries if row.scope] == [UNKNOWN]

    def test_a_row_set_aside_that_repeats_the_answer_stays_live(self):
        """The rows of one assertion ID are superseded all or none, and the
        answer row is live."""
        held, model = written(
            [self.ASIDE], [attribute_answer(WEB_APP, "exposure", "internal")]
        )

        assert held.superseded == []
        assert gate_codes(held, model) == set()

    @pytest.mark.parametrize("rows", [[], [SILENT], [INTERNAL_ROW], [ASIDE]])
    @pytest.mark.parametrize("value", ["internal", "internet-facing"])
    def test_i_do_not_know_takes_back_the_row_of_the_earlier_answer(self, value, rows):
        """The row of the earlier answer goes, and each row of a Source is back
        in the entries, a row that repeats the earlier answer among them."""
        first, _ = written(rows, [attribute_answer(WEB_APP, "exposure", value)])

        held, model = saved(first, [attribute_answer(WEB_APP, "exposure", UNKNOWN)])

        assert (held.entries, held.superseded) == (rows, [])
        assert gate_codes(held, model) == set()

    def test_a_revision_replaces_the_row_and_the_same_save_keeps_it(self):
        first, _ = written(
            [self.INTERNAL_ROW], [attribute_answer(WEB_APP, "exposure", "internal")]
        )
        revision = [attribute_answer(WEB_APP, "exposure", "internet-facing")]

        revised, _ = saved(first, revision)
        again, _ = saved(revised, revision)

        assert [entry.value for entry in revised.entries] == ["internet-facing"]
        assert revised.superseded == [self.INTERNAL_ROW]
        assert again == revised

    def test_an_exposure_answer_supersedes_an_open_internet_exposure_row(self):
        """The answer is at the place of the predicate fact too (the
        maintainer's decision 3 of 2026-12-26 on #2990)."""
        answer = attribute_answer(WEB_APP, "exposure", "internal")

        held, model = written([self.SILENT], [answer])

        assert superseded_of(held) == {assertion_id(self.SILENT): True}
        assert "superseded-without-answer" not in gate_codes(held, model)

    def test_another_attribute_keeps_its_open_row(self):
        silent = OAUTH.model_copy(update={"value": UNKNOWN, "reason": "silent"})
        answer = attribute_answer(LOGIN, "authentication", "OAuth")

        held, _ = written([silent], [answer])

        assert superseded_of(held) == {assertion_id(silent): False}


class TestAnAssertionAnswerRevisedToIDoNotKnow:
    """The answer "I don't know" to a place writes no row, and it takes back
    the row that an earlier answer wrote there."""

    ROWS = (LIFETIME, LIFETIME.model_copy(update={"value": "90 days"}))

    @staticmethod
    def reply(value):
        return FactAnswer(
            key=("", "", place_identity(LIFETIME), "", "", ""), value=value
        )

    @pytest.mark.parametrize("value", ["30 days", "30 DAYS", "one hour"])
    @pytest.mark.parametrize(
        "rows",
        [ROWS, [LIFETIME.model_copy(update={"value": UNKNOWN, "reason": "silent"})]],
        ids=["disputed", "silent"],
    )
    def test_each_row_of_a_source_is_back(self, rows, value):
        first, _ = written(rows, [self.reply(value)])

        held, model = saved(first, [self.reply(UNKNOWN)])

        assert held.superseded == []
        assert sorted(map(assertion_id, held.entries)) == sorted(
            map(assertion_id, rows)
        )
        assert all(entry.origin != "answer" for entry in held.entries)
        assert gate_codes(held, model) == set()
        assert saved(held, [self.reply(UNKNOWN)])[0] == held

    def test_the_row_of_a_link_answer_at_the_place_stays(self):
        """A link answer of the same save wrote the row."""
        link = Assertion(
            subject="principal:clerk",
            predicate="represented-by",
            value=WEB_APP,
            basis="stated",
            origin="answer",
            support=[span("web app")],
        )
        subjects = [
            *SUBJECTS,
            Subject(id=link.subject, type="principal", label="clerk"),
        ]
        unsure = FactAnswer(
            key=("", "", place_identity(link), "", "", ""), value=UNKNOWN
        )

        held, _, _ = fact_rows(
            AssertionCatalog(subjects=subjects, entries=[link]),
            valid_model(),
            [unsure],
            [span(UNKNOWN)],
            [link],
        )

        assert held.entries == [link]


class TestTheAnsweredField:
    def test_the_answered_model_names_each_known_attribute_answer(self):
        known = attribute_answer(LOGIN, "authentication", "mutual TLS")
        unsure = attribute_answer(LOGIN, "encryption_in_transit", UNKNOWN)

        model = answered_model(valid_model(), [known, unsure])

        assert answered_places(model) == {(LOGIN, "authentication")}
        assert answered_model(model, [known]).answered == model.answered

    def test_a_model_with_no_answer_keeps_its_bytes(self):
        model = valid_model()

        assert "answered" not in model.model_dump(mode="json")
        assert answered_model(model, []).model_dump_json() == model.model_dump_json()

    @pytest.mark.parametrize(
        ("element_id", "attribute"),
        [("process:ghost", "exposure"), (WEB_APP, "authentication")],
    )
    def test_the_gate_refuses_a_pair_the_model_does_not_hold(
        self, element_id, attribute
    ):
        model = valid_model().model_copy(
            update={
                "answered": [
                    AnsweredAttribute(element_id=element_id, attribute=attribute)
                ]
            }
        )

        assert [(issue.code, issue.field) for issue in validate(model)] == [
            ("invalid-reference", "answered")
        ]

    def test_the_typed_graph_gives_the_projection_the_status_answered(self):
        answer = attribute_answer(LOGIN, "authentication", "mutual TLS")

        held, model = written([OAUTH], [answer])

        graph = RecordGraph.of_extracted(model, held)
        found = graph.attribute(LOGIN, "authentication").projection
        assert found is not None
        assert found.status == "answered"


class TestTheGate:
    def test_a_row_behind_an_attribute_that_no_answer_settled_is_refused(self):
        catalog = AssertionCatalog(subjects=SUBJECTS, superseded=[OAUTH])

        assert "superseded-without-answer" in gate_codes(catalog, valid_model())

    def test_a_scoped_row_behind_an_answered_attribute_is_refused(self):
        """A scoped row is not behind the attribute."""
        scoped = OAUTH.model_copy(update={"scope": BACKUPS})
        catalog = AssertionCatalog(subjects=SUBJECTS, superseded=[scoped])
        model = answered_model(
            valid_model(), [attribute_answer(LOGIN, "authentication", ABSENT)]
        )

        assert "superseded-without-answer" in gate_codes(catalog, model)

    def test_an_answer_row_is_refused(self):
        """No answer supersedes an answer."""
        model = answered_model(
            valid_model(), [attribute_answer(LOGIN, "authentication", ABSENT)]
        )
        answer_row = OAUTH.model_copy(
            update={"origin": "answer", "basis": "stated", "support": [span("x")]}
        )
        catalog = AssertionCatalog(subjects=SUBJECTS, superseded=[answer_row])

        assert "superseded-without-answer" in gate_codes(catalog, model)

    def test_a_row_whose_id_is_in_the_entries_is_refused_with_its_live_rows(self):
        """The rows of one assertion ID are superseded all or none, so the
        gate removes the rows of the ID from both lists."""
        model = answered_model(
            valid_model(), [attribute_answer(LOGIN, "authentication", ABSENT)]
        )
        twin = OAUTH.model_copy(update={"origin": "reading"})
        catalog = AssertionCatalog(
            subjects=SUBJECTS, entries=[twin], superseded=[OAUTH]
        )

        record = AssertionRecord.over(catalog, model, {}, proposed=2, sections=())

        assert "superseded-without-answer" in gate_codes(catalog, model)
        assert (record.catalog.entries, record.catalog.superseded) == ([], [])

    def test_a_premise_can_be_a_superseded_row(self):
        """A superseded row keeps its value, so an inferred row that rests
        on it names an assertion of the catalog."""
        model = answered_model(
            valid_model(), [attribute_answer(LOGIN, "authentication", ABSENT)]
        )
        inferred = MEMBER.model_copy(update={"premises": [assertion_id(OAUTH)]})
        catalog = AssertionCatalog(
            subjects=SUBJECTS, entries=[inferred], superseded=[OAUTH]
        )

        assert gate_codes(catalog, model) == set()

    def test_a_row_that_an_answer_supersedes_is_accepted(self):
        model = answered_model(
            valid_model(), [attribute_answer(LOGIN, "authentication", ABSENT)]
        )
        catalog = AssertionCatalog(subjects=SUBJECTS, superseded=[OAUTH])

        assert gate_codes(catalog, model) == set()


#: An attribute answer that states no value.
UNSURE = (LOGIN, "authentication", "", "", "", "")


def test_the_field_names_each_attribute_whose_answer_has_a_rung():
    """``answered`` and ``AnswerState.fact_origin`` state two facts: which
    attribute an answer settled, and which rung each held answer comes from.
    Each attribute that the field names has a rung, and each held attribute
    answer that states a value is in the field."""
    state = waiting(
        controls=(_copied(ENCRYPTED),),
        carried_in=AnswerSet(facts=(FactAnswer(key=TLS_KEY, value="TLS 1.3"),)),
        answers=AnswerSet(facts=(FactAnswer(key=UNSURE, value=UNKNOWN),)),
    )

    model = answered_model(valid_model(), state.held.facts)

    assert answered_places(model) == {DB_KEY[:2], TLS_KEY[:2]}
    for element_id, attribute in answered_places(model):
        assert state.fact_origin((element_id, attribute, "", "", "", "")) is not None
    assert state.fact_origin(UNSURE) is not None


def test_the_rows_of_one_assertion_id_are_superseded_all_or_none():
    """Two origins state one value at a disputed place, and a reviewer set
    one row aside. The live row keeps the ID in the entries, so the gate
    accepts each superseded row and removes no row."""
    oauth = OAUTH.model_copy(update={"scope": BACKUPS, "origin": "reading"})
    aside = OAUTH.model_copy(
        update={"scope": BACKUPS, "assessment": "unsupported", "assessor": "a reviewer"}
    )
    none = OAUTH.model_copy(update={"scope": BACKUPS, "value": ABSENT})
    answer = FactAnswer(
        key=("", "", place_identity(none), "", "", ""), value="mutual TLS"
    )

    held, model = written([oauth, aside, none], [answer])

    assert held.entries[:2] == [oauth, aside]
    assert held.superseded == [none]
    assert "superseded-without-answer" not in gate_codes(held, model)


@pytest.mark.parametrize("graph_of", [RecordGraph, MemoryGraph])
@pytest.mark.parametrize(
    ("value", "counted"),
    [("none", 1), ("mutual TLS", 2)],
    ids=["a superseded row", "a kept row"],
)
def test_the_count_that_a_lane_reads_is_the_count_of_the_disclosure(
    value, counted, graph_of
):
    """The preparation and the disclosure count the entries of the catalog.
    A superseded row does not count, and a kept row counts. The disclosure
    reads the observations of the typed graph, and each implementation of the
    graph gives the same count."""
    held, model = written(
        [OAUTH, TLS_13], [attribute_answer(LOGIN, "authentication", value)]
    )
    record = AssertionRecord(proposed=2, catalog=held)

    inputs, *_ = preparation_inputs(model.model_dump(mode="json"), record)

    assert inputs.record is not None
    assert inputs.record.counted == counted
    assert assertion_disclosure(graph_of.of_projected(model, held)).startswith(
        f"Source-backed assertions: {counted};"
    )


def test_a_report_with_a_superseded_row_and_an_answered_attribute_loads():
    """The load checks of a Report read the embedded catalog with its
    superseded row and the embedded model with ``answered``."""
    report = resume(
        checkpoint([tls()]),
        [answer("encryption_in_transit", "none")],
        given=SOURCES,
    )

    assert report.assertions.catalog.superseded
    assert report.system_model.answered
    assert self_contained_issues(report) == []
    assert Report.model_validate_json(report.model_dump_json()) == report


def test_a_revised_answer_that_supersedes_no_row_brings_the_row_back():
    """In a resumed job, an answer replaces the earlier answer to its key. A
    revised answer that no longer supersedes a row of a Source brings the row
    back to the rows of the catalog."""
    earlier = answer("encryption_in_transit", "none")
    first = resume(checkpoint([tls()]), [earlier], given=SOURCES)
    revised = answer("encryption_in_transit", "TLS 1.2")

    second = resume(
        Checkpoint(system_model=first.system_model, assertions=first.assertions),
        [revised],
        earlier=[earlier],
        given=SOURCES,
    )

    assert [entry.value for entry in first.assertions.catalog.superseded] == ["TLS"]
    rows = [e for e in second.assertions.catalog.entries if e.origin != "answer"]
    assert [entry.value for entry in rows] == ["TLS"]
    assert second.assertions.catalog.superseded == []


def test_a_superseded_row_is_in_no_reader_of_the_entries():
    """The row leaves the entries with its value, so the typed graph gives
    no observation of it, and a catalog with no superseded row keeps its
    bytes."""
    held, model = written([OAUTH], [attribute_answer(LOGIN, "authentication", "none")])

    assert held.superseded == [OAUTH]
    assert RecordGraph.of_projected(model, held).observations(assertion_id(OAUTH)) == ()
    plain = AssertionCatalog(subjects=SUBJECTS, entries=[OAUTH])
    assert "superseded" not in plain.model_dump(mode="json")
    assert AssertionCatalog.model_validate_json(held.model_dump_json()) == held


def test_a_retraction_keeps_the_superseded_rows_that_it_does_not_name():
    """``without`` drops each named row from both lists of the catalog, as the
    rows of one assertion ID are superseded all or none, and keeps each other
    row of both lists."""
    catalog = AssertionCatalog(
        subjects=SUBJECTS, entries=[TLS_13, MEMBER], superseded=[OAUTH]
    )

    kept = without(catalog, ())

    assert (kept.entries, kept.superseded) == ([TLS_13, MEMBER], [OAUTH])
    assert without(catalog, [assertion_id(OAUTH)]).superseded == []
    assert without(catalog, [assertion_id(TLS_13)]).superseded == [OAUTH]
