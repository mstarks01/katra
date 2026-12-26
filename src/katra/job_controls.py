"""A job's copy of the Controls it applies, and the match of each scope to
the job's model (ADRs 0124 and 0127).

A submission names Controls by ID, and the job copies each one into the
object ``<owner-id>/<job-id>/controls.json``: the document and the version
check of each row. The store writes the copy once, so a later edit or
delete of a Control changes no job.

The model exists only after the extraction. So the pause offers each copied
Control with its :class:`ScopeMatch`, and a pause save states one
:data:`ControlResolution` for each copy, which the job row keeps in
``control_scopes``. A job with no stated resolution takes the default that
the match gives. :func:`resolutions` is the one reader of both.

Each applied Control then writes its facts onto the elements it resolves to,
where the fact is open (ADR 0125). :func:`control_facts` is the one reader of
what each Control writes, and the job row keeps the result with each fact's
state in ``control_facts``.

The run reads each applied Control as an :class:`AppliedControl`. A ticked
row is true as the owner states it, and code decides which finding it
covers, with no model call (ADR 0172). :func:`covering_rows` is the one
reader of which rows cover a finding, and :func:`row_outcome` the one
reader of what became of a row.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Any, Literal, NamedTuple, Self, TypeVar, cast, get_args

from pydantic import BaseModel, ConfigDict, Field

from katra.answer_sets import AnswerSet
from katra.assertions import AssertionCatalog
from katra.claims import (
    Claim,
    FrameworkAnalysis,
    MitigatingRow,
    RuledClaim,
    UnknownKey,
)
from katra.controls import (
    CONTROL_ID,
    SCOPE_WORDS,
    Control,
    ControlDocument,
    ControlRow,
    ControlScope,
    scope_phrase,
)
from katra.fact_answers import (
    FactAnswer,
    fact_label,
    key_ref,
    merged_facts,
    with_element,
)
from katra.fact_writes import check_fact_answers
from katra.frameworks import (
    PACKAGES,
    FrameworkName,
    FrameworkPackage,
    framework_display_name,
    framework_names,
)
from katra.graph_api import (
    RecordGraph,
    SystemGraph,
    graph_element_names,
    graph_elements,
    graph_endpoint_nodes,
)
from katra.links import ControlLines
from katra.model_size import MAX_ELEMENTS
from katra.open_facts import open_attribute
from katra.system_model import (
    ELEMENT_ID,
    ELEMENT_ID_MAX_CHARS,
    UNKNOWN,
    ZONE_ATTRIBUTE,
    SystemModel,
    element_prefix,
    is_zone,
)

#: How a scope that applies reached its element. ``application`` needs no
#: element; ``owner-mapped`` is an element the owner chose at the pause.
MatchOutcome = Literal[
    "application", "matched-by-name", "matched-by-alias", "owner-mapped"
]

#: Why a scope found no element: no element of its type carries the name or
#: an alias, or its zone matched and no element holds the zone.
NoMatch = Literal["missing-element", "empty-zone"]

#: Why a copied Control does not apply to the job. ``unticked`` is a scope
#: that matched with no element ticked: the owner left it out, or a zone
#: holds only candidates that the default does not tick.
LeftOutReason = Literal["missing-element", "empty-zone", "unticked"]

#: How a person reads each match outcome, on the pause and in the report.
MATCH_MEANINGS: Mapping[MatchOutcome, str] = MappingProxyType(
    {
        "application": "it applies with no match",
        "matched-by-name": "an element of this description has its name",
        "matched-by-alias": "an element of this description has one of its aliases",
        "owner-mapped": "you chose the element at the pause",
    }
)

#: How a person reads each reason a Control is left out, on the pause and in
#: the report.
LEFT_OUT_MEANINGS: Mapping[LeftOutReason, str] = MappingProxyType(
    {
        "missing-element": "no element of this description has the name or an alias",
        "empty-zone": "the trust boundary holds no element of this description",
        "unticked": "it is not ticked",
    }
)

#: Why an element is a candidate of a zone scope: its zone is stated, its
#: zone is an inference, or no source placed it.
CoverReason = Literal["stated-zone", "zone-inferred", "no-zone-stated"]

#: How the pause reads each reason, beside a candidate.
COVER_MEANINGS: Mapping[CoverReason, str] = MappingProxyType(
    {
        "stated-zone": "a source places this element in the trust boundary",
        "zone-inferred": "the service inferred this placement",
        "no-zone-stated": "no source places this element",
    }
)

#: The refusal of a submission that names a Control the owner does not
#: hold. One sentence for a deleted Control and for another owner's ID,
#: which names no ID.
CONTROL_GONE = (
    "A Control that this analysis names is no longer in Controls. Remove it"
    " from the analysis to continue."
)

#: The refusal of a pause save that names a Control the job did not copy. It
#: names no ID either.
NOT_COPIED = "The save names a Control that this analysis did not copy."

_ElementId = Annotated[str, Field(max_length=ELEMENT_ID_MAX_CHARS, pattern=ELEMENT_ID)]


def changes_nothing(copy: CopiedControl, frameworks: Iterable[str]) -> bool:
    """Whether ``copy`` would change nothing in an analysis of ``frameworks``:
    it states no fact, and no ticked row of it names one of them. A row of
    another package version is not ticked. The form page states the same
    rule in ``form_controls.js`` over ``current_rows``, and
    ``test_the_form_and_the_service_agree_on_a_control_that_changes_nothing``
    holds the two against each other."""
    names = set(frameworks)
    return not copy.document.facts and not any(
        row.ticked and row.framework in names for row in copy.rows
    )


def not_for_this_analysis(name: str) -> str:
    """The refusal of a submission that names a Control that changes nothing."""
    return (
        f"The Control “{name}” states no fact and covers no framework of this"
        " analysis at the version this service carries, so it changes nothing"
        " here. Untick it, choose a framework it covers, or edit its rows in"
        " Controls."
    )


class CopiedRow(BaseModel):
    """One row of a copied Control, with whether its package version is the
    version this build carries. A row of another version is offered
    unticked, so a renumbered unit never passes with a new meaning."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    framework: str
    unit: str
    version: str
    ticked: bool


