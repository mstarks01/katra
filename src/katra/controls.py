"""Controls: an **Owner**'s durable records of the protections the owner's
systems already have (ADRs 0123, 0124 and 0127).

A Control is one row. The row holds the authored :class:`ControlDocument` as
JSON: the scope, the facts it states and the rows that name framework units.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import (
    Annotated,
    ClassVar,
    Literal,
    NamedTuple,
    Self,
    TypeVar,
    cast,
    get_args,
)

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from katra.characters import plain_name
from katra.claims import FrameworkName
from katra.fact_answers import (
    FactAnswer,
    control_answer_issue,
    key_ref,
    read_back,
)
from katra.fact_writes import answered_control
from katra.frameworks import check_unit
from katra.open_facts import attribute_words
from katra.question_kinds import QUESTION_KINDS, parse_question_kind
from katra.selection import resolve_names
from katra.sources import (
    MAX_LABEL_CHARS,
)
from katra.system_model import (
    CONTROL_VALUE_MAX_CHARS,
    ELEMENT_TYPE_NOUNS,
    ZONE_ATTRIBUTE,
    derive_node_id,
)

CONTROL_ID = r"^control-[0-9a-f]{32}$"
CONTROL_ID_PATTERN = re.compile(CONTROL_ID)

#: The most facts, rows and aliases one Control holds. Each bound is far over
#: what one protection states, and keeps one document small.
MAX_CONTROL_FACTS = 50
MAX_CONTROL_ROWS = 50
MAX_CONTROL_ALIASES = 20
#: The longest framework, unit or version of one Control row.
CONTROL_ROW_FIELD_MAX_CHARS = 32

#: The refusals of a Control over a count. The Controls page shows the same
#: sentences before it sends a save (``page_data``).
ALIASES_FULL = (
    f"A Control has at most {MAX_CONTROL_ALIASES} other names. Remove a name"
    " before you add another."
)
ROWS_FULL = (
    f"A Control covers at most {MAX_CONTROL_ROWS} rows. Remove a row before you"
    " add another."
)


def _at_most(most: int, words: str) -> BeforeValidator:
    """The refusal of a list of more than ``most`` items with the sentence
    ``words``, before the model reads an item."""

    def held(value: object) -> object:
        if isinstance(value, list | tuple) and len(value) > most:
            raise ValueError(words)
        return value

    return BeforeValidator(held)


#: What a Control protects: the whole application, one Trust Boundary by name,
#: or one Element of these types by name (ADR 0124). A flow is not a scope: its
#: identity is two endpoints and a label, so a name alone is not its ID.
ScopeType = Literal["application", "entity", "process", "store", "boundary"]


class ScopeWords(NamedTuple):
    """How the pages and the Markdown export name one scope type."""

    #: The article of the label, as in "A data store".
    article: str
    #: The noun that a sentence names one scope by, as in "the data store
    #: “Orders DB”" or "the whole application".
    noun: str

    @property
    def label(self) -> str:
        """The label that offers the type, as in "A data store"."""
        return f"{self.article} {self.noun}"


#: The words of each scope type. A scope type that is an element type takes
#: its noun from :data:`ELEMENT_TYPE_NOUNS`.
SCOPE_WORDS: Mapping[ScopeType, ScopeWords] = MappingProxyType(
    {
        "application": ScopeWords("The", "whole application"),
        "boundary": ScopeWords("A", ELEMENT_TYPE_NOUNS["boundary"]),
        "process": ScopeWords("A", ELEMENT_TYPE_NOUNS["process"]),
        "store": ScopeWords("A", ELEMENT_TYPE_NOUNS["store"]),
        "entity": ScopeWords("An", ELEMENT_TYPE_NOUNS["entity"]),
    }
)


#: The kinds of fact a Control writes: a subject or an assertion is a question
#: of one job, and a Capability says what the application does rather than
#: what protects it, so no Control writes one.
ControlFactKind = Literal["attribute", "question"]

#: The attributes a Control writes: each states a protection on a part. They
#: are the :data:`~katra.analysis.CONTROL_ATTRIBUTES` a scope holds,
#: less ``data_classification``, which describes the data and protects nothing.
#: ``authentication`` and ``encryption_in_transit`` sit on a flow, which is no
#: scope.
ProtectiveAttribute = Literal["encryption_at_rest", "exposure"]
PROTECTIVE_ATTRIBUTES: tuple[ProtectiveAttribute, ...] = get_args(ProtectiveAttribute)

#: The kinds of fact a Control of each scope writes (ADR 0125). A part takes
#: its protective attributes and the Question Kinds about it; the whole
#: application takes no fact. The document refuses another kind, and the
#: Controls page offers these.
SCOPE_FACT_KINDS: Mapping[ScopeType, frozenset[ControlFactKind]] = MappingProxyType(
    {
        "application": frozenset(),
        "entity": frozenset({"attribute", "question"}),
        "process": frozenset({"attribute", "question"}),
        "store": frozenset({"attribute", "question"}),
        "boundary": frozenset({"attribute", "question"}),
    }
)


@dataclass(frozen=True)
class AttributeStatement:
    """The protection a Control states with one protective attribute."""

    #: A short name of what the attribute covers, as the Controls page groups it.
    topic: str
    #: The protection, with no subject.
    statement: str
    #: The one value that states the protection, or ``None`` where the owner
    #: writes how the part does it.
    value: str | None


#: The statement of each protective attribute. An attribute that a part can
#: hold in a harmful value takes only its protective value.
ATTRIBUTE_STATEMENTS: Mapping[ProtectiveAttribute, AttributeStatement] = (
    MappingProxyType(
        {
            "encryption_at_rest": AttributeStatement(
                topic="Encryption at rest",
                statement="Encrypts its data at rest.",
                value=None,
            ),
            "exposure": AttributeStatement(
                topic="Reachability",
                statement="Only the internal network can reach it.",
                value="internal",
            ),
        }
    )
)


def states_a_protection(fact: FactAnswer) -> bool:
    """Whether ``fact`` gives the answer that makes it a protection.

    **The one rule of a protective answer.** An attribute takes its
    statement's value, or, where the owner writes how, a value that
    :func:`~katra.fact_writes.answered_control` reads as stated and
    that :func:`~katra.fact_answers.control_answer_issue` does not refuse. A
    ``choice`` kind takes the answer it protects on, and a ``facets`` kind
    takes, for each facet it names, the answer that facet protects on. A
    ``text`` kind states no protection, and neither does an answer that holds
    no part.
    """
    ref = key_ref(fact.key)
    if ref.kind == "attribute":
        statement = ATTRIBUTE_STATEMENTS.get(cast(ProtectiveAttribute, ref.attribute))
        if statement is None:
            return False
        if statement.value is not None:
            return fact.value == statement.value
        return (
            answered_control(fact.value).state == "stated"
            and control_answer_issue(fact.value) is None
        )
    name = parse_question_kind(ref.question)
    if name is None:
        return False
    kind = QUESTION_KINDS[name]
    if kind.answer == "choice":
        return fact.value == kind.protects
    if kind.answer == "facets" and fact.facets:
        protects = {facet.id: facet.protects for facet in kind.facets}
        return all(protects.get(id_) == answer for id_, answer in fact.facets.items())
    return False


_ELEMENT_REFUSAL = (
    "A Control states a protection: the questions about the element, "
    + " or ".join(f"its {attribute_words(name)}" for name in PROTECTIVE_ATTRIBUTES)
    + ". The description states the rest."
)

#: Why a document is refused for a fact it may not write, by scope.
SCOPE_FACT_REFUSALS: Mapping[ScopeType, str] = MappingProxyType(
    {
        "application": (
            "The whole application takes no fact. Name the units the Control"
            " covers, or choose the element that a fact is about."
        ),
        "entity": _ELEMENT_REFUSAL,
        "process": _ELEMENT_REFUSAL,
        "store": _ELEMENT_REFUSAL,
        "boundary": _ELEMENT_REFUSAL,
    }
)

_Name = Field(default="", max_length=MAX_LABEL_CHARS)


_T = TypeVar("_T")


def _repeated(values: Iterable[_T]) -> list[_T]:
    return [value for value, count in Counter(values).items() if count > 1]


class ControlScope(BaseModel):
    """What one Control protects, as the owner wrote it (ADR 0124)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: ScopeType
    name: str = _Name
    aliases: Annotated[
        list[str],
        Field(max_length=MAX_CONTROL_ALIASES),
        _at_most(MAX_CONTROL_ALIASES, ALIASES_FULL),
    ] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _plain_name(cls, value: str) -> str:
        return plain_name(value)

    @field_validator("aliases")
    @classmethod
    def _plain_aliases(cls, values: list[str]) -> list[str]:
        for value in values:
            if len(value) > MAX_LABEL_CHARS:
                raise ValueError(f"an alias is over {MAX_LABEL_CHARS} characters")
            plain_name(value)
        return values

    @model_validator(mode="after")
    def _one_shape(self) -> Self:
        if self.type == "application":
            if self.name or self.aliases:
                raise ValueError("The whole application takes no name and no alias.")
            return self
        if not self.name.strip():
            raise ValueError(
                "Name what the Control protects, or choose the whole application."
            )
        names = (self.name, *self.aliases)
        ids = []
        for name in names:
            try:
                ids.append(_scope_id(self.type, name))
            except ValueError:
                raise ValueError(f"“{name}” has no letter or digit.") from None
        for repeated in _repeated(ids):
            raise ValueError(
                f"The name “{names[ids.index(repeated)]}” appears twice in what the"
                " Control protects."
            )
        return self

    def name_id(self) -> str:
        """The element ID that the name gives, or ``""`` for the whole
        application."""
        return "" if self.type == "application" else _scope_id(self.type, self.name)

    def alias_ids(self) -> tuple[str, ...]:
        """The element ID that each alias gives, in the owner's order."""
        return tuple(_scope_id(self.type, alias) for alias in self.aliases)

    def element_ids(self) -> frozenset[str]:
        """The element ID that the name and each alias give, as a match reads
        them. Empty for the whole application."""
        if self.type == "application":
            return frozenset()
        return frozenset((self.name_id(), *self.alias_ids()))


