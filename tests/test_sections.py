"""The sections of a large text, and the calls of ``extract`` that a job
makes (#2804, ADR 0174)."""

from __future__ import annotations

import asyncio
import time
import unicodedata

import pytest
from fastapi.testclient import TestClient

from katra.compact import COMPACT_FORMAT, FULL_FORMAT
from katra.diagrams import read_diagram
from katra.engine import EngineInputError
from katra.execution import measured_input, seed_state
from katra.graph import EXTRACT_NODE, STATE_EXTRACT_PLAN
from katra.prompt_bounds import NodePrompt, PromptBounds, SectionLimit
from katra.sections import (
    MAX_EXTRACT_SECTIONS,
    MAX_SECTION_REASKS,
    MAX_TEXT_BYTES,
    SECTION_BYTES,
    PlanSection,
    SectionVoice,
    Turns,
    assert_calls,
    assert_section_calls,
    extract_calls,
    extract_plan,
    reserved_assert_calls,
    section_voices,
    sections_of,
)
from katra.sources import ANSWERS_LABEL, Source, SourceLimits
from tests import test_webapp
from tests.factories import sample_selection, stand_in_engine
from tests.test_api import auth, make_client, one_framework
from tests.test_prompt_bounds import Bounded
from webapp.main import create_app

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


def test_a_long_paragraph_is_cut_at_its_sentences_and_a_long_turn_at_white_space():
    """Ruling H2: the bound always holds. A paragraph is cut at a sentence
    end, and a turn or a sentence above the bound at white space."""
    paragraph = " ".join([PARAGRAPH] * 3)
    description = Source(kind="description", label="Doc", text=paragraph)
    long_turn = Source(kind="transcript", label="Call", text="Ana: " + "word " * 1_000)

    cut = sections_of(description)
    turns = sections_of(long_turn)

    assert len(cut) == 2
    assert all(section.text.endswith(".") for section in cut)
    assert len(turns) == 3
    assert all(len(s.text.encode()) <= SECTION_BYTES for s in [*cut, *turns])


TRANSCRIPT = "\n".join(
    f"{'Ana' if n % 2 else 'Dan'}: point {n} of the call." * 3 for n in range(80)
)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "\n".join(f"- item {n} of the list" for n in range(300)), id="bullets"
        ),
        pytest.param(TRANSCRIPT, id="single-newline turns"),
        pytest.param(
            "\n".join(f"| a{n} | b{n} | c{n} |" for n in range(300)), id="table"
        ),
        pytest.param(" ".join(["word"] * 2_000), id="no full stops"),
        pytest.param("x" * 5_000 + "é" * 1_500, id="no white space"),
    ],
)
def test_the_bound_holds_on_each_shape_of_text(text):
    """Ruling H2: a line break, white space, and last a UTF-8-safe byte cut."""
    source = Source(kind="transcript", label="Doc", text=text)

    cut = sections_of(source)

    assert len(cut) > 1
    assert all(len(s.text.encode()) <= SECTION_BYTES for s in cut)
    assert all(s.text in text for s in cut)


def test_a_turn_ends_at_a_line_break():
    cut = sections_of(Source(kind="transcript", label="Call", text=TRANSCRIPT))

    assert all(s.text.startswith(("Ana:", "Dan:")) for s in cut)


def test_no_cut_falls_after_an_abbreviation():
    """Ruling L3: a full stop after a common abbreviation ends no sentence,
    also where punctuation opens the abbreviation."""
    sentence = "The API serves (e.g. orders) and i.e. carts for Dr. Smith. " * 50
    cut = sections_of(Source(kind="description", label="Doc", text=sentence))

    assert len(cut) > 1
    assert all(s.text.endswith("Smith.") for s in cut)


def test_a_hash_line_in_a_code_fence_is_no_heading_and_no_cut_falls_in_a_fence():
    """Ruling L3."""
    fence = "```\n# not a heading\n" + "a = 1\n" * 200 + "```"
    text = "Intro.\n\n" + fence + "\n\n# Real\n\nBody."
    small = (
        "Intro.\n\n```\n# not a heading\n" + "a = 1\n" * 50 + "```\n\n# Real\n\nBody."
    )

    cut = sections_of(Source(kind="description", label="Doc", text=small * 3))
    large = sections_of(Source(kind="description", label="Doc", text=text))

    assert all(s.text.count("```") % 2 == 0 for s in cut)
    assert all(heading == "# Real" for s in cut for heading in s.headings)
    assert all(len(s.text.encode()) <= SECTION_BYTES for s in large)