def current_row(row: ControlRow) -> bool:
    """Whether ``row`` names the package version this build carries. A copy
    ticks a row by it, and the form page reads it through ``control_view``."""
    if row.framework not in PACKAGES:
        return False
    return PACKAGES[cast(FrameworkName, row.framework)].version == row.version


class CopiedControl(BaseModel):
    """One Control as the job copied it at the submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document: ControlDocument
    rows: list[CopiedRow]

    @property
    def id(self) -> str:
        return self.document.id

    @classmethod
    def of(cls, control: Control) -> Self:
        """The copy of ``control``."""
        document = control.document
        return cls(
            document=document,
            rows=[
                CopiedRow(
                    framework=row.framework,
                    unit=row.unit,
                    version=row.version,
                    ticked=current_row(row),
                )
                for row in document.rows
            ],
        )


class CoveredElement(BaseModel):
    """One candidate of a zone scope: the element, why it is a candidate,
    and whether the Control covers it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    element: _ElementId
    reason: CoverReason
    ticked: bool


#: Whether a copied Control applies to the job, or the job leaves it out.
ResolutionState = Literal["applied", "left-out"]


class AppliedScope(BaseModel):
    """A copied Control that applies, and what it resolved to. ``element`` is
    ``""`` for the whole application, and ``covers`` lists a zone's
    candidates."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    state: Literal["applied"] = "applied"
    control: str = Field(pattern=CONTROL_ID)
    outcome: MatchOutcome
    element: Annotated[str, Field(max_length=ELEMENT_ID_MAX_CHARS)] = ""
    covers: list[CoveredElement] = Field(default_factory=list)

    def element_ids(self) -> tuple[str, ...]:
        """The elements the Control covers: the element of an element scope,
        each ticked element of a zone, and none for the whole application."""
        if is_zone(self.element):
            return tuple(cover.element for cover in self.covers if cover.ticked)
        return (self.element,) if self.element else ()

    @property
    def meaning(self) -> str:
        """How a person reads the outcome."""
        return MATCH_MEANINGS[self.outcome]


class LeftOutScope(BaseModel):
    """A copied Control that does not apply, and why."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    state: Literal["left-out"] = "left-out"
    control: str = Field(pattern=CONTROL_ID)
    reason: LeftOutReason

    @property
    def meaning(self) -> str:
        """How a person reads the reason."""
        return LEFT_OUT_MEANINGS[self.reason]


ControlResolution = Annotated[AppliedScope | LeftOutScope, Field(discriminator="state")]


class ControlScopeEntry(BaseModel):
    """One Control in a pause save's ``control_scopes``: the element it
    resolves to, ``""`` for the whole application, and for a zone the elements
    the owner ticked. A zone with no ticked element is left out."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    control: str = Field(pattern=CONTROL_ID)
    element: Annotated[str, Field(max_length=ELEMENT_ID_MAX_CHARS)] = ""
    ticked: list[_ElementId] = Field(
        default_factory=list, max_length=MAX_ELEMENTS, fail_fast=True
    )


@dataclass(frozen=True)
class ScopeMatch:
    """What a scope matches in a model. ``element`` is ``""`` where nothing
    matched or the scope is the whole application. ``covers`` lists a zone's
    candidates with the default ticks, and ``choices`` the elements of the
    scope's type that the owner can map a ``missing-element`` scope to."""

    outcome: MatchOutcome | NoMatch
    element: str = ""
    covers: tuple[CoveredElement, ...] = ()
    choices: tuple[str, ...] = ()


def zone_covers(graph: SystemGraph, boundary_id: str) -> tuple[CoveredElement, ...]:
    """The candidates of a zone scope matched to ``boundary_id``: each
    element whose stated zone it is, ticked, each element whose inferred zone
    it is, and each element no source placed, unticked."""
    inferred = graph.assumed_zones()
    covers = []
    for node in graph_endpoint_nodes(graph):
        zone = graph.attribute(node.id, ZONE_ATTRIBUTE).value
        reason: CoverReason
        if zone == boundary_id:
            reason = "zone-inferred" if node.id in inferred else "stated-zone"
        elif zone == UNKNOWN:
            reason = "no-zone-stated"
        else:
            continue
        covers.append(
            CoveredElement(
                element=node.id, reason=reason, ticked=reason == "stated-zone"
            )
        )
    return tuple(covers)


def scope_graph(model: SystemModel) -> SystemGraph:
    """The typed graph that a scope of a Control reads: the model as given,
    with no catalog. The match, the zone candidates, the resolutions, the
    section of a report and the name of an element in a refusal each read it,
    so a scope that the owner ticks is the scope that the run resolves."""
    return RecordGraph.of_projected(model, None)


def _holds_nothing(covers: Sequence[CoveredElement]) -> bool:
    """Whether a zone with the candidates ``covers`` is an empty zone: no
    element has the zone, stated or inferred."""
    return all(cover.reason == "no-zone-stated" for cover in covers)