def scope_phrase(scope: ControlScope) -> str:
    """The words that name ``scope`` in a sentence, as in "the data store
    “Orders DB”" or "the whole application". The pages and the Markdown
    export read this phrase."""
    noun = SCOPE_WORDS[scope.type].noun
    if scope.type == "application":
        return f"the {noun}"
    return f"the {noun} “{scope.name}”"


def _scope_id(scope_type: ScopeType, name: str) -> str:
    """The element ID that ``name`` gives an element of ``scope_type``.
    **The one deriver of a scope's IDs**, which a match compares with the
    model's element IDs."""
    return derive_node_id(scope_type, name)


class ControlRow(BaseModel):
    """One framework unit a Control covers, with the version of the package
    that offered it (ADR 0123). The scope supplies the element."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: A ``str`` and not a ``FrameworkName``: :func:`check_unit` names the
    #: refusal of a submission, and a row read back keeps a framework that a
    #: later build drops.
    framework: str = Field(max_length=CONTROL_ROW_FIELD_MAX_CHARS)
    unit: str = Field(max_length=CONTROL_ROW_FIELD_MAX_CHARS)
    version: str = Field(min_length=1, max_length=CONTROL_ROW_FIELD_MAX_CHARS)

    @model_validator(mode="after")
    def _a_carried_unit(self, info: ValidationInfo) -> Self:
        """Refuse a unit that the package does not carry. A row read back
        keeps its unit: a later catalog can drop it, and the offer at a
        submission compares the version. Under a :class:`RowOffer`, a row
        that the edited Control holds counts as read back, and each other row
        names a framework that the caller can run."""
        if read_back(info):
            return self
        offer = (info.context or {}).get(RowOffer.KEY)
        if isinstance(offer, RowOffer):
            if self in offer.held:
                return self
            # The refusal of a submission that names a framework that the
            # caller cannot run, whether the install carries it or not.
            resolve_names(offer.runnable, [self.framework])
        check_unit(self.framework, self.unit)
        return self


@dataclass(frozen=True)
class RowOffer:
    """What a row of a Control save may name (ADR 0148): a framework of
    ``runnable``, the frameworks that the caller can run, or a row of
    ``held``, the rows that the edited Control holds. A route that reads a
    save passes it to the validation of the body under :attr:`KEY`."""

    KEY: ClassVar[str] = "row_offer"

    runnable: tuple[FrameworkName, ...]
    held: frozenset[ControlRow]

    def context(self) -> dict[str, RowOffer]:
        """The validation context of a save under this offer."""
        return {self.KEY: self}


#: The facts and the rows of a Control, within their bounds.
ControlFactList = Annotated[list[FactAnswer], Field(max_length=MAX_CONTROL_FACTS)]
ControlRowList = Annotated[
    list[ControlRow],
    Field(max_length=MAX_CONTROL_ROWS),
    _at_most(MAX_CONTROL_ROWS, ROWS_FULL),
]


class ControlDocument(BaseModel):
    """What the owner authored: the document that a Control's row holds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=CONTROL_ID)
    name: str = Field(max_length=MAX_LABEL_CHARS)
    scope: ControlScope
    facts: ControlFactList
    rows: ControlRowList

    @field_validator("name")
    @classmethod
    def _a_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Give the Control a name.")
        return plain_name(value)

    @model_validator(mode="after")
    def _one_of_each(self) -> Self:
        if not self.facts and not self.rows:
            raise ValueError(
                "Add at least one fact or one row. A Control with neither changes"
                " nothing."
            )
        if any(key_ref(fact.key).element_id for fact in self.facts):
            raise ValueError("A fact of a Control names no element: the scope does.")
        refs = [key_ref(fact.key) for fact in self.facts]
        if ZONE_ATTRIBUTE in {ref.attribute for ref in refs}:
            raise ValueError(
                "A Control places no element, so it writes no trust_zone. Protect"
                " the trust boundary instead."
            )
        for ref in refs:
            if not ref.sound:
                raise ValueError("A fact names one fact, in one spelling.")
            protective = ref.kind != "attribute" or ref.attribute in (
                PROTECTIVE_ATTRIBUTES
            )
            if ref.kind not in SCOPE_FACT_KINDS[self.scope.type] or not protective:
                raise ValueError(SCOPE_FACT_REFUSALS[self.scope.type])
        for fact, ref in zip(self.facts, refs, strict=True):
            if fact.detail:
                raise ValueError("A fact of a Control takes no detail.")
            if ref.kind == "attribute" and len(fact.value) > CONTROL_VALUE_MAX_CHARS:
                raise ValueError(
                    f"The value of “{ref.attribute}” is longer than"
                    f" {CONTROL_VALUE_MAX_CHARS} characters, the most the element holds."
                )
            if not states_a_protection(fact):
                name = ref.attribute or ref.question
                raise ValueError(
                    f"A Control states only a protection. The answer to “{name}”"
                    " states none. Give the answer that states a protection."
                )
        for key in _repeated(fact.key for fact in self.facts):
            ref = key_ref(key)
            name = ref.attribute or ref.question
            raise ValueError(
                f"The fact “{name}” appears twice. One Control writes one value for"
                " one fact."
            )
        for _, unit in _repeated((row.framework, row.unit) for row in self.rows):
            raise ValueError(f"The row {unit} appears twice.")
        return self


