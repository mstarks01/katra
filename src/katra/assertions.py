"""A source-backed assertion: one scoped statement, with the span that supports it.

The **System Model** holds one string per security-relevant attribute, and every
rule reads its leading token. `docs/research/assertion-readers.md` measures what
that costs: across the 13 blessed models, **ten of the 21 stated mechanism values
state an absence, and the evidence catalog offers nothing for any of the ten**.
"no MFA", "never rotated", "dataset-wide grant with no column-level restriction"
— each reads as a present control, because a present control is all the field
can say.

This module is the catalog those facts belong in. An **Assertion** says that a
**Source** stated something about a **Subject**, in one **Predicate**, at one
**Scope**, and it carries the span of the source that says so. It never says the
deployed system behaves that way. Source-backed is not verified.

[ADR 0034](../../docs/adr/0034-an-assertion-is-a-scoped-fact-with-a-support-span.md)
rules the contract. Five of its rules are structural here rather than written
down for somebody to remember:

**An unknown is a row.** Every predicate admits :data:`ABSENT` and
:data:`UNKNOWN` beside its own vocabulary, and an ``unknown`` carries a
:data:`UnknownReason`. So a bound that stops the work writes ``truncated``
rather than dropping a fact, and absence from the catalog means a predicate
nobody asked about — never an absent control.

**A conflict is derived.** :func:`conflicts` reads the rows. Nothing stores a
conflict record, because a stored record and the rows behind it are two readers
of one rule.

**Code locates a span.** :func:`support_span` is the only way to build one:
:mod:`katra.grounding` decides whether the quote is in the source and
where, and this records the offsets it found. A model proposes words. It never
states an offset.

**A basis names what it requires.** ``stated`` needs a span, ``inferred`` needs
premises, and ``derived`` needs a rule. :func:`catalog_issues` is where each is
checked.

**No model judge.** :attr:`Assertion.assessment` starts at ``unchecked`` and only
a reader measured against independent labels may move it. An extractor's own
word that a value follows from a quote is the claim under test, not the answer.

Scope of this module
====================

The schema, the registry, the identity rule and the deterministic checks. The
assertion pass produces the catalog (ADR 0075). The checks here return their
own :class:`CatalogIssue` rather than a
:class:`~katra.validation.ValidationIssue`, because ``IssueCode`` is
the closed set of ways an *extraction* is refused, and
``tests/test_prompt_lints.py`` holds every member of it to a rule in
``prompts/extract.md``.

Model output is untrusted input (OWASP LLM05). Every field is bounded, the
counts are bounded, no regular expression is compiled from a value, and a check
that cannot be made answers with an issue rather than with a pass.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from types import MappingProxyType
from typing import Annotated, Final, Literal, NamedTuple, Protocol, Self, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    create_model,
    field_validator,
    model_validator,
)

from katra.analysis import (
    ControlAttribute,
    ControlState,
    held_state,
    held_text,
)
from katra.characters import plain_name
from katra.errors import error_place
from katra.grounding import (
    IndexedSource,
    ambiguous_quote,
    fragments,
    holding_label,
    index_source,
    keeps_text,
    locate_quote,
    normalize,
    verify_quote,
)
from katra.merge import Voice, same_voice
from katra.model_size import clipped
from katra.parsing import Sha256Hex, member, table_entry
from katra.readings import TypedDfd, reading_nodes
from katra.references import canonical
from katra.sections import PlanSection, SectionVoice, plan_sections, section_voices
from katra.sources import (
    ANSWERS_LABEL,
    MAX_LABEL_CHARS,
    SourceKind,
    check_answer_quotes,
    text_digest,
)
from katra.system_model import (
    ABSENT_WORD,
    ASSUMPTION_MAX_CHARS,
    CONTROL_FIELDS,
    CONTROL_VALUE_MAX_CHARS,
    ELEMENT_CLASSES,
    ELEMENT_ID,
    ELEMENT_ID_MAX_CHARS,
    EXCERPT_MAX_CHARS,
    UNKNOWN,
    Assumption,
    DataClassification,
    DataFlow,
    ElementControl,
    ExtractedValue,
    SystemModel,
    TrustBoundary,
    ZonedElement,
    answered_places,
    control_from_text,
    element_prefix,
    id_prefix,
    make_element_id,
    slug_or_none,
)
from katra.validation import IssueCode, ValidationIssue, placed_zones, validate

__all__ = [
    "ABSENT",
    "ANSWER_ISSUES",
    "CATALOG_REFUSALS",
    "CROSS_CONFLICTS",
    "EQUIVALENT_FACTS",
    "EXTRACTED",
    "FACET_ANSWERS",
    "GATE_REFUSALS",
    "MAX_ASSERTIONS",
    "MAX_JOB_ASSERTIONS",
    "MAX_PREMISES",
    "MAX_QUALIFIERS",
    "MAX_SPANS",
    "MAX_SUBJECTS",
    "PROJECTION_EFFECT",
    "PROJECTION_VERSION",
    "QUALIFIED_SPELLING",
    "REGISTRY",
    "REGISTRY_VERSION",
    "REJECTING",
    "SECTION_ISSUES",
    "SETTLING_REASONS",
    "SPAN_REFUSALS",
    "UNIVERSAL_TERMS",
    "Answer",
    "AnswerAt",
    "AssertCall",
    "Assertion",
    "AssertionCatalog",
    "AssertionProposal",
    "AssertionRecord",
    "Basis",
    "CatalogIssue",
    "CatalogIssueCode",
    "CatalogProposal",
    "CatalogStatus",
    "Conflict",
    "ConflictKind",
    "Contradiction",
    "FacetAnswer",
    "Origin",
    "OwnerQuestion",
    "Predicate",
    "PredicateName",
    "ProjectedField",
    "Projection",
    "ProjectionOutcome",
    "ProjectionReason",
    "ProjectionRejections",
    "ProjectionStatus",
    "ProtectiveAnswer",
    "Qualifier",
    "QualifierKind",
    "Quarantined",
    "QuoteProposal",
    "RowRefusal",
    "SpanSource",
    "Subject",
    "SubjectType",
    "SupportSpan",
    "UnknownReason",
    "admissible",
    "answers_of",
    "apply_projection",
    "assertion_id",
    "attribute_answer_supersedes",
    "catalog_issues",
    "catalog_of",
    "conflicts",
    "contradicted",
    "contradicted_attributes",
    "contradiction_issues",
    "contradictions",
    "disagree",
    "disputed",
    "element_subject",
    "graph_subject_type",
    "graph_value",
    "guarded_projections",
    "held_open_attributes",
    "hidden_qualifications",
    "missing_value",
    "offered",
    "opposes_attribute_answer",
    "parse_predicate",
    "parse_subject_type",
    "place_identity",
    "plain_subject",
    "project",
    "projected_attribute",
    "projection_fields",
    "projection_rejections",
    "proposal_schema",
    "qualified",
    "quarantine",
    "referent_type",
    "rows_by_assertion",
    "settled",
    "snap_subject",
    "span_source",
    "spans_for",
    "states_missing",
    "states_present",
    "states_value",
    "subject_id",
    "support_span",
    "uncontradicted",
    "with_extracted_values",
    "with_values_of_extraction",
    "writes_an_answer",
]

#: The registry's version. It keys every assertion identity, so a step re-keys
#: the whole catalog by recomputation, and not by a migration.
#:
#: Step it when a covered part of :data:`REGISTRY` changes, because each one
#: changes what a row means. The covered parts are the key of each predicate,
#: its ``subjects``, ``value``, ``terms``, ``refers_to``, ``requires``,
#: ``stated_only``, ``multiplicity``, ``projects_into`` and ``extracted``, and
#: the ``protects`` and ``values`` of its ``asked``. The table
#: :data:`EQUIVALENT_FACTS` is a covered part too. The wording needs no step:
#: ``meaning``, ``question``, and the ``question`` and ``statement`` of
#: ``asked``. ``tests/test_assertions.py`` pins a digest of the covered parts
#: beside this number, and fails when the digest changes and the number does
#: not.
#:
#: Predicates whose meaning is easy to misread:
#:
#: * ``data-classification`` is a closed term: ``public``, ``internal`` or
#:   ``confidential``, the tiers ``prompts/extract.md`` gives the graph field it
#:   projects into. A list of contents reads as no classification to the signed
#:   reference, the extraction contract and ASVS's classified-store rule (#926).
#: * ``network-membership`` has the placement rule of its graph field.
#: * ``origin-verification`` asks whether a receiver checks who supplied what it
#:   took. ``destination-verification`` asks the opposite question, and
#:   ``signature-verification`` names a signature (#1053).
#: * ``credential-revocation`` and ``credential-lifetime`` record how long a
#:   credential's window is and whether anyone can shorten it, apart from the
#:   closed ``credential-expiry`` value (#1054).
#: * ``record-attribution`` and ``content-validation`` (#1242) say which writer
#:   a record names, and whether anything validates content beyond its schema.
#: * A predicate with :attr:`Predicate.asked` is a part of a question kind that
#:   an owner answers (ADR 0117). One whose ``extracted`` is false has only the
#:   rows that an owner's answer or a Control writes.
REGISTRY_VERSION = 10

#: The projection's version: which graph attribute each predicate is
#: authoritative for, and what :func:`project` does when the rows do not fit one
#: attribute's single unscoped string.
#:
#: **Its own number, because the projection's rules are not in the registry.**
#: :func:`projection_fields` is read off :data:`REGISTRY`, so a predicate's
#: target moves with a registry bump — but the loss rules live in :func:`project`
#: and can change with no registry change beside them. One number for both
#: would call two different projections identical.
#:
#: Bumped whenever a predicate's ``projects_into`` moves, when :func:`project`
#: changes which rows reach an attribute or what it writes when they do not fit,
#: or when :func:`contradictions` changes which rows it compares with the
#: attribute, because a report's ``graph-contradiction`` issues are re-derived
#: under this number.
#: Recorded on :class:`AssertionRecord`, whose docstring holds the reason it is
#: there rather than on the envelope: a job that ran no assertion pass projected
#: nothing, and a version recorded for a projection that never ran is a fact
#: with no consequence.
#:
#: Version 2: two conflicting values write ``unknown`` with a
#: :data:`ProjectionReason` rather than one of the two (#937).
#:
#: Version 3: a declining projection does not leave a definite attribute
#: authoritative (#926). A conflict, a scoped value and a row a reviewer set
#: aside write a qualified ``unknown`` into the attribute; and two compatible
#: values keep the attribute and are cited as rows instead.
#: :data:`PROJECTION_EFFECT` is the table.
#:
#: Version 4: a hedge differs from silence. A source that *said* it was unsure
#: writes a qualified ``unknown`` over a definite extracted value, and silence
#: does not (#926).
#:
#: Version 5: an unchecked row does not close a lead. Where the attribute reads
#: unknown or absent, a stated value from rows nobody marked ``supported``
#: never writes the control (:func:`_unchecked_over_lead`).
#:
#: Version 6: a submitter's answer settles an attribute beside scoped rows. An
#: unscoped row that quotes the answers Source outranks every other row
#: (:func:`writes_an_answer`), and the scoped rows stay in the catalog as the scoped
#: facts they state (#1289, F5).
#:
#: Version 7: only an answer that may state its value lifts the unchecked guard
#: (:func:`_drives_value`). An answer a reviewer set aside, or an answer of
#: ``unknown``, leaves an unchecked row under the guard (#2270).
#:
#: Version 8: :func:`contradictions` compares the state of each row that states
#: the attribute's value, not the projected value (#2270). Four more shapes
#: beside an opposite attribute are a ``graph-contradiction`` issue: two
#: ``compatible`` rows; rows of ``several-values`` or of ``several-predicates``
#: in one state; and an unscoped row beside a scoped one. The record compares
#: the rows with the model before the projection, so it names each of them;
#: against the projected model, the last three remain only where the validity
#: gate refuses the projection. An issue names a row that states the value.
#:
#: Version 9: the unchecked guard leaves a stated absence (#2307 N3). Over an
#: attribute nobody stated, it writes a qualified ``unknown``. Over a stated
#: absence, the absence stays, so :func:`contradicted` holds the row open, as
#: it holds two rows beside one absence.
#:
#: Version 10: a row that an answer superseded reaches no attribute, and
#: :func:`contradictions` does not compare it (ADR 0180, section 5). Such a
#: row is not in :attr:`AssertionCatalog.entries`.
#:
#: **A rule that changes no stored result needs no step.** The unchecked guard
#: counts a review only for the value and the scope of its own row (#3104).
#: Version 10 covers that rule: no code of the service writes a reviewed row, so
#: the rule changes the result of no stored Report. A step makes the load refuse
#: each stored Report of the earlier version.
PROJECTION_VERSION = 10

#: The value that says a source stated this fact is **not there**. A positive
#: statement about an absence, which :attr:`Assertion.basis` then attributes:
#: ``stated`` is the source saying no, ``inferred`` is this service saying so.
ABSENT: Final = "absent"

#: The two values that every predicate admits beside its own vocabulary.
UniversalTerm = Literal["absent", "unknown"]

#: Each :data:`UniversalTerm`. ``UNKNOWN`` is the same sentinel the System
#: Model uses, imported rather than respelled.
UNIVERSAL_TERMS: frozenset[UniversalTerm] = frozenset({ABSENT, UNKNOWN})

#: What an assertion is about. ``component``, ``interaction`` and ``zone`` are
#: the graph's, and such a subject's ID **is** an **Element ID** — the binding
#: is the identity rather than a second field beside it, so the two can never
#: disagree. The other three are this layer's own, so a shopper account class
#: carries a fact without an invented Process to hold it.
SubjectType = Literal[
    "component",
    "interaction",
    "zone",
    "principal",
    "credential",
    "artifact",
]

#: Every subject type.
_SUBJECT_TYPES: tuple[SubjectType, ...] = get_args(SubjectType)


def parse_subject_type(value: str) -> SubjectType:
    """``value`` as a subject type, or raise :class:`ValueError` naming it."""
    found = member(value, _SUBJECT_TYPES)
    if found is None:
        raise ValueError(f"unknown subject type {value!r}")
    return found


#: What a **Scope** qualifier says. Closed, because a reader routes on it.
QualifierKind = Literal[
    "principal", "operation", "resource", "environment", "condition"
]

#: Where an assertion's value comes from.
Basis = Literal["stated", "inferred", "derived"]

#: The bases a model may propose. ``derived`` is a value a rule in code wrote,
#: so a proposal that claims it is refused by the schema the provider reads.
ProposedBasis = Literal["stated", "inferred"]

#: Whether anything checked that the support *supports* the value. It starts at
#: ``unchecked`` and no extractor may move it.
Assessment = Literal["unchecked", "supported", "unsupported", "unresolved"]

#: Who wrote a row. ``assertion-pass`` is a row :func:`_resolve` builds
#: from a proposal: the assertion pass's, or a corpus reference's. ``answer`` is
#: a row code writes from a submitter's answer to a question this service asked.
#: ``reading`` is a ``network-membership`` row code writes for each zone that a
#: confirmed reading places (ADR 0162).
Origin = Literal["answer", "assertion-pass", "reading"]


class Originated(Protocol):
    """A catalog row, or an observation of the typed graph that a row gives:
    each names the writer of its value in ``origin``."""

    @property
    def origin(self) -> Origin: ...


#: Why a value is :data:`UNKNOWN`. ``silent`` is a source that does not answer,
#: ``hedged`` is a speaker who voiced uncertainty, ``unmeasured`` is a predicate
#: nobody asked about, and ``truncated`` is a bound that stopped the work. The
#: last is what makes a bound reportable: an overflowing run writes rows it
#: could not fill rather than a model that looks complete.
UnknownReason = Literal["silent", "hedged", "unmeasured", "truncated"]

#: The reasons a model may propose. ``unmeasured`` and ``truncated`` describe
#: the work, not the source, so code writes them and the schema refuses them.
ProposedReason = Literal["silent", "hedged"]

#: How a predicate's value is read.
ValueKind = Literal["text", "term", "reference"]

#: A graph field a predicate projects into.
ProjectedField = Literal[ControlAttribute, "trust_zone"]

#: The name of each predicate of :data:`REGISTRY`.
PredicateName = Literal[
    "authentication-mechanism",
    "credential-presented",
    "mfa-requirement",
    "authorization-grant",
    "credential-sharing",
    "credential-rotation",
    "credential-custody",
    "credential-expiry",
    "credential-lifetime",
    "credential-revocation",
    "transport-encryption",
    "storage-encryption",
    "data-classification",
    "signature-verification",
    "origin-verification",
    "destination-verification",
    "internet-exposure",
    "network-membership",
    "administrative-authority",
    "tenant-ownership",
    "record-attribution",
    "content-validation",
    "represented-by",
    "capacity-limits-rate",
    "capacity-limits-size",
    "capacity-limits-concurrency",
    "capacity-limits-quota",
    "audit-evidence-record-protected",
    "authorization-scope-checks-each-request",
    "authorization-scope-least-privilege",
    "authorization-scope-checks-ownership",
    "stored-copy-integrity",
    "stored-copy-access-encrypted",
    "stored-copy-access-restricted",
    "reachability-named-callers",
    "provenance-sender",
    "provenance-integrity",
    "code-execution",
    "physical-access",
    "content-validation-validates",
    "content-validation-encodes",
    "destination",
    "security-configuration-cookies",
    "security-configuration-headers",
    "security-configuration-cross-origin",
    "security-configuration-secret-store",
    "failure-handling-fails-closed",
    "failure-handling-alerts",
    "failure-handling-recovers",
    "update-process-scheduled",
    "update-process-vulnerability-alerts",
    "update-process-tested",
    "data-exposure-minimal-fields",
    "data-exposure-clean-logs",
    "data-exposure-restricted-readers",
]

#: Whether two values of one predicate, at one subject and scope, can both hold.
Multiplicity = Literal["one", "many"]

#: Which ID prefixes each subject type accepts. A graph-bound type's prefixes
#: are read off the element classes, so a renamed prefix moves this with it.
SUBJECT_PREFIXES: Mapping[SubjectType, frozenset[str]] = MappingProxyType(
    {
        "component": frozenset(element.id_prefix for element in get_args(ZonedElement)),
        "interaction": frozenset({DataFlow.id_prefix}),
        "zone": frozenset({TrustBoundary.id_prefix}),
        "principal": frozenset({"principal"}),
        "credential": frozenset({"credential"}),
        "artifact": frozenset({"artifact"}),
    }
)

#: The subject types whose ID is an **Element ID**, and whose subject the model
#: must therefore hold. Derived rather than listed again: a type is graph-bound
#: exactly when its prefixes are the schema's.
# partial: the subject of another type belongs to the assertion layer
GRAPH_BOUND: frozenset[SubjectType] = frozenset(
    subject_type
    for subject_type, prefixes in SUBJECT_PREFIXES.items()
    if prefixes <= frozenset(ELEMENT_CLASSES)
)


def graph_subject_type(element_id: str) -> SubjectType | None:
    """The graph-bound subject type whose ID ``element_id`` is, or ``None``."""
    prefix = element_prefix(element_id)
    return next(
        (
            subject_type
            for subject_type in GRAPH_BOUND
            if prefix in SUBJECT_PREFIXES[subject_type]
        ),
        None,
    )


# --- Bounds ----------------------------------------------------------------
#
# Blast-radius guards rather than quality thresholds, in the shape
# ``model_size.MAX_ELEMENTS`` already uses: every artifact downstream scales
# with these counts, and a catalog is model output. Where the model schema's
# own ``max_length`` would answer, a gate rule answers instead, so the message
# names the count a writer can act on.

#: The most assertions that one call of the assertion pass may propose. A
#: model of 150 elements — the element cap — at three assertions each, with
#: room for the principals and credentials the graph has no node for.
#: Awaiting evidence, like the element cap: what a real extraction emits is
#: #926 Phase 3's measurement. A job in sections makes several calls, and
#: :data:`MAX_JOB_ASSERTIONS` bounds its catalog.
#:
#: It bounds model output, so a row an answer wrote does not count. The answer
#: bounds hold those: a job holds at most ``MAX_HELD_FACTS`` answers, and one
#: answer writes a row for each part of its kind, at most ``MAX_FACETS``, so
#: 4000 rows. The gate read 3776 distinct answer rows in 0.25 s, and 1000 in
#: 0.07 s. On 311 archived reports the largest extracted catalog holds 48 rows,
#: and the largest pause asks 262 questions, so one cap over both would refuse
#: a real job (#2054).
MAX_ASSERTIONS = 500

#: The most rows of a catalog that the extraction wrote, after the rows of
#: one identity merge: the cap of a job in sections, whose calls each propose
#: at most :data:`MAX_ASSERTIONS` (ADR 0174). Above it, code cuts rows by
#: :func:`_within_job_cap`. The gate holds every catalog to it.
MAX_JOB_ASSERTIONS = 2000

#: The most identities that one ``catalog-cut`` issue names. ``rows`` counts
#: the rest.
MAX_CUT_SHOWN = 20

#: The most subjects one catalog may hold: the element cap, plus this layer's
#: own subjects at the same order again.
MAX_SUBJECTS = 300

#: The most support spans one assertion may carry. A discontiguous quote takes
#: one span per fragment, and a statement resting on eight separate spans of the
#: submission is a summary rather than a statement.
MAX_SPANS = 8

#: The most premises one inferred assertion may name.
MAX_PREMISES = 8

#: The most qualifiers one scope may carry, one per :data:`QualifierKind` and
#: one over.
MAX_QUALIFIERS = 6


#: The answer to a part of a question kind that makes it a protection. Most
#: parts protect on "yes"; a part that asks whether a harm can happen protects
#: on "no".
ProtectiveAnswer = Literal["yes", "no"]

#: An answer an owner gives a part of a question kind, beside ``unknown``.
FacetAnswer = Literal["yes", "no", "not applicable"]

#: Each :data:`FacetAnswer`, in the order a page offers them.
FACET_ANSWERS: tuple[FacetAnswer, ...] = get_args(FacetAnswer)


@dataclass(frozen=True)
class OwnerQuestion:
    """How a page asks a predicate as one part of a question kind (ADR 0117)."""

    #: The part as a question, with "it" for the element, or ``None`` for a
    #: ``choice`` kind, whose template asks it.
    question: str | None
    #: The part as a protection that a Control states, with no subject.
    statement: str
    #: The answer that makes the part a protection.
    protects: ProtectiveAnswer
    #: The value of the row that each answer writes. An answer with no value
    #: here writes no row, and stays a line of the answers Source.
    values: Mapping[str, str]


@dataclass(frozen=True)
class Predicate:
    """One registered predicate: what it means, and what a legal row looks like.

    ``meaning`` is the definition, held here rather than in a prompt or a guide
    so that schema validation, the consumers and the evaluation coverage all
    read one sentence. ``projects_into`` names the graph field this predicate
    is authoritative for, or ``""`` where the graph has no field. Whether one
    row reaches that field is :func:`projected_attribute`'s question, because
    the field belongs to an element type and not to every subject.
    """

    meaning: str
    #: The question a page asks where the value is open, with ``{subject}``
    #: where the subject's label goes.
    question: str
    subjects: frozenset[SubjectType]
    value: ValueKind
    terms: frozenset[str] = frozenset()
    #: What a ``reference`` value names. Exactly one subject type, never two:
    #: the model writes a name and code builds the subject ID from it, so a
    #: predicate that admitted two referent types would leave code guessing
    #: which one a name meant. ``tests/test_assertions.py`` holds it to one.
    refers_to: frozenset[SubjectType] = frozenset()
    requires: tuple[str, ...] = ()
    multiplicity: Multiplicity = "one"
    projects_into: ProjectedField | Literal[""] = ""
    #: Whether the sources must *state* this predicate's value, so an inference
    #: is refused rather than recorded.
    #:
    #: **For a predicate whose value is an identification.** Most predicates
    #: describe a subject, and this service inferring one is a conclusion a
    #: reader can weigh by its ``basis``. A predicate that says *this subject
    #: is that element* is different: a wrong one does not produce a weak
    #: fact, it moves every fact about the subject onto the wrong element, and
    #: a reader has no way to see that it moved. A ``stated`` row with a real
    #: value already needs a span the gate verifies against the source text,
    #: so requiring the basis is what puts the identification behind a quote.
    stated_only: bool = False
    #: Whether the assertion pass extracts this predicate. Off by default, so
    #: a new predicate reaches no model input until a row turns it on.
    extracted: bool = False
    #: How a page asks this predicate as a part of a question kind, or
    #: ``None`` where no question kind asks it.
    asked: OwnerQuestion | None = None

    def admits(self, value: str, known_subjects: Collection[str]) -> bool:
        """Whether ``value`` is legal for this predicate.

        :data:`UNIVERSAL_TERMS` first, because both are legal for every
        predicate whatever its value kind. Then the kind: a ``term`` must be in
        the vocabulary, a ``reference`` must name a subject the catalog holds,
        and ``text`` is anything the field's bound admits that
        :func:`keeps_text`.
        """
        if value in UNIVERSAL_TERMS:
            return True
        if self.value == "term":
            return value in self.terms
        if self.value == "reference":
            return value in known_subjects
        return keeps_text(value)


#: The subjects a part of a question kind is about: the elements an owner is
#: asked about, a component or a flow.
# partial: no question asks an owner about a subject of another type
_ASKED_SUBJECTS: frozenset[SubjectType] = frozenset({"component", "interaction"})


def _owner_only(
    question: str, asked: OwnerQuestion, *, extracted: bool = False
) -> Predicate:
    """A predicate an owner or a Control answers.

    Its value is the answer itself, so its meaning is its question with "it"
    for the subject, and its terms are the values its answers write. The
    assertion pass also extracts it when ``extracted`` is true.
    """
    return Predicate(
        meaning=asked.question or question.format(subject="it"),
        question=question,
        subjects=_ASKED_SUBJECTS,
        value="term",
        terms=frozenset(asked.values.values()),
        asked=asked,
        extracted=extracted,
    )


def _same(terms: Sequence[str]) -> Mapping[str, str]:
    """Each answer as the value of the row it writes."""
    return {term: term for term in terms}


def _facet(
    question: str,
    statement: str,
    *,
    protects: ProtectiveAnswer,
    extracted: bool = False,
) -> Predicate:
    """A part of a ``facets`` kind: yes, no or not applicable.

    ``question`` says "it", so the predicate's question names the subject
    before it. ``extracted`` turns the assertion pass on for the part.
    """
    asked = OwnerQuestion(question, statement, protects, _same(FACET_ANSWERS))
    return _owner_only(f"{{subject}}: {question}", asked, extracted=extracted)


def _yes_no(question: str, statement: str, *, protects: ProtectiveAnswer) -> Predicate:
    """A ``choice`` kind: yes or no, the answers its page offers. The kind's
    template asks it, so it has no part question."""
    return _owner_only(
        question, OwnerQuestion(None, statement, protects, _same(("yes", "no")))
    )


#: The predicates this service registers, and the whole of what extraction may
#: assert. A fact outside this table stays source material: extraction does not
#: invent a predicate and does not force a fact into the nearest wrong one.
#:
#: **The table is the service's, and a **Framework Package** cannot extend it**
#: (ADR 0010's three tests, applied in ADR 0034). A predicate is a fact about
#: the submitted sources rather than about a method, so every lane of every
#: framework reads the same rows.
REGISTRY: Mapping[PredicateName, Predicate] = MappingProxyType(
    {
        "authentication-mechanism": Predicate(
            extracted=True,
            meaning="how the initiator of this interaction proves who it is",
            question="How does the initiator of {subject} prove who it is?",
            subjects=frozenset({"interaction", "component"}),
            value="text",
            multiplicity="many",
            projects_into="authentication",
        ),
        "credential-presented": Predicate(
            extracted=True,
            meaning="what the initiator presents: a cookie, a token, a key",
            question="What does the initiator of {subject} present to prove who it"
            " is, such as a cookie, a token or a key?",
            subjects=frozenset({"interaction", "principal"}),
            value="reference",
            refers_to=frozenset({"credential"}),
            multiplicity="many",
            projects_into="authentication",
        ),
        "mfa-requirement": Predicate(
            extracted=True,
            meaning="whether a second factor is required to authenticate",
            question="Does {subject} require a second factor to authenticate?",
            subjects=frozenset({"interaction", "principal"}),
            value="term",
            terms=frozenset({"required"}),
        ),
        "authorization-grant": Predicate(
            extracted=True,
            meaning="what this principal may do, to which resource",
            question="What may {subject} do, and to which resource?",
            subjects=frozenset({"principal"}),
            value="text",
            requires=("resource", "operation"),
            multiplicity="many",
        ),
        "credential-sharing": Predicate(
            extracted=True,
            meaning="how many principals hold this credential",
            question="How many principals hold {subject}?",
            subjects=frozenset({"credential"}),
            value="term",
            terms=frozenset({"per-principal", "shared"}),
        ),
        "credential-rotation": Predicate(
            extracted=True,
            meaning="whether this credential is replaced after it is issued",
            question="Is {subject} replaced after it is issued?",
            subjects=frozenset({"credential"}),
            value="term",
            terms=frozenset({"rotated", "not-rotated"}),
        ),
        "credential-custody": Predicate(
            extracted=True,
            meaning="where this credential is kept",
            question="Where is {subject} kept?",
            subjects=frozenset({"credential"}),
            value="text",
        ),
        "credential-expiry": Predicate(
            extracted=True,
            meaning="whether this credential stops working on its own",
            question="Does {subject} stop working on its own?",
            subjects=frozenset({"credential"}),
            value="term",
            terms=frozenset({"expires", "does-not-expire"}),
        ),
        # The two facts ``credential-expiry`` cannot hold. Its closed terms say
        # only whether the credential stops working on its own, and a source
        # that gives a window says more than that: how wide the window is, and
        # whether anybody can close it early. A twelve-hour token nobody can
        # withdraw is a twelve-hour compromise, and ``expires`` alone reads as a
        # control being present (#1054).
        "credential-lifetime": Predicate(
            extracted=True,
            meaning="how long this credential works before it expires",
            question="How long does {subject} work before it expires?",
            subjects=frozenset({"credential"}),
            value="text",
        ),
        "credential-revocation": Predicate(
            extracted=True,
            meaning="whether this credential can be withdrawn before it expires",
            question="Can {subject} be withdrawn before it expires?",
            subjects=frozenset({"credential"}),
            value="term",
            terms=frozenset({"revocable"}),
        ),
        "transport-encryption": Predicate(
            extracted=True,
            meaning="what protects this interaction's data on the wire",
            question="What protects the data of {subject} on the wire?",
            subjects=frozenset({"interaction"}),
            value="text",
            projects_into="encryption_in_transit",
        ),
        "storage-encryption": Predicate(
            extracted=True,
            meaning="what protects this component's data at rest",
            question="What protects the data in {subject} at rest?",
            subjects=frozenset({"component"}),
            value="text",
            projects_into="encryption_at_rest",
        ),
        # The tiers ``prompts/extract.md`` defines for ``data_classification``,
        # and ``tests/test_assertions.py`` holds the two lists equal. What a
        # store holds is its description, never its tier: a source that lists
        # the contents supports a tier as an inference, and ASVS's
        # CLASSIFIED_STORE_TEST finds ``confidential`` in the projected field.
        "data-classification": Predicate(
            extracted=True,
            meaning="which sensitivity tier this component's data is in,"
            " never a list of what it holds",
            question="Which sensitivity tier is the data in {subject} in?",
            subjects=frozenset({"component"}),
            value="term",
            terms=frozenset(get_args(DataClassification)) - {UNKNOWN},
            projects_into="data_classification",
        ),
        "signature-verification": Predicate(
            extracted=True,
            meaning="whether the receiver checks who signed the artifact it took",
            question="Does the receiver of {subject} check who signed it?",
            subjects=frozenset({"artifact", "interaction"}),
            value="term",
            terms=frozenset({"verified"}),
        ),
        # The mirror of ``destination-verification``, and not a synonym for
        # ``signature-verification``. A signature is one way to establish an
        # origin and the only one that predicate names; this one asks whether
        # the receiver establishes who supplied the thing at all, by any means
        # — a folder that should match a partner, an account, a source address.
        # Case 03's scheduler "does not check that a file came from the partner
        # whose folder it landed in", which names no signature and is the fact
        # neither other predicate could carry (#1053).
        "origin-verification": Predicate(
            extracted=True,
            meaning="whether the receiver checks who supplied what it took",
            question="Does the receiver of {subject} check who supplied it?",
            subjects=frozenset({"interaction"}),
            value="term",
            terms=frozenset({"verified"}),
        ),
        "destination-verification": Predicate(
            extracted=True,
            meaning="whether the sender checks it is sending to the right place",
            question="Does the sender of {subject} check that it sends to the right"
            " place?",
            subjects=frozenset({"interaction"}),
            value="term",
            terms=frozenset({"verified"}),
        ),
        "internet-exposure": Predicate(
            extracted=True,
            meaning="whether this component can be reached from the internet",
            question="Can {subject} be reached from the internet?",
            subjects=frozenset({"component"}),
            value="term",
            terms=frozenset({"internet-facing", "internal"}),
            projects_into="exposure",
            asked=OwnerQuestion(
                "Can the internet reach it?",
                statement="The internet cannot reach it.",
                protects="no",
                values={"yes": "internet-facing", "no": "internal"},
            ),
        ),
        "network-membership": Predicate(
            extracted=True,
            meaning="which zone a sentence about where this component runs"
            " puts it in; its own name, what reaches it and what it talks to"
            " or sits on place it nowhere",
            question="Which trust boundary does {subject} run in?",
            subjects=frozenset({"component"}),
            value="reference",
            refers_to=frozenset({"zone"}),
            projects_into="trust_zone",
        ),
        "administrative-authority": Predicate(
            extracted=True,
            meaning="which component this principal administers",
            question="Which component does {subject} administer?",
            subjects=frozenset({"principal"}),
            value="reference",
            refers_to=frozenset({"component"}),
            multiplicity="many",
        ),
        "tenant-ownership": Predicate(
            extracted=True,
            meaning="which party controls this component",
            question="Which party controls {subject}?",
            subjects=frozenset({"component", "zone"}),
            value="reference",
            refers_to=frozenset({"principal"}),
        ),
        # Who a record says acted. A record that names only the component that
        # passed a request on cannot contradict the principal who asked, which
        # is the repudiation question, and it is a stated fact rather than an
        # absence of logging: the record exists and names somebody else.
        "record-attribution": Predicate(
            extracted=True,
            meaning="whom this component's records name as the one who acted:"
            " the principal who asked, or only the component that passed the"
            " request on",
            question="Whom do the records of {subject} name as the one who acted:"
            " the principal who asked, or only the component that passed the"
            " request on?",
            subjects=frozenset({"component"}),
            value="term",
            terms=frozenset({"principal", "intermediary"}),
            # An owner's "no" can mean a record that names only an
            # intermediary or no record at all. ``absent`` covers both for the
            # rule that reads it, and the maintainer chose it (#2054).
            asked=OwnerQuestion(
                "Does it record who performed each action?",
                statement="Records who performed each action.",
                protects="yes",
                values={"yes": "principal", "no": ABSENT},
            ),
        ),
        # A check on what the thing says, not on who sent it or whether it
        # parses: ``origin-verification`` asks who supplied it, and a schema
        # check is a format check. Case 03's rows pass the schema and nothing
        # reads their values before they reach the warehouse.
        "content-validation": Predicate(
            extracted=True,
            meaning="whether the receiver checks the contents of what it takes,"
            " beyond its format or schema",
            question="Does the receiver of {subject} check its contents, beyond"
            " their format or schema?",
            subjects=frozenset({"interaction"}),
            value="term",
            terms=frozenset({"validated"}),
        ),
        # The one predicate that says a subject *is* an element rather than
        # describing one. It is what lets a fact about a class of accounts
        # reach a rule, which reads elements and nothing else. `stated_only`,
        # because an identification this service guessed would move every fact
        # about that principal onto the wrong element with nothing to show it
        # had moved.
        "represented-by": Predicate(
            extracted=True,
            meaning="which element of the model stands for this principal,"
            " where the sources say the two are the same thing",
            question="Which element of the model stands for {subject}?",
            subjects=frozenset({"principal"}),
            value="reference",
            refers_to=frozenset({"component"}),
            stated_only=True,
        ),
        # The parts of the question kinds that an owner or a Control answers
        # (ADR 0117), in the wording of the kinds. A choice kind's
        # question names its subject; a facet's says "it", because its page
        # names the element above it.
        "capacity-limits-rate": _facet(
            "Does it limit the rate of requests?",
            "Limits the rate of requests.",
            protects="yes",
            extracted=True,
        ),
        "capacity-limits-size": _facet(
            "Does it limit the size of a request or message?",
            "Limits the size of a request or message.",
            protects="yes",
            extracted=True,
        ),
        "capacity-limits-concurrency": _facet(
            "Does it limit how much work runs at once?",
            "Limits how much work runs at once.",
            protects="yes",
            extracted=True,
        ),
        "capacity-limits-quota": _facet(
            "Does it set a quota per user or tenant?",
            "Sets a quota per user or tenant.",
            protects="yes",
            extracted=True,
        ),
        "audit-evidence-record-protected": _facet(
            "Is that record kept where the people it records cannot"
            " change or delete it?",
            "Keeps that record where the people it records cannot change or delete it.",
            protects="yes",
        ),
        "authorization-scope-checks-each-request": _facet(
            "Does it check each request against what the caller may do?",
            "Checks each request against what the caller may do.",
            protects="yes",
        ),
        "authorization-scope-least-privilege": _facet(
            "Are permissions narrower than full access, such as roles or scopes?",
            "Grants permissions narrower than full access, such as roles or scopes.",
            protects="yes",
        ),
        "authorization-scope-checks-ownership": _facet(
            "Does it check that the caller owns the object it names?",
            "Checks that the caller owns the object it names.",
            protects="yes",
        ),
        "stored-copy-integrity": _yes_no(
            "Are backups, snapshots and restores of {subject} checked"
            " for tampering before they are used?",
            "Checks its backups, snapshots and restores for tampering"
            " before it uses them.",
            protects="yes",
        ),
        "stored-copy-access-encrypted": _facet(
            "Are its backups and snapshots encrypted?",
            "Encrypts its backups and snapshots.",
            protects="yes",
        ),
        "stored-copy-access-restricted": _facet(
            "Can only named operators get its disks, backups or snapshots?",
            "Only named operators can get its disks, backups or snapshots.",
            protects="yes",
        ),
        "reachability-named-callers": _facet(
            "Can only named callers reach it, such as through an"
            " allow-list, a private network or a VPN?",
            "Only named callers can reach it, such as through an"
            " allow-list, a private network or a VPN.",
            protects="yes",
        ),
        "provenance-sender": _facet(
            "Does it check who sent what it takes, such as by a"
            " signature or an authenticated sender?",
            "Checks who sent what it takes, such as by a signature or an"
            " authenticated sender.",
            protects="yes",
        ),
        "provenance-integrity": _facet(
            "Does it check that what it takes was not altered?",
            "Checks that what it takes was not altered.",
            protects="yes",
        ),
        "code-execution": _yes_no(
            "Can content that {subject} takes run code with its authority?",
            "Content it takes cannot run code with its authority.",
            protects="no",
        ),
        "physical-access": _yes_no(
            "Can someone with physical access to {subject} read its"
            " secrets or change it?",
            "Physical access to it does not let anyone read its secrets or change it.",
            protects="no",
        ),
        "content-validation-validates": _facet(
            "Does it check the values it takes against what it expects?",
            "Checks the values it takes against what it expects.",
            protects="yes",
        ),
        "content-validation-encodes": _facet(
            "Does it encode or bind values where it uses them, such as"
            " in queries, commands or pages?",
            "Encodes or binds values where it uses them, such as in"
            " queries, commands or pages.",
            protects="yes",
        ),
        "destination": _yes_no(
            "Does {subject} check that what it sends reaches the intended recipient?",
            "Checks that what it sends reaches the intended recipient.",
            protects="yes",
        ),
        "security-configuration-cookies": _facet(
            "Are its cookies set Secure, HttpOnly and SameSite?",
            "Sets its cookies Secure, HttpOnly and SameSite.",
            protects="yes",
        ),
        "security-configuration-headers": _facet(
            "Does it send security headers such as CSP and HSTS?",
            "Sends security headers such as CSP and HSTS.",
            protects="yes",
        ),
        "security-configuration-cross-origin": _facet(
            "Does it limit cross-origin requests to named origins?",
            "Limits cross-origin requests to named origins.",
            protects="yes",
        ),
        "security-configuration-secret-store": _facet(
            "Are its secrets kept in a secret store, not in code or files?",
            "Keeps its secrets in a secret store, not in code or files.",
            protects="yes",
        ),
        "failure-handling-fails-closed": _facet(
            "When a dependency fails, does it refuse requests rather"
            " than skip its checks?",
            "Refuses requests when a dependency fails, and does not skip its checks.",
            protects="yes",
        ),
        "failure-handling-alerts": _facet(
            "Is someone alerted when it fails or stops?",
            "Alerts someone when it fails or stops.",
            protects="yes",
        ),
        "failure-handling-recovers": _facet(
            "Does it restart or recover on its own?",
            "Restarts or recovers on its own.",
            protects="yes",
        ),
        "update-process-scheduled": _facet(
            "Are its components updated on a schedule?",
            "Updates its components on a schedule.",
            protects="yes",
        ),
        "update-process-vulnerability-alerts": _facet(
            "Is someone alerted about known vulnerabilities in its components?",
            "Alerts someone about known vulnerabilities in its components.",
            protects="yes",
        ),
        "update-process-tested": _facet(
            "Are updates tested before they reach production?",
            "Tests updates before they reach production.",
            protects="yes",
        ),
        "data-exposure-minimal-fields": _facet(
            "Does it return only the fields the caller needs?",
            "Returns only the fields the caller needs.",
            protects="yes",
        ),
        "data-exposure-clean-logs": _facet(
            "Does it keep secrets and personal data out of its logs?",
            "Keeps secrets and personal data out of its logs.",
            protects="yes",
        ),
        "data-exposure-restricted-readers": _facet(
            "Can only authorised readers see what it records?",
            "Lets only authorised readers see what it records.",
            protects="yes",
        ),
    }
)


#: The predicates the assertion pass extracts, in registry order. The prompt's
#: table, the proposal schema and the resolver read this table, never
#: :attr:`Predicate.extracted` itself, so a predicate with extraction off
#: reaches no model input and no proposed row (ADR 0117).
# partial: the extraction of each other predicate is off
EXTRACTED: Mapping[PredicateName, Predicate] = MappingProxyType(
    {name: predicate for name, predicate in REGISTRY.items() if predicate.extracted}
)


def parse_predicate(name: str) -> PredicateName | None:
    """The predicate of :data:`REGISTRY` that ``name`` names, or ``None``.

    A row holds its predicate as a ``str``, so a row that names no registered
    predicate still loads. Each reader that calls this decides what that row
    gets: the gate and the resolver refuse it alone, as ``unknown-predicate``,
    a reader that only describes rows passes over it, and
    :class:`AssertionRecord` refuses a record whose catalog holds it.
    """
    return member(name, REGISTRY)


class Qualifier(BaseModel):
    """One scope qualifier: who or what an assertion covers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: QualifierKind
    value: str = Field(min_length=1, max_length=CONTROL_VALUE_MAX_CHARS)