def _reached_by(scope: ControlScope, element: str) -> MatchOutcome:
    """How ``scope`` reached ``element``: its name, an alias, or the owner's
    choice."""
    if element == scope.name_id():
        return "matched-by-name"
    if element in scope.alias_ids():
        return "matched-by-alias"
    return "owner-mapped"


def match_scope(scope: ControlScope, graph: SystemGraph) -> ScopeMatch:
    """Match ``scope`` to the model of ``graph`` by element ID: the name,
    then each alias.

    **The one rule of a scope match** (ADR 0124). An ID is equal or it is
    not, so a similar name proposes nothing.
    """
    if scope.type == "application":
        return ScopeMatch("application")
    held = graph_elements(graph)
    element = next(
        (id_ for id_ in (scope.name_id(), *scope.alias_ids()) if id_ in held), ""
    )
    if not element:
        choices = tuple(id_ for id_ in held if element_prefix(id_) == scope.type)
        return ScopeMatch("missing-element", choices=choices)
    outcome = _reached_by(scope, element)
    if not is_zone(element):
        return ScopeMatch(outcome, element)
    covers = zone_covers(graph, element)
    if _holds_nothing(covers):
        return ScopeMatch("empty-zone", element, covers)
    return ScopeMatch(outcome, element, covers)


def _applied(
    control: str, outcome: MatchOutcome, element: str, covers: Sequence[CoveredElement]
) -> ControlResolution:
    """The resolution of a scope that reached ``element``. A zone applies
    only with a ticked element: an empty zone, or a zone with no tick, is
    left out."""
    if is_zone(element) and not any(cover.ticked for cover in covers):
        return LeftOutScope(
            control=control,
            reason="empty-zone" if _holds_nothing(covers) else "unticked",
        )
    return AppliedScope(
        control=control, outcome=outcome, element=element, covers=list(covers)
    )


def default_resolution(copy: CopiedControl, graph: SystemGraph) -> ControlResolution:
    """What ``copy`` resolves to where no save stated it: the match, with
    its default ticks, and a scope with no match left out with its reason."""
    found = match_scope(copy.document.scope, graph)
    match found.outcome:
        case "missing-element" | "empty-zone" as reason:
            return LeftOutScope(control=copy.id, reason=reason)
        case outcome:
            return _applied(copy.id, outcome, found.element, found.covers)


def _stated(
    copy: CopiedControl, entry: ControlScopeEntry, graph: SystemGraph
) -> ControlResolution:
    """The resolution an entry of a save states for ``copy``, or a
    :class:`ValueError` that names the fault."""
    name = copy.document.name
    scope = copy.document.scope
    if scope.type == "application":
        if entry.element or entry.ticked:
            raise ValueError(
                f"“{name}” protects {scope_phrase(scope)}, so it names no element."
            )
        return AppliedScope(control=copy.id, outcome="application")
    if element_prefix(entry.element) != scope.type:
        words = SCOPE_WORDS[scope.type]
        raise ValueError(
            f"“{name}” protects {words.article.lower()} {words.noun}, and"
            f" {entry.element} is not one."
        )
    if entry.element not in graph_elements(graph):
        raise ValueError(f"{entry.element} is not an element of this model.")
    outcome = _reached_by(scope, entry.element)
    if not is_zone(entry.element):
        if entry.ticked:
            raise ValueError(f"“{name}” protects one element, so it ticks none.")
        return AppliedScope(control=copy.id, outcome=outcome, element=entry.element)
    candidates = zone_covers(graph, entry.element)
    outside = set(entry.ticked) - {cover.element for cover in candidates}
    if outside:
        raise ValueError(
            f"“{name}” ticks an element outside the list of its trust boundary: {min(outside)}."
        )
    ticked = set(entry.ticked)
    covers = [
        cover.model_copy(update={"ticked": cover.element in ticked})
        for cover in candidates
    ]
    return _applied(copy.id, outcome, entry.element, covers)


def resolve_scopes(
    entries: Sequence[ControlScopeEntry],
    copies: Sequence[CopiedControl],
    graph: SystemGraph,
) -> list[ControlResolution]:
    """The resolution of each copy that a pause save's ``entries`` state, in
    the copies' order, or a :class:`ValueError` that names the first fault.

    An entry names a Control the job holds, once. A copy with no entry is
    left out: with the reason its default gives where the default leaves it
    out, else ``unticked``. Many Controls may resolve to one element.
    """
    held = {copy.id for copy in copies}
    named: dict[str, ControlScopeEntry] = {}
    for entry in entries:
        if entry.control not in held:
            raise ValueError(NOT_COPIED)
        if entry.control in named:
            raise ValueError("The save names one Control twice.")
        named[entry.control] = entry
    stated: list[ControlResolution] = []
    for copy, default in zip(copies, resolutions(copies, None, graph), strict=True):
        if copy.id in named:
            stated.append(_stated(copy, named[copy.id], graph))
        elif isinstance(default, LeftOutScope):
            stated.append(default)
        else:
            stated.append(LeftOutScope(control=copy.id, reason="unticked"))
    return stated


def resolutions(
    copies: Sequence[CopiedControl],
    scopes: Sequence[ControlResolution] | None,
    graph: SystemGraph,
) -> list[ControlResolution]:
    """The resolution of each copy, in the copies' order.

    **The one reader of what a job's Controls resolve to.** ``scopes`` is
    what the job row holds: the resolution a pause save stated for each copy,
    or ``None`` where no save stated one, and each copy takes its default.
    """
    if scopes is None:
        return [default_resolution(copy, graph) for copy in copies]
    stated = {scope.control: scope for scope in scopes}
    return [stated[copy.id] for copy in copies]


