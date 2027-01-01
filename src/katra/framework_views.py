"""What code alone says of a finished assessment under a **Framework** that its
job did not select.

A **Framework Package** reads the facts of the assessment through the typed
graph of the Report. :func:`framework_views` gives what its code decides from
them: the leads of its **Candidate** rules, or whether each unit of its catalog
applies. No model runs and no store writes. A view holds no finding, no
severity and no verdict, because no **Lane Agent** and no **Critic** read the
assessment for that framework.

**A fact that no reader was asked for is not an unknown fact.** An unknown fact
is one that the Sources were read for and do not state. A fact that a view needs
and that the job did not ask for is "not read". The view derives those facts
from the frameworks of the job and the present
:func:`~katra.frameworks.vocabulary`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from itertools import product
from types import MappingProxyType
from typing import Any, Literal

from katra.assertions import EXTRACTED
from katra.candidates import Candidate, generate_candidates
from katra.capabilities import CAPABILITIES, Applicability, resolve
from katra.claims import ApplicabilityEntry, FrameworkName, UnknownRef
from katra.early_questions import reads
from katra.frameworks import (
    FrameworkPackage,
    PreconditionResult,
    option_choices,
    package_for,
    run_precondition,
    unprojected_predicates,
    vocabulary,
)
from katra.graph_api import SystemGraph, graph_flows
from katra.open_facts import element_names, label_of, open_attribute
from katra.parsing import table_entry
from katra.report import Report
from katra.system_model import ZONE_ATTRIBUTE

__all__ = [
    "START_REFUSALS",
    "AddedReading",
    "FrameworkView",
    "StartRefusal",
    "UnitState",
    "ViewedLead",
    "ViewedUnit",
    "WaitingState",
    "added_reading",
    "framework_views",
    "option_sets",
]

#: What a view says of one unit. ``not-read`` is an undecided unit that waits
#: on a fact that no reader was asked for. ``open`` is one that waits only on
#: facts that the Sources were read for, and that they do not state or state in
#: two ways.
UnitState = Literal["applicable", "not-read", "open", "not-applicable"]

#: Why no **Linked Job** can run a framework over a finished assessment: its
#: **Precondition** is refuted, it reads a predicate that no assertion pass
#: read for the assessment, or the service shows only certified reports and the
#: job would run the capability reader, whose graph no manifest covers.
StartRefusal = Literal["refuted", "facts-not-read", "uncertified"]

#: The words of each refusal, on the page and in the answer to a request.
START_REFUSALS: Mapping[StartRefusal, str] = MappingProxyType(
    {
        "refuted": (
            "The system model shows that this framework does not apply to this"
            " system, so its analysis cannot start."
        ),
        "facts-not-read": (
            "This assessment did not read the sources for every fact that this"
            " framework needs, so its analysis cannot start from here. Submit the"
            " description again with this framework selected."
        ),
        "uncertified": (
            "This service shows only certified reports, and no certification"
            " covers the reading of the sources that this framework needs. Submit"
            " the description again with this framework selected."
        ),
    }
)

#: The state of a unit that waits on a fact.
WaitingState = Literal["not-read", "open"]

#: The state of a unit in a view, by its applicability, where each fact that it
#: waits on was read.
_READ_STATE: Mapping[Applicability, UnitState] = MappingProxyType(
    {
        "applicable": "applicable",
        "not-applicable": "not-applicable",
        "unknown": "open",
    }
)


@dataclass(frozen=True)
class ViewedLead:
    """One lead of a Candidate rule, with the question of its rule and the
    question of each open fact that the rule read. An open fact is one that the
    model does not state, or a trust zone that an Assumption gives."""

    question: str
    candidate: Candidate
    open_facts: tuple[str, ...]


@dataclass(frozen=True)
class ViewedUnit:
    """Whether one unit of a framework applies, as the rule of the unit decides
    it."""

    entry: ApplicabilityEntry
    state: UnitState
    #: The band of the unit, as its package ranks it, or blank with none.
    band: str
    #: The question of each fact that the unit waits on: those that no reader was
    #: asked for, and those that the Sources were read for and do not settle.
    not_read: tuple[str, ...]
    unsettled: tuple[str, ...]


@dataclass(frozen=True)
class AddedReading:
    """What a finished assessment holds and lacks for a framework that its job
    did not select. It says whether a **Linked Job** can run the framework, and
    what that job reads (ADR 0054). The view shows it, and the start obeys it.
    """

    precondition: PreconditionResult
    #: Each **Capability** key that the job reads the Sources for.
    capabilities: frozenset[str]
    #: Each predicate that no assertion pass read.
    predicates: frozenset[str]
    #: Whether the service shows only certified reports.
    certified_only: bool

    @property
    def refusal(self) -> StartRefusal | None:
        if self.precondition == "refuted":
            return "refuted"
        if self.predicates:
            return "facts-not-read"
        # No sweep runs the graph of a Linked Job with a reader, so no manifest
        # covers it, and the gate would withhold the report.
        return "uncertified" if self.capabilities and self.certified_only else None


@dataclass(frozen=True)
class FrameworkView:
    """What code says of one assessment under one framework.

    ``leads`` and ``units`` are empty where the **Precondition** of the
    framework is not satisfied, as a job gives such a framework neither.
    """

    framework: FrameworkName
    precondition: PreconditionResult
    #: The question of each fact that decides an ``undecidable`` precondition.
    deciding: tuple[str, ...] = ()
    leads: tuple[ViewedLead, ...] = ()
    units: tuple[ViewedUnit, ...] = ()
    #: Each fact that the framework reads and that no reader was asked for.
    not_read: tuple[str, ...] = ()
    #: Why no analysis of the framework can start from this assessment.
    refusal: StartRefusal | None = None


def framework_views(
    report: Report,
    graph: SystemGraph,
    frameworks: Iterable[FrameworkName],
    *,
    certified_only: bool,
) -> tuple[FrameworkView, ...]:
    """The view of each of ``frameworks`` that the job of ``report`` did not
    select, in their order. ``graph`` is the typed graph of ``report``
    (:meth:`~katra.report.Report.graph`), and ``certified_only`` says whether the
    service shows only certified reports.

    A package whose precondition gives no
    :data:`~katra.frameworks.PreconditionResult` raises here, as it does in a
    job. No view hides a fault of a package."""
    selected = {selection.name for selection in report.job.frameworks}
    return tuple(
        _view(package_for(name), report, graph, certified_only)
        for name in frameworks
        if name not in selected
    )


def _view(
    package: FrameworkPackage,
    report: Report,
    graph: SystemGraph,
    certified_only: bool,
) -> FrameworkView:
    """The view of ``package``. A package whose record states the applicability
    of its units gives the units, and each other package gives its leads."""
    reading = added_reading(package, report, graph, certified_only=certified_only)
    precondition = reading.precondition
    if precondition != "satisfied":
        names = element_names(graph)
        return FrameworkView(
            package.name,
            precondition,
            deciding=tuple(
                label_of(fact, names, graph)
                for fact in package.precondition_facts(graph)
            )
            if precondition == "undecidable"
            else (),
            refusal=reading.refusal,
        )
    capabilities, predicates = reading.capabilities, reading.predicates
    units = tuple(_units(package, graph, capabilities))
    return FrameworkView(
        package.name,
        precondition,
        leads=() if units else tuple(_leads(package, graph)),
        units=units,
        not_read=(
            *(
                capability.page_question
                for key, capability in CAPABILITIES.items()
                if key in capabilities
            ),
            *(
                predicate.meaning
                for name, predicate in EXTRACTED.items()
                if name in predicates
            ),
        ),
        refusal=reading.refusal,
    )


def added_reading(
    package: FrameworkPackage,
    report: Report,
    graph: SystemGraph,
    *,
    certified_only: bool,
) -> AddedReading:
    """The :class:`AddedReading` of ``package`` over ``report``, whose job did
    not select it. ``graph`` is the typed graph of ``report``, and
    ``certified_only`` says whether the service shows only certified reports."""
    selected = {selection.name for selection in report.job.frameworks}
    return AddedReading(
        run_precondition(package, graph),
        _unread_capabilities(package, graph, selected),
        _unread_predicates(package, selected if report.ran_assertion_pass else ()),
        certified_only,
    )


def _unread_capabilities(
    package: FrameworkPackage, graph: SystemGraph, selected: Collection[FrameworkName]
) -> frozenset[str]:
    """Each **Capability** key that ``package`` reads, that no reader of the job
    was asked for, and that the assessment holds nothing about.

    Code proves some capabilities from a closed field in each job, and an
    answer or a **Control** can state one. So a key that a statement names, or
    that a stated key implies, is not here.

    The Report does not record whether the capability reader ran, so this rule
    counts each key of a selected framework as asked for.
    """
    stated = graph.capability_facts()
    implied = {key for key, fact in resolve(stated).items() if fact.state != "unknown"}
    needed = vocabulary([package.name]).capabilities
    return needed - vocabulary(selected).capabilities - stated.keys() - implied


def _unread_predicates(
    package: FrameworkPackage, asked_for: Collection[FrameworkName]
) -> frozenset[str]:
    """Each predicate that ``package`` reads and that the assertion pass
    extracts, less those that it extracted for the frameworks of ``asked_for``,
    which is empty where the job ran no pass.

    A predicate that projects into an attribute is not here, because the
    extraction reads each attribute in each job.
    """
    needed = vocabulary([package.name]).predicates & unprojected_predicates()
    asked = vocabulary(asked_for).predicates if asked_for else frozenset()
    return (needed & EXTRACTED.keys()) - asked


def _leads(package: FrameworkPackage, graph: SystemGraph) -> Iterator[ViewedLead]:
    """Each lead of the rules of ``package``, in the order of its lanes."""
    names = element_names(graph)
    ends = {flow.id: (flow.source, flow.destination) for flow in graph_flows(graph)}

    @cache
    def question_of(element_id: str, attribute: str) -> str | None:
        """The question of this attribute, or ``None`` where it is not open."""
        if not open_attribute(graph, element_id, attribute):
            return None
        fact = UnknownRef(element_id=element_id, attribute=attribute)
        return label_of(fact, names, graph)

    for held in generate_candidates(graph, package.lanes, package.rules).values():
        for candidate in held.candidates:
            questions = (
                question_of(*place) for place in _places_read(candidate, graph, ends)
            )
            yield ViewedLead(
                held.questions[candidate.rule_id],
                candidate,
                tuple(dict.fromkeys(filter(None, questions))),
            )


def _places_read(
    candidate: Candidate, graph: SystemGraph, ends: Mapping[str, tuple[str, str]]
) -> Iterator[tuple[str, str]]:
    """Each element and attribute that the rule of ``candidate`` read, on the
    elements that the candidate names. A rule about a flow reads the zone of
    each of its ends, so the zone of an end is a place too, where the candidate
    names the flow alone."""
    named = tuple(dict.fromkeys(candidate.element_ids))
    for element_id in named:
        for attribute in graph.attribute_names(element_id):
            if reads(candidate, (), attribute):
                yield element_id, attribute
    if reads(candidate, (), ZONE_ATTRIBUTE):
        for flow_id in named:
            for end in ends.get(flow_id, ()):
                yield end, ZONE_ATTRIBUTE


def _units(
    package: FrameworkPackage, graph: SystemGraph, unread: Collection[str]
) -> Iterator[ViewedUnit]:
    """Each unit of ``package``, whatever option selects it, with the answer of
    its rule. The user chooses the options when the user selects the framework,
    so a view shows the units of each choice and the band of each unit."""
    entries: dict[str, ApplicabilityEntry] = {}
    for options in option_sets(package):
        for entry in package.record.applicability(graph, options):
            entries.setdefault(entry.unit, entry)
    for unit, entry in entries.items():
        band = package.record.unit_band(unit)
        not_read = _page_questions(key for key in entry.missing if key in unread)
        yield ViewedUnit(
            entry,
            "not-read" if not_read else _READ_STATE[entry.state],
            "" if band is None else band.label,
            not_read,
            _page_questions(key for key in entry.missing if key not in unread),
        )


def _page_questions(keys: Iterable[str]) -> tuple[str, ...]:
    return tuple(table_entry(CAPABILITIES, key).page_question for key in keys)


def option_sets(package: FrameworkPackage) -> Iterator[dict[str, Any]]:
    """Each set of options that a job can select ``package`` with."""
    choices = option_choices(package.name)
    for chosen in product(*choices.values()):
        yield dict(zip(choices, chosen, strict=True))
