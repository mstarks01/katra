"""A shared answer is stored with the elements it covers (#2029 package 2, ADR 0114)."""

from __future__ import annotations

import asyncio
import random
from dataclasses import replace

import pytest
from pydantic import TypeAdapter, ValidationError

from evals.harness.early_rounds import paused_state
from katra.answer_bodies import BodyRefused, read_answers
from katra.answer_sets import (
    AnswerSet,
    HeldAnswerSet,
    HeldSentAnswers,
    SentAnswers,
)
from katra.answer_shares import SharedAnswer, check_shares
from katra.answer_state import (
    Answers,
    AnswerState,
    ResumedJob,
    SavedAnswers,
    SavedDraft,
)
from katra.controls import states_a_protection
from katra.fact_answers import (
    MAX_FACT_ANSWERS,
    MAX_HELD_FACTS,
    STORED,
    FactAnswer,
    answer_facets,
    fact_line,
    key_ref,
    merged_facts,
)
from katra.jobs import JobRecord
from katra.system_model import ELEMENT_ID_MAX_CHARS, SystemModel, control_from_text
from tests.factories import (
    WEB_OWNER,
    admit,
    asking_threat,
    sample_report,
    sample_selection,
    sample_threat,
    valid_model,
)
from tests.test_atomic_answers import (
    ASKING,
    EXPOSURE,
    REACHABILITY,
    checkpoint,
    paused,
    uncatalogued,
)
from tests.test_questions import DESCRIPTION, resume
from tests.test_webapp_questions import (  # noqa: F401
    seeded_client,
    served_questions,
    tiers,
)

AUTH = ("", "authentication", "", "", "", "")


def _model() -> SystemModel:
    model = valid_model()
    extra = model.data_flows[0].model_copy(
        update={
            "id": "flow:process:web-app>store:orders-db>read-order",
            "name": "read order",
        }
    )
    model.data_flows.append(extra)
    model = SystemModel.model_validate(model.model_dump())
    for flow in model.data_flows:
        flow.authentication = control_from_text("unknown")
    return model


MODEL = _model()
STORE, LOGIN, READ = (
    "flow:process:web-app>store:orders-db>store-order",
    "flow:entity:customer>process:web-app>login",
    "flow:process:web-app>store:orders-db>read-order",
)


def _key(element: str) -> tuple[str, ...]:
    return (element, *AUTH[1:])


def _share(value: str, *covers: str) -> SharedAnswer:
    return SharedAnswer(answer=FactAnswer(key=AUTH, value=value), covers=covers)


def _save(held: AnswerSet, given: SentAnswers) -> AnswerSet:
    state = replace(paused_state(MODEL, {"stride": {}}, (), ()), answers=held)
    presented = [q.key for q in state.questions.early]
    saved = state.answer(
        Answers(given=given, save=True, presented=presented, revision=0), limits=None
    )
    assert isinstance(saved, SavedAnswers)
    return saved.answers


def _values(answers: AnswerSet) -> dict[str, str]:
    return {fact.key[0]: fact.value for fact in answers.facts}


def test_a_covered_element_over_the_id_bound_is_refused():
    with pytest.raises(ValidationError):
        _share("mTLS", "process:" + "a" * ELEMENT_ID_MAX_CHARS)


def test_one_answer_covers_two_parts_and_leaves_a_third_unknown():
    held = _save(AnswerSet(), SentAnswers(shares=(_share("mutual TLS", STORE, READ),)))
    assert _values(held) == {STORE: "mutual TLS", READ: "mutual TLS"}
    assert held.shares == (_share("mutual TLS", STORE, READ),)


def test_a_later_shared_edit_keeps_an_exception():
    held = _save(AnswerSet(), SentAnswers(shares=(_share("mutual TLS", STORE, READ),)))
    own = FactAnswer(key=_key(READ), value="none; accepted by network position")
    held = _save(held, SentAnswers(facts=(own,)))
    assert held.shares == (_share("mutual TLS", STORE),)
    held = _save(held, SentAnswers(shares=(_share("API key", STORE),)))
    assert _values(held) == {
        STORE: "API key",
        READ: "none; accepted by network position",
    }


