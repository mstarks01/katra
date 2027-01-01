"""A route that parses a stored record refuses one of another version (#1532).

Each test seeds a job, then states an older ``schema_version`` on its record
through :meth:`~katra.jobs.JobStore.save`. The record content stays
current, so a route that does not ask
:func:`~katra.jobs.same_schema` serves it, and only the gate refuses.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from katra.answer_sets import AnswerSet
from katra.brand import DEFAULT_NAME
from katra.claims import UnknownRef, Verdict
from katra.fact_answers import FactAnswer
from katra.jobs import JobRecord
from katra.report import SCHEMA_VERSION
from katra.sources import Source
from tests.factories import (
    WEB_OWNER,
    admit,
    sample_report,
    sample_selection,
    sample_threat,
)
from tests.test_api import auth
from tests.test_corrections import ANSWER, ASKED
from tests.test_job_store import completed, follow_up
from tests.test_linked_framework import ADDED, an_assessment
from tests.test_links import catalog_client
from tests.test_pause import waiting
from tests.test_reuse_answers import submit_carrying
from tests.test_webapp import SAME_ORIGIN
from tests.test_webapp_questions import (  # noqa: F401
    seeded_client,
    served_questions,
    tiers,
)

#: A schema version older than the one this service writes.
OLDER = "2.10"

#: The one fact :func:`a_report_that_asks` asks.
OPEN = UnknownRef(subject="Whether the audit log is append-only")

CORRECTION = {
    "facts": [FactAnswer(key=ASKED.key, value="unknown").model_dump()],
    "revision": 0,
}
DRAFT = {
    "facts": [FactAnswer(key=OPEN.key, value="yes").model_dump()],
    "save": True,
    "revision": 0,
}


def aged(store, job_id: str, version: str) -> None:
    """State ``version`` as the schema version that created ``job_id``'s record."""
    record = asyncio.run(store.get(job_id))
    record.schema_version = version
    asyncio.run(store.save(record))


def a_waiting_job(store) -> tuple[str, str]:
    job = waiting(store, owner=WEB_OWNER)
    return job, job


def a_report(store) -> tuple[str, str]:
    job = completed(store, WEB_OWNER)
    return job, job


def a_report_that_asks(store) -> tuple[str, str]:
    """A completed job whose report waits on :data:`OPEN`."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=True,
        owner_id=WEB_OWNER,
        sources=[Source.description("A web app writes to an audit log.")],
        frameworks=sample_selection(),
    )
    asking = Verdict(status="needs-info", reason="open", related_unknowns=[OPEN])
    record.transition("running")
    record.report = sample_report([sample_threat(verdict=asking)])
    record.transition("completed")
    asyncio.run(admit(store, record))
    return record.id, record.id


def skip_the_first_early_question(client, job: str) -> dict:
    """A waiting job's save that skips the first early question it asks."""
    key = served_questions(client, job)["early_questions"][0]["key"]
    return {"save": True, "skip": [key], "presented": [key], "revision": 0}


def a_final_report(store) -> tuple[str, str]:
    """A follow-up of ``WEB_OWNER``'s whose run read :data:`ANSWER`."""
    job = completed(
        store,
        WEB_OWNER,
        resumption=follow_up(completed(store, WEB_OWNER)).resumption,
        parent_revision=0,
        answers=AnswerSet(facts=(ANSWER,)),
    )
    return job, job


def an_assessment_to_add_to(store) -> tuple[str, str]:
    """A completed assessment that can take the framework ``ADDED``."""
    _, job = an_assessment(store=store, owner=WEB_OWNER)
    return job.id, job.id


#: Each web app route that parses a stored record: the seed, which returns the
#: job to request and the job whose record states the version, the method,
#: the path before the job, the body, and the status the route answers where
#: the record has this service's version. The test builds a callable body
#: from the job before its record states the version.
WEB_PARSING_ROUTES = [
    pytest.param(
        a_waiting_job,
        "GET",
        "/workspace/runs",
        None,
        200,
        id="questions-of-a-waiting-job",
    ),
    pytest.param(a_report, "GET", "/report", None, 200, id="questions-of-a-report"),
    pytest.param(
        a_waiting_job, "POST", "/answer", {"revision": 0}, 200, id="answers-continue"
    ),
    pytest.param(
        a_waiting_job,
        "POST",
        "/answer",
        skip_the_first_early_question,
        200,
        id="answers-save-a-skip",
    ),
    pytest.param(a_report_that_asks, "POST", "/answer", DRAFT, 200, id="drafts"),
    pytest.param(
        a_waiting_job,
        "POST",
        "/amend",
        {"text": "The API also writes to an audit log.", "revision": 0},
        200,
        id="amendments",
    ),
    pytest.param(
        an_assessment_to_add_to,
        "POST",
        "/add-framework",
        {"framework": {"name": ADDED}},
        200,
        id="an-added-framework",
    ),
    pytest.param(a_final_report, "POST", "/correct", CORRECTION, 200, id="corrections"),
]


