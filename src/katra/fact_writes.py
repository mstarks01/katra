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
from collections.abc import Collection, Sequence
from typing import Literal, get_args

from pydantic import ValidationError

from katra.answer_forms import answer_choices, answer_limit
from katra.assertions import (
    ABSENT,
    REGISTRY,
    UNKNOWN,
    Assertion,
    AssertionCatalog,
    CatalogIssue,
    SupportSpan,
    assertion_id,
    disagree,
    graph_subject_type,
    place_identity,
    plain_subject,
    projected_attribute,
    states_value,
    subjects_of,
    writes_an_answer,
)
from katra.capabilities import lineage, parse_capability_key
from katra.claims import UnknownKey
from katra.evidence import prepared_model
from katra.fact_answers import (
    FactAnswer,
    answer_facets,
    answered_row,
    attribute_place,
    control_answer_issue,
    detail_note,
    fact_label,
    fact_line,
    key_ref,
    merged_facts,
    part_answers,
)
from katra.graph_api import RecordGraph
from katra.open_facts import (
    open_attribute,
    source_states,
    stated_capability,
)
from katra.question_kinds import parse_question_kind
from katra.sources import ANSWERS_LABEL
from katra.system_model import (
    CONTROL_FIELDS,
    DESCRIPTION_MAX_CHARS,
    CapabilityStatement,
    ElementControl,
    SystemModel,
    attribute_names,
    control_from_text,
    dumped_elements,
)
from katra.validation import validate

