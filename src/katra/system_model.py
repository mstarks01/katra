"""Canonical System Model: the extraction agent's output, every downstream agent's
input.

Terminology for this schema lives in GLOSSARY.md.

The five element types are the classic DFD-based STRIDE-per-element taxonomy.
Free-form security-relevant attributes accept the sentinel value ``"unknown"``,
meaning the input neither stated nor allowed inference of the fact. The three
control fields hold a :class:`ElementControl`, whose ``state`` is ``stated``,
``absent`` or ``unknown``; category agents treat an unknown control as
unverified, never as present or absent. Inferred
values are recorded in the attribute *and* in the top-level ``assumptions``
list — never as silent guesses.

Boundary crossings are derived, never extracted: a Data Flow crosses a trust
boundary iff its endpoints' zones differ.

The top-level ``capabilities`` list holds what the answers, the model's closed
fields and the capability reader state about the whole application, such as
whether it uses OAuth, each with the quote that states it and its ``origin``.
A capability nothing states has no entry, and a reader takes it as unknown.
"""

from __future__ import annotations

import copy
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Any, ClassVar, Final, Literal, Self, get_args, get_origin

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationInfo,
    model_validator,
)

from katra.capabilities import (
    CAPABILITIES,
    CapabilityFact,
    Presence,
    StatedPresence,
)
from katra.model_size import (
    ATTRIBUTE_VALUE_MAX_CHARS,
    DATA_DESCRIPTION_MAX_CHARS,
    NAME_MAX_CHARS,
    max_length_of,
)
from katra.parsing import leading_word, member
from katra.references import canonical
from katra.sources import MAX_LABEL_CHARS, check_answer_quotes

UNKNOWN: Final = "unknown"

#: The word that says a control is **not there**, where a value holds a
#: control as text: an archived control field (:func:`control_from_text`),
#: the rendered text of a :class:`ElementControl` (:func:`control_text`), and an
#: assertion row's graph spelling.
ABSENT_WORD = "none"

#: The attribute a :class:`ZonedElement` carries its zone in, and the one an
#: :class:`Assumption` names when extraction placed that element itself. Named
#: rather than spelled at each site because two readers of one attribute name
#: is two chances to spell it differently.
ZONE_ATTRIBUTE = "trust_zone"

#: The names an :class:`Assumption` may carry beside an attribute: the
#: element type, which is no attribute and holds no value. An entry that names
#: it records that Sources give the element different types. The gate of a
#: confirmed reading reads it (:func:`~katra.validation.validate`). A closed set
#: of its own, so the fields that name an attribute and nothing else, such as a
#: ``Ground``, do not list it.
ElementTypeAttribute = Literal["element_type"]

#: The one value of :data:`ElementTypeAttribute`.
ELEMENT_TYPE_ATTRIBUTE: ElementTypeAttribute = "element_type"

# Controlled asset vocabulary. The validity gate refuses a tag outside it
# (see katra.validation).
#
# **Every tag names something an element holds.** An Asset is what an attacker
# acts on, and each of these is a class of data a source can state. What a
# failure would *cost* is not one: reputation loss is what the business suffers
# because an attacker acted, and whether a component being down matters is a
# judgement about the business rather than a fact about the system. Those
# belong to the person reading the report (#877).
AssetTag = Literal[
    "credentials",
    "pii",
    "financial",
    "health",
    "secrets",
    "business-critical-data",
]
CORE_ASSET_TAGS: frozenset[AssetTag] = frozenset(get_args(AssetTag))

#: The fields of one quote as a model writes it on an element, and as a
#: capability statement holds it: its text, where it came from, and who spoke
#: it. An element of the System Model holds its quotes as ``citations``
#: (:class:`Citation`), and :func:`cited_element` maps the three fields into one.
ElementSourceField = Literal["source_excerpt", "source_label", "source_speaker"]

#: The three quote fields, in the order a model writes them.
QUOTE_FIELDS: tuple[ElementSourceField, ...] = get_args(ElementSourceField)

#: The field of an element that holds its citations.
CitationsField = Literal["citations"]
CITATIONS_FIELD: CitationsField = "citations"

#: Each field that holds a quote: an element's ``citations``, and the three
#: quote fields of a model's answer and of a capability statement.
SourceField = Literal[ElementSourceField, CitationsField]


#: The spellings of "no tag" that :func:`normalize_element_ids` drops from a
#: model's ``assets``, compared stripped and lower-cased. The prompt tells the
#: model to leave the list empty where no tag applies; a model that writes the
#: absence as a word instead has said the same thing.
NO_ASSET_TAG: frozenset[str] = frozenset({"", UNKNOWN})


def assets_field() -> Any:
    """The ``assets`` field, with :data:`CORE_ASSET_TAGS` stated to the provider.

    The enum sits in the schema and not in a validator, so a tag outside the
    set still reaches the gate as ``illegal-asset-tag`` on its element.
    """
    return Field(
        default_factory=list,
        max_length=len(CORE_ASSET_TAGS) * 4,
        json_schema_extra={
            "items": {"type": "string", "enum": [*sorted(CORE_ASSET_TAGS)]}
        },
    )


_NON_SLUG_CHARS_RE = re.compile(r"[^a-z0-9]+")

#: The apostrophes a writer types, elided rather than separated on.
#:
#: **An apostrophe sits inside a word, so it is not a word boundary.** Every
#: other non-slug character runs words together — a slash, a comma, a space —
#: and becomes one separator. An apostrophe does the opposite: treating it as a
#: separator cuts one word in two and leaves a segment that is not a word, so
#: "the calling team's users" slugged to ``calling-team-s-users`` with a stray
#: ``s``. Live extractions wrote that shape, and one signed reference subject
#: carried it.
#:
#: Both spellings, because a person types either and a model emits either: the
#: typewriter apostrophe and the typographic one. Nothing else is elided — a
#: backtick and a prime are not apostrophes in a name, and reading them as one
#: would run two words together instead.
_APOSTROPHES_RE = re.compile("['\u2019]")


#: An element ID's two halves, named so the ID pattern, the flow encoding and
#: the flow decoder read one spelling of each. A prefix is an element class's
#: ``id_prefix``; a slug is what :func:`normalize_name` produces.
_ID_PREFIX = r"[a-z_]+"
_ID_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"

#: A non-flow element ID: ``<prefix>:<slug>``, and exactly one colon.
_PLAIN_ID = rf"{_ID_PREFIX}:{_ID_SLUG}"

#: The same shape, compiled for a reader outside this module that has to check
#: an ID it did not build, such as a submitter's link answer.
PLAIN_ID_RE = re.compile(_PLAIN_ID)

#: The character that separates a **Data Flow** ID's three parts.
#:
#: Picked against the ID alphabet rather than for how it reads. A part is a
#: prefix drawn from ``[a-z_]`` and a slug drawn from ``[a-z0-9-]``, so a colon
#: and a hyphen both occur *inside* a part and neither can delimit one — which
#: is what made version 1's ``-to-`` undecodable. ``>`` occurs in no part, so
#: splitting on it yields exactly three fields, and :func:`parse_flow_id` is
#: the decoder that holds the round trip.
#:
#: It is also inert where a flow ID is read. Every ID this service renders into
#: a prompt goes inside a backtick span or inside a JSON fence
#: (:func:`~katra.preparation.render_model`), and ``>`` closes neither.
FLOW_DELIMITER = ">"

#: Version 2's shape: ``flow:<source id><d><destination id><d><label slug>``,
#: with ``<d>`` the delimiter above.
_FLOW_ID_V2 = rf"flow:{_PLAIN_ID}{FLOW_DELIMITER}{_PLAIN_ID}{FLOW_DELIMITER}{_ID_SLUG}"

#: Version 1's shape: ``flow:<slug>-to-<slug>:<slug>``, the endpoints' type
#: prefixes dropped.
#:
#: Still part of the schema's bound because archived emissions and archived
#: reports hold it and are read back — ``evals.harness.stability`` and
#: ``evals.harness.extraction_losses`` both parse an archived system model
#: through this schema. **The pattern is a bound, not the rule.** Which shape a
#: live extraction may carry is decided by the gate's ``id-mismatch`` rule
#: against :func:`derive_element_id`, which writes :data:`FLOW_ID_VERSION` and
#: nothing else.
_FLOW_ID_V1 = rf"flow:{_ID_SLUG}:{_ID_SLUG}"


def normalize_name(name: str) -> str:
    """Normalize a human-readable name into the slug used inside element IDs.

    Two passes, and the order is the rule: an apostrophe is **elided** and
    every other non-slug character **separates**. So "the team's account"
    becomes ``the-teams-account`` rather than ``the-team-s-account``, and a
    slug carries no segment that is not a word.
    """
    lowered = _APOSTROPHES_RE.sub("", name.lower())
    slug = _NON_SLUG_CHARS_RE.sub("-", lowered).strip("-")
    if not slug:
        raise ValueError(f"name {name!r} normalizes to an empty slug")
    return slug


def slug_or_none(name: str) -> str | None:
    """``name`` as :func:`normalize_name` spells it, or ``None`` for a name
    with no slug, which no ID can name. The gate compares names by it."""
    try:
        return normalize_name(name)
    except ValueError:
        return None


def make_element_id(prefix: str, name: str) -> str:
    """Build the deterministic typed-slug ID for a non-flow element."""
    return f"{prefix}:{normalize_name(name)}"


class FlowIdError(ValueError):
    """A flow ID cannot be decoded under the version it was asked for."""


@dataclass(frozen=True)
class FlowParts:
    """The three parts a flow ID is built from, as a decoder recovers them.

    What ``source`` and ``destination`` hold is the version's own business:
    version 2 recovers full **Element ID**s, version 1 recovers bare name slugs
    because its derivation dropped the type prefix. That is why a lift of an
    old ID reads the graph rather than the recorded ID (ADR 0037 rule 5), and
    why :func:`flow_label` is the only part a version-blind caller asks for.
    """

    source: str
    destination: str
    label: str


#: A flow identity version that :data:`FLOW_ID_RULES` declares.
FlowIdVersion = Literal[1, 2]


@dataclass(frozen=True)
class FlowIdRule:
    """One version of the flow identity: its shape, its builder and its decoder.

    All three in one entry, because a version recorded without its decoder is
    not compatibility (ADR 0037 rule 4). Every version stays computable, and
    :data:`FLOW_ID_RULES` is the table a reader of a versioned artifact looks
    its rule up in — and the table :data:`ELEMENT_ID` and
    :func:`flow_id_version` are both built from, so a version added here is
    admitted by the schema and recognised by the shape reader on the same line.
    """

    version: FlowIdVersion
    #: The unanchored regular expression one ID of this version matches.
    pattern: str
    build: Callable[[str, str, str], str]
    parse: Callable[[str], FlowParts]


