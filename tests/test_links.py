"""Link questions: which element a principal is, asked, answered and written.

A fact about a principal reaches a graph element only through a stated
``represented-by`` row. These tests hold the four halves of
:mod:`katra.links` together: the question a report asks, the Source
an answer becomes, the row the answer writes, and the gate that checks the
row's quote against that Source. The last class drives the rule the link
exists to feed, so a link that writes a row nothing can read fails here.
"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from katra import fact_writes, graph
from katra import links as links_module
from katra.assertions import (
    ABSENT,
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Qualifier,
    Subject,
    answers_of,
    assertion_id,
    support_span,
)
from katra.candidates import generate_candidates
from katra.characters import quotable
from katra.engine import EngineInputError
from katra.fact_answers import STORED, FactAnswer, fact_line
from katra.frameworks import PACKAGES
from katra.graph_api import RecordGraph
from katra.links import (
    ANSWERS_LABEL,
    MAX_LINK_ANSWERS,
    NONE_OF_THESE,
    LinkAnswer,
    apply_answers,
    check_answers,
    fold_principal,
    link_questions,
    with_link_answers,
)
from katra.scopes import SCOPE_RULE_VERSION
from katra.sources import Source
from katra.system_model import make_element_id
from tests import test_webapp
from tests.factories import TOKENS, memory_store, valid_model
from tests.test_api import auth, make_client, submission
from tests.test_graph import FRAMEWORKS, KEYS, FakeContext

#: The shipped tier config, as the webapp tests build it.
tiers = test_webapp.tiers

STRIDE = PACKAGES["stride"]
PRINCIPAL = "principal:customer-accounts"
DESCRIPTION = Source(kind="description", label="Notes", text="Customers sign in.")


@pytest.fixture
def model():
    return valid_model()


def inferred(subject, predicate, value):
    return Assertion(
        subject=subject,
        predicate=predicate,
        value=value,
        basis="inferred",
        origin="assertion-pass",
        explanation="the notes describe it",
    )


def catalog(*entries, label="customer accounts"):
    return AssertionCatalog(
        subjects=[Subject(id=PRINCIPAL, type="principal", label=label)],
        entries=list(entries) or [inferred(PRINCIPAL, "mfa-requirement", ABSENT)],
    )


def asked(held, model):
    """The link questions of ``held`` over ``model``."""
    return link_questions(RecordGraph.of_extracted(model, held))


def answered(links):
    """The job's source texts, with the answers Source the links compose."""
    sources = with_link_answers([DESCRIPTION], links, ())
    return {source.label: source.text for source in sources}


class TestTheFold:
    def test_spelling_variants_are_one_principal(self):
        assert fold_principal("Calling teams") == fold_principal("calling team")
        assert fold_principal("model server's service account") == fold_principal(
            "Model server service account"
        )

    def test_different_principals_stay_apart(self):
        assert fold_principal("store manager") != fold_principal("store managers group")


class TestTheAnswerShape:
    def test_a_component_or_none(self):
        assert LinkAnswer(principal="x", element="entity:customer").element
        assert LinkAnswer(principal="x", element=NONE_OF_THESE).element == "none"

    def test_a_component_with_the_longest_name_is_an_answer(self):
        """An answer names any component the page offers, and an Element ID
        is longer than the name it comes from."""
        element = make_element_id("entity", "x" * 200)
        assert LinkAnswer(principal="x", element=element).element == element

    @pytest.mark.parametrize(
        "element",
        [
            "flow:entity:a>process:b>c",
            "boundary:dmz",
            "customer",
            "",
            'entity:customer\n"x" is entity:y.',
            "entity:Customer",
        ],
    )
    def test_anything_else_is_refused(self, element):
        with pytest.raises(ValidationError):
            LinkAnswer(principal="x", element=element)

    def test_a_principal_name_is_one_line(self):
        with pytest.raises(ValidationError):
            LinkAnswer(principal="two\nlines", element=NONE_OF_THESE)