def test_taking_a_part_out_takes_back_only_the_shared_answer():
    own = FactAnswer(key=_key(LOGIN), value="password and session cookie")
    held = _save(
        AnswerSet(),
        SentAnswers(facts=(own,), shares=(_share("mutual TLS", STORE, READ),)),
    )
    held = _save(held, SentAnswers(shares=(_share("mutual TLS", STORE),)))
    assert _values(held) == {
        STORE: "mutual TLS",
        LOGIN: "password and session cookie",
    }
    held = _save(held, SentAnswers(shares=(_share("mutual TLS"),)))
    assert _values(held) == {LOGIN: "password and session cookie"}
    assert held.shares == ()


NO = {"records-actor": "no"}
AUDIT = ("store:orders-db", "", "", "", "audit-evidence", "")
INTEGRITY = ("store:orders-db", "", "", "", "stored-copy-integrity", "")


@pytest.mark.parametrize(
    ("own", "shared"),
    [
        ({"facets": NO}, {"facets": {}, "detail": "we log it"}),
        ({"facets": NO}, {"facets": {"record-protected": "yes"}}),
        ({"facets": NO, "detail": "mine"}, {"facets": {"record-protected": "yes"}}),
        ({"value": "no"}, {"facets": {}, "detail": "we log it"}),
    ],
    ids=["a note", "another part", "another part, own note", "a note, one value"],
)
def test_an_element_that_leaves_a_share_keeps_what_the_share_did_not_write(own, shared):
    """This holds at a pause, and in a report's draft over the answers that
    its run read."""
    key = AUDIT if own.get("facets") else INTEGRITY
    mine = FactAnswer(key=key, **own)
    shape = FactAnswer(key=("", *key[1:]), **shared)
    share = SharedAnswer(answer=shape, covers=(key[0],))
    left = SentAnswers(shares=(share.model_copy(update={"covers": ()}),))

    held = _save(AnswerSet(), SentAnswers(facts=(mine,)))
    held = _save(held, SentAnswers(shares=(share,)))
    assert held.facts != (mine,)
    assert left.written().over(held).facts == (mine,)
    assert _save(held, left).facts == (mine,)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"facets": NO | {"record-protected": "yes"}}, {"facets": NO}),
        ({"value": "yes"}, {"facets": {}, "detail": "we test it"}),
    ],
    ids=["parts", "one value"],
)
def test_a_share_that_replaces_another_leaves_nothing_of_it(first, second):
    """A part that only the replaced share answered goes with that share, and
    no part stays after the element leaves."""
    key = AUDIT if first.get("facets") else INTEGRITY

    def share(told, *covers):
        answer = FactAnswer(key=("", *key[1:]), **told)
        return SentAnswers(shares=(SharedAnswer(answer=answer, covers=covers),))

    held = _save(AnswerSet(), share(first, key[0]))
    held = _save(held, share(second, key[0]))
    assert held.facts == (FactAnswer(key=key, **second),)
    assert _save(held, share(second)) == AnswerSet()


@pytest.mark.parametrize("covers", [(), INTEGRITY[:1]], ids=["taken back", "replaced"])
def test_a_start_reads_a_carried_answer_that_a_share_hid(covers):
    """A start gives the run the answers that a save and a start give it."""
    carried = AnswerSet(facts=(FactAnswer(key=INTEGRITY, value="no"),))
    state = replace(paused_state(MODEL, {"stride": {}}, (), ()), carried_in=carried)
    shape = ("", *INTEGRITY[1:])

    def after(state, save, *covers, **told):
        share = SharedAnswer(answer=FactAnswer(key=shape, **told), covers=covers)
        given = SentAnswers(shares=(share,))
        answers = Answers(given=given, save=save, revision=0)
        return state.answer(answers, limits=None).answers

    state = replace(state, answers=after(state, True, INTEGRITY[0], value="yes"))
    note = {"facets": {}, "detail": "we test it"}
    begun = after(state, False, *covers, **note)
    saved = replace(state, answers=after(state, True, *covers, **note))
    later = saved.answer(Answers(revision=0), limits=None)
    assert begun.facts == later.answers.facts
    assert [fact.value for fact in begun.facts] == ["no"]


def test_a_draft_share_keeps_the_part_that_it_leaves_out():
    """The follow-up of a report reopens no part, so a new analysis carries the
    part that the share of the report answered."""

    def shared(**facets):
        answer = FactAnswer(key=("", *AUDIT[1:]), facets=facets)
        return SentAnswers(shares=(SharedAnswer(answer=answer, covers=AUDIT[:1]),))

    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="alice",
        sources=[DESCRIPTION],
        frameworks=sample_selection(),
        answers=shared(**{"records-actor": "yes", "record-protected": "no"}).written(),
    )
    record.draft = shared(**{"record-protected": "yes"})
    (held,) = record.held_answers([]).facts
    assert held.facets == {"records-actor": "yes", "record-protected": "yes"}