def test_the_headings_above_are_found_in_one_pass():
    """S2: the enclosing headings of each section, from one sweep."""
    text = "\n\n".join(
        f"# Part {n}\n\n{PARAGRAPH}\n\n{PARAGRAPH}\n\n{PARAGRAPH}" for n in range(5)
    )

    cut = sections_of(Source(kind="description", label="Doc", text=text))

    for section in cut:
        if not section.text.startswith("# Part"):
            (heading,) = section.headings
            assert heading.startswith("# Part")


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
    its batches, and a mixed job its batches, the section of each text
    Source and the join (rulings 5, H1 and M5)."""
    diagram = Source(
        kind="diagram", label="Map", text="flowchart LR\n  a[Shop] --> b[DB]\n"
    )
    small = Source(kind="description", label="Doc", text="The shop sells books.")
    texts = [_description(5)]

    text_only = asyncio.run(measured_input(texts, _bounds(), limits=LIMITS))
    diagram_only = asyncio.run(measured_input([diagram], _bounds(), limits=LIMITS))
    mixed = asyncio.run(measured_input([diagram, small], _bounds(), limits=LIMITS))
    one_call = asyncio.run(measured_input([small], _bounds(), limits=LIMITS))

    assert text_only.extract_calls == 3 + 1 + 3
    assert diagram_only.extract_calls == 1
    assert mixed.extract_calls == 1 + 1 + 1 + 1
    assert (
        asyncio.run(
            measured_input(
                [diagram, small, small.model_copy(update={"label": "Two"})],
                _bounds(),
                limits=LIMITS,
            )
        ).extract_calls
        == 1 + 2 + 1 + 2
    )
    assert one_call.extract_calls == 1
    assert extract_calls(FULL_FORMAT) == 22 + MAX_EXTRACT_SECTIONS + 1 + 6


def test_the_reservation_counts_the_calls_of_the_job_not_the_widest():
    widest = _bounds()
    job = widest.with_calls(EXTRACT_NODE, 4)

    assert widest.calls_of(EXTRACT_NODE) == extract_calls(FULL_FORMAT)
    assert job.calls_of(EXTRACT_NODE) == 4
    assert job.instruction_bytes() == 4_000 * 4


def _sections(count: int) -> list[Source]:
    """Sources that give ``count`` sections: one paragraph of 1,100 bytes
    each, so that no two share a section, in ten Sources."""
    paragraph = "x" * 1_100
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
    assert measured.extract_calls == MAX_EXTRACT_SECTIONS + 1 + MAX_SECTION_REASKS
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


def test_text_above_the_byte_bound_is_refused_before_the_split(monkeypatch):
    """S2: a cheap check refuses the job before the split, which never
    runs."""
    from katra import sections

    def no_split(*_args):
        raise AssertionError("the split ran")

    monkeypatch.setattr(sections, "sections_of", no_split)
    over = Source(kind="description", label="Doc", text="x" * (MAX_TEXT_BYTES + 1))

    with pytest.raises(SectionLimit, match="holds"):
        asyncio.run(measured_input([over], _bounds(), limits=LIMITS))


def test_the_admission_splits_the_text_once_off_the_event_loop(monkeypatch):
    """S2: the plan is computed once, on a worker thread, and the checks
    read it."""
    import threading

    from katra import sections

    seen = []
    split = sections.sections_of

    def counted(source):
        seen.append(threading.current_thread() is threading.main_thread())
        return split(source)

    monkeypatch.setattr(sections, "sections_of", counted)
    asyncio.run(measured_input([_description(5)], _bounds(), limits=LIMITS))

    assert seen == [False]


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


tiers = test_webapp.tiers


def test_a_run_with_too_many_sections_gets_a_422_that_names_them(tiers):
    """The page's route answers the section limit as each admission does
    (ADR 0174)."""
    runner = _Sectioned()
    page = TestClient(
        create_app(test_webapp.startup_for(tiers, runner=runner)),
        base_url=test_webapp.LOOPBACK,
    )
    body = test_webapp.posted("unused") | {
        "sources": [
            {"kind": s.kind, "label": s.label, "text": s.text}
            for s in _sections(MAX_EXTRACT_SECTIONS + 1)
        ]
    }

    refused = page.post("/analyze", json=body, headers=test_webapp.SAME_ORIGIN)

    assert refused.status_code == 422
    assert "sections" in refused.text
    assert not runner.ran


def test_a_wrapped_turn_is_cut_only_before_the_next_speaker():
    """F5: in a transcript a line break is a cut point only before a line
    that starts a speaker turn; a wrapped turn stays whole."""
    turn = "Ana: " + "\n".join(["the lending API writes each loan"] * 30)
    text = "\n".join([turn, "Dan: " + "and the app reads it. " * 5] * 6)

    cut = sections_of(Source(kind="transcript", label="Call", text=text))

    assert len(cut) > 1
    assert all(s.text.startswith(("Ana:", "Dan:")) for s in cut)


def test_a_byte_cut_keeps_a_combining_mark_with_its_base():
    """The byte cut moves back so that a mark stays with the letter it
    marks."""
    text = "e\u0301" * 2_000

    cut = sections_of(Source(kind="description", label="Doc", text=text))

    assert len(cut) > 1
    assert all(not unicodedata.combining(s.text[0]) for s in cut)
    assert all(len(s.text.encode()) <= SECTION_BYTES for s in cut)


@pytest.mark.parametrize(
    ("line", "turn"),
    [
        pytest.param(
            "00:00:{n:02d}.000 --> 00:00:{m:02d}.000\nAna: ", "00:", id="WebVTT cue"
        ),
        pytest.param("[00:{n:02d}:10] Dan: ", "[00", id="Zoom bracket stamp"),
        pytest.param("00:{n:02d}:10 Dan: ", "00:", id="Zoom bare stamp"),
    ],
)
def test_a_turn_with_a_time_stamp_is_cut_before_its_stamp(line, turn):
    """D3: a time stamp, or a WebVTT cue line, before the speaker."""
    text = "\n".join(
        line.format(n=n, m=n + 1)
        + "the API writes each loan " * 12
        + "\nand the rest of it"
        for n in range(50)
    )

    cut = sections_of(Source(kind="transcript", label="Call", text=text))

    assert len(cut) > 1
    assert all(s.text.startswith(turn) for s in cut)


def test_the_byte_cut_runs_in_one_pass_on_the_worst_run_of_marks():
    """A long run of combining marks after one base: each window walks back
    only inside itself, with a running byte count."""
    text = "a" + "́" * 61_439
    started = time.perf_counter()

    cut = sections_of(Source(kind="description", label="Doc", text=text))

    assert time.perf_counter() - started < 1.0
    assert all(len(s.text.encode()) <= SECTION_BYTES for s in cut)
    assert "".join(s.text for s in cut) == text


def test_a_plain_window_is_cut_where_it_is_full():
    """A cut moves back only before a combining mark."""
    cut = sections_of(Source(kind="description", label="Doc", text="a" * 5_000))

    assert [len(s.text.encode()) for s in cut] == [2_048, 2_048, 904]


def test_plain_text_at_the_byte_bound_passes_both_checks():
    """60 full sections of plain text pass the cheap check and the count."""
    text = "a" * MAX_TEXT_BYTES

    measured = asyncio.run(
        measured_input(
            [Source(kind="description", label="Doc", text=text)],
            _bounds(),
            limits=LIMITS,
        )
    )

    assert measured.extract_calls == MAX_EXTRACT_SECTIONS + 1 + MAX_SECTION_REASKS


def test_the_speaker_of_a_turn_is_the_name_at_its_start():
    text = "Ana: We sign in.\n[00:01:02] Ben: We use tokens.\nThey expire.\n"
    turns = Turns.of(text)

    assert turns.speaker_at(text.index("sign in")) == "Ana"
    assert turns.speaker_at(text.index("They expire")) == "Ben"
    assert Turns.of("No speaker here.").speaker_at(3) == ""


def test_the_speaker_of_a_cue_is_on_the_line_after_the_cue():
    text = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nAna: We sign in.\n"

    assert Turns.of(text).speaker_at(text.index("sign in")) == "Ana"


def test_a_section_names_the_speaker_of_a_quote_it_holds_and_no_other():
    text = "Ana: We sign in with tokens.\nBen: We sign in with tokens too.\n"
    split = text.index("Ben")
    turns = Turns.of(text)
    first = SectionVoice.of(text, 0, split, turns)
    second = SectionVoice.of(text, split, len(text), turns)

    assert first.speaker_of("We sign in with tokens") == "Ana"
    assert second.speaker_of("We sign in with tokens too") == "Ben"
    assert first.speaker_of("We sign in with tokens too") == ""


def test_a_section_locates_a_quote_it_holds_once_by_its_offsets_in_the_source():
    """Ben's quote is twice in the Source and once in his section."""
    text = "Ana: Tokens expire.\nBen: Tokens expire.\n"
    split = text.index("Ben")
    voice = SectionVoice.of(text, split, len(text), None)

    (span,) = voice.locate("Tokens expire") or ()

    assert text[span.start : span.end].startswith("Tokens expire")
    assert span.start > split
    assert voice.speaker_of("Tokens expire") == ""


