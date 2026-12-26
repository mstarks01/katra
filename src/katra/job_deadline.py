"""The deadline of one job, from the waves of its calls (ADR 0174).

A job holds :func:`~katra.frameworks.widest_fan_out` places, and each batch
call takes one. So a stage of ``n`` calls runs in ``ceil(n / places)``
waves. The one-call path runs one wave for each stage, and the base
deadline (``job_deadline_ms``) bounds it. A job gets ``wave_allowance_ms``
more for each wave beyond that path.

The admission sets the deadline from the plan of the job and the widest
lane batches of its selection (:meth:`JobDeadline.admitted`). After the
gate, ``prepare`` knows the elements, so the deadline of the run is set
again, once, from the lane batches of the job's own model
(:func:`reschedule`).
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from katra.critic_round import MAX_CRITIC_BATCHES
from katra.frameworks import (
    PACKAGES,
    FrameworkName,
    lane_calls,
    target_batches,
    widest_fan_out,
)
from katra.graph_api import SystemGraph
from katra.sections import PlanState, extract_phases, reserved_assert_calls

__all__ = [
    "DeadlinePolicy",
    "JobDeadline",
    "bound",
    "plan_waves",
    "reschedule",
    "waves",
]

logger = logging.getLogger(__name__)


class DeadlinePolicy(NamedTuple):
    """The two durations of a deployment that a job deadline reads: the
    base deadline of the one-call path, and the allowance for each wave
    beyond it, in seconds."""

    base_seconds: float
    wave_seconds: float


def waves(calls: int) -> int:
    """The waves that ``calls`` parallel calls of one stage take in the
    places of one job."""
    return math.ceil(calls / widest_fan_out())


def _beyond_one(stage_waves: int) -> int:
    """The waves of a stage beyond the one wave of the one-call path."""
    return max(0, stage_waves - 1)


def plan_waves(plan: PlanState | None) -> int:
    """The waves of ``extract`` and ``assert`` for the job of ``plan``,
    beyond the waves of the one-call path: each phase of ``extract``
    (:func:`~katra.sections.extract_phases`), and the calls of ``assert``
    (:func:`~katra.sections.reserved_assert_calls`)."""
    if plan is None:
        return 0
    phases = extract_phases(plan["diagram_batches"], len(plan["texts"]))
    extracted = sum(waves(calls) for calls in phases)
    return _beyond_one(extracted) + _beyond_one(waves(reserved_assert_calls(plan)))


def _widest_lane_calls(frameworks: Sequence[FrameworkName]) -> int:
    """The most lane calls of ``frameworks``: each lane at its most target
    batches (:func:`~katra.frameworks.lane_calls`)."""
    return sum(
        len(PACKAGES[name].lanes) * lane_calls(PACKAGES[name]) for name in frameworks
    )


def _model_lane_calls(frameworks: Sequence[FrameworkName], graph: SystemGraph) -> int:
    """The lane calls of ``frameworks`` on the typed graph ``graph``: each
    lane at its own target batches, or one call
    (:func:`~katra.frameworks.target_batches`)."""
    return sum(
        max(1, len(target_batches(PACKAGES[name], graph, lane)))
        for name in frameworks
        for lane in PACKAGES[name].lanes
    )


def _review_waves(frameworks: Sequence[FrameworkName]) -> int:
    """The waves of the critic and of its re-ask beyond one each, at their
    most batches (:data:`~katra.critic_round.MAX_CRITIC_BATCHES`)."""
    return 2 * _beyond_one(waves(len(frameworks) * MAX_CRITIC_BATCHES))


class JobDeadline(BaseModel):
    """The deadline of one job: its ``seconds``, the ``wave_seconds`` that
    each wave beyond the one-call path adds, and the ``lane_waves`` of the
    lanes among those waves. The job record keeps it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seconds: float = Field(gt=0)
    wave_seconds: float = Field(ge=0)
    lane_waves: int = Field(ge=0)

    @classmethod
    def admitted(
        cls,
        policy: DeadlinePolicy,
        planned: int,
        frameworks: Sequence[FrameworkName],
    ) -> JobDeadline:
        """The deadline of a job at the admission: the ``planned`` waves of
        its plan (:func:`plan_waves`), the waves of its lanes at their most
        target batches, and of its review."""
        lanes = _beyond_one(waves(_widest_lane_calls(frameworks)))
        extra = planned + lanes + _review_waves(frameworks)
        return cls(
            seconds=policy.base_seconds + policy.wave_seconds * extra,
            wave_seconds=policy.wave_seconds,
            lane_waves=lanes,
        )

    def with_lanes(self, calls: int) -> JobDeadline:
        """This deadline with the lane waves of ``calls`` lane calls."""
        lanes = _beyond_one(waves(calls))
        return self.model_copy(
            update={
                "seconds": self.seconds + self.wave_seconds * (lanes - self.lane_waves),
                "lane_waves": lanes,
            }
        )


class _Run:
    """The deadline scope of one run, which :func:`reschedule` sets once."""

    def __init__(
        self,
        deadline: JobDeadline,
        scope: asyncio.Timeout,
        start: float,
        on_change: Callable[[JobDeadline], None],
    ) -> None:
        self.deadline = deadline
        self.scope = scope
        self.start = start
        self.on_change = on_change
        self.loop = asyncio.get_running_loop()
        self.rescheduled = False
        self.exited = False

    def reschedule(self, calls: int) -> None:
        """Set the deadline once from ``calls`` lane calls. A node body runs
        on a worker thread, so the scope changes on the loop. A loop that has
        closed gets nothing."""
        if self.rescheduled or self.loop.is_closed():
            return
        self.rescheduled = True
        try:
            self.loop.call_soon_threadsafe(self._apply, self.deadline.with_lanes(calls))
        except RuntimeError:
            return

    def _apply(self, deadline: JobDeadline) -> None:
        """Move the scope to ``deadline``, never later than it is now.

        A stop ends the scope at once (:class:`~katra.jobs.StopSignal`), and
        a change that came after it must not undo the stop, so the scope
        keeps the earlier of the two times. A scope that expired or exited
        changes no more.
        """
        if self.exited or self.scope.expired():
            return
        when = self.start + deadline.seconds
        held = self.scope.when()
        if held is not None and held < when:
            when = held
            deadline = deadline.model_copy(update={"seconds": when - self.start})
        self.deadline = deadline
        self.scope.reschedule(when)
        self.on_change(deadline)


_RUN: ContextVar[_Run | None] = ContextVar("job_deadline", default=None)


@contextmanager
def bound(
    deadline: JobDeadline,
    scope: asyncio.Timeout,
    start: float,
    on_change: Callable[[JobDeadline], None],
) -> Iterator[None]:
    """Make ``scope``, which started at the loop time ``start``, the scope
    that :func:`reschedule` sets for the run inside, and call ``on_change``
    with the new deadline."""
    run = _RUN.set(_Run(deadline, scope, start, on_change))
    try:
        yield
    finally:
        held = _RUN.get()
        if held is not None:
            held.exited = True
        _RUN.reset(run)


def reschedule(frameworks: Sequence[FrameworkName], graph: SystemGraph) -> None:
    """Set the deadline of the run once from the lane batches of the typed
    graph ``graph``. A run with no bound deadline, such as an eval, changes
    nothing."""
    run = _RUN.get()
    if run is not None:
        run.reschedule(_model_lane_calls(frameworks, graph))