def _build_v1(source_id: str, destination_id: str, label: str) -> str:
    """Version 1: ``flow:<source slug>-to-<destination slug>:<label slug>``."""
    source_slug = source_id.split(":", 1)[-1]
    destination_slug = destination_id.split(":", 1)[-1]
    return f"flow:{source_slug}-to-{destination_slug}:{normalize_name(label)}"


def _parse_v1(flow_id: str) -> FlowParts:
    """Version 1's decoder, which recovers slugs and often cannot decide at all.

    ``-to-`` is drawn from the slug alphabet, so it occurs inside an endpoint's
    own slug as readily as between two of them: ``flow:a-to-b-to-c:read`` is
    three legal splits and this raises on it. That is the defect ADR 0037 fixes,
    stated as a property of the rule rather than as a comment — and it is why
    rule 5 builds the lift table from the graph.
    """
    body, _, label = _flow_body(flow_id, 1).rpartition(":")
    if not body or not label:
        raise FlowIdError(f"{flow_id!r} carries no version 1 label")
    halves = body.split("-to-")
    if len(halves) != 2:
        raise FlowIdError(
            f"{flow_id!r} splits {len(halves)} ways on version 1's '-to-';"
            " a version 1 ID whose endpoint slugs carry the separator names no"
            " pair of endpoints, which is why a lift reads the graph"
        )
    return FlowParts(source=halves[0], destination=halves[1], label=label)


def _build_v2(source_id: str, destination_id: str, label: str) -> str:
    """Version 2: the typed endpoint IDs and the label under :data:`FLOW_DELIMITER`."""
    return FLOW_DELIMITER.join(
        (f"flow:{source_id}", destination_id, normalize_name(label))
    )


def _parse_v2(flow_id: str) -> FlowParts:
    """Version 2's decoder. Three fields, because the delimiter is in no part."""
    fields = _flow_body(flow_id, 2).split(FLOW_DELIMITER)
    if len(fields) != 3:
        raise FlowIdError(
            f"{flow_id!r} splits into {len(fields)} fields on"
            f" {FLOW_DELIMITER!r}; a version 2 flow ID carries exactly three"
        )
    source, destination, label = fields
    return FlowParts(source=source, destination=destination, label=label)


def _flow_body(flow_id: str, version: int) -> str:
    """Everything after the ``flow:`` prefix, or raise naming the version."""
    if not flow_id.startswith("flow:"):
        raise FlowIdError(
            f"{flow_id!r} is not a flow ID; version {version}'s decoder reads"
            " an ID carrying the 'flow:' prefix"
        )
    return flow_id[len("flow:") :]


#: Every flow identity version this service can write or read, keyed by version.
#:
#: **Keyed, never branched.** A reader of a versioned artifact looks its rule up
#: here and gets both halves, so a version cannot be recorded without the
#: decoder that reads it. A version missing from this table raises rather than
#: falling back on the current rule, which would decode an old ID under a rule
#: it was never written by and return parts nobody wrote.
FLOW_ID_RULES: Mapping[int, FlowIdRule] = MappingProxyType(
    {
        1: FlowIdRule(1, _FLOW_ID_V1, _build_v1, _parse_v1),
        2: FlowIdRule(2, _FLOW_ID_V2, _build_v2, _parse_v2),
    }
)

#: Each version's shape, anchored: what :func:`parse_flow_id` holds an ID to
#: before it decodes, and what :func:`flow_id_version` asks to find out which
#: rule wrote one.
_FLOW_ID_SHAPES: Mapping[FlowIdVersion, re.Pattern[str]] = MappingProxyType(
    {rule.version: re.compile(rf"^{rule.pattern}$") for rule in FLOW_ID_RULES.values()}
)

#: The version this service writes. Version 1 omits the endpoints' type
#: prefixes, so an entity and a process sharing one name derived one flow ID
#: (#989); version 2 encodes both endpoints' full IDs. Bumping it is a schema
#: change: the corpus moves to the new version in the same change, and
#: ``evals/harness/flow_ids.py`` lifts an archived artifact's old IDs.
FLOW_ID_VERSION = 2


def flow_id_rule(version: int) -> FlowIdRule:
    """The rule that version writes and reads, or raise naming the table."""
    try:
        return FLOW_ID_RULES[version]
    except KeyError:
        raise FlowIdError(
            f"no flow identity rule is declared for version {version!r};"
            " add it to FLOW_ID_RULES with both its builder and its decoder"
        ) from None


def make_flow_id(
    source_id: str, destination_id: str, label: str, version: int = FLOW_ID_VERSION
) -> str:
    """Build the deterministic ID for a Data Flow under one identity version.

    ``source_id`` and ``destination_id`` are the endpoints' element IDs. Under
    the current version both are carried whole, prefix included, so two legal
    elements of different types sharing one name derive two flows.
    """
    return flow_id_rule(version).build(source_id, destination_id, label)


def parse_flow_id(flow_id: str, version: int) -> FlowParts:
    """Decode a flow ID back into the three parts it was built from.

    The round trip against :func:`make_flow_id` is what makes the encoding
    unambiguous rather than merely readable, and ``tests/test_system_model.py``
    holds it over every version in :data:`FLOW_ID_RULES`.

    The ID is held to the version's shape before it is split, so a string that
    is not an ID of that version raises rather than decoding into three fields
    nobody wrote. Splitting alone would accept ``flow:a>b>c``, whose halves are
    not element IDs, and hand a caller parts that name nothing.
    """
    rule = flow_id_rule(version)
    if not _FLOW_ID_SHAPES[rule.version].match(flow_id):
        raise FlowIdError(
            f"{flow_id!r} is not a version {version} flow ID; that version"
            f" writes {rule.pattern}"
        )
    return rule.parse(flow_id)


def flow_id_version(flow_id: str) -> int:
    """Which version's rule wrote one flow ID, decided by its shape.

    Sound because the shapes are disjoint **by construction** rather than by
    inspection: :data:`FLOW_DELIMITER` is outside the alphabet every part is
    drawn from, so a version 2 ID carries a character no version 1 ID can and
    no string is legal under both. Two matches or none raises, which is what
    keeps that property a check rather than an assumption.

    This is how a *single* ID is read. A *graph* is read by
    ``flow_id_version_of_graph`` in ``evals/harness/flow_ids.py``, which raises
    on a graph that holds both shapes rather than read half of it.
    """
    matched = [
        version for version, shape in _FLOW_ID_SHAPES.items() if shape.match(flow_id)
    ]
    if len(matched) != 1:
        raise FlowIdError(
            f"{flow_id!r} matches {len(matched)} flow identity shapes"
            f" {matched or ''}; one ID is written by exactly one rule"
        )
    return matched[0]


def flow_label(flow_id: str) -> str:
    """The describing half of one flow ID, under whichever rule wrote it.

    **The one reader of "what does a flow call itself".** Do not split the ID
    on its last colon: under version 2 that split returns the destination's
    slug glued to the label, and every alignment that turns on a label would
    silently stop matching.
    """
    return parse_flow_id(flow_id, flow_id_version(flow_id)).label


#: The shape every element ID this service builds already has: a plain
#: ``<prefix>:<slug>``, or any version's flow shape, taken from
#: :data:`FLOW_ID_RULES` so the schema admits every version whose decoder ships.
#:
#: It bounds an ID a model emitted before the gate compares that ID with
#: :func:`derive_element_id`. The field also carries a 300-character bound, and
#: version 2 uses 9 to 13 characters of it: the two endpoint prefixes, their
#: colons and the third delimiter, less the four characters of ``-to-``.
#: Measured over the corpus the longest derived flow ID is 83 characters, so the
#: headroom is unchanged in practice — but a flow between two long names that
#: fits under version 1 can fail the gate as ``schema`` under version 2, which
#: is a refusal rather than a silent truncation.
ELEMENT_ID = "^(?:{})$".format(
    "|".join([_PLAIN_ID, *(rule.pattern for _, rule in sorted(FLOW_ID_RULES.items()))])
)

#: The longest **Element ID** a field holds, wherever the field holds one.
ELEMENT_ID_MAX_CHARS = 300


#: The closed sets of the element fields a model fills.
EntityKind = Literal["human", "external-system"]
Exposure = Literal["internet-facing", "internal", "unknown"]
InterfaceKind = Literal["web", "non-web", "unknown"]
Operations = Literal["read", "write", "read-write", "unknown"]
#: A store's sensitivity tier, never a list of what it holds.
DataClassification = Literal["public", "internal", "confidential", "unknown"]

#: The longest ``source_excerpt`` an element or a statement carries, and so
#: the longest excerpt the extraction gate replaces and the longest quote a
#: support span or a capability row holds.
EXCERPT_MAX_CHARS = 1000

#: The longest ``description`` or ``notes`` of an element.
DESCRIPTION_MAX_CHARS = 2000

#: The longest name of an element attribute that a field holds.
ATTRIBUTE_NAME_MAX_CHARS = 100

#: The longest ``assumption`` or ``basis`` of an assumption.
ASSUMPTION_MAX_CHARS = 1000

#: The longest value a control attribute holds. The element field, each
#: record that keeps the field's raw text
#: (:class:`~katra.analysis.UnknownControl`,
#: :class:`~katra.basis.StatedControl`), and each assertion value
#: and scope qualifier that projects into the field, read this one bound.
CONTROL_VALUE_MAX_CHARS = 200

#: What a model states about a control: the mechanism (``stated``), that the
#: control is not there (``absent``), or nothing (``unknown``).
ControlStateWord = Literal["stated", "absent", "unknown"]

#: The names of the element fields that hold a :class:`ElementControl`.
ControlField = Literal["authentication", "encryption_in_transit", "encryption_at_rest"]
CONTROL_FIELDS: tuple[ControlField, ...] = get_args(ControlField)


