"""The reading eval set: diagram images, their answers, and the score of a reading.

``evals/readings/<NN>-<slug>/`` holds one image and an ``entry.json``. The
entry states the kind of the image, from :data:`ReadingKind`, and the answer:
a development case ID, whose blessed ``model.json`` is the answer, or a
``model.json`` beside the image. :func:`load_readings` reads each entry and
records the digests of the image and of the answer model that it read.

**A score reads a reading as a System Model.** :func:`reading_model` converts
a typed DFD to the System Model shape, and builds each Element ID through
:func:`~katra.system_model.derive_element_id`, the one deriver of an
Element ID from a name. Then
:func:`~evals.harness.alignment.align_models` pairs the answer with the
reading, as it pairs a blessed model with an extraction, and
:func:`score_reading` counts:

- the answer's elements that the reading found, under any type;
- the answer's data flows that the reading found by their endpoints;
- the answer's trust boundary crossings that the reading also crosses;
- the type and the zone of each found element, as right, wrong or
  ``unknown``. A reading that states no type or no zone is ``unknown``, never
  wrong.

A corpus case answer also gets :func:`~evals.harness.modes.score_extraction`,
the extraction mode's strict figures, beside the reading figures.

**The gate is declared before any run** (:data:`READING_GATE`). A run of the
set needs the ``read_image`` node and a paid amount from the owner, so no
figure here is measured yet.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from evals.harness.alignment import (
    Alignment,
    align_models,
    element_type,
    retyped,
)
from evals.harness.modes import ExtractionResult, ExtractionScore, score_extraction
from evals.harness.rates import ratio, shown_figure
from evals.harness.reference import (
    ElementAlias,
    GoldenCase,
    case_ids,
    load_case,
    load_model_file,
    read_digest,
    refuse_holdout,
)
from katra.analysis import crossings_by_flow
from katra.parsing import Sha256Hex
from katra.readings import NAME_MAX_CHARS, ElementType, ImageRead, TypedDfd, flatten
from katra.system_model import (
    UNKNOWN,
    DataFlow,
    DataStore,
    Element,
    ExternalEntity,
    Process,
    SystemModel,
    TrustBoundary,
    ZonedElement,
    derive_element_id,
    normalize_name,
    read_control,
)
from katra.validation import READING_ARROWS, runs_either_way

EVALS = Path(__file__).resolve().parents[1]
CORPUS = EVALS / "corpus"
READINGS = EVALS / "readings"

#: What an image of the set is: a diagram tool's export, a screenshot of one,
#: a photo of a whiteboard, or a network diagram.
ReadingKind = Literal["export", "screenshot", "whiteboard", "network"]
#: The kinds whose images the gate reads, where the answer is a corpus case.
GatedKind = Literal["export", "screenshot"]
GATED_KINDS: frozenset[GatedKind] = frozenset(get_args(GatedKind))

#: The file of an entry's answer, where the answer is no corpus case.
ANSWER_FILE = "model.json"
ENTRY_FILE = "entry.json"
#: The name of an entry's image, before its suffix. The decoder reads the
#: format from the bytes, so the suffix decides nothing.
IMAGE_STEM = "image"
#: The name of an entry folder: ``<NN>-<slug>``.
ENTRY_DIR = r"^[0-9]{2}-[a-z0-9]+(-[a-z0-9]+)*$"

#: How a reading states one fact of a found element.
Agreement = Literal["right", "wrong", "unknown"]


class ReadingSetError(ValueError):
    """An entry of the reading eval set that does not load."""


class ReadingEntry(BaseModel):
    """``entry.json``: the kind of the image, and the development case that is its
    answer, or none where a ``model.json`` beside the image is the answer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ReadingKind
    case: str | None = Field(default=None, pattern=ENTRY_DIR)
    #: The SHA-256 of the model that the image shows, where code drew the
    #: image (``evals/build_reading_exports.py``). The loader refuses the
    #: entry when the answer's digest differs, because the image then shows
    #: another model.
    drawn_sha256: Sha256Hex | None = None


