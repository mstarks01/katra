"""The **View Framework**s: each one is a folder of requirements and rules, and
katra only computes what its rules say of a finished assessment (ADR 0189).

No job selects a View Framework. It has no lane, no claim and no budget, and no
text of its folder goes to a model. :data:`VIEW_NAMES` is the closed set of them.

``frameworks/<name>/`` holds two files. ``framework.toml`` names the requirements
(:class:`ViewFile`). ``rules.rego`` gives for each requirement the subjects that it
applies to, and what it finds of each one (:class:`ViewAnswer`). A rule gives IDs of
the graph and no text: each fact that it names is a row of the document, or an
attribute or a predicate of a subject. This module writes the words.

**The folder is untrusted** (ADR 0187). :func:`load_view` and :func:`check_report`
state what a folder can hold and say, and refuse all else. A fault of one View
Framework stops that view, and never the page, a job or another framework.
"""

from __future__ import annotations

import logging
import tomllib
from collections import Counter
from collections.abc import Collection
from functools import cache
from itertools import chain
from typing import Annotated, Literal, NamedTuple, Self, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from katra.assertions import EXTRACTED, PredicateName, graph_subject_type
from katra.candidates import clip_fact
from katra.claims import FRAMEWORK_NAMES, UnknownRef
from katra.errors import ConfigError
from katra.framework_views import unread_predicates
from katra.frameworks import (
    FrameworkPackageError,
    framework_display_name,
    unprojected_predicates,
)
from katra.frameworks.folder import Closed, Version, read_part
from katra.graph_api import (
    NodeType,
    SystemGraph,
    empty_graph,
    graph_nodes,
    graph_scope_text,
)
from katra.grounding import normalize
from katra.install_paths import DEFAULT_FRAMEWORKS_DIR
from katra.open_facts import (
    ASSET_WORDS,
    attribute_words,
    element_names,
    fact_statement,
    label_of,
    open_attribute,
    subject_labels,
)
from katra.rego_rules import (
    RuleFault,
    Slug,
    TextLine,
    check_files,
    read_data_file,
    run_rules,
)
from katra.report import Report
from katra.rule_input import TermList, document
from katra.sandbox_runner import RunLimits
from katra.system_model import AssetTag

__all__ = [
    "VIEW_NAMES",
    "CheckedRequirement",
    "CheckedSubject",
    "RequirementState",
    "ViewFramework",
    "check_report",
    "load_view",
    "log_view_faults",
    "view_display_name",
    "view_fault",
]

logger = logging.getLogger(__name__)

#: The name of each View Framework of this build: its folder, and its Rego package
#: after ``katra.``. Read it through the module, so that one list decides.
VIEW_NAMES: tuple[str, ...] = ("example_standard",)

VIEW_FILES = frozenset({"framework.toml", "rules.rego"})
MAX_RULE_BYTES = 262_144
MAX_REQUIREMENTS = 300
#: The most subjects of one requirement, and the most facts that one view shows.
MAX_SUBJECTS = 1_000
MAX_SHOWN = 20_000
#: A page waits for each view, so the limits are lower than those of a job.
LIMITS = RunLimits(seconds=5, stdout=4 * 1024**2, stderr=65_536)

#: What a rule says of a subject, the strongest first. No entry says no problem.
FoundState = Literal["problem", "review", "missing"]
#: What the page says of one subject, the strongest first. ``not-read`` and ``open``
#: are the two reasons of a missing fact: no reader was asked for it, or the
#: Sources do not settle it.
SubjectState = Literal["problem", "review", "not-read", "open", "clear"]
#: What the page says of one requirement: the strongest state of its subjects.
RequirementState = Literal[SubjectState, "no-subject", "not-checked"]
_ORDER: tuple[SubjectState, ...] = get_args(SubjectState)
_FOUND: tuple[FoundState, ...] = get_args(FoundState)


