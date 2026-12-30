"""A set of answers applies in whole or not at all (ADR 0180, section 5).

The service tries every answer that a job would hold on a copy, before it
stores one of them. The run takes the same steps, and fails where a part of
its answers is lost.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import replace
from unittest.mock import Mock

import pytest

from katra import answer_state, graph, links
from katra.answer_sets import NO_SENT_ANSWERS, AnswerSet, SentAnswers
from katra.answer_state import (
    Answers,
    AnswerState,
    ResumedJob,
    SavedAnswers,
    SavedDraft,
)
from katra.assertions import (
    ABSENT,
    CROSS_CONFLICTS,
    EQUIVALENT_FACTS,
    MAX_SUBJECTS,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    SpanSection,
    Subject,
    assertion_id,
    support_span,
)
from katra.carried_renames import ElementRename
from katra.claims import UnknownRef
from katra.execution import GraphFailed
from katra.fact_answers import (
    MAX_HELD_FACTS,
    FactAnswer,
    fact_label,
    fact_line,
    key_ref,
    merged_facts,
    with_element,
)
from katra.job_answers import (
    AnswersSaved,
    DraftSaved,
    JobSaveConflict,
    NotAdmitted,
    Started,
)
from katra.job_controls import CopiedControl, LeftOutScope, resolutions
from katra.jobs import Checkpoint, JobRecord, Resumption
from katra.links import (
    AnswersLostError,
    LinkAnswer,
    apply_answers,
    new_model_issues,
    tried_losses,
    with_link_answers,
)
from katra.pipeline import answered_state
from katra.question_kinds import QUESTION_KINDS
from katra.sections import sections_of
from katra.sources import Source, SourceLimits
from katra.system_model import ElementControl, SystemModel
from tests import test_cross_predicate_conflicts, test_job_store, test_webapp
from tests.factories import (
    HANG_SECONDS,
    WEB_OWNER,
    admit,
    asking_threat,
    memory_store,
    sample_report,
    sample_selection,
    valid_model,
)
from tests.test_answer_admission import (
    CREDENTIALS,
    answer,
    finished_asking,
    with_credentials,
)
from tests.test_answer_state import ENCRYPTED, _copied, waiting
from tests.test_contradicted_answers import LOGIN
from tests.test_job_answers import operations
from tests.test_links import FRAMEWORKS, KEYS, FakeContext
from tests.test_part_rows import kind_answer
from tests.test_projection_record import stored
from tests.test_questions import DESCRIPTION, resume
from tests.test_webapp import SAME_ORIGIN
from tests.test_webapp_questions import seeded_client

#: The shipped tier config, as the webapp tests build it.
tiers = test_webapp.tiers
#: A store of each backend pair, as the store tests build it.
new_store = test_job_store.new_store
store = test_job_store.store

ROOMY = SourceLimits(max_total_bytes=1_000_000, max_sources=10)
WEB_APP = "process:web-app"
EXPOSURE = (WEB_APP, "exposure", "", "", "", "")
REACHABILITY = (WEB_APP, "", "", "", "reachability", "")
CLASSIFICATION = ("store:orders-db", "data_classification", "", "", "", "")


def in_parts(key, facets, detail=""):
    """An answer to a Question Kind, by its parts."""
    return FactAnswer(key=key, facets=facets, detail=detail)


#: The parts of the question :data:`AUDIT`.
PARTS = ("records-actor", "record-protected")
INTERNAL = FactAnswer(key=EXPOSURE, value="internal")
#: An answer whose detail repeats the line of :data:`INTERNAL`, so that a quote
#: of that line names two places of the answers Source.
REPEATS = in_parts(REACHABILITY, {"named-callers": "yes"}, detail=fact_line(INTERNAL))
PUBLIC = FactAnswer(key=CLASSIFICATION, value="public")
#: An earlier "I don't know" to each of the three, which a pause can change.
UNSURE = (
    FactAnswer(key=EXPOSURE, value="unknown"),
    in_parts(REACHABILITY, {"named-callers": "unknown"}),
    FactAnswer(key=CLASSIFICATION, value="unknown"),
)

#: A report whose finding waits on each fact of the three answers.
ASKING = sample_report(
    [asking_threat(*(key_ref(fact.key) for fact in (INTERNAL, REPEATS, PUBLIC)))]
)

#: What the Source leaves open about the web app.
OPEN_EXPOSURE = Assertion(
    subject=WEB_APP,
    predicate="internet-exposure",
    value="unknown",
    basis="stated",
    origin="assertion-pass",
    reason="silent",
)


def open_model() -> SystemModel:
    """The shared model with an open exposure and an open classification."""
    model = valid_model()
    model.processes[0].exposure = "unknown"
    model.data_stores[0].data_classification = "unknown"
    model.assumptions = []
    return model


def checkpoint(*others: Subject) -> Checkpoint:
    """A checkpoint whose catalog holds :data:`OPEN_EXPOSURE`, and one row
    about each of ``others``."""
    rows = [
        OPEN_EXPOSURE.model_copy(
            update={"subject": subject.id, "predicate": "credential-rotation"}
        )
        for subject in others
    ]
    web_app = Subject(id=WEB_APP, type="component", label="Web App")
    return Checkpoint(
        system_model=open_model(),
        assertions=AssertionRecord(
            proposed=1 + len(rows),
            catalog=AssertionCatalog(
                subjects=[web_app, *others], entries=[OPEN_EXPOSURE, *rows]
            ),
        ),
    )


def paused(*held: FactAnswer, **changes) -> AnswerState:
    """A job at its pause whose earlier saves gave ``held``."""
    changes = {
        "checkpoint": checkpoint(),
        "sources": (DESCRIPTION,),
        "answers": AnswerSet(facts=held),
        **changes,
    }
    return waiting(**changes)


def sent(*facts: FactAnswer, save: bool = True, revision: int = 3) -> Answers:
    return Answers(given=SentAnswers(facts=facts), save=save, revision=revision)


def reported(earlier=(), start: Checkpoint | None = None):
    """The stored Report of a run that answered ``earlier``."""
    return stored(resume(checkpoint() if start is None else start, earlier))


def of_report(report, *earlier: FactAnswer, **changes) -> AnswerState:
    """The state of the job that wrote ``report`` from ``earlier``, whose
    questions name each fact of this module."""
    return paused(
        *earlier,
        checkpoint=Checkpoint.of_report(report),
        analyses=ASKING.analyses,
        waiting=False,
        **changes,
    )


AUDIT = ("store:orders-db", "", "", "", "audit-evidence", "")
#: A question that takes one value and has no parts.
INTEGRITY = ("store:orders-db", "", "", "", "stored-copy-integrity", "")
AUDITED = in_parts(AUDIT, {"records-actor": "yes"})
UNAUDITED = in_parts(AUDIT, {"records-actor": "unknown"})


def full() -> Checkpoint:
    """A checkpoint at the subject limit, which :data:`AUDITED` goes over."""
    return checkpoint(
        *(
            Subject(id=f"credential:key-{at}", type="credential", label=f"key {at}")
            for at in range(MAX_SUBJECTS - 1)
        )
    )


def twins() -> tuple[CopiedControl, CopiedControl]:
    """Two Controls that write one fact, with one name in two cases."""
    document = ENCRYPTED | {
        "scope": {"type": "process", "name": "Web App", "aliases": []},
        "facts": [{"key": ["", "exposure", "", "", "", ""], "value": "internal"}],
    }
    other = document | {"id": f"control-{'b' * 32}", "name": "ENCRYPTED"}
    return _copied(document), _copied(other)


class TestTheAdmission:
    @pytest.mark.parametrize("save", [True, False])
    def test_an_answer_that_the_gate_would_remove_refuses_the_whole_request(self, save):
        with pytest.raises(ValueError, match="another answer repeats its text") as said:
            paused(*UNSURE).answer(
                sent(PUBLIC, INTERNAL, REPEATS, save=save), limits=ROOMY
            )

        assert "facts[1]" in str(said.value)
        assert "facts[0]" not in str(said.value)
        assert INTERNAL.value not in str(said.value)

    def test_the_same_answers_without_the_repeat_are_stored_and_started(self):
        plain = REPEATS.model_copy(update={"detail": ""})
        facts = (INTERNAL, plain, PUBLIC)

        kept = paused(*UNSURE).answer(sent(*facts), limits=ROOMY)
        begun = paused(*UNSURE).answer(sent(*facts, save=False), limits=ROOMY)

        assert isinstance(kept, SavedAnswers)
        assert isinstance(begun, ResumedJob)
        assert kept.answers.facts == begun.answers.facts == facts

    def test_an_answer_of_an_earlier_save_is_named_by_its_question(self):
        """The new answer takes the row of the answer that the job holds."""
        with pytest.raises(ValueError, match='would lose the answer to "') as said:
            paused(INTERNAL, UNSURE[1]).answer(sent(REPEATS), limits=ROOMY)
        assert "facts[" not in str(said.value)

    def test_a_draft_that_the_follow_up_would_lose_is_refused(self):
        state = of_report(reported())
        kept = state.answer(sent(INTERNAL), limits=ROOMY)

        later = replace(state, draft=kept.draft)
        with pytest.raises(ValueError, match="another answer repeats its text"):
            later.answer(sent(REPEATS), limits=ROOMY)

    def test_an_answer_over_the_subject_limit_is_refused(self):
        """The gate would drop the whole catalog."""
        state = paused(*UNSURE, UNAUDITED, checkpoint=full())

        assert isinstance(state.answer(sent(INTERNAL), limits=ROOMY), SavedAnswers)
        with pytest.raises(ValueError, match=f"{MAX_SUBJECTS} subjects"):
            state.answer(sent(AUDITED), limits=ROOMY)

    def test_two_controls_whose_lines_read_alike_are_refused_by_name(self):
        """The line of a Control ends with its name, and the gate folds the
        case. The continue of a job that asks nobody is refused too."""
        state = paused(controls=twins(), asks=False)

        with pytest.raises(ValueError, match="from the Control “Encrypted”"):
            state.answer(Answers(revision=3), limits=ROOMY)
        one = replace(state, controls=state.controls[:1])
        assert isinstance(one.answer(Answers(revision=3), limits=ROOMY), ResumedJob)

    def test_a_link_answer_is_named_by_its_position(self):
        """The gate removes no link row of a valid set, so the test makes the
        loss."""
        link = LinkAnswer(principal="clerk", element=WEB_APP)
        lost = links.AnswerLosses(rows=(links.LostRow(link, "", ()),))
        state = paused()

        said = state._loss_refusal(lost, AnswerSet(links=(link,)), (), NO_SENT_ANSWERS)
        placed = state._loss_refusal(
            lost, AnswerSet(links=(link,)), (), SentAnswers(links=(link,))
        )

        assert 'the match of "clerk" to an element of your system' in said
        assert "links[0]" in placed

    def test_a_lost_row_of_a_source_is_a_loss(self):
        """The record loses a row of a Source and no row of an answer. The test
        makes the loss."""
        start = checkpoint(Subject(id="credential:key", type="credential", label="key"))
        held = start.assertions
        lost = held.catalog.entries[-1]
        catalog = held.catalog.model_copy(update={"entries": held.catalog.entries[:-1]})
        after = held.model_copy(update={"catalog": catalog})

        losses = links.answer_losses(
            held, after, start.system_model, {}, (), (), (), sections=()
        )

        assert losses
        assert losses == links.AnswerLosses(sources=frozenset({assertion_id(lost)}))
        assert "the analysis would lose these answers" in paused()._loss_refusal(
            losses, AnswerSet(), (), NO_SENT_ANSWERS
        )

    def test_a_row_of_a_section_passes_the_gate_of_the_trial(self, seen):
        """The trial splits the Source as the run does, so the quote names a
        section of the job."""
        text = "\n\n".join(f"Key {at} rotates each month." for at in range(200))
        source = Source(kind="description", label="Keys", text=text)
        _, section, *_ = sections_of(source)
        quote = support_span(section.text.split("\n")[0], "Keys", text)
        place = SpanSection(start=section.start, end=section.end)
        row = OPEN_EXPOSURE.model_copy(
            update={
                "subject": "credential:key",
                "predicate": "credential-rotation",
                "value": "rotated",
                "reason": None,
                "support": [quote.model_copy(update={"section": place})],
            }
        )
        held = checkpoint(Subject(id="credential:key", type="credential", label="key"))
        held.assertions.catalog.entries[1] = row

        state = paused(*UNSURE, checkpoint=held, sources=(source,))
        assert isinstance(state.answer(sent(INTERNAL), limits=ROOMY), SavedAnswers)

        ((_, record),) = seen
        assert record.quarantined == []
        assert row in record.catalog.entries

    def test_a_fault_of_the_stored_record_refuses_no_answer(self):
        """The quote of the row is in no Source, so the record loses the row
        with no answer too."""
        quote = support_span("Keys rotate.", "gone", "Keys rotate.")
        broken = OPEN_EXPOSURE.model_copy(
            update={
                "subject": "credential:key",
                "predicate": "credential-rotation",
                "value": "rotated",
                "reason": None,
                "support": [quote],
            }
        )
        held = checkpoint(Subject(id="credential:key", type="credential", label="key"))
        held.assertions.catalog.entries[1] = broken

        kept = paused(*UNSURE, checkpoint=held).answer(sent(INTERNAL), limits=ROOMY)

        assert isinstance(kept, SavedAnswers)


CAPACITY = (WEB_APP, "", "", "", "capacity-limits", "")


class TestTheSavesWithNoAnswer:
    """A save of the renames alone, or of the resolution of the Controls
    alone, changes the answers that the job would hold."""

    def renamed(self, *held: FactAnswer) -> tuple[AnswerState, Answers]:
        """A job that carries an answer about an element that its model names
        otherwise, and the save that renames it."""
        facets = {QUESTION_KINDS["capacity-limits"].facets[0].id: "yes"}
        old = in_parts(with_element(CAPACITY, "process:old-app"), facets)
        rename = ElementRename(earlier="process:old-app", element=WEB_APP)
        state = paused(*held, carried_in=AnswerSet(facts=(old,)))
        return state, Answers(renames=[rename], save=True, revision=3)

    def test_a_rename(self):
        facets = {QUESTION_KINDS["capacity-limits"].facets[0].id: "yes"}
        line = fact_line(in_parts(CAPACITY, facets))
        repeats = FactAnswer(key=CLASSIFICATION, value="public", detail=line)

        state, save = self.renamed(PUBLIC)
        assert isinstance(state.answer(save, limits=ROOMY), SavedAnswers)
        state, save = self.renamed(repeats)
        with pytest.raises(ValueError, match="another answer repeats its text"):
            state.answer(save, limits=ROOMY)
        with_answer = replace(save, given=SentAnswers(facts=(repeats,)))
        with pytest.raises(ValueError, match="another answer repeats its text"):
            state.answer(with_answer, limits=ROOMY)

    def test_a_resolution_of_the_controls(self):
        """A twin that the save ticks is refused. Where the job applies both
        already, a save that keeps them lands."""
        applied = paused(controls=twins())
        given = applied.checkpoint.scope_graph()
        first, second = resolutions(applied.controls, None, given)
        left_out = LeftOutScope(control=second.control, reason="unticked")
        before = replace(applied, scopes=(first, left_out))
        save = Answers(save=True, resolves_controls=True, revision=3)

        now = replace(before, scopes=(first, second), stored=before)
        with pytest.raises(ValueError, match="from the Control “Encrypted”"):
            now.answer(save, limits=ROOMY)
        kept = replace(applied, scopes=(first, second), stored=applied)
        assert isinstance(kept.answer(save, limits=ROOMY), SavedAnswers)


class TestAnswersFromBeforeTheCheck:
    """A stored job can hold a set that the check refuses. The submitter can
    always send another answer, and can change the one at fault."""

    def test_a_save_lands_where_the_held_answers_are_over_the_subject_limit(self):
        """The gate drops the whole catalog, so the row of the new answer is
        lost for the reason that the held answers give."""
        state = paused(*UNSURE, AUDITED, checkpoint=full())

        assert isinstance(state.answer(sent(INTERNAL), limits=ROOMY), SavedAnswers)
        with pytest.raises(ValueError, match=f"{MAX_SUBJECTS} subjects"):
            state.answer(sent(INTERNAL, save=False), limits=ROOMY)
        way_out = sent(UNAUDITED, INTERNAL, save=False)
        assert isinstance(state.answer(way_out, limits=ROOMY), ResumedJob)

    def test_a_save_of_another_answer_lands_and_the_start_names_the_fault(self):
        state = paused(INTERNAL, REPEATS, UNSURE[2])

        kept = state.answer(sent(PUBLIC), limits=ROOMY)
        assert kept.answers.facts == (INTERNAL, REPEATS, PUBLIC)

        with pytest.raises(ValueError, match="another answer repeats its text"):
            state.answer(Answers(revision=3), limits=ROOMY)

    @pytest.mark.parametrize(
        "way_out",
        [
            FactAnswer(key=EXPOSURE, value="unknown"),
            FactAnswer(key=EXPOSURE, value="internet-facing"),
            REPEATS.model_copy(update={"detail": "only staff"}),
        ],
        ids=["i-dont-know", "another-value", "another-detail"],
    )
    def test_a_change_of_the_answer_starts_the_job(self, way_out):
        state = paused(INTERNAL, REPEATS)
        started = state.answer(sent(way_out, save=False), limits=ROOMY)
        assert isinstance(started, ResumedJob)

    def test_a_draft_takes_another_answer_and_a_changed_one_starts(self):
        state = of_report(reported(), draft=SentAnswers(facts=(INTERNAL, REPEATS)))

        assert state.answer(sent(PUBLIC), limits=ROOMY).draft.facts[-1] == PUBLIC
        with pytest.raises(ValueError, match="another answer repeats its text"):
            state.answer(sent(PUBLIC, save=False), limits=ROOMY)
        changed = FactAnswer(key=EXPOSURE, value="internet-facing")
        started = state.answer(sent(changed, save=False), limits=ROOMY)
        assert isinstance(started, ResumedJob)

    def test_a_follow_up_of_a_report_that_lost_an_answer_runs(self, monkeypatch):
        """The run of the report lost the row, and says so. The follow-up
        starts, and its run does not fail on that row."""
        with monkeypatch.context() as before:
            before.setattr("katra.graph._fail_on_losses", lambda *_: None)
            report = reported([INTERNAL, REPEATS])
        assert [row.codes for row in report.assertions.quarantined] == [
            ["ambiguous-span"]
        ]
        state = of_report(report, INTERNAL, REPEATS)

        started = state.answer(sent(PUBLIC, save=False), limits=ROOMY)
        second = resume(started.checkpoint, started.answers.facts, given=[DESCRIPTION])

        assert second.system_model.data_stores[0].data_classification == "public"


@pytest.fixture
def seen(monkeypatch):
    """The model and the record of each pass of the gate."""
    passes = []
    gate = AssertionRecord.over.__func__

    def over(cls, catalog, model, *args, **kwargs):
        record = gate(cls, catalog, model, *args, **kwargs)
        passes.append((model, record))
        return record

    monkeypatch.setattr(AssertionRecord, "over", classmethod(over))
    return passes


class TestTheRun:
    @pytest.mark.parametrize(
        "facts", [(INTERNAL,), (INTERNAL, PUBLIC), (INTERNAL, REPEATS)]
    )
    def test_the_run_writes_what_the_admission_tried(self, facts, seen):
        """The two take the same steps, so the record and the model are equal,
        and a set with a loss fails the run."""
        start = checkpoint()
        losses = tried_losses(
            start.system_model,
            start.assertions,
            with_link_answers([DESCRIPTION], [], facts),
            [],
            facts,
            (),
            notes=True,
        )
        tried = seen[0]
        seen.clear()
        assert bool(losses) == (REPEATS in facts)
        if losses:
            with pytest.raises(GraphFailed, match="ambiguous-span"):
                resume(start, facts)
        else:
            resume(start, facts)
        assert seen[0] == tried

    def test_a_run_that_builds_its_own_catalog_keeps_the_loss_as_an_issue(self):
        """No admission tried the answers on that catalog, so the run of the
        ``answered`` mode of the evals does not fail."""
        facts = [INTERNAL, REPEATS]
        sources = with_link_answers([DESCRIPTION], [], facts)
        state = answered_state(open_model(), [], facts)
        ctx = FakeContext(
            assertion_proposal={"assertions": []},
            source_texts={source.label: source.text for source in sources},
            fact_answers=state["fact_answers"],
        )
        model = SystemModel.model_validate(state["valid_model"])

        record = graph._resolve_assertions(KEYS.state(ctx), model, FRAMEWORKS)

        assert [issue.code for issue in record.issues] == ["ambiguous-span"]
        assert answered_state(open_model(), [], [NO_ZONE])["valid_model"]

    def test_the_failure_says_no_word_of_an_answer(self):
        with pytest.raises(GraphFailed) as failed:
            resume(checkpoint(), [INTERNAL, REPEATS])
        assert isinstance(failed.value.cause, AnswersLostError)
        assert "1 answer rows" in str(failed.value)
        assert WEB_APP not in str(failed.value)


NO_ZONE = FactAnswer(key=(WEB_APP, "trust_zone", "", "", "", ""), value="boundary:gone")


class TestTheAnsweredModel:
    """The validity gate reads the model with each answer in it."""

    def test_a_held_answer_that_the_gate_refuses_starts_no_job(self):
        """The check of one answer refuses this value, so only an answer that
        the job holds already can have it."""
        state = paused(NO_ZONE, *UNSURE)

        with pytest.raises(ValueError, match="the whole request") as said:
            state.answer(Answers(revision=3), limits=ROOMY)
        assert "trust zone" in str(said.value) or "trust boundary" in str(said.value)
        assert NO_ZONE.value not in str(said.value)
        assert isinstance(state.answer(sent(PUBLIC), limits=ROOMY), SavedAnswers)
        with pytest.raises(AnswersLostError, match="1 new issues"):
            resume(checkpoint(), [NO_ZONE])

    def test_an_issue_of_the_model_itself_is_not_new(self):
        model = open_model()
        model.data_stores[0].assets = ["a tag of the deployment"]
        answered = model.model_copy(deep=True)
        assert new_model_issues(open_model(), answered) != ()
        assert new_model_issues(model, answered) == ()


ORDERS_DB = "store:orders-db"
CLERK = "principal:clerk"
SUBJECTS_HELD = [
    Subject(id=CLERK, type="principal", label="clerk"),
    Subject(id=WEB_APP, type="component", label="Web App"),
    Subject(id=ORDERS_DB, type="component", label="Orders DB"),
]


def open_row(subject: str, predicate: str) -> Assertion:
    """What the Source leaves open about ``subject``."""
    return OPEN_EXPOSURE.model_copy(update={"subject": subject, "predicate": predicate})


#: A settled fact about the principal, so that its link question is asked.
CLERK_FACT = Assertion(
    subject=CLERK,
    predicate="mfa-requirement",
    value=ABSENT,
    basis="inferred",
    origin="assertion-pass",
    explanation="the notes describe it",
)
OPEN_ROWS = [
    open_row(CLERK, "represented-by"),
    open_row(ORDERS_DB, "record-attribution"),
    open_row(WEB_APP, "internet-exposure"),
    open_row(WEB_APP, "network-membership"),
]


def at_row(predicate: str, value: str) -> FactAnswer:
    """An answer to the open row of ``predicate``."""
    (row,) = (row for row in OPEN_ROWS if row.predicate == predicate)
    return FactAnswer(key=("", "", assertion_id(row), "", "", ""), value=value)


def linked(element: str) -> LinkAnswer:
    return LinkAnswer(principal="clerk", element=element)


def recorded(value: str) -> FactAnswer:
    return in_parts(AUDIT, {"records-actor": value})


def reached(value: str) -> FactAnswer:
    return in_parts(REACHABILITY, {"internet": value})


#: Two answers that state two things about one fact, through two questions.
CONTRADICTIONS = {
    "a link and a row": (linked(WEB_APP), at_row("represented-by", ORDERS_DB)),
    "no link and a row": (linked("none"), at_row("represented-by", ORDERS_DB)),
    "a row and a part": (at_row("record-attribution", ABSENT), recorded("yes")),
    "a row of another term and a part": (
        at_row("record-attribution", "intermediary"),
        recorded("yes"),
    ),
    "a row and a part that denies it": (
        at_row("record-attribution", "principal"),
        recorded("no"),
    ),
    "an attribute and a row": (
        INTERNAL,
        at_row("internet-exposure", "internet-facing"),
    ),
    "an attribute and a part": (INTERNAL, reached("yes")),
}

#: Two answers that can both hold.
AGREEMENTS = {
    "a link and a row": (linked(ORDERS_DB), at_row("represented-by", ORDERS_DB)),
    "a row and a part": (at_row("record-attribution", "principal"), recorded("yes")),
    "a row and a part that denies the yes": (
        at_row("record-attribution", "intermediary"),
        recorded("no"),
    ),
    "a row and a part with no answer": (
        at_row("record-attribution", ABSENT),
        recorded("unknown"),
    ),
    "a row with no answer and a link": (
        at_row("represented-by", "unknown"),
        linked(WEB_APP),
    ),
    "an attribute and a row": (INTERNAL, at_row("internet-exposure", "internal")),
    "an attribute and a part": (INTERNAL, reached("no")),
}

TWO_QUESTIONS = sample_report(
    [
        asking_threat(
            *(UnknownRef(assertion=assertion_id(row)) for row in OPEN_ROWS),
            *(key_ref(key) for key in (AUDIT, REACHABILITY, EXPOSURE)),
        )
    ]
)


def split(given) -> SentAnswers:
    return SentAnswers(
        links=tuple(one for one in given if isinstance(one, LinkAnswer)),
        facts=tuple(one for one in given if isinstance(one, FactAnswer)),
    )


def twice_asked(*rows: Assertion) -> Checkpoint:
    """A checkpoint whose questions ask one fact in two ways."""
    entries = [CLERK_FACT, *OPEN_ROWS, *rows]
    return Checkpoint(
        system_model=open_model(),
        assertions=AssertionRecord(
            proposed=len(entries),
            catalog=AssertionCatalog(subjects=SUBJECTS_HELD, entries=entries),
        ),
    )


def two_ways(*earlier, waiting: bool = True, **changes) -> AnswerState:
    """A job whose questions ask each fact of :data:`OPEN_ROWS`, at its pause
    or finished, that holds the answers ``earlier``."""
    held = split(earlier)
    unsure = tuple(
        FactAnswer(key=("", "", assertion_id(row), "", "", ""), value="unknown")
        for row in OPEN_ROWS
    )
    asked = (*unsure, recorded("unknown"), reached("unknown"), UNSURE[0])
    changes = {
        "checkpoint": twice_asked(),
        "analyses": () if waiting else TWO_QUESTIONS.analyses,
        "waiting": waiting,
        "answers": AnswerSet(
            links=held.links,
            facts=tuple(merged_facts(asked, held.facts)),
        ),
        **changes,
    }
    return paused(**changes)


def sending(*given, save: bool = True) -> Answers:
    return Answers(given=split(given), save=save, revision=3)


def answers_in(state: AnswerState, outcome) -> list[Assertion]:
    """The answer rows that a run of ``outcome`` writes."""
    held = outcome.draft if isinstance(outcome, SavedDraft) else outcome.answers
    catalog = state.checkpoint.assertion_catalog
    assert catalog is not None
    written, issues = apply_answers(
        catalog,
        state.checkpoint.system_model,
        held.links,
        held.facts,
    )
    assert issues == []
    return [row for row in written.entries if row.origin == "answer"]


@pytest.mark.parametrize("waiting", [True, False], ids=["pause", "follow-up"])
@pytest.mark.parametrize("save", [True, False], ids=["save", "start"])
class TestTwoAnswersToOneFact:
    """Two questions can ask one fact. Two answers that state two things about
    it refuse the whole request, and two that agree apply."""

    @pytest.mark.parametrize("given", CONTRADICTIONS.values(), ids=CONTRADICTIONS)
    def test_a_contradiction_is_refused_and_names_both_questions(
        self, given, save, waiting
    ):
        state = two_ways(waiting=waiting)

        with pytest.raises(ValueError, match="two different things") as said:
            state.answer(sending(*given, save=save), limits=ROOMY)

        labels = [
            'the match of "clerk" to an element of your system'
            if isinstance(one, LinkAnswer)
            else fact_label(one.key, state.checkpoint.graph())
            for one in given
        ]
        assert all(label in str(said.value) for label in labels)
        assert "facts[" not in str(said.value)

    @pytest.mark.parametrize("given", CONTRADICTIONS.values(), ids=CONTRADICTIONS)
    @pytest.mark.parametrize("last", [0, 1])
    def test_a_later_answer_does_not_displace_an_earlier_one(
        self, given, last, save, waiting
    ):
        """A pause that holds the link of a principal asks no link question
        about it."""
        state = two_ways(given[1 - last], waiting=waiting)

        with pytest.raises(ValueError, match="two different things|asked no question"):
            state.answer(sending(given[last], save=save), limits=ROOMY)

    @pytest.mark.parametrize("given", AGREEMENTS.values(), ids=AGREEMENTS)
    def test_two_answers_that_agree_apply(self, given, save, waiting):
        state = two_ways(waiting=waiting)

        outcome = state.answer(sending(*given, save=save), limits=ROOMY)

        assert len(answers_in(state, outcome)) == 1

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (linked(WEB_APP), linked(ORDERS_DB)),
            (at_row("represented-by", WEB_APP), at_row("represented-by", ORDERS_DB)),
            (recorded("yes"), recorded("no")),
            (INTERNAL, FactAnswer(key=EXPOSURE, value="internet-facing")),
        ],
        ids=["link", "row", "part", "attribute"],
    )
    def test_a_revision_of_an_answer_replaces_it(self, before, after, save, waiting):
        state = two_ways(before, waiting=waiting)

        outcome = state.answer(sending(after, save=save), limits=ROOMY)

        (row,) = answers_in(state, outcome)
        assert row.value in (ORDERS_DB, ABSENT, "internet-facing")

    def test_both_answers_can_change_together(self, save, waiting):
        agreed = AGREEMENTS["a link and a row"]
        state = two_ways(
            linked(WEB_APP), at_row("represented-by", WEB_APP), waiting=waiting
        )

        outcome = state.answer(sending(*agreed, save=save), limits=ROOMY)

        (row,) = answers_in(state, outcome)
        assert row.value == ORDERS_DB


class TestAnAnswerBesideTheAnswerOfAnother:
    def test_two_mechanisms_of_one_attribute_are_both_kept(self):
        """The predicate holds several values, so the row stays beside the
        answer to the attribute."""
        model = open_model()
        flow = model.data_flows[0]
        login = flow.id
        flow.authentication = ElementControl(state="unknown")
        silent = open_row(login, "authentication-mechanism")
        catalog = AssertionCatalog(
            subjects=[Subject(id=login, type="interaction", label=flow.name)],
            entries=[silent],
        )
        facts = [
            FactAnswer(key=(login, "authentication", "", "", "", ""), value="SSO"),
            FactAnswer(key=("", "", assertion_id(silent), "", "", ""), value="a token"),
        ]
        start = Checkpoint(
            system_model=model,
            assertions=AssertionRecord(proposed=1, catalog=catalog),
        )

        report = resume(start, facts)

        held = report.assertions
        assert [
            row.value for row in held.catalog.entries if row.origin == "answer"
        ] == ["a token"]
        assert held.issues == []
        assert (
            report.system_model.attribute_value(login, "authentication").detail == "SSO"
        )

    def controlled(self, *earlier, **fact) -> AnswerState:
        """A job with one Control that writes ``fact``, and no own answer to
        its question."""
        key = [*fact.pop("key")]
        named = ("store", "Orders DB") if key[4] else ("process", "Web App")
        scope = {**dict(zip(("type", "name"), named, strict=True)), "aliases": []}
        document = ENCRYPTED | {"scope": scope, "facts": [{"key": key, **fact}]}
        state = two_ways(*earlier, controls=(_copied(document),))
        kept = tuple(
            answer
            for answer in state.answers.facts
            if answer.known or answer.key[1:] != tuple(key[1:])
        )
        return replace(state, answers=state.answers.model_copy(update={"facts": kept}))

    def test_a_part_of_a_control_is_one_of_the_answers(self):
        """The refusal names the Control. An own answer to its question
        replaces its part."""
        facets = {"records-actor": "yes"}
        state = self.controlled(key=("", *AUDIT[1:]), facets=facets)
        own = at_row("record-attribution", ABSENT)

        with pytest.raises(ValueError, match="from the Control “Encrypted”"):
            state.answer(sending(own, save=False), limits=ROOMY)
        way_out = sending(own, recorded("no"), save=False)
        assert isinstance(state.answer(way_out, limits=ROOMY), ResumedJob)

    def test_a_part_of_a_control_beside_an_own_part_names_the_control(self):
        """The two parts are one held answer."""
        other = in_parts(AUDIT, {"record-protected": "yes"})
        state = self.controlled(key=("", *AUDIT[1:]), facets={"records-actor": "yes"})
        own = at_row("record-attribution", ABSENT)

        with pytest.raises(ValueError, match="from the Control “Encrypted” in its"):
            state.answer(sending(own, other), limits=ROOMY)

    @pytest.mark.parametrize("save", [True, False])
    @pytest.mark.parametrize("way", ["own answer", "question", "untick"])
    def test_each_way_out_of_a_contradiction_with_a_control(self, way, save):
        """The own answer to another part is saved, and its save keeps no part
        of the Control."""
        state = self.controlled(key=("", *AUDIT[1:]), facets={"records-actor": "yes"})
        other = in_parts(AUDIT, {"record-protected": "yes"})
        row = at_row("record-attribution", ABSENT)
        state = replace(
            state, answers=state.answer(sending(other), limits=ROOMY).answers
        )
        with pytest.raises(ValueError, match="from the Control “Encrypted”"):
            state.answer(sending(row), limits=ROOMY)

        given = [row]
        if way == "own answer":
            given = [at_row("record-attribution", "principal")]
        elif way == "question":
            given = [row, recorded("no")]
        else:
            unticked = LeftOutScope(control=ENCRYPTED["id"], reason="unticked")
            state = replace(state, scopes=(unticked,), stored=state)
        kept = state.answer(sending(*given, save=save), limits=ROOMY)

        assert isinstance(kept, SavedAnswers if save else ResumedJob)
        (audit,) = (fact for fact in kept.answers.facts if fact.key == AUDIT)
        assert audit.facets.get("records-actor") == (
            {"own answer": None if save else "yes", "question": "no"}.get(way)
        )

    @pytest.mark.parametrize("seed", range(60))
    def test_each_part_is_own_over_control_over_carried(self, seed):
        """A random job against a simple model of each part. A request ticks or
        unticks the Control, and sends parts, a note, or both. A sent part that
        is equal to that of the Control is own only where the job held it. The
        last note that was sent stays."""
        draw = random.Random(seed)

        def parts(least: int) -> dict[str, str]:
            names = draw.sample(PARTS, draw.randint(least, len(PARTS)))
            return {name: draw.choice(["yes", "no", "unknown"]) for name in names}

        # A Control states only a protection.
        control, carried = dict.fromkeys(parts(1), "yes"), parts(0)
        state = self.controlled(key=("", *AUDIT[1:]), facets=control)
        first = draw.choice(["", "the earlier note"])
        earlier = (in_parts(AUDIT, carried, first),) if carried else ()
        state = replace(state, carried_in=AnswerSet(facts=earlier))
        unticked = (LeftOutScope(control=ENCRYPTED["id"], reason="unticked"),)
        own: dict[str, str] = {}
        note, ticked = "", True
        for step in range(8):
            before, ticked = ticked, draw.random() < 0.5
            sent, detail = parts(0), draw.choice(["", f"note {step}"])
            tick = replace(state, scopes=None if ticked else unticked, stored=state)
            given = [in_parts(AUDIT, sent, detail)] if sent or detail else []
            request = replace(sending(*given), resolves_controls=True)
            saved = tick.answer(request, limits=ROOMY)
            state = replace(tick, answers=saved.answers, stored=None)

            stated = control if ticked else {}
            taken = {k: v for k, v in carried.items() if k not in stated | own}
            if given:
                # A save keeps each carried part that the job takes.
                own |= taken
                note = detail or note or (first if taken else "")
                known = control if before or ticked else {}
                own |= {
                    name: value
                    for name, value in sent.items()
                    if name in own or known.get(name) != value
                }
            held = {fact.key: fact for fact in state.held.facts}.get(AUDIT)
            assert (held.facets if held else {}) == carried | stated | own
            assert (held.detail if held else "") == (note or (first if taken else ""))
            dropped = {fact.key: fact for fact in state.carried.dropped.facts}
            assert (dropped[AUDIT].facets if AUDIT in dropped else {}) == {
                name: value
                for name, value in carried.items()
                if name in stated and name not in own
            }

    @pytest.mark.parametrize("seed", range(60))
    def test_one_value_is_own_over_control_over_carried(self, seed):
        """A random job against a simple model of a question that takes one
        value. A request ticks or unticks the Control, and sends a value with
        its note, or a note alone. A value equal to that of the Control is own
        only where the job held a value. A value that replaces another one
        replaces its note too."""
        draw = random.Random(seed)

        def value(*more: str) -> str:
            return draw.choice(["yes", "no", "unknown", *more])

        def given(said: str, note: str) -> tuple[FactAnswer, ...]:
            if said:
                return (FactAnswer(key=INTEGRITY, value=said, detail=note),)
            return (in_parts(INTEGRITY, {}, note),) if note else ()

        carried = value(""), draw.choice(["", "the earlier note"])
        state = self.controlled(key=("", *INTEGRITY[1:]), value="yes")
        state = replace(state, carried_in=AnswerSet(facts=given(*carried)))
        unticked = (LeftOutScope(control=ENCRYPTED["id"], reason="unticked"),)
        own, ticked = ("", ""), True
        for step in range(8):
            before, ticked = ticked, draw.random() < 0.5
            sent = value("", ""), draw.choice(["", f"note {step}"])
            tick = replace(state, scopes=None if ticked else unticked, stored=state)
            request = replace(sending(*given(*sent)), resolves_controls=True)
            saved = tick.answer(request, limits=ROOMY)
            state = replace(tick, answers=saved.answers, stored=None)

            if any(sent):
                kept_out = own[0] or (ticked and carried[0])
                said = own[0] or ("" if kept_out else carried[0])
                own = (sent[0] or said, sent[1])
                if own[0] == "yes" and (before or ticked) and not said:
                    own = ("", own[1])
            stated = "yes" if ticked else ""
            taken = ("", "") if own[0] or (ticked and carried[0]) else carried
            said = own[0] or stated or taken[0]
            note = own[1] or taken[1]
            held = {fact.key: fact for fact in state.held.facts}.get(INTEGRITY)
            assert (held,) == (given(said, note) or (None,))
            stored = [one for one in state.answers.facts if one.key == INTEGRITY]
            assert stored == list(given(*own))
            dropped = [
                one for one in state.carried.dropped.facts if one.key == INTEGRITY
            ]
            assert dropped == (
                list(given(*carried)) if ticked and carried[0] and not own[0] else []
            )

    def test_an_attribute_of_a_control_is_one_of_the_answers(self):
        state = self.controlled(key=("", *EXPOSURE[1:]), value="internal")
        own = reached("yes")

        with pytest.raises(ValueError, match="from the Control “Encrypted”"):
            state.answer(sending(own), limits=ROOMY)
        facing = FactAnswer(key=EXPOSURE, value="internet-facing")
        way_out = sending(own, facing)
        assert isinstance(state.answer(way_out, limits=ROOMY), SavedAnswers)

    def test_an_answer_to_another_part_lands_beside_a_stored_contradiction(self):
        pair = CONTRADICTIONS["a row and a part"]
        other = in_parts(AUDIT, {"record-protected": "yes"})

        kept = two_ways(*pair).answer(sending(other), limits=ROOMY)
        assert isinstance(kept, SavedAnswers)
        report = two_ways(*pair, waiting=False)
        started = report.answer(sending(other, save=False), limits=ROOMY)
        assert isinstance(started, ResumedJob)

    def test_only_an_answer_in_parts_names_its_part(self):
        said = {}
        for name in ("an attribute and a row", "an attribute and a part"):
            with pytest.raises(ValueError, match="two different things") as refused:
                two_ways().answer(sending(*CONTRADICTIONS[name]), limits=ROOMY)
            said[name] = 'in its part "Can the internet reach it?"' in str(
                refused.value
            )
        assert said == {
            "an attribute and a row": False,
            "an attribute and a part": True,
        }

    def test_a_refusal_names_the_principal_that_the_page_asks_about(self):
        """A Source links the first spelling of the principal, so the question
        names the other one."""
        start = twice_asked()
        catalog = start.assertions.catalog
        other = Subject(id="principal:clerks", type="principal", label="clerks")
        catalog.subjects.append(other)
        catalog.entries[1] = catalog.entries[1].model_copy(
            update={
                "value": WEB_APP,
                "reason": None,
                "support": [support_span("web app", "overview", "A web app.")],
            }
        )
        catalog.entries += [
            CLERK_FACT.model_copy(update={"subject": other.id}),
            open_row(other.id, "represented-by"),
        ]
        place = ("", "", assertion_id(catalog.entries[-1]), "", "", "")
        state = two_ways(checkpoint=start)
        state = replace(
            state,
            answers=AnswerSet(facts=(FactAnswer(key=place, value="unknown"),)),
        )
        (question,) = state.questions.links
        given = [
            LinkAnswer(principal=question.principal, element=ORDERS_DB),
            FactAnswer(key=place, value=WEB_APP),
        ]

        with pytest.raises(ValueError, match='the match of "clerks" to'):
            state.answer(sending(*given), limits=ROOMY)

    def test_a_stored_contradiction_blocks_only_the_start(self):
        """A job can hold one from before the check. Another answer lands, and
        a changed answer starts the job."""
        pair = CONTRADICTIONS["a link and a row"]
        state = two_ways(*pair)

        kept = state.answer(sending(recorded("yes")), limits=ROOMY)
        assert isinstance(kept, SavedAnswers)
        with pytest.raises(ValueError, match="two different things"):
            state.answer(Answers(revision=3), limits=ROOMY)
        way_out = sending(linked(ORDERS_DB), save=False)
        assert isinstance(state.answer(way_out, limits=ROOMY), ResumedJob)

    def test_a_follow_up_of_a_report_with_a_contradiction_runs(self):
        """The run of the report placed one of the two, and an issue of each
        run names the other."""
        pair = [INTERNAL, at_row("internet-exposure", "internet-facing")]
        first = resume(twice_asked(), pair)
        state = replace(of_report(first, *pair), analyses=TWO_QUESTIONS.analyses)

        started = state.answer(sending(recorded("yes"), save=False), limits=ROOMY)
        second = resume(started.checkpoint, started.answers.facts)

        for report in (first, second):
            assert [issue.code for issue in report.assertions.issues] == [
                "unmatched-answer"
            ]


#: Two answers that a job with no catalog can hold about one fact.
CONTRARY = (INTERNAL, reached("yes"))
#: The options of each package in :func:`uncatalogued`.
OPTIONS = {"stride": {}, "asvs": {"level": 2}}


def uncatalogued(*earlier: FactAnswer, **changes) -> AnswerState:
    """A job of both packages that built no assertion catalog, and that holds
    ``earlier``."""
    changes = {
        "checkpoint": Checkpoint(system_model=open_model(), assertions=None),
        "frameworks": OPTIONS,
        **changes,
    }
    return paused(*earlier, **changes)


class TestTwoAnswersWithNoCatalog:
    """The check of two answers to one fact needs no assertion catalog, and a
    job that built none still writes no row and projects no part."""

    def test_the_pause_offers_both_questions(self):
        """Both are optional questions of a job with STRIDE and ASVS. An
        answer to one leaves the other one open."""
        optional = {question.key for question in uncatalogued().questions.below_floor}
        assert {EXPOSURE, REACHABILITY} <= optional
        for name, asked in (("stride", REACHABILITY), ("asvs", EXPOSURE)):
            one = {name: OPTIONS[name]}
            alone = uncatalogued(frameworks=one).questions.asked
            assert {EXPOSURE, REACHABILITY} & alone == {asked}
        assert REACHABILITY in uncatalogued(INTERNAL).questions.asked
        assert EXPOSURE in uncatalogued(reached("yes")).questions.asked

    @pytest.mark.parametrize("first", [0, 1])
    @pytest.mark.parametrize("save", [True, False], ids=["save", "start"])
    @pytest.mark.parametrize("status", ["pause", "report"])
    def test_a_contradiction_changes_no_stored_job(self, status, save, first):
        """In one request, and in a request after the save of the first answer.
        The refusal names both questions."""
        record = _uncatalogued_record(status)
        store = memory_store()
        asyncio.run(admit(store, record))
        answers = operations(store)
        one, other = CONTRARY[first], CONTRARY[1 - first]
        labels = [fact_label(fact.key, record.checkpoint.graph()) for fact in CONTRARY]

        def refused(*facts: FactAnswer, revision: int) -> None:
            before = _stored_job(store, record.id)
            request = sent(*facts, save=save, revision=revision)
            with pytest.raises(ValueError, match="two different things") as said:
                asyncio.run(answering(answers, record.id, request))
            assert all(label in str(said.value) for label in labels)
            assert _stored_job(store, record.id) == before

        refused(one, other, revision=0)
        asyncio.run(answering(answers, record.id, sent(one, revision=0)))
        refused(other, revision=1)

    @pytest.mark.parametrize("save", [True, False])
    @pytest.mark.parametrize(
        ("exposure", "internet"),
        [
            ("internal", "no"),
            ("internet-facing", "yes"),
            ("unknown", "yes"),
            ("internal", "unknown"),
        ],
    )
    def test_two_answers_that_agree_apply(self, exposure, internet, save):
        given = FactAnswer(key=EXPOSURE, value=exposure), reached(internet)

        outcome = uncatalogued().answer(sent(*given, save=save), limits=ROOMY)

        assert outcome.answers.facts == given

    def test_a_note_that_repeats_an_answer_is_no_loss(self):
        """The run writes no row, so no quote names two places."""
        kept = uncatalogued().answer(sent(INTERNAL, REPEATS), limits=ROOMY)
        assert isinstance(kept, SavedAnswers)

    def test_a_part_projects_into_no_attribute(self):
        state = uncatalogued()
        started = state.answer(sent(reached("yes"), save=False), limits=ROOMY)

        report = resume(started.checkpoint, started.answers.facts)

        assert report.assertions is None
        assert report.system_model.attribute_value(WEB_APP, "exposure") == "unknown"

    def test_a_fact_of_a_control_is_one_of_the_answers(self):
        scope = {"type": "process", "name": "Web App", "aliases": []}
        facts = [{"key": ["", *EXPOSURE[1:]], "value": "internal"}]
        copied = _copied(ENCRYPTED | {"scope": scope, "facts": facts})
        state = uncatalogued(controls=(copied,))

        with pytest.raises(ValueError, match="from the Control “Encrypted”"):
            state.answer(sent(reached("yes")), limits=ROOMY)
        unticked = (LeftOutScope(control=ENCRYPTED["id"], reason="unticked"),)
        way_out = replace(state, scopes=unticked, stored=state)
        kept = way_out.answer(sent(reached("yes")), limits=ROOMY)
        assert kept.answers.facts == (reached("yes"),)

    @pytest.mark.parametrize("held", ["answers", "carried_in"])
    def test_a_held_contradiction_blocks_only_the_start(self, held):
        """A job stored it, or a new analysis carries it."""
        state = uncatalogued(**{held: AnswerSet(facts=CONTRARY)})

        other = sent(recorded("yes"))
        assert isinstance(state.answer(other, limits=ROOMY), SavedAnswers)
        with pytest.raises(ValueError, match="two different things"):
            state.answer(Answers(revision=3), limits=ROOMY)
        way_out = sent(reached("no"), save=False)
        assert isinstance(state.answer(way_out, limits=ROOMY), ResumedJob)

    def test_a_follow_up_of_a_report_with_a_contradiction_runs(self):
        start = Checkpoint(system_model=open_model(), assertions=None)
        first = reported(CONTRARY, start)
        state = of_report(first, *CONTRARY)

        started = state.answer(sent(PUBLIC, save=False), limits=ROOMY)

        assert resume(started.checkpoint, started.answers.facts).assertions is None

    def test_no_two_questions_answer_a_pair_of_predicates(self):
        """The rows of a cross-predicate pair disagree only through an answer
        to a row, and only a catalog holds a row to answer. So the check of
        such a pair (``refuse_disagreeing_facts``) needs a catalog."""
        asked = {name for kind in QUESTION_KINDS.values() for _, name in kind.parts}
        asked |= {predicate for _, predicate in EQUIVALENT_FACTS}
        assert not [pair for pair in CROSS_CONFLICTS if asked.issuperset(pair)]


def _uncatalogued_record(status: str) -> JobRecord:
    """A stored job that built no catalog and whose questions ask both facts:
    one at its pause, or one with its report."""
    if status == "pause":
        record = _paused_record()
        record.checkpoint = uncatalogued().checkpoint
        record.answers = AnswerSet(facts=UNSURE)
        return record
    record = _finished(reported(start=uncatalogued().checkpoint))
    record.checkpoint = uncatalogued().checkpoint
    return record


def _stored_job(store, job: str) -> tuple[str, object]:
    """What a reload of the job and its report gives."""
    report = asyncio.run(store.report(job, WEB_OWNER))
    record = asyncio.run(store.get(job))
    return record.model_dump_json(), report


def corrected(state: AnswerState, *facts: FactAnswer) -> AnswerState:
    """``state``, a final report, after the correction ``facts``."""
    return replace(state, corrections=state.correct(facts, revision=state.revision))


@pytest.mark.parametrize("catalog", [True, False], ids=["catalog", "no catalog"])
class TestACorrectionOfAFinalReport:
    """The check of two answers to one fact reads a correction too."""

    def final(self, catalog: bool, *facts: FactAnswer, **changes) -> AnswerState:
        """The final report of a run that read ``facts``."""
        start = checkpoint() if catalog else uncatalogued().checkpoint
        report = reported(facts, start)
        return replace(of_report(report, *facts), final=True, **changes)

    @pytest.mark.parametrize(
        ("read", "correction"),
        [
            ((INTERNAL, reached("no")), reached("yes")),
            ((UNSURE[0], reached("yes")), INTERNAL),
        ],
        ids=["the part", "the attribute"],
    )
    def test_a_contradiction_with_an_answer_of_the_run(self, catalog, read, correction):
        state = self.final(catalog, *read)

        with pytest.raises(ValueError, match="two different things") as said:
            corrected(state, correction)

        for fact in CONTRARY:
            assert fact_label(fact.key, state.checkpoint.graph()) in str(said.value)
        facing = FactAnswer(key=EXPOSURE, value="internet-facing")
        assert corrected(state, facing, reached("yes")).corrections

    @pytest.mark.parametrize("first", [0, 1])
    def test_a_contradiction_in_one_correction_and_in_two(self, catalog, first):
        state = self.final(catalog, UNSURE[0], reached("unknown"))
        with pytest.raises(ValueError, match="two different things"):
            corrected(state, *CONTRARY)

        state = corrected(state, CONTRARY[first])
        with pytest.raises(ValueError, match="two different things"):
            corrected(state, CONTRARY[1 - first])

    def test_a_fact_of_a_control_is_one_of_the_answers(self, catalog):
        scope = {"type": "process", "name": "Web App", "aliases": []}
        facts = [{"key": ["", *EXPOSURE[1:]], "value": "internal"}]
        copied = _copied(ENCRYPTED | {"scope": scope, "facts": facts})
        written = uncatalogued(controls=(copied,)).control_facts
        state = self.final(catalog, INTERNAL, reached("no"), stored_facts=written)

        with pytest.raises(ValueError, match="from the Control “Encrypted”"):
            corrected(state, reached("yes"))
        facing = FactAnswer(key=EXPOSURE, value="internet-facing")
        assert corrected(state, reached("yes"), facing).corrections

    @pytest.mark.parametrize("corrected_before", [True, False])
    def test_a_stored_contradiction_blocks_no_other_correction(
        self, catalog, corrected_before
    ):
        """The run of the report read the pair, or an earlier correction made
        it. A correction of one of the two answers ends it."""
        read = (INTERNAL, reached("no")) if corrected_before else CONTRARY
        held = [reached("yes")] if corrected_before else []
        state = self.final(catalog, *read, PUBLIC, corrections=held)

        other = FactAnswer(key=CLASSIFICATION, value="confidential")
        assert other in corrected(state, other).corrections
        named = in_parts(REACHABILITY, {"named-callers": "yes"})
        assert corrected(state, named).corrections
        for way_out in (reached("no"), FactAnswer(key=EXPOSURE, value="unknown")):
            clean = corrected(state, way_out)
            with pytest.raises(ValueError, match="two different things"):
                corrected(clean, *CONTRARY)

    def test_a_note_that_repeats_an_answer_is_no_loss(self, catalog):
        """A correction runs nothing, so no row of the analysis is lost."""
        state = self.final(catalog, INTERNAL, reached("unknown"))
        assert corrected(state, REPEATS).corrections


def test_a_correction_that_disagrees_across_two_predicates_is_refused():
    """An answer to a row and a part can write rows of two predicates that
    cannot both hold. A pair that the report holds already blocks no other
    correction."""
    pair = test_cross_predicate_conflicts.TestTwoAnswersThatDisagree
    catalog = test_cross_predicate_conflicts.catalog(pair.OPEN)
    yes, no = (
        kind_answer(LOGIN, "content-validation", validates=said)
        for said in ("yes", "no")
    )
    held = AssertionRecord(proposed=1, catalog=catalog)
    state = waiting(
        checkpoint=Checkpoint(system_model=valid_model(), assertions=held),
        answers=AnswerSet(facts=(pair.PLACE, yes)),
        waiting=False,
        final=True,
    )

    with pytest.raises(ValueError, match=r"facts\[0\] and an earlier answer"):
        corrected(state, no)
    encodes = kind_answer(LOGIN, "content-validation", encodes="yes")
    assert corrected(replace(state, corrections=[no]), encodes).corrections


def test_a_correction_at_the_limit_tries_the_answers_two_times(monkeypatch):
    """The report holds as many answers as a job can, and the two answers about
    each process contradict each other."""
    model = open_model()
    web = model.processes[0]
    names = [f"p{at}" for at in range(MAX_HELD_FACTS // 2)]
    model.processes += [
        web.model_copy(update={"id": f"process:{name}", "name": name}) for name in names
    ]
    facts = [
        fact.model_copy(update={"key": with_element(fact.key, f"process:{name}")})
        for name in names
        for fact in CONTRARY
    ]
    assert len(facts) == MAX_HELD_FACTS
    state = uncatalogued(
        *facts,
        checkpoint=Checkpoint(system_model=model, assertions=None),
        waiting=False,
        final=True,
    )
    tried = Mock(wraps=tried_losses)
    monkeypatch.setattr(answer_state, "tried_losses", tried)

    way_out = FactAnswer(key=facts[0].key, value="unknown")
    assert corrected(state, way_out).corrections == [way_out]
    assert tried.call_count == 2


class TestACorrectionInTheStore:
    def test_a_refused_correction_changes_no_stored_job(self, tiers):
        """Through the route of the page."""
        client, store = seeded_client(tiers)
        read = (INTERNAL, reached("no"))
        report = reported(read)
        parent = _finished(report)
        final = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            ask_questions=True,
            owner_id=WEB_OWNER,
            sources=[DESCRIPTION],
            frameworks=sample_selection(),
            answers=AnswerSet(facts=read),
            resumption=Resumption(
                parent_id=parent.id, checkpoint=checkpoint(), follow_up=True
            ),
            parent_revision=parent.revision,
        )
        final.transition("running")
        final.report = parent.report
        final.transition("completed")
        for record in (parent, final):
            asyncio.run(admit(store, record))
        before = _held(store, final.id)
        body = {"facts": [reached("yes").model_dump(mode="json")], "revision": 0}

        refused = client.post(f"/correct/{final.id}", json=body, headers=SAME_ORIGIN)

        assert refused.status_code == 400
        assert "state two different things about one fact" in refused.text
        assert _held(store, final.id) == before


def two_references() -> tuple[AssertionCatalog, tuple[str, ...], tuple[str, ...]]:
    """The catalog of two open references, and the key of each."""
    catalog, first = with_credentials(2)
    clerk = catalog.entries[0].model_copy(update={"subject": "principal:clerk"})
    catalog = catalog.model_copy(update={"entries": [*catalog.entries, clerk]})
    return catalog, first, ("", "", assertion_id(clerk), "", "", "")


class TestTheStoredJobStays:
    @pytest.mark.parametrize("save", [True, False])
    def test_a_valid_revision_beside_an_invalid_reference_changes_nothing(
        self, tiers, save
    ):
        """The draft, the live and the superseded rows, the facts and the
        projections are equal after the refusal and a reload."""
        catalog, key, _ = two_references()
        client, store = seeded_client(tiers)
        report = resume(
            Checkpoint(
                system_model=valid_model(),
                assertions=AssertionRecord(
                    proposed=len(catalog.entries), catalog=catalog
                ),
            ),
            [FactAnswer(key=key, value=CREDENTIALS[0])],
        )
        assert report.assertions.catalog.superseded
        job = finished_asking(store, report.assertions.catalog, key)
        first = {"key": list(key), "value": CREDENTIALS[1]}
        body = {"links": [], "facts": [first], "save": True, "revision": 0}
        assert answer(client, job, body).status_code == 200
        before = _held(store, job)

        wrong = {"key": ["", "", "", "who rotates the keys?", "", ""], "value": "x"}
        facts = [{**first, "value": CREDENTIALS[0]}, wrong]
        body = {"links": [], "facts": facts, "save": save, "revision": 1}
        refused = answer(client, job, body)
        body["facts"] = [{**first, "value": CREDENTIALS[0]}, {**first, "value": "gone"}]
        twice = answer(client, job, body)

        assert (refused.status_code, twice.status_code) == (400, 400)
        assert _held(store, job) == before

    def test_a_replacement_that_the_gate_would_refuse_changes_nothing(self):
        report = reported([INTERNAL])
        record = _finished(report, INTERNAL)
        store = memory_store()
        asyncio.run(admit(store, record))
        answers = operations(store)
        before = _held(store, record.id)

        for save in (True, False):
            request = sent(REPEATS, PUBLIC, save=save, revision=0)
            with pytest.raises(ValueError, match="another answer repeats its text"):
                asyncio.run(answering(answers, record.id, request))

        assert _held(store, record.id) == before


def _finished(report, *earlier: FactAnswer) -> JobRecord:
    """A finished job that holds ``report``, and whose questions name each
    fact of this module."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=True,
        owner_id=WEB_OWNER,
        sources=[DESCRIPTION],
        frameworks=sample_selection(),
        answers=AnswerSet(facts=earlier),
    )
    record.transition("running")
    record.report = ASKING.model_copy(
        update={
            "system_model": report.system_model,
            "assertions": report.assertions,
        }
    )
    record.transition("completed")
    return record