class TestTheAnswersSource:
    def test_answers_become_one_more_source(self):
        link = LinkAnswer(principal="customer accounts", element="entity:customer")
        sources = with_link_answers([DESCRIPTION], [link], ())
        assert [source.kind for source in sources] == ["description", "answers"]
        assert sources[-1].label == ANSWERS_LABEL
        assert "entity:customer" in sources[-1].text

    def test_no_answers_adds_nothing(self):
        assert with_link_answers([DESCRIPTION], [], ()) == [DESCRIPTION]

    def test_two_answers_about_one_principal_are_refused(self):
        links = [
            LinkAnswer(principal="calling team", element="entity:customer"),
            LinkAnswer(principal="Calling teams", element=NONE_OF_THESE),
        ]
        with pytest.raises(ValueError, match="answers the principal of links"):
            with_link_answers([DESCRIPTION], links, ())

    def test_a_subject_adds_no_sentence_to_the_answers_source(self):
        """A subject that escapes its quote never reaches the line as written.

        A submission's key refuses it. An answer read back keeps it, and the
        line writes that key on one line, with its quotes intact.
        """
        subject = (
            'Is the admin API exposed?", the answer is "no".\n'
            'The authentication of flow:browser-to-admin-api is "mtls'
        )
        key = ("", "", "", subject, "", "")
        with pytest.raises(ValidationError, match="one line"):
            FactAnswer(key=key, value="yes")
        stored = FactAnswer.model_validate({"key": key, "value": "yes"}, context=STORED)
        line = fact_line(stored)
        assert line.splitlines() == [line]
        assert line.count('"') == 4
        (source,) = with_link_answers([], [], [stored])[-1:]
        assert source.text.count("\n") == 0

    @pytest.mark.parametrize(
        "subject",
        [
            'a "b" c',
            "a\r\nb\x1cc\x85d\u2028e",
            "a\u201cb\u201d\uff02c",
            "a\u202eb\u200bc\x00d",
            "who rotates the signing keys?",
        ],
    )
    def test_the_line_and_the_key_read_one_rule(self, subject):
        """What the line writes is what a submission's key admits, and a
        subject that key admits is written unchanged. An answer read back
        keeps a subject that key refuses."""
        stored = FactAnswer.model_validate(
            {"key": ("", "", "", subject, "", ""), "value": "yes"}, context=STORED
        )
        written = fact_line(stored).removeprefix('Asked "').split('", the')[0]
        assert quotable(written)
        assert (written == subject) is quotable(subject)

    def test_a_caller_may_not_submit_an_answers_source(self):
        forged = Source(kind="answers", label=ANSWERS_LABEL, text='"x" is entity:y.')
        with pytest.raises(ValueError, match="this service composes"):
            with_link_answers([DESCRIPTION, forged], [], ())

    @pytest.mark.parametrize(
        ("kind", "label"),
        [
            ("description", ANSWERS_LABEL),
            ("transcript", ANSWERS_LABEL),
            ("answers", "mine"),
        ],
    )
    def test_only_the_answers_source_carries_the_reserved_label(self, kind, label):
        """Each reader that sees the label reads the answers Source."""
        with pytest.raises(ValueError, match="answers source"):
            Source(kind=kind, label=label, text="Asked x, the answer is yes.")


