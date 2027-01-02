"""The Candidate rules and the **Precondition** of a **Framework Package**, which
are in Rego (ADR 0187).

A rule folder holds two files. ``rules.rego`` holds the condition of each rule
and of the precondition. ``rules.toml`` holds the lane, the texts and the terms of
each rule. :func:`load_rules` makes them into :class:`~katra.candidates.Rule`
values and two functions, so each reader of a package reads one shape.

**A rule never searches a text.** ``rules.toml`` lists literal terms, katra finds
them (:mod:`katra.rule_input`), and the rule reads the hits.

**A rule folder is untrusted**, also the folder of a framework that katra ships.
Each check here and in ``rule_engine/src/allow.rs`` names what katra accepts and
refuses all else: the files and their sizes, the schema of ``rules.toml``, the
parts of Rego, and each element, fact and number of an answer. So a folder can
hide or invent leads of its own framework, and it can do nothing else.

The program of ``rule_engine/`` evaluates the rules of one framework on the
document of one graph (:mod:`katra.rule_input`), once for each framework and each
graph. It runs under the sandbox of :mod:`katra.sandbox` with no environment, and
as a plain process where the kernel of the host accepts no filter. Python joins
the scopes of the facts that a lead rests on (:func:`~katra.scopes.join_scopes`)
and writes their texts.

**A rule that cannot answer stops the work.** Each fault raises
:class:`RuleFault`, and none reads as "no leads" or as an answer of the
precondition. The package gate runs each
rule on an empty graph, so an install with no engine fails at its start.

``python -m katra.build_rule_engine`` builds the engine.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import sys
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import cache, partial
from itertools import chain
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Annotated, Any, Literal, NamedTuple, Self, TypeVar
from weakref import WeakKeyDictionary

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from katra import graph_api
from katra.analysis import TEXT_ATTRIBUTES, TextAttribute
from katra.assertions import PredicateName, graph_subject_type
from katra.candidates import (
    JoinedFacts,
    JoinedMatch,
    Rule,
    clip_fact,
    fact_text,
    facts_text,
)
from katra.claims import PreconditionResult, UnknownRef
from katra.errors import ConfigError
from katra.free_text import free_text_fault
from katra.graph_api import SettledFacts, SystemGraph, graph_element_nodes
from katra.host_needs import kernel_accepts_limits
from katra.install_paths import DEFAULT_RULE_ENGINE_DIR
from katra.model_size import MAX_ELEMENTS
from katra.rule_input import Document, TermList, document
from katra.sandbox import Parser
from katra.sandbox_runner import OutputTooLarge, RunLimits, run
from katra.scopes import ScopedStep, ScopeJoin, join_scopes

__all__ = [
    "RULE_ENGINE",
    "RULE_ENGINE_FLAGS",
    "LeadRules",
    "RuleFault",
    "Slug",
    "TextLine",
    "check_files",
    "load_rules",
    "read_data_file",
    "run_rules",
]

#: The program that the build writes in ``rule_engine/``.
RULE_ENGINE = DEFAULT_RULE_ENGINE_DIR / "target" / "release" / "katra-rule-engine"

#: The flags of the build. A static program opens no file at its start, and its
#: filter refuses each open. Other systems have no filter and no static build.
RULE_ENGINE_FLAGS = (
    ("-C", "target-feature=+crt-static") if sys.platform == "linux" else ()
)

NOT_BUILT = (
    "the rule engine is not built; run: python -m katra.build_rule_engine"
    " (this needs Rust from https://rustup.rs)"
)

#: The longest wait for the leads of one graph, and the most bytes of them and
#: of an error. The largest graph that the service admits takes less than 1 s and
#: gives less than 10 MB, where the rules of ASVS show a text on each element.
LIMITS = RunLimits(seconds=30, stdout=16 * 1024**2, stderr=65_536)

#: The files of a rule folder, and the most bytes of each one.
RULE_FILES = frozenset({"rules.rego", "rules.toml"})
MAX_FILE_BYTES = 65_536

#: The most facts that the texts of the leads of one graph can read, each one
#: counted for each text and each lead, and the most characters of these leads
#: together. They bound the time and the memory of Python for an answer. A rule
#: folder at the first limit measured 2 to 5 s. The worst graph that the service
#: admits measured 3.5 million facts and 0.75 million characters with the rules of
#: STRIDE.
MAX_FACT_READS = 5_000_000
MAX_LEAD_CHARS = 20_000_000

#: The most terms of a rule folder together, and the most characters of them. The
#: search of each term reads the text of the whole model. The worst folder and the
#: worst model that the service admits measured 7 s, and the terms of ASVS less than
#: 1 s.
MAX_TERMS = 400
MAX_TERM_CHARS = 3_000

#: A text or a comment of ``rules.rego``. The engine refuses the other spelling of a
#: text, in backticks. The last quotation mark is optional, so no character is read two
#: times, and a text with no end is no JSON.
_TEXT_OR_COMMENT = re.compile(r'"(?:[^"\\\n]|\\.)*"?|#.*')

logger = logging.getLogger(__name__)


class RuleFault(ConfigError):
    """An install fault: the rules of a framework do not load or do not run."""


Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*([_-][a-z0-9]+)*$", max_length=80)]


def _free_text(text: str) -> str:
    """``text`` where it is not blank and the free-text rule admits it
    (:func:`~katra.free_text.free_text_fault`)."""
    if not text.strip():
        raise ValueError("a text is blank")
    if fault := free_text_fault(text):
        raise ValueError(f"a text {fault}")
    return text


#: A text that a person or a model reads. It is one line of printable characters,
#: in any language, with no address.
TextLine = Annotated[
    str, Field(min_length=1, max_length=600), AfterValidator(_free_text)
]


def _once(attributes: tuple[TextAttribute, ...]) -> tuple[TextAttribute, ...]:
    if len(set(attributes)) < len(attributes):
        raise ValueError("an attribute is there two times")
    return attributes


def _term(text: str) -> str:
    if text != text.lower():
        raise ValueError("a term is in lower case")
    return _free_text(text)


#: A literal term, as :func:`~katra.analysis.matches_term` reads it: a ``$`` at its
#: end says that it matches a whole word only.
Term = Annotated[
    str, Field(pattern=r"^[^$]+\$?$", max_length=40), AfterValidator(_term)
]


class Terms(BaseModel):
    """What katra looks for in the text of each element, and in which
    attributes, each in order of preference. Each attribute is there one time, so the
    limit on the terms limits the work."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    terms: tuple[Term, ...] = ()
    attributes: Annotated[
        tuple[TextAttribute, ...], Field(min_length=1), AfterValidator(_once)
    ] = TEXT_ATTRIBUTES

    def listed(self) -> TermList:
        return TermList(self.terms, self.attributes)