def control_offer(
    copies: Sequence[CopiedControl],
    scopes: Sequence[ControlResolution] | None,
    graph: SystemGraph,
) -> list[dict[str, object]]:
    """What the pause shows of each copied Control: its scope as authored,
    its match against the model of ``graph`` with the choices, its resolution, and its
    rows with their version check and the name a page shows for the framework
    of each row. :func:`zone_offer` lists the candidates of each zone that an
    offer names."""
    names = graph_element_names(graph)
    offer: list[dict[str, object]] = []
    for copy, resolution in zip(
        copies, resolutions(copies, scopes, graph), strict=True
    ):
        found = match_scope(copy.document.scope, graph)
        offer.append(
            {
                "id": copy.id,
                "name": copy.document.name,
                "scope": copy.document.scope.model_dump(mode="json"),
                "scope_phrase": scope_phrase(copy.document.scope),
                "match": found.outcome,
                "element": (
                    {"id": found.element, "name": names[found.element]}
                    if found.element
                    else None
                ),
                "choices": [
                    {"id": choice, "name": names[choice]} for choice in found.choices
                ],
                "resolution": resolution.model_dump(mode="json"),
                "meaning": resolution.meaning,
                "rows": [row.model_dump(mode="json") for row in copy.rows],
                "framework_names": framework_names(
                    {row.framework for row in copy.rows}
                ),
            }
        )
    return offer


def zone_offer(
    offer: Sequence[Mapping[str, Any]], graph: SystemGraph
) -> dict[str, list[dict[str, object]]]:
    """The candidates of each zone that ``offer`` (:func:`control_offer`)
    matched or gives as a choice, by zone ID, so the owner can tick them.
    Many Controls can name one zone, and its candidates are listed once."""
    names = graph_element_names(graph)
    named = [
        place["id"]
        for entry in offer
        for place in (entry["element"], *entry["choices"])
        if place is not None
    ]
    return {
        zone: [
            cover.model_dump(mode="json")
            | {"name": names[cover.element], "meaning": COVER_MEANINGS[cover.reason]}
            for cover in zone_covers(graph, zone)
        ]
        for zone in dict.fromkeys(named)
        if is_zone(zone)
    }


class AppliedControl(BaseModel):
    """One applied Control as the run reads it: its resolved scope and each
    ticked row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    scope: AppliedScope
    rows: list[CopiedRow]

    @property
    def id(self) -> str:
        return self.scope.control

    def reaches(self, elements: Sequence[str]) -> bool:
        """Whether the scope is the whole application, or names an element or
        a trust boundary of ``elements``: the element of an element scope, or
        the zone or a ticked element of a zone scope (ADR 0172). The whole
        application reaches a finding that names no element too."""
        if self.scope.outcome == "application":
            return True
        named = {self.scope.element, *self.scope.element_ids()}
        return bool(named & set(elements))


def applied_controls(
    copies: Sequence[CopiedControl],
    scopes: Sequence[ControlResolution] | None,
    graph: SystemGraph,
) -> list[AppliedControl]:
    """Each copy that applies to the model of ``graph``, with its ticked
    rows, in the copies' order."""
    return [
        AppliedControl(
            name=copy.document.name,
            scope=resolution,
            rows=[row for row in copy.rows if row.ticked],
        )
        for copy, resolution in zip(
            copies, resolutions(copies, scopes, graph), strict=True
        )
        if isinstance(resolution, AppliedScope)
    ]


def covering_rows(
    claim: Claim, package: FrameworkPackage, controls: Sequence[AppliedControl]
) -> list[MitigatingRow]:
    """Each row of ``controls`` that covers ``claim``.

    **The one reader of coverage** (ADR 0172). A ticked row is true as the
    owner states it, so code decides with no model call. A row covers a
    claim where it names the claim's unit at the finest grain the package
    offers (``control_unit_of``), and its Control's scope reaches the claim
    (:meth:`AppliedControl.reaches`). A row on a unit that holds others
    covers no claim.
    """
    unit = package.control_unit_of(claim)
    return [
        MitigatingRow(claim_id=claim.id, control=control.id, unit=row.unit)
        for control in controls
        if control.reaches(claim.affected_element_ids)
        for row in control.rows
        if row.framework == package.name and row.unit == unit
    ]


class Mitigated(NamedTuple):
    """Claims split by :func:`mitigated`: the claims no row covers, the
    claims a row covers, and each row that covers one."""

    uncovered: list[RuledClaim]
    covered: list[RuledClaim]
    rows: list[MitigatingRow]


def mitigated(
    claims: Sequence[RuledClaim],
    package: FrameworkPackage,
    controls: Sequence[AppliedControl],
) -> Mitigated:
    """``claims`` split by :func:`covering_rows`, in their order."""
    kept: list[RuledClaim] = []
    covered: list[RuledClaim] = []
    rows: list[MitigatingRow] = []
    for claim in claims:
        found = covering_rows(claim, package, controls)
        (covered if found else kept).append(claim)
        rows += found
    return Mitigated(kept, covered, rows)


def covered_units(
    package: FrameworkPackage, controls: Sequence[AppliedControl]
) -> frozenset[str]:
    """Each unit of ``package`` that a row of ``controls`` names. The
    fan-in keeps such a unit from the deferred set, so a finding on it can
    reach the critic and then :func:`covering_rows`. A row covers only the
    unit it names, so no unit inside it counts (ADR 0172)."""
    return frozenset(
        row.unit
        for control in controls
        for row in control.rows
        if row.framework == package.name
    )