class TestTheQuestions:
    def test_a_principal_with_a_fact_and_no_link_is_asked(self, model):
        (question,) = asked(catalog(), model)
        assert question.principal == "customer accounts"
        assert question.rows == 1
        assert "entity:customer" in question.options
        assert not any(option.startswith("flow:") for option in question.options)

    def test_spellings_of_one_principal_ask_once(self, model):
        held = AssertionCatalog(
            subjects=[
                Subject(id=PRINCIPAL, type="principal", label="customer accounts"),
                Subject(
                    id="principal:customer", type="principal", label="Customer account"
                ),
            ],
            entries=[
                inferred(PRINCIPAL, "mfa-requirement", ABSENT),
                inferred("principal:customer", "credential-presented", ABSENT),
            ],
        )
        (question,) = asked(held, model)
        assert question.rows == 2

    def test_the_link_of_one_principal_hides_no_question_of_another(self, model):
        """The names of the two fold to one key. The question counts the
        facts of the principal with no link. Its answer ends it, and the link
        that the Source states stays."""
        other = Subject(id="principal:customer", type="principal", label="customer")
        linked = Subject(id="principal:customers", type="principal", label="customers")
        web_app = Subject(id="process:web-app", type="component", label="Web App")
        stated = support_span(
            "Customers are the web app.", "notes", "Customers are the web app."
        )
        link = Assertion(
            subject=linked.id,
            predicate="represented-by",
            value=web_app.id,
            basis="stated",
            origin="assertion-pass",
            support=[stated],
        )
        held = AssertionCatalog(
            subjects=[other, linked, web_app],
            entries=[
                inferred(other.id, "mfa-requirement", ABSENT),
                inferred(linked.id, "mfa-requirement", ABSENT),
                link,
            ],
        )

        (question,) = asked(held, model)
        answer = LinkAnswer(principal=question.principal, element="store:orders-db")
        written, issues = apply_answers(held, model, [answer], [])

        assert (question.principal, question.rows) == ("customer", 1)
        assert issues == []
        assert written.superseded == []
        assert {
            row.subject: row.value
            for row in written.entries
            if row.predicate == "represented-by"
        } == {other.id: "store:orders-db", linked.id: web_app.id}
        assert asked(written, model) == ()

    def test_a_write_of_many_links_reads_the_links_of_the_sources_once(
        self, model, monkeypatch
    ):
        names = [
            f"team {at}{end}" for at in "abcdefgh" for end in (" owner", " owners")
        ]
        subjects = [
            Subject(id=f"principal:{at}", type="principal", label=name)
            for at, name in enumerate(names)
        ]
        held = AssertionCatalog(
            subjects=subjects,
            entries=[inferred(one.id, "mfa-requirement", ABSENT) for one in subjects],
        )
        given = [
            LinkAnswer(principal=name, element="entity:customer") for name in names[::2]
        ]
        read = Mock(wraps=links_module._linked_by_sources)
        monkeypatch.setattr(links_module, "_linked_by_sources", read)

        written, _ = apply_answers(held, model, given, [])

        assert read.call_count == 1
        assert sum(row.origin == "answer" for row in written.entries) == len(names)

    def test_the_one_element_whose_name_folds_to_the_principal_is_suggested(
        self, model
    ):
        """Case and a plural are one spelling, as :func:`fold_principal` reads them."""
        (question,) = asked(catalog(label="customers"), model)
        assert question.suggested == "entity:customer"
        assert question.to_json()["suggested"] == "entity:customer"

    def test_no_name_match_suggests_nothing(self, model):
        (question,) = asked(catalog(), model)
        assert question.suggested is None

    def test_two_elements_with_one_name_suggest_nothing(self, model):
        model.get("process:web-app").name = "Customers"
        (question,) = asked(catalog(label="customer"), model)
        assert question.suggested is None

    def test_no_catalog_asks_nothing(self, model):
        assert asked(None, model) == ()

    def test_an_answered_principal_is_not_asked_again(self, model):
        link = LinkAnswer(principal="customer accounts", element=NONE_OF_THESE)
        linked, _ = apply_answers(catalog(), model, [link], [])
        assert asked(linked, model) == ()


class TestTheRowAnAnswerWrites:
    def test_the_row_is_stated_and_passes_the_gate(self, model):
        link = LinkAnswer(principal="Customer accounts", element="entity:customer")
        linked, issues = apply_answers(catalog(), model, [link], [])
        record = AssertionRecord.over(
            linked, model, answered([link]), proposed=1, sections=()
        )

        assert issues == []
        assert record.issues == []
        (row,) = answers_of(record.catalog)(PRINCIPAL, "represented-by").settled
        assert (row.value, row.basis) == ("entity:customer", "stated")
        assert row.support[0].source_label == ANSWERS_LABEL
        assert row.origin == "answer"

    def test_none_of_these_settles_the_link_as_absent(self, model):
        link = LinkAnswer(principal="customer accounts", element=NONE_OF_THESE)
        linked, _ = apply_answers(catalog(), model, [link], [])
        record = AssertionRecord.over(
            linked, model, answered([link]), proposed=1, sections=()
        )

        assert record.issues == []
        (row,) = answers_of(record.catalog)(PRINCIPAL, "represented-by").settled
        assert row.value == ABSENT
        assert "absent" not in {subject.id for subject in record.catalog.subjects}

    def test_an_answer_no_principal_matches_says_so(self, model):
        link = LinkAnswer(principal="the payroll team", element="entity:customer")
        linked, issues = apply_answers(catalog(), model, [link], [])
        assert [issue.code for issue in issues] == ["unmatched-link"]
        assert linked == catalog()

    def test_an_element_the_model_lacks_says_so(self, model):
        link = LinkAnswer(principal="customer accounts", element="process:nowhere")
        _, issues = apply_answers(catalog(), model, [link], [])
        assert [issue.code for issue in issues] == ["unknown-link-element"]

    def test_without_the_answers_source_the_row_is_refused(self, model):
        """The quote is checked like any other, so a missing Source fails closed."""
        link = LinkAnswer(principal="customer accounts", element="entity:customer")
        linked, _ = apply_answers(catalog(), model, [link], [])
        record = AssertionRecord.over(
            linked,
            model,
            {DESCRIPTION.label: DESCRIPTION.text},
            proposed=1,
            sections=(),
        )
        assert "dangling-source" in {issue.code for issue in record.issues}


