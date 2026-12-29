"""A shared answer is stored with the elements it covers (#2029 package 2, ADR 0114)."""

from __future__ import annotations

import asyncio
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
from katra.answer_state import Answers, SavedAnswers
from katra.fact_answers import MAX_FACT_ANSWERS, MAX_HELD_FACTS, FactAnswer
from katra.jobs import JobRecord
from katra.system_model import ELEMENT_ID_MAX_CHARS, SystemModel, control_from_text
from tests.factories import (
    WEB_OWNER,
    admit,
    sample_report,
    sample_selection,
    sample_threat,
    valid_model,
)
from tests.test_questions import DESCRIPTION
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
