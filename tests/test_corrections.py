"""A final report takes corrections and runs nothing (#1289, ADR 0054)."""

from __future__ import annotations

import asyncio

import pytest

import katra.questions
from katra.answer_sets import AnswerSet
from katra.assertions import (
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    Subject,
    answers_of,
    assertion_id,
)
from katra.claims import Ground, UnknownRef
from katra.fact_answers import FactAnswer, control_line, fact_line, stated_spans
from katra.graph_api import RecordGraph
from katra.grounding import normalize, verify_quote
from katra.jobs import Checkpoint, JobRecord, Resumption
from katra.links import apply_answers
from katra.report_conditions import corrected_findings
from katra.sources import ANSWERS_LABEL, Source
from tests import test_webapp
from tests.factories import (
    DESCRIPTION_TEXT,
    WEB_OWNER,
    asking_threat,
    sample_analysis,
    sample_report,
    sample_selection,
    sample_threat,
    valid_model,
)
from tests.test_part_rows import PROCESS, kind_answer
from tests.test_webapp import SAME_ORIGIN
from tests.test_webapp_questions import (
    seeded_client,
    served_questions,
)
from webapp import report_page

ASKED = UnknownRef(
    element_id=valid_model().data_flows[1].id, attribute="encryption_in_transit"
)
ANSWER = FactAnswer(key=ASKED.key, value="TLS 1.3")

#: The shipped tier config, as the webapp tests build it.
tiers = test_webapp.tiers


def finished(store, *, final: bool = True, owner: str = "alice") -> str:
    """A completed job of ``owner``'s whose run read ``ANSWER``; its report is
    final where asked."""
    from tests.test_api import admit

    report = sample_report([asking_threat(ASKED)])
    parent = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=True,
        owner_id=owner,
        sources=[Source.description(DESCRIPTION_TEXT)],
        frameworks=sample_selection(),
    )
    parent.transition("running")
    parent.report = report
    parent.transition("completed")
    asyncio.run(admit(store, parent))
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=True,
        owner_id=owner,
        sources=[Source.description(DESCRIPTION_TEXT)],
        frameworks=sample_selection(),
        answers=AnswerSet(facts=(ANSWER,)),
        resumption=Resumption(
            parent_id=parent.id,
            checkpoint=Checkpoint(system_model=report.system_model, assertions=None),
            follow_up=final,
        ),
        parent_revision=parent.revision,
    )
    record.transition("running")
    record.report = report
    record.transition("completed")
    asyncio.run(admit(store, record))
    return record.id


def correct(client, job, *facts, revision=0):
    return client.post(
        f"/correct/{job}",
        json={
            "facts": [fact.model_dump(mode="json") for fact in facts],
            "revision": revision,
        },
        headers=SAME_ORIGIN,
    )


def finished_client(tiers, *, final: bool = True):
    """The web app, its store, and a finished job of the caller's from
    :func:`finished`."""
    client, store = seeded_client(tiers, catalog=False)
    return client, store, finished(store, final=final, owner=WEB_OWNER)


