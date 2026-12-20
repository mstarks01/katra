"""The merge of the models that the calls of ``extract`` write for one job
(#2804, ADR 0174).

A job in sections (:mod:`katra.sections`) gives one model for each text call
and one for the diagrams that code models (ADR 0173). Each is a **unit**.
Code merges the units by the slug rule that derives element IDs, attribute by
attribute, and a join call makes only the three decisions that code cannot
make (:class:`Assembly`):

1. **A stub with no match.** A section names an element that another section
   describes as a stub: a name and a type, and no quote. A stub whose ID no
   cited element holds takes the roster element that the join names. Code
   drops a stub that the join matches to no element, and each flow that runs
   to it, with a mark (:class:`~katra.system_model.DroppedStub`). The model
   never holds an uncited element.
2. **One thing, two names.** The join names the roster elements that are one
   thing, and code merges each group.
3. **A conflict on an attribute that cannot hold ``unknown``**: the type of
   an element, or ``kind``. The join chooses one of the values, and code
   writes the Assumption.

**The table of the merge** (:func:`merged_element`), for the members of one
element, in unit order:

* an attribute that can hold ``unknown``: equal values stay, ``unknown``
  takes the other value, and two different values give ``unknown``. Where one
  speaker of one Source states a value and then another, the later value
  stands (rule 3 of "Reading what a source says" in ``prompts/extract.md``).
* a control: its ``state`` by that rule. ``detail`` follows the state, and
  each detail that the state does not keep goes to ``notes`` with its label.
* ``assets``: the union. ``citations``: the union, in unit order.
* ``description`` and ``notes``: each part once, with its label.
* an assumption on an attribute that the merge leaves ``unknown`` goes, as
  an attribute left ``unknown`` takes no entry.

Each unit is equal: no unit's value wins over another's (ADR 0001).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, create_model

from katra.diagrams import DiagramReading, DiagramStructure, node_names
from katra.model_size import MAX_ELEMENTS
from katra.readings import TypedDfd
from katra.sources import render_fenced
from katra.system_model import (
    ELEMENT_TYPE_ATTRIBUTE,
    ELEMENT_TYPE_NOUNS,
    ENDPOINT_PREFIXES,
    UNKNOWN,
    Assumption,
    Citation,
    ControlStateWord,
    DataFlow,
    DataStore,
    DroppedStub,
    Element,
    ElementControl,
    ElementPrefix,
    ExternalEntity,
    Process,
    SystemModel,
    TrustBoundary,
    derive_element_id,
    follow_by_slug,
    quoted_citations,
    slug_or_none,
)

__all__ = [
    "MAX_ROSTER_ROWS",
    "Assembly",
    "JoinAnswerError",
    "JoinRosterLimit",
    "StubError",
    "Unit",
    "assemble",
    "drawn_names",
]

#: The most rows of the roster that one join call reads: twice the most
#: elements of one model, as the most parts of the diagrams of one job are.
#: A merge with more is refused before the join (:class:`JoinRosterLimit`).
MAX_ROSTER_ROWS = 2 * MAX_ELEMENTS

#: The element classes in the roster, by ID prefix: each but a flow.
_ROSTER_CLASSES: dict[ElementPrefix, type[Element]] = {
    "entity": ExternalEntity,
    "process": Process,
    "store": DataStore,
    "boundary": TrustBoundary,
}

#: The classes of a stub: an element a flow can run to.
_STUB_CLASSES = (ExternalEntity, Process, DataStore)

#: The fields that name an element and say where it came from, which the
#: table of the merge reads by their own rules.
OwnRuleField = Literal[
    "id", "name", "description", "notes", "assets", "citations", "source", "destination"
]
_OWN_RULES: frozenset[OwnRuleField] = frozenset(get_args(OwnRuleField))

#: The fields that hold the prose of a model, joined with their labels.
ProseField = Literal["description", "notes"]
_PROSE: tuple[ProseField, ...] = get_args(ProseField)

#: A part of the prose of an element: the label of its Source, or ``""``,
#: and the text.
_Part = tuple[str, str]


#: The letters of the options of one conflict, in order.
OptionLetter = Literal["a", "b", "c", "d"]
_LETTERS: tuple[OptionLetter, ...] = get_args(OptionLetter)


class StubError(ValueError):
    """A section call wrote a stub that holds a value other than its name,
    its type and its ``kind``, so its answer does not give a model."""


class JoinAnswerError(ValueError):
    """The join answered a decision twice, left one out, or grouped elements
    of two types, so its answer does not give a model."""


class JoinRosterLimit(RuntimeError):
    """The units of one job hold more roster rows than one join call reads
    (:data:`MAX_ROSTER_ROWS`).

    It holds no text of a model, so the job stores a typed failure.
    """

    def __init__(self, rows: int) -> None:
        super().__init__(
            f"the sections give {rows} elements, and one join reads at most"
            f" {MAX_ROSTER_ROWS}"
        )
        self.rows = rows


@dataclass(frozen=True)
class Unit:
    """One model that the merge reads, with the ``label`` of the Source of
    its section, or ``None`` for the diagrams and for a call that read
    several Sources."""

    model: SystemModel
    label: str | None = None


@dataclass(frozen=True)
class _Member:
    """One element of one unit: the unit's place in the order, its label,
    and the element."""

    unit: int
    label: str | None
    element: Element

    @property
    def origin_label(self) -> str:
        """The label of the Source of this member: the unit's, else its first
        quote's, else ``""``."""
        if self.label:
            return self.label
        quoted = quoted_citations(self.element)
        return quoted[0].label if quoted else ""

    @property
    def speaker(self) -> str:
        """Who spoke the first quote of this member, or ``""``."""
        quoted = quoted_citations(self.element)
        return quoted[0].speaker if quoted else ""


