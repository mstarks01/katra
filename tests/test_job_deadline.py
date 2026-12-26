"""The deadline of a job from the waves of its calls (#2804, ADR 0174)."""

from __future__ import annotations

import asyncio

from katra import job_deadline
from katra.critic_round import MAX_CRITIC_BATCHES
from katra.diagram_model import MAX_DIAGRAM_BATCHES
from katra.frameworks import PACKAGES, lane_calls, target_batches, widest_fan_out
from katra.graph_api import RecordGraph
from katra.job_deadline import (
    DeadlinePolicy,
    JobDeadline,
    bound,
    plan_waves,
    reschedule,
    waves,
)
from katra.sections import MAX_EXTRACT_SECTIONS, MAX_SECTION_REASKS
from tests.factories import valid_model

POLICY = DeadlinePolicy(900.0, 120.0)

#: The plan of the widest job: every diagram batch, every section, and the
#: diagrams beside the text.
WIDEST = {
    "drawn": ["Map"],
    "drawn_input": "flowchart",
    "diagram_batches": MAX_DIAGRAM_BATCHES,
    "texts": [
        {"label": "Notes", "kind": "description", "start": 0, "end": 1, "input": ""}
    ]
    * MAX_EXTRACT_SECTIONS,
}


def _stage_waves(calls: int) -> int:
    """The waves of one stage of ``calls`` parallel calls, written out."""
    return -(-calls // widest_fan_out())


def test_the_deadline_of_the_widest_job_covers_each_of_its_waves():
    """Each stage runs in ceil(calls / places) waves. The base deadline
    covers one wave of each stage, and the allowance each wave beyond it."""
    frameworks = list(PACKAGES)
    stages = [
        _stage_waves(MAX_DIAGRAM_BATCHES + MAX_EXTRACT_SECTIONS),
        _stage_waves(MAX_SECTION_REASKS),
        _stage_waves(1),
    ]
    extract = sum(stages)
    asserted = _stage_waves(MAX_EXTRACT_SECTIONS + 1)
    lanes = _stage_waves(sum(len(p.lanes) * lane_calls(p) for p in PACKAGES.values()))
    review = _stage_waves(len(frameworks) * MAX_CRITIC_BATCHES)
    beyond = (extract - 1) + (asserted - 1) + (lanes - 1) + 2 * (review - 1)

    deadline = JobDeadline.admitted(POLICY, plan_waves(WIDEST), frameworks)

    assert (extract, asserted) == (6, 3)
    assert deadline.seconds == 900.0 + 120.0 * beyond
    assert deadline.seconds > 900.0


def test_a_job_of_one_call_runs_under_the_base_deadline():
    deadline = JobDeadline.admitted(POLICY, plan_waves(None), ["stride"])
    held = deadline.with_lanes(widest_fan_out())

    assert plan_waves(None) == 0
    assert held.seconds == 900.0 + 120.0 * 2 * (waves(MAX_CRITIC_BATCHES) - 1)


def test_the_lane_waves_of_a_model_set_the_deadline_again():
    """After the gate, the lane batches of the job's own model replace the
    widest lane batches of its selection."""
    model = valid_model()
    calls = sum(
        max(
            1,
            len(
                target_batches(
                    PACKAGES["stride"], RecordGraph.of_projected(model, None), lane
                )
            ),
        )
        for lane in PACKAGES["stride"].lanes
    )
    admitted = JobDeadline.admitted(POLICY, 0, ["stride"])
    changed: list[JobDeadline] = []

    async def scenario() -> float:
        async with asyncio.timeout(admitted.seconds) as scope:
            start = asyncio.get_running_loop().time()
            with bound(admitted, scope, start, changed.append):
                await asyncio.to_thread(
                    reschedule, ["stride"], RecordGraph.of_projected(model, None)
                )
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            when = scope.when()
            assert when is not None
            return when - start

    left = asyncio.run(scenario())

    (new,) = changed
    assert new == admitted.with_lanes(calls)
    assert abs(left - new.seconds) < 1


def test_a_run_with_no_bound_deadline_changes_nothing():
    reschedule(["stride"], RecordGraph.of_projected(valid_model(), None))


def test_a_change_after_a_stop_never_moves_the_deadline_later():
    """The order of the review: a 5 s deadline, a queued change that would
    add four waves, then a stop. The stop stands."""
    admitted = JobDeadline(seconds=5.0, wave_seconds=120.0, lane_waves=0)
    changed: list[JobDeadline] = []

    async def scenario() -> bool:
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(admitted.seconds) as scope:
                with bound(admitted, scope, loop.time(), changed.append):
                    run = job_deadline._RUN.get()
                    assert run is not None
                    run.reschedule(100)
                    scope.reschedule(loop.time())
                    await asyncio.sleep(1)
        except TimeoutError:
            return True
        return False

    assert asyncio.run(scenario())
    assert all(new.seconds <= admitted.seconds for new in changed)


def test_a_change_after_the_run_or_its_loop_ended_does_nothing():
    admitted = JobDeadline(seconds=5.0, wave_seconds=120.0, lane_waves=0)
    held: list = []

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(admitted.seconds) as scope:
            with bound(admitted, scope, loop.time(), lambda new: None):
                held.append(job_deadline._RUN.get())
                await asyncio.sleep(0)
        held[0].reschedule(100)
        await asyncio.sleep(0)

    asyncio.run(scenario())
    held[0].rescheduled = False
    held[0].reschedule(100)
