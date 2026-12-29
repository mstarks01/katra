"""A new analysis carries the answers of an earlier job (ADR 0079).

An owner who analyses a system again would otherwise answer the same
questions again. So a submission names one earlier job of its owner, and
the new job carries every answer that job holds. Its own questions take
each answer they still ask, as an amended job's questions do (ADR 0072). The
frameworks that a job selects decide its questions, so an answer outside the
selection is set aside and kept (ADR 0182, rule 4).
"""

from __future__ import annotations

import asyncio

from katra.answer_sets import NO_ANSWERS, AnswerSet, SentAnswers
from katra.answer_state import Answers, AnswerState
from katra.claims import FrameworkName, UnknownRef
from katra.fact_answers import MAX_HELD_FACTS, FactAnswer
from katra.jobs import JobRecord
from katra.links import LinkAnswer
from katra.sources import Source
from katra.system_model import UNKNOWN
from tests.factories import (
    DESCRIPTION_TEXT,
    WEB_OWNER,
    memory_store,
    sample_selection,
)
from tests.test_job_answers import OWNER, PICKED, Starts, operations
from tests.test_job_answers import submission as seam_submission
from tests.test_pause import held, waiting
from tests.test_webapp import SAME_ORIGIN, posted
from tests.test_webapp_questions import (  # noqa: F401
    ran,
    seeded_client,
    served_questions,
    tiers,
)

STORE = "store:orders-db"
GONE = FactAnswer(
    key=UnknownRef(element_id="store:gone", attribute="encryption_at_rest").key,
    value="AES",
)


def _fact(value: str, attribute: str = "encryption_at_rest") -> FactAnswer:
    return FactAnswer(key=(STORE, attribute, "", "", "", ""), value=value)


def _holding(store, owner: str = OWNER, **held_answers) -> str:
    """A waiting job of ``owner``'s that holds ``held_answers``."""
    job = waiting(store, owner=owner)
    record = asyncio.run(store.get(job))
    asyncio.run(store.save(record.model_copy(update=held_answers)))
    return job


def carry(store, earlier: str, owner: str = OWNER) -> str:
    """The ID of a new job of ``owner``'s that carries the answers ``earlier`` holds.

    :meth:`~katra.job_answers.JobAnswers.submit` admits it, as the web app's
    submission does, and starts no run.
    """
    started = asyncio.run(
        operations(store).submit(
            owner,
            seam_submission(questions=True, answers_from=earlier),
            start=Starts(),
            caller_role="member",
        )
    )
    return started.job_id


def submit_carrying(client, answers_from: str):
    """The web app's submission of a job that asks and carries ``answers_from``."""
    body = posted("A web app.") | {"questions": True, "answers_from": answers_from}
    return client.post("/analyze", json=body, headers=SAME_ORIGIN)


class TestWhatAJobHolds:
    def test_a_later_answer_lies_over_an_earlier_one(self):
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description(DESCRIPTION_TEXT)],
            frameworks=sample_selection(),
            carried=AnswerSet(facts=(_fact("carried"), _fact("kept", "protocol"))),
            answers=AnswerSet(facts=(_fact("answered"),)),
        )
        record.draft = SentAnswers(facts=(_fact("drafted"),))
        record.corrections = [_fact("corrected")]

        held_facts = {
            fact.key[1]: fact.value for fact in record.held_answers(controls=True).facts
        }

        assert held_facts == {"encryption_at_rest": "corrected", "protocol": "kept"}

    def test_it_holds_the_link_answers_too(self):
        link = LinkAnswer(principal="shoppers", element="entity:shopper")
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description(DESCRIPTION_TEXT)],
            frameworks=sample_selection(),
            answers=AnswerSet(links=(link,)),
        )
        assert record.held_answers(controls=True).links == (link,)