class FactText(BaseModel):
    """One fact of a lead that code writes from the catalog facts that the lead
    rests on. ``of`` names their predicates, and with none it is each fact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: Slug
    form: Literal["words", "basis", "value", "subject"]
    of: frozenset[PredicateName] = frozenset()


class RuleText(Terms):
    """The row of one rule in ``rules.toml``. ``facts`` names each fact that the
    rule gives, and ``words`` each text that it writes itself."""

    lane: Slug
    question: TextLine
    effect: TextLine
    informed_by: frozenset[PredicateName]
    facts: frozenset[Slug] = frozenset()
    words: frozenset[Slug] = frozenset()
    texts: tuple[FactText, ...] = ()


class RuleFile(BaseModel):
    """``rules.toml``. A precondition that is ``always`` is satisfied by each
    model. Else ``rules.rego`` decides it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    precondition: Literal["always"] | Terms
    rules: Annotated[dict[Slug, RuleText], Field(max_length=100)]

    @model_validator(mode="after")
    def _check_terms(self) -> Self:
        listed = (self.decides, *self.rules.values())
        terms = [term for one in listed for term in one.terms]
        if len(terms) > MAX_TERMS or sum(map(len, terms)) > MAX_TERM_CHARS:
            raise ValueError(
                f"the folder has more than {MAX_TERMS} terms or {MAX_TERM_CHARS}"
                " characters of them"
            )
        return self

    @property
    def decides(self) -> Terms:
        """The terms of the precondition."""
        return Terms() if self.precondition == "always" else self.precondition