class TestTheRoute:
    def test_a_final_report_takes_a_correction_and_names_what_it_reaches(self, tiers):
        client, store, job = finished_client(tiers)
        back = FactAnswer(key=ASKED.key, value="unknown")

        response = correct(client, job, back)

        assert response.status_code == 200, response.text
        assert response.json() == {"run": job}
        record = asyncio.run(store.get(job))
        assert record.corrections == [back]
        assert record.answers.facts == (ANSWER,), (
            "the answers the run read stay as they were"
        )
        questions = served_questions(client, job)
        assert questions["corrections"] == [back.model_dump(mode="json")]
        assert questions["corrected_findings"] == ["stride/S-01"]

    def test_a_correction_of_the_note_marks_the_finding(self, tiers):
        client, store, job = finished_client(tiers)
        note = FactAnswer(key=ASKED.key, facets={}, detail="only in staging")

        response = correct(client, job, note)

        assert response.status_code == 200, response.text
        assert asyncio.run(store.get(job)).corrections == [note]
        questions = served_questions(client, job)
        assert questions["corrected_findings"] == ["stride/S-01"]

    def test_two_corrections_that_read_one_revision_land_once(self, tiers):
        """The second correction would drop the first, so it gets 409 (ADR 0090)."""
        client, store, job = finished_client(tiers)
        first = correct(client, job, FactAnswer(key=ASKED.key, value="unknown"))
        second = correct(client, job, FactAnswer(key=ASKED.key, value="TLS 1.2"))
        assert first.status_code == 200, first.text
        assert asyncio.run(store.get(job)).revision == 1
        assert second.status_code == 409, second.text
        record = asyncio.run(store.get(job))
        assert [fact.value for fact in record.corrections] == ["unknown"]
        again = correct(
            client, job, FactAnswer(key=ASKED.key, value="TLS 1.2"), revision=1
        )
        assert again.status_code == 200, again.text

    def test_a_correction_names_the_revision_it_read(self, tiers):
        client, _, job = finished_client(tiers)
        response = client.post(
            f"/correct/{job}",
            json={
                "facts": [
                    ANSWER.model_copy(update={"value": "unknown"}).model_dump(
                        mode="json"
                    )
                ]
            },
            headers=SAME_ORIGIN,
        )
        assert response.status_code == 400, response.text

    def test_an_empty_correction_is_refused_by_the_correction_rule(self, tiers):
        client, _, job = finished_client(tiers)
        response = correct(client, job)
        assert response.status_code == 400, response.text
        assert response.json()["message"] == "a correction changes at least one answer"

    def test_a_report_that_is_not_final_refuses_it(self, tiers):
        client, _, job = finished_client(tiers, final=False)
        response = correct(client, job, FactAnswer(key=ASKED.key, value="none"))
        assert response.status_code == 400
        assert "only a final report" in response.json()["message"]

    def test_a_fact_the_run_did_not_read_is_refused(self, tiers):
        client, _, job = finished_client(tiers)
        other = (valid_model().data_flows[1].id, "authentication", "", "", "", "")
        response = correct(client, job, FactAnswer(key=other, value="none"))
        assert response.status_code == 400
        assert "only an answer the report read" in response.json()["message"]
        assert "('" not in response.json()["message"], "a label, never a raw key"

    def test_a_correction_that_changes_nothing_is_refused(self, tiers):
        client, _, job = finished_client(tiers)
        response = correct(client, job, ANSWER)
        assert response.status_code == 400
        assert "change no answer" in response.json()["message"]


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _recording_loops(monkeypatch) -> dict[str, list[asyncio.AbstractEventLoop | None]]:
    """The running event loop of each call to each derivation of a report read,
    or ``None`` where no event loop runs, by the derivation's name."""
    loops: dict[str, list[asyncio.AbstractEventLoop | None]] = {}

    def recorded(name, compute):
        def recording(*args, **kwargs):
            loops.setdefault(name, []).append(_running_loop())
            return compute(*args, **kwargs)

        return recording

    for module, name in (
        (report_page, "controls_section"),
        (report_page, "corrected_findings"),
        (katra.questions, "_by_band"),
        (report_page, "report_markdown"),
        (report_page, "report_csv"),
    ):
        monkeypatch.setattr(module, name, recorded(name, getattr(module, name)))
    return loops


@pytest.mark.parametrize(
    ("final", "derived"), [(True, "corrected_findings"), (False, "_by_band")]
)
def test_a_report_page_is_derived_off_the_event_loop(
    tiers, monkeypatch, final, derived
):
    """The findings a correction reaches and the order of the follow-up
    questions grow faster than the report, so the report page derives them
    where no event loop runs."""
    client, _, job = finished_client(tiers, final=final)
    if final:
        corrected = correct(client, job, ANSWER.model_copy(update={"value": "unknown"}))
        assert corrected.status_code == 200, corrected.text
    loops = _recording_loops(monkeypatch)

    read = client.get(f"/report/{job}")

    assert read.status_code == 200, read.text
    assert loops.get(derived)
    assert {name: set(found) for name, found in loops.items()} == {
        name: {None} for name in loops
    }