def _finest(package: FrameworkPackage) -> frozenset[str]:
    """Each unit of ``package`` that no other unit sits inside: the grain
    of ``control_unit_of``."""
    wider = {unit.inside for unit in package.units}
    return frozenset(unit.id for unit in package.units if unit.id not in wider)


#: What became of one row over a job: it covers a finding, a finding sits on
#: its unit outside the scope, it names a unit that holds others, no finding
#: sits on its unit, or it names another package version, so the job left it
#: out.
RowOutcome = Literal["mitigates", "not-reached", "wider-unit", "no-finding", "left-out"]


def row_outcome(
    *, ticked: bool, covers: bool, finest: bool, on_unit: bool
) -> RowOutcome:
    """**The one reader of a row's outcome** (ADR 0172). A row that is not
    ``ticked`` names another package version, and is ``left-out``. A row
    that ``covers`` a finding (:func:`covering_rows`) is ``mitigates``. A
    row on a unit that is not the ``finest`` grain is ``wider-unit``. Else a
    row is ``not-reached`` where a finding sits ``on_unit``, and
    ``no-finding`` where none does."""
    if not ticked:
        return "left-out"
    if covers:
        return "mitigates"
    if not finest:
        return "wider-unit"
    return "not-reached" if on_unit else "no-finding"


#: What the reopen payload says of a copied Control: its resolution, or
#: ``pending`` where the job serves no model to resolve it against: the job
#: is not complete yet, it ended with no report, or the certification gate
#: withholds its report.
UsedState = Literal[ResolutionState, "pending"]


def controls_used(
    copies: Sequence[CopiedControl],
    scopes: Sequence[ControlResolution] | None,
    graph: SystemGraph | None,
) -> list[dict[str, str]]:
    """Each copied Control of a job, read-only, with its :data:`UsedState`
    and the words of that state (:data:`USED_STATE_WORDS`). ``graph`` is the
    typed graph of the job's model, or ``None`` where the read gets none."""
    states: list[UsedState] = (
        ["pending"] * len(copies)
        if graph is None
        else [resolution.state for resolution in resolutions(copies, scopes, graph)]
    )
    return [
        {
            "id": copy.id,
            "name": copy.document.name,
            "state": state,
            "state_text": USED_STATE_WORDS[state],
        }
        for copy, state in zip(copies, states, strict=True)
    ]


#: What became of one fact a Control writes: ``written`` onto an open fact,
#: ``changed`` where an own answer lies over it, or ``stated`` where the
#: model states the fact and the Control writes nothing.
FactState = Literal["written", "changed", "stated"]

#: How a person reads each fact state, on the report page and in the
#: Markdown export.
FACT_MEANINGS: Mapping[FactState, str] = MappingProxyType(
    {
        "written": "the Control wrote it onto an open fact",
        "changed": "your own answer lies over it",
        "stated": "the description states the fact, so the Control wrote nothing",
    }
)


class ControlFact(BaseModel):
    """One fact a Control writes, with its element, and its state.
    ``stated`` is the value the model states, for a ``stated`` fact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    answer: FactAnswer
    state: FactState
    stated: str = ""


class ControlFacts(BaseModel):
    """The facts one applied Control writes after its scope resolution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    control: str = Field(pattern=CONTROL_ID)
    name: str
    facts: list[ControlFact]

    def writes(self) -> list[FactAnswer]:
        """Each fact this Control writes: every fact except a ``stated`` one."""
        return [fact.answer for fact in self.facts if fact.state != "stated"]


def _placed(fact: FactAnswer, graph: SystemGraph, element_id: str) -> FactAnswer | None:
    """The fact of a Control on one element its scope covers. The fact takes
    the element; an attribute the element does not have is no fact of it."""
    attribute = key_ref(fact.key).attribute
    if element_id not in graph_elements(graph) or (
        fact.kind == "attribute" and attribute not in graph.attribute_names(element_id)
    ):
        return None
    return fact.model_copy(update={"key": with_element(fact.key, element_id)})


def _stated_value(graph: SystemGraph, fact: FactAnswer) -> str | None:
    """The value ``graph`` states for the fact, or ``None`` where it is open."""
    ref = key_ref(fact.key)
    if fact.kind == "attribute":
        if open_attribute(graph, ref.element_id, ref.attribute):
            return None
        return graph.attribute(ref.element_id, ref.attribute).value
    return None


def control_facts(
    copies: Sequence[CopiedControl],
    scopes: Sequence[ControlResolution] | None,
    model: SystemModel,
    catalog: AssertionCatalog | None,
) -> list[ControlFacts]:
    """The facts each applied copy writes onto ``model``, in the copies'
    order (ADR 0125).

    **The one reader of what a job's Controls write.** A Control fills only
    a fact that the model the questions read leaves open. A fact the model
    states is ``stated``, with the stated value, and blocks nothing.

    **Controls that state one fact share one** :class:`ControlFact` **on each
    element.** The work grows with the distinct facts, and not with the
    Controls that state them, and each reader below can skip a fact that it
    met before.
    """
    graph = RecordGraph.of_extracted(model, catalog)
    given = scope_graph(model)

    found: dict[tuple[str, str], ControlFact | None] = {}
    written = []
    for copy, resolution in zip(
        copies, resolutions(copies, scopes, given), strict=True
    ):
        if not isinstance(resolution, AppliedScope):
            continue
        facts = []
        for fact in copy.document.facts:
            said = fact.model_dump_json()
            for element_id in resolution.element_ids():
                place = (said, element_id)
                if place not in found:
                    found[place] = None
                    answer = _placed(fact, given, element_id)
                    if answer is not None:
                        stated = _stated_value(graph, answer)
                        found[place] = ControlFact(
                            answer=answer,
                            state="written" if stated is None else "stated",
                            stated=stated or "",
                        )
                if (one := found[place]) is not None:
                    facts.append(one)
        written.append(
            ControlFacts(control=copy.id, name=copy.document.name, facts=facts)
        )
    return written