@dataclass(frozen=True)
class _Conflict:
    """Elements whose members state two values or more of an attribute that
    cannot hold ``unknown``: the type (``element_type``) of one slug, or the
    ``kind`` of one element."""

    attribute: str
    #: The element IDs of the conflict: one for each type of the slug, or the
    #: one element of a ``kind`` conflict.
    element_ids: tuple[str, ...]
    #: The values, in unit order, each with the member that states it first.
    options: tuple[tuple[str, _Member], ...]


@dataclass
class Assembly:
    """The units of one job, merged by ID, with the decisions that the join
    makes (:func:`assemble`).

    :meth:`needs_join` says whether the join has a decision to make, and
    :meth:`join_input` and :meth:`join_schema` are what the join call reads
    and fills. :meth:`model` applies the join's answer and gives the model.
    """

    members: list[_Member]
    assumptions: list[Assumption]
    #: Each stub ID that no cited element holds, with the member stubs.
    stubs: dict[str, list[_Member]]
    conflicts: list[_Conflict]
    #: Each ID that a rule of code rewrites before the join: a stub that a
    #: cited element of its slug holds.
    rewrites: dict[str, str]
    #: The names that a diagram of the job draws, by slug, which the gate
    #: requires an element to hold (:func:`drawn_names`).
    drawn: frozenset[str]
    roster: list[tuple[str, list[_Member]]] = field(default_factory=list)

    def needs_join(self) -> bool:
        """Whether the join has a decision to make: a stub with no match, a
        conflict, or two roster elements of one type from different units."""
        if self.stubs or self.conflicts:
            return True
        units: dict[str, set[frozenset[int]]] = {}
        for element_id, members in self.roster:
            units.setdefault(element_id.split(":", 1)[0], set()).add(
                frozenset(member.unit for member in members)
            )
        return any(
            len({unit for found in sets for unit in found}) > 1
            for sets in units.values()
            if len(sets) > 1
        )

    def refs(self) -> dict[str, str]:
        """The roster ref of each roster element ID: ``r1``, ``r2``, and on."""
        return {element_id: f"r{n}" for n, (element_id, _) in enumerate(self.roster, 1)}

    def join_input(self) -> str:
        """What the join call reads in place of the join placeholder: the
        roster, the stubs and the conflicts, fenced, because names and quotes
        are the caller's words."""
        refs = self.refs()
        roster = [
            {
                "ref": refs[element_id],
                "type": ELEMENT_TYPE_NOUNS[_prefix(element_id)],
                "name": members[0].element.name,
                "description": _first_sentence(members[0].element.description),
                "technology": getattr(members[0].element, "technology", UNKNOWN),
                "sources": sorted({m.origin_label for m in members if m.origin_label}),
            }
            for element_id, members in self.roster
        ]
        stubs = [
            {
                "ref": f"s{n}",
                "type": ELEMENT_TYPE_NOUNS[_prefix(stub_id)],
                "name": members[0].element.name,
                "flows": self._flows_of(stub_id),
            }
            for n, (stub_id, members) in enumerate(self.stubs.items(), 1)
        ]
        conflicts = [
            {
                "ref": f"c{n}",
                "name": conflict.options[0][1].element.name,
                "attribute": conflict.attribute,
                "options": {
                    letter: {
                        "value": value,
                        "source": member.origin_label,
                        "excerpt": _first_excerpt(member.element),
                    }
                    for letter, (value, member) in zip(
                        _LETTERS, conflict.options, strict=False
                    )
                },
            }
            for n, conflict in enumerate(self.conflicts, 1)
        ]
        return render_fenced({"roster": roster, "stubs": stubs, "conflicts": conflicts})

    def join_schema(self) -> type[BaseModel]:
        """The schema of the join's answer, with each ref set as an enum: a
        model writes a ref of a closed set."""
        refs = tuple(self.refs().values())
        stub_refs = tuple(f"s{n}" for n in range(1, len(self.stubs) + 1))
        conflict_refs = tuple(f"c{n}" for n in range(1, len(self.conflicts) + 1))
        fields: dict[str, Any] = {}
        if stub_refs:
            match = create_model(
                "StubMatch",
                __config__=ConfigDict(extra="forbid"),
                stub=(_enum(stub_refs), ...),
                element=(_enum((*refs, "none")), ...),
            )
            fields["stubs"] = (_list_of(match), Field(default_factory=list))
        if len(refs) > 1:
            same = create_model(
                "SameThing",
                __config__=ConfigDict(extra="forbid"),
                elements=(_list_of(_enum(refs)), Field(min_length=2)),
            )
            fields["same"] = (_list_of(same), Field(default_factory=list))
        if conflict_refs:
            choice = create_model(
                "ConflictChoice",
                __config__=ConfigDict(extra="forbid"),
                conflict=(_enum(conflict_refs), ...),
                value=(OptionLetter, ...),
            )
            fields["conflicts"] = (_list_of(choice), Field(default_factory=list))
        return create_model(
            "JoinDecisions", __config__=ConfigDict(extra="forbid"), **fields
        )

    def model(self, answer: Mapping[str, Any] | None) -> SystemModel:
        """The merged model, with the join's ``answer`` applied, or with no
        decision where the merge needs no join.

        Raises :class:`JoinAnswerError` for an answer that answers a stub or
        a conflict twice or not at all, or that groups elements of two types.
        """
        answer = answer or {}
        rewrites = dict(self.rewrites)
        notes: dict[str, list[str]] = {}
        dropped = self._matched_stubs(answer.get("stubs", []), rewrites)
        names = self._grouped(answer.get("same", []), rewrites, notes)
        types, kinds, assumptions = self._chosen(answer.get("conflicts", []), rewrites)
        return _built(
            self.members,
            [*self.assumptions, *assumptions],
            rewrites,
            names,
            types,
            kinds,
            notes,
            dropped,
            self.stubs,
        )

    def _flows_of(self, element_id: str) -> list[dict[str, str]]:
        """Each flow that runs to ``element_id``: its name, the name of its
        other end, and its first quote."""
        names = {m.element.id: m.element.name for m in self.members}
        for stub_id, stubs in self.stubs.items():
            names.setdefault(stub_id, stubs[0].element.name)
        flows = []
        for member in self.members:
            flow = member.element
            if not isinstance(flow, DataFlow):
                continue
            if element_id not in (flow.source, flow.destination):
                continue
            other = flow.destination if flow.source == element_id else flow.source
            flows.append(
                {
                    "name": flow.name,
                    "other_end": names.get(other, other),
                    "excerpt": _first_excerpt(flow),
                }
            )
        return flows

    def _matched_stubs(
        self, matches: Sequence[Mapping[str, str]], rewrites: dict[str, str]
    ) -> set[str]:
        """Rewrite each matched stub to its element, and give the IDs of the
        stubs that the join matched to no element."""
        refs = {ref: element_id for element_id, ref in self.refs().items()}
        stub_ids = {f"s{n}": stub_id for n, stub_id in enumerate(self.stubs, 1)}
        answered = [match["stub"] for match in matches]
        if sorted(answered) != sorted(stub_ids):
            raise JoinAnswerError(
                f"the join answered the stubs {sorted(answered)}, and it answers"
                f" each of {sorted(stub_ids)} once"
            )
        dropped = set()
        for match in matches:
            stub_id = stub_ids[match["stub"]]
            if match["element"] == "none":
                dropped.add(stub_id)
            else:
                rewrites[stub_id] = refs[match["element"]]
        return dropped

    def _grouped(
        self,
        groups: Sequence[Mapping[str, Sequence[str]]],
        rewrites: dict[str, str],
        notes: dict[str, list[str]],
    ) -> dict[str, str]:
        """Rewrite each member of each group that the join names to the
        element that keeps its name, and give the name of each kept element.

        A ref in two groups joins them. The kept name is one that a diagram
        of the job draws, where a member holds one, because the gate requires
        an element of that name; else the name of the member with the most
        quotes, the first in unit order on a tie. Each other name goes to the
        kept element's notes.
        """
        refs = {ref: element_id for element_id, ref in self.refs().items()}
        members = dict(self.roster)
        parent: dict[str, str] = {}

        def root(ref: str) -> str:
            while parent.setdefault(ref, ref) != ref:
                ref = parent[ref]
            return ref

        for group in groups:
            first, *rest = group["elements"]
            for ref in rest:
                parent[root(ref)] = root(first)
        joined: dict[str, list[str]] = {}
        for ref in parent:
            joined.setdefault(root(ref), []).append(refs[ref])
        names: dict[str, str] = {}
        for element_ids in joined.values():
            if len({element_id.split(":", 1)[0] for element_id in element_ids}) > 1:
                raise JoinAnswerError(
                    f"the join groups {sorted(element_ids)}, which are of two types"
                )
            ordered = sorted(element_ids, key=lambda i: members[i][0].unit)
            kept = max(
                ordered,
                key=lambda i: (
                    slug_or_none(members[i][0].element.name) in self.drawn,
                    sum(len(quoted_citations(m.element)) for m in members[i]),
                ),
            )
            names[kept] = members[kept][0].element.name
            for element_id in ordered:
                if element_id == kept:
                    continue
                rewrites[element_id] = kept
                notes.setdefault(kept, []).append(
                    f"Also named {members[element_id][0].element.name!r} in"
                    f" {members[element_id][0].origin_label or 'a source'}."
                )
        return names

    def _chosen(
        self, choices: Sequence[Mapping[str, str]], rewrites: dict[str, str]
    ) -> tuple[dict[str, type[Element]], dict[str, str], list[Assumption]]:
        """The type and the ``kind`` that the join chose for each conflict,
        by the element ID that holds it, and the Assumption of each choice."""
        answered = [choice["conflict"] for choice in choices]
        expected = [f"c{n}" for n in range(1, len(self.conflicts) + 1)]
        if sorted(answered) != expected:
            raise JoinAnswerError(
                f"the join answered the conflicts {sorted(answered)}, and it"
                f" answers each of {expected} once"
            )
        types: dict[str, type[Element]] = {}
        kinds: dict[str, str] = {}
        assumptions = []
        for choice in choices:
            conflict = self.conflicts[int(choice["conflict"][1:]) - 1]
            letter = choice["value"]
            if _LETTERS.index(letter) >= len(conflict.options):
                raise JoinAnswerError(
                    f"the join chose option {letter!r} of {choice['conflict']!r},"
                    f" which has {len(conflict.options)} options"
                )
            value, member = conflict.options[_LETTERS.index(letter)]
            others = ", ".join(
                f"{m.origin_label or 'a source'} states {v!r}"
                for v, m in conflict.options
            )
            if conflict.attribute == ELEMENT_TYPE_ATTRIBUTE:
                kept = member.element.id
                types[kept] = type(member.element)
                for element_id in conflict.element_ids:
                    if element_id != kept:
                        rewrites[element_id] = kept
                noun = ELEMENT_TYPE_NOUNS[_prefix(kept)]
                inferred = f"{member.element.name} is a {noun}"
            else:
                (kept,) = conflict.element_ids
                kinds[kept] = value
                inferred = (
                    f"the {conflict.attribute} of {member.element.name} is {value}"
                )
            assumptions.append(
                Assumption(
                    assumption=inferred[:1000],
                    element_id=kept,
                    attribute=conflict.attribute,
                    basis=f"The sources disagree: {others}."[:1000],
                )
            )
        return types, kinds, assumptions


