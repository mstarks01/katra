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
it, so it cannot drift from the verdicts it describes. Each reader here reads
the record of a job through the typed graph API (:mod:`katra.graph_api`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from katra.analysis import ControlAttribute
from katra.assertions import (
    REGISTRY,
    PredicateName,
    parse_predicate,
    projected_attribute,
    read_assertion_id,
    writes_an_answer,
)
from katra.capabilities import CAPABILITIES, parse_capability_key
from katra.claims import AttributeGround, Ground, UnknownRef
from katra.graph_api import (
    AttributeValue,
    GraphFlow,
    SystemGraph,
    graph_element_nodes,
    graph_flows,
)
from katra.parsing import table_entry
from katra.question_kinds import QUESTION_KINDS, parse_question_kind
from katra.system_model import (
    ELEMENT_TYPE_NOUNS,
    UNKNOWN,
    ZONE_ATTRIBUTE,
    assumable_attribute_names,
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


def element_names(graph: SystemGraph) -> Mapping[str, str]:
    """Each element's display name; a flow reads as its two endpoints.

    Read by :mod:`katra.questions` too, so a question and its open
    fact name an element alike.
    """
    names = {node.id: node.label for node in graph_element_nodes(graph)}
    for flow in graph_flows(graph):
        source = names.get(flow.source, flow.source)
        destination = names.get(flow.destination, flow.destination)
        names[flow.id] = f"{source} → {destination}"
    return names


def _flow(element_id: str, graph: SystemGraph | None) -> GraphFlow | None:
    """The Data Flow of ``graph`` whose Element ID is ``element_id``, or ``None``."""
    flows = () if graph is None else graph_flows(graph)
    return next((flow for flow in flows if flow.id == element_id), None)


#: How a reader sees each attribute state the evidence catalog offers.
_GROUND_STATE: dict[AttributeGround, str] = {
    "unknown-attribute": "unstated",
    "absent-attribute": "stated absent",
}


def reference_labels(graph: SystemGraph) -> Mapping[str, str]:
    """A display label for each element ID, each evidence reference, and each
    other name a model writes in backticks.

    The references are the keys of the Evidence Catalog
    (:meth:`~katra.graph_api.SystemGraph.evidence`), whose writer is the one
    writer of their spelling, so a page that looks a cited reference up here
    never parses one. An attribute reads as ``element: attribute, state`` and a
    crossing as ``flow crosses a trust boundary``. An open assertion row reads
    as the question it asks (:func:`assertion_label`), and a stated one as its
    subject, the predicate's meaning and its value.

    A model also writes an attribute, an asset tag, ``element.attribute`` and
    ``attribute: value`` in backticks. Each of these gets its words too, for
    each element and value in the model, so the page parses none of them.
    """
    names = element_names(graph)
    labels = dict(names)
    labels.update(ASSET_WORDS)
    labels.update({name: attribute_words(name) for name in assumable_attribute_names()})
    for node in graph_element_nodes(graph):
        for name in graph.attribute_names(node.id):
            words = attribute_words(name)
            labels[f"{node.id}.{name}"] = f"{names[node.id]}: {words}"
            value = graph.attribute(node.id, name).value
            labels[f"{name}: {value}"] = f"{words}: {value}"
    for ref, ground in graph.evidence().items():
        if ground.kind in _GROUND_STATE:
            where = names.get(ground.element_id, ground.element_id)
            attribute = attribute_words(ground.attribute)
            held = _held_open_value(ground, graph)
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
            labels[ref] = assertion_label(ref, names, graph)
        elif ground.kind == "assertion":
            labels[ref] = _assertion_statement(ref, names, graph)
    return labels


def _held_open_value(ground: Ground, graph: SystemGraph) -> str | None:
    """The value that an ``unknown-attribute`` entry's field still states in
    ``graph``, or ``None`` for any other entry and for a field that reads
    unverified, as :func:`~katra.evidence.held_value` reads it from a model.
    ``tests/test_open_facts.py`` holds the two readers against each other."""
    if ground.kind != "unknown-attribute":
        return None
    found = graph.attribute(ground.element_id, ground.attribute)
    return None if found.reading == "unverified" else found.value


def _assertion_statement(
    identity: str, names: Mapping[str, str], graph: SystemGraph
) -> str:
    """A stated assertion row as words: its subject, its meaning and its value
    (:func:`value_label`). The first observation of the assertion ID gives
    them, and each observation of one ID has one subject, predicate and
    value."""
    subjects = subject_labels(graph)
    row = graph.observations(identity)[0]
    predicate = table_entry(REGISTRY, row.predicate)
    subject = subjects.get(row.subject) or names.get(row.subject, row.subject)
    value = value_label(row.predicate, row.value, names, subjects)
    return f"{subject}: {predicate.meaning} \u2014 {value}"


def subject_labels(graph: SystemGraph) -> dict[str, str]:
    """Each catalog subject of ``graph``, by its ID, as its label."""
    return {node.id: node.label for node in graph.subject_nodes()}


def value_label(
    predicate: str, value: str, names: Mapping[str, str], subjects: Mapping[str, str]
) -> str:
    """A row's value of ``predicate`` as words. A reference value names a
    subject, so it reads as that subject's label in ``subjects``, or as the
    element's name in ``names``; any other value reads as itself. A stated
    row's words and the lines of a conflict between Sources both read it."""
    if table_entry(REGISTRY, predicate).value != "reference":
        return value
    return subjects.get(value) or names.get(value, value)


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


def flow_words(flow: GraphFlow, names: Mapping[str, str]) -> str:
    """How a **Data Flow** reads as a place: the connection its source initiates.

    The one wording of a flow as a place; :func:`place_words` calls this.
    The direction is the flow's own (``GLOSSARY.md``): the source starts the
    connection.
    """
    source = names.get(flow.source, flow.source)
    destination = names.get(flow.destination, flow.destination)
    return f"the connection initiated by {source} to {destination}"


def place_words(
    element_id: str, names: Mapping[str, str], graph: SystemGraph | None
) -> str:
    """How one element reads as a place: a flow as its connection
    (:func:`flow_words`), and any other element by its name.

    The one wording of an element as a place; every label that names one
    calls this.
    """
    flow = _flow(element_id, graph)
    if flow is not None:
        return flow_words(flow, names)
    return names.get(element_id, element_id)


def places_words(
    element_ids: Sequence[str], names: Mapping[str, str], graph: SystemGraph | None
) -> str:
    """How elements read as one place, in their order: each as
    :func:`place_words` words it, joined as "A and B" or "A, B and C"."""
    words = [place_words(element_id, names, graph) for element_id in element_ids]
    if len(words) < 2:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


def assertion_label(
    identity: str, names: Mapping[str, str], graph: SystemGraph | None
) -> str:
    """The question an assertion reference asks, worded from the observations.

    The label is the predicate's question about the subject's label, with the
    scope after it. It reads only the predicate, the subject and the scope, so
    each observation that shares these three parts gives one label, whatever
    its value. The first such observation in record order, a superseded one
    too, gives the label. A reference that no observation holds gets
    :data:`UNWORDED_ASSERTION`, never the reference itself.
    """
    asked = read_assertion_id(identity)
    if graph is None or asked is None:
        return UNWORDED_ASSERTION
    subjects = subject_labels(graph)
    for entry in graph.observations():
        name = parse_predicate(entry.predicate)
        if name is None:
            continue
        if (entry.predicate, entry.subject, entry.scope_key) != asked[:3]:
            continue
        subject = subjects.get(entry.subject) or names.get(entry.subject, entry.subject)
        question = REGISTRY[name].question.format(subject=subject)
        if not entry.scope:
            return question
        scope = "; ".join(f"{kind}: {value}" for kind, value in entry.scope)
        return f"{question} ({scope})"
    return UNWORDED_ASSERTION


def label_of(
    ref: UnknownRef, names: Mapping[str, str], graph: SystemGraph | None = None
) -> str:
    """What a reader sees for one open fact: the question it asks.

    Every surface words a fact through this, so the form page, the report page
    and a refusal ask it alike. It reads the kind through
    :attr:`~katra.claims.UnknownRef.kind`. An assertion is worded
    from the observations of ``graph`` (:func:`assertion_label`).
    """
    where = place_words(ref.element_id, names, graph)
    flow = _flow(ref.element_id, graph)
    if flow is not None:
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
            return assertion_label(ref.assertion, names, graph)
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


def gaps(graph: SystemGraph) -> tuple[Gap, ...]:
    """Every attribute the model leaves open, on the most elements first.

    Read from the ``unknown-attribute`` entries of the Evidence Catalog
    (:meth:`~katra.graph_api.SystemGraph.evidence`), the one reader of which
    attributes a model leaves open. The catalog reads the observations of the
    job, so a field that hides its qualification is a gap too. Each element
    carries the key of its open fact, so a page can link it to the question
    that asks it.
    """
    unstated: dict[str, list[str]] = defaultdict(list)
    for ground in graph.evidence().values():
        if ground.kind == "unknown-attribute":
            unstated[ground.attribute].append(ground.element_id)
    order = sorted(
        unstated, key=lambda attribute: (-len(unstated[attribute]), attribute)
    )
    return tuple(Gap(attribute, tuple(unstated[attribute])) for attribute in order)


def open_attribute(graph: SystemGraph, element_id: str, attribute: str) -> bool:
    """True where this attribute is a fact the model leaves open.

    **The one reader of "may this attribute be asked, and answered".** Open is
    an effective value that reads ``unverified``, a zone that an Assumption
    names (:meth:`~katra.graph_api.SystemGraph.assumed_zones`), or an
    attribute that the observations hold open
    (:meth:`~katra.graph_api.SystemGraph.held_open_attributes`), whose value
    the evidence catalog does not offer as a fact. An element that ``graph``
    does not hold has no open attribute. The early list, the report list, the
    answer check, a Control's fact and :func:`source_states` all ask it.
    """
    try:
        found: AttributeValue | None = graph.attribute(element_id, attribute)
    except KeyError:
        return False
    except TypeError:
        # ``assets`` holds a list, which is never open by this rule.
        found = None
    unverified = found is not None and found.reading == "unverified"
    assumed = attribute == ZONE_ATTRIBUTE and element_id in graph.assumed_zones()
    held_open = (element_id, attribute) in graph.held_open_attributes()
    return unverified or assumed or held_open


def fact_routes(graph: SystemGraph) -> Mapping[str, UnknownRef]:
    """The fact each open row a finding may name is asked as, by row identity.

    A row the model contradicts (:meth:`~katra.graph_api.SystemGraph.contradicted`)
    or another row disputes (:attr:`~katra.graph_api.Observation.disputed`)
    states a value, so its own identity names no row an answer could write
    over. Where an unscoped row reaches a graph field, the question is that
    attribute's, and the attribute path writes the answer; every other
    unscoped row that reaches the same attribute, an unknown row among them,
    asks that one fact too. So does every unscoped row at an attribute the
    rows hold open (:meth:`~katra.graph_api.SystemGraph.held_open_attributes`),
    or at an attribute the model leaves open where an unscoped unknown row
    reaches it. Each such attribute takes an answer as an attribute
    (:func:`open_attribute`). Where a row reaches no field, or states a
    narrower scope than the attribute, the question is its place's
    (:attr:`~katra.graph_api.Observation.place`), which names the answer's row
    in every later run too (the maintainer's ruling of 2026-11-18 on #2270).

    The rows are the observations of ``graph``. A disputed observation is
    never superseded, so the first step reads no superseded row, and the
    other steps read each observation, a superseded one too. The routes are
    keyed by assertion ID: the observations of one ID share their subject,
    their predicate and their scope, so they take one route. The attribute is
    the one that the original predicate of the row projects into, so the rows
    of two predicates behind one attribute take the route of that attribute.
    ``graph`` reads the model as the lanes read it
    (:meth:`~katra.graph_api.RecordGraph.of_extracted`).
    """
    routes: dict[str, UnknownRef] = {}
    fields = set(graph.held_open_attributes())
    observations = graph.observations()
    for row in observations:
        if not row.disputed:
            continue
        if row.attribute and not row.scope:
            fields.add((row.subject, row.attribute))
        else:
            routes[row.id] = UnknownRef(assertion=row.place)
    # An unknown row at a field the model leaves open asks that field's one
    # fact, as a finding on the field does (#2307 A1).
    fields.update(
        (entry.subject, entry.attribute)
        for entry in observations
        if entry.value == UNKNOWN
        and not entry.scope
        and entry.attribute
        and open_attribute(graph, entry.subject, entry.attribute)
    )
    for entry in observations:
        if (
            entry.attribute
            and not entry.scope
            and (entry.subject, entry.attribute) in fields
        ):
            routes[entry.id] = UnknownRef(
                element_id=entry.subject, attribute=entry.attribute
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


def source_states(graph: SystemGraph) -> Callable[[str, PredicateName], bool]:
    """Whether the sources settle a predicate about an element (ADR 0117).

    Returns the check for ``graph``, which reads the model as the lanes read
    it (:meth:`~katra.graph_api.RecordGraph.of_extracted`). The graph reads
    the projected model and the observations of each fact once, so a writer
    that asks it of every part of every answer projects the model once.

    **The subject rule.** The writer of an answer's rows asks it, and so does
    the tripwire that measures stated parts. Only a settled, unscoped
    observation about the element itself counts, and only one the model does
    not contradict (:meth:`~katra.graph_api.SystemGraph.contradicted`). So a
    flow's row never answers a question about an element, a scoped row
    answers nothing wider, and a row the model contradicts is no statement.
    A row an answer wrote is not the sources'. A superseded row is in no fact
    (:meth:`~katra.graph_api.SystemGraph.facts`), so it counts for nothing. A
    predicate that projects into an attribute is stated too where the
    attribute is not open (:func:`open_attribute`, which reads the rows that
    hold it open) and no answer wrote a row of it here. Any answer row counts
    here, not only one that makes the projected value: the question is
    whether the submitter already spoke to this fact, so a later answer may
    replace theirs.
    """

    contradicted = graph.contradicted()

    def states(element_id: str, predicate: PredicateName) -> bool:
        held = graph.facts(element_id, predicate)
        if any(
            not row.scope and not writes_an_answer(row) and row.id not in contradicted
            for row in held.settled
        ):
            return True
        attribute = projected_attribute(predicate, element_id)
        answer_wrote = any(writes_an_answer(row) for row in held.observations)
        return (
            bool(attribute)
            and not answer_wrote
            and not open_attribute(graph, element_id, attribute)
        )

    return states


def stated_capability(graph: SystemGraph, capability: str) -> str | None:
    """The state ``graph`` gives the capability, or ``None`` where the
    capability is open: no statement names it, or the statements disagree.

    The answer check and a Control's fact both ask it, so a Control writes a
    capability exactly where an answer may.
    """
    state = graph.capability_states().get(capability)
    return None if state is None or state == UNKNOWN else state
