"""The analyses of one assessment, as the page of each of its reports shows them.

An assessment holds the first analysis and each **Linked Job**, each with its
follow-up (ADR 0054). Each report stays its own record. The page of one report
names every analysis, and it loads the report of another one from the page that
the app serves for that report. So the same ownership check, certification gate
and schema check guard each report, wherever it shows.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial

from katra.job_answers import Answerable, JobAnswers
from katra.job_state import AnalysisState
from katra.jobs import (
    Additions,
    EnvelopeRead,
    JobRecord,
    readable,
)
from katra.newer_answers import ReportAnswers
from webapp.workspace import Workspace, selection_of, served


@dataclass(frozen=True)
class JoinedAnalysis:
    """One analysis of an assessment."""

    #: The frameworks of the analysis. Empty for a deleted first analysis.
    frameworks: tuple[str, ...]
    #: Whether the report of the page is of this analysis.
    own: bool
    #: The run of the latest report that the app serves, or ``None``.
    report: str | None
    #: The latest run, or ``None`` where the owner deleted each one.
    latest: str | None
    state: AnalysisState
    #: Reads the answers of ``report``. The comparison calls it, so that a fault
    #: in the answers of one report fails the comparison with it alone.
    answers: Callable[[], ReportAnswers] | None

    def to_json(self) -> dict[str, object]:
        """The analysis as the page reads it."""
        return {
            "frameworks": self.frameworks,
            "own": self.own,
            "report": self.report,
            "latest": self.latest,
            "state": self.state,
        }


@dataclass(frozen=True)
class JoinedReports:
    """What the page of one report shows of its assessment."""

    additions: Additions
    #: Each analysis, the first one first and then each added one by its start.
    analyses: tuple[JoinedAnalysis, ...]
    #: Reads the answers of the report of the page. ``None`` where ``analyses``
    #: is empty.
    answers: Callable[[], ReportAnswers] | None

    def shows_view(self, name: str) -> bool:
        """Whether the page shows the Framework View of ``name``. It does where the
        owner can start the analysis. It also does where the owner deleted the
        Linked Job and no job of that analysis can give a report: the view then
        says that no second start is possible."""
        if name not in self.additions.jobs:
            return True
        return self.additions.jobs[name] is None and all(
            analysis.report is None
            and analysis.state in ("failed", "stopped", "deleted")
            for analysis in self.analyses
            if name in analysis.frameworks
        )


async def joined_reports(
    workspace: Workspace, answers: JobAnswers, shown: Answerable
) -> JoinedReports:
    """Every analysis of the assessment of the report of ``shown``. It reads the
    envelope of each job of the assessment and no report."""
    store, owner_id = workspace.store, shown.record.owner_id
    additions = await store.additions(shown.record.id, owner_id)
    analyses = []
    mine = None
    for name, run_ids in additions.analyses.items():
        jobs = [
            job
            for run_id in run_ids
            if (job := await store.owned(run_id, owner_id)) is not None
        ]
        if not jobs and name is not None and name not in additions.jobs:
            # A deleted Linked Job with no report left nothing to name.
            continue
        reports = [
            job for job in jobs if isinstance(job, JobRecord) and served(answers, job)
        ]
        own = shown.record.id in run_ids
        if own:
            followed = shown.resumed_by is not None
            mine = partial(_answers_of, shown.record, jobs, name, followed)
        report = reports[-1] if reports else None
        state = await _state(workspace, answers, jobs)
        analyses.append(
            JoinedAnalysis(
                frameworks=_frameworks(name, jobs),
                own=own,
                report=None if report is None else report.id,
                latest=None if state == "deleted" else jobs[-1].id,
                state=state,
                answers=None
                if report is None
                else partial(_answers_of, report, jobs, name, followed=False),
            )
        )
    if mine is None:
        # A delete removed the job after the page read it, so the assessment
        # holds no analysis of this report to show the others beside.
        return JoinedReports(additions, (), None)
    return JoinedReports(additions, tuple(analyses), mine)


def _answers_of(
    report: JobRecord, jobs: Sequence[EnvelopeRead], name: str | None, followed: bool
) -> ReportAnswers:
    """The answers of ``report``, a job of the analysis ``jobs`` that adds the
    framework ``name``."""
    start = next(
        (
            job
            for job in jobs
            if name is not None and job.adds == name and readable(job)
        ),
        None,
    )
    return ReportAnswers(
        adds=name,
        read=report.written_answers(),
        held=report.latest_answers(),
        followed=followed,
        start=None if start is None else start.written_answers(),
    )


def _frameworks(name: str | None, jobs: Sequence[EnvelopeRead]) -> tuple[str, ...]:
    if name is not None:
        return (name,)
    selections: Mapping[str, None] = dict.fromkeys(
        selection.name for job in jobs for selection in selection_of(job)
    )
    return tuple(selections)


async def _state(
    workspace: Workspace, answers: JobAnswers, jobs: Sequence[EnvelopeRead]
) -> AnalysisState:
    """The state of the analysis of ``jobs``, which its latest job gives. A
    pause that a deleted job answered waits for nothing, so its analysis is
    deleted."""
    if not jobs:
        return "deleted"
    latest = jobs[-1]
    if not readable(latest):
        return "unreadable"
    status = (await workspace.state(latest)).page_status
    if status == "completed" and not served(answers, latest):
        return "withheld"
    if (
        status == "awaiting-answers"
        and await workspace.store.resumed_by(latest.id, latest.owner_id) is not None
    ):
        return "deleted"
    return status
