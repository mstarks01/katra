"""The page of one report shows each analysis of its assessment, and names each
answer of another report that this report did not read (#3182, ADR 0054)."""

from __future__ import annotations

import asyncio

import pytest

from katra.answer_sets import SentAnswers
from katra.fact_answers import FactAnswer, fact_label
from katra.job_answers import JobAnswers
from tests.factories import admit
from tests.test_administration import act_as
from tests.test_framework_restrictions import (  # noqa: F401
    MEMBER,
    tiers,
    web,
)
from tests.test_job_store import follow_up
from tests.test_linked_framework import (
    ADDED,
    FIRST,
    an_assessment,
    attribute_answers,
)
from tests.test_linked_framework_routes import (  # noqa: F401
    added,
    assessed,
    in_flight,
    payload,
)
from tests.test_machine_accounts import SAME_ORIGIN
from tests.test_report_page import run_report_page
from tests.test_runtime_certification import gate


def tabs(client, run: str) -> dict[str, dict]:
    """Each analysis that the page of ``run`` names, by its frameworks."""
    return {
        " ".join(analysis["frameworks"]): analysis
        for analysis in payload(client, run, "joined")
    }


def ends_as(store, run: str, status: str) -> None:
    job = asyncio.run(store.get(run))
    job.transition(status)
    asyncio.run(store.save(job))


def draft(store, run: str, *facts: FactAnswer) -> None:
    """Save ``facts`` as the draft of the finished report ``run``."""
    saved = SentAnswers(facts=facts)
    job = asyncio.run(store.get(run))
    assert asyncio.run(store.save_draft(run, MEMBER, saved, job.revision))