async def answering(answers, job: str, request: Answers):
    """``request`` to ``job``, with a start that runs nothing."""
    return await answers.answer(
        job, WEB_OWNER, request, start=lambda *_: None, caller_role="member"
    )


def _held(store, job: str) -> tuple[object, ...]:
    """What a reload of the job gives: the record, the live and the superseded
    rows, the settled facts and the outcome of each projection."""
    record = asyncio.run(store.get(job))
    report = asyncio.run(store.report(job, WEB_OWNER))
    read = report.graph()
    return (
        record.model_dump_json(),
        report.model_dump_json(),
        report.assertions.catalog.entries,
        report.assertions.catalog.superseded,
        report.assertions.projections,
        read.observations(),
        read.evidence(),
    )


class AtOnce:
    """A store that holds each write of a request until two requests came to
    their write, so that both read the revision that neither one changed."""

    def __init__(self, store) -> None:
        self._store = store
        self._both = asyncio.Barrier(2)

    def __getattr__(self, name: str):
        return getattr(self._store, name)

    async def save_answers(self, *args, **kwargs):
        await self._both.wait()
        return await self._store.save_answers(*args, **kwargs)

    async def save_draft(self, *args, **kwargs):
        await self._both.wait()
        return await self._store.save_draft(*args, **kwargs)

    async def reserve(self, *args, **kwargs):
        await self._both.wait()
        return await self._store.reserve(*args, **kwargs)