def _shape(key: tuple[str, ...], *covers: str, **told) -> SharedAnswer:
    """A share of the question of ``key``."""
    answer = FactAnswer.model_validate({"key": ("", *key[1:]), **told})
    return SharedAnswer(answer=answer, covers=covers)


def _reloaded(held: AnswerSet) -> AnswerSet:
    """``held`` as the store of a job reads it back."""
    adapter: TypeAdapter[AnswerSet] = TypeAdapter(HeldAnswerSet)
    return adapter.validate_json(adapter.dump_json(held), context=STORED)


def _reach(**facets: str) -> FactAnswer:
    return FactAnswer.model_validate({"key": REACHABILITY, "facets": facets})


def sharing(shared: FactAnswer) -> AnswerState:
    """A paused job that holds ``shared`` as a share of its one element."""
    share = _shape(shared.key, shared.key[0], facets=shared.facets)
    state = paused(checkpoint=checkpoint())
    given = SentAnswers(shares=(share,))
    saved = state.answer(Answers(given=given, save=True, revision=3), limits=None)
    assert isinstance(saved, SavedAnswers)
    return replace(state, answers=saved.answers)


def _started(state: AnswerState) -> ResumedJob:
    begun = state.answer(Answers(revision=3), limits=None)
    assert isinstance(begun, ResumedJob)
    return begun


def _exposure(begun: ResumedJob) -> str:
    """The exposure that the lanes of the started job read."""
    report = resume(begun.checkpoint, begun.answers.facts)
    return report.system_model.attribute_value(REACHABILITY[0], "exposure")


ACTOR_REACH = {"internet": "yes", "named-callers": "no"}
ACTOR, PROTECTED = {"records-actor": "yes"}, {"record-protected": "no"}