def with_own_answers(
    entries: Sequence[ControlFacts], own: Sequence[FactAnswer]
) -> list[ControlFacts]:
    """``entries`` with each fact an own answer of ``own`` lies over marked
    ``changed``, and each other fact it writes marked ``written``. ``own``
    holds no fact as a Control wrote it
    (:meth:`~katra.answer_state.AnswerState.own`). Entries that share a fact
    share the marked one."""
    said = {answer.key for answer in own}

    def state(fact: ControlFact) -> ControlFact:
        if fact.state == "stated":
            return fact
        changed = fact.answer.key in said
        return fact.model_copy(update={"state": "changed" if changed else "written"})

    marked = {id(fact): state(fact) for fact in _distinct(entries)}
    return [
        entry.model_copy(update={"facts": [marked[id(fact)] for fact in entry.facts]})
        for entry in entries
    ]


def _distinct(entries: Sequence[ControlFacts]) -> list[ControlFact]:
    """Each :class:`ControlFact` of ``entries`` once, in the entries' order.
    Entries that :func:`control_facts` wrote share the facts they state in
    common."""
    return list({id(fact): fact for entry in entries for fact in entry.facts}.values())


def fact_offer(
    entries: Sequence[ControlFacts], graph: SystemGraph
) -> tuple[list[dict[str, object]], dict[str, list[int]]]:
    """What the pause shows of the facts the Controls write: each distinct
    fact once, and for each Control ID the index of each fact it states."""
    facts = _distinct(entries)
    at = {id(fact): index for index, fact in enumerate(facts)}
    return (
        [
            {
                "label": fact_label(fact.answer.key, graph),
                "state": fact.state,
                "meaning": FACT_MEANINGS[fact.state],
                "stated": fact.stated,
                "answer": fact.answer.model_dump(mode="json"),
            }
            for fact in facts
        ],
        {entry.control: [at[id(fact)] for fact in entry.facts] for entry in entries},
    )


def facts_once(entries: Sequence[ControlFacts]) -> list[ControlFacts]:
    """``entries`` with each fact once, under the first Control that states
    it: what the row of a waiting job keeps. The pause reads each writer from
    the job's copy.

    Each fact that a Control writes holds its merged answer
    (:func:`control_answers`), so a reader of the row gets the answers that a
    continue gets, in their order. A ``stated`` fact keeps the answer of the
    first Control.
    """
    merged = {answer.key: answer for answer in control_answers(entries).facts}
    met: set[tuple[UnknownKey, bool]] = set()
    kept = []
    for entry in entries:
        facts = []
        for fact in entry.facts:
            key, stated = fact.answer.key, fact.state == "stated"
            if (key, stated) in met:
                continue
            met.add((key, stated))
            answer = fact.answer if stated else merged[key]
            facts.append(fact.model_copy(update={"answer": answer}))
        kept.append(entry.model_copy(update={"facts": facts}))
    return kept


def control_answers(entries: Sequence[ControlFacts]) -> AnswerSet:
    """Every fact the Controls write, merged as :func:`merged_facts` merges
    a facet answer. :func:`refuse_disagreement` refuses two values first."""
    facts: list[FactAnswer] = []
    for entry in entries:
        facts = merged_facts(facts, entry.writes())
    return AnswerSet(facts=tuple(facts))


def control_lines(entries: Sequence[ControlFacts]) -> ControlLines:
    """Each fact a Control writes with the Control's name: one line of the
    answers Source each (:func:`~katra.fact_answers.control_line`)."""
    return [(entry.name, fact) for entry in entries for fact in entry.writes()]


def _disagree(one: FactAnswer, other: FactAnswer) -> bool:
    """Whether two answers to one fact hold two values. Facets disagree
    only where one facet holds two answers."""
    if one.facets is not None and other.facets is not None:
        return any(
            other.facets.get(facet, answer) != answer
            for facet, answer in one.facets.items()
        )
    return one.value != other.value


def refuse_disagreement(
    entries: Sequence[ControlFacts],
    model: SystemModel,
    catalog: AssertionCatalog | None,
) -> None:
    """Raise a :class:`ValueError` where two Controls write one fact with two
    values, or a Control writes a value its fact cannot hold. Two Controls
    with one value both stay writers.

    Each Control's written facts take the answer check of
    :func:`~katra.fact_writes.check_fact_answers` (ADR 0125), and
    the refusal names the Control. A two-value refusal names both Controls,
    each beside its value. The job keeps its own copy of each Control, so the
    owner unticks one; an edit in Controls changes only a later analysis.

    The two-value read is cheap and comes first, so the answer check meets one
    value for each fact. It reads a fact that several Controls share once,
    under the first of them.
    """
    first: dict[tuple[str, ...], tuple[ControlFacts, FactAnswer]] = {}
    for entry in entries:
        for fact in entry.writes():
            writer, earlier = first.setdefault(fact.key, (entry, fact))
            if earlier is fact or writer.control == entry.control:
                continue
            if not _disagree(earlier, fact):
                continue
            ref = key_ref(fact.key)
            place = graph_element_names(scope_graph(model)).get(
                ref.element_id, ref.element_id
            )
            subject = ref.attribute or ref.question
            raise ValueError(
                f"The Controls “{writer.name}” and “{entry.name}” write “{subject}”"
                f" on {place} with two values: “{earlier.value}” and"
                f" “{fact.value}”. Untick one of them, then continue."
            )
    checked: set[int] = set()
    for entry in entries:
        written = [
            fact.answer
            for fact in entry.facts
            if fact.state == "written" and id(fact) not in checked
        ]
        checked |= {id(fact) for fact in entry.facts}
        try:
            check_fact_answers(written, model, catalog, reopen=True)
        except ValueError as exc:
            raise ValueError(f"The Control “{entry.name}” cannot apply: {exc}") from exc