def _is_none(value: object) -> bool:
    """Whether a field holds ``None``, which its dump then leaves out."""
    return value is None


def _is_empty(value: Sequence[object]) -> bool:
    """Whether a field holds no item, which its dump then leaves out."""
    return not value


class SupportSpan(BaseModel):
    """Where a source says what an assertion says it says.

    ``start`` and ``end`` are half-open Unicode code-point offsets into the
    source's **exact retained text**, and ``source[start:end]`` is the
    submitter's own words. ``digest`` pins the text they were taken from, so a
    changed source is visible rather than silently re-read. ``quote`` is those
    words as the model spelled them: one fragment of a quote that marks a cut,
    never the whole quote, so the gate can hold each span to what its offsets
    hold.

    Built by :func:`support_span` for a model's quote, and by
    :mod:`katra.links` for the line of the answers Source that an
    answer writes.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_label: str = Field(min_length=1, max_length=MAX_LABEL_CHARS)
    digest: Sha256Hex
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=EXCERPT_MAX_CHARS)
    #: The section of a job in sections that holds the quote exactly once,
    #: where the resolver located it there (ADR 0174), or ``None``. The gate
    #: then asks whether the quote names where it sits in that section.
    #: Left out of a dump where it is ``None``, so a span of a job of one
    #: call serializes as it did before, and so does the catalog digest.
    section: SpanSection | None = Field(default=None, exclude_if=_is_none)

    @model_validator(mode="after")
    def _inside_its_section(self) -> Self:
        held = self.section
        if held is not None and not held.start <= self.start < self.end <= held.end:
            raise ValueError("a span lies inside the section that it names")
        return self


class SpanSection(BaseModel):
    """The offsets ``start`` to ``end`` of one section in its Source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start: int = Field(ge=0)
    end: int = Field(gt=0)


class Subject(BaseModel):
    """What assertions are about.

    ``id`` is stable and ``label`` is what a report prints. They are separate
    fields because an artifact that renames a display label must keep its
    assertions: the label is a word somebody chose, and the ID is what every
    row points at.

    There is no alias list. The question aliases answer is whether two runs
    named one thing twice, and ADR 0034 rules that identity is local to one
    artifact and alignment across runs is an explicit step. A field for that
    step belongs with the step.

    A graph-bound subject's ``id`` is the **Element ID** itself, so the binding
    cannot drift from the thing it binds.

    ``label`` obeys :func:`~katra.characters.plain_name`, because a report page
    shows it and a link question posts it back exactly.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(max_length=ELEMENT_ID_MAX_CHARS, pattern=ELEMENT_ID)
    type: SubjectType
    label: str = Field(min_length=1, max_length=200)

    @field_validator("label")
    @classmethod
    def _plain_label(cls, value: str) -> str:
        return plain_name(value)


#: The fields of a :class:`Subject` that a model's words decide: the label,
#: and the ID, which is an Element ID or the slug of an off-graph name.
_WordedField = Literal["id", "label"]
_WORDED_FIELDS: frozenset[_WordedField] = frozenset(get_args(_WordedField))


def plain_subject(
    identity: str, subject_type: SubjectType, label: str
) -> Subject | None:
    """The subject, or ``None`` where :class:`Subject` refuses ``label`` or
    ``identity``.

    Each seam that builds a subject from model output calls this, so a refused
    label, such as one that :func:`~katra.characters.plain_name` refuses or one
    over the length of a label, costs only the rows about that subject and
    never the job. The type comes from code, and a fault in it still raises.
    """
    try:
        return Subject(id=identity, type=subject_type, label=label)
    except ValidationError as error:
        if {error_place(fault) for fault in error.errors()} <= _WORDED_FIELDS:
            return None
        raise


def element_subject(element_id: str, name: str) -> Subject | None:
    """The subject that the element ``element_id`` with the name ``name`` is,
    or ``None`` where it can be none (:func:`plain_subject`)."""
    subject_type = graph_subject_type(element_id)
    return (
        None if subject_type is None else plain_subject(element_id, subject_type, name)
    )


class Assertion(BaseModel):
    """One statement a source makes about one subject.

    It carries no ID field. :func:`assertion_id` computes one from the subject,
    the predicate, the scope and the value, so improving the rule re-keys the
    catalog by recomputation — the property a **Claim** identity already has.

    ``origin`` names the writer, and :func:`writes_an_answer` reads it. Every span of
    an ``answer`` row quotes the answers Source, and no span of another row
    quotes it, so the support and the writer cannot disagree.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: str = Field(max_length=ELEMENT_ID_MAX_CHARS, pattern=ELEMENT_ID)
    predicate: str = Field(min_length=1, max_length=60)
    value: str = Field(min_length=1, max_length=CONTROL_VALUE_MAX_CHARS)
    scope: list[Qualifier] = Field(default_factory=list, max_length=MAX_QUALIFIERS)
    basis: Basis
    origin: Origin
    #: Required when ``value`` is :data:`UNKNOWN`, refused otherwise.
    reason: UnknownReason | None = None
    #: Bounded at :data:`MAX_SPANS` by the gate rather than here, so a row over
    #: it is a reported refusal, not a schema error the resolver would have to
    #: pre-empt with a copy of the rule.
    support: list[SupportSpan] = Field(default_factory=list)
    #: The assertion IDs an ``inferred`` value rests on.
    premises: list[str] = Field(default_factory=list, max_length=MAX_PREMISES)
    #: What an ``inferred`` value was inferred from, or what a ``derived`` rule
    #: is. One field, because both answer "why is this value here".
    explanation: str = Field(default="", max_length=1000)
    #: Whether the source states that **no other subject** holds this predicate
    #: at this value. "The only thing we expose to the internet", "the one
    #: encrypted link". It is what lets a reader close the world for one
    #: predicate: without it, every subject the catalog is silent about stays
    #: unknown, which is the honest default and also the useless one when a
    #: submitter has told you the set is complete.
    #:
    #: A claim, so it needs a source: the gate refuses it on a row that is not
    #: ``stated`` or carries no span.
    exclusive: bool = False
    #: Whether somebody checked that the spans hold what this row says, and
    #: who. :func:`settled` reads it: ``unsupported`` and ``unresolved`` set a
    #: row aside, so this field decides whether a lane may rest on the fact.
    #:
    #: **Nothing in this service writes anything but ``unchecked``.** An
    #: extractor's own confidence is not an assessment (ADR 0034), and no
    #: sitting imports one yet, so every value here is the default.
    #:
    #: **Changed text takes the row with it.** An assessment is a judgement
    #: about particular source text, and the text it was made against is pinned
    #: only on the row's ``support`` spans, by ``SupportSpan.digest``. The gate
    #: reports text that has moved as ``stale-digest`` and
    #: :meth:`AssertionRecord.over` quarantines the row, so neither an
    #: unchecked row nor an assessed one is read on evidence that no longer
    #: says it. What stays open is *keeping* an assessment across an edit that
    #: left its spans intact, which the first producer of one decides.
    assessment: Assessment = "unchecked"
    #: Who assessed the support, and which version of them. Required once
    #: ``assessment`` moves off ``unchecked``.
    assessor: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def _check_origin(self) -> Self:
        check_answer_quotes(self.origin, [span.source_label for span in self.support])
        return self


