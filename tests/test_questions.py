"""The open facts a report's findings rest on, asked and answered (#1225).

Held against real archived reports for the ranking, because the shapes that
matter — a finding waiting on several facts, a free-text subject, an open
assertion row — are the ones the critic writes. The answers are held against
the gate and against the real graph from ``prepare``.
"""

from __future__ import annotations

import asyncio

import pytest

from evals.harness.bundle import read_report
from katra import graph
from katra.analysis import CONTROL_ATTRIBUTES, control_state
from katra.answer_forms import (
    CONTROL_SUGGESTIONS,
    answer_choices,
    answer_form,
)
from katra.answer_sets import NO_ANSWERS, AnswerSet, SentAnswers
from katra.answer_state import question_set
from katra.assertions import (
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Quarantined,
    Subject,
    SupportSpan,
    assertion_id,
    support_span,
    writes_an_answer,
)
from katra.claims import FrameworkAnalysis, Ground, UnknownRef, Verdict
from katra.fact_answers import FactAnswer, fact_kind, merged_facts
from katra.fact_writes import answered_model, check_fact_answers
from katra.graph_api import RecordGraph
from katra.jobs import (
    Checkpoint,
    JobRecord,
    PipelineCompleted,
    Resumption,
)
from katra.links import (
    LinkAnswer,
    apply_answers,
    check_answers,
    link_questions,
    resumed_sources,
    with_link_answers,
)
from katra.open_facts import open_attribute
from katra.question_kinds import QUESTION_KINDS
from katra.questions import _by_band, fact_questions
from katra.report_conditions import conditions
from katra.sources import ANSWERS_LABEL, Source, text_digest
from katra.system_model import (
    DESCRIPTION_MAX_CHARS,
    ZONE_ATTRIBUTE,
    Assumption,
    control_from_text,
    control_text,
)
from tests import test_open_facts
from tests.factories import (
    DESCRIPTION_TEXT,
    adk_runner,
    sample_analysis,
    sample_selection,
    sample_threat,
    scripted_pipeline,
    severity,
    valid_model,
)
from tests.test_evals_follow_up_policies import key

DESCRIPTION = Source.description(DESCRIPTION_TEXT)

#: The archived reports and the fixture the open-facts tests read: one of each.
REPORTS = test_open_facts.REPORTS
report = test_open_facts.report


def ask(report):
    catalog = report.assertion_catalog
    return fact_questions(
        report.analyses, RecordGraph.of_extracted(report.system_model, catalog)
    )


class TestTheRanking:
    def test_answering_every_question_covers_every_waiting_finding(self, report):
        """A conditional finding waits on the open facts its grounds cite, and
        its verdict's.

        Only a conditional finding is counted, and an attribute the model
        states is not an open fact.
        """
        graph = RecordGraph.of_projected(report.system_model, report.assertion_catalog)

        def open_refs(refs):
            return [
                ref
                for ref in refs
                if fact_kind(ref.key) != "attribute"
                or open_attribute(graph, ref.element_id, ref.attribute)
            ]

        waiting = sum(
            1
            for block in report.analyses
            for claim in block.all_claims()
            if claim.verdict.status == "needs-info"
            and (
                open_refs(claim.unknown_grounds())
                or open_refs(claim.verdict.related_unknowns)
            )
        )
        questions = ask(report)
        assert questions[-1].covered_so_far == waiting if questions else waiting == 0

    def test_each_question_settles_at_least_as_many_as_the_last(self, report):
        settled = [question.covered_so_far for question in ask(report)]
        assert settled == sorted(settled)

    def test_the_first_question_completes_the_most_findings(self):
        """Ten findings need A, B and C together, nine need D alone (#1289).

        Asking the most cited fact first asks A and completes none.
        """
        waiting = {
            ("stride", f"T-{i}"): {key("A"), key("B"), key("C")} for i in range(10)
        }
        waiting.update({("stride", f"S-{i}"): {key("D")} for i in range(9)})

        order = _by_band(waiting, dict.fromkeys(waiting, 0), {})

        assert order[0] == key("D")
        assert order[1:] == [key("A"), key("B"), key("C")]

    def test_one_finding_in_a_higher_band_comes_before_many_below_it(self):
        """One critical finding before three low ones (#1289, design note A)."""
        waiting = {("stride", "C-1"): {key("X")}}
        waiting.update({("stride", f"L-{i}"): {key("Y")} for i in range(3)})
        band = {finding: 0 for finding in waiting} | {("stride", "C-1"): 3}

        assert _by_band(waiting, band, {}) == [key("X"), key("Y")]

    def test_with_nothing_to_complete_the_highest_band_s_facts_come_first(self):
        waiting = {
            ("stride", "low"): {key("A"), key("E")},
            ("stride", "high"): {key("B"), key("C")},
            ("stride", "also-high"): {key("B"), key("D")},
        }
        band = {("stride", "low"): 0, ("stride", "high"): 2, ("stride", "also-high"): 2}

        assert _by_band(waiting, band, {})[:1] == [key("B")]

    def test_the_nearest_finding_counts_only_the_facets_it_needs(self):
        """A finding that needs one facet of a four-facet kind is nearer than
        one that waits on a whole two-facet kind (ADR 0073, ADR 0112)."""
        limits = ("store:orders-db", "", "", "", "capacity-limits", "")
        audit = ("store:orders-db", "", "", "", "audit-evidence", "")
        waiting = {
            ("stride", "size"): {limits, key("A")},
            ("stride", "audit"): {audit, key("B")},
        }
        band = dict.fromkeys(waiting, 0)
        needed = {("stride", "size"): {limits: ("size",)}}

        every = set(_by_band(waiting, band, {})[:2])
        assert every == {audit, key("B")}, "a positive check: every facet"
        assert set(_by_band(waiting, band, needed)[:2]) == {limits, key("A")}

    def test_each_question_names_the_highest_band_that_waits_on_it(self, report):
        from katra.frameworks import PACKAGES

        bands = {
            f"{block.framework}/{claim.id}": PACKAGES[block.framework].rank(claim)
            for block in report.analyses
            for claim in block.all_claims()
        }
        for question in ask(report):
            waiting = [bands[finding] for finding in question.findings]
            expected = (
                max(waiting, key=lambda band: band.order).label if waiting else ""
            )
            assert question.band == expected

    def test_every_fact_is_asked_once(self, report):
        keys = [question.key for question in ask(report)]
        assert len(keys) == len(set(keys))


def flow_id():
    return valid_model().data_flows[0].id


def open_model():
    """The shared model with the facts these tests answer left open."""
    model = valid_model()
    model.data_flows[0].authentication = control_from_text("unknown")
    model.data_flows[0].encryption_in_transit = control_from_text("unknown")
    model.processes[0].exposure = "unknown"
    return model


