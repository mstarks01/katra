"""A Resumed Job whose selection the Deployment no longer carries (ADR 0093, #1774).

A live swap can remove a framework that a paused job selected. The resume is
then refused with the 422 of a submission that names it, and the writes that start
no job stay allowed.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from katra.deployment import Deployment, FrameworkNotCarried
from katra.errors import ConfigError
from katra.fact_answers import FactAnswer
from katra.framework_config import CARRIED_VAR
from katra.jobs import JobRecord
from tests import test_webapp
from tests.factories import WEB_OWNER, sample_selection
from tests.memory_job_store import InMemoryJobStore
from tests.test_answer_admission import _known_answer
from tests.test_corrections import ASKED, correct, finished
from tests.test_deployment import VERTEX_TIERS
from tests.test_job_answers import OWNER, Starts, operations, valid_model_sources
from tests.test_questions import TestTheRoutes
from tests.test_webapp_questions import (
    SAME_ORIGIN,
    PausingRunner,
    client_for,
    seeded_client,
    served_questions,
    shown_list,
    start,
)

tiers = test_webapp.tiers

#: A Deployment after a save that removed ``stride``.
NARROWED = Deployment.from_env(env=VERTEX_TIERS | {CARRIED_VAR: "asvs"})


def removed(selection, entry):
    """A runner lookup on ``NARROWED``: its selection check is the real one."""
    NARROWED.selection(selection)
    raise AssertionError("the selection names stride, which NARROWED refuses")


def test_a_framework_not_carried_is_its_own_refusal():
    with pytest.raises(FrameworkNotCarried, match="does not carry stride"):
        NARROWED.selection(("stride",))


@pytest.mark.parametrize("names", [(), ("asvs", "asvs")], ids=["empty", "repeated"])
def test_every_other_selection_refusal_stays_a_plain_config_error(names):
    with pytest.raises(ConfigError) as refused:
        NARROWED.selection(names)
    assert not isinstance(refused.value, FrameworkNotCarried)


def test_the_admission_passes_it_through_and_holds_no_slot():
    store = InMemoryJobStore()
    record = JobRecord.create(
        assertion_pass=True,
        owner_id=OWNER,
        sources=list(valid_model_sources()),
        frameworks=sample_selection(),
    )
    starts = Starts()
    with pytest.raises(FrameworkNotCarried):
        asyncio.run(
            operations(store, runner_for=removed).admit(
                record, start=starts, caller_role="member"
            )
        )
    assert asyncio.run(store.get(record.id)) is None
    assert starts.started == []


def narrowed(client) -> None:
    """Swap the app's runner lookup for one on ``NARROWED``."""
    cell = client.app.state.cell
    cell.current = replace(
        cell.current, answers=replace(cell.current.answers, runner_for=removed)
    )


class TestTheFirstRunApp:
    def paused_then_narrowed(self, tiers):
        client = client_for(tiers, PausingRunner(catalog=False), catalog=False)
        paused = start(client, questions=True)
        shown = shown_list(client, paused)
        narrowed(client)
        return client, paused, shown

    def test_a_resume_is_a_422_that_names_the_framework(self, tiers):
        client, paused, _ = self.paused_then_narrowed(tiers)

        refused = client.post(
            f"/answer/{paused}",
            json={"links": [], "facts": [], "revision": 0},
            headers=SAME_ORIGIN,
        )

        assert refused.status_code == 422, refused.text
        assert "does not carry stride" in refused.json()["message"]

    def test_a_save_on_the_paused_job_still_passes(self, tiers):
        client, paused, shown = self.paused_then_narrowed(tiers)
        key = shown["early_questions"][0]["key"]

        saved = client.post(
            f"/answer/{paused}",
            json={
                "links": [],
                "facts": [{"key": key, "value": "unknown"}],
                "save": True,
                "revision": 0,
            },
            headers=SAME_ORIGIN,
        )

        assert saved.status_code == 200, saved.text

    def test_an_amendment_is_a_422_that_names_the_framework(self, tiers):
        client, paused, _ = self.paused_then_narrowed(tiers)

        refused = client.post(
            f"/amend/{paused}",
            json={"text": "a CDN", "revision": 0},
            headers=SAME_ORIGIN,
        )

        assert refused.status_code == 422, refused.text
        assert "does not carry stride" in refused.json()["message"]

    def test_a_draft_on_a_report_still_passes(self, tiers):
        client, store = seeded_client(tiers, catalog=False)
        done = TestTheRoutes().completed(store, WEB_OWNER)
        body = served_questions(client, done)
        narrowed(client)

        saved = client.post(
            f"/answer/{done}",
            json={
                "facts": [_known_answer(body["fact_questions"][0])],
                "save": True,
                "revision": 0,
            },
            headers=SAME_ORIGIN,
        )

        assert saved.status_code == 200, saved.text

    def test_a_correction_still_passes(self, tiers):
        client, store = seeded_client(tiers, catalog=False)
        job = finished(store, owner=WEB_OWNER)
        narrowed(client)

        corrected = correct(client, job, FactAnswer(key=ASKED.key, value="unknown"))

        assert corrected.status_code == 200, corrected.text