class AssertionCatalog(BaseModel):
    """Every subject and every assertion one extraction produced.

    ``entries`` are the rows that each reader reads. ``superseded`` holds each
    row of a Source that an answer superseded, with its value (ADR 0180,
    section 5). Only the writer of the answers
    (:func:`~katra.fact_writes.fact_rows`) and the validity gate
    (:func:`catalog_issues`, :func:`quarantine`) read it. The subjects table
    names the subjects of both lists. A dump leaves the list out where it is
    empty.
    """

    model_config = ConfigDict(extra="forbid")

    registry_version: int = REGISTRY_VERSION
    subjects: list[Subject] = Field(default_factory=list)
    entries: list[Assertion] = Field(default_factory=list)
    superseded: list[Assertion] = Field(default_factory=list, exclude_if=_is_empty)


CatalogIssueCode = Literal[
    "wrong-registry-version",
    "too-many-assertions",
    "too-many-subjects",
    "duplicate-subject",
    "duplicate-assertion",
    "subject-type-mismatch",
    "dangling-subject",
    "dangling-binding",
    "unknown-predicate",
    "wrong-subject-type",
    "illegal-value",
    "missing-reason",
    "unwanted-reason",
    "missing-scope",
    "unsupported-assertion",
    "too-many-spans",
    "missing-premise",
    "dangling-premise",
    "circular-support",
    "exclusive-without-support",
    "dangling-source",
    "stale-digest",
    "unverifiable-span",
    "ambiguous-span",
    "unassessed-assessor",
    # A predicate whose value identifies rather than describes, carrying a
    # value this service inferred. See `Predicate.stated_only`.
    "inference-refused",
    # Not a refused row. The row stands; this says the graph attribute beside
    # it, before the projection, states the opposite, which is the defect this
    # layer exists to make visible rather than one to drop a fact over.
    "graph-contradiction",
    # Not a refused row either. Rows merged into one identity cited more
    # passages between them than a row carries, and the row kept the first
    # :data:`MAX_SPANS`; this names how many it did not keep.
    "support-truncated",
    # Not a refused row. A submitter's link answer named a principal this
    # catalog does not hold, or a component this model does not hold, so it
    # placed nothing; see :mod:`katra.links`.
    "unmatched-link",
    "unknown-link-element",
    # A submitter's answer to an open row this catalog does not hold.
    "unmatched-answer",
    # A superseded row that no answer can have superseded; see
    # :func:`_supersession_issues`.
    "superseded-without-answer",
    # A row that the resolver of a job in sections removes before the gate
    # (ADR 0174), which :meth:`AssertionRecord.refusals` counts as lost: a
    # row of a section call that proposed more than :data:`MAX_ASSERTIONS`
    # rows; an earlier row that one speaker corrects in a later call; and a
    # row that :data:`MAX_JOB_ASSERTIONS` or :data:`MAX_SUBJECTS` cuts.
    "call-over-cap",
    "superseded-by-speaker",
    "catalog-cut",
]


#: No answer issue is a refusal. Each one is a fact about the answers one run
#: applies, so a run drops the ones its checkpoint carries and finds its own
#: again.
# partial: the codes that an answer draws when it places nothing
ANSWER_ISSUES: frozenset[CatalogIssueCode] = frozenset(
    {"unmatched-link", "unknown-link-element", "unmatched-answer"}
)

#: The issues of the resolver of a job in sections.
# partial: the codes about a row that the catalog loses before the gate
SECTION_ISSUES: frozenset[CatalogIssueCode] = frozenset(
    {"call-over-cap", "superseded-by-speaker", "catalog-cut"}
)

#: Every code but two, the section issues and the answer issues.
#:
#: :data:`CatalogIssueCode` holds what a report's ``assertions.issues`` can say.
#: ``graph-contradiction`` is not a refusal: the row stands in the catalog, and
#: the finding is about the graph attribute beside it before the projection.
#: Where the projected model still states the opposite, the evidence catalog
#: offers the row as an open question (:func:`contradicted`).
#: ``support-truncated`` is not one either: the row stands on the spans it kept,
#: and the finding is about the ones it did not. Spelled as a set
#: rather than left to a reader to remember, because ``tests/test_assertions.py``
#: holds the gate's fixture table to exactly these, and a new code that is a
#: refusal must fail there rather than quietly join the exception.
# partial: no other code refuses a row or a whole catalog
GATE_REFUSALS: frozenset[CatalogIssueCode] = (
    frozenset(get_args(CatalogIssueCode))
    - {"graph-contradiction", "support-truncated"}
    - SECTION_ISSUES
    - ANSWER_ISSUES
)

#: The refusals of a whole catalog rather than of a row in it: a catalog keyed
#: by another registry, or one over a count bound. Nothing in such a catalog
#: can be read, so :func:`quarantine` keeps none of it.
# partial: another code refuses one row of a catalog, or refuses nothing
CATALOG_REFUSALS: frozenset[CatalogIssueCode] = frozenset(
    {"wrong-registry-version", "too-many-assertions", "too-many-subjects"}
)

#: The refusals that say a row's **span** did not hold, as against its value,
#: its shape or its subject. A quote that does not locate in the source it
#: names, one that locates in several places, a source the catalog does not
#: carry, and text that has moved under a span already taken from it.
#:
#: **Span validity is a different question from semantic support**, and #926
#: asks for the two apart: a row can cite text that locates exactly and still
#: say something the text does not support, and a reader pooling the two
#: cannot tell a run that quotes badly from one that reasons badly.
#: ``too-many-spans`` is not here — it is a bound on how many spans a row may
#: carry, not a judgement on any one of them — and neither is
#: ``unsupported-assertion``, which says a row cited nothing at all.
SPAN_REFUSALS: frozenset[str] = frozenset(
    {
        "unverifiable-span",
        "ambiguous-span",
        "dangling-source",
        "stale-digest",
    }
)


class CatalogIssue(BaseModel):
    """One structured catalog failure, addressed to the pass that can fix it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: CatalogIssueCode
    message: str
    subject: str | None = None
    assertion: str | None = None
    #: The index of the proposed row this refusal is about, set by
    #: :func:`_resolve` and by nothing else. One row can draw several
    #: refusals, so **rows dropped is the count of distinct values here**, and
    #: a count of issues is a count of reasons (#961).
    row: int | None = None
    #: How many rows one issue of a job in sections is about (ADR 0174): the
    #: ``rows`` proposed rows from ``row`` on, for ``call-over-cap``, and the
    #: built rows that ``catalog-cut`` cut. ``None`` for one row.
    rows: int | None = Field(default=None, ge=1, exclude_if=_is_none)
    #: The identities of the first rows that ``catalog-cut`` cut, at most
    #: :data:`MAX_CUT_SHOWN`, so the report stays small.
    cut: list[str] | None = Field(
        default=None, max_length=MAX_CUT_SHOWN, exclude_if=_is_none
    )


class GateIssue(NamedTuple):
    """One issue that the gate finds, and the observation that it refuses.

    ``origin`` is the origin of the row that the issue is about. The rows of
    one assertion ID have different origins (ADR 0180, section 2), so the
    assertion ID and the origin name one observation. It is ``None`` where the
    issue is about each row of the ID, about a subject or about the catalog.
    A record stores the issue alone.
    """

    issue: CatalogIssue
    origin: Origin | None = None


class Quarantined(BaseModel):
    """One built row the gate removed, and the codes that removed it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The row's identity, or ``""`` for a row whose predicate the registry
    #: does not hold, which has none.
    identity: str
    codes: list[CatalogIssueCode] = Field(min_length=1)


#: What happened to the value of a projection. Rule 10 of the projection in
#: :mod:`katra.graph_api` states each status.
ProjectionStatus = Literal[
    "applied", "qualified", "guarded", "held-back", "rejected", "answered"
]


