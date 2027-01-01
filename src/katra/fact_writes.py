"""Where fact answers are written, and the check that runs the writer first.

**Only an open fact is asked, and only an asked fact takes an answer.** An
attribute is open where :func:`~katra.open_facts.open_attribute`
says so. An answer to an attribute the model states is refused, unless an
earlier save answered it, so a submission cannot overwrite what the sources
said. An answer to a fact the job did not ask is refused by
:func:`~katra.links.check_answers`, so a submission cannot write a
question of its own into every lane prompt.

**The check runs the writer it guards.** :func:`check_fact_answers` builds
the answered model with :func:`answered_model` and asks the validity gate of
it, so it admits only what the writer then accepts.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from itertools import combinations
from typing import Literal, NamedTuple, TypeVar, get_args

from pydantic import ValidationError

from katra.answer_forms import answer_choices, answer_limit
from katra.assertions import (
    CROSS_CONFLICTS,
    EQUIVALENT_FACTS,
    REGISTRY,
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    CatalogIssue,
    OwnerQuestion,
    PredicateName,
    SupportSpan,
    assertion_id,
    attribute_answer_supersedes,
    disagree,
    element_subject,
    graph_subject_type,
    opposes_attribute_answer,
    place_identity,
    projected_attribute,
    states_value,
    subjects_of,
    with_extracted_values,
    with_values_of_extraction,
    writes_an_answer,
)
from katra.capabilities import lineage, parse_capability_key
from katra.claims import UnknownKey
from katra.evidence import prepared_model
from katra.fact_answers import (
    FactAnswer,
    Spans,
    answer_facets,
    answer_quotes,
    answered_row,
    attribute_place,
    composed_answers,
    control_answer_issue,
    detail_note,
    fact_label,
    fact_line,
    key_ref,
    merged_facts,
    part_answers,
    quotes_answer,
)
from katra.field_capabilities import with_field_capabilities
from katra.graph_api import RecordGraph
from katra.grounding import keeps_text, normalize
from katra.open_facts import (
    open_attribute,
    source_states,
    stated_capability,
)
from katra.parsing import table_entry
from katra.question_kinds import parse_question_kind
from katra.sources import ANSWERS_LABEL, text_digest
from katra.system_model import (
    ANSWERED_FIELD,
    CONTROL_FIELDS,
    DESCRIPTION_MAX_CHARS,
    ZONE_ATTRIBUTE,
    Assumption,
    CapabilityStatement,
    ElementControl,
    SystemModel,
    answered_places,
    attribute_names,
    control_from_text,
    dumped_elements,
)
from katra.validation import validate

__all__ = [
    "Displaced",
    "LineageConflict",
    "answer_spans",
    "answered_model",
    "capability_statements",
    "check_fact_answers",
    "check_take_back",
    "every_row",
    "fact_rows",
    "linked_model",
    "refuse_disagreeing_facts",
    "with_current_notes",
]


#: The fields a flow's ID is built from. An answer cannot move one, because the
#: flow would then carry an ID its endpoints no longer derive.
EndpointField = Literal["source", "destination"]
_ENDPOINTS: frozenset[EndpointField] = frozenset(get_args(EndpointField))


class LineageConflict(ValueError):
    """These answers would leave a capability present under an absent ancestor.

    ``part`` and ``ancestor`` name the two capabilities, so a page can offer to
    answer both in one save.
    """

    def __init__(self, part: str, ancestor: str) -> None:
        self.part = part
        self.ancestor = ancestor
        super().__init__(
            f"{part!r} is part of {ancestor!r}, and these answers would leave"
            f" {part!r} present while {ancestor!r} is absent; answer both"
        )


def answered_control(value: str) -> ElementControl:
    """The control an answer to a control field states.

    The HTTP API takes the answer as
    one line: ``none`` where there is none, with an optional reason after it,
    or the mechanism. :func:`~katra.system_model.control_from_text` reads it.
    """
    return control_from_text(value)


def check_fact_answers(
    answers: Sequence[FactAnswer],
    model: SystemModel,
    catalog: AssertionCatalog | None,
    earlier: Sequence[FactAnswer] = (),
    *,
    reopen: bool = False,
) -> None:
    """Refuse an answer that names no open fact here, or a value the fact cannot hold.

    Checked before a resumed run is admitted, against the model and catalog the
    questions were asked about, so a wrong answer is refused before any model
    runs. A key names one fact in one of the five spellings, as
    :attr:`~katra.claims.UnknownRef.spellings` reads them.

    ``earlier`` is what the earlier saves answered. An attribute one of them
    answered is stated now, and may be answered again with another value. An
    ``unknown`` answer to a fact an earlier save settled reopens the fact, so
    it is refused unless ``reopen``: a job waiting at its pause lets a
    submitter take back an answer they guessed, and a report's follow-up does
    not. **The rule holds for each facet:** a facet answered ``unknown`` is
    refused where an earlier answer gave it a known answer, whatever the other
    facets say.

    **A refusal names an answer by its position in ``answers``, and never
    repeats a value or a key part the caller sent.** It names a fact by its
    label only after the key is checked against the model.
    """
    prepared = prepared_model(model, catalog)
    graph = RecordGraph(model, catalog, prepared=prepared)
    observations = graph.observations()
    answered_before = {answer.key for answer in earlier}
    settled_before = _settled(earlier)
    for at, answer in enumerate(answers):
        ref = key_ref(answer.key)
        element_id, attribute, assertion = ref.element_id, ref.attribute, ref.assertion
        question, capability = ref.question, ref.capability
        if not ref.sound:
            raise ValueError(f"facts[{at}]: a key names one fact, in one spelling")
        kind = answer.kind
        if kind == "question":
            if parse_question_kind(question) is None or model.get(element_id) is None:
                raise ValueError(
                    f"facts[{at}]: no question of that kind on that element"
                )
            if answer_facets(answer.key) and answer.facets is None and answer.known:
                raise ValueError(f"{question!r} is answered in its facets")
        elif kind == "attribute":
            element = model.get(element_id)
            answerable = () if element is None else attribute_names(element)
            if attribute not in answerable or attribute in _ENDPOINTS:
                raise ValueError(
                    f"facts[{at}]: no attribute of that name on that element"
                )
            if answer.key not in answered_before and not open_attribute(
                graph, element_id, attribute
            ):
                raise ValueError(
                    f"{attribute!r} on {element_id!r} is stated, so it takes no answer"
                )
        elif kind == "assertion" and (
            catalog is None or answered_row(observations, assertion) is None
        ):
            raise ValueError(f"facts[{at}]: no open assertion row by that ID")
        elif kind == "capability":
            if parse_capability_key(capability) is None:
                raise ValueError(f"facts[{at}]: no capability by that name")
            if answer.key not in answered_before and stated_capability(
                graph, capability
            ):
                raise ValueError(
                    f"the sources state {capability!r}, so it takes no answer"
                )
        limit = answer_limit(answer.key, graph)
        if len(answer.value) > limit:
            # Every other kind's key is checked above; a subject is the caller's
            # own text until the job is found to ask it.
            named = (
                "" if kind == "subject" else f' to "{fact_label(answer.key, graph)}"'
            )
            raise ValueError(
                f"facts[{at}]: an answer may hold {limit} characters; shorten the"
                f" answer{named}"
            )
        if not reopen and answer.key in settled_before:
            _refuse_reopening(answer, settled_before[answer.key])
        if not answer.known:
            continue
        choices = answer_choices(answer.key, graph)
        if choices is not None and answer.value not in choices:
            takes = (
                f"is not one of {', '.join(choices)}"
                if choices
                else "names nothing that the model holds, so the question takes only"
                ' "I don\'t know"'
            )
            raise ValueError(
                f'facts[{at}]: the answer to "{fact_label(answer.key, graph)}" {takes}'
            )
    _check_attribute_values(answers, model)
    for at, answer in enumerate(answers):
        if not keeps_text(answer.value):
            raise ValueError(
                f"facts[{at}]: the answer is only markup or spaces, so it states"
                " nothing"
            )
    _check_capability_lineage(answers, prepared, earlier)


def check_take_back(
    keys: Collection[UnknownKey], earlier: Sequence[FactAnswer], *, reopen: bool
) -> None:
    """Refuse a take-back of an answer that ``earlier`` settled, unless
    ``reopen``.

    A share that leaves an element takes back the answer it wrote
    (:func:`~katra.answer_shares.merged_shares`), which reopens the fact as
    an ``unknown`` answer does. So each take-back goes through the check
    of an ``unknown`` answer, :func:`_refuse_reopening`.
    """
    if reopen:
        return
    settled = _settled(earlier)
    for key in sorted(keys):
        if key in settled:
            _refuse_reopening(FactAnswer(key=key, value=UNKNOWN), settled[key])


def _settled(earlier: Sequence[FactAnswer]) -> dict[UnknownKey, FactAnswer]:
    """Each answer of ``earlier`` that settles its fact, by its key."""
    return {answer.key: answer for answer in earlier if answer.known}


def _refuse_reopening(answer: FactAnswer, before: FactAnswer) -> None:
    """Refuse an ``unknown`` answer to a fact, or to a facet, ``before`` settled.
    A note alone reopens nothing."""
    if answer.only_note:
        return
    if answer.facets is None or before.facets is None:
        if not answer.known:
            raise ValueError(
                "an earlier answer settled this fact; send a value to change it"
            )
        return
    for facet in answer_facets(answer.key):
        reopened = answer.facets.get(facet.id) == UNKNOWN
        if reopened and before.facets.get(facet.id, UNKNOWN) != UNKNOWN:
            raise ValueError(
                f"an earlier answer settled {facet.question!r}; send a value to"
                " change it"
            )


def _check_capability_lineage(
    answers: Sequence[FactAnswer],
    prepared: SystemModel,
    earlier: Sequence[FactAnswer],
) -> None:
    """Refuse answers that would leave a capability present under an absent ancestor.

    **Checked on the model the answers produce**, with every earlier answer and
    every source statement in it, so a contradiction is refused whether it
    arrives in one save, across two, or against what the sources state. A
    contradiction these answers take no part in is left as it is:
    :func:`~katra.capabilities.resolve` keeps it for a person to
    settle.
    """
    answering = {
        key_ref(answer.key).capability
        for answer in answers
        if answer.kind == "capability" and answer.known
    }
    if not answering:
        return
    held = answered_model(prepared, merged_facts(earlier, answers)).capability_facts()
    for key, fact in held.items():
        if fact.state != "present" or parse_capability_key(key) is None:
            continue
        for ancestor in lineage(key):
            absent = ancestor in held and held[ancestor].state == "absent"
            if absent and answering & {key, ancestor}:
                raise LineageConflict(key, ancestor)


def _check_attribute_values(answers: Sequence[FactAnswer], model: SystemModel) -> None:
    """Refuse an attribute answer the validity gate would refuse in that field.

    A resumed run starts at ``prepare`` and never meets the gate, so the gate's
    own rules are asked here: a field's length, and a text control that is
    blank or opens with a negation other than ``none``. A control field's
    answer is refused where it does not say which state it means
    (:func:`~katra.fact_answers.control_answer_issue`).
    """
    attributes = [
        answer for answer in answers if answer.kind == "attribute" and answer.known
    ]
    if not attributes:
        return
    for answer in attributes:
        if attribute_place(answer.key)[1] not in CONTROL_FIELDS:
            continue
        refusal = control_answer_issue(answer.value)
        if refusal is not None:
            raise ValueError(refusal)
    try:
        answered = answered_model(model, attributes)
    except ValidationError as error:
        first = error.errors()[0]
        raise ValueError(
            f"an answer does not fit {first['loc'][-1]!r}: {first['msg']}"
        ) from None
    refs = [key_ref(answer.key) for answer in attributes]
    asked = {(ref.element_id, ref.attribute) for ref in refs}
    for issue in validate(answered):
        if (issue.element_id, issue.field) in asked:
            raise ValueError(issue.message)


def answered_model(
    model: SystemModel, answers: Sequence[FactAnswer], *, notes: bool = True
) -> SystemModel:
    """The model with every attribute and capability answer written in.

    An attribute answer settles the attribute, so an
    :class:`~katra.system_model.Assumption` that named it as inferred
    is removed, and ``answered`` names the attribute, which the projection
    then does not write (ADR 0180, section 6). The note says who settled it
    (:func:`_answer_notes`). An ``unknown`` answer writes only the note, so
    the attribute stays open. ``notes`` is false for the run of a follow-up,
    whose checkpoint holds the notes of its answers already
    (:func:`with_current_notes`).

    A capability answer replaces every statement about that capability with
    one that quotes the answer's line of the answers Source: "yes" is
    ``present`` and "no" is ``absent``. An ``unknown`` answer writes nothing,
    so the capability stays open.

    The model keeps the extracted value of each attribute that an answer
    writes, and of the notes
    (:func:`~katra.assertions.with_extracted_values`).
    """
    data = model.model_dump(mode="json")
    by_id = {element["id"]: element for element in dumped_elements(data)}
    # A resumed job's checkpoint already names the attributes an earlier run
    # answered.
    held = [
        (entry["element_id"], entry["attribute"])
        for entry in data.get(ANSWERED_FIELD, [])
    ]
    for answer in answers:
        if answer.kind != "attribute" or not answer.known:
            continue
        element_id, attribute = attribute_place(answer.key)
        element = by_id.get(element_id)
        if element is not None:
            element[attribute] = (
                answered_control(answer.value).model_dump(mode="json")
                if attribute in CONTROL_FIELDS
                else answer.value
            )
    if notes:
        for element_id, added in _answer_notes(answers).items():
            element = by_id.get(element_id)
            if element is not None:
                element["notes"] = _with_notes(element.get("notes", ""), added.values())
    answered = {
        attribute_place(answer.key)
        for answer in answers
        if answer.kind == "attribute" and answer.known
    }
    data["assumptions"] = [
        assumption
        for assumption in data.get("assumptions", [])
        if (assumption["element_id"], assumption["attribute"]) not in answered
    ]
    given = [
        place
        for answer in answers
        if answer.kind == "attribute"
        and answer.known
        and (place := attribute_place(answer.key))[0] in by_id
    ]
    data[ANSWERED_FIELD] = [
        {"element_id": element_id, "attribute": attribute}
        for element_id, attribute in dict.fromkeys([*held, *given])
    ]
    data["capabilities"] = [
        statement.model_dump(mode="json")
        for statement in capability_statements(model.capabilities, answers)
    ]
    return with_extracted_values(model, SystemModel.model_validate(data))


def linked_model(model: SystemModel, capabilities: Collection[str]) -> SystemModel:
    """The model that a **Linked Job** starts from: ``model``, of a finished
    Report, as the readers of the Sources left it.

    The run of the Linked Job writes each held answer and each projection
    again, so the model holds the value of extraction on each attribute
    (:func:`~katra.assertions.with_values_of_extraction`) and no note of an
    answer. A row of the capability reader stays where its key is in
    ``capabilities``, the keys that the framework of the job reads, and code
    writes each row that a closed field proves again. So the job starts from
    the facts that a job with only its framework would hold.

    An answer about a trust zone removes the **Assumption** on the zone. Where
    extraction gave a zone, the zone was open, so that value was an inference,
    and the Assumption comes back. An answer that states the zone removes it again.
    """
    restored = with_values_of_extraction(model)
    inferred = [
        Assumption(
            assumption=f"{ZONE_ATTRIBUTE} is {element.trust_zone}",
            element_id=element.id,
            attribute=ZONE_ATTRIBUTE,
            basis="No answer and no Source settles the zone that extraction gave.",
        )
        for element in restored.zoned_elements()
        if (element.id, ZONE_ATTRIBUTE) in answered_places(model)
        and (element.id, ZONE_ATTRIBUTE)
        not in {(held.element_id, held.attribute) for held in restored.assumptions}
        and element.trust_zone not in (None, "", UNKNOWN)
    ]
    return with_field_capabilities(
        restored.model_copy(
            update={
                "assumptions": [*restored.assumptions, *inferred],
                "answered": [],
                "extracted_values": [],
                "capabilities": [
                    statement
                    for statement in restored.capabilities
                    if statement.origin == "reader"
                    and statement.capability in capabilities
                ],
            }
        )
    )


def with_current_notes(
    model: SystemModel, earlier: Sequence[FactAnswer], answers: Sequence[FactAnswer]
) -> SystemModel:
    """The model of a finished report, with the notes of ``answers`` in place of
    the notes that its run wrote for ``earlier``.

    A note of ``earlier`` leaves only where ``answers`` holds another answer to
    the same attribute of the same element. Where ``answers`` holds none, the
    model still holds the value, so the note stays. The notes that stay keep
    their order, and the new ones go last, so a cut takes an older text first.
    """
    data = model.model_dump(mode="json")
    before, now = _answer_notes(earlier), _answer_notes(answers)
    for element in dumped_elements(data):
        written = before.get(element["id"], {})
        current = now.get(element["id"], {})
        if not current:
            continue
        replaced = {
            note
            for attribute, note in written.items()
            if current.get(attribute, note) != note
        }
        text, held = _without_notes(element.get("notes", ""), written.values())
        kept = [note for note in held if note not in replaced]
        added = [note for note in current.values() if note not in kept]
        element["notes"] = _with_notes(text, [*kept, *added])
    return with_extracted_values(model, SystemModel.model_validate(data))


def _answer_notes(answers: Sequence[FactAnswer]) -> dict[str, dict[str, str]]:
    """The note of each attribute answer, by its element ID and its attribute.

    :func:`answered_model` writes a note, and :func:`with_current_notes` finds the
    one to remove by the same text.
    """
    notes: dict[str, dict[str, str]] = defaultdict(dict)
    for answer in answers:
        if answer.kind != "attribute":
            continue
        element_id, attribute = attribute_place(answer.key)
        if answer.known:
            said = f'The submitter answered {attribute}: "{answer.value}".'
        elif answer.only_note:
            said = f"The submitter gave no answer about {attribute}."
        else:
            said = f"The submitter does not know {attribute}."
        notes[element_id][attribute] = said + detail_note(answer.detail)
    return notes


def _with_notes(text: str, notes: Iterable[str]) -> str:
    """``text`` with ``notes`` after it, in order.

    Where the whole passes the limit of the field, it loses its start, and an
    ellipsis shows the cut.
    """
    whole = " ".join([text, *notes]).strip()
    if len(whole) <= DESCRIPTION_MAX_CHARS:
        return whole
    return f"…{whole[1 - DESCRIPTION_MAX_CHARS :]}"


def _without_notes(text: str, notes: Iterable[str]) -> tuple[str, list[str]]:
    """``text`` without ``notes``, and ``notes`` in the order ``text`` held them.

    :func:`_with_notes` writes the notes at the end of a text, so they are
    taken from the end, one copy of each. A note that a cut shortened or
    removed was before each whole one. Where a cut reached a note, the text
    before the notes is gone, and the ellipsis alone stays.
    """
    left, whole = list(notes), list[str]()
    while left:
        shortened = [note for note in left if note.endswith(text[1:])]
        if text.startswith("…") and shortened:
            left.remove(shortened[-1])
            return "…", [*left, shortened[-1], *whole]
        ends = [note for note in left if text.endswith(note)]
        if not ends:
            break
        last = max(ends, key=len)
        text = text.removesuffix(last).removesuffix(" ")
        left.remove(last)
        whole.insert(0, last)
    return text, [*left, *whole]


def capability_statements(
    statements: Sequence[CapabilityStatement], answers: Sequence[FactAnswer]
) -> list[CapabilityStatement]:
    """The model's capability statements with every capability answer written in.

    **The one writer of a capability answer.** :func:`answered_model` writes
    the saved answers through it, and the effect of a possible answer is read
    through it too (:meth:`~katra.graph_api.RecordGraph.supposed`, which
    :mod:`katra.answer_effects` reads), so what an answer would do is what it
    does.
    """
    capabilities = {
        key_ref(answer.key).capability: answer
        for answer in answers
        if answer.kind == "capability" and answer.known
    }
    return [
        statement
        for statement in statements
        if statement.capability not in capabilities
    ] + [
        CapabilityStatement(
            capability=key,
            state="present" if answer.value == "yes" else "absent",
            source_excerpt=fact_line(answer),
            source_label=ANSWERS_LABEL,
            origin="answer",
        )
        for key, answer in capabilities.items()
    ]


def every_row(catalog: AssertionCatalog) -> AssertionCatalog:
    """The catalog with each superseded row back in the entries, after the
    rows there.

    The writer of the answers reads the rows of both lists as one, because
    each run applies every answer again (:func:`fact_rows`).
    """
    return catalog.model_copy(
        update={"entries": [*catalog.entries, *catalog.superseded], "superseded": []}
    )


_Key = TypeVar("_Key", bound=Hashable)


class Displaced(NamedTuple):
    """An answer that another answer of the same run keeps out of the catalog,
    because the two state two things about one fact."""

    #: The row that the answer would write. It quotes the line of the answer.
    row: Assertion
    #: The line of the answer that holds the place.
    holder: SupportSpan

    @property
    def part(self) -> str:
        """The predicate of the row as a page asks it as a part of a question,
        or ``""`` where no page does."""
        asked = table_entry(REGISTRY, self.row.predicate).asked
        return (asked.question or "") if asked is not None else ""


def fact_rows(
    catalog: AssertionCatalog,
    model: SystemModel,
    answers: Sequence[FactAnswer],
    spans: Sequence[SupportSpan],
    link_rows: Collection[Assertion],
) -> tuple[AssertionCatalog, list[CatalogIssue], list[Displaced]]:
    """The catalog with each answer written in, and each row of a Source that
    an answer supersedes moved to :attr:`~katra.assertions.AssertionCatalog.superseded`
    (ADR 0180, section 5). Beside it, the issue of each answer that placed
    nothing, and each answer that another answer keeps out (:class:`Displaced`).

    ``spans`` are where each answer's line sits in the answers Source, in the
    order of ``answers``. ``link_rows`` are the ``represented-by`` rows that
    the link answers of this run wrote into ``catalog``
    (:func:`~katra.links.apply_answers`). Each row written here has the
    origin ``answer``.
    **An answer does not delete a row of a Source.** A row that an answer
    supersedes leaves the entries and enters the list of superseded rows, with
    its value. This run applies every answer again, so it reads the rows of
    both lists as one, and divides them again. So a row that a revised answer
    no longer supersedes comes back to the entries, after the rows that stay
    there.

    **An assertion answer names a place** and writes a new row there, with
    the subject, the predicate and the scope of the row that it answers. An
    answer an earlier run wrote is written again over the row it wrote, so
    its quote reads this run's answers Source. The answer supersedes each row
    of a Source at its place that states no value or disagrees with it
    (:func:`_settled_by`). A row that repeats its value is a second
    observation of one assertion, and stays in the entries. The rows of one
    assertion ID are superseded all or none: where one of them stays in the
    entries, each stays there. The answer "I don't know" writes no row, and the
    row that an earlier run wrote at the place goes.

    **An attribute answer** supersedes each row of a Source behind the
    attribute that :func:`~katra.assertions.attribute_answer_supersedes`
    names, and keeps each other row in the entries. The answered model
    (:func:`answered_model`) names the attribute, so no projection writes it.
    **The answer writes a row only for a pair of**
    :data:`~katra.assertions.EQUIVALENT_FACTS`: an unscoped row of the
    predicate, with the value of the answer. An answer row an earlier run
    wrote behind the attribute goes, because this run writes the answer again.
    It goes for the answer "I don't know" too, which writes no row. **A scoped
    row stays**, because it states a narrower fact that the answer does not
    settle.

    **A link row supersedes** each row of a Source at its place that states
    no value or disagrees with it, as an assertion answer does. A row that
    repeats its value stays in the entries.

    **A question-kind answer writes a row for each part it answers** (ADR
    0117), about the element it asks of, through :func:`_part_rows`. A part
    row supersedes each row of a Source at its place that states no value or
    disagrees with it. **A row an assertion answer writes also supersedes each
    row of a Source of the other predicate of a**
    :data:`~katra.assertions.CROSS_CONFLICTS` **pair that disagrees with it**,
    about the same subject and scope. An attribute answer supersedes only
    rows behind its attribute. A part row supersedes none, and a part
    writes no row where a source row of its paired predicate disagrees, as it
    writes none where the sources state its own predicate (ADR 0125). A row
    that can hold beside the answer stays in the entries, and so does a row of
    another scope.

    **Two answers can state one fact through two questions.** Where the two
    can both hold, each writes its row, or the row of one states both. Where
    they cannot, one of them writes no row: an attribute answer comes first,
    then an assertion answer, then a link answer or a part. A
    :class:`Displaced` and an ``unmatched-answer`` issue then name the place.
    The admission refuses such a set (:func:`~katra.links.tried_losses`).
    """
    catalog = every_row(catalog)
    replaced: dict[int, Assertion] = {}
    placed: dict[str, Assertion] = {}
    taken_back: set[int] = set()
    issues: list[CatalogIssue] = []
    displaced: list[Displaced] = []
    asked_attributes = {
        attribute_place(answer.key): (answer, span)
        for answer, span in zip(answers, spans, strict=True)
        if answer.kind == "attribute"
    }
    attributes = {
        place: (answer, span)
        for place, (answer, span) in asked_attributes.items()
        if answer.known
    }
    subjects = {subject.id: subject for subject in catalog.subjects}

    def reached(entry: Assertion) -> tuple[str, str]:
        return entry.subject, projected_attribute(entry.predicate, entry.subject)

    def behind_answer(entry: Assertion) -> bool:
        return not entry.scope and reached(entry) in attributes

    by_attribute = {
        id(entry)
        for entry in catalog.entries
        if behind_answer(entry)
        and attribute_answer_supersedes(
            entry, reached(entry), attributes[reached(entry)][0].value, subjects
        )
    }
    written = [
        Assertion(
            subject=element_id,
            predicate=predicate,
            value=answer.value,
            basis="stated",
            origin="answer",
            support=[span],
        )
        for (element_id, attribute), (answer, span) in attributes.items()
        for equivalent, predicate in EQUIVALENT_FACTS
        if equivalent == attribute
    ]
    # The observations read the catalog alone, so the graph of the model as
    # given serves, whether or not the catalog is projected into it.
    observations = RecordGraph.of_projected(model, catalog).observations()
    # Each observation is one row, in record order, so the row that an answer
    # writes over is the row at the place of its observation.
    rows_of = dict(zip(map(id, observations), catalog.entries, strict=True))
    for answer, span in zip(answers, spans, strict=True):
        if answer.kind != "assertion":
            continue
        assertion = key_ref(answer.key).assertion
        found = answered_row(observations, assertion)
        row = None if found is None else rows_of[id(found)]
        if not answer.known:
            # The row that a link answer of this run wrote stays.
            if row is not None and writes_an_answer(row) and row not in link_rows:
                taken_back.add(id(row))
            continue
        if row is None:
            issues.append(
                CatalogIssue(
                    code="unmatched-answer",
                    message=f"no open row {assertion!r} in this catalog, so"
                    " the answer placed nothing",
                )
            )
            continue
        if writes_an_answer(row):
            replaced[id(row)] = Assertion.model_validate(
                {
                    **dict(row),
                    "value": answer.value,
                    "basis": "stated",
                    "origin": "answer",
                    "reason": None,
                    "support": [span],
                }
            )
            if row in link_rows and disagree(row, replaced[id(row)]):
                displaced.append(Displaced(row, span))
            continue
        # The row of a Source at the place stays, so the answer is a new row
        # there, and the row leaves the entries where the answer supersedes it.
        placed[assertion] = Assertion(
            subject=row.subject,
            predicate=row.predicate,
            scope=row.scope,
            value=answer.value,
            basis="stated",
            origin="answer",
            support=[span],
        )

    def opposed(row: Assertion) -> bool:
        """Whether ``row``, the row of another answer, and the answer to the
        attribute that it reaches cannot both hold."""
        if not behind_answer(row):
            return False
        place = reached(row)
        return opposes_attribute_answer(
            row, place[1], attributes[place][0].value, subjects
        )

    def beside_attribute(rows: Mapping[_Key, Assertion]) -> dict[_Key, Assertion]:
        """``rows`` without each one that the answer to its attribute opposes,
        and without each one that the answer to the attribute writes itself."""
        return {
            key: row
            for key, row in rows.items()
            if not behind_answer(row)
            or not (
                opposed(row) or (reached(row)[1], row.predicate) in EQUIVALENT_FACTS
            )
        }

    given_rows = (*replaced.values(), *placed.values())
    replaced, placed = beside_attribute(replaced), beside_attribute(placed)
    answer_rows = (*replaced.values(), *placed.values())
    asked, parts, beaten = _part_rows(catalog, model, answers, spans, answer_rows)
    displaced += beaten
    displaced += [
        Displaced(row, attributes[reached(row)][1])
        for row in (*given_rows, *parts.values())
        if opposed(row)
    ]
    parts = beside_attribute(parts)
    issues.extend(
        CatalogIssue(
            code="unmatched-answer",
            message=f"another answer states something else at {place!r}, so"
            " the answer placed nothing",
        )
        for place in sorted({place_identity(found.row) for found in displaced})
    )
    rewritten = {assertion_id(row) for row in answer_rows}
    written_here = {
        place_identity(row): row for row in (*link_rows, *answer_rows, *parts.values())
    }
    # The rows an assertion answer writes, for the source rows of the paired
    # predicate they settle (CROSS_CONFLICTS). A part row settles none: a
    # stated fact stands against it (ADR 0125).
    settling_rows: defaultdict[str, list[Assertion]] = defaultdict(list)
    for row in answer_rows:
        settling_rows[row.subject].append(row)

    def rewritten_now(entry: Assertion) -> bool:
        """An answer row of an earlier run that this run writes again or
        drops: one that an assertion answer replaces or takes back, one behind
        an attribute that an answer names, "I don't know" among them, or a part
        row whose place this run asks and does not write again."""
        if not writes_an_answer(entry):
            return False
        if id(entry) in replaced or id(entry) in taken_back:
            return True
        if not entry.scope and reached(entry) in asked_attributes:
            return True
        place = (entry.subject, entry.predicate)
        return (
            not entry.scope and place in asked and assertion_id(entry) not in rewritten
        )

    def superseded(entry: Assertion) -> bool:
        """A row of a Source that an answer of this run supersedes.

        Behind an answered attribute, the attribute answer decides, and an
        answer that writes a row at the same place. At the place an answer
        writes, its subject, predicate and scope
        (:func:`~katra.assertions.place_identity`), the row is superseded
        where it states no value or disagrees with the answer
        (:func:`_settled_by`). Elsewhere, it is superseded where it disagrees
        with an assertion answer's row of another predicate
        (:data:`~katra.assertions.CROSS_CONFLICTS`), because such an answer
        settles its fact even against the sources.
        """
        if writes_an_answer(entry):
            return False
        written_row = written_here.get(place_identity(entry))
        if behind_answer(entry) and written_row is None:
            return id(entry) in by_attribute
        if written_row is None:
            return any(
                disagree(entry, row) for row in settling_rows.get(entry.subject, ())
            )
        return id(entry) in by_attribute or _settled_by(entry, written_row)

    staying = [entry for entry in catalog.entries if not rewritten_now(entry)]
    # The rows of one assertion ID state one value, so an answer supersedes
    # all of them or none: one row that stays live keeps the ID live.
    decided: defaultdict[str, list[bool]] = defaultdict(list)
    for entry in staying:
        decided[assertion_id(entry)].append(superseded(entry))
    gone = {identity for identity, flags in decided.items() if all(flags)}
    entries = [
        *(entry for entry in staying if assertion_id(entry) not in gone),
        *replaced.values(),
        *placed.values(),
        *written,
        *parts.values(),
    ]
    dropped = [entry for entry in staying if assertion_id(entry) in gone]
    labels = {
        **{
            element.id: subject
            for element in model.elements()
            if (subject := element_subject(element.id, element.name))
        },
        **{subject.id: subject for subject in catalog.subjects},
    }
    return (
        catalog.model_copy(
            update={
                "subjects": subjects_of([*entries, *dropped], labels),
                "entries": entries,
                "superseded": dropped,
            }
        ),
        issues,
        displaced,
    )


def _settled_by(entry: Assertion, answer_row: Assertion) -> bool:
    """Whether the answer row at a source row's place supersedes it.

    The answer supersedes a row that states no value
    (:func:`~katra.assertions.states_value`): an open row, or a row a reviewer
    set aside. It supersedes a row that disagrees with it
    (:func:`~katra.assertions.disagree`). A row that can hold beside the
    answer, such as another value of a predicate of many, stays, and so does a
    row that repeats the answer's value, a row set aside among them: the two
    are observations of one assertion (ADR 0180, section 2).
    """
    return assertion_id(entry) != assertion_id(answer_row) and (
        not states_value(entry) or disagree(entry, answer_row)
    )


def answer_spans(text: str, spans: Spans) -> list[SupportSpan]:
    """The span of each line at ``spans`` in the answers Source ``text``
    (:func:`~katra.fact_answers.composed_answers`)."""
    digest = text_digest(text)
    return [
        SupportSpan(
            source_label=ANSWERS_LABEL,
            digest=digest,
            start=start,
            end=end,
            quote=text[start:end],
        )
        for start, end in spans
    ]


def refuse_disagreeing_facts(
    facts: Sequence[FactAnswer],
    earlier: Sequence[FactAnswer],
    model: SystemModel,
    catalog: AssertionCatalog,
) -> None:
    """Refuse an answer whose row disagrees with a row another answer writes.

    The run writes the answers :func:`~katra.fact_answers.merged_facts` makes
    of the earlier answers and this submission's, so the check writes the same
    answers once. Two of the rows disagree where
    :func:`~katra.assertions.conflicts` finds a stated pair of predicates
    (:data:`~katra.assertions.CROSS_CONFLICTS`) with one row stating a control
    missing and the other stating it present. Each row is the answer's whose
    line it quotes (:func:`~katra.fact_answers.quotes_answer`). The service
    cannot know which of the two the submitter meant, as with two answers to
    one fact (:func:`~katra.fact_answers.refuse_repeated_facts`). A pair that
    the earlier answers alone already write is not this submission's to
    refuse. :func:`~katra.links.check_answers` calls it last, and so does
    the check of a correction (:meth:`~katra.answer_state.QuestionSet.correct`).
    """
    merged = merged_facts(earlier, facts)
    new = _disagreeing_keys(catalog, model, merged) - _disagreeing_keys(
        catalog, model, earlier
    )
    if not new:
        return
    position = {fact.key: at for at, fact in enumerate(facts)}

    def order(key: UnknownKey) -> int:
        return position.get(key, len(facts))

    def named(key: UnknownKey) -> str:
        return f"facts[{position[key]}]" if key in position else "an earlier answer"

    one, other = min(
        (sorted(pair, key=order) for pair in new),
        key=lambda pair: [order(key) for key in pair],
    )
    raise ValueError(
        f"{named(one)} and {named(other)} state facts that cannot both hold, so"
        " the service cannot know which one is meant; change one of them"
    )


def _disagreeing_keys(
    catalog: AssertionCatalog, model: SystemModel, answers: Sequence[FactAnswer]
) -> set[frozenset[UnknownKey]]:
    """Each pair of answers, by key, whose rows disagree when written together.

    The check writes the answers as :func:`fact_rows` writes them in a run
    that has no link answer. It folds each answer's line and each row's quotes
    once, so the folds grow with the answers and the rows. The prefix
    compares grow with the rows times the answers. Only two rows about one
    subject can disagree (:func:`~katra.assertions.conflicts`), so the check
    compares the rows of each subject only.
    """
    text, _, spans = composed_answers((), answers, ())
    written, _, _ = fact_rows(catalog, model, answers, answer_spans(text, spans), ())
    lines = {answer.key: normalize(fact_line(answer)) for answer in answers}
    by_subject: defaultdict[str, list[tuple[Assertion, list[UnknownKey]]]] = (
        defaultdict(list)
    )
    # The observations read the catalog alone, so the graph of the model as
    # given serves, whether or not the catalog is projected into it.
    observations = RecordGraph.of_projected(model, written).observations()
    for entry, observation in zip(written.entries, observations, strict=True):
        if entry.predicate not in _PAIRED_PREDICATES:
            continue
        quotes = answer_quotes(observation)
        if keys := [
            key for key, line in lines.items() if quotes_answer(quotes, [line])
        ]:
            by_subject[entry.subject].append((entry, keys))
    return {
        frozenset((one, other))
        for rows in by_subject.values()
        for (first, ones), (second, others) in combinations(rows, 2)
        if disagree(first, second)
        for one in ones
        for other in others
        if one != other
    }


#: Each predicate of a :data:`~katra.assertions.CROSS_CONFLICTS` pair.
# partial: the rows of another predicate cannot disagree across predicates
_PAIRED_PREDICATES: frozenset[PredicateName] = frozenset(
    name for pair in CROSS_CONFLICTS for name in pair
)


def _part_rows(
    catalog: AssertionCatalog,
    model: SystemModel,
    answers: Sequence[FactAnswer],
    spans: Sequence[SupportSpan],
    assertion_rows: Collection[Assertion],
) -> tuple[
    frozenset[tuple[str, str]], dict[tuple[str, str], Assertion], list[Displaced]
]:
    """The places that question-kind answers ask about, the rows they write,
    and each part that an assertion answer displaces.

    A place is an element and a predicate. Each part of a kind that admits the
    element's subject type is asked there, whatever the answer. A part writes
    a stated row where its answer has a value
    (:attr:`~katra.assertions.OwnerQuestion.values`), the sources do not state
    it (:func:`source_states`), no assertion answer in ``assertion_rows``
    writes the same place, and no source row of the paired predicate
    disagrees with it (:data:`~katra.assertions.CROSS_CONFLICTS`): a stated
    fact stands, and a Control fills only an open fact (ADR 0125).

    The model of a follow-up holds the projections of the earlier run, an
    earlier answer to the same part among them. So the sources state what
    extraction wrote (:func:`~katra.assertions.with_values_of_extraction`).
    """
    answered_places = {
        (row.subject, row.predicate): row for row in assertion_rows if not row.scope
    }
    # A source row an assertion answer of this write settles is no stated
    # fact a part must stand aside for.
    answered_at = {place_identity(row): row for row in assertion_rows}

    def stands(entry: Assertion) -> bool:
        """Whether a source row is a stated fact this write leaves standing."""
        if writes_an_answer(entry):
            return False
        answer_row = answered_at.get(place_identity(entry))
        return answer_row is None or not _settled_by(entry, answer_row)

    entries_of: defaultdict[str, list[Assertion]] = defaultdict(list)
    for entry in catalog.entries:
        entries_of[entry.subject].append(entry)
    asked: set[tuple[str, str]] = set()
    rows: dict[tuple[str, str], Assertion] = {}
    displaced: list[Displaced] = []
    # An earlier run's answer row is written again here, so it settles no
    # disagreement of the sources that this run's part must stand aside for.
    sources = catalog.model_copy(
        update={
            "entries": [
                entry for entry in catalog.entries if not writes_an_answer(entry)
            ]
        }
    )
    stated = source_states(
        RecordGraph.of_extracted(with_values_of_extraction(model), sources)
    )
    for fact, span in zip(answers, spans, strict=True):
        element_id = key_ref(fact.key).element_id
        subject_type = graph_subject_type(element_id)
        for name, given in part_answers(fact):
            predicate = REGISTRY[name]
            if subject_type not in predicate.subjects or predicate.asked is None:
                continue
            place = (element_id, name)
            asked.add(place)
            value = predicate.asked.values.get(given)
            if value is None:
                continue
            row = Assertion(
                subject=element_id,
                predicate=name,
                value=value,
                basis="stated",
                origin="answer",
                support=[span],
            )
            if place in answered_places:
                holder = answered_places[place]
                if not _part_agrees(predicate.asked, given, holder.value):
                    displaced.append(Displaced(row, holder.support[0]))
                continue
            if stated(element_id, name):
                continue
            if not any(
                disagree(row, entry)
                for entry in entries_of.get(element_id, ())
                if entry.predicate != name and stands(entry)
            ):
                rows[place] = row
    return frozenset(asked), rows, displaced


def _part_agrees(asked: OwnerQuestion, given: str, held: str) -> bool:
    """Whether the answer ``given`` to a part, and an answer that states the
    value ``held`` of its predicate, can both hold.

    A "no" says only that no other answer to the part is true. So it agrees
    with a value that no answer to the part writes: records that name only an
    intermediary do not record who performed each action.
    """
    values = asked.values
    return held == values[given] or (given == "no" and held not in values.values())