def drawn_names(readings: Mapping[str, DiagramReading]) -> frozenset[str]:
    """The slug of each name that a diagram of the job draws and that the gate
    requires an element to hold: each name of a node that Mermaid's parser
    read (:func:`~katra.diagrams.node_names`), and each element of a
    confirmed image reading."""
    names: set[str | None] = set()
    for reading in readings.values():
        if isinstance(reading, DiagramStructure):
            for index, part in enumerate(reading.parts):
                if part.type == "node":
                    names.update(
                        slug_or_none(name) for name in node_names(reading.name(index))
                    )
        elif isinstance(reading, TypedDfd):
            names.update(slug_or_none(element.name) for element in reading.elements)
    return frozenset(name for name in names if name is not None)


def assemble(units: Sequence[Unit], readings: Mapping[str, DiagramReading]) -> Assembly:
    """The units merged by ID, before the join.

    Raises :class:`StubError` for a stub that holds a value, and
    :class:`JoinRosterLimit` for a roster above :data:`MAX_ROSTER_ROWS`.
    """
    members: list[_Member] = []
    stubs: dict[str, list[_Member]] = {}
    assumptions: list[Assumption] = []
    for number, unit in enumerate(units):
        for element in unit.model.elements():
            member = _Member(number, unit.label, element)
            if isinstance(element, _STUB_CLASSES) and not quoted_citations(element):
                _check_stub(element)
                stubs.setdefault(element.id, []).append(member)
            else:
                members.append(member)
        assumptions.extend(unit.model.assumptions)
    cited = {member.element.id for member in members}
    zoned = sorted(
        {
            member.element.id
            for member in members
            if isinstance(member.element, _STUB_CLASSES)
        }
    )
    rewrites: dict[str, str] = {}
    for stub_id in list(stubs):
        followed = follow_by_slug(stub_id, cited, zoned, ENDPOINT_PREFIXES)
        if followed in cited:
            if followed != stub_id:
                rewrites[stub_id] = followed
            del stubs[stub_id]
    roster: dict[str, list[_Member]] = {}
    for member in members:
        if not isinstance(member.element, DataFlow):
            roster.setdefault(member.element.id, []).append(member)
    if len(roster) > MAX_ROSTER_ROWS:
        raise JoinRosterLimit(len(roster))
    return Assembly(
        members=members,
        assumptions=assumptions,
        stubs=stubs,
        conflicts=_conflicts(roster),
        rewrites=rewrites,
        drawn=drawn_names(readings),
        roster=list(roster.items()),
    )


