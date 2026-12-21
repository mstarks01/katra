"""The sections of a job's text, and the plan of the calls of ``extract``
(#2804, ADR 0174).

The output of one ``extract`` call grows with the parts that its input
states. So code cuts the text of a large job into sections, ``extract`` reads
each section in its own call, and code merges the answers
(:mod:`katra.merge`). Code decides each cut, from the structure of the text.

**One call where it fits.** The text Sources of a job are each Source
except the answers Source and the diagrams that go to the code path of
ADR 0173, so a refused diagram and a confirmed image reading are text
Sources. Where the text Sources hold at most :data:`SECTION_BYTES` together,
and no diagram goes to the code path of ADR 0173, ``extract`` makes one call
(:func:`extract_plan`).

**Else each text Source is cut**, and a section never spans two Sources, so
each section carries the label of its Source. A section holds at most
:data:`SECTION_BYTES`. Code cuts a piece above the bound at the first of
these that gives pieces, in order:

1. an ATX heading (``#`` to ``######``) outside a code fence;
2. a blank line;
3. a line break, which is also where one turn of a transcript ends, because
   a turn starts a line with its speaker;
4. a sentence end, but not after a common abbreviation
   (:data:`ABBREVIATIONS`);
5. white space;
6. a byte, at the end of the last UTF-8 character that fits.

No cut falls inside a code fence, unless the fence alone is above the bound.
Code packs whole pieces, in order, into a section until the next piece
would pass the bound.

A transcript is cut at a line break only before a line that starts a
speaker turn, so a wrapped turn is not cut there.

A ``diagram`` Source that Mermaid's parser read goes to the code path of
ADR 0173. Each other ``diagram`` Source, a confirmed image reading or a
diagram that the parser refused, is one section and is never cut, so it can
hold more than :data:`SECTION_BYTES` (ruling 8 of #2804). The
answers Source goes to no call, because code reads it.

A job with more than :data:`MAX_EXTRACT_SECTIONS` sections is refused before
any model runs (:class:`~katra.prompt_bounds.SectionLimit`), and a job whose
description and transcript Sources hold more than :data:`MAX_TEXT_BYTES`
together is refused before the split (:func:`text_bytes`), because the split
cuts only those Sources.
"""

from __future__ import annotations

import bisect
import re
import sys
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Literal, NamedTuple, TypedDict, get_args

from katra import grounding
from katra.compact import ExtractionFormat
from katra.diagram_model import (
    MAX_DIAGRAM_BATCHES,
    batches,
    drawn_parts,
    extracts_in_batches,
)
from katra.diagrams import DiagramReading, DiagramStructure
from katra.grounding import (
    IndexedSource,
    ambiguous_quote,
    fragments,
    index_source,
    locate_quote,
)
from katra.sources import (
    ANSWERS_LABEL,
    Source,
    SourceKind,
    render_section,
    render_sources,
)

__all__ = [
    "ABBREVIATIONS",
    "MAX_EXTRACT_SECTIONS",
    "MAX_SECTION_REASKS",
    "MAX_TEXT_BYTES",
    "SECTION_BYTES",
    "ExtractPlan",
    "PlanSection",
    "PlanState",
    "Section",
    "SectionCall",
    "SectionVoice",
    "Turns",
    "assert_calls",
    "assert_section_calls",
    "extract_calls",
    "extract_phases",
    "extract_plan",
    "plan_sections",
    "plan_state",
    "reserved_assert_calls",
    "reserved_calls",
    "section_voices",
    "sections_of",
    "text_bytes",
]

#: The most bytes of one section. At the worst measured rate of output for
#: each byte of input (9.66 tokens on ``gemini-3.8-flash``, thinking
#: included), a section of 2,048 bytes needs about 19.8k output tokens, which
#: is 40% of 49,152. A model that does not think needs at most about 8.0k,
#: which is 49% of 16,384. Both stay under the 75% share of the WARNING of
#: :meth:`~katra.retry.RetryPolicy.log_answer` (#2804).
SECTION_BYTES = 2048