class ViewRequirement(Closed):
    """One requirement. It names what it is about, or why katra does not check it.
    ``reads`` names each predicate that its rule reads, and ``limit`` says what the
    rule cannot see."""

    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,39}$")]
    title: TextLine
    category: Slug
    level: Slug
    subject: frozenset[NodeType] = frozenset()
    reads: frozenset[PredicateName] = frozenset()
    limit: TextLine | None = None
    not_checked: TextLine | None = None

    @model_validator(mode="after")
    def _agrees(self) -> Self:
        if bool(self.subject) == bool(self.not_checked):
            raise ValueError(f"{self.id} needs a `subject` or a `not_checked` reason")
        if unread := self.reads - (EXTRACTED.keys() & unprojected_predicates()):
            raise ValueError(f"{self.id}: no reader gives the facts {sorted(unread)}")
        return self


class ViewFile(Closed):
    """``framework.toml`` of a View Framework."""

    display_name: Annotated[TextLine, Field(max_length=40)]
    version: Version
    categories: Annotated[dict[Slug, TextLine], Field(max_length=50)]
    levels: Annotated[tuple[Slug, ...], Field(max_length=10)]
    requirements: Annotated[
        tuple[ViewRequirement, ...], Field(min_length=1, max_length=MAX_REQUIREMENTS)
    ]

    @model_validator(mode="after")
    def _agrees(self) -> Self:
        held = Counter(one.id for one in self.requirements)
        if twice := sorted(one for one, count in held.items() if count > 1):
            raise ValueError(f"{twice} are there two times")
        for one in self.requirements:
            if one.category not in self.categories or one.level not in self.levels:
                raise ValueError(f"{one.id} has a category or a level of no list")
        return self

    def checked(self) -> dict[str, ViewRequirement]:
        """Each requirement that a rule decides, by its ID."""
        return {one.id: one for one in self.requirements if one.subject}