def _check_stub(element: Element) -> None:
    """Raise :class:`StubError` where the stub ``element`` holds a value
    other than its name, its type and its ``kind``."""
    written = [
        name
        for name in type(element).model_fields
        if name not in {"id", "name", "kind", "citations"}
        and getattr(element, name) != _empty(name, getattr(element, name))
    ]
    if written:
        raise StubError(
            f"the stub {element.name!r} holds {', '.join(written)}; a stub holds"
            " its name and its type, and each other attribute is unknown"
        )


def _empty(name: str, value: Any) -> Any:
    """The value that the field ``name`` of a stub holds, of the type of
    ``value``: an empty text or list, an unknown control, or ``unknown``."""
    if isinstance(value, list):
        return []
    if isinstance(value, ElementControl):
        return ElementControl(state="unknown")
    return "" if name in _PROSE else UNKNOWN


def _conflicts(roster: Mapping[str, list[_Member]]) -> list[_Conflict]:
    """Each conflict on an attribute that cannot hold ``unknown``: the types
    of one slug, then the ``kind`` of one element, in roster order."""
    conflicts = []
    by_slug: dict[str, list[str]] = {}
    for element_id in roster:
        prefix, _, slug = element_id.partition(":")
        if prefix in ENDPOINT_PREFIXES:
            by_slug.setdefault(slug, []).append(element_id)
    for element_ids in by_slug.values():
        if len(element_ids) > 1:
            conflicts.append(
                _Conflict(
                    ELEMENT_TYPE_ATTRIBUTE,
                    tuple(element_ids),
                    tuple(
                        (ELEMENT_TYPE_NOUNS[_prefix(i)], roster[i][0])
                        for i in element_ids
                    )[: len(_LETTERS)],
                )
            )
    for element_id, members in roster.items():
        stated: dict[str, _Member] = {}
        for member in members:
            kind = getattr(member.element, "kind", None)
            if kind is not None:
                stated.setdefault(kind, member)
        if len(stated) > 1:
            conflicts.append(
                _Conflict("kind", (element_id,), tuple(stated.items())[: len(_LETTERS)])
            )
    return conflicts