class ElementControl(BaseModel):
    """One control of an element: its state, and the words that go with it.

    ``detail`` names the mechanism of a ``stated`` control, and a stated
    control without one is refused. On an ``absent`` or an ``unknown``
    control, ``detail`` is an optional reason, such as "accepted by network
    position". A reader decides on ``state`` alone and never reads ``detail``
    for the state.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    state: ControlStateWord
    detail: str = Field(default="", max_length=CONTROL_VALUE_MAX_CHARS)

    @model_validator(mode="after")
    def _stated_names_its_mechanism(self) -> Self:
        if self.state == "stated" and not self.detail.strip():
            raise ValueError("a stated control names its mechanism in 'detail'")
        return self


def first_word_state(value: str) -> ControlStateWord:
    """The state a control written as text holds, from its first word alone.

    **The one first-word rule.** ``unknown`` for a blank value and for a value
    that opens with ``unknown``, ``absent`` for one that opens with ``none``,
    and ``stated`` for every other value. ``no MFA on the login`` is stated,
    because it names a mechanism. :func:`control_from_text` reads a control
    written as text with it, and
    :func:`~katra.analysis.control_state` reads a text attribute with it.
    """
    if not value.strip():
        return "unknown"
    lead = leading_word(value, (UNKNOWN, ABSENT_WORD))
    if lead is None:
        return "stated"
    return "unknown" if lead == UNKNOWN else "absent"


def control_from_text(value: str) -> ElementControl:
    """The :class:`ElementControl` that a control written as one line holds.

    It reads by :func:`first_word_state`. A stated value keeps the whole string as its
    mechanism. After a sentinel, the rest of the string is the reason. Two
    kinds of value are text: an archived control field, which a recorded
    emission, a Baseline, a corpus case and a stored report hold (the archive reader,
    :func:`_control_field`), and the value of an answer to a control field,
    which the HTTP API takes as one line
    (:func:`~katra.fact_writes.answered_control`).
    """
    state = first_word_state(value)
    if state == "stated":
        return ElementControl(state="stated", detail=value)
    sentinel = UNKNOWN if state == "unknown" else ABSENT_WORD
    reason = value.strip()[len(sentinel) :].lstrip(" ;:,.-\u2013\u2014")
    return ElementControl(state=state, detail=reason)


def control_text(control: ElementControl) -> str:
    """``control`` as one line of text, for an agent or a person to read.

    A stated control is its mechanism. An absent control is ``none`` and an
    unknown control is ``unknown``, each followed by ``; <reason>`` where
    it carries one. Every reader that needs a control as one line of text
    uses this spelling.
    """
    if control.state == "stated":
        return control.detail
    word = UNKNOWN if control.state == "unknown" else ABSENT_WORD
    return f"{word}; {control.detail}" if control.detail else word


#: The validation context of a System Model that a model wrote. Under it, a
#: control field refuses a string (:func:`_control_field`).
LIVE_CONTEXT: Mapping[str, bool] = MappingProxyType({"live": True})


def _control_field(value: object, info: ValidationInfo) -> object:
    """A control field's value, with a string read as an archived control.

    **The one archive reader.** A model's output is validated under
    :data:`LIVE_CONTEXT`, and there a string is refused: a model writes a
    control as ``state`` and ``detail``.
    """
    if not isinstance(value, str):
        return value
    if info.context is not None and info.context.get("live"):
        raise ValueError(
            "a control is an object with 'state' and 'detail', never a string"
        )
    return control_from_text(value)


#: The type of an element's control field.
ControlValue = Annotated[ElementControl, BeforeValidator(_control_field)]

_CONTROL_VALUE: TypeAdapter[ElementControl] = TypeAdapter(ControlValue)


def read_control(value: object) -> ElementControl:
    """A control field's value as an element would hold it.

    For a reader of raw model JSON, such as a recorded emission, which holds a
    control as a mapping or as an archived string. The field's own type reads
    it, so a string goes through the archive reader. Raises
    ``ValidationError`` for a value that is neither.
    """
    return _CONTROL_VALUE.validate_python(value)


#: The tier field as a model fills it. The set is a schema fact and not a
#: validator: a provider reads the enum, and code may still write a
#: projected value here (``unknown; <why>: <tier>``).
DATA_CLASSIFICATION_FIELD = Field(
    max_length=CONTROL_VALUE_MAX_CHARS,
    json_schema_extra={"enum": [*get_args(DataClassification)]},
)
BoundaryKind = Literal["network", "privilege", "tenant", "other"]
#: The ``id_prefix`` of each element class, which also names its type where a
#: page shows an element.
ElementPrefix = Literal["entity", "process", "store", "flow", "boundary"]

#: Every element type prefix.
_ELEMENT_PREFIXES: tuple[ElementPrefix, ...] = get_args(ElementPrefix)

#: The noun that names each element type on a page and in the export, in the
#: words of the GLOSSARY.md Element entry.
ELEMENT_TYPE_NOUNS: Mapping[ElementPrefix, str] = MappingProxyType(
    {
        "entity": "external entity",
        "process": "process",
        "store": "data store",
        "flow": "data flow",
        "boundary": "trust boundary",
    }
)


def id_prefix(handle: str) -> str:
    """The part of ``handle`` before its first colon: the type prefix of an
    element ID or of a subject ID, or ``handle`` whole where it holds no
    colon."""
    return handle.partition(":")[0]


def id_slug(handle: str) -> str:
    """The part of ``handle`` after its first colon: the slug of an element ID,
    or ``""`` where it holds no colon."""
    return handle.partition(":")[2]


def element_prefix(element_id: str) -> ElementPrefix | None:
    """The element type prefix ``element_id`` carries before its first colon.

    ``None`` where that part is no element type prefix. An ID with no colon is
    read whole, so ``flow`` alone reads as the prefix ``flow``.
    """
    return member(id_prefix(element_id), _ELEMENT_PREFIXES)


class Citation(BaseModel):
    """One quote that an element cites: the words, the Source they came from,
    and who spoke them.

    ``label`` names the Source the *excerpt* came from: the quote, not the
    element. A verbatim quote has exactly one origin, so a citation pairs one
    excerpt with one label. The gate checks the label against the job's labels
    (:func:`~katra.validation.validate`).

    ``speaker`` names who spoke the quote, where the text attributes it. It is
    provenance on a quote, never a role and never a claim that a category
    agent weighs. It exists to be *strippable*: a participant name inside a
    verbatim excerpt is unreachable, while one in its own field is a single
    delete. No gate reads it, because a wrong or missing speaker must not fail
    a job.
    """

    model_config = ConfigDict(extra="forbid")

    excerpt: str = Field(default="", max_length=EXCERPT_MAX_CHARS)
    label: str = Field(default="", max_length=MAX_LABEL_CHARS)
    speaker: str = Field(default="", max_length=200)


#: Which field of a :class:`Citation` each quote field of a model's answer
#: fills.
_CITATION_FIELDS: Mapping[ElementSourceField, str] = MappingProxyType(
    {"source_excerpt": "excerpt", "source_label": "label", "source_speaker": "speaker"}
)


def quote_field(field: ElementSourceField) -> Any:
    """A quote field of a model's answer, with the default and the bound of
    the :class:`Citation` field it fills, so the bounds have one source. Each
    call gives a new copy, so no two classes share one field."""
    return copy.deepcopy(Citation.model_fields[_CITATION_FIELDS[field]])


#: The keys of a System Model that code writes and that no model's answer
#: holds: the gate's excerpt repairs, the stubs that a merge dropped or
#: stripped, and the zone that code wrote (ADR 0174), each attribute that a
#: submitter's answer settled, and the extracted value of each attribute that a
#: projection or an answer writes (ADR 0180, section 6).
CodeRecordField = Literal[
    "excerpt_repairs",
    "dropped_stubs",
    "stripped_stubs",
    "dropped_citations",
    "covering_zone",
    "answered",
    "extracted_values",
]
CODE_RECORD_FIELDS: frozenset[CodeRecordField] = frozenset(get_args(CodeRecordField))
COVERING_ZONE_FIELD: CodeRecordField = "covering_zone"
EXCERPT_REPAIRS_FIELD: CodeRecordField = "excerpt_repairs"
DROPPED_STUBS_FIELD: CodeRecordField = "dropped_stubs"
STRIPPED_STUBS_FIELD: CodeRecordField = "stripped_stubs"
DROPPED_CITATIONS_FIELD: CodeRecordField = "dropped_citations"
ANSWERED_FIELD: CodeRecordField = "answered"


def cited_element(data: Any, *, answer: bool = False, label: str | None = None) -> Any:
    """An element's input, with the quote that a model writes as three fields
    held as one :class:`Citation` in ``citations``.

    **The one reader of the quote fields of an element.** A model writes
    ``source_excerpt``, ``source_label`` and ``source_speaker``
    (:class:`EmittedSystemModel`), and so does each recorded emission,
    Baseline, stored report and corpus case. The System Model takes only
    ``citations``, so each boundary where such an element enters calls this
    reader (:func:`cited_model`). A stored input that holds ``citations``
    passes as it is. A model's ``answer`` that holds ``citations`` is refused,
    because the schema it fills has no such field. An input that holds both
    is refused, because it states one quote twice. Each refusal raises
    ``ValueError`` and names the element. A value that is not a mapping
    passes, for the schema to refuse.

    ``label`` is the label that code writes on the quote of an answer from
    one section of one Source (ADR 0174), in place of the one the model
    wrote, where the quote holds an excerpt.
    """
    if not isinstance(data, Mapping):
        return data
    written = [field for field in QUOTE_FIELDS if field in data]
    if CITATIONS_FIELD in data:
        if answer:
            raise ValueError(
                f"element {data.get('id')!r} holds {CITATIONS_FIELD!r}, which"
                " a model's answer never holds; write the three quote fields"
            )
        if written:
            raise ValueError(
                f"element {data.get('id')!r} holds its quote as"
                f" {CITATIONS_FIELD!r} or as {', '.join(written)}, never both"
            )
        return data
    citation = {_CITATION_FIELDS[field]: data[field] for field in written}
    if label is not None and citation.get("excerpt"):
        citation["label"] = label
    rest = {key: value for key, value in data.items() if key not in written}
    return {**rest, CITATIONS_FIELD: [citation]}


def cited_model(data: Any, *, answer: bool = False, label: str | None = None) -> Any:
    """A model's input, with each element through :func:`cited_element`.

    The boundary of each model that holds elements in the shape a model
    writes: a model's answer (:func:`~katra.validation.parse_and_validate`),
    and each stored file that a loader reads. A stored excerpt repair with no
    citation index takes ``0`` (:func:`_indexed_repairs`). A value that is not a mapping
    passes, for the schema to refuse.
    """
    if not isinstance(data, Mapping):
        return data
    if answer and (held := sorted(CODE_RECORD_FIELDS & data.keys())):
        raise ValueError(
            f"a model's answer holds {', '.join(held)}, which code writes and no"
            " answer holds"
        )
    return {
        key: [cited_element(element, answer=answer, label=label) for element in value]
        if key in ELEMENT_GROUPS and isinstance(value, list)
        else _indexed_repairs(value)
        if key == EXCERPT_REPAIRS_FIELD and isinstance(value, list)
        else value
        for key, value in data.items()
    }


def _indexed_repairs(repairs: list[Any]) -> list[Any]:
    """Each excerpt repair of a stored model, with the index of the citation
    it repaired. An archived eval file holds a repair with no index, and its
    element holds one citation, so the index is ``0``."""
    return [
        {"citation": 0, **repair} if isinstance(repair, Mapping) else repair
        for repair in repairs
    ]


def cited_report(data: Any) -> Any:
    """A stored report's input, with its System Model through
    :func:`cited_model`. A report holds elements only in ``system_model``."""
    if not isinstance(data, Mapping) or "system_model" not in data:
        return data
    return {**data, "system_model": cited_model(data["system_model"])}


def emitted_element(element: Mapping[str, Any], shown: int) -> dict[str, Any]:
    """One element of a dumped System Model in the shape a model writes, its
    citation ``shown`` as the three quote fields.

    Each site that hands a model back to a model, or to the schema of a
    model's answer, calls it: the repair node, the answer of ``extract``, and
    a test's scripted answer. A model's answer holds one quote, so an element
    with several citations shows one of them, and the repair node puts the
    others back (:func:`~katra.validation.overlay_repair`). It raises
    ``ValueError`` for an element with no citation ``shown``.
    """
    citations = element.get(CITATIONS_FIELD)
    if not isinstance(citations, list) or not 0 <= shown < len(citations):
        raise ValueError(
            f"an element in a model's answer shows citation {shown}, and"
            f" {element.get('id')!r} holds {citations!r}"
        )
    citation = citations[shown]
    quote: dict[str, Any] = {
        field: citation[_CITATION_FIELDS[field]] for field in QUOTE_FIELDS
    }
    shaped: dict[str, Any] = {}
    for key, value in element.items():
        if key == CITATIONS_FIELD:
            shaped |= quote
        else:
            shaped[key] = value
    return shaped


def emitted_model(
    model: Mapping[str, Any], shown: Mapping[str, int] = MappingProxyType({})
) -> dict[str, Any]:
    """The element lists and assumptions of a dumped System Model, in the
    shape a model writes (:class:`EmittedSystemModel`): each element through
    :func:`emitted_element`, which shows the citation that ``shown`` gives
    its ID, or its first."""
    return {
        group: [
            emitted_element(element, shown.get(element.get("id", ""), 0))
            for element in model.get(group) or []
        ]
        for group in ELEMENT_GROUPS
    } | {"assumptions": list(model.get("assumptions") or [])}


class _Identity(BaseModel):
    """What names an element and what it holds, on every element type."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(max_length=ELEMENT_ID_MAX_CHARS, pattern=ELEMENT_ID)
    name: str = Field(min_length=1, max_length=NAME_MAX_CHARS)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_CHARS)
    assets: list[str] = assets_field()