#: The heading of the report's section that lists each finding a Control row
#: covers (ADR 0172).
MITIGATION_HEADING = "Mitigation applied"

#: What each outcome of a row means, as the report's Controls section says it.
ROW_MEANINGS: Mapping[RowOutcome, str] = MappingProxyType(
    {
        "mitigates": (
            "Mitigates: you state that this Control potentially mitigates the"
            " findings listed here, so the report lists them under"
            f" “{MITIGATION_HEADING}”. The service verified nothing."
        ),
        "not-reached": (
            "Not reached: a finding sits on this unit, and this Control names no"
            " element or trust boundary of it, so this row covers none."
        ),
        "wider-unit": (
            "Covers nothing: this row names a unit that holds others, and a row"
            " covers a finding only on the unit the finding sits on."
        ),
        "no-finding": "No finding: no finding sits on this unit.",
        "left-out": (
            "Left out: this row names version {version} of {framework}, and the"
            " analysis ran version {ran}, so the service did not read it."
        ),
    }
)


class SectionRow(BaseModel):
    """One row of a Control in the report: its unit, its outcome over the
    job, and each finding it covers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    framework: str
    unit: str
    #: The display name of the framework, the unit and the version as one
    #: phrase, as in "STRIDE spoofing (version 1.0)". The report page and the
    #: Markdown export name the row with it.
    title: str
    label: str
    version: str
    ticked: bool
    outcome: RowOutcome
    #: The outcome in words, as the row's tag and the summary show it
    #: (:data:`ROW_OUTCOME_WORDS`).
    outcome_text: str
    meaning: str
    #: The claim ID of each finding this row covers, from the block's
    #: ``mitigating_rows``.
    findings: list[str]


class SectionFact(BaseModel):
    """One fact a Control wrote, as the job row keeps it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    value: str
    state: FactState
    meaning: str
    stated: str


class SectionElement(BaseModel):
    """One element a Control in the report's Controls section reached."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str


class SectionEntry(BaseModel):
    """One copied Control in the report's Controls section."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    scope: ControlScope
    #: The words that name the scope in a sentence (:func:`scope_phrase`).
    scope_phrase: str
    state: ResolutionState
    #: The words of the state (:data:`RESOLUTION_WORDS`).
    state_text: str
    outcome: MatchOutcome | None
    reason: LeftOutReason | None
    meaning: str
    elements: list[SectionElement]
    facts: list[SectionFact]
    rows: list[SectionRow]


#: How the report names each row outcome: its tag and the summary's count.
ROW_OUTCOME_WORDS: Mapping[RowOutcome, str] = MappingProxyType(
    {outcome: outcome.replace("-", " ") for outcome in get_args(RowOutcome)}
)

#: How the section names each resolution state, in its summary and in the
#: line of a Control.
RESOLUTION_WORDS: Mapping[ResolutionState, str] = MappingProxyType(
    {"applied": "applied", "left-out": "left out"}
)

#: How a reopened analysis names each state of a Control it lists.
USED_STATE_WORDS: Mapping[UsedState, str] = MappingProxyType(
    {
        "applied": RESOLUTION_WORDS["applied"],
        "left-out": RESOLUTION_WORDS["left-out"],
        "pending": "not matched yet",
    }
)

#: How the section's summary names each fact state.
FACT_COUNT_WORDS: Mapping[FactState, str] = MappingProxyType(
    {
        "written": "written",
        "changed": "under your own answer",
        "stated": "stated by the description",
    }
)


_State = TypeVar("_State", bound=str)


def _count_summary(
    values: Iterable[_State], order: Sequence[_State], words: Mapping[_State, str]
) -> str:
    counts = Counter(values)
    parts = [f"{counts[value]} {words[value]}" for value in order if counts[value]]
    return f"{', '.join(parts)}." if parts else "none."


def section_summary(entries: Sequence[SectionEntry]) -> list[tuple[str, str]]:
    """**The one writer of the section's summary**: one line for each stage
    of a job's Controls, in the order the job takes them: the match, the
    facts and the rows. Each line counts each state in the words the section
    names it with, and leaves out a state with no count. The report page and
    the Markdown export show these lines."""
    return [
        (
            "Match",
            f"{len(entries)} copied: "
            + _count_summary(
                (entry.state for entry in entries),
                get_args(ResolutionState),
                RESOLUTION_WORDS,
            ),
        ),
        (
            "Facts",
            _count_summary(
                (fact.state for entry in entries for fact in entry.facts),
                get_args(FactState),
                FACT_COUNT_WORDS,
            ),
        ),
        (
            "Rows",
            _count_summary(
                (row.outcome for entry in entries for row in entry.rows),
                get_args(RowOutcome),
                ROW_OUTCOME_WORDS,
            ),
        ),
    ]