def _built(
    members: Sequence[_Member],
    assumptions: Sequence[Assumption],
    rewrites: Mapping[str, str],
    names: Mapping[str, str],
    types: Mapping[str, type[Element]],
    kinds: Mapping[str, str],
    notes: Mapping[str, list[str]],
    dropped: set[str],
    stubs: Mapping[str, list[_Member]],
) -> SystemModel:
    """The model of the members, with each ID rewritten, each group merged by
    the table, and each dropped stub and its flows gone."""

    def final(element_id: str) -> str:
        seen = set()
        while element_id in rewrites and element_id not in seen:
            seen.add(element_id)
            element_id = rewrites[element_id]
        return element_id

    groups: dict[str, list[_Member]] = {}
    flows: list[_Member] = []
    for member in members:
        if isinstance(member.element, DataFlow):
            flows.append(member)
            continue
        groups.setdefault(final(member.element.id), []).append(member)
    built: dict[str, Element] = {}
    for element_id, group in groups.items():
        cls = types.get(element_id) or _class_of(element_id, group)
        data = merged_element(cls, group, final)
        data["id"] = element_id
        if element_id in names:
            data["name"] = names[element_id]
        if element_id in kinds:
            data["kind"] = kinds[element_id]
        if element_id in notes:
            data["notes"] = _joined(
                [("", data.get("notes", "")), *(("", n) for n in notes[element_id])],
                limit=cls.model_fields["notes"].metadata,
            )
        built[element_id] = cls.model_validate(data)
    dropped_stubs = []
    flow_groups: dict[str, list[_Member]] = {}
    lost: dict[str, list[str]] = {stub_id: [] for stub_id in dropped}
    for member in flows:
        flow = member.element
        assert isinstance(flow, DataFlow)
        ends = (final(flow.source), final(flow.destination))
        gone = [end for end in ends if end in dropped]
        if gone:
            for end in gone:
                lost[end].append(flow.name)
            continue
        moved = flow.model_copy(update={"source": ends[0], "destination": ends[1]})
        try:
            flow_id = derive_element_id(moved)
        except ValueError:
            flow_id = flow.id
        flow_groups.setdefault(flow_id, []).append(
            _Member(member.unit, member.label, moved)
        )
    for stub_id in sorted(dropped):
        stub = stubs[stub_id][0]
        dropped_stubs.append(
            DroppedStub(
                name=stub.element.name,
                element_type=stub.element.id_prefix,
                label=stub.label or "",
                flows=list(dict.fromkeys(lost[stub_id])),
            )
        )
    for flow_id, group in flow_groups.items():
        data = merged_element(DataFlow, group, final)
        data["id"] = flow_id
        built[flow_id] = DataFlow.model_validate(data)
    model = SystemModel(
        external_entities=[e for e in built.values() if isinstance(e, ExternalEntity)],
        processes=[e for e in built.values() if isinstance(e, Process)],
        data_stores=[e for e in built.values() if isinstance(e, DataStore)],
        data_flows=[e for e in built.values() if isinstance(e, DataFlow)],
        trust_boundaries=[e for e in built.values() if isinstance(e, TrustBoundary)],
        dropped_stubs=dropped_stubs,
    )
    model.assumptions = _kept_assumptions(model, assumptions, final)
    return model