def _notes_field() -> Any:
    """The ``notes`` field of an element."""
    return Field(default="", max_length=DESCRIPTION_MAX_CHARS)


class _Element(_Identity):
    """Attributes common to every element type."""

    #: The quotes this element cites, in the order of the calls that wrote
    #: them. A model writes one quote for each element, empty where it quoted
    #: nothing. An element that the merge of several calls builds holds the
    #: citation of each call that states it (:mod:`katra.merge`).
    citations: list[Citation] = Field(
        default_factory=lambda: [Citation()], min_length=1
    )
    notes: str = _notes_field()


class _AnswerElement(_Identity):
    """Attributes common to every element type, as a model's answer holds
    them: the one quote of the element as three fields
    (:func:`quote_field`)."""

    source_excerpt: str = quote_field("source_excerpt")
    source_label: str = quote_field("source_label")
    source_speaker: str = quote_field("source_speaker")
    notes: str = _notes_field()


class _ExternalEntityFields(BaseModel):
    """The fields of the ExternalEntity type."""

    id_prefix: ClassVar[ElementPrefix] = "entity"

    kind: EntityKind
    trust_zone: str


class ExternalEntity(_ExternalEntityFields, _Element):
    """An actor outside the system's control: users, third-party systems."""


class _ProcessFields(BaseModel):
    """The fields of the Process type."""

    id_prefix: ClassVar[ElementPrefix] = "process"

    technology: str = Field(max_length=ATTRIBUTE_VALUE_MAX_CHARS)
    trust_zone: str
    exposure: Exposure
    interface_kind: InterfaceKind


class Process(_ProcessFields, _Element):
    """Running code or a component that transforms data.

    ``interface_kind`` says what kind of interface this process presents, which
    is a different fact from what any connection to it carries. A process can
    present a web interface over a transport nobody stated, and a flow can state
    HTTPS to something that is not an application at all. Keeping the two apart
    is what lets a framework scope itself to web applications without a model
    having to guess at transport — see
    :func:`~katra.frameworks.asvs.rules.asvs_precondition`.

    ``web`` covers the HTTP family as an application presents it: a browser UI, a
    REST, GraphQL or SOAP API, a websocket endpoint. ``non-web`` is anything
    else — a batch job, a broker, a daemon reading a queue. ``unknown`` is the
    default the extraction starts from and the honest answer whenever the input
    does not say, exactly as it is for every other attribute here.
    """


class _DataStoreFields(BaseModel):
    """The fields of the DataStore type."""

    id_prefix: ClassVar[ElementPrefix] = "store"

    technology: str = Field(max_length=ATTRIBUTE_VALUE_MAX_CHARS)
    trust_zone: str
    data_classification: str = DATA_CLASSIFICATION_FIELD
    encryption_at_rest: ControlValue


class DataStore(_DataStoreFields, _Element):
    """Where data rests: databases, buckets, queues-at-rest."""


class _DataFlowFields(BaseModel):
    """The fields of the DataFlow type."""

    id_prefix: ClassVar[ElementPrefix] = "flow"

    source: str
    destination: str
    protocol: str = Field(max_length=ATTRIBUTE_VALUE_MAX_CHARS)
    authentication: ControlValue
    data_description: str = Field(max_length=DATA_DESCRIPTION_MAX_CHARS)
    encryption_in_transit: ControlValue
    #: What the initiator does at the destination — the fact ``direction`` does
    #: **not** carry. A service reading a database and a service writing one are
    #: the same shape without this, so a rule about writes fired on both and told
    #: an agent a read-only path could be tampered with.
    #:
    #: A closed vocabulary because it is a question with a finite answer, unlike
    #: a control whose value is the mechanism the submitter described. ``unknown``
    #: is the extraction sentinel and the honest default: a description that says
    #: a service "talks to" a store settles nothing, and the evidence catalog
    #: turns that into a fact an agent can ground a question on, because
    #: :func:`~katra.analysis.control_state` reads the word.
    #:
    #: It is not a **Control**: no control is missing when a flow only reads, so
    #: it stays out of :data:`~katra.analysis.CONTROL_ATTRIBUTES` and
    #: an ``unknown`` here is never counted as an unstated control.
    #:
    #: **This default is honest.** Every other attribute is required, so an
    #: extraction that omits one fails rather than reading as silence. This one
    #: carries ``unknown`` because a stored report that holds no ``operations``
    #: key has to keep loading, and ``unknown`` is exactly what such a model
    #: says about operations: nobody stated them. A live extraction is still
    #: asked for the value by ``prompts/extract.md`` and graded on it by the
    #: extraction scorer, so omitting it loses an attribute against the blessed
    #: model rather than passing unnoticed.
    operations: Operations = "unknown"


class DataFlow(_DataFlowFields, _Element):
    """A directed connection carrying data. Direction = who initiates."""


class _TrustBoundaryFields(BaseModel):
    """The fields of the TrustBoundary type."""

    id_prefix: ClassVar[ElementPrefix] = "boundary"

    kind: BoundaryKind


class TrustBoundary(_TrustBoundaryFields, _Element):
    """A named flat trust zone: network zones, auth boundaries, privilege levels.

    ``kind`` says *what separates* this zone from the rest, and the four values
    are ordered by how much a reader learns from them. Two questions decide it,
    in this order: **who controls the zone**, then **what authority the zone
    holds**.

    ``tenant``
        A different party controls it — another company, a franchise, a vendor's
        hosting, a customer's own hardware, another team's environment. The
        boundary is *whose* rather than *where*.
    ``privilege``
        The same party controls both sides, and this side holds authority the
        other does not: an administrative zone, a control plane, a production
        estate reached from a corporate one.
    ``network``
        The same party, the same authority, a different network location. A
        DMZ, an internal tier, a segment.
    ``other``
        None of the three fit. This is the last resort, not the default: a
        zone typed ``other`` tells a downstream rule nothing at all.
    """


Element = ExternalEntity | Process | DataStore | DataFlow | TrustBoundary

#: The element class that each ID prefix names, read off the five classes.
ELEMENT_CLASSES: Mapping[ElementPrefix, type[Element]] = MappingProxyType(
    {element_type.id_prefix: element_type for element_type in get_args(Element)}
)

#: The class name of the element class that each ID prefix names.
ELEMENT_CLASS_NAMES: Mapping[ElementPrefix, str] = MappingProxyType(
    {
        prefix: element_class.__name__
        for prefix, element_class in ELEMENT_CLASSES.items()
    }
)


def attribute_terms(element_type: ElementPrefix, attribute: str) -> tuple[str, ...]:
    """The values that ``attribute`` of an element of ``element_type`` takes
    where its field is a closed set, except ``unknown``; empty for any other
    field.

    Raises ``KeyError`` for a field that the element type does not have.
    """
    annotation = ELEMENT_CLASSES[element_type].model_fields[attribute].annotation
    if get_origin(annotation) is not Literal:
        return ()
    return tuple(value for value in get_args(annotation) if value != UNKNOWN)


def attribute_max_chars(element_type: ElementPrefix, attribute: str) -> int | None:
    """The longest value that ``attribute`` of an element of ``element_type``
    holds: the bound of its field, or of the ``detail`` of an
    :class:`ElementControl` for a control field. ``None`` where the element
    type has no such field, or the field has no bound.
    """
    element_class = ELEMENT_CLASSES[element_type]
    if attribute not in element_class.model_fields:
        return None
    if attribute in CONTROL_FIELDS:
        return max_length_of(ElementControl, "detail")
    return max_length_of(element_class, attribute)


