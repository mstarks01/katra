"""A second :class:`~katra.graph_api.SystemGraph`, written from the specification
in :mod:`katra.graph_api`.

:class:`MemoryGraph` reads plain data and holds its own settle logic and its
own projection logic. It calls no settle reader or projection reader of
:mod:`katra.assertions`. Only :func:`memory_record` reads the stored records:
it copies their data, their assertion IDs, the facts of the registry and the
validity gate into a :class:`MemoryRecord`, and it decides nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, field, replace
from typing import Literal, overload

from katra import graph_api
from katra.analysis import CONTROL_ATTRIBUTES
from katra.assertions import (
    CROSS_CONFLICTS,
    REGISTRY,
    AssertionCatalog,
    Assessment,
    Basis,
    CatalogStatus,
    ConflictKind,
    Origin,
    PredicateName,
    ProjectedField,
    ProjectionOutcome,
    ProjectionReason,
    ProjectionStatus,
    QualifierKind,
    SubjectType,
    UnknownReason,
    assertion_id,
    identity_parts,
    place_identity,
)
from katra.capabilities import CapabilityFact, Presence
from katra.claims import Ground
from katra.fact_answers import FactAnswer, fact_line, key_ref
from katra.field_capabilities import with_field_capabilities
from katra.graph_api import (
    ANY_SCOPE,
    RELATIONSHIPS,
    AcrossScopes,
    AnyScope,
    AttributeValue,
    Crossing,
    End,
    FactGroup,
    FactScope,
    Node,
    ProjectionRecord,
    Relationship,
    ThroughPath,
)
from katra.grounding import normalize
from katra.parsing import member
from katra.sources import ANSWERS_LABEL
from katra.system_model import (
    ELEMENT_CLASSES,
    Assumption,
    DataFlow,
    ElementControl,
    ElementPrefix,
    SystemModel,
    attribute_names,
    control_from_text,
    control_text,
)
from katra.validation import validate

#: The two sentinels of the record.
UNKNOWN = "unknown"
ABSENT = "absent"

#: The node types of the elements that have a zone.
ZONED: tuple[ElementPrefix, ...] = ("entity", "process", "store")

#: The control attributes, which hold a control and not text.
CONTROLS = frozenset({"authentication", "encryption_in_transit", "encryption_at_rest"})

#: The attributes whose qualified ``unknown`` is the bare sentinel.
BARE = frozenset({"exposure", "trust_zone"})

#: The effect of each reason of a projection.
EFFECT: Mapping[ProjectionReason, Literal["write", "qualify", "leave"]] = {
    "stated": "write",
    "absent": "write",
    "unknown": "leave",
    "hedged": "qualify",
    "scoped": "qualify",
    "several-values": "qualify",
    "several-predicates": "qualify",
    "cross-conflict": "qualify",
    "compatible": "leave",
    "unsupported": "qualify",
}

#: What a qualified ``unknown`` says for each reason that qualifies.
BECAUSE: Mapping[str, str] = {
    "hedged": "the sources voice uncertainty about this",
    "scoped": "stated only for part of what this carries",
    "several-values": "the sources state values that cannot all hold",
    "several-predicates": "the sources state facts that cannot all hold",
    "cross-conflict": "the sources state facts that cannot all hold",
    "unsupported": "a reviewer set the stated value aside",
}
UNCHECKED = "the sources state this and no reviewer has checked it"
BASIS_ORDER = ("stated", "derived", "inferred")
CUT = 200
ASSUMPTION_CUT = 1000


def _qualifiers(scope: FactScope) -> list[tuple[str, str]]:
    """The qualifiers of a scope, for a comparison of two scopes."""
    return sorted({(kind, normalize(value)) for kind, value in scope})


#: The validity gate over the model with the given attributes written, and with
#: an Assumption on each attribute of the second mapping: the sorted codes of
#: its issues.
Gate = Callable[
    [Mapping[tuple[str, str], str], Mapping[tuple[str, str], str]], tuple[str, ...]
]

#: One capability statement: its capability, its state and its quote.
Statement = tuple[str, Presence, str]

#: The capability statements of the model with the given attributes written
#: and the given Assumptions added, after the field capabilities are written
#: again (the reader of the field rules).
FieldStatements = Callable[
    [Mapping[tuple[str, str], str], Mapping[tuple[str, str], str]],
    tuple[Statement, ...],
]


@dataclass(frozen=True)
class MemoryPredicate:
    """What the logic reads of one predicate."""

    one: bool
    reference: bool
    projects_into: ProjectedField | Literal[""]
    missing: str
    present: str | None


@dataclass(frozen=True)
class MemoryRow:
    """One row as plain data. ``form`` is the JSON form of the row, which only
    orders the values of a qualified ``unknown``."""

    id: str
    place: str
    subject: str
    predicate: str
    scope: tuple[tuple[QualifierKind, str], ...]
    scope_key: str
    value: str
    basis: Basis
    origin: Origin
    assessment: Assessment
    assessor: str
    reason: UnknownReason | None
    support: tuple[tuple[str, str], ...]
    form: str


@dataclass(frozen=True)
class MemoryElement:
    """One element: its text and control attributes as one line each, and its
    asset tags as the model holds them."""

    id: str
    type: ElementPrefix
    label: str
    fields: Mapping[str, str]
    source: str = ""
    destination: str = ""
    assets: tuple[str, ...] = ()
    #: The attributes of the element type, in the order of the schema.
    attribute_names: tuple[str, ...] = ()
    #: Each citation as the label of its Source and its excerpt.
    citations: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class MemoryRecord:
    """The plain data of one job."""

    elements: tuple[MemoryElement, ...]
    subjects: tuple[tuple[str, SubjectType, str], ...]
    rows: tuple[MemoryRow, ...]
    predicates: Mapping[str, MemoryPredicate]
    cross_pairs: tuple[tuple[str, str], ...]
    assumptions: frozenset[tuple[str, str]]
    #: Each element and attribute that a submitter's answer settled.
    answered: frozenset[tuple[str, str]]
    #: The value that extraction wrote on each element and attribute that code
    #: writes.
    kept: Mapping[tuple[str, str], str]
    #: Each Assumption as its element, its attribute and its basis, in model
    #: order.
    assumption_rows: tuple[tuple[str, str, str], ...]
    #: The attributes of each element type, by the prefix of an Element ID.
    attributes: Mapping[str, frozenset[str]]
    #: Each capability statement as its capability, its state and its quote,
    #: in model order.
    capabilities: tuple[Statement, ...]
    gate: Gate = field(compare=False)
    #: The capability statements once a projection applies.
    field_statements: FieldStatements = field(compare=False)


def _reading(text: str) -> Literal["stated", "absent", "unverified"]:
    match = re.match(r"\s*(unknown|none)\b", text, re.IGNORECASE)
    if not text.strip() or (match and match.group(1).lower() == UNKNOWN):
        return "unverified"
    return "absent" if match else "stated"


def _cut(text: str) -> str:
    return text if len(text) <= CUT else text[: CUT - 1] + "…"


@dataclass(frozen=True)
class _Wanted:
    element_id: str
    attribute: ProjectedField
    value: str
    reason: ProjectionReason
    rows: tuple[MemoryRow, ...]


class MemoryGraph:
    """The typed graph of a :class:`MemoryRecord`."""

    def __init__(self, record: MemoryRecord) -> None:
        self.record = record
        self._elements = {element.id: element for element in record.elements}
        self._labels = {identity: label for identity, _, label in record.subjects}
        self._settle()
        projected = self._project()
        self._fields, self._records, self._added, self._statements = projected
        self._assumptions = record.assumptions | frozenset(
            (element_id, attribute) for element_id, attribute, _ in self._added
        )

    @classmethod
    def of_projected(
        cls,
        model: SystemModel,
        catalog: AssertionCatalog | None,
        outcomes: Sequence[ProjectionOutcome] = (),
    ) -> MemoryGraph:
        """The graph of a model that ``catalog`` is projected into already.

        Each attribute keeps the value of ``model``, and the graph writes no
        projection into it. Each projection takes its status and its gate
        codes from ``outcomes``, or no status.
        """
        graph = cls(memory_record(model, catalog))
        graph._records = tuple(
            next(
                (
                    replace(record, status=held.status, gate_codes=held.gate_codes)
                    for held in outcomes
                    if held.element_id == record.element_id
                    and held.attribute == record.attribute
                ),
                replace(record, status=None, gate_codes=()),
            )
            for record in graph._records
        )
        graph._fields = {
            (element.id, name): text
            for element in graph.record.elements
            for name, text in element.fields.items()
        }
        graph._assumptions = graph.record.assumptions
        graph._added = ()
        graph._statements = graph.record.capabilities
        return graph

    # The settle rules.

    def _states(self, row: MemoryRow) -> bool:
        return (
            row.value != UNKNOWN
            and row.predicate in self.record.predicates
            and row.assessment in ("unchecked", "supported")
        )

    def _missing(self, row: MemoryRow) -> bool:
        known = self.record.predicates.get(row.predicate)
        return row.value in (ABSENT, known.missing if known else ABSENT)

    def _attribute(self, row: MemoryRow) -> ProjectedField | None:
        known = self.record.predicates.get(row.predicate)
        held = self.record.attributes.get(row.subject.partition(":")[0], frozenset())
        if known is None or known.projects_into not in held:
            return None
        return known.projects_into or None

    def _present(self, row: MemoryRow) -> bool:
        if row.value == UNKNOWN or self._missing(row):
            return False
        known = self.record.predicates.get(row.predicate)
        return known is None or known.present is None or row.value == known.present

    def _drives(self, row: MemoryRow) -> bool:
        return row.origin == "answer" and self._states(row) and not row.scope

    def _value_rows(self, rows: tuple[MemoryRow, ...]) -> list[MemoryRow]:
        stating = [row for row in rows if self._states(row)]
        return [row for row in stating if self._drives(row)] or stating

    @staticmethod
    def _texts(rows: list[MemoryRow]) -> set[str]:
        """The text of each value of ``rows``: the rows of one assertion ID
        state one value, and the first of them gives its text."""
        texts: dict[str, str] = {}
        for row in rows:
            texts.setdefault(row.id, row.value)
        return set(texts.values())

    def _disagree(self, first: MemoryRow, second: MemoryRow) -> bool:
        if not (self._states(first) and self._states(second)):
            return False
        # The callers give two rows of one place, where one ID is one value.
        if first.id == second.id:
            return False
        one = self.record.predicates[first.predicate].one
        return one or self._missing(first) or self._missing(second)

    @staticmethod
    def _key(row: MemoryRow) -> tuple[str, str, str]:
        return (row.subject, row.predicate, row.scope_key)

    def _settle(self) -> None:
        groups: dict[tuple[str, str, str], list[MemoryRow]] = {}
        for row in self.record.rows:
            if self._states(row):
                groups.setdefault(self._key(row), []).append(row)
        conflicting = {
            key
            for key, rows in groups.items()
            if any(self._disagree(a, b) for a in rows for b in rows)
        }
        # Each conflict record: its kind, subject, predicate, scope key and values.
        self._conflict_values: set[
            tuple[ConflictKind, str, str, str, tuple[str, ...]]
        ] = {
            ("group", *key, tuple(sorted(self._texts(groups[key]))))
            for key in conflicting
        }
        self._crossed: set[tuple[str, str, str]] = set()
        for missing, present in self.record.cross_pairs:
            for (subject, predicate, scope), rows in groups.items():
                if predicate != missing:
                    continue
                absent = self._texts([row for row in rows if self._missing(row)])
                paired = groups.get((subject, present, scope), [])
                there = self._texts([row for row in paired if self._present(row)])
                if absent and there:
                    values = tuple(sorted(absent | there))
                    self._crossed |= {
                        (subject, missing, scope),
                        (subject, present, scope),
                    }
                    self._conflict_values |= {
                        ("cross", subject, missing, scope, values),
                        ("cross", subject, present, scope, values),
                    }
        conflicting |= self._crossed
        adjudicating: dict[tuple[str, str, str], MemoryRow] = {}
        for key, rows in groups.items():
            answers = [row for row in rows if self._drives(row)]
            if answers and not any(self._disagree(answers[0], o) for o in answers):
                adjudicating[key] = answers[0]
        self._settled: set[int] = set()
        self._disputed: set[int] = set()
        for index, row in enumerate(self.record.rows):
            key = self._key(row)
            if not self._states(row):
                continue
            answer = adjudicating.get(key)
            if key not in conflicting or (
                answer is not None and not self._disagree(row, answer)
            ):
                self._settled.add(index)
            elif answer is None:
                self._disputed.add(index)
        self._adjudicated = frozenset(adjudicating)

    # The projection rules.

    def _spelled(self, row: MemoryRow) -> str:
        if self._missing(row):
            return "none"
        if row.value in self._labels and row.value not in self._elements:
            return self._labels[row.value]
        return row.value

    def _reason(self, rows: list[MemoryRow]) -> ProjectionReason:
        valued = [row for row in rows if row.value != UNKNOWN]
        value_rows = self._value_rows(tuple(rows))
        crossed = any(self._key(row) in self._crossed for row in value_rows)
        if not valued:
            hedged = any(row.reason == "hedged" for row in rows)
            return "hedged" if hedged else "unknown"
        if not value_rows:
            return "unsupported"
        if any(row.scope for row in value_rows):
            return "scoped"
        if len({row.id for row in value_rows}) > 1:
            many = all(
                not self.record.predicates[row.predicate].one and not self._missing(row)
                for row in value_rows
            )
            if many:
                return "compatible"
            if len({row.predicate for row in value_rows}) > 1:
                return "cross-conflict" if crossed else "several-predicates"
            return "several-values"
        if crossed:
            return "cross-conflict"
        return "absent" if self._missing(value_rows[0]) else "stated"

    def _wanted(self) -> list[_Wanted]:
        subjects = {identity for identity, _, _ in self.record.subjects}
        grouped: dict[tuple[str, ProjectedField], list[MemoryRow]] = {}
        for row in self.record.rows:
            known = self.record.predicates.get(row.predicate)
            element = self._elements.get(row.subject)
            if known is None or element is None or row.subject not in subjects:
                continue
            if known.projects_into and known.projects_into in element.fields:
                grouped.setdefault((row.subject, known.projects_into), []).append(row)
        found = []
        for (element_id, attribute), rows in sorted(grouped.items()):
            reason = self._reason(rows)
            value_rows = self._value_rows(tuple(rows))
            value = (
                self._spelled(value_rows[0]) if EFFECT[reason] == "write" else UNKNOWN
            )
            found.append(_Wanted(element_id, attribute, value, reason, tuple(rows)))
        return found

    def _qualified(self, want: _Wanted, because: str = "") -> str:
        if want.attribute in BARE:
            return UNKNOWN
        stated: list[str] = []
        admitted = [
            row
            for row in want.rows
            if row.predicate in self.record.predicates
            and row.assessment in ("unchecked", "supported")
        ]
        admitted.sort(key=lambda row: (BASIS_ORDER.index(row.basis), row.form))
        for row in admitted:
            if row.value == UNKNOWN:
                if row.reason == "hedged":
                    stated.extend(f'"{quote}"' for _, quote in row.support)
                continue
            scope = ", ".join(f"{kind} {value}" for kind, value in row.scope)
            spelled = self._spelled(row)
            stated.append(f"{spelled} ({scope})" if scope else spelled)
        said = "; ".join(dict.fromkeys(stated))
        reason = (because or BECAUSE[want.reason]) + (f": {said}" if said else "")
        if want.attribute in CONTROLS:
            return f"{UNKNOWN}; {_cut(reason)}"
        return _cut(f"{UNKNOWN}; {reason}")

    def _project(
        self,
    ) -> tuple[
        dict[tuple[str, str], str],
        tuple[ProjectionRecord, ...],
        tuple[tuple[str, str, str], ...],
        tuple[Statement, ...],
    ]:
        extracted = {
            (element.id, name): text
            for element in self.record.elements
            for name, text in element.fields.items()
        }
        wanted = self._wanted()
        active = [
            want
            for want in wanted
            if EFFECT[want.reason] != "leave"
            and (want.element_id, want.attribute) not in self.record.answered
        ]
        writes: dict[tuple[str, str], str] = {}
        assumes: dict[tuple[str, str], str] = {}
        bases: dict[tuple[str, str], str] = {}
        stopped: set[tuple[str, str]] = set()
        for want in active:
            key = (want.element_id, want.attribute)
            if EFFECT[want.reason] == "qualify":
                writes[key] = self._qualified(want)
                continue
            before = _reading(extracted[key])
            guarded = (
                _reading(want.value) == "stated"
                and not any(map(self._drives, want.rows))
                and before != "stated"
                and "supported"
                not in {row.assessment for row in self._value_rows(want.rows)}
            )
            if guarded:
                stopped.add(key)
                if before != "absent":
                    writes[key] = self._qualified(want, UNCHECKED)
                continue
            writes[key] = want.value
            inferred = any(row.basis == "inferred" for row in want.rows)
            if inferred and key not in self.record.assumptions:
                assumes[key] = want.value
                named = ", ".join(sorted({row.id for row in want.rows}))
                bases[key] = (
                    f"inferred by the assertion pass from the sources ({named})"
                )[:ASSUMPTION_CUT]

        def gate(keys: list[tuple[str, str]]) -> tuple[str, ...]:
            return self.record.gate(
                {
                    key: writes[key]
                    for key in keys
                    if key in writes and writes[key] != extracted[key]
                },
                {key: assumes[key] for key in keys if key in assumes},
            )

        keys: list[tuple[str, str]] = [
            (want.element_id, want.attribute) for want in active
        ]
        held = gate([]) if keys else ()
        codes = (
            dict.fromkeys(keys, held)
            if held
            else {key: found for key in keys if (found := gate([key]))}
        )
        kept = [key for key in keys if key not in codes]
        together = gate(kept) if kept else ()
        if together:
            codes = {key: codes.get(key, together) for key in keys}
        applied = [key for key in keys if key not in codes]
        fields = extracted | {key: writes[key] for key in applied if key in writes}
        added = tuple((*key, bases[key]) for key in applied if key in assumes)
        records = []
        for want in wanted:
            key = (want.element_id, want.attribute)
            status: ProjectionStatus = (
                "answered"
                if key in self.record.answered
                else "held-back"
                if EFFECT[want.reason] == "leave"
                else "rejected"
                if key in codes
                else "qualified"
                if EFFECT[want.reason] == "qualify"
                else "guarded"
                if key in stopped
                else "applied"
            )
            records.append(
                ProjectionRecord(
                    element_id=want.element_id,
                    attribute=want.attribute,
                    value=want.value,
                    reason=want.reason,
                    status=status,
                    observations=tuple(sorted(row.id for row in want.rows)),
                    gate_codes=codes.get(key, ()),
                )
            )
        statements = (
            self.record.field_statements(
                {key: writes[key] for key in applied if key in writes},
                {key: assumes[key] for key in applied if key in assumes},
            )
            if applied
            else self.record.capabilities
        )
        return fields, tuple(records), added, statements

    # The model against the rows.

    def _written(self, attribute: str, value: str) -> str:
        """``value`` as the attribute holds it, as one line."""
        if attribute in CONTROLS:
            return control_text(control_from_text(value))
        return value

    def _contradictions(self) -> list[tuple[_Wanted, list[MemoryRow]]]:
        found = []
        for want in self._wanted():
            stating = [row for row in self._value_rows(want.rows) if not row.scope]
            states = {
                _reading(self._written(want.attribute, self._spelled(row)))
                for row in stating
            }
            held = _reading(self._fields[(want.element_id, want.attribute)])
            if len(states) == 1 and states | {held} == {"stated", "absent"}:
                found.append((want, stating))
        return found

    def _contradicted_ids(self) -> frozenset[str]:
        return frozenset(
            row.id
            for _, stating in self._contradictions()
            if not any(map(self._drives, stating))
            for row in stating
        )

    def _hiding(self) -> list[_Wanted]:
        return [
            want
            for want in self._wanted()
            if EFFECT[want.reason] == "qualify"
            and (want.element_id, want.attribute) not in self.record.answered
            and _reading(self._fields[(want.element_id, want.attribute)])
            != "unverified"
        ]

    # The members.

    def subject_nodes(self) -> tuple[Node, ...]:
        return tuple(
            Node(identity, kind, label)
            for identity, kind, label in self.record.subjects
        )

    def attribute_names(self, element_id: str) -> tuple[str, ...]:
        return self._elements[element_id].attribute_names

    def assumed_zones(self) -> frozenset[str]:
        return frozenset(
            element_id
            for element_id, attribute in self._assumptions
            if attribute == "trust_zone"
        )

    def assumed_values(self) -> tuple[graph_api.AssumedValue, ...]:
        return tuple(
            graph_api.AssumedValue(*row)
            for row in (*self.record.assumption_rows, *self._added)
        )

    def citations(self, element_id: str) -> tuple[tuple[str, str], ...]:
        return self._elements[element_id].citations

    def quoted_citations(self, element_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            (label, excerpt)
            for label, excerpt in self._elements[element_id].citations
            if label and excerpt
        )

    def held_assets(self, element_id: str) -> tuple[str, ...]:
        return self._elements[element_id].assets

    def capability_states(self) -> Mapping[str, Presence]:
        states: dict[str, set[Presence]] = {}
        for capability, state, _ in self._statements:
            states.setdefault(capability, set()).add(state)
        return {
            capability: next(iter(held)) if len(held) == 1 else "unknown"
            for capability, held in states.items()
        }

    def capability_facts(self) -> Mapping[str, CapabilityFact]:
        stated: dict[str, dict[Presence, list[str]]] = {}
        for capability, state, quote in self._statements:
            stated.setdefault(capability, {}).setdefault(state, []).append(quote)
        facts = {}
        for capability, states in stated.items():
            if len(states) == 1:
                ((state, quotes),) = states.items()
                facts[capability] = CapabilityFact(capability, state, tuple(quotes))
            else:
                facts[capability] = CapabilityFact(capability, "unknown")
        return facts

    def supposed(self, answer: FactAnswer) -> MemoryGraph:
        supposed = copy(self)
        if answer.kind == "capability" and answer.known:
            capability = key_ref(answer.key).capability
            state: Presence = "present" if answer.value == "yes" else "absent"
            supposed._statements = tuple(
                statement
                for statement in self._statements
                if statement[0] != capability
            ) + ((capability, state, f"{ANSWERS_LABEL}: {fact_line(answer)}"),)
        return supposed

    def contradicted(self) -> frozenset[str]:
        ids = self._contradicted_ids()
        return frozenset(
            row.id
            for index, row in enumerate(self.record.rows)
            if index in self._settled and row.id in ids
        )

    def held_open_attributes(self) -> frozenset[tuple[str, str]]:
        return frozenset(
            (want.element_id, want.attribute)
            for want in (*(want for want, _ in self._contradictions()), *self._hiding())
        )

    def evidence(self) -> Mapping[str, Ground]:
        hidden = {(want.element_id, want.attribute) for want in self._hiding()}
        held_open = self.held_open_attributes()
        found: dict[str, Ground] = {}
        for element in self.record.elements:
            for name in element.attribute_names:
                key = (element.id, name)
                reading = _reading(self._fields[key])
                if key in hidden or reading == "unverified":
                    found[f"unknown:{element.id}:{name}"] = Ground(
                        kind="unknown-attribute", element_id=element.id, attribute=name
                    )
                elif (
                    reading == "absent"
                    and name in CONTROL_ATTRIBUTES
                    and key not in held_open
                ):
                    found[f"absent:{element.id}:{name}"] = Ground(
                        kind="absent-attribute", element_id=element.id, attribute=name
                    )
        for crossing in self.crossings():
            if crossing.decided:
                found[f"crossing:{crossing.flow_id}"] = Ground(
                    kind="derived-fact", flow_id=crossing.flow_id
                )
        carried = {
            row.id
            for want in self._wanted()
            if want.reason in ("stated", "absent")
            and self._fields[(want.element_id, want.attribute)]
            == self._written(want.attribute, want.value)
            for row in want.rows
        }
        contradicted = self._contradicted_ids()
        for index, row in enumerate(self.record.rows):
            if index in self._settled and row.id not in contradicted | carried:
                found.setdefault(row.id, Ground(kind="assertion", assertion=row.id))
        hidden_rows = {row.id for want in self._hiding() for row in want.rows}
        disputed = [
            row for index, row in enumerate(self.record.rows) if index in self._disputed
        ]
        open_rows = [
            row
            for row in (
                *(row for row in self.record.rows if row.value == UNKNOWN),
                *disputed,
            )
            if self._attribute(row) is None or row.id in hidden_rows
        ]
        settled_contradicted = [
            row
            for index, row in enumerate(self.record.rows)
            if index in self._settled and row.id in contradicted
        ]
        for row in (*open_rows, *settled_contradicted):
            found.setdefault(row.id, Ground(kind="unknown-assertion", assertion=row.id))
        return found

    def nodes(self) -> tuple[Node, ...]:
        return tuple(
            Node(element.id, element.type, element.label)
            for element in self.record.elements
        ) + tuple(
            Node(identity, kind, label)
            for identity, kind, label in self.record.subjects
            if identity not in self._elements
        )

    def relationships(self) -> tuple[Relationship, ...]:
        flows = tuple(
            Relationship(
                element.id,
                "data-flow",
                (
                    End("source", element.source, None),
                    End("destination", element.destination, None),
                ),
                (),
                (),
                (),
            )
            for element in self.record.elements
            if element.type == "flow"
        )
        held: dict[str, tuple[PredicateName, MemoryRow, list[End], list[int]]] = {}
        for index, row in enumerate(self.record.rows):
            name = member(row.predicate, RELATIONSHIPS)
            if name is None:
                continue
            shape = RELATIONSHIPS[name]
            if shape.end == "resource":
                ends = [
                    End(shape.end_role, None, value)
                    for kind, value in row.scope
                    if kind == "resource"
                ]
            elif row.value in (UNKNOWN, ABSENT):
                ends = []
            elif self.record.predicates[row.predicate].reference:
                ends = [End(shape.end_role, row.value, None)]
            else:
                ends = [End(shape.end_role, None, row.value)]
            if not ends:
                continue
            identity = f"relationship:{row.predicate}~{row.subject}~{row.scope_key}"
            if shape.end_in_id:
                identity += f"~{row.value}"
            _, _, found, ids = held.setdefault(
                identity, (name, row, [End(shape.subject_role, row.subject, None)], [])
            )
            found.extend(end for end in ends if end not in found)
            ids.append(index)
        return flows + tuple(
            Relationship(
                identity,
                name,
                tuple(found),
                first.scope,
                tuple(self.record.rows[index].id for index in ids),
                tuple(
                    (self.record.rows[index].id, self.record.rows[index].origin)
                    for index in ids
                    if index in self._settled
                ),
            )
            for identity, (name, first, found, ids) in held.items()
        )

    def _observation(self, index: int) -> graph_api.Observation:
        row = self.record.rows[index]
        return graph_api.Observation(
            id=row.id,
            place=row.place,
            subject=row.subject,
            predicate=row.predicate,
            scope=row.scope,
            scope_key=row.scope_key,
            support=row.support,
            value=row.value,
            basis=row.basis,
            origin=row.origin,
            assessment=row.assessment,
            assessor=row.assessor,
            reason=row.reason,
            settled=index in self._settled,
            disputed=index in self._disputed,
            attribute=self._attribute(row),
            states_missing=self._missing(row),
        )

    def conflicts(self) -> tuple[graph_api.ConflictRecord, ...]:
        records = []
        for kind, subject, predicate, scope, values in self._conflict_values:
            if (subject, predicate, scope) in self._adjudicated:
                continue
            rows = [
                row
                for index, row in enumerate(self.record.rows)
                if index in self._disputed
                and self._key(row) == (subject, predicate, scope)
            ]
            records.append(
                graph_api.ConflictRecord(
                    kind=kind,
                    subject=subject,
                    predicate=predicate,
                    scope=rows[0].scope,
                    scope_key=scope,
                    values=values,
                    observations=tuple(row.id for row in rows),
                )
            )
        return tuple(
            sorted(
                records,
                key=lambda each: (
                    each.subject,
                    each.predicate,
                    each.scope_key,
                    each.values,
                    each.kind,
                ),
            )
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
        observations = tuple(
            self._observation(index)
            for index, row in enumerate(self.record.rows)
            if (row.subject, row.predicate) == (subject, predicate)
        )
        if scope is ANY_SCOPE:
            return AcrossScopes(observations)
        observations = tuple(
            entry
            for entry in observations
            if _qualifiers(entry.scope) == _qualifiers(scope)
        )
        state: CatalogStatus
        if any(entry.disputed for entry in observations):
            state = "conflicting"
        elif not observations:
            state = "unasked"
        else:
            settled = any(entry.settled for entry in observations)
            state = "answered" if settled else "unknown"
        return FactGroup(subject, predicate, observations, state)

    def observations(
        self, assertion: str | None = None
    ) -> tuple[graph_api.Observation, ...]:
        return tuple(
            self._observation(index)
            for index, row in enumerate(self.record.rows)
            if assertion is None or row.id == assertion
        )

    def attribute(self, element_id: str, attribute: str) -> AttributeValue:
        element = self._elements[element_id]
        if attribute not in element.fields:
            raise TypeError(f"{attribute!r} holds neither text nor a control")
        text = self._fields[(element_id, attribute)]
        return AttributeValue(
            element_id=element_id,
            attribute=attribute,
            value=text,
            reading=_reading(text),
            extracted=self._extracted(element, attribute),
            find_projection=lambda: next(
                (
                    record
                    for record in self._records
                    if (record.element_id, record.attribute) == (element_id, attribute)
                ),
                None,
            ),
        )

    def _extracted(self, element: MemoryElement, attribute: str) -> str | None:
        key = (element.id, attribute)
        if key not in self.record.kept and key in self.record.answered:
            return None
        return self.record.kept.get(key, element.fields[attribute])

    def assets(self, element_id: str) -> tuple[str, ...]:
        return tuple(sorted(set(self._elements[element_id].assets)))

    def _flows(self) -> list[MemoryElement]:
        return [element for element in self.record.elements if element.type == "flow"]

    def _crossing(self, flow: MemoryElement) -> Crossing | None:
        source = self._fields[(flow.source, "trust_zone")]
        destination = self._fields[(flow.destination, "trust_zone")]
        decided = UNKNOWN not in (source, destination)
        if decided and source == destination:
            return None
        return Crossing(
            flow_id=flow.id,
            source_zone=source,
            destination_zone=destination,
            decided=decided,
            source_assumed=(flow.source, "trust_zone") in self._assumptions,
            destination_assumed=(flow.destination, "trust_zone") in self._assumptions,
        )

    def crossings(self) -> tuple[Crossing, ...]:
        found = (self._crossing(flow) for flow in self._flows())
        return tuple(crossing for crossing in found if crossing is not None)

    def through_paths(self) -> tuple[ThroughPath, ...]:
        crossings = {crossing.flow_id: crossing for crossing in self.crossings()}
        paths: list[ThroughPath] = []
        for element in self.record.elements:
            if element.type not in ZONED:
                continue
            if self._fields[(element.id, "trust_zone")] != UNKNOWN:
                continue
            first_in: dict[str, Crossing] = {}
            first_out: dict[str, Crossing] = {}
            for flow in self._flows():
                if flow.destination == element.id:
                    into = crossings[flow.id]
                    first_in.setdefault(into.source_zone, into)
                if flow.source == element.id:
                    out = crossings[flow.id]
                    first_out.setdefault(out.destination_zone, out)
            paths.extend(
                ThroughPath(element.id, into, out)
                for zone_in, into in first_in.items()
                for zone_out, out in first_out.items()
                if UNKNOWN not in (zone_in, zone_out) and zone_in != zone_out
            )
        return tuple(paths)

    def flow_ends(self, flow_id: str) -> tuple[str, str] | None:
        for flow in self._flows():
            if flow.id == flow_id:
                return flow.source, flow.destination
        return None

    def flows_at(self, element_id: str) -> tuple[str, ...]:
        return tuple(
            flow.id
            for flow in self._flows()
            if element_id in (flow.source, flow.destination)
        )

    def reachable_from(self, element_id: str) -> tuple[str, ...]:
        reached: list[str] = []
        level = [element_id]
        while level:
            following = []
            for current in level:
                for flow in self._flows():
                    if flow.source != current or flow.destination == element_id:
                        continue
                    if flow.destination not in reached:
                        reached.append(flow.destination)
                        following.append(flow.destination)
            level = following
        return tuple(reached)


# The copy of the stored records. It reads the records and decides nothing.


def _text(value: object) -> str | None:
    if isinstance(value, ElementControl):
        return control_text(value)
    return value if isinstance(value, str) else None


def _predicates() -> dict[str, MemoryPredicate]:
    found: dict[str, MemoryPredicate] = {}
    for name, predicate in REGISTRY.items():
        asked = predicate.asked
        found[name] = MemoryPredicate(
            one=predicate.multiplicity == "one",
            reference=predicate.value == "reference",
            projects_into=predicate.projects_into,
            missing=(
                asked.values.get("no", ABSENT)
                if asked is not None and asked.protects == "yes"
                else ABSENT
            ),
            present=(
                asked.values.get("yes")
                if asked is not None and asked.protects == "yes"
                else None
            ),
        )
    return found


def _written_model(
    model: SystemModel,
    written: Mapping[tuple[str, str], str],
    assumed: Mapping[tuple[str, str], str],
) -> SystemModel:
    """``model`` with the given attributes written, and with an Assumption on
    each attribute of ``assumed``."""
    updated = model.model_copy(deep=True)
    elements = {element.id: element for element in updated.elements()}
    for (element_id, attribute), text in written.items():
        value = control_from_text(text) if attribute in CONTROLS else text
        setattr(elements[element_id], attribute, value)
    updated.assumptions.extend(
        Assumption(
            assumption=f"{attribute} is {value}",
            element_id=element_id,
            attribute=attribute,
            basis="inferred by the assertion pass from the sources",
        )
        for (element_id, attribute), value in sorted(assumed.items())
    )
    return updated


def _gate(model: SystemModel) -> Gate:
    """The validity gate over ``model`` with the given attributes written."""

    def gate(
        written: Mapping[tuple[str, str], str], assumed: Mapping[tuple[str, str], str]
    ) -> tuple[str, ...]:
        updated = _written_model(model, written, assumed)
        return tuple(sorted({issue.code for issue in validate(updated)}))

    return gate


def _field_statements(model: SystemModel) -> FieldStatements:
    """The capability statements of ``model`` with the given attributes
    written, after the field capabilities are written again."""

    def statements(
        written: Mapping[tuple[str, str], str], assumed: Mapping[tuple[str, str], str]
    ) -> tuple[Statement, ...]:
        updated = with_field_capabilities(_written_model(model, written, assumed))
        return _statements(updated)

    return statements


def _statements(model: SystemModel) -> tuple[Statement, ...]:
    found = []
    for statement in model.capabilities:
        quote = f"{statement.source_label}: {statement.source_excerpt}"
        if statement.origin == "field":
            quote = f"{quote} ({statement.basis})"
        found.append((statement.capability, statement.state, quote))
    return tuple(found)


def memory_record(model: SystemModel, catalog: AssertionCatalog | None) -> MemoryRecord:
    """The plain data of ``model`` and ``catalog``."""
    held = AssertionCatalog() if catalog is None else catalog
    elements = []
    for element in model.elements():
        fields = {
            name: text
            for name in type(element).model_fields
            if (text := _text(getattr(element, name))) is not None
        }
        ends = (
            (element.source, element.destination)
            if isinstance(element, DataFlow)
            else ("", "")
        )
        elements.append(
            MemoryElement(
                element.id,
                element.id_prefix,
                element.name,
                fields,
                *ends,
                assets=tuple(element.assets),
                attribute_names=attribute_names(element),
                citations=tuple(
                    (citation.label, citation.excerpt) for citation in element.citations
                ),
            )
        )
    rows = tuple(
        MemoryRow(
            id=assertion_id(entry),
            place=place_identity(entry),
            subject=entry.subject,
            predicate=entry.predicate,
            scope=tuple((qualifier.kind, qualifier.value) for qualifier in entry.scope),
            scope_key=identity_parts(entry).scope,
            value=entry.value,
            basis=entry.basis,
            origin=entry.origin,
            assessment=entry.assessment,
            assessor=entry.assessor,
            reason=entry.reason,
            support=tuple((span.source_label, span.quote) for span in entry.support),
            form=entry.model_dump_json(),
        )
        for entry in held.entries
    )
    return MemoryRecord(
        elements=tuple(elements),
        subjects=tuple(
            (subject.id, subject.type, subject.label) for subject in held.subjects
        ),
        rows=rows,
        predicates=_predicates(),
        cross_pairs=CROSS_CONFLICTS,
        assumptions=frozenset(
            (assumption.element_id, assumption.attribute)
            for assumption in model.assumptions
        ),
        assumption_rows=tuple(
            (assumption.element_id, assumption.attribute, assumption.basis)
            for assumption in model.assumptions
        ),
        answered=frozenset(
            (entry.element_id, entry.attribute) for entry in model.answered
        ),
        kept={
            (entry.element_id, entry.attribute): entry.value
            for entry in model.extracted_values
        },
        attributes={
            prefix: frozenset(element_class.model_fields)
            for prefix, element_class in ELEMENT_CLASSES.items()
        },
        capabilities=_statements(model),
        field_statements=_field_statements(model),
        gate=_gate(model),
    )