def _enum(values: tuple[str, ...]) -> Any:
    """The closed set of ``values``, as a schema states it."""
    return Literal.__getitem__(values)


def _list_of(item: Any) -> Any:
    """A list of ``item``, as a schema states it."""
    return list.__class_getitem__(item)


def _prefix(element_id: str) -> ElementPrefix:
    """The type prefix of ``element_id``."""
    return cast(ElementPrefix, element_id.split(":", 1)[0])


def _class_of(element_id: str, group: Sequence[_Member]) -> type[Element]:
    """The class of the element ``element_id``: the class of its prefix."""
    return _ROSTER_CLASSES.get(_prefix(element_id), type(group[0].element))


def merged_element(
    cls: type[Element], members: Sequence[_Member], final: Any
) -> dict[str, Any]:
    """One element of ``cls`` from ``members``, in unit order, by the table
    of this module. ``final`` rewrites an element ID.

    A member of another class gives only the fields that ``cls`` shares with
    it: a member of the type that a conflict did not choose gives its name,
    its prose, its tags and its quotes.
    """
    first = members[0].element
    data: dict[str, Any] = {"id": first.id, "name": first.name}
    notes = [_labelled(m, m.element.notes) for m in members]
    for name in cls.model_fields:
        stated = [
            (getattr(m.element, name), m)
            for m in members
            if name in type(m.element).model_fields
        ]
        if name in _OWN_RULES or not stated:
            continue
        if name == "trust_zone":
            stated = [(final(value), member) for value, member in stated]
        if isinstance(stated[0][0], ElementControl):
            control, lost = _settled_control(stated)
            data[name] = control
            notes.extend(lost)
        elif _holds_unknown(cls.model_fields[name].annotation):
            data[name] = _settled(stated)
        else:
            data[name] = stated[0][0]
    if issubclass(cls, DataFlow):
        flow = members[0].element
        assert isinstance(flow, DataFlow)
        data["source"], data["destination"] = flow.source, flow.destination
    data["description"] = _joined(
        [_labelled(m, m.element.description) for m in members],
        limit=cls.model_fields["description"].metadata,
    )
    data["notes"] = _joined(notes, limit=cls.model_fields["notes"].metadata)
    data["assets"] = list(
        dict.fromkeys(tag for m in members for tag in m.element.assets)
    )
    quotes = list(
        dict.fromkeys(
            json.dumps(c.model_dump(), sort_keys=True)
            for m in members
            for c in quoted_citations(m.element)
        )
    )
    data["citations"] = [Citation.model_validate_json(q) for q in quotes] or [
        Citation()
    ]
    return data


