"""The admission measures a job's rendered sources against each model before
any model runs (#2503, ADR 0156)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType

import pytest

import katra.model_gate  # noqa: F401 -- pins litellm before the tokenizers
from katra import execution
from katra.budgets import (
    BYTES_PER_TOKEN,
    estimate,
    llm_calls_for,
    tokens_of,
)
from katra.diagram_model import batch_rows, drawn_parts
from katra.diagrams import READ_TIMEOUT_SECONDS, DiagramRefusal, read_diagram
from katra.engine import EngineInputError
from katra.execution import seed_state
from katra.graph_state import STATE_INPUT_TEXT
from katra.jobs import JobRecord, NodeCallback, PipelineOutcome
from katra.prompt_bounds import (
    STRUCTURE_ALLOWANCE,
    InputTooLarge,
    NodePrompt,
    PromptBounds,
)
from katra.report import FrameworkSelection
from katra.sampling import output_target
from katra.sources import Source, SourceLimits, structure_text
from tests import test_webapp
from tests.factories import (
    SEEDING_BUDGET,
    StubPipelineRunner,
    sample_selection,
    scripted_pipeline,
    stand_in_engine,
)
from tests.test_api import auth, make_client, one_framework
from tests.test_diagram_size import CROSS, LABEL

tiers = test_webapp.tiers

#: The source limits that the shipped ``resilience.toml`` sets.
LIMITS = SourceLimits(max_total_bytes=102_400, max_sources=10)

#: The corpus diagrams, which a generator writes from the cases.
CORPUS_DIAGRAMS = sorted(Path("evals/diagrams").glob("*.mmd"))

#: The smallest fan-out: 47 bytes that make 16 edges.
FAN_OUT = Source(
    kind="diagram",
    label="Fan",
    text="flowchart LR\n  a & b & c & d --> e & f & g & h\n",
)


def bounds(limit: int | None, instruction_bytes: int = 60_000) -> PromptBounds:
    """One lane on a model that reads ``limit`` tokens, with about the largest
    shipped instruction."""
    return PromptBounds(
        nodes=MappingProxyType(
            {
                "analyze_stride_spoofing": NodePrompt(
                    binding="strong",
                    instruction_bytes=instruction_bytes,
                    batch_instruction_bytes=0,
                    input_limit=limit,
                    calls=1,
                )
            }
        )
    )


def check(limit: int, source: Source, input_bytes: int = 0) -> None:
    """The check of one diagram Source on a model that reads ``limit`` tokens."""
    bounds(limit).check(
        [source],
        {source.label: read_diagram(source.text)},
        input_bytes,
        limits=LIMITS,
    )


#: The input limit of a 200k-token model that a lane runs on, less the
#: output tokens that the shipped sampling asks of a lane.
LANE_ON_200K = 200_000 - output_target("strong")


class TestTheMultiple:
    def test_the_largest_input_fits_beside_the_largest_instruction(self):
        multiple = bounds(1_000_000).reading_multiple(LIMITS)
        assert multiple is not None
        # The shipped limits: 102,400 bytes in at most 10 sources.
        fixed = tokens_of(102_400 + 10 * STRUCTURE_ALLOWANCE + 60_000)
        assert fixed + multiple * tokens_of(102_400) == pytest.approx(1_000_000)
        assert round(multiple, 1) == 17.8
        assert round(bounds(500_000).reading_multiple(LIMITS), 1) == 8.1

    def test_a_limit_too_small_for_the_sources_gives_zero(self):
        assert bounds(80_000).reading_multiple(LIMITS) == 0.0

    def test_no_known_limit_gives_none(self):
        assert bounds(None).reading_multiple(LIMITS) is None

    def test_the_cross_product_reads_within_it_with_every_edge(self):
        """Admitted: 6,342 bytes of structure for 1,267 bytes of diagram,
        5.0 times, under 8.1 on a model that reads 500k tokens."""
        reading = read_diagram(CROSS.text)
        assert len(structure_text(reading).encode()) == 6_342
        assert sum(len(edges.ends) for edges in reading.edges) == 500
        input_text = seed_state([CROSS])[STATE_INPUT_TEXT]
        check(500_000, CROSS, len(input_text.encode()))

    def test_a_short_label_on_the_cross_product_is_over_it(self):
        """Refused: 5,352 bytes of structure for 277 bytes of diagram, 19.3
        times, over 8.1 on a model that reads 500k tokens."""
        short = Source(
            kind="diagram", label="Cross", text=CROSS.text.replace(LABEL, "x" * 10)
        )
        with pytest.raises(InputTooLarge, match="8.1 bytes of structure"):
            check(500_000, short)

    def test_a_small_diagram_reads_within_the_allowance(self):
        """421 bytes of structure for 47 bytes of diagram, 9.0 times, is
        mostly the fixed text of the tables, which the allowance holds."""
        assert len(structure_text(read_diagram(FAN_OUT.text)).encode()) == 421
        check(500_000, FAN_OUT)
        check(
            LANE_ON_200K,
            Source(kind="diagram", label="Two", text="flowchart LR\n  a --> b\n"),
        )

    def test_a_model_with_no_room_names_the_source_limit(self):
        with pytest.raises(InputTooLarge, match="lower max_source_bytes"):
            check(80_000, CROSS)

    def test_a_reading_that_ran_out_of_time_is_refused(self):
        """The refusal names the time that all diagrams of the job have, and
        the diagram that took the most of it, which is not always the one that
        the parser read when the time ended."""
        reading = DiagramRefusal(refused="r", cause="timeout", slowest="Cross")
        with pytest.raises(InputTooLarge) as refused:
            bounds(1_000_000).check([FAN_OUT], {"Fan": reading}, 0, limits=LIMITS)
        assert f"{READ_TIMEOUT_SECONDS} s to read all diagrams" in str(refused.value)
        assert "The diagram 'Cross' took the most time" in str(refused.value)


@pytest.mark.parametrize("path", CORPUS_DIAGRAMS, ids=lambda path: path.stem)
def test_a_lane_on_a_200k_token_model_admits_each_corpus_diagram(path):
    """At the shipped source limits, with about the largest instruction."""
    source = Source(kind="diagram", label="d", text=path.read_text())
    check(LANE_ON_200K, source, len(seed_state([source])[STATE_INPUT_TEXT].encode()))


def _bundled_tokenizers() -> dict[str, Callable[[str], int]]:
    """Each local tokenizer that litellm bundles, as a token count: no network.

    Imported here, after :mod:`katra.model_gate` pins litellm's local tables.
    """
    import tiktoken
    from litellm.litellm_core_utils import default_encoding
    from tokenizers import Tokenizer

    anthropic = Tokenizer.from_file(
        str(
            Path(default_encoding.__file__).parent
            / "tokenizers/anthropic_tokenizer.json"
        )
    )
    return {
        "o200k": lambda text: len(
            tiktoken.get_encoding("o200k_base").encode_ordinary(text)
        ),
        "cl100k": lambda text: len(
            tiktoken.get_encoding("cl100k_base").encode_ordinary(text)
        ),
        "anthropic": lambda text: len(anthropic.encode(text).ids),
    }


def test_the_ratio_is_below_the_densest_text_the_corpus_measures():
    """A diagram's structure text is the densest part of a prompt: 2.29 bytes
    for each token at its densest over the corpus diagrams. The ratio of the
    service stays below each one, with each bundled tokenizer."""
    counts = _bundled_tokenizers()
    for path in CORPUS_DIAGRAMS:
        text = structure_text(read_diagram(path.read_text()))
        for name, count in counts.items():
            measured = len(text.encode()) / count(text)
            assert measured > BYTES_PER_TOKEN, (path.stem, name, measured)


class Bounded(StubPipelineRunner):
    """A stand-in on a model that reads ``limit`` tokens, which records
    whether it ran."""

    def __init__(self, limit: int) -> None:
        self.prompt_bounds = bounds(limit, instruction_bytes=1_000)
        self.ran = False

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        self.ran = True
        return await super().run(job, on_node)


#: A diagram whose node ``a`` has no ASCII letter or digit in its label.
UNNAMED = 'flowchart LR\n  a["数据库"] --> b[Shop]\n'


def post(runner: Bounded, text: str, kind: str = "description"):
    client, _ = make_client(
        runner=runner,
        limits=LIMITS,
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
        runner = Bounded(limit=2_000)
        response = post(runner, "word " * 1_000)
        assert response.status_code == 422
        assert "'strong'" in response.json()["detail"]
        assert "at most 2,000 tokens" in response.json()["detail"]
        assert not runner.ran

    def test_a_node_with_no_ascii_name_gets_a_422_that_names_it(self, caplog):
        """The reservation logs the refusal and raises it again, and ``/v1``
        answers it with a ``422`` that names the node, before any model call."""
        runner = Bounded(limit=500_000)

        with caplog.at_level(logging.WARNING, logger="katra.job_answers"):
            response = post(runner, UNNAMED, kind="diagram")

        assert response.status_code == 422
        assert "The node 'a' of the diagram 'Doc'" in response.json()["detail"]
        assert "not admitted" in caplog.text
        assert "The node 'a'" in caplog.text
        assert not runner.ran

    def test_a_job_that_fits_runs(self):
        runner = Bounded(limit=20_000)
        assert post(runner, "word " * 1_000).status_code == 201

    def test_a_diagram_over_the_multiple_gets_a_422_that_names_the_bound(self):
        runner = Bounded(limit=500_000)
        response = post(runner, CROSS.text.replace(LABEL, "x" * 10), kind="diagram")
        assert response.status_code == 422
        assert (
            "bytes of structure for each byte of a diagram" in response.json()["detail"]
        )
        assert not runner.ran


class TestTheEstimate:
    def test_it_counts_the_rendered_sources_and_the_instructions(self):
        selection = [FrameworkSelection(name="stride", options={})]
        assert estimate(1_000, selection, 50_000, 1, 1) == tokens_of(
            1_000 * llm_calls_for(selection, 1, 1) + 50_000
        )

    def test_a_diagram_reserves_its_reading(self):
        """The reservation of a cross product counts the bytes of its reading,
        and not only the bytes that the caller sent. The 10 x 10 cross product
        needs 120 elements, within the element limit of the admission."""
        cross = Source(
            kind="diagram",
            label="Cross",
            text=(
                "flowchart LR\n  "
                + " & ".join(f"a{i}" for i in range(10))
                + f" -->|{LABEL}| "
                + " & ".join(f"b{j}" for j in range(10))
                + "\n"
            ),
        )
        runner = Bounded(limit=1_000_000)
        client, store = make_client(
            runner=runner,
            limits=LIMITS,
        )
        response = client.post(
            "/v1/jobs",
            json={
                "sources": [{"kind": "diagram", "label": "Cross", "text": cross.text}],
                "frameworks": one_framework(),
            },
            headers=auth(),
        )
        assert response.status_code == 201
        record = asyncio.run(store.get(response.json()["job_id"]))
        assert record is not None
        rendered = len(seed_state([cross])[STATE_INPUT_TEXT].encode())
        selection = [FrameworkSelection(name="stride", options={})]
        # A job whose sources are diagrams sends the rows of each batch once.
        rows = batch_rows(drawn_parts({"Cross": read_diagram(cross.text)}))
        batch_bytes = sum(len(text.encode()) for text in rows)
        # The stand-in holds no extract node, so it reserves one call.
        assert record.reserved_tokens == estimate(
            rendered, selection, 1_000 + batch_bytes, 1, 1
        )
        structure = len(structure_text(read_diagram(cross.text)).encode())
        assert rendered > cross.size_bytes() + structure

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
    runner = Bounded(limit=2_000)
    engine = stand_in_engine(
        runner,
        limits=LIMITS,
        deadline_seconds=30.0,
        frameworks=sample_selection(),
    )
    with pytest.raises(EngineInputError, match="at most 2,000 tokens"):
        asyncio.run(engine.analyze([Source.description("word " * 1_000)]))
    assert not runner.ran


def test_the_engine_refuses_a_node_with_no_ascii_name_before_it_runs():
    runner = Bounded(limit=500_000)
    engine = stand_in_engine(
        runner,
        limits=LIMITS,
        deadline_seconds=30.0,
        frameworks=sample_selection(),
    )
    diagram = Source(kind="diagram", label="Doc", text=UNNAMED)

    with pytest.raises(EngineInputError, match="The node 'a' of the diagram 'Doc'"):
        asyncio.run(engine.analyze([diagram]))
    assert not runner.ran


def test_an_account_over_its_limits_takes_no_reader_slot(monkeypatch):
    """The admission asks the store's quota read before it reads a diagram,
    so a job that the rate refuses starts no Node process (ADR 0156)."""
    reads = []
    monkeypatch.setattr(execution, "read_diagram", reads.append)
    one_job = SEEDING_BUDGET.model_copy(update={"max_jobs_per_window": 1})
    client, _ = make_client(budget=one_job, limits=LIMITS)
    first = client.post(
        "/v1/jobs",
        json={
            "sources": [{"kind": "description", "label": "Doc", "text": "a shop"}],
            "frameworks": one_framework(),
        },
        headers=auth(),
    )
    assert first.status_code == 201
    second = client.post(
        "/v1/jobs",
        json={
            "sources": [{"kind": "diagram", "label": "Cross", "text": CROSS.text}],
            "frameworks": one_framework(),
        },
        headers=auth(),
    )
    assert second.status_code == 429
    assert reads == []