class TestTheWaitingFindingsDecideTheOrder:
    """The findings that wait decide the order, and every question keeps its
    basis (ADR 0056, ``QA-2026-09-26-03-E35``)."""

    def rewritten(self, report):
        """The same drafts under a critic that confirmed every one of them."""
        blocks = []
        for block in report.analyses:
            claims = [
                claim.model_copy(
                    update={
                        "verdict": claim.verdict.model_copy(
                            update={"status": "confirmed", "related_unknowns": []}
                        )
                    }
                )
                for claim in block.claims
            ]
            blocks.append(block.model_copy(update={"claims": claims}))
        return report.model_copy(update={"analyses": blocks})

    def test_the_facts_a_finding_waits_on_come_before_the_rest(self, report):
        waits = [bool(q.findings) for q in ask(report)]
        assert waits == sorted(waits, reverse=True)

    def test_a_free_text_fact_is_only_ever_the_critic_s(self, report):
        assert all(q.basis == "critic" for q in ask(report) if q.kind == "subject")

    def test_a_question_s_basis_does_not_depend_on_its_place(self, report):
        grounded = {
            ref.key
            for block in report.analyses
            for claim in block.all_claims()
            for ref in claim.unknown_grounds()
        }
        for question in ask(report):
            assert (question.basis == "evidence") == (question.key in grounded)

    def test_a_confirmed_finding_still_asks_its_facts_and_counts_nowhere(self, report):
        """A confirmed finding waits on no answer (#1289 audit, point 4)."""
        confirmed = ask(self.rewritten(report))
        grounded = {q.key for q in ask(report) if q.basis == "evidence"}
        assert grounded <= {q.key for q in confirmed}
        assert all(q.cited_by == q.covered_so_far == 0 for q in confirmed)
        assert not any(q.findings for q in confirmed)


class TestTheAnswerForms:
    def question_for(self, key):
        """A one-finding report is overkill here; the forms read the key alone."""
        from katra.answer_forms import answer_choices

        return answer_choices(key, RecordGraph.of_projected(valid_model(), None))

    def test_a_closed_attribute_offers_its_values_but_unknown(self):
        process = valid_model().processes[0].id
        assert self.question_for((process, "exposure", "", "", "", "")) == (
            "internet-facing",
            "internal",
        )

    def test_a_zone_is_answered_by_a_boundary(self):
        store = valid_model().data_stores[0].id
        boundaries = tuple(b.id for b in valid_model().trust_boundaries)
        assert self.question_for((store, "trust_zone", "", "", "", "")) == boundaries

    def test_a_mechanism_is_answered_in_words(self):
        assert (
            self.question_for((flow_id(), "encryption_in_transit", "", "", "", ""))
            == ()
        )


class TestTheChecks:
    def test_an_attribute_the_element_lacks_is_refused(self):
        wrong = FactAnswer(
            key=(flow_id(), "exposure", "", "", "", ""), value="internal"
        )
        with pytest.raises(ValueError, match="no attribute"):
            check_fact_answers([wrong], valid_model(), None)

    def test_a_value_outside_the_choices_is_refused(self):
        process = valid_model().processes[0].id
        wrong = FactAnswer(
            key=(process, "exposure", "", "", "", ""), value="everywhere"
        )
        with pytest.raises(ValueError, match="not one of"):
            check_fact_answers([wrong], open_model(), None)

    def test_an_open_row_the_catalog_lacks_is_refused(self):
        wrong = FactAnswer(key=("", "", "missing-row", "", "", ""), value="required")
        with pytest.raises(ValueError, match="no open assertion row"):
            check_fact_answers([wrong], valid_model(), AssertionCatalog())

    @pytest.mark.parametrize("field", ["id", "name", "notes", "source_excerpt"])
    def test_a_field_that_says_what_an_element_is_is_refused(self, field):
        process = valid_model().processes[0].id
        wrong = FactAnswer(key=(process, field, "", "", "", ""), value="process:other")
        with pytest.raises(ValueError, match="no attribute"):
            check_fact_answers([wrong], valid_model(), None)

    @pytest.mark.parametrize("field", ["source", "destination"])
    def test_a_flow_endpoint_is_refused(self, field):
        wrong = FactAnswer(key=(flow_id(), field, "", "", "", ""), value="entity:other")
        with pytest.raises(ValueError, match="no attribute"):
            check_fact_answers([wrong], valid_model(), None)

    def test_a_row_the_sources_settled_is_refused(self):
        settled = Assertion(
            subject=PRINCIPAL,
            predicate="mfa-requirement",
            value="required",
            basis="inferred",
            origin="assertion-pass",
            explanation="the description names two factors",
        )
        wrong = FactAnswer(
            key=("", "", assertion_id(settled), "", "", ""), value="absent"
        )
        with pytest.raises(ValueError, match="no open assertion row"):
            check_fact_answers([wrong], valid_model(), open_catalog(settled))

    def test_an_answer_to_an_open_row_writes_an_answer_row(self):
        given = FactAnswer(
            key=("", "", assertion_id(OPEN_ROW), "", "", ""), value="absent"
        )
        written, _ = apply_answers(open_catalog(), valid_model(), [], [given])
        (row,) = written.entries
        assert (row.value, row.origin) == ("absent", "answer")
        assert writes_an_answer(row)
        assert [open_row.value for open_row in written.superseded] == [UNKNOWN]

    def test_a_row_an_earlier_answer_settled_can_be_answered_again(self):
        first = FactAnswer(
            key=("", "", assertion_id(OPEN_ROW), "", "", ""), value="absent"
        )
        written, _ = apply_answers(open_catalog(), valid_model(), [], [first])
        again = first.model_copy(update={"value": "required"})
        check_fact_answers([again], valid_model(), written)

    @pytest.mark.parametrize(
        ("value", "rule"),
        [
            ("no authentication at all", "opens with 'no'"),
            ("unauthenticated", "opens with 'unauthenticated'"),
            ("   ", "is empty"),
            ("x" * 201, "may hold 200 characters"),
        ],
    )
    def test_a_value_the_validity_gate_refuses_is_refused(self, value, rule):
        wrong = FactAnswer(
            key=(flow_id(), "authentication", "", "", "", ""), value=value
        )
        with pytest.raises(ValueError, match=rule):
            check_fact_answers([wrong], open_model(), None)

    def test_a_subject_answer_is_free_text(self):
        fine = FactAnswer(
            key=("", "", "", "whether queries are bound", "", ""), value="yes"
        )
        check_fact_answers([fine], valid_model(), None)

    def test_an_answer_is_one_line(self):
        with pytest.raises(ValueError):
            FactAnswer(key=("", "", "", "q", "", ""), value="two\nlines")