class TestTheRefusals:
    """The status each refusal of the web app's submission takes;
    ``tests/test_job_answers.py`` tests the carried set itself."""

    def test_another_owner_s_job_reads_as_missing(self, tiers):  # noqa: F811
        client, store = seeded_client(tiers)
        earlier = _holding(store, "bob", answers=AnswerSet(facts=(_fact("AES"),)))
        foreign = submit_carrying(client, earlier)
        missing = submit_carrying(client, "job-missing")
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json()["message"] == missing.json()["message"].replace(
            "job-missing", earlier
        )

    def test_a_job_that_holds_no_answer_is_refused(self, tiers):  # noqa: F811
        client, store = seeded_client(tiers)
        response = submit_carrying(client, waiting(store, owner=WEB_OWNER))
        assert response.status_code == 400
        assert "holds no answers" in response.json()["message"]

    def test_a_set_at_the_held_limit_carries_and_one_over_it_is_refused(
        self,
        tiers,  # noqa: F811
    ):
        """Each set a job holds is bounded; their union can pass the bound."""
        client, store = seeded_client(tiers)

        def facts(start, count):
            return tuple(
                FactAnswer(key=(f"store:s{i}", "protocol", "", "", "", ""), value="x")
                for i in range(start, start + count)
            )

        at = _holding(
            store, WEB_OWNER, answers=AnswerSet(facts=facts(0, MAX_HELD_FACTS))
        )
        over = _holding(
            store,
            WEB_OWNER,
            answers=AnswerSet(facts=facts(0, MAX_HELD_FACTS)),
            carried=AnswerSet(facts=facts(MAX_HELD_FACTS, 1)),
        )

        carried = submit_carrying(client, at)
        assert carried.status_code == 200, carried.text
        refused = submit_carrying(client, over)
        assert refused.status_code == 400
        assert f"at most {MAX_HELD_FACTS} fact answers" in refused.json()["message"]


class TestTheWebApp:
    """What the web app serves of a job that carries answers."""

    def test_the_new_job_s_questions_take_what_they_ask_and_list_the_rest(
        self,
        tiers,  # noqa: F811
    ):
        client, store = seeded_client(tiers)
        parent = waiting(store, owner=WEB_OWNER)
        asked = served_questions(client, parent)
        key = next(
            q["key"] for q in asked["early_questions"] if q["kind"] == "attribute"
        )
        taken = FactAnswer(key=tuple(key), value="none")
        earlier = _holding(store, WEB_OWNER, answers=AnswerSet(facts=(taken, GONE)))
        submitted = submit_carrying(client, earlier)
        assert submitted.status_code == 200, submitted.text
        child_id = submitted.json()["run"]
        assert ran(client, child_id) == "awaiting-answers"

        read = client.get(f"/workspace/runs/{child_id}").json()["questions"]

        assert [a["key"] for a in read["carried_dropped"]] == [list(GONE.key)]
        assert read["carried_kept"] == [key], "a page can mark what it kept"
        assert key in [q["key"] for q in read["answered_early"]]
        assert key not in [q["key"] for q in read["early_questions"]]

    def test_an_amendment_carries_what_a_new_analysis_carries(
        self,
        tiers,  # noqa: F811
    ):
        """Both new jobs read :meth:`JobRecord.held_answers`, so a carried answer
        the waiting job's questions dropped reaches each one, and each new
        job's own questions decide whether to take it."""
        client, store = seeded_client(tiers)
        parent = waiting(store, owner=WEB_OWNER)
        asked = served_questions(client, parent)
        key = next(
            q["key"] for q in asked["early_questions"] if q["kind"] == "attribute"
        )
        earlier = _holding(
            store,
            WEB_OWNER,
            answers=AnswerSet(facts=(FactAnswer(key=tuple(key), value="none"),)),
        )
        submitted = submit_carrying(client, earlier)
        assert submitted.status_code == 200, submitted.text
        child_id = submitted.json()["run"]
        assert ran(client, child_id) == "awaiting-answers"
        child = asyncio.run(store.get(child_id))
        child.carried = AnswerSet(facts=(*child.carried.facts, GONE))
        asyncio.run(store.save(child))

        amended = client.post(
            f"/amend/{child_id}",
            json={"text": "A CDN sits in front.", "revision": child.revision},
            headers=SAME_ORIGIN,
        )
        assert amended.status_code == 200, amended.text

        by_amendment = asyncio.run(store.get(amended.json()["run"])).carried
        by_submission = asyncio.run(
            store.get(carry(store, child_id, WEB_OWNER))
        ).carried
        assert by_amendment == by_submission == child.held_answers(controls=True)
        assert GONE in by_amendment.facts