class TestTheAnalyses:
    def test_a_report_alone_names_no_other_analysis(self, assessed):  # noqa: F811
        client, _, parent = assessed
        assert payload(client, parent, "joined") == []
        parts = run_report_page(client.get(f"/report/{parent}").text)
        assert "analysis-choice" in parts["hidden"].split()

    def test_each_page_names_both_reports_in_one_order(self, added):  # noqa: F811
        client, _, parent, run = added
        for page, own in ((parent, FIRST), (run, ADDED)):
            found = payload(client, page, "joined")
            assert [(one["frameworks"], one["report"]) for one in found] == [
                ([FIRST], parent),
                ([ADDED], run),
            ]
            assert [one["frameworks"] for one in found if one["own"]] == [[own]]
            assert {one["state"] for one in found} == {"completed"}

    def test_the_page_holds_no_second_report_and_no_view_of_it(self, added):  # noqa: F811
        """The other report loads from its own page, and the view of its
        framework goes, because the analysis says more."""
        client, _, parent, run = added
        assert payload(client, parent, "framework_views") == []
        ((block,),) = [payload(client, parent, "report")["analyses"]]
        assert block["framework"] == FIRST
        assert f"/report/{run}" not in client.get(f"/report/{parent}").text

    @pytest.mark.parametrize("status", ["running", "failed", "stopped"])
    def test_an_analysis_with_no_report_shows_its_state(self, assessed, status):  # noqa: F811
        client, store, parent = assessed
        run = in_flight(store, parent, adds=ADDED)
        if status != "running":
            ends_as(store, run, status)
        other = tabs(client, parent)[ADDED]
        assert other["state"] == status
        assert (other["report"], other["latest"]) == (None, run)
        # A run that ended with no report frees the framework, so the view
        # offers the start again.
        views = payload(client, parent, "framework_views")
        assert len(views) == (0 if status == "running" else 1)

    def test_a_second_start_replaces_the_failed_one(self, assessed):  # noqa: F811
        client, store, parent = assessed
        ends_as(store, in_flight(store, parent, adds=ADDED), "failed")
        run = in_flight(store, parent, adds=ADDED)
        assert len(payload(client, parent, "joined")) == 2
        assert tabs(client, parent)[ADDED]["latest"] == run

    def test_a_follow_up_in_flight_keeps_the_report_before_it(self, added):  # noqa: F811
        client, store, parent, run = added
        later = started_follow_up(store, parent)
        other = tabs(client, run)[FIRST]
        assert (other["report"], other["latest"]) == (parent, later)
        assert other["state"] == "running"

    def test_a_follow_up_with_a_report_replaces_the_report_before_it(
        self,
        added,  # noqa: F811
    ):
        client, store, parent, run = added
        later = follow_up_of(store, parent)
        other = tabs(client, run)[FIRST]
        assert (other["report"], other["latest"]) == (later, later)

    def test_a_deleted_analysis_says_so(self, added):  # noqa: F811
        client, store, parent, run = added
        asyncio.run(store.delete(run, MEMBER))
        other = tabs(client, parent)[ADDED]
        assert (other["state"], other["report"], other["latest"]) == (
            "deleted",
            None,
            None,
        )

    def test_a_follow_up_outlives_its_deleted_linked_job(self, added):  # noqa: F811
        """The analysis still has a report, so no view says that it is deleted."""
        client, store, parent, run = added
        later = follow_up_of(store, run)
        asyncio.run(store.delete(run, MEMBER))
        other = tabs(client, parent)[ADDED]
        assert (other["state"], other["report"]) == ("completed", later)
        assert payload(client, parent, "framework_views") == []

    def test_a_failed_follow_up_of_a_deleted_report_keeps_the_reason(
        self,
        added,  # noqa: F811
    ):
        """No report is left, and no second start is possible. The view says so."""
        client, store, parent, run = added
        ends_as(store, started_follow_up(store, run), "failed")
        asyncio.run(store.delete(run, MEMBER))
        other = tabs(client, parent)[ADDED]
        assert (other["state"], other["report"]) == ("failed", None)
        text = run_report_page(client.get(f"/report/{parent}").text)["framework-views"]
        assert "That analysis was deleted" in text

    def test_no_view_calls_a_withheld_report_deleted(
        self,
        added,  # noqa: F811
        monkeypatch,
    ):
        """The Linked Job holds the place of its framework, so no view offers a
        start, also where its follow-up failed."""
        client, store, parent, run = added
        ends_as(store, started_follow_up(store, run), "failed")
        monkeypatch.setattr(
            JobAnswers,
            "withheld",
            lambda self, record: object() if record.id == run else None,
        )
        other = tabs(client, parent)[ADDED]
        assert (other["state"], other["report"]) == ("failed", None)
        assert payload(client, parent, "framework_views") == []

    def test_a_deleted_first_analysis_says_so(self, added):  # noqa: F811
        client, store, parent, run = added
        asyncio.run(store.delete(parent, MEMBER))
        (gone,) = [one for one in payload(client, run, "joined") if not one["own"]]
        assert (gone["state"], gone["frameworks"]) == ("deleted", [FIRST])
        assert (gone["report"], gone["latest"]) == (None, None)

    def test_a_withheld_report_gives_no_run_to_load(self, added, monkeypatch):  # noqa: F811
        """The page asks the gate that the page of that report asks."""
        client, store, parent, run = added
        monkeypatch.setattr(
            JobAnswers,
            "withheld",
            lambda self, record: object() if record.id == run else None,
        )
        # The newer answer of a withheld report stays withheld too.
        draft(store, run, *attribute_answers())
        other = tabs(client, parent)[ADDED]
        assert (other["state"], other["report"]) == ("withheld", None)
        assert payload(client, parent, "newer") == []
        assert client.get(f"/report/{run}").status_code == 404

    def test_another_member_reads_neither_report(self, added):  # noqa: F811
        client, store, parent, run = added
        act_as(client, store, "mallory")
        for page in (parent, run):
            assert client.get(f"/report/{page}").status_code == 404


def started_follow_up(store, parent: str) -> str:
    """The ID of a running follow-up of ``parent``, which took its draft."""
    before = asyncio.run(store.get(parent))
    record = follow_up(parent)
    record.owner_id = MEMBER
    record.parent_revision = before.revision
    record.frameworks = before.frameworks
    record.answers = before.latest_answers()
    record.transition("running")
    asyncio.run(admit(store, record))
    return record.id


def follow_up_of(store, parent: str) -> str:
    """The ID of a finished follow-up of ``parent``, with its report."""
    run = started_follow_up(store, parent)
    job = asyncio.run(store.get(run))
    job.report = asyncio.run(store.get(parent)).report
    asyncio.run(store.save(job))
    ends_as(store, run, "completed")
    return run