def test_an_attribute_answer_is_written_onto_the_model_and_noted():
    answer = FactAnswer(
        key=(flow_id(), "encryption_in_transit", "", "", "", ""), value="TLS 1.3"
    )
    model = answered_model(valid_model(), [answer])
    flow = model.data_flows[0]
    assert control_text(flow.encryption_in_transit) == "TLS 1.3"
    assert "TLS 1.3" in flow.notes


def test_an_attribute_answer_is_noted_once_however_many_runs_carry_it():
    answer = FactAnswer(
        key=(flow_id(), "encryption_in_transit", "", "", "", ""), value="TLS 1.3"
    )
    once = answered_model(valid_model(), [answer])
    twice = answered_model(once, [answer])

    assert twice.data_flows[0].notes == once.data_flows[0].notes


def _long_answers() -> list[FactAnswer]:
    """Answers on one flow whose notes together pass the limit of ``notes``."""
    return [
        FactAnswer(
            key=(flow_id(), attribute, "", "", "", ""),
            value=attribute[0] * 200,
            detail=attribute[1] * 300,
        )
        for attribute in (
            "authentication",
            "encryption_in_transit",
            "protocol",
            "data_description",
        )
    ]


def _noted(text: str, answers: list[FactAnswer]) -> str:
    """The notes of the first flow, which held ``text``, after ``answers``."""
    model = valid_model()
    model.data_flows[0].notes = text
    return answered_model(model, answers).data_flows[0].notes


@pytest.mark.parametrize("over", [0, 1])
def test_notes_over_the_limit_keep_the_newest_answer_whole(over):
    """Notes at the limit stay whole. Longer notes lose the start of the older
    text, and an ellipsis shows it."""
    answer = _long_answers()[0]
    note = _noted("", [answer])
    older = "a" + "x" * (DESCRIPTION_MAX_CHARS - len(note) - 2 + over)

    noted = _noted(older, [answer])

    assert len(noted) == DESCRIPTION_MAX_CHARS
    assert noted == (f"…{older[2:]} {note}" if over else f"{older} {note}")


def test_a_resumed_job_adds_no_note_twice_after_a_cut():
    """The answers of an earlier run arrive again with the notes that hold
    them, and a later answer goes last."""
    first, second, third, fourth = _long_answers()
    once = _noted("x" * DESCRIPTION_MAX_CHARS, [first, second])

    assert once.startswith("…")
    assert _noted(once, [first, second]) == once

    noted = _noted(once, [first, second, third])
    assert _noted(noted, [first, second, third, fourth]).endswith(_noted("", [fourth]))
    assert all(noted.count(_noted("", [a])) == 1 for a in (first, second, third))


@pytest.mark.parametrize(
    "change", [{"value": "r" * 200}, {"value": "r" * 200, "detail": ""}]
)
def test_a_revised_answer_is_the_newest_note(change):
    """A resumed job does not write again a note that a cut removed. So the
    note of a revised answer goes last and whole, although the answer keeps
    the place of the earlier one in the answers."""
    answers = _long_answers()
    answers[-1] = answers[-1].model_copy(update={"value": "d" * 1_000})
    revised = answers[0].model_copy(update=change)
    once = answered_model(valid_model(), answers)

    again = answered_model(once, answers)
    last = answered_model(again, merged_facts(answers, [revised]))

    assert once.data_flows[0].notes.startswith("…")
    assert again == once
    assert last.data_flows[0].notes.endswith(_noted("", [revised]))


def test_an_assertion_answer_supersedes_its_open_row_and_passes_the_gate():
    subject = "principal:customer-accounts"
    open_row = Assertion(
        subject=subject,
        predicate="mfa-requirement",
        value=UNKNOWN,
        basis="stated",
        origin="assertion-pass",
        reason="silent",
    )
    catalog = AssertionCatalog(
        subjects=[Subject(id=subject, type="principal", label="customer accounts")],
        entries=[open_row],
    )
    answer = FactAnswer(
        key=("", "", assertion_id(open_row), "", "", ""), value="absent"
    )
    written, issues = apply_answers(catalog, valid_model(), [], [answer])
    sources = with_link_answers([DESCRIPTION], [], [answer])
    record = AssertionRecord.over(
        written,
        valid_model(),
        {source.label: source.text for source in sources},
        proposed=1,
        sections=(),
    )

    assert issues == []
    assert record.issues == []
    (row,) = record.catalog.entries
    assert (row.value, row.basis) == ("absent", "stated")
    assert record.catalog.superseded == [open_row]


class TestTheResumedRunWithoutACatalog:
    """A deployment that builds no catalog can still take fact answers."""

    def test_an_attribute_answer_reaches_the_report(self):
        answer = FactAnswer(
            key=(flow_id(), "encryption_in_transit", "", "", "", ""), value="TLS 1.3"
        )
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="idp|user-1",
            sources=with_link_answers([DESCRIPTION], [], [answer]),
            frameworks=sample_selection(),
            answers=AnswerSet(facts=(answer,)),
            resumption=Resumption(
                follow_up=False,
                parent_id="p",
                checkpoint=Checkpoint(system_model=valid_model(), assertions=None),
            ),
        )
        record.transition("running")
        pipeline, _ = scripted_pipeline({}, entry=graph.ENTRY_RESUME)

        async def on_node(node: str) -> None:
            return None

        outcome = asyncio.run(adk_runner(pipeline).run(record, on_node))

        assert isinstance(outcome, PipelineCompleted)
        assert control_text(
            outcome.report.system_model.data_flows[0].encryption_in_transit
        ) == ("TLS 1.3")
        assert outcome.report.assertions is None


def fact_client():
    """The web app on an install that builds no catalog, over a store the test
    seeds, and that store."""
    from katra.deployment import Deployment
    from tests.test_webapp import TEST_TIER_ENV
    from tests.test_webapp_questions import seeded_client
    from webapp.cell import LoadedTiers

    tiers = LoadedTiers.of(Deployment.from_env(env=TEST_TIER_ENV))
    return seeded_client(tiers, catalog=False)


