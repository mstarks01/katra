"""The sections of a large text, and the calls of ``extract`` that a job
makes (#2804, ADR 0174)."""

from __future__ import annotations

import asyncio

import pytest

from katra.compact import FULL_FORMAT
from katra.diagrams import read_diagram
from katra.engine import EngineInputError
from katra.execution import measured_input, seed_state
from katra.graph import EXTRACT_NODE, STATE_EXTRACT_PLAN
from katra.prompt_bounds import NodePrompt, PromptBounds, SectionLimit
from katra.sections import (
    MAX_EXTRACT_SECTIONS,
    SECTION_BYTES,
    extract_calls,
    extract_plan,
    sections_of,
)
from katra.sources import ANSWERS_LABEL, Source, SourceLimits
from tests.factories import sample_selection, stand_in_engine
from tests.test_api import auth, make_client, one_framework
from tests.test_prompt_bounds import Bounded

LIMITS = SourceLimits(max_total_bytes=1_000_000, max_sources=10)

#: A paragraph of 1,000 bytes, so that two fit one section and three do not.
PARAGRAPH = ("The service stores orders. " * 37)[:999] + "."


def _description(paragraphs: int) -> Source:
    return Source(
        kind="description", label="Doc", text="\n\n".join([PARAGRAPH] * paragraphs)
    )


def _bounds(calls: int = extract_calls(FULL_FORMAT)) -> PromptBounds:
    """The bounds of a graph whose ``extract`` makes several calls."""
    return PromptBounds(
        nodes={
            EXTRACT_NODE: NodePrompt(
                binding="base",
                instruction_bytes=5_000,
                batch_instruction_bytes=4_000,
                input_limit=None,
                calls=calls,
            )
        }
    )


def test_a_text_that_fits_one_section_takes_one_call():
    small = Source(kind="description", label="Doc", text="The shop sells books.")

    assert extract_plan([small], {}) is None
    assert extract_plan([_description(2)], {}) is None


def test_a_section_packs_whole_paragraphs_and_never_spans_two_sources():
    doc = _description(5)
    other = Source(kind="description", label="Other", text=PARAGRAPH)

    plan = extract_plan([doc, other], {})

    assert plan is not None
    assert [(s.source.label, s.number, s.of) for s in plan.sections] == [
        ("Doc", 1, 3),
        ("Doc", 2, 3),
        ("Doc", 3, 3),
        ("Other", 1, 1),
    ]
    assert all(len(s.text.encode()) <= SECTION_BYTES for s in plan.sections)
    assert all(s.text in s.source.text for s in plan.sections)


def test_a_heading_starts_a_piece_and_rides_above_each_later_section():
    text = "# Orders\n\n" + "\n\n".join([PARAGRAPH] * 3) + "\n\n## Billing\n\nThe bill."
    first, second = sections_of(Source(kind="description", label="Doc", text=text))

    assert first.text.startswith("# Orders")
    assert (first.headings, second.headings) == ((), ("# Orders",))
    assert second.text.endswith("## Billing\n\nThe bill.")
    assert "# Orders" in second.rendered({})


def test_a_long_paragraph_is_cut_at_its_sentences_and_a_turn_never_is():
    paragraph = " ".join([PARAGRAPH] * 3)
    description = Source(kind="description", label="Doc", text=paragraph)
    transcript = Source(kind="transcript", label="Call", text=f"Ana: {paragraph}")

    cut = sections_of(description)

    assert len(cut) == 2
    assert all(section.text.endswith(".") for section in cut)
    assert [section.text for section in sections_of(transcript)] == [transcript.text]


def test_the_answers_source_goes_to_no_call_and_a_refused_diagram_is_one_section():
    answers = Source(kind="answers", label=ANSWERS_LABEL, text="yes " * 1_000)
    refused = Source(kind="diagram", label="Map", text="flowchart LR\n" + "a\n" * 2_000)

    assert extract_plan([answers], {}) is None
    plan = extract_plan(
        [refused, _description(3)], {"Map": read_diagram("not mermaid")}
    )
    assert plan is not None
    assert [s.source.label for s in plan.sections].count("Map") == 1