WEB_APP = "process:web-app"
#: A fact that only a package whose rules read **Capabilities** asks.
OAUTH = FactAnswer(key=UnknownRef(capability="oauth").key, value="yes")
#: A fact that the question prior of ASVS names and the one of STRIDE does not.
#: Its answer also writes a row, because the attribute has an equivalent
#: predicate.
EXPOSED = FactAnswer(
    key=UnknownRef(element_id=WEB_APP, attribute="exposure").key,
    value="internet-facing",
)


class TestAnAnswerOutsideTheSelection:
    """The questions of the new job decide which carried answers it takes, so
    an answer that no selected package asks is set aside and kept (ADR 0182,
    rule 4)."""

    def paused(self, store, name: FrameworkName, carried: AnswerSet) -> str:
        """The ID of a job that selects ``name``, carries ``carried`` and waits
        at its pause with the exposure of the web app open."""
        checkpoint = held()
        processes = {one.id: one for one in checkpoint.system_model.processes}
        processes[WEB_APP].exposure = UNKNOWN
        job = waiting(store, owner=OWNER)
        record = asyncio.run(store.get(job))
        selected = [selection for selection in PICKED if selection.name == name]
        changed = {
            "frameworks": selected,
            "carried": carried,
            "checkpoint": checkpoint,
        }
        asyncio.run(store.save(record.model_copy(update=changed)))
        return job

    def state(self, store, job: str) -> AnswerState:
        return asyncio.run(operations(store).answerable(job, OWNER)).state()

    def test_it_is_dropped_and_kept_and_a_later_job_that_asks_it_takes_it(self):
        store = memory_store()
        earlier = _holding(store, answers=AnswerSet(facts=(OAUTH, EXPOSED)))
        given = asyncio.run(store.get(carry(store, earlier))).carried

        stride = self.paused(store, "stride", given)
        carried = self.state(store, stride).carried

        assert carried.taken == NO_ANSWERS
        assert carried.dropped.facts == (OAUTH, EXPOSED)
        assert {carried.reason(fact) for fact in carried.dropped.facts} == {"not-taken"}
        stored = asyncio.run(store.get(stride))
        assert stored.carried == given
        assert stored.held_answers(controls=True) == given

        given_again = asyncio.run(store.get(carry(store, stride))).carried
        asvs = self.paused(store, "asvs", given_again)
        assert self.state(store, asvs).carried.taken.facts == (OAUTH, EXPOSED)

    def test_it_writes_no_part_of_an_attribute_answer(self):
        """The parts are the value, the entry of ``answered``, the extracted
        values, the note and the catalog row. The job is equal to one that
        carries nothing."""
        store = memory_store()
        given = AnswerSet(facts=(EXPOSED,))
        carrying = self.state(store, self.paused(store, "stride", given))
        alone = self.state(store, self.paused(store, "stride", NO_ANSWERS))
        go = Answers(revision=alone.revision)

        assert carrying.carried.dropped == given
        assert carrying.questions.model == alone.questions.model
        assert carrying.questions.catalog == alone.questions.catalog
        assert carrying.answer(go, limits=None) == alone.answer(go, limits=None)

        taking = self.state(store, self.paused(store, "asvs", given)).questions
        written = taking.model.get(WEB_APP)
        assert written.exposure == EXPOSED.value
        assert "The submitter answered exposure" in written.notes
        assert (WEB_APP, "exposure") in {
            (place.element_id, place.attribute) for place in taking.model.answered
        }
        assert {(WEB_APP, "exposure"), (WEB_APP, "notes")} == {
            (held.element_id, held.attribute) for held in taking.model.extracted_values
        }
        assert ("internet-exposure", "answer") in {
            (row.predicate, row.origin) for row in taking.catalog.entries
        }