def _holds_unknown(annotation: Any) -> bool:
    """Whether a field of this annotation can hold ``unknown``: a text, or a
    closed set that holds it."""
    if annotation is str:
        return True
    return UNKNOWN in get_args(annotation)


def _same_voice(before: _Member, after: _Member) -> bool:
    """Whether ``after`` is a later statement of the speaker of ``before`` in
    the same Source: one speaker who corrects their own statement."""
    return (
        after.unit > before.unit
        and bool(before.speaker)
        and before.speaker == after.speaker
        and before.origin_label == after.origin_label
    )


def _settled(stated: Sequence[tuple[Any, _Member]]) -> Any:
    """The value of an attribute that can hold ``unknown``, by the table."""
    value: Any = UNKNOWN
    at: _Member | None = None
    for held, member in stated:
        if _key(held) == _key(UNKNOWN):
            continue
        if at is None or _key(held) == _key(value) or _same_voice(at, member):
            value, at = held, member
        else:
            return UNKNOWN
    return value


def _settled_control(
    stated: Sequence[tuple[ElementControl, _Member]],
) -> tuple[ElementControl, list[_Part]]:
    """The control of the members, by its ``state``, and the notes of each
    ``detail`` that the state does not keep."""
    state: ControlStateWord = _settled(
        [(control.state, member) for control, member in stated]
    )
    kept = next(
        (
            c.detail
            for c, _ in stated
            if c.state == state and c.detail and state != UNKNOWN
        ),
        "",
    )
    lost = [
        _labelled(member, control.detail)
        for control, member in stated
        if control.detail and control.detail != kept
    ]
    if state == "stated" and not kept:
        return ElementControl(state="unknown"), lost
    return ElementControl(state=state, detail=kept), lost