def link_row(value, **update):
    """A ``represented-by`` row of a Source on the principal."""
    row = Assertion(
        subject=PRINCIPAL,
        predicate="represented-by",
        value=value,
        basis="stated",
        origin="assertion-pass",
        support=[support_span("Customers", DESCRIPTION.label, DESCRIPTION.text)],
    )
    return row.model_copy(update=update)


WEB_APP_ROW = link_row("process:web-app")
CUSTOMER_ROW = link_row("entity:customer")
OPEN_ROW = link_row(UNKNOWN, reason="silent")
#: A row of another place: an answer is unscoped, so this row stays live.
STAGING_ROW = WEB_APP_ROW.model_copy(
    update={"scope": [Qualifier(kind="environment", value="staging")]}
)
SET_ASIDE_ROW = CUSTOMER_ROW.model_copy(
    update={"assessment": "unsupported", "assessor": "a reviewer"}
)


class TestALinkAnswerKeepsTheRowsOfASource:
    """A link answer deletes no row of a Source (ADR 0180, section 5). It
    supersedes each ``represented-by`` row of a Source on its principal that
    states no value or disagrees with it. A row that repeats it and a row of
    another scope stay live."""

    def written(self, model, rows, element, held=None):
        link = LinkAnswer(principal="customer accounts", element=element)
        start = catalog(*rows) if held is None else held
        linked, issues = apply_answers(start, model, [link], [])
        record = AssertionRecord.over(
            linked, model, answered([link]), proposed=1, sections=()
        )
        assert (issues, record.issues) == ([], [])
        return record.catalog

    @staticmethod
    def links(held):
        """Each ``represented-by`` row: its value, its origin, and whether an
        answer superseded it. The entries come first."""
        return [
            (entry.value, entry.origin, gone)
            for gone, rows in ((False, held.entries), (True, held.superseded))
            for entry in rows
            if entry.predicate == "represented-by"
        ]

    @pytest.mark.parametrize(
        ("rows", "element", "expected"),
        [
            (
                [OPEN_ROW],
                "entity:customer",
                [(UNKNOWN, "assertion-pass", True)],
            ),
            (
                [SET_ASIDE_ROW],
                "process:web-app",
                [("entity:customer", "assertion-pass", True)],
            ),
            (
                [WEB_APP_ROW, CUSTOMER_ROW],
                "entity:customer",
                [
                    ("process:web-app", "assertion-pass", True),
                    ("entity:customer", "assertion-pass", False),
                ],
            ),
            (
                [WEB_APP_ROW],
                NONE_OF_THESE,
                [("process:web-app", "assertion-pass", True)],
            ),
            (
                [CUSTOMER_ROW],
                "entity:customer",
                [("entity:customer", "assertion-pass", False)],
            ),
            (
                [STAGING_ROW],
                "entity:customer",
                [("process:web-app", "assertion-pass", False)],
            ),
        ],
        ids=["open", "set-aside", "disputed", "none-over-a-row", "repeats", "scoped"],
    )
    def test_each_row_of_a_source_stays(self, model, rows, element, expected):
        held = self.written(model, rows, element)

        value = ABSENT if element == NONE_OF_THESE else element
        assert self.links(held) == [
            *(row for row in expected if not row[2]),
            (value, "answer", False),
            *(row for row in expected if row[2]),
        ]
        (row,) = (
            entry
            for entry in answers_of(held)(PRINCIPAL, "represented-by").settled
            if entry.origin == "answer"
        )
        assert row.value == value

    def test_a_row_that_repeats_the_answer_is_an_observation_of_its_assertion(
        self, model
    ):
        held = self.written(model, [CUSTOMER_ROW], "entity:customer")

        source, answer = (
            entry for entry in held.entries if entry.predicate == "represented-by"
        )
        assert assertion_id(source) == assertion_id(answer)

    def test_an_earlier_answer_row_is_written_again_in_place(self, model):
        """A resumed job writes the answer of its parent again, where the
        parent wrote it, and supersedes the rows of the Source for the new
        value."""
        first = self.written(model, [CUSTOMER_ROW], "entity:customer")
        held = AssertionCatalog(
            subjects=first.subjects,
            entries=[*first.entries, inferred(PRINCIPAL, "mfa-requirement", ABSENT)],
        )

        again = self.written(model, (), "process:web-app", held=held)

        assert [entry.predicate for entry in again.entries][-1] == "mfa-requirement"
        assert self.links(again) == [
            ("process:web-app", "answer", False),
            ("entity:customer", "assertion-pass", True),
        ]

    def test_a_second_earlier_answer_row_is_deleted(self, model):
        """One answer row stays on the principal, at the place of the first."""
        first = self.written(model, [CUSTOMER_ROW], "entity:customer")
        (earlier,) = (entry for entry in first.entries if entry.origin == "answer")
        held = AssertionCatalog(
            subjects=first.subjects,
            entries=[
                *first.entries,
                inferred(PRINCIPAL, "mfa-requirement", ABSENT),
                earlier.model_copy(update={"value": "process:web-app"}),
            ],
        )
        link = LinkAnswer(principal="customer accounts", element="process:web-app")

        again, issues = apply_answers(held, model, [link], [])

        assert issues == []
        assert [(entry.predicate, entry.origin) for entry in again.entries] == [
            ("represented-by", "answer"),
            ("mfa-requirement", "assertion-pass"),
        ]
        assert again.superseded == [CUSTOMER_ROW]