class TestTheNewerAnswers:
    """Each mark comes from the stored answers, and the page names the question
    and the report."""

    def test_no_change_gives_no_mark(self, added):  # noqa: F811
        client, _, parent, run = added
        assert payload(client, parent, "newer") == payload(client, run, "newer") == []

    def test_a_later_answer_marks_the_other_report_and_leaves_its_bytes(
        self,
        added,  # noqa: F811
    ):
        client, store, parent, run = added
        before = client.get(f"/report/{run}/export.json").content
        answer = attribute_answers()[0]
        draft(store, parent, answer)
        (mark,) = payload(client, run, "newer")
        graph = asyncio.run(store.report(run, MEMBER)).graph()
        assert (mark["question"], mark["order"]) == (
            fact_label(answer.key, graph),
            "newer",
        )
        assert (mark["run"], mark["frameworks"]) == (parent, [FIRST])
        assert payload(client, parent, "newer") == []
        text = run_report_page(client.get(f"/report/{run}").text)["newer-answers"]
        assert "OWASP ASVS report holds a newer answer" in text
        assert mark["question"] in text
        assert client.get(f"/report/{run}/export.json").content == before

    def test_two_later_answers_mark_each_report(self, added):  # noqa: F811
        client, store, parent, run = added
        key = attribute_answers()[0].key
        for page, value in ((parent, "one"), (run, "two")):
            draft(store, page, FactAnswer(key=key, value=value))
        for page in (parent, run):
            (mark,) = payload(client, page, "newer")
            assert mark["order"] == "unknown"
            text = run_report_page(client.get(f"/report/{page}").text)["newer-answers"]
            assert "does not know which answer is later" in text

    def test_the_follow_up_marks_the_report_before_it(self, assessed):  # noqa: F811
        client, store, parent = assessed
        draft(store, parent, attribute_answers()[0])
        run = follow_up_of(store, parent)
        (mark,) = payload(client, parent, "newer")
        assert (mark["run"], mark["own"]) == (run, True)
        text = run_report_page(client.get(f"/report/{parent}").text)["newer-answers"]
        assert "follow-up of this report holds a newer answer" in text

    @pytest.mark.parametrize(
        "broken_part",
        ["webapp.report_page.newer_answers", "katra.jobs.JobRecord.latest_answers"],
    )
    def test_a_fault_in_the_comparison_leaves_the_report_open(
        self,
        added,  # noqa: F811
        monkeypatch,
        view_faults,
        broken_part,
    ):
        client, _, parent, run = added

        def broken(*_):
            raise RuntimeError("the submitted words")

        monkeypatch.setattr(broken_part, broken)
        parts = run_report_page(client.get(f"/report/{parent}").text)
        assert "could not compare the answers" in parts["newer-answers"]
        assert parts["analyses"]
        assert f"the comparison with {run} failed: RuntimeError" in view_faults.text
        assert "submitted words" not in view_faults.text


def test_a_view_that_cannot_be_certified_gives_the_reason_and_no_button(
    web,  # noqa: F811
    monkeypatch,
):
    """Where the service shows only certified reports, the start of a framework
    that needs a new reading is refused. The page and the start give one reason."""
    client, store = web
    act_as(client, store, MEMBER)
    _, job = an_assessment(ADDED, store=store, owner=MEMBER)
    certified = gate(require_certified=True)
    monkeypatch.setattr(JobAnswers, "withheld", lambda self, record: None)
    monkeypatch.setattr(JobAnswers, "certified_only", certified.require_certified)
    (view,) = payload(client, job.id, "framework_views")
    parts = run_report_page(client.get(f"/report/{job.id}").text)
    assert view["refusal"] in parts["framework-views"]
    assert "uses model calls" not in parts["framework-views"]
    refused = client.post(
        f"/add-framework/{job.id}",
        json={"framework": {"name": FIRST, "options": {"level": 1}}},
        headers=SAME_ORIGIN,
    )
    assert refused.json()["message"] == view["refusal"]
    assert "only certified reports" in view["refusal"]


def test_a_view_fault_whose_cause_nothing_raised_leaves_the_report_open(
    assessed,  # noqa: F811
    monkeypatch,
    view_faults,
):
    """A cause that nothing raised has no traceback. The log line then names the
    type of the cause and the place of the fault."""
    client, _, parent = assessed

    def broken(*_, **__):
        raise RuntimeError("the submitted words") from ValueError("more words")

    monkeypatch.setattr("webapp.report_page.framework_views", broken)
    views = payload(client, parent, "framework_views")
    assert views
    assert all(view["failed"] for view in views)
    assert f"the view of {ADDED} failed: ValueError at test_joined_reports.py" in (
        view_faults.text
    )
    assert "words" not in view_faults.text
