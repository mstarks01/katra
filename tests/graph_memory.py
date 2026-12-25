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
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from katra import graph_api
from katra.assertions import (
    CROSS_CONFLICTS,
    REGISTRY,
    AssertionCatalog,
    Assessment,
    Basis,
    CatalogStatus,
    Origin,
    PredicateName,
    ProjectedField,
    ProjectionReason,
    QualifierKind,
    UnknownReason,
    assertion_id,
    identity_parts,
)
from katra.graph_api import (
    RELATIONSHIPS,
    AttributeValue,
    Crossing,
    End,
    FactGroup,
    Node,
    ProjectionRecord,
    ProjectionStatus,
    Relationship,
    ThroughPath,
)
from katra.parsing import member
from katra.system_model import (
    ELEMENT_CLASSES,
    Assumption,
    DataFlow,
    ElementControl,
    ElementPrefix,
    SystemModel,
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

#: The validity gate over the model with the given attributes written, and with
#: an Assumption on each attribute of the second mapping: the sorted codes of
#: its issues.
Gate = Callable[
    [Mapping[tuple[str, str], str], Mapping[tuple[str, str], str]], tuple[str, ...]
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
    subject: str
    predicate: str
    scope: tuple[tuple[QualifierKind, str], ...]
    scope_key: str
    value: str
    basis: Basis
    origin: Origin
    assessment: Assessment
    reason: UnknownReason | None
    quotes: tuple[str, ...]
    form: str
    superseded: bool


@dataclass(frozen=True)
class MemoryElement:
    """One element: its text and control attributes as one line each, and its
    asset tags as the model holds them."""

    id: str
    type: str
    label: str
    fields: Mapping[str, str]
    source: str = ""
    destination: str = ""
    assets: tuple[str, ...] = ()


@dataclass(frozen=True)
class MemoryRecord:
    """The plain data of one job."""

    elements: tuple[MemoryElement, ...]
    subjects: tuple[tuple[str, str, str], ...]
    rows: tuple[MemoryRow, ...]
    predicates: Mapping[str, MemoryPredicate]
    cross_pairs: tuple[tuple[str, str], ...]
    assumptions: frozenset[tuple[str, str]]
    #: The attributes of each element type, by the prefix of an Element ID.
    attributes: Mapping[str, frozenset[str]]
    gate: Gate = field(compare=False)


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
        self._rows = tuple(row for row in record.rows if not row.superseded)
        self._settle()
        self._fields, self._records, self._assumptions = self._project()

    @classmethod
    def of_projected(
        cls, model: SystemModel, catalog: AssertionCatalog | None
    ) -> MemoryGraph:
        """The graph of a model that ``catalog`` is projected into already.

        Each attribute keeps the value of ``model``, and the graph writes no
        projection into it. The projections keep the status that the gate
        gives over ``model``.
        """
        graph = cls(memory_record(model, catalog))
        graph._fields = {
            (element.id, name): text
            for element in graph.record.elements
            for name, text in element.fields.items()
        }
        graph._assumptions = graph.record.assumptions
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

    def _disagree(self, first: MemoryRow, second: MemoryRow) -> bool:
        if not (self._states(first) and self._states(second)):
            return False
        if first.value == second.value:
            return False
        one = self.record.predicates[first.predicate].one
        return one or self._missing(first) or self._missing(second)

    @staticmethod
    def _key(row: MemoryRow) -> tuple[str, str, str]:
        return (row.subject, row.predicate, row.scope_key)

    def _settle(self) -> None:
        groups: dict[tuple[str, str, str], list[MemoryRow]] = {}
        for row in self._rows:
            if self._states(row):
                groups.setdefault(self._key(row), []).append(row)
        conflicting = {
            key
            for key, rows in groups.items()
            if any(self._disagree(a, b) for a in rows for b in rows)
        }
        self._crossed: set[tuple[str, str, str]] = set()
        for missing, present in self.record.cross_pairs:
            for (subject, predicate, scope), rows in groups.items():
                partner = groups.get((subject, present, scope), [])
                if (
                    predicate == missing
                    and any(map(self._missing, rows))
                    and any(map(self._present, partner))
                ):
                    self._crossed |= {
                        (subject, missing, scope),
                        (subject, present, scope),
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
            if row.superseded or not self._states(row):
                continue
            answer = adjudicating.get(key)
            if key not in conflicting or (
                answer is not None and not self._disagree(row, answer)
            ):
                self._settled.add(index)
            elif answer is None:
                self._disputed.add(index)

    # The projection rules.

    def _spelled(self, row: MemoryRow) -> str:
        if self._missing(row):
            return "none"
        if row.value in self._labels and row.value not in self._elements:
            return self._labels[row.value]
        return row.value

    def _reason(self, rows: list[MemoryRow]) -> ProjectionReason:
        valued = [row for row in rows if row.value != UNKNOWN]
        stating = [row for row in rows if self._states(row)]
        value_rows = [row for row in stating if self._drives(row)] or stating
        crossed = any(self._key(row) in self._crossed for row in value_rows)
        if not valued:
            hedged = any(row.reason == "hedged" for row in rows)
            return "hedged" if hedged else "unknown"
        if not value_rows:
            return "unsupported"
        if any(row.scope for row in value_rows):
            return "scoped"
        pairs = {(row.predicate, row.value) for row in value_rows}
        if len(pairs) > 1:
            many = all(
                not self.record.predicates[row.predicate].one and not self._missing(row)
                for row in value_rows
            )
            if many:
                return "compatible"
            if len({predicate for predicate, _ in pairs}) > 1:
                return "cross-conflict" if crossed else "several-predicates"
            return "several-values"
        if crossed:
            return "cross-conflict"
        return "absent" if self._missing(value_rows[0]) else "stated"

    def _wanted(self) -> list[_Wanted]:
        subjects = {identity for identity, _, _ in self.record.subjects}
        grouped: dict[tuple[str, ProjectedField], list[MemoryRow]] = {}
        for row in self._rows:
            known = self.record.predicates.get(row.predicate)
            element = self._elements.get(row.subject)
            if known is None or element is None or row.subject not in subjects:
                continue
            if known.projects_into and known.projects_into in element.fields:
                grouped.setdefault((row.subject, known.projects_into), []).append(row)
        found = []
        for (element_id, attribute), rows in sorted(grouped.items()):
            reason = self._reason(rows)
            stating = [row for row in rows if self._states(row)]
            value_rows = [row for row in stating if self._drives(row)] or stating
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
                    stated.extend(f'"{quote}"' for quote in row.quotes)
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
        frozenset[tuple[str, str]],
    ]:
        extracted = {
            (element.id, name): text
            for element in self.record.elements
            for name, text in element.fields.items()
        }
        wanted = self._wanted()
        active = [want for want in wanted if EFFECT[want.reason] != "leave"]
        writes: dict[tuple[str, str], str] = {}
        assumes: dict[tuple[str, str], str] = {}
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
                and not any(row.assessment == "supported" for row in want.rows)
            )
            if guarded:
                if before != "absent":
                    writes[key] = self._qualified(want, UNCHECKED)
                continue
            writes[key] = want.value
            inferred = any(row.basis == "inferred" for row in want.rows)
            if inferred and key not in self.record.assumptions:
                assumes[key] = want.value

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
        assumptions = self.record.assumptions | frozenset(
            key for key in applied if key in assumes
        )
        records = []
        for want in wanted:
            key = (want.element_id, want.attribute)
            status: ProjectionStatus = (
                "held-back"
                if EFFECT[want.reason] == "leave"
                else "rejected"
                if key in codes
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
        return fields, tuple(records), assumptions

    # The members.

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
            )
            for element in self.record.elements
            if element.type == "flow"
        )
        held: dict[str, tuple[PredicateName, MemoryRow, list[End], list[str]]] = {}
        for row in self.record.rows:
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
            ids.append(row.id)
        return flows + tuple(
            Relationship(identity, name, tuple(found), first.scope, tuple(ids))
            for identity, (name, first, found, ids) in held.items()
        )

    def _observation(self, index: int) -> graph_api.Observation:
        row = self.record.rows[index]
        return graph_api.Observation(
            id=row.id,
            subject=row.subject,
            predicate=row.predicate,
            scope=row.scope,
            value=row.value,
            basis=row.basis,
            origin=row.origin,
            assessment=row.assessment,
            reason=row.reason,
            settled=index in self._settled,
            disputed=index in self._disputed,
            superseded=row.superseded,
            attribute=self._attribute(row),
            states_missing=self._missing(row),
        )

    def facts(self, subject: str, predicate: str) -> FactGroup:
        observations = tuple(
            self._observation(index)
            for index, row in enumerate(self.record.rows)
            if (row.subject, row.predicate) == (subject, predicate)
            and not row.superseded
        )
        if any(entry.settled for entry in observations):
            state: CatalogStatus = "answered"
        elif any(entry.disputed for entry in observations):
            state = "conflicting"
        else:
            state = "unknown" if observations else "unasked"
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
            extracted=element.fields[attribute],
            find_projection=lambda: next(
                (
                    record
                    for record in self._records
                    if (record.element_id, record.attribute) == (element_id, attribute)
                ),
                None,
            ),
        )

    def projections(self) -> tuple[ProjectionRecord, ...]:
        return self._records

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


def _gate(model: SystemModel) -> Gate:
    """The validity gate over ``model`` with the given attributes written."""

    def gate(
        written: Mapping[tuple[str, str], str], assumed: Mapping[tuple[str, str], str]
    ) -> tuple[str, ...]:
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
        return tuple(sorted({issue.code for issue in validate(updated)}))

    return gate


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
            )
        )
    rows = tuple(
        MemoryRow(
            id=assertion_id(entry),
            subject=entry.subject,
            predicate=entry.predicate,
            scope=tuple((qualifier.kind, qualifier.value) for qualifier in entry.scope),
            scope_key=identity_parts(entry).scope,
            value=entry.value,
            basis=entry.basis,
            origin=entry.origin,
            assessment=entry.assessment,
            reason=entry.reason,
            quotes=tuple(span.quote for span in entry.support),
            form=entry.model_dump_json(),
            superseded=entry.superseded,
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
        attributes={
            prefix: frozenset(element_class.model_fields)
            for prefix, element_class in ELEMENT_CLASSES.items()
        },
        gate=_gate(model),
    )