class TestTheRoutes:
    """Fact answers need no catalog, so they work on a default deployment."""

    def completed(self, store, owner="alice"):
        from tests.factories import asking_threat, sample_report
        from tests.test_api import admit

        # An analysis that asks: only its report offers follow-up questions.
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id=owner,
            sources=[DESCRIPTION],
            frameworks=sample_selection(),
            ask_questions=True,
        )
        record.transition("running")
        asked = UnknownRef(
            element_id=valid_model().data_flows[1].id,
            attribute="encryption_in_transit",
        )
        record.report = sample_report([asking_threat(asked)])
        record.transition("completed")
        asyncio.run(admit(store, record))
        return record.id

    def post(self, client, job, *facts):
        from tests.test_webapp import SAME_ORIGIN

        return client.post(
            f"/answer/{job}", json={"facts": list(facts)}, headers=SAME_ORIGIN
        )

    def test_a_fact_answer_resumes_a_job_where_no_catalog_is_built(self):
        from tests.factories import WEB_OWNER

        client, store = fact_client()
        job = self.completed(store, WEB_OWNER)
        answer = {
            "key": [
                valid_model().data_flows[1].id,
                "encryption_in_transit",
                "",
                "",
                "",
                "",
            ],
            "value": "TLS 1.3",
        }
        response = self.post(client, job, answer)
        assert response.status_code == 200, response.text
        child = asyncio.run(store.get(response.json()["run"]))
        assert child.answers.facts == (FactAnswer.model_validate(answer),)
        assert child.resumption.checkpoint.assertions is None

    def test_a_fact_the_report_does_not_hold_is_refused(self):
        from tests.factories import WEB_OWNER

        client, store = fact_client()
        job = self.completed(store, WEB_OWNER)
        wrong = {"key": [flow_id(), "exposure", "", "", "", ""], "value": "internal"}
        assert self.post(client, job, wrong).status_code == 400

    def test_the_report_page_lists_the_fact_questions(self):
        from tests.factories import WEB_OWNER
        from tests.test_webapp import _island

        client, store = fact_client()
        job = self.completed(store, WEB_OWNER)
        page = client.get(f"/report/{job}")
        assert page.status_code == 200, page.text
        asked = _island(page.text, "fact_questions")
        assert [question["key"][1] for question in asked] == ["encryption_in_transit"]


PRINCIPAL = "principal:customer-accounts"
#: The link question :func:`open_catalog` raises, as its fold key.
ASKED = ("customer account",)
OPEN_ROW = Assertion(
    subject=PRINCIPAL,
    predicate="mfa-requirement",
    value=UNKNOWN,
    basis="stated",
    origin="assertion-pass",
    reason="silent",
)


def open_catalog(*entries: Assertion) -> AssertionCatalog:
    return AssertionCatalog(
        subjects=[Subject(id=PRINCIPAL, type="principal", label="customer accounts")],
        entries=list(entries or [OPEN_ROW]),
    )


def resume(checkpoint, facts=(), earlier=(), given=(DESCRIPTION,)):
    """One resumed job on the real graph from ``prepare``, and its report."""
    sources, links, answered = resumed_sources(list(given), [], [], earlier, facts)
    job = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="idp|user-1",
        sources=sources,
        frameworks=sample_selection(),
        answers=AnswerSet(links=tuple(links), facts=tuple(answered)),
        resumption=Resumption(
            follow_up=False, parent_id="job-parent", checkpoint=checkpoint
        ),
    )
    job.transition("running")
    pipeline, _ = scripted_pipeline({}, entry=graph.ENTRY_RESUME)

    async def on_node(node: str) -> None:
        del node

    outcome = asyncio.run(adk_runner(pipeline).run(job, on_node))
    assert isinstance(outcome, PipelineCompleted)
    return outcome.report


class TestASecondRun:
    """A report of a resumed job, answered again.

    Its checkpoint holds the first run's answered rows, and their quotes read
    the answers Source that run composed. The second run writes that
    Source again from the merged answers.
    """

    FIRST = FactAnswer(
        key=("", "", assertion_id(OPEN_ROW), "", "", ""), value="required"
    )
    LATER = FactAnswer(key=("", "", "", "who rotates the keys?", "", ""), value="ops")

    def first_run(self):
        return resume(
            Checkpoint(
                system_model=valid_model(),
                assertions=AssertionRecord(proposed=1, catalog=open_catalog()),
            ),
            [self.FIRST],
        )

    def second_run(self, facts=()):
        report = self.first_run()
        checkpoint = Checkpoint(
            system_model=report.system_model, assertions=report.assertions
        )
        return resume(checkpoint, facts, earlier=[self.FIRST])

    def test_a_later_answer_keeps_the_earlier_answer_s_row(self):
        record = self.second_run([self.LATER]).assertions

        (row,) = record.catalog.entries
        assert (row.value, row.basis) == ("required", "stated")
        assert [open_row.value for open_row in record.catalog.superseded] == [UNKNOWN]
        assert record.quarantined == []
        assert record.issues == []

    def test_the_earlier_row_quotes_this_run_s_answers_source(self):
        report = self.second_run([self.LATER])
        (source,) = [s for s in report.input.sources if s.label == ANSWERS_LABEL]
        (row,) = [r for r in report.assertions.catalog.entries if writes_an_answer(r)]

        assert row.support[0].digest == source.sha256

    def test_no_new_answer_reports_no_unmatched_answer(self):
        record = self.second_run().assertions

        assert [issue.code for issue in record.issues] == []

    def test_a_later_answer_to_the_same_row_replaces_the_earlier_one(self):
        record = self.second_run(
            [self.FIRST.model_copy(update={"value": "absent"})]
        ).assertions

        (row,) = [r for r in record.catalog.entries if writes_an_answer(r)]
        assert row.value == "absent"


def test_a_resumed_job_keeps_the_rows_its_parent_s_gate_removed():
    removed = Quarantined(identity="assertion:gone", codes=["unsupported-assertion"])
    parent = AssertionRecord(proposed=2, catalog=open_catalog(), quarantined=[removed])

    record = resume(
        Checkpoint(system_model=valid_model(), assertions=parent)
    ).assertions

    assert record.quarantined == [removed]
    assert record.refused_rows() == parent.refused_rows() == 1


def test_a_corrected_link_answer_leaves_no_issue_from_the_earlier_run():
    wrong = LinkAnswer(principal="customer accounts", element="process:ghost")
    right = LinkAnswer(principal="customer accounts", element="entity:customer")
    first = resume_links(
        Checkpoint(
            system_model=valid_model(),
            assertions=AssertionRecord(proposed=1, catalog=open_catalog()),
        ),
        [wrong],
    )
    assert [issue.code for issue in first.assertions.issues] == ["unknown-link-element"]

    second = resume_links(
        Checkpoint(system_model=first.system_model, assertions=first.assertions),
        [right],
        earlier=[wrong],
    )

    assert second.assertions.issues == []


def resume_links(checkpoint, links, earlier=()):
    """One resumed job with link answers, on the real graph from ``prepare``."""
    sources, merged, facts = resumed_sources(
        [DESCRIPTION], earlier, links, parent_facts=(), facts=()
    )
    job = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="idp|user-1",
        sources=sources,
        frameworks=sample_selection(),
        answers=AnswerSet(links=tuple(merged), facts=tuple(facts)),
        resumption=Resumption(
            follow_up=False, parent_id="job-parent", checkpoint=checkpoint
        ),
    )
    job.transition("running")
    pipeline, _ = scripted_pipeline({}, entry=graph.ENTRY_RESUME)

    async def on_node(node: str) -> None:
        del node

    outcome = asyncio.run(adk_runner(pipeline).run(job, on_node))
    assert isinstance(outcome, PipelineCompleted)
    return outcome.report