class TestEachPartKeepsItsOrigin:
    """A share holds, for each element that it covers, only the parts that it
    wrote and that the element does not answer on its own."""

    @pytest.mark.parametrize("share_first", [True, False])
    def test_a_share_leaves_with_its_own_part_only(self, share_first):
        """In each order of the two answers, and at a second withdrawal."""
        share = SentAnswers(shares=(_shape(AUDIT, AUDIT[0], facets=ACTOR),))
        own = SentAnswers(facts=(FactAnswer(key=AUDIT, facets=PROTECTED),))
        given = (share, own) if share_first else (own, share)
        held = _reloaded(_save(_save(AnswerSet(), given[0]), given[1]))
        assert held.facts[0].facets == ACTOR | PROTECTED
        assert held.shares == share.shares

        left = SentAnswers(shares=(_shape(AUDIT, facets=ACTOR),))
        for _ in range(2):
            held = _reloaded(_save(held, left))
            assert held == AnswerSet(facts=own.facts)

    @pytest.mark.parametrize("said", ["yes", "no", "unknown"])
    def test_an_own_answer_to_a_shared_part_stays(self, said):
        """Also where it is equal to the share. The share keeps its other part."""
        both = ACTOR | PROTECTED
        held = _save(
            AnswerSet(), SentAnswers(shares=(_shape(AUDIT, AUDIT[0], facets=both),))
        )
        own = FactAnswer(key=AUDIT, facets={"records-actor": said})
        held = _reloaded(_save(held, SentAnswers(facts=(own,))))
        assert held.facts[0].facets == {"records-actor": said} | PROTECTED
        assert held.shares == (_shape(AUDIT, AUDIT[0], facets=PROTECTED),)

        held = _save(held, SentAnswers(shares=(_shape(AUDIT, facets=both),)))
        assert held == AnswerSet(facts=(own,))

    def test_an_answer_in_one_request_with_the_take_back(self):
        """The page sends the parts that the element keeps, and the share
        without the element. A part that the answer names stays, and another
        part of the share goes."""
        share = _shape(AUDIT, AUDIT[0], facets=ACTOR)
        held = _save(AnswerSet(), SentAnswers(shares=(share,)))
        left = (_shape(AUDIT, facets=ACTOR),)
        for facets in (PROTECTED, ACTOR | PROTECTED):
            own = FactAnswer(key=AUDIT, facets=facets)
            after = _save(held, SentAnswers(facts=(own,), shares=left))
            assert after == AnswerSet(facts=(own,))

    @pytest.mark.parametrize("catalog", [True, False], ids=["catalog", "no catalog"])
    @pytest.mark.parametrize(
        ("key", "shared"),
        [
            (AUDIT, {"facets": ACTOR | PROTECTED}),
            (REACHABILITY, {"facets": ACTOR_REACH}),
            (EXPOSURE, {"value": "internal"}),
            (INTEGRITY, {"value": "yes"}),
        ],
        ids=["parts", "parts of the internet", "attribute", "one value"],
    )
    def test_a_note_in_one_request_with_the_take_back(self, key, shared, catalog):
        """The share answers the whole question, so the job asks it again after
        the take-back. The note stays, and the question is open."""
        start = checkpoint() if catalog else uncatalogued().checkpoint
        state = uncatalogued(checkpoint=start)
        share = SentAnswers(shares=(_shape(key, key[0], **shared),))
        held = state.answer(Answers(given=share, save=True, revision=3), limits=None)
        state = replace(state, answers=_reloaded(held.answers))
        note = FactAnswer(key=key, value="unknown", facets={}, detail="we checked it")
        given = SentAnswers(facts=(note,), shares=(_shape(key, **shared),))

        kept = state.answer(Answers(given=given, save=True, revision=3), limits=None)

        assert kept.answers == AnswerSet(facts=(note,))
        assert key in replace(state, answers=kept.answers).questions.asked
        begun = state.answer(Answers(given=given, revision=3), limits=None)
        assert isinstance(begun, ResumedJob)

    def test_a_note_and_a_take_back_in_a_draft(self):
        """The draft keeps the note alone, and the follow-up refuses to take
        back a share that the run of its report read."""
        note = FactAnswer(key=AUDIT, value="unknown", facets={}, detail="checked")
        both = {"facets": ACTOR | PROTECTED}
        given = SentAnswers(facts=(note,), shares=(_shape(AUDIT, **both),))
        shared = SentAnswers(shares=(_shape(AUDIT, AUDIT[0], **both),))
        audit = sample_report([asking_threat(key_ref(AUDIT))]).analyses
        report = replace(paused(checkpoint=checkpoint()), waiting=False, analyses=audit)
        drafted = report.answer(
            Answers(given=shared, save=True, revision=3), limits=None
        )

        kept = replace(report, draft=drafted.draft).answer(
            Answers(given=given, save=True, revision=3), limits=None
        )

        assert kept.draft == SentAnswers(facts=(note,))
        read = replace(report, answers=shared.written())
        begun = read.answer(Answers(given=given, revision=3), limits=None)
        (fact,) = begun.answers.facts
        assert (fact.facets, fact.detail) == (ACTOR | PROTECTED, "checked")

    def test_another_covered_element_keeps_the_share(self):
        """The exception of one element changes no other element."""
        value = _share("mutual TLS", STORE, READ, LOGIN)
        held = _save(AnswerSet(), SentAnswers(shares=(value,)))
        note = FactAnswer(key=_key(READ), facets={}, detail="by the mesh")
        held = _save(held, SentAnswers(facts=(note,)))
        assert held.shares == (value,)
        own = FactAnswer(key=_key(LOGIN), value="password")
        held = _save(held, SentAnswers(facts=(own,)))
        assert _values(held) == {
            STORE: "mutual TLS",
            READ: "mutual TLS",
            LOGIN: "password",
        }

        held = _save(held, SentAnswers(shares=(_share("mutual TLS", STORE),)))

        assert {fact.key: fact for fact in held.facts} == {
            _key(STORE): FactAnswer(key=_key(STORE), value="mutual TLS"),
            _key(READ): note,
            _key(LOGIN): own,
        }

    def test_the_run_reads_only_the_own_part_after_the_withdrawal(self):
        """The answers Source and the projected model lose the shared part."""
        both = _reach(internet="yes"), _reach(**{"named-callers": "yes"})
        state = sharing(both[0])
        for given in (
            SentAnswers(facts=(both[1],)),
            SentAnswers(shares=(_shape(REACHABILITY, facets=both[0].facets),)),
        ):
            before = _started(state)
            saved = state.answer(
                Answers(given=given, save=True, revision=3), limits=None
            )
            state = replace(state, answers=_reloaded(saved.answers))
        after = _started(state)

        assert [fact_line(fact) for fact in after.answers.facts] == [fact_line(both[1])]
        assert "Can the internet reach it?" in before.sources[-1].text
        assert "Can the internet reach it?" not in after.sources[-1].text
        assert _exposure(before) == "internet-facing"
        assert _exposure(after) == "unknown"

    @pytest.mark.parametrize("share_first", [True, False])
    def test_a_draft_keeps_the_own_part_beside_the_shared_part(self, share_first):
        """A report's draft holds the two apart, and its run reads both."""
        share = SentAnswers(shares=(_shape(AUDIT, AUDIT[0], facets=ACTOR),))
        own = SentAnswers(facts=(FactAnswer(key=AUDIT, facets=PROTECTED),))
        first, later = (share, own) if share_first else (own, share)
        draft = later.over(first)
        assert (draft.shares, draft.facts) == (share.shares, own.facts)
        (written,) = draft.written().facts
        assert written.facets == ACTOR | PROTECTED

        left = SentAnswers(shares=(_shape(AUDIT, facets=ACTOR),)).over(draft)
        assert left == own

    def test_a_follow_up_runs_on_a_draft_of_both(self):
        """The two are drafts of two saves, and the start reads both."""
        report = replace(paused(checkpoint=checkpoint()), waiting=False)
        report = replace(report, analyses=ASKING.analyses)
        both = {"internet": "yes"}, {"named-callers": "yes"}
        share = _shape(REACHABILITY, REACHABILITY[0], facets=both[0])
        for given in (
            SentAnswers(shares=(share,)),
            SentAnswers(facts=(_reach(**both[1]),)),
        ):
            kept = report.answer(
                Answers(given=given, save=True, revision=3), limits=None
            )
            assert isinstance(kept, SavedDraft)
            report = replace(report, draft=kept.draft)

        begun = report.answer(Answers(revision=3), limits=None)

        assert [fact.facets for fact in begun.answers.facts] == [both[0] | both[1]]
        assert begun.answers.shares == (share,)

    def test_an_own_answer_in_a_follow_up_keeps_the_settled_shared_part(self):
        """The follow-up reopens no part, also where the request takes the
        element out of the share."""
        held = SentAnswers(shares=(_shape(AUDIT, AUDIT[0], facets=ACTOR),)).written()
        report = replace(
            paused_state(MODEL, {"stride": {}}, (), ()), answers=held, waiting=False
        )
        own = FactAnswer(key=AUDIT, facets=PROTECTED)
        left = _shape(AUDIT, facets=ACTOR)
        given = SentAnswers(facts=(own,), shares=(left,))

        begun = report.answer(Answers(given=given, revision=0), limits=None)

        assert begun.answers.facts[0].facets == ACTOR | PROTECTED

    @pytest.mark.parametrize("waiting", [True, False])
    def test_two_own_answers_to_one_question_are_refused(self, waiting):
        own = FactAnswer(key=INTEGRITY, value="yes")
        given = SentAnswers(facts=(own, own.model_copy(update={"value": "no"})))
        state = replace(paused_state(MODEL, {"stride": {}}, (), ()), waiting=waiting)
        with pytest.raises(ValueError, match="answers one open fact twice"):
            state.answer(Answers(given=given, save=True, revision=0), limits=None)

    def test_a_draft_keeps_an_own_value_beside_a_shared_note(self):
        own = FactAnswer(key=INTEGRITY, value="no")
        note = _shape(INTEGRITY, INTEGRITY[0], facets={}, detail="we log it")
        draft = SentAnswers(shares=(note,)).over(SentAnswers(facts=(own,)))
        assert draft.facts == (own,)
        (written,) = draft.written().facts
        assert (written.value, written.detail) == ("no", "we log it")

    @pytest.mark.parametrize("seed", range(80))
    def test_a_random_job_against_a_simple_model_of_each_part(self, seed):
        """The model holds the own parts and the shared parts apart, and each
        own part lies over the shared one. Each save goes through a reload."""
        draw = random.Random(seed)
        names = ("records-actor", "record-protected")

        def parts(least: int) -> dict[str, str]:
            chosen = draw.sample(names, draw.randint(least, len(names)))
            return {name: draw.choice(["yes", "no", "unknown"]) for name in chosen}

        held, own, shared = AnswerSet(), dict[str, str](), dict[str, str]()
        for _ in range(8):
            sent, share = parts(0), draw.choice([None, (), AUDIT[:1]])
            answer = parts(1)
            if share and sent.keys() & answer.keys():
                sent = {}
            if share is None and not sent:
                continue
            facts = (FactAnswer(key=AUDIT, facets=sent),) if sent else ()
            shares = (
                (_shape(AUDIT, *share, facets=answer),) if share is not None else ()
            )
            held = _reloaded(_save(held, SentAnswers(facts=facts, shares=shares)))

            if share is not None:
                shared = dict(answer) if share else {}
            own = {k: v for k, v in own.items() if not (share and k in answer)} | sent
            shared = {k: v for k, v in shared.items() if k not in sent}
            both = shared | own
            assert [fact.facets for fact in held.facts] == ([both] if both else [])
            assert [s.answer.facets for s in held.shares] == (
                [shared] if shared else []
            )