def test_a_job_counts_the_calls_of_its_own_plan():
    """A text-only job counts its sections and the join, a diagram-only job
    its batches, and a mixed job its batches, its one text call and the
    join (ruling 5)."""
    diagram = Source(
        kind="diagram", label="Map", text="flowchart LR\n  a[Shop] --> b[DB]\n"
    )
    small = Source(kind="description", label="Doc", text="The shop sells books.")
    texts = [_description(5)]

    text_only = asyncio.run(measured_input(texts, _bounds(), limits=LIMITS))
    diagram_only = asyncio.run(measured_input([diagram], _bounds(), limits=LIMITS))
    mixed = asyncio.run(measured_input([diagram, small], _bounds(), limits=LIMITS))
    one_call = asyncio.run(measured_input([small], _bounds(), limits=LIMITS))

    assert text_only.extract_calls == 3 + 1
    assert diagram_only.extract_calls == 1
    assert mixed.extract_calls == 1 + 1 + 1
    assert one_call.extract_calls == 1
    assert extract_calls(FULL_FORMAT) == 22 + MAX_EXTRACT_SECTIONS + 1


def test_the_reservation_counts_the_calls_of_the_job_not_the_widest():
    widest = _bounds()
    job = widest.with_calls(EXTRACT_NODE, 4)

    assert widest.calls_of(EXTRACT_NODE) == extract_calls(FULL_FORMAT)
    assert job.calls_of(EXTRACT_NODE) == 4
    assert job.instruction_bytes() == 4_000 * 4


def _sections(count: int) -> list[Source]:
    """Sources that give ``count`` sections: one paragraph of 2,048 bytes
    each, in ten Sources."""
    paragraph = "x" * SECTION_BYTES
    per = -(-count // 10)
    sources = []
    for n in range(10):
        held = min(per, count - n * per)
        if held <= 0:
            break
        sources.append(
            Source(
                kind="description",
                label=f"Doc {n}",
                text="\n\n".join([paragraph] * held),
            )
        )
    return sources


def test_the_section_limit_admits_its_limit_and_refuses_one_more():
    at = _sections(MAX_EXTRACT_SECTIONS)
    over = _sections(MAX_EXTRACT_SECTIONS + 1)

    measured = asyncio.run(measured_input(at, _bounds(), limits=LIMITS))
    assert measured.extract_calls == MAX_EXTRACT_SECTIONS + 1
    with pytest.raises(
        SectionLimit, match=f"gives {MAX_EXTRACT_SECTIONS + 1} sections"
    ):
        asyncio.run(measured_input(over, _bounds(), limits=LIMITS))


def test_a_deployment_of_one_extract_call_has_no_section_limit():
    """On ``compact-v4`` the node holds no batch instruction, so a job keeps
    one call, whatever its size."""
    compact = PromptBounds(
        nodes={
            EXTRACT_NODE: NodePrompt(
                binding="base",
                instruction_bytes=5_000,
                batch_instruction_bytes=0,
                input_limit=None,
                calls=1,
            )
        }
    )
    over = _sections(MAX_EXTRACT_SECTIONS + 1)

    assert asyncio.run(measured_input(over, compact, limits=LIMITS)).extract_calls == 1


class _Sectioned(Bounded):
    """A stand-in whose ``extract`` makes several calls, which records
    whether it ran."""

    def __init__(self) -> None:
        super().__init__(limit=10_000_000)
        self.prompt_bounds = _bounds()


def test_the_engine_refuses_too_many_sections_before_it_runs():
    runner = _Sectioned()
    engine = stand_in_engine(
        runner, limits=LIMITS, deadline_seconds=30.0, frameworks=sample_selection()
    )

    with pytest.raises(EngineInputError, match="sections"):
        asyncio.run(engine.analyze(_sections(MAX_EXTRACT_SECTIONS + 1)))
    assert not runner.ran


def test_the_http_admission_refuses_too_many_sections_with_a_422():
    runner = _Sectioned()
    client, _ = make_client(runner=runner, limits=LIMITS)

    def post(sources: list[Source]):
        return client.post(
            "/v1/jobs",
            json={
                "sources": [
                    {"kind": s.kind, "label": s.label, "text": s.text} for s in sources
                ],
                "frameworks": one_framework(),
            },
            headers=auth(),
        )

    refused = post(_sections(MAX_EXTRACT_SECTIONS + 1))

    assert refused.status_code == 422
    assert f"gives {MAX_EXTRACT_SECTIONS + 1} sections" in refused.json()["detail"]
    assert not runner.ran


def test_the_seed_holds_what_each_call_reads():
    seed = seed_state([_description(5)])
    plan = seed[STATE_EXTRACT_PLAN]

    assert plan["drawn"] == [] and plan["drawn_input"] is None
    assert [unit["label"] for unit in plan["texts"]] == ["Doc", "Doc", "Doc"]
    assert all("Section" in unit["input"] for unit in plan["texts"])
    assert (
        seed_state([Source(kind="description", label="Doc", text="a")])[
            STATE_EXTRACT_PLAN
        ]
        is None
    )
