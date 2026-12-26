"""How a page takes an answer to one open fact: its Answer Form.

The early list, the report's list and the first-run app's correction rows all
build a question's form here, so a page offers what the admission check
accepts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, get_args, get_origin

from pydantic import BaseModel

from katra.analysis import ControlAttribute
from katra.assertions import (
    ABSENT,
    REGISTRY,
    UNKNOWN,
    AssertionCatalog,
    parse_predicate,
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
from katra.graph_api import RecordGraph
from katra.parsing import member
from katra.question_kinds import QUESTION_KINDS, Facet, parse_question_kind
from katra.system_model import (
    CONTROL_FIELDS,
    EXCERPT_MAX_CHARS,
    ElementControl,
    SystemModel,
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
    "attribute_choices",
    "max_length_of",
]


def _closed(element_type: type[BaseModel], attribute: str) -> tuple[str, ...]:
    """A literal-typed attribute's legal values, except ``unknown``."""
    annotation = element_type.model_fields[attribute].annotation
    if get_origin(annotation) is not Literal:
        return ()
    return tuple(value for value in get_args(annotation) if value != UNKNOWN)


#: The attributes whose answers come from the registry or the model, and not
#: from their own annotation.
ChoiceAttribute = Literal["data_classification", "trust_zone"]

#: The answers an attribute takes, where they are not free text. Keyed by
#: attribute, so an attribute with a closed set it does not name here falls
#: back to its own annotation rather than to free text.
#: A model of ``None`` is no model yet, and a zone then takes no choice.
_ATTRIBUTE_CHOICES: Mapping[
    ChoiceAttribute, Callable[[SystemModel | None], tuple[str, ...]]
] = MappingProxyType(
    {
        "data_classification": lambda model: tuple(
            sorted(REGISTRY["data-classification"].terms)
        ),
        "trust_zone": lambda model: (
            ()
            if model is None
            else tuple(boundary.id for boundary in model.trust_boundaries)
        ),
    }
)


def attribute_choices(
    element_type: type[BaseModel], attribute: str, model: SystemModel | None
) -> tuple[str, ...]:
    """The values an answer to ``attribute`` of an element of ``element_type``
    may take, or empty for free text. ``model`` is ``None`` where the page
    has no model yet, as the Controls page has none."""
    special = member(attribute, _ATTRIBUTE_CHOICES)
    if special is None:
        return _closed(element_type, attribute)
    return _ATTRIBUTE_CHOICES[special](model)


def answer_choices(
    key: UnknownKey, model: SystemModel, catalog: AssertionCatalog | None
) -> tuple[str, ...]:
    """The values an answer to this fact may take, or empty for free text."""
    ref = key_ref(key)
    if ref.kind == "capability":
        return YES_NO
    if ref.kind == "question":
        name = parse_question_kind(ref.question)
        yes_no = name is not None and QUESTION_KINDS[name].answer == "choice"
        return YES_NO if yes_no else ()
    if ref.kind == "attribute":
        element = model.get(ref.element_id)
        if element is None:
            return ()
        return attribute_choices(type(element), ref.attribute, model)
    if ref.kind == "assertion" and catalog is not None:
        # The observations read the catalog alone, so the graph of the model as
        # given serves, whether or not the catalog is projected into it.
        observations = RecordGraph.of_projected(model, catalog).observations()
        row = answered_row(observations, ref.assertion)
        if row is None:
            return ()
        registered = parse_predicate(row.predicate)
        if registered is None:
            return ()
        predicate = REGISTRY[registered]
        if predicate.value == "term":
            return (*sorted(predicate.terms), ABSENT)
        if predicate.value == "reference":
            return tuple(
                subject.id
                for subject in catalog.subjects
                if subject.type in predicate.refers_to
            )
    return ()


#: The answers a ``choice`` question kind takes.
YesNo = Literal["yes", "no"]
YES_NO: tuple[YesNo, ...] = get_args(YesNo)


#: Starting points for a control answered in free text: common mechanisms, so
#: a submitter can pick one and add what matters, such as how a key is rotated.
#: Keyed by every control attribute with no closed set, which
#: ``tests/test_questions.py`` derives from the element classes. The words come
#: from the corpus's signed models where they name one, and a suggestion is
#: never an answer until the submitter sends it.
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
    #: The answers it takes, or empty where the kind is not ``choice``.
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


def answer_form(
    key: UnknownKey, model: SystemModel, catalog: AssertionCatalog | None
) -> AnswerForm:
    """How a page takes an answer to this fact."""
    choices = answer_choices(key, model, catalog)
    facets = answer_facets(key)
    attribute = _suggested_attribute(key) if fact_kind(key) == "attribute" else None
    kind: FormKind
    if facets:
        kind = "facets"
    elif choices:
        kind = "choice"
    elif attribute is not None:
        kind = "control"
    else:
        kind = "text"
    return AnswerForm(
        kind=kind,
        choices=choices,
        suggestions=() if attribute is None else CONTROL_SUGGESTIONS[attribute],
        facets=facets,
        max_length=answer_limit(key, model),
    )


def _suggested_attribute(key: UnknownKey) -> ControlAttribute | None:
    """The attribute of :data:`CONTROL_SUGGESTIONS` this key names, or ``None``."""
    return member(key_ref(key).attribute, CONTROL_SUGGESTIONS)


def answer_limit(key: UnknownKey, model: SystemModel) -> int:
    """The longest answer this fact admits, in characters.

    **The one reader of "how long may this answer be".** A page's text box
    takes it, and :func:`~katra.fact_writes.check_fact_answers`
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
    element = model.get(ref.element_id) if fact_kind(key) == "attribute" else None
    if element is not None and ref.attribute in type(element).model_fields:
        # A control field holds its words in an ElementControl's ``detail``.
        if ref.attribute in CONTROL_FIELDS:
            bounds.append(max_length_of(ElementControl, "detail"))
        else:
            bounds.append(max_length_of(type(element), ref.attribute))
    return min(bound for bound in bounds if bound is not None)


def max_length_of(model_class: type[BaseModel], field: str) -> int | None:
    """The field's ``max_length``, which pydantic keeps in its metadata."""
    metadata = model_class.model_fields[field].metadata
    return next(
        (bound.max_length for bound in metadata if hasattr(bound, "max_length")),
        None,
    )