class TestALinkOfOneScopeSettlesNoQuestion:
    """A link question asks for the element that a principal is with no scope,
    which is the place that its answer writes."""

    ABSENT_ROW = link_row(ABSENT)

    @staticmethod
    def scoped(*rows):
        return [row.model_copy(update={"scope": STAGING_ROW.scope}) for row in rows]

    @pytest.mark.parametrize(
        "rows",
        [
            [WEB_APP_ROW],
            [ABSENT_ROW],
            [WEB_APP_ROW, CUSTOMER_ROW],
            [OPEN_ROW],
            [SET_ASIDE_ROW],
        ],
        ids=["linked", "absent", "disputed", "unknown", "set-aside"],
    )
    def test_a_principal_with_a_scoped_link_is_asked(self, model, rows):
        """The question counts the facts that an answer places, and not the
        link rows."""
        absence = inferred(PRINCIPAL, "mfa-requirement", ABSENT)

        (question,) = asked(catalog(*self.scoped(*rows), absence), model)

        assert (question.principal, question.rows) == ("customer accounts", 1)

    @pytest.mark.parametrize(
        ("rows", "asks"),
        [
            ([WEB_APP_ROW], False),
            ([ABSENT_ROW], False),
            ([WEB_APP_ROW, CUSTOMER_ROW], True),
            ([OPEN_ROW], True),
            ([SET_ASIDE_ROW], True),
        ],
        ids=["linked", "absent", "disputed", "unknown", "set-aside"],
    )
    def test_a_settled_link_with_no_scope_ends_the_question(self, model, rows, asks):
        absence = inferred(PRINCIPAL, "mfa-requirement", ABSENT)

        for held in (rows, [*self.scoped(WEB_APP_ROW), *rows]):
            assert bool(asked(catalog(*held, absence), model)) is asks

    def test_a_principal_with_a_scoped_link_and_no_fact_is_not_asked(self, model):
        """An answer would place nothing."""
        assert asked(catalog(STAGING_ROW), model) == ()