class _Given(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Place(_Given):
    """An element or another subject, with one of its attributes, or with a predicate
    that no row of the document holds. The attribute ``assets`` is its asset tags."""

    element: str
    attribute: str | None = None
    predicate: str | None = None


#: A number is the ID of a fact of the document.
FactRef = int | Place


class Found(_Given):
    """What a rule says of the subject ``at``, and the facts that it rests on."""

    at: str
    state: FoundState
    on: Annotated[tuple[FactRef, ...], Field(min_length=1, max_length=MAX_SUBJECTS)]


class Checked(_Given):
    """The answer for one requirement: each subject that it applies to, and what its
    rule finds. Of more than one entry for a subject, the strongest state counts, with
    the facts of each entry of that state. The weaker entries and their facts drop."""

    subjects: Annotated[tuple[str, ...], Field(max_length=MAX_SUBJECTS)]
    found: Annotated[tuple[Found, ...], Field(max_length=MAX_SUBJECTS)]


class ViewAnswer(_Given):
    """What ``rules.rego`` gives for one graph, by the ID of the requirement."""

    requirements: Annotated[dict[str, Checked], Field(max_length=MAX_REQUIREMENTS)]


class ViewFramework(NamedTuple):
    """The checked folder of one View Framework."""

    name: str
    file: ViewFile
    rules: str


class CheckedSubject(Closed):
    """What a view says of one subject of a requirement. ``unsettled`` holds the
    question of each fact that the Sources do not settle."""

    name: str
    state: SubjectState
    facts: tuple[str, ...] = ()
    unsettled: tuple[str, ...] = ()


class CheckedRequirement(Closed):
    """What a view says of one requirement, whose state is the strongest one of its
    subjects. ``not_read`` names each fact that its rule reads and that no reader was
    asked for."""

    asked: ViewRequirement
    state: RequirementState
    subjects: tuple[CheckedSubject, ...] = ()
    not_read: tuple[str, ...] = ()


@cache
def _loaded(name: str) -> ViewFramework | str:
    """The View Framework ``name``, whose rules run on a graph with no element, or
    why it does not load. The process keeps both, so a page does not wait again for a
    folder that fails."""
    root = DEFAULT_FRAMEWORKS_DIR / name
    try:
        check_files(root, VIEW_FILES)
        file, _ = read_part(root, "framework.toml", ViewFile, tomllib.loads)
        rules = read_data_file(root / "rules.rego", MAX_RULE_BYTES)
        framework = ViewFramework(name, file, rules)
        earlier = VIEW_NAMES[: VIEW_NAMES.index(name)]
        taken = {
            *FRAMEWORK_NAMES,
            *(one for one in VIEW_NAMES if one != name),
            *map(view_display_name, (*FRAMEWORK_NAMES, *earlier)),
        }
        if normalize(file.display_name) in map(normalize, taken):
            raise ValueError("another framework has its display name")
        _evaluate(framework, empty_graph())
    except (ConfigError, OSError, ValueError) as exc:
        said = f"{name} does not load: {exc}"[:1000]
        return "".join(one if one.isprintable() else " " for one in said)
    return framework


def load_view(name: str) -> ViewFramework:
    """The View Framework ``name``. Raises where its folder does not load."""
    held = _loaded(name)
    if isinstance(held, str):
        raise FrameworkPackageError(held)
    return held


def view_fault(name: str) -> str | None:
    """Why the View Framework ``name`` does not load, or ``None``."""
    held = _loaded(name)
    return held if isinstance(held, str) else None


def log_view_faults() -> None:
    """Load each View Framework, and log each one that does not load. The start goes
    on, because no job and no other framework reads one. No page waits for a load."""
    for name in VIEW_NAMES:
        if fault := view_fault(name):
            logger.error("a View Framework is off: %s", fault)


def view_display_name(name: str) -> str:
    """The name that a page shows for a framework of each kind. A View Framework that
    does not load shows its own name."""
    if name not in VIEW_NAMES:
        return framework_display_name(name)
    return name if view_fault(name) else load_view(name).file.display_name


def _evaluate(framework: ViewFramework, graph: SystemGraph) -> dict[str, Checked]:
    """What the rules give for ``graph``. They read only the facts of the predicates
    that the requirements name, so the page accounts for each fact that they read."""
    checked = framework.file.checked()
    reads = frozenset(chain.from_iterable(one.reads for one in checked.values()))
    read = document(graph, {}, TermList((), ()))
    for rows in read["facts"].values():
        for predicate in rows.keys() - reads:
            del rows[predicate]
    found = run_rules(framework.name, framework.rules, read, ViewAnswer, LIMITS)
    if found.requirements.keys() != checked.keys():
        missing = sorted(checked.keys() - found.requirements.keys())
        extra = len(found.requirements.keys() - checked.keys())
        raise RuleFault(
            f"rules.rego gives no answer for {missing}, and {extra} that"
            " framework.toml does not name"[:500]
        )
    shown = (one.on for held in found.requirements.values() for one in held.found)
    if sum(map(len, shown)) > MAX_SHOWN:
        raise RuleFault(f"the view rests on more than {MAX_SHOWN} facts")
    return found.requirements


def check_report(
    framework: ViewFramework, report: Report, graph: SystemGraph
) -> tuple[CheckedRequirement, ...]:
    """What ``framework`` says of ``report``, whose typed graph is ``graph``, in the
    order of its requirements."""
    answer = _evaluate(framework, graph)
    words = _Words(graph)
    return tuple(
        _requirement(one, answer[one.id], words, unread_predicates(one.reads, report))
        if one.subject
        else CheckedRequirement(asked=one, state="not-checked")
        for one in framework.file.requirements
    )


def _requirement(
    asked: ViewRequirement, answer: Checked, words: _Words, unread: frozenset[str]
) -> CheckedRequirement:
    known = {one for kind in asked.subject for one in graph_nodes(words.graph, kind)}
    found: dict[str, list[Found]] = {}
    for one in answer.found:
        found.setdefault(one.at, []).append(one)
    if not known.issuperset(answer.subjects) or found.keys() - set(answer.subjects):
        raise RuleFault(f"{asked.id} names a subject that it does not apply to")
    subjects = [
        words.subject(at, found.get(at, []), asked.reads, unread)
        for at in dict.fromkeys(answer.subjects)
    ]
    subjects.sort(key=lambda one: _ORDER.index(one.state))
    nothing: RequirementState = "not-read" if unread else "no-subject"
    return CheckedRequirement(
        asked=asked,
        state=subjects[0].state if subjects else nothing,
        subjects=tuple(subjects),
        not_read=tuple(one.meaning for key, one in EXTRACTED.items() if key in unread),
    )


class _Words:
    """The words of each ID of ``graph`` that an answer can name. Each other ID is a
    fault."""

    def __init__(self, graph: SystemGraph) -> None:
        self.graph = graph
        self.elements = element_names(graph)
        self.subjects = subject_labels(graph)
        self.observations = graph.observations()
        self.settled = {
            (row.subject, row.predicate) for row in self.observations if row.settled
        }
        self.types = {
            node.id: graph_subject_type(node.id) or node.type for node in graph.nodes()
        }

    def name(self, at: str) -> str:
        return self.elements.get(at) or self.subjects.get(at, at)

    def subject(
        self,
        at: str,
        found: list[Found],
        reads: Collection[str],
        unread: Collection[str],
    ) -> CheckedSubject:
        """What the entries ``found`` of the strongest state say of ``at``."""
        name = clip_fact(self.name(at))
        if not found:
            return CheckedSubject(name=name, state="not-read" if unread else "clear")
        strongest = min((one.state for one in found), key=_FOUND.index)
        facts: dict[bool, dict[str, None]] = {True: {}, False: {}}
        waits = False
        for ref in (ref for one in found if one.state == strongest for ref in one.on):
            if isinstance(ref, Place) and ref.predicate in unread:
                waits = True
                continue
            text, settled = self._fact(ref, reads)
            facts[settled][clip_fact(text)] = None
        state: SubjectState = strongest if strongest != "missing" else "open"
        if strongest == "missing" and waits:
            state = "not-read"
        elif not facts[strongest != "missing"]:
            raise RuleFault(f"an answer shows no fact for the state {state}")
        return CheckedSubject(
            name=name,
            state=state,
            facts=tuple(facts[True]),
            unsettled=tuple(facts[False]),
        )

    def _fact(self, ref: FactRef, reads: Collection[str]) -> tuple[str, bool]:
        """The words of ``ref``, and whether the model settles it."""
        graph = self.graph
        match ref:
            case int() if 0 <= ref < len(self.observations):
                row = self.observations[ref]
                if row.settled and row.predicate in reads:
                    words = fact_statement(row, self.elements, self.subjects)
                    return words + graph_scope_text(row), True
            case Place(element=at, attribute=None, predicate=str(name)) if (
                name in reads
            ):
                asked = EXTRACTED[cast(PredicateName, name)]
                known = (at, name) in self.settled
                if self.types.get(at) in asked.subjects and not known:
                    return asked.question.format(subject=self.name(at)), False
            case Place(element=at, attribute=name, predicate=None) if (
                at in self.elements
            ):
                if name is None:
                    return self.name(at), True
                if name == "assets":
                    tags = [
                        ASSET_WORDS.get(cast(AssetTag, tag), tag)
                        for tag in graph.assets(at)
                    ]
                    return f"{self.name(at)}: assets \u2014 {', '.join(tags)}", True
                if name in graph.attribute_names(at):
                    if open_attribute(graph, at, name):
                        fact = UnknownRef(element_id=at, attribute=name)
                        return label_of(fact, self.elements, graph), False
                    value = self.name(graph.attribute(at, name).value)
                    words = f"{self.name(at)}: {attribute_words(name)}"
                    return f"{words} \u2014 {value}", True
        raise RuleFault("an answer names a fact that its requirement cannot rest on")
