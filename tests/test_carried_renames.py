"""The owner maps a carried answer's element to an element of the new model (ADR
0116)."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from evals.harness.early_rounds import paused_state
from katra.answer_bodies import read_answers
from katra.answer_sets import AnswerSet, SentAnswers
from katra.answer_state import Answers
from katra.carried_renames import (
    ElementRename,
    check_renames,
    missing_elements,
    rename_choices,
    renamed,
)
from katra.fact_answers import FactAnswer, key_ref
from katra.fact_writes import capability_statements
from katra.graph_api import RecordGraph
from katra.jobs import Checkpoint
from tests.factories import WEB_OWNER
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_answer_shares import MODEL, STORE
from tests.test_api import auth
from tests.test_evals_early_answerers import _capability
from tests.test_links import catalog_client
from tests.test_pause import waiting
from tests.test_reuse_answers import carry
from tests.test_webapp import SAME_ORIGIN
from tests.test_webapp_questions import seeded_client, tiers  # noqa: F401

OLD_STORE = "store:orders-database"
OLD_FLOW = "flow:process:web-app>store:orders-database>store-order"
ENCRYPTED = FactAnswer(
    key=(OLD_STORE, "encryption_at_rest", "", "", "", ""), value="AES-256"
)
AUTHENTICATED = FactAnswer(
    key=(OLD_FLOW, "authentication", "", "", "", ""), value="mutual TLS"
)
TO_STORE = ElementRename(earlier=OLD_STORE, element="store:orders-db")


def _state(*facts: FactAnswer, renames: tuple[ElementRename, ...] = ()):
    state = paused_state(MODEL, {"stride": {}}, (), ())
    return replace(state, carried_in=AnswerSet(facts=facts), renames=renames)


def _saved(state, renames):
    return state.answer(
        Answers(save=True, revision=state.revision, renames=renames), limits=None
    )


class TestTheRename:
    def test_a_missing_element_is_listed_with_the_elements_of_its_type(self):
        listed = _state(ENCRYPTED).carried.to_json(
            Checkpoint(system_model=MODEL, assertions=None).scope_graph()
        )

        (dropped,) = listed["carried_dropped"]
        assert dropped["reason"] == "missing-element"
        (choice,) = listed["rename_choices"]
        assert choice["earlier"] == OLD_STORE
        assert {one["element"] for one in choice["choices"]} == {
            e.id for e in MODEL.data_stores
        }

    def test_a_rename_carries_the_answer_and_its_flows(self):
        """The renamed store's flow ID names the store, so the flow's answer
        moves with it, and nothing guesses from the similar name."""
        before = _state(ENCRYPTED, AUTHENTICATED)
        assert before.carried.taken.empty

        saved = _saved(before, (TO_STORE,))
        after = _state(ENCRYPTED, AUTHENTICATED, renames=saved.renames)

        assert {a.key[0] for a in after.carried.taken.facts} == {
            "store:orders-db",
            STORE,
        }
        assert after.carried.to_json(
            Checkpoint(system_model=MODEL, assertions=None).scope_graph()
        )["carried_renames"] == [
            {"earlier": OLD_STORE, "element": "store:orders-db", "name": "Orders DB"}
        ]

    def test_a_save_without_renames_keeps_the_ones_the_job_holds(self):
        state = _state(ENCRYPTED, renames=(TO_STORE,))
        asked = state.questions.early[1]
        given = SentAnswers(facts=(FactAnswer(key=asked.key, value="password"),))
        saved = state.answer(
            Answers(given=given, save=True, revision=0, presented=(asked.key,)),
            limits=None,
        )
        assert saved.renames == (TO_STORE,)

    @pytest.mark.parametrize(
        ("rename", "refusal"),
        [
            (ElementRename(earlier=OLD_STORE, element="process:web-app"), "two types"),
            (
                ElementRename(earlier=OLD_STORE, element="store:nowhere"),
                "not an element",
            ),
            (
                ElementRename(earlier="store:orders-db", element="store:orders-db"),
                "carried answer names",
            ),
        ],
    )
    def test_a_rename_the_job_cannot_hold_is_refused(self, rename, refusal):
        with pytest.raises(ValueError, match=refusal):
            _saved(_state(ENCRYPTED), (rename,))

    def test_an_element_is_renamed_once(self):
        twice = (TO_STORE, ElementRename(earlier=OLD_STORE, element="store:orders-db"))
        with pytest.raises(ValueError, match="renamed once"):
            _saved(_state(ENCRYPTED), twice)

    def test_only_a_save_to_a_waiting_job_sends_renames(self):
        state = _state(ENCRYPTED)
        with pytest.raises(ValueError, match="only a save"):
            state.answer(Answers(revision=0, renames=(TO_STORE,)), limits=None)

    def test_a_renamed_answer_never_lies_over_a_carried_one(self):
        own = FactAnswer(key=("store:orders-db", *ENCRYPTED.key[1:]), value="none")
        held = renamed(AnswerSet(facts=(ENCRYPTED, own)), (TO_STORE,))
        assert held.facts == (own,)


def _renames_on(graph, carried: AnswerSet, renames: tuple[ElementRename, ...]):
    refusal: str | None = None
    try:
        check_renames(renames, carried, graph)
    except ValueError as error:
        refusal = str(error)
    return (
        missing_elements(carried, graph),
        rename_choices(carried, graph, ()),
        rename_choices(carried, graph, renames),
        refusal,
    )


@pytest.mark.parametrize(
    "renames",
    [
        (TO_STORE,),
        (ElementRename(earlier=OLD_STORE, element=STORE),),
        (TO_STORE, TO_STORE),
        (ElementRename(earlier=OLD_STORE, element="process:web-app"),),
    ],
)
def test_the_renames_read_the_elements_of_the_typed_graph(renames):
    """The missing elements, the choices and the refusal of a rename read the
    elements of the typed graph only, so the second implementation of the
    typed graph gives the same results as the adapter."""
    carried = AnswerSet(facts=(ENCRYPTED, AUTHENTICATED))
    adapter = _renames_on(RecordGraph.of_projected(MODEL, None), carried, renames)

    assert adapter[0] == (OLD_STORE, OLD_FLOW)
    assert adapter == _renames_on(
        MemoryGraph(memory_record(MODEL, None)), carried, renames
    )


def test_the_body_reads_renames_and_left_out_keeps_them():
    body = {"save": True, "revision": 0}
    assert read_answers(body).renames is None
    sent = read_answers(body | {"renames": [TO_STORE.model_dump()]})
    assert sent.renames == (TO_STORE,)


class TestTheRoute:
    def _carrying(self, store, owner=WEB_OWNER):
        job = waiting(store, owner=owner)
        record = asyncio.run(store.get(job))
        asyncio.run(
            store.save(
                record.model_copy(update={"carried": AnswerSet(facts=(ENCRYPTED,))})
            )
        )
        return job

    def test_a_saved_rename_survives_the_store_and_reaches_the_next_job(
        self,
        tiers,  # noqa: F811
    ):
        client, store = seeded_client(tiers)
        job = self._carrying(store)

        saved = client.post(
            f"/answer/{job}",
            json={"save": True, "revision": 0, "renames": [TO_STORE.model_dump()]},
            headers=SAME_ORIGIN,
        )
        read = client.get(f"/workspace/runs/{job}").json()["questions"]

        assert saved.status_code == 200, saved.text
        assert read["carried_renames"][0]["earlier"] == OLD_STORE
        assert read["carried_dropped"] == []
        held = asyncio.run(store.get(job)).held_answers()
        assert [a.key[0] for a in held.facts] == ["store:orders-db"]

    @pytest.mark.member
    def test_another_owner_cannot_rename(self, tiers):  # noqa: F811
        client, store = seeded_client(tiers)
        job = self._carrying(store, owner="bob")
        refused = client.post(
            f"/answer/{job}",
            json={"save": True, "revision": 0, "renames": [TO_STORE.model_dump()]},
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 404
        assert asyncio.run(store.get(job)).carried_renames == []

    def test_deleting_the_earlier_job_keeps_what_the_new_one_carried(self):
        client, store = catalog_client()
        earlier = waiting(store)
        record = asyncio.run(store.get(earlier))
        asyncio.run(
            store.save(
                record.model_copy(update={"answers": AnswerSet(facts=(ENCRYPTED,))})
            )
        )
        child = carry(store, earlier)
        assert client.delete(f"/v1/jobs/{earlier}", headers=auth()).status_code == 204

        assert asyncio.run(store.get(child)).carried.facts == (ENCRYPTED,)


class TestADependentAnswer:
    """A changed parent takes back only the carried answers under it
    (#2029 package 7): the sign-in parts go, and an unrelated answer stays."""

    def _carried(self) -> AnswerSet:
        return AnswerSet(
            facts=tuple(
                _capability(name, "yes")
                for name in (
                    "authentication",
                    "password-authentication",
                    "multi-factor-authentication",
                    "file-upload",
                )
            )
        )

    @staticmethod
    def _capability_names(answers: AnswerSet) -> list[str]:
        return sorted(key_ref(a.key).capability for a in answers.facts)

    def test_an_owner_s_no_takes_back_the_sign_in_parts(self):
        base = paused_state(MODEL, {"asvs": {"level": 2}}, (), ())
        state = replace(
            base,
            carried_in=self._carried(),
            answers=AnswerSet(facts=(_capability("authentication", "no"),)),
        )
        assert self._capability_names(state.carried.taken) == ["file-upload"]
        assert self._capability_names(state.carried.dropped) == [
            "multi-factor-authentication",
            "password-authentication",
        ]

    def test_sources_that_state_the_change_take_them_back_too(self):
        no = _capability("authentication", "no")
        stated = MODEL.model_copy(
            update={"capabilities": capability_statements(MODEL.capabilities, [no])}
        )
        state = replace(
            paused_state(stated, {"asvs": {"level": 2}}, (), ()),
            carried_in=self._carried(),
        )
        assert self._capability_names(state.carried.taken) == ["file-upload"]
        reasons = {
            e["reason"]
            for e in state.carried.to_json(
                Checkpoint(system_model=stated, assertions=None).scope_graph()
            )["carried_dropped"]
        }
        assert reasons == {"not-taken"}