class Control(BaseModel):
    """One Control as the store holds it: the owner, the time of the last
    save and the document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    owner_id: str
    updated_at: datetime
    document: ControlDocument

    @classmethod
    def create(cls, *, owner_id: str, document: ControlDocument) -> Self:
        """The record of a save of ``document`` now."""
        return cls(owner_id=owner_id, updated_at=datetime.now(UTC), document=document)


#: What one :meth:`~katra.jobs.WorkStore.add_control` call did.
#: ``name_in_use``, ``alias_in_use`` and ``over_limit`` refuse the save.
ControlAdmission = Literal["added", "name_in_use", "alias_in_use", "over_limit"]

#: What one :meth:`~katra.jobs.WorkStore.replace_control` call did.
#: ``absent`` where the owner holds no Control of the ID, and ``stale`` where
#: a save changed the Control after the caller read it.
ControlReplacement = Literal[
    "replaced", "absent", "stale", "name_in_use", "alias_in_use"
]


def names_another_scope(scope: ControlScope, other: ControlScope) -> bool:
    """Whether an alias of ``scope`` or of ``other`` names the other scope.

    **The one rule of an alias across Controls** (ADR 0124). Two scopes of
    one type with one name are one scope, and two Controls may share it. Two
    scopes of one type with two names must give no element ID in common, or a
    match by that ID would point to both.
    """
    if scope.type != other.type or scope.name_id() == other.name_id():
        return False
    return bool(scope.element_ids() & other.element_ids())


#: The most Controls a deployment can set (``resilience.toml``). A body list
#: of Controls takes it as its static bound.
MAX_CONTROLS_CEILING = 1000


@dataclass(frozen=True)
class ControlLimits:
    """The deployment's bounds on an owner's Controls (``resilience.toml``)."""

    max_controls: int