@dataclass(frozen=True)
class _BlockIndex:
    """What the Controls section reads of one block, built once for the
    block: its framework and the version it ran at, the claim IDs each row
    covers by ``(control, unit)``, the units a finding sits on and the finest
    units of its package. It holds no claim and no row, so a row of the
    section reads the block only through this index."""

    framework: FrameworkName
    framework_version: str
    findings: Mapping[tuple[str, str], list[str]]
    units: frozenset[str]
    finest: frozenset[str]


def _block_index(block: FrameworkAnalysis) -> _BlockIndex:
    """The :class:`_BlockIndex` of ``block``."""
    package = PACKAGES[block.framework]
    findings: dict[tuple[str, str], list[str]] = {}
    for row in block.mitigating_rows:
        findings.setdefault((row.control, row.unit), []).append(row.claim_id)
    return _BlockIndex(
        framework=block.framework,
        framework_version=block.framework_version,
        findings=findings,
        units=frozenset(
            package.control_unit_of(claim)
            for claim in (*block.claims, *block.mitigated_claims)
        ),
        finest=_finest(package),
    )


def _section_row(row: CopiedRow, control: str, index: _BlockIndex) -> SectionRow:
    """One row of the copied Control ``control`` in the Controls section,
    with its outcome over the block of the row's framework."""
    package = PACKAGES[index.framework]
    findings = index.findings.get((control, row.unit), [])
    outcome = row_outcome(
        ticked=row.ticked,
        covers=bool(findings),
        finest=row.unit in index.finest,
        on_unit=row.unit in index.units,
    )
    return SectionRow(
        framework=row.framework,
        unit=row.unit,
        title=(
            f"{framework_display_name(row.framework)} {row.unit}"
            f" (version {row.version})"
        ),
        label=package.record.text_of_unit(row.unit),
        version=row.version,
        ticked=row.ticked,
        outcome=outcome,
        outcome_text=ROW_OUTCOME_WORDS[outcome],
        meaning=ROW_MEANINGS[outcome].format(
            version=row.version,
            framework=framework_display_name(row.framework),
            ran=index.framework_version,
        ),
        findings=findings,
    )


def controls_section(
    copies: Sequence[CopiedControl],
    scopes: Sequence[ControlResolution] | None,
    facts: Sequence[ControlFacts] | None,
    graph: SystemGraph,
    blocks: Sequence[FrameworkAnalysis],
) -> list[SectionEntry]:
    """The report's Controls section: each copy of the job, what it resolved
    to, each fact it wrote with the state the job row keeps, and each row
    with its outcome and the findings it covers, as ``blocks`` hold them
    (ADRs 0125 and 0172). Nothing here recomputes a fact's state from the
    model, or a row's coverage from the claims. ``graph`` is the
    :func:`scope_graph` of the model of the report."""
    written = {entry.control: entry for entry in facts or ()}
    names = graph_element_names(graph)
    # Each framework the analysis ran, with its block. The block holds the
    # version the framework ran at: a later build can carry another.
    blocks_run = {block.framework: _block_index(block) for block in blocks}
    entries = []
    for copy, resolution in zip(
        copies, resolutions(copies, scopes, graph), strict=True
    ):
        if isinstance(resolution, AppliedScope):
            reached, outcome, reason = (
                resolution.element_ids(),
                resolution.outcome,
                None,
            )
        else:
            reached, outcome, reason = (), None, resolution.reason
        entry = written.get(copy.id)
        entries.append(
            SectionEntry(
                id=copy.id,
                name=copy.document.name,
                scope=copy.document.scope,
                scope_phrase=scope_phrase(copy.document.scope),
                state=resolution.state,
                state_text=RESOLUTION_WORDS[resolution.state],
                outcome=outcome,
                reason=reason,
                meaning=resolution.meaning,
                elements=[
                    SectionElement(id=element_id, name=names[element_id])
                    for element_id in reached
                    if element_id in names
                ],
                facts=[
                    SectionFact(
                        label=fact_label(fact.answer.key, graph),
                        value=fact.answer.value,
                        state=fact.state,
                        meaning=FACT_MEANINGS[fact.state],
                        stated=fact.stated,
                    )
                    for fact in (entry.facts if entry else ())
                ],
                # A row of a framework the analysis did not run has no
                # outcome here.
                rows=[
                    _section_row(row, copy.id, blocks_run[row.framework])
                    for row in copy.rows
                    if row.framework in blocks_run
                ],
            )
        )
    return entries


#: The words that name each Control row, by framework, Control ID and unit.
RowNames = dict[str, dict[str, dict[str, str]]]


def row_names(section: Sequence[SectionEntry]) -> RowNames:
    """The words that name each Control row beside a finding it covers: the
    Control's name and the row's title, by framework, Control ID and unit.
    The report page joins a block's ``mitigating_rows`` to it, and
    :func:`mitigating_controls` reads it for the two exports."""
    names: RowNames = {}
    for entry in section:
        for row in entry.rows:
            names.setdefault(row.framework, {}).setdefault(entry.id, {})[row.unit] = (
                f"{entry.name} ({row.title})"
            )
    return names


def mitigating_controls(
    block: FrameworkAnalysis, section: Sequence[SectionEntry]
) -> dict[str, list[str]]:
    """Each mitigated claim of ``block`` against the words that name each
    row that covers it (:func:`row_names`). A row that the section does not
    hold is named by an empty string, as the report page's
    ``coveringNames`` names it."""
    names = row_names(section).get(block.framework, {})
    found: dict[str, list[str]] = {}
    for row in block.mitigating_rows:
        found.setdefault(row.claim_id, []).append(
            names.get(row.control, {}).get(row.unit, "")
        )
    return found
