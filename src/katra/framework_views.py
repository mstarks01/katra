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
and that the job did not ask for is "not read". :func:`_not_read` derives those
facts from the frameworks of the job and the present
:func:`~katra.frameworks.vocabulary`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import product
from types import MappingProxyType
from typing import Any, Literal, get_args

from katra.assertions import EXTRACTED
from katra.candidates import Candidate, generate_candidates
from katra.capabilities import CAPABILITIES, Applicability, resolve
from katra.claims import ApplicabilityEntry, FrameworkName, UnknownRef
from katra.early_questions import reads
from katra.frameworks import (
    FrameworkPackage,
    PreconditionResult,
    package_for,
    reads_capabilities,
    run_precondition,
    unprojected_predicates,
    vocabulary,
)
from katra.graph_api import SystemGraph
from katra.open_facts import element_names, gaps, label_of
from katra.parsing import table_entry
from katra.report import Report

__all__ = [
    "FrameworkView",
    "UnitState",
    "ViewedLead",
    "ViewedUnit",
    "framework_views",
]

#: What a view says of one unit. ``not-read`` is an open unit that waits on a
#: fact that no reader was asked for, and ``open`` is one whose Sources were
#: read and do not say.
UnitState = Literal["applicable", "not-read", "open", "not-applicable"]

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
    question of each open fact that the rule read."""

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
    #: The question of each fact that the unit waits on and that no reader was
    #: asked for, and of each one that the Sources were read for.
    not_read: tuple[str, ...]
    unknown: tuple[str, ...]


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


def framework_views(
    report: Report, graph: SystemGraph, frameworks: Iterable[FrameworkName]
) -> tuple[FrameworkView, ...]:
    """The view of each of ``frameworks`` that the job of ``report`` did not
    select, in their order. ``graph`` is the typed graph of ``report``
    (:meth:`~katra.report.Report.graph`)."""
    selected = {selection.name for selection in report.job.frameworks}
    return tuple(
        _view(package_for(name), report, graph, selected)
        for name in frameworks
        if name not in selected
    )


def _view(
    package: FrameworkPackage,
    report: Report,
    graph: SystemGraph,
    selected: Collection[FrameworkName],
) -> FrameworkView:
    """The view of ``package``. A package whose rules decide each of its units
    gives the units, and each other package gives its leads."""
    precondition = run_precondition(package, graph)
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
        )
    capabilities = _unread_capabilities(package, graph, selected)
    predicates = _unread_predicates(
        package, selected if report.assertions is not None else ()
    )
    decides_units = reads_capabilities([package.name])
    return FrameworkView(
        package.name,
        precondition,
        leads=() if decides_units else tuple(_leads(package, graph)),
        units=tuple(_units(package, graph, capabilities)) if decides_units else (),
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
    )


def _unread_capabilities(
    package: FrameworkPackage, graph: SystemGraph, selected: Collection[FrameworkName]
) -> frozenset[str]:
    """Each **Capability** key that ``package`` reads, that no reader of the job
    was asked for, and that the assessment holds nothing about.

    Code proves some capabilities from a closed field in each job, and an
    answer or a **Control** can state one. So a key that a statement names, or
    that a stated key implies, is not here.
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
    open_at: dict[str, dict[str, str]] = {}
    for gap in gaps(graph):
        for element_id in gap.element_ids:
            fact = UnknownRef(element_id=element_id, attribute=gap.attribute)
            question = label_of(fact, names, graph)
            open_at.setdefault(element_id, {})[gap.attribute] = question
    for held in generate_candidates(graph, package.lanes, package.rules).values():
        for candidate in held.candidates:
            yield ViewedLead(
                held.questions[candidate.rule_id],
                candidate,
                tuple(
                    question
                    for element_id in dict.fromkeys(candidate.element_ids)
                    for attribute, question in open_at.get(element_id, {}).items()
                    if reads(candidate, (), attribute)
                ),
            )


def _units(
    package: FrameworkPackage, graph: SystemGraph, unread: Collection[str]
) -> Iterator[ViewedUnit]:
    """Each unit of ``package``, whatever option selects it, with the answer of
    its rule. The user chooses the options when the user selects the framework,
    so a view shows the units of each choice and the band of each unit."""
    entries: dict[str, ApplicabilityEntry] = {}
    for options in _option_choices(package):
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


def _option_choices(package: FrameworkPackage) -> Iterator[dict[str, Any]]:
    """Each set of options that a job can select ``package`` with. Each option
    is a closed set of choices, as the form of a new analysis reads it."""
    fields = package.options.model_fields
    choices = [get_args(field.annotation) for field in fields.values()]
    for chosen in product(*choices):
        yield dict(zip(fields, chosen, strict=True))