#: The places of the facts of one step in
#: :meth:`~katra.graph_api.SystemGraph.observations`.
Step = Annotated[tuple[int, ...], Field(min_length=1)]
#: The joins of a lead, each as its steps. :data:`~katra.candidates.MAX_OPEN_CHARS`
#: holds the texts of three steps.
Joins = tuple[Annotated[tuple[Step, ...], Field(min_length=1, max_length=3)], ...]

#: A number is a count of elements. Python joins a list of texts with commas.
Value = bool | Annotated[int, Field(ge=0, le=MAX_ELEMENTS)] | str | tuple[str, ...]


class Lead(BaseModel):
    """One lead as a rule in Rego gives it. ``facts`` holds one fact in each
    object. The lead rests on ``joins`` and then on those that ``shared`` names
    by their two keys in :attr:`Answer.shared_joins`."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    elements: tuple[str, ...] = Field(min_length=1, max_length=MAX_ELEMENTS)
    facts: tuple[dict[str, Value], ...] = ()
    joins: Joins = ()
    shared: tuple[tuple[str, str], ...] = Field(default=(), max_length=1)


class DecidingFact(BaseModel):
    """An attribute whose value can decide the precondition."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    element: str
    attribute: str


class Decision(BaseModel):
    """What ``rules.rego`` answers for the precondition."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    result: PreconditionResult
    facts: Annotated[tuple[DecidingFact, ...], Field(max_length=MAX_ELEMENTS)]


class Answer(BaseModel):
    """What the engine gives for one graph: the leads of each rule by rule ID,
    and the joins that many leads share. A rule gives at most as many leads as a
    model can have elements. ``precondition`` is there where ``rules.rego``
    decides it."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    leads: dict[str, Annotated[tuple[Lead, ...], Field(max_length=MAX_ELEMENTS)]]
    shared_joins: dict[str, dict[str, Joins]]
    precondition: Decision | None = None


#: The text of each ``form`` of a :class:`FactText`.
_FORMS: Mapping[str, Callable[[Sequence[graph_api.Observation]], str]] = {
    "words": lambda rows: facts_text(map(fact_text, rows)),
    "basis": lambda rows: _each(row.basis for row in rows),
    "value": lambda rows: _each(row.value for row in rows),
    # The type of a subject with no Element ID is the prefix of its ID.
    "subject": lambda rows: _each(
        graph_subject_type(row.subject) or row.subject.partition(":")[0] for row in rows
    ),
}


def _each(values: Iterator[str]) -> str:
    """Each of ``values`` once, in sorted order."""
    return ", ".join(sorted(set(values)))


def _texts_of(rules: str) -> frozenset[str]:
    """Each text that ``rules`` holds outside a comment. Rego spells it as JSON."""
    found = _TEXT_OR_COMMENT.findall(rules)
    return frozenset(json.loads(one) for one in found if one.startswith('"'))


class LeadRules(NamedTuple):
    """What a rule folder gives to its package. ``precondition_facts`` names the
    facts that can decide ``precondition``. ``reads`` holds each text of
    ``rules.rego`` outside its comments, so each predicate that it names in quotation
    marks, and each one that a rule names in ``informed_by``. It does not hold a
    predicate that a rule reaches with a dot or with a loop over all predicates."""

    rules: tuple[Rule, ...]
    precondition: Callable[[SystemGraph], PreconditionResult]
    precondition_facts: Callable[[SystemGraph], tuple[UnknownRef, ...]]
    reads: frozenset[str]


class _Found(NamedTuple):
    """What the rules of one folder find on one graph."""

    leads: dict[str, list[JoinedMatch]]
    precondition: PreconditionResult
    precondition_facts: tuple[UnknownRef, ...]