# The element classes of a model's answer: each one has the fields of its
# System Model class, with the three quote fields in place of ``citations``.
# Each takes the name and the text of its System Model class, because the
# schema that a model fills names each class by its name.


class _Answer:
    """The element classes of a model's answer, one for each element type."""

    class ExternalEntity(_ExternalEntityFields, _AnswerElement):
        __doc__ = ExternalEntity.__doc__

    class Process(_ProcessFields, _AnswerElement):
        __doc__ = Process.__doc__

    class DataStore(_DataStoreFields, _AnswerElement):
        __doc__ = DataStore.__doc__

    class DataFlow(_DataFlowFields, _AnswerElement):
        __doc__ = DataFlow.__doc__

    class TrustBoundary(_TrustBoundaryFields, _AnswerElement):
        __doc__ = TrustBoundary.__doc__


def is_zone(element_id: str) -> bool:
    """Whether an element ID names a **Trust Boundary**.

    A zone is the context a claim sits in rather than what it is about, so a
    claim's targets drop it (:func:`~katra.claim_identity.endpoint_targets`)
    and a framework whose claims must name a target refuses a claim that names
    only zones (ADR 0097). The one reader of that test.
    """
    return element_id.startswith(f"{TrustBoundary.id_prefix}:")


def attribute_names(element: Element) -> tuple[str, ...]:
    """The security-relevant attributes of one element, in declaration order.

    An element's type-specific fields and nothing else: the five subclasses
    declare exactly the facts STRIDE reasons from, while ``_Element`` carries
    identity and provenance — ``id``, ``name``, ``description``, ``assets``,
    the three source fields and ``notes`` — which say what an element *is*
    rather than what is true of it. Derived from the classes themselves, so a
    field added to either side moves the line without anything here changing.

    Declaration order rather than a set, because
    :func:`~katra.evidence.evidence_catalog` walks this to build
    stable evidence IDs and a set's iteration order is not the model's.
    """
    return type_attribute_names(type(element).id_prefix)


def type_attribute_names(element_type: ElementPrefix) -> tuple[str, ...]:
    """The security-relevant attributes of an element of ``element_type``, in
    declaration order: what :func:`attribute_names` gives for each element of
    the type."""
    return tuple(
        name
        for name in ELEMENT_CLASSES[element_type].model_fields
        if name not in _Element.model_fields
    )


def all_attribute_names() -> tuple[str, ...]:
    """Every security-relevant attribute any element type declares, sorted.

    The union of :func:`type_attribute_names` over the five element types,
    read off the classes so it moves with them. It is what a provider-facing
    schema may list where a field names an attribute: a critic constrained to
    this list cannot spell ``description`` or ``notes``, which are identity
    fields and never a place a fact lives, and the per-type check at the review
    seam still decides whether the named attribute belongs to the named element.
    """
    return tuple(
        sorted(
            {
                name
                for element_type in ELEMENT_CLASSES
                for name in type_attribute_names(element_type)
            }
        )
    )


def assumable_attributes(element: Element) -> tuple[str, ...]:
    """Every field an **Assumption** may name, derived from the schema.

    :func:`attribute_names` plus ``assets``. The type-specific fields are the
    facts an element's *type* makes true of it; ``assets`` is the one fact
    every type can hold, which is why it sits on ``_Element`` beside identity
    rather than beside them. It is still a fact about the element and still
    one a rule reads, so an inference can land there and has to be recordable:
    the corpus infers ``pii`` on a store whose ``data_classification`` nobody
    stated, and an assumption with nowhere to point would have to be dropped.

    One name added to a derived tuple, never a list of its own. A field added
    to any element type is covered the day it lands, and
    ``tests/test_validation.py`` compares this against the schema so the one
    exception stays the only one.
    """
    return (*attribute_names(element), "assets")


def assumable_attribute_names() -> tuple[str, ...]:
    """Every attribute an **Assumption** may name, over all element types.

    The union counterpart of :func:`assumable_attributes`, which answers for
    one element: this answers "could any element carry this name at all", which
    is the question a provider-facing schema can put and the per-element check
    cannot. Both read the same classes, and ``tests/test_validation.py`` holds
    this to the union of that one over every element type, so a field added to
    a type reaches both the day it lands.

    An :class:`Assumption` states the closed set through
    :func:`assumption_attribute_names`, which adds the element type. A model
    told only "a string" writes a sentence into the field.

    ``assets`` rides along here and not in :func:`all_attribute_names`, for the
    reason :func:`assumable_attributes` gives: it is the one fact every type
    can hold, so an inference can land on it.
    """
    return (*all_attribute_names(), "assets")


def assumption_attribute_names() -> tuple[str, ...]:
    """Every name an :class:`Assumption` may carry:
    :func:`assumable_attribute_names` and :data:`ElementTypeAttribute`.

    The enum of the field that holds an Assumption's ``attribute``.
    """
    return (*assumable_attribute_names(), *get_args(ElementTypeAttribute))


def derive_element_id(element: Element) -> str:
    """The deterministic ID an element's type, name, and endpoints imply.

    The single definition of the ID invariant: the validity gate compares an
    emitted ID against this, and :func:`normalize_element_ids` overwrites with
    it. Raises ValueError when a name normalizes to an empty slug.
    """
    if isinstance(element, DataFlow):
        return make_flow_id(element.source, element.destination, element.name)
    return derive_node_id(element.id_prefix, element.name)


def derive_node_id(prefix: str, name: str) -> str:
    """The deterministic ID that an element of the type ``prefix`` and the
    name ``name`` implies, for each element type except the Data Flow.

    :func:`derive_element_id` calls it for each element that is not a Data
    Flow. A flow ID also reads the two ends and the identity version of the
    flow (:func:`make_flow_id`), so a flow prefix raises ValueError. Raises
    ValueError when a name normalizes to an empty slug.
    """
    if prefix == DataFlow.id_prefix:
        raise ValueError("a data flow ID reads the two ends of the flow too")
    return make_element_id(prefix, name)


# Elements that belong to a trust zone (everything except flows and boundaries).
ZonedElement = ExternalEntity | Process | DataStore


class Assumption(BaseModel):
    """An inferred value on the record, with a stated basis.

    Extraction writes most of them. Code writes one beside each value it
    infers after the gate: a protocol default, and a store's tier that its
    asset tags settle. Only ``basis`` tells the two apart.

    ``element_id`` and ``attribute`` together name *what* was inferred, which
    is the whole reason the pair exists rather than the element alone. An
    element carries several security-relevant attributes and often more than
    one stated value; an assumption naming only the element leaves a reader
    unable to tell which of them the basis covers. The gate resolves the pair
    (:func:`~katra.validation.validate`), so the link is checked
    rather than asserted.

    The value is deliberately *not* carried. It is ``getattr(element,
    attribute)``, and a copy beside it would be two fields kept in agreement
    by hand — the mechanical constraint :func:`normalize_element_ids` exists
    to remove from element IDs.

    An assumption is an inference, so the attribute it names holds one: the
    gate refuses an assumption on an attribute that is still unverified. A
    hedge somebody voiced is not an inference this service made, and it
    belongs in ``notes``.
    """

    model_config = ConfigDict(extra="forbid")

    assumption: str = Field(min_length=1, max_length=ASSUMPTION_MAX_CHARS)
    element_id: str = Field(max_length=ELEMENT_ID_MAX_CHARS)
    # The provider-facing schema lists the legal names, on the rule
    # :class:`~katra.claims.Ground` already follows: a model asked
    # for a bounded string writes prose into it, and one wrote a 100-character
    # sentence here. The enum is a schema fact and not a validator, so a stored
    # model loads with the name it holds and a value outside the set stays an
    # ``invalid-reference`` the repair pass can answer narrowly, rather than a
    # schema fault that condemns the whole object. Whether the named attribute
    # belongs to the *named element* stays with the gate.
    attribute: str = Field(
        min_length=1,
        max_length=ATTRIBUTE_NAME_MAX_CHARS,
        json_schema_extra={"enum": list(assumption_attribute_names())},
    )
    basis: str = Field(min_length=1, max_length=ASSUMPTION_MAX_CHARS)


class AnsweredAttribute(BaseModel):
    """An attribute of an element that a submitter's answer settled.

    :func:`~katra.fact_writes.answered_model` writes one for each answer that
    states a value. The value is not carried: it is ``getattr(element,
    attribute)``, as for an :class:`Assumption`. The gate resolves the pair
    (:func:`~katra.validation.validate`).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    element_id: str = Field(max_length=ELEMENT_ID_MAX_CHARS)
    attribute: str = Field(min_length=1, max_length=ATTRIBUTE_NAME_MAX_CHARS)


class ExtractedValue(BaseModel):
    """The value that extraction wrote on an attribute that code writes.

    Code writes such an attribute from a projection of the catalog or from a
    submitter's answer. ``value`` is the value as one line
    (:func:`~katra.analysis.held_text`), and it can equal the value that the
    element holds. :func:`~katra.assertions.with_extracted_values` is the one
    writer.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    element_id: str = Field(max_length=ELEMENT_ID_MAX_CHARS)
    attribute: str = Field(min_length=1, max_length=ATTRIBUTE_NAME_MAX_CHARS)
    value: str = Field(max_length=DESCRIPTION_MAX_CHARS)


def _is_empty(value: Sequence[object]) -> bool:
    return not value


#: Who wrote a :class:`CapabilityStatement`: an ``answer``, the ``field`` rules
#: of :mod:`katra.field_capabilities`, or the capability ``reader``.
StatementOrigin = Literal["answer", "field", "reader"]


