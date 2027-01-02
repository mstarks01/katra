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
**Fact**, **Assertion**, **Observation**, **Projection**, **Relationship** and
**Mention** have the meanings of ``GLOSSARY.md``.

The specification uses these terms for an observation:

- An observation **states a value** where its value is not ``unknown``, the
  registry holds its predicate, and its assessment is ``unchecked`` or
  ``supported``.
- An observation **states the control missing** where its value is ``absent``,
  or the value that says the control is not there (ADR 0180, section 8, rule 1).
- An observation **projects into** the attribute of its predicate, where the
  element type that the prefix of its subject ID names has that attribute.
  Else it projects into no attribute. The rule reads only the prefix, so a
  subject ID whose prefix names no element type, such as ``principal:clerk``,
  projects into no attribute.
- An observation **states the control present** where it states a value and
  does not state the control missing. For a part of a Question Kind that
  protects on "yes", only the value of the "yes" answer states it present
  (rule 2).
- An observation **drives the value** where its origin is ``answer``, it
  states a value, and it has no scope (rule 4).
- Two observations of one predicate **state one value** where the value part
  of their assertion IDs is one. Free text in another case, spacing, markup
  or typographic form is one value, as :func:`~katra.grounding.normalize`
  folds it. A term, a reference, ``absent`` and ``unknown`` compare exactly.
- A row that an answer superseded is no observation (ADR 0180, section 5):
  the observations, the facts and the projections read only the entries of
  the catalog. The subject nodes read the subjects table, which also holds
  each subject that only a superseded row names.

**A fact settles by these rules.** The rows of one subject, one predicate and
one scope are a **group**.

1. Two observations of one group **disagree** where both state a value, they
   do not state one value, and the predicate holds one value or one of the
   two states the control missing.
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

**A lookup of facts names its scope.** :meth:`SystemGraph.facts` has no
default for it.

1. Two scopes are **one scope** where they hold the same qualifiers in any
   order. The kinds compare exactly, and the values compare as
   :func:`~katra.grounding.normalize` folds them. The empty scope ``()`` is one
   scope: the fact that names no qualifier. It does not say that the fact
   holds everywhere.
2. A lookup with a scope gives the observations of that scope alone
   (:class:`FactGroup`). An observation of another scope changes neither the
   observations nor the state. A scope that no observation has, such as one
   with a kind that no qualifier takes, gives an ``unasked`` group.
3. A lookup with :data:`ANY_SCOPE` gives the observations of each scope as an
   :class:`AcrossScopes`, which has no state. It gives the settled ones as
   :class:`SettledFacts`. A reader that joins two facts gives these to
   :func:`~katra.scopes.join_scopes`. A reader of one fact reads
   :meth:`SettledFacts.each_scope`.

**A conflict record** names one group that conflicts and what makes it
conflict. :meth:`SystemGraph.conflicts` gives the records.

1. A group gives a record of the kind ``group`` where two of its observations
   disagree. Its values are the values of the observations of the group that
   state a value.
2. Each pair of :data:`~katra.assertions.CROSS_CONFLICTS` that makes two groups
   conflict (rule 2) gives a record of the kind ``cross`` for each of the two
   groups, each under its own predicate. Its values are the values of the
   observations of the group of the first predicate of the pair that state
   the control missing, and of the observations of the group of the second
   predicate of the pair that state the control present.
3. A group that an answer adjudicates gives no record.
4. Two records with one kind, subject, predicate, scope key and set of values
   are one record. A ``group`` record and a ``cross`` record stay two records,
   also where they hold the same values.
5. The values of a record hold each value once, in the text of its first
   observation in record order, and they are sorted. Its observations are the
   assertion IDs of the disputed observations of its group, in record order.
   Its scope is the scope of the first of them.
6. The records are sorted by subject, predicate, scope key, values and kind.

**An Assertion** is one value of a fact that one or more rows state, and its
assertion ID names it. Two rows with one ID are two observations of one
assertion (ADR 0180, section 2). :meth:`SystemGraph.observations` gives each
observation of one assertion ID, or each observation of the job, in record
order.

**A projection reads by these rules.** :attr:`AttributeValue.projection` gives
the result for each attribute that a projection reaches.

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
   - ``compatible``: the value rows hold more than one assertion ID, each
     predicate holds several values, and no row states the control missing;
   - ``cross-conflict``: the value rows hold more than one assertion ID and
     more than one predicate, and a value row is in a group that a cross pair
     makes conflict;
   - ``several-predicates``: the value rows hold more than one assertion ID
     and more than one predicate;
   - ``several-values``: the value rows hold more than one assertion ID;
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
   and ``leave`` writes nothing. **A projection into an attribute that a
   submitter's answer settled** (``SystemModel.answered``) writes nothing,
   whatever its effect: the attribute keeps the answer, and the gate (rule 9)
   does not read it.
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
   appears once, and ``; `` joins them. So two spellings of one value both
   appear. The control attributes are
   ``authentication``, ``encryption_in_transit`` and ``encryption_at_rest``.
   A control attribute holds an ``unknown`` control whose detail is that
   text, and the code cuts that text to 200 characters. A text attribute
   holds ``unknown; ``, then that text, and the code cuts the whole string to
   200 characters. A cut string ends in an ellipsis at character 200.
7. **The ADR 0041 guard.** A ``write`` whose value reads ``stated`` writes a
   qualified ``unknown`` with the reason of
   :data:`~katra.assertions.UNCHECKED_BECAUSE` in its place, where no
   observation of the projection drives the value, none of its value rows
   (rule 2) has the assessment ``supported``, and the attribute does not read
   ``stated`` before the write. Where the attribute reads ``absent`` before the
   write, the guard writes nothing. A review counts only for the value and the
   scope of its own row, so a ``supported`` row of ``unknown`` lifts no guard.
8. A ``write`` that the guard lets through, with an observation of the basis
   ``inferred``, adds an Assumption on the attribute where the model holds
   none. Its basis reads ``inferred by the assertion pass from the sources
   (<IDs>)``, where ``<IDs>`` is each distinct assertion ID of the
   observations of the projection, sorted and joined by ``, ``. The code cuts
   the basis to 1000 characters.
