"""The admission measures a job's rendered sources against each model before
any model runs (#2503, ADR 0156)."""

from __future__ import annotations

import asyncio
from types import MappingProxyType

import pytest

from katra.budgets import estimate, llm_calls_for
from katra.diagrams import read_diagram
from katra.engine import EngineInputError
from katra.execution import seed_state
from katra.graph import STATE_INPUT_TEXT
from katra.jobs import JobRecord, NodeCallback, PipelineOutcome
from katra.prompt_bounds import InputTooLarge, NodePrompt, PromptBounds
from katra.report import FrameworkSelection
from katra.sources import Source, SourceLimits, structure_text
from tests.factories import (
    StubPipelineRunner,
    sample_selection,
    scripted_pipeline,
    stand_in_engine,
)
from tests.test_api import auth, make_client, one_framework
from tests.test_diagram_size import CROSS, LABEL

#: The source limit the shipped ``resilience.toml`` sets.
MAX_SOURCE_BYTES = 102_400


def bounds(limit: int | None, instruction_bytes: int = 60_000) -> PromptBounds:
    """One lane on a model that reads ``limit`` tokens, with about the largest
    shipped instruction."""
    return PromptBounds(
        nodes=MappingProxyType(
            {
                "analyze_stride_spoofing": NodePrompt(
                    binding="strong",
                    instruction_bytes=instruction_bytes,
                    input_limit=limit,
                )
            }
        )
    )


class TestTheMultiple:
    def test_it_is_the_room_beside_the_largest_input(self):
        multiple = bounds(1_000_000).reading_multiple(MAX_SOURCE_BYTES)
        assert multiple == pytest.approx(940_000 / 102_400 - 1)
        assert (1 + multiple) * MAX_SOURCE_BYTES + 60_000 == pytest.approx(1_000_000)

    def test_a_limit_too_small_for_the_sources_gives_zero(self):
        assert bounds(150_000).reading_multiple(MAX_SOURCE_BYTES) == 0.0

    def test_no_known_limit_gives_none(self):
        assert bounds(None).reading_multiple(MAX_SOURCE_BYTES) is None

    def test_the_cross_product_reads_within_it_with_every_edge(self):
        """Admitted: 6,342 bytes of structure for 1,267 bytes of diagram,
        5.0 times, under 8.18 on a model that reads 1M tokens."""
        reading = read_diagram(CROSS.text)
        size = len(structure_text(reading).encode())
        multiple = bounds(1_000_000).reading_multiple(MAX_SOURCE_BYTES)
        assert size <= multiple * CROSS.size_bytes()
        assert sum(len(edges.ends) for edges in reading.edges) == 500
        input_text = seed_state([CROSS])[STATE_INPUT_TEXT]
        bounds(1_000_000).check(
            [CROSS],
            {CROSS.label: reading},
            len(input_text.encode()),
            max_source_bytes=MAX_SOURCE_BYTES,
        )

    def test_a_short_label_on_the_cross_product_is_over_it(self):
        """Refused: 5,352 bytes of structure for 277 bytes of diagram, 19.3
        times."""
        short = Source(
            kind="diagram", label="Cross", text=CROSS.text.replace(LABEL, "x" * 10)
        )
        with pytest.raises(InputTooLarge, match="8.2 bytes of structure"):
            bounds(1_000_000).check(
                [short],
                {short.label: read_diagram(short.text)},
                0,
                max_source_bytes=MAX_SOURCE_BYTES,
            )


class Bounded(StubPipelineRunner):
    """A stand-in on a model that reads ``limit`` tokens, which records
    whether it ran."""

    def __init__(self, limit: int) -> None:
        self.prompt_bounds = bounds(limit, instruction_bytes=1_000)
        self.ran = False

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        self.ran = True
        return await super().run(job, on_node)


def post(runner: Bounded, text: str, kind: str = "description"):
    client, _ = make_client(
        runner=runner,
        limits=SourceLimits(max_total_bytes=MAX_SOURCE_BYTES, max_sources=3),
    )
    return client.post(
        "/v1/jobs",
        json={
            "sources": [{"kind": kind, "label": "Doc", "text": text}],
            "frameworks": one_framework(),
        },
        headers=auth(),
    )


class TestTheAdmission:
    def test_a_job_too_large_for_a_tier_gets_a_422_before_any_model_call(self):
        runner = Bounded(limit=4_000)
        response = post(runner, "word " * 1_000)
        assert response.status_code == 422
        assert "'strong'" in response.json()["detail"]
        assert "at most 4,000 tokens" in response.json()["detail"]
        assert not runner.ran

    def test_a_job_that_fits_runs(self):
        runner = Bounded(limit=20_000)
        assert post(runner, "word " * 1_000).status_code == 201

    def test_a_diagram_over_the_multiple_gets_a_422_that_names_the_bound(self):
        runner = Bounded(limit=1_000_000)
        response = post(runner, CROSS.text.replace(LABEL, "x" * 10), kind="diagram")
        assert response.status_code == 422
        assert (
            "bytes of structure for each byte of a diagram" in response.json()["detail"]
        )
        assert not runner.ran


class TestTheEstimate:
    def test_it_counts_the_rendered_sources_and_the_instructions(self):
        selection = [FrameworkSelection(name="stride", options={})]
        assert (
            estimate(1_000, selection, 50_000)
            == 1_000 * llm_calls_for(selection) + 50_000
        )

    def test_a_diagram_reserves_its_reading(self):
        """The reservation of the cross product counts the 6,342 bytes of its
        reading, and not only the 1,267 bytes that the caller sent."""
        runner = Bounded(limit=1_000_000)
        client, store = make_client(
            runner=runner,
            limits=SourceLimits(max_total_bytes=MAX_SOURCE_BYTES, max_sources=3),
        )
        response = client.post(
            "/v1/jobs",
            json={
                "sources": [{"kind": "diagram", "label": "Cross", "text": CROSS.text}],
                "frameworks": one_framework(),
            },
            headers=auth(),
        )
        assert response.status_code == 201
        record = asyncio.run(store.get(response.json()["job_id"]))
        assert record is not None
        rendered = len(seed_state([CROSS])[STATE_INPUT_TEXT].encode())
        selection = [FrameworkSelection(name="stride", options={})]
        assert record.reserved_tokens == estimate(rendered, selection, 1_000)
        assert rendered > CROSS.size_bytes() + 6_342

    def test_the_graph_gives_each_llm_node_its_instruction_bytes(self):
        pipeline, models = scripted_pipeline({})
        assert set(pipeline.prompt_bounds.nodes) == set(models)
        assert (
            min(
                node.instruction_bytes for node in pipeline.prompt_bounds.nodes.values()
            )
            > 1_000
        )


def test_the_engine_refuses_a_job_too_large_for_a_tier_before_it_runs():
    runner = Bounded(limit=4_000)
    engine = stand_in_engine(
        runner,
        limits=SourceLimits(max_total_bytes=MAX_SOURCE_BYTES, max_sources=3),
        deadline_seconds=30.0,
        frameworks=sample_selection(),
    )
    with pytest.raises(EngineInputError, match="at most 4,000 tokens"):
        asyncio.run(engine.analyze([Source.description("word " * 1_000)]))
    assert not runner.ran