PROOF = Source(
    kind="description",
    label="Transport facts",
    text="Transport encryption is absent on this flow.",
)


class TestAnAttributeAnswerOverACatalogRow:
    """The answer settles the attribute, even where a catalog row says otherwise.

    The row projects into the same attribute, so it would write over the
    answer before the lanes read the model (#1289, Q1).
    """

    TLS = FactAnswer(
        key=(flow_id(), "encryption_in_transit", "", "", "", ""), value="TLS 1.3"
    )

    def checkpoint(self):
        row = Assertion(
            subject=flow_id(),
            predicate="transport-encryption",
            value="absent",
            basis="stated",
            origin="assertion-pass",
            support=[
                SupportSpan(
                    source_label=PROOF.label,
                    digest=text_digest(PROOF.text),
                    start=0,
                    end=len(PROOF.text),
                    quote=PROOF.text,
                )
            ],
        )
        catalog = AssertionCatalog(
            subjects=[Subject(id=flow_id(), type="interaction", label="flow")],
            entries=[row],
        )
        return Checkpoint(
            system_model=valid_model(),
            assertions=AssertionRecord(proposed=1, catalog=catalog),
        )

    def encryption(self, report):
        return control_text(report.system_model.data_flows[0].encryption_in_transit)

    def test_without_an_answer_the_row_projects(self):
        assert self.encryption(
            resume(self.checkpoint(), given=[DESCRIPTION, PROOF])
        ) == ("none")

    def test_the_answer_reaches_the_model_and_supersedes_the_row(self):
        """The row states the opposite of the answer, so the answer supersedes
        it, and the row stays with its value (ADR 0180, section 5)."""
        report = resume(self.checkpoint(), [self.TLS], given=[DESCRIPTION, PROOF])

        assert self.encryption(report) == "TLS 1.3"
        assert report.assertions.catalog.entries == []
        assert [row.value for row in report.assertions.catalog.superseded] == ["absent"]
        assert report.assertions.issues == []
        assert report.assertions.refused_rows() == 0

    def test_a_later_run_keeps_the_answer_and_the_superseded_row(self):
        first = resume(self.checkpoint(), [self.TLS], given=[DESCRIPTION, PROOF])
        second = resume(
            Checkpoint(system_model=first.system_model, assertions=first.assertions),
            earlier=[self.TLS],
            given=[DESCRIPTION, PROOF],
        )

        assert self.encryption(second) == "TLS 1.3"
        assert second.assertions.catalog.entries == []
        assert len(second.assertions.catalog.superseded) == 1
        assert second.assertions.issues == []

    def test_a_revised_answer_replaces_the_first(self):
        first = resume(self.checkpoint(), [self.TLS], given=[DESCRIPTION, PROOF])
        second = resume(
            Checkpoint(system_model=first.system_model, assertions=first.assertions),
            [self.TLS.model_copy(update={"value": "none"})],
            earlier=[self.TLS],
            given=[DESCRIPTION, PROOF],
        )

        assert self.encryption(second) == "none"


class TestAnAnsweredZone:
    """An answered zone is not an inference (#1289, Q3)."""

    PROCESS = "process:web-app"

    def model(self):
        model = valid_model()
        model.assumptions.append(
            Assumption(
                assumption="the web app sits in the internal network",
                element_id=self.PROCESS,
                attribute=ZONE_ATTRIBUTE,
                basis="the sources are silent",
            )
        )
        return model

    @pytest.mark.parametrize("confirm", [True, False])
    def test_confirming_or_changing_it_removes_the_assumption(self, confirm):
        model = self.model()
        zones = [boundary.id for boundary in model.trust_boundaries]
        held = model.get(self.PROCESS).trust_zone
        value = held if confirm else next(zone for zone in zones if zone != held)
        answer = FactAnswer(
            key=(self.PROCESS, ZONE_ATTRIBUTE, "", "", "", ""), value=value
        )

        answered = answered_model(model, [answer])

        assert self.PROCESS not in answered.assumed_zone_elements()
        assert answered.get(self.PROCESS).trust_zone == value


class TestTheAdmissionCheck:
    """A submission that would place nothing is refused before admission (Q5)."""

    @pytest.mark.parametrize(
        "key",
        [
            (flow_id(), "authentication", "", "", "capacity-limits", ""),
            (flow_id(), "authentication", "", "who rotates keys?", "", ""),
            ("", "", "", "", "", ""),
        ],
    )
    def test_a_key_that_names_two_facts_or_none_is_refused(self, key):
        with pytest.raises(ValueError, match="names one fact"):
            check_fact_answers([FactAnswer(key=key, value="x")], valid_model(), None)

    @pytest.mark.parametrize(
        "link",
        [
            LinkAnswer(principal="customer accounts", element="process:ghost"),
            LinkAnswer(principal="nobody at all", element="entity:customer"),
        ],
    )
    def test_a_link_that_would_place_nothing_is_refused(self, link):
        with pytest.raises(ValueError):
            check_answers(
                [link],
                [],
                valid_model(),
                open_catalog(),
                (),
                asked_links=ASKED,
                earlier=(),
                earlier_links=(),
                reopen=False,
            )

    def test_a_link_that_places_is_admitted(self):
        link = LinkAnswer(principal="customer accounts", element="entity:customer")
        check_answers(
            [link],
            [],
            valid_model(),
            open_catalog(),
            (),
            asked_links=ASKED,
            earlier=(),
            earlier_links=(),
            reopen=False,
        )

    def test_a_link_to_a_principal_nobody_asked_about_is_refused(self):
        """An answer to no question cannot replace a stated link (#1289, F3)."""
        stated = Assertion(
            subject=PRINCIPAL,
            predicate="represented-by",
            value="entity:customer",
            basis="stated",
            origin="assertion-pass",
            support=[support_span("customer", DESCRIPTION.label, DESCRIPTION.text)],
        )
        catalog = open_catalog(stated)
        assert link_questions(RecordGraph.of_projected(valid_model(), catalog)) == ()
        questions = question_set(
            valid_model(),
            catalog,
            {},
            [],
            asks=True,
            waiting=True,
            answered=AnswerSet(),
            final=False,
            shown=[],
        )
        link = LinkAnswer(principal="customer accounts", element="process:web-app")
        with pytest.raises(ValueError, match="asked no question about"):
            questions.admit(
                sources=[],
                earlier=NO_ANSWERS,
                given=SentAnswers(links=(link,)),
            )

    def test_an_earlier_link_answer_may_be_answered_again(self):
        earlier = LinkAnswer(principal="customer accounts", element="entity:customer")
        again = LinkAnswer(principal="customer account", element="none")
        check_answers(
            [again],
            [],
            valid_model(),
            open_catalog(),
            (),
            earlier_links=[earlier],
            earlier=(),
            asked_links=(),
            reopen=False,
        )