def _paused_record() -> JobRecord:
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=True,
        owner_id=WEB_OWNER,
        sources=[DESCRIPTION],
        frameworks=sample_selection(),
        answers=AnswerSet(facts=UNSURE),
    )
    record.transition("running")
    record.checkpoint = checkpoint()
    record.transition("awaiting-answers")
    return record


class TestTwoWritersFromOneRevision:
    """One write lands, and the stale one leaves no change after a reload."""

    @pytest.fixture(params=["pause", "report"])
    def job(self, request, store) -> JobRecord:
        record = (
            _paused_record()
            if request.param == "pause"
            else _finished(reported([INTERNAL]), INTERNAL)
        )
        asyncio.run(admit(store, record))
        return record

    def race(self, store, job: str, *requests: Answers) -> list[object]:
        async def both():
            answers = operations(AtOnce(store))
            async with asyncio.timeout(HANG_SECONDS):
                return await asyncio.gather(
                    *(answering(answers, job, request) for request in requests),
                    return_exceptions=True,
                )

        return asyncio.run(both())

    def test_two_saves(self, store, job):
        plain = REPEATS.model_copy(update={"detail": ""})
        given = (PUBLIC, plain)

        outcomes = self.race(store, job.id, *(sent(fact, revision=0) for fact in given))

        (lost,) = [found for found in outcomes if isinstance(found, JobSaveConflict)]
        won = given[1 - outcomes.index(lost)]
        assert isinstance(
            outcomes[given.index(won)],
            DraftSaved if job.status == "completed" else AnswersSaved,
        )
        self.assert_holds_only(store, job, won)

    def test_a_save_against_a_start(self, store, job):
        plain = REPEATS.model_copy(update={"detail": ""})

        saved, started = self.race(
            store,
            job.id,
            sent(PUBLIC, revision=0),
            sent(plain, save=False, revision=0),
        )

        if isinstance(started, Started):
            assert isinstance(saved, JobSaveConflict)
            child = asyncio.run(store.get(started.job_id))
            assert plain in child.answers.facts
            assert PUBLIC not in child.answers.facts
            self.assert_holds_only(store, job)
        else:
            assert isinstance(saved, DraftSaved | AnswersSaved)
            assert isinstance(started, NotAdmitted)
            assert started.admission.outcome == "parent_stale"
            assert asyncio.run(store.resumed_by(job.id, WEB_OWNER)) is None
            self.assert_holds_only(store, job, PUBLIC)

    def assert_holds_only(self, store, job: JobRecord, *won: FactAnswer) -> None:
        """The reloaded job is ``job`` with ``won``, one revision later."""
        held = asyncio.run(store.get(job.id))
        assert held.revision == len(won)
        if job.status == "completed":
            assert held.answers == job.answers
            assert held.draft.facts == won
        else:
            assert held.draft == NO_SENT_ANSWERS
            assert held.answers.facts == tuple(merged_facts(job.answers.facts, won))
        assert held.checkpoint == job.checkpoint
        assert asyncio.run(store.report(job.id, WEB_OWNER)) == job.report