#: The most sections of one job. The reservation counts one ``extract`` call
#: for each section.
MAX_EXTRACT_SECTIONS = 60

#: The most bytes of the description and transcript Sources of one job on
#: the path of sections:
#: as many as :data:`MAX_EXTRACT_SECTIONS` full sections hold. A cheap check
#: refuses a larger job before the split.
MAX_TEXT_BYTES = MAX_EXTRACT_SECTIONS * SECTION_BYTES

#: The most re-asks of section calls in one job. A section answer that gives
#: no model gets one re-ask, while the job has re-asks left.
MAX_SECTION_REASKS = 6


def extract_phases(diagram_batches: int, sections: int) -> tuple[int, int, int]:
    """The most calls of each phase of ``extract`` for a job of
    ``diagram_batches`` and ``sections``, in the order they run: each batch
    and each section, in parallel; the re-asks of the sections, at most
    :data:`MAX_SECTION_REASKS`; and one join for a job with text.

    :func:`reserved_calls` counts them, and the deadline counts the waves of
    each phase (:func:`~katra.job_deadline.plan_waves`).
    """
    return (
        diagram_batches + sections,
        min(MAX_SECTION_REASKS, sections),
        int(sections > 0),
    )


def reserved_calls(diagram_batches: int, sections: int) -> int:
    """The most calls of ``extract`` for a job of ``diagram_batches`` and
    ``sections``: each call of :func:`extract_phases`.

    The admission reserves them
    (:func:`~katra.prompt_bounds.check_sections`), and :func:`extract_calls`
    gives the widest job through this function.
    """
    return sum(extract_phases(diagram_batches, sections))


#: The abbreviations after which a full stop ends no sentence.
Abbreviation = Literal["e.g.", "i.e.", "dr.", "mr.", "ms.", "etc.", "vs."]
ABBREVIATIONS: frozenset[Abbreviation] = frozenset(get_args(Abbreviation))