def _key(value: Any) -> Any:
    """A value as the table compares it: a control by its state."""
    return value.state if isinstance(value, ElementControl) else value


def _labelled(member: _Member, text: str) -> _Part:
    """``text`` with the label of the Source of ``member``."""
    return member.origin_label, text


def _joined(parts: Iterable[_Part], limit: Iterable[Any]) -> str:
    """Each text of ``parts`` once, in order, one to a line, each after its
    label, as many as fit the field's ``max_length``. A text that is the
    only one stays without its label."""
    bound = next((m.max_length for m in limit if getattr(m, "max_length", None)), None)
    distinct = list(dict.fromkeys((label, text) for label, text in parts if text))
    texts = {text for _, text in distinct}
    if len(texts) == 1:
        return next(iter(texts))
    joined = ""
    for label, text in distinct:
        part = f"{label}: {text}" if label else text
        candidate = f"{joined}\n{part}" if joined else part
        if bound is not None and len(candidate) > bound:
            break
        joined = candidate
    return joined


def _kept_assumptions(
    model: SystemModel, assumptions: Iterable[Assumption], final: Any
) -> list[Assumption]:
    """Each assumption once, on its rewritten element, less each one on an
    attribute that the merge leaves ``unknown``: an attribute left
    ``unknown`` takes no entry."""
    kept: dict[tuple[str, str], Assumption] = {}
    for assumption in assumptions:
        moved = assumption.model_copy(
            update={"element_id": final(assumption.element_id)}
        )
        value = model.attribute_value(moved.element_id, moved.attribute)
        if _key(value) == UNKNOWN:
            continue
        kept.setdefault((moved.element_id, moved.attribute), moved)
    return list(kept.values())


def _first_sentence(text: str) -> str:
    """The first sentence of ``text``, at most 200 characters."""
    head = text.split(". ", 1)[0]
    return head[:200]


def _first_excerpt(element: Element) -> str:
    """The first quote of ``element``, or ``""``."""
    quoted = quoted_citations(element)
    return quoted[0].excerpt if quoted else ""
