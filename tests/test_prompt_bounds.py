"""The admission measures a job's rendered sources against each model before
any model runs (#2503, ADR 0156)."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType

import pytest

import katra.model_gate  # noqa: F401 -- pins litellm before the tokenizers
from katra import execution
from katra.budgets import (
    _PER_FRAMEWORK_REVIEW_CALLS,
    BYTES_PER_TOKEN,
    estimate,
    llm_calls_for,
    tokens_of,
)
from katra.diagrams import DiagramRefusal, read_diagram
from katra.engine import EngineInputError
from katra.execution import seed_state
from katra.graph import CRITIC_ROLE, RECRITIC_ROLE, STATE_INPUT_TEXT, FrameworkNodes
from katra.job_controls import critic_evidence_bytes
from katra.jobs import JobRecord, NodeCallback, PipelineOutcome
from katra.prompt_bounds import (
    STRUCTURE_ALLOWANCE,
    InputTooLarge,
    NodePrompt,
    PromptBounds,
)
from katra.report import FrameworkSelection
from katra.sources import Source, SourceLimits, render, structure_text, text_digest
from tests import test_critic_controls as critic_controls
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
from tests.test_webapp_controls import Owner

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
                    input_limit=limit,
                    reads_evidence_of=None,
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
        evidence={},
    )


#: The input limit of a 200k-token model that a lane runs on, less the
#: 64,000 output tokens that the shipped sampling asks of a lane.
LANE_ON_200K = 200_000 - 64_000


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
        reading = DiagramRefusal(
            refused="the reading took longer than 20 s", cause="timeout"
        )
        with pytest.raises(InputTooLarge, match="took longer than 20 s"):
            bounds(1_000_000).check(
                [FAN_OUT], {"Fan": reading}, 0, limits=LIMITS, evidence={}
            )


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
        assert estimate(1_000, selection, 50_000, {}) == tokens_of(
            1_000 * llm_calls_for(selection) + 50_000
        )

    def test_a_diagram_reserves_its_reading(self):
        """The reservation of the cross product counts the 6,342 bytes of its
        reading, and not only the 1,267 bytes that the caller sent."""
        runner = Bounded(limit=1_000_000)
        client, store = make_client(
            runner=runner,
            limits=LIMITS,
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
        assert record.reserved_tokens == estimate(rendered, selection, 1_000, {})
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


#: The ASVS critic, which reads the evidence of each Control with a ticked
#: ASVS row.
ASVS_CRITIC = FrameworkNodes("asvs").node(CRITIC_ROLE)

#: Three distinct evidence files of 9,000 bytes, each with one quote that the
#: critic's JSON escapes, so each one renders to 9,003 bytes: the two quotes
#: around it and one backslash.
EVIDENCE = [f'{index}"' + "x" * 8_998 for index in range(3)]


def evidence_owner(tiers, limit: int | None) -> Owner:
    """The web app on a runner whose ASVS critic reads ``limit`` tokens."""
    owner = Owner(tiers)
    owner.runner.prompt_bounds = PromptBounds(
        nodes=MappingProxyType(
            {
                ASVS_CRITIC: NodePrompt(
                    binding="strong",
                    instruction_bytes=1_000,
                    input_limit=limit,
                    reads_evidence_of="asvs",
                )
            }
        )
    )
    return owner


def reserved(owner: Owner, *controls: str) -> int:
    """The tokens that a job with ``controls`` reserves at its admission."""
    started = owner.submit(*controls)
    assert started.status_code == 200, started.text
    record = asyncio.run(owner.store.get(started.json()["run"]))
    assert record is not None
    return record.reserved_tokens


def kept(owner: Owner) -> list[str]:
    """One Control for each file of :data:`EVIDENCE`, on an ASVS row."""
    return [
        owner.keep(f"Control {index}", {"type": "application"}, text=text)
        for index, text in enumerate(EVIDENCE)
    ]


class TestTheControlEvidence:
    """A job counts the evidence text of its Controls in each critic prompt
    and in its reservation (#2522)."""

    def test_the_reservation_counts_the_evidence_of_each_critic_call(self, tiers):
        owner = evidence_owner(tiers, limit=None)
        without = reserved(owner)
        with_controls = reserved(owner, *kept(owner))
        # The ASVS critic and its re-ask each read the three files once.
        assert with_controls - without >= tokens_of(2 * 3 * 9_003) - 1

    def test_a_critic_prompt_over_its_limit_gets_a_422(self, tiers):
        owner = evidence_owner(tiers, limit=12_000)
        assert reserved(owner) > 0
        refused = owner.submit(*kept(owner))
        assert refused.status_code == 422, refused.text
        assert "'strong'" in refused.json()["message"]
        assert "fewer Controls" in refused.json()["message"]

    def test_the_count_is_the_excerpts_that_a_critic_view_holds(self):
        """The count holds each distinct file once, on the framework of each
        ticked row, and equals the excerpt bytes of a view that each Control
        reaches."""
        other = 'variable "region" {\n  default = "us-east-1"\n}\n'
        app = critic_controls._app(critic_controls._row("V11"))
        [file] = app.evidence
        app = app.model_copy(
            update={
                "evidence": [
                    file.model_copy(
                        update={"text": other, "sha256": text_digest(other)}
                    )
                ]
            }
        )
        copies = [
            critic_controls._db(critic_controls._row("V11")),
            critic_controls._db(critic_controls._row("V11")),
            app,
            critic_controls._zone(critic_controls._row("spoofing", "stride")),
        ]
        drafts = [
            critic_controls._asvs_draft(unit, "store:orders-db")
            for unit in ("V11.2.1", "V11.2.2")
        ]
        view = critic_controls._view(drafts, critic_controls._applied(*copies))
        excerpts = [
            entry["excerpt"]
            for draft in view
            for control in draft["controls"]
            for entry in control["evidence"]
            if "excerpt" in entry
        ]
        counted = critic_evidence_bytes(copies)
        assert len(excerpts) == 2
        assert counted["asvs"] == sum(len(render(text).encode()) for text in excerpts)
        assert counted["stride"] == len(render(critic_controls.RDS_TF).encode())

    def test_an_unticked_row_reads_no_evidence(self):
        old = critic_controls._db(critic_controls._row("V11"))
        unticked = old.model_copy(
            update={"rows": [old.rows[0].model_copy(update={"ticked": False})]}
        )
        assert critic_evidence_bytes([unticked]) == {}

    def test_the_graph_gives_each_critic_and_re_ask_its_framework(self):
        pipeline, _ = scripted_pipeline({})
        readers = {
            name: node.reads_evidence_of
            for name, node in pipeline.prompt_bounds.nodes.items()
            if node.reads_evidence_of is not None
        }
        assert readers == {
            FrameworkNodes(framework).node(role): framework
            for framework in pipeline.frameworks
            for role in (CRITIC_ROLE, RECRITIC_ROLE)
        }

    def test_the_estimate_counts_each_framework_s_evidence_twice(self):
        selection = [FrameworkSelection(name="stride", options={})]
        evidence = {"stride": 3_000, "asvs": 50_000}
        assert estimate(1_000, selection, 500, evidence) == tokens_of(
            1_000 * llm_calls_for(selection) + 500 + 2 * 3_000
        )

    def test_each_framework_has_as_many_evidence_readers_as_review_calls(self):
        """The check marks as many evidence readers of each framework as the
        reservation counts review calls."""
        pipeline, _ = scripted_pipeline({}, frameworks=("stride", "asvs"))
        readers = Counter(
            node.reads_evidence_of
            for node in pipeline.prompt_bounds.nodes.values()
            if node.reads_evidence_of is not None
        )
        assert readers == {
            "stride": _PER_FRAMEWORK_REVIEW_CALLS,
            "asvs": _PER_FRAMEWORK_REVIEW_CALLS,
        }