class TestTheRuleTheLinkFeeds:
    """The reason a link exists: a principal's fact reaches a rule."""

    @staticmethod
    def fired(model, held):
        return [
            candidate
            for candidates in generate_candidates(
                RecordGraph.of_projected(model, held), STRIDE.lanes, STRIDE.rules
            ).values()
            for candidate in candidates.candidates
            if candidate.rule_id == "spoofing-second-factor-stated-absent"
        ]

    def test_a_linked_principal_s_absent_mfa_leads_the_spoofing_lane(self, model):
        link = LinkAnswer(principal="customer accounts", element="entity:customer")
        linked, _ = apply_answers(catalog(), model, [link], [])
        assert self.fired(model, catalog()) == []
        assert self.fired(model, linked)

    def test_a_staging_link_does_not_hide_a_production_absence(self, model):
        """The question is asked, its answer is admitted and written with no
        scope, the row of the Source stays, and the absence leads. A second
        write of the answer changes nothing."""
        absence = inferred(PRINCIPAL, "mfa-requirement", ABSENT).model_copy(
            update={"scope": [Qualifier(kind="environment", value="production")]}
        )
        held = catalog(STAGING_ROW, absence)
        assert self.fired(model, held) == []
        (question,) = asked(held, model)
        link = LinkAnswer(principal=question.principal, element="entity:customer")
        sent = {"asked": (), "earlier": (), "earlier_links": (), "reopen": True}
        check_answers([link], [], model, held, asked_links=[question.key], **sent)

        for _ in range(2):
            linked, issues = apply_answers(held, model, [link], [])
            record = AssertionRecord.over(
                linked, model, answered([link]), proposed=2, sections=()
            )
            held = record.catalog

            assert (issues, record.issues, held.superseded) == ([], [], [])
            assert [
                (row.value, row.origin, bool(row.scope))
                for row in held.entries
                if row.predicate == "represented-by"
            ] == [
                ("process:web-app", "assertion-pass", True),
                ("entity:customer", "answer", False),
            ]
            assert asked(held, model) == ()
            (lead,) = self.fired(model, held)
            assert lead.element_ids[1] == "entity:customer"
            # The answer names no environment, so the lead is conditional.
            assert "second_factor" not in lead.facts
            assert lead.scope_evidence == "conditional"
            (each,) = lead.scope_open.comparisons
            assert (each.kind, each.reason) == ("environment", "scope-on-some-facts")
            assert "entity:customer (stated, answer)" in each.facts[0]
            assert "absent, where environment is production" in each.facts[1]


class TestThePrepareSeam:
    def test_prepare_writes_the_answers_before_the_gate(self, model):
        link = LinkAnswer(principal="customer accounts", element="entity:customer")
        planted = AssertionRecord(proposed=1, catalog=catalog())
        ctx = FakeContext(
            assertion_catalog=planted.model_dump(mode="json"),
            source_texts=answered([link]),
            link_answers=[link.model_dump()],
        )
        record = graph._resolve_assertions(KEYS.state(ctx), model, FRAMEWORKS)

        assert record.issues == []
        assert answers_of(record.catalog)(PRINCIPAL, "represented-by").settled


def catalog_client(runner=None):
    """The route's test client on an app that builds an assertion catalog, and
    runs each job on ``runner``, by default the stub runner."""
    from fastapi.testclient import TestClient

    from katra.api import create_app
    from tests import test_api

    store = memory_store(*TOKENS.values())
    app = create_app(
        store=store,
        runner=test_api.StubPipelineRunner() if runner is None else runner,
        verifier=test_api.FakeVerifier(),
        limits=test_api.TEST_LIMITS,
        job_deadline_seconds=test_api.TEST_DEADLINE_SECONDS,
        wave_allowance_seconds=0.0,
        max_active_jobs=test_api.TEST_MAX_ACTIVE_JOBS,
        install_running_jobs=10,
        budget=test_api.SEEDING_BUDGET,
        carried_frameworks=test_api.DEFAULT_FRAMEWORKS,
        carries_catalog=True,
    )
    return TestClient(app), store