def load_rules(framework: str, folder: Path) -> LeadRules:
    """The rules of ``framework`` in ``folder``, in the order of ``rules.toml``,
    and its precondition."""
    try:
        files = _read(folder)
        rules = files["rules.rego"]
        data = RuleFile.model_validate(tomllib.loads(files["rules.toml"]))
        reads = _texts_of(rules).union(
            *(row.informed_by for row in data.rules.values())
        )
    except (OSError, ValueError, RecursionError) as exc:
        raise RuleFault(f"the rules of {framework} do not load: {exc}"[:1000]) from None
    # A graph does not change, and an entry goes with its graph.
    held: WeakKeyDictionary[SystemGraph, _Found] = WeakKeyDictionary()

    def found(graph: SystemGraph) -> _Found:
        if graph not in held:
            try:
                held[graph] = _evaluate(framework, rules, data, graph)
            except RuleFault as exc:
                raise RuleFault(f"the rules of {framework} do not run: {exc}") from None
        return held[graph]

    def find(rule_id: str, graph: SystemGraph) -> Iterator[JoinedMatch]:
        return iter(found(graph).leads[rule_id])

    loaded = tuple(
        Rule(
            rule_id=rule_id,
            lane=row.lane,
            question=row.question,
            find_on_graph=partial(find, rule_id),
            effect=row.effect,
            informed_by=row.informed_by,
        )
        for rule_id, row in data.rules.items()
    )
    if data.precondition == "always":
        return LeadRules(loaded, lambda graph: "satisfied", lambda graph: (), reads)
    return LeadRules(
        loaded,
        lambda graph: found(graph).precondition,
        lambda graph: found(graph).precondition_facts,
        reads,
    )


def _read(folder: Path) -> dict[str, str]:
    """The text of each file of ``folder``, which holds :data:`RULE_FILES` and
    nothing else, as regular files and no links."""
    check_files(folder, RULE_FILES)
    return {name: read_data_file(folder / name) for name in RULE_FILES}


def check_files(folder: Path, names: frozenset[str]) -> None:
    """Refuse a folder that is a link, or that holds other files than ``names``."""
    found = {path.name for path in folder.iterdir()}
    if folder.is_symlink() or found != names:
        raise ValueError(f"the folder holds {sorted(found)}, not {sorted(names)}")


def read_data_file(path: Path, limit: int = MAX_FILE_BYTES) -> str:
    """The text of one data file of a framework folder: a regular file and no link,
    with ``limit`` bytes at most."""
    # A pipe opens at once with O_NONBLOCK, so the check of its type runs.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with open(os.open(path, flags), "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError(f"{path.name} is not a regular file")
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} has more than {limit} bytes")
    try:
        return data.decode()
    except UnicodeDecodeError:
        raise ValueError(f"{path.name} is not UTF-8 text") from None


def _evaluate(framework: str, rules: str, data: RuleFile, graph: SystemGraph) -> _Found:
    """What the text ``rules`` finds on ``graph``."""
    rows = data.rules
    searched = {rule_id: row.listed() for rule_id, row in rows.items() if row.terms}
    read = document(graph, searched, data.decides.listed())
    found = run_rules(framework, rules, read, Answer, LIMITS)
    if found.leads.keys() != rows.keys():
        missing = sorted(rows.keys() - found.leads.keys())
        extra = len(found.leads.keys() - rows.keys())
        raise RuleFault(
            f"rules.rego and rules.toml name other rules: rules.rego gives no"
            f" {missing}, and {extra} that rules.toml does not name"[:500]
        )
    if (found.precondition is None) != (data.precondition == "always"):
        raise RuleFault("rules.rego and rules.toml do not agree on the precondition")
    decided = found.precondition or Decision(result="satisfied", facts=())
    observations = graph.observations()
    elements = {node.id for node in graph_element_nodes(graph)}
    texts = set(_texts(read))
    places = {
        row["id"]
        for held in read["facts"].values()
        for listed in held.values()
        for row in listed
    }

    @cache
    def step(rests: tuple[int, ...]) -> ScopedStep:
        if not places.issuperset(rests):
            raise RuleFault("a lead rests on a fact that its document does not hold")
        return ScopedStep.of(SettledFacts(tuple(observations[one] for one in rests)))

    def join(steps: tuple[tuple[int, ...], ...]) -> ScopeJoin:
        return join_scopes(*map(step, steps))

    # Once for each pair of keys, because many flows can share one.
    @cache
    def shared(why: str, element: str) -> JoinedFacts:
        joins = found.shared_joins.get(why, {}).get(element)
        if joins is None:
            raise RuleFault("a lead names shared joins that the answer does not hold")
        return JoinedFacts.of(map(join, joins))

    def shown(value: Value, words: frozenset[str]) -> bool | int | str:
        if isinstance(value, int):
            return value
        listed = (value,) if isinstance(value, str) else value
        if not (texts | words).issuperset(listed):
            raise RuleFault("a fact holds a text that its document does not hold")
        return clip_fact(", ".join(listed))

    reads = chars = 0

    def match(rule_id: str, row: RuleText, lead: Lead) -> JoinedMatch | None:
        nonlocal reads, chars
        given = {key: value for fact in lead.facts for key, value in fact.items()}
        if not elements.issuperset(lead.elements):
            raise RuleFault(f"{rule_id} names an element that is not in the graph")
        if not row.facts.issuperset(given):
            raise RuleFault(f"{rule_id} gives a fact that rules.toml does not name")
        joined = JoinedFacts.of(map(join, lead.joins))
        for keys in lead.shared:
            joined += shared(*keys)
        if (lead.joins or lead.shared) and joined.evidence is None:
            return None  # The scopes of the facts exclude each other.
        reads += len(joined.supported) * (1 + len(row.texts))
        if reads > MAX_FACT_READS:
            raise RuleFault("the texts of the leads read too many facts")
        facts = {key: shown(value, row.words) for key, value in given.items()}
        for text in row.texts:
            used = [
                fact
                for fact in joined.supported
                if not text.of or fact.predicate in text.of
            ]
            if used:
                facts[text.key] = _FORMS[text.form](used)
        compared = (text for one in joined.compared for text in one.facts)
        shows = chain(lead.elements, map(str, facts.values()), compared)
        chars += len(row.question) + len(row.effect) + sum(map(len, shows))
        if chars > MAX_LEAD_CHARS:
            raise RuleFault("the leads hold too many characters")
        return JoinedMatch(lead.elements, facts, joined)

    def deciding(fact: DecidingFact) -> UnknownRef:
        try:
            graph.attribute(fact.element, fact.attribute)
        except (KeyError, TypeError):
            raise RuleFault(
                "a fact of the precondition is no attribute of its element"
            ) from None
        return UnknownRef(element_id=fact.element, attribute=fact.attribute)

    return _Found(
        {
            rule_id: [
                hit
                for lead in found.leads[rule_id]
                if (hit := match(rule_id, row, lead))
            ]
            for rule_id, row in rows.items()
        },
        decided.result,
        tuple(map(deciding, decided.facts)),
    )