@dataclass(frozen=True)
class ReadingCase:
    """One loaded entry: its image, and the answer model with the digest of
    the file that the loader read it from."""

    name: str
    kind: ReadingKind
    image: Path
    image_sha256: str
    answer: SystemModel
    answer_sha256: str
    #: The corpus case of the answer, or ``None`` for a ``model.json`` answer.
    case: GoldenCase | None

    @property
    def aliases(self) -> Sequence[ElementAlias]:
        """The names a reader ruled supported for the answer's elements."""
        return () if self.case is None else self.case.meta.aliases

    @property
    def gated(self) -> bool:
        """Whether the gate reads this entry: an ``export`` or a
        ``screenshot`` of a corpus case."""
        return self.kind in GATED_KINDS and self.case is not None


def _image(entry_dir: Path) -> Path:
    """The one image of an entry folder."""
    images = [path for path in entry_dir.iterdir() if path.stem == IMAGE_STEM]
    if len(images) != 1 or not images[0].is_file():
        raise ReadingSetError(
            f"{entry_dir.name}: holds {len(images)} images; an entry holds one"
            f" file {IMAGE_STEM}.<suffix>"
        )
    return images[0]


def load_reading(entry_dir: Path, corpus_dir: Path) -> ReadingCase:
    """Load one entry folder, or raise :class:`ReadingSetError`."""
    if not re.fullmatch(ENTRY_DIR, entry_dir.name):
        raise ReadingSetError(f"{entry_dir.name}: an entry folder is <NN>-<slug>")
    try:
        entry = ReadingEntry.model_validate_json(
            (entry_dir / ENTRY_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValidationError) as error:
        raise ReadingSetError(f"{entry_dir.name}: {ENTRY_FILE}: {error}") from error
    image = _image(entry_dir)
    beside = entry_dir / ANSWER_FILE
    if entry.case is None:
        if not beside.is_file():
            raise ReadingSetError(
                f"{entry_dir.name}: names no case and holds no {ANSWER_FILE}"
            )
        case = None
        answer_file = beside
        # An answer is reference data, as a blessed model is.
        answer = load_model_file(answer_file, archived=True)
    else:
        if beside.exists():
            raise ReadingSetError(
                f"{entry_dir.name}: names the case {entry.case} and holds a"
                f" {ANSWER_FILE}; an entry has one answer"
            )
        if entry.case not in case_ids(corpus_dir):
            raise ReadingSetError(f"{entry_dir.name}: no corpus case {entry.case}")
        # No diagnosis reads a holdout case, and a score of a reading is one.
        refuse_holdout(entry.case, corpus_dir)
        case = load_case(corpus_dir / entry.case)
        answer_file = corpus_dir / entry.case / ANSWER_FILE
        answer = case.model
    answer_sha256 = read_digest(answer_file)
    if entry.drawn_sha256 not in (None, answer_sha256):
        raise ReadingSetError(
            f"{entry_dir.name}: the image shows another model than the answer;"
            " run 'python evals/build_reading_exports.py' to draw it again"
        )
    return ReadingCase(
        name=entry_dir.name,
        kind=entry.kind,
        image=image,
        image_sha256=read_digest(image),
        answer=answer,
        answer_sha256=answer_sha256,
        case=case,
    )


def load_readings(
    readings_dir: Path = READINGS, corpus_dir: Path = CORPUS
) -> tuple[ReadingCase, ...]:
    """Every entry of the set, in the order of its folder names."""
    return tuple(
        load_reading(entry_dir, corpus_dir)
        for entry_dir in sorted(readings_dir.iterdir())
        if entry_dir.is_dir()
    )


@dataclass(frozen=True)
class ConvertedReading:
    """A reading in the System Model shape, with what that shape cannot hold.

    A System Model has no element of no type, and no data flow of two
    directions or none, so the conversion lists those beside the model.
    """

    model: SystemModel
    #: The IDs of the elements whose reading type is ``unknown``. The model
    #: holds each one as a process.
    unknown_types: frozenset[str]
    #: The IDs of the data flows that the reading draws two ways or with no
    #: direction. Either order of their endpoints finds an answer's flow.
    undirected: frozenset[str]
    #: The names of the reading that convert to no element: a name with no
    #: slug, an ID that an earlier item holds, and a data flow with an end
    #: that is not a converted element.
    dropped: tuple[str, ...]


def _slugs(name: str) -> bool:
    """Whether ``name`` has a slug, so an ID can name it."""
    try:
        normalize_name(name)
    except ValueError:
        return False
    return True


#: An element class.
E = TypeVar("E", bound=Element)

#: The System Model class of each reading type. An ``unknown`` type converts
#: to a process, and :attr:`ConvertedReading.unknown_types` lists it.
_CLASSES: Mapping[ElementType, type[ZonedElement]] = {
    "external_entity": ExternalEntity,
    "process": Process,
    "data_store": DataStore,
    "unknown": Process,
}

#: The fields that each class takes beyond those of every element, as a
#: reading fills them. A fact that a reading does not state is ``unknown``,
#: except an external entity's ``kind``, whose closed set holds no
#: ``unknown``: it is ``external-system`` for each one. A trust boundary's
#: ``kind`` is ``other`` for the same reason. No reading figure reads either.
_UNSTATED: Mapping[type[ZonedElement], Mapping[str, object]] = {
    ExternalEntity: {"kind": "external-system"},
    Process: {"exposure": UNKNOWN, "interface_kind": UNKNOWN},
    DataStore: {
        "data_classification": UNKNOWN,
        "encryption_at_rest": read_control(UNKNOWN),
    },
}


def _derived(kind: type[E], fields: Mapping[str, Any]) -> E:
    """An element of ``kind`` with ``fields``, under the ID that
    :func:`~katra.system_model.derive_element_id` derives from them. Raises
    :class:`ValueError` where the name has no slug."""
    element_id = derive_element_id(kind.model_construct(None, **fields))
    return cast(E, kind.model_validate({**fields, "id": element_id}))


def reading_model(read: TypedDfd | ImageRead) -> ConvertedReading:
    """``read`` in the System Model shape. An :class:`ImageRead` goes through
    :func:`~katra.readings.flatten` first, and one with no DFD converts to an
    empty model."""
    if isinstance(read, ImageRead):
        if read.outcome == "no_dfd":
            return ConvertedReading(SystemModel(), frozenset(), frozenset(), ())
        try:
            read = flatten(read)
        except ValueError as error:
            # A read that the flatten refuses never reaches a person, so it
            # scores as a reading of nothing.
            refused = f"the flatten refuses the read: {error}"
            return ConvertedReading(SystemModel(), frozenset(), frozenset(), (refused,))
    dropped: list[str] = []
    taken: set[str] = set()

    def derived(kind: type[E], fields: Mapping[str, object], said: str) -> E | None:
        # The element, or None where its name has no slug or an earlier item
        # holds its ID.
        try:
            element = _derived(kind, fields)
        except ValueError:
            element = None
        if element is None or element.id in taken:
            dropped.append(said)
            return None
        taken.add(element.id)
        return element

    zones: dict[str, str] = {}
    boundaries: list[TrustBoundary] = []
    for boundary in read.trust_boundaries:
        zone = derived(
            TrustBoundary, {"name": boundary.name, "kind": "other"}, boundary.name
        )
        if zone is not None:
            zones[boundary.name] = zone.id
            boundaries.append(zone)
    ids: dict[str, str] = {}
    elements: list[ZonedElement] = []
    unknown_types: set[str] = set()
    for each in read.elements:
        kind = _CLASSES[each.type]
        fields = {
            "name": each.name,
            "trust_zone": zones.get(each.trust_boundary or "", UNKNOWN),
            **_UNSTATED[kind],
        }
        if kind is not ExternalEntity:
            fields["technology"] = each.technology or UNKNOWN
        element = derived(kind, fields, each.name)
        if element is None:
            continue
        ids[each.name] = element.id
        elements.append(element)
        if each.type == "unknown":
            unknown_types.add(element.id)
    flows: list[DataFlow] = []
    undirected: set[str] = set()
    for flow in read.data_flows:
        source = ids.get(flow.source.name) if flow.source.kind == "element" else None
        destination = (
            ids.get(flow.destination.name)
            if flow.destination.kind == "element"
            else None
        )
        cut = flow.data[:NAME_MAX_CHARS]
        name = cut if _slugs(cut) else "data flow"
        said = f"{flow.source.name} -> {flow.destination.name}: {name}"
        if source is None or destination is None:
            dropped.append(said)
            continue
        found = derived(
            DataFlow,
            {
                "name": name,
                "source": source,
                "destination": destination,
                "protocol": flow.protocol or UNKNOWN,
                "authentication": read_control(UNKNOWN),
                "data_description": flow.data,
                "encryption_in_transit": read_control(UNKNOWN),
            },
            said,
        )
        if found is None:
            continue
        flows.append(found)
        if runs_either_way(READING_ARROWS[flow.direction]):
            undirected.add(found.id)
    model = SystemModel(
        external_entities=[e for e in elements if isinstance(e, ExternalEntity)],
        processes=[e for e in elements if isinstance(e, Process)],
        data_stores=[e for e in elements if isinstance(e, DataStore)],
        data_flows=flows,
        trust_boundaries=boundaries,
    )
    return ConvertedReading(
        model, frozenset(unknown_types), frozenset(undirected), tuple(dropped)
    )


@dataclass(frozen=True)
class ReadingScore:
    """The score of one reading against its entry's answer."""

    name: str
    kind: ReadingKind
    gated: bool
    image_sha256: str
    answer_sha256: str
    #: The answer's elements: its external entities, processes and stores.
    elements: int
    #: Each answer element against the reading's element that stands for it,
    #: under any type.
    found: Mapping[str, str]
    #: The answer's data flows, and how many the reading finds by endpoints.
    #: Each drawn flow finds at most one answer flow (:func:`_matched_flows`).
    flows: int
    flows_found: int
    #: The answer's data flows that cross a trust boundary, and how many of
    #: them the reading finds with a drawn flow that also crosses, in the
    #: match of :attr:`flows_found`. Each maximum match gives the same count:
    #: the flows of one pair of endpoints all cross or all do not, because a
    #: crossing reads only the zones of its two endpoints.
    crossings: int
    crossings_found: int
    types: Mapping[Agreement, int]
    zones: Mapping[Agreement, int]
    dropped: tuple[str, ...]
    #: The extraction mode's strict figures, for a corpus case answer.
    extraction: ExtractionScore | None

    @property
    def wrong(self) -> int:
        """The wrong types and the wrong zones of the found elements."""
        return self.types["wrong"] + self.zones["wrong"]


def _found(
    answer: SystemModel, produced: SystemModel, alignment: Alignment
) -> dict[str, str]:
    """Each answer element against the reading's element that stands for it.

    The pairs of :func:`~evals.harness.alignment.align_models` first. Then a
    type that differs: an unpaired answer element and the one unpaired
    reading element under its singularised slug and another type, where that
    element has no other such candidate. So a wrong type counts as a wrong
    type and not as an element that the reading missed. An element of the
    same type under the slug does not stop the pair, as it does not stop the
    ``mistyped`` fate of the loss replay.
    """
    zoned = {element.id for element in answer.zoned_elements()}
    held = {element.id for element in produced.zoned_elements()}
    found = {
        pair.reference: pair.produced
        for pair in alignment.pairs
        if pair.reference in zoned
    }

    ours = sorted(zoned - set(found))
    theirs = sorted(held - set(found.values()))
    for reference in ours:
        candidates = retyped(reference, theirs)
        if len(candidates) == 1 and retyped(candidates[0], ours) == (reference,):
            found[reference] = candidates[0]
    return found


def _ends(flow: DataFlow) -> tuple[str, str]:
    return flow.source, flow.destination


def _zone_agreement(
    answer_zone: str, produced_zone: str, zone_of: Mapping[str, str]
) -> Agreement:
    """How a reading states the zone of one found element.

    ``unknown`` where the reading places the element in no zone and the
    answer places it. Wrong where the reading places an element that the
    answer places in no zone: the export image draws that element under "No
    trust boundary stated". A zone is right where
    :func:`~evals.harness.alignment.align_models` pairs the answer's zone with
    the reading's, by name or by members.
    """
    if produced_zone == UNKNOWN:
        return "right" if answer_zone == UNKNOWN else "unknown"
    return "right" if zone_of.get(answer_zone) == produced_zone else "wrong"


def _matched_flows(candidates: Mapping[str, Sequence[str]]) -> dict[str, str]:
    """Each answer flow that the reading finds, against the one drawn flow
    that finds it.

    ``candidates`` maps each answer flow ID to the drawn flow IDs between its
    found endpoints, in either order for a drawn flow of two directions or
    none. A drawn flow finds at most one answer flow, so two answer flows on
    the same endpoints need two drawn flows.

    The match is a maximum bipartite match by augmenting paths (Kuhn's
    algorithm), over the answer flows in sorted ID order and each one's
    candidates in sorted ID order, so one reading always gets the same match.
    A greedy pass does not give the maximum: it can give a two-way drawn flow
    to an answer flow that a one-way drawn flow also finds, and leave the
    reverse answer flow with no drawn flow. An augmenting path moves the first
    answer flow to the one-way drawn flow. Each path visits a drawn flow once,
    so its depth is at most the drawn flows of the reading.
    """
    holder: dict[str, str] = {}

    def place(answer_flow: str, seen: set[str]) -> bool:
        for drawn in candidates[answer_flow]:
            if drawn in seen:
                continue
            seen.add(drawn)
            if drawn not in holder or place(holder[drawn], seen):
                holder[drawn] = answer_flow
                return True
        return False

    for answer_flow in sorted(candidates):
        place(answer_flow, set())
    return {answer_flow: drawn for drawn, answer_flow in holder.items()}


def score_reading(entry: ReadingCase, read: TypedDfd | ImageRead) -> ReadingScore:
    """Score ``read`` against the answer of ``entry``."""
    converted = reading_model(read)
    answer, produced = entry.answer, converted.model
    alignment = align_models(answer, entry.aliases, produced)
    found = _found(answer, produced, alignment)
    zone_of = {pair.reference: pair.produced for pair in alignment.pairs}

    directed: dict[tuple[str, str], list[str]] = {}
    for flow in produced.data_flows:
        directed.setdefault(_ends(flow), []).append(flow.id)
        if flow.id in converted.undirected:
            directed.setdefault(_ends(flow)[::-1], []).append(flow.id)
    candidates: dict[str, list[str]] = {}
    for flow in answer.data_flows:
        source, destination = found.get(flow.source), found.get(flow.destination)
        candidates[flow.id] = (
            []
            if source is None or destination is None
            else sorted(directed.get((source, destination), []))
        )
    matched = _matched_flows(candidates)
    answer_crosses = {
        flow_id for flow_id, one in crossings_by_flow(answer).items() if one.decided
    }
    produced_crosses = {
        flow_id for flow_id, one in crossings_by_flow(produced).items() if one.decided
    }
    crossings_found = sum(
        matched.get(flow_id) in produced_crosses for flow_id in answer_crosses
    )

    types: Counter[Agreement] = Counter(dict.fromkeys(get_args(Agreement), 0))
    zones: Counter[Agreement] = Counter(dict.fromkeys(get_args(Agreement), 0))
    answer_zone = {
        element.id: element.trust_zone for element in answer.zoned_elements()
    }
    produced_zone = {
        element.id: element.trust_zone for element in produced.zoned_elements()
    }
    for reference, element_id in found.items():
        if element_id in converted.unknown_types:
            types["unknown"] += 1
        elif element_type(element_id) == element_type(reference):
            types["right"] += 1
        else:
            types["wrong"] += 1
        zones[
            _zone_agreement(answer_zone[reference], produced_zone[element_id], zone_of)
        ] += 1

    extraction = (
        None
        if entry.case is None
        else score_extraction(
            entry.case, ExtractionResult(entry.case.id, produced, issues=())
        )
    )
    return ReadingScore(
        name=entry.name,
        kind=entry.kind,
        gated=entry.gated,
        image_sha256=entry.image_sha256,
        answer_sha256=entry.answer_sha256,
        elements=len(answer.zoned_elements()),
        found=found,
        flows=len(answer.data_flows),
        flows_found=len(matched),
        crossings=len(answer_crosses),
        crossings_found=crossings_found,
        types=types,
        zones=zones,
        dropped=converted.dropped,
        extraction=extraction,
    )


@dataclass(frozen=True)
class ReadingGate:
    """The bounds that a run of the set is read against, declared before any
    run (#2588, ticket 8). The figures pool the counts of every gated entry.
    """

    #: The date of the bounds.
    declared: str
    #: The share of the answers' elements that the readings find, at least.
    element_recall: float
    #: The share of the answers' data flows that the readings find by
    #: endpoints, at least.
    flow_recall: float
    #: The wrong types plus the wrong zones, as a share of the found
    #: elements, at most. An ``unknown`` type or zone is not wrong.
    wrong_share: float


READING_GATE = ReadingGate(
    declared="2026-12-06", element_recall=0.90, flow_recall=0.80, wrong_share=0.05
)


@dataclass(frozen=True)
class GateReading:
    """The pooled figures of the gated entries, and whether they pass.

    A figure with no denominator is ``None``, never a zero, and leaves
    :attr:`passed` ``None``: a set with no gated entry is unread.
    """

    entries: int
    element_recall: float | None
    flow_recall: float | None
    wrong_share: float | None
    passed: bool | None


def read_gate(scores: Sequence[ReadingScore], gate: ReadingGate) -> GateReading:
    """Read ``gate`` over the gated entries of ``scores``. The other entries
    are reported by :func:`render` and do not gate."""
    gated = [score for score in scores if score.gated]
    found = sum(len(score.found) for score in gated)
    element_recall = ratio(found, sum(score.elements for score in gated))
    flow_recall = ratio(
        sum(score.flows_found for score in gated), sum(score.flows for score in gated)
    )
    wrong_share = ratio(sum(score.wrong for score in gated), found)
    passed = (
        None
        if element_recall is None or flow_recall is None or wrong_share is None
        else (
            element_recall >= gate.element_recall
            and flow_recall >= gate.flow_recall
            and wrong_share <= gate.wrong_share
        )
    )
    return GateReading(len(gated), element_recall, flow_recall, wrong_share, passed)


def _strict(extraction: ExtractionScore | None) -> str:
    """The extraction mode's strict figure of a corpus case answer: the
    blessed IDs that the reading holds as written."""
    if extraction is None:
        return ""
    held = len(extraction.matched)
    return f" strict IDs {held}/{held + len(extraction.missing)}"


def render(scores: Sequence[ReadingScore], gate: ReadingGate = READING_GATE) -> str:
    """One line for each entry, gated or not, then the gate."""
    lines = []
    for score in scores:
        lines.append(
            f"{score.name:<40} {score.kind:<10}"
            f" {'gated' if score.gated else 'reported':<8}"
            f" elements {len(score.found)}/{score.elements}"
            f" flows {score.flows_found}/{score.flows}"
            f" crossings {score.crossings_found}/{score.crossings}"
            f" types {score.types['right']} right, {score.types['wrong']} wrong,"
            f" {score.types['unknown']} unknown"
            f" zones {score.zones['right']} right, {score.zones['wrong']} wrong,"
            f" {score.zones['unknown']} unknown"
            f" dropped {len(score.dropped)}"
            f"{_strict(score.extraction)}"
            f" image {score.image_sha256[:12]} answer {score.answer_sha256[:12]}"
        )
    reading = read_gate(scores, gate)
    verdict = {True: "passes", False: "fails", None: "unread"}[reading.passed]
    lines.append(
        f"gate of {gate.declared} over {reading.entries} gated entries: {verdict};"
        f" element recall {shown_figure(reading.element_recall, '.2f')}"
        f" (at least {gate.element_recall:.2f}),"
        f" flow recall {shown_figure(reading.flow_recall, '.2f')}"
        f" (at least {gate.flow_recall:.2f}),"
        f" wrong share {shown_figure(reading.wrong_share, '.2f')}"
        f" (at most {gate.wrong_share:.2f})"
    )
    return "\n".join(lines)


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--reads",
        type=Path,
        help="a folder with one <entry>.json for each entry of the set: the"
        " ImageRead that a model returned for its image. The command then"
        " exits 0 only where the gate passes",
    )


def command_readings(args: argparse.Namespace) -> int:
    """List each entry of the set, or score the reads of ``--reads``. It runs
    no model. A missing or invalid read refuses the command by its entry, so
    the gate never reads a part of the set as the whole.

    With ``--reads``, the command returns 0 only where the gate passes, and 1
    where it fails or is unread."""
    try:
        entries = load_readings()
    except ReadingSetError as error:
        print(f"cannot read the reading eval set: {error}", file=sys.stderr)
        return 1
    if args.reads is None:
        for entry in entries:
            answer = entry.case.id if entry.case is not None else ANSWER_FILE
            print(
                f"{entry.name:<40} {entry.kind:<10}"
                f" {'gated' if entry.gated else 'reported':<8} {answer}"
                f" image {entry.image_sha256[:12]} answer {entry.answer_sha256[:12]}"
            )
        return 0
    scores = []
    for entry in entries:
        path = args.reads / f"{entry.name}.json"
        try:
            read = ImageRead.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValidationError) as error:
            print(f"{entry.name}: cannot read {path}: {error}", file=sys.stderr)
            return 1
        scores.append(score_reading(entry, read))
    print(render(scores))
    return 0 if read_gate(scores, READING_GATE).passed else 1
