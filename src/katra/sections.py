"""The sections of a job's text, and the plan of the calls of ``extract``
(#2804, ADR 0174).

The output of one ``extract`` call grows with the parts that its input
states. So code cuts the text of a large job into sections, ``extract`` reads
each section in its own call, and code merges the answers
(:mod:`katra.merge`). Code decides each cut, from the structure of the text.

**One call where it fits.** Where the text Sources of a job hold at most
:data:`SECTION_BYTES` together, and no diagram goes to the code path of
ADR 0173, ``extract`` makes one call.

**Else each text Source is cut**, and a section never spans two Sources:

1. Each ATX heading (``#`` to ``######``) starts a new piece.
2. A piece above :data:`SECTION_BYTES` is cut at its blank lines, into
   paragraphs. A transcript is cut only there, so a turn is never cut.
3. A paragraph above :data:`SECTION_BYTES` is cut at its sentence ends. A
   sentence is never cut.
4. Code packs whole pieces, in order, into a section until the next piece
   would pass :data:`SECTION_BYTES`.

A ``diagram`` Source that Mermaid's parser read goes to the code path of
ADR 0173. Each other ``diagram`` Source, a confirmed image reading or a
diagram that the parser refused, is one section and is never cut. The
answers Source goes to no call, because code reads it.

A job with more than :data:`MAX_EXTRACT_SECTIONS` sections is refused before
any model runs (:class:`~katra.prompt_bounds.SectionLimit`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from katra.diagram_model import (
    MAX_DIAGRAM_BATCHES,
    batches,
    drawn_parts,
    extracts_in_batches,
)
from katra.diagrams import DiagramReading, DiagramStructure
from katra.sources import ANSWERS_LABEL, Source, render_section, render_sources

__all__ = [
    "MAX_EXTRACT_SECTIONS",
    "SECTION_BYTES",
    "ExtractPlan",
    "Section",
    "extract_calls",
    "extract_plan",
    "plan_state",
    "sections_of",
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

_HEADING = re.compile(r"^#{1,6}(?:[ \t]|$)", re.MULTILINE)
_HEADING_LEVEL = re.compile(r"^(#{1,6})")
_BLANK_LINES = re.compile(r"\n[ \t]*\n")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def extract_calls(extraction_format: str | None) -> int:
    """The most calls of ``extract`` in the widest job on the transport
    ``extraction_format``: each diagram batch, each section and the join
    (22 + 60 + 1 = 83), or one call. Only the process-wide retry capacity
    and the instruction bytes of a graph read this bound; the admission of a
    job counts the calls of its own plan
    (:func:`~katra.prompt_bounds.check_sections`)."""
    if not extracts_in_batches(extraction_format):
        return 1
    return MAX_DIAGRAM_BATCHES + MAX_EXTRACT_SECTIONS + 1


@dataclass(frozen=True)
class Section:
    """One section of one text Source: the bytes ``start`` to ``end`` of its
    text, the ``number`` of the section in its Source of ``of``, and the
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

    ``drawn`` is the labels of the diagrams that code models (ADR 0173).
    ``whole`` is the text Sources that go to one call together, in a job
    whose text fits one call beside a diagram that code models. ``sections``
    is the sections of a job whose text does not fit one call. A job holds
    ``whole`` or ``sections``, never both. ``diagram_batches`` is the calls
    of the batches of the parts of ``drawn`` (ADR 0173).
    """

    drawn: tuple[str, ...]
    whole: tuple[Source, ...]
    sections: tuple[Section, ...]
    diagram_batches: int = 0

    def units(self) -> int:
        """The models that the merge reads: one for the diagrams, one for the
        whole text, and one for each section."""
        return bool(self.drawn) + bool(self.whole) + len(self.sections)

    def text_calls(self) -> int:
        """The calls of ``extract`` that read text."""
        return bool(self.whole) + len(self.sections)

    def joins(self) -> int:
        """The join calls: one where the merge reads two models or more."""
        return int(self.units() > 1)


def extract_plan(
    sources: Sequence[Source], readings: Mapping[str, DiagramReading]
) -> ExtractPlan | None:
    """The plan of the calls of ``extract`` on the ``full`` transport, or
    ``None`` for a job whose sources go to one call.

    **The one reader of "does a job take one call".** The admission counts
    the calls of the plan, and :func:`~katra.execution.seed_state` writes the
    plan for the model callback of ``extract``.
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
    if fits:
        return ExtractPlan(drawn, texts, (), calls)
    return ExtractPlan(
        drawn,
        (),
        tuple(section for source in texts for section in sections_of(source)),
        calls,
    )


