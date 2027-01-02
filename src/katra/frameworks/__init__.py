"""Framework packages: what a security framework declares, and what checks it.

A package declares what its framework judges and what selects its text. The
service keeps what it constructs and what it checks. That one line decided every
row of this contract. Building a **Ground** from an agent's selection is
construction, so it stays in service code. Deciding which lane sees a lead is
judgement about a framework's own method, so the **Candidate** rules moved into
the package. The **Evidence Catalog** enumerates the **Valid System Model**
rather than the framework, so it stayed.

A package is a catalog it does not own plus a profile it does. Every member
below is profile, which is the tailoring this service applies. No member names a
catalog. A framework that publishes a machine-readable requirement set carries
it as its own private data and checks it in its own module, because a contract
that required one would exclude the frameworks that publish none.

Registration is a table edit and an import, exactly as it is for the vendor
registry. There is no entry point, no import by name from config, and no path in
a config file, because a package writes into a ``strong``-tier prompt. External
plugin loading is out of scope for this architecture.

Three sets must agree. :data:`~katra.claims.FrameworkName` names what
this repository can spell. :data:`PACKAGES` names what this repository carries.
``config/frameworks.toml`` names what this install runs. The first two agree at
import. The third agrees at :func:`validate_package`, which a **Deployment**
runs before an adapter binds and before an instruction composes.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, TypeVar, cast, get_args

from pydantic import BaseModel, TypeAdapter, ValidationError

from katra.assertions import REGISTRY, projection_fields
from katra.bands import Band
from katra.candidates import Rule, generate_candidates
from katra.capabilities import CAPABILITIES, CapabilityKey, lineage
from katra.characters import free_text_character_fault
from katra.claims import (
    Claim,
    FrameworkAnalysis,
    FrameworkName,
    ProposalBatch,
    RuledClaim,
    RulingBatch,
    Severity,
    UnknownRef,
)
from katra.errors import ConfigError
from katra.graph_api import SystemGraph, empty_graph
from katra.markdown_loader import (
    MarkdownFormatError,
    MarkdownLoader,
    extract_section,
    markdown_files,
    split_sections,
)
from katra.model_size import MAX_ELEMENTS
from katra.model_tiers import (
    framework_of_lane_key,
    framework_of_node,
    is_lane_slug,
    lane_key,
)
from katra.question_kinds import QUESTION_KINDS, QuestionKindName
from katra.readings import KnownElementType
from katra.sequences import batched

__all__ = [
    "CONTENT_LICENSE",
    "OUTPUT_DOC",
    "PACKAGES",
    "PRECONDITION_RESULTS",
    "READ_CLASSES",
    "SCHEMAS",
    "ElementCategories",
    "FrameworkPackage",
    "FrameworkPackageError",
    "FrameworkSchemas",
    "KnowledgeTables",
    "PreconditionError",
    "PreconditionFacts",
    "PreconditionResult",
    "ReadClass",
    "TargetBatches",
    "ThreatCategory",
    "TypeCategories",
    "Unit",
    "UnitGrain",
    "Vocabulary",
    "check_unit",
    "framework_display_name",
    "framework_names",
    "lane_calls",
    "lane_of",
    "option_choices",
    "package_for",
    "question_kinds_of",
    "readers_of_capabilities",
    "readers_of_predicates",
    "run_precondition",
    "schemas_for",
    "selectable_without_options",
    "target_batch_sizes",
    "target_batches",
    "unprojected_predicates",
    "validate_package",
    "vocabulary",
    "widest_fan_out",
]

#: What a package's **Precondition** can answer about a **Valid System Model**.
#:
#: **Three results, not two**, and the third is not a rounding of the second.
#: This repo already refuses to collapse "no" into "nothing said" for an
#: **Unknown** attribute, for a **Provider Capability** and for a **Provider
#: Smoke** answer, and the reason is the same here: the caller's remedy differs.
#: ``refuted`` means do not name this framework for this system; ``undecidable``
#: means the input never said, and answering it is a matter of submitting more.
#:
#: Fails closed — only ``satisfied`` runs the framework.
PreconditionResult = Literal["satisfied", "refuted", "undecidable"]

#: The three states, as a value the run-time gate can check a return against.
PRECONDITION_RESULTS: tuple[PreconditionResult, ...] = get_args(PreconditionResult)

#: A package's precondition: it reads the typed graph of the job
#: (:mod:`katra.graph_api`).
Precondition = Callable[[SystemGraph], PreconditionResult]

#: The open facts whose answers could decide a package's precondition, read
#: off the typed graph where the precondition answers ``undecidable``.
PreconditionFacts = Callable[[SystemGraph], tuple[UnknownRef, ...]]

#: The five fixed H2 sections of a lane skill, in order. ``Scope`` must be first
#: and must be present in every lane: the critic's lane digest is assembled from
#: those sections, so a lane without one gives its framework's critic no scope
#: to judge the lane of a draft against.
LANE_SECTION_HEADINGS: tuple[str, ...] = (
    "Scope",
    "Applicability",
    "Threat Patterns",
    "Guardrails",
    "Mitigations",
)

#: The text a package carries under its root, by **convention rather than
#: declaration**. A declared path would let a package name a file freely and
#: gains nothing; a convention plus a checked rule gives the same guarantee with
#: fewer members to get wrong.
#:
#: Per lane: ``lanes/<lane>/skill.md`` and ``lanes/<lane>/exemplars.md``.
#: Per package: ``critic.md``, ``disclaimer.md``, ``output.md``, and
#: ``severity_rubric.md`` exactly when the record carries a ``severity`` field.
#:
#: ``output.md`` is what makes the shared ``analyze.md`` genuinely neutral. That
#: prompt says what to do with a job's input, which every framework's lane agent
#: does alike; what one *claim* is and which fields carry it are the package's,
#: and a second framework whose record grades nothing cannot read a field list
#: naming ``severity``. So the field list travels with the record it describes.
CRITIC_DOC = "critic"
DISCLAIMER_DOC = "disclaimer"
OUTPUT_DOC = "output"
SEVERITY_RUBRIC_DOC = "severity_rubric"
LANE_SKILL_DOC = "skill"
LANE_EXEMPLARS_DOC = "exemplars"

#: The text each lane of a package reads **last**, as the final part of its
#: user turn, or ``None`` for a package that closes nothing. A table rather
#: than a convention, because the answer differs by package and a missing key
#: raises. STRIDE's asks a lane to address every lead and crossing it is
#: offered (ADR 0030); placed inside the instruction, before the exemplars, the
#: same text lost most of its effect (QA-2026-09-26-01-E4). ASVS closes nothing:
#: its scope table already gives every selected requirement an entry.
LANE_CLOSING_DOC: Mapping[FrameworkName, str | None] = MappingProxyType(
    {"stride": "lane_closing", "asvs": None}
)


#: The most bytes of one Markdown file of a package, and of all of them.
MAX_DOC_BYTES = 65_536
MAX_PACKAGE_BYTES = 524_288

#: A ``{`` that does not open a JSON object with a key. A package text may hold
#: only the other kind. ADK takes the name after the ``{`` and reads session state
#: or an artifact for it, and no such name starts with a double quote. So no text
#: that the gate admits names state, also beside another text in one instruction.
_NOT_A_JSON_OBJECT = re.compile(r'\{(?!\s*")')

#: A carriage return that is not part of the line end ``\r\n``. A terminal
#: writes the text after it over the text before it.
_LONE_CARRIAGE_RETURN = re.compile(rb"\r(?!\n)")


#: The rule of the field of a report that holds the disclaimer of a package.
_DISCLAIMER: TypeAdapter[str] = TypeAdapter(
    FrameworkAnalysis.model_fields["disclaimer"].rebuild_annotation()
)


class FrameworkPackageError(ConfigError):
    """A package this deployment carries is ill-formed or incomplete on disk.

    A ``ConfigError`` rather than anything softer, because this fails a
    **Deployment**'s construction: a package that declares a lane with no prompt
    must not reach a model call, and the only way to guarantee that is to refuse
    to start.
    """


class PreconditionError(FrameworkPackageError):
    """A package's precondition raised, or answered outside the three states.

    **A defect in the build, not a fact about the input.** The member is typed
    and mypy covers its construction, so reaching this means package code that
    the type checker did not see — and the only safe reading of an answer the
    contract does not define is no reading at all.

    Never read as ``refuted``, which is the whole reason this is an error rather
    than a fallback: refusing a framework on a defect drops a whole analysis the
    caller asked for, and the caller reads no sign of it.

    A :class:`FrameworkPackageError` because the subject is the same — a package
    this deployment carries is ill-formed — even though this one fires at a call
    site rather than at construction. :func:`run_precondition` says why it cannot
    fire earlier.
    """


@dataclass(frozen=True)
class KnowledgeTables:
    """One package's local corpus, as document name -> the rules that select it.

    The direction is **document-to-rules** deliberately. A case is selected by
    rules across several lanes, so a rule-keyed table would spread one
    document's applicability over several entries, and what a maintainer edits
    is a document and its applicability.

    Required on every package, and a package shipping no corpus writes two empty
    tables. That follows the rule that no package field carries a default, and
    it makes "this package ships no corpus" a written statement rather than an
    omission; the gate passes it vacuously.

    Frontmatter inside each document was rejected as the alternative: those raw
    bytes go straight into a ``strong``-tier prompt, and an unstripped header
    would leak rule IDs into the instruction.
    """

    notes: Mapping[str, tuple[str, ...]]
    cases: Mapping[str, tuple[str, ...]]

    def documents(self) -> tuple[str, ...]:
        """Every document this package declares, as ``<dir>/<name>`` paths."""
        return (
            *(f"notes/{name}" for name in self.notes),
            *(f"cases/{name}" for name in self.cases),
        )

    def rule_ids(self) -> frozenset[str]:
        """Every rule ID either table names."""
        return frozenset(
            rule
            for table in (self.notes, self.cases)
            for rules in table.values()
            for rule in rules
        )


#: How one package reads one predicate with no graph field (ADR 0182, rule 3).
#:
#: - ``required``: code of the package uses the predicate, in a rule, in an
#:   applicability rule or where it ranks questions (``informed_by``).
#: - ``evidence``: only a model reads the predicate, through a lane of the
#:   package.
#: - ``unused``: the package has no use for the predicate.
#:
#: ``required`` and ``evidence`` are a read, and ``unused`` is not. A person
#: reviews each ``unused``, for one package at a time, because the code shows
#: what a rule reads and not what a lane needs.
ReadClass = Literal["required", "evidence", "unused"]

#: The three classes, as a value the package gate can check a table against.
READ_CLASSES: tuple[ReadClass, ...] = get_args(ReadClass)


def unprojected_predicates() -> frozenset[str]:
    """Every registered predicate that copies into no System Model field.

    A fact of one of these kinds reaches no graph reader. With the assertion
    pass on, the **Evidence Catalog** offers it to every lane as a row; a
    candidate rule turns it into a lead.
    """
    return frozenset(REGISTRY) - frozenset(projection_fields())


@dataclass(frozen=True)
class IdRule:
    """How one package composes a claim ID, **as data rather than code**.

    Three parts, one member. Keeping them together is what lets the package
    contract hold one member for the ID rule while it carries everything the one
    neutral resolver needs: without the lane field the resolver could not stamp
    the lane it is resolving, and stamping it is what makes a draft's lane, its
    ID's prefix and the node that produced it agree by construction.

    ``template``
        A :meth:`str.format` template over ``prefix`` and ``key``.
        Repo-authored and never caller-supplied, so an agent's value cannot walk
        an attribute through ``format``.
    ``prefix``
        One prefix per lane. STRIDE's is the category letter; a framework whose
        IDs carry no lane marker declares the empty string for each.
    ``lane_field``
        The record field the lane is stamped into, or ``None`` where the record
        carries no lane. The agent never spells it: the lane is the graph's
        fact, filled in before any model runs.
    ``known``
        Whether a ``(lane, key)`` pair names something this framework actually
        has, or ``None`` where every well-formed key does. **The rule that
        composes an identifier is the one thing that can say whether a
        composition is real**, which is why this is a fourth part here rather
        than a tenth member on the package: it asks about the framework's
        identifiers, and it never names a catalog. A package that mints its own
        identifiers — STRIDE's ``S-01`` is a lane letter and a counter —
        declares ``None``, because there is nothing for a key to fail to be. A
        package restating a catalog it did not author answers from that catalog,
        privately, in its own module.

        The predicate does not raise and does not explain. A false answer drops
        the claim and records a
        :class:`~katra.claims.UnknownClaimIdentity` mark; see
        :func:`~katra.evidence.resolve_proposals`.
    """

    template: str
    prefix: Mapping[str, str]
    lane_field: str | None
    known: Callable[[str, object], bool] | None = None

    def compose(self, lane: str, key: object) -> str:
        return self.template.format(prefix=self.prefix[lane], key=key)

    def knows(self, lane: str, key: object) -> bool:
        """Whether this pair names something the framework has.

        ``True`` when no predicate is declared, which is the honest answer for a
        package whose identifiers are its own to mint: there is no roster for a
        key to be absent from, so absence is not a state its keys can be in.
        """
        return True if self.known is None else self.known(lane, key)


#: The grain of one unit: what the framework calls the thing a Control row names.
UnitGrain = Literal["lane", "chapter", "section", "requirement"]


@dataclass(frozen=True)
class Unit:
    """One unit a Control row can name: a thing the framework judges (ADR 0123).

    ``id`` is the framework's own identifier, ``lane`` the lane that judges the
    unit, and ``inside`` the ID of the unit that holds this one, or ``None`` at
    the top. A unit carries no label: a published catalog's text keeps its own
    licence, so a reader takes the label from the catalog.
    """

    id: str
    grain: UnitGrain
    lane: str
    inside: str | None


@dataclass(frozen=True)
class ThreatCategory:
    """One threat category that the reading editor shows as a square: its
    letter on the square, and its name in the title and the notes."""

    letter: str
    name: str


@dataclass(frozen=True)
class TypeCategories:
    """The threat categories of one element type, by letter.

    ``letters`` apply to each element of the type. ``conditional`` apply only
    in the case that ``hint`` states. ``hint`` is the line under the squares,
    and it names the categories to consider, never a finding.
    """

    letters: tuple[str, ...]
    conditional: tuple[str, ...]
    hint: str


@dataclass(frozen=True)
class ElementCategories:
    """The threat categories that the type of an element selects.

    ``categories`` holds each category in the order of the squares, and
    ``by_type`` holds the categories of each
    :data:`~katra.readings.KnownElementType`, with no type missing and no other
    key. An element of the type ``unknown`` gets no categories, and the reading
    editor writes its hint.
    """

    categories: tuple[ThreatCategory, ...]
    by_type: Mapping[KnownElementType, TypeCategories]


@dataclass(frozen=True)
class TargetBatches:
    """How a lane cuts its targets into target batches, one call for each.

    ``targets`` gives, for the typed graph of a job and a lane, the ID of each
    element and each data flow that the lane analyzes, in model order: the
    analysis targets that each lane skill names. ``size`` is the most targets
    that one call of the lane reads. A lane with at most ``size`` targets makes
    one call (#2804).
    """

    size: int
    targets: Callable[[SystemGraph, str], tuple[str, ...]]

    def batches(self, graph: SystemGraph, lane: str) -> list[tuple[str, ...]]:
        """The targets of ``lane`` in ``graph``, in target batches of ``size``."""
        return batched(self.targets(graph, lane), self.size)

    @property
    def most_calls(self) -> int:
        """The most calls of one lane: a model of
        :data:`~katra.model_size.MAX_ELEMENTS` elements, in target batches of
        ``size``. The validity gate refuses a larger model before a lane runs."""
        return -(-MAX_ELEMENTS // self.size)


@dataclass(frozen=True)
class FrameworkPackage:
    """One security framework as an object the service can run.

    Twenty-one members, plus text under one root by convention.

    ``name``
        The closed :data:`~katra.claims.FrameworkName`. A package
        cannot invent a name.
    ``display_name``
        The short name a page shows for the framework, with no version.
        ``PRODUCT.md`` describes each framework. URLs, form values, stored
        rows and the API keep ``name``.
    ``version``
        Required and non-empty. A framework identifier with no version is
        uninterpretable one release later, which is why every :class:`Claim`
        carries the pair.
    ``lanes``
        Ordered, non-empty, unique slugs. **One lane is one Model Tier call.**
    ``rules``
        The deterministic **Candidate** table. Each rule names a lane this
        package declares.
    ``candidate_rules_version``
        The version of ``rules``, which each analysis block of this package
        keeps. A package steps it with each change of the leads that its rules
        give for the same facts. The parity fixture of the package
        (``tests/fixtures/<name>-rule-parity.json``) holds the version with the
        digest of the leads, and its writer refuses changed leads under one
        version.
    ``record``
        The Pydantic subclass of :class:`Claim` this package's agents produce.
    ``id_rule``
        The ID rule, as **data rather than code**, so that *the agent selects
        and the service constructs* stays a construction: one neutral resolver
        composes every claim ID and stamps every lane from it. See
        :class:`IdRule`.
    ``options``
        The job-level values this framework needs, as a Pydantic model. **No
        field may carry a default**, so no submission means two different things
        on two installs.
    ``precondition``
        What this framework asks of a **Valid System Model** before any of its
        lanes runs. STRIDE's is total — every valid model satisfies it — and it
        is a declared predicate rather than an absence, so no package is exempt.
        The graph runs it once per selected framework, after ``extract`` and
        before the fan-out, through :func:`run_precondition`. Only ``satisfied``
        runs the lanes; a refused framework still produces a block that states
        the reason.
    ``precondition_facts``
        The facts a person can answer to decide ``precondition`` where it
        answers ``undecidable``: each one a field the precondition reads, so
        an answer written onto the model is what the gate then reads. A paused
        job asks these before any other question for this framework (ADR
        0067). A package whose precondition is total declares an empty answer
        rather than omitting the member, so a package that can be undecidable
        cannot be registered with no way for its owner to decide it.
    ``knowledge``
        This package's **Reference Note** and **Worked Case** tables. They live
        here because their retrieval key does: selection is a set intersection
        over *this package's* fired rules, so a document the service stored
        would have no service-side caller.
    ``predicate_classes``
        For every assertion predicate that copies into no graph field, the
        :data:`ReadClass` of this package. The package reads such a predicate
        where its class is not ``unused``, and :func:`readers_of_predicates`
        derives the readers of each predicate from this table. The gate
        refuses a table that omits a predicate, so a predicate added to the
        registry fails every package until each one answers for it. A
        projected predicate reaches each package through the **System
        Model**, so it has no class.
    ``predicate_readers``
        For each predicate with no graph field that a candidate rule of this
        package reads, the ID of that rule. Such a fact reaches a lane only as
        an evidence row, so this table states what turns it into a lead. The
        gate refuses a table that names a projected predicate or a rule this
        package does not declare.
    ``bands``
        The labels of this package's bands, the highest first. A package that
        grades nothing declares one. Each band's order is its position from
        the top (:func:`~katra.bands.band_of`), so every package's
        highest band ranks equal in a job that selects two.
    ``rank``
        How important one of this package's claims is, as a
        :class:`~katra.bands.Band` of ``bands``. A report
        lists the claims of the highest band first, and its
        follow-up asks first for the facts that the highest band of
        conditional findings waits on. How important a claim is, is judgement
        about a framework's own method, so a package declares it.
    ``units``
        The units a Control row can name, as a closed table of :class:`Unit`
        rows. A framework whose claims carry a catalog identifier offers each
        grain its catalog publishes; a framework whose claims carry none offers
        its lanes. An empty table is valid and offers no rows. The package
        refuses to build where a unit names an undeclared lane, an ``inside``
        link names no unit of the table, or two units share an ID.
    ``control_unit_of``
        The ID of the unit in ``units`` that one of this package's claims sits
        in, at the finest grain the package offers. It differs from the record
        hook :meth:`~katra.claims.Claim.unit_of`, which names the
        unit of the scope list a draft can be refused on: a framework with no
        catalog has no scope unit, and it still offers its lanes as Control
        units.
    ``element_categories``
        The threat categories that the type of an element selects, as an
        :class:`ElementCategories` table, or ``None`` where the type of an
        element selects none of this package's lanes. The reading editor of
        the analysis form shows the squares of each table of a selected
        package. The package refuses to build where the table misses a known
        element type, names another key such as ``unknown``, or names a
        letter it does not declare.
    ``critic_batch_size``
        How many drafts one call of this package's critic rules on (#2804).
        Each package sets it by one rule: about a quarter of the smallest
        output ceiling of a strong-tier model (65,536 / 4 = 16,384 tokens),
        divided by the higher measured output for each draft of this
        package's critic, thinking included, rounded down to a multiple of
        ten. The share-of-cap
        warning of :meth:`~katra.retry.RetryPolicy.log_answer` shows when it
        must change.
    ``target_batches``
        How each lane of this package cuts its analysis targets into target
        batches, one call for each target batch (#2804), or ``None`` where the
        output of a lane does not grow with the system. A package sets it
        where its lanes file claims on each element. A package whose lanes
        file at most one claim for each unit of a closed catalog sets
        ``None``, because the catalog bounds the output of a lane. The size
        is the 75% share of the smallest strong-tier output ceiling
        (65,536 x 0.75 = 49,152 tokens), divided by the highest measured
        output for each target, thinking included, rounded down to a
        multiple of five. :func:`_target_batches` reads it.
    """

    name: FrameworkName
    display_name: str
    version: str
    lanes: tuple[str, ...]
    rules: tuple[Rule, ...]
    candidate_rules_version: int
    record: type[Claim]
    id_rule: IdRule
    options: type[BaseModel]
    precondition: Precondition
    precondition_facts: PreconditionFacts
    knowledge: KnowledgeTables
    predicate_classes: Mapping[str, ReadClass]
    predicate_readers: Mapping[str, str]
    bands: tuple[str, ...]
    rank: Callable[[Claim], Band]
    units: tuple[Unit, ...]
    control_unit_of: Callable[[Claim], str]
    element_categories: ElementCategories | None
    critic_batch_size: int
    target_batches: TargetBatches | None

    def __post_init__(self) -> None:
        if issues := _unit_issues(self):
            raise FrameworkPackageError(
                f"framework package {self.name!r} declares ill-formed units: "
                + "; ".join(issues)
            )
        if issues := _category_issues(self.element_categories):
            raise FrameworkPackageError(
                f"framework package {self.name!r} declares ill-formed element"
                " categories: " + "; ".join(issues)
            )
        if self.critic_batch_size < 1:
            raise FrameworkPackageError(
                f"framework package {self.name!r} sets a critic batch size of"
                f" {self.critic_batch_size}; a batch holds one draft or more"
            )
        if self.target_batches and self.target_batches.size < 1:
            raise FrameworkPackageError(
                f"framework package {self.name!r} sets a target batch size of"
                f" {self.target_batches.size}; a batch holds one target or more"
            )

    def rules_for(self, lane: str) -> tuple[Rule, ...]:
        """This package's rules in one lane, in declaration order."""
        return tuple(rule for rule in self.rules if rule.lane == lane)

    def compose_id(self, lane: str, key: object) -> str:
        """One claim ID, composed from this package's own :class:`IdRule`."""
        return self.id_rule.compose(lane, key)

    def lane_fields(self, lane: str) -> dict[str, str]:
        """What the resolver stamps the lane into, or nothing if it carries none."""
        field = self.id_rule.lane_field
        return {field: lane} if field else {}

    def carries_severity(self) -> bool:
        """Whether this package's record grades harm.

        Reads the record's own fields rather than a declared flag, so the rubric
        the gate demands and the field that would read it cannot disagree. The
        gate refuses a ``severity`` field that is not a
        :class:`~katra.claims.Severity`, so the name says the type.
        """
        return "severity" in self.record.model_fields


def _unit_issues(package: FrameworkPackage) -> list[str]:
    """Each unit sits in a declared lane and inside a unit of the same table."""
    counts = Counter(unit.id for unit in package.units)
    issues: list[str] = []
    if repeated := sorted(unit for unit, count in counts.items() if count > 1):
        issues.append(f"units repeat {', '.join(repeated)}")
    if stray := sorted({unit.lane for unit in package.units} - set(package.lanes)):
        issues.append(f"units name undeclared lanes: {', '.join(stray)}")
    if orphans := sorted(
        {unit.inside for unit in package.units if unit.inside is not None}
        - counts.keys()
    ):
        issues.append(f"units sit inside no unit of the table: {', '.join(orphans)}")
    return issues


def _category_issues(table: ElementCategories | None) -> list[str]:
    """The table covers each known element type and no other key, and each
    type names only declared, distinct letters."""
    if table is None:
        return []
    letters = Counter(category.letter for category in table.categories)
    issues: list[str] = []
    if repeated := sorted(letter for letter, count in letters.items() if count > 1):
        issues.append(f"categories repeat {', '.join(repeated)}")
    types = set(get_args(KnownElementType))
    if missing := sorted(types - table.by_type.keys()):
        issues.append(f"no categories for the types {', '.join(missing)}")
    if extra := sorted(table.by_type.keys() - types):
        issues.append(
            f"categories for keys that are not a known type: {', '.join(extra)}"
        )
    for element_type, row in table.by_type.items():
        named = [*row.letters, *row.conditional]
        if stray := sorted(set(named) - letters.keys()):
            issues.append(f"{element_type} names undeclared letters {', '.join(stray)}")
        if len(named) != len(set(named)):
            issues.append(f"{element_type} names a letter twice")
    return issues


@dataclass(frozen=True)
class FrameworkSchemas:
    """The five shapes one framework's *model calls* speak in.

    Beside :class:`FrameworkPackage` rather than inside it, and the split is the
    package contract's own: a package member says what this framework judges
    and what selects its text, which is what the deployment gate can check and
    what a maintainer edits. These five are the wire between the graph and a
    provider — the types an ``output_schema`` compiles to and the types a node's
    emission validates as — and none of them is a declaration about the
    framework's method.

    Registering a package fills both tables in one edit, exactly as the vendor
    registry is one table edit and an import.

    ``proposals`` / ``rulings``
        The wrappers a lane agent and a critic emit, narrowing
        :class:`~katra.claims.ProposalBatch` and
        :class:`~katra.claims.RulingBatch` to this framework's own
        element types. Each package names its own ``rulings`` class, because the
        class holds the question kinds of the package. The graph never names the
        field inside; it unwraps
        ``claims``, which is neutral because the prompt that asks for it is
        shared.
    ``ruled_record``
        What a draft becomes once its ruling is merged on: the package's own
        :class:`~katra.claims.RuledClaim`. The draft side is the
        package's ``record`` member, because that is what the gate checks and
        what the resolver builds; this is the shape the report carries.
        ``rulings`` names it, so one class states which record a ruling
        makes.
    ``block``
        The :class:`~katra.claims.FrameworkAnalysis` subclass this
        framework's output validates as, narrowing the claim arrays and the
        summary. The envelope dispatches on ``framework`` to read the right one
        back.
    ``key_field``
        The one field of ``proposals``' element type that is the **ID key** —
        STRIDE's ``sequence``, which code writes from a draft's place in its
        lane, and a requirement-shaped framework's requirement, which the agent
        writes. Named rather than derived because ``id`` has no shared grammar:
        the neutral resolver reads this field, hands it to the package's own
        :class:`IdRule`, and composes an ID no agent spelled.
    ``lane_proposals``
        The ``proposals`` shape one lane's node asks its provider for. A
        framework whose ID key is a catalog unit narrows the key to the lane's
        own units (#2370), so a lane picks a unit rather than composing one; a
        framework whose key code writes asks every lane for ``proposals``.
        Each lane's shape validates what ``proposals`` validates, so a stored
        batch reads back as ``proposals``.
    """

    proposals: type[ProposalBatch]
    rulings: type[RulingBatch]
    block: type[FrameworkAnalysis]
    key_field: str
    lane_proposals: Callable[[str], type[ProposalBatch]]

    @property
    def ruled_record(self) -> type[RuledClaim]:
        """The record that a ruling of :attr:`rulings` makes of its draft."""
        return self.rulings.ruled_record


def lane_of(claim: Claim) -> str | None:
    """The lane a claim was reached in, read from the field its package stamps.

    ``None`` for a package whose claims carry no lane field. A reference record
    carries its lane in the same declared field, which
    ``evals/verify_corpus.py`` reads. The scorer keys a claim's identity by its
    lane too, and the corpus records one action at one place in two lanes as two
    findings, so a check that ignored the lane deleted what the reference set
    counts.
    """
    field = PACKAGES[claim.framework].id_rule.lane_field
    return getattr(claim, field) if field else None


def _asvs_package() -> FrameworkPackage:
    # Imported inside the function for the reason the STRIDE one is: this module
    # is the contract, and the packages that implement it pull in rules, records
    # and — for ASVS — a 345-requirement catalog.
    from katra.frameworks.asvs import ASVS

    return ASVS


def _asvs_schemas() -> FrameworkSchemas:
    from katra.frameworks.asvs.record import (
        AsvsAnalysis,
        RequirementProposals,
        RequirementRulings,
        lane_proposals,
    )

    return FrameworkSchemas(
        proposals=RequirementProposals,
        rulings=RequirementRulings,
        block=AsvsAnalysis,
        key_field="requirement",
        lane_proposals=lane_proposals,
    )


def _stride_package() -> FrameworkPackage:
    # Imported inside the function so this module can be imported for the
    # contract alone -- the STRIDE package pulls in its rules, which pull in the
    # structural query layer.
    from katra.frameworks.stride import STRIDE

    return STRIDE


def _stride_schemas() -> FrameworkSchemas:
    from katra.frameworks.stride.record import (
        StrideAnalysis,
        ThreatProposals,
        ThreatRulings,
    )

    return FrameworkSchemas(
        proposals=ThreatProposals,
        rulings=ThreatRulings,
        block=StrideAnalysis,
        key_field="sequence",
        lane_proposals=lambda lane: ThreatProposals,
    )


#: What this repo carries, keyed by the name it is spelled with. A table, and a
#: table alone: registering a package is an import and an entry here.
PACKAGES: Mapping[FrameworkName, FrameworkPackage] = MappingProxyType(
    {"asvs": _asvs_package(), "stride": _stride_package()}
)

#: The model-facing shapes, keyed the same way and filled in the same edit. See
#: :class:`FrameworkSchemas` for why these sit beside the package rather than on
#: it.
SCHEMAS: Mapping[FrameworkName, FrameworkSchemas] = MappingProxyType(
    {"asvs": _asvs_schemas(), "stride": _stride_schemas()}
)


def _reads_predicate(package: FrameworkPackage, predicate: str) -> bool:
    """Whether ``package`` reads ``predicate``: its :data:`ReadClass` is not
    ``unused``.

    A predicate that projects into an attribute has no class, and each package
    reads it, because each one reads the **System Model**.
    """
    return package.predicate_classes.get(predicate) != "unused"


def question_kinds_of(package: FrameworkPackage) -> tuple[QuestionKindName, ...]:
    """Each question kind with a part that ``package`` reads (ADR 0182, rule 8)."""
    return tuple(
        name
        for name, kind in QUESTION_KINDS.items()
        if any(_reads_predicate(package, predicate) for _, predicate in kind.parts)
    )


for _name, _schemas in SCHEMAS.items():
    _schemas.rulings.question_kinds = question_kinds_of(PACKAGES[_name])


#: The licence governing each package's *text*, as an SPDX identifier, keyed the
#: same way and filled in the same edit.
#:
#: A package that reproduces a published catalog inherits that catalog's licence,
#: whatever the repo's own licence says; a package whose text is written here
#: carries the repo licence. That is a property of the package rather than a fact
#: about any one framework, so it answers for packages nobody has written yet: an
#: author who copies requirement sentences out of a standard must say so here,
#: and ``tests/test_framework_neutrality.py`` fails until the entry exists and
#: ``NOTICE`` names it.
#:
#: This is a table for the reason every other framework table is one. A default
#: of ``"Apache-2.0"`` would be silently right for STRIDE and silently wrong for
#: the next package that quotes a standard, and nothing would raise.
# test-only: the licence of the text of each package, which the licence lints hold
CONTENT_LICENSE: Mapping[FrameworkName, str] = MappingProxyType(
    {"asvs": "CC-BY-SA-4.0", "stride": "Apache-2.0"}
)


def block_type_for(name: object) -> type[FrameworkAnalysis] | None:
    """The analysis block type this framework's output validates as.

    ``None`` for a name no registered package carries, which is what lets the
    envelope fall back to the neutral base rather than raise on a payload
    written by a build that carried a framework this one does not. The parameter
    is ``object`` rather than :data:`FrameworkName` for the same reason: the
    callers are the two validators, which are reading a name off an unvalidated
    payload and asking exactly this question about it.
    """
    for registered, schemas in SCHEMAS.items():
        if registered == name:
            return schemas.block
    return None


def option_fields(
    block: type[FrameworkAnalysis], options: Mapping[str, Any]
) -> dict[str, Any]:
    """The job's options that ``block`` declares as fields, by name.

    **The one rule that stamps an option on a block.** A field named after an
    option gets that option's value, so ASVS records the level it ruled at. A
    block that declares no such field gets nothing. The pipeline and the stub
    runner both build a block through it.
    """
    return {
        field: value for field, value in options.items() if field in block.model_fields
    }


def schemas_for(name: FrameworkName) -> FrameworkSchemas:
    """The model-facing shapes registered under this name.

    A ``KeyError`` here is a defect for the reason :func:`package_for` gives:
    both tables are filled in one edit, and every name that reaches the graph
    has already passed :func:`validate_packages`.
    """
    return SCHEMAS[name]


def package_for(name: FrameworkName) -> FrameworkPackage:
    """The package registered under this name.

    A ``KeyError`` here is a defect rather than a configuration problem: an
    unknown name is refused on the input ladder, before a job record exists, and
    a name in ``config/frameworks.toml`` that this repo does not carry is
    refused by :func:`validate_package` before anything binds.
    """
    return PACKAGES[name]


def framework_display_name(framework: str) -> str:
    """The name a page shows for ``framework``: its package's display name, or
    the name itself where this build carries no such package, such as in a
    stored row that names a framework this build does not carry."""
    if framework not in PACKAGES:
        return framework
    return PACKAGES[cast(FrameworkName, framework)].display_name


#: A framework name: a :data:`FrameworkName`, or the ``str`` of a stored row.
_Name = TypeVar("_Name", bound=str)


def framework_names(frameworks: Iterable[_Name]) -> dict[_Name, str]:
    """Each of ``frameworks`` against the name a page shows for it, from
    :func:`framework_display_name`."""
    return {framework: framework_display_name(framework) for framework in frameworks}


def check_unit(framework: str, unit_id: str) -> None:
    """Refuse a Control row whose framework or unit this build does not carry.

    A ``ValueError``, so a Pydantic validator that calls it reports the
    refusal as a validation error.
    """
    if framework not in PACKAGES:
        raise ValueError(
            f"framework {framework!r} is not one this build carries;"
            f" it carries {sorted(PACKAGES)}"
        )
    package = PACKAGES[cast(FrameworkName, framework)]
    if unit_id not in {unit.id for unit in package.units}:
        raise ValueError(f"unit {unit_id!r} is not a unit of framework {framework!r}")


def option_choices(name: FrameworkName) -> Mapping[str, tuple[Any, ...]]:
    """The choices of each option that the package of ``name`` declares, by the
    field of the option. **The one reader of the choices of an option**, which
    ``ONE_READERS`` of ``tests/test_one_reader_lints.py`` holds. The form of a
    new analysis and the start of a **Linked Job** offer them, a **Framework
    View** covers them, and ``evals.bench.deterministic`` runs the first ones.

    Raises :class:`FrameworkPackageError` for an option that is not a closed
    set of choices, because none of them can list its values.
    """
    choices = {
        field: get_args(spec.annotation)
        for field, spec in package_for(name).options.model_fields.items()
    }
    for field, values in choices.items():
        if not values:
            raise FrameworkPackageError(
                f"framework {name!r} declares option {field!r}, which is not a"
                " closed set of choices"
            )
    return choices


def reads_capabilities(selection: Iterable[FrameworkName]) -> bool:
    """Whether a package in ``selection`` applies by a rule over **Capabilities**.

    **The one reader of that question.** It reads each record's
    :meth:`~katra.claims.Claim.capability_keys`, which a package
    derives from its own rule table. A package whose rules name no capability
    reads none, so a pass that states capabilities serves it nothing.
    """
    return any(PACKAGES[name].record.capability_keys() for name in selection)


def readers_of_predicates() -> Mapping[str, frozenset[FrameworkName]]:
    """Each predicate with no graph field, and the packages that read it."""
    return MappingProxyType(
        {
            predicate: frozenset(
                name
                for name, package in PACKAGES.items()
                if _reads_predicate(package, predicate)
            )
            for predicate in sorted(unprojected_predicates())
        }
    )


@dataclass(frozen=True)
class Vocabulary:
    """The active vocabulary of a job: what its packages read (ADR 0182, rule 4)."""

    #: Each predicate that projects into an attribute, and each other predicate
    #: that a selected package reads.
    predicates: frozenset[str]
    #: Each Capability key that a selected package reads. Only the capability
    #: reader reads this set: code writes a closed field's Capability in each job
    #: (:func:`~katra.field_capabilities.with_field_capabilities`), so the check
    #: of a model reads the installed keys.
    capabilities: frozenset[str]


def vocabulary(selection: Iterable[FrameworkName]) -> Vocabulary:
    """The active vocabulary of a job that selects ``selection``."""
    selected = frozenset(selection)
    read = {name for name, by in readers_of_predicates().items() if by & selected}
    return Vocabulary(
        predicates=frozenset(projection_fields()) | read,
        capabilities=frozenset(
            key for key, by in readers_of_capabilities().items() if by & selected
        ),
    )


def readers_of_capabilities() -> Mapping[CapabilityKey, frozenset[FrameworkName]]:
    """Each **Capability** key, and the packages that read it.

    A package reads each key of its record's
    :meth:`~katra.claims.Claim.capability_keys`, and each parent of one.
    """
    read = {
        name: {
            found
            for key in package.record.capability_keys()
            for found in (key, *lineage(key))
        }
        for name, package in PACKAGES.items()
    }
    return MappingProxyType(
        {
            key: frozenset(name for name, keys in read.items() if key in keys)
            for key in CAPABILITIES
        }
    )


def _target_batches(package: FrameworkPackage) -> TargetBatches | None:
    """The target batches of ``package``, or ``None`` where it has none.

    The one reader of :attr:`FrameworkPackage.target_batches`: each other site
    asks :func:`lane_calls`, :func:`target_batches` or
    :func:`target_batch_sizes`.
    """
    return package.target_batches


def lane_calls(package: FrameworkPackage) -> int:
    """The most calls that one lane of ``package`` makes in one job."""
    batches = _target_batches(package)
    return batches.most_calls if batches else 1


def target_batches(
    package: FrameworkPackage, graph: SystemGraph, lane: str
) -> list[tuple[str, ...]]:
    """The target batches of ``lane`` in the typed graph ``graph``, or none
    where ``package`` cuts no lane."""
    batches = _target_batches(package)
    return batches.batches(graph, lane) if batches else []


def target_batch_sizes() -> dict[FrameworkName, int]:
    """The target batch size of each package in :data:`PACKAGES` that cuts its
    lanes."""
    return {
        name: batches.size
        for name, package in PACKAGES.items()
        if (batches := _target_batches(package))
    }


def widest_fan_out() -> int:
    """Lane agents one job runs in parallel when it names every carried framework.

    This is also the most lane calls and batch calls, together, that one job has
    in flight at once (:func:`katra.batch_calls.job_places`). It is not the
    number of requests that the lanes send: a lane with target batches makes
    one call for each (:func:`target_batches`), so the lanes can send more.
    ``max_active_jobs`` in ``config/resilience.toml`` is sized against this number.

    Derived from ``PACKAGES``, because a written count goes stale
    ([#199](https://github.com/mstarks01/katra/issues/199)). A package
    registered tomorrow moves it with no edit anywhere.

    Every framework, not the widest single one, because a job may name them all
    and the ceiling has to hold for the job a caller is allowed to submit.
    """
    return sum(len(package.lanes) for package in PACKAGES.values())


def selectable_without_options(
    names: Sequence[FrameworkName],
) -> tuple[FrameworkName, ...]:
    """Those of ``names`` a caller with nobody to ask can select, in order.

    **A package whose options carry a required field is left out.** No package
    field carries a default, so there is no value to fall back on and no honest
    way to invent one: an ASVS level is a choice an organization makes, and a
    caller that supplied one on the operator's behalf would put a decision in the
    report that nobody made.

    One caller asks this, and it is unattended by construction: the **Provider
    Smoke** run, which asks whether the application works here and has nobody
    to put the question to. It states what it left out rather than hiding it.

    An attended caller has somebody to ask, so it asks rather than calling this:
    the first-run app offers every carried framework and a control for each
    required option, and refuses a submission that leaves one out.
    """
    return tuple(
        name
        for name in names
        if not any(
            field.is_required()
            for field in PACKAGES[name].options.model_fields.values()
        )
    )


def run_precondition(
    package: FrameworkPackage, graph: SystemGraph
) -> PreconditionResult:
    """One package's precondition over the typed graph of one **Valid System
    Model**, checked.

    **The check cannot run at declaration time.** A precondition reads the
    typed graph of a model, so nothing knows what it returns until a model
    exists; :func:`validate_package` checks only that the member is callable.
    Probing it at construction with a synthetic model would run package code at
    startup and prove nothing about a real input.

    So this validates what it receives, and fails closed both ways. An
    unrecognised return names the package and the value it gave. An exception out
    of package code is wrapped, because an unwrapped one says nothing about whose
    code it came from.

    The drawback: this runs after extraction, so a defective package wastes one
    paid extraction. That is the right side to be wrong on — the check exists
    for a build defect that should never reach a deployment, and the alternative
    loses a framework's whole output quietly.

    Every caller runs it through here: the graph's run-time gate, and the eval
    corpus verifier that checks a case's declaration against the predicate.
    """
    try:
        result = package.precondition(graph)
    except Exception as exc:
        raise PreconditionError(
            f"framework package {package.name!r} precondition raised {exc!r}"
        ) from exc
    if result not in PRECONDITION_RESULTS:
        raise PreconditionError(
            f"framework package {package.name!r} precondition returned {result!r},"
            f" which is not one of {list(PRECONDITION_RESULTS)}"
        )
    return result


def validate_package(package: FrameworkPackage, root: Path) -> MarkdownLoader:
    """Refuse an ill-formed package, before any model call, and give its texts.

    The loader holds the texts whose characters, brackets and headings the gate
    checked. A graph takes its package texts from here, so a file that changes
    after the start meets the gate too.

    Three families of checks, run for every name a **Deployment** carries.
    Family A is the declaration — including that this package's entry in
    :data:`SCHEMAS` describes the record it declares — family B is what must
    exist on disk, and family C is whether this deployment can actually run it —
    that last one needs the tier config and so is checked by the caller, which
    holds it.

    **Why this is not only a CI lint.** A deployment redirects
    ``KATRA_FRAMEWORKS_DIR``, so a lint over this repo's tree says nothing
    about that install. The lints stay, because a pull request is a cheaper
    place to learn than a deploy — and the split is that *the gate checks what
    the code reads, CI checks what the budget allows*: heading order is a
    correctness rule and is here, while token caps are budgets and stay in CI.

    **A package text is untrusted.** So the gate also states what each Markdown
    file may hold: its size, its characters and its curly brackets.
    """
    issues = _declaration_issues(package)
    loader = None
    if not root.is_dir():
        issues.append(f"the package text root {root} does not exist")
    elif faults := _file_issues(root):
        issues += faults
    else:
        try:
            loader = MarkdownLoader(root)
        except MarkdownFormatError as exc:
            issues.append(str(exc))
        else:
            issues += _disk_issues(package, root, loader)
    if issues or loader is None:
        raise FrameworkPackageError(
            f"framework package {package.name!r} is not well-formed: "
            + "; ".join(issues)
        )
    # A rule that cannot run raises its own fault here, before any model call.
    generate_candidates(empty_graph(), package.lanes, package.rules)
    return loader


def _declaration_issues(package: FrameworkPackage) -> list[str]:
    """Family A: the declaration is well-formed, on its own terms."""
    issues: list[str] = []
    if not package.version.strip():
        issues.append("version is empty")
    if not package.lanes:
        issues.append("lanes is empty")
    if not package.bands:
        issues.append("bands is empty; a package that grades nothing declares one")
    if len(set(package.bands)) != len(package.bands):
        issues.append(f"bands names a band twice: {package.bands!r}")
    duplicates = sorted(
        {lane for lane in package.lanes if package.lanes.count(lane) > 1}
    )
    if duplicates:
        issues.append(f"lanes repeats {', '.join(duplicates)}")
    malformed = sorted(lane for lane in package.lanes if not is_lane_slug(lane))
    if malformed:
        issues.append(f"lanes are not slugs: {', '.join(map(repr, malformed))}")

    declared = set(package.lanes)
    # A rule's lane is a plain string, so this check is what makes a mis-filed
    # rule fail.
    stray = sorted({rule.lane for rule in package.rules} - declared)
    if stray:
        issues.append(f"rules name undeclared lanes: {', '.join(stray)}")
    missing_prefix = sorted(declared - set(package.id_rule.prefix))
    if missing_prefix:
        issues.append(f"id_prefix omits lanes: {', '.join(missing_prefix)}")

    if not issubclass(package.record, Claim):
        issues.append(f"record {package.record.__name__} does not subclass Claim")
    # The readers of a graded claim find ``severity`` by name and read its
    # likelihood, impact and level, so the name is a claim about the type.
    severity = package.record.model_fields.get("severity")
    if severity is not None and not (
        isinstance(severity.annotation, type)
        and issubclass(severity.annotation, Severity)
    ):
        issues.append(
            f"record {package.record.__name__} declares severity as"
            f" {severity.annotation!r}, which is not a Severity; every reader"
            " of a graded claim reads its likelihood, impact and level"
        )
    # The narrow half of the precondition's two checks, and the value is stated
    # rather than oversold: the member is typed and mypy covers the
    # construction. It earns its place on the gate's own terms — the gate
    # re-checks ``record`` with ``issubclass`` under the same reasoning, because
    # its job is to refuse an ill-formed package before any model call rather
    # than to trust the type checker. What the member *returns* cannot be
    # checked here at all; :func:`run_precondition` says why.
    if not callable(package.precondition):
        issues.append(
            f"precondition is {package.precondition!r}, which is not callable,"
            " so nothing can ask this framework whether it applies"
        )
    if not callable(package.precondition_facts):
        issues.append(
            f"precondition_facts is {package.precondition_facts!r}, which is not"
            " callable, so a paused job cannot ask what decides this framework"
        )
    lane_field = package.id_rule.lane_field
    if lane_field and lane_field not in package.record.model_fields:
        issues.append(
            f"id_rule stamps the lane into {lane_field!r}, which"
            f" {package.record.__name__} does not declare"
        )
    defaulted = sorted(
        name
        for name, field in package.options.model_fields.items()
        if not field.is_required()
    )
    if defaulted:
        issues.append(
            f"options fields carry defaults: {', '.join(defaulted)};"
            " a package field with a default makes one submission mean two"
            " things on two installs"
        )

    issues += _id_format_issues(package)
    issues += _knowledge_issues(package)
    issues += _predicate_reader_issues(package)
    issues += _schema_issues(package)
    return issues


def _batch_element(batch: type[BaseModel]) -> type[BaseModel] | None:
    """The element type inside a proposal or ruling wrapper, or ``None``.

    The wrapper's single ``claims`` field is declared ``list[<element>]``, so the
    element is the annotation's one argument. ``None`` where it is not shaped
    that way at all, which is a finding rather than something to guess through.
    """
    field = batch.model_fields.get("claims")
    if field is None:
        return None
    args = get_args(field.annotation)
    if len(args) != 1 or not isinstance(args[0], type):
        return None
    return args[0] if issubclass(args[0], BaseModel) else None


@cache
def agent_writes_key(framework: FrameworkName) -> bool:
    """Whether a lane agent is asked for its framework's ID key.

    Read from the JSON schema the provider compiles: a key the schema does not
    offer is code's to write, as STRIDE's ``sequence`` is. A value an agent
    put there anyway names nothing, so a reader of an agent's raw entry reads
    the key only where this is true.
    """
    schemas = SCHEMAS[framework]
    proposal = _batch_element(schemas.proposals)
    return (
        proposal is not None
        and schemas.key_field in proposal.model_json_schema()["properties"]
    )


def _schema_issues(package: FrameworkPackage) -> list[str]:
    """The registration's two halves agree with each other.

    :data:`PACKAGES` and :data:`SCHEMAS` are filled in one edit, and this is what
    holds that true: a package registered without its shapes, or with shapes
    describing a different record, would fail at the first model call with a
    ``KeyError`` naming nothing a maintainer could act on.

    The ``key_field`` rules are the interesting pair, and they are the resolver's
    own contract read back. It must be a field of the proposal, which the agent
    writes or, for a key code numbers, the batch writes; it must not be a field
    the *claim* carries, because the service
    composes the ID from it and a record spelling the key too would give an agent
    a second place to put a value the service already holds.
    """
    schemas = SCHEMAS.get(package.name)
    if schemas is None:
        return [
            (
                "no schemas are registered for this package; PACKAGES and"
                " SCHEMAS are filled in one edit"
            )
        ]

    issues: list[str] = []
    proposal = _batch_element(schemas.proposals)
    if proposal is None:
        issues.append(
            f"{schemas.proposals.__name__} does not declare claims as a list of"
            " one proposal type"
        )
    elif schemas.key_field not in proposal.model_fields:
        issues.append(
            f"key_field {schemas.key_field!r} is not a field of"
            f" {proposal.__name__}, so no proposal carries it"
        )
    if schemas.key_field in package.record.model_fields:
        issues.append(
            f"key_field {schemas.key_field!r} is also a field of"
            f" {package.record.__name__}; the service composes the ID from the"
            " key, so a claim carrying it would restate what it was built from"
        )
    if _batch_element(schemas.rulings) is None:
        issues.append(
            f"{schemas.rulings.__name__} does not declare claims as a list of"
            " one ruling type"
        )
    if not issubclass(schemas.ruled_record, package.record):
        issues.append(
            f"ruled_record {schemas.ruled_record.__name__} does not subclass this"
            f" package's own record {package.record.__name__}"
        )
    if not issubclass(schemas.ruled_record, RuledClaim):
        issues.append(
            f"ruled_record {schemas.ruled_record.__name__} does not subclass"
            " RuledClaim, so it carries no verdict"
        )
    if not issubclass(schemas.block, FrameworkAnalysis):
        issues.append(
            f"block {schemas.block.__name__} does not subclass FrameworkAnalysis"
        )
    return issues


def _id_format_issues(package: FrameworkPackage) -> list[str]:
    """The ID template renders with specimen values and yields something."""
    for lane in package.lanes:
        if lane not in package.id_rule.prefix:
            continue  # already reported
        try:
            rendered = package.compose_id(lane, 1)
        except (KeyError, IndexError, ValueError) as exc:
            return [
                f"id_rule template {package.id_rule.template!r} does not render: {exc}"
            ]
        if not rendered:
            return [
                (
                    f"id_rule template {package.id_rule.template!r} renders"
                    f" empty for lane {lane!r}"
                )
            ]
    return []


def _knowledge_issues(package: FrameworkPackage) -> list[str]:
    """Every rule the corpus tables name is a rule this package declares."""
    known = {rule.rule_id for rule in package.rules}
    unknown = sorted(package.knowledge.rule_ids() - known)
    if unknown:
        return [
            "knowledge tables name rules this package does not declare: "
            + ", ".join(unknown)
        ]
    return []


def _predicate_reader_issues(package: FrameworkPackage) -> list[str]:
    """Every predicate with no graph field has a class, and every named rule exists."""
    issues: list[str] = []
    classed = set(package.predicate_classes)
    expected = unprojected_predicates()
    if missing := sorted(expected - classed):
        issues.append(
            "predicate_classes omits predicates with no graph field: "
            + ", ".join(missing)
        )
    if extra := sorted(classed - expected):
        issues.append(
            "predicate_classes classes predicates that are projected or not"
            " registered: " + ", ".join(extra)
        )
    unknown_classes = sorted(
        predicate
        for predicate, read in package.predicate_classes.items()
        if read not in READ_CLASSES
    )
    if unknown_classes:
        issues.append(
            "predicate_classes gives a value that is not a read class for: "
            + ", ".join(unknown_classes)
        )
    if extra := sorted(set(package.predicate_readers) - expected):
        issues.append(
            "predicate_readers names predicates that are projected or not"
            " registered: " + ", ".join(extra)
        )
    known = {rule.rule_id for rule in package.rules}
    unknown = sorted(
        reader for reader in package.predicate_readers.values() if reader not in known
    )
    if unknown:
        issues.append(
            "predicate_readers names rules this package does not declare: "
            + ", ".join(unknown)
        )
    return issues


def _readable(loader: MarkdownLoader, root: Path, path: Path) -> bool:
    """The loader's question, asked by the gate that runs before it.

    It asks :meth:`MarkdownLoader.readable` itself, so startup and the first
    job agree. `is_file()` follows a symlink out of the package root, which the
    loader refuses; a containment check passes a file under a directory
    symlink, which the loader's walk never reads. One rule, and the loader
    owns it.

    **The loader's root is the package's text root.** `path.parent` would make
    this gate stricter than the loader: a lane skill symlinked to another file
    inside the same package resolves outside its own directory but inside the
    root, so `load` accepts it. The name is read relative to ``root`` as given,
    because the loader holds its root resolved.
    """
    if not path.is_relative_to(root):
        return False
    return loader.readable(path.relative_to(root).as_posix().removesuffix(".md"))


def _disk_issues(
    package: FrameworkPackage, root: Path, loader: MarkdownLoader
) -> list[str]:
    """Family B: every declared thing exists under this package's text root, and
    each text holds only what a package text may hold."""
    issues: list[str] = []
    expected: set[Path] = set()
    for name in loader.names():
        issues += _text_issues(f"{name}.md", loader.load(name))

    for lane in package.lanes:
        for doc in (LANE_SKILL_DOC, LANE_EXEMPLARS_DOC):
            path = root / "lanes" / lane / f"{doc}.md"
            expected.add(path)
            if not _readable(loader, root, path):
                issues.append(f"lane {lane!r} has no {doc}.md")
            elif doc == LANE_SKILL_DOC:
                text = loader.load(f"lanes/{lane}/{LANE_SKILL_DOC}")
                issues += _heading_issues(lane, text)

    for doc in (CRITIC_DOC, DISCLAIMER_DOC, OUTPUT_DOC):
        path = root / f"{doc}.md"
        expected.add(path)
        if not _readable(loader, root, path):
            issues.append(f"the package carries no {doc}.md")
        elif doc == DISCLAIMER_DOC:
            text = loader.load(doc).strip()
            try:
                _DISCLAIMER.validate_python(text)
            except ValidationError:
                issues.append(
                    f"{doc}.md has {len(text)} characters, and a report does not"
                    " take that length"
                )

    rubric = root / f"{SEVERITY_RUBRIC_DOC}.md"
    if package.carries_severity():
        expected.add(rubric)
        if not _readable(loader, root, rubric):
            issues.append(
                "the record carries a severity field but the package carries no"
                f" {SEVERITY_RUBRIC_DOC}.md"
            )
    elif _readable(loader, root, rubric):
        issues.append(
            f"the package carries {SEVERITY_RUBRIC_DOC}.md but its record grades"
            " nothing, so nothing would read it"
        )

    closing = LANE_CLOSING_DOC.get(package.name)
    if closing:
        path = root / f"{closing}.md"
        expected.add(path)
        if not _readable(loader, root, path):
            issues.append(f"LANE_CLOSING_DOC names {closing}.md, which is not on disk")

    for entry in package.knowledge.documents():
        path = root / f"{entry}.md"
        expected.add(path)
        if not _readable(loader, root, path):
            issues.append(f"the knowledge tables name {entry}, which is not on disk")

    # Both directions: unread Markdown under a package root is either a
    # document nobody selected or a file someone meant to declare, and neither
    # should ship quietly.
    unread = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.md")
        if path not in expected
    )
    if unread:
        issues.append(f"unread Markdown under the package root: {unread}")
    return issues


def _file_issues(root: Path) -> list[str]:
    """What is wrong with the bytes of the Markdown files, before a loader reads
    a file whole and makes each line end a ``\\n``."""
    files = markdown_files(root)
    sizes = {name: path.stat().st_size for name, path in files.items()}
    issues = [
        f"{f'{name}.md'!r} has {size} bytes, and a file has at most {MAX_DOC_BYTES}"
        for name, size in sizes.items()
        if size > MAX_DOC_BYTES
    ]
    if (total := sum(sizes.values())) > MAX_PACKAGE_BYTES:
        issues.append(
            f"the Markdown of the package has {total} bytes, and a package has at"
            f" most {MAX_PACKAGE_BYTES}"
        )
    return issues or [
        f"{f'{name}.md'!r} holds a carriage return that ends no line"
        for name, path in files.items()
        if _LONE_CARRIAGE_RETURN.search(path.read_bytes())
    ]


def _text_issues(name: str, text: str) -> list[str]:
    """The first character and the first ``{`` that a package text may not hold.

    An issue gives the file and the line, and never the text.
    """
    issues = []
    for number, line in enumerate(text.split("\n"), 1):
        if fault := free_text_character_fault(line):
            issues.append(f"{name!r} line {number} {fault}")
            break
    if found := _NOT_A_JSON_OBJECT.search(text):
        number = text.count("\n", 0, found.start()) + 1
        issues.append(
            f"{name!r} line {number} holds a curly bracket that does not open a"
            " JSON object with a key; a package text names no session state"
        )
    return issues


def _heading_issues(lane: str, text: str) -> list[str]:
    """A lane skill carries the five fixed H2 headings, in order.

    A correctness rule rather than a style one: the critic's lane digest is
    extracted from ``## Scope``, so a lane whose headings drifted silently stops
    contributing to the digest its own framework's critic judges lanes against.
    :func:`~katra.markdown_loader.extract_section` reads that section for the
    digest, so the gate asks it here too.
    """
    doc = f"lane {lane!r} {LANE_SKILL_DOC}.md"
    try:
        headings = list(split_sections(text))[: len(LANE_SECTION_HEADINGS)]
        if headings != list(LANE_SECTION_HEADINGS):
            expected = list(LANE_SECTION_HEADINGS)
            return [f"{doc} does not start with the headings {expected!r} in order"]
        extract_section(text, "Scope")
    except MarkdownFormatError as exc:
        return [f"{doc}: {exc}"]
    return []


def validate_packages(
    names: Sequence[FrameworkName], root: Path, overrides: Sequence[str]
) -> None:
    """Every carried package: registered, well-formed, and runnable here.

    Check 1 of family A and the whole of family C, which need the carried set
    and the tier config's overrides rather than one package. An override must
    name a framework this install carries, and a lane override a lane the
    package declares. Called by
    :meth:`~katra.deployment.Deployment.from_env`.
    """
    unknown = [name for name in names if name not in PACKAGES]
    if unknown:
        raise FrameworkPackageError(
            f"config names frameworks this build does not carry: {unknown};"
            f" it carries {sorted(PACKAGES)}"
        )
    uncarried = sorted(
        key
        for key in overrides
        if (framework := framework_of_node(key)) is not None and framework not in names
    )
    if uncarried:
        raise FrameworkPackageError(
            f"model_tiers.toml overrides {uncarried}, but this install does not"
            f" carry the framework of each; it carries {list(names)}. Remove"
            " the override, or add the framework to frameworks.toml"
        )
    for name in names:
        package = PACKAGES[name]
        validate_package(package, root / name)
        declared = {lane_key(name, lane) for lane in package.lanes}
        stray = sorted(
            key
            for key in overrides
            if framework_of_lane_key(key) == name and key not in declared
        )
        if stray:
            raise FrameworkPackageError(
                f"model_tiers.toml overrides {stray}, but framework {name!r}"
                f" declares only the lanes {list(package.lanes)}"
            )