9. **The gate** (rule 6) reads each ``write`` and ``qualify`` projection that
   is not ``answered``. A ``rejected`` projection carries the codes of its
   issues, and its attribute keeps what extraction wrote.

   - Where the model holds an issue before any projection, each projection
     is ``rejected`` with the codes of those issues.
   - Else the validity gate reads the model with one projection alone written
     in, for each projection. A projection is ``rejected`` where the gate
     finds an issue there, with the codes of those issues.
   - Then the gate reads the model with each projection that passed written
     in. Where it finds an issue there, each of those projections is
     ``rejected`` with the codes of those issues too.

10. **The status** says what happened to the value of the projection. It is the
    first of these that holds:

    - ``answered``: a submitter's answer settled the attribute (rule 5);
    - ``held-back``: the effect is ``leave``, so the attribute keeps what
      extraction wrote;
    - ``rejected``: the gate refuses the projection (rule 9);
    - ``qualified``: the effect is ``qualify``, so the attribute holds a
      qualified ``unknown`` (rule 6);
    - ``guarded``: the guard stops the write (rule 7), so the attribute holds
      a qualified ``unknown``, or keeps the stated absence;
    - ``applied``: the attribute holds the value of the projection.

    The value of the projection is the proposed value, and
    :attr:`AttributeValue.value` is the effective value.

11. **The status and the gate codes read the extracted model** (rules 7, 9 and
    10). A graph of a model that the catalog is projected into already gives
    the two from the record of the job (``AssertionRecord.projections``). Where
    the graph holds no record of a projection, its status is ``None``: it is
    not available, and the gate codes are empty.

**The extracted value** of an attribute (:attr:`AttributeValue.extracted`) is
the first of these that holds:

1. The value that ``SystemModel.extracted_values`` holds for the attribute.
2. ``None``, where a submitter's answer settled the attribute: the value is
   not available.
3. The value that the model holds before a projection of this graph.

**The model against the rows** reads the effective value of each attribute.

1. The **stating rows** of a projection are its value rows (rule 2 of the
   projection) that have no scope.
2. A projection is **contradicted** where the effective value of its
   attribute reads ``stated`` or ``absent``, each stating row reads one state,
   and that state is the other one. A stating row reads the state of its value
   as rule 4 of the projection spells it, written into the attribute.
3. An observation is **contradicted** where it is settled, its assertion ID is
   the ID of a stating row of a contradicted projection, and no stating row of
   that projection drives the value.
4. A projection **hides its qualification** where its effect is ``qualify``,
   its status is not ``answered``, and the effective value of its attribute does not
   read ``unverified``.
5. An attribute is **held open** where its projection is contradicted or hides
   its qualification.

**The Evidence Catalog** maps each Evidence Reference to its **Ground**, in
this order. A reference that comes again keeps its first place.

1. For each element in model order, and each attribute of
   :meth:`SystemGraph.attribute_names` in that order: ``unknown:<element
   ID>:<attribute>`` with an ``unknown-attribute`` ground, where the projection
   into the attribute hides its qualification or the effective value reads
   ``unverified``. Else ``absent:<element ID>:<attribute>`` with an
   ``absent-attribute`` ground, where the effective value reads ``absent``,
   the attribute is one of
   :data:`~katra.analysis.CONTROL_ATTRIBUTES`, and the attribute is not held
   open.
2. ``crossing:<flow ID>`` with a ``derived-fact`` ground, for each decided
   Boundary Crossing in the order of :meth:`SystemGraph.crossings`.
3. The assertion ID with an ``assertion`` ground, for each settled
   observation that is not contradicted, in record order, unless the graph
   carries it. The graph carries an observation where the projection that it
   reaches has the reason ``stated`` or ``absent``, and the effective value of
   the attribute is the value of that projection, written into the attribute.
4. The assertion ID with an ``unknown-assertion`` ground for each observation
   of the value ``unknown`` in record order, and then for each disputed
   observation in record order, where the observation projects into no
   attribute, or its assertion ID is behind a projection that hides its
   qualification. Then the assertion ID with an ``unknown-assertion`` ground
   for each contradicted observation in record order, with no other
   condition.

**A relationship** (ADR 0181) is a Data Flow, or the rows of one relationship
predicate that have one ID. :data:`RELATIONSHIPS` gives the participant roles
of each predicate, the place of its second end, and whether the second end is
a part of its ID. A disputed row is among the observations of its relationship,
and not among the settled ones.

**The structure of the Data Flows** reads the effective value of each
``trust_zone``:

1. A Data Flow is a **Boundary Crossing** where the zone of one of its two ends
   is ``unknown``, or where the two zones differ. The crossing is **decided**
   where neither zone is ``unknown``. An end is **assumed** where an
   Assumption on ``trust_zone`` names it.
2. A **Through Path** goes through an external entity, a process or a data
   store whose zone is ``unknown``. Each zone other than ``unknown`` that a
   Data Flow comes in from pairs with each different zone other than
   ``unknown`` that a Data Flow goes out to. The first Data Flow in and the
   first Data Flow out in model order stand for the pair. The paths are in
   the order of the elements, then of the zone in, then of the zone out, each
   zone in the order of its first Data Flow.
3. An element **reaches** each element that a chain of Data Flows goes to
   from it, and never itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from enum import Enum
from functools import cached_property
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Final,
    Literal,
    NamedTuple,
    Protocol,
    get_args,
    overload,
)
from weakref import WeakKeyDictionary

from katra.analysis import (
    ControlState,
    ModelText,
    assumed_ends,
    comparable_asset_tags,
    crossings_by_flow,
    held_state,
    held_text,
    joined_text,
    reachable_from,
    text_attributes,
    through_paths,
)
from katra.assertions import (
    PROJECTION_EFFECT,
    REGISTRY,
    UNIVERSAL_TERMS,
    AnswerAt,
    Assertion,
    AssertionCatalog,
    Assessment,
    Basis,
    CatalogStatus,
    Conflict,
    ConflictKind,
    Origin,
    PredicateName,
    ProjectedField,
    ProjectionOutcome,
    ProjectionReason,
    ProjectionRejections,
    ProjectionStatus,
    Qualifier,
    QualifierKind,
    SubjectType,
    UnknownReason,
    answers_of,
    assertion_id,
    conflicts,
    contradicted,
    disputed,
    guarded_projections,
    held_open_attributes,
    identity_parts,
    place_identity,
    project,
    projected_attribute,
    projection_rejections,
    rows_by_assertion,
    settled,
    states_missing,
)
from katra.capabilities import CapabilityFact, Presence
from katra.claims import Ground
from katra.parsing import member, table_entry
from katra.system_model import (
    ENDPOINT_PREFIXES,
    BoundaryCrossing,
    DataFlow,
    Element,
    ElementPrefix,
    SystemModel,
    answered_places,
    attribute_names,
    quoted_citations,
)