@pytest.mark.parametrize("path", ["export.md", "export.json", "export.csv"])
def test_a_report_export_is_derived_off_the_event_loop(tiers, monkeypatch, path):
    """Each export builds its whole file where no event loop runs, as the
    report page does."""
    client, _, job = finished_client(tiers)
    loops = _recording_loops(monkeypatch)

    read = client.get(f"/report/{job}/{path}")

    assert read.status_code == 200, read.text
    assert loops.get("controls_section")
    assert {name: set(found) for name, found in loops.items()} == {
        name: {None} for name in loops
    }


def test_a_correction_derives_no_corrected_findings(tiers, monkeypatch):
    """A correction saves the corrections and answers with the run, so the
    findings it reaches are derived only where a report or its questions
    are read."""
    client, _, job = finished_client(tiers)
    loops = []

    def recording(*args, **kwargs):
        loops.append(_running_loop())
        return corrected_findings(*args, **kwargs)

    monkeypatch.setattr("katra.job_answers.corrected_findings", recording)
    corrected = correct(client, job, ANSWER.model_copy(update={"value": "unknown"}))

    assert corrected.status_code == 200, corrected.text
    assert loops == []


def test_the_web_app_reads_a_follow_up_s_report_as_final(tiers):
    """A follow-up's report is final, so it admits no second follow-up (#1336)."""
    client, _, job = finished_client(tiers)
    again = client.post(
        f"/answer/{job}",
        json={
            "facts": [FactAnswer(key=ASKED.key, value="none").model_dump(mode="json")]
        },
        headers=SAME_ORIGIN,
    )
    assert served_questions(client, job)["final"] is True
    assert again.status_code == 400
    assert "this report is final" in again.json()["message"]