class TestARequestTakesANoteAway:
    """An empty facet map with no detail takes the held note away, and no job
    stores it."""

    @pytest.mark.parametrize(
        ("key", "answer"),
        [(AUDIT, {"facets": ACTOR}), (INTEGRITY, {"value": "yes"}), (AUDIT, None)],
        ids=["parts", "one value", "note alone"],
    )
    def test_the_rest_of_the_answer_stays(self, key, answer):
        told = {"facets": {}} if answer is None else answer
        noted = FactAnswer(key=key, detail="we checked it", **told)
        taken = SentAnswers(facts=(FactAnswer(key=key, facets={}),))
        left = () if answer is None else (FactAnswer(key=key, **answer),)
        state = uncatalogued()
        held = state.answer(
            Answers(given=SentAnswers(facts=(noted,)), save=True, revision=3),
            limits=None,
        )
        state = replace(state, answers=_reloaded(held.answers))

        saved = state.answer(Answers(given=taken, save=True, revision=3), limits=None)

        assert saved.answers == AnswerSet(facts=left)
        assert _started(replace(state, answers=saved.answers)).answers.facts == left

    def test_a_note_of_a_share_goes_from_one_element(self):
        value = _share("mutual TLS", STORE, READ)
        answer = value.answer.model_copy(update={"detail": "by the mesh"})
        shared = value.model_copy(update={"answer": answer})
        held = _save(AnswerSet(), SentAnswers(shares=(shared,)))
        taken = FactAnswer(key=_key(READ), facets={})
        held = _reloaded(_save(held, SentAnswers(facts=(taken,))))
        assert [(fact.key, fact.detail) for fact in held.facts] == [
            (_key(STORE), "by the mesh"),
            (_key(READ), ""),
        ]
        assert [share.covers for share in held.shares] == [(STORE,), (READ,)]
        with pytest.raises(ValueError, match="either a shared answer or its own"):
            check_shares((shared,), (taken,))

    def test_a_note_that_an_earlier_analysis_read_stays(self):
        """No stored field says that the note went, so the service refuses the
        request. The note of a draft goes, and a draft can lose its last
        answer."""
        noted = FactAnswer(key=AUDIT, facets=ACTOR, detail="we checked it")
        taken = SentAnswers(facts=(FactAnswer(key=AUDIT, facets={}),))
        audit = sample_report([asking_threat(key_ref(AUDIT))]).analyses
        report = replace(paused(checkpoint=checkpoint()), waiting=False, analyses=audit)
        answers = Answers(given=taken, save=True, revision=3)
        with pytest.raises(
            ValueError, match='earlier analysis read the note of "What record'
        ):
            replace(report, answers=AnswerSet(facts=(noted,))).answer(
                answers, limits=None
            )
        note = FactAnswer(key=AUDIT, facets={}, detail="we checked it")
        with pytest.raises(
            ValueError, match='earlier analysis read the note of "What record'
        ):
            replace(
                paused(checkpoint=checkpoint()), carried_in=AnswerSet(facts=(note,))
            ).answer(answers, limits=None)
        drafted = replace(report, draft=SentAnswers(facts=(note,)))
        assert drafted.answer(answers, limits=None).draft == SentAnswers()

    def test_a_control_and_a_share_hold_none(self):
        assert not states_a_protection(FactAnswer(key=AUDIT, facets={}))
        with pytest.raises(ValueError, match="an answer or a note"):
            _shape(AUDIT, AUDIT[0], facets={})

    def test_a_correction_of_one_value_takes_none(self):
        """The same value with no note is no other answer. Another value is one."""
        final = replace(
            paused(checkpoint=checkpoint()),
            waiting=False,
            final=True,
            answers=AnswerSet(
                facts=(FactAnswer(key=EXPOSURE, value="internal", detail="checked"),)
            ),
        )
        with pytest.raises(ValueError, match="takes none away"):
            final.correct([FactAnswer(key=EXPOSURE, value="internal")], revision=3)
        other = FactAnswer(key=EXPOSURE, value="internet-facing")
        assert final.correct([other], revision=3) == [other]

        unsure = FactAnswer(key=AUDIT, value="unknown", detail="checked")
        final = replace(final, answers=AnswerSet(facts=(unsure,)))
        part = FactAnswer(key=AUDIT, facets={"records-actor": "unknown"})
        with pytest.raises(ValueError, match="takes none away"):
            final.correct([part], revision=3)

    def test_a_correction_takes_none(self):
        """The change of the part alone is a correction."""
        noted = FactAnswer(key=AUDIT, facets=ACTOR, detail="we checked it")
        final = replace(
            paused(checkpoint=checkpoint()),
            waiting=False,
            final=True,
            answers=AnswerSet(facts=(noted,)),
        )
        taken = FactAnswer(key=AUDIT, facets={})
        with pytest.raises(ValueError, match="takes none away"):
            final.correct([taken], revision=3)
        changed = FactAnswer(key=AUDIT, facets={"records-actor": "no"})
        assert final.correct([changed], revision=3) == [changed]

    @pytest.mark.parametrize(
        ("key", "read"),
        [(EXPOSURE, {"value": "internal"}), (AUDIT, {"facets": ACTOR})],
        ids=["one value", "parts"],
    )
    def test_a_correction_of_the_note_alone_changes_the_answer(self, key, read):
        noted = FactAnswer(key=key, detail="we checked it", **read)
        final = replace(
            paused(checkpoint=checkpoint()),
            waiting=False,
            final=True,
            answers=AnswerSet(facts=(noted,)),
        )
        given = FactAnswer(key=key, facets={}, detail="only in staging")

        corrections = final.correct([given], revision=3)

        assert corrections == [given]
        (fact,) = merged_facts(final.answers.facts, corrections)
        assert (fact.value, fact.detail) == (noted.value, "only in staging")
        with pytest.raises(ValueError, match="change no answer"):
            replace(final, corrections=corrections).correct([given], revision=3)

    def test_a_correction_says_that_an_open_part_is_not_known(self):
        final = replace(
            paused(checkpoint=checkpoint()),
            waiting=False,
            final=True,
            answers=AnswerSet(facts=(FactAnswer(key=AUDIT, facets=ACTOR),)),
        )
        other = next(f.id for f in answer_facets(AUDIT) if f.id not in ACTOR)
        given = FactAnswer(key=AUDIT, facets={other: "unknown"})
        assert final.correct([given], revision=3) == [given]