def sections_of(source: Source) -> list[Section]:
    """The sections of one text Source, in order, by the rules of this
    module. A ``diagram`` Source is one section."""
    if source.kind == "diagram":
        spans = [(0, len(source.text))]
    else:
        spans = _packed(source.text, _pieces(source))
    return [
        Section(
            source,
            start,
            end,
            number,
            len(spans),
            _headings_above(source.text, start),
        )
        for number, (start, end) in enumerate(spans, start=1)
    ]


def plan_state(
    sources: Sequence[Source], readings: Mapping[str, DiagramReading]
) -> dict[str, Any] | None:
    """The plan of the calls of ``extract`` for ``sources``, as the model
    callback of ``extract`` reads it (:data:`~katra.graph.STATE_EXTRACT_PLAN`),
    or ``None`` for a job of one call. :func:`~katra.execution.seed_state`
    writes it.

    ``drawn`` is the labels of the diagrams that code models. ``texts`` is
    what each text call reads, in order: the ``label`` that code writes on
    each quote, or ``None`` for the whole text, which writes its own labels,
    and the ``input`` that the call reads in place of the job's sources.
    ``drawn_input`` is the diagrams that code models, rendered alone, which
    each diagram batch reads where the job holds text beside them: a diagram
    never reaches a text call, and no text reaches a diagram batch. A job of
    diagrams alone has none, and its batches read the job's sources.
    """
    plan = extract_plan(sources, readings)
    if plan is None:
        return None
    if plan.whole:
        texts: list[dict[str, str | None]] = [
            {"label": None, "input": render_sources(plan.whole, readings)}
        ]
    else:
        texts = [
            {"label": section.source.label, "input": section.rendered(readings)}
            for section in plan.sections
        ]
    drawn = [source for source in sources if source.label in plan.drawn]
    return {
        "drawn": list(plan.drawn),
        "drawn_input": render_sources(drawn, readings) if texts and drawn else None,
        "texts": texts,
    }


def _pieces(source: Source) -> Iterator[tuple[int, int]]:
    """The spans of ``source`` that a section never cuts, in order."""
    text = source.text
    starts = [match.start() for match in _HEADING.finditer(text)]
    bounds = sorted({0, *starts, len(text)})
    for start, end in pairwise(bounds):
        if _size(text, start, end) <= SECTION_BYTES:
            yield from _stripped(text, start, end)
            continue
        for para_start, para_end in _split(text, start, end, _BLANK_LINES):
            if (
                source.kind == "transcript"
                or _size(text, para_start, para_end) <= SECTION_BYTES
            ):
                yield para_start, para_end
            else:
                yield from _split(text, para_start, para_end, _SENTENCE_END)


def _packed(text: str, pieces: Iterator[tuple[int, int]]) -> list[tuple[int, int]]:
    """The sections that hold ``pieces``: each piece in one section, and
    each section as many whole pieces, in order, as fit in
    :data:`SECTION_BYTES`. A piece above the size is a section of its own."""
    spans: list[tuple[int, int]] = []
    for start, end in pieces:
        if spans and _size(text, spans[-1][0], end) <= SECTION_BYTES:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    return spans


def _split(
    text: str, start: int, end: int, separator: re.Pattern[str]
) -> Iterator[tuple[int, int]]:
    """The spans of ``text[start:end]`` between the matches of
    ``separator``, each with no white space at its ends, and none empty."""
    at = start
    for match in separator.finditer(text, start, end):
        yield from _stripped(text, at, match.start())
        at = match.end()
    yield from _stripped(text, at, end)


def _stripped(text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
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


def _headings_above(text: str, start: int) -> tuple[str, ...]:
    """The heading lines above ``start`` that enclose it: for each level, the
    last heading of that level before ``start``, under no later heading of a
    higher level. A heading that starts at ``start`` is in the section."""
    enclosing: dict[int, str] = {}
    for match in _HEADING.finditer(text, 0, start):
        if match.start() == start:
            break
        line_end = text.find("\n", match.start())
        line = text[match.start() : line_end if line_end != -1 else len(text)]
        level_match = _HEADING_LEVEL.match(line)
        level = len(level_match.group(1)) if level_match else 1
        enclosing = {k: v for k, v in enclosing.items() if k < level}
        enclosing[level] = line.strip()
    return tuple(enclosing[level] for level in sorted(enclosing))