__all__ = [
    "LineageConflict",
    "answered_model",
    "capability_statements",
    "check_fact_answers",
    "check_take_back",
    "fact_rows",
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
        limit = answer_limit(answer.key, model)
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
        choices = answer_choices(answer.key, model, catalog)
        if choices and answer.value not in choices:
            raise ValueError(
                f'facts[{at}]: the answer to "{fact_label(answer.key, graph)}" is'
                f" not one of {', '.join(choices)}"
            )
    _check_attribute_values(answers, model)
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
    """Refuse an ``unknown`` answer to a fact, or to a facet, ``before`` settled."""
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


def answered_model(model: SystemModel, answers: Sequence[FactAnswer]) -> SystemModel:
    """The model with every attribute and capability answer written in.

    An attribute answer settles the attribute, so an
    :class:`~katra.system_model.Assumption` that named it as inferred
    is removed. The note keeps who settled it. An ``unknown`` answer writes only
    the note, so the attribute stays open.

    A capability answer replaces every statement about that capability with
    one that quotes the answer's line of the answers Source: "yes" is
    ``present`` and "no" is ``absent``. An ``unknown`` answer writes nothing,
    so the capability stays open.
    """
    data = model.model_dump(mode="json")
    by_id = {element["id"]: element for element in dumped_elements(data)}
    for answer in answers:
        if answer.kind != "attribute":
            continue
        element_id, attribute = attribute_place(answer.key)
        element = by_id.get(element_id)
        if element is None:
            continue
        if answer.known:
            element[attribute] = (
                answered_control(answer.value).model_dump(mode="json")
                if attribute in CONTROL_FIELDS
                else answer.value
            )
            note = f'The submitter answered {attribute}: "{answer.value}".'
        else:
            note = f"The submitter does not know {attribute}."
        note += detail_note(answer.detail)
        # A resumed job's checkpoint already holds the answers an earlier run wrote.
        notes = element.get("notes", "")
        if note not in notes:
            element["notes"] = f"{notes} {note}".strip()[:DESCRIPTION_MAX_CHARS]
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
    data["capabilities"] = [
        statement.model_dump(mode="json")
        for statement in capability_statements(model.capabilities, answers)
    ]
    return SystemModel.model_validate(data)


def capability_statements(
    statements: Sequence[CapabilityStatement], answers: Sequence[FactAnswer]
) -> list[CapabilityStatement]:
    """The model's capability statements with every capability answer written in.

    **The one writer of a capability answer.** :func:`answered_model` writes
    the saved answers through it, and the effect of a possible answer is read
    through it too (:mod:`katra.answer_effects`), so what an answer
    would do is what it does.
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


def fact_rows(
    catalog: AssertionCatalog,
    model: SystemModel,
    answers: Sequence[FactAnswer],
    spans: Sequence[SupportSpan],
) -> tuple[AssertionCatalog, list[CatalogIssue]]:
    """The catalog with each answer written over the rows it settles.

    ``spans`` are where each answer's line sits in the answers Source, in the
    order of ``answers``. An assertion answer names a place and replaces the
    open row there, and the stated row keeps the open row's subject, predicate
    and scope, so it answers exactly what was asked. An answer to a place where
    the sources disagree is a new row there. An answer an earlier run wrote is
    written again over the row it wrote, so its quote reads this run's answers
    Source. Each row written here has the origin ``answer``.

    **An attribute answer removes every unscoped row that reaches its
    attribute.** The answer settles the attribute, and such a row left beside it
    would reach the lanes as the opposite fact. Each removed row is named by a
    ``superseded-by-answer`` issue, which later runs keep. **A scoped row
    stays**, because it states a narrower fact that the answer does not settle.
    Where one stays, the answer is written as an unscoped row beside it, which
    :func:`~katra.assertions.project` lets outrank it.

    **A question-kind answer writes a row for each part it answers** (ADR
    0117), about the element it asks of, through :func:`_part_rows`. **An
    assertion answer or a part row removes each source row at its place, the
    same subject, predicate and scope, that is open, is set aside, has the
    answer's identity or disagrees with it**, so the answer settles the fact.
    **A row an assertion answer or an attribute answer writes also removes
    each source row of the other predicate of a**
    :data:`~katra.assertions.CROSS_CONFLICTS` **pair that disagrees with it**,
    about the same subject and scope. A part row removes none, and a part
    writes no row where a source row of its paired predicate disagrees, as it
    writes none where the sources state its own predicate (ADR 0125). A row
    that can hold beside the answer stays, and so does a row of another scope.
    A ``superseded-by-answer`` issue names each row that an assertion answer
    or a part row removes and that holds a value. An assertion answer at an
    attribute that an attribute answer settles writes nothing, and an
    ``unmatched-answer`` issue names its place.
    """
    replaced: dict[str, Assertion] = {}
    placed: dict[str, Assertion] = {}
    issues: list[CatalogIssue] = []
    attributes = {
        attribute_place(answer.key): (answer, span)
        for answer, span in zip(answers, spans, strict=True)
        if answer.kind == "attribute" and answer.known
    }

    def reached(entry: Assertion) -> tuple[str, str]:
        return entry.subject, projected_attribute(entry.predicate, entry.subject)

    superseded = {
        assertion_id(entry)
        for entry in catalog.entries
        if reached(entry) in attributes and not entry.scope
    }
    issues.extend(
        CatalogIssue(
            code="superseded-by-answer",
            message="an answer to this row's attribute replaced it",
            subject=entry.subject,
            assertion=assertion_id(entry),
        )
        for entry in catalog.entries
        if assertion_id(entry) in superseded and not writes_an_answer(entry)
    )
    scoped = sorted(
        (
            entry
            for entry in catalog.entries
            if reached(entry) in attributes and entry.scope
        ),
        key=assertion_id,
    )
    written: dict[tuple[str, str], Assertion] = {}
    for entry in scoped:
        answer, span = attributes[reached(entry)]
        value = (
            ABSENT if answered_control(answer.value).state == "absent" else answer.value
        )
        written.setdefault(
            reached(entry),
            Assertion(
                subject=entry.subject,
                predicate=entry.predicate,
                value=value,
                basis="stated",
                origin="answer",
                support=[span],
            ),
        )
    # The observations read the catalog alone, so the graph of the model as
    # given serves, whether or not the catalog is projected into it.
    observations = RecordGraph.of_projected(model, catalog).observations()
    # Each observation is one row, in record order, so the row that an answer
    # writes over is the row at the place of its observation.
    rows_of = dict(zip(map(id, observations), catalog.entries, strict=True))
    for answer, span in zip(answers, spans, strict=True):
        if answer.kind != "assertion" or not answer.known:
            continue
        assertion = key_ref(answer.key).assertion
        found = answered_row(observations, assertion)
        row = None if found is None else rows_of[id(found)]
        if row is None:
            issues.append(
                CatalogIssue(
                    code="unmatched-answer",
                    message=f"no open row {assertion!r} in this catalog, so"
                    " the answer placed nothing",
                )
            )
            continue
        if row.value == UNKNOWN or writes_an_answer(row):
            replaced[assertion_id(row)] = Assertion.model_validate(
                {
                    **dict(row),
                    "value": answer.value,
                    "basis": "stated",
                    "origin": "answer",
                    "reason": None,
                    "support": [span],
                }
            )
            continue
        # A side of a disagreement holds a source's value, so the answer is a
        # new row at the place, and each side at the place goes below with an
        # issue that names it.
        placed[assertion] = Assertion(
            subject=row.subject,
            predicate=row.predicate,
            scope=row.scope,
            value=answer.value,
            basis="stated",
            origin="answer",
            support=[span],
        )

    # An attribute answer settles every unscoped row at its attribute, so an
    # assertion answer there writes nothing, and an issue names its place.
    def at_answered_attribute(row: Assertion) -> bool:
        return not row.scope and reached(row) in attributes

    issues.extend(
        CatalogIssue(
            code="unmatched-answer",
            message=f"an attribute answer settles the attribute of {place!r}, so"
            " the answer placed nothing",
        )
        for place in sorted(
            {
                place_identity(row)
                for row in (*replaced.values(), *placed.values())
                if at_answered_attribute(row)
            }
        )
    )
    replaced = {
        key: row for key, row in replaced.items() if not at_answered_attribute(row)
    }
    placed = {key: row for key, row in placed.items() if not at_answered_attribute(row)}
    answer_rows = (*replaced.values(), *placed.values())
    asked, parts = _part_rows(
        catalog, model, answers, spans, answer_rows, attributes.keys()
    )
    rewritten = {assertion_id(row) for row in answer_rows}
    written_here = {place_identity(row): row for row in (*answer_rows, *parts.values())}
    # The rows an assertion answer or an attribute answer writes, for the
    # source rows of the paired predicate they settle (CROSS_CONFLICTS). A part
    # row settles none: a stated fact stands against it (ADR 0125).
    settling_rows: defaultdict[str, list[Assertion]] = defaultdict(list)
    for row in (*answer_rows, *written.values()):
        settling_rows[row.subject].append(row)

    def answered_over(entry: Assertion) -> bool:
        """An earlier run's part row, or a source row an answer settles now.

        At the place an answer writes, its subject, predicate and scope
        (:func:`~katra.assertions.place_identity`), a source row
        goes where it is open, set aside, the answer's own identity, or where
        it disagrees with the answer
        (:func:`~katra.assertions.conflicts`). Elsewhere, a source row goes
        where it disagrees with an assertion answer's or an attribute answer's
        row of another predicate (:data:`~katra.assertions.CROSS_CONFLICTS`),
        because such an answer settles its fact even against the sources. A
        row that can hold beside the answer, such as another value of a
        predicate of many, or a row of a narrower scope, stays
        (:func:`_settled_by`). A row an attribute answer removes is that
        step's.
        """
        if assertion_id(entry) in superseded:
            return False
        if writes_an_answer(entry):
            place = (entry.subject, entry.predicate)
            return (
                not entry.scope
                and place in asked
                and assertion_id(entry) not in rewritten
            )
        if assertion_id(entry) in replaced:
            return False
        written_row = written_here.get(place_identity(entry))
        if written_row is None:
            return any(
                disagree(entry, row) for row in settling_rows.get(entry.subject, ())
            )
        return _settled_by(entry, written_row)

    issues.extend(
        CatalogIssue(
            code="superseded-by-answer",
            message="an answer to this row's fact replaced it",
            subject=entry.subject,
            assertion=assertion_id(entry),
        )
        for entry in catalog.entries
        if answered_over(entry)
        and not writes_an_answer(entry)
        and entry.value != UNKNOWN
    )

    entries = [
        *(
            entry
            for entry in (
                replaced.get(assertion_id(entry), entry)
                for entry in catalog.entries
                if assertion_id(entry) not in superseded
            )
            if not answered_over(entry)
        ),
        *placed.values(),
        *written.values(),
        *parts.values(),
    ]
    labels = {
        **{
            element.id: subject
            for element in model.elements()
            if (subject_type := graph_subject_type(element.id)) is not None
            and (subject := plain_subject(element.id, subject_type, element.name))
        },
        **{subject.id: subject for subject in catalog.subjects},
    }
    return (
        catalog.model_copy(
            update={"subjects": subjects_of(entries, labels), "entries": entries}
        ),
        issues,
    )


def _settled_by(entry: Assertion, answer_row: Assertion) -> bool:
    """Whether the answer row at a source row's place settles it.

    The source row goes where it is open, set aside, the answer's own
    identity, or where it disagrees with the answer
    (:func:`~katra.assertions.disagree`). A row that can hold beside the
    answer, such as another value of a predicate of many, stays.
    """
    return (
        not states_value(entry)
        or assertion_id(entry) == assertion_id(answer_row)
        or disagree(entry, answer_row)
    )


def _part_rows(
    catalog: AssertionCatalog,
    model: SystemModel,
    answers: Sequence[FactAnswer],
    spans: Sequence[SupportSpan],
    assertion_rows: Collection[Assertion],
    attributes: Collection[tuple[str, str]],
) -> tuple[frozenset[tuple[str, str]], dict[tuple[str, str], Assertion]]:
    """The places that question-kind answers ask about, and the rows they write.

    A place is an element and a predicate. Each part of a kind that admits the
    element's subject type is asked there, whatever the answer. A part writes
    a stated row where its answer has a value
    (:attr:`~katra.assertions.OwnerQuestion.values`), the sources do not state
    it (:func:`source_states`), no assertion answer in ``assertion_rows``
    writes the same place, no attribute answer in ``attributes`` settles the
    attribute it projects into, and no source row of the paired predicate
    disagrees with it (:data:`~katra.assertions.CROSS_CONFLICTS`): a stated
    fact stands, a Control fills only an open fact (ADR 0125), and an answer
    to the attribute itself is the narrower one.
    """
    answered_places = {
        (row.subject, row.predicate) for row in assertion_rows if not row.scope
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
    stated = source_states(RecordGraph.of_extracted(model, catalog))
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
            if (
                value is None
                or place in answered_places
                or (element_id, projected_attribute(name, element_id)) in attributes
                or stated(element_id, name)
            ):
                continue
            row = Assertion(
                subject=element_id,
                predicate=name,
                value=value,
                basis="stated",
                origin="answer",
                support=[span],
            )
            if not any(
                disagree(row, entry)
                for entry in entries_of.get(element_id, ())
                if entry.predicate != name and stands(entry)
            ):
                rows[place] = row
    return frozenset(asked), rows