class TestWhichFindingsACorrectionReaches:
    """The one reader of "which findings rest on a corrected fact"."""

    BACK = FactAnswer(key=ASKED.key, value="unknown")

    def reached(self, threat, controls=()):
        report = sample_report([threat])
        return corrected_findings(
            report.analyses,
            [ANSWER],
            [self.BACK],
            RecordGraph.of_extracted(report.system_model, None),
            controls,
        )

    def test_a_finding_that_quotes_the_answer_s_line(self):
        quote = Ground(kind="quote", text=fact_line(ANSWER), source_label=ANSWERS_LABEL)
        assert self.reached(sample_threat(grounds=[quote])) == ("stride/S-01",)

    @pytest.mark.parametrize(
        "spelled",
        [
            str.casefold,
            lambda line: line.replace('"TLS', "\u201cTLS").replace('3"', "3\u201d"),
            lambda line: line.replace("TLS 1.3", "**TLS 1.3**"),
            lambda line: line.replace(" of ", " … ").split(" … ")[0] + " … TLS 1.3",
        ],
    )
    def test_a_quote_the_grounding_ladder_admits(self, spelled):
        """The ladder folds case, curly quotes and markup, and takes a cut."""
        line = fact_line(ANSWER)
        text = spelled(line)
        assert text != line and verify_quote(text, line)
        quote = Ground(kind="quote", text=text, source_label=ANSWERS_LABEL)
        assert self.reached(sample_threat(grounds=[quote])) == ("stride/S-01",)

    def test_a_finding_that_grounds_on_the_attribute(self):
        ground = Ground(
            kind="unknown-attribute",
            element_id=ASKED.element_id,
            attribute=ASKED.attribute,
        )
        assert self.reached(sample_threat(grounds=[ground])) == ("stride/S-01",)

    def test_a_finding_that_rests_on_neither_is_not_reached(self):
        assert self.reached(sample_threat()) == ()

    def test_a_cut_of_a_control_s_line(self):
        """A Control writes the fact on a line that names the Control, so a
        cut of that line rests on the fact (#2307 A3)."""
        line = control_line("Edge TLS", ANSWER)
        text = "TLS 1.3" + line.split("TLS 1.3", 1)[1]
        quote = Ground(kind="quote", text=text, source_label=ANSWERS_LABEL)
        controls = [("Edge TLS", ANSWER)]
        assert self.reached(sample_threat(grounds=[quote]), controls) == (
            "stride/S-01",
        )

    def test_a_control_s_line_of_another_value_is_reached(self):
        """The run keeps a Control's line beside the answer that replaced its
        value, or that merged facets with it, and the line states the fact."""
        other = ANSWER.model_copy(update={"value": "TLS 1.2"})
        quote = Ground(
            kind="quote",
            text=control_line("Edge TLS", other),
            source_label=ANSWERS_LABEL,
        )
        controls = [("Edge TLS", other)]
        assert self.reached(sample_threat(grounds=[quote]), controls) == (
            "stride/S-01",
        )

    @pytest.mark.parametrize(
        "text",
        [
            '".',
            "The encryption_in_transit of",
            'From the Control "Edge TLS".',
            '. From the Control "Edge TLS".',
        ],
    )
    def test_a_quote_of_words_beside_the_answer_is_not_reached(self, text):
        """Every line holds its template and every Control line its name, so
        a quote reaches a line only where it reaches the answer's words."""
        quote = Ground(kind="quote", text=text, source_label=ANSWERS_LABEL)
        controls = [("Edge TLS", ANSWER)]
        assert self.reached(sample_threat(grounds=[quote]), controls) == ()

    def test_a_value_the_control_s_name_holds(self):
        """The value's own place counts, wherever else the words sit."""
        line = control_line("TLS 1.3 everywhere", ANSWER)
        text = "TLS 1.3" + line.split("TLS 1.3", 1)[1]
        quote = Ground(kind="quote", text=text, source_label=ANSWERS_LABEL)
        controls = [("TLS 1.3 everywhere", ANSWER)]
        assert self.reached(sample_threat(grounds=[quote]), controls) == (
            "stride/S-01",
        )

    def test_a_control_s_line_of_another_fact_is_not_reached(self):
        place = UnknownRef(element_id=ASKED.element_id, attribute="authentication")
        other = FactAnswer(key=place.key, value="mTLS")
        quote = Ground(
            kind="quote",
            text=control_line("Edge TLS", other),
            source_label=ANSWERS_LABEL,
        )
        controls = [("Edge TLS", other)]
        assert self.reached(sample_threat(grounds=[quote]), controls) == ()

    def test_a_quote_from_another_source_is_not_reached(self):
        quote = Ground(kind="quote", text=fact_line(ANSWER), source_label="description")
        assert self.reached(sample_threat(grounds=[quote])) == ()


