"""The notes that say what a submitter answered about an element.

An answer to an attribute writes one sentence at the end of the ``notes`` of its
element. The model of a finished report holds the sentences that its run wrote,
and a follow-up starts from that model. So a follow-up writes the current
sentences in place of the ones it replaces.
"""

from __future__ import annotations

import random
from dataclasses import replace

import pytest

from katra.answer_sets import AnswerSet, SentAnswers
from katra.answer_shares import SharedAnswer
from katra.answer_state import Answers, ResumedJob
from katra.fact_answers import FactAnswer, merged_facts
from katra.fact_writes import answered_model, with_current_notes
from katra.frameworks import PACKAGES
from katra.graph_api import RecordGraph
from katra.jobs import JobRecord, Resumption
from katra.pipeline import _seeded_state
from katra.sources import Source
from katra.system_model import DESCRIPTION_MAX_CHARS, SystemModel
from tests.factories import (
    DESCRIPTION_TEXT,
    report_state,
    sample_report,
    sample_selection,
    valid_model,
)

FLOW, OTHER = (flow.id for flow in valid_model().data_flows)
ATTRIBUTES = (
    "protocol",
    "authentication",
    "data_description",
    "encryption_in_transit",
)


def said(attribute: str, value: str, detail: str = "", element: str = FLOW):
    """An answer to one attribute of one element."""
    return FactAnswer(
        key=(element, attribute, "", "", "", ""), value=value, detail=detail
    )


def extracted(text: str) -> SystemModel:
    """The shared model, whose first flow has ``text`` as its extracted notes."""
    model = valid_model()
    model.data_flows[0].notes = text
    return model


def notes_of(model: SystemModel) -> str:
    return model.data_flows[0].notes


def note(answer: FactAnswer) -> str:
    """The note of one answer, as the writer writes it on empty notes."""
    return notes_of(answered_model(extracted(""), [answer]))


def started(model: SystemModel, earlier: AnswerSet, given: SentAnswers) -> ResumedJob:
    """The follow-up that ``given`` starts from a report whose run wrote ``earlier``."""
    report = sample_report().model_copy(
        update={"system_model": answered_model(model, earlier.facts)}
    )
    state = report_state(report, answered=earlier.facts)
    outcome = state.answer(Answers(given=given), limits=None)
    assert isinstance(outcome, ResumedJob)
    return outcome


def run_model(outcome: ResumedJob) -> SystemModel:
    """The model that the run of ``outcome`` starts from."""
    job = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=True,
        owner_id="idp|user-1",
        sources=[Source.description(DESCRIPTION_TEXT)],
        frameworks=sample_selection(),
        answers=outcome.answers,
        resumption=Resumption(
            parent_id="job-parent",
            checkpoint=outcome.checkpoint,
            follow_up=outcome.follow_up,
        ),
    )
    return SystemModel.model_validate(_seeded_state(job)["valid_model"])


def followed_up(
    text: str, earlier: list[FactAnswer], given: list[FactAnswer]
) -> SystemModel:
    """The model of a follow-up run: ``text`` extracted, ``earlier`` answered at
    the pause, ``given`` answered on the report."""
    outcome = started(
        extracted(text),
        AnswerSet(facts=tuple(earlier)),
        SentAnswers(facts=tuple(given)),
    )
    return run_model(outcome)