def test_one_section_and_no_diagrams_keeps_one_assert_call():
    """A diagram that code does not model is one section, which can be large:
    the one call that ADK sends reads it."""
    text = {"label": "Map", "kind": "diagram", "start": 0, "end": 9, "input": "x"}

    assert (
        assert_section_calls({"drawn": [], "drawn_input": None, "texts": [text]}) == []
    )


def test_the_turns_of_each_transcript_are_read_once_for_all_its_sections():
    """The extract callback reads the turns of a long transcript once, so 60
    sections of it take well under a second."""
    text = "".join(f"Speaker {n % 7}: order {n:05d} ships.\n" for n in range(3000))
    size = len(text) // 60
    started = time.perf_counter()

    turns = Turns.of(text)
    voices = [SectionVoice.of(text, n * size, (n + 1) * size, turns) for n in range(60)]

    assert time.perf_counter() - started < 1
    assert all(voice.turns is turns for voice in voices)


def test_assert_makes_one_call_for_each_section_and_one_for_the_diagrams():
    """Ruling 3 of step c: a job of diagrams alone, or of one call, keeps its
    one call. The diagrams come first, as in the merge."""
    text = {"label": "Notes", "kind": "description", "start": 0, "end": 9, "input": "x"}
    drawn_only = {"drawn": ["Map"], "drawn_input": None, "texts": []}
    mixed = {"drawn": ["Map"], "drawn_input": "flowchart", "texts": [text] * 4}

    assert reserved_assert_calls(None) == 1
    assert reserved_assert_calls(drawn_only) == 1
    assert reserved_assert_calls({**mixed, "drawn": []}) == 4
    assert reserved_assert_calls({**mixed, "drawn": [], "texts": [text]}) == 1
    assert reserved_assert_calls(mixed) == 5
    assert assert_section_calls(mixed)[0]["kind"] == "diagram"
    assert assert_calls(FULL_FORMAT) == MAX_EXTRACT_SECTIONS + 1
    assert assert_calls(COMPACT_FORMAT) == 1