def test_a_share_writes_only_its_own_question():
    """An authentication share writes no other attribute of the parts it
    covers, such as who may do what at a service."""
    held = _save(AnswerSet(), SentAnswers(shares=(_share("company SSO", STORE, READ),)))
    assert {fact.key[1] for fact in held.facts} == {"authentication"}
    assert {fact.key[4] for fact in held.facts} == {""}


def test_a_part_takes_a_shared_answer_or_its_own_not_both():
    own = FactAnswer(key=_key(STORE), value="API key")
    with pytest.raises(ValueError, match="not both"):
        _save(AnswerSet(), SentAnswers(facts=(own,), shares=(_share("mTLS", STORE),)))
    with pytest.raises(ValueError, match="once"):
        _save(
            AnswerSet(),
            SentAnswers(shares=(_share("mTLS", STORE), _share("API key", READ))),
        )


def test_a_share_names_a_shape_and_each_part_once():
    with pytest.raises(ValidationError, match="leaves the element empty"):
        SharedAnswer(answer=FactAnswer(key=_key(STORE), value="mTLS"), covers=(READ,))
    with pytest.raises(ValidationError, match="each element once"):
        _share("mTLS", STORE, STORE)


def test_a_share_survives_the_store_and_the_request_body():
    held = _save(AnswerSet(), SentAnswers(shares=(_share("mutual TLS", STORE, READ),)))
    adapter: TypeAdapter[AnswerSet] = TypeAdapter(HeldAnswerSet)
    assert adapter.validate_json(adapter.dump_json(held)) == held
    body = {
        "shares": [held.shares[0].model_dump(mode="json")],
        "save": True,
        "revision": 0,
    }
    assert read_answers(body).given.shares == held.shares


