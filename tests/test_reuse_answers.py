"""A new analysis carries the answers of an earlier job (ADR 0079).

An owner who analyses a system again would otherwise answer the same
questions again. So a submission names one earlier job of its owner, and the new job carries
every answer that job holds. Its own questions take each answer they still
ask, as an amended job's questions do (ADR 0072).
"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from katra.answer_sets import AnswerSet, SentAnswers
from katra.claims import UnknownRef
from katra.fact_answers import MAX_HELD_FACTS, FactAnswer
from katra.jobs import JobRecord, WorkStore
from katra.links import LinkAnswer
from katra.sources import Source
from tests.factories import DESCRIPTION_TEXT, WEB_OWNER, memory_store, sample_selection
from tests.test_api import auth, submission
from tests.test_job_answers import OWNER, Starts, operations
from tests.test_job_answers import submission as seam_submission
from tests.test_links import catalog_client
from tests.test_pause import held, waiting
from tests.test_webapp import LOOPBACK, SAME_ORIGIN, posted
from tests.test_webapp_questions import PausingRunner, app_for, tiers  # noqa: F401
from webapp.main import Workspace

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


def carry(store, earlier: str) -> str:
    """The ID of a new job of alice's that carries the answers ``earlier`` holds.

    :meth:`~katra.job_answers.JobAnswers.submit` admits it, as the web app's
    submission does, and starts no run.
    """
    started = asyncio.run(
        operations(store).submit(
            OWNER,
            seam_submission(questions=True, answers_from=earlier),
            start=Starts(),
        )
    )
    return started.job_id


def web_client(tiers) -> tuple[TestClient, WorkStore]:  # noqa: F811
    """The web app over a store the test seeds, on an install with a catalog."""
    store = memory_store()
    app = app_for(tiers, PausingRunner(), workspace=Workspace(store=store))
    return TestClient(app, base_url=LOOPBACK), store


def submit_carrying(client, answers_from: str):
    """The web app's submission of a job that asks and carries ``answers_from``."""
    body = posted("A web app.") | {"questions": True, "answers_from": answers_from}
    return client.post("/analyze", json=body, headers=SAME_ORIGIN)


class TestWhatAJobHolds:
    def test_a_later_answer_lies_over_an_earlier_one(self):
        record = JobRecord.create(
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description(DESCRIPTION_TEXT)],
            frameworks=sample_selection(),
            carried=AnswerSet(facts=(_fact("carried"), _fact("kept", "protocol"))),
            answers=AnswerSet(facts=(_fact("answered"),)),
        )
        record.draft = SentAnswers(facts=(_fact("drafted"),))
        record.corrections = [_fact("corrected")]

        held_facts = {fact.key[1]: fact.value for fact in record.held_answers().facts}

        assert held_facts == {"encryption_at_rest": "corrected", "protocol": "kept"}

    def test_it_holds_the_link_answers_too(self):
        link = LinkAnswer(principal="shoppers", element="entity:shopper")
        record = JobRecord.create(
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description(DESCRIPTION_TEXT)],
            frameworks=sample_selection(),
            answers=AnswerSet(links=(link,)),
        )
        assert record.held_answers().links == (link,)


class TestTheRefusals:
    """The status each refusal of the web app's submission takes; the carried
    set itself is tested in ``tests/test_job_answers.py``."""

    def test_another_owner_s_job_reads_as_missing(self, tiers):  # noqa: F811
        client, store = web_client(tiers)
        earlier = _holding(store, "bob", answers=AnswerSet(facts=(_fact("AES"),)))
        foreign = submit_carrying(client, earlier)
        missing = submit_carrying(client, "job-missing")
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json()["message"] == missing.json()["message"].replace(
            "job-missing", earlier
        )

    def test_a_job_that_holds_no_answer_is_refused(self, tiers):  # noqa: F811
        client, store = web_client(tiers)
        response = submit_carrying(client, waiting(store, owner=WEB_OWNER))
        assert response.status_code == 400
        assert "holds no answers" in response.json()["message"]

    def test_a_set_at_the_held_limit_carries_and_one_over_it_is_refused(
        self,
        tiers,  # noqa: F811
    ):
        """Each set a job holds is bounded; their union can pass the bound."""
        client, store = web_client(tiers)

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


class TestTheRoute:
    """What the ``/v1`` routes serve of a job that carries answers."""

    def test_a_job_that_does_not_pause_is_refused_what_it_would_never_read(self):
        client, store = catalog_client()
        earlier = _holding(store, answers=AnswerSet(facts=(_fact("AES"),)))
        response = client.post(
            "/v1/jobs",
            json=submission(answers_from=earlier),
            headers=auth(),
        )
        assert response.status_code == 400
        assert "turn the questions on" in response.json()["detail"]

    def test_the_new_job_s_questions_take_what_they_ask_and_list_the_rest(self):
        client, store = catalog_client()
        parent = waiting(store)
        asked = client.get(f"/v1/jobs/{parent}/questions", headers=auth()).json()
        key = next(
            q["key"] for q in asked["early_questions"] if q["kind"] == "attribute"
        )
        taken = FactAnswer(key=tuple(key), value="none")
        earlier = _holding(store, answers=AnswerSet(facts=(taken, GONE)))
        child_id = carry(store, earlier)
        child = asyncio.run(store.get(child_id))
        asyncio.run(
            store.save(
                child.model_copy(
                    update={"status": "awaiting-answers", "checkpoint": held()}
                )
            )
        )

        read = client.get(f"/v1/jobs/{child_id}/questions", headers=auth()).json()

        assert [a["key"] for a in read["carried_dropped"]] == [list(GONE.key)]
        assert read["carried_kept"] == [key], "a page can mark what it kept"
        assert key in [q["key"] for q in read["answered_early"]]
        assert key not in [q["key"] for q in read["early_questions"]]

    def test_an_amendment_carries_what_a_new_analysis_carries(self):
        """Both new jobs read :meth:`JobRecord.held_answers`, so a carried answer
        the waiting job's questions dropped reaches each one, and each new
        job's own questions decide whether to take it."""
        client, store = catalog_client()
        parent = waiting(store)
        asked = client.get(f"/v1/jobs/{parent}/questions", headers=auth()).json()
        key = next(
            q["key"] for q in asked["early_questions"] if q["kind"] == "attribute"
        )
        earlier = _holding(
            store, answers=AnswerSet(facts=(FactAnswer(key=tuple(key), value="none"),))
        )
        child_id = carry(store, earlier)
        child = asyncio.run(store.get(child_id)).model_copy(
            update={"status": "awaiting-answers", "checkpoint": held()}
        )
        child.carried = AnswerSet(facts=(*child.carried.facts, GONE))
        asyncio.run(store.save(child))

        amended = client.post(
            f"/v1/jobs/{child_id}/amendments",
            json={"text": "A CDN sits in front.", "revision": child.revision},
            headers=auth(),
        )
        assert amended.status_code == 201, amended.text

        by_amendment = asyncio.run(store.get(amended.json()["job_id"])).carried
        by_submission = asyncio.run(store.get(carry(store, child_id))).carried
        assert by_amendment == by_submission == child.held_answers()
        assert GONE in by_amendment.facts