_HEADING = re.compile(r"^(#{1,6})(?:[ \t]|$)", re.MULTILINE)
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})", re.MULTILINE)
_BLANK_LINES = re.compile(r"\n[ \t]*\n")
_LINE_BREAK = re.compile(r"\n")
#: A time stamp before a speaker, as an export writes it: ``[hh:mm:ss]`` or
#: ``hh:mm:ss``, with an optional fraction of a second.
_STAMP = r"\[?\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?\]?[ \t]+"
#: A line break before a line that starts a speaker turn: an optional time
#: stamp, then a name of at most 60 characters, a colon and a space; or a
#: line break before a cue line of WebVTT (``00:00:01.000 --> ...``). A
#: transcript is cut only there.
_CUE = r"\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}[ \t]+-->"
#: The name of a speaker at the start of a turn: at most 60 characters.
_NAME = r"[^\s:\[\d][^\n:]{0,59}"
_TURN_BREAK = re.compile(rf"\n(?=(?:{_STAMP})?{_NAME}:[ \t]|{_CUE})")
#: A WebVTT cue line, whose turn starts at the cue and not at the line after.
_CUE_LINE = re.compile(_CUE)
#: The speaker at the start of a turn's line, after an optional time stamp.
_SPEAKER = re.compile(rf"(?:{_STAMP})?({_NAME}):[ \t]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_WHITE_SPACE = re.compile(r"\s+")
#: The punctuation before the first letter or digit of a word.
_OPENING = re.compile(r"^[^\w]+")

#: The separators of the cut, in the order that code tries them, after the
#: headings and before the byte cut.
_SEPARATORS = (_BLANK_LINES, _LINE_BREAK, _SENTENCE_END, _WHITE_SPACE)
#: The separators of a transcript: a line break counts only before a turn,
#: so a wrapped turn is not cut at its line breaks.
_TRANSCRIPT_SEPARATORS = (_BLANK_LINES, _TURN_BREAK, _SENTENCE_END, _WHITE_SPACE)

Span = tuple[int, int]


class SectionCall(TypedDict):
    """One call of a plan that reads a section, or the diagrams that code
    models: the ``label`` and the ``kind`` of its Source, or ``None`` and
    ``diagram`` for the diagrams, the offsets ``start`` to ``end`` of its
    section in that Source, and the ``input`` that it reads."""

    label: str | None
    kind: SourceKind
    start: int
    end: int
    input: str


class TextCall(TypedDict):
    """One text call of a plan: a :class:`SectionCall` of one section, which
    always has the label of its Source."""

    label: str
    kind: SourceKind
    start: int
    end: int
    input: str


class PlanState(TypedDict):
    """The plan of the calls of ``extract`` as the session state holds it
    (:func:`plan_state`)."""

    drawn: list[str]
    drawn_input: str | None
    texts: list[TextCall]
    diagram_batches: int


class PlanSection(NamedTuple):
    """The Source ``label`` and ``kind`` of one section of a plan, and its
    offsets ``start`` to ``end`` in that Source."""

    label: str
    kind: SourceKind
    start: int
    end: int


def assert_section_calls(plan: PlanState | None) -> list[SectionCall | TextCall]:
    """The calls of ``assert`` for the job of ``plan``, in the order of the
    units of the merge: the diagrams that code models first, then each text
    call of the plan (step c of #2804). A job with no text call has none, and
    makes the one call that ADK sends, and so does a job of one text call
    and no diagrams.

    The call of the diagrams reads ``drawn_input``, which a plan of diagrams
    and text always holds.
    """
    if plan is None or not plan["texts"]:
        return []
    if len(plan["texts"]) == 1 and not plan["drawn"]:
        # One section alone, such as a diagram that code does not model:
        # the one call that ADK sends reads it.
        return []
    drawn: list[SectionCall | TextCall] = (
        [
            SectionCall(
                label=None,
                kind="diagram",
                start=0,
                end=0,
                input=plan["drawn_input"] or "",
            )
        ]
        if plan["drawn"]
        else []
    )
    return [*drawn, *plan["texts"]]


def plan_sections(calls: Iterable[Mapping[str, Any]]) -> list[PlanSection]:
    """The section of each of ``calls`` that reads one, which a span that
    names a section must name (:func:`~katra.assertions.catalog_issues`):
    each text call of a plan (:data:`TextCall`), or each call of ``assert``
    but the call of the diagrams, whose label is ``None``.

    **The one reader of a job's sections.** The resolver reads its section
    calls through it, ``prepare`` the plan of a held record, and the merge
    the voices of its sections.
    """
    return [
        PlanSection(call["label"], call["kind"], call["start"], call["end"])
        for call in calls
        if call["label"] is not None
    ]


def section_voices(
    sections: Sequence[PlanSection], texts: Mapping[str, str]
) -> list[SectionVoice | None]:
    """The voice of each of ``sections``, with the turns of each transcript
    read once, or ``None`` for a section of a Source that ``texts`` does not
    hold.

    The merge reads it for the speaker of a member, and the resolver for
    the span of a row of a section call.
    """
    turns = {
        section.label: Turns.of(texts[section.label])
        for section in sections
        if section.kind == "transcript" and section.label in texts
    }
    return [
        None
        if section.label not in texts
        else SectionVoice.of(
            texts[section.label], section.start, section.end, turns.get(section.label)
        )
        for section in sections
    ]


def reserved_assert_calls(plan: PlanState | None) -> int:
    """The most calls of ``assert`` for the job of ``plan``: one for each
    call of :func:`assert_section_calls`, or one call.

    The admission reserves this count, the callback of ``assert`` makes the
    calls it counts, and :func:`assert_calls` gives the widest job through
    it.
    """
    return len(assert_section_calls(plan)) or 1


def assert_calls(extraction_format: ExtractionFormat | None) -> int:
    """The most calls of ``assert`` in the widest job on the transport
    ``extraction_format``: 60 sections and the diagrams (61), or one call."""
    if not extracts_in_batches(extraction_format):
        return 1
    section = TextCall(label="", kind="description", start=0, end=0, input="")
    widest = PlanState(
        drawn=["diagram"],
        drawn_input="",
        texts=[section] * MAX_EXTRACT_SECTIONS,
        diagram_batches=0,
    )
    return reserved_assert_calls(widest)


def extract_calls(extraction_format: ExtractionFormat | None) -> int:
    """The most calls of ``extract`` in the widest job on the transport
    ``extraction_format``: each diagram batch, each section, the join and the
    re-asks (22 + 60 + 1 + 6 = 89), or one call. Only the process-wide retry
    capacity and the instruction bytes of a graph read this bound; the
    admission of a job counts the calls of its own plan
    (:func:`~katra.prompt_bounds.check_sections`)."""
    if not extracts_in_batches(extraction_format):
        return 1
    return reserved_calls(MAX_DIAGRAM_BATCHES, MAX_EXTRACT_SECTIONS)


@dataclass(frozen=True)
class Section:
    """One section of one text Source: the characters ``start`` to ``end``
    of its text, the ``number`` of the section in its Source of ``of``, and the
    heading lines above the section that it does not hold."""

    source: Source
    start: int
    end: int
    number: int
    of: int
    headings: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        """The words of the section, as the Source holds them."""
        return self.source.text[self.start : self.end]

    def rendered(self, readings: Mapping[str, DiagramReading]) -> str:
        """The section as its call reads it in place of the job's sources."""
        return render_section(
            self.source, self.text, self.number, self.of, self.headings, readings
        )


@dataclass(frozen=True)
class ExtractPlan:
    """The calls of ``extract`` for a job that does not take one call.

    ``drawn`` is the labels of the diagrams that code models (ADR 0173), and
    ``diagram_batches`` the calls of the batches of their parts.
    ``sections`` is the sections of the text Sources, each with the label of
    its Source.
    """

    drawn: tuple[str, ...]
    sections: tuple[Section, ...]
    diagram_batches: int = 0


def extract_plan(
    sources: Sequence[Source], readings: Mapping[str, DiagramReading]
) -> ExtractPlan | None:
    """The plan of the calls of ``extract`` on the ``full`` transport, or
    ``None`` for a job whose sources go to one call.

    **The one reader of "does a job take one call".**
    :func:`~katra.execution.seed_state` writes the plan for the model
    callback of ``extract`` (:func:`plan_state`), and the admission counts
    the calls of that plan.
    """
    drawn = tuple(
        source.label
        for source in sources
        if source.kind == "diagram"
        and source.reading is None
        and isinstance(readings.get(source.label), DiagramStructure)
    )
    texts = tuple(
        source
        for source in sources
        if source.label != ANSWERS_LABEL and source.label not in drawn
    )
    fits = sum(len(source.text.encode()) for source in texts) <= SECTION_BYTES
    if not drawn and fits:
        return None
    structures = {label: readings[label] for label in drawn}
    calls = len(batches(drawn_parts(structures))) if drawn else 0  # type: ignore[arg-type]
    return ExtractPlan(
        drawn,
        tuple(section for source in texts for section in sections_of(source)),
        calls,
    )


def text_bytes(sources: Sequence[Source]) -> int:
    """The bytes of the description and transcript Sources of a job, which
    the cheap check of the admission reads before the split."""
    return sum(
        len(source.text.encode())
        for source in sources
        if source.kind in ("description", "transcript")
    )


def sections_of(source: Source) -> list[Section]:
    """The sections of one text Source, in order, by the rules of this
    module. A ``diagram`` Source is one section."""
    text = source.text
    if source.kind == "diagram":
        spans = [(0, len(text))]
        headings: list[tuple[str, ...]] = [()]
    else:
        fences = _fences(text)
        heads = _headings(text, fences)
        separators = (
            _TRANSCRIPT_SEPARATORS if source.kind == "transcript" else _SEPARATORS
        )
        spans = _packed(text, _pieces(text, fences, heads, separators))
        headings = _headings_above(heads, [start for start, _ in spans])
    return [
        Section(source, start, end, number, len(spans), above)
        for number, ((start, end), above) in enumerate(
            zip(spans, headings, strict=True), start=1
        )
    ]


def plan_state(
    sources: Sequence[Source], readings: Mapping[str, DiagramReading]
) -> PlanState | None:
    """The plan of the calls of ``extract`` for ``sources``, as the model
    callback of ``extract`` and the admission read it
    (:data:`~katra.graph.STATE_EXTRACT_PLAN`), or ``None`` for a job of one
    call. :func:`~katra.execution.seed_state` writes it.

    ``drawn`` is the labels of the diagrams that code models, and
    ``diagram_batches`` the calls of their batches. ``texts`` is what each
    text call reads, in order: the ``label`` of its Source, which code writes
    on each quote, and the ``input`` that the call reads in place of the
    job's sources. ``drawn_input`` is the diagrams that code models, rendered
    alone, which each diagram batch reads where the job holds text beside
    them: a diagram never reaches a text call, and no text reaches a diagram
    batch. A job of diagrams alone has none, and its batches read the job's
    sources.
    """
    plan = extract_plan(sources, readings)
    if plan is None:
        return None
    texts = [
        TextCall(
            label=section.source.label,
            kind=section.source.kind,
            start=section.start,
            end=section.end,
            input=section.rendered(readings),
        )
        for section in plan.sections
    ]
    drawn = [source for source in sources if source.label in plan.drawn]
    return PlanState(
        drawn=list(plan.drawn),
        drawn_input=render_sources(drawn, readings) if texts and drawn else None,
        texts=texts,
        diagram_batches=plan.diagram_batches,
    )


def _fences(text: str) -> list[Span]:
    """The span of each code fence of ``text``, from its opening line to the
    end of its closing line, or to the end of the text where none closes."""
    fences: list[Span] = []
    at = 0
    while (opening := _FENCE.search(text, at)) is not None:
        marker = opening.group(1)
        line_end = text.find("\n", opening.end())
        if line_end == -1:
            fences.append((opening.start(), len(text)))
            break
        closing = re.compile(
            rf"^[ \t]{{0,3}}{re.escape(marker[0])}{{{len(marker)},}}[ \t]*$",
            re.MULTILINE,
        ).search(text, line_end + 1)
        end = len(text) if closing is None else closing.end()
        fences.append((opening.start(), end))
        at = end
    return fences


def _inside(position: int, fences: Sequence[Span]) -> Span | None:
    """The fence that holds ``position`` within its text, or ``None``."""
    index = bisect_right(fences, (position, sys.maxsize)) - 1
    if index >= 0 and fences[index][0] < position < fences[index][1]:
        return fences[index]
    return None


def _headings(text: str, fences: Sequence[Span]) -> list[tuple[int, int, str]]:
    """The start, the level and the line of each ATX heading of ``text``
    outside a code fence, in order."""
    heads = []
    for match in _HEADING.finditer(text):
        if _inside(match.start(), fences):
            continue
        line_end = text.find("\n", match.start())
        line = text[match.start() : line_end if line_end != -1 else len(text)]
        heads.append((match.start(), len(match.group(1)), line.strip()))
    return heads


def _pieces(
    text: str,
    fences: Sequence[Span],
    heads: Sequence[tuple[int, int, str]],
    separators: Sequence[re.Pattern[str]],
) -> Iterator[Span]:
    """The pieces of ``text`` in order, each at most :data:`SECTION_BYTES`:
    each piece between two headings, cut by :func:`_fit` where it is above
    the bound."""
    bounds = sorted({0, *(start for start, _, _ in heads), len(text)})
    for start, end in pairwise(bounds):
        for span in _stripped(text, start, end):
            yield from _fit(text, span, fences, separators, 0)


def _fit(
    text: str,
    span: Span,
    fences: Sequence[Span],
    separators: Sequence[re.Pattern[str]],
    level: int,
) -> Iterator[Span]:
    """``span`` as pieces of at most :data:`SECTION_BYTES`, cut at the
    separator of ``level`` and then at each later one, and last by bytes."""
    start, end = span
    if _size(text, start, end) <= SECTION_BYTES:
        yield span
        return
    if level == len(separators):
        yield from _byte_cut(text, start, end)
        return
    whole_fence = _inside(start + 1, fences)
    within = (
        whole_fence is not None and whole_fence[0] <= start and end <= whole_fence[1]
    )
    pieces = list(_split(text, start, end, separators[level], fences, within))
    if pieces == [span]:
        yield from _fit(text, span, fences, separators, level + 1)
        return
    for piece in pieces:
        yield from _fit(text, piece, fences, separators, level + 1)


def _split(
    text: str,
    start: int,
    end: int,
    separator: re.Pattern[str],
    fences: Sequence[Span],
    within: bool,
) -> Iterator[Span]:
    """The spans of ``text[start:end]`` between the matches of
    ``separator``, each with no white space at its ends, and none empty.
    A match inside a code fence is no cut, unless the span is in one fence
    (``within``), and a full stop after an abbreviation ends no sentence."""
    at = start
    for match in separator.finditer(text, start, end):
        if not within and _inside(match.start(), fences):
            continue
        if separator is _SENTENCE_END and _abbreviated(text, match.start()):
            continue
        if separator is _TURN_BREAK and _after_cue(text, match.start()):
            continue
        yield from _stripped(text, at, match.start())
        at = match.end()
    yield from _stripped(text, at, end)


@dataclass(frozen=True)
class Turns:
    """The turns of one transcript: where each starts, and who speaks it.

    **Who spoke a quote.** In a transcript Source, the speaker of a quote is
    the speaker of the turn that holds it: the name at
    the start of the turn, after a time stamp, or on the line after a WebVTT
    cue. Turns start where :data:`_TURN_BREAK` cuts a transcript, so the cut
    and the speaker read one rule. The merge reads it for an attribute, and
    the resolver for an assertion. A speaker that a model writes is data, and
    no rule reads it.
    """

    starts: tuple[int, ...]
    speakers: tuple[str, ...]

    @classmethod
    def of(cls, text: str) -> Turns:
        """The turns of ``text``, read once."""
        starts = [0, *(match.start() + 1 for match in _TURN_BREAK.finditer(text))]
        return cls(tuple(starts), tuple(_speaker(text, start) for start in starts))

    def speaker_at(self, position: int) -> str:
        """The speaker of the turn that holds ``position``, or ``""`` where
        the turn names none."""
        return self.speakers[bisect.bisect_right(self.starts, position) - 1]


def _speaker(text: str, start: int) -> str:
    """The name at the start of the turn that starts at ``start``, or ``""``."""
    line_end = text.find("\n", start)
    if _CUE_LINE.match(text, start) is not None and line_end != -1:
        start = line_end + 1
    named = _SPEAKER.match(text, start)
    return named.group(1).strip() if named else ""


@dataclass(frozen=True)
class SectionVoice:
    """One section of a Source as code reads its quotes: where it sits, the
    turns of the Source where it is a transcript, and the section's text
    folded once.

    **The one locator of a quote in a section.** The merge reads it for the
    speaker of a member, and the resolver for the span of a row of a section
    call, so the two agree.
    """

    turns: Turns | None
    start: int
    end: int
    indexed: IndexedSource | None

    @classmethod
    def of(cls, text: str, start: int, end: int, turns: Turns | None) -> SectionVoice:
        """The section ``start`` to ``end`` of ``text``, with the ``turns``
        of ``text`` where it is a transcript, which a caller reads once for
        each Source."""
        return cls(turns, start, end, index_source(text[start:end]))

    def locate(self, quote: str) -> tuple[grounding.Span, ...] | None:
        """Where ``quote`` sits in the Source, by its offsets there, where
        this section holds it exactly once; else ``None``. The matcher is the
        one of every span (:func:`~katra.grounding.locate_quote`)."""
        if self.indexed is None:
            return None
        located = locate_quote(quote, self.indexed)
        if located is None or any(
            ambiguous_quote(fragment, self.indexed.haystack)
            for fragment in fragments(quote)
        ):
            return None
        return tuple(
            grounding.Span(self.start + span.start, self.start + span.end)
            for span in located
        )

    def speaker_of(self, quote: str) -> str:
        """The speaker of ``quote`` where this section of a transcript holds
        it once, or ``""``."""
        located = self.locate(quote)
        if located is None or self.turns is None:
            return ""
        return self.turns.speaker_at(located[0].start)


def _after_cue(text: str, position: int) -> bool:
    """Whether the line that ends at ``position`` is a WebVTT cue line, so
    the line after it is the text of that cue's turn."""
    line_start = text.rfind("\n", 0, position) + 1
    return _CUE_LINE.match(text, line_start, position) is not None


def _abbreviated(text: str, position: int) -> bool:
    """Whether the word that ends at ``position`` is an abbreviation, less
    the punctuation that opens it, as in "(e.g."."""
    begin = position
    while begin > 0 and not text[begin - 1].isspace():
        begin -= 1
    return _OPENING.sub("", text[begin:position]).lower() in ABBREVIATIONS


def _byte_cut(text: str, start: int, end: int) -> Iterator[Span]:
    """``text[start:end]`` in spans of at most :data:`SECTION_BYTES` bytes,
    each cut at the end of the last UTF-8 character that fits. Where the
    next character is a combining mark, the cut moves back to the last base
    character of the window, so that the mark stays with its base; a window
    with no base but its first character is cut where it is full. One pass,
    with a running count of bytes."""
    at = start
    held = 0
    base, since_base = start, 0
    for position in range(start, end):
        character = text[position]
        size = len(character.encode())
        if held + size > SECTION_BYTES:
            if not unicodedata.combining(character) or base <= at:
                cut, held = position, 0
            else:
                cut, held = base, since_base
            yield at, cut
            at = cut
        if not unicodedata.combining(character):
            base, since_base = position, 0
        held += size
        since_base += size
    if at < end:
        yield at, end


def _packed(text: str, pieces: Iterator[Span]) -> list[Span]:
    """The sections that hold ``pieces``: each piece in one section, and
    each section as many whole pieces, in order, as fit in
    :data:`SECTION_BYTES`."""
    spans: list[Span] = []
    for start, end in pieces:
        if spans and _size(text, spans[-1][0], end) <= SECTION_BYTES:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    return spans


def _stripped(text: str, start: int, end: int) -> Iterator[Span]:
    """The span ``text[start:end]`` with no white space at its ends, or
    nothing where it holds only white space."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if start < end:
        yield start, end


def _size(text: str, start: int, end: int) -> int:
    """The bytes of ``text[start:end]`` in UTF-8."""
    return len(text[start:end].encode())


def _headings_above(
    heads: Sequence[tuple[int, int, str]], starts: Sequence[int]
) -> list[tuple[str, ...]]:
    """The heading lines above each of ``starts`` that enclose it, in one
    pass: for each level, the last heading of that level before the start,
    under no later heading of a higher level. A heading that starts at a
    start is in its section."""
    above = []
    enclosing: dict[int, str] = {}
    at = 0
    for start in starts:
        while at < len(heads) and heads[at][0] < start:
            _, level, line = heads[at]
            enclosing = {k: v for k, v in enclosing.items() if k < level}
            enclosing[level] = line
            at += 1
        above.append(tuple(enclosing[level] for level in sorted(enclosing)))
    return above
