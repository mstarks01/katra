"""How a reader sees an open fact: the question it asks, and the group it is in.

A ``needs-info`` verdict names what has to be answered in ``related_unknowns``.
Every surface that shows such a fact words it here, so the early list, the
report and a refusal ask it alike: :func:`label_of` for the question,
:func:`group_of` for the group a page lists it in. This module also names the
elements and references a report writes (:func:`reference_labels`), lists the
attributes the model leaves open (:func:`gaps`), decides which
attribute may be asked (:func:`open_attribute`), and which part of a question
kind the sources state (:func:`source_states`).

**Deterministic, and derived from the report alone.** No model is asked, and
nothing here is stored on the report: it is computed wherever a reader needs
it, so it cannot drift from the verdicts it describes.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from katra.analysis import ControlAttribute, held_state, held_text
from katra.assertions import (
    REGISTRY,
    Assertion,
    AssertionCatalog,
    PredicateName,
    answers_of,
    assertion_id,
    disputed,
    held_open_attributes,
    identity_parts,
    parse_predicate,
    place_identity,
    projected_attribute,
    read_assertion_id,
    uncontradicted,
    writes_an_answer,
)
from katra.capabilities import CAPABILITIES, parse_capability_key
from katra.claims import AttributeGround, UnknownRef
from katra.evidence import evidence_catalog, held_value, prepared_view
from katra.parsing import table_entry
from katra.question_kinds import QUESTION_KINDS, parse_question_kind
from katra.system_model import (
    ELEMENT_TYPE_NOUNS,
    UNKNOWN,
    ZONE_ATTRIBUTE,
    DataFlow,
    ElementControl,
    ModelIndex,
    SystemModel,
    assumable_attribute_names,
    attribute_names,
)

#: The one group every capability question is shown in.
CAPABILITY_GROUP = "capabilities"

#: What a reader sees for an assertion the catalog does not hold, in place of
#: its reference.
UNWORDED_ASSERTION = "An open fact from the description that has no readable label"

#: What a reader sees for each asset tag in
#: :data:`~katra.system_model.CORE_ASSET_TAGS`.
ASSET_WORDS = {
    "credentials": "credentials",
    "pii": "personal data",
    "financial": "financial data",
    "health": "health data",
    "secrets": "secrets",
    "business-critical-data": "business-critical data",
}


def attribute_words(attribute: str) -> str:
    """An attribute or a control as a reader sees it: words, not a field name.
    The zone attribute reads as the trust boundary that holds the element."""
    if attribute == ZONE_ATTRIBUTE:
        return ELEMENT_TYPE_NOUNS["boundary"]
    return attribute.replace("_", " ").replace("-", " ")


def element_names(model: SystemModel) -> Mapping[str, str]:
    """Each element's display name; a flow reads as its two endpoints.

    Read by :mod:`katra.questions` too, so a question and its open
    fact name an element alike.
    """
    names = {element.id: element.name for element in model.elements()}
    for flow in model.data_flows:
        source = names.get(flow.source, flow.source)
        destination = names.get(flow.destination, flow.destination)
        names[flow.id] = f"{source} → {destination}"
    return names


#: How a reader sees each attribute state the evidence catalog offers.
_GROUND_STATE: dict[AttributeGround, str] = {
    "unknown-attribute": "unstated",
    "absent-attribute": "stated absent",
}


def reference_labels(
    model: SystemModel, assertions: AssertionCatalog | None
) -> Mapping[str, str]:
    """A display label for each element ID, each evidence reference, and each
    other name a model writes in backticks.

    The references are the keys of
    :func:`~katra.evidence.evidence_catalog`, the one writer of
    their spelling, so a page that looks a cited reference up here never
    parses one. An attribute reads as ``element: attribute, state`` and a
    crossing as ``flow crosses a trust boundary``. An open assertion row reads
    as the question it asks (:func:`assertion_label`), and a stated one as its
    subject, the predicate's meaning and its value.

    A model also writes an attribute, an asset tag, ``element.attribute`` and
    ``attribute: value`` in backticks. Each of these gets its words too, for
    each element and value in the model, so the page parses none of them.
    """
    names = element_names(model)
    labels = dict(names)
    labels.update(ASSET_WORDS)
    labels.update({name: attribute_words(name) for name in assumable_attribute_names()})
    for element in model.elements():
        for name in attribute_names(element):
            words = attribute_words(name)
            labels[f"{element.id}.{name}"] = f"{names[element.id]}: {words}"
            value = held_text(getattr(element, name))
            labels[f"{name}: {value}"] = f"{words}: {value}"
    index = ModelIndex.of(model)
    for ref, ground in evidence_catalog(model, assertions).items():
        if ground.kind in _GROUND_STATE:
            where = names.get(ground.element_id, ground.element_id)
            attribute = attribute_words(ground.attribute)
            held = held_value(ground, index)
            state = (
                _GROUND_STATE[ground.kind]
                if held is None
                else f"open, though the model reads {held}"
            )
            labels[ref] = f"{where}: {attribute}, {state}"
        elif ground.flow_id:
            where = names.get(ground.flow_id, ground.flow_id)
            labels[ref] = f"{where} crosses a trust boundary"
        elif ground.kind == "unknown-assertion":
            labels[ref] = assertion_label(ref, names, assertions)
        elif ground.kind == "assertion" and assertions is not None:
            labels[ref] = _assertion_statement(ref, names, assertions)
    return labels


def _assertion_statement(
    identity: str, names: Mapping[str, str], catalog: AssertionCatalog
) -> str:
    """A stated assertion row as words: its subject, its meaning and its value
    (:func:`value_label`)."""
    subjects = subject_labels(catalog)
    row = next(entry for entry in catalog.entries if assertion_id(entry) == identity)
    predicate = table_entry(REGISTRY, row.predicate)
    subject = subjects.get(row.subject) or names.get(row.subject, row.subject)
    value = value_label(row, names, subjects)
    return f"{subject}: {predicate.meaning} \u2014 {value}"


def subject_labels(catalog: AssertionCatalog) -> dict[str, str]:
    """Each subject of ``catalog``, by its ID, as its label."""
    return {subject.id: subject.label for subject in catalog.subjects}


def value_label(
    row: Assertion, names: Mapping[str, str], subjects: Mapping[str, str]
) -> str:
    """A row's value as words. A reference value names a subject, so it reads
    as that subject's label in ``subjects``, or as the element's name in
    ``names``; any other value reads as itself. A stated row's words and the
    lines of a conflict between Sources both read it."""
    if table_entry(REGISTRY, row.predicate).value != "reference":
        return row.value
    return subjects.get(row.value) or names.get(row.value, row.value)


#: The question an attribute asks where the plain form reads badly: of one
#: element, and of each element its group lists. Each of these attributes
#: belongs to one element type: a flow is in transit and a store is at rest.
_ATTRIBUTE_QUESTIONS: dict[ControlAttribute, tuple[str, str]] = {
    "encryption_in_transit": (
        "Is the connection {element} encrypted?",
        "Is each connection encrypted? If so, how?",
    ),
    "encryption_at_rest": (
        "Is data stored in {element} encrypted?",
        "Is the data in each store encrypted? If so, how?",
    ),
}


def _attribute_questions(attribute: str) -> tuple[str, str]:
    """The question an attribute asks of one element, and of each one listed."""
    if attribute in _ATTRIBUTE_QUESTIONS:
        return _ATTRIBUTE_QUESTIONS[attribute]
    name = attribute_words(attribute)
    return (
        f"What is the {name} for {{element}}?",
        f"What is the {name} for each element?",
    )


def flow_words(flow: DataFlow, names: Mapping[str, str]) -> str:
    """How a **Data Flow** reads as a place: the connection its source initiates.

    The one wording of a flow as a place; :func:`place_words` calls this.
    The direction is the flow's own (``GLOSSARY.md``): the source starts the
    connection.
    """
    source = names.get(flow.source, flow.source)
    destination = names.get(flow.destination, flow.destination)
    return f"the connection initiated by {source} to {destination}"


def place_words(
    element_id: str, names: Mapping[str, str], model: SystemModel | None
) -> str:
    """How one element reads as a place: a flow as its connection
    (:func:`flow_words`), and any other element by its name.

    The one wording of an element as a place; every label that names one
    calls this.
    """
    element = model.get(element_id) if model is not None else None
    if isinstance(element, DataFlow):
        return flow_words(element, names)
    return names.get(element_id, element_id)


def places_words(
    element_ids: Sequence[str], names: Mapping[str, str], model: SystemModel | None
) -> str:
    """How elements read as one place, in their order: each as
    :func:`place_words` words it, joined as "A and B" or "A, B and C"."""
    words = [place_words(element_id, names, model) for element_id in element_ids]
    if len(words) < 2:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


def assertion_label(
    identity: str, names: Mapping[str, str], catalog: AssertionCatalog | None
) -> str:
    """The question an assertion reference asks, worded from the catalog.

    The label is the predicate's question about the subject's label, with the
    scope after it. It reads only the predicate, the subject and the scope, so
    each row that shares these three parts gives one label, whatever its value.
    A reference the catalog does not hold gets :data:`UNWORDED_ASSERTION`,
    never the reference itself.
    """
    asked = read_assertion_id(identity)
    if catalog is None or asked is None:
        return UNWORDED_ASSERTION
    subjects = subject_labels(catalog)
    for entry in catalog.entries:
        name = parse_predicate(entry.predicate)
        if name is None:
            continue
        if identity_parts(entry)[:3] != asked[:3]:
            continue
        subject = subjects.get(entry.subject) or names.get(entry.subject, entry.subject)
        question = REGISTRY[name].question.format(subject=subject)
        if not entry.scope:
            return question
        scope = "; ".join(f"{each.kind}: {each.value}" for each in entry.scope)
        return f"{question} ({scope})"
    return UNWORDED_ASSERTION


def label_of(
    ref: UnknownRef,
    names: Mapping[str, str],
    model: SystemModel | None = None,
    catalog: AssertionCatalog | None = None,
) -> str:
    """What a reader sees for one open fact: the question it asks.

    Every surface words a fact through this, so the form page, the report page
    and a refusal ask it alike. It reads the kind through
    :attr:`~katra.claims.UnknownRef.kind`. An assertion is worded
    from ``catalog`` (:func:`assertion_label`).
    """
    where = place_words(ref.element_id, names, model)
    flow = model.get(ref.element_id) if model is not None else None
    if isinstance(flow, DataFlow):
        source = names.get(flow.source, flow.source)
        destination = names.get(flow.destination, flow.destination)
        if ref.kind == "attribute":
            match ref.attribute:
                case "authentication":
                    return (
                        f"When {source} initiates a connection to {destination}, "
                        "what authentication, if any, is used?"
                    )
                case "protocol":
                    return (
                        f"What protocol does {source} use to connect to {destination}?"
                    )
                case "encryption_in_transit":
                    return f"Is {where} encrypted?"
                case "data_description":
                    return f"What data passes over {where}?"
                case "operations":
                    return f"What does {source} do when it connects to {destination}?"
    match ref.kind:
        case "capability":
            key = parse_capability_key(ref.capability)
            return ref.capability if key is None else CAPABILITIES[key].page_question
        case "question":
            name = parse_question_kind(ref.question)
            if name is None:
                return ref.question
            return QUESTION_KINDS[name].template.format(element=where)
        case "assertion":
            return assertion_label(ref.assertion, names, catalog)
        case "attribute":
            return _attribute_questions(ref.attribute)[0].format(element=where)
        case "subject":
            return ref.subject


def kind_words(template: str) -> str:
    """A Question Kind's question about no one element: "it" for the
    element."""
    return template.replace("{element}'s", "its").replace("{element}", "it")


def group_of(ref: UnknownRef) -> tuple[str, str]:
    """The group a page shows this fact in, and the group's heading.

    One group for each question kind and each attribute, so a page asks each
    once and lists the elements under it. Every capability question is about
    the whole application, so they share one group. The heading is the
    question the group asks, with no element named: the kind's question with
    its element made a pronoun, or the attribute's question of each element.
    The kind is read through :attr:`~katra.claims.UnknownRef.kind`.
    An assertion and a free-text subject each ask their own question, so every
    assertion shares one group, and every subject shares another.
    Only the critic asks a subject, in its own words or in the words of its
    package's question line (:meth:`~katra.claims.Claim.question_line`),
    and the subject's heading says so: the page shows the question as the
    critic's, not as a request from the service.
    """
    match ref.kind:
        case "capability":
            return CAPABILITY_GROUP, "About the application"
        case "assertion":
            return "assertions", "What the description leaves open"
        case "subject":
            return "subjects", "Asked by the critic"
        case "question" if (name := parse_question_kind(ref.question)) is not None:
            return ref.question, kind_words(QUESTION_KINDS[name].template)
        case "attribute":
            return ref.attribute, _attribute_questions(ref.attribute)[1]
    label = label_of(ref, {})
    return label, label


@dataclass(frozen=True)
class Gap:
    """One attribute the System Model leaves open, and where."""

    attribute: str
    #: Each element the attribute is open on, in the model's order.
    element_ids: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "attribute": self.attribute,
            "elements": [
                {
                    "id": element_id,
                    "key": list(
                        UnknownRef(element_id=element_id, attribute=self.attribute).key
                    ),
                }
                for element_id in self.element_ids
            ],
        }


def gaps(model: SystemModel, catalog: AssertionCatalog | None) -> tuple[Gap, ...]:
    """Every attribute the model leaves open, on the most elements first.

    Read from the ``unknown-attribute`` entries of
    :func:`~katra.evidence.evidence_catalog`, the one reader of
    which attributes a model leaves open. ``catalog`` is the job's assertion
    catalog, so a field that hides its qualification is a gap too. Each
    element carries the key of its open fact, so a page can link it to the
    question that asks it.
    """
    unstated: dict[str, list[str]] = defaultdict(list)
    for ground in evidence_catalog(model, catalog).values():
        if ground.kind == "unknown-attribute":
            unstated[ground.attribute].append(ground.element_id)
    order = sorted(
        unstated, key=lambda attribute: (-len(unstated[attribute]), attribute)
    )
    return tuple(Gap(attribute, tuple(unstated[attribute])) for attribute in order)


def open_attribute(
    model: SystemModel,
    element_id: str,
    attribute: str,
    catalog: AssertionCatalog | None,
) -> bool:
    """True where this attribute is a fact the model leaves open.

    **The one reader of "may this attribute be asked, and answered".** Open is
    unverified by :func:`~katra.analysis.held_state`, a zone
    the service inferred, or an attribute the assertion rows hold open
    against ``model`` (:func:`~katra.assertions.held_open_attributes`),
    whose value the evidence catalog does not offer as a fact. The early
    list, the report list, the answer check, a Control's fact and
    :func:`source_states` all ask it.
    """
    element = model.get(element_id)
    value = getattr(element, attribute, None)
    # ``assets`` holds a list, which is never open by this rule.
    unverified = isinstance(value, str | ElementControl) and (
        held_state(value) == "unverified"
    )
    assumed = (
        attribute == ZONE_ATTRIBUTE and element_id in model.assumed_zone_elements()
    )
    held_open = catalog is not None and (element_id, attribute) in (
        held_open_attributes(catalog, model)
    )
    return element is not None and (unverified or assumed or held_open)


def fact_routes(
    catalog: AssertionCatalog | None, model: SystemModel
) -> Mapping[str, UnknownRef]:
    """The fact each open row a finding may name is asked as, by row identity.

    A row the graph contradicts (:func:`~katra.assertions.contradicted`)
    or another row disputes (:func:`~katra.assertions.disputed`)
    states a value, so its own identity names no row an answer could write
    over. Where an unscoped row reaches a graph field, the question is that
    attribute's, and the attribute path writes the answer; every other
    unscoped row that reaches the same attribute, an unknown row among them,
    asks that one fact too. So does every unscoped row at an attribute the
    rows hold open (:func:`~katra.assertions.held_open_attributes`), or at an
    attribute the model leaves open where an unscoped unknown row reaches it.
    Each such attribute takes an answer as an attribute
    (:func:`open_attribute`). Where a row reaches no field, or states a
    narrower scope than the attribute, the question is its place's
    (:func:`~katra.assertions.place_identity`), which names the answer's row
    in every later run too (the maintainer's ruling of 2026-11-18 on #2270).
    ``model`` is read as the lanes read it (:func:`prepared_model`).
    """
    if catalog is None:
        return {}
    prepared = prepared_model(model, catalog)
    routes: dict[str, UnknownRef] = {}
    fields = set(held_open_attributes(catalog, prepared))
    for row in disputed(catalog):
        attribute = projected_attribute(row.predicate, row.subject)
        if attribute and not row.scope:
            fields.add((row.subject, attribute))
        else:
            routes[assertion_id(row)] = UnknownRef(assertion=place_identity(row))
    # An unknown row at a field the model leaves open asks that field's one
    # fact, as a finding on the field does (#2307 A1).
    fields.update(
        (entry.subject, attribute)
        for entry in catalog.entries
        if entry.value == UNKNOWN
        and not entry.scope
        and (attribute := projected_attribute(entry.predicate, entry.subject))
        and open_attribute(prepared, entry.subject, attribute, catalog)
    )
    for entry in catalog.entries:
        attribute = projected_attribute(entry.predicate, entry.subject)
        if not entry.scope and (entry.subject, attribute) in fields:
            routes[assertion_id(entry)] = UnknownRef(
                element_id=entry.subject, attribute=attribute
            )
    return routes


def routed(
    refs: Iterable[UnknownRef], routes: Mapping[str, UnknownRef]
) -> list[UnknownRef]:
    """``refs``, each reference to an open row replaced by its fact.

    The facts are :func:`fact_routes`'s.
    """
    return [
        routes.get(ref.assertion, ref) if ref.kind == "assertion" else ref
        for ref in refs
    ]


def source_states(
    model: SystemModel, catalog: AssertionCatalog | None
) -> Callable[[str, PredicateName], bool]:
    """Whether the sources settle a predicate about an element (ADR 0117).

    Returns the check for ``model`` and ``catalog``, which reads the projected
    model, the uncontradicted rows and the rows of each place
    (:func:`~katra.assertions.answers_of`) once. So a writer that asks it of
    every part of every answer projects the model and reads the catalog once.

    **The subject rule.** The writer of an answer's rows asks it, and so does
    the tripwire that measures stated parts. Only a settled, unscoped row about
    the element itself counts, and only one the graph does not contradict
    (:func:`~katra.assertions.uncontradicted`, against ``model`` as
    the lanes read it, :func:`prepared_model`). So a flow's row never answers a
    question about an element, a scoped row answers nothing wider, and a row
    the graph contradicts is no statement. A row an answer wrote is not the
    sources'. A predicate that projects into an attribute is stated too where
    the attribute is not open (:func:`open_attribute`, which reads the rows
    that hold it open) and no answer wrote a row of it here. Any answer row counts
    here, not only one that makes the projected value: the question is whether
    the submitter already spoke to this fact, so a later answer may replace
    theirs.
    """
    answer_at = answers_of(catalog or AssertionCatalog())
    prepared = prepared_model(model, catalog)
    facts = (
        set()
        if catalog is None
        else {assertion_id(row) for row in uncontradicted(catalog, prepared)}
    )

    def states(element_id: str, predicate: PredicateName) -> bool:
        held = answer_at(element_id, predicate)
        if any(
            not row.scope and not writes_an_answer(row) and assertion_id(row) in facts
            for row in held.settled
        ):
            return True
        attribute = projected_attribute(predicate, element_id)
        answer_wrote = any(writes_an_answer(row) for row in held.rows)
        return (
            bool(attribute)
            and not answer_wrote
            and not open_attribute(prepared, element_id, attribute, catalog)
        )

    return states


def stated_capability(model: SystemModel, capability: str) -> str | None:
    """The state ``model`` gives the capability, or ``None`` where the
    capability is open: no statement names it, or the statements disagree.

    The answer check and a Control's fact both ask it, so a Control writes a
    capability exactly where an answer may.
    """
    known = model.capability_facts().get(capability)
    if known is None or known.state == UNKNOWN:
        return None
    return known.state


def prepared_model(model: SystemModel, catalog: AssertionCatalog | None) -> SystemModel:
    """The model with the catalog's projection applied, as the lanes read it.

    **The model every question reader asks :func:`open_attribute` of.** A
    paused job's checkpoint holds the model before ``prepare`` projects the
    catalog, so a fact the catalog states can still read ``unknown`` there.
    Asked of that model, the early list would offer the fact and the check
    would admit an answer that then supersedes what the sources stated. A
    report's model is projected already, and projecting it again changes
    nothing.
    """
    return model if catalog is None else prepared_view(model, catalog)[0]