class CapabilityStatement(BaseModel):
    """One statement that the application has or lacks a **Capability**.

    Three writers make one, and ``origin`` names the writer. An answer makes
    one (``answer``). Code makes a ``present`` one where a closed field of the
    model proves it (``field``, :mod:`katra.field_capabilities`),
    and where the capability reader quotes a source that states it
    (``reader``, :mod:`katra.capability_reader`). A reader of the
    origin reads ``origin``, never ``source_label`` or ``basis``. The
    statement carries the words it rests on, the answer's line, the quote of
    the element whose fields prove it or the source's own words, so the
    validity gate checks the quote against the source it names. A capability
    nothing states has no statement: silence is ``unknown``. An ``answer``
    statement quotes the answers Source, and no statement of another origin
    quotes it, so the writer and the support cannot disagree.

    ``capability`` lists the closed set in the provider-facing schema, on the
    rule :class:`Assumption` follows, so a key outside the set stays an
    ``invalid-reference`` that names this statement.
    """

    model_config = ConfigDict(extra="forbid")

    capability: str = Field(
        min_length=1,
        max_length=60,
        json_schema_extra={"enum": [*sorted(CAPABILITIES)]},
    )
    state: StatedPresence
    source_excerpt: str = Field(min_length=1, max_length=EXCERPT_MAX_CHARS)
    source_label: str = Field(min_length=1, max_length=MAX_LABEL_CHARS)
    origin: StatementOrigin
    #: The element and the rule that prove a ``field`` statement. A statement
    #: of another origin carries none.
    basis: str = Field(default="", max_length=600)

    @model_validator(mode="after")
    def _check_basis(self) -> Self:
        if (self.origin == "field") != bool(self.basis):
            raise ValueError(
                "a field statement carries a basis and a statement of another"
                f" origin carries none; this {self.origin} statement has"
                f" basis {self.basis!r}"
            )
        check_answer_quotes(self.origin, [self.source_label])
        return self


class BoundaryCrossing(BaseModel):
    """Derived fact: a Data Flow whose endpoints the model cannot place together.

    ``decided`` says which of the two readings this is. A decided crossing has
    two zones the model holds and they differ. An **undecidable** crossing has
    at least one endpoint the sources never placed, so ``source_zone`` or
    ``destination_zone`` is :data:`UNKNOWN` and nothing here says a boundary was
    crossed — only that no comparison could rule it out
    ([ADR 0039](../../docs/adr/0039-a-crossing-a-model-cannot-decide-is-still-a-lead.md)).
    Two equal known zones are not a crossing at all and appear here in neither
    form.

    **An undecidable crossing establishes nothing.** It confers eligibility for
    analysis and no more: not that a crossing occurred, not that a control is
    missing, not that an attack succeeds. A rule whose premise is the crossing
    itself fires on one and says so. A rule whose premise is the kind of a zone
    reads the kind of a placed endpoint's zone only: it fires where that zone
    states the premise, and not where the premise needs the unplaced
    endpoint's zone
    ([ADR 0128](../../docs/adr/0128-an-unplaced-source-entering-a-privilege-zone-is-a-lead.md)).

    ``assumed_endpoints`` names the endpoints whose zone the service *inferred*
    rather than read, in source-then-destination order, and is empty for a
    crossing both of whose zones the input stated. It is derived from the same
    model as the crossing — an :class:`Assumption` on ``trust_zone`` — so the
    two cannot disagree. It keeps its meaning for the placements a model still
    infers: an inferred zone is a value the model chose, and an unknown one is a
    value it declined to choose.

    **The field is here because this is where the inference lands.** An
    Assumption sits on the model's top-level list, and a lane agent reading a
    crossing has to join the two to find out that a zone was inferred. The
    crossing is the strongest input that agent reads, so a crossing that rests
    on an inference has to say so at the place it is read.

    It carries element IDs rather than zone names: the zones are already in
    ``source_zone`` and ``destination_zone``, and what a reader needs is which
    *end* of this flow was placed by the service.
    """  # noqa: W505

    model_config = ConfigDict(extra="forbid")

    flow_id: str
    source_zone: str
    destination_zone: str
    #: False when either zone is :data:`UNKNOWN`. Read it rather than comparing
    #: the zones again.
    #: :meth:`_decide` writes it from the zones on each load and each
    #: construction, and refuses a stated value that disagrees. So no writer
    #: passes it, and the default only keeps it out of the constructor's
    #: required arguments.
    decided: bool = True
    assumed_endpoints: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _decide(cls, data: Any) -> Any:
        """``decided`` from the two zones. A stored crossing without the field
        loads with the derived value."""
        if not isinstance(data, Mapping):
            return data
        zones = (data.get("source_zone"), data.get("destination_zone"))
        decided = UNKNOWN not in zones
        if data.get("decided", decided) != decided:
            raise ValueError(
                f"decided is {data['decided']!r}, and the zones {zones!r} say"
                f" {decided!r}: a crossing is undecided exactly when a zone is"
                f" {UNKNOWN!r}"
            )
        return {**data, "decided": decided}


class EmittedSystemModel(BaseModel):
    """The System Model as the extraction and repair nodes emit it.

    Every field but ``capabilities``, because extraction states no
    capability: an answer states one, code states one that a closed field
    proves, and the capability reader states one a source states. Asking
    extraction for them loses element identity, up to 3.5 sd in the #1291
    measurement, so the schema a model fills leaves the list out, and a model
    that writes it anyway is refused.
    """

    # A provider reads this schema, so its title and description say what the
    # model is and carry none of the reasons above.
    model_config = ConfigDict(
        extra="forbid",
        title="SystemModel",
        json_schema_extra={
            "description": "The canonical structured representation of the"
            " system under analysis."
        },
    )

    external_entities: list[_Answer.ExternalEntity] = Field(default_factory=list)
    processes: list[_Answer.Process] = Field(default_factory=list)
    data_stores: list[_Answer.DataStore] = Field(default_factory=list)
    data_flows: list[_Answer.DataFlow] = Field(default_factory=list)
    trust_boundaries: list[_Answer.TrustBoundary] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)


def quoted_citations(element: Element) -> list[Citation]:
    """The citations of ``element`` that quote a Source: each one with an
    excerpt and a label, in order.

    A field capability quotes the first
    (:func:`~katra.field_capabilities.with_field_capabilities`), and the merge
    of a job in sections reads them (:mod:`katra.merge`).
    """
    return [
        citation
        for citation in element.citations
        if citation.excerpt and citation.label
    ]


class DroppedStub(BaseModel):
    """A stub that the merge of a job in sections dropped (#2804, ADR 0174).

    A section call names an element that another section describes as a
    stub: a name and a type, and no citation. The join matched this stub to
    no cited element, and the model never holds an uncited element, so code
    dropped it and each flow that runs to it. Written by
    :mod:`katra.merge` alone and outside :class:`EmittedSystemModel`.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=NAME_MAX_CHARS)
    element_type: ElementPrefix
    #: The label of the Source of the section that named the stub.
    label: str = Field(min_length=1, max_length=MAX_LABEL_CHARS)
    #: The name of each flow that ran to the stub, which code dropped too.
    flows: list[str] = Field(default_factory=list)


class StrippedStub(BaseModel):
    """A stub of a section answer that held values other than its name, its
    type and its ``kind`` (#2804, ADR 0174). Code kept the stub and removed
    the values, because a stub states only what it names. Written by
    :mod:`katra.merge` alone and outside :class:`EmittedSystemModel`.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=NAME_MAX_CHARS)
    element_type: ElementPrefix
    #: The label of the Source of the section that wrote the stub.
    label: str = Field(min_length=1, max_length=MAX_LABEL_CHARS)
    #: The name of each field whose value code removed.
    attributes: list[str] = Field(min_length=1)


#: The ``code`` of a :class:`DroppedCitation` that no issue refused: the model
#: after the repair holds no element of its ``element_id``.
ELEMENT_REMOVED = "element-removed"


class DroppedCitation(BaseModel):
    """A citation that the repair pass did not read, and that the model after
    the repair does not hold (#2804, ADR 0174). The repair reads one citation
    of an element. Code removes another one that the gate refused, because
    the repair could not mend it. Another one also goes with its element,
    where the repair removed the element or gave it a new ID that code does
    not follow (:func:`~katra.validation.follow_new_ids`). Written
    by :func:`~katra.validation.overlay_repair` alone and outside
    :class:`EmittedSystemModel`.
    """

    model_config = ConfigDict(extra="forbid")

    element_id: str = Field(min_length=1)
    #: The index of the citation in the element's ``citations`` before the
    #: repair.
    citation: int = Field(ge=0)
    label: str = Field(max_length=MAX_LABEL_CHARS)
    #: The code of the issue that refused the citation, or
    #: :data:`ELEMENT_REMOVED`.
    code: str = Field(min_length=1, max_length=100)


class ExcerptRepair(BaseModel):
    """An element excerpt the extraction gate replaced with the source's own span.

    The ladder refused what the model wrote, and
    :func:`~katra.grounding.faithful_repair` found a window of the cited
    source near enough to hand back, with no negation or number changed. The element now
    carries that window, and this record carries what the model wrote, so the
    substitution is on the record rather than silent (ADR 0100).

    Written by :func:`~katra.validation.repair_excerpts` alone and
    outside :class:`EmittedSystemModel`, so no extraction can report on its
    own accuracy. ``similarity`` is the ratio that licensed the replacement, and
    ``scan_complete`` is whether the rung ranked every window first.
    """

    model_config = ConfigDict(extra="forbid")

    element_id: str = Field(min_length=1)
    #: The index of the repaired citation in the element's ``citations``.
    citation: int = Field(ge=0)
    written: str = Field(min_length=1, max_length=EXCERPT_MAX_CHARS)
    similarity: float = Field(ge=0.0, le=1.0)
    scan_complete: bool


