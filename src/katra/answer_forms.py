"""How a page takes an answer to one open fact: its Answer Form.

The early list, the report's list and the first-run app's correction rows all
build a question's form here, so a page offers what the admission check
accepts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, get_args

from katra.analysis import ControlAttribute
from katra.assertions import (
    ABSENT,
    REGISTRY,
    Predicate,
    element_subject,
    parse_predicate,
    writes_an_answer,
)
from katra.claims import UnknownKey
from katra.fact_answers import (
    MAX_DETAIL_CHARS,
    FactAnswer,
    answer_facets,
    answered_row,
    fact_kind,
    fact_line,
    key_ref,
)
from katra.graph_api import (
    SystemGraph,
    graph_element_nodes,
    graph_elements,
    graph_nodes,
)
from katra.model_size import max_length_of
from katra.parsing import member
from katra.question_kinds import QUESTION_KINDS, Facet, parse_question_kind
from katra.system_model import (
    EXCERPT_MAX_CHARS,
    ElementPrefix,
    attribute_max_chars,
    attribute_terms,
    element_prefix,
)

__all__ = [
    "CONTROL_SUGGESTIONS",
    "YES_NO",
    "AnswerForm",
    "ChoiceAttribute",
    "FormKind",
    "answer_choices",
    "answer_form",
    "answer_limit",
]


#: The attributes whose answers come from the registry or the model, and not
#: from their own annotation.
ChoiceAttribute = Literal["data_classification", "trust_zone"]

#: The answers an attribute takes, where they are not free text. Keyed by
#: attribute, so an attribute with a closed set it does not name here falls
#: back to its own annotation rather than to free text.
_ATTRIBUTE_CHOICES: Mapping[
    ChoiceAttribute, Callable[[SystemGraph], tuple[str, ...]]
] = MappingProxyType(
    {
        "data_classification": lambda graph: tuple(
            sorted(REGISTRY["data-classification"].terms)
        ),
        "trust_zone": lambda graph: graph_nodes(graph, "boundary"),
    }
)


def _attribute_choices(
    element_type: ElementPrefix, attribute: str, graph: SystemGraph
) -> tuple[str, ...] | None:
    """The values an answer to ``attribute`` of an element of ``element_type``
    may take, or ``None`` for free text."""
    special = member(attribute, _ATTRIBUTE_CHOICES)
    if special is None:
        return attribute_terms(element_type, attribute) or None
    return _ATTRIBUTE_CHOICES[special](graph)


def _element_type(graph: SystemGraph, element_id: str) -> ElementPrefix | None:
    """The element type of the element ``element_id``, or ``None`` where the
    model holds no such element."""
    return element_prefix(element_id) if element_id in graph_elements(graph) else None


def _reference_choices(predicate: Predicate, graph: SystemGraph) -> tuple[str, ...]:
    """The subjects that an answer to the reference ``predicate`` may name.

    They are the subjects of the catalog of the types that ``predicate`` refers
    to. Where no observation of a Source names one, they are the elements of
    the model of those types. An answer adds the subject that it names to the
    catalog, so a subject that only an answer names does not take the elements
    away.
    """
    named = tuple(
        subject.id
        for subject in graph.subject_nodes()
        if subject.type in predicate.refers_to
    )
    sourced = {
        subject_id
        for row in graph.observations()
        if not writes_an_answer(row)
        for subject_id in (row.subject, row.value)
    }
    if not sourced.isdisjoint(named):
        return named
    elements = tuple(
        element.id
        for element in graph_element_nodes(graph)
        if (subject := element_subject(element.id, element.label)) is not None
        and subject.type in predicate.refers_to
    )
    return elements or named


def answer_choices(key: UnknownKey, graph: SystemGraph) -> tuple[str, ...] | None:
    """The values an answer to this fact may take, or ``None`` for free text.

    The values are empty where the answer names a thing and ``graph`` holds
    none, such as a credential that no row names. Such a fact takes only the
    answer "I don't know".
    """
    ref = key_ref(key)
    if ref.kind == "capability":
        return YES_NO
    if ref.kind == "question":
        name = parse_question_kind(ref.question)
        yes_no = name is not None and QUESTION_KINDS[name].answer == "choice"
        return YES_NO if yes_no else None
    if ref.kind == "attribute":
        element_type = _element_type(graph, ref.element_id)
        if element_type is None:
            return None
        return _attribute_choices(element_type, ref.attribute, graph)
    if ref.kind == "assertion":
        row = answered_row(graph.observations(), ref.assertion)
        if row is None:
            return None
        registered = parse_predicate(row.predicate)
        if registered is None:
            return None
        predicate = REGISTRY[registered]
        if predicate.value == "term":
            return (*sorted(predicate.terms), ABSENT)
        if predicate.value == "reference":
            return _reference_choices(predicate, graph)
    return None


#: The answers a ``choice`` question kind takes.
YesNo = Literal["yes", "no"]
YES_NO: tuple[YesNo, ...] = get_args(YesNo)


#: Starting points for a control answered in free text: common mechanisms, so
#: a submitter can pick one and add what matters, such as how a key is rotated.
#: Keyed by every control attribute with no closed set, which
#: ``tests/test_questions.py`` derives from the element classes. The words come
#: from the corpus's signed models where they name one, and a suggestion is
#: never an answer until the submitter sends it.
# partial: an attribute with a closed set of values needs no suggestion
CONTROL_SUGGESTIONS: Mapping[ControlAttribute, tuple[str, ...]] = MappingProxyType(
    {
        "authentication": (
            "session cookie after a password login",
            "password and a second factor",
            "company SSO",
            "OAuth 2.0 bearer token",
            "API key in a header",
            "service account",
            "mutual TLS",
            "pre-shared key",
        ),
        "encryption_in_transit": (
            "HTTPS",
            "TLS 1.3",
            "TLS 1.2",
            "mutual TLS",
            "SSH transport",
            "VPN tunnel",
        ),
        "encryption_at_rest": (
            "provider-managed key",
            "customer-managed key (CMEK)",
            "full-disk encryption",
            "database transparent data encryption",
        ),
    }
)


#: How a page takes an answer: one of ``choices``; a control, where the
#: submitter says there is none, does not know, or names the mechanism in
#: text; parts given one by one; or free text.
FormKind = Literal["choice", "control", "facets", "text"]


@dataclass(frozen=True)
class AnswerForm:
    """How a page takes an answer to one open fact.

    A Fact Question, an Early Question and a correction row each carry the
    form of their fact, so a page offers what the admission check accepts.
    """

    kind: FormKind
    #: The answers it takes beside "I don't know". Empty where the kind is not
    #: ``choice``, and where the model holds nothing that the answer can name.
    choices: tuple[str, ...]
    #: Common mechanisms a ``control`` answer may start from.
    suggestions: tuple[str, ...]
    #: The parts a ``facets`` answer is given in.
    facets: tuple[Facet, ...]
    #: The longest answer it admits (:func:`answer_limit`).
    max_length: int

    def to_json(self) -> dict[str, object]:
        """The form as a page reads it, with the kind under ``form``."""
        return {
            "form": self.kind,
            "choices": list(self.choices),
            "suggestions": list(self.suggestions),
            "facets": [
                {"id": facet.id, "question": facet.question} for facet in self.facets
            ],
            "max_length": self.max_length,
        }


def answer_form(key: UnknownKey, graph: SystemGraph) -> AnswerForm:
    """How a page takes an answer to this fact."""
    choices = answer_choices(key, graph)
    facets = answer_facets(key)
    attribute = _suggested_attribute(key) if fact_kind(key) == "attribute" else None
    kind: FormKind
    if facets:
        kind = "facets"
    elif choices is not None:
        kind = "choice"
    elif attribute is not None:
        kind = "control"
    else:
        kind = "text"
    return AnswerForm(
        kind=kind,
        choices=choices or (),
        suggestions=() if attribute is None else CONTROL_SUGGESTIONS[attribute],
        facets=facets,
        max_length=answer_limit(key, graph),
    )


def _suggested_attribute(key: UnknownKey) -> ControlAttribute | None:
    """The attribute of :data:`CONTROL_SUGGESTIONS` this key names, or ``None``."""
    return member(key_ref(key).attribute, CONTROL_SUGGESTIONS)


def answer_limit(key: UnknownKey, graph: SystemGraph) -> int:
    """The longest answer this fact admits, in characters.

    A page's text box takes it, and :func:`~katra.fact_writes.check_fact_answers`
    refuses one character more. It is the least of three bounds: an answer's
    own, the line the answer writes into the answers Source, and an
    attribute's field on its element. The line keeps room for the longest
    detail, so an answer at the limit takes any detail beside it.

    A Control's fact names no element, so it cannot ask this. The Control
    document and the Controls page bound an attribute value at
    :data:`~katra.system_model.CONTROL_VALUE_MAX_CHARS`, the bound
    of the attribute's own field.
    """
    # Built with no check: only the length of its line is read.
    widest = FactAnswer.model_construct(
        key=key, value="x", detail="x" * MAX_DETAIL_CHARS
    )
    bounds = [
        max_length_of(FactAnswer, "value"),
        EXCERPT_MAX_CHARS - (len(fact_line(widest)) - 1),
    ]
    ref = key_ref(key)
    if fact_kind(key) == "attribute":
        element_type = _element_type(graph, ref.element_id)
        if element_type is not None:
            bounds.append(attribute_max_chars(element_type, ref.attribute))
    return min(bound for bound in bounds if bound is not None)
