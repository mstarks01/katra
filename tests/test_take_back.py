"""A save takes an answer back, and the job and its run then hold none.

"(leave unanswered)" over a saved answer is the latest choice of the person. The
request names each part that goes (:class:`~katra.answer_sets.TakeBack`), and the
job stores only what is left.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from evals.harness.early_rounds import paused_state
from katra.answer_bodies import BodyRefused, read_answers
from katra.answer_sets import AnswerSet, SentAnswers, TakeBack
from katra.answer_state import Answers
from katra.fact_answers import FactAnswer, key_ref
from katra.job_controls import ControlFact, ControlFacts
from katra.links import LinkAnswer
from tests.factories import asking_threat, sample_report
from tests.test_answer_shares import (
    ACTOR,
    AUDIT,
    INTEGRITY,
    MODEL,
    PROTECTED,
    READ,
    STORE,
    _key,
    _reloaded,
    _save,
    _shape,
    _share,
    _started,
)
from tests.test_atomic_answers import checkpoint, paused, uncatalogued

BOTH = ACTOR | PROTECTED
ACTORS = FactAnswer.model_validate({"key": AUDIT, "facets": ACTOR})


def _taking(*taken: TakeBack, **given) -> Answers:
    return Answers(given=SentAnswers(**given), take_back=taken, save=True, revision=3)


def _facts(state, answers: Answers) -> dict:
    """The facts that the job holds after a save, checked against those that its
    run reads."""
    saved = state.answer(answers, limits=None)
    after = replace(state, answers=_reloaded(saved.answers))
    begun = _started(after)
    assert begun.answers.facts == saved.answers.facts
    for fact in state.answers.facts:
        if fact.key not in {kept.key for kept in saved.answers.facts}:
            text = "".join(one.text for one in begun.sources if one.kind == "answers")
            assert fact.value not in text
    return {
        fact.key: (fact.facets or fact.value, fact.detail)
        for fact in after.answers.facts
    }


@pytest.mark.parametrize("note", ["", "we checked it"])
@pytest.mark.parametrize(
    ("key", "told", "facets", "left"),
    [
        (INTEGRITY, {"value": "yes"}, (), None),
        (AUDIT, {"facets": BOTH}, (), None),
        (AUDIT, {"facets": BOTH}, tuple(ACTOR), PROTECTED),
        (AUDIT, {"facets": BOTH}, tuple(BOTH), None),
    ],
    ids=["one value", "each part", "one part", "each part by name"],
)
def test_the_part_goes_and_the_rest_and_the_note_stay(key, told, facets, left, note):
    state = uncatalogued(FactAnswer(key=key, detail=note, **told))
    held = _facts(state, _taking(TakeBack(key=key, facets=facets)))
    if left is None:
        assert held == ({key: ("unknown", note)} if note else {})
    else:
        assert held == {key: (left, note)}


def test_a_question_taken_back_is_asked_again():
    state = uncatalogued(FactAnswer(key=AUDIT, facets=BOTH))
    saved = state.answer(_taking(TakeBack(key=AUDIT)), limits=None)
    after = replace(state, answers=saved.answers).questions
    assert AUDIT in {question.key for question in (*after.early, *after.below_floor)}


def test_a_request_takes_one_part_back_and_answers_another():
    state = uncatalogued(FactAnswer(key=AUDIT, facets=ACTOR))
    own = FactAnswer(key=AUDIT, facets=PROTECTED)
    taken = TakeBack(key=AUDIT, facets=tuple(ACTOR))
    assert _facts(state, _taking(taken, facts=(own,))) == {AUDIT: (PROTECTED, "")}


def test_an_element_leaves_the_share_and_the_others_stay_in_it():
    held = _save(AnswerSet(), SentAnswers(shares=(_share("mutual TLS", STORE, READ),)))
    state = replace(paused_state(MODEL, {"stride": {}}, (), ()), answers=held)
    answers = replace(_taking(TakeBack(key=_key(READ))), revision=0)
    saved = state.answer(answers, limits=None).answers
    assert [fact.key for fact in saved.facts] == [_key(STORE)]
    assert [share.covers for share in saved.shares] == [(STORE,)]


def test_a_part_of_a_share_goes_from_one_element():
    share = _shape(AUDIT, AUDIT[0], facets=BOTH)
    state = uncatalogued()
    held = state.answer(
        Answers(given=SentAnswers(shares=(share,)), save=True, revision=3), limits=None
    )
    state = replace(state, answers=held.answers)
    taken = _taking(TakeBack(key=AUDIT, facets=tuple(ACTOR)))
    assert _facts(state, taken) == {AUDIT: (PROTECTED, "")}


@pytest.mark.parametrize("kind", ["carried", "report"])
def test_an_answer_that_an_earlier_analysis_read_stays(kind):
    """No stored field says that the answer went, so the service refuses the
    request and names the question."""
    read = FactAnswer(key=AUDIT, facets=ACTOR)
    if kind == "carried":
        state = replace(uncatalogued(), carried_in=AnswerSet(facts=(read,)))
        words = "An earlier analysis read the answer to .* choose “I don't know”"
    else:
        asks = sample_report([asking_threat(key_ref(AUDIT))]).analyses
        state = replace(
            paused(read, checkpoint=checkpoint()), waiting=False, analyses=asks
        )
        words = "This report read the answer to .* choose another answer"
    for own in (AnswerSet(), AnswerSet(facts=(read,))):
        held = replace(state, answers=own) if kind == "carried" else state
        with pytest.raises(ValueError, match=words):
            held.answer(_taking(TakeBack(key=AUDIT)), limits=None)


def test_a_report_keeps_the_answer_of_a_control_that_its_run_read():
    read = FactAnswer.model_validate({"key": AUDIT, "facets": ACTOR})
    asks = sample_report([asking_threat(key_ref(AUDIT))]).analyses
    stated = ControlFacts(
        control=f"control-{0:032x}",
        name="Audit",
        facts=[ControlFact(answer=read, state="written")],
    )
    state = replace(
        paused(read, checkpoint=checkpoint()),
        waiting=False,
        analyses=asks,
        stored_facts=[stated],
    )
    with pytest.raises(ValueError, match="This report read the answer to"):
        state.answer(_taking(TakeBack(key=AUDIT)), limits=None)


def test_a_draft_loses_the_part_and_can_lose_its_last_answer():
    asks = sample_report([asking_threat(key_ref(AUDIT))]).analyses
    report = replace(
        paused(checkpoint=checkpoint()),
        waiting=False,
        analyses=asks,
        draft=SentAnswers(facts=(FactAnswer(key=AUDIT, facets=BOTH),)),
    )
    one = report.answer(_taking(TakeBack(key=AUDIT, facets=tuple(ACTOR))), limits=None)
    assert one.draft.facts == (FactAnswer(key=AUDIT, facets=PROTECTED),)
    every = report.answer(_taking(TakeBack(key=AUDIT)), limits=None)
    assert every.draft == SentAnswers()


def test_a_link_goes():
    """The answers keep the other link."""
    links = [
        LinkAnswer(principal=name, element="entity:customer")
        for name in ("customer", "buyer")
    ]
    held = AnswerSet(links=tuple(links))
    assert held.without([TakeBack(key="customer")]).links == (links[1],)


@pytest.mark.parametrize(
    ("answers", "words"),
    [
        (replace(_taking(TakeBack(key=AUDIT)), save=False), "only a save"),
        (_taking(TakeBack(key=INTEGRITY)), "the job holds no such answer"),
        (_taking(TakeBack(key="customer")), "the job holds no such answer"),
        (_taking(TakeBack(key=AUDIT), TakeBack(key=AUDIT)), "one question twice"),
        (
            _taking(TakeBack(key=AUDIT), facts=(ACTORS,)),
            "answers this question too",
        ),
    ],
    ids=["start", "no fact", "no link", "twice", "both"],
)
def test_a_take_back_that_says_nothing_clear_is_refused(answers, words):
    state = uncatalogued(FactAnswer(key=AUDIT, facets=BOTH))
    with pytest.raises(ValueError, match=words):
        state.answer(answers, limits=None)


def test_the_body_names_the_parts_of_its_question():
    taken = {"key": list(AUDIT), "facets": list(ACTOR)}
    read = read_answers({"take_back": [taken], "save": True, "revision": 0})
    assert read.take_back == (TakeBack(key=AUDIT, facets=tuple(ACTOR)),)
    for wrong in ({"facets": ["colour"]}, {"key": "customer"}):
        with pytest.raises(BodyRefused, match="the facets of its question"):
            read_answers({"take_back": [taken | wrong], "save": True, "revision": 0})


def test_the_body_bounds_the_key_before_the_process_keeps_it():
    """The bounds of a fact answer hold for the key of a take-back too."""
    kept = key_ref.cache_info().currsize
    long = {"key": ["x" * 301, "authentication", "", "", "", ""]}
    with pytest.raises(BodyRefused, match="at most 300 characters"):
        read_answers({"take_back": [long], "save": True, "revision": 0})
    assert key_ref.cache_info().currsize == kept
    slashes = ["flow:a", "/" * 301 + "authentication", "", "", "", ""]
    (taken,) = read_answers(
        {"take_back": [{"key": slashes}], "save": True, "revision": 0}
    ).take_back
    assert taken.key == ("flow:a", "authentication", "", "", "", "")