class TestACorrectionReachesTheRowItsAnswerWrote:
    """A finding that grounds on the stated row an answer wrote rests on that
    answer, so a correction of it reaches the finding (#2307 A3). A row at the
    same place that another answer wrote rests on that other answer."""

    OPEN = Assertion(
        subject=PROCESS,
        predicate="record-attribution",
        value=UNKNOWN,
        reason="silent",
        basis="inferred",
        origin="assertion-pass",
        explanation="the notes do not say",
    )
    PLACE = FactAnswer(
        key=UnknownRef(assertion=assertion_id(OPEN)).key, value="principal"
    )
    KIND = kind_answer(PROCESS, "audit-evidence", records_actor="yes")

    def reached(self, answers, corrections, controls=()):
        """The findings a correction reaches, each grounded on the one
        ``record-attribution`` row that ``answers`` wrote."""
        held = AssertionCatalog(
            subjects=[Subject(id=PROCESS, type="component", label="Web app")],
            entries=[self.OPEN],
        )
        catalog, _ = apply_answers(held, valid_model(), [], answers, controls)
        (row,) = [
            row
            for row in answers_of(catalog)(PROCESS, "record-attribution").rows
            if row.origin == "answer"
        ]
        ground = Ground(kind="assertion", assertion=assertion_id(row))
        analyses = [sample_analysis([sample_threat(grounds=[ground])])]
        return corrected_findings(
            analyses,
            answers,
            corrections,
            RecordGraph.of_extracted(valid_model(), catalog),
            controls,
        )

    def test_an_assertion_answer_s_row(self):
        changed = self.PLACE.model_copy(update={"value": UNKNOWN})
        assert self.reached([self.PLACE], [changed]) == ("stride/S-01",)

    def test_a_question_kind_answer_s_part_row(self):
        changed = kind_answer(PROCESS, "audit-evidence", records_actor="no")
        assert self.reached([self.KIND], [changed]) == ("stride/S-01",)

    def test_a_kind_correction_misses_the_assertion_answer_s_row(self):
        """The assertion answer writes the place, so the part writes no row."""
        changed = kind_answer(PROCESS, "audit-evidence", records_actor="no")
        assert self.reached([self.PLACE, self.KIND], [changed]) == ()

    def test_an_assertion_correction_misses_the_part_row(self):
        """An unknown assertion answer writes nothing, so the row is the part's."""
        unknown = self.PLACE.model_copy(update={"value": UNKNOWN})
        assert self.reached([unknown, self.KIND], [self.PLACE]) == ()

    def test_a_detail_that_ends_like_a_control_s_name(self):
        """The row quotes the whole line, whatever its detail says."""
        fact = self.PLACE.model_copy(update={"detail": 'ok From the Control "x'})
        changed = fact.model_copy(update={"value": UNKNOWN})
        assert self.reached([fact], [changed]) == ("stride/S-01",)

    @pytest.mark.parametrize("fact", [PLACE, KIND], ids=["assertion", "kind"])
    def test_a_row_a_control_wrote(self, fact):
        """The row quotes the Control's line, which names the Control."""
        changed = fact.model_copy(update={"value": UNKNOWN, "facets": None})
        controls = [("Audit log", fact)]
        assert self.reached([fact], [changed], controls) == ("stride/S-01",)


class TestWhereALineStatesTheAnswer:
    """``stated_spans`` places the answer's value and detail in its normalized line."""

    @pytest.mark.parametrize(
        "fact",
        [
            ANSWER,
            ANSWER.model_copy(update={"value": "**TLS**   \u201c1.3\u201d"}),
            ANSWER.model_copy(update={"detail": "Behind  the *edge* proxy"}),
            ANSWER.model_copy(update={"value": "  TLS 1.3  "}),
            kind_answer(PROCESS, "audit-evidence", records_actor="yes"),
        ],
        ids=["attribute", "markup", "detail", "padded", "question"],
    )
    def test_each_span_holds_the_answer_s_words(self, fact):
        line = normalize(fact_line(fact))
        words = [fact.value, *([fact.detail] if fact.detail else [])]
        # A padded word keeps one space at each edge, inside its quotes.
        assert [line[start:end].strip() for start, end in stated_spans(fact)] == [
            normalize(word) for word in words
        ]
        assert normalize(control_line("Edge", fact)).startswith(line)

    def test_the_line_ends_each_of_the_answer_s_words_with_a_quote_and_a_stop(self):
        """``stated_spans`` finds the words by how each sentence ends."""
        fact = ANSWER.model_copy(update={"detail": "behind the edge proxy"})
        assert fact_line(fact) == (
            f'The encryption_in_transit of {ASKED.element_id} is "TLS 1.3".'
            ' The submitter adds: "behind the edge proxy".'
        )