class SystemModel(BaseModel):
    """The canonical structured representation of the system under analysis."""

    # The lists of ``EmittedSystemModel``, with each element's quotes as
    # ``citations``, and the facts that code writes beside them. The docstring
    # is the schema's description, so it stays the one sentence that the
    # schema of a model's answer states.
    model_config = ConfigDict(extra="forbid")

    external_entities: list[ExternalEntity] = Field(default_factory=list)
    processes: list[Process] = Field(default_factory=list)
    data_stores: list[DataStore] = Field(default_factory=list)
    data_flows: list[DataFlow] = Field(default_factory=list)
    trust_boundaries: list[TrustBoundary] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)
    capabilities: list[CapabilityStatement] = Field(default_factory=list)
    #: Each element excerpt the gate replaced with its source's own span.
    excerpt_repairs: list[ExcerptRepair] = Field(default_factory=list)
    #: Each stub that the merge of a job in sections dropped.
    dropped_stubs: list[DroppedStub] = Field(default_factory=list)
    #: Each stub of a section answer whose values code removed.
    stripped_stubs: list[StrippedStub] = Field(default_factory=list)
    #: Each citation that the repair did not read and that the model lost.
    dropped_citations: list[DroppedCitation] = Field(default_factory=list)
    #: The ID of the zone that code wrote to cover the system, where no
    #: section of a merge states a zone (ADR 0174), or ``None``. The zone
    #: cites no Source, because no Source states it.
    covering_zone: str | None = None
    #: Each attribute that a submitter's answer settled, in the order of the
    #: answers. Left out of a dump where it is empty, so a model with no
    #: attribute answer keeps its bytes.
    answered: list[AnsweredAttribute] = Field(
        default_factory=list, exclude_if=_is_empty
    )
    #: The value that extraction wrote on each attribute that a projection or
    #: an answer writes. An attribute that the list does not name, and that no
    #: answer settled, holds the extracted value itself. Left out of a dump
    #: where it is empty.
    extracted_values: list[ExtractedValue] = Field(
        default_factory=list, exclude_if=_is_empty
    )

    def elements(self) -> list[Element]:
        """All elements in a stable order: :data:`ELEMENT_GROUPS`, each in list
        order."""
        return [element for group in ELEMENT_GROUPS for element in getattr(self, group)]

    def zoned_elements(self) -> list[ZonedElement]:
        """The elements that carry a ``trust_zone``, in a stable order."""
        return [*self.external_entities, *self.processes, *self.data_stores]

    def get(self, element_id: str) -> Element | None:
        """Look up an element by ID, or None if absent.

        The convenience form, for a caller holding a model and one ID. It
        builds a whole :class:`ModelIndex` to answer, exactly as
        :func:`~katra.grounding.verify_quote` folds a whole source
        to answer one quote, so that how an element is found by ID is written
        down once. A caller that asks for one element for each item of a short
        list, such as the answer check of :mod:`katra.fact_writes`, takes this
        form. A caller that reads many elements of one model builds the index
        once.

        What the convenience costs is the index's fixed part: 2.4 us on a
        five-element model, against 0.6 us for the element walk alone. The walk
        is what grows with the model, so the share falls as the model gets
        bigger.
        """
        return ModelIndex.of(self).get(element_id)

    def attribute_value(self, element_id: str, attribute: str) -> object:
        """The value that the element ``element_id`` holds on ``attribute``,
        or ``None`` where the model holds no such element or the element no
        such attribute."""
        return getattr(self.get(element_id), attribute, None)

    def capability_facts(self) -> dict[str, CapabilityFact]:
        """What the statements say about each capability they name.

        A capability that one statement says is present and another says is
        absent is ``unknown``: the sources disagree, and this rule does not pick
        a side. A capability no statement names is left out, which a reader
        takes as ``unknown``. Each fact's evidence is the quotes that stated it.
        """
        stated: dict[str, dict[Presence, list[str]]] = {}
        for statement in self.capabilities:
            quotes = stated.setdefault(statement.capability, {}).setdefault(
                statement.state, []
            )
            quote = f"{statement.source_label}: {statement.source_excerpt}"
            if statement.origin == "field":
                quote = f"{quote} ({statement.basis})"
            quotes.append(quote)
        facts = {}
        for key, states in stated.items():
            if len(states) == 1:
                ((state, quotes),) = states.items()
                facts[key] = CapabilityFact(key, state, tuple(quotes))
            else:
                facts[key] = CapabilityFact(key, "unknown")
        return facts

    def assumed_zone_elements(self) -> frozenset[str]:
        """Every element whose ``trust_zone`` the service inferred rather than read.

        The one reader of that question. A zone is inferred when the model
        records an :class:`Assumption` naming the element and
        :data:`ZONE_ATTRIBUTE`; the gate resolves both, so an entry here names
        an element this model holds and an attribute that holds a value.

        **Every basis, not only a disagreement.** Extraction infers a zone from
        silence far more often than from two sources that conflict, and both
        readings put a zone on the record that the input never stated. The rule
        is a property of the entry rather than of the prose behind it, so it
        needs no basis parsed to decide.
        """
        return frozenset(
            assumption.element_id
            for assumption in self.assumptions
            if assumption.attribute == ZONE_ATTRIBUTE
        )

    def stated_protocol_flows(self) -> Iterator[DataFlow]:
        """The flows whose protocol the sources state, not one the model assumed.

        **The one reader of whether a flow's protocol counts as a basis for a
        value this service writes.**
        :func:`~katra.protocol_defaults.with_protocol_defaults` and
        :mod:`katra.field_capabilities` derive a value from a protocol, and a
        value derived from an assumed protocol would be an assumption built on
        an assumption. A rule of a framework reads every flow's protocol
        through the typed graph: an assumed one is part of the model a lane
        reads, with its :class:`Assumption` beside it.
        """
        inferred = {a.element_id for a in self.assumptions if a.attribute == "protocol"}
        return (flow for flow in self.data_flows if flow.id not in inferred)

    def assumed_attributes(self) -> frozenset[tuple[str, str]]:
        """Each element ID and attribute that an :class:`Assumption` names."""
        return frozenset(
            (assumption.element_id, assumption.attribute)
            for assumption in self.assumptions
        )

    def boundary_crossings(self) -> list[BoundaryCrossing]:
        """Derive boundary crossings mechanically. Requires a valid model.

        Raises ValueError on a dangling flow endpoint — derivation on an
        invalid model would produce misleading framework input, so it fails
        closed instead of skipping.

        **Three outcomes, not two.** Both zones known and different is a
        crossing; both known and equal is not; either unknown is an
        *undecidable* crossing, which carries ``decided=False`` and the unknown
        zone as it stands. An endpoint the sources never placed is a value here
        rather than a refusal, so an unplaced component still reaches a reader.

        Each crossing also names the endpoints whose zone was inferred, read
        from :meth:`assumed_zone_elements`. A crossing that both zones state
        outright names none, which is the ordinary case.
        """
        zone_by_id = {
            element.id: element.trust_zone for element in self.zoned_elements()
        }
        assumed = self.assumed_zone_elements()
        crossings = []
        for flow in self.data_flows:
            for endpoint in (flow.source, flow.destination):
                if endpoint not in zone_by_id:
                    raise ValueError(
                        f"cannot derive crossings: flow {flow.id!r} endpoint "
                        f"{endpoint!r} is not a zoned element in this model"
                    )
            crossing = BoundaryCrossing(
                flow_id=flow.id,
                source_zone=zone_by_id[flow.source],
                destination_zone=zone_by_id[flow.destination],
                assumed_endpoints=[
                    endpoint
                    for endpoint in (flow.source, flow.destination)
                    if endpoint in assumed
                ],
            )
            if crossing.decided and crossing.source_zone == crossing.destination_zone:
                continue
            crossings.append(crossing)
        return crossings

    def shared_names(self) -> dict[str, list[str]]:
        """Name slugs more than one zoned element claims, mapped to their IDs.

        An element ID is ``type:name-slug``, so two elements of *different*
        types can share a name and still hold distinct IDs. The gate's
        ``duplicate-id`` rule compares whole IDs, so it passes them cleanly.
        That pair is what ``extract.md``'s "nothing gets two types" warns
        about: one real thing transcribed twice, once as a process and once as
        a store.

        **A suspicion, never a verdict.** It is not always wrong — a system
        really can run a process and keep a store that share a name — so this
        returns what it found and rules on nothing. Nothing routes on it; see
        :class:`~katra.claims.SharedElementName` for where it lands
        and why it is marked rather than failed.

        Reads IDs rather than names because the gate has already pinned every
        ID to :func:`derive_element_id`, which is the name slug by
        construction. Same-type collisions never appear here: two elements of
        one type sharing a name hold the *same* ID, which is ``duplicate-id``'s
        to report.

        Zoned elements only. A trust boundary is a zone rather than a thing in
        the system, so a boundary and a process sharing a name is ordinary
        naming rather than a doubled transcription. Flows are excluded by that
        logic and a stronger one: a flow ID is built from its endpoints, so it
        is never a bare type-and-name pair.
        """
        by_slug: dict[str, set[str]] = {}
        for element in self.zoned_elements():
            by_slug.setdefault(id_slug(element.id), set()).add(element.id)
        return {
            slug: sorted(ids) for slug, ids in sorted(by_slug.items()) if len(ids) > 1
        }


@dataclass(frozen=True)
class ModelIndex:
    """The lookup of an element by its ID, which a validated model answers
    repeatedly, computed once.

    The question walks the whole model to answer. :meth:`SystemModel.get`
    builds an index for one question.

    **Built by an explicit call rather than cached on the model.**
    :func:`normalize_element_ids` rewrites element IDs in place, so an index a
    model kept would answer for the IDs the model held before the rewrite, and
    no call site would say so. A caller builds one from the model it is about to
    read many times, which makes it a snapshot of that model by construction:
    the model it indexes has already been through the validity gate, and no
    later pass mutates it.
    """

    #: Every element of the model, by ID.
    elements: Mapping[str, Element]

    @classmethod
    def of(cls, model: SystemModel) -> ModelIndex:
        """Index one validated model. The model is read, never held."""
        return cls(
            elements=MappingProxyType(
                {element.id: element for element in model.elements()}
            )
        )

    def get(self, element_id: str) -> Element | None:
        """Look up an element by ID, or ``None`` if absent."""
        return self.elements.get(element_id)


# An element ID as it appears inside prose. Flows carry a second segment and
# nothing else does, so the two shapes are spelled separately rather than as one
# optional group that would read ``store:orders-db:anything`` as a store.
#
# Built from the element classes' own ``id_prefix``, so a sixth element type
# joins this pattern by existing rather than by someone remembering. Matched
# case-insensitively and snapped afterwards by every reader, for the reason
# every other reference is: the spelling is not the claim. It lives here, with
# the ID grammar, because its two readers -- the fan-in and the coverage
# account -- import each other's neighbours and neither may import the other.
_FLOW_PREFIX = DataFlow.id_prefix
_OTHER_PREFIXES = sorted(
    element.id_prefix for element in get_args(Element) if element is not DataFlow
)
_SLUG = r"[a-z0-9-]+"
# Its own slug, looser than the grammar's on purpose — see the docstring — but
# the flow **delimiter** comes from :data:`FLOW_DELIMITER` rather than being
# spelled again. That is the fact two readers would disagree about: a prose
# reader still splitting a flow ID on a colon would find its first endpoint and
# report the rest as a second citation.
_MENTION_PLAIN = rf"(?:{'|'.join(_OTHER_PREFIXES)}):{_SLUG}"
_MENTION_FLOW = (
    rf"{_FLOW_PREFIX}:{_MENTION_PLAIN}{FLOW_DELIMITER}"
    rf"{_MENTION_PLAIN}{FLOW_DELIMITER}{_SLUG}"
)
_MENTION_RE = re.compile(
    rf"\b(?:{_MENTION_FLOW}|{_MENTION_PLAIN})",
    re.IGNORECASE,
)


