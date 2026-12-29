"""The merge of the models that the calls of ``extract`` write for one job
(#2804, ADR 0174).

A job in sections (:mod:`katra.sections`) gives one model for each text call
and one for the diagrams that code models (ADR 0173). Each is a **unit**.
Code merges the units by the slug rule that derives element IDs, attribute by
attribute, and a join call makes only the three decisions that code cannot
make (:class:`Assembly`):

1. **A stub with no match.** A section names an element that another section
   describes as a stub: a name and a type, and no quote. A stub whose ID or
   slug no cited element holds takes the roster element that the join names.
   Code drops a stub that the join matches to no element, and each flow that
   runs to it, with a mark (:class:`~katra.system_model.DroppedStub`). The
   model never holds an uncited element. A stub that holds other values keeps
   its name and its type, and code removes the values with a mark
   (:class:`~katra.system_model.StrippedStub`).
2. **One thing, two names.** The join names the roster elements that are one
   thing, and code merges each group.
3. **A conflict on an attribute that cannot hold ``unknown``**: the type of
   a slug that the units state two ways, where no unit holds the slug in two
   types, or ``kind``. The join chooses one of the values, and code writes
   the Assumption.

**The table of the merge** (:func:`merged_element`), for the members of one
element, in unit order:

* an attribute that can hold ``unknown``: values that are equal after case
  folding and white space are equal, ``unknown`` takes the other value, and
  two different values give ``unknown``, with each claim in ``notes`` with its
  label (rule 6 of "Reading what a source says" in ``prompts/extract.md``).
  Code does not decide that one value refines another. Where one speaker of
  one Source states a value and then another, the later value stands (rule
  3).
* a control: its ``state`` by that rule. ``detail`` follows the state, and
  each detail that the state does not keep goes to ``notes`` with its label.
* ``assets``: the union. ``citations``: the union, in unit order.
* ``description`` and ``notes``: each part once, with its label. Where the
  parts pass the limit of the field, a part that does not fit goes, and the
  text ends in an ellipsis. In ``notes``, each claim and each note of the join
  takes its room first.
* an assumption on an attribute that the merge leaves ``unknown`` goes, as
  an attribute left ``unknown`` takes no entry.

Each unit is equal: no unit's value wins over another's (ADR 0001). Where
the merged model holds no trust zone, code writes one that covers the
system, as rule 2 of ``prompts/extract.md`` asks.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, NamedTuple, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, create_model

from katra.diagram_model import SYSTEM_ZONE_ID, Roots, node_slugs
from katra.diagrams import DiagramReading, DiagramStructure
from katra.model_size import MAX_ELEMENTS, clipped
from katra.readings import TypedDfd
from katra.sections import SectionVoice
from katra.sources import render_fenced
from katra.system_model import (
    ASSUMPTION_MAX_CHARS,
    DESCRIPTION_MAX_CHARS,
    ELEMENT_CLASSES,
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
    StrippedStub,
    SystemModel,
    TrustBoundary,
    ZonedElement,
    derive_element_id,
    element_prefix,
    follow_by_slug,
    id_slug,
    quoted_citations,
    slug_or_none,
    stub_targets,
)

__all__ = [
    "MAX_FLOW_ROWS",
    "MAX_ROSTER_ROWS",
    "Assembly",
    "JoinAnswerError",
    "JoinFlowLimit",
    "JoinInputLimit",
    "JoinRosterLimit",
    "MergeAnswerFailed",
    "MergeInput",
    "Voice",
    "assemble",
    "drawn_names",
    "same_voice",
]

#: The most rows of the roster that one join call reads: twice the most
#: elements of one model, as the most parts of the diagrams of one job are.
#: A merge with more is refused before the join (:class:`JoinRosterLimit`).
MAX_ROSTER_ROWS = 2 * MAX_ELEMENTS

#: The most flows and stubs of all the units of one job together, checked
#: before any work for each stub (:class:`JoinFlowLimit`).
MAX_FLOW_ROWS = 2 * MAX_ELEMENTS

#: The element classes in the roster, by ID prefix.
# partial: the ID of a flow follows its endpoints, so no roster holds a flow
_ROSTER_CLASSES: Mapping[ElementPrefix, type[Element]] = {
    prefix: cls for prefix, cls in ELEMENT_CLASSES.items() if cls is not DataFlow
}

#: The classes of a stub: an element a flow can run to.
_STUB_CLASSES: tuple[type[ZonedElement], ...] = get_args(ZonedElement)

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


class JoinAnswerError(ValueError):
    """The join answered a decision twice or left one out, so its answer does
    not give a model."""


class JoinRosterLimit(RuntimeError):
    """The units of one job hold more roster rows and stubs than one join
    call reads (:data:`MAX_ROSTER_ROWS`). It holds no text of a model, so the
    job stores a typed failure, as each limit below does."""


class JoinFlowLimit(RuntimeError):
    """The units of one job hold more distinct data flows and stubs than one
    merge reads (:data:`MAX_FLOW_ROWS`)."""


class JoinInputLimit(RuntimeError):
    """The instruction and the input of the join call are above the input
    limit of the model of ``extract``."""


#: Why the answers of the calls of ``extract`` gave no model:
#: ``section_answer_invalid``, the answer of one section, also after its re-ask;
#: ``section_answers_invalid``, more faulty section answers than the job's
#: re-asks, section answers that merge into no model, or a merge that names
#: another count of units than the calls of ``assert``;
#: ``join_answer_invalid``, the answer of the one join call.
MergeFailureKind = Literal[
    "section_answer_invalid", "section_answers_invalid", "join_answer_invalid"
]


class MergeAnswerFailed(RuntimeError):
    """The answers of the calls of ``extract`` gave no model, for the reason
    ``kind`` names. It holds no text of a model, so the job stores a typed
    failure."""

    def __init__(self, message: str, kind: MergeFailureKind) -> None:
        super().__init__(message)
        self.kind: MergeFailureKind = kind


@dataclass(frozen=True)
class MergeInput:
    """One model that the merge reads, with the ``label`` of the Source of
    its section, or ``None`` for the diagrams that code models, and the
    ``voice`` of a section of a transcript, which says who spoke each quote
    (:class:`~katra.sections.SectionVoice`)."""

    model: SystemModel
    label: str | None = None
    voice: SectionVoice | None = None


class Voice(NamedTuple):
    """Who states a value, where: the place of the unit in the order of the
    job's units, the speaker, or ``""``, and the label of the Source."""

    unit: int
    speaker: str
    label: str