def test_the_same_answers_twice_give_the_same_catalog():
    """A repeated submission changes nothing (#1289, Q2)."""
    runs = TestASecondRun()
    first = runs.first_run().assertions
    again = runs.second_run([runs.FIRST]).assertions

    assert again.catalog.entries == first.catalog.entries
    assert again.issues == first.issues == []


class TestAnAnswerBindsToAnOpenFact:
    """A submission answers what is open, or what an earlier save answered (D2)."""

    STATED = FactAnswer(
        key=(flow_id(), "encryption_in_transit", "", "", "", ""), value="mTLS"
    )

    def test_an_attribute_the_model_states_is_refused(self):
        with pytest.raises(ValueError, match="is stated"):
            check_fact_answers([self.STATED], valid_model(), None)

    def test_an_attribute_an_earlier_save_answered_may_be_answered_again(self):
        earlier = self.STATED.model_copy(update={"value": "TLS 1.3"})
        check_fact_answers([self.STATED], valid_model(), None, [earlier])

    def test_an_inferred_zone_is_open(self):
        model = TestAnAnsweredZone().model()
        zone = model.get(TestAnAnsweredZone.PROCESS).trust_zone
        answer = FactAnswer(
            key=(TestAnAnsweredZone.PROCESS, ZONE_ATTRIBUTE, "", "", "", ""), value=zone
        )
        check_fact_answers([answer], model, None)

    def test_the_report_does_not_ask_what_it_refuses(self, report):
        """Every attribute question the report lists takes an answer."""
        graph = RecordGraph.of_projected(report.system_model, report.assertion_catalog)
        for question in ask(report):
            if question.kind == "attribute":
                assert open_attribute(graph, question.key[0], question.key[1])


class TestAnUnknownAnswer:
    """``unknown`` says the submitter does not know, and the fact stays open (D3)."""

    DONT_KNOW = FactAnswer(
        key=(valid_model().data_flows[1].id, "encryption_in_transit", "", "", "", ""),
        value=UNKNOWN,
    )

    def test_it_is_admitted_for_a_closed_attribute_too(self):
        process = valid_model().processes[0].id
        answer = FactAnswer(key=(process, "exposure", "", "", "", ""), value=UNKNOWN)
        check_fact_answers([answer], open_model(), None)

    def test_it_writes_only_a_note(self):
        model = answered_model(valid_model(), [self.DONT_KNOW])
        flow = model.data_flows[1]

        assert control_text(flow.encryption_in_transit) == UNKNOWN
        assert "does not know encryption_in_transit" in flow.notes

    def test_it_leaves_an_open_row_open(self):
        answer = FactAnswer(
            key=("", "", assertion_id(OPEN_ROW), "", "", ""), value=UNKNOWN
        )
        written, issues = apply_answers(open_catalog(), valid_model(), [], [answer])

        assert written.entries == [OPEN_ROW]
        assert issues == []

    @pytest.mark.parametrize("typed", ["I don't know", "I don\u2019t know", "TBD"])
    def test_a_typed_doubt_about_a_control_is_refused(self, typed):
        """The page's choice sends ``unknown``; typed words read as a control."""
        answer = FactAnswer(key=self.DONT_KNOW.key, value=typed)
        model = valid_model()
        model.data_flows[1].authentication = control_from_text(UNKNOWN)
        key = (model.data_flows[1].id, "authentication", "", "", "", "")
        with pytest.raises(ValueError, match="opens with"):
            check_fact_answers([answer.model_copy(update={"key": key})], model, None)

    def test_it_is_refused_over_an_earlier_answer(self):
        earlier = self.DONT_KNOW.model_copy(update={"value": "TLS 1.3"})
        with pytest.raises(ValueError, match="earlier answer settled"):
            check_fact_answers([self.DONT_KNOW], valid_model(), None, [earlier])


def test_a_fact_answered_i_do_not_know_leaves_the_list_and_the_count(report):
    """A later list asked it again, and counted findings no answer can cover."""
    questions = ask(report)
    if not questions:
        pytest.skip("this report asks nothing")
    first = questions[0]
    earlier = [FactAnswer(key=first.key, value="unknown")]
    catalog = report.assertion_catalog

    again = fact_questions(
        report.analyses, RecordGraph.of_extracted(report.system_model, catalog), earlier
    )

    assert first.key not in {question.key for question in again}
    counted = {finding for question in again for finding in question.findings}
    assert not counted & set(first.findings)


@pytest.mark.parametrize("path", REPORTS, ids=lambda path: path.name[:2])
def test_a_dismissed_ground_answered_i_do_not_know_leaves_the_finding_waiting(path):
    """A finding stays conditional by the facts its verdict names, as its card
    says, so "I don't know" for a ground the critic dismissed leaves it
    conditional."""
    report = read_report(path)
    catalog = report.assertion_catalog
    dismissed = [
        (f"{block.framework}/{claim.id}", ref.key)
        for block in report.analyses
        for claim in block.all_claims()
        if claim.verdict.status == "needs-info"
        for ref in claim.unknown_grounds()
        if ref.key in claim.verdict.dismissed_refs()
    ]
    if not dismissed:
        pytest.skip("no conditional finding cites a ground the critic dismissed")
    finding, key = dismissed[0]
    earlier = [FactAnswer(key=key, value=UNKNOWN)]

    again = fact_questions(
        report.analyses, RecordGraph.of_extracted(report.system_model, catalog), earlier
    )

    assert finding in {f for question in again for f in question.findings}


DISMISSED = UnknownRef(element_id="store:orders-db", attribute="encryption_at_rest")
NAMED = UnknownRef(
    element_id="flow:process:web-app>store:orders-db>store-order",
    attribute="encryption_in_transit",
)
LOW_FACT = UnknownRef(
    element_id="flow:entity:customer>process:web-app>login", attribute="operations"
)


def _unknown_ground(ref: UnknownRef) -> Ground:
    return Ground(
        kind="unknown-attribute", element_id=ref.element_id, attribute=ref.attribute
    )


def _dismissed_ground_analyses() -> list[FrameworkAnalysis]:
    """A critical finding that cites two open grounds, one the critic dismissed,
    and a low finding that waits on a third fact only the critic named."""
    critical = sample_threat(
        "S-01",
        severity=severity("high", "high"),
        grounds=[_unknown_ground(DISMISSED), _unknown_ground(NAMED)],
        verdict=Verdict(
            status="needs-info",
            reason="The sources do not state this.",
            related_unknowns=[NAMED],
            immaterial_unknowns=[DISMISSED],
        ),
    )
    low = sample_threat(
        "S-02",
        severity=severity("low", "low"),
        verdict=Verdict(
            status="needs-info",
            reason="The sources do not state this.",
            related_unknowns=[LOW_FACT],
        ),
    )
    return [sample_analysis([critical, low])]