def test_the_widest_job_makes_150_calls_of_extract_and_assert():
    """The widest bound of the two nodes, which sets the retry capacity."""
    assert extract_calls(FULL_FORMAT) + assert_calls(FULL_FORMAT) == 150


def test_one_builder_gives_the_voice_of_each_section():
    """``section_voices`` is the voice of each section for the merge and the
    resolver: the turns of a transcript, no turns for a description, and
    ``None`` for a Source that the job does not hold."""
    texts = {"Call": "Ana: the API serves orders.\nDan: it does.", "Doc": "The API."}
    sections = [
        PlanSection("Call", "transcript", 0, 27),
        PlanSection("Doc", "description", 0, 8),
        PlanSection("Gone", "description", 0, 4),
    ]

    call, doc, gone = section_voices(sections, texts)

    assert call is not None and call.speaker_of("the API serves orders") == "Ana"
    assert doc is not None and doc.turns is None
    assert doc.locate("The API") is not None
    assert gone is None


def test_the_turns_of_a_transcript_are_read_once_for_all_its_sections(monkeypatch):
    """A job holds up to 60 sections, and all of them can be of one
    transcript. The test counts the reads of that transcript."""
    text = "Ana: the API serves orders.\n"
    read = []
    turns_of = Turns.of
    monkeypatch.setattr(Turns, "of", lambda text: read.append(text) or turns_of(text))

    voices = section_voices(
        [PlanSection("Call", "transcript", 0, len(text))] * MAX_EXTRACT_SECTIONS,
        {"Call": text},
    )

    assert read == [text]
    assert len(voices) == MAX_EXTRACT_SECTIONS