#: What a web page says for a record that this service cannot read.
UNREADABLE_WORDS = f"{DEFAULT_NAME} could not read this analysis. Submit it again."


def web_call(client, method: str, job: str, route: str, body):
    return client.request(method, f"{route}/{job}", json=body, headers=SAME_ORIGIN)


@pytest.mark.parametrize(("seed", "method", "route", "body", "ok"), WEB_PARSING_ROUTES)
def test_a_web_route_refuses_a_record_of_another_schema_version(
    seed,
    method,
    route,
    body,
    ok,
    tiers,  # noqa: F811
):
    """A web route that parses a record of another schema version answers
    409. A write route says that the brand could not read the analysis, and
    names no schema version."""
    client, store = seeded_client(tiers)
    job, stored = seed(store)
    body = body(client, job) if callable(body) else body
    aged(store, stored, OLDER)

    response = web_call(client, method, job, route, body)

    assert response.status_code == 409, response.text
    if method == "POST":
        assert response.json()["message"] == UNREADABLE_WORDS


@pytest.mark.parametrize(("seed", "method", "route", "body", "ok"), WEB_PARSING_ROUTES)
def test_a_web_route_serves_a_record_of_this_version(
    seed,
    method,
    route,
    body,
    ok,
    tiers,  # noqa: F811
):
    client, store = seeded_client(tiers)
    job, stored = seed(store)
    body = body(client, job) if callable(body) else body
    aged(store, stored, SCHEMA_VERSION)

    response = web_call(client, method, job, route, body)

    assert response.status_code == ok, response.text


@pytest.mark.parametrize(("version", "compared"), [(OLDER, False), (None, True)])
def test_a_follow_up_compares_only_with_a_parent_of_this_version(
    version,
    compared,
    tiers,  # noqa: F811
):
    """The report page of a follow-up compares it with its parent only where
    the store holds the parent under this service's schema version; else
    the page shows no comparison."""
    client, store = seeded_client(tiers)
    parent = completed(store, WEB_OWNER)
    child = completed(
        store,
        WEB_OWNER,
        resumption=follow_up(parent).resumption,
        parent_revision=0,
    )
    aged(store, parent, version or SCHEMA_VERSION)

    response = client.get(f"/report/{child}")

    assert response.status_code == 200, response.text
    block = re.search(r'id="changes"[^>]*>(.*?)</script>', response.text, re.DOTALL)
    assert block is not None
    assert ("findings" in json.loads(block.group(1))) is compared


def test_a_submission_refuses_to_carry_answers_from_a_record_of_another_version(
    tiers,  # noqa: F811
):
    client, store = seeded_client(tiers)
    earlier = waiting(store, owner=WEB_OWNER)
    aged(store, earlier, OLDER)

    response = submit_carrying(client, earlier)

    assert response.status_code == 409, response.text
    assert response.json()["message"] == UNREADABLE_WORDS


def test_the_report_and_the_status_serve_a_record_of_another_schema_version():
    """The report route returns what the store holds for any version (#1532)."""
    client, store = catalog_client()
    job = completed(store)
    aged(store, job, OLDER)

    report = client.get(f"/v1/jobs/{job}/report", headers=auth())
    status = client.get(f"/v1/jobs/{job}", headers=auth())

    assert report.status_code == 200, report.text
    assert report.json()["schema_version"] == SCHEMA_VERSION
    assert status.status_code == 200, status.text


@pytest.mark.member
def test_another_owner_reads_a_record_of_another_version_as_missing(
    tiers,  # noqa: F811
):
    client, store = seeded_client(tiers)
    job = waiting(store, owner="bob")
    aged(store, job, OLDER)

    response = client.get(f"/workspace/runs/{job}")

    assert response.status_code == 404, response.text