def test_one_request_counts_each_covered_element_toward_its_bound():
    half = MAX_FACT_ANSWERS * 3 // 4
    shares = [
        {
            "answer": {"key": list(AUTH), "value": "mTLS"},
            "covers": [f"process:{side}{n}" for n in range(half)],
        }
        for side in "ab"
    ]
    with pytest.raises(BodyRefused, match="each element"):
        read_answers({"shares": shares, "save": True, "revision": 0})


def test_the_served_questions_return_the_held_shares(tiers):  # noqa: F811
    """A reload reads the coverage back (ADR 0114)."""
    held = _save(AnswerSet(), SentAnswers(shares=(_share("mutual TLS", STORE, READ),)))
    client, store = seeded_client(tiers)
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id=WEB_OWNER,
        sources=[DESCRIPTION],
        frameworks=sample_selection(),
        answers=held,
    )
    record.transition("running")
    record.report = sample_report([sample_threat()])
    record.transition("completed")
    asyncio.run(admit(store, record))
    served = served_questions(client, record.id)
    assert served["answered_shares"] == [held.shares[0].model_dump(mode="json")]
    assert served["draft_shares"] == []


def test_a_later_share_replaces_an_earlier_answer_of_a_part_it_covers():
    """A report's draft composes each save over the last (ADR 0070): a part
    answered on its own, then ticked, takes the share and is no clash."""
    own = SentAnswers(facts=(FactAnswer(key=_key(STORE), value="API key"),))
    later = SentAnswers(shares=(_share("mutual TLS", STORE, READ),)).over(own)
    assert later.facts == ()
    check_shares(later.shares, later.facts)