def same_voice(before: Voice, after: Voice) -> bool:
    """Whether ``after`` is a later statement of the speaker of ``before`` in
    the same Source: one speaker who corrects their own statement.

    **The one reader of the rule** (rule 3 of "Reading what a source says" in
    ``prompts/extract.md``). The merge reads it for an attribute, and the
    assertion pass of a job in sections for a row
    (:func:`~katra.graph.assert_callback`).
    """
    return (
        after.unit > before.unit
        and bool(before.speaker)
        and before.speaker == after.speaker
        and before.label == after.label
    )


@dataclass(frozen=True)
class _Member:
    """One element of one unit: the unit's place in the order, its label,
    the element, and who spoke its first quote, or ``""``."""

    unit: int
    label: str | None
    element: Element
    speaker: str = ""

    @property
    def origin_label(self) -> str:
        """The label of the Source of this member: the unit's, else its first
        quote's, else ``""``."""
        if self.label:
            return self.label
        quoted = quoted_citations(self.element)
        return quoted[0].label if quoted else ""

    @property
    def voice(self) -> Voice:
        """Who states the values of this member, where."""
        return Voice(self.unit, self.speaker, self.origin_label)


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
    #: Each stub whose values code removed.
    stripped: list[StrippedStub] = field(default_factory=list)
    #: The element IDs that each unit names, its members and its stubs, by
    #: the unit's place in the order, before any rewrite.
    unit_ids: dict[int, set[str]] = field(default_factory=dict)
    #: Each rewrite that :meth:`model` applied, the last time it ran.
    final_rewrites: dict[str, str] = field(default_factory=dict)

    def elements_by_unit(self, model: SystemModel) -> list[list[str]]:
        """The IDs of ``model`` that each unit names, its members and its
        resolved stubs, in unit order: what the assertion pass of that unit
        reads (ruling 1 of step c of #2804). Call it after :meth:`model`."""
        held = {element.id for element in model.elements()}
        count = max(self.unit_ids, default=-1) + 1
        return [
            sorted(
                {_final(self.final_rewrites, i) for i in self.unit_ids.get(unit, ())}
                & held
            )
            for unit in range(count)
        ]

    def needs_join(self) -> bool:
        """Whether the join has a decision to make: a stub with no match, a
        conflict, or two roster elements of one type from different units."""
        if self.stubs or self.conflicts:
            return True
        units: dict[str, set[frozenset[int]]] = {}
        for element_id, members in self.roster:
            units.setdefault(_prefix(element_id), set()).add(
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

    def _stub_refs(self) -> dict[str, str]:
        """The ref of each stub ID: ``s1``, ``s2``, and on."""
        return {stub_id: f"s{n}" for n, stub_id in enumerate(self.stubs, 1)}

    def join_input(self, fits: Callable[[str], bool]) -> str:
        """What the join call reads in place of the join placeholder: the
        roster, the stubs and the conflicts, fenced, because names and quotes
        are the caller's words.

        A roster row shows its whole description. Where that input does not
        pass ``fits``, code halves the length that a description can show,
        until the input fits or a description shows one character.
        """
        room = DESCRIPTION_MAX_CHARS
        while not fits(text := self._join_input(room)) and room > 1:
            room //= 2
        return text

    def _join_input(self, room: int) -> str:
        """The input of the join, with ``room`` characters of each
        description at most."""
        refs = self.refs()
        roster = [
            {
                "ref": refs[element_id],
                "type": ELEMENT_TYPE_NOUNS[_prefix(element_id)],
                "name": members[0].element.name,
                "description": clipped(members[0].element.description, room),
                "technology": getattr(members[0].element, "technology", UNKNOWN),
                "sources": sorted({m.origin_label for m in members if m.origin_label}),
            }
            for element_id, members in self.roster
        ]
        flows = self._flows_by_end()
        stubs = [
            {
                "ref": ref,
                "type": ELEMENT_TYPE_NOUNS[_prefix(stub_id)],
                "name": self.stubs[stub_id][0].element.name,
                "flows": flows.get(stub_id, []),
            }
            for stub_id, ref in self._stub_refs().items()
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
        """The schema of the join's answer, closed in code: one required key
        for each stub, whose enum is the refs of the roster elements that a
        flow can run to and ``none``; for each type with two roster elements
        or more, a list of groups of its refs; and one required key for each
        conflict, whose enum is the letters of its options."""
        refs = self.refs()
        endpoints = tuple(
            ref
            for element_id, ref in refs.items()
            if _prefix(element_id) in ENDPOINT_PREFIXES
        )
        fields: dict[str, Any] = {}
        if self.stubs:
            stubs = {
                ref: (_enum((*endpoints, "none")), ...)
                for ref in self._stub_refs().values()
            }
            fields["stubs"] = (_closed("StubMatches", stubs), ...)
        by_type: dict[str, list[str]] = defaultdict(list)
        for element_id, ref in refs.items():
            by_type[_prefix(element_id)].append(ref)
        same: dict[str, Any] = {
            prefix: (
                _list_of(Annotated[_list_of(_enum(tuple(held))), Field(min_length=2)]),
                Field(default_factory=list),
            )
            for prefix, held in by_type.items()
            if len(held) > 1
        }
        if same:
            fields["same"] = (_closed("SameThings", same), Field(default_factory=dict))
        if self.conflicts:
            choices = {
                f"c{n}": (_enum(_LETTERS[: len(conflict.options)]), ...)
                for n, conflict in enumerate(self.conflicts, 1)
            }
            fields["conflicts"] = (_closed("ConflictChoices", choices), ...)
        return _closed("JoinDecisions", fields)

    def model(self, answer: Mapping[str, Any] | None) -> SystemModel:
        """The merged model, with the join's ``answer`` applied, or with no
        decision where the merge needs no join.

        The groups resolve first, and each conflict's choice applies to the
        final ID of its whole group. Raises :class:`JoinAnswerError` for an
        answer that answers a stub or a conflict twice or not at all.
        """
        answer = answer or {}
        rewrites = dict(self.rewrites)
        self.final_rewrites = rewrites
        notes: dict[str, list[str]] = defaultdict(list)
        dropped = self._matched_stubs(answer.get("stubs") or {}, rewrites)
        names = self._grouped(answer.get("same") or {}, rewrites, notes)
        types, kinds, assumptions = self._chosen(
            answer.get("conflicts") or {}, rewrites
        )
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
            self.stripped,
        )

    def _flows_by_end(self) -> dict[str, list[dict[str, str]]]:
        """Each flow, by each of its ends: its name, the name of its other
        end, and its first quote. One pass over the members."""
        names = {m.element.id: m.element.name for m in self.members}
        for stub_id, stubs in self.stubs.items():
            names.setdefault(stub_id, stubs[0].element.name)
        by_end: dict[str, list[dict[str, str]]] = defaultdict(list)
        for member in self.members:
            flow = member.element
            if not isinstance(flow, DataFlow):
                continue
            for end, other in (
                (flow.source, flow.destination),
                (flow.destination, flow.source),
            ):
                by_end[end].append(
                    {
                        "name": flow.name,
                        "other_end": names.get(other, other),
                        "excerpt": _first_excerpt(flow),
                    }
                )
        return by_end

    def _matched_stubs(
        self, matches: Mapping[str, str], rewrites: dict[str, str]
    ) -> set[str]:
        """Rewrite each matched stub to its element, and give the IDs of the
        stubs that the join matched to no element."""
        refs = {ref: element_id for element_id, ref in self.refs().items()}
        stub_ids = {ref: stub_id for stub_id, ref in self._stub_refs().items()}
        if set(matches) != set(stub_ids):
            raise JoinAnswerError(
                f"the join answered the stubs {sorted(matches)}, and it answers"
                f" each of {sorted(stub_ids)} once"
            )
        dropped = set()
        for ref, element in matches.items():
            stub_id = stub_ids[ref]
            if element == "none":
                dropped.add(stub_id)
            else:
                rewrites[stub_id] = refs[element]
        return dropped

    def _grouped(
        self,
        groups: Mapping[str, Sequence[Sequence[str]]],
        rewrites: dict[str, str],
        notes: dict[str, list[str]],
    ) -> dict[str, str]:
        """Rewrite each member of each group that the join names to the
        element that keeps its name, and give the name of each kept element.

        A ref in two groups joins them (union-find). The kept name is one
        that a diagram of the job draws, where a member holds one, because the
        gate requires an element of that name; else the name of the member
        with the most quotes, the first in unit order on a tie. Each other
        name goes to the kept element's notes.
        """
        refs = {ref: element_id for element_id, ref in self.refs().items()}
        members = dict(self.roster)
        roots = Roots()
        for held in groups.values():
            for group in held:
                first, *rest = group
                for ref in rest:
                    roots.join(first, ref)
        joined: dict[str, list[str]] = defaultdict(list)
        for ref in roots.met():
            joined[roots.root(ref)].append(refs[ref])
        names: dict[str, str] = {}
        for element_ids in joined.values():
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
                notes[kept].append(
                    f"Also named {members[element_id][0].element.name!r} in"
                    f" {members[element_id][0].origin_label or 'a source'}."
                )
        return names

    def _chosen(
        self, choices: Mapping[str, str], rewrites: dict[str, str]
    ) -> tuple[dict[str, type[Element]], dict[str, str], list[Assumption]]:
        """The type and the ``kind`` that the join chose for each conflict,
        by the final ID of the element that holds it, and the Assumption of
        each choice."""
        expected = {f"c{n}" for n in range(1, len(self.conflicts) + 1)}
        if set(choices) != expected:
            raise JoinAnswerError(
                f"the join answered the conflicts {sorted(choices)}, and it"
                f" answers each of {sorted(expected)} once"
            )
        types: dict[str, type[Element]] = {}
        kinds: dict[str, str] = {}
        assumptions = []
        for n, conflict in enumerate(self.conflicts, 1):
            letter = choices[f"c{n}"]
            if letter not in _LETTERS[: len(conflict.options)]:
                raise JoinAnswerError(
                    f"the join chose option {letter!r} of 'c{n}', which has"
                    f" {len(conflict.options)} options"
                )
            value, member = conflict.options[_LETTERS.index(letter)]
            others = ", ".join(
                f"{m.origin_label or 'a source'} states {v!r}"
                for v, m in conflict.options
            )
            if conflict.attribute == ELEMENT_TYPE_ATTRIBUTE:
                kept = _final(rewrites, member.element.id)
                types[kept] = type(member.element)
                for element_id in conflict.element_ids:
                    moved = _final(rewrites, element_id)
                    if moved != kept:
                        rewrites[moved] = kept
                noun = ELEMENT_TYPE_NOUNS[_prefix(kept)]
                inferred = f"{member.element.name} is a {noun}"
            else:
                (element_id,) = conflict.element_ids
                kept = _final(rewrites, element_id)
                kinds[kept] = value
                inferred = (
                    f"the {conflict.attribute} of {member.element.name} is {value}"
                )
            assumptions.append(
                Assumption(
                    assumption=inferred[:ASSUMPTION_MAX_CHARS],
                    element_id=kept,
                    attribute=conflict.attribute,
                    basis=f"The sources disagree: {others}."[:ASSUMPTION_MAX_CHARS],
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
                    names.update(node_slugs(reading.name(index)))
        elif isinstance(reading, TypedDfd):
            names.update(slug_or_none(element.name) for element in reading.elements)
    return frozenset(name for name in names if name is not None)


def assemble(
    units: Sequence[MergeInput], readings: Mapping[str, DiagramReading]
) -> Assembly:
    """The units merged by ID, before the join.

    The distinct flows and stubs of all units are counted by ID before any
    work for each stub: a flow that many sections state is one flow. Raises
    :class:`JoinFlowLimit` where they pass :data:`MAX_FLOW_ROWS`, and
    :class:`JoinRosterLimit` where the roster rows and the stubs pass
    :data:`MAX_ROSTER_ROWS`.
    """
    elements = [
        (number, unit.label, element)
        for number, unit in enumerate(units)
        for element in unit.model.elements()
    ]
    spoken = [_spoken(units[number], element) for number, _, element in elements]
    is_stub = [
        isinstance(element, _STUB_CLASSES) and not quoted_citations(element)
        for _, _, element in elements
    ]
    flows = len({e.id for _, _, e in elements if isinstance(e, DataFlow)})
    stub_ids = len(
        {e.id for (_, _, e), stub in zip(elements, is_stub, strict=True) if stub}
    )
    if flows + stub_ids > MAX_FLOW_ROWS:
        raise JoinFlowLimit(
            f"the sections give {flows} data flows and {stub_ids} stubs, and one"
            f" merge reads at most {MAX_FLOW_ROWS}"
        )
    members: list[_Member] = []
    stubs: dict[str, list[_Member]] = {}
    stripped: list[StrippedStub] = []
    unit_ids: dict[int, set[str]] = {number: set() for number in range(len(units))}
    for number, _, element in elements:
        unit_ids[number].add(element.id)
    for (number, label, element), stub, speaker in zip(
        elements, is_stub, spoken, strict=True
    ):
        if stub:
            element, held = _stub_of(element)
            if held:
                stripped.append(
                    StrippedStub(
                        name=element.name,
                        element_type=element.id_prefix,
                        label=label or "",
                        attributes=held,
                    )
                )
            stubs.setdefault(element.id, []).append(
                _Member(number, label, element, speaker)
            )
        else:
            members.append(_Member(number, label, element, speaker))
    assumptions = [a for unit in units for a in unit.model.assumptions]
    cited = {member.element.id for member in members}
    targets = stub_targets(sorted(cited))
    rewrites: dict[str, str] = {}
    for stub_id in list(stubs):
        candidates = targets.get(id_slug(stub_id), [])
        followed = follow_by_slug(stub_id, cited, candidates)
        if followed in cited:
            if followed != stub_id:
                rewrites[stub_id] = followed
            del stubs[stub_id]
    roster: dict[str, list[_Member]] = {}
    for member in members:
        if not isinstance(member.element, DataFlow):
            roster.setdefault(member.element.id, []).append(member)
    if len(roster) + len(stubs) > MAX_ROSTER_ROWS:
        raise JoinRosterLimit(
            f"the sections give {len(roster)} elements and {len(stubs)} stubs,"
            f" and one join reads at most {MAX_ROSTER_ROWS}"
        )
    return Assembly(
        members=members,
        assumptions=assumptions,
        stubs=stubs,
        conflicts=_conflicts(roster),
        rewrites=rewrites,
        drawn=drawn_names(readings),
        roster=list(roster.items()),
        stripped=stripped,
        unit_ids=unit_ids,
    )


def _spoken(unit: MergeInput, element: Element) -> str:
    """Who spoke the first quote of ``element``, by the turn of the section
    that holds it, or ``""`` (:class:`~katra.sections.Turns`)."""
    quoted = quoted_citations(element)
    if unit.voice is None or not quoted:
        return ""
    return unit.voice.speaker_of(quoted[0].excerpt)


def _stub_of(element: Element) -> tuple[Element, list[str]]:
    """The stub ``element`` with each value but its name, its type and its
    ``kind`` removed, and the name of each field that held a value."""
    held = [
        name
        for name in type(element).model_fields
        if name not in {"id", "name", "kind", "citations"}
        and getattr(element, name) != _empty(name, getattr(element, name))
    ]
    if not held:
        return element, []
    cleared = {name: _empty(name, getattr(element, name)) for name in held}
    return element.model_copy(update=cleared), held


def _empty(name: str, value: Any) -> Any:
    """The value that the field ``name`` of a stub holds, of the type of
    ``value``: an empty text or list, an unknown control, or ``unknown``."""
    if isinstance(value, list):
        return []
    if isinstance(value, ElementControl):
        return ElementControl(state="unknown")
    return "" if name in _PROSE else UNKNOWN


def _conflicts(roster: Mapping[str, list[_Member]]) -> list[_Conflict]:
    """Each conflict on an attribute that cannot hold ``unknown``, in roster
    order: the types of one slug that the units state two ways, where no
    unit holds the slug in two types, then the ``kind`` of one element. One
    unit that holds the slug in two types holds two elements, as the one
    call of a job of one call does."""
    conflicts = []
    for element_ids in stub_targets(roster).values():
        if len(element_ids) < 2:
            continue
        types_of_unit: dict[int, set[str]] = defaultdict(set)
        for element_id in element_ids:
            for member in roster[element_id]:
                types_of_unit[member.unit].add(_prefix(element_id))
        if any(len(held) > 1 for held in types_of_unit.values()):
            continue
        conflicts.append(
            _Conflict(
                ELEMENT_TYPE_ATTRIBUTE,
                tuple(element_ids),
                tuple(
                    (ELEMENT_TYPE_NOUNS[_prefix(i)], roster[i][0]) for i in element_ids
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


def _final(rewrites: Mapping[str, str], element_id: str) -> str:
    """``element_id`` through each rewrite, to the ID it ends at."""
    seen = set()
    while element_id in rewrites and element_id not in seen:
        seen.add(element_id)
        element_id = rewrites[element_id]
    return element_id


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
    stripped: Sequence[StrippedStub],
) -> SystemModel:
    """The model of the members, with each ID rewritten, each group merged by
    the table, each dropped stub and its flows gone, and a zone that covers
    the system where no unit states one. Each name, type, ``kind`` and note
    is keyed on the final ID of its element."""

    def final(element_id: str) -> str:
        return _final(rewrites, element_id)

    final_names = {final(k): v for k, v in names.items()}
    final_notes: dict[str, list[str]] = defaultdict(list)
    for key, held in notes.items():
        final_notes[final(key)].extend(held)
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
        data = merged_element(cls, group, final, final_notes.get(element_id, ()))
        data["id"] = element_id
        if element_id in final_names:
            data["name"] = final_names[element_id]
        if element_id in kinds:
            data["kind"] = kinds[element_id]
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
            _Member(member.unit, member.label, moved, member.speaker)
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
        stripped_stubs=list(stripped),
    )
    model.assumptions = _kept_assumptions(model, assumptions, final)
    return _with_system_zone(model)


#: The words that the trust boundary which code writes for the whole system
#: carries: its description, and the assumption and the basis of its kind. A
#: page shows them.
SYSTEM_ZONE_DESCRIPTION = (
    "No section of the sources states a trust boundary, so code wrote one trust"
    " boundary that covers the system."
)
SYSTEM_ZONE_ASSUMPTION = (
    "Code wrote this trust boundary, which covers the system, and its kind"
)
SYSTEM_ZONE_BASIS = (
    "No section of the job states a trust boundary, and rule 2 of the extraction"
    " asks for one trust boundary that covers the system. No Source places an"
    " element in it."
)


def _with_system_zone(model: SystemModel) -> SystemModel:
    """``model``, with one zone that covers the system where it holds no
    zone, as rule 2 of ``prompts/extract.md`` asks.

    Code writes the zone and records it in ``covering_zone`` and in an
    Assumption on its ``kind`` (ADR 0032). It places no element: each
    element whose placement no Source states stays ``unknown`` (ADR 0039).
    The zone cites no quote, because no Source states it. Its ``kind`` is
    ``other``, because no Source states a kind and a
    :class:`~katra.system_model.TrustBoundary` kind holds no ``unknown``; the
    Assumption marks that code wrote it. Code never chooses a kind that a
    Source would state, such as ``network``.
    """
    if model.trust_boundaries:
        return model
    model.trust_boundaries.append(
        TrustBoundary(
            id=SYSTEM_ZONE_ID,
            name="System",
            kind="other",
            description=SYSTEM_ZONE_DESCRIPTION,
        )
    )
    model.covering_zone = SYSTEM_ZONE_ID
    model.assumptions.append(
        Assumption(
            assumption=SYSTEM_ZONE_ASSUMPTION,
            element_id=SYSTEM_ZONE_ID,
            attribute="kind",
            basis=SYSTEM_ZONE_BASIS,
        )
    )
    return model


def _enum(values: tuple[str, ...]) -> Any:
    """The closed set of ``values``, as a schema states it."""
    return Literal.__getitem__(values)


def _list_of(item: Any) -> Any:
    """A list of ``item``, as a schema states it."""
    return list.__class_getitem__(item)


def _closed(name: str, fields: Mapping[str, Any]) -> type[BaseModel]:
    """A schema object ``name`` with ``fields`` and no other key."""
    return create_model(name, __config__=ConfigDict(extra="forbid"), **fields)


def _prefix(element_id: str) -> ElementPrefix:
    """The type prefix of ``element_id``, an ID of an element of the merge
    (:func:`~katra.system_model.element_prefix`)."""
    prefix = element_prefix(element_id)
    if prefix is None:
        raise ValueError(f"{element_id!r} is not an element ID")
    return prefix


def _class_of(element_id: str, group: Sequence[_Member]) -> type[Element]:
    """The class of the element ``element_id``: the class of its prefix."""
    return _ROSTER_CLASSES.get(_prefix(element_id), type(group[0].element))


def merged_element(
    cls: type[Element],
    members: Sequence[_Member],
    final: Callable[[str], str],
    join_notes: Sequence[str] = (),
) -> dict[str, Any]:
    """One element of ``cls`` from ``members``, in unit order, by the table
    of this module. ``final`` rewrites an element ID, and ``join_notes`` are
    the notes of the join on the element, which go last.

    A member of another class gives only the fields that ``cls`` shares with
    it: a member of the type that a conflict did not choose gives its name,
    its prose, its tags and its quotes.
    """
    first = members[0].element
    data: dict[str, Any] = {"id": first.id, "name": first.name}
    claims: list[_Part] = []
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
            control, lost = _settled_control(name, stated)
            data[name] = control
            claims.extend(lost)
        elif _holds_unknown(cls.model_fields[name].annotation):
            value, lost = _settled(name, stated)
            data[name] = value
            claims.extend(lost)
        else:
            data[name] = stated[0][0]
    if issubclass(cls, DataFlow):
        flow = members[0].element
        assert isinstance(flow, DataFlow)
        data["source"], data["destination"] = flow.source, flow.destination
    data["description"] = _joined(
        [_labelled(m, m.element.description) for m in members],
        DESCRIPTION_MAX_CHARS,
    )
    data["notes"] = _joined(
        [_labelled(m, m.element.notes) for m in members],
        DESCRIPTION_MAX_CHARS,
        claims,
        join_notes,
    )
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
    """Whether ``after`` corrects ``before`` (:func:`same_voice`)."""
    return same_voice(before.voice, after.voice)


def _settled(
    name: str, stated: Sequence[tuple[Any, _Member]]
) -> tuple[Any, list[_Part]]:
    """The value of the attribute ``name`` that can hold ``unknown``, by the
    table, and the notes of each claim where the units disagree."""
    value: Any = UNKNOWN
    at: _Member | None = None
    for held, member in stated:
        if _key(held) == _key(UNKNOWN):
            continue
        if at is None or _same_voice(at, member) and _key(held) != _key(value):
            value, at = held, member
        elif _key(held) == _key(value):
            at = member
        else:
            claims = [
                _labelled(m, f"{name}: {_shown(v)}")
                for v, m in stated
                if _key(v) != _key(UNKNOWN)
            ]
            return UNKNOWN, claims
    return value, []


def _settled_control(
    name: str, stated: Sequence[tuple[ElementControl, _Member]]
) -> tuple[ElementControl, list[_Part]]:
    """The control ``name`` of the members, by its ``state``, and the notes
    of each claim and each ``detail`` that the state does not keep."""
    state, claims = _settled(
        name, [(control.state, member) for control, member in stated]
    )
    state = cast(ControlStateWord, state)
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
        return ElementControl(state="unknown"), [*claims, *lost]
    return ElementControl(state=state, detail=kept), [*claims, *lost]


def _key(value: Any) -> Any:
    """A value as the table compares it: a control by its state, and a text
    by its case-folded words."""
    if isinstance(value, ElementControl):
        value = value.state
    if isinstance(value, str):
        return " ".join(value.casefold().split())
    return value


def _shown(value: Any) -> str:
    """A value as a note shows it."""
    return value.state if isinstance(value, ElementControl) else str(value)


def _labelled(member: _Member, text: str) -> _Part:
    """``text`` with the label of the Source of ``member``."""
    return member.origin_label, text


#: The last line of a joined text that lost a line.
_LINES_MISSING = "…"


def _joined(
    parts: Sequence[_Part],
    limit: int,
    claims: Sequence[_Part] = (),
    join_notes: Sequence[str] = (),
) -> str:
    """Each text of ``parts``, ``claims`` and ``join_notes`` once, in that
    order, one to a line, each part and claim after its label. A text that is
    the only part or claim stays without its label.

    Where the lines pass ``limit`` characters, a line that does not fit goes,
    each other line stays, and the last line is an ellipsis. The claims of a
    disagreement and the notes of the join take their room before the parts.
    """
    distinct = [part for part in dict.fromkeys([*parts, *claims]) if part[1]]
    alone = len({text for _, text in distinct}) == 1
    #: Each line, and whether it takes its room last.
    lines: dict[str, bool] = {}
    for label, text in distinct:
        line = text if alone or not label else f"{label}: {text}"
        lines[line] = lines.get(line, True) and (label, text) not in claims
    for note in join_notes:
        lines[note] = False
    whole = "\n".join(lines)
    if len(whole) <= limit:
        return whole
    room = limit - len(_LINES_MISSING)
    kept = set()
    for line in sorted(lines, key=lines.__getitem__):
        cost = len(line) + len("\n")
        if cost <= room:
            kept.add(line)
            room -= cost
    return "\n".join([*(line for line in lines if line in kept), _LINES_MISSING])


def _kept_assumptions(
    model: SystemModel, assumptions: Iterable[Assumption], final: Callable[[str], str]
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


def _first_excerpt(element: Element) -> str:
    """The first quote of ``element``, or ``""``."""
    quoted = quoted_citations(element)
    return quoted[0].excerpt if quoted else ""