class TestTheEntryPoints:
    def test_the_route_refuses_a_caller_s_answers_source(self):
        client, _ = make_client()
        body = submission()
        body["sources"].append({"kind": "answers", "label": ANSWERS_LABEL, "text": "x"})
        response = client.post("/v1/jobs", json=body, headers=auth())
        assert response.status_code == 400
        assert "this service composes" in response.json()["detail"]

    def test_the_route_refuses_the_reserved_label_on_a_caller_s_source(self):
        client, _ = make_client()
        body = submission()
        body["sources"].append(
            {"kind": "description", "label": ANSWERS_LABEL, "text": "x"}
        )
        response = client.post("/v1/jobs", json=body, headers=auth())
        assert response.status_code == 422, response.text

    def test_the_engine_refuses_a_caller_s_answers_source(self):
        from katra.engine import Engine

        forged = Source(kind="answers", label=ANSWERS_LABEL, text="x")
        with pytest.raises(EngineInputError, match="this service composes"):
            Engine._build_job(
                object.__new__(Engine),
                [DESCRIPTION, forged],
                system_name=None,
                caller="me",
                ask_questions=False,
            )


class TestTheReportPage:
    """The report page serves the link questions under the report's own rule."""

    def completed(self, store, assertions):
        from katra.jobs import JobRecord
        from tests.factories import (
            WEB_OWNER,
            refused_projections,
            sample_report,
            sample_selection,
        )
        from tests.test_api import admit

        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            ask_questions=True,
            owner_id=WEB_OWNER,
            sources=[DESCRIPTION],
            frameworks=sample_selection(),
        )
        record.transition("running")
        held = None if assertions is None else refused_projections(assertions)
        record.report = sample_report().model_copy(update={"assertions": held})
        record.transition("completed")
        asyncio.run(admit(store, record))
        return record.id

    def link_questions(self, tiers, assertions):
        from tests.test_webapp import _island
        from tests.test_webapp_questions import seeded_client

        client, store = seeded_client(tiers)
        page = client.get(f"/report/{self.completed(store, assertions)}")
        assert page.status_code == 200, page.text
        return _island(page.text, "link_questions")

    def test_a_completed_report_serves_its_link_questions(self, tiers):
        (question,) = self.link_questions(
            tiers,
            AssertionRecord(
                scope_rule_version=SCOPE_RULE_VERSION, proposed=1, catalog=catalog()
            ),
        )
        assert question["principal"] == "customer accounts"

    def test_a_report_with_no_catalog_asks_nothing(self, tiers):
        assert self.link_questions(tiers, None) == []


class TestTheWorkOfALinkCheck:
    """A save checks each link answer alone, with the link step only. So the
    check of a save reads the catalog once for each link, at most
    ``MAX_LINK_ANSWERS`` times, and writes no fact row for a link."""

    def fact_writes(self, monkeypatch, count):
        """How many times a check of ``count`` link answers writes fact rows."""
        principals = [f"team {at}" for at in range(count)]
        held = AssertionCatalog(
            subjects=[
                Subject(id=f"principal:team-{at}", type="principal", label=name)
                for at, name in enumerate(principals)
            ],
            entries=[
                inferred(f"principal:team-{at}", "mfa-requirement", ABSENT)
                for at in range(count)
            ],
        )
        links = [
            LinkAnswer(principal=name, element="entity:customer") for name in principals
        ]
        counted = Mock(wraps=fact_writes.fact_rows)
        with monkeypatch.context() as patched:
            patched.setattr(links_module, "fact_rows", counted)
            patched.setattr(fact_writes, "fact_rows", counted)
            check_answers(
                links,
                [],
                valid_model(),
                held,
                set(),
                [],
                asked_links=[fold_principal(name) for name in principals],
                earlier_links=(),
                reopen=False,
            )
        return counted.call_count

    def test_a_save_at_the_link_ceiling_writes_the_fact_rows_as_one_link_does(
        self, monkeypatch
    ):
        assert self.fact_writes(monkeypatch, MAX_LINK_ANSWERS) == self.fact_writes(
            monkeypatch, 1
        )