def test_a_draft_share_reaches_what_a_new_analysis_carries():
    """``held_answers`` writes a draft's shares out, so a job that carries
    this one's answers reads each covered element (ADR 0079)."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="alice",
        sources=[DESCRIPTION],
        frameworks=sample_selection(),
    )
    record = record.model_copy(
        update={"draft": SentAnswers(shares=(_share("mutual TLS", STORE, READ),))}
    )
    assert _values(record.held_answers([])) == {
        STORE: "mutual TLS",
        READ: "mutual TLS",
    }


def test_a_draft_counts_each_covered_element_toward_the_held_limit():
    attributes = (
        "authentication",
        "encryption_in_transit",
        "protocol",
        "encryption_at_rest",
        "trust_zone",
        "exposure",
    )
    covers = tuple(f"process:p{n}" for n in range(MAX_FACT_ANSWERS))
    draft = SentAnswers(
        shares=tuple(
            SharedAnswer(
                answer=FactAnswer(key=("", name, "", "", "", ""), value="x"),
                covers=covers,
            )
            for name in attributes
        )
    )
    assert len(attributes) * MAX_FACT_ANSWERS > MAX_HELD_FACTS
    with pytest.raises(ValueError, match="each element"):
        TypeAdapter(HeldSentAnswers).validate_python(draft)


def test_a_follow_up_takes_back_no_settled_shared_answer():
    """A report's follow-up refuses a share that takes an element back, as it
    refuses an ``unknown`` answer to that element's fact: each one reopens a
    settled fact. A new value for a covered element passes."""
    held = _save(AnswerSet(), SentAnswers(shares=(_share("mutual TLS", STORE, READ),)))
    report = replace(
        paused_state(MODEL, {"stride": {}}, (), ()), answers=held, waiting=False
    )
    unknown = FactAnswer(key=_key(STORE), value="unknown")
    for given in (
        SentAnswers(facts=(unknown,)),
        SentAnswers(shares=(_share("mutual TLS", READ),)),
    ):
        with pytest.raises(ValueError, match="an earlier answer settled this fact"):
            report.answer(Answers(given=given, revision=0), limits=None)
    own = FactAnswer(key=_key(STORE), value="API key")
    for given in (
        SentAnswers(shares=(_share("API key", STORE, READ),)),
        SentAnswers(facts=(own,), shares=(_share("mutual TLS", READ),)),
    ):
        resumed = report.answer(Answers(given=given, revision=0), limits=None)
        assert _values(resumed.answers)[STORE] == "API key"