if TYPE_CHECKING:
    from katra.fact_answers import FactAnswer

__all__ = [
    "ANY_SCOPE",
    "RELATIONSHIPS",
    "AcrossScopes",
    "AnyScope",
    "AssumedValue",
    "AttributeValue",
    "ConflictRecord",
    "Crossing",
    "End",
    "FactGroup",
    "FactScope",
    "GraphFlow",
    "Node",
    "NodeType",
    "Observation",
    "ParticipantRole",
    "ProjectionRecord",
    "RecordGraph",
    "Relationship",
    "RelationshipShape",
    "SettledFacts",
    "SystemGraph",
    "ThroughPath",
    "graph_element_names",
    "graph_element_nodes",
    "graph_elements",
    "graph_endpoint_nodes",
    "graph_flows",
    "graph_nodes",
    "graph_scope_text",
    "graph_text",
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
# partial: another predicate states a fact of its subject and connects it to nothing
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


#: The scope of a fact: each qualifier as its kind and its value. The empty
#: scope is the fact that names no qualifier.
FactScope = tuple[tuple[QualifierKind, str], ...]


class AnyScope(Enum):
    """The type of :data:`ANY_SCOPE`, which is its one member."""

    ANY_SCOPE = "any scope"


#: The scope of a lookup that reads the facts of every scope.
ANY_SCOPE: Final = AnyScope.ANY_SCOPE


#: The type of a node: an element type, or a subject type of the catalog.
NodeType = Literal[ElementPrefix, SubjectType]


@dataclass(frozen=True)
class Node:
    """A thing of the record that a fact can be about.

    ``type`` is the element type of an element (``entity``, ``process``,
    ``store``, ``flow``, ``boundary``), or the subject type of a catalog
    subject that is not an element (:data:`NodeType`).
    """

    id: str
    type: NodeType
    label: str


@dataclass(frozen=True)
class Observation:
    """One row of the catalog, with the result of the settle rules.

    ``id`` is the assertion ID. ``place`` is the assertion ID of the row with
    the value ``unknown``: its subject, its predicate and its scope name the
    place. ``scope`` holds each qualifier as its kind and its value, in the
    order of the row, and ``scope_key`` is the scope key of the assertion ID.
    ``support`` holds each span of the row as the label of its Source and its
    quote, in the order of the row. ``assessor`` names who assessed the row,
    and is blank where nobody did. ``reason`` is the reason of an ``unknown``
    value, else ``None``. ``attribute`` is the attribute that the observation
    projects into, or ``None``. ``states_missing`` says whether the
    observation states the control missing. The specification in the module
    docstring states each term. Each field reads the catalog alone, so an
    observation does not depend on the model.
    """

    id: str
    place: str
    subject: str
    predicate: str
    scope: FactScope
    scope_key: str
    support: tuple[tuple[str, str], ...]
    value: str
    basis: Basis
    origin: Origin
    assessment: Assessment
    assessor: str
    reason: UnknownReason | None
    settled: bool
    disputed: bool
    attribute: ProjectedField | None
    states_missing: bool


@dataclass(frozen=True)
class FactGroup:
    """The facts of one subject under one predicate, at one scope.

    ``observations`` holds each observation of the subject and the
    predicate at the scope of the lookup, in record order. The predicate is
    the original predicate, so two predicates that project into one attribute
    give two groups. ``state`` is ``unasked`` where no observation exists, else
    ``conflicting`` where one is disputed, else ``unknown`` where none is
    settled, else ``answered``.
    """

    subject: str
    predicate: str
    observations: tuple[Observation, ...]
    state: CatalogStatus

    @property
    def settled(self) -> tuple[Observation, ...]:
        """The effective value: each settled observation, in record order."""
        return tuple(entry for entry in self.observations if entry.settled)


@dataclass(frozen=True)
class AcrossScopes:
    """The observations of one lookup in any scope, settled or not.

    It gives only the settled ones, as :class:`SettledFacts`, so no rule rests
    on a disputed or an open observation. Each member keeps the order. The truth
    value raises ``TypeError``, because it cannot say whether a fact is settled.
    :meth:`SystemGraph.observations` gives every observation, for an inspection.
    """

    _observations: tuple[Observation, ...]

    def __bool__(self) -> bool:
        raise TypeError("test the truth value of the settled facts of a lookup")

    @property
    def settled(self) -> SettledFacts:
        """The settled observations."""
        return SettledFacts(
            tuple(entry for entry in self._observations if entry.settled)
        )

    def holding(self, value: str) -> SettledFacts:
        """The settled observations whose value is ``value``."""
        return SettledFacts(
            tuple(
                entry
                for entry in self._observations
                if entry.settled and entry.value == value
            )
        )


@dataclass(frozen=True)
class SettledFacts:
    """Settled observations of any scope, such as one step of a join.

    Two of them can hold in different scopes, so only :meth:`each_scope` gives
    them, for a reader of one fact. The other members split and add them, and
    each result is a ``SettledFacts``. :func:`~katra.scopes.join_scopes` reads
    the steps of a join. The truth value says whether it holds an observation.
    Each member keeps the order. An observation that is not settled raises
    ``ValueError``.
    """

    _observations: tuple[Observation, ...]

    def __post_init__(self) -> None:
        if not all(entry.settled for entry in self._observations):
            raise ValueError("a settled fact must be a settled observation")

    def __bool__(self) -> bool:
        return bool(self._observations)

    def __add__(self, other: SettledFacts) -> SettledFacts:
        """The observations of this value, then those of ``other``."""
        return SettledFacts(self._observations + other._observations)

    def by_value(self) -> dict[str, SettledFacts]:
        """The observations of each value, in the order of the first one."""
        found: dict[str, list[Observation]] = {}
        for entry in self._observations:
            found.setdefault(entry.value, []).append(entry)
        return {value: SettledFacts(tuple(rows)) for value, rows in found.items()}

    def each_scope(self) -> tuple[Observation, ...]:
        """Each observation with its scope, for a reader that joins it with no
        other fact."""
        return self._observations


@dataclass(frozen=True)
class AssumedValue:
    """One Assumption: the element and the attribute that it names, and its
    basis."""

    element_id: str
    attribute: str
    basis: str


@dataclass(frozen=True)
class ConflictRecord:
    """One group that conflicts, and what makes it conflict.

    ``kind`` is ``group`` where two observations of the group disagree, and
    ``cross`` where a pair of :data:`~katra.assertions.CROSS_CONFLICTS` makes
    the group conflict. ``subject``, ``predicate`` and ``scope_key`` name the
    group, and the predicate is the original predicate. ``scope`` holds each
    qualifier of the group as its kind and its value. ``values`` holds the
    values in conflict, and ``observations`` the assertion ID of each disputed
    observation of the group. The specification in the module docstring
    states each term.
    """

    kind: ConflictKind
    subject: str
    predicate: str
    scope: FactScope
    scope_key: str
    values: tuple[str, ...]
    observations: tuple[str, ...]


@dataclass(frozen=True)
class ProjectionRecord:
    """One projection and its status.

    ``value`` is the value that the projection proposes. ``status`` says what
    happened to it (rule 10 of the projection), and it is ``None`` where the
    graph cannot know it (rule 11). :attr:`AttributeValue.value` is the
    effective value of the attribute. ``observations`` holds the assertion ID
    of each observation that reaches the attribute, sorted. ``gate_codes``
    holds the sorted codes of the issues of the gate where the status is
    ``rejected``, else nothing.
    """

    element_id: str
    attribute: ProjectedField
    value: str
    reason: ProjectionReason
    status: ProjectionStatus | None
    observations: tuple[str, ...]
    gate_codes: tuple[str, ...]


@dataclass(frozen=True, eq=False)
class AttributeValue:
    """The effective value of one attribute of one element.

    ``value`` is the value after each applied projection, as text: a
    control as ``control_text`` spells it, and text as it is. ``reading`` is
    ``stated``, ``absent`` or ``unverified`` by the state of a control or by
    the first word of text (``unknown`` or blank: ``unverified``; ``none``:
    ``absent``). ``extracted`` is the observation of the attribute fact: the
    value that extraction wrote, as text, or ``None`` where it is not
    available. :attr:`projection` is the projection into the attribute, or
    ``None``.

    ``find_projection`` gives the projection. The graph calls it only when a
    reader asks for the projection, so a reader of the value does not run the
    gate. Two values are equal where each field and the projection are equal.
    """

    element_id: str
    attribute: str
    value: str
    reading: ControlState
    extracted: str | None
    find_projection: Callable[[], ProjectionRecord | None] = field(
        repr=False, compare=False
    )

    @property
    def projection(self) -> ProjectionRecord | None:
        """The projection into the attribute, or ``None``."""
        return self.find_projection()

    def _compared(self) -> tuple[object, ...]:
        held = (getattr(self, one.name) for one in fields(self) if one.compare)
        return (*held, self.projection)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, AttributeValue):
            return NotImplemented
        return self._compared() == other._compared()

    def __hash__(self) -> int:
        return hash(self._compared())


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
    ``settled`` names each settled row, in record order, by its assertion ID
    and its origin. Two rows of one assertion ID have two origins, and one of
    them can be settled alone.
    """

    id: str
    type: PredicateName | Literal["data-flow"]
    ends: tuple[End, ...]
    scope: FactScope
    observations: tuple[str, ...]
    settled: tuple[tuple[str, Origin], ...]


@dataclass(frozen=True)
class Crossing:
    """One **Boundary Crossing**: a Data Flow whose two ends the model does not
    place in one zone.

    ``source_zone`` and ``destination_zone`` are the zones of the two ends.
    ``decided`` is ``False`` where one of them is ``unknown``.
    ``source_assumed`` and ``destination_assumed`` say whether an Assumption
    on ``trust_zone`` names that end.
    """

    flow_id: str
    source_zone: str
    destination_zone: str
    decided: bool
    source_assumed: bool
    destination_assumed: bool


@dataclass(frozen=True)
class ThroughPath:
    """One **Through Path**: a Data Flow in to ``through`` from one zone, and a
    Data Flow out of it to a different zone.

    ``in_crossing`` is the crossing of the Data Flow in, and ``out_crossing``
    the crossing of the Data Flow out. Each one is undecided, because the zone
    of ``through`` is ``unknown``.
    """

    through: str
    in_crossing: Crossing
    out_crossing: Crossing

    @property
    def from_zone(self) -> str:
        """The zone of the source of the Data Flow in."""
        return self.in_crossing.source_zone

    @property
    def to_zone(self) -> str:
        """The zone of the destination of the Data Flow out."""
        return self.out_crossing.destination_zone


class SystemGraph(Protocol):
    """The typed graph of one job."""

    def nodes(self) -> tuple[Node, ...]:
        """Each element in the order of ``SystemModel.elements``, then each
        catalog subject that is not an element, in catalog order."""
        ...

    def subject_nodes(self) -> tuple[Node, ...]:
        """Each catalog subject in catalog order, a subject whose ID is an
        Element ID too. The label is the label of the subject."""
        ...

    def attribute_names(self, element_id: str) -> tuple[str, ...]:
        """The attributes of the element type of an element, in the order of
        the schema: the fields that the element type adds to the fields that
        each element has.

        Raises ``KeyError`` for an element that the model does not hold.
        """
        ...

    def assumed_zones(self) -> frozenset[str]:
        """Each element whose ``trust_zone`` an Assumption names."""
        ...

    def assumed_values(self) -> tuple[AssumedValue, ...]:
        """Each Assumption of the extracted model in model order, then each
        Assumption that rule 8 of the projection adds, sorted by element and
        then attribute."""
        ...

    def citations(self, element_id: str) -> tuple[tuple[str, str], ...]:
        """Each citation of an element as the label of its Source and its
        excerpt, in model order.

        Raises ``KeyError`` for an element that the model does not hold.
        """
        ...

    def quoted_citations(self, element_id: str) -> tuple[tuple[str, str], ...]:
        """Each citation of :meth:`citations` that quotes a Source: a
        citation with a label and an excerpt.

        Raises ``KeyError`` for an element that the model does not hold.
        """
        ...

    def held_assets(self, element_id: str) -> tuple[str, ...]:
        """The asset tags of an element as the model holds them: in model
        order, each one as often as the model holds it.

        Raises ``KeyError`` for an element that the model does not hold.
        """
        ...

    def capability_states(self) -> Mapping[str, Presence]:
        """The state of each capability that a capability statement of the
        prepared model names: ``present`` or ``absent`` where all its
        statements state that one state, else ``unknown``.

        The statements are those of the extracted model. Where a projection
        applies, :func:`~katra.field_capabilities.with_field_capabilities`
        writes the field statements again from the effective values, as the
        validity gate reads the model with the projections written in. On a
        graph that :meth:`supposed` gives, the statements are those that
        :meth:`supposed` states.
        """
        ...

    def capability_facts(self) -> Mapping[str, CapabilityFact]:
        """What the capability statements of :meth:`capability_states` say
        about each capability that they name, with the evidence of the state.

        Where all the statements of a capability state one state, the fact has
        that state, and its evidence is the quote of each statement, in model
        order: ``<source label>: <source excerpt>``, with `` (<basis>)``
        after it for a statement whose origin is ``field``. Else the fact is
        ``unknown`` and has no evidence. No fact names a parent capability
        (``derived_from`` is blank).
        """
        ...

    def supposed(self, answer: FactAnswer) -> SystemGraph:
        """The graph of the same job with the capability statement of
        ``answer`` written in: a read of what a possible answer would change.

        Where ``answer`` is a known answer to a capability question, the
        supposed graph holds no statement of the capability of ``answer`` that
        this graph holds. After the other statements it holds one statement
        of that capability: ``present`` where the value is ``yes``, else
        ``absent``. Its quote is ``<the label of the answers Source>: <the
        line of the answer>``
        (:func:`~katra.fact_answers.fact_line`). Where ``answer`` is not a
        known answer to a capability question, the supposed graph holds the
        statements of this graph.

        :meth:`capability_states` and :meth:`capability_facts` of the supposed
        graph read its statements. Each other member gives what this graph
        gives. The supposed graph is a value: this graph does not change, and
        no store holds the supposed graph or its statement.
        """
        ...

    def held_open_attributes(self) -> frozenset[tuple[str, str]]:
        """Each element ID and attribute that is held open."""
        ...

    def contradicted(self) -> frozenset[str]:
        """The assertion ID of each contradicted observation."""
        ...

    def evidence(self) -> Mapping[str, Ground]:
        """The Evidence Catalog, in the order that the module docstring
        states."""
        ...

    def relationships(self) -> tuple[Relationship, ...]:
        """Each Data Flow in model order, then each relationship of the catalog
        in the order of its first row."""
        ...

    def conflicts(self) -> tuple[ConflictRecord, ...]:
        """Each conflict record of the job, in the order that the module
        docstring states."""
        ...

    @overload
    def facts(self, subject: str, predicate: str, *, scope: FactScope) -> FactGroup: ...

    @overload
    def facts(
        self, subject: str, predicate: str, *, scope: AnyScope
    ) -> AcrossScopes: ...

    def facts(
        self, subject: str, predicate: str, *, scope: FactScope | AnyScope
    ) -> FactGroup | AcrossScopes:
        """The observations of one subject under one original predicate, with
        the result of the settle rules: those of ``scope`` alone, or those of
        each scope for :data:`ANY_SCOPE`. The module docstring states when two
        scopes are one."""
        ...

    def observations(self, assertion: str | None = None) -> tuple[Observation, ...]:
        """Each observation whose assertion ID is ``assertion``, or each
        observation of the job where ``assertion`` is ``None``. Each comes in
        record order, with the result of the settle rules. An ID that no row
        has gives nothing."""
        ...

    def attribute(self, element_id: str, attribute: str) -> AttributeValue:
        """The effective value of an attribute that holds text or a control.

        Raises ``KeyError`` for an element that the model does not hold. Raises
        ``TypeError`` for an attribute that the element type does not have,
        and for an attribute that holds neither text nor a control.
        """
        ...

    def assets(self, element_id: str) -> tuple[str, ...]:
        """The asset tags of an element, sorted, each one once.

        Raises ``KeyError`` for an element that the model does not hold.
        """
        ...

    def crossings(self) -> tuple[Crossing, ...]:
        """Each Boundary Crossing, in the order of its Data Flow."""
        ...

    def through_paths(self) -> tuple[ThroughPath, ...]:
        """Each Through Path, in the order that rule 2 of the structure of the
        Data Flows in the module docstring states."""
        ...

    def flow_ends(self, flow_id: str) -> tuple[str, str] | None:
        """The source and the destination of the Data Flow ``flow_id``, or
        ``None`` where ``flow_id`` names no Data Flow.

        The graph computes the table of the ends once, so a lookup costs no
        walk of the model.
        """
        ...

    def flows_at(self, element_id: str) -> tuple[str, ...]:
        """The Element ID of each Data Flow whose source or destination is
        ``element_id``, in model order, each one once. Empty for an ID that no
        Data Flow names as an end.

        The graph computes the table of the Data Flows once, so a lookup costs
        no walk of the model.
        """
        ...

    def reachable_from(self, element_id: str) -> tuple[str, ...]:
        """Each element that ``element_id`` reaches, each one once, breadth first.

        First come the destinations of the Data Flows out of ``element_id``, in
        model order. Then come the destinations of the Data Flows out of each
        of those, in the same order, and so on.
        """
        ...


#: The node type of each of the five element types.
_ELEMENT_TYPES: tuple[ElementPrefix, ...] = get_args(ElementPrefix)


def graph_nodes(graph: SystemGraph, node_type: NodeType) -> tuple[str, ...]:
    """The ID of each node of ``node_type``, in model order."""
    return tuple(node.id for node in graph.nodes() if node.type == node_type)


def graph_element_nodes(graph: SystemGraph) -> tuple[Node, ...]:
    """The node of each element, in model order."""
    return tuple(node for node in graph.nodes() if node.type in _ELEMENT_TYPES)


def graph_endpoint_nodes(graph: SystemGraph) -> tuple[Node, ...]:
    """The node of each element that a Data Flow can run between, in model
    order: each external entity, process and data store."""
    return tuple(node for node in graph.nodes() if node.type in ENDPOINT_PREFIXES)


class GraphFlow(NamedTuple):
    """One Data Flow of the typed graph: its Element ID and its two ends."""

    id: str
    source: str
    destination: str


def graph_element_names(graph: SystemGraph) -> dict[str, str]:
    """The name of each element, by its Element ID, in model order."""
    return {node.id: node.label for node in graph_element_nodes(graph)}


def graph_flows(graph: SystemGraph) -> tuple[GraphFlow, ...]:
    """Each Data Flow of ``graph``, in model order.

    **The one reader of which relationship of the typed graph is a Data
    Flow.** It refuses a Data Flow with an end that is no node.
    """
    return tuple(
        _graph_flow(found)
        for found in graph.relationships()
        if found.type == "data-flow"
    )


def _graph_flow(found: Relationship) -> GraphFlow:
    source, destination = (end.node for end in found.ends)
    if source is None or destination is None:
        raise ValueError(f"the data flow {found.id!r} has an end with no node")
    return GraphFlow(found.id, source, destination)


#: The text of each graph that :func:`graph_text` read, while the graph lives.
_TEXTS: WeakKeyDictionary[SystemGraph, ModelText] = WeakKeyDictionary()


def graph_text(graph: SystemGraph) -> ModelText:
    """The text that :func:`~katra.analysis.names_term` searches: the
    effective value of each :data:`~katra.analysis.TEXT_ATTRIBUTES` attribute
    of each element, in model order.

    The function reads the text of one graph once. A graph does not change,
    and the entry goes with the graph.
    """
    if graph not in _TEXTS:
        _TEXTS[graph] = joined_text(
            graph.attribute(node.id, attribute).value
            for node in graph_element_nodes(graph)
            for attribute in text_attributes(node.type)
        )
    return _TEXTS[graph]


def graph_elements(graph: SystemGraph) -> tuple[str, ...]:
    """The Element ID of each element, in model order."""
    return tuple(node.id for node in graph_element_nodes(graph))


def graph_scope_text(observation: Observation) -> str:
    """The scope of ``observation`` as the words that follow its fact:
    ``, where <kind> is <value>`` for each qualifier, and blank with none.

    The words of a scope in a row of the Evidence Catalog and in a Candidate.
    """
    return "".join(f", where {kind} is {value}" for kind, value in observation.scope)


def _scope(entry: Assertion) -> FactScope:
    return tuple((qualifier.kind, qualifier.value) for qualifier in entry.scope)


def _relationship_id(entry: Assertion, shape: RelationshipShape) -> str:
    parts = identity_parts(entry)
    held = f"relationship:{parts.predicate}~{parts.subject}~{parts.scope}"
    return f"{held}~{parts.value}" if shape.end_in_id else held


def _crossing(found: BoundaryCrossing, flow: DataFlow) -> Crossing:
    source_assumed, destination_assumed = assumed_ends(found, flow)
    return Crossing(
        flow_id=found.flow_id,
        source_zone=found.source_zone,
        destination_zone=found.destination_zone,
        decided=found.decided,
        source_assumed=source_assumed,
        destination_assumed=destination_assumed,
    )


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


def _conflict_record(found: Conflict, rows: list[Assertion]) -> ConflictRecord:
    return ConflictRecord(
        kind=found.kind,
        subject=found.subject,
        predicate=found.predicate,
        scope=_scope(rows[0]),
        scope_key=found.scope,
        values=found.values,
        observations=tuple(map(assertion_id, rows)),
    )


class RecordGraph:
    """The typed graph of the System Model and the assertion catalog of a job.

    ``model`` is the model that passed the validity gate, and ``catalog`` is
    its catalog, or ``None`` where the job ran no assertion pass. ``prepared``
    is the model that the graph reads. Where it is ``None``, as
    :meth:`of_extracted` gives it, the graph reads the model that
    :func:`~katra.evidence.prepared_model` gives for the two, and projects it
    on its first read of it. ``rejected`` is what
    :func:`~katra.assertions.projection_rejections` gives for the two, for a
    caller that holds it already. ``outcomes`` is the recorded outcome of the
    projections of a model that the catalog is projected into already, and it
    is ``None`` where the graph computes the outcomes from ``model``.
    """

    def __init__(
        self,
        model: SystemModel,
        catalog: AssertionCatalog | None,
        *,
        prepared: SystemModel | None,
        rejected: ProjectionRejections | None = None,
        outcomes: Sequence[ProjectionOutcome] | None = None,
    ) -> None:
        self._extracted = model
        self._given_catalog = catalog
        self._prepared = prepared
        self._given_rejected = rejected
        self._given_outcomes = outcomes

    @classmethod
    def of_extracted(
        cls, model: SystemModel, catalog: AssertionCatalog | None
    ) -> RecordGraph:
        """The typed graph of the model that extraction wrote and its catalog,
        such as the model of a paused job's checkpoint.

        The prepared model is the model that
        :func:`~katra.evidence.prepared_model` gives, on the first read of it.
        """
        return cls(model, catalog, prepared=None)

    @classmethod
    def of_projected(
        cls,
        model: SystemModel,
        catalog: AssertionCatalog | None,
        outcomes: Sequence[ProjectionOutcome] = (),
    ) -> RecordGraph:
        """The typed graph of a model that ``catalog`` is projected into
        already, such as the model of a Report.

        ``model`` holds the extracted value of each attribute that a projection
        wrote. ``outcomes`` is the record of the projections of the job
        (:attr:`~katra.assertions.AssertionRecord.projections`), which a Report
        gives. A caller with no such record gets each projection with the
        status ``None``.
        """
        return cls(model, catalog, prepared=model, outcomes=outcomes)

    def record_texts(self) -> tuple[str, str]:
        """The two texts of the record of the graph, for a cache key: the JSON
        of the model, and the JSON of the catalog, or an empty text where the
        job has no catalog. The texts read no projection, so they decide the
        graph only where :meth:`of_extracted` gives it: each other graph
        raises a :class:`ValueError`."""
        if self._prepared is not None:
            raise ValueError("only a graph of the extracted record has its texts")
        catalog = self._given_catalog
        return self._extracted.model_dump_json(), (
            "" if catalog is None else catalog.model_dump_json()
        )

    @cached_property
    def _catalog(self) -> AssertionCatalog:
        return (
            AssertionCatalog() if self._given_catalog is None else self._given_catalog
        )

    @cached_property
    def _model(self) -> SystemModel:
        if self._prepared is not None:
            return self._prepared
        # katra.evidence imports the framework packages, whose Candidate rules
        # import this module.
        from katra.evidence import prepared_model

        return prepared_model(self._extracted, self._given_catalog)

    @cached_property
    def _elements(self) -> dict[str, Element]:
        return {element.id: element for element in self._model.elements()}

    @cached_property
    def _extracted_elements(self) -> dict[str, Element]:
        return {element.id: element for element in self._extracted.elements()}

    @cached_property
    def _crossings(self) -> dict[str, Crossing]:
        flows = {flow.id: flow for flow in self._model.data_flows}
        return {
            flow_id: _crossing(found, flows[flow_id])
            for flow_id, found in crossings_by_flow(self._model).items()
        }

    @cached_property
    def _relationships(self) -> tuple[Relationship, ...]:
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
                settled=(),
            )
            for flow in self._model.data_flows
        )
        held: dict[
            str, tuple[PredicateName, Assertion, list[End], list[Assertion]]
        ] = {}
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
            rows.append(entry)
        rows_of = tuple(
            Relationship(
                id=identity,
                type=name,
                ends=tuple(found),
                scope=_scope(first),
                observations=tuple(map(assertion_id, rows)),
                settled=tuple(
                    (assertion_id(entry), entry.origin)
                    for entry in rows
                    if id(entry) in self._settled
                ),
            )
            for identity, (name, first, found, rows) in held.items()
        )
        return flows + rows_of

    @cached_property
    def _settled(self) -> frozenset[int]:
        return frozenset(map(id, settled(self._catalog)))

    @cached_property
    def _disputed_rows(self) -> tuple[Assertion, ...]:
        return disputed(self._catalog)

    @cached_property
    def _disputed(self) -> frozenset[int]:
        return frozenset(map(id, self._disputed_rows))

    @cached_property
    def _disputed_groups(self) -> dict[tuple[str, str, str], list[Assertion]]:
        groups: dict[tuple[str, str, str], list[Assertion]] = {}
        for entry in self._disputed_rows:
            key = (entry.subject, entry.predicate, identity_parts(entry).scope)
            groups.setdefault(key, []).append(entry)
        return groups

    @cached_property
    def _observations(self) -> tuple[Observation, ...]:
        return tuple(map(self._observation, self._catalog.entries))

    @cached_property
    def _by_assertion(self) -> dict[str, tuple[Assertion, ...]]:
        return rows_by_assertion(self._catalog)

    @cached_property
    def _held_open(self) -> frozenset[tuple[str, str]]:
        return held_open_attributes(self._catalog, self._model)

    @cached_property
    def _answers(self) -> AnswerAt:
        return answers_of(self._catalog)

    @cached_property
    def _answered_places(self) -> frozenset[tuple[str, str]]:
        return answered_places(self._extracted)

    @cached_property
    def _extracted_values(self) -> dict[tuple[str, str], str]:
        return {
            (entry.element_id, entry.attribute): entry.value
            for entry in self._extracted.extracted_values
        }

    def projection_outcomes(self) -> list[ProjectionOutcome]:
        """The outcome of each projection of the job, in the order of
        :func:`~katra.assertions.project`, for the record of the job.

        **The one writer of the outcomes.** ``prepare`` stores them in
        :attr:`~katra.assertions.AssertionRecord.projections`. A graph of a
        projected model cannot compute them, so it gives the outcomes that it
        holds.
        """
        if self._given_outcomes is not None:
            return list(self._given_outcomes)
        rejected = (
            projection_rejections(self._extracted, self._catalog)
            if self._given_rejected is None
            else self._given_rejected
        )
        guarded = guarded_projections(self._extracted, self._catalog)
        answered = self._answered_places
        outcomes = []
        for projection in project(self._catalog):
            key = (projection.element_id, projection.attribute)
            status: ProjectionStatus = (
                "answered"
                if key in answered
                else "held-back"
                if PROJECTION_EFFECT[projection.reason] == "leave"
                else "rejected"
                if key in rejected
                else "qualified"
                if PROJECTION_EFFECT[projection.reason] == "qualify"
                else "guarded"
                if key in guarded
                else "applied"
            )
            outcomes.append(
                ProjectionOutcome(
                    element_id=projection.element_id,
                    attribute=projection.attribute,
                    status=status,
                    gate_codes=tuple(
                        sorted({issue.code for issue in rejected.get(key, ())})
                    ),
                )
            )
        return outcomes

    @cached_property
    def _projections(self) -> dict[tuple[str, str], ProjectionRecord]:
        recorded = {
            (outcome.element_id, outcome.attribute): outcome
            for outcome in self.projection_outcomes()
        }
        records: dict[tuple[str, str], ProjectionRecord] = {}
        for projection in project(self._catalog):
            key = (projection.element_id, projection.attribute)
            outcome = recorded.get(key)
            records[key] = ProjectionRecord(
                element_id=projection.element_id,
                attribute=projection.attribute,
                value=projection.value,
                reason=projection.reason,
                status=None if outcome is None else outcome.status,
                observations=projection.rows,
                gate_codes=() if outcome is None else outcome.gate_codes,
            )
        return records

    def _observation(self, entry: Assertion) -> Observation:
        return Observation(
            id=assertion_id(entry),
            place=place_identity(entry),
            subject=entry.subject,
            predicate=entry.predicate,
            scope=_scope(entry),
            scope_key=identity_parts(entry).scope,
            support=tuple((span.source_label, span.quote) for span in entry.support),
            value=entry.value,
            basis=entry.basis,
            origin=entry.origin,
            assessment=entry.assessment,
            assessor=entry.assessor,
            reason=entry.reason,
            settled=id(entry) in self._settled,
            disputed=id(entry) in self._disputed,
            attribute=projected_attribute(entry.predicate, entry.subject) or None,
            states_missing=states_missing(entry),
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

    def subject_nodes(self) -> tuple[Node, ...]:
        return tuple(
            Node(subject.id, subject.type, subject.label)
            for subject in self._catalog.subjects
        )

    def attribute_names(self, element_id: str) -> tuple[str, ...]:
        return attribute_names(self._elements[element_id])

    def assumed_zones(self) -> frozenset[str]:
        return self._model.assumed_zone_elements()

    def assumed_values(self) -> tuple[AssumedValue, ...]:
        return tuple(
            AssumedValue(entry.element_id, entry.attribute, entry.basis)
            for entry in self._model.assumptions
        )

    def citations(self, element_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            (citation.label, citation.excerpt)
            for citation in self._elements[element_id].citations
        )

    def quoted_citations(self, element_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            (citation.label, citation.excerpt)
            for citation in quoted_citations(self._elements[element_id])
        )

    def held_assets(self, element_id: str) -> tuple[str, ...]:
        return tuple(self._elements[element_id].assets)

    def capability_states(self) -> Mapping[str, Presence]:
        return {key: fact.state for key, fact in self.capability_facts().items()}

    def capability_facts(self) -> Mapping[str, CapabilityFact]:
        return self._model.capability_facts()

    def supposed(self, answer: FactAnswer) -> RecordGraph:
        # katra.fact_writes imports this module.
        from katra.fact_writes import capability_statements

        statements = capability_statements(self._model.capabilities, [answer])
        return RecordGraph(
            self._extracted,
            self._given_catalog,
            prepared=self._model.model_copy(update={"capabilities": statements}),
            rejected=self._given_rejected,
            outcomes=self._given_outcomes,
        )

    def held_open_attributes(self) -> frozenset[tuple[str, str]]:
        return self._held_open

    def contradicted(self) -> frozenset[str]:
        return frozenset(
            assertion_id(entry) for entry in contradicted(self._catalog, self._model)
        )

    def evidence(self) -> Mapping[str, Ground]:
        # katra.evidence imports the framework packages, whose Candidate rules
        # import this module.
        from katra.evidence import evidence_catalog

        return evidence_catalog(self._model, self._catalog)

    def relationships(self) -> tuple[Relationship, ...]:
        return self._relationships

    def conflicts(self) -> tuple[ConflictRecord, ...]:
        return tuple(
            _conflict_record(
                found,
                self._disputed_groups[found.subject, found.predicate, found.scope],
            )
            for found in conflicts(self._catalog)
        )

    @overload
    def facts(self, subject: str, predicate: str, *, scope: FactScope) -> FactGroup: ...

    @overload
    def facts(
        self, subject: str, predicate: str, *, scope: AnyScope
    ) -> AcrossScopes: ...

    def facts(
        self, subject: str, predicate: str, *, scope: FactScope | AnyScope
    ) -> FactGroup | AcrossScopes:
        found = self._answers(subject, predicate)
        if scope is ANY_SCOPE:
            return AcrossScopes(tuple(map(self._observation, found.rows)))
        here = found.at(
            [Qualifier.model_construct(kind=kind, value=value) for kind, value in scope]
        )
        return FactGroup(
            subject, predicate, tuple(map(self._observation, here.rows)), here.status
        )

    def observations(self, assertion: str | None = None) -> tuple[Observation, ...]:
        if assertion is None:
            return self._observations
        return tuple(map(self._observation, self._by_assertion.get(assertion, ())))

    def attribute(self, element_id: str, attribute: str) -> AttributeValue:
        element = self._elements[element_id]
        if attribute not in type(element).model_fields:
            raise TypeError(f"{element_id} has no attribute {attribute!r}")
        held = getattr(element, attribute)
        place = (element_id, attribute)
        extracted = (
            self._extracted_values.get(place)
            if place in self._extracted_values or place in self._answered_places
            else held_text(getattr(self._extracted_elements[element_id], attribute))
        )
        return AttributeValue(
            element_id=element_id,
            attribute=attribute,
            value=held_text(held),
            reading=held_state(held),
            extracted=extracted,
            find_projection=lambda: self._projections.get(place),
        )

    def assets(self, element_id: str) -> tuple[str, ...]:
        return comparable_asset_tags(self._elements[element_id].assets)

    def crossings(self) -> tuple[Crossing, ...]:
        return tuple(self._crossings.values())

    def through_paths(self) -> tuple[ThroughPath, ...]:
        return tuple(
            ThroughPath(
                path.through,
                self._crossings[path.in_flow.id],
                self._crossings[path.out_flow.id],
            )
            for path in through_paths(self._model)
        )

    @cached_property
    def _flow_ends(self) -> dict[str, tuple[str, str]]:
        return {
            flow.id: (flow.source, flow.destination) for flow in self._model.data_flows
        }

    @cached_property
    def _flows_at(self) -> dict[str, tuple[str, ...]]:
        found: dict[str, list[str]] = {}
        for flow_id, ends in self._flow_ends.items():
            for end in dict.fromkeys(ends):
                found.setdefault(end, []).append(flow_id)
        return {end: tuple(flows) for end, flows in found.items()}

    def flow_ends(self, flow_id: str) -> tuple[str, str] | None:
        return self._flow_ends.get(flow_id)

    def flows_at(self, element_id: str) -> tuple[str, ...]:
        return self._flows_at.get(element_id, ())

    def reachable_from(self, element_id: str) -> tuple[str, ...]:
        return tuple(reachable_from(self._model, element_id))


def empty_graph() -> SystemGraph:
    """The typed graph of a model with no element and of no catalog."""
    return RecordGraph.of_projected(SystemModel(), None)