def test_a_dismissed_ground_is_asked_last_and_holds_up_no_finding():
    """A ground the critic dismissed is not a fact its finding waits on
    (ADR 0094). It is still asked, among the facts no waiting finding needs,
    so the critical finding is covered once its one named fact is answered."""
    analyses = _dismissed_ground_analyses()
    model = valid_model()

    graph = RecordGraph.of_extracted(model, None)
    card = conditions(analyses, graph, [], [], ())["stride/S-01"]
    questions = fact_questions(analyses, RecordGraph.of_extracted(model, None))

    assert [key for key, _, _ in card] == [NAMED.key]
    assert [(q.key, q.basis, q.findings, q.covered_so_far) for q in questions] == [
        (NAMED.key, "evidence", ("stride/S-01",), 1),
        (LOW_FACT.key, "critic", ("stride/S-02",), 2),
        (DISMISSED.key, "evidence", (), 2),
    ]


@pytest.mark.parametrize("path", REPORTS, ids=lambda path: path.name[:2])
def test_the_card_and_the_follow_up_name_the_same_facts(path):
    """One reader of what a finding waits on: each conditional finding's card
    lists exactly the asked facts whose question names the finding."""
    report = read_report(path)
    catalog = report.assertion_catalog
    questions = fact_questions(
        report.analyses, RecordGraph.of_extracted(report.system_model, catalog)
    )
    graph = RecordGraph.of_extracted(report.system_model, None)
    cards = conditions(report.analyses, graph, [], [], ())
    asked = {question.key for question in questions}
    for finding, rows in cards.items():
        named = {question.key for question in questions if finding in question.findings}
        assert named == {key for key, _, _ in rows} & asked, finding


CAPACITY_FACETS = tuple(facet.id for facet in QUESTION_KINDS["capacity-limits"].facets)
RATE_ONLY = {CAPACITY_FACETS[0]: "yes"}
MIXED = RATE_ONLY | dict.fromkeys(CAPACITY_FACETS[1:], "unknown")
ALL_UNKNOWN = dict.fromkeys(CAPACITY_FACETS, "unknown")
ALL_KNOWN = dict.fromkeys(CAPACITY_FACETS, "yes")


class TestAFacetAnswerCoversOnlyWhenEveryFacetIsKnown:
    """A capacity answer of rate "yes" and the rest "unknown" does not cover a
    finding, even when its other fact is answered (#1289, B2).

    One conditional finding waits on the capacity limits of a process, as the
    critic names a kind, and on one other fact.
    """

    @pytest.fixture
    def waiting(self, report):
        """The report, the finding, its other fact and the capacity fact."""
        report = report.model_copy(deep=True)
        other = next(
            (q for q in ask(report) if len(q.findings) == 1 and q.cited_by == 1), None
        )
        if other is None or not report.system_model.processes:
            pytest.skip("no fact that one conditional finding alone waits on")
        (finding,) = other.findings
        framework, claim_id = finding.split("/")
        capacity = UnknownRef(
            element_id=report.system_model.processes[0].id, question="capacity-limits"
        )
        (claim,) = (
            claim
            for block in report.analyses
            if block.framework == framework
            for claim in block.all_claims()
            if claim.id == claim_id
        )
        claim.verdict.related_unknowns.append(capacity)
        assert finding in next(q for q in ask(report) if q.key == capacity.key).findings
        return report, finding, other.key, capacity.key

    def again(self, report, capacity, facets):
        catalog = report.assertion_catalog
        earlier = [FactAnswer.model_validate({"key": capacity, "facets": facets})]
        return {
            question.key: question
            for question in fact_questions(
                report.analyses,
                RecordGraph.of_extracted(report.system_model, catalog),
                earlier,
            )
        }

    @pytest.mark.parametrize("facets", [MIXED, ALL_UNKNOWN])
    def test_an_unknown_facet_is_not_asked_again_and_covers_nothing(
        self, waiting, facets
    ):
        report, finding, _, capacity = waiting
        again = self.again(report, capacity, facets)
        assert capacity not in again
        assert all(finding not in question.findings for question in again.values())

    def test_a_facet_left_out_is_asked_again_and_the_finding_still_waits(self, waiting):
        report, finding, other, capacity = waiting
        again = self.again(report, capacity, RATE_ONLY)
        assert finding in again[capacity].findings
        assert finding in again[other].findings

    def test_every_facet_known_leaves_the_other_fact_to_cover_it(self, waiting):
        report, finding, other, capacity = waiting
        again = self.again(report, capacity, ALL_KNOWN)
        assert capacity not in again
        assert finding in again[other].findings


def test_only_a_conditional_finding_is_counted(report):
    """A confirmed finding's grounds counted as waiting (#1289 audit, point 4)."""
    counted = {f for question in ask(report) for f in question.findings}
    conditional = {
        f"{block.framework}/{claim.id}"
        for block in report.analyses
        for claim in block.all_claims()
        if claim.verdict.status == "needs-info"
    }
    assert counted <= conditional


class TestTheControlForm:
    """A free-text control is asked as none, unknown, or a named mechanism."""

    def test_the_suggestions_answer_every_free_text_control(self):
        """Derived from the element classes, so a new control needs a row."""
        free_text = {
            attribute
            for element in valid_model().elements()
            for attribute in CONTROL_ATTRIBUTES
            if attribute in type(element).model_fields
            and not answer_choices(
                (element.id, attribute, "", "", "", ""),
                RecordGraph.of_projected(valid_model(), None),
            )
        }
        assert set(CONTROL_SUGGESTIONS) == free_text

    @pytest.mark.parametrize(
        ("attribute", "value"),
        [(a, v) for a, values in CONTROL_SUGGESTIONS.items() for v in values],
    )
    def test_every_suggestion_is_an_answer_the_gate_reads_as_stated(
        self, attribute, value
    ):
        model = open_model()
        model.data_flows[0].encryption_in_transit = control_from_text(UNKNOWN)
        store = model.data_stores[0]
        store.encryption_at_rest = control_from_text(UNKNOWN)
        element = store.id if attribute == "encryption_at_rest" else flow_id()
        answer = FactAnswer(key=(element, attribute, "", "", "", ""), value=value)

        check_fact_answers([answer], model, None)
        assert control_state(value) == "stated"

    @pytest.mark.parametrize(
        ("key", "kind"),
        [
            ((flow_id(), "authentication", "", "", "", ""), "control"),
            (("process:web-app", "exposure", "", "", "", ""), "choice"),
            (("process:web-app", "", "", "", "capacity-limits", ""), "facets"),
            (("process:web-app", "", "", "", "code-execution", ""), "choice"),
            (("", "", "", "who rotates the keys?", "", ""), "text"),
        ],
    )
    def test_each_fact_takes_its_form(self, key, kind):
        taken = answer_form(key, RecordGraph.of_projected(valid_model(), None))

        assert taken.kind == kind
        assert bool(taken.choices) == (kind == "choice")
        assert bool(taken.suggestions) == (kind == "control")

    def test_the_form_sends_the_keys_a_question_row_sends(self):
        """A page reads the five keys off each question row and each
        correction row, so the record keeps their names."""
        key = ("process:web-app", "", "", "", "capacity-limits", "")
        sent = answer_form(key, RecordGraph.of_projected(valid_model(), None)).to_json()

        assert set(sent) == {"form", "choices", "suggestions", "facets", "max_length"}
        assert sent["form"] == "facets"