class ProjectionOutcome(BaseModel):
    """What ``prepare`` did with one projection of the catalog of a job.

    It holds only what no reader can compute from the stored record: the
    status and the gate codes read the extracted model, and a Report holds the
    projected one. :func:`project` gives the proposed value, the reason and the
    assertion IDs from the catalog. The effective value is the value of the
    attribute, and the extracted value is in
    :attr:`~katra.system_model.SystemModel.extracted_values`. The outcome is
    that of the run that wrote the record. A follow-up projects over the model
    of the earlier Report, so an attribute with the status ``held-back`` or
    ``rejected`` can hold the value that the earlier run wrote.
    :meth:`~katra.graph_api.RecordGraph.projection_outcomes` is the one writer.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    element_id: str = Field(max_length=ELEMENT_ID_MAX_CHARS)
    attribute: ProjectedField
    status: ProjectionStatus
    #: The sorted codes of the issues of the gate, where the status is
    #: ``rejected``. Left out of a dump where it is empty.
    gate_codes: tuple[IssueCode, ...] = Field(default=(), exclude_if=_is_empty)


class RowRefusal(NamedTuple):
    """One row a record lost, as :meth:`AssertionRecord.refusals` lists it."""

    codes: tuple[str, ...]
    #: The built row's identity, or ``""`` for a proposed row that never had
    #: one or a row whose predicate the registry does not hold.
    identity: str = ""
    #: The proposed row's index, for a row lost before the gate built it.
    proposed_row: int | None = None


def _cut_refusals(issue: CatalogIssue) -> list[RowRefusal]:
    """One entry for each row that a ``catalog-cut`` issue counts: by its
    identity where the issue names it, else with no identity."""
    named = issue.cut or []
    rest = (issue.rows or len(named)) - len(named)
    return [
        *(RowRefusal((issue.code,), identity=identity) for identity in named),
        *(RowRefusal((issue.code,)) for _ in range(rest)),
    ]


class AssertionRecord(BaseModel):
    """What one job's assertion pass produced, kept on the **Report**.

    ``catalog`` is what the resolver built and every consumer read, with each
    row's basis and assessment on it. ``issues`` is what the resolver and the
    gate refused, by row and by reason, so a reader of the report can tell a
    fact the sources never stated from one the node proposed and lost. The
    proposal itself is not kept here, for the reason the report keeps no raw
    extraction: ``issues[].row`` counts distinct refused rows without it.

    ``projection_version`` sits here rather than on the catalog, because it is
    not a property of the rows: the catalog says what the sources state, and the
    projection says what this service then wrote into the graph's attributes.
    A reader comparing two reports' projected attributes needs it, and the
    catalog's own ``registry_version`` does not answer it — :func:`project`'s
    loss rules changed in #937 with no registry change beside them. It is here
    and not on :class:`~katra.report.ExecutionEnvelope` for the
    reason the registry version is not: a job that ran no assertion pass
    projected nothing, and a version recorded for a projection that never ran
    is a fact with no consequence.
    """

    model_config = ConfigDict(extra="forbid")

    proposed: int = Field(ge=0)
    catalog: AssertionCatalog
    issues: list[CatalogIssue] = Field(default_factory=list)
    #: Every built row the gate removed from ``catalog``, as :func:`quarantine`
    #: reports it. The issues name a subject where a refusal is about one, and
    #: only this list says which rows that took.
    quarantined: list[Quarantined] = Field(default_factory=list)
    #: The outcome of each projection of ``catalog``, in the order of
    #: :func:`project`. ``None`` where no ``prepare`` projected the catalog,
    #: as in the checkpoint of a paused job. A Report holds the list.
    projections: list[ProjectionOutcome] | None = None
    projection_version: int = Field(default=PROJECTION_VERSION, ge=1)
    #: The :data:`~katra.scopes.SCOPE_RULE_VERSION` of the service that built
    #: this record (:meth:`over`): the rules that join the scopes of its rows,
    #: for each package. ``None`` where another code built it. A Report holds
    #: the version.
    scope_rule_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _check_registered(self) -> Self:
        """Refuse a catalog row whose predicate the registry does not hold.

        The gate removes such a row before a record holds its catalog, so only
        a stored record or a file can hold one. Each reader of a record's
        catalog computes a row's identity, and that needs a registered
        predicate.
        """
        refused = [
            f"catalog {kind} {index} about {entry.subject!r} names"
            f" {entry.predicate!r}, which is not a registered predicate"
            for kind, listed in (
                ("row", self.catalog.entries),
                ("superseded row", self.catalog.superseded),
            )
            for index, entry in enumerate(listed)
            if parse_predicate(entry.predicate) is None
        ]
        if refused:
            raise ValueError("; ".join(refused))
        return self

    @classmethod
    def of(
        cls,
        proposal: CatalogProposal,
        model: SystemModel,
        sources: Mapping[str, str],
        *,
        readings: Mapping[str, TypedDfd] = MappingProxyType({}),
        calls: Sequence[AssertCall] | None = None,
        predicates: Collection[str] = EXTRACTED.keys(),
    ) -> AssertionRecord:
        """The record that :meth:`resolved` builds and gates from one proposal.

        **What the node's proposal came to**, read through :meth:`resolved`,
        the one reader of it.
        """
        record, _ = cls.resolved(
            proposal,
            model,
            sources,
            readings=readings,
            calls=calls,
            predicates=predicates,
        )
        return record

    @classmethod
    def resolved(
        cls,
        proposal: CatalogProposal,
        model: SystemModel,
        sources: Mapping[str, str],
        *,
        readings: Mapping[str, TypedDfd] = MappingProxyType({}),
        calls: Sequence[AssertCall] | None = None,
        predicates: Collection[str] = EXTRACTED.keys(),
    ) -> tuple[AssertionRecord, dict[int, tuple[str, ...]]]:
        """The record of one proposal, resolved and gated, and each proposed
        row the record lost, by index, with its codes.

        ``calls`` is each section call that wrote the joined proposal of a
        job in sections, in order, or ``None`` for a job of one call.
        ``predicates`` is the active vocabulary of the job. A row of another
        predicate is lost. The default is each extracted predicate, for a
        reader that has no job.

        The gate runs over the resolver's output rather than being assumed:
        the resolver's contract is that its catalog raises nothing, and here
        is where that contract meets real model output.

        **The one reader of "which proposed row did this record lose".** It
        reads :meth:`refusals`, so a refusal of the whole catalog loses every
        row, and a built row the gate removed loses each proposed row that
        built it. A ``catalog-cut`` of a job in sections names at most
        :data:`MAX_CUT_SHOWN` identities, so a cut row past those has no index
        here. Only the replay reads this map, and it resolves one call. A
        reader that keys a proposed row's fate on :attr:`CatalogIssue.row`
        sees neither, because neither carries a row.
        """
        catalog, issues, identities = _resolve(
            proposal, model, sources, readings, calls, predicates
        )
        record = cls.over(
            catalog,
            model,
            sources,
            proposed=len(proposal.assertions),
            issues=issues,
            sections=_sections_of(calls),
        )
        rows_of: dict[str, list[int]] = defaultdict(list)
        for index, identity in identities.items():
            rows_of[identity].append(index)
        lost: dict[int, set[str]] = defaultdict(set)
        for refusal in record.refusals():
            indices = (
                rows_of.get(refusal.identity, [])
                if refusal.proposed_row is None
                else [refusal.proposed_row]
            )
            for index in indices:
                lost[index].update(refusal.codes)
        return record, {
            index: tuple(sorted(codes)) for index, codes in sorted(lost.items())
        }

    @classmethod
    def over(
        cls,
        catalog: AssertionCatalog,
        model: SystemModel,
        sources: Mapping[str, str],
        *,
        proposed: int,
        issues: Sequence[CatalogIssue] = (),
        quarantined: Sequence[Quarantined] = (),
        sections: Collection[PlanSection],
    ) -> AssertionRecord:
        """One record over a catalog something else built, with the gate run on it.

        **The one reader of "does this catalog pass".** The falsification
        probes read their gate codes from it too, so a probe sees the refusals
        of every round that a job's catalog meets.

        **The way a catalog nobody resolved here still answers the gate.** A
        resumed job hands the catalog its parent built to ``prepare``; it
        reaches a lane through this, so a catalog an agent selects from answers
        the same rules whichever job built it.

        ``issues`` is what its builder already refused, kept in front of what
        the gate says now, so a reader sees a row lost in construction apart
        from a fault in what was built. ``quarantined`` is what an earlier gate
        removed, carried the same way. ``sections`` is each section of the
        job's plan, by label and offsets, which a span that names a section
        must name.

        **A refusal quarantines, it does not only report.** The catalog on the
        record is what every consumer reads, so a row the gate refuses leaves
        it here, through :func:`quarantine`, before any reader sees it. A
        ``stale-digest`` row is not projected into the graph or cited (#926).
        Dropping a row can strand another — an inference whose premise went —
        so the rows are gated again until the gate refuses nothing. The graph
        comparison runs once, over what survives, because it is not a refusal.

        **A contradiction is always the one this call finds.** It is a fact
        about the catalog and the model in front of the gate now, so one
        carried in ``issues`` from an earlier record is dropped: it is either
        found again here or no longer true. A record passed through more than
        once would otherwise carry one more copy each time.
        """
        # katra.scopes imports this module.
        from katra.scopes import SCOPE_RULE_VERSION

        found: list[CatalogIssue] = []
        removed = list(quarantined)
        admitted = catalog
        while refusals := catalog_issues(
            admitted, model=model, sources=sources, sections=sections
        ):
            found.extend(issue for issue, _ in refusals)
            admitted, dropped = quarantine(admitted, refusals)
            removed.extend(dropped)
        return cls(
            proposed=proposed,
            catalog=admitted,
            issues=[
                *(issue for issue in issues if issue.code != "graph-contradiction"),
                *found,
                *contradiction_issues(admitted, model),
            ],
            quarantined=removed,
            scope_rule_version=SCOPE_RULE_VERSION,
        )

    def refusals(self) -> tuple[RowRefusal, ...]:
        """Every row this record lost, one entry each, by whichever pass lost it.

        **The one reader of "which rows did this record lose".** The resolver
        names the proposed row it dropped (:attr:`CatalogIssue.row`), so each
        is one entry however many reasons it drew. The gate's removals are the
        rows :func:`quarantine` actually took, because a refusal of one subject
        takes every row about it. A refusal of the whole catalog loses every
        proposed row, so each proposed row is one entry. ``support-truncated``
        and ``graph-contradiction`` refuse nothing and are not entries. The
        resolver of a job in sections removes rows before the gate
        (:data:`SECTION_ISSUES`): each is an entry, by its proposed row or,
        for a cut, by its identity.
        """
        refusals = [
            issue
            for issue in self.issues
            if issue.code in GATE_REFUSALS | SECTION_ISSUES
        ]
        whole = tuple(
            sorted({issue.code for issue in refusals if issue.code in CATALOG_REFUSALS})
        )
        if whole:
            return tuple(
                RowRefusal(whole, proposed_row=row) for row in range(self.proposed)
            )
        by_row: dict[int, set[str]] = {}
        for issue in refusals:
            if issue.row is not None:
                for row in range(issue.row, issue.row + (issue.rows or 1)):
                    by_row.setdefault(row, set()).add(issue.code)
        return (
            *(
                RowRefusal(tuple(sorted(codes)), proposed_row=row)
                for row, codes in sorted(by_row.items())
            ),
            *(
                refusal
                for issue in refusals
                if issue.row is None and issue.code in SECTION_ISSUES
                for refusal in _cut_refusals(issue)
            ),
            *(
                RowRefusal(tuple(sorted(removed.codes)), identity=removed.identity)
                for removed in self.quarantined
            ),
        )

    def refused_rows(self) -> int:
        """How many rows this record lost: one per :meth:`refusals` entry."""
        return len(self.refusals())


#: What makes a group conflict: two of its own rows (``group``), or a pair of
#: :data:`CROSS_CONFLICTS` (``cross``).
ConflictKind = Literal["group", "cross"]


@dataclass(frozen=True)
class Conflict:
    """Assertions that disagree: one subject, one predicate, one scope.

    Derived by :func:`conflicts` and never stored. ``values`` holds what the
    rows say, sorted, so a reader sees the disagreement without resolving it.
    ``kind`` is ``group`` where rows of ``predicate`` disagree with each
    other. It is ``cross`` where the rows of ``predicate`` disagree with the
    rows of the other predicate of a :data:`CROSS_CONFLICTS` pair, and
    ``values`` then holds both sides.
    """

    subject: str
    predicate: str
    scope: str
    values: tuple[str, ...]
    kind: ConflictKind


def subject_id(subject_type: SubjectType, name: str) -> str:
    """The deterministic ID a non-graph subject's type and name imply.

    Graph-bound subjects have no call here: their ID is the **Element ID** the
    model already carries, and passing a name would invite a second spelling of
    it.

    **Two things the sources name alike share this ID.** A row's scope keeps
    them apart where it names the difference, such as an environment. Unscoped
    rows that disagree become a conflict, which reaches the lanes as a
    question. Unscoped rows about different facts attach to one subject, and
    nothing can tell them apart: the extraction prompt names such things apart
    instead. ``tests/test_assertions.py`` holds all three.

    **A name may be written as the ID it implies**, ``credential:api-key`` for
    ``API key``, and it names the same subject: the type's own prefix is
    dropped before the slug, so it is never doubled. Another type's prefix is
    part of the name.
    """
    if subject_type in GRAPH_BOUND:
        raise ValueError(
            f"{subject_type!r} is graph-bound; its subject ID is the element ID"
        )
    prefixes = SUBJECT_PREFIXES.get(subject_type)
    if prefixes is None:
        raise ValueError(f"unknown subject type {subject_type!r}")
    prefix = next(iter(prefixes))
    typed, _, rest = name.partition(":")
    if rest and typed.strip().lower() == prefix:
        name = rest
    return make_element_id(prefix, name)


def assertion_id(assertion: Assertion) -> str:
    """The identity this assertion's four identifying parts imply.

    ``assertion:<predicate>~<subject>~<scope>~<value>``. Two assertions that
    agree on all four are one assertion with two support spans, which is how
    two sources for one fact keep both provenances.

    **The ID is not a cross-run alignment.** Two runs that word one mechanism
    differently produce two IDs. Matching them is an explicit step whose
    unresolved cases stay visible, and no digest can stand in for it.

    A reader resolves an ID by exact lookup, or reads its parts through
    :func:`read_assertion_id`, never by splitting it itself: a subject ID
    carries colons of its own, exactly as an **Evidence Reference** does.

    Raises ``KeyError`` for a predicate the registry does not hold, because
    the value key depends on the predicate's value kind. :func:`catalog_issues`
    reports that case as ``unknown-predicate`` before anything asks for an ID.
    """
    parts = identity_parts(assertion)
    return f"assertion:{parts.predicate}~{parts.subject}~{parts.scope}~{parts.value}"


def rows_by_assertion(
    catalog: AssertionCatalog,
) -> dict[str, tuple[Assertion, ...]]:
    """Each row of ``catalog`` under its assertion ID, in record order.

    Two rows of two origins can state one assertion (ADR 0180, section 2), so
    a reader that keys rows by assertion ID keeps each row of the ID.
    """
    grouped: dict[str, list[Assertion]] = {}
    for entry in catalog.entries:
        grouped.setdefault(assertion_id(entry), []).append(entry)
    return {identity: tuple(rows) for identity, rows in grouped.items()}


def place_identity(assertion: Assertion) -> str:
    """The identity this row's place takes, whatever value the row states.

    The row's identity with the value :data:`UNKNOWN`: the subject, the
    predicate and the scope name the place. A Fact Question about a place is
    asked under this key, so an answer finds the row an earlier answer wrote
    there, whose value differs from the row the question named.
    """
    return assertion_id(assertion.model_copy(update={"value": UNKNOWN}))


def read_assertion_id(identity: str) -> IdentityParts | None:
    """The four parts an :func:`assertion_id` spells, or ``None`` for any other string.

    The one decoder of the ID's shape, beside the one encoder. ``~`` separates
    the parts because no predicate name, **Element ID** or scope key holds one,
    and the value is read last so a value key keeps every character it has.
    """
    if not identity.startswith("assertion:"):
        return None
    parts = identity.removeprefix("assertion:").split("~", 3)
    return IdentityParts(*parts) if len(parts) == 4 else None


class IdentityParts(NamedTuple):
    """The four canonical parts :func:`assertion_id` composes, kept apart.

    A reader matching rows across two catalogs asks about the parts one at a
    time — the same subject and predicate at a different value is a
    disagreement, at a different scope a narrower claim — and a composed ID
    answers only whether all four agree. Read from here so the parts a match
    reads are the parts the identity hashes.
    """

    predicate: str
    subject: str
    scope: str
    value: str


def identity_parts(assertion: Assertion) -> IdentityParts:
    """One assertion's four identifying parts, each in its canonical key.

    Raises ``KeyError`` for a predicate the registry does not hold, as
    :func:`assertion_id` does and for the same reason.
    """
    predicate = table_entry(REGISTRY, assertion.predicate)
    return IdentityParts(
        assertion.predicate,
        assertion.subject,
        _scope_key(assertion.scope),
        _value_key(predicate, assertion.value),
    )


def _scope_key(scope: Collection[Qualifier]) -> str:
    """One scope's canonical key: ``any`` when empty, else a digest of its rows.

    Sorted before it is hashed, so two orderings of one scope are one scope.
    Digested rather than spelled, because a qualifier holds free text a model
    wrote and an ID that carried it would be unbounded.
    """
    if not scope:
        return "any"
    rows = sorted((qualifier.kind, normalize(qualifier.value)) for qualifier in scope)
    return f"s.{_digest(json.dumps(rows, ensure_ascii=False))}"


def _value_key(predicate: Predicate, value: str) -> str:
    """One value's canonical key.

    A term and a reference are already canonical identifiers, so they are the
    key. Free text is not: it is folded through the citation ladder's own
    :func:`~katra.grounding.normalize`, so ``TLS 1.3`` and ``tls
    1.3`` are one value, and then digested so the key is bounded.
    """
    if value in UNIVERSAL_TERMS or predicate.value in ("term", "reference"):
        return value
    return f"v.{_digest(normalize(value))}"


def _digest(text: str) -> str:
    """Twelve hex characters of sha256 — enough to key rows within one artifact."""
    return text_digest(text)[:12]


@dataclass(frozen=True)
class SpanSource:
    """One source folded once, ready for every quote taken from it.

    Named apart from :class:`~katra.grounding.PreparedSource`, which
    is the repair scan's own preparation of a source. One word, one meaning.

    A catalog carries many quotes and a job carries few sources, so the fold
    belongs to the source rather than to the quote: :func:`index_source` reads
    every character of the submission, and doing it per quote reads the whole
    submission once for each row. A body building spans prepares each source
    once and hands this to :func:`spans_for`.

    Built by :func:`span_source`, which answers ``None`` for a source whose
    two folds disagree — see :func:`~katra.grounding.index_source`.
    """

    label: str
    digest: str
    indexed: IndexedSource


def span_source(source_label: str, source_text: str) -> SpanSource | None:
    """Fold one source and digest it, once, for every span taken from it."""
    indexed = index_source(source_text)
    if indexed is None:
        return None
    return SpanSource(source_label, text_digest(source_text), indexed)


def support_span(quote: str, source_label: str, source_text: str) -> SupportSpan | None:
    """The span ``quote`` occupies in ``source_text``, or ``None`` if it is absent.

    **The only way to build a span, with :func:`spans_for`.** The offsets come
    from :func:`~katra.grounding.locate_quote`, which reads the same
    matcher :func:`~katra.grounding.verify_quote` reads, so a span
    and a **Ground** can never disagree about one quote.

    The convenience form, for a caller holding one quote and one text. It folds
    the whole source to answer, exactly as
    :meth:`~katra.system_model.SystemModel.get` builds a whole index
    to answer one ID. A caller taking several quotes from one source calls
    :func:`span_source` first, or it reads the submission once per quote.

    A quote marking a cut with ``…`` covers several spans. This answers the
    first, and :func:`spans_for` answers each.
    """
    prepared = span_source(source_label, source_text)
    if prepared is None:
        return None
    spans = spans_for(quote, prepared)
    return spans[0] if spans else None


def spans_for(
    quote: str, prepared: SpanSource, section: SpanSection | None = None
) -> tuple[SupportSpan, ...]:
    """Every span ``quote`` occupies, one per fragment, or empty when absent.

    Each span carries its own fragment, paired with its offsets by the one
    split :func:`~katra.grounding.fragments` makes — ``strict``,
    so the two readers cannot silently drift apart.

    **A quote past
    :data:`~katra.system_model.EXCERPT_MAX_CHARS` takes no span.**
    Refused rather than cut: a truncated quote beside the offsets of the whole
    one is a span that does not hold what it says it holds, and a citation is
    bounded but never rewritten — the rule a **Source**'s label already follows.

    Where ``prepared`` folds one ``section`` of its Source, the offsets are
    the section's, and each span gives them in the Source and names the
    section (ADR 0174).
    """
    if len(quote) > EXCERPT_MAX_CHARS:
        return ()
    located = locate_quote(quote, prepared.indexed)
    if located is None:
        return ()
    shift = 0 if section is None else section.start
    return tuple(
        SupportSpan(
            source_label=prepared.label,
            digest=prepared.digest,
            start=shift + span.start,
            end=shift + span.end,
            quote=fragment,
            section=section,
        )
        for fragment, span in zip(fragments(quote), located, strict=True)
    )


def quarantine(
    catalog: AssertionCatalog, refusals: Sequence[GateIssue]
) -> tuple[AssertionCatalog, tuple[Quarantined, ...]]:
    """The catalog without every row ``refusals`` names, and each row it removed.

    A refusal names what it is about: a whole catalog
    (:data:`CATALOG_REFUSALS`), which keeps nothing; one observation, by its
    identity and its origin; each row of one identity; or a subject, which takes
    every row about it or pointing at it, because a row cannot be read without
    its subject. A row whose predicate is unregistered has no identity and goes
    by that. So a refused row leaves an answer with its identity in the catalog.

    **Fails closed.** Refusals this cannot place on a row — nothing named, or
    naming nothing the catalog holds — would leave the catalog unchanged and
    the refusal unanswered, so the whole catalog goes instead. That also makes
    :meth:`AssertionRecord.over`'s loop end: every round either shrinks the
    catalog or empties it.

    Each removed row carries the codes that named it, or every code of the
    round where the whole catalog goes, so no reader re-derives this rule.
    The rule is the same for a row of :attr:`AssertionCatalog.superseded`.
    """
    codes = {issue.code for issue, _ in refusals}
    everything = tuple(
        Quarantined(identity=_identity(entry), codes=sorted(codes))
        for entry in (*catalog.entries, *catalog.superseded)
    )
    if codes & CATALOG_REFUSALS:
        return AssertionCatalog(), everything
    by_row: dict[tuple[str, Origin | None], set[CatalogIssueCode]] = {}
    by_subject: dict[str, set[CatalogIssueCode]] = {}
    for issue, origin in refusals:
        if issue.assertion:
            by_row.setdefault((issue.assertion, origin), set()).add(issue.code)
        elif issue.subject and issue.code != "unknown-predicate":
            by_subject.setdefault(issue.subject, set()).add(issue.code)
    removed = []

    def kept(rows: list[Assertion]) -> list[Assertion]:
        left = []
        for entry in rows:
            if parse_predicate(entry.predicate) is None:
                reasons: set[CatalogIssueCode] = {"unknown-predicate"}
            else:
                identity = assertion_id(entry)
                reasons = (
                    by_row.get((identity, entry.origin), set())
                    | by_row.get((identity, None), set())
                    | by_subject.get(entry.subject, set())
                    | by_subject.get(entry.value, set())
                )
            if reasons:
                removed.append(
                    Quarantined(identity=_identity(entry), codes=sorted(reasons))
                )
            else:
                left.append(entry)
        return left

    labels = {
        subject.id: subject
        for subject in catalog.subjects
        if subject.id not in by_subject
    }
    left = _catalog(kept(catalog.entries), labels, kept(catalog.superseded))
    if left == catalog:
        return AssertionCatalog(), everything
    return left, tuple(removed)


def _identity(entry: Assertion) -> str:
    """The row's identity, or ``""`` where its predicate is unregistered."""
    return "" if parse_predicate(entry.predicate) is None else assertion_id(entry)


def without(catalog: AssertionCatalog, identities: Collection[str]) -> AssertionCatalog:
    """The catalog with those rows retracted, and no subject left behind.

    A retraction is how a correction is spelled, because an identity is
    computed from the row's own parts: changing a value makes a different row,
    so a caller drops one identity and adds another rather than editing a row
    in place. Nothing here checks that ``identities`` names anything — a caller
    that wants a stale retraction reported asks :func:`answers_of` first.

    The rule is the same for a row of :attr:`AssertionCatalog.superseded`.
    """
    dropped = frozenset(identities)

    def kept(rows: list[Assertion]) -> list[Assertion]:
        return [entry for entry in rows if assertion_id(entry) not in dropped]

    labels = {subject.id: subject for subject in catalog.subjects}
    return _catalog(kept(catalog.entries), labels, kept(catalog.superseded))


def _catalog(
    entries: list[Assertion],
    labels: Mapping[str, Subject],
    superseded: Sequence[Assertion] = (),
) -> AssertionCatalog:
    """One catalog over ``entries`` and ``superseded``, carrying the subjects
    they name, by :func:`subjects_of`."""
    return AssertionCatalog(
        subjects=subjects_of([*entries, *superseded], labels),
        entries=entries,
        superseded=list(superseded),
    )


def subjects_of(
    entries: Sequence[Assertion], labels: Mapping[str, Subject]
) -> list[Subject]:
    """The subjects that ``entries`` name, from ``labels``.

    **The one reader of a catalog's subjects table.** Every writer of a
    catalog derives the table here, the answer writers in ``links`` and
    ``fact_writes`` included. The table is derived, for the reason
    :class:`CatalogProposal` gives: two places to spell one subject eventually
    spell it two ways.

    A row names **two** subjects where its predicate's value is a reference —
    what the row is about, and what it points at. A credential nothing is
    stated about is still a subject, because a row presenting it names it, and
    a table that dropped it would leave that row pointing at nothing.

    A subject ``labels`` does not hold stays out, which the gate then reports
    as ``dangling-subject`` rather than this inventing a label nobody wrote.
    """
    named = set()
    for entry in entries:
        named.add(entry.subject)
        name = parse_predicate(entry.predicate)
        if name is not None and REGISTRY[name].value == "reference":
            named.add(entry.value)
    named -= UNIVERSAL_TERMS
    return [labels[subject] for subject in sorted(named) if subject in labels]


def conflicts(catalog: AssertionCatalog) -> tuple[Conflict, ...]:
    """Every group of assertions that disagree about one subject and scope.

    A conflict is derived from the rows rather than stored beside them, so
    nothing can assert a disagreement the catalog does not hold, or hide one it
    does.

    Two values are one value where the assertion ID gives them one key
    (:func:`identity_parts`): free text in another case or spacing is one
    value, and a term or a reference compares exactly. :attr:`Conflict.values`
    gives each value once, in the text of its first row.

    An :data:`UNKNOWN` never conflicts. A row saying nobody stated a fact and a
    row saying somebody did are not two claims about the world; the second
    answers what the first leaves open.

    What counts as a disagreement is the predicate's ``multiplicity``. Where one
    value may hold, two stated values disagree. Where several may hold — a
    connection authenticated by mutual TLS *and* a token — they do not, and only
    a row that states its control missing (:func:`states_missing`) beside a
    positive value is a contradiction.

    Only :func:`admissible` rows take part. A row a reviewer set aside supports
    nothing, so it cannot dispute a row that stands either: counted here, it
    kept the other side from settling after the review rejected it (ADR 0041).

    Rows of two predicates disagree only where :data:`CROSS_CONFLICTS` pairs
    them: about one subject and scope, a row of the first states its control
    missing and a row of the second states it present
    (:func:`states_present`). Each side is reported under its own predicate,
    so both sides are open questions (:func:`disputed`). A conflict inside
    one group and a cross conflict at that group are two conflicts, also
    where they hold the same values (ADR 0180, section 8, rule 3).

    **An answer adjudicates a conflict** (ADR 0163). A group that holds an
    answer row that can set the value (:func:`_drives_value`) is no conflict:
    :func:`settled` reads the answer and each row that agrees with it, and a
    row that disagrees stays in the catalog unsettled. :func:`disagree` still
    reads the rule without the answer, because a writer asks it row by row.

    Sorted by subject, then predicate, then scope, then values, then kind, so
    two runs over one catalog report the same order.
    """
    adjudicated = _adjudications(catalog)
    return tuple(
        conflict
        for conflict in _disagreements(catalog)
        if (conflict.subject, conflict.predicate, conflict.scope) not in adjudicated
    )


def _disagreements(catalog: AssertionCatalog) -> tuple[Conflict, ...]:
    """Every group of rows that disagree, an answered group too: the rule of
    :func:`conflicts` before an answer adjudicates."""
    groups = _value_groups(catalog)
    found = set(_cross_conflicts(groups))
    for (subject, predicate, scope), rows in groups.items():
        stated = tuple(sorted(entry.value for entry in rows.values()))
        if len(stated) < 2:
            continue
        one_only = table_entry(REGISTRY, predicate).multiplicity == "one"
        if one_only or any(map(states_missing, rows.values())):
            found.add(Conflict(subject, predicate, scope, stated, "group"))
    return tuple(
        sorted(
            found,
            key=lambda conflict: (
                conflict.subject,
                conflict.predicate,
                conflict.scope,
                conflict.values,
                conflict.kind,
            ),
        )
    )


def disagree(first: Assertion, second: Assertion) -> bool:
    """Whether two rows contradict each other: the rule of :func:`conflicts`
    before an answer adjudicates.

    A writer and the answer check ask it of one row against another, so they
    remove or refuse each row that disagrees with an answer, whether or not
    the answer already adjudicates its group.
    """
    return bool(_disagreements(AssertionCatalog(entries=[first, second])))


def _adjudications(
    catalog: AssertionCatalog,
) -> dict[tuple[str, str, str], Assertion]:
    """The answer row that adjudicates each group, by :func:`_group_key`.

    A group is adjudicated where an answer row there can set the value
    (:func:`_drives_value`). Two such answers that disagree with each other
    adjudicate nothing, so the group stays a conflict.
    """
    answers: dict[tuple[str, str, str], list[Assertion]] = {}
    for entry in catalog.entries:
        if _drives_value(entry):
            answers.setdefault(_group_key(entry), []).append(entry)
    return {
        key: rows[0]
        for key, rows in answers.items()
        if not any(disagree(rows[0], other) for other in rows[1:])
    }


def _value_groups(
    catalog: AssertionCatalog,
) -> dict[tuple[str, str, str], dict[str, Assertion]]:
    """The rows that state a value (:func:`states_value`), by
    :func:`_group_key`: the first row of each value, by the key that the
    assertion ID gives the value (:func:`identity_parts`)."""
    groups: dict[tuple[str, str, str], dict[str, Assertion]] = {}
    for entry in catalog.entries:
        if states_value(entry):
            values = groups.setdefault(_group_key(entry), {})
            values.setdefault(identity_parts(entry).value, entry)
    return groups


def states_value(entry: Assertion) -> bool:
    """Whether a row states a value: it holds one, not :data:`UNKNOWN`, and
    :func:`admissible` admits it. Only such a row takes part in a conflict or
    supplies a projected value."""
    return admissible(entry) and entry.value != UNKNOWN


def _group_key(entry: Assertion) -> tuple[str, str, str]:
    """The subject, predicate and scope that a :class:`Conflict` names."""
    return (entry.subject, entry.predicate, _scope_key(entry.scope))


def _conflict_keys(found: Iterable[Conflict]) -> frozenset[tuple[str, str, str]]:
    """The :func:`_group_key` of each conflict in ``found``."""
    return frozenset(
        (conflict.subject, conflict.predicate, conflict.scope) for conflict in found
    )


def _rows_in(
    catalog: AssertionCatalog, keys: frozenset[tuple[str, str, str]]
) -> tuple[Assertion, ...]:
    """Each row that states a value (:func:`states_value`) at one of
    ``keys``, in catalog order."""
    return tuple(
        entry
        for entry in catalog.entries
        if states_value(entry) and _group_key(entry) in keys
    )


def _cross_conflicts(
    groups: Mapping[tuple[str, str, str], Mapping[str, Assertion]],
) -> set[Conflict]:
    """The conflicts of :data:`CROSS_CONFLICTS` pairs, one for each side."""
    found = set()
    for missing, present in CROSS_CONFLICTS:
        for (subject, predicate, scope), rows in groups.items():
            if predicate != missing:
                continue
            absent = {row.value for row in rows.values() if states_missing(row)}
            there = {
                row.value
                for row in groups.get((subject, present, scope), {}).values()
                if states_present(row)
            }
            if absent and there:
                values = tuple(sorted(absent | there))
                found.add(Conflict(subject, missing, scope, values, "cross"))
                found.add(Conflict(subject, present, scope, values, "cross"))
    return found


#: Each ordered pair of predicates whose rows disagree across predicates
#: (:func:`conflicts`): about one subject and scope, a row of the first states
#: its control missing while a row of the second states it present. A stated
#: table, not an inferred one (the maintainer's ruling of 2026-11-23 on #2307
#: N2). An authentication mechanism pairs one way with a presented credential
#: and with a second factor: a mechanism such as an address allow list presents
#: no credential and asks no second factor. Each extracted verification
#: predicate and the question part that asks the same control are paired both
#: ways.
CROSS_CONFLICTS: tuple[tuple[PredicateName, PredicateName], ...] = (
    ("authentication-mechanism", "credential-presented"),
    ("authentication-mechanism", "mfa-requirement"),
    ("content-validation", "content-validation-validates"),
    ("content-validation-validates", "content-validation"),
    ("origin-verification", "provenance-sender"),
    ("provenance-sender", "origin-verification"),
    ("destination-verification", "destination"),
    ("destination", "destination-verification"),
)

#: Each attribute and predicate whose facts are equivalent (ADR 0180, section
#: 4). The table states each pair, and code infers no pair from the registry.
#: A pair is here only where the terms of the predicate and the values of the
#: attribute are one set, and ``tests/test_assertions.py`` holds that.
EQUIVALENT_FACTS: tuple[tuple[ProjectedField, PredicateName], ...] = (
    ("exposure", "internet-exposure"),
)


def projection_fields() -> Mapping[str, ProjectedField]:
    """Which graph field each projecting predicate is authoritative for.

    Read off :data:`REGISTRY` rather than listed again. ``tests/test_assertions.py``
    holds every entry to a field a real element class declares, so a predicate
    that projects into a field the schema does not have fails there.
    """
    return MappingProxyType(
        {
            name: predicate.projects_into
            for name, predicate in REGISTRY.items()
            if predicate.projects_into
        }
    )


#: What a catalog holds about one subject under one predicate, over each scope
#: of the rows that the reader takes: each scope for :class:`Answer`, and one
#: scope for :meth:`Answer.at` and a fact group of the typed graph.
#: ``unasked`` is no row at all; ``conflicting`` is a disagreement at some
#: scope; ``unknown`` is no disagreement and a scope with no settled row;
#: ``answered`` is a settled row at each scope. So a value that one scope
#: settles does not hide an open fact of another scope.
CatalogStatus = Literal["unasked", "answered", "unknown", "conflicting"]


@dataclass(frozen=True)
class Answer:
    """What the catalog says about one subject under one predicate.

    ``rows`` is every row, whatever its scope, value or assessment.
    ``settled`` is the subset a consumer may rest a definite conclusion on,
    by :func:`settled`'s one rule. ``conflicts`` is the disagreements on this
    subject and predicate, kept visible rather than resolved.

    A scoped row is settled **for its scope** and answers nothing wider: a
    second factor required for administrators says nothing about shoppers,
    and a reader that needs the fact of one scope asks :meth:`at`.
    """

    subject: str
    predicate: str
    rows: tuple[Assertion, ...]
    settled: tuple[Assertion, ...]
    conflicts: tuple[Conflict, ...]

    @property
    def status(self) -> CatalogStatus:
        if self.conflicts:
            return "conflicting"
        settled_scopes = {_scope_key(entry.scope) for entry in self.settled}
        if any(_scope_key(entry.scope) not in settled_scopes for entry in self.rows):
            return "unknown"
        return "answered" if self.rows else "unasked"

    def at(self, scope: Collection[Qualifier]) -> Answer:
        """What the catalog says at ``scope`` alone. An empty scope is the
        fact with no qualifier, and never "each scope"."""
        key = _scope_key(scope)
        return replace(
            self,
            rows=tuple(row for row in self.rows if _scope_key(row.scope) == key),
            settled=tuple(row for row in self.settled if _scope_key(row.scope) == key),
            conflicts=tuple(found for found in self.conflicts if found.scope == key),
        )


#: The :class:`Answer` of one subject and one predicate of a catalog, as
#: :func:`answers_of` gives it.
AnswerAt = Callable[[str, str], Answer]


def disputed(catalog: AssertionCatalog) -> tuple[Assertion, ...]:
    """Every row that would be settled but for a disagreement, in catalog order.

    An admissible row holding a value, at a subject, predicate and scope where
    :func:`conflicts` finds another admissible row stating something else, of
    the same predicate or of the other predicate of a :data:`CROSS_CONFLICTS`
    pair. Neither side is a fact, and the disagreement is itself a question,
    so the evidence catalog offers each side as an open one.

    A row that an answer overrules is neither disputed nor settled: the
    answer adjudicates its group (ADR 0163), so the fact is no open question,
    and the row stays in the catalog as what its Source stated.
    """
    return _rows_in(catalog, _conflict_keys(conflicts(catalog)))


def settled(catalog: AssertionCatalog) -> tuple[Assertion, ...]:
    """Every row a consumer may rest a definite conclusion on, in catalog order.

    A row is settled when it holds a value rather than :data:`UNKNOWN`, its
    predicate is registered, its assessment is one :data:`PROJECTS_UNDER`
    admits, and no other row disagrees with it at its subject, predicate and
    scope, or across a :data:`CROSS_CONFLICTS` pair (:func:`conflicts`). A
    conflict settles nothing on either side until a recorded adjudication does,
    and an ``unsupported`` or ``unresolved`` row is set aside rather than read
    as a fact.

    The rule reads the catalog alone. Against a model, :func:`contradicted`
    names the settled rows the graph attribute states the opposite of, and
    the evidence catalog offers those as open questions.

    ``inferred`` and ``derived`` rows are settled: they are this service's
    conclusions rather than the source's, and every reader labels them by
    ``basis`` rather than dropping them, so an inference is visible as one.

    **An answer is the adjudication of a conflict** (ADR 0163). Where the
    rows of a group disagree and an answer there can set the value, the
    answer and each row that agrees with it are settled, and a row that
    disagrees with the answer is not. This holds for every predicate.
    """
    disputes = _conflict_keys(_disagreements(catalog))
    adjudicated = _adjudications(catalog)

    def counts(entry: Assertion) -> bool:
        key = _group_key(entry)
        if key not in disputes:
            return True
        answer = adjudicated.get(key)
        return answer is not None and not disagree(entry, answer)

    return tuple(
        entry for entry in catalog.entries if states_value(entry) and counts(entry)
    )


def admissible(entry: Assertion) -> bool:
    """Whether one row, on its own, may state its value to any reader.

    A row is admissible when its predicate is registered and its assessment is
    one :data:`PROJECTS_UNDER` admits.
    """
    return (
        parse_predicate(entry.predicate) is not None
        and PROJECTS_UNDER[entry.assessment]
    )


def writes_an_answer(entry: Originated) -> bool:
    """Whether this row writes a submitter's answer: its ``origin`` is ``answer``.

    **The one reader of "is this row an answer".** An answer to a question this
    service asked settles the fact, even against the sources (the maintainer's
    decision of 2026-09-25 on #1225), so :func:`project` lets one that may
    state its value (:func:`_drives_value`) outrank every other row, and the
    question readers find the row an earlier run wrote by it.
    """
    return entry.origin == "answer"


def _drives_value(entry: Assertion) -> bool:
    """Whether this row is an answer that alone makes its attribute's value.

    An answer outranks every other row (:func:`writes_an_answer`), but only where it
    may state its value at all: admissible, valued and unscoped. An answer a
    reviewer set aside makes no value, so the rows beside it still do.
    """
    return writes_an_answer(entry) and states_value(entry) and not entry.scope


def _value_rows(rows: Sequence[Assertion]) -> list[Assertion]:
    """The rows under one attribute that state its value, in the order given.

    A row states a value where it holds one and :func:`admissible` admits it. Where an
    answer may state its value (:func:`_drives_value`), the answers alone do:
    the rows beside them stay in the catalog as the facts they state.
    :func:`project` reads the value from these rows,
    :func:`_unchecked_over_lead` reads their reviews, and
    :func:`contradictions` compares their states with the graph.
    """
    valued = [entry for entry in rows if states_value(entry)]
    return [entry for entry in valued if _drives_value(entry)] or valued


def missing_value(predicate: Predicate) -> str:
    """The value a row of ``predicate`` writes to state its control missing.

    **The one reader of which value says a control is not there.** For a part
    that protects on "yes", it is the value its "no" writes: a capacity part's
    ``no`` says there is no limit. For every other predicate it is
    :data:`ABSENT`. A part that protects on "no" asks whether a harm can
    happen, and names no control.
    """
    asked = predicate.asked
    if asked is None or asked.protects != "yes":
        return ABSENT
    return asked.values.get("no", ABSENT)


def states_present(entry: Assertion) -> bool:
    """Whether this row states that its control is there.

    A row that holds a value, and neither :data:`UNKNOWN` nor a missing
    control (:func:`states_missing`). For a part that protects on "yes", only
    the value its "yes" writes says so: ``not applicable`` names no control.
    """
    if entry.value == UNKNOWN or states_missing(entry):
        return False
    name = parse_predicate(entry.predicate)
    asked = None if name is None else REGISTRY[name].asked
    if asked is None or asked.protects != "yes":
        return True
    return entry.value == asked.values.get("yes")


def states_missing(entry: Assertion) -> bool:
    """Whether this row states that its control is not there.

    **The one reader of "is this control missing".** The value is
    :data:`ABSENT` or the predicate's :func:`missing_value`.
    """
    name = parse_predicate(entry.predicate)
    missing = ABSENT if name is None else missing_value(REGISTRY[name])
    return entry.value in (ABSENT, missing)


def answers_of(catalog: AssertionCatalog) -> AnswerAt:
    """What ``catalog`` holds about each subject under each predicate.

    The typed query every consumer asks instead of walking the rows: a
    consumer that walked them would decide for itself which rows count, and
    two consumers would decide differently. An answer is **per subject and
    per predicate by construction**, so a control on one interaction can
    never suppress an unknown on another, and a mechanism can never imply a
    second factor, a grant or a rotation.

    It groups the rows, the settled rows and the conflicts by place once. So
    a caller that asks of many places reads the catalog once, and not once
    for each place. The answers read ``catalog`` as it is at the call.
    """
    rows: defaultdict[tuple[str, str], list[Assertion]] = defaultdict(list)
    for entry in catalog.entries:
        rows[entry.subject, entry.predicate].append(entry)
    held: defaultdict[tuple[str, str], list[Assertion]] = defaultdict(list)
    for entry in settled(catalog):
        held[entry.subject, entry.predicate].append(entry)
    disagreements: defaultdict[tuple[str, str], list[Conflict]] = defaultdict(list)
    for conflict in conflicts(catalog):
        disagreements[conflict.subject, conflict.predicate].append(conflict)

    def at(subject: str, predicate: str) -> Answer:
        place = (subject, predicate)
        return Answer(
            subject=subject,
            predicate=predicate,
            rows=tuple(rows.get(place, ())),
            settled=tuple(held.get(place, ())),
            conflicts=tuple(disagreements.get(place, ())),
        )

    return at


def catalog_issues(
    catalog: AssertionCatalog,
    *,
    model: SystemModel,
    sources: Mapping[str, str],
    sections: Collection[PlanSection],
) -> list[GateIssue]:
    """Every way this catalog is malformed; an empty result means it is ready.

    Each issue comes with the origin of the row that it refuses
    (:class:`GateIssue`), so :func:`quarantine` removes that row and no other
    observation of its assertion.

    ``model`` is the model each graph binding must resolve in. ``sources`` is
    the text each span must name. ``sections`` gives the label and the
    offsets of each section of the job's plan, and a span that names another
    section is refused. **A check that cannot be made is never a
    check that passed**: with no sources, the span checks do not run, and
    :func:`_span_issues` says so.

    The version and the counts are checked first and return alone. A catalog
    keyed by another registry says nothing this one can read, and a catalog too
    large to read cannot be made acceptable by fixing its rows.
    """
    if catalog.registry_version != REGISTRY_VERSION:
        return [
            GateIssue(
                CatalogIssue(
                    code="wrong-registry-version",
                    message=f"registry version {catalog.registry_version} keyed these"
                    f" rows; this service reads version {REGISTRY_VERSION}",
                )
            )
        ]
    # A superseded row is a row of a Source too, and the cap bounds the
    # stored catalog.
    extracted = sum(
        1
        for entry in (*catalog.entries, *catalog.superseded)
        if not writes_an_answer(entry)
    )
    if extracted > MAX_JOB_ASSERTIONS:
        return [
            GateIssue(
                CatalogIssue(
                    code="too-many-assertions",
                    message=f"{extracted} assertions; the cap is {MAX_JOB_ASSERTIONS}",
                )
            )
        ]
    if len(catalog.subjects) > MAX_SUBJECTS:
        return [
            GateIssue(
                CatalogIssue(
                    code="too-many-subjects",
                    message=f"{len(catalog.subjects)} subjects; the cap is"
                    f" {MAX_SUBJECTS}",
                )
            )
        ]

    issues = [GateIssue(issue) for issue in _subject_issues(catalog, model)]
    by_id = {subject.id: subject for subject in catalog.subjects}
    checked = _checked(sources, sections)

    # One identity per row, computed once. Four checks below read them, and
    # recomputing per check is how two of them would come to disagree.
    rows, superseded = (
        tuple(
            (entry, assertion_id(entry))
            for entry in listed
            if parse_predicate(entry.predicate) is not None
        )
        for listed in (catalog.entries, catalog.superseded)
    )
    identities = frozenset(identity for _, identity in rows)

    issues.extend(
        GateIssue(
            CatalogIssue(
                code="unknown-predicate",
                message=f"{entry.predicate!r} is not a registered predicate",
                subject=entry.subject,
            )
        )
        for entry in (*catalog.entries, *catalog.superseded)
        if parse_predicate(entry.predicate) is None
    )
    for entry, identity in rows:
        issues.extend(
            GateIssue(issue, entry.origin)
            for issue in _entry_issues(entry, identity, by_id, checked)
        )
    # A premise can be a superseded row, which keeps its value.
    issues.extend(
        _identity_issues(rows, identities | {identity for _, identity in superseded})
    )
    issues.extend(_circular_issues(rows))
    issues.extend(
        GateIssue(issue) for issue in _supersession_issues(rows, superseded, model)
    )
    return issues


def _supersession_issues(
    rows: tuple[tuple[Assertion, str], ...],
    superseded: tuple[tuple[Assertion, str], ...],
    model: SystemModel,
) -> list[CatalogIssue]:
    """Each superseded row that no answer can have superseded (ADR 0180,
    section 5).

    ``rows`` and ``superseded`` are the rows of the two lists of the catalog,
    each with its assertion ID. The gate checks no other part of a superseded
    row, because no reader but the writer reads it, and a row that the writer
    brings back to the entries meets each check there. It accepts a
    superseded row of a Source in two cases:

    - An answer row about its subject and scope supersedes it: the answer is
      at the place of the row (:func:`place_identity`) and the row states no
      value (:func:`states_value`), or the two rows disagree
      (:func:`disagree`), at its place or across a :data:`CROSS_CONFLICTS`
      pair.
    - The row is unscoped and reaches an attribute that a submitter's answer
      settled (:func:`~katra.system_model.answered_places`).

    It refuses each other superseded row, and also two kinds that these cases
    do not exclude. An answer row is refused, because no answer supersedes an
    answer. A row whose assertion ID a row of the entries has is refused,
    because the rows of one ID state one value, so an answer supersedes all
    of them or none.
    """
    answers: defaultdict[tuple[str, str], list[Assertion]] = defaultdict(list)
    live = set()
    for entry, identity in rows:
        live.add(identity)
        if writes_an_answer(entry):
            answers[entry.subject, _scope_key(entry.scope)].append(entry)
    answered = answered_places(model)

    def answered_over(entry: Assertion) -> bool:
        attribute = projected_attribute(entry.predicate, entry.subject)
        if attribute and not entry.scope and (entry.subject, attribute) in answered:
            return True
        # The answers about the subject and the scope of the row: one of its
        # predicate is at its place.
        return any(
            disagree(answer, entry)
            or (answer.predicate == entry.predicate and not states_value(entry))
            for answer in answers.get((entry.subject, _scope_key(entry.scope)), ())
        )

    return [
        CatalogIssue(
            code="superseded-without-answer",
            message="no answer supersedes this row, so it is no superseded row",
            assertion=identity,
        )
        for entry, identity in superseded
        if writes_an_answer(entry) or identity in live or not answered_over(entry)
    ]


def _subject_issues(
    catalog: AssertionCatalog, model: SystemModel
) -> list[CatalogIssue]:
    """Repeated subjects, mistyped IDs, and bindings the model does not hold."""
    issues = []
    seen: set[str] = set()
    element_ids = {element.id for element in model.elements()}
    for subject in catalog.subjects:
        if subject.id in seen:
            issues.append(
                CatalogIssue(
                    code="duplicate-subject",
                    message=f"subject {subject.id!r} is declared more than once",
                    subject=subject.id,
                )
            )
        seen.add(subject.id)
        prefix = id_prefix(subject.id)
        if prefix not in SUBJECT_PREFIXES[subject.type]:
            issues.append(
                CatalogIssue(
                    code="subject-type-mismatch",
                    message=f"subject {subject.id!r} is typed {subject.type!r},"
                    f" whose IDs start with"
                    f" {', '.join(sorted(SUBJECT_PREFIXES[subject.type]))}",
                    subject=subject.id,
                )
            )
        elif subject.type in GRAPH_BOUND and subject.id not in element_ids:
            issues.append(
                CatalogIssue(
                    code="dangling-binding",
                    message=f"subject {subject.id!r} is graph-bound and the model"
                    " holds no such element",
                    subject=subject.id,
                )
            )
    return issues


def _entry_issues(
    entry: Assertion,
    identity: str,
    by_id: Mapping[str, Subject],
    checked: Mapping[str, _Checked],
) -> list[CatalogIssue]:
    """Everything decidable about one assertion on its own."""
    predicate = table_entry(REGISTRY, entry.predicate)
    issues = []

    def refuse(code: CatalogIssueCode, message: str) -> None:
        issues.append(CatalogIssue(code=code, message=message, assertion=identity))

    subject = by_id.get(entry.subject)
    if subject is None:
        refuse("dangling-subject", f"no subject {entry.subject!r} is declared")
    elif subject.type not in predicate.subjects:
        refuse(
            "wrong-subject-type",
            f"{entry.predicate!r} accepts"
            f" {', '.join(sorted(predicate.subjects))}, not {subject.type!r}",
        )

    if not predicate.admits(entry.value, by_id):
        refuse("illegal-value", f"{entry.value!r} is not a legal value here")
    elif predicate.value == "reference":
        referent = by_id.get(entry.value)
        if referent is not None and referent.type not in predicate.refers_to:
            refuse(
                "illegal-value",
                f"{entry.predicate!r} refers to"
                f" {', '.join(sorted(predicate.refers_to))}, not {referent.type!r}",
            )

    for qualifier in entry.scope:
        if not keeps_text(qualifier.value):
            refuse(
                "illegal-value",
                f"the {qualifier.kind} qualifier {qualifier.value!r} is only"
                " markup or whitespace, so it names no scope",
            )

    if entry.value == UNKNOWN and entry.reason is None:
        refuse("missing-reason", "an unknown value says why it is unknown")
    if entry.value != UNKNOWN and entry.reason is not None:
        refuse("unwanted-reason", "only an unknown value carries a reason")

    missing = [kind for kind in predicate.requires if kind not in _kinds(entry)]
    if missing:
        refuse("missing-scope", f"{entry.predicate!r} needs {', '.join(missing)}")

    # An unknown needs no span, whatever its basis: there is nothing to quote
    # when the sources do not answer. A `hedged` unknown may still carry the
    # words somebody hedged with, which is why the span is optional rather than
    # refused.
    if predicate.stated_only and entry.basis != "stated":
        refuse(
            "inference-refused",
            f"{entry.predicate!r} says which element a subject is, so the"
            f" sources have to state it; this row's basis is {entry.basis!r}",
        )
    if entry.basis == "stated" and entry.value != UNKNOWN and not entry.support:
        refuse(
            "unsupported-assertion",
            "a stated value cites the words that state it, and a quote not"
            " found in the source it names takes no span",
        )
    if len(entry.support) > MAX_SPANS:
        # Refused rather than cut: a row that kept its first eight spans and
        # dropped the rest would claim less support than it cited and say
        # nothing about the difference.
        refuse(
            "too-many-spans",
            f"{len(entry.support)} support spans, and a row carries at most"
            f" {MAX_SPANS}; a statement resting on more is a summary",
        )
    # An inference says what it rests on, in words a person reads and, where
    # code made it, in rows. **Not in rows alone**: an assertion's identity is
    # computed, so a model writing a premise ID would be writing a key it
    # cannot compute, and demanding one gets a fabricated reference rather
    # than a basis. The words are required; the rows are optional and checked
    # where they are given.
    if entry.basis in ("inferred", "derived") and not entry.explanation:
        refuse("missing-premise", "an inferred or derived value says what it rests on")
    if entry.exclusive and (entry.basis != "stated" or not entry.support):
        refuse(
            "exclusive-without-support",
            "an exclusivity claim is a source's claim, so it cites the words",
        )
    if entry.assessment != "unchecked" and not entry.assessor:
        refuse("unassessed-assessor", "an assessment names who made it")

    issues.extend(_span_issues(entry, identity, checked))
    return issues


def _kinds(entry: Assertion) -> frozenset[str]:
    """The qualifier kinds this assertion's scope carries."""
    return frozenset(qualifier.kind for qualifier in entry.scope)


@dataclass(frozen=True)
class _Checked:
    """One source digested and folded once, for every span checked against it.

    A catalog carries many spans and a job carries few sources, so the work
    belongs to the source — the argument :class:`SpanSource` already makes for
    the resolver's side. A digest recomputed per span reads the whole
    submission once per span: at :data:`MAX_ASSERTIONS` rows of
    :data:`MAX_SPANS` spans that is 4000 reads of one text, measured at 0.77 s
    against 0.00018 s for one, over the 100 KiB ``max_source_bytes`` admits.

    **Not :class:`SpanSource`, and the reason is measured rather than tidy.**
    That one folds a source so a quote can be *located* in it, which needs the
    word index :func:`~katra.grounding.index_source` builds. This
    one folds a source so a recorded span can be *verified* against it, which
    needs the raw text — a span names offsets into the exact retained text —
    and never reads that index.

    Their digests and haystacks do agree and are computed twice, which is 5.9 ms
    of a 100 KiB source per job. Merging them would make the gate build the
    index it does not read: 47.1 ms in place of 5.9 ms, so one type costs 41 ms
    to save 5.9. The duplicated fold is the cheaper half by a factor of seven,
    and a reader who spots the overlap should read this before repairing it.
    """

    text: str
    digest: str
    haystack: str
    #: The offsets of each section of the job's plan in this source.
    sections: frozenset[tuple[int, int]] = frozenset()
    #: Each section folded once in one pass of the gate, by its offsets.
    folded: dict[tuple[int, int], str] = field(default_factory=dict)

    def section_haystack(self, start: int, end: int) -> str:
        """The folded text of the section ``start`` to ``end``, folded once
        for every span of the pass that names it."""
        held = self.folded.get((start, end))
        if held is None:
            held = self.folded[(start, end)] = normalize(self.text[start:end])
        return held


def _checked(
    sources: Mapping[str, str], sections: Collection[PlanSection]
) -> Mapping[str, _Checked]:
    """Every source folded once for the span checks, keyed by label, with the
    offsets of each section of the job's plan in it.

    Named for what it returns rather than for a check, as :func:`_prepare` is:
    it verifies nothing, and the gate is what reads it.
    """
    return {
        label: _Checked(
            text,
            text_digest(text),
            normalize(text),
            frozenset(
                (section.start, section.end)
                for section in sections
                if section.label == label
            ),
        )
        for label, text in sources.items()
    }


def _span_issues(
    entry: Assertion, identity: str, checked: Mapping[str, _Checked]
) -> list[CatalogIssue]:
    """Whether each span still names the words it was taken from, and only them.

    Skipped where the caller supplied no sources, which is the one case a
    reader has to know about: without the text there is nothing to check a
    quote against, and inventing a pass would be the failure this module exists
    to prevent.

    The last check is the one a reader does not expect. Offsets that hold the
    quote are not yet offsets that *name* it: a submission that says one thing
    twice holds the quote in both places, and a span into the first copy says
    nothing about which copy the row rests on. #926 asks that such a quote keep
    its ambiguity, so the gate refuses it rather than let the matcher's choice
    of the first placement stand as a citation.

    **It asks that of a span's own fragment, which is weaker than asking it of
    the quote.** A quote that marks a cut takes one span per fragment, and the
    cut's ordering — each fragment after the last — can pin a sequence whose
    fragments repeat on their own. This sees the fragment, so it refuses that
    row where the sequence had already resolved it. The stronger question
    needs the whole quote, which only the resolver still holds; asking the
    weaker one here and saying so beats a gate that passes what it cannot
    check. Measured on 2026-09-16: **no assertion quote in the corpus or the
    archive marks a cut**, over 79 signed and 829 archived, so the case is
    unobserved rather than handled.
    """
    if not checked:
        return []
    issues = []
    for span in entry.support:
        source = checked.get(span.source_label)
        if source is None:
            issues.append(
                CatalogIssue(
                    code="dangling-source",
                    message=f"no source is labelled {span.source_label!r}",
                    assertion=identity,
                )
            )
            continue
        if span.digest != source.digest:
            issues.append(
                CatalogIssue(
                    code="stale-digest",
                    message=f"source {span.source_label!r} changed since this span"
                    " was taken",
                    assertion=identity,
                )
            )
            continue
        window = source.text[span.start : span.end]
        if span.end > len(source.text) or not verify_quote(span.quote, window):
            issues.append(
                CatalogIssue(
                    code="unverifiable-span",
                    message=f"offsets {span.start}-{span.end} of"
                    f" {span.source_label!r} do not hold this quote",
                    assertion=identity,
                )
            )
            continue
        section = span.section
        if section is not None and (section.start, section.end) not in source.sections:
            issues.append(
                CatalogIssue(
                    code="unverifiable-span",
                    message=f"offsets {section.start}-{section.end} of"
                    f" {span.source_label!r} name no section of this job",
                    assertion=identity,
                )
            )
            continue
        haystack = (
            source.haystack
            if section is None
            else source.section_haystack(section.start, section.end)
        )
        if ambiguous_quote(span.quote, haystack):
            issues.append(
                CatalogIssue(
                    code="ambiguous-span",
                    message=f"source {span.source_label!r} holds this quote in more"
                    " than one place, so these offsets name no one of them; quote"
                    " enough of the source to say which",
                    assertion=identity,
                )
            )
    return issues


def _identity_issues(
    rows: tuple[tuple[Assertion, str], ...], identities: Collection[str]
) -> list[GateIssue]:
    """Repeated identities of one origin, and premises that name no assertion
    here.

    Two rows of two origins with one identity are two observations of one
    assertion (ADR 0180, section 2), so only two rows of one origin repeat
    an identity.
    """
    issues = []
    seen: set[tuple[str, str]] = set()
    for entry, identity in rows:
        if (identity, entry.origin) in seen:
            issues.append(
                GateIssue(
                    CatalogIssue(
                        code="duplicate-assertion",
                        message="two rows of one origin share one identity; one row"
                        " carries both spans",
                        assertion=identity,
                    ),
                    entry.origin,
                )
            )
        seen.add((identity, entry.origin))
        issues.extend(
            GateIssue(
                CatalogIssue(
                    code="dangling-premise",
                    message=f"premise {premise!r} is no assertion here",
                    assertion=identity,
                ),
                entry.origin,
            )
            for premise in entry.premises
            if premise not in identities
        )
    return issues


def _circular_issues(rows: tuple[tuple[Assertion, str], ...]) -> list[GateIssue]:
    """Each row whose support comes back to itself, or rests on such a row.

    The decision is about one observation. A row has support where it names no
    premise, or where each of its premises names an assertion that a row
    supports with no help from this row's own assertion ID. So an answer keeps
    its own support beside an inferred row with its assertion ID that closes a
    circle, and the result does not depend on the order of the rows. A premise
    that names no row of ``rows`` closes no circle: it is a superseded row, or
    :func:`_identity_issues` reports it.

    The one row of an assertion ID gets support only after its premises do, so
    one read of the catalog decides each such row. Only an ID with a second row
    needs a read with its own rows left out.
    """
    counts = Counter(identity for _, identity in rows)
    needs = [
        (identity, counts.keys() & set(entry.premises)) for entry, identity in rows
    ]
    supported = _supported(needs)
    supported_without = {
        identity: _supported(needs, without=identity)
        for identity in {held for held, premises in needs if premises}
        if counts[identity] > 1
    }
    return [
        GateIssue(
            CatalogIssue(
                code="circular-support",
                message="the premises of this row rest on the row itself or on a"
                " circle of rows",
                assertion=identity,
            ),
            origin,
        )
        for identity, origin in sorted(
            (identity, entry.origin)
            for (entry, identity), (_, premises) in zip(rows, needs, strict=True)
            if not premises <= supported_without.get(identity, supported)
        )
    ]


def _supported(
    needs: Sequence[tuple[str, set[str]]], *, without: str | None = None
) -> set[str]:
    """The assertion IDs that a row of ``needs`` supports, with the rows of the
    assertion ID ``without`` left out where it is given.

    Each entry of ``needs`` is the assertion ID of a row and the premises that
    the row needs. Each premise is followed once, so one call costs the size
    of the catalog and not its depth.
    """
    waiting = [len(premises) for _, premises in needs]
    resting: defaultdict[str, list[int]] = defaultdict(list)
    for index, (_, premises) in enumerate(needs):
        for premise in premises:
            resting[premise].append(index)
    found: set[str] = set()
    ready = [identity for identity, premises in needs if not premises]
    while ready:
        identity = ready.pop()
        if identity == without or identity in found:
            continue
        found.add(identity)
        for index in resting[identity]:
            waiting[index] -= 1
            if not waiting[index]:
                ready.append(needs[index][0])
    return found


# --- What a model emits, and what code builds from it ------------------------
#
# The **Proposal** shape, for the reason ``claims.Proposal`` gives: a model
# names its evidence and code constructs the record, so a support span's
# offsets and the quote beside them can never disagree. Two flat lists a
# provider's schema compiler can express exactly.


class QuoteProposal(BaseModel):
    """A span of a source a model proposes, in the model's own spelling.

    No offsets. :func:`_resolve` finds where the quote sits, or refuses
    it, which is what keeps a span from claiming a position the source does not
    hold.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_label: str = Field(min_length=1, max_length=MAX_LABEL_CHARS)
    quote: str = Field(min_length=1, max_length=EXCERPT_MAX_CHARS)


class AssertionProposal(BaseModel):
    """One assertion a model proposes, before code resolves it.

    ``subject`` reads one of two ways, and ``subject_type`` decides which. For
    ``component``, ``interaction`` and ``zone`` it is an **Element ID** from the
    model the node was shown, snapped against that model exactly as a **Lane
    Agent**'s element reference is. For ``principal``, ``credential`` and
    ``artifact`` it is a short name, and code slugs it into the subject ID.

    ``value`` reads by the predicate: a term from its vocabulary, free text, or
    — for a reference predicate — the *name* of what it points at, which code
    resolves the same two ways. A model never writes a subject ID it would have
    to compute.

    There is no premise list. An assertion's identity is computed, so a premise
    ID is a key a model cannot write; an inference states its basis in
    ``explanation``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject_type: SubjectType
    subject: str = Field(min_length=1, max_length=300)
    #: A name of the registry. :func:`proposal_schema` gives a model the names.
    predicate: str = Field(min_length=1, max_length=60)
    value: str = Field(min_length=1, max_length=CONTROL_VALUE_MAX_CHARS)
    reason: ProposedReason | None = None
    scope: list[Qualifier] = Field(default_factory=list, max_length=MAX_QUALIFIERS)
    basis: ProposedBasis
    quotes: list[QuoteProposal] = Field(default_factory=list, max_length=MAX_SPANS)
    explanation: str = Field(default="", max_length=1000)
    #: See :attr:`Assertion.exclusive`. A model sets it only where the source
    #: says the set is complete.
    exclusive: bool = False


class CatalogProposal(BaseModel):
    """What the assertion node emits: one flat list and nothing else.

    The subject table is **derived** rather than declared. A model that listed
    subjects beside the rows that name them would have two places to spell one
    subject, and the two would eventually differ.
    """

    model_config = ConfigDict(extra="forbid")

    #: **No cap on the schema, and the bound is in :func:`_resolve`.**
    #: A root-level array of objects carrying ``maxItems`` is a shape Google's
    #: structured output refuses — measured, and the only feature separating
    #: this schema from the extraction schema that runs on the same route. A
    #: model's output schema is a vendor-neutral surface, so a bound that a
    #: vendor refuses belongs where code enforces it rather than where a
    #: provider has to accept it.
    assertions: list[AssertionProposal] = Field(default_factory=list)


@cache
def proposal_schema(predicates: frozenset[str]) -> type[CatalogProposal]:
    """The schema of the assertion pass over the active ``predicates``: the
    extracted ones, and the types of their subjects.

    The schema lists the names, on the rule :class:`Assumption` follows: a model
    asked for a bounded string eventually writes prose into it. Both enums are
    schema facts and not validators. So a value outside one refuses its own row,
    in :func:`_resolve_row`, and not the whole answer. The names and the
    docstrings are those of the base classes, because the schema shows both.
    """
    active = sorted(EXTRACTED.keys() & predicates)
    types = {subject for name in active for subject in REGISTRY[name].subjects}
    row = create_model(
        "AssertionProposal",
        __base__=AssertionProposal,
        __doc__=AssertionProposal.__doc__,
        subject_type=(
            Annotated[
                SubjectType,
                Field(
                    json_schema_extra={
                        "enum": [t for t in get_args(SubjectType) if t in types]
                    }
                ),
            ],
            ...,
        ),
        predicate=(
            Annotated[
                str,
                AssertionProposal.model_fields["predicate"],
                Field(json_schema_extra={"enum": [*active]}),
            ],
            ...,
        ),
    )
    return create_model(
        "CatalogProposal",
        __base__=CatalogProposal,
        __doc__=CatalogProposal.__doc__,
        assertions=(list[row], Field(default_factory=list)),  # type: ignore[valid-type]
    )


class AssertCall(BaseModel):
    """One call of ``assert`` on a job in sections, as the resolver reads its
    rows (ADR 0174): how many ``rows`` of the joined proposal it wrote, the
    ``label`` and the ``kind`` of the Source of its section, or ``None`` and
    ``diagram`` for the diagrams that code models, and the offsets ``start``
    to ``end`` of its section in that Source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: int = Field(ge=0)
    label: str | None
    kind: SourceKind
    start: int = Field(ge=0)
    end: int = Field(ge=0)


def _resolve(
    proposal: CatalogProposal,
    model: SystemModel,
    sources: Mapping[str, str],
    readings: Mapping[str, TypedDfd],
    calls: Sequence[AssertCall] | None,
    predicates: Collection[str],
) -> tuple[AssertionCatalog, list[CatalogIssue], dict[int, str]]:
    """Build the catalog a proposal describes, and say what it cost.

    The third value is the identity each kept proposed row built, by the
    row's index, which :meth:`AssertionRecord.resolved` reads to say which
    proposed row the record lost.

    **The resolver constructs, so the gate cannot fail.** Every row it keeps is
    one :func:`catalog_issues` raises nothing for, and every row it drops comes
    back as an issue naming why — the shape a **Proposal** already has, where
    an agent selects and the service builds.

    Five things happen to a row, in order. Its predicate is looked up, and one
    that is not registered, not extracted or not in ``predicates`` drops it.
    Its subject is resolved: a graph-bound one is snapped against the model's
    element IDs, and one of this layer's own is slugged from the name written.
    Its quotes are located in the sources they name, and a ``stated`` row left
    with no span drops rather than take a fabricated one. **The built row is
    then put through the gate's own per-row rules**, and one the gate would
    refuse drops with the gate's reasons — so the contract above holds by
    construction (#961). Its identity is computed,
    and two rows that share one are **one row carrying both spans** — which is
    how two sources for one fact keep both provenances, rather than becoming a
    duplicate the gate refuses.

    A dropped row is not a lost fact. The issues are what the repair pass reads,
    and repair has the sources in front of it. Each issue names the proposed
    row it refused by :attr:`CatalogIssue.row`, so rows dropped is a count of
    distinct rows and never a count of issues.

    **A job of one call** (``calls`` is ``None``): the count is checked first
    and returns alone, as the gate's is: this is where :data:`MAX_ASSERTIONS`
    is enforced, because the schema cannot carry it without costing a vendor.

    **A job in sections** gives each of its ``calls`` (ADR 0174). The rows of
    a call above :data:`MAX_ASSERTIONS` drop, each with a ``call-over-cap``
    issue, and the other calls keep theirs. A speaker who restates a row in
    a later call corrects it (:func:`_without_corrected`). After the merge of
    one identity, the catalog keeps at most :data:`MAX_JOB_ASSERTIONS` rows
    (:func:`_within_job_cap`).

    **A confirmed reading's zones are code's** (ADR 0162). ``readings`` maps
    the label of each ``diagram`` Source from a confirmed reading to its typed
    DFD. A proposed ``network-membership`` row loses each quote of such a
    Source, and a row left with no quote is not built and costs no issue.
    Code then writes a row of the ``origin`` ``reading`` for each zone the
    reading places (:func:`_reading_rows`). A proposed row that states the
    same fact joins it, behind the reading's quote.
    """
    if calls is None and len(proposal.assertions) > MAX_ASSERTIONS:
        return (
            AssertionCatalog(),
            [
                CatalogIssue(
                    code="too-many-assertions",
                    message=f"{len(proposal.assertions)} assertions proposed;"
                    f" the cap is {MAX_ASSERTIONS}",
                )
            ],
            {},
        )
    # The pass writes no answer. A quote of the answers Source locates nothing,
    # as a quote of a source the job does not hold, so no row built here quotes
    # it and a row's origin and support agree.
    prepared = _prepare(
        {label: text for label, text in sources.items() if label != ANSWERS_LABEL}
    )
    checked = _checked(sources, _sections_of(calls))
    element_ids = [element.id for element in model.elements()]
    labels = {element.id: element.name for element in model.elements()}

    subjects: dict[str, Subject] = {}
    issues: list[CatalogIssue] = []
    identities: dict[int, str] = {}
    call_of = [] if calls is None else _call_of_rows(calls, len(proposal.assertions))
    over = set() if calls is None else _over_cap(calls, issues)

    voices = [] if calls is None else _voices(calls, sources)
    built: list[tuple[int, str, Assertion]] = []
    for index, proposed in enumerate(proposal.assertions):
        if calls is not None and call_of[index] in over:
            continue
        row = _without_reading_zones(proposed, readings)
        if row is None:
            continue
        section = None if calls is None else voices[call_of[index]]
        resolved = _resolve_row(
            index,
            row,
            element_ids,
            labels,
            subjects,
            _Located(prepared, section),
            checked,
            issues,
            predicates,
        )
        if resolved is None:
            continue
        identity, entry = resolved
        built.append((index, identity, entry))
    if calls is not None:
        built = _without_corrected(built, calls, call_of, voices, issues)

    grouped: dict[str, list[Assertion]] = {}
    for index, identity, entry in built:
        identities[index] = identity
        grouped.setdefault(identity, []).append(entry)

    code_rows: dict[str, list[Assertion]] = {}
    for entry, about in _reading_rows(model, readings, sources):
        identity = assertion_id(entry)
        declared = {**subjects, **{subject.id: subject for subject in about}}
        refused = _entry_issues(entry, identity, declared, checked)
        if refused:
            issues.extend(refused)
            continue
        for subject in about:
            subjects.setdefault(subject.id, subject)
        code_rows.setdefault(identity, []).append(entry)

    entries = [
        _one_row(grouped.get(identity, []), code_rows.get(identity, []), issues)
        for identity in {**grouped, **code_rows}
    ]
    if calls is not None:
        entries = _within_job_cap(entries, set(code_rows), subjects, issues)

    # Through :func:`_catalog`, so how a subject table is derived from rows is
    # written down once. It also drops a subject whose only row the gate then
    # refused: the subject was recorded while the row was being built, and a
    # table naming something no row is about says the catalog holds a fact it
    # does not.
    return _catalog(entries, subjects), issues, identities


def _sections_of(calls: Sequence[AssertCall] | None) -> list[PlanSection]:
    """The section of each call that has one: each call but the call of the
    diagrams, which code wrote from the plan's own sections
    (:func:`~katra.sections.assert_section_calls`)."""
    return plan_sections(call.model_dump() for call in calls or ())


def _call_of_rows(calls: Sequence[AssertCall], rows: int) -> list[int]:
    """The call that wrote each row of a joined proposal, by the row's index.

    Raises :class:`ValueError` where the calls give another count of rows
    than the proposal holds, because code wrote both from one join.
    """
    owners = [number for number, call in enumerate(calls) for _ in range(call.rows)]
    if len(owners) != rows:
        raise ValueError(f"the calls wrote {len(owners)} rows, the proposal {rows}")
    return owners


def _over_cap(calls: Sequence[AssertCall], issues: list[CatalogIssue]) -> set[int]:
    """The calls whose rows pass :data:`MAX_ASSERTIONS`, each with one
    ``call-over-cap`` issue that names the call and counts its rows."""
    over = set()
    first = 0
    for number, call in enumerate(calls):
        if call.rows > MAX_ASSERTIONS:
            over.add(number)
            named = call.label or "the diagrams"
            issues.append(
                CatalogIssue(
                    code="call-over-cap",
                    message=f"section call {number + 1} of {len(calls)}, of"
                    f" {named!r}, proposed {call.rows} assertions; the cap of one"
                    f" call is {MAX_ASSERTIONS}, so its rows are not read",
                    row=first,
                    rows=call.rows,
                )
            )
        first += call.rows
    return over


def _without_corrected(
    built: list[tuple[int, str, Assertion]],
    calls: Sequence[AssertCall],
    call_of: Sequence[int],
    voices: Sequence[tuple[str, SectionVoice] | None],
    issues: list[CatalogIssue],
) -> list[tuple[int, str, Assertion]]:
    """``built`` without each row that one speaker corrects in a later call.

    Two resolved rows of one place (:func:`place_identity`) whose assertion IDs
    differ, where one speaker of one transcript states each in a later call
    (:func:`~katra.merge.same_voice`): the later row stands. The earlier row
    goes with a ``superseded-by-speaker`` issue, and so does each row that the
    speaker stated before it with the same assertion ID. A later ``unknown``
    never corrects a stated value, as in the merge. The speaker of a row is the
    speaker of the turn that holds its first span, where that span lies in the
    row's own section (:meth:`~katra.sections.Turns.speaker_at`).
    """
    last: dict[tuple[str, str, str], tuple[list[int], Assertion, Voice]] = {}
    dropped: set[int] = set()
    for index, _, entry in built:
        number = call_of[index]
        call = calls[number]
        voice = Voice(number, _speaker_of(entry, voices[number]), call.label or "")
        key = (place_identity(entry), voice.speaker, voice.label)
        held = last.get(key)
        indexes = [index]
        if held is not None and assertion_id(held[1]) == assertion_id(entry):
            indexes = [*held[0], index]
        elif held is not None:
            if entry.value == UNKNOWN or not same_voice(held[2], voice):
                continue
            dropped.update(held[0])
            issues.extend(
                CatalogIssue(
                    code="superseded-by-speaker",
                    message=f"{voice.speaker} restated {entry.predicate} of"
                    f" {entry.subject!r} in a later section of {voice.label!r},"
                    " and the later statement stands",
                    subject=entry.subject,
                    row=corrected,
                )
                for corrected in held[0]
            )
        last[key] = (indexes, entry, voice)
    return [row for row in built if row[0] not in dropped]


def _speaker_of(entry: Assertion, section: tuple[str, SectionVoice] | None) -> str:
    """Who spoke ``entry``: the speaker of the turn of its first span, where
    each span cites the transcript of its section call and the first lies in
    that section, else ``""``."""
    spans = entry.support
    if section is None or not spans:
        return ""
    label, voice = section
    if voice.turns is None or any(span.source_label != label for span in spans):
        return ""
    if not voice.start <= spans[0].start < voice.end:
        return ""
    return voice.turns.speaker_at(spans[0].start)


def _voices(
    calls: Sequence[AssertCall], sources: Mapping[str, str]
) -> list[tuple[str, SectionVoice] | None]:
    """The section of each call, by the label of its Source
    (:func:`~katra.sections.section_voices`); ``None`` for a call of the
    diagrams or of a Source the job does not hold."""
    voices = iter(section_voices(_sections_of(calls), sources))
    found: list[tuple[str, SectionVoice] | None] = []
    for call in calls:
        voice = None if call.label is None else next(voices)
        found.append(
            None if call.label is None or voice is None else (call.label, voice)
        )
    return found


@dataclass(frozen=True)
class _Located:
    """Where the quotes of one row sit: first in the section of its call,
    where that section holds the quote once, else in the whole Source."""

    prepared: Mapping[str, SpanSource | None]
    section: tuple[str, SectionVoice] | None

    def spans(self, quote: QuoteProposal) -> tuple[SupportSpan, ...]:
        """The spans of ``quote`` (ruling on PR #2825): its section first,
        through the locator of the merge
        (:meth:`~katra.sections.SectionVoice.locate`), then :func:`_spans`."""
        if self.section is not None and len(quote.quote) <= EXCERPT_MAX_CHARS:
            label, voice = self.section
            held = self.prepared.get(label)
            if (
                held is not None
                and canonical(quote.source_label, self.prepared) == label
                and voice.indexed is not None
                and voice.locate(quote.quote)
            ):
                return spans_for(
                    quote.quote,
                    SpanSource(label, held.digest, voice.indexed),
                    SpanSection(start=voice.start, end=voice.end),
                )
        return _spans(quote, self.prepared)


def _without_reading_zones(
    row: AssertionProposal, readings: Mapping[str, TypedDfd]
) -> AssertionProposal | None:
    """``row`` without its quotes of a confirmed reading where it states a
    zone, or ``None`` where no quote is left: code writes a reading's zones
    (:func:`_reading_rows`), and the assertion pass does not."""
    if row.predicate != "network-membership":
        return row
    quotes = [quote for quote in row.quotes if quote.source_label not in readings]
    if len(quotes) == len(row.quotes):
        return row
    return row.model_copy(update={"quotes": quotes}) if quotes else None


def _reading_rows(
    model: SystemModel,
    readings: Mapping[str, TypedDfd],
    sources: Mapping[str, str],
) -> list[tuple[Assertion, tuple[Subject, Subject]]]:
    """A ``network-membership`` row for each zone a confirmed reading places,
    with the two subjects it names (ADR 0162).

    The row quotes the element's line in the reading's Mermaid text
    (:func:`~katra.readings.reading_nodes`), cut to the longest quote a span
    takes. Its value is the model's trust boundary of the zone's name
    (:func:`~katra.validation.placed_zones`). An element or a zone whose name
    :class:`Subject` refuses gets no row.

    Raises :class:`ValueError` where the Source's text does not hold the
    line, because code wrote that text from the same reading.
    """
    rows = []
    for label, dfd in readings.items():
        lines = reading_nodes(dfd)
        for drawn, element, boundary in placed_zones(model, dfd):
            span = support_span(
                lines[drawn.name][:EXCERPT_MAX_CHARS], label, sources[label]
            )
            if span is None:
                raise ValueError(f"the reading {label!r} does not hold its own line")
            component = plain_subject(element.id, "component", element.name)
            zone = plain_subject(boundary.id, "zone", boundary.name)
            if component is None or zone is None:
                continue
            row = Assertion(
                subject=element.id,
                predicate="network-membership",
                value=boundary.id,
                basis="stated",
                origin="reading",
                support=[span],
            )
            rows.append((row, (component, zone)))
    return rows


def _within_job_cap(
    entries: list[Assertion],
    code_rows: Collection[str],
    subjects: Mapping[str, Subject],
    issues: list[CatalogIssue],
) -> list[Assertion]:
    """``entries`` within :data:`MAX_JOB_ASSERTIONS` rows and
    :data:`MAX_SUBJECTS` subjects, with one ``catalog-cut`` issue that counts
    the rows that code cuts and names the first :data:`MAX_CUT_SHOWN` (ruling
    2 of step c of #2804).

    The rows that code wrote (``code_rows``, by identity) come first, then the
    rows of the calls in the order of the units of the merge. A row that does
    not fit is cut, and the next row is still read, so no cut empties the
    catalog.
    """
    order = sorted(
        range(len(entries)),
        key=lambda n: assertion_id(entries[n]) not in code_rows,
    )
    held: set[str] = set()
    chosen: set[int] = set()
    cut: list[str] = []
    for number in order:
        entry = entries[number]
        named = {entry.subject} | ({entry.value} & subjects.keys())
        new = named - held
        if len(chosen) >= MAX_JOB_ASSERTIONS or len(held) + len(new) > MAX_SUBJECTS:
            cut.append(assertion_id(entry))
            continue
        chosen.add(number)
        held |= new
    if cut:
        issues.append(
            CatalogIssue(
                code="catalog-cut",
                message=f"the catalog keeps at most {MAX_JOB_ASSERTIONS} rows and"
                f" {MAX_SUBJECTS} subjects, so {len(cut)} rows are cut",
                rows=len(cut),
                cut=cut[:MAX_CUT_SHOWN],
            )
        )
    return [entry for number, entry in enumerate(entries) if number in chosen]


def _one_row(
    rows: Sequence[Assertion],
    code_rows: Sequence[Assertion],
    issues: list[CatalogIssue],
) -> Assertion:
    """The rows of one identity as one row, in one pass, by a rule that
    ignores their order (#961).

    Identity settles the subject, the predicate, the scope and the value. The
    fields come from **one** row: the last row that code wrote (``code_rows``),
    else the row that ranks first by :data:`BASIS_RANK` and, on a tie, by its
    own serialized form. Its spans come first, then each span of the other
    rows that it lacks, in that order, and ``exclusive`` holds where any row
    states it.

    Rows of one identity each passed :data:`MAX_SPANS` alone and may
    cross it together. The row keeps the first spans, and a
    ``support-truncated`` issue records the cut, rather than refusing a fact
    for being stated too often. The proposal the emission archive keeps still
    carries every quote.

    The joined row is validated once, so an answer row and a row of another
    origin raise rather than join: the joined spans would quote the answers
    Source and another source on one row.
    """
    # The last row that code wrote first, as a later reading joins in front.
    ordered = [*reversed(code_rows), *sorted(rows, key=_merge_rank)]
    first = ordered[0]
    seen: set[tuple[str, str, int, int, str]] = set()
    spans: list[SupportSpan] = []
    for row in ordered:
        for span in row.support:
            key = (span.source_label, span.digest, span.start, span.end, span.quote)
            if key in seen:
                continue
            seen.add(key)
            if len(spans) < MAX_SPANS:
                spans.append(span)
    if len(seen) > MAX_SPANS:
        issues.append(
            CatalogIssue(
                code="support-truncated",
                message=f"rows stating this fact cited {len(seen)} passages"
                f" between them; the row keeps the first {MAX_SPANS} and drops"
                f" {len(seen) - MAX_SPANS}",
                subject=first.subject,
                assertion=assertion_id(first),
            )
        )
    if len(ordered) == 1 and len(seen) == len(spans):
        return first
    return Assertion.model_validate(
        {
            **dict(first),
            "support": spans,
            "exclusive": any(row.exclusive for row in ordered),
        }
    )


def _prepare(sources: Mapping[str, str]) -> Mapping[str, SpanSource | None]:
    """Every source folded once, keyed by label, for every quote taken from it.

    A source whose two folds disagree is ``None`` here rather than wrong: see
    :func:`~katra.grounding.index_source`. Its quotes then find no
    span, which is the same outcome as a quote that is not in it. Its label
    stays a key, so a quote label resolves against every label the job holds.
    """
    return {label: span_source(label, text) for label, text in sources.items()}


def _resolve_row(
    index: int,
    row: AssertionProposal,
    element_ids: Collection[str],
    labels: Mapping[str, str],
    subjects: dict[str, Subject],
    located: _Located,
    checked: Mapping[str, _Checked],
    issues: list[CatalogIssue],
    predicates: Collection[str],
) -> tuple[str, Assertion] | None:
    """One proposed row as an assertion, or ``None`` with the reasons recorded.

    Two things are decided here. The first is the active vocabulary of the job:
    ``predicates`` has to hold the predicate (ADR 0182, rule 4). The second is
    what construction needs: the predicate has to be registered for an identity
    to exist, and the subject and a referent value have to resolve for the row
    to name them. Everything else is the gate's call, made on the built row, so
    no rule is written twice.

    One value is rewritten: an ``absent`` is written as the predicate's
    :func:`missing_value`.

    A subject is declared only for a row that is kept, so a dropped row leaves
    no subject behind that no row names.
    """

    def drop(code: CatalogIssueCode, message: str) -> None:
        issues.append(
            CatalogIssue(
                code=code, message=message, subject=row.subject or None, row=index
            )
        )

    name = parse_predicate(row.predicate)
    if name is None:
        drop("unknown-predicate", f"{row.predicate!r} is not a registered predicate")
        return None
    if name not in EXTRACTED:
        drop("unknown-predicate", f"{row.predicate!r} is not extracted")
        return None
    if name not in predicates:
        drop("unknown-predicate", f"no selected package reads {row.predicate!r}")
        return None
    predicate = REGISTRY[name]

    subject_type = subject_type_of(row, element_ids, labels)
    subject = _subject(subject_type, row.subject, element_ids, labels)
    if subject is None:
        drop("dangling-subject", f"{row.subject!r} names no {subject_type}")
        return None

    value = row.value
    if value == ABSENT:
        # One shape for "not there", so the row matches an owner's answer.
        value = missing_value(predicate)
    referent = None
    if predicate.value == "reference" and value not in UNIVERSAL_TERMS:
        wanted = referent_type(predicate)
        referent = (
            None if wanted is None else _subject(wanted, value, element_ids, labels)
        )
        if referent is None:
            drop(
                "illegal-value",
                f"{value!r} names no {wanted} this predicate takes",
            )
            return None
        value = referent.id

    spans = [span for quote in row.quotes for span in located.spans(quote)]
    entry = Assertion(
        subject=subject.id,
        predicate=row.predicate,
        value=value,
        reason=row.reason if value == UNKNOWN else None,
        scope=list(row.scope),
        basis=row.basis,
        origin="assertion-pass",
        support=spans,
        explanation=row.explanation,
        exclusive=row.exclusive,
    )
    declared = {**subjects, subject.id: subject}
    if referent is not None:
        declared[referent.id] = referent
    identity = assertion_id(entry)
    refused = _entry_issues(entry, identity, declared, checked)
    if refused:
        for issue in refused:
            drop(issue.code, issue.message)
        return None
    subjects.setdefault(subject.id, subject)
    if referent is not None:
        subjects.setdefault(referent.id, referent)
    return identity, entry


def referent_type(predicate: Predicate) -> SubjectType | None:
    """The one subject type a reference predicate points at, or ``None``.

    One, never two: ``tests/test_assertions.py`` holds the registry to it, so
    this reads the single member rather than choosing between members.

    ``None`` for a predicate that takes no reference, which is 12 of the 16. A
    term predicate carrying a term outside its vocabulary draws
    ``illegal-value``, so a caller that reads ``next(iter(refers_to))`` of such
    a row would raise a bare ``StopIteration``. Public, so every caller reads
    this one.
    """
    return next(iter(predicate.refers_to), None)


def _subject(
    subject_type: SubjectType,
    written: str,
    element_ids: Collection[str],
    labels: Mapping[str, str],
) -> Subject | None:
    """The subject a model's word names, or ``None`` where it names none.

    Two resolutions, because a subject type says which. A graph-bound name is
    an **Element ID** the model was shown, snapped through
    :func:`~katra.references.canonical` so a near spelling resolves
    and an ambiguous one does not. One of this layer's own is a name, and its
    ID is the name's slug — the same derivation an element ID has, so two
    spellings of one principal are one subject.

    A label that :func:`plain_subject` refuses names no subject either.
    """
    identity = _subject_identity(subject_type, written, element_ids, labels)
    if identity is None:
        return None
    label = labels[identity] if subject_type in GRAPH_BOUND else written.strip()
    return plain_subject(identity, subject_type, label)


def _subject_identity(
    subject_type: SubjectType,
    written: str,
    element_ids: Collection[str],
    labels: Mapping[str, str],
) -> str | None:
    """The ID of the subject a model's word names, or ``None`` where it names
    none, by the two resolutions of :func:`_subject`.

    It reads no label, so the type that :func:`subject_type_of` gives a row
    does not turn on whether a label is a plain name.
    """
    prefixes = SUBJECT_PREFIXES[subject_type]
    if subject_type in GRAPH_BOUND:
        found = canonical(written, element_ids) or _element_id_by_name(
            written, labels, prefixes
        )
        if not found or id_prefix(found) not in prefixes:
            return None
        return found
    try:
        return subject_id(subject_type, written)
    except ValueError:
        return None


def subject_type_of(
    row: AssertionProposal, element_ids: Collection[str], labels: Mapping[str, str]
) -> SubjectType:
    """The subject type of ``row``, as code reads it (#2357).

    A model writes ``subject_type`` beside the subject, and a type that
    disagrees with the subject drops the row. Code holds what it needs to
    decide most rows, so the model's type decides only the rest:

    1. The subject resolves to an element of exactly one graph-bound type the
       predicate accepts: that type, because the element says what it is.
    2. Otherwise the model's type, where the predicate accepts it.
    3. Otherwise the one type off the graph the predicate accepts, where there
       is exactly one.
    4. Otherwise the model's type, and the row is refused on it.
    """
    name = parse_predicate(row.predicate)
    if name is None or name not in REGISTRY:
        return row.subject_type
    accepted = REGISTRY[name].subjects
    on_graph = [
        subject_type
        for subject_type in sorted(accepted & GRAPH_BOUND)
        if _subject_identity(subject_type, row.subject, element_ids, labels)
    ]
    off_graph = sorted(accepted - GRAPH_BOUND)
    if len(on_graph) == 1:
        typed = on_graph[0]
    elif row.subject_type in accepted or len(off_graph) != 1:
        typed = row.subject_type
    else:
        typed = off_graph[0]
    return typed


def snap_subject(
    subject_type: SubjectType, written: str, model: SystemModel
) -> str | None:
    """The subject ID a proposal's word resolves to against ``model``, or ``None``.

    The resolver's own subject rule, exposed for a reader that asks which
    element a proposed row *would* bind to without resolving the whole
    proposal — the binding replay asks it of the blessed model to name the
    element an extracted graph refused. One reader: it calls what
    :func:`_resolve` calls, and a caller passes the type the resolver uses:
    :func:`subject_type_of`'s for a subject, :func:`referent_type`'s for a
    reference value.
    """
    element_ids = [element.id for element in model.elements()]
    labels = {element.id: element.name for element in model.elements()}
    subject = _subject(subject_type, written, element_ids, labels)
    return None if subject is None else subject.id


def _element_id_by_name(
    written: str, labels: Mapping[str, str], prefixes: Collection[str]
) -> str:
    """The element of an accepted type whose *name* ``written`` is, or ``""``.

    The second way a model names an element, and a real one: asked for the zone
    a component sits in, a live run wrote ``core services`` where the model's
    own boundary is ``boundary:core-services``. Both spellings name one thing,
    because an **Element ID** is the slug of the element's name — so comparing
    the slugs asks the same question the ID derivation already answers.

    Only elements whose ID prefix is in ``prefixes`` are candidates, because
    the subject type asked for is part of the question: a zone named after
    the entity inside it is ordinary, and asked for the *zone* ``card
    processor``, the one boundary of that name is not made ambiguous by the
    entity of that name (#961). Empty where two elements of an accepted type
    share a name slug, for the reason
    :func:`~katra.references.canonical` refuses an ambiguous fold:
    guessing which one a word meant is the thing this must not do.
    """
    wanted = slug_or_none(written)
    if wanted is None:
        return ""
    matches = [
        element_id
        for element_id, name in labels.items()
        if id_prefix(element_id) in prefixes and slug_or_none(name) == wanted
    ]
    return matches[0] if len(matches) == 1 else ""


def _spans(
    quote: QuoteProposal, prepared: Mapping[str, SpanSource | None]
) -> tuple[SupportSpan, ...]:
    """Where one proposed quote sits, or nothing where it is not there.

    The label resolves by :func:`~katra.references.canonical`, the
    rule every other citation of a source follows. Where the source it names
    does not hold the quote, the one source that does is the one quoted
    (#2367), as :func:`~katra.grounding.holding_label` reads an element's
    label; where several or none do, the quote finds no span.
    """
    source = prepared.get(canonical(quote.source_label, prepared))
    found = spans_for(quote.quote, source) if source is not None else ()
    if found:
        return found
    holder = holding_label(
        quote.quote,
        {label: held.indexed.haystack for label, held in prepared.items() if held},
    )
    held = prepared.get(holder) if holder else None
    return spans_for(quote.quote, held) if held is not None else ()


#: Which of two rows of one identity stands when their bases differ, lowest
#: first: a source that states the value outranks a rule that derived it,
#: which outranks a reader that inferred it. A table over :data:`Basis`, held
#: to it by ``tests/test_assertions.py``, so a fourth basis fails there rather
#: than raising in a merge.
BASIS_RANK: Mapping[Basis, int] = MappingProxyType(
    {basis: rank for rank, basis in enumerate[Basis](("stated", "derived", "inferred"))}
)


def _merge_rank(entry: Assertion) -> tuple[int, str]:
    return BASIS_RANK[entry.basis], entry.model_dump_json()


# --- What the graph's own fields would say ----------------------------------


#: Why a projected value reads the way it does. Closed, because the whole point
#: of projecting is to say what the one string lost: a reader comparing a
#: projection to the attribute beside it needs to know whether the value is the
#: catalog's answer or the catalog refusing to answer in one word.
ProjectionReason = Literal[
    "stated",
    "absent",
    "unknown",
    "hedged",
    "scoped",
    "several-values",
    "several-predicates",
    "cross-conflict",
    "compatible",
    "unsupported",
]

#: Whether a row under each :data:`Assessment` states its value for the graph.
#: Nobody having checked is the default, and the only state an extractor
#: leaves, so it stands; a row somebody found supported stands. A row found
#: unsupported, or left unresolved by whoever looked, states nothing: before
#: this table a row assessed ``unsupported`` projected as a definite stated
#: value (#961). Keyed by every assessment and held to the literal by
#: ``tests/test_assertions.py``, so a fifth assessment fails there rather than
#: projecting by default.
PROJECTS_UNDER: Mapping[Assessment, bool] = MappingProxyType(
    {"unchecked": True, "supported": True, "unsupported": False, "unresolved": False}
)

#: The assessments that set a row aside: every one :data:`PROJECTS_UNDER` refuses.
# partial: a row stands under each other assessment
REJECTING: frozenset[Assessment] = frozenset(
    assessment for assessment, projects in PROJECTS_UNDER.items() if not projects
)


@dataclass(frozen=True)
class Projection:
    """What one element attribute would hold, built from the catalog's rows.

    ``value`` is spelled the way the **System Model** spells it: a mechanism as
    written, :data:`~katra.system_model.UNKNOWN` where the catalog
    does not settle the attribute, and ``"none"`` for a stated absence, which is
    the word :func:`graph_value` writes as an absent control.

    ``rows`` names the assertions behind it, so a reader of a degraded value can
    see what would not fit.
    """

    element_id: str
    attribute: ProjectedField
    value: str
    reason: ProjectionReason
    rows: tuple[str, ...]


#: The issues of the validity gate for each projection that the gate refuses,
#: by the element and the attribute (:func:`projection_rejections`).
ProjectionRejections = Mapping[tuple[str, ProjectedField], tuple[ValidationIssue, ...]]


def project(catalog: AssertionCatalog) -> tuple[Projection, ...]:
    """What each graph attribute the catalog reaches would hold.

    **Loss-aware, and it never picks.** One string holds one unscoped value, so
    the catalog's rows fit it or they do not. Where two predicates feed one
    attribute, where two values sit under one attribute, or where the source
    scoped the only value it stated, the projection writes ``unknown`` and
    ``reason`` says which of those happened. Choosing between them would drop a
    fact the catalog holds, and writing a summary of both would write a value
    the catalog does not hold.

    An attribute no row reaches is **absent from the result**, not ``unknown``:
    the catalog says nothing about it, and a projection that filled it would be
    asserting silence rather than reporting it.

    A row :func:`admissible` refuses is set aside: it neither supplies the
    value nor counts as a second one. An attribute only such rows reach writes
    ``unknown`` with the reason ``unsupported``, and the rows are still named,
    so a reader sees what was set aside. Two values that can both hold — see
    :func:`_compatible` — read ``compatible`` rather than as a disagreement.

    What each reason then does to the graph is :data:`PROJECTION_EFFECT`'s.

    Sorted by element then attribute, so two readings of one catalog agree on
    order.
    """
    subjects = {subject.id: subject for subject in catalog.subjects}
    crossed = _conflict_keys(_cross_conflicts(_value_groups(catalog)))
    open_rows = frozenset(assertion_id(entry) for entry in _rows_in(catalog, crossed))
    grouped: dict[tuple[str, ProjectedField], list[tuple[str, Assertion]]] = {}
    for entry in catalog.entries:
        attribute = projected_attribute(entry.predicate, entry.subject)
        held = subjects.get(entry.subject)
        if held is None or held.type not in GRAPH_BOUND:
            continue
        if attribute:
            grouped.setdefault((entry.subject, attribute), []).append(
                (assertion_id(entry), entry)
            )
    return tuple(
        _projected(element_id, attribute, rows, subjects, open_rows)
        for (element_id, attribute), rows in sorted(grouped.items())
    )


@dataclass(frozen=True)
class Contradiction:
    """A graph attribute and the rows authoritative for it that state opposites.

    ``values`` is what the unscoped rows that state the attribute's value
    say, each distinct value once; ``carried`` is what
    the **System Model** beside them actually holds. Both are quoted as
    written, because which of the two is wrong is not decidable here and a
    reader has to see the pair. ``rows`` names the unscoped rows that state the
    value (:func:`_value_rows`), not every row the projection grouped under the
    attribute.
    """

    element_id: str
    attribute: str
    values: tuple[str, ...]
    carried: str
    rows: tuple[str, ...]


def contradictions(
    catalog: AssertionCatalog, model: SystemModel
) -> tuple[Contradiction, ...]:
    """Attributes whose graph value and whose catalog rows state opposites.

    **Opposed states only, and that is the whole rule.** A projection and an
    attribute are compared through
    :func:`~katra.analysis.held_state`, and a pair is reported
    only when one reads ``stated`` and the other ``absent``. That is the defect
    this layer exists for: an explicit lack of MFA must not stand in the graph
    as a control with nothing in the report to say the two disagree.

    **Not an agreement check, and it must not become one.** Two mechanisms
    worded differently are one answer spelled twice, and the catalog is
    authoritative for the wording anyway, so flagging that would report a
    disagreement on every run. ``unverified`` on either side is silence rather
    than an opposite: a graph attribute nobody stated and a row that states one
    is the projection doing its job.

    **Each row's own state, not the projected value.** The rows compared are
    the unscoped rows that state the attribute's value (:func:`_value_rows`), and a
    pair is reported where they all read one state and the attribute reads the
    opposite. Under a projection that writes, that state is the projected
    value's. Two ``compatible`` rows project ``unknown`` and leave the
    attribute as extraction wrote it, yet each states a control, so an
    extracted ``none`` beside them is a contradiction (the maintainer's ruling
    of 2026-11-18). Rows that read two states disagree with each other, so
    the attribute states neither side against them. :func:`conflicts` reports
    two such rows of one predicate, and two of a :data:`CROSS_CONFLICTS` pair;
    two such rows of any other two predicates (``several-predicates``) are
    neither contradicted nor disputed. A scoped
    row states a narrower fact than the attribute and is not compared. A row
    that holds :data:`UNKNOWN` states nothing to contradict. Each row of each
    assertion ID behind the projection is compared, so an answer drives the
    value where a row of a Source shares its ID.
    """
    carried = {element.id: element for element in model.elements()}
    grouped = rows_by_assertion(catalog)
    subjects = {subject.id: subject for subject in catalog.subjects}
    found = []
    for projection in project(catalog):
        element = carried.get(projection.element_id)
        if element is None:
            continue
        held = getattr(element, projection.attribute, "")
        stating = [
            entry
            for entry in _value_rows(_rows_behind(projection, grouped))
            if not entry.scope
        ]
        values = tuple(
            dict.fromkeys(_graph_spelling(entry, subjects) for entry in stating)
        )
        states = {_value_state(projection.attribute, value) for value in values}
        if len(states) == 1 and _opposed(states | {held_state(held)}):
            found.append(
                Contradiction(
                    element_id=projection.element_id,
                    attribute=projection.attribute,
                    values=values,
                    carried=held_text(held),
                    rows=tuple(sorted(assertion_id(entry) for entry in stating)),
                )
            )
    return tuple(found)


def contradicted_attributes(
    catalog: AssertionCatalog, model: SystemModel
) -> frozenset[tuple[str, str]]:
    """Each ``(element_id, attribute)`` a :func:`contradictions` entry names.

    The graph side of a contradiction is no fact against these rows, so
    :func:`held_open_attributes` names the attribute and the evidence catalog
    does not offer it as stated absent; the rows carry the question (the
    maintainer's ruling of 2026-11-18). Every entry
    counts, one a submitter's answer drives too, because an answer settles the
    fact even against the sources (:func:`writes_an_answer`).
    """
    return frozenset(
        (found.element_id, found.attribute) for found in contradictions(catalog, model)
    )


def held_open_attributes(
    catalog: AssertionCatalog, model: SystemModel
) -> frozenset[tuple[str, str]]:
    """Each ``(element_id, attribute)`` the rows hold open against ``model``.

    The rows contradict the attribute (:func:`contradicted_attributes`), or
    the attribute's projection qualifies it and the model does not show that
    (:func:`hidden_qualifications`). The field's value is then no fact, and
    the evidence catalog offers no ``absent-attribute`` entry for it (the
    maintainer's ruling of 2026-11-18 on #2270). A field that hides its
    qualification is offered as an ``unknown-attribute``, as the applied
    projection would show it, and a settled row under it, such as a scoped
    row, stays a fact. A loaded report's ground
    check reads today's catalog, so a stored claim on such an absence fails
    the load.
    """
    hidden = {
        (projection.element_id, projection.attribute)
        for projection in hidden_qualifications(catalog, model)
    }
    return contradicted_attributes(catalog, model) | hidden


def contradicted(
    catalog: AssertionCatalog, model: SystemModel
) -> tuple[Assertion, ...]:
    """Every settled row behind a :func:`contradictions` entry, in catalog order.

    The graph attribute states the opposite of what these rows state, so
    none of them is a fact against this model, though each stays in
    :func:`settled`, which reads the catalog alone. The evidence catalog offers
    each such row as an open question, as it offers a row another row
    disputes. Where a submitter's answer makes the value, no row behind it is
    here (:func:`_contradicted_ids`). Each row is compared by its own state
    (:func:`contradictions`), so two ``compatible`` rows beside an opposite
    attribute are here too.
    """
    rows = _contradicted_ids(catalog, model)
    return tuple(entry for entry in settled(catalog) if assertion_id(entry) in rows)


def uncontradicted(
    catalog: AssertionCatalog, model: SystemModel
) -> tuple[Assertion, ...]:
    """Every settled row that is not :func:`contradicted`, in catalog order.

    These are the settled rows a lane may rest a definite conclusion on against
    ``model``.
    """
    rows = _contradicted_ids(catalog, model)
    return tuple(entry for entry in settled(catalog) if assertion_id(entry) not in rows)


def _contradicted_ids(catalog: AssertionCatalog, model: SystemModel) -> set[str]:
    """The rows behind each contradiction no submitter's answer drives.

    An answer settles the fact even against the sources (:func:`writes_an_answer`), and
    one that may state its value alone makes the projected value
    (:func:`_drives_value`). So a contradiction whose rows hold an answer that
    makes the value holds none of its rows open. The rows of a contradiction
    are the rows that make the value (:func:`_value_rows`), so the source rows
    beside such an answer are never among them.
    """
    answers = {assertion_id(entry) for entry in catalog.entries if _drives_value(entry)}
    return {
        row
        for found in contradictions(catalog, model)
        if answers.isdisjoint(found.rows)
        for row in found.rows
    }


def contradiction_issues(
    catalog: AssertionCatalog, model: SystemModel
) -> list[CatalogIssue]:
    """:func:`contradictions` as the issues a report carries.

    One spelling of the message, so the record written by a job and the record
    a loaded report is re-checked against cannot word the same finding two
    ways and read as a disagreement.
    """
    return [
        CatalogIssue(
            code="graph-contradiction",
            message=f"{found.element_id}.{found.attribute} holds"
            f" {found.carried!r} and the rows behind it state"
            f" {'; '.join(found.values)!r}, which is the opposite state",
            assertion=found.rows[0],
        )
        for found in contradictions(catalog, model)
    ]


#: What each :data:`ProjectionReason` does to the graph attribute it names.
#:
#: ``write`` replaces the attribute with the projected value: the sources
#: stated the value, or stated that the control is not there.
#:
#: ``qualify`` replaces it with a qualified ``unknown`` that names what the
#: rows state (:func:`qualified`). The catalog holds rows about this attribute
#: and they do not settle it in one unscoped value — a conflict, a value stated
#: only for some scope, a row a reviewer set aside. **Leaving the attribute
#: alone there made the extraction's independent value authoritative over rows
#: that say it is not settled**, and the uncertainty evidence a lane would have
#: cited never appeared (#926). The rows themselves stay cited where
#: :func:`offered` finds them settled.
#:
#: ``hedged`` qualifies too: every row reads :data:`UNKNOWN` and at least one
#: says a speaker voiced the doubt, so the sources stated that the control is
#: uncertain, and a definite value extraction wrote beside that is the
#: substitution this layer exists to stop.
#:
#: ``leave`` keeps what extraction wrote. ``unknown`` is rows that all read
#: :data:`UNKNOWN` for a reason that is not a hedge — silence, a predicate
#: nobody asked about, a bound that stopped the work — which says the pass did
#: not find an answer, not that the sources gave none; ``compatible`` is
#: several values that all hold, which one string cannot carry and which
#: :func:`offered` cites as rows.
#: Measured over the 103 archived assertion records against their blessed
#: models, the two ``several-predicates`` projections were both a mechanism and
#: the credential it presents, and are ``compatible`` here: qualifying them
#: would have turned two stated controls into questions. Of the 89
#: projections whose rows all read ``unknown``, 61 carried a hedge and 28 were
#: silent, and every one of the 89 fields already read ``unknown`` on the
#: blessed model, so ``hedged`` changes nothing there. On models extraction
#: built for itself — every archived proposal resolved against every archived
#: extracted graph of its case, 1,500 pairs, the pairing ``run.py bind`` makes
#: — 3 of 1,360 hedged projections sat over a definite value, all case 04's
#: model server read ``internal`` where the source says its network is "meant
#: to be" reachable only from inside and the blessed model reads ``unknown``.
#: Each of the 3 moves the graph to the reviewed answer.
#:
#: Keyed by every reason and held to the literal by ``tests/test_assertions.py``,
#: so a reason added tomorrow fails there rather than defaulting to either.
PROJECTION_EFFECT: Mapping[ProjectionReason, Literal["write", "qualify", "leave"]] = (
    MappingProxyType(
        {
            "stated": "write",
            "absent": "write",
            "unknown": "leave",
            "hedged": "qualify",
            "scoped": "qualify",
            "several-values": "qualify",
            "several-predicates": "qualify",
            "cross-conflict": "qualify",
            "compatible": "leave",
            "unsupported": "qualify",
        }
    )
)

#: The projection reasons under which the catalog answers an attribute: its
#: projected value is the attribute's value. Read off :data:`PROJECTION_EFFECT`.
# partial: another reason qualifies the value or leaves it
SETTLING_REASONS: frozenset[ProjectionReason] = frozenset(
    reason for reason, effect in PROJECTION_EFFECT.items() if effect == "write"
)

#: How a qualified ``unknown`` is spelled in each attribute a predicate
#: projects into. ``prose`` fields hold a sentence, so the qualification names
#: what the rows state after the sentinel; ``bare`` fields hold a closed term or
#: an **Element ID**, and anything after the sentinel there is a value the
#: schema or the validity gate refuses. Keyed by the graph field and held to
#: :func:`projection_fields` by ``tests/test_assertions.py``.
QUALIFIED_SPELLING: Mapping[ProjectedField, Literal["prose", "bare"]] = (
    MappingProxyType(
        {
            "authentication": "prose",
            "encryption_in_transit": "prose",
            "encryption_at_rest": "prose",
            "data_classification": "prose",
            "exposure": "bare",
            "trust_zone": "bare",
        }
    )
)

#: What a qualified ``unknown`` says happened, keyed by every reason that
#: qualifies.
# partial: another reason writes the value or leaves it
_QUALIFIED_BECAUSE: Mapping[ProjectionReason, str] = MappingProxyType(
    {
        "hedged": "the sources voice uncertainty about this",
        "scoped": "stated only for part of what this carries",
        "several-values": "the sources state values that cannot all hold",
        "several-predicates": "the sources state facts that cannot all hold",
        "cross-conflict": "the sources state facts that cannot all hold",
        "unsupported": "a reviewer set the stated value aside",
    }
)


def apply_projection(
    model: SystemModel,
    catalog: AssertionCatalog,
    rejected: ProjectionRejections,
) -> tuple[SystemModel, tuple[Projection, ...]]:
    """The model with each projection :data:`PROJECTION_EFFECT` applies written in.

    **The migration ADR 0034 defers to Phase 4, taken one reader at a time.**
    The catalog becomes authoritative for a migrated fact and the element
    attribute becomes a value code computes. Where the catalog answers, its
    value is written; where its rows say the attribute is not settled in one
    value, a qualified ``unknown`` is written; and where it has nothing to say
    beyond what extraction wrote, the attribute stands.

    Returns the model and the projections that were applied, so a caller can
    record what moved rather than diff two models to find out.

    **An applied projection whose rows are inferred writes an Assumption.** An
    :class:`~katra.system_model.Assumption` is the record of a value
    this service inferred into a graph attribute, and a projection resting on
    an ``inferred`` row is exactly that. Without the entry the model would
    carry an inference with nothing naming it, which is the state the gate
    refuses for every other inferred attribute.

    Measured, over every archived assertion sweep: 210 settled projections
    already agreed with the blessed model, 7 disagreed, and every one of the 7
    was the catalog reading a stated absence where the graph read ``unknown``.
    That is the substitution this layer exists to remove, and it is the whole
    of what this function changes.

    ADR 0041's guard (:func:`_unchecked_over_lead`) holds back an unchecked row
    that would close a lead.

    **A projection that the validity gate refuses is not written**
    (:func:`projection_rejections`), and its attribute keeps what extraction
    wrote. Each other projection applies, and an accepted answer applies too.

    **An attribute that a submitter's answer settled keeps the answer**
    (:func:`~katra.system_model.answered_places`): no projection writes it,
    also where a row of a Source stays live beside the answer (ADR 0180,
    section 5).

    **The model keeps the extracted value of each attribute that a projection
    writes** (:func:`with_extracted_values`).

    ``rejected`` is what :func:`projection_rejections` gives for the two.
    """
    applied = tuple(
        projection
        for projection in _active(catalog, model)
        if (projection.element_id, projection.attribute) not in rejected
    )
    if not applied:
        return model, ()
    projected = _projected_model(model, catalog, applied)
    written = {(projection.element_id, projection.attribute) for projection in applied}
    return with_extracted_values(model, projected, written), applied


def with_extracted_values(
    before: SystemModel,
    after: SystemModel,
    written: Collection[tuple[str, str]] = (),
) -> SystemModel:
    """``after`` with the extracted value of each attribute that code wrote.

    **The one writer of** :attr:`~katra.system_model.SystemModel.extracted_values`.
    ``before`` is the model that code changed into ``after``. The list names
    each attribute of ``written``, each attribute that an answer settled, and
    each other attribute of text or of a control whose value changed, such as
    the notes of an element that an answer writes a note on.

    A value that ``before`` keeps already stays, because ``before`` can hold
    the value of an earlier projection or answer. An attribute that an answer
    settled in ``before``, and whose extracted value ``before`` does not keep,
    gets no entry: its extracted value is not known.
    """
    held = {
        (entry.element_id, entry.attribute): entry for entry in before.extracted_values
    }
    lost = answered_places(before) - held.keys()
    settled_places = {*written, *answered_places(after)}
    changed = {element.id: element for element in after.elements()}
    for element in before.elements():
        for attribute in type(element).model_fields:
            place = (element.id, attribute)
            value = getattr(element, attribute)
            if place in held or place in lost or element.id not in changed:
                continue
            if not isinstance(value, str | ElementControl):
                continue
            if place in settled_places or value != getattr(
                changed[element.id], attribute
            ):
                held[place] = ExtractedValue(
                    element_id=element.id, attribute=attribute, value=held_text(value)
                )
    return after.model_copy(update={"extracted_values": list(held.values())})


def with_values_of_extraction(model: SystemModel) -> SystemModel:
    """``model`` with the value that extraction wrote on each attribute.

    It reads :attr:`~katra.system_model.SystemModel.extracted_values`. The model
    of a follow-up holds the projections and the answers of the run that wrote
    its Report, and this gives the model without their values. An Assumption
    on an attribute that extraction left ``unknown`` goes too: a projection
    added it, because the validity gate refuses one that extraction writes.
    The capabilities and the record of the writes stay.
    """
    restored = model.model_copy(deep=True)
    elements = {element.id: element for element in restored.elements()}
    for entry in model.extracted_values:
        element = elements.get(entry.element_id)
        if element is not None:
            setattr(element, entry.attribute, graph_value(entry.attribute, entry.value))
    unknown = {
        (entry.element_id, entry.attribute)
        for entry in model.extracted_values
        if _value_state(entry.attribute, entry.value) == "unverified"
    }
    restored.assumptions = [
        found
        for found in restored.assumptions
        if (found.element_id, found.attribute) not in unknown
    ]
    return restored


def projection_rejections(
    model: SystemModel, catalog: AssertionCatalog
) -> ProjectionRejections:
    """The issues of the validity gate for each projection that the gate
    refuses, keyed by the element and the attribute of the projection.

    **The one reader of "which projections fail".** :func:`apply_projection`
    writes each other projection, and the typed graph API reports these as
    ``rejected``. Only a projection whose effect writes the attribute
    (:data:`PROJECTION_EFFECT`) can fail.

    - **Fail closed on each projection.** The gate reads ``model`` with the
      projection alone written in. A projected ``trust_zone`` is a reference,
      and a row that names a zone this model does not hold would leave an
      endpoint that ``boundary_crossings`` refuses. A projection writes one
      attribute and its Assumption, so the gate refuses the projection that
      adds the issue. The last step holds a rule that reads two attributes.
    - **Where ``model`` holds a gate issue before any projection, the gate
      refuses each projection** (ADR 0180, section 8, rule 6). Production
      gives ``prepare`` only a model that passed the gate, so production
      cannot reach this case.
    - **The gate reads the projections that pass, together.** Where it finds
      an issue there, it refuses each of them too, with those issues.
    """
    active = {
        (found.element_id, found.attribute): found for found in _active(catalog, model)
    }
    if not active:
        return {}
    held = tuple(validate(model))
    if held:
        return dict.fromkeys(active, held)
    rejected = {
        key: issues
        for key, found in active.items()
        if (issues := tuple(validate(_projected_model(model, catalog, (found,)))))
    }
    kept = tuple(found for key, found in active.items() if key not in rejected)
    together = tuple(validate(_projected_model(model, catalog, kept))) if kept else ()
    if together:
        return {key: rejected.get(key, together) for key in active}
    return rejected


def guarded_projections(
    model: SystemModel, catalog: AssertionCatalog
) -> frozenset[tuple[str, ProjectedField]]:
    """The element and the attribute of each projection that ADR 0041's guard
    (:func:`_unchecked_over_lead`) stops over ``model``.

    The typed graph API reports these as ``guarded``, where the validity gate
    does not refuse them (:func:`projection_rejections`).
    """
    elements = {element.id: element for element in model.elements()}
    grouped = rows_by_assertion(catalog)
    return frozenset(
        (projection.element_id, projection.attribute)
        for projection in _active(catalog, model)
        if (element := elements.get(projection.element_id)) is not None
        and _unchecked_over_lead(
            projection,
            getattr(element, projection.attribute, ""),
            _rows_behind(projection, grouped),
        )
    )


def _rows_behind(
    projection: Projection, grouped: Mapping[str, tuple[Assertion, ...]]
) -> list[Assertion]:
    """Each row behind ``projection``: each row of each of its assertion IDs.

    ``projection.rows`` names an ID once for each row, so each ID counts once
    here.
    """
    return [entry for ref in dict.fromkeys(projection.rows) for entry in grouped[ref]]


def _active(catalog: AssertionCatalog, model: SystemModel) -> tuple[Projection, ...]:
    """Each projection whose effect (:data:`PROJECTION_EFFECT`) writes the
    attribute, at an attribute that no answer of ``model`` settled
    (:func:`~katra.system_model.answered_places`)."""
    answered = answered_places(model)
    return tuple(
        projection
        for projection in project(catalog)
        if PROJECTION_EFFECT[projection.reason] != "leave"
        and (projection.element_id, projection.attribute) not in answered
    )


def _projected_model(
    model: SystemModel,
    catalog: AssertionCatalog,
    applied: tuple[Projection, ...],
) -> SystemModel:
    """``model`` with each applied projection written in, before the gate sees it.

    The guard, the qualified ``unknown`` and the Assumption read each row of
    each assertion ID behind the projection.
    """
    updated = model.model_copy(deep=True)
    elements = {element.id: element for element in updated.elements()}
    grouped = rows_by_assertion(catalog)
    subjects = {subject.id: subject for subject in catalog.subjects}
    for projection in applied:
        element = elements.get(projection.element_id)
        if element is None or not hasattr(element, projection.attribute):
            continue
        behind = _rows_behind(projection, grouped)
        if PROJECTION_EFFECT[projection.reason] == "qualify":
            setattr(
                element,
                projection.attribute,
                qualified(projection, behind, subjects),
            )
            continue
        held = getattr(element, projection.attribute)
        if _unchecked_over_lead(projection, held, behind):
            # A stated absence stays: the row states the opposite, so it is an
            # open question beside the absence (contradicted), as two rows are.
            if held_state(held) != "absent":
                setattr(
                    element,
                    projection.attribute,
                    qualified(projection, behind, subjects, because=UNCHECKED_BECAUSE),
                )
            continue
        setattr(
            element,
            projection.attribute,
            graph_value(projection.attribute, projection.value),
        )
        bases = {entry.basis for entry in behind}
        if "inferred" in bases and not any(
            entry.element_id == projection.element_id
            and entry.attribute == projection.attribute
            for entry in updated.assumptions
        ):
            named = ", ".join(sorted(set(projection.rows)))
            updated.assumptions.append(
                Assumption(
                    assumption=f"{projection.attribute} is {projection.value}",
                    element_id=projection.element_id,
                    attribute=projection.attribute,
                    basis=f"inferred by the assertion pass from the sources ({named})"[
                        :ASSUMPTION_MAX_CHARS
                    ],
                )
            )
    return updated


def hidden_qualifications(
    catalog: AssertionCatalog, model: SystemModel
) -> tuple[Projection, ...]:
    """Every qualifying projection whose field in ``model`` states a value.

    The field hides the qualification: it does not show the question.

    A qualifying projection writes a qualified ``unknown`` (:func:`qualified`),
    and that field is the question its open rows raise. Where the field reads
    as stated or absent instead, the validity gate refused the projection
    (:func:`projection_rejections`) and the field keeps what extraction wrote,
    so the evidence catalog offers the open rows behind the projection, if
    any, as questions. A field that reads
    ``unknown`` carries the question, whoever wrote it. A projection that
    writes a value settles the field from its stated rows, so a silent row
    beside them is no question; one that leaves the field changes nothing.

    Asked of the model rather than of whether a projection ran, as
    :func:`offered` is, so a report re-checked on load and the job that wrote
    it agree. An attribute that a submitter's answer settled hides nothing:
    no projection writes it (:func:`_active`).
    """
    elements = {element.id: element for element in model.elements()}
    return tuple(
        projection
        for projection in _active(catalog, model)
        if PROJECTION_EFFECT[projection.reason] == "qualify"
        and (element := elements.get(projection.element_id)) is not None
        and held_state(getattr(element, projection.attribute, "")) != "unverified"
    )


#: What a qualified ``unknown`` says when an unchecked row would have turned a
#: lead into a stated control. See :func:`_unchecked_over_lead`.
UNCHECKED_BECAUSE = "the sources state this and no reviewer has checked it"


def _unchecked_over_lead(
    projection: Projection, held: object, rows: Sequence[Assertion]
) -> bool:
    """Whether writing this projection would let an unchecked row close a lead.

    **The unreviewed half of #926's contract** (the owner's decision of
    2026-09-23, option (iii)): an unchecked assertion informs conditional
    analysis and never becomes a verified control. So where the attribute
    reads as a lead — never stated, or stated absent — the projection does not
    make it a stated control. An attribute nobody stated is written as a
    qualified ``unknown`` naming the value, and the row, not carried by the
    attribute, is cited as itself with its review status in the gloss
    (:func:`offered`). An attribute stated absent keeps its absence, and the
    row states the opposite, so the graph contradicts it
    (:func:`contradicted`) and the evidence catalog offers it as an open
    question, as it offers two rows beside one absence (#2307 N3).

    A row a reviewer marked ``supported`` may close the lead; that is what a
    review is for. The review counts only for the value and the scope that it
    supports, so the row must be one that makes the projected value
    (:func:`_value_rows`): a supported row of ``unknown`` closes no lead. A
    submitter's answer that may state its value
    (:func:`_drives_value`) closes it too, because an answer settles the fact
    (#1225); an answer a reviewer set aside, or an answer of ``unknown``, does
    not. ADR 0041 records what the guard holds back: over the archived
    proposal/graph pairings a job could project onto, 44 values the blessed
    model agrees with reach the lane as cited unchecked rows instead, and 18
    wrong ``none`` authentications become questions. A stated absence over an
    unknown still writes, because an absence is itself a lead. A stated control
    over a stated one closes nothing, whichever is right, so it is left to the
    projection.
    """
    if _value_state(projection.attribute, projection.value) != "stated":
        return False
    if any(_drives_value(entry) for entry in rows):
        return False
    if held_state(held) == "stated":
        return False
    return not any(entry.assessment == "supported" for entry in _value_rows(rows))


def qualified(
    projection: Projection,
    rows: Sequence[Assertion],
    subjects: Mapping[str, Subject],
    *,
    because: str = "",
) -> str | ElementControl:
    """The ``unknown`` a qualifying projection writes, with what the rows state.

    A control field takes an unknown
    :class:`~katra.system_model.ElementControl` whose ``detail`` holds the
    rest. A text field takes the sentinel, then ``; `` and the rest, so
    :func:`~katra.analysis.control_state` reads it as unsettled. Either way the
    **Evidence Catalog** offers the attribute as a question. What follows is
    the loss the projection could not fit in one value — each row's value and
    scope — so a reader of the attribute alone still sees the facts behind it.
    Cut at the field's bound; the rows stay in the catalog whole.

    Only :func:`admissible` rows are named. The attribute reaches every lane
    through the rendered model, so a value a reviewer set aside, written here,
    would reach analysis after review (ADR 0041).
    """
    if QUALIFIED_SPELLING[projection.attribute] == "bare":
        return UNKNOWN
    stated: list[str] = []
    for entry in sorted(filter(admissible, rows), key=_merge_rank):
        if entry.value == UNKNOWN:
            if entry.reason == "hedged":
                stated.extend(f'"{span.quote}"' for span in entry.support)
            continue
        value = _graph_spelling(entry, subjects)
        scope = ", ".join(f"{q.kind} {q.value}" for q in entry.scope)
        stated.append(f"{value} ({scope})" if scope else value)
    said = "; ".join(dict.fromkeys(stated))
    reason = f"{because or _QUALIFIED_BECAUSE[projection.reason]}" + (
        f": {said}" if said else ""
    )
    if projection.attribute in CONTROL_FIELDS:
        return ElementControl(
            state="unknown", detail=clipped(reason, CONTROL_VALUE_MAX_CHARS)
        )
    return clipped(f"{UNKNOWN}; {reason}", CONTROL_VALUE_MAX_CHARS)


def graph_value(attribute: str, value: str) -> str | ElementControl:
    """``value`` as the graph field ``attribute`` holds it.

    A text field holds ``value`` as it is. A control field holds an
    :class:`~katra.system_model.ElementControl`, which
    :func:`~katra.system_model.control_from_text` reads from the row's text by
    the first-word rule: :data:`~katra.system_model.ABSENT_WORD` is an absent
    control, :data:`~katra.system_model.UNKNOWN` an unknown one, each with any
    reason after it, and any other value is the mechanism of a stated one.
    """
    if attribute not in CONTROL_FIELDS:
        return value
    return control_from_text(value)


def _value_state(attribute: str, value: str) -> ControlState:
    """The reading of a catalog value written into ``attribute``."""
    return held_state(graph_value(attribute, value))


def attribute_answer_supersedes(
    entry: Assertion,
    place: tuple[str, str],
    value: str,
    subjects: Mapping[str, Subject],
) -> bool:
    """Whether an answer ``value`` to the attribute at ``place``, an element ID
    and an attribute, supersedes ``entry`` (ADR 0180, section 5).

    The row is an unscoped row of a Source about the element that reaches the
    attribute (:func:`projected_attribute`). A scoped row states a narrower
    fact, and an answer row is no observation of a Source, so neither is
    superseded. Each side reads ``stated``, ``absent`` or ``unverified``
    (:func:`~katra.analysis.held_state`), the row as :func:`_graph_spelling`
    spells it. The answer supersedes the row in two cases only:

    1. One side reads ``stated`` and the other ``absent``.
    2. Both read ``stated``, the two values differ, and the predicate of the
       row holds one value that is a reference or a term, so that code
       compares the two exactly.

    A predicate of many values, and a value in free text, keep the row beside
    the answer. ``unverified`` is neither side, so it supersedes nothing,
    except for a pair of :data:`EQUIVALENT_FACTS`: there the answer is at the
    place of the predicate fact too, so it supersedes a row that states no
    value (:func:`states_value`), as an answer to a row does. A row set aside
    that repeats the answer stays, because the two are observations of one
    assertion.
    ``subjects`` spells a reference of the row, by the subjects of its catalog.
    """
    element_id, attribute = place
    if (
        entry.scope
        or writes_an_answer(entry)
        or entry.subject != element_id
        or projected_attribute(entry.predicate, entry.subject) != attribute
    ):
        return False
    if (attribute, entry.predicate) in EQUIVALENT_FACTS and not states_value(entry):
        return entry.value != value
    return opposes_attribute_answer(entry, attribute, value, subjects)


def opposes_attribute_answer(
    entry: Assertion, attribute: str, value: str, subjects: Mapping[str, Subject]
) -> bool:
    """Whether ``entry``, a row that reaches ``attribute``, and an answer
    ``value`` to the attribute cannot both hold: the two cases of
    :func:`attribute_answer_supersedes`. The row can be a row of a Source or
    the row of another answer."""
    spelled = _graph_spelling(entry, subjects)
    states = {_value_state(attribute, spelled), _value_state(attribute, value)}
    if _opposed(states):
        return True
    predicate = table_entry(REGISTRY, entry.predicate)
    return (
        states == {"stated"}
        and spelled != value
        and predicate.multiplicity == "one"
        and predicate.value in ("term", "reference")
    )


def _opposed(states: Collection[ControlState]) -> bool:
    """Whether ``states`` are one ``stated`` and one ``absent``: two sides that
    state opposites. ``unverified`` is neither side."""
    return set(states) == {"stated", "absent"}


def projected_attribute(predicate: str, subject: str) -> ProjectedField | Literal[""]:
    """The graph attribute a row of ``predicate`` about ``subject`` reaches, or ``""``.

    A predicate names a field and a field belongs to an element type, so the
    answer is a property of the row, never of the predicate alone:
    ``authentication-mechanism`` reaches ``authentication`` on a **Data Flow**
    and nothing on a **Process**, and a credential a principal presents reaches
    nothing at all. Routing by predicate would leave a legal row on a Process
    with neither a projection nor an evidence entry (#926).
    """
    attribute = projection_fields().get(predicate)
    return attribute if attribute and attribute in _attributes_of(subject) else ""


def offered(catalog: AssertionCatalog, model: SystemModel) -> tuple[Assertion, ...]:
    """The settled rows a lane cites as themselves, in catalog order.

    **The one reader of "which rows does the Evidence Catalog carry".** A
    settled row is cited as itself unless the graph already carries it: its
    row reaches an attribute (:func:`projected_attribute`), that attribute's
    projection writes the catalog's value (:data:`SETTLING_REASONS`), and the
    model in front of the reader holds that value. Everything else a settled
    row says would otherwise reach no reader — a fact about a principal, a
    mechanism on a Process, a scoped control, one of two compatible values, or
    a row whose projection the validity gate refused. A
    :func:`contradicted` row is not offered: the graph states the opposite of
    what the row states, so it is an open question against this model.

    Asked of the model rather than of whether a projection ran, so a report
    re-checked on load and the job that wrote it agree without either
    recording which projections were applied.
    """
    held = {element.id: element for element in model.elements()}
    carried = {
        identity
        for projection in project(catalog)
        if projection.reason in SETTLING_REASONS
        and (element := held.get(projection.element_id)) is not None
        and getattr(element, projection.attribute, None)
        == graph_value(projection.attribute, projection.value)
        for identity in projection.rows
    }
    return tuple(
        entry
        for entry in uncontradicted(catalog, model)
        if assertion_id(entry) not in carried
    )


def _attributes_of(element_id: str) -> frozenset[str]:
    """Every attribute the element type behind ``element_id`` declares.

    **A predicate projects into a field, and a field belongs to one element
    type.** ``authentication-mechanism`` takes a ``component`` subject as well
    as an ``interaction`` one, and only a **Data Flow** carries
    ``authentication``; ``storage-encryption`` takes any component and only a
    **Data Store** carries ``encryption_at_rest``. Without this, a legal row
    projected a value onto an element with no such field, and the comparison
    beside it read the absent attribute as ``unknown``.

    Read off the element classes by ID prefix, so a field moved between types
    moves this with it.
    """
    prefix = element_prefix(element_id)
    return frozenset(ELEMENT_CLASSES[prefix].model_fields) if prefix else frozenset()


def _projected(
    element_id: str,
    attribute: ProjectedField,
    rows: list[tuple[str, Assertion]],
    subjects: Mapping[str, Subject],
    open_rows: frozenset[str],
) -> Projection:
    """One attribute's projected value, and the reason it reads that way.

    ``open_rows`` holds the identity of each row that a row of the paired
    predicate disputes (:data:`CROSS_CONFLICTS`). Where a stated row is one
    of them, the reason is ``cross-conflict`` in two cases: the stated rows
    hold one value, or they hold values of two predicates that cannot both
    hold. The paired row can reach this field or no field. The earlier
    reasons come first: a scoped row reads ``scoped``, values that can all
    hold read ``compatible``, and two values of one predicate read
    ``several-values``. Rows of two predicates that cannot both hold, with no
    disputed row among them, read ``several-predicates``.
    """
    ids = tuple(sorted(identity for identity, _ in rows))
    valued = [entry for _, entry in rows if entry.value != UNKNOWN]
    stated = _value_rows([entry for _, entry in rows])
    # One subject and one attribute, so two unscoped rows of one ID state one value.
    stated_ids = {assertion_id(entry) for entry in stated}
    crossed = not stated_ids.isdisjoint(open_rows)

    def projected(value: str, reason: ProjectionReason) -> Projection:
        return Projection(element_id, attribute, value, reason, ids)

    if not valued:
        # A speaker who voiced doubt is the sources answering "we do not
        # know"; a row the pass could not fill is the sources not answering.
        # Only the first outranks a definite value extraction wrote.
        if any(entry.reason == "hedged" for _, entry in rows):
            return projected(UNKNOWN, "hedged")
        return projected(UNKNOWN, "unknown")
    if not stated:
        # Rows somebody set aside are a question the catalog raised about this
        # attribute.
        return projected(UNKNOWN, "unsupported")
    if any(entry.scope for entry in stated):
        return projected(UNKNOWN, "scoped")
    if len(stated_ids) > 1:
        if _compatible(stated):
            return projected(UNKNOWN, "compatible")
        if len({entry.predicate for entry in stated}) > 1:
            reason: ProjectionReason = (
                "cross-conflict" if crossed else "several-predicates"
            )
            return projected(UNKNOWN, reason)
        return projected(UNKNOWN, "several-values")
    if crossed:
        return projected(UNKNOWN, "cross-conflict")
    value = _graph_spelling(stated[0], subjects)
    if states_missing(stated[0]):
        return projected(value, "absent")
    return projected(value, "stated")


def _compatible(rows: Sequence[Assertion]) -> bool:
    """Whether several unscoped values under one attribute can all hold at once.

    They can when every predicate behind them admits several values and no row
    states its control missing (:func:`states_missing`): a connection
    authenticated by an API token and presenting that token states one control
    twice, and mutual TLS beside a bearer token states two. A stated absence
    beside any positive value is a contradiction, and so is a second value of a
    predicate that holds one.
    """
    return all(
        table_entry(REGISTRY, entry.predicate).multiplicity == "many"
        and not states_missing(entry)
        for entry in rows
    )


def _graph_spelling(entry: Assertion, subjects: Mapping[str, Subject]) -> str:
    """One row's value as the graph attribute it reaches would hold it.

    A row that states its control missing (:func:`states_missing`) is the
    word the **System Model** reads as absent (:data:`ABSENT_WORD`); every
    other value is :func:`_written`, as the row holds it.
    """
    if states_missing(entry):
        return ABSENT_WORD
    return _written(entry.value, subjects)


def _written(value: str, subjects: Mapping[str, Subject]) -> str:
    """One value as the graph's own field spells it.

    **A reference is spelled twice, and which spelling belongs in a field is a
    property of the referent.** A zone reference names an element, and
    ``trust_zone`` holds an **Element ID** by the validity gate's own rule, so
    the ID is the value. A credential reference names a subject this layer
    invented, and ``authentication`` holds prose, so a live run projected
    ``credential:session-cookie`` into a field whose every other value is a
    sentence. The subject's label is what the catalog holds for that, so
    writing it invents nothing.
    """
    referent = subjects.get(value)
    if referent is None or referent.type in GRAPH_BOUND:
        return value
    return referent.label


def catalog_of(record: AssertionRecord | None) -> AssertionCatalog | None:
    """The catalog that ``record`` holds, or ``None`` where a job ran no
    assertion pass."""
    return None if record is None else record.catalog