class TestAFollowUp:
    @pytest.mark.parametrize(
        "revised",
        [
            said("protocol", "HTTPS"),
            said("protocol", "WebSocket", "Only on the staff network."),
        ],
        ids=["value", "detail"],
    )
    def test_a_revised_answer_replaces_its_note(self, revised):
        kept = said("data_description", "orders")
        earlier = [said("protocol", "WebSocket", "Behind the proxy."), kept]

        model = followed_up("From the source.", earlier, [revised])

        assert notes_of(model) == f"From the source. {note(kept)} {note(revised)}"

    def test_a_value_after_an_i_do_not_know_replaces_its_note(self):
        known = said("protocol", "HTTPS")
        model = followed_up("", [said("protocol", "unknown")], [known])
        assert notes_of(model) == note(known)

    def test_a_replaced_value_raises_no_lead_on_a_term(self):
        """A rule on terms reads ``notes``, so a replaced value left there would
        raise a lead that no current fact supports."""
        rules = {rule.rule_id: rule for rule in PACKAGES["asvs"].rules}

        def leads(model):
            graph = RecordGraph.of_projected(model, None)
            return rules["oauth-and-oidc-oauth"].fire(graph)

        earlier = [said("authentication", "OAuth access token")]
        revised = said("authentication", "mutual TLS")
        assert leads(answered_model(extracted(""), earlier))
        assert not leads(followed_up("", earlier, [revised]))

    def test_a_revised_detail_is_whole_where_a_cut_removes_text(self):
        earlier = [said(name, name[0] * 190, name[1] * 300) for name in ATTRIBUTES]
        revised = said("protocol", "p" * 190, "z" * 300)

        notes = notes_of(followed_up("x" * 900, earlier, [revised]))

        assert len(notes) == DESCRIPTION_MAX_CHARS
        assert notes.startswith("…")
        assert notes.endswith(note(revised))
        assert "r" * 300 not in notes

    def test_an_i_do_not_know_that_a_cut_removed_goes_before_the_new_note(self):
        lost = said("operations", "unknown", "k" * 300)
        long = [
            said("data_description", "d" * 600, "d" * 300),
            said("protocol", "p" * 190, "p" * 300),
            said("authentication", "a" * 190, "a" * 300),
        ]
        new = said("encryption_in_transit", "e" * 190, "n" * 300)
        earlier = [said("encryption_in_transit", "TLS 1.2"), lost, *long]
        before = notes_of(answered_model(extracted("x" * 1_900), earlier))
        assert "does not know" not in before

        notes = notes_of(followed_up("x" * 1_900, earlier, [new]))

        assert notes.endswith(note(new))

    def test_a_text_of_a_source_that_reads_as_a_note_stays(self):
        """The writer puts a note at the end, so only the last copy is the note."""
        old = said("protocol", "WebSocket")
        text = f"  Two  spaces. {note(old)} The end.  "
        new = said("protocol", "HTTPS")

        notes = notes_of(followed_up(text, [old], [new]))

        assert notes == f"{text.lstrip()} {note(new)}"

    def test_the_note_of_an_answer_that_a_share_takes_back_stays(self):
        """The follow-up holds no answer to the attribute, so nothing replaces
        the note."""
        unsure = said("authentication", "unknown", element="")
        share = SharedAnswer(answer=unsure, covers=(FLOW, OTHER))
        model = extracted("")
        report = sample_report().model_copy(
            update={"system_model": answered_model(model, share.facts())}
        )
        state = report_state(report, answered=share.facts())
        state = replace(state, answers=AnswerSet(facts=share.facts(), shares=(share,)))
        narrower = SharedAnswer(answer=unsure, covers=(OTHER,))
        outcome = state.answer(
            Answers(given=SentAnswers(shares=(narrower,))), limits=None
        )

        assert FLOW not in {fact.key[0] for fact in outcome.answers.facts}
        after = run_model(outcome)
        assert notes_of(after) == note(said("authentication", "unknown"))
        assert after.data_flows[0].authentication == model.data_flows[0].authentication

    def test_an_answer_about_another_element_leaves_the_notes(self):
        old = said("protocol", "WebSocket")
        before = said("encryption_in_transit", "TLS 1.2", element=OTHER)
        after = said("encryption_in_transit", "TLS 1.3", element=OTHER)
        model = followed_up("Text. ", [old, before], [after])
        assert model.data_flows[1].notes == note(
            said("encryption_in_transit", "TLS 1.3")
        )
        assert notes_of(model) == f"Text.  {note(old)}"


class TestEachRunAfterTheOther:
    """The writer over any number of runs, each from the model of the last."""

    def test_the_note_of_an_answer_that_is_not_held_stays(self):
        gone, held = said("protocol", "WebSocket"), said("authentication", "OAuth")
        first = answered_model(extracted("Text."), [gone, held])
        revised = said("authentication", "mutual TLS")

        after = with_current_notes(first, [gone, held], [revised])

        assert notes_of(after) == f"Text. {note(gone)} {note(revised)}"
        assert after.answered == first.answered

    @pytest.mark.parametrize("text", ["", "From the source.", "x" * 2_000])
    def test_the_same_answers_change_nothing(self, text):
        answers = [said(name, name[0] * 190, "d" * 300) for name in ATTRIBUTES]
        for held in (answers[:1], answers):
            once = answered_model(extracted(text), held)
            assert with_current_notes(once, held, held) == once

    def test_an_answer_back_to_its_first_value_has_one_note(self):
        first, second = said("protocol", "HTTP"), said("protocol", "HTTPS")
        model = answered_model(extracted("Text."), [first])
        model = with_current_notes(model, [first], [second])
        model = with_current_notes(model, [second], [first])
        assert notes_of(model) == f"Text. {note(first)}"

    @pytest.mark.parametrize("seed", range(40))
    def test_the_notes_are_the_extracted_text_and_each_current_note(self, seed):
        """A cut takes only from the start, and never from a new note that has
        room."""
        rng = random.Random(seed)
        text = rng.choice(["", "Source text. ", "x" * 1_500, "x" * 2_000])
        held: list[FactAnswer] = []
        ordered: list[str] = []
        model = extracted(text)
        for _ in range(rng.randint(2, 6)):
            given = [
                said(
                    name,
                    rng.choice(["unknown", "a", "ab", "b" * 190]),
                    rng.choice(["", "d", "d" * 300, "e" * 290]),
                )
                for name in rng.sample(ATTRIBUTES, rng.randint(1, 3))
            ]
            now = merged_facts(held, given)
            model = with_current_notes(model, held, now)
            current = [note(answer) for answer in now]
            stay = [one for one in ordered if one in current]
            new = [one for one in current if one not in stay]
            ordered, held = [*stay, *new], now

            notes = notes_of(model)
            whole = " ".join([text, *ordered]).strip()
            if notes.startswith("…"):
                assert whole.endswith(notes[1:].lstrip())
                assert notes.endswith(" ".join(new)[1 - DESCRIPTION_MAX_CHARS :])
                assert len(notes) == DESCRIPTION_MAX_CHARS or all(
                    one in notes for one in ordered
                )
            else:
                assert notes == whole
            assert with_current_notes(model, now, now) == model