def test_a_report_question_says_what_became_of_it_at_the_pause(report):
    """The report tells a skip from a blank, and a question never shown from
    both (#1542 F4): only a skip is the submitter's act."""
    catalog = report.assertion_catalog
    listed = ask(report)
    if len(listed) < 3:
        pytest.skip("this report asks too little")
    skipped, blank = listed[0].key, listed[1].key
    asked = question_set(
        report.system_model,
        catalog,
        {},
        report.analyses,
        asks=True,
        waiting=False,
        answered=AnswerSet(),
        final=False,
        shown=[skipped, blank],
        skipped=[skipped],
    )
    history = {question.key: question.history for question in asked.facts}
    assert history[skipped] == "skipped"
    assert history[blank] == "unanswered"
    assert {history[key] for key in history if key not in {skipped, blank}} == {"open"}


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ({"facets": {"rate": "yes"}}, "partial"),
        ({"facets": {"rate": "yes", "size": "unknown"}}, "partial"),
        ({"value": "unknown"}, "unknown"),
        (
            {
                "facets": {
                    "rate": "yes",
                    "size": "no",
                    "concurrency": "no",
                    "quota": "no",
                }
            },
            "answered",
        ),
    ],
    ids=["facets-left-out", "a-facet-unknown", "dont-know", "every-facet"],
)
def test_a_fact_answered_in_part_is_not_read_as_dont_know(answer, status):
    """A facet answer given in part read as "nobody knew" on the report (#1289)."""
    from tests.factories import asking_threat, sample_analysis, valid_model

    model = valid_model()
    asked = UnknownRef(element_id=model.processes[0].id, question="capacity-limits")
    given = FactAnswer.model_validate({"key": asked.key, **answer})

    found = conditions(
        [sample_analysis([asking_threat(asked)])],
        RecordGraph.of_extracted(model, None),
        [given],
        [],
        (),
    )

    assert [row[2] for rows in found.values() for row in rows] == [status]


class TestTheMostImportantFindingsFirst:
    """The #1289 review's cases for what "most important first" means (ADR 0056)."""

    @staticmethod
    def needs(evidence, *, named=None, waiting=None, bands):
        from katra.bands import Band
        from katra.questions import FollowUpNeeds

        named = named or {}
        return FollowUpNeeds(
            evidence=evidence,
            named=named,
            waiting=waiting if waiting is not None else {**evidence, **named},
            bands={f: Band(order=o, label=str(o)) for f, o in bands.items()},
            refs={},
        )

    def order(self, needs):
        from katra.questions import follow_up_order

        return [(basis, k[3]) for basis, k in follow_up_order(needs)]

    def test_a_critical_pair_comes_before_a_low_singleton(self):
        a, b, c = (key(n) for n in "ABC")
        needs = self.needs(
            {("stride", "crit"): {a, b}, ("stride", "low"): {c}},
            bands={("stride", "crit"): 0, ("stride", "low"): -3},
        )
        assert [k for _, k in self.order(needs)] == ["A", "B", "C"]

    def test_a_critic_only_critical_fact_comes_first_and_keeps_its_basis(self):
        a, c = key("A"), key("C")
        needs = self.needs(
            {("stride", "low"): {c}},
            named={("stride", "crit"): {a}},
            bands={("stride", "crit"): 0, ("stride", "low"): -3},
        )
        assert self.order(needs) == [("critic", "A"), ("evidence", "C")]

    def test_a_fact_two_frameworks_share_counts_each_finding_it_completes(self):
        s, t = key("S"), key("T")
        needs = self.needs(
            {
                ("stride", "T-1"): {s},
                ("asvs", "V1.1"): {s},
                ("stride", "T-2"): {t},
            },
            bands={("stride", "T-1"): 0, ("asvs", "V1.1"): 0, ("stride", "T-2"): 0},
        )
        assert [k for _, k in self.order(needs)] == ["S", "T"]

    def test_three_level_1_requirements_come_before_one_critical_threat(self):
        """Every package's highest band ranks equal (ADR 0055), and a finding
        counts as one whatever its framework: a stated policy, not a measured
        equivalence of a requirement and a threat."""
        x, y = key("X"), key("Y")
        evidence = {("asvs", f"V{i}"): {x} for i in range(3)}
        evidence[("stride", "T-1")] = {y}
        needs = self.needs(evidence, bands=dict.fromkeys(evidence, 0))
        assert [k for _, k in self.order(needs)] == ["X", "Y"]

    def test_a_finding_no_answer_can_complete_does_not_lead(self):
        """A critical draft that waits on a fact answered "I don't know" is not
        conditional, so its facts follow the waiting findings'."""
        c, d = key("C"), key("D")
        needs = self.needs(
            {("stride", "stuck"): {d}, ("stride", "low"): {c}},
            waiting={("stride", "low"): {c}},
            bands={("stride", "stuck"): 0, ("stride", "low"): -3},
        )
        assert [k for _, k in self.order(needs)] == ["C", "D"]

    def test_the_order_of_the_frameworks_changes_nothing(self):
        a, b, c = (key(n) for n in "ABC")
        forward = {("asvs", "V1"): {a, b}, ("stride", "T-1"): {c}}
        bands = {("asvs", "V1"): 0, ("stride", "T-1"): 0}
        backward = dict(reversed(forward.items()))
        assert self.order(self.needs(forward, bands=bands)) == self.order(
            self.needs(backward, bands=dict(reversed(bands.items())))
        )


def test_a_report_question_carries_the_group_the_early_list_shows_it_in(report):
    """The report's questions group as the early list groups (#1884)."""
    from katra.fact_answers import key_ref
    from katra.open_facts import group_of

    for question in ask(report):
        assert (question.group, question.group_heading) == group_of(
            key_ref(question.key)
        )
        assert question.element
        assert "assertion:" not in question.label