def mentioned_ids(description: str) -> list[str]:
    """Every element ID a description names in prose, in the order written.

    Deliberately narrow: a token has to open with one of the five real type
    prefixes and a colon, which is a shape ordinary English does not produce —
    ``"Process: the web app"`` has a space and does not match. The drawback of
    that narrowness is a miss rather than a false alarm, which is the right way
    round for a check whose output annotates a finding a human will read.

    Measured over the 18 hand-authored descriptions in STRIDE's own lane
    exemplars, the closest thing the repo holds to real agent prose: **24 distinct IDs
    extracted, 0 of them spurious** — every token found is one of the two
    exemplar systems' 24 real element IDs, and all 24 are found. Small, and the
    only corpus of threat descriptions that exists; enough to say the pattern
    reads prose without inventing citations in it.

    Trailing hyphens are trimmed because prose runs an ID into an em-dash
    substitute more often than a real slug ends in one; ``normalize_name``
    strips them, so no legal ID ends in a hyphen anyway.
    """
    return [match.group().rstrip("-") for match in _MENTION_RE.finditer(description)]


#: A field of a :class:`SystemModel` that holds elements.
ElementGroup = Literal[
    "external_entities", "processes", "data_stores", "data_flows", "trust_boundaries"
]

#: The five fields of a :class:`SystemModel` that hold elements, in the order
#: :meth:`SystemModel.elements` walks them. ``tests/test_system_model.py`` holds
#: them to the model's own fields — every list-typed field whose items are an
#: element — so a sixth group joins here, the walk and the repair overlay
#: together, or fails that test.
ELEMENT_GROUPS: tuple[ElementGroup, ...] = get_args(ElementGroup)

#: The groups of :data:`ELEMENT_GROUPS` that hold a zoned element: an element
#: that a data flow runs between and a trust boundary holds.
# partial: no data flow runs between elements of another group
ZONED_GROUPS: tuple[ElementGroup, ...] = (
    "external_entities",
    "processes",
    "data_stores",
)


def answered_places(model: SystemModel) -> frozenset[tuple[str, str]]:
    """Each ``(element_id, attribute)`` that a submitter's answer settled.

    **The one reader of "an answer settled this attribute".** The projection
    writes no such attribute, and the gate accepts a superseded row behind it
    (ADR 0180, sections 5 and 6).
    """
    return frozenset((entry.element_id, entry.attribute) for entry in model.answered)


def dumped_elements(model: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """Each element of ``model``, a dumped System Model, in the order of
    :data:`ELEMENT_GROUPS`."""
    for group in ELEMENT_GROUPS:
        yield from model.get(group, ())


def dumped_ids(model: Mapping[str, Any]) -> set[str]:
    """The ID of each element of ``model``, a dumped System Model."""
    return {element["id"] for element in dumped_elements(model)}


def dumped_element(
    model: Mapping[str, Any], element_id: str
) -> Mapping[str, Any] | None:
    """The element ``element_id`` of ``model``, a dumped System Model, or
    ``None``."""
    return next(
        (element for element in dumped_elements(model) if element["id"] == element_id),
        None,
    )


def duplicate_ids(elements: Iterable[Element]) -> dict[str, int]:
    """Each element ID more than one element carries, with how many carry it.

    The one reader of "is this ID unique": the validity gate reports each
    entry as ``duplicate-id``, and :func:`normalize_element_ids` refuses to
    rewrite a reference through one, because an ID two elements carry names
    neither of them.
    """
    counts = Counter(element.id for element in elements)
    return {
        element_id: count for element_id, count in sorted(counts.items()) if count > 1
    }


def _rewrite_id(
    element: Element, rewrites: dict[str, str], ambiguous: Collection[str]
) -> None:
    """Overwrite one element's ID with its derived form, recording the change.

    A name that normalizes to an empty slug has no derived form; the emitted ID
    is left alone, and the validity gate refuses the element as ``empty-slug``
    rather than this pass guessing at it.

    An emitted ID in ``ambiguous`` — one more than one element arrived with —
    still gives way to the derived ID, because the name is authoritative, but
    the change is **not recorded**: a rewrite table entry for it would bind
    every reference to whichever element was rewritten last, and a reference
    to an ID two elements carried is a reference the source left ambiguous.
    """
    try:
        derived = derive_element_id(element)
    except ValueError:
        return
    if derived != element.id:
        if element.id not in ambiguous:
            rewrites[element.id] = derived
        element.id = derived


#: The type prefixes a flow endpoint may carry: the zoned elements' own.
# partial: an element of another type sits in no zone
ENDPOINT_PREFIXES: frozenset[ElementPrefix] = frozenset(
    element.id_prefix for element in get_args(ZonedElement)
)


def follow_by_slug(
    endpoint: str,
    named: Collection[str],
    zoned: Iterable[str],
) -> str:
    """The element ID a flow endpoint follows under ADR 0089, else the endpoint.

    The one reader of the rule. An endpoint follows the one zoned element ID
    that carries its slug when the endpoint names no element (``named`` holds
    every ID that names one, or more than one) and its prefix is in
    :data:`ENDPOINT_PREFIXES`. ``zoned`` holds one ID per zoned element, so a
    slug two elements carry gives two candidates and the endpoint stays as
    written for the gate to report.
    """
    slug = id_slug(endpoint)
    if endpoint in named or id_prefix(endpoint) not in ENDPOINT_PREFIXES:
        return endpoint
    candidates = [element_id for element_id in zoned if id_slug(element_id) == slug]
    return candidates[0] if len(candidates) == 1 else endpoint


def stub_targets(element_ids: Iterable[str]) -> dict[str, list[str]]:
    """Each of ``element_ids`` that a stub may follow by its slug, by slug:
    an ID of an endpoint class (:data:`ENDPOINT_PREFIXES`), in the order of
    ``element_ids``. Indexed once, so each stub reads only the IDs of its own
    slug.

    The merge of a job in sections and the repair that keeps its
    ``dropped_stubs`` call :func:`follow_by_slug` over the IDs of a stub's
    slug."""
    targets: dict[str, list[str]] = {}
    for element_id in element_ids:
        if element_prefix(element_id) in ENDPOINT_PREFIXES:
            targets.setdefault(id_slug(element_id), []).append(element_id)
    return targets


def normalize_element_ids(
    model: SystemModel, source_labels: Collection[str] = ()
) -> SystemModel:
    """Return a copy whose IDs are derived from names, references rewritten.

    An element ID is a pure function of type and name, so a model that emits
    both is being asked to keep two fields in agreement by hand — a mechanical
    constraint that belongs in code. This is derivation, not repair: it decides
    nothing the emitting model knew and the gate does not know, and it reads no
    source text.

    Names are authoritative and IDs follow. An emitted ID is therefore only a
    *link*: every reference to it — ``trust_zone``, flow endpoints, and the
    ``element_id`` of an assumption, an excerpt repair and a dropped citation
    — is rewritten to the derived ID, so a
    self-consistent model stays self-consistent. A flow endpoint that names no
    element, but whose slug exactly one zoned element carries under another
    type, follows that element through :func:`follow_by_slug`: the model named
    the thing and mistyped its prefix, which is the one mismatch a slug settles
    (ADR 0089). Every other dangling reference is left untouched for the gate
    to report.

    Normalization can make two elements collide on one derived ID. That is a
    real defect surfacing, not one introduced: two elements sharing a name are
    the class/instance duplication the gate's ``duplicate-id`` rule exists to
    catch.

    The reverse collision — two elements that *arrived* with one ID and
    different names — is never resolved here. Each element takes its own
    derived ID, and every reference to the shared emitted ID is left as it
    was, so the gate reports it dangling beside the ``duplicate-id`` that
    :func:`~katra.validation.parse_and_validate` raises for the
    emitted ID. Rewriting through that ID would bind ``A calls B`` to
    ``B calls B`` and report nothing, which is the silent wrong binding this
    pass has to be incapable of (#961).

    ``source_labels`` extends the same idea to the one reference an element
    carries that points *outside* the model: a citation's ``label`` naming one of
    the job's sources. It is snapped to the job's own spelling
    (:func:`~katra.references.canonical`) for the reason IDs are
    derived — which spelling of a name arrived is mechanical — and by the same
    rule, a label naming no source is left untouched for the gate to report.
    The caller's label is never rewritten; the *model's echo of it* is, so the
    report cites the bytes the caller actually submitted.

    An asset tag in :data:`NO_ASSET_TAG` is dropped for the same reason: it is
    a spelling of the empty list, so it decides nothing. Every other tag
    outside :data:`CORE_ASSET_TAGS` stays for the gate to report.
    """
    normalized = model.model_copy(deep=True)
    zoned = normalized.zoned_elements()
    rewrites: dict[str, str] = {}
    # Read before any ID moves, over every element: a flow can be referenced
    # too, by an assumption, so its emitted ID is held to the same rule.
    ambiguous = duplicate_ids(normalized.elements())

    non_flows: list[Element] = [*zoned, *normalized.trust_boundaries]
    for element in non_flows:
        _rewrite_id(element, rewrites, ambiguous)

    for element in zoned:
        element.trust_zone = rewrites.get(element.trust_zone, element.trust_zone)

    # Flows last: a flow's derived ID is built from its endpoints' IDs, so the
    # endpoints have to carry their derived values before it is computed.
    # An emitted ID two elements arrived with names elements, so the slug rule
    # never moves it: it stays dangling beside its ``duplicate-id``.
    named = {element.id for element in non_flows} | ambiguous.keys()
    zoned_ids = [element.id for element in zoned]
    for flow in normalized.data_flows:
        for field in ("source", "destination"):
            endpoint = getattr(flow, field)
            followed = rewrites.get(endpoint, endpoint)
            setattr(
                flow,
                field,
                follow_by_slug(followed, named, zoned_ids),
            )
        _rewrite_id(flow, rewrites, ambiguous)

    records: list[Assumption | ExcerptRepair | DroppedCitation] = [
        *normalized.assumptions,
        *normalized.excerpt_repairs,
        *normalized.dropped_citations,
    ]
    for record in records:
        record.element_id = rewrites.get(record.element_id, record.element_id)

    if source_labels:
        for element in normalized.elements():
            for citation in element.citations:
                citation.label = canonical(citation.label, source_labels) or (
                    citation.label
                )
        for statement in normalized.capabilities:
            statement.source_label = (
                canonical(statement.source_label, source_labels)
                or statement.source_label
            )

    for element in normalized.elements():
        element.assets = [
            tag for tag in element.assets if tag.strip().lower() not in NO_ASSET_TAG
        ]

    return normalized
