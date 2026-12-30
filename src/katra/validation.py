"""Mechanical validity gate for the System Model.

The well-formedness rules: unique typed IDs deterministic from type+name,
referential integrity of flow endpoints and ``trust_zone``, at least one trust
zone, legal enum values (including the config-extendable asset-tag vocabulary),
and assumptions that name a real element, a real attribute, and an attribute
holding an inference. The admission cap on model size
(:data:`MAX_ELEMENTS`) is enforced here because this is the one gate every
extraction passes through before any category-agent spend.

ID derivation lives in code: callers passing ``normalize_ids`` to
:func:`parse_and_validate` get their IDs canonicalized before the gate runs, so
``id-mismatch`` is unreachable from the extraction pipeline. The rule stays
enforced here for models that arrive hand-authored. A name that slugs to empty
has no derived ID, and the gate refuses it as ``empty-slug`` on every route
(ADR 0096). So every admitted element carries the ID its class and name derive.

Errors are structured (:class:`ValidationIssue`) so the repair pass can feed
them back to the extraction agent verbatim. Category agents only ever see models for
which :func:`validate` returns an empty list. On any failure the gate reports
and denies — never silently auto-repairs.

The module also holds the load checks of a Report
(:func:`self_contained_issues`), which are a part of the validity gate (ADR
0184).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypeVar, get_args

from pydantic import BaseModel, ConfigDict, ValidationError

from katra.analysis import CONTROL_ATTRIBUTES, held_state, held_text
from katra.capabilities import CAPABILITIES, parse_capability_key
from katra.diagrams import Arrow, DiagramReading, DiagramStructure, node_names
from katra.free_text import free_text_faults
from katra.grounding import (
    PreparedSource,
    deadline_spent,
    faithful_repair,
    holding_label,
    normalize,
    prepare_source,
    repair_deadline,
    verify_normalized,
)
from katra.model_size import MAX_ELEMENTS
from katra.parsing import leading_word
from katra.readings import (
    DfdElement,
    Direction,
    ElementType,
    KnownElementType,
    TypedDfd,
)
from katra.references import canonical
from katra.sources import ANSWERS_LABEL
from katra.system_model import (
    ANSWERED_FIELD,
    CITATIONS_FIELD,
    CONTROL_FIELDS,
    CONTROL_VALUE_MAX_CHARS,
    CORE_ASSET_TAGS,
    COVERING_ZONE_FIELD,
    DROPPED_CITATIONS_FIELD,
    DROPPED_STUBS_FIELD,
    ELEMENT_GROUPS,
    ELEMENT_REMOVED,
    ELEMENT_TYPE_ATTRIBUTE,
    ELEMENT_TYPE_NOUNS,
    ENDPOINT_PREFIXES,
    EXCERPT_REPAIRS_FIELD,
    LIVE_CONTEXT,
    STRIPPED_STUBS_FIELD,
    UNKNOWN,
    Assumption,
    CapabilityStatement,
    DataFlow,
    DataStore,
    DroppedCitation,
    Element,
    ElementControl,
    ElementSourceField,
    ExcerptRepair,
    ExternalEntity,
    Process,
    SourceField,
    SystemModel,
    TrustBoundary,
    ZonedElement,
    answered_places,
    assumable_attributes,
    attribute_names,
    cited_model,
    derive_element_id,
    dumped_element,
    dumped_elements,
    dumped_ids,
    duplicate_ids,
    follow_by_slug,
    id_prefix,
    normalize_element_ids,
    slug_or_none,
    stub_targets,
)

if TYPE_CHECKING:
    # Type-only: each of these modules imports this module, directly or
    # through its own imports.
    from katra.basis import UnbasedAttribute, UnbasedControl
    from katra.report import Report

#: Every way an extraction is refused.
IssueCode = Literal[
    "schema",
    "duplicate-id",
    "id-mismatch",
    "empty-slug",
    "invalid-reference",
    "no-trust-zones",
    "illegal-asset-tag",
    "too-many-elements",
    "unverifiable-excerpt",
    "missing-citation",
    "assumption-on-unknown",
    "blank-control",
    "ambiguous-control",
    "diagram-node-missing",
    "diagram-edge-missing",
    "reading-type-differs",
    "reading-zone-differs",
    "refused-text",
]

#: Each message of this gate that names a trust boundary or a data flow with
#: another word than the **Element** entry of ``GLOSSARY.md``. The repair
#: prompt reads each message, so the text is held
#: (``.github/scripts/held_wording.toml``), and a page shows the words of
#: ``webapp.page_words.ISSUE_WORDS``. Each name fills its place as ``repr``
#: gives it.
NO_TRUST_ZONES = (
    "the model declares no Trust Boundary; at least one trust zone is required"
)
COVERING_ZONE_NOT_HELD = (
    "the covering zone {zone} is not a trust boundary of this model"
)
READING_ZONE_NOT_HELD = (
    "the confirmed reading {label} places {element}"
    " in the trust zone {zone}, and the model holds no trust"
    " boundary of that name; add a trust boundary named {zone},"
    " then put the element in it"
)
READING_ZONE_DIFFERS = (
    "the confirmed reading {label} places {element}"
    " in the trust zone {zone}; put it there, or set its"
    " trust_zone to unknown where another source places it"
    " elsewhere"
)
ENDPOINT_NOT_HELD = (
    "flow {field} {endpoint} does not reference an"
    " existing External Entity, Process, or Data Store"
)
EDGE_NOT_HELD = (
    "the edge{line} of {label} has"
    " no data flow from {start} to {end}{either}; model it as a"
    " flow between those elements"
)


class ValidationIssue(BaseModel):
    """One structured validity-gate failure, addressed to the repair pass."""

    model_config = ConfigDict(extra="forbid")

    code: IssueCode
    message: str
    element_id: str | None = None
    field: str | None = None
    #: The index of the citation of the element that the issue names, for an
    #: issue of the citation rule, else ``None``. Code reads it to show that
    #: citation to the repair pass (:func:`shown_citations`).
    citation: int | None = None

    @property
    def is_citation(self) -> bool:
        """Did this issue come from the gate rule that reads the sources' text?

        :func:`_citation_issues` is the only rule that can name either of these
        fields. A caller that supplies no sources can never see one.

        The property exists so a caller asking *which half of the gate failed*
        reads the answer here rather than re-deriving it from a code. The eval
        harness asks: a model citing a quote that is not in its source is an
        extraction the repair pass exists to fix, and grading that is a
        different job from reporting a malformed model.
        """
        return self.field in CITATION_FIELDS

    @property
    def is_diagram(self) -> bool:
        """Did this issue come from the rule that reads a diagram's structure?

        Like a citation issue, it names a gap the repair pass exists to fix
        (ADR 0121), so the eval harness grades it rather than failing the case.
        """
        return self.code in DIAGRAM_CODES


#: The codes only :func:`_diagram_issues` and :func:`_reading_issues` write.
# partial: no rule that reads a diagram or a reading writes another code
DIAGRAM_CODES: frozenset[IssueCode] = frozenset(
    {
        "diagram-node-missing",
        "diagram-edge-missing",
        "reading-type-differs",
        "reading-zone-differs",
    }
)

#: The fields only :func:`_citation_issues` writes. Named beside the rule so the
#: rule and :attr:`ValidationIssue.is_citation` cannot drift apart;
#: ``tests/test_validation.py`` drives the gate both ways and holds them to it.
# partial: the gate checks no other source field against the sources
CITATION_FIELDS: frozenset[ElementSourceField] = frozenset(
    {"source_label", "source_excerpt"}
)


def validate(
    model: SystemModel,
    max_elements: int = MAX_ELEMENTS,
    sources: Mapping[str, str] = MappingProxyType({}),
    diagrams: Mapping[str, DiagramReading] = MappingProxyType({}),
) -> list[ValidationIssue]:
    """Run every gate rule; an empty result means the model is ready for analysis.

    ``diagrams`` maps each ``diagram`` Source's label to its reading, and
    :func:`_diagram_issues` holds the model to each structure it holds.

    The size cap is checked first and returns alone: a model too large to
    analyze cannot be made acceptable by fixing its IDs, and reporting the
    other few hundred issues alongside it would bury the one that matters.
    """
    elements = model.elements()
    if len(elements) > max_elements:
        return [
            ValidationIssue(
                code="too-many-elements",
                message=f"the model has {len(elements)} elements, over the"
                f" {max_elements}-element limit; split the system into"
                " smaller models and submit them separately",
            )
        ]

    issues: list[ValidationIssue] = []

    for element_id, count in duplicate_ids(elements).items():
        issues.append(
            ValidationIssue(
                code="duplicate-id",
                message=f"element ID {element_id!r} is used by {count} elements;"
                " IDs must be unique within one System Model",
                element_id=element_id,
                field="id",
            )
        )

    zoned_ids = {
        element.id
        for element in (*model.external_entities, *model.processes, *model.data_stores)
    }
    boundary_ids = {boundary.id for boundary in model.trust_boundaries}

    for element in elements:
        try:
            expected = derive_element_id(element)
        except ValueError:
            issues.append(
                ValidationIssue(
                    code="empty-slug",
                    message=f"element {element.id!r} has the name"
                    f" {element.name!r}, which has no ASCII letter a-z or digit"
                    " 0-9 for its ID; write the name with one",
                    element_id=element.id,
                    field="name",
                )
            )
        else:
            if element.id != expected:
                issues.append(
                    ValidationIssue(
                        code="id-mismatch",
                        message=f"element ID {element.id!r} is not the deterministic"
                        f" typed slug for its type and name; expected {expected!r}",
                        element_id=element.id,
                        field="id",
                    )
                )

        for tag in element.assets:
            if tag not in CORE_ASSET_TAGS:
                issues.append(
                    ValidationIssue(
                        code="illegal-asset-tag",
                        message=f"asset tag {tag!r} is not in the controlled"
                        f" vocabulary {sorted(CORE_ASSET_TAGS)}",
                        element_id=element.id,
                        field="assets",
                    )
                )

        issues.extend(_blank_control_issues(element))
        issues.extend(_ambiguous_control_issues(element))

    for zoned in model.zoned_elements():
        # The unknown sentinel is a placement the sources do not make, which
        # ADR 0039 admits: a component the sources place is placed, and one
        # they do not is unplaced. Any other value must still name a boundary
        # this model holds, so a typo is caught as it always was.
        if zoned.trust_zone == UNKNOWN:
            continue
        if zoned.trust_zone not in boundary_ids:
            issues.append(
                ValidationIssue(
                    code="invalid-reference",
                    message=f"trust_zone {zoned.trust_zone!r} does not reference"
                    " an existing Trust Boundary element",
                    element_id=zoned.id,
                    field="trust_zone",
                )
            )

    for flow in model.data_flows:
        for field in ("source", "destination"):
            endpoint = getattr(flow, field)
            if endpoint not in zoned_ids:
                issues.append(
                    ValidationIssue(
                        code="invalid-reference",
                        message=ENDPOINT_NOT_HELD.format(
                            field=field, endpoint=repr(endpoint)
                        ),
                        element_id=flow.id,
                        field=field,
                    )
                )

    if not model.trust_boundaries:
        issues.append(
            ValidationIssue(
                code="no-trust-zones",
                message=NO_TRUST_ZONES,
            )
        )

    by_id = {element.id: element for element in elements}
    for assumption in model.assumptions:
        issues.extend(_assumption_issues(assumption, by_id))

    for statement in model.capabilities:
        if parse_capability_key(statement.capability) is None:
            issues.append(
                ValidationIssue(
                    code="invalid-reference",
                    message=f"capability {statement.capability!r} is not one of"
                    f" {sorted(CAPABILITIES)}",
                    field="capabilities",
                )
            )

    # The zone that code wrote to cover the system cites no Source, because
    # no Source states it (ADR 0174).
    cited = [element for element in elements if element.id != model.covering_zone]
    issues.extend(_citation_issues(cited, model.capabilities, sources))
    if model.covering_zone is not None and model.covering_zone not in {
        boundary.id for boundary in model.trust_boundaries
    }:
        issues.append(
            ValidationIssue(
                code="invalid-reference",
                message=COVERING_ZONE_NOT_HELD.format(zone=repr(model.covering_zone)),
                field=COVERING_ZONE_FIELD,
            )
        )
    issues.extend(
        ValidationIssue(
            code="invalid-reference",
            message=f"an answer settled {entry.attribute!r} of"
            f" {entry.element_id!r}, and the model holds no such element or"
            " attribute",
            element_id=entry.element_id,
            field=ANSWERED_FIELD,
        )
        for entry in model.answered
        if entry.element_id not in by_id
        or entry.attribute not in attribute_names(by_id[entry.element_id])
    )
    for label, reading in diagrams.items():
        if isinstance(reading, DiagramStructure):
            issues.extend(_diagram_issues(model, label, reading))
        elif isinstance(reading, TypedDfd):
            others = [other for other in sources if other != label]
            issues.extend(_reading_issues(model, label, reading, others))
    citation_counts = {element.id: len(element.citations) for element in elements}
    issues += [
        ValidationIssue(
            code="invalid-reference",
            message=f"excerpt repair names citation {repair.citation} of"
            f" {repair.element_id!r}, which is not a citation of an element of"
            " this model",
            element_id=repair.element_id,
            field=EXCERPT_REPAIRS_FIELD,
        )
        for repair in model.excerpt_repairs
        if repair.citation >= citation_counts.get(repair.element_id, 0)
    ]
    return issues


def _diagram_issues(
    model: SystemModel, source_label: str, structure: DiagramStructure
) -> list[ValidationIssue]:
    """Each node of a diagram is an element, and each edge a flow (ADR 0121).

    A node is an External Entity, a Process or a Data Store whose name is one
    of the node's :func:`~katra.diagrams.node_names`. An edge with a group or
    a junction at an end, and every group, is not checked: a group is a trust
    zone only where its label says so, and which elements a junction joins is
    extraction's judgement. :func:`_graph_issues` applies the rule.
    """
    nodes = {
        index: (structure.name(index), part.line)
        for index, part in enumerate(structure.parts)
        if part.type == "node"
    }
    edges = [
        (source, target, group.arrow, group.line)
        for group in structure.edges
        for source, target in group.ends
    ]
    return _graph_issues(model, source_label, nodes, edges, node_names)


#: The arrow of each direction of a reading's data flow. The gate,
#: :func:`~katra.report_marks.analyst_added` and
#: :func:`~katra.reading_origins.decided_origins` read it.
READING_ARROWS: dict[Direction, Arrow] = {
    "one_way": "forward",
    "two_ways": "both",
    "none": "none",
}


#: The directions of each arrow: whether an edge of it stands for a data flow
#: from its source to its target, and whether for one from its target to its
#: source. :func:`arrow_pairs`, :func:`runs_either_way` and
#: :func:`~katra.reading_origins.decided_origins` read it.
ARROW_DIRECTIONS: dict[Arrow, tuple[bool, bool]] = {
    "forward": (True, False),
    "backward": (False, True),
    "both": (True, True),
    "none": (True, True),
}


def runs_either_way(arrow: Arrow) -> bool:
    """Whether an edge of ``arrow`` stands for a data flow in either
    direction: an edge with two arrowheads or none."""
    return all(ARROW_DIRECTIONS[arrow])


def arrow_pairs(arrow: Arrow, source: str, target: str) -> set[tuple[str, str]]:
    """The (source, destination) pairs of a data flow that an edge of
    ``arrow`` from ``source`` to ``target`` stands for. The gate,
    :func:`~katra.report_marks.analyst_added` and
    :func:`~katra.reading_origins.decided_origins` read an edge through it."""
    ahead, behind = ARROW_DIRECTIONS[arrow]
    pairs: set[tuple[str, str]] = set()
    if ahead:
        pairs.add((source, target))
    if behind:
        pairs.add((target, source))
    return pairs


#: The element class of each known element type: the type that a confirmed
#: reading states, and the type of a node row of a diagram batch
#: (:mod:`katra.diagram_model`).
TYPE_CLASSES: Mapping[KnownElementType, type[ZonedElement]] = MappingProxyType(
    {
        "external_entity": ExternalEntity,
        "process": Process,
        "data_store": DataStore,
    }
)

#: The element class of each type that a reading states, and ``None`` for
#: ``unknown``, which names no class, so the gate checks no unknown type.
#: The gate and :func:`~katra.reading_origins.reading_element_id` read it.
READING_TYPE_CLASSES: Mapping[ElementType, type[Element] | None] = MappingProxyType(
    {**{key: cls for key, cls in TYPE_CLASSES.items()}, "unknown": None}
)

#: The element types that :data:`TYPE_CLASSES` names, as a message lists
#: them: "an external entity, a process or a data store".
_TYPED_NOUNS = [
    f"{'an' if noun[0] in 'aeiou' else 'a'} {noun}"
    for noun in (ELEMENT_TYPE_NOUNS[cls.id_prefix] for cls in TYPE_CLASSES.values())
]
_TYPED_WORDS = f"{', '.join(_TYPED_NOUNS[:-1])} or {_TYPED_NOUNS[-1]}"


def _reading_issues(
    model: SystemModel, source_label: str, dfd: TypedDfd, others: Sequence[str]
) -> list[ValidationIssue]:
    """The checks of ADR 0121 over a confirmed reading, then its types and
    zones (ADR 0162).

    Each element of the reading is an element of its name, and each data flow
    a flow between them. The one model element that :func:`drawn_elements`
    gives for a reading's element must be of the type the reading states,
    unless the type is ``unknown`` or an Assumption on the element names the
    disagreement: its ``attribute`` is
    :data:`~katra.system_model.ELEMENT_TYPE_ATTRIBUTE`, and its text names one
    of ``others``, the labels of the job's other Sources. Where the reading
    places an element, the model must hold the trust boundary of that name,
    and that model element must be in it, unless the model leaves its zone
    ``unknown`` for a conflict, which needs another Source in the job. A
    reading's element that gives no one model element gets an issue where the
    reading states its type or its zone. Names are compared as
    :func:`~katra.system_model.normalize_name` spells them.
    """
    index = {element.name: at for at, element in enumerate(dfd.elements)}
    nodes = {at: (element.name, None) for at, element in enumerate(dfd.elements)}
    edges = [
        (
            index[flow.source.name],
            index[flow.destination.name],
            READING_ARROWS[flow.direction],
            None,
        )
        for flow in dfd.data_flows
    ]
    issues = _graph_issues(model, source_label, nodes, edges, lambda name: (name,))
    assumed = {
        assumption.element_id
        for assumption in model.assumptions
        if assumption.attribute == ELEMENT_TYPE_ATTRIBUTE
        and any(
            _names(f"{assumption.assumption} {assumption.basis}", other, source_label)
            for other in others
        )
    }
    for drawn, held, element, boundary in drawn_elements(model, dfd):
        if not held:
            continue
        kind = READING_TYPE_CLASSES[drawn.type]
        zone = drawn.trust_boundary
        if element is None:
            if kind is not None or zone is not None:
                issues += _unresolved_issues(
                    source_label, drawn, held, zone is not None
                )
            continue
        if kind is not None and not (
            isinstance(element, kind) or element.id in assumed
        ):
            issues.append(
                ValidationIssue(
                    code="reading-type-differs",
                    message=f"the confirmed reading {source_label!r} draws"
                    f" {drawn.name!r} as {drawn.type.replace('_', ' ')};"
                    " model it as that type, or write an Assumption on it with"
                    f" the attribute {ELEMENT_TYPE_ATTRIBUTE!r} that names the"
                    " label of the source that disagrees",
                    element_id=element.id,
                    field="id",
                )
            )
        if zone is None:
            continue
        if boundary is None:
            template = READING_ZONE_NOT_HELD
        elif element.trust_zone == boundary.id or (
            element.trust_zone == UNKNOWN and bool(others)
        ):
            continue
        else:
            template = READING_ZONE_DIFFERS
        issues.append(
            ValidationIssue(
                code="reading-zone-differs",
                message=template.format(
                    label=repr(source_label),
                    element=repr(drawn.name),
                    zone=repr(zone),
                ),
                element_id=element.id,
                field="trust_zone",
            )
        )
    return issues


def _unresolved_issues(
    source_label: str,
    drawn: DfdElement,
    held: Sequence[ZonedElement],
    placed: bool,
) -> list[ValidationIssue]:
    """The issues of a reading's element that names no one model element of
    its name (:func:`drawn_elements`): for each element of that name, a
    ``reading-zone-differs`` issue where the reading places it (``placed``),
    else a ``reading-type-differs`` issue. Each element has an issue because
    the repair can remove or change any of them.

    Only a change to the model's elements of that name clears it, so the
    message offers no Assumption and no zone.
    """
    words = drawn.type.replace("_", " ")
    message = (
        f"the confirmed reading {source_label!r} draws {drawn.name!r}, and the"
        f" model holds {len(held)} elements of that name"
    )
    if READING_TYPE_CLASSES[drawn.type] is None:
        message += "; keep one element of that name"
    else:
        message += (
            f" and none of the type {words}; keep one element of that name,"
            f" or model exactly one of them as the type {words}"
        )
    return [
        ValidationIssue(
            code="reading-zone-differs" if placed else "reading-type-differs",
            message=message,
            element_id=element.id,
            field="trust_zone" if placed else "id",
        )
        for element in held
    ]


class DrawnElement(NamedTuple):
    """One element of a confirmed reading, as :func:`drawn_elements` finds it."""

    #: The reading's element.
    drawn: DfdElement
    #: The model's elements of its name.
    held: list[ZonedElement]
    #: The one model element that it is.
    element: ZonedElement | None
    #: The model's trust boundary of the zone the reading places it in.
    boundary: TrustBoundary | None


_Named = TypeVar("_Named")


def of_name(
    items: Iterable[_Named], name: Callable[[_Named], str]
) -> Callable[[str], list[_Named]]:
    """A lookup of each of ``items`` whose name, from ``name``, is a given
    name, in the order of ``items``.

    Names are compared as :func:`~katra.system_model.normalize_name` spells
    them, so a name with no slug names no item. :func:`drawn_elements` reads
    the model's elements of a reading element's name through it, and
    :func:`~katra.report_marks.analyst_added` reads the external entities,
    processes and data stores of the typed graph through it.
    """
    by_slug: dict[str | None, list[_Named]] = {}
    for item in items:
        by_slug.setdefault(slug_or_none(name(item)), []).append(item)
    by_slug.pop(None, None)
    return lambda wanted: by_slug.get(slug_or_none(wanted), [])


def drawn_elements(model: SystemModel, dfd: TypedDfd) -> list[DrawnElement]:
    """Each element of a confirmed reading, with the model's elements of its
    name, the one model element that it is, and the model's trust boundary of
    the zone the reading places it in.

    Names are compared as :func:`~katra.system_model.normalize_name` spells
    them. Elements of different types may share a name, so the element that
    the reading's element is comes from the elements of its name of the type
    the reading states, and from all the elements of its name where none has
    that type or the type is ``unknown``. It is ``None`` where that gives
    other than one element. The trust boundary is ``None`` where the reading
    places the element in no zone, or where the model holds no trust boundary
    of that name.

    **The one reader of which model element and which trust boundary a
    reading's element is.** The gate checks types and zones through it, and
    the reading's ``network-membership`` rows read it through
    :func:`placed_zones`.
    """
    held_of = of_name(model.zoned_elements(), lambda element: element.name)
    boundaries: dict[str | None, TrustBoundary] = {
        slug_or_none(zone.name): zone for zone in model.trust_boundaries
    }
    boundaries.pop(None, None)
    found = []
    for drawn in dfd.elements:
        held = held_of(drawn.name)
        kind = READING_TYPE_CLASSES[drawn.type]
        of_type = [each for each in held if kind is not None and isinstance(each, kind)]
        candidates = of_type or held
        found.append(
            DrawnElement(
                drawn,
                held,
                candidates[0] if len(candidates) == 1 else None,
                None
                if drawn.trust_boundary is None
                else boundaries.get(slug_or_none(drawn.trust_boundary)),
            )
        )
    return found


def placed_zones(
    model: SystemModel, dfd: TypedDfd
) -> list[tuple[DfdElement, ZonedElement, TrustBoundary]]:
    """Each model element that a confirmed reading places, with the reading's
    element and the model's trust boundary of the zone's name (ADR 0162).

    An element the reading does not place, an element the model does not
    hold, an element that names no one model element and a zone the model
    holds no trust boundary for are left out: the gate reports the second and
    the last.
    """
    return [
        (found.drawn, found.element, found.boundary)
        for found in drawn_elements(model, dfd)
        if found.element is not None and found.boundary is not None
    ]


def _names(text: str, other: str, own: str) -> bool:
    """Whether ``text`` names the label ``other`` as a whole word and not
    only the label ``own``. Where ``own`` holds ``other``, as "x.png (2)"
    holds "x.png", ``own`` comes out of the text first."""
    if other in own:
        text = text.replace(own, "")
    return re.search(rf"(?<!\w){re.escape(other)}(?!\w)", text) is not None


def _graph_issues(
    model: SystemModel,
    source_label: str,
    nodes: Mapping[int, tuple[str, int | None]],
    edges: Sequence[tuple[int, int, Arrow, int | None]],
    names: Callable[[str], tuple[str, ...]],
) -> list[ValidationIssue]:
    """Each node is an element, and each edge a flow: the one rule of ADRs
    0121 and 0162.

    ``nodes`` maps each node's index to its label and its line, and
    ``names`` gives the names an element drawn as that label may take,
    compared as :func:`~katra.system_model.normalize_name` spells both. Each
    edge is its two node indices, its arrow and its line. An edge is a Data
    Flow between the elements of its two nodes, from source to target for a
    ``forward`` arrow, the other way for ``backward``, and either way for
    ``both`` or ``none``. An edge with an end that is not a node is not
    checked.
    """
    named: dict[str | None, set[str]] = {}
    for element in model.zoned_elements():
        named.setdefault(slug_or_none(element.name), set()).add(element.id)
    named.pop(None, None)
    ends = {
        index: set().union(
            *(named.get(slug_or_none(name), set()) for name in names(label))
        )
        for index, (label, _) in nodes.items()
    }

    def where(line: int | None) -> str:
        return f" on line {line}" if line is not None else ""

    issues = [
        ValidationIssue(
            code="diagram-node-missing",
            message=f"node {label!r}{where(line)} of {source_label!r} is not an"
            " element; model it as an External Entity, a Process or a Data Store"
            f" named {' or '.join(map(repr, names(label)))}",
        )
        for index, (label, line) in nodes.items()
        if not ends[index]
    ]
    pairs = {(flow.source, flow.destination) for flow in model.data_flows}
    for source, target, arrow, line in edges:
        sources, targets = ends.get(source), ends.get(target)
        if not sources or not targets:
            continue
        if any(
            pair in pairs
            for a in sources
            for b in targets
            for pair in arrow_pairs(arrow, a, b)
        ):
            continue
        start, end = nodes[source][0], nodes[target][0]
        ahead, _ = ARROW_DIRECTIONS[arrow]
        if not ahead:
            start, end = end, start
        either = " in either direction" if runs_either_way(arrow) else ""
        issues.append(
            ValidationIssue(
                code="diagram-edge-missing",
                message=EDGE_NOT_HELD.format(
                    line=where(line),
                    label=repr(source_label),
                    start=repr(start),
                    end=repr(end),
                    either=either,
                ),
            )
        )
    return issues


def _text_controls(element: Element) -> list[str]:
    """The control attributes of ``element`` that hold text.

    A :class:`~katra.system_model.ElementControl` field states its state as a field,
    so neither a blank nor an ambiguous lead applies to it. The text
    attributes of :data:`~katra.analysis.CONTROL_ATTRIBUTES` remain.
    """
    return [
        attribute
        for attribute in CONTROL_ATTRIBUTES
        if attribute in type(element).model_fields and attribute not in CONTROL_FIELDS
    ]


def _blank_control_issues(element: Element) -> list[ValidationIssue]:
    """Every text control attribute this element leaves blank, addressed to repair.

    A text control field carries a maximum length and no minimum, so a blank
    value passes the shape gate. ``unknown`` is the value
    ``prompts/extract.md`` asks for, and it is not the same fact as an empty
    string, so this reports rather than rewrites: the repair pass writes the
    sentinel and the source of the blank stays visible.
    :func:`~katra.analysis.control_state` reads a blank as ``unverified``
    whatever happens here, so the two answers agree if one arrives anyway.
    """
    return [
        ValidationIssue(
            code="blank-control",
            message=f"{attribute!r} is empty; a control nobody described is"
            f" {UNKNOWN!r}, which is a value an analyst can act on, and an"
            " empty string is not",
            element_id=element.id,
            field=attribute,
        )
        for attribute in _text_controls(element)
        if not str(getattr(element, attribute)).strip()
    ]


#: Leading words that read as an absence and are not the absence sentinel. A
#: control value starting with one — "no MFA on the password login", "not
#: stated", "without TLS" — is read as *stated* by the leading-token rule,
#: because the rest of the sentence usually names a mechanism that exists;
#: but the same words also open a sentence that means the control is absent
#: or was never mentioned. The two readings differ in whether a candidate
#: rule fires, so the gate refuses the shape and the repair pass picks one.
#: A word that names the absence itself, such as "disabled" or "plaintext",
#: opens a value that the leading-token rule also reads as *stated*, so the
#: gate refuses it too.
AMBIGUOUS_CONTROL_LEADS: frozenset[str] = frozenset(
    {
        "no",
        "not",
        "without",
        "never",
        "neither",
        "nor",
        "n/a",
        "na",
        "nil",
        "disabled",
        "plaintext",
        "unencrypted",
        "unauthenticated",
        "missing",
        "absent",
    }
)

#: Leading words that say the writer does not know. ``control_state`` reads
#: "I don't know" or "TBD" as a stated control, so a submitter who typed one
#: into an answer turned off every rule that asks about a missing control
#: (#1289). The sentinel for that fact is ``unknown``. An apostrophe comes in
#: two spellings, and a phone or a word processor types the curly one.
UNCERTAIN_CONTROL_LEADS: frozenset[str] = frozenset(
    {
        "unsure",
        "uncertain",
        "unclear",
        "unconfirmed",
        "unverified",
        "maybe",
        "possibly",
        "probably",
        "presumably",
        "tbd",
        "tba",
        "tbc",
        "idk",
        "dunno",
        *(
            f"{lead}{apostrophe}t know"
            for lead in ("i don", "don", "we don")
            for apostrophe in ("'", "\u2019")
        ),
        "i do not know",
        "do not know",
        "we do not know",
    }
)


def ambiguous_lead(value: str) -> str | None:
    """The word a control value opens with where it is an ambiguous or an
    uncertain lead, or ``None``. **The one reader of which leads a control
    value may not open with**: the gate sends such a value to repair, and a
    Control refuses it."""
    return leading_word(value, AMBIGUOUS_CONTROL_LEADS | UNCERTAIN_CONTROL_LEADS)


def _ambiguous_control_issues(element: Element) -> list[ValidationIssue]:
    """Every text control whose leading word is a negation other than ``none``, or a
    doubt.

    A text control has three shapes: ``unknown`` for a fact the input never
    mentions, ``none`` for one it says is not there, and otherwise the value.
    A value leading with ``no`` or ``not`` is none of the three and is read
    differently by a person and by :func:`~katra.analysis.control_state`
    (#675 D02). Refused here rather than reclassified: which of the three the
    writer meant is a fact about the input, and the repair pass has the input
    in front of it.
    """
    issues = []
    for attribute in _text_controls(element):
        lead = ambiguous_lead(str(getattr(element, attribute)))
        if lead is not None:
            issues.append(
                ValidationIssue(
                    code="ambiguous-control",
                    message=f"{attribute!r} opens with {lead!r}: write {UNKNOWN!r} for a"
                    " fact the input never mentions, 'none' for one it says is not"
                    " there, and otherwise name the value first",
                    element_id=element.id,
                    field=attribute,
                )
            )
    return issues


def _states_nothing(value: object) -> bool:
    """Whether an attribute holds no value for an assumption to have inferred.

    ``assets`` is a list and states nothing when it is empty —
    ``extract.md`` rule 6 makes an empty list the honest answer where no tag
    applies, exactly as ``unknown`` is for a string. Every other attribute is
    text or a :class:`~katra.system_model.ElementControl`, and
    :func:`~katra.analysis.held_state` reads both, so a decorated hedge is
    refused with the bare word.
    """
    if isinstance(value, list):
        return not value
    return held_state(value) == "unverified"


def _assumption_issues(
    assumption: Assumption, by_id: Mapping[str, Element]
) -> list[ValidationIssue]:
    """One assumption resolves to a real element, a real attribute, and a value.

    Three rules, and the third is the one that carries the meaning. The pair
    has to *resolve*: an element that exists, and an attribute that element
    actually declares — ``assumable_attributes`` is the registry, derived from
    the schema, so a field added to an element type is covered here the day it
    lands and nothing lists the names twice.

    Then the attribute has to hold an inference. An **Assumption** is a value
    inferred with a stated basis, which makes an assumption on an
    attribute still reading ``unknown`` a contradiction of its own record:
    nothing was inferred, so there is nothing for the basis to support.
    ``GLOSSARY.md`` draws the same line — a hedge somebody voiced is
    ``unknown`` and goes in ``notes``, never here — and this is where the
    prompt's rule stops being wording and becomes a rule.

    :func:`~katra.analysis.held_state` classifies rather than an
    equality test against the sentinel, so a decorated hedge
    (``"unknown; possibly a shared group account"``) is refused with the bare
    word. A control the input states is *absent* is left alone: "there is no
    authentication here" is a fact a model can infer, and refusing it would
    delete the one inference most worth recording.

    An assumption on the element type names no attribute and no value, so
    :func:`_type_assumption_issues` checks it instead of the last two rules.
    """
    element = by_id.get(assumption.element_id)
    if element is None:
        return [
            ValidationIssue(
                code="invalid-reference",
                message=f"assumption references element {assumption.element_id!r},"
                " which does not exist in the model",
                element_id=assumption.element_id,
                field="assumptions",
            )
        ]
    if assumption.attribute == ELEMENT_TYPE_ATTRIBUTE:
        return _type_assumption_issues(assumption, element)
    legal = assumable_attributes(element)
    if assumption.attribute not in legal:
        return [
            ValidationIssue(
                code="invalid-reference",
                message=f"assumption names attribute {assumption.attribute!r},"
                f" which {assumption.element_id!r} does not carry; it declares"
                f" {list(legal)}",
                element_id=assumption.element_id,
                field="assumptions",
            )
        ]
    if _states_nothing(getattr(element, assumption.attribute)):
        return [
            ValidationIssue(
                code="assumption-on-unknown",
                message=f"assumption records an inference for"
                f" {assumption.attribute!r} on {assumption.element_id!r}, but"
                " that attribute is still unknown; an unknown value is not an"
                " inference and needs no assumption",
                element_id=assumption.element_id,
                field="assumptions",
            )
        ]
    return []


def _type_assumption_issues(
    assumption: Assumption, element: Element
) -> list[ValidationIssue]:
    """An assumption on the element type sits on an element of a type that a
    confirmed reading states (:data:`READING_TYPE_CLASSES`), because the
    gate of a confirmed reading reads it there."""
    if isinstance(element, tuple(TYPE_CLASSES.values())):
        return []
    return [
        ValidationIssue(
            code="invalid-reference",
            message=f"assumption names attribute {assumption.attribute!r} on"
            f" {assumption.element_id!r}; only {_TYPED_WORDS} takes it",
            element_id=assumption.element_id,
            field="assumptions",
        )
    ]


def _citation_issues(
    elements: Collection[Element],
    capabilities: Collection[CapabilityStatement],
    sources: Mapping[str, str],
) -> list[ValidationIssue]:
    """The traceability chain exists, resolves *and* leads somewhere, or the model
    fails.

    Three rungs, and the first one is what lets the other two mean anything.
    **An element with no excerpt cites nothing**, so it asserts its facts on the
    model's own authority; ``prompts/extract.md`` rule 7 asks for an excerpt on
    every element, and this is the rung that holds it. Skipping an empty excerpt
    rather than refusing it makes erasure the cheapest way through the whole
    gate — quieter than a wrong citation, because a rule that only inspects the
    citations it is given says nothing about the ones nobody wrote. It also
    takes :func:`~katra.basis.control_measurability` with it, since that
    diagnostic does not measure an element whose label resolves to nothing *on
    the stated grounds that this rule refuses that shape* (#925).

    Excerpt and label are then **coupled**: a quote with no label cites nothing,
    and a label naming a source the job never carried asserts a chain that is not
    there — which is worse than no citation at all, because a reader who
    follows it finds a source that does not exist. Set membership is
    mechanical, so it belongs here rather than in a prompt.

    The label resolving is only half the chain. The other half — is the quoted
    span actually *in* that source — is the same question
    :mod:`katra.grounding` answers for a threat's ``quote`` ground,
    asked here of the excerpt that ties an element to the words it came from.
    The two are one question, asked of both.
    That ladder was calibrated on exactly this data — "the 12 corpus cases' 206
    element excerpts" — at **0 false rejections in 206**, so turning it on here
    is the one rung in this repo whose cost was measured before it was spent.

    Failing closed is affordable because extraction has the ``repair`` pass: an
    excerpt the gate cannot find is cited back to the transcriber that wrote
    it, with the source still in front of it. A model that arrived from a model
    reaches this rule after :func:`repair_excerpts`, which has already put the
    source's own span in place of an excerpt the ADR 0018 rung could repair, so
    only an excerpt the rung could not repair goes to that pass.

    A **Capability** statement is cited by the same rule, because it asserts a
    fact about the application in a source's words exactly as an element does.

    This is the one gate rule taking data from outside the model. Where no
    sources are supplied none of the three rungs runs: a hand-authored model
    checked without a job has nothing to check against, and inventing it would
    fail every such model on a citation that is not wrong. **Presence rides
    with them** rather than running always, because the population this rule
    exists to hold is a model that came out of a job — the message names the
    job's labels, which is the repair the writer can act on, and a model with
    no job has no such list. A source carried with empty text skips the
    verbatim rung alone, for the same reason.
    """
    if not sources:
        return []

    # Folded once, then reused across every citation — the gate admits up to
    # ``MAX_ELEMENTS`` elements against the same handful of sources.
    folded = {label: normalize(text) for label, text in sources.items()}
    issues: list[ValidationIssue] = []
    for element in elements:
        for index, citation in enumerate(element.citations):
            if not citation.excerpt:
                issues.append(
                    ValidationIssue(
                        code="missing-citation",
                        message="the element carries no source_excerpt, so nothing"
                        " ties it to the submitted text; quote the shortest span of"
                        f" one of this job's sources {sorted(sources)} that names it",
                        element_id=element.id,
                        field="source_excerpt",
                        citation=index,
                    )
                )
                continue
            found = _quote_issue(citation.excerpt, citation.label, sources, folded)
            if found is not None:
                code, field, message = found
                issues.append(
                    ValidationIssue(
                        code=code,
                        message=message,
                        element_id=element.id,
                        field=field,
                        citation=index,
                    )
                )
    for statement in capabilities:
        found = _quote_issue(
            statement.source_excerpt,
            statement.source_label,
            sources,
            folded,
            answers=statement.origin == "answer",
        )
        if found is not None:
            code, field, message = found
            issues.append(
                ValidationIssue(
                    code=code,
                    message=f"capability {statement.capability!r}: {message}",
                    field=field,
                )
            )
    return issues


def _quote_issue(
    excerpt: str,
    label: str,
    sources: Mapping[str, str],
    folded: Mapping[str, str],
    answers: bool = False,
) -> tuple[IssueCode, str, str] | None:
    """What is wrong with one quote and the label it cites, or ``None``.

    ``answers`` says whether code wrote the quote from an answer. Only such a
    quote may cite the answers Source: code reads that source, so an element
    or a statement extracted from it repeats an answer as a fact of its own.
    """
    if not label:
        return (
            "invalid-reference",
            "source_label",
            (
                "source_excerpt is present with no source_label naming the source"
                " it was quoted from"
            ),
        )
    # Snapped rather than matched exactly, for the reason element IDs are
    # derived: which spelling of the job's label arrived is mechanical, and
    # ``repair``'s one pass is too scarce to use on a re-cased word.
    snapped = canonical(label, sources)
    if not snapped:
        return (
            "invalid-reference",
            "source_label",
            (
                f"source_label {label!r} does not name one of this job's sources"
                f" {sorted(sources)}"
            ),
        )
    if snapped == ANSWERS_LABEL and not answers:
        return (
            "invalid-reference",
            "source_label",
            (
                f"source_label {label!r} names the answers Source, which code"
                " reads; quote one of the sources the submitter wrote"
                f" {sorted(set(sources) - {ANSWERS_LABEL})}"
            ),
        )
    if sources[snapped] and not verify_normalized(excerpt, folded[snapped]):
        return (
            "unverifiable-excerpt",
            "source_excerpt",
            (
                f"source_excerpt {excerpt!r} is not found in the source it cites,"
                f" {snapped!r}"
            ),
        )
    return None


def _relabelled(model: SystemModel, folded: Mapping[str, str]) -> SystemModel:
    """``model`` with the label of each element citation set to the one
    submitted source that holds its excerpt, where its own label does not
    (#2367).

    The label is a fact code can find: where exactly one source the submitter
    wrote holds the quote, that source is the one quoted. An excerpt its own
    label already holds keeps that label, so several sources holding one
    quote leave the model's choice. The answers Source is never chosen,
    because a model quoting it repeats an answer as a fact of its own.
    """
    submitted = {
        label: text for label, text in folded.items() if label != ANSWERS_LABEL
    }
    relabelled = model.model_copy(deep=True)
    for element in relabelled.elements():
        for citation in element.citations:
            written, label = citation.excerpt, citation.label
            if not written or (
                label in submitted and verify_normalized(written, submitted[label])
            ):
                continue
            citation.label = holding_label(written, submitted) or label
    return relabelled


def repair_excerpts(model: SystemModel, sources: Mapping[str, str]) -> SystemModel:
    """``model`` with each refused element excerpt replaced by its source's span.

    The ADR 0018 rung, asked at the extraction gate (ADR 0100). An excerpt the
    ladder refuses against the source it cites is given to
    :func:`~katra.grounding.faithful_repair`. Where that finds a
    window, the element carries the window, and an :class:`ExcerptRepair` records what
    the model wrote. Anything else is left for the gate to refuse as
    ``unverifiable-excerpt``, so the repair pass still sees it.

    Run only on a model that arrived from a model, after
    :func:`~katra.system_model.normalize_element_ids` has snapped each label
    to the job's spelling. Each element's label is first set to the one
    submitted source that holds its excerpt where its own does not
    (:func:`_relabelled`, #2367); like a label snap, that leaves no record. An
    authored model is never rewritten, and a quote of the answers Source is
    the gate's to refuse. The scans of one call share
    :func:`~katra.grounding.repair_deadline`.
    """
    if not sources:
        return model
    folded = {label: normalize(text) for label, text in sources.items()}
    model = _relabelled(model, folded)
    prepared: dict[str, PreparedSource] = {}
    deadline = repair_deadline()
    repaired = model.model_copy(deep=True)
    for element in repaired.elements():
        for index, citation in enumerate(element.citations):
            written, label = citation.excerpt, citation.label
            if not written or not sources.get(label) or label == ANSWERS_LABEL:
                continue
            if verify_normalized(written, folded[label]):
                continue
            if label not in prepared:
                if deadline_spent(deadline):
                    continue
                prepared[label] = prepare_source(sources[label])
            repair = faithful_repair(written, prepared[label], deadline)
            if repair is None:
                continue
            citation.excerpt = repair.span
            repaired.excerpt_repairs.append(
                ExcerptRepair(
                    element_id=element.id,
                    citation=index,
                    written=written,
                    similarity=round(repair.similarity, 3),
                    scan_complete=repair.complete,
                )
            )
    return repaired


def parse_and_validate(
    data: object,
    max_elements: int = MAX_ELEMENTS,
    normalize_ids: bool = False,
    sources: Mapping[str, str] = MappingProxyType({}),
    diagrams: Mapping[str, DiagramReading] = MappingProxyType({}),
    *,
    archived: bool = False,
    answer: bool = False,
) -> tuple[SystemModel | None, list[ValidationIssue]]:
    """Parse raw extraction output and run the validity gate.

    Returns ``(model, issues)``. The model is ready for analysis only when
    ``issues`` is empty; a model returned alongside issues exists solely so
    the repair pass has both the artifact and the errors. Schema-level
    failures return ``(None, issues)`` — fail closed, never a partial model.

    ``normalize_ids`` runs :func:`~katra.system_model.normalize_element_ids`
    over the parsed model first, making ``id-mismatch`` unreachable and
    returning the normalized model for the caller to carry forward. It is
    **off by default and on only where a model arrives from a model**: hand-
    authored artifacts — the golden corpus above all — want a mismatch
    reported, because there the two disagreeing fields are an authoring error
    a human should see rather than a slug to canonicalize. It carries the same
    decision for the label of an element's citation, which that pass snaps to the
    job's own spelling and sets to the one submitted source that holds the
    excerpt where its own does not, and for an asset tag that spells "no tag", which it
    drops: same flag, same reason, so a model arriving from a model has one
    policy about its spellings rather than two.
    The same flag runs the free-text rule over the text the model wrote
    (:func:`refused_text_issues`).

    ``archived`` says that ``data`` is a recorded emission. Only then does a
    control field written as a string read through the archive reader
    (:func:`~katra.system_model.control_from_text`). Otherwise the parse
    runs under :data:`~katra.system_model.LIVE_CONTEXT`, and a control written
    as a string is a ``schema`` issue that goes to repair.

    ``answer`` says that ``data`` is a model's answer, which fills the schema
    of three quote fields. An answer element that holds ``citations`` is then
    a ``schema`` issue. Otherwise, as for a stored file or the overlaid
    repair, an element in either shape reads.

    ``sources`` maps each of the job's source labels to that source's text. The
    keys are what a citation's ``label`` must name; the values are what its
    ``excerpt`` must be found in. Empty — the default — runs neither
    half, which is what a hand-authored model checked outside a job wants.

    **An ID two elements arrived with is refused before it is derived away.**
    Normalization gives each of them its own derived ID, and with the emitted
    ID gone the gate alone would see two well-formed elements and a dangling
    reference, with nothing to say why. So each element that carried a
    shared emitted ID is reported here as ``duplicate-id`` under its derived
    ID, ahead of the gate's own issues, and the references normalization left
    unresolved arrive beside it as ``invalid-reference``. Naming the elements
    rather than the ID they shared keeps the repair scoped to them and the
    references, which is the narrowest repair that can answer it (#961).
    """
    # A model's answer and a stored file hold each element's quote as three
    # fields, and the System Model holds it as ``citations``.
    try:
        model = SystemModel.model_validate(
            cited_model(data, answer=answer),
            context=None if archived else LIVE_CONTEXT,
        )
    except ValidationError as exc:
        issues = [
            ValidationIssue(
                code="schema",
                message=f"{'.'.join(str(part) for part in error['loc'])}: "
                f"{error['msg']}",
            )
            for error in exc.errors()
        ]
        return None, issues
    except ValueError as exc:
        return None, [ValidationIssue(code="schema", message=str(exc))]
    issues = []
    if normalize_ids:
        emitted = model.elements()
        shared = duplicate_ids(emitted)
        model = repair_excerpts(normalize_element_ids(model, sources), sources)
        # The deep copy keeps the walk order, so the two walks pair by position.
        issues = [
            ValidationIssue(
                code="duplicate-id",
                message=f"element {element.id!r} ({element.name!r}) arrived with"
                f" ID {before.id!r}, which {shared[before.id]} elements carried;"
                " every reference to that ID names none of them and was left"
                " unresolved, so name the element each reference means",
                element_id=element.id,
                field="id",
            )
            for before, element in zip(emitted, model.elements(), strict=True)
            if before.id in shared
        ]
    if normalize_ids:
        issues += refused_text_issues(model)
    return model, issues + validate(model, max_elements, sources, diagrams)


#: The fields that quote a source, which the free-text rule does not read: an
#: element's ``citations``, and the three quote fields of a model's answer. A
#: quote must match its source, and a source can hold an address.
QUOTING_FIELDS: frozenset[SourceField] = frozenset(get_args(SourceField))


def refused_text_issues(model: SystemModel) -> list[ValidationIssue]:
    """Each string the extraction wrote that the free-text rule refuses.

    The rule reads every field of each element but its citations, and each
    assumption (:mod:`katra.free_text`). Each issue names its element,
    so the repair stays on that element (:func:`repair_scope`). Only a model
    that arrives from a model meets it: an answer writes the submitter's words
    into an element's notes, and the rule does not judge a person's words.
    """
    placed = [
        *(
            (element.id, element.model_dump(mode="json"))
            for element in model.elements()
        ),
        *(
            (assumption.element_id, {"assumptions": assumption.model_dump(mode="json")})
            for assumption in model.assumptions
        ),
    ]
    return [
        ValidationIssue(
            code="refused-text",
            message=f"element {element_id!r}: {place} {reason}",
            element_id=element_id,
            field=place.split(".", 1)[0],
        )
        for element_id, data in placed
        for place, reason in free_text_faults(data, verbatim=QUOTING_FIELDS)
    ]


def _unmatched_stubs(
    stubs: Iterable[Mapping[str, Any]], model: Mapping[str, Any]
) -> list[Mapping[str, Any]]:
    """Each dropped stub for which ``model`` holds no element by the stub's
    ID, or by the slug rule of :func:`~katra.system_model.follow_by_slug`
    over :func:`~katra.system_model.stub_targets`."""
    held = dumped_ids(model)
    targets = stub_targets(sorted(held))
    unmatched = []
    for stub in stubs:
        slug = slug_or_none(stub["name"])
        if slug is None:
            unmatched.append(stub)
            continue
        stub_id = f"{stub['element_type']}:{slug}"
        candidates = targets.get(slug, [])
        followed = follow_by_slug(stub_id, held, candidates)
        if followed not in held:
            unmatched.append(stub)
    return unmatched


def kept_excerpt_repairs(
    previous: Mapping[str, Any],
    repaired: Mapping[str, Any],
    result: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    """The excerpt repairs of ``result``, a model after a repair, matched to
    its final citations by value.

    **The one reader of which excerpt repairs survive a repair.** Each record
    of the repair's own gate (``repaired``) comes first, at the index that
    its citation holds in ``result``. A record of the first gate
    (``previous``) stays only where ``result`` still holds its citation, at
    that citation's final index, and only where no record of the repair
    describes the same citation.
    """
    kept: dict[tuple[str, int], Mapping[str, Any]] = {}
    for model in (repaired, previous):
        for entry in model.get(EXCERPT_REPAIRS_FIELD, ()):
            quote = _citation_at(model, entry["element_id"], entry["citation"])
            index = _index_of(result, entry["element_id"], quote)
            if index is not None:
                kept.setdefault(
                    (entry["element_id"], index), {**entry, "citation": index}
                )
    return list(kept.values())


def _citation_at(model: Mapping[str, Any], element_id: str, index: int) -> Any:
    """The citation ``index`` of the element ``element_id`` of ``model``, or
    ``None``."""
    entry = dumped_element(model, element_id)
    citations = [] if entry is None else entry.get(CITATIONS_FIELD) or []
    return citations[index] if 0 <= index < len(citations) else None


def _index_of(model: Mapping[str, Any], element_id: str, quote: Any) -> int | None:
    """The index of the citation ``quote`` in the element ``element_id`` of
    ``model``, or ``None``."""
    entry = None if quote is None else dumped_element(model, element_id)
    citations = [] if entry is None else entry.get(CITATIONS_FIELD) or []
    return citations.index(quote) if quote in citations else None


def _with_unread_citations(
    repaired: Mapping[str, Any],
    before: Mapping[str, Any],
    shown: int,
    refused: Sequence[DroppedCitation],
) -> tuple[Mapping[str, Any], list[DroppedCitation]]:
    """``repaired``, with the citations of ``before`` that the repair did not
    read put back around the one it wrote in place of citation ``shown``,
    and the record of each citation that the gate refused (``refused``) and
    the repair did not read: code removes that citation. The element keeps
    the citation that the repair wrote."""
    held = list(before.get(CITATIONS_FIELD) or [])
    written = list(repaired.get(CITATIONS_FIELD) or [])
    if len(held) < 2 or len(written) != 1 or not 0 <= shown < len(held):
        return repaired, []
    faults = {fault.citation: fault for fault in refused}
    citations = []
    dropped = []
    for index, citation in enumerate(held):
        if index == shown:
            citations.extend(written)
        elif index in faults:
            dropped.append(faults[index])
        else:
            citations.append(citation)
    return {**repaired, CITATIONS_FIELD: citations}, dropped


#: What a repair may change (:func:`repair_scope`): the elements that the
#: issues name, or the whole model.
RepairScope = Literal["elements", "whole"]


def repair_scope(issues: Sequence[ValidationIssue]) -> tuple[RepairScope, list[str]]:
    """What a repair of these issues may change: the scope, and the elements it names.

    ``"elements"`` when every issue names an element: the repair may change
    those elements, add elements, and nothing else. ``"whole"`` when any issue
    has no element to name — a schema fault over the whole object, no trust
    zones, too many elements — because there is no narrower patch that could
    answer it, and a whole re-extraction is the honest reading rather than a
    preservation repair that preserved nothing.

    The flows through a named element are not in the scope.
    :func:`follow_new_ids` decides after the repair which of them the repair
    may change.
    """
    if any(issue.element_id is None for issue in issues):
        return "whole", []
    return "elements", sorted(
        {issue.element_id for issue in issues if issue.element_id}
    )


def follow_new_ids(
    previous: Mapping[str, Any], repaired: Mapping[str, Any], named: Collection[str]
) -> tuple[dict[str, str], set[str]]:
    """What the repair did to the IDs of the elements in ``named``: for
    each new ID, the ID in ``previous`` that it replaces, and the flows that
    the repair may change.

    An element is lost where fewer elements of ``repaired`` than of
    ``previous`` hold its ID. A lost element has a new ID where it and one
    added element are the same (:func:`_same_element`), and neither of them
    is the same as a third. A flow of ``repaired`` through that element has a
    new ID too. An ID that two elements held has no new one, because a
    reference to it names neither of them.

    The repair may change or leave out a flow through a lost element with no
    new ID, because the repair removed the element, or gave it a name that
    code cannot follow.
    """
    held = Counter(element["id"] for element in dumped_elements(previous))
    kept = Counter(element["id"] for element in dumped_elements(repaired))
    lost = [
        element
        for element in dumped_elements(previous)
        if element["id"] in named and kept[element["id"]] < held[element["id"]]
    ]
    added = [
        element for element in dumped_elements(repaired) if element["id"] not in held
    ]
    pairs = [
        (old["id"], new["id"])
        for old in lost
        for new in added
        if _same_element(old, new)
    ]
    matches = Counter(element_id for pair in pairs for element_id in pair)
    old_ids = {
        new: old for old, new in pairs if held[old] == matches[old] == matches[new] == 1
    }
    gone = {element["id"] for element in lost} - set(old_ids.values())
    free = {
        flow["id"]
        for flow in previous.get("data_flows", ())
        if gone & {flow["source"], flow["destination"]}
    }
    flow_ids = {}
    for flow in repaired["data_flows"]:
        moved = _with_ids(flow, old_ids)
        if moved != flow and slug_or_none(flow["name"]) is not None:
            # No validation here: the gate refuses a bad ID after the overlay.
            flow_ids[flow["id"]] = derive_element_id(DataFlow.model_construct(**moved))
    return old_ids | flow_ids, free


def _same_element(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """Whether ``new``, an element that a repair added, is the element ``old``
    under a new ID.

    An element that a flow can end at is the same where it has the same name
    and another type. A trust boundary is the same where it cites a quote that
    ``old`` cites. No other element is matched by its quote: a repair can put
    a different element in the place of the one it removed, with the same
    quote, and the flows of the removed element are not the flows of that one.
    """
    if {id_prefix(old["id"]), id_prefix(new["id"])} == {TrustBoundary.id_prefix}:
        return any(
            quote["excerpt"] and quote in old[CITATIONS_FIELD]
            for quote in new[CITATIONS_FIELD]
        )
    return (
        id_prefix(new["id"]) in ENDPOINT_PREFIXES
        and follow_by_slug(old["id"], (), [new["id"]]) == new["id"]
    )


#: The fields of an entry of a dumped System Model that hold an element ID.
IdField = Literal["id", "source", "destination", "trust_zone", "element_id"]
_ID_FIELDS: frozenset[IdField] = frozenset(get_args(IdField))


def _with_ids(entry: Mapping[str, Any], ids: Mapping[str, str]) -> dict[str, Any]:
    """``entry``, an entry of a dumped System Model, with the value of ``ids``
    in place of each element ID that is a key of it."""
    return {
        key: ids.get(value, value) if key in _ID_FIELDS else value
        for key, value in entry.items()
    }


def with_old_ids(
    repaired: Mapping[str, Any], old_ids: Mapping[str, str]
) -> dict[str, Any]:
    """``repaired``, a dumped System Model, with each new ID written as the
    ID it replaces (:func:`follow_new_ids`), so :func:`overlay_repair` finds each
    element of the first gate under its ID.
    :func:`~katra.system_model.normalize_element_ids` then derives the new IDs
    again."""
    return {
        key: [_with_ids(entry, old_ids) for entry in value]
        if isinstance(value, list)
        else value
        for key, value in repaired.items()
    }


def citation_faults(
    issues: Sequence[ValidationIssue], model: Mapping[str, Any]
) -> dict[str, list[DroppedCitation]]:
    """Each citation of ``model``, the dumped model that the gate refused,
    that an issue of the citation rule refuses, by element ID, as the record
    of its removal. The overlay removes each one that the repair pass did not
    read, and keeps its record (:func:`overlay_repair`)."""
    faults: dict[str, list[DroppedCitation]] = {}
    for issue in issues:
        if issue.element_id is None or issue.citation is None:
            continue
        entry = dumped_element(model, issue.element_id)
        citations = [] if entry is None else entry.get(CITATIONS_FIELD) or []
        if issue.citation >= len(citations):
            continue
        faults.setdefault(issue.element_id, []).append(
            DroppedCitation(
                element_id=issue.element_id,
                citation=issue.citation,
                label=citations[issue.citation].get("label", ""),
                code=issue.code,
            )
        )
    return faults


def shown_citations(issues: Sequence[ValidationIssue]) -> dict[str, int]:
    """The citation of each element that the repair pass reads, by element
    ID: the first citation that an issue names. An element that no issue of
    the citation rule names shows its first citation, and is not here.

    A model's answer holds one quote for each element, so the repair pass
    reads one citation of an element with several
    (:func:`~katra.system_model.emitted_element`), and
    :func:`overlay_repair` puts the others back.
    """
    shown: dict[str, int] = {}
    for issue in issues:
        if issue.element_id is None or issue.citation is None:
            continue
        shown[issue.element_id] = min(
            issue.citation, shown.get(issue.element_id, issue.citation)
        )
    return shown


def overlay_repair(
    previous: Mapping[str, Any],
    repaired: Mapping[str, Any],
    scope: RepairScope,
    implicated: Collection[str],
    shown: Mapping[str, int],
    refused: Mapping[str, Sequence[DroppedCitation]],
) -> tuple[dict[str, Any], list[str]]:
    """The model after a repair: ``repaired`` laid over ``previous``, the
    model that the first gate held, and the IDs of the elements put back.

    **The one overlay of a repair**, on either ``scope``. Each step runs
    once, in order:

    1. **Each element is built once.** On the ``elements`` scope an element
       the repair may not change reads as ``previous`` holds it
       (``implicated`` holds each one that it may change, from
       :func:`repair_scope` and :func:`follow_new_ids`): the repair is asked
       to leave it out, so one it returned changed is put back, and its ID is
       returned so the report can say so (#675 D01). An element that the
       repair read keeps every field the repair returned, deleted included;
       its one citation goes in at the index the view showed (``shown``,
       :func:`shown_citations`), each other citation of ``previous`` comes
       back, and each refused citation that the repair did not read
       (``refused``, :func:`citation_faults`) is removed, with one
       ``dropped_citations`` record each. On the ``whole`` scope the repair
       read each element. An element that the repair added is kept, since a
       dangling reference is sometimes answered by the element it pointed
       at, and a repointed flow arrives as a deleted flow and a new one.
       ``assumptions`` follow their elements: an element put back keeps the
       first pass's entries, and every other entry is the repair's own.
    2. **The zone that code wrote** comes back exactly as it was, with its
       Assumption and ``covering_zone``, in place of whatever the repair
       returned under its ID, and ``stripped_stubs`` comes back. The gate's
       citation skip then holds only for that unchanged zone.
    3. **``dropped_citations``** also takes a record of each citation that
       the repair did not read, of an element whose ID the final model does
       not hold (:func:`_removed_citations`).
    4. **``dropped_stubs``** is each first-gate record for which the final
       model holds no element by the stub's ID or slug.
    5. **``excerpt_repairs``** comes from the final citations, by
       :func:`kept_excerpt_repairs`.

    Both models are JSON dumps, ``previous`` normalized.
    """
    named = set(implicated) if scope == "elements" else None
    result: dict[str, Any] = dict(repaired)
    dropped = list(previous.get(DROPPED_CITATIONS_FIELD, ()))
    restored: list[str] = []
    kept_ids: set[str] = set()
    # An element that the repair gave another type is in another group.
    first = {entry["id"]: entry for entry in dumped_elements(previous)}
    for group in ELEMENT_GROUPS:
        before = {entry["id"]: entry for entry in previous.get(group, ())}
        after = {entry["id"]: entry for entry in repaired.get(group, ())}
        for element_id, entry in after.items():
            if element_id in first and (named is None or element_id in named):
                after[element_id], lost = _with_unread_citations(
                    entry,
                    first[element_id],
                    shown.get(element_id, 0),
                    refused.get(element_id, ()),
                )
                dropped.extend(record.model_dump(mode="json") for record in lost)
        built = []
        for element_id, entry in (before if named is not None else after).items():
            if named is not None and element_id not in named:
                if element_id in after and after[element_id] != entry:
                    restored.append(element_id)
                kept_ids.add(element_id)
                built.append(entry)
                continue
            if element_id in after:
                built.append(after[element_id])
        if named is not None:
            built += [
                entry for element_id, entry in after.items() if element_id not in before
            ]
        result[group] = built
    kept_assumptions = [
        entry
        for entry in previous.get("assumptions", ())
        if entry["element_id"] in kept_ids
    ]
    kept_pairs = {
        (entry["element_id"], entry["attribute"]) for entry in kept_assumptions
    }
    result["assumptions"] = kept_assumptions + [
        entry
        for entry in repaired.get("assumptions", ())
        if entry["element_id"] not in kept_ids
        or (entry["element_id"], entry["attribute"]) not in kept_pairs
    ]
    result[STRIPPED_STUBS_FIELD] = list(previous.get(STRIPPED_STUBS_FIELD, ()))
    zone_id = previous.get(COVERING_ZONE_FIELD)
    result[COVERING_ZONE_FIELD] = zone_id
    if zone_id is not None:
        zone = next(
            b for b in previous.get("trust_boundaries", ()) if b["id"] == zone_id
        )
        result["trust_boundaries"] = [
            b for b in result["trust_boundaries"] if b["id"] != zone_id
        ] + [zone]
        result["assumptions"] = [
            a for a in result["assumptions"] if a["element_id"] != zone_id
        ] + [a for a in previous.get("assumptions", ()) if a["element_id"] == zone_id]
    result[DROPPED_CITATIONS_FIELD] = dropped + _removed_citations(
        previous, dumped_ids(result), shown, refused
    )
    result[DROPPED_STUBS_FIELD] = _unmatched_stubs(
        previous.get(DROPPED_STUBS_FIELD, ()), result
    )
    result[EXCERPT_REPAIRS_FIELD] = kept_excerpt_repairs(previous, repaired, result)
    return result, sorted(restored)


def _removed_citations(
    previous: Mapping[str, Any],
    held: Collection[str],
    shown: Mapping[str, int],
    refused: Mapping[str, Sequence[DroppedCitation]],
) -> list[dict[str, Any]]:
    """The record of each citation of ``previous`` that the repair did not
    read, of an element whose ID is not in ``held``, the IDs of the final
    model.

    Code cannot tell an element that the repair removed on purpose from one
    that it gave a new name, so both get their records. A citation that the
    gate refused keeps the record of that refusal.
    """
    records = []
    for element in dumped_elements(previous):
        element_id = element["id"]
        if element_id in held:
            continue
        faults = {fault.citation: fault for fault in refused.get(element_id, ())}
        records += [
            faults.get(index)
            or DroppedCitation(
                element_id=element_id,
                citation=index,
                label=citation["label"],
                code=ELEMENT_REMOVED,
            )
            for index, citation in enumerate(element[CITATIONS_FIELD])
            if index != shown.get(element_id, 0)
        ]
    return [record.model_dump(mode="json") for record in records]


def control_flag_stated(flag: UnbasedControl, model: SystemModel) -> bool:
    """Whether ``model`` still states the control value that ``flag`` names:
    the attribute reads ``stated`` and holds the value, cut to
    :data:`~katra.system_model.CONTROL_VALUE_MAX_CHARS`.

    The gate flags the model that extraction wrote, and a later writer, such
    as an answer or a Control, can change the value. The assembly keeps a flag
    only where this holds, and the load check of a Report refuses a flag where
    it does not.
    """
    held = model.attribute_value(flag.element_id, flag.attribute)
    return (
        held is not None
        and held_state(held) == "stated"
        and held_text(held)[:CONTROL_VALUE_MAX_CHARS] == flag.value
    )


def attribute_flag_stated(flag: UnbasedAttribute, model: SystemModel) -> bool:
    """Whether ``model`` still states the value that ``flag`` names, with no
    Assumption on it.

    A later writer, such as an answer, can change the value or add the
    Assumption. The assembly keeps a flag only where this holds, and the load
    check of a Report refuses a flag where it does not.
    """
    held = model.attribute_value(flag.element_id, flag.attribute)
    assumed = (flag.element_id, flag.attribute) in model.assumed_attributes()
    return held == flag.value and not assumed


def self_contained_issues(report: Report) -> list[str]:
    """Each way the envelope and the blocks of ``report`` disagree with its
    embedded model and catalog: the load checks of a Report.

    The load checks are a part of the validity gate (ADR 0184). A duplicate
    Element ID refuses the Report before the checks of the embedded model
    (:func:`_model_issues`), because the typed graph holds one element for
    each ID. Where no Element ID repeats, those checks run, and the checks of
    the grounds and of the Sources of the claims read one typed graph.
    """
    issues = _envelope_issues(report)
    elements = report.system_model.elements()
    known_ids = [element.id for element in elements]
    for block in report.analyses:
        issues += block.block_issues(known_ids)
    duplicates = [
        f"the embedded system model holds element ID {element_id!r} {count}"
        " times; each Element ID must be unique"
        for element_id, count in duplicate_ids(elements).items()
    ]
    if duplicates:
        return issues + duplicates
    return issues + _model_issues(report)


def _model_issues(report: Report) -> list[str]:
    """Every ground resolves in the evidence catalog of the embedded model,
    every recorded contradiction stands, and the Sources of each block are
    the ones its claims' grounds give.

    The ground check is the one that the fan-in runs
    (:func:`~katra.evidence.graph_ground_issues`), so a loaded report is held
    to what the service that wrote it was held to: an unknown on an attribute
    the model states, or a crossing the model never derives, does not ride in
    through a file.
    """
    # katra.evidence and katra.report_marks import this module.
    from katra.evidence import graph_ground_issues
    from katra.report_marks import claim_sources

    graph = report.graph()
    claims = [claim for block in report.analyses for claim in block.all_claims()]
    return (
        graph_ground_issues(claims, graph)
        + _extracted_value_issues(report.system_model)
        + _rule_version_issues(report)
        + _contradiction_issues(report)
        + _projection_issues(report)
        + [
            f"the {block.framework} block's claim_sources do not match the"
            " Sources its claims' grounds name"
            for block in report.analyses
            if block.claim_sources is not None
            and block.claim_sources != claim_sources(block.all_claims(), graph)
        ]
    )


def _rule_version_issues(report: Report) -> list[str]:
    """Each version of the rules of a lead that is not the version of this
    service.

    A reader computes the leads of a Report again from its model and its
    catalog, and the code holds no older rule. So a load refuses an assertion
    record of another ``scope_rule_version``, or of none, and a block of
    another ``candidate_rules_version``, as it refuses a record of another
    ``projection_version`` (:func:`_contradiction_issues`). A block with no
    version is that of a stub, or of a report older than schema 4.13. It loads
    only where ``answered_candidates`` and ``unresolved_candidates`` hold no
    entry. Each entry comes from an ID that a lane agent gave for a **Candidate**,
    so rules ran, and nothing says which.
    """
    # katra.frameworks and katra.scopes import this module.
    from katra.frameworks import PACKAGES
    from katra.scopes import SCOPE_RULE_VERSION

    issues = []
    record = report.assertions
    if record is not None and record.scope_rule_version != SCOPE_RULE_VERSION:
        held = record.scope_rule_version or "none"
        issues.append(
            f"the embedded assertions are of scope rule version {held}, and this"
            f" service reads version {SCOPE_RULE_VERSION} only"
        )
    for block in report.analyses:
        package = PACKAGES.get(block.framework)
        version = block.candidate_rules_version
        if package is None or version == package.candidate_rules_version:
            continue
        if version is None:
            if block.answered_candidates or block.unresolved_candidates:
                issues.append(
                    f"the {block.framework} block states which candidates its"
                    " claims answer, and it holds no candidate rules version, so"
                    " the rules that gave the candidates are not known"
                )
            continue
        issues.append(
            f"the {block.framework} block is of candidate rules version {version},"
            f" and this service reads version {package.candidate_rules_version} only"
        )
    return issues


def _contradiction_issues(report: Report) -> list[str]:
    """A loaded report still names every graph contradiction it carries.

    The same rule ``_model_issues`` applies to grounds: the service that
    wrote the report recorded these, and re-deriving them here is what
    stops a report whose ``authentication`` says one thing and whose rows
    say the opposite from riding in through a file with the finding
    stripped out.

    **A record of another ``projection_version`` is refused**, with one
    issue that names both versions, as a job of another schema version is.
    :func:`~katra.assertions.contradictions` computes the projection with the
    rules of this service only, so no check can read such a record under the
    rules that wrote it.
    """
    # katra.assertions imports this module.
    from katra.assertions import PROJECTION_VERSION, contradiction_issues

    if report.assertions is None:
        return []
    if report.assertions.projection_version != PROJECTION_VERSION:
        version = report.assertions.projection_version
        refusal = (
            f"the embedded assertions are of projection version {version}, and"
            f" this service reads version {PROJECTION_VERSION} only"
        )
        return [refusal]
    found = {
        issue.message
        for issue in contradiction_issues(
            report.assertions.catalog, report.system_model
        )
    }
    recorded = {
        issue.message
        for issue in report.assertions.issues
        if issue.code == "graph-contradiction"
    }
    return [
        f"the embedded assertions do not name a contradiction this service"
        f" derives: {message}"
        for message in sorted(found - recorded)
    ]


def _extracted_value_issues(model: SystemModel) -> list[str]:
    """``extracted_values`` names each attribute once, each one an attribute of
    text or of a control that the embedded model holds, and it names each
    attribute that an answer settled."""
    places = [(entry.element_id, entry.attribute) for entry in model.extracted_values]
    elements = {element.id: element for element in model.elements()}
    return (
        [
            f"extracted_values names {attribute!r} of {element_id!r} {count} times"
            for (element_id, attribute), count in Counter(places).items()
            if count > 1
        ]
        + [
            f"extracted_values names {attribute!r} of {element_id!r}, which is not an"
            " attribute of text or of a control in the embedded system model"
            for element_id, attribute in dict.fromkeys(places)
            if not isinstance(
                getattr(elements.get(element_id), attribute, None), str | ElementControl
            )
        ]
        + [
            _no_extracted_value(element_id, attribute)
            for element_id, attribute in sorted(answered_places(model) - {*places})
        ]
    )


def _no_extracted_value(element_id: str, attribute: str) -> str:
    return (
        f"extracted_values holds no value for {attribute!r} of {element_id!r},"
        " which a projection or an answer wrote"
    )


def _projection_issues(report: Report) -> list[str]:
    """The record of the projections agrees with the catalog and the model.

    It holds one outcome for each projection of the catalog, in order. The
    status is one that the effect of the projection can give, and the effective
    value is one that the status can give. A projection that wrote its
    attribute has an extracted value. The extracted value itself, a refusal of
    the gate and its codes have no second record, so no check can compare them.
    A record of another ``projection_version`` gets its refusal from
    :func:`_contradiction_issues`.
    """
    # katra.assertions imports this module.
    from katra.assertions import (
        PROJECTION_EFFECT,
        PROJECTION_VERSION,
        graph_value,
        project,
    )

    record, model = report.assertions, report.system_model
    if record is None or record.projection_version != PROJECTION_VERSION:
        return []
    if record.projections is None:
        return ["the embedded assertions hold no record of the projections"]
    wanted = project(record.catalog)
    if [(found.element_id, found.attribute) for found in record.projections] != [
        (projection.element_id, projection.attribute) for projection in wanted
    ]:
        refusal = (
            "the record of the projections does not name each projection of the"
            " embedded catalog once, in order"
        )
        return [refusal]
    answered = answered_places(model)
    kept = {(entry.element_id, entry.attribute) for entry in model.extracted_values}
    elements = {element.id: element for element in model.elements()}
    issues = []
    for projection, outcome in zip(wanted, record.projections, strict=True):
        place = (projection.element_id, projection.attribute)
        value = getattr(elements.get(place[0]), place[1], None)
        status = outcome.status
        if not isinstance(value, str | ElementControl):
            issues.append(
                f"the projection into {place[1]!r} of {place[0]!r} names no"
                " attribute of the embedded system model"
            )
            continue
        reading = held_state(value)
        possible = (
            {"answered"}
            if place in answered
            else {
                "leave": {"held-back"},
                "qualify": {"qualified", "rejected"},
                "write": {"applied", "guarded", "rejected"},
            }[PROJECTION_EFFECT[projection.reason]]
        )
        proposed = graph_value(projection.attribute, projection.value)
        agrees = (
            status in possible
            and bool(outcome.gate_codes) == (status == "rejected")
            and (status != "applied" or value == proposed)
            and (status != "qualified" or reading == "unverified")
            and (
                status != "guarded"
                or (held_state(proposed) == "stated" and reading != "stated")
            )
        )
        if not agrees:
            issues.append(
                f"the status {status!r} of the projection into {place[1]!r} of"
                f" {place[0]!r} does not agree with the embedded catalog and"
                " system model"
            )
        if status in ("applied", "qualified", "guarded") and place not in kept:
            issues.append(_no_extracted_value(*place))
    return issues


def _envelope_issues(report: Report) -> list[str]:
    issues = []
    if report.boundary_crossings != report.system_model.boundary_crossings():
        issues.append(
            "boundary_crossings do not match the crossings derived from"
            " the embedded system model"
        )
    issues += [
        f"unbased control {flag.attribute!r} on {flag.element_id!r} names a"
        " value the embedded system model does not state"
        for flag in report.unbased_controls or ()
        if not control_flag_stated(flag, report.system_model)
    ]
    issues += [
        f"unbased attribute {flag.attribute!r} on {flag.element_id!r} names a"
        " value the embedded system model does not state, or one it assumes"
        for flag in report.unbased_attributes or ()
        if not attribute_flag_stated(flag, report.system_model)
    ]
    known = {element.id for element in report.system_model.elements()}
    issues += [
        f"analyst_added names {element_id!r}, which is not an element of"
        " the embedded system model"
        for element_id in report.analyst_added
        if element_id not in known
    ]
    element_count = len(report.system_model.elements())
    if report.elements_analyzed != element_count:
        issues.append(
            f"elements_analyzed={report.elements_analyzed} does not match the"
            f" embedded system model's {element_count} elements"
        )
    return issues + _selection_issues(report)


def _selection_issues(report: Report) -> list[str]:
    """The blocks are the job's frameworks, in order, once each.

    This is the envelope's version of "no partial report": a framework that
    produced nothing cannot be dropped quietly, because a caller who named
    two and reads one has no field that says which half is missing. Order is
    checked as well as membership, since ``analyses`` is a list precisely so
    that a dropped entry is visible.
    """
    asked = [selection.name for selection in report.job.frameworks]
    answered = [block.framework for block in report.analyses]
    if answered == asked:
        return []
    return [f"analyses answer {answered!r}, but the job selected {asked!r}"]