def _texts(value: Any) -> Iterator[str]:
    """Each text that the JSON ``value`` holds as a value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for held in value.values() if isinstance(value, dict) else value:
            yield from _texts(held)


@cache
def _parser() -> Parser | None:
    """The sandbox row of the engine, or ``None`` where the kernel of this host
    accepts no filter. The first evaluation of the process decides it, at the
    start of the service, so a later fault of the filter is a fault."""
    if kernel_accepts_limits("rule-engine"):
        return "rule-engine"
    logger.warning(
        "the rule engine runs with no sandbox, because the kernel does not accept"
        " the seccomp filter, which needs x86_64 Linux"
    )
    return None


_Shape = TypeVar("_Shape", bound=BaseModel)


def run_rules(
    framework: str, rules: str, read: Document, shape: type[_Shape], limits: RunLimits
) -> _Shape:
    """The answer of the text ``rules`` on the document ``read``, as ``shape``. The
    engine keeps ``limits``."""
    request = json.dumps({"rules": rules, "input": read}).encode()
    try:
        return shape.model_validate_json(_run(framework, request, limits))
    except ValidationError as exc:
        # A place can hold a key of the answer, and so a text of the model.
        faults = sorted({one["type"] for one in exc.errors()})
        raise RuleFault(f"the answer does not match its schema: {faults}") from None


def _run(framework: str, request: bytes, limits: RunLimits) -> bytes:
    """The answer of the engine to ``request``."""
    try:
        done = run(_parser(), [str(RULE_ENGINE), framework], request, limits, env={})
    except FileNotFoundError:
        raise RuleFault(NOT_BUILT) from None
    except (OSError, TimeoutExpired, OutputTooLarge) as exc:
        raise RuleFault(f"the engine gave no answer: {type(exc).__name__}") from None
    if done.returncode:
        # The launcher, and not the runner, finds that the program is missing.
        if not RULE_ENGINE.is_file():
            raise RuleFault(NOT_BUILT)
        reason = done.stderr.decode(errors="replace").strip()[-500:]
        raise RuleFault(f"the engine failed: {reason}")
    return done.stdout
