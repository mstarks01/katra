"""A job resumed from a finished one, with answers, starting at ``prepare`` (#1252).

The resumed job runs on its parent's own model and catalog, so an answer
applies to the catalog that asked the question and no extraction or assertion
pass runs again. The first class drives the real graph offline, because a
green unit test says the pieces work and never that the path does.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import MappingProxyType

import pytest
from fastapi.testclient import TestClient

from katra import graph
from katra.answer_sets import AnswerSet
from katra.assertions import (
    ABSENT,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Subject,
    answers_of,
)
from katra.jobs import (
    Checkpoint,
    JobRecord,
    PipelineCompleted,
    Resumption,
)
from katra.links import LinkAnswer, with_link_answers
from katra.scopes import SCOPE_RULE_VERSION
from katra.sources import Source
from tests import test_webapp
from tests.factories import (
    DESCRIPTION_TEXT,
    WEB_OWNER,
    adk_runner,
    memory_store,
    sample_report,
    sample_selection,
    scripted_pipeline,
    valid_model,
)
from tests.test_api import admit, seed
from tests.test_webapp import LOOPBACK, SAME_ORIGIN, startup_for
from webapp.main import create_app
from webapp.workspace import Workspace

#: The shipped tier config, as the webapp tests build it.
tiers = test_webapp.tiers

PRINCIPAL = "principal:customer-accounts"
LINK = LinkAnswer(principal="customer accounts", element="entity:customer")


def parent_catalog() -> AssertionCatalog:
    return AssertionCatalog(
        subjects=[Subject(id=PRINCIPAL, type="principal", label="customer accounts")],
        entries=[
            Assertion(
                subject=PRINCIPAL,
                predicate="mfa-requirement",
                value=ABSENT,
                basis="inferred",
                origin="assertion-pass",
                explanation="the description names one factor",
            )
        ],
    )


def recorded_entries(client) -> list[str]:
    """Which graph entry each job this client starts is run on, in order."""
    entries: list[str] = []
    runner = client.app.state.runner_for

    def recording(selection, entry=graph.ENTRY_EXTRACT):
        entries.append(entry)
        return runner(selection, entry)

    client.app.state.runner_for = recording
    return entries


def web_recorded_entries(client) -> list[str]:
    """The graph entry that runs each job the web app ``client`` starts."""
    entries: list[str] = []
    current = client.app.state.cell.current
    runner_for = current.answers.runner_for

    def recording(selection, entry=graph.ENTRY_EXTRACT):
        entries.append(entry)
        return runner_for(selection, entry)

    client.app.state.cell.current = replace(
        current, answers=replace(current.answers, runner_for=recording)
    )
    return entries


def recording_client(tiers, catalog=True):
    """The web app over a store the test seeds, that store, and the graph
    entry that runs each job the app starts, in order."""
    store = memory_store()
    app = create_app(startup_for(tiers, catalog=catalog), Workspace(store=store))
    client = TestClient(app, base_url=LOOPBACK)
    return client, store, web_recorded_entries(client)


class TestTheResumedRun:
    """The real graph, from ``prepare``, with scripted models."""

    def resumed_job(self) -> JobRecord:
        links = [LINK]
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            ask_questions=True,
            owner_id="idp|user-1",
            sources=with_link_answers(
                [Source.description(DESCRIPTION_TEXT)], links, ()
            ),
            frameworks=sample_selection(),
            answers=AnswerSet(links=tuple(links)),
            resumption=Resumption(
                follow_up=False,
                parent_id="job-parent",
                checkpoint=Checkpoint(
                    system_model=valid_model(),
                    assertions=AssertionRecord(
                        scope_rule_version=SCOPE_RULE_VERSION,
                        proposed=1,
                        catalog=parent_catalog(),
                    ),
                ),
            ),
        )
        record.transition("running")
        return record

    def run(self):
        pipeline, _ = scripted_pipeline({}, entry=graph.ENTRY_RESUME)
        visited: list[str] = []

        async def on_node(node: str) -> None:
            visited.append(node)

        async def scenario():
            return await adk_runner(pipeline).run(self.resumed_job(), on_node)

        return asyncio.run(scenario()), visited

    def test_it_runs_no_extraction_and_no_assertion_pass(self):
        outcome, visited = self.run()

        assert isinstance(outcome, PipelineCompleted)
        assert graph.PREPARE_NODE in visited
        assert not {graph.EXTRACT_NODE, graph.ASSERT_NODE, graph.VALIDATE_NODE} & set(
            visited
        )

    def test_the_report_carries_the_parent_s_model_and_the_link(self):
        outcome, _ = self.run()
        report = outcome.report

        assert report.system_model == valid_model()
        assert report.assertions is not None
        assert report.assertions.issues == []
        (row,) = answers_of(report.assertions.catalog)(
            PRINCIPAL, "represented-by"
        ).settled
        assert (row.value, row.basis) == ("entity:customer", "stated")


def test_the_builder_refuses_an_assertion_pass_on_a_resumed_graph():
    with pytest.raises(ValueError, match="runs no\\s+assertion pass"):
        scripted_pipeline({}, entry=graph.ENTRY_RESUME, assertions=True)


class TestTheAnswerRoute:
    """The web app's ``/answer/{run}`` on a finished report."""

    def completed(self, store, subject=WEB_OWNER, assertions=True, links=()):
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            ask_questions=True,
            owner_id=subject,
            sources=with_link_answers(
                [Source.description(DESCRIPTION_TEXT)], list(links), ()
            ),
            frameworks=sample_selection(),
            answers=AnswerSet(links=tuple(links)),
        )
        record.transition("running")
        held = AssertionRecord(
            scope_rule_version=SCOPE_RULE_VERSION,
            proposed=1,
            catalog=parent_catalog(),
            projections=[],
        )
        record.report = sample_report().model_copy(
            update={"assertions": held if assertions else None}
        )
        record.transition("completed")
        asyncio.run(admit(store, record))
        return record.id

    def post(self, client, job, *links):
        return client.post(
            f"/answer/{job}",
            json={"links": [dict(link) for link in links]},
            headers=SAME_ORIGIN,
        )

    def child(self, store, response):
        assert response.status_code == 200, response.text
        return asyncio.run(store.get(response.json()["run"]))

    def test_answers_resume_the_job_from_its_own_model_and_catalog(self, tiers):
        client, store, _ = recording_client(tiers)
        parent = self.completed(store)
        child = self.child(store, self.post(client, parent, LINK.model_dump()))

        assert child.resumption.parent_id == parent
        assert child.resumption.checkpoint.assertions.catalog == parent_catalog()
        assert child.answers.links == (LINK,)
        assert [source.kind for source in child.sources] == ["description", "answers"]

    def test_the_resumed_job_is_run_from_prepare(self, tiers):
        client, store, entries = recording_client(tiers)
        self.post(client, self.completed(store), LINK.model_dump())
        assert entries == [graph.ENTRY_RESUME]

    def test_a_new_answer_replaces_the_parent_s_about_one_principal(self, tiers):
        client, store, _ = recording_client(tiers)
        earlier = LinkAnswer(principal="Customer accounts", element="none")
        other = LinkAnswer(principal="ml engineers", element="none")
        parent = self.completed(store, links=[earlier, other])
        child = self.child(store, self.post(client, parent, LINK.model_dump()))

        assert child.answers.links == (LINK, other)
        (answers,) = [s for s in child.sources if s.kind == "answers"]
        assert "entity:customer" in answers.text
        assert "none of the elements" in answers.text

    def test_a_deployment_with_no_catalog_refuses(self, tiers):
        client, store, _ = recording_client(tiers, catalog=False)
        parent = self.completed(store)
        assert self.post(client, parent, LINK.model_dump()).status_code == 400

    def test_a_report_with_no_catalog_refuses(self, tiers):
        client, store, _ = recording_client(tiers)
        parent = self.completed(store, assertions=False)
        assert self.post(client, parent, LINK.model_dump()).status_code == 409

    def test_a_running_job_cannot_be_answered(self, tiers):
        client, store, _ = recording_client(tiers)
        record = seed(store, WEB_OWNER, "running")
        assert self.post(client, record.id, LINK.model_dump()).status_code == 409

    @pytest.mark.member
    def test_another_caller_s_job_is_not_found(self, tiers):
        """A member reaches only the member's own work."""
        client, store, _ = recording_client(tiers)
        parent = self.completed(store, subject="bob")
        assert self.post(client, parent, LINK.model_dump()).status_code == 404

    def test_no_answers_against_a_finished_report_is_refused(self, tiers):
        """Empty means "continue without answers", which only a waiting job can."""
        client, store, _ = recording_client(tiers)
        parent = self.completed(store)
        response = self.post(client, parent)
        assert response.status_code == 400
        assert "continue without" in response.json()["message"]


def test_a_resumption_is_absent_on_an_ordinary_job():
    """The field is optional, so a record with no such field loads."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=True,
        owner_id="a",
        sources=[Source.description("an app")],
        frameworks=sample_selection(),
    )
    assert record.resumption is None
    assert (
        JobRecord.model_validate(MappingProxyType(record.model_dump())).resumption
        is None
    )
