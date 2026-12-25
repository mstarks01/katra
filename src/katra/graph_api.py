"""The typed graph API: one interpretation of the record of one job (ADR 0179).

A consumer reads the nodes, the relationships and the facts of a job through
:class:`SystemGraph`, and not through the System Model or the assertion
catalog. :class:`RecordGraph` implements it over those two records. It stores
nothing and calls the readers of :mod:`katra.assertions` and
:mod:`katra.evidence`.

**The specification.** The docstrings of this module state what each member
gives. A second implementation must give the same answer from them alone.
``tests/graph_memory.py`` is that second implementation, and
``tests/test_graph_api.py`` holds the two against each other. The words
**Fact**, **Observation**, **Projection**, **Relationship** and **Mention**
have the meanings of ``GLOSSARY.md``.

The specification uses these terms for an observation:

- An observation **states a value** where its value is not ``unknown``, the
  registry holds its predicate, and its assessment is ``unchecked`` or
  ``supported``.
- An observation **states the control missing** where its value is ``absent``,
  or the value that says the control is not there (ADR 0180, section 8, rule 1).
- An observation **states the control present** where it states a value and
  does not state the control missing. For a part of a Question Kind that
  protects on "yes", only the value of the "yes" answer states it present
  (rule 2).
- An observation **drives the value** where its origin is ``answer``, it
  states a value, and it has no scope (rule 4).

**A fact settles by these rules.** The rows of one subject, one predicate and
one scope are a **group**.

1. Two observations of one group **disagree** where both state a value, the
   values differ, and the predicate holds one value or one of the two states
   the control missing.
2. A group **conflicts** where two of its observations disagree. For each
   pair of :data:`~katra.assertions.CROSS_CONFLICTS`, at one subject and one
   scope, where an observation of the first predicate states the control
   missing and an observation of the second states the control present, both
   groups conflict (rule 3).
3. An answer **adjudicates** a group where it drives the value there, and each
   other observation that drives the value there does not disagree with it.
   The first such answer in record order adjudicates.
4. An observation is **settled** where it states a value, and its group does
   not conflict, or an answer adjudicates its group and the observation does
   not disagree with that answer.
5. An observation is **disputed** where it states a value, its group
   conflicts, and no answer adjudicates its group.

**A projection reads by these rules.** :meth:`SystemGraph.projections` gives
the result.

1. An observation **reaches** an attribute where its predicate projects into
   the attribute, its subject is an element, and the element type has the
   attribute. The observations that reach one attribute of one element make
   one projection.
2. The **value rows** of a projection are its observations that drive the
   value. Where none drives the value, they are its observations that state a
   value.
3. The reason of the projection is the first of these that holds:

   - ``hedged``: no observation holds a value other than ``unknown``, and one
     has the reason ``hedged``;
   - ``unknown``: no observation holds a value other than ``unknown``;
   - ``unsupported``: no observation states a value;
   - ``scoped``: a value row has a scope;
   - ``compatible``: the value rows hold more than one pair of predicate
     and value, each predicate holds several values, and no row states the
     control missing;
   - ``cross-conflict``: the value rows hold more than one pair and more
     than one predicate, and a value row is in a group that a cross pair
     makes conflict;
   - ``several-predicates``: the value rows hold more than one pair and
     more than one predicate;
   - ``several-values``: the value rows hold more than one pair;
   - ``cross-conflict``: a value row is in a group that a cross pair makes
     conflict;
   - ``absent``: the value row states the control missing;
   - ``stated``: the other case.

4. The value of a ``stated`` or ``absent`` projection is the value of the
   first value row. A row that states the control missing reads ``none``. A
   reference to a subject that is not an element reads as the label of that
   subject. Each other projection has the value ``unknown``.
5. The effect of each reason is :data:`~katra.assertions.PROJECTION_EFFECT`:
   ``write`` writes the value, ``qualify`` writes a qualified ``unknown``,
   and ``leave`` writes nothing. A projection whose effect is ``leave`` is
   ``held-back``.
6. **A qualified ``unknown``** (rule 5). ``exposure`` and ``trust_zone`` take
   the bare ``unknown``. Each other attribute takes a reason, then ``: ``
   and the values, where the projection has values. The reason is the text
   that ``_QUALIFIED_BECAUSE`` in :mod:`katra.assertions` gives for the
   reason of the projection. The values come from each observation of the
   projection whose predicate the registry holds and whose assessment is
   ``unchecked`` or ``supported``. They are in the order of the basis
   (``stated``, ``derived``, ``inferred``), and then of the JSON form of the
   row. A row of ``unknown`` with the reason ``hedged`` gives the quote of
   each of its spans, in double quotes. Each other ``unknown`` row gives
   nothing. Each other row gives its value as rule 4 spells it, with
   `` (<kind> <value>, ...)`` after it where it has a scope. Each text
   appears once, and ``; `` joins them. The control attributes are
   ``authentication``, ``encryption_in_transit`` and ``encryption_at_rest``.
   A control attribute holds an ``unknown`` control whose detail is that
   text, cut to 200 characters. A text attribute holds ``unknown; `` and that
   text, cut to 200 characters. A cut text ends in an ellipsis at character
   200.
7. **The ADR 0041 guard.** A ``write`` whose value reads ``stated`` writes a
   qualified ``unknown`` with the reason of
   :data:`~katra.assertions.UNCHECKED_BECAUSE` in its place, where no
   observation of the projection drives the value, none has the assessment
   ``supported``, and the attribute does not read ``stated`` before the
   write. Where the attribute reads ``absent`` before the write, the guard
   writes nothing.
8. A ``write`` that the guard lets through, with an observation of the basis
   ``inferred``, adds an Assumption on the attribute where the model holds
   none.
9. **The gate** (rule 6). The validity gate reads the model with each
   ``write`` and ``qualify`` projection written in. Where it finds an issue,
   also one that the model held before, each such projection is ``rejected``
   with the codes of the issues, and the attribute keeps what extraction
   wrote. Else each one is ``applied``. #2918 holds the open question of this
   rule.

**A relationship** (ADR 0181) is a Data Flow, or the rows of one relationship
predicate that have one ID. :data:`RELATIONSHIPS` gives the participant roles
of each predicate, the place of its second end, and whether the second end is
a part of its ID.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from types import MappingProxyType
from typing import Literal, Protocol

from katra.analysis import ControlState, held_state, held_text
from katra.assertions import (
    PROJECTION_EFFECT,
    REGISTRY,
    UNIVERSAL_TERMS,
    AnswerAt,
    Assertion,
    AssertionCatalog,
    CatalogStatus,
    PredicateName,
    QualifierKind,
    answers_of,
    assertion_id,
    disputed,
    identity_parts,
    project,
    projection_issues,
    settled,
)
from katra.evidence import prepared_view
from katra.parsing import member, table_entry
from katra.system_model import Element, SystemModel

__all__ = [
    "RELATIONSHIPS",
    "AttributeValue",
    "End",
    "FactGroup",
    "Node",
    "Observation",
    "ParticipantRole",
    "ProjectionRecord",
    "ProjectionStatus",
    "RecordGraph",
    "Relationship",
    "RelationshipShape",
    "SystemGraph",
]

#: The participant role of an end of a relationship (ADR 0181).
ParticipantRole = Literal[
    "source",
    "destination",
    "presenter",
    "presented-credential",
    "placed-component",
    "trust-boundary",
    "administrator",
    "administered-component",
    "controlled",
    "controller",
    "represented",
    "representative",
    "holder",
    "resource",
    "kept-credential",
    "place",
]

#: What happened to a projection: written in, left by its reason, or refused
#: by the validity gate.
ProjectionStatus = Literal["applied", "held-back", "rejected"]


@dataclass(frozen=True)
class RelationshipShape:
    """The identity of one relationship predicate (ADR 0181).

    ``subject_role`` is the role of the subject of a row. ``end_role`` is the
    role of the second end. ``end`` says where the row holds the second end:
    in its ``value``, or in each ``resource`` qualifier of its scope.
    ``end_in_id`` says whether the value is a part of the ID.
    """

    subject_role: ParticipantRole
    end_role: ParticipantRole
    end: Literal["value", "resource"]
    end_in_id: bool


#: The shape of each relationship predicate, as the table of ADR 0181 gives it.
RELATIONSHIPS: Mapping[PredicateName, RelationshipShape] = MappingProxyType(
    {
        "credential-presented": RelationshipShape(
            "presenter", "presented-credential", "value", end_in_id=True
        ),
        "network-membership": RelationshipShape(
            "placed-component", "trust-boundary", "value", end_in_id=False
        ),
        "administrative-authority": RelationshipShape(
            "administrator", "administered-component", "value", end_in_id=True
        ),
        "tenant-ownership": RelationshipShape(
            "controlled", "controller", "value", end_in_id=False
        ),
        "represented-by": RelationshipShape(
            "represented", "representative", "value", end_in_id=False
        ),
        "authorization-grant": RelationshipShape(
            "holder", "resource", "resource", end_in_id=False
        ),
        "credential-custody": RelationshipShape(
            "kept-credential", "place", "value", end_in_id=False
        ),
    }
)


@dataclass(frozen=True)
class Node:
    """A thing of the record that a fact can be about.

    ``type`` is the element type of an element (``entity``, ``process``,
    ``store``, ``flow``, ``boundary``), or the subject type of a catalog
    subject that is not an element.
    """

    id: str
    type: str
    label: str


@dataclass(frozen=True)
class Observation:
    """One row of the catalog, with the result of the settle rules.

    ``id`` is the assertion ID. ``scope`` holds each qualifier as its kind and
    its value, in the order of the row. ``reason`` is the reason of an
    ``unknown`` value, else ``None``.
    """

    id: str
    subject: str
    predicate: str
    scope: tuple[tuple[QualifierKind, str], ...]
    value: str
    basis: str
    origin: str
    assessment: str
    reason: str | None
    settled: bool
    disputed: bool


@dataclass(frozen=True)
class FactGroup:
    """The facts of one subject under one predicate, at each scope.

    ``observations`` holds each row of the subject and the predicate, in
    record order. The predicate is the original predicate, so two predicates
    that project into one attribute give two groups.
    """

    subject: str
    predicate: str
    observations: tuple[Observation, ...]

    @property
    def settled(self) -> tuple[Observation, ...]:
        """The effective value: each settled observation, in record order."""
        return tuple(entry for entry in self.observations if entry.settled)

    @property
    def state(self) -> CatalogStatus:
        """``answered`` where an observation is settled, else ``conflicting``
        where one is disputed, else ``unknown`` where an observation exists,
        else ``unasked``."""
        if self.settled:
            return "answered"
        if any(entry.disputed for entry in self.observations):
            return "conflicting"
        return "unknown" if self.observations else "unasked"


@dataclass(frozen=True)
class ProjectionRecord:
    """One projection and its status.

    ``observations`` holds the assertion ID of each observation that reaches
    the attribute, sorted. ``gate_codes`` holds the sorted codes of the
    issues of the gate where the status is ``rejected``, else nothing.
    """

    element_id: str
    attribute: str
    value: str
    reason: str
    status: ProjectionStatus
    observations: tuple[str, ...]
    gate_codes: tuple[str, ...]


@dataclass(frozen=True)
class AttributeValue:
    """The effective value of one attribute of one element.

    ``value`` is the value after each applied projection, as one line: a
    control as ``control_text`` spells it, and text as it is. ``reading`` is
    ``stated``, ``absent`` or ``unverified`` by the state of a control or by
    the first word of text (``unknown`` or blank: ``unverified``; ``none``:
    ``absent``). ``extracted`` is the observation of the attribute fact: the
    value that extraction wrote, as one line. ``projection`` is the projection
    into the attribute, or ``None``.
    """

    element_id: str
    attribute: str
    value: str
    reading: ControlState
    extracted: str
    projection: ProjectionRecord | None


@dataclass(frozen=True)
class End:
    """One end of a relationship.

    ``node`` is the ID of the node at the end. A **Mention** has no node and
    keeps the ``wording`` that the row holds. The record holds no resolution
    of a mention, so the node of a mention is ``None``.
    """

    role: ParticipantRole
    node: str | None
    wording: str | None


@dataclass(frozen=True)
class Relationship:
    """One relationship of the job (ADR 0181).

    A **Data Flow** has its Element ID as its ID, the type ``data-flow``, the
    ends ``source`` and ``destination``, no scope and no observations.

    A row of a predicate of :data:`RELATIONSHIPS` has the ID
    ``relationship:<predicate>~<subject>~<scope key>``, and ``~<value>`` after
    it where ``end_in_id`` holds. The scope key is the scope key of the
    assertion ID of the row. The rows with one ID make one relationship. Its
    ends are the subject, then each distinct second end of its rows in record
    order: the node that a reference value names, the value as wording, or
    each ``resource`` qualifier as wording. A row whose second end is in its
    value, and whose value is ``unknown`` or ``absent``, names no second end
    and is in no relationship. ``scope`` is the scope of the first row.
    ``observations`` holds the assertion ID of each row, in record order.
    """

    id: str
    type: PredicateName | Literal["data-flow"]
    ends: tuple[End, ...]
    scope: tuple[tuple[QualifierKind, str], ...]
    observations: tuple[str, ...]


class SystemGraph(Protocol):
    """The typed graph of one job."""

    def nodes(self) -> tuple[Node, ...]:
        """Each element in the order of ``SystemModel.elements``, then each
        catalog subject that is not an element, in catalog order."""
        ...

    def relationships(self) -> tuple[Relationship, ...]:
        """Each Data Flow in model order, then each relationship of the catalog
        in the order of its first row."""
        ...

    def facts(self, subject: str, predicate: str) -> FactGroup:
        """The observations of one subject under one original predicate, with
        the result of the settle rules."""
        ...

    def attribute(self, element_id: str, attribute: str) -> AttributeValue:
        """The effective value of an attribute that holds text or a control.

        Raises ``KeyError`` for an element that the model does not hold, and
        ``TypeError`` for an attribute that holds neither text nor a control.
        """
        ...

    def projections(self) -> tuple[ProjectionRecord, ...]:
        """Each projection, sorted by element and then attribute."""
        ...


def _scope(entry: Assertion) -> tuple[tuple[QualifierKind, str], ...]:
    return tuple((qualifier.kind, qualifier.value) for qualifier in entry.scope)


def _relationship_id(entry: Assertion, shape: RelationshipShape) -> str:
    parts = identity_parts(entry)
    held = f"relationship:{parts.predicate}~{parts.subject}~{parts.scope}"
    return f"{held}~{parts.value}" if shape.end_in_id else held


def _second_ends(entry: Assertion, shape: RelationshipShape) -> tuple[End, ...]:
    if shape.end == "resource":
        return tuple(
            End(shape.end_role, None, qualifier.value)
            for qualifier in entry.scope
            if qualifier.kind == "resource"
        )
    if entry.value in UNIVERSAL_TERMS:
        return ()
    if table_entry(REGISTRY, entry.predicate).value == "reference":
        return (End(shape.end_role, entry.value, None),)
    return (End(shape.end_role, None, entry.value),)


class RecordGraph:
    """The typed graph of the System Model and the assertion catalog of a job.

    ``model`` is the model that passed the validity gate, and ``catalog`` is
    its catalog, or ``None`` where the job ran no assertion pass.
    """

    def __init__(self, model: SystemModel, catalog: AssertionCatalog | None) -> None:
        self._extracted = model
        self._catalog = AssertionCatalog() if catalog is None else catalog
        self._model, self._applied, _ = prepared_view(model, self._catalog)

    @cached_property
    def _elements(self) -> dict[str, Element]:
        return {element.id: element for element in self._model.elements()}

    @cached_property
    def _extracted_elements(self) -> dict[str, Element]:
        return {element.id: element for element in self._extracted.elements()}

    @cached_property
    def _settled(self) -> frozenset[int]:
        return frozenset(map(id, settled(self._catalog)))

    @cached_property
    def _disputed(self) -> frozenset[int]:
        return frozenset(map(id, disputed(self._catalog)))

    @cached_property
    def _answers(self) -> AnswerAt:
        return answers_of(self._catalog)

    @cached_property
    def _projections(self) -> tuple[ProjectionRecord, ...]:
        found = project(self._catalog)
        applied = set(self._applied)
        rejected = not applied and any(
            PROJECTION_EFFECT[projection.reason] != "leave" for projection in found
        )
        codes = (
            tuple(
                sorted(
                    {
                        issue.code
                        for issue in projection_issues(self._extracted, self._catalog)
                    }
                )
            )
            if rejected
            else ()
        )
        records = []
        for projection in found:
            status: ProjectionStatus = (
                "held-back"
                if PROJECTION_EFFECT[projection.reason] == "leave"
                else "applied"
                if projection in applied
                else "rejected"
            )
            records.append(
                ProjectionRecord(
                    element_id=projection.element_id,
                    attribute=projection.attribute,
                    value=projection.value,
                    reason=projection.reason,
                    status=status,
                    observations=projection.rows,
                    gate_codes=codes if status == "rejected" else (),
                )
            )
        return tuple(records)

    def _observation(self, entry: Assertion) -> Observation:
        return Observation(
            id=assertion_id(entry),
            subject=entry.subject,
            predicate=entry.predicate,
            scope=_scope(entry),
            value=entry.value,
            basis=entry.basis,
            origin=entry.origin,
            assessment=entry.assessment,
            reason=entry.reason,
            settled=id(entry) in self._settled,
            disputed=id(entry) in self._disputed,
        )

    def nodes(self) -> tuple[Node, ...]:
        elements = tuple(
            Node(element.id, element.id_prefix, element.name)
            for element in self._model.elements()
        )
        subjects = tuple(
            Node(subject.id, subject.type, subject.label)
            for subject in self._catalog.subjects
            if subject.id not in self._elements
        )
        return elements + subjects

    def relationships(self) -> tuple[Relationship, ...]:
        flows = tuple(
            Relationship(
                id=flow.id,
                type="data-flow",
                ends=(
                    End("source", flow.source, None),
                    End("destination", flow.destination, None),
                ),
                scope=(),
                observations=(),
            )
            for flow in self._model.data_flows
        )
        held: dict[str, tuple[PredicateName, Assertion, list[End], list[str]]] = {}
        for entry in self._catalog.entries:
            name = member(entry.predicate, RELATIONSHIPS)
            if name is None:
                continue
            shape = RELATIONSHIPS[name]
            ends = _second_ends(entry, shape)
            if not ends:
                continue
            _, _, found, rows = held.setdefault(
                _relationship_id(entry, shape),
                (name, entry, [End(shape.subject_role, entry.subject, None)], []),
            )
            found.extend(end for end in ends if end not in found)
            rows.append(assertion_id(entry))
        rows_of = tuple(
            Relationship(
                id=identity,
                type=name,
                ends=tuple(found),
                scope=_scope(first),
                observations=tuple(rows),
            )
            for identity, (name, first, found, rows) in held.items()
        )
        return flows + rows_of

    def facts(self, subject: str, predicate: str) -> FactGroup:
        rows = self._answers(subject, predicate).rows
        return FactGroup(subject, predicate, tuple(map(self._observation, rows)))

    def attribute(self, element_id: str, attribute: str) -> AttributeValue:
        held = getattr(self._elements[element_id], attribute)
        return AttributeValue(
            element_id=element_id,
            attribute=attribute,
            value=held_text(held),
            reading=held_state(held),
            extracted=held_text(
                getattr(self._extracted_elements[element_id], attribute)
            ),
            projection=next(
                (
                    record
                    for record in self._projections
                    if (record.element_id, record.attribute) == (element_id, attribute)
                ),
                None,
            ),
        )

    def projections(self) -> tuple[ProjectionRecord, ...]:
        return self._projections
