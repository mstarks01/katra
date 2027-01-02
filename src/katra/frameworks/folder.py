"""What the folder of a framework holds as data, and the package it makes.

The folder ``frameworks/<name>/`` holds the Markdown texts of the framework and
these data files:

- ``framework.toml`` describes the framework: its finding kind and the values of the
  kind, its names, its version, its batch sizes, and the rules that select each
  **Reference Note** and **Worked Case**.
- ``lead_rules/`` holds its **Candidate** rules (:mod:`katra.rego_rules`).
- ``catalog.json``, ``applicability.json`` and ``questions.json`` hold a published
  catalog, the rule that says whether each requirement applies, and the question
  line of each one. A framework with no catalog has none of the three.

:func:`load_folder` reads them when the package loads, and :func:`packaged` joins
them with the code of the finding kind, which reads the claim record.

**A folder is untrusted**, also the folder of a framework that katra ships (ADR
0187). Each file has a closed schema. Each name is a slug, each text is one line of
printable characters, and each list has a limit. The Markdown texts pass through
:func:`~katra.frameworks.validate_package`.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property, partial
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, Literal, NamedTuple, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    create_model,
    model_validator,
)

from katra.actions import ACTION_VERBS, ActionVerb
from katra.assertions import PredicateName
from katra.bands import Band
from katra.capabilities import (
    CapabilityFact,
    Decision,
    evaluate,
    expression_issues,
    expression_keys,
    resolve,
)
from katra.characters import free_text_character_fault, quotable, visible
from katra.claims import Claim, FrameworkName
from katra.config_files import validation_problems
from katra.frameworks import (
    ElementCategories,
    FrameworkPackage,
    FrameworkPackageError,
    IdRule,
    KnowledgeTables,
    ReadClass,
    TargetBatches,
    ThreatCategory,
    TypeCategories,
    Unit,
    unprojected_predicates,
)
from katra.graph_api import SystemGraph, graph_element_nodes
from katra.install_paths import DEFAULT_FRAMEWORKS_DIR
from katra.parsing import Sha256Hex
from katra.question_lines import QuestionLine
from katra.readings import KnownElementType
from katra.rego_rules import LeadRules, Slug, TextLine, load_rules, read_data_file
from katra.sources import text_digest

__all__ = [
    "Catalog",
    "Chapter",
    "Closed",
    "Folder",
    "Requirement",
    "RequirementLevel",
    "Version",
    "built",
    "load_folder",
    "packaged",
    "read_part",
]

#: The most lanes of a framework. A lane is one call of a model or more in each job.
MAX_LANES = 20
#: The longest lane of a threat framework. Such a lane is the unit of a row of a
#: Control, and the reason of a rejection by lane names each lane of a verb.
MAX_LANE_CHARS = 32
#: The most bytes of each file of a catalog, and the most requirements.
MAX_CATALOG_BYTES = 262_144
MAX_REQUIREMENTS = 1_000
#: The most characters of an applicability rule as Python writes it.
MAX_EXPRESSION_CHARS = 500

#: The files of a catalog, which a framework has together or not at all.
_CATALOG_FILES = ("catalog.json", "applicability.json", "questions.json")

#: A type of element or the data flow, as its ID spells it.
TargetType = Literal["entity", "process", "store", "flow"]
#: The type of each element that the reading editor shows squares for.
_EDITOR_TYPES: Mapping[KnownElementType, TargetType] = MappingProxyType(
    {"external_entity": "entity", "process": "process", "data_store": "store"}
)

#: What a framework finds: a requirement of a catalog that applies, or a threat.
#: katra holds the record, the answer schemas and the checks of each kind.
FindingKind = Literal["requirement", "threat"]

#: A level of a requirement: 1 is the first layer of defence.
RequirementLevel = Literal[1, 2, 3]


def _printable(text: str) -> str:
    """``text`` where it is not blank and each character is printable. The text can
    hold an address."""
    if not text.strip():
        raise ValueError("a text is blank")
    if fault := free_text_character_fault(text):
        raise ValueError(f"a text {fault}")
    return text


def _whole(value: Any) -> Any:
    """``value`` where it is a whole number. ``True`` and ``1.0`` are equal to 1, so
    the check of a literal admits them."""
    if type(value) is not int:
        raise ValueError("the value is not a whole number")
    return value


def _expression(value: Any) -> Any:
    """``value`` where it is an applicability rule."""
    if len(str(value)) > MAX_EXPRESSION_CHARS:
        raise ValueError(f"the rule has more than {MAX_EXPRESSION_CHARS} characters")
    if issues := expression_issues(value):
        raise ValueError("; ".join(issues))
    return value


def _question(line: QuestionLine) -> QuestionLine:
    """``line`` where it fits its scope and an answer can quote it."""
    TypeAdapter(Reviewer).validate_python(line.reviewed_by)
    worded = line.worded()
    if fault := line.shape_fault():
        raise ValueError(fault)
    TypeAdapter(TextLine).validate_python(worded)
    if not quotable(worded):
        raise ValueError("the line holds a line break or a double quote")
    return line


#: A version goes into the template of a claim ID, so it holds no curly bracket.
Version = Annotated[str, Field(pattern=r"^[0-9A-Za-z][0-9A-Za-z.]{0,19}$")]
RequirementId = Annotated[str, Field(pattern=r"^V[0-9]{1,2}(\.[0-9]{1,2}){2}$")]
Reviewer = Annotated[str, Field(pattern=r"^[0-9A-Za-z-]{1,39}$")] | None
RuleIds = Annotated[tuple[Slug, ...], Field(min_length=1, max_length=100)]
Documents = Annotated[dict[Slug, RuleIds], Field(max_length=100)]
BatchSize = Annotated[int, Field(ge=5, le=200)]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LaneRow(Closed):
    """One lane: the prefix of its claim IDs, and the types that it analyzes."""

    prefix: Annotated[str, Field(pattern=r"^[A-Z]{1,3}$")]
    targets: Annotated[frozenset[TargetType], Field(min_length=1)]


class ElementRow(Closed):
    """What the reading editor says under the squares of an element of one type.
    ``conditional`` names each lane that applies only in the case that ``hint``
    states."""

    hint: TextLine
    conditional: frozenset[Slug] = frozenset()


class CatalogRow(Closed):
    """The reviewed bytes of ``catalog.json``, what each requirement with an
    unconditional row applies to, and each requirement that asks for a document."""

    sha256: Sha256Hex
    subject: Annotated[TextLine, Field(max_length=80)]
    documents: frozenset[RequirementId]


class FrameworkFile(Closed):
    """``framework.toml``. A framework of the kind ``requirement`` has a catalog with
    one lane for each chapter. A framework of the kind ``threat`` names its lanes here,
    and the lanes that each verb may be filed in."""

    kind: FindingKind
    display_name: Annotated[TextLine, Field(max_length=40)]
    version: Version
    license: Annotated[str, Field(pattern=r"^[0-9A-Za-z.+-]{1,40}$")]
    unit_text_credit: (
        Annotated[str, Field(max_length=200), AfterValidator(_printable)] | None
    ) = None
    candidate_rules_version: Annotated[int, Field(ge=1, le=10_000)]
    critic_batch_size: BatchSize
    target_batch_size: BatchSize | None = None
    lane_closing: bool
    evidence: frozenset[PredicateName]
    unused: frozenset[PredicateName]
    lanes: Annotated[
        dict[Annotated[Slug, Field(max_length=MAX_LANE_CHARS)], LaneRow],
        Field(max_length=MAX_LANES),
    ] = {}
    lanes_of_verb: dict[
        ActionVerb, Annotated[tuple[Slug, ...], Field(min_length=1)]
    ] = {}
    elements: dict[TargetType, ElementRow] = {}
    notes: Documents
    cases: Documents
    catalog: CatalogRow | None = None

    @model_validator(mode="after")
    def _agrees(self) -> Self:
        if bool(self.lanes) == bool(self.catalog):
            raise ValueError("the lanes come from `lanes` or from a catalog")
        if (self.kind == "requirement") != bool(self.catalog):
            raise ValueError("the kind `requirement` has a catalog, and no other kind")
        if self.lanes_of_verb.keys() != (ACTION_VERBS if self.lanes else set()):
            raise ValueError("`lanes_of_verb` names each verb of a threat framework")
        filed = self.lanes_of_verb.values()
        if {lane for row in filed for lane in row} != self.lanes.keys():
            raise ValueError("`lanes_of_verb` names each lane, and no other name")
        if any(len(set(row)) < len(row) for row in filed):
            raise ValueError("`lanes_of_verb` names a lane two times for one verb")
        if self.catalog and (self.target_batch_size or self.elements):
            raise ValueError("a lane of a catalog has no types of elements")
        if self.elements and self.elements.keys() != set(_EDITOR_TYPES.values()):
            raise ValueError(
                "`elements` names each type that the editor shows, or none"
            )
        prefixes = [row.prefix for row in self.lanes.values()]
        if len(set(prefixes)) < len(prefixes):
            raise ValueError("two lanes have one prefix")
        if (
            stray := {
                lane for row in self.elements.values() for lane in row.conditional
            }
            - self.lanes.keys()
        ):
            raise ValueError(f"`elements` names no lane: {sorted(stray)}")
        for kind, row in self.elements.items():
            for lane in row.conditional:
                if kind not in self.lanes[lane].targets:
                    raise ValueError(f"{lane} does not analyze the type {kind}")
        return self


class Chapter(Closed):
    """One chapter of a catalog, and the lane that runs it."""

    id: Annotated[str, Field(pattern=r"^V[0-9]{1,2}$")]
    name: TextLine
    lane: Slug

    @property
    def number(self) -> str:
        """The number of the chapter, which starts the key of a claim ID."""
        return self.id[1:]


class Requirement(Closed):
    """One requirement of a catalog. ``key`` is the part of ``id`` after the
    chapter, which a lane agent supplies."""

    id: RequirementId
    lane: Slug
    section: Annotated[str, Field(pattern=r"^V[0-9]{1,2}\.[0-9]{1,2}$")]
    section_name: TextLine
    key: Annotated[str, Field(pattern=r"^[0-9]{1,2}\.[0-9]{1,2}$")]
    level: Annotated[RequirementLevel, BeforeValidator(_whole)]
    text: Annotated[
        str, Field(min_length=1, max_length=1000), AfterValidator(_printable)
    ]


class CatalogFile(Closed):
    """``catalog.json``, with the fields that the standard publishes."""

    version: Version
    chapters: Annotated[tuple[Chapter, ...], Field(min_length=1, max_length=MAX_LANES)]
    requirements: Annotated[tuple[Requirement, ...], Field(max_length=MAX_REQUIREMENTS)]


class ApplicabilityRow(Closed):
    """Whether one requirement has a subject in a system. ``applies_if`` is an
    expression over the capabilities (:mod:`katra.capabilities`)."""

    id: RequirementId
    applies_if: Annotated[Any, AfterValidator(_expression)]
    rationale: TextLine
    reviewed_by: Reviewer


class ApplicabilityFile(Closed):
    """``applicability.json``: one row for each requirement of one version."""

    version: Version
    requirements: Annotated[
        tuple[ApplicabilityRow, ...], Field(max_length=MAX_REQUIREMENTS)
    ]


#: ``questions.json``: the question line of each requirement, by its ID.
QuestionsFile = Annotated[
    dict[RequirementId, Annotated[QuestionLine, AfterValidator(_question)]],
    Field(max_length=MAX_REQUIREMENTS),
]


@dataclass(frozen=True)
class Catalog:
    """The catalog of one framework, with a row and a question line for each
    requirement."""

    version: str
    #: What the standard is for, such as ``every web application or service``.
    subject: str
    chapters: tuple[Chapter, ...]
    requirements: tuple[Requirement, ...]
    rows: Mapping[str, ApplicabilityRow]
    lines: Mapping[str, QuestionLine]
    #: Each requirement that asks for a document, so the description of the system
    #: can settle it.
    documents: frozenset[str]

    @cached_property
    def by_id(self) -> Mapping[str, Requirement]:
        return MappingProxyType({one.id: one for one in self.requirements})

    @cached_property
    def numbers(self) -> Mapping[str, str]:
        """The number of the chapter of each lane, in catalog order."""
        return MappingProxyType({one.lane: one.number for one in self.chapters})

    @cached_property
    def capability_keys(self) -> frozenset[str]:
        """Each capability that a row reads."""
        rows = self.rows.values()
        return frozenset(key for row in rows for key in expression_keys(row.applies_if))

    def requirements_for(
        self, level: int, lane: str | None = None
    ) -> tuple[Requirement, ...]:
        """Each requirement at ``level`` or below, in catalog order, for one lane or
        for all. The levels are cumulative."""
        return tuple(
            one
            for one in self.requirements
            if one.level <= level and (lane is None or one.lane == lane)
        )

    def requirement_id(self, lane: str, key: object) -> str:
        """The ID of the requirement ``key`` of ``lane``, such as ``V1.2.5``."""
        return f"V{self.numbers[lane]}.{key}"

    @property
    def id_prefix(self) -> str:
        """The start of each claim ID, as a standard writes its version in a
        reference: ``v5.0.0-``."""
        return f"v{self.version}-"

    def requirement_of(self, claim_id: str) -> str:
        """The requirement inside one claim ID, or ``""``.

        ``v5.0.0-1.2.5`` gives ``V1.2.5``. An ID that does not start with the prefix
        of this version gives the empty string. The rest of the ID is not checked, so
        the result can name no requirement of the catalog. This is the one reader of a
        claim ID of the catalog.
        """
        found = claim_id.removeprefix(self.id_prefix)
        return "" if found == claim_id else f"V{found}"

    def publishes(self, lane: str, key: object) -> bool:
        """Whether the catalog holds the requirement ``key`` of ``lane``.

        An agent supplies ``key``, and ``99.99`` has the form of a key too. A claim
        ID that cites no published requirement is a false statement about the
        standard, so the caller drops that claim.
        """
        return lane in self.numbers and self.requirement_id(lane, key) in self.by_id

    def requirement_text(self, requirement: str) -> str:
        """The words of the standard for one requirement, or ``""`` for an ID that
        the catalog does not hold."""
        found = self.by_id.get(requirement)
        return found.text if found else ""

    @cached_property
    def _names(self) -> Mapping[str, str]:
        sections = {one.section: one.section_name for one in self.requirements}
        return {one.id: one.name for one in self.chapters} | sections

    def published_text(self, unit: str) -> str:
        """The name of a chapter or a section, the text of a requirement, or ``""``
        for an ID that the catalog does not hold."""
        return self._names.get(unit) or self.requirement_text(unit)

    def applicability_for(
        self, level: int, known: Mapping[str, CapabilityFact]
    ) -> dict[str, Decision]:
        """The decision on each requirement at ``level``. A capability that
        ``known`` leaves out is unknown."""
        facts = resolve(known)
        return {
            one.id: evaluate(self.rows[one.id].applies_if, facts)
            for one in self.requirements_for(level)
        }

    def units(self) -> tuple[Unit, ...]:
        """Each chapter, section and requirement as a unit."""
        chapter_of = {one.lane: one.id for one in self.chapters}
        sections = {one.section: one.lane for one in self.requirements}
        return (
            *(Unit(one.id, "chapter", one.lane, None) for one in self.chapters),
            *(
                Unit(section, "section", lane, chapter_of[lane])
                for section, lane in sections.items()
            ),
            *(
                Unit(one.id, "requirement", one.lane, one.section)
                for one in self.requirements
            ),
        )


class Folder(NamedTuple):
    """The checked data of one framework folder."""

    name: FrameworkName
    file: FrameworkFile
    rules: LeadRules
    catalog: Catalog | None


def load_folder(name: FrameworkName) -> Folder:
    """The data files of the framework ``name``, or a fault that stops the start."""
    root = DEFAULT_FRAMEWORKS_DIR / name
    rules = load_rules(name, root / "lead_rules")
    file, _ = read_part(root, "framework.toml", FrameworkFile, tomllib.loads)
    if file.catalog:
        return Folder(name, file, rules, _catalog(root, file.version, file.catalog))
    for part in _CATALOG_FILES:
        if os.path.lexists(root / part):
            raise FrameworkPackageError(f"{name} names no catalog and holds {part}")
    return Folder(name, file, rules, None)


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """The JSON object of ``pairs``, where each key is there one time."""
    found = dict(pairs)
    if len(found) < len(pairs):
        raise ValueError("an object holds a key two times")
    return found


#: The value of a JSON text.
_json = partial(json.loads, object_pairs_hook=_once)


def read_part(
    root: Path,
    part: str,
    shape: Any,
    parse: Callable[[str], Any] = _json,
) -> tuple[Any, str]:
    """The value of the file ``part`` of ``root`` as ``shape``, and its text."""
    try:
        text = read_data_file(root / part, MAX_CATALOG_BYTES)
        # As JSON, because a strict check then takes a list for a tuple or a set.
        value = json.dumps(parse(text))
        return TypeAdapter(shape).validate_json(value, strict=True), text
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        problem = validation_problems(exc) if isinstance(exc, ValidationError) else exc
        raise FrameworkPackageError(
            f"{part} of {root.name} does not load: {visible(str(problem))}"[:1000]
        ) from None


def _catalog(root: Path, version: str, row: CatalogRow) -> Catalog:
    """The catalog of three files that agree with each other, with ``version`` and
    with ``row``."""
    shapes = (CatalogFile, ApplicabilityFile, QuestionsFile)
    (data, published), (rules, _), (lines, _) = (
        read_part(root, part, shape) for part, shape in zip(_CATALOG_FILES, shapes)
    )
    catalog = Catalog(
        version=version,
        subject=row.subject,
        chapters=data.chapters,
        requirements=data.requirements,
        rows=MappingProxyType({one.id: one for one in rules.requirements}),
        lines=MappingProxyType(lines),
        documents=row.documents,
    )
    digest = text_digest(published)
    issues = []
    if digest != row.sha256:
        issues.append(
            f"the SHA-256 of catalog.json is {digest}; for an intended edit, update"
            " `sha256` in the same change"
        )
    if (found := {data.version, rules.version}) != {version}:
        issues.append(f"the files are for {sorted(found)}, not for {version}")
    ids = [one.id for one in data.requirements]
    lanes = [one.lane for one in data.chapters]
    numbers = [one.id for one in data.chapters]
    rows = [one.id for one in rules.requirements]
    for held in (ids, lanes, numbers, rows):
        if twice := sorted(one for one, count in Counter(held).items() if count > 1):
            issues.append(f"the catalog holds {twice} two times")
    if {one.lane for one in data.requirements} != set(lanes):
        issues.append("a lane has no requirement, or a requirement has no lane")
    elif stray := [
        one.id
        for one in data.requirements
        if one.id != catalog.requirement_id(one.lane, one.key)
        or not one.id.startswith(f"{one.section}.")
    ]:
        issues.append(f"{stray} do not fit their chapter, section and key")
    for part, listed in (
        ("applicability.json", set(rows)),
        ("questions.json", lines.keys()),
    ):
        if listed != set(ids):
            issues.append(
                f"{part} names other requirements than the catalog: missing"
                f" {sorted(set(ids) - listed)}, extra {sorted(listed - set(ids))}"
            )
    if stray := sorted(row.documents - set(ids)):
        issues.append(f"`documents` names no requirement: {stray}")
    if issues:
        raise FrameworkPackageError(f"the catalog of {root.name}: {'; '.join(issues)}")
    return catalog


def built(
    base: type[BaseModel],
    *narrowed: type[BaseModel],
    name: str = "",
    doc: str | None = None,
    **fields: Any,
) -> Any:
    """``base`` with ``fields`` narrowed, under ``name`` and ``doc`` or its own.

    ``narrowed`` holds each built class that it also inherits. A JSON schema states
    the name, the docstring and the order of the fields.
    """
    return create_model(
        name or base.__name__,
        __base__=(*narrowed, base),
        __module__=base.__module__,
        __doc__=doc or base.__doc__,
        **fields,
    )


def packaged(
    folder: Folder,
    *,
    record: type[Claim],
    id_template: str,
    lane_field: str,
    options: type[BaseModel],
    bands: tuple[str, ...],
    rank: Callable[[Claim], Band],
    control_unit_of: Callable[[Claim], str],
) -> FrameworkPackage:
    """The package of ``folder`` for a framework whose claims are ``record``.

    The field ``lane_field`` of the record holds the lane.
    """
    name, file, rules, catalog = folder
    prefix = (
        catalog.numbers
        if catalog
        else {lane: row.prefix for lane, row in file.lanes.items()}
    )
    lanes = tuple(prefix)
    return FrameworkPackage(
        name=name,
        display_name=file.display_name,
        version=file.version,
        content_license=file.license,
        unit_text_credit=file.unit_text_credit,
        lanes=lanes,
        lane_closing=file.lane_closing,
        rules=rules.rules,
        candidate_rules_version=file.candidate_rules_version,
        record=record,
        id_rule=IdRule(
            template=id_template,
            prefix=MappingProxyType(dict(prefix)),
            lane_field=lane_field,
            known=catalog.publishes if catalog else None,
        ),
        options=options,
        precondition=rules.precondition,
        precondition_facts=rules.precondition_facts,
        knowledge=KnowledgeTables(
            notes=MappingProxyType(file.notes), cases=MappingProxyType(file.cases)
        ),
        predicate_classes=_classes(file, rules),
        bands=bands,
        rank=rank,
        units=(
            catalog.units()
            if catalog
            else tuple(Unit(lane, "lane", lane, None) for lane in lanes)
        ),
        control_unit_of=control_unit_of,
        element_categories=_element_categories(file) if file.elements else None,
        critic_batch_size=file.critic_batch_size,
        target_batches=(
            TargetBatches(file.target_batch_size, partial(_targets, file))
            if file.target_batch_size
            else None
        ),
    )


def _classes(file: FrameworkFile, rules: LeadRules) -> Mapping[str, ReadClass]:
    """The read class of each predicate with no graph field. Code reads the ones that
    a rule names, and ``file`` lists each other one. The package gate refuses a
    predicate with no class."""
    classes: dict[ReadClass, frozenset[str]] = {
        "required": rules.reads & unprojected_predicates(),
        "evidence": file.evidence,
        "unused": file.unused,
    }
    held = Counter(one for named in classes.values() for one in named)
    if twice := sorted(one for one, count in held.items() if count > 1):
        raise FrameworkPackageError(f"{twice} have two read classes")
    return MappingProxyType(
        {one: read for read, named in classes.items() for one in sorted(named)}
    )


def _targets(file: FrameworkFile, graph: SystemGraph, lane: str) -> tuple[str, ...]:
    """The ID of each element and data flow that ``lane`` analyzes, in model order."""
    types = file.lanes[lane].targets
    return tuple(node.id for node in graph_element_nodes(graph) if node.type in types)


def _element_categories(file: FrameworkFile) -> ElementCategories:
    """Each lane as a threat category, and the lanes that analyze each type."""
    by_type = {}
    for known, kind in _EDITOR_TYPES.items():
        row = file.elements[kind]
        here = {
            lane: lane_row.prefix
            for lane, lane_row in file.lanes.items()
            if kind in lane_row.targets
        }
        by_type[known] = TypeCategories(
            letters=tuple(p for lane, p in here.items() if lane not in row.conditional),
            conditional=tuple(p for lane, p in here.items() if lane in row.conditional),
            hint=row.hint,
        )
    return ElementCategories(
        categories=tuple(
            ThreatCategory(letter=row.prefix, name=lane.replace("-", " "))
            for lane, row in file.lanes.items()
        ),
        by_type=MappingProxyType(by_type),
    )
