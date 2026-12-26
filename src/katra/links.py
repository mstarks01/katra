"""Link questions: which element of the model a principal is, asked and answered.

A fact about a principal reaches a graph element only through a stated
``represented-by`` row, and the sources almost never state one: over the
archive, 443 of 444 settled principal rows reached no element
(QA-2026-09-26-03-E2). The lanes still read those rows as evidence, but no
candidate rule and no scope check can place them. So a report asks the
submitter, one principal at a time, and a later job takes the answers back.

**The whole rule lives here, and nothing else reads it.** The questions, the
fold that decides two spellings of a principal are one, the Source the answers
become, and the rows an answer writes are four readers of one rule, so they are
one module.

**An answer is closed.** It names one component of the model, or
:data:`NONE_OF_THESE`. No model reads it: code composes the answers into a
Source so the gate can check the quote like any other, and code writes the
``represented-by`` row that quote supports. An answer to a question this
service asked settles the fact (#1225, the maintainer's decision of
2026-09-25), so the row replaces any ``represented-by`` row the ``assert`` node
wrote for that principal.

**A question is derived, never stored.** :func:`link_questions` reads a
report's own catalog and model, as :mod:`katra.open_facts` does, so
it cannot drift from the rows it asks about.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict, Field, field_validator

from katra.assertions import (
    ABSENT,
    CROSS_CONFLICTS,
    SUBJECT_PREFIXES,
    Assertion,
    AssertionCatalog,
    CatalogIssue,
    CatalogIssueCode,
    PredicateName,
    Subject,
    SupportSpan,
    answers_of,
    disagree,
    settled,
    subjects_of,
)
from katra.characters import plain_name
from katra.claims import UnknownKey
from katra.fact_answers import (
    FactAnswer,
    answer_quotes,
    control_line,
    fact_line,
    merged_facts,
    quotes_answer,
    refuse_repeated_facts,
)
from katra.fact_writes import check_fact_answers, fact_rows
from katra.graph_api import RecordGraph
from katra.grounding import normalize
from katra.sources import ANSWERS_LABEL, Source, text_digest
from katra.system_model import (
    ELEMENT_ID_MAX_CHARS,
    PLAIN_ID_RE,
    SystemModel,
    id_prefix,
)

__all__ = [
    "ANSWERS_LABEL",
    "MAX_HELD_LINKS",
    "MAX_LINK_ANSWERS",
    "NONE_OF_THESE",
    "LinkAnswer",
    "LinkQuestion",
    "NoCatalogError",
    "apply_answers",
    "check_answers",
    "fold_principal",
    "link_questions",
    "merged_facts",
    "merged_links",
    "refuse_answers_source",
    "refuse_service_fields",
    "resumed_sources",
    "with_link_answers",
]

#: The answer that says a principal is no element of the model. It is a real
#: answer: "anything that can reach the service" is a population, not a
#: component, and saying so stops the question being asked again.
NONE_OF_THESE = "none"

#: How many answers one submission carries. The archive asks at most five link
#: questions a report, so this bounds the body far above any real use.
MAX_LINK_ANSWERS = 50

#: How many link answers one job holds across every save, as
#: :data:`~katra.fact_answers.MAX_HELD_FACTS` is for facts. At this
#: ceiling one list of the widest principals is 0.06 MB and validates in
#: 4 ms; at ten times it, 0.6 MB and 42 ms.
MAX_HELD_LINKS = 5 * MAX_LINK_ANSWERS

_WORD = re.compile(r"[a-z0-9]+")


def fold_principal(name: str) -> str:
    """One spelling for every way the runs wrote one principal.

    Case, punctuation, a possessive and a plural all vary between runs of the
    ``assert`` node ("calling team", "calling teams"; "model server's service
    account"), and none of them names a different principal.
    """
    words = _WORD.findall(name.lower().replace("'s", ""))
    return " ".join(word.removesuffix("s") if len(word) > 3 else word for word in words)


class LinkAnswer(BaseModel):
    """One submitter answer: this principal is that component, or none of them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    principal: str = Field(min_length=1, max_length=200)
    element: str = Field(min_length=1, max_length=ELEMENT_ID_MAX_CHARS)

    @field_validator("principal")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return plain_name(value)

    @field_validator("element")
    @classmethod
    def _a_component_or_none(cls, value: str) -> str:
        prefix = id_prefix(value)
        if value != NONE_OF_THESE and (
            not PLAIN_ID_RE.fullmatch(value)
            or prefix not in SUBJECT_PREFIXES["component"]
        ):
            raise ValueError(
                f"names a component ({', '.join(sorted(SUBJECT_PREFIXES['component']))})"
                f" by its element ID, or is {NONE_OF_THESE!r}"
            )
        return value


def _line(link: LinkAnswer) -> str:
    target = (
        "none of the elements in the model"
        if link.element == NONE_OF_THESE
        else link.element
    )
    return f'"{link.principal}" is {target}.'


Spans = tuple[tuple[int, int], ...]

#: Each fact a Control writes, with the Control's name (ADR 0125).
ControlLines = Sequence[tuple[str, FactAnswer]]


def _composed(
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines,
) -> tuple[str, Spans, Spans]:
    """The answers Source's text, and where each answer's line sits in it.

    Each Control line follows the link lines. A fact of ``facts`` that a
    Control line writes quotes that line and has no line of its own, so a
    fact an own answer changed keeps the Control's line beside its own.
    """
    lines = [_line(link) for link in links]
    named: defaultdict[UnknownKey, list[tuple[FactAnswer, int]]] = defaultdict(list)
    for name, fact in controls:
        named[fact.key].append((fact, len(lines)))
        lines.append(control_line(name, fact))
    quoted = []
    for fact in facts:
        line = next((at for written, at in named[fact.key] if written == fact), None)
        if line is None:
            line = len(lines)
            lines.append(fact_line(fact))
        quoted.append(line)
    spans, at = [], 0
    for text in lines:
        spans.append((at, at + len(text)))
        at += len(text) + 1
    return (
        "\n".join(lines),
        tuple(spans[: len(links)]),
        tuple(spans[line] for line in quoted),
    )


def _refuse_repeats(links: Sequence[LinkAnswer]) -> None:
    """Refuse two answers about one principal in one submission.

    Refused rather than resolved by order: the service cannot know which of the
    two the submitter meant.
    """
    principals = [fold_principal(link.principal) for link in links]
    for at, principal in enumerate(principals):
        if principal in principals[:at]:
            first = principals.index(principal)
            raise ValueError(
                f"links[{at}] answers the principal of links[{first}] again"
            )


def merged_links(
    earlier: Sequence[LinkAnswer], later: Sequence[LinkAnswer]
) -> list[LinkAnswer]:
    """A resumed job's answers: the parent's, with the new ones over them.

    A later answer about a principal replaces an earlier one, because the
    submitter gave it knowing the report the earlier answer produced.
    """
    _refuse_repeats(later)
    merged = {fold_principal(link.principal): link for link in earlier}
    merged.update({fold_principal(link.principal): link for link in later})
    return list(merged.values())


def refuse_answers_source(sources: Sequence[Source]) -> None:
    """Refuse a caller's ``answers`` Source, at every entry point.

    The service composes it, so the text an answer's row quotes is always the
    text code wrote for that answer. :class:`~katra.sources.Source`
    gives the answers Source alone the reserved label, so this refuses the
    label too.
    """
    if any(source.kind == "answers" for source in sources):
        raise ValueError(
            "this service composes an answers source from a job's answers;"
            " a submission must not send one"
        )


def refuse_service_fields(sources: Sequence[Source]) -> None:
    """Refuse a caller's Source that carries a field only the service sets,
    at every entry point.

    The service sets ``owner_file_id`` from the store (ADR 0119), so the text
    of a Source that names an Owner File is always the text the store holds.
    It sets ``reading`` from a reading row and writes the text from it (ADR
    0162), so a diagram's typed DFD is always one that a person confirmed.
    """
    if any(source.owner_file_id is not None for source in sources):
        raise ValueError(
            "this service composes each source that names an Owner File;"
            " a submission must not send an owner_file_id"
        )
    if any(source.reading is not None for source in sources):
        raise ValueError(
            "this service composes each source from a confirmed reading;"
            " a submission must not send a reading"
        )


def with_link_answers(
    sources: Sequence[Source],
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines = (),
) -> list[Source]:
    """A job's sources, with its answers composed into one more.

    ``facts`` is every fact the run writes, and ``controls`` each fact a
    Control writes with the Control's name (:func:`_composed`). A caller may
    not submit an ``answers`` Source of its own (:func:`refuse_answers_source`).
    """
    refuse_answers_source(sources)
    if not links and not facts:
        return list(sources)
    _refuse_repeats(links)
    refuse_repeated_facts(facts)
    text, _, _ = _composed(links, facts, controls)
    return [*sources, Source(kind="answers", label=ANSWERS_LABEL, text=text)]


def resumed_sources(
    parent_sources: Sequence[Source],
    parent_links: Sequence[LinkAnswer],
    links: Sequence[LinkAnswer],
    parent_facts: Sequence[FactAnswer],
    facts: Sequence[FactAnswer],
) -> tuple[list[Source], list[LinkAnswer], list[FactAnswer]]:
    """A resumed job's sources and answers, from its parent's and the new ones.

    **The one reader of "what does a resumed job carry".**
    :meth:`~katra.answer_state.QuestionSet.admit` asks it for every
    driver that resumes a job, so no driver drops the parent's answers Source
    and composes a new one its own way. The new answers go over the parent's,
    and the answers Source is composed from the merged set.
    """
    merged = merged_links(parent_links, links)
    answered = merged_facts(parent_facts, facts)
    kept = [source for source in parent_sources if source.kind != "answers"]
    return with_link_answers(kept, merged, answered), merged, answered


@dataclass(frozen=True)
class LinkQuestion:
    """One principal the report cannot place, and what an answer would place."""

    #: :func:`fold_principal` of the principal's name; one question per value.
    key: str
    #: The principal as the report first spelled it.
    principal: str
    #: How many settled rows about this principal an answer would place.
    rows: int
    #: The components an answer may name, in model order.
    options: tuple[str, ...]
    #: The one option whose name folds to :attr:`key`, or ``None``. A page
    #: offers it; it is never an answer until a person gives it.
    suggested: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "key": self.key,
            "principal": self.principal,
            "rows": self.rows,
            "options": list(self.options),
            "suggested": self.suggested,
        }


def components(model: SystemModel) -> tuple[str, ...]:
    """Every element ID a link answer may name, in model order."""
    return tuple(element.id for element in model.zoned_elements())


def link_questions(
    catalog: AssertionCatalog | None, model: SystemModel
) -> tuple[LinkQuestion, ...]:
    """Every principal with a settled fact and no link, the most rows first.

    A principal already answered, by a source or by an earlier answer, holds a
    settled ``represented-by`` row and is not asked again; "none of these"
    settles one as ``absent``.
    """
    if catalog is None:
        return ()
    rows: dict[str, int] = defaultdict(int)
    first: dict[str, str] = {}
    linked: set[str] = set()
    answer_at = answers_of(catalog)
    settled_counts = Counter(row.subject for row in settled(catalog))
    for subject in catalog.subjects:
        if subject.type != "principal":
            continue
        key = fold_principal(subject.label)
        if answer_at(subject.id, "represented-by").settled:
            linked.add(key)
            continue
        facts = settled_counts[subject.id]
        if facts:
            rows[key] += facts
            first.setdefault(key, subject.label)
    options = components(model)
    named: dict[str, list[str]] = defaultdict(list)
    for element in model.elements():
        if element.id in options:
            named[fold_principal(element.name)].append(element.id)
    return tuple(
        LinkQuestion(
            key=key,
            principal=first[key],
            rows=count,
            options=options,
            suggested=named[key][0] if len(named[key]) == 1 else None,
        )
        for key, count in sorted(rows.items(), key=lambda item: (-item[1], item[0]))
        if key not in linked
    )


def apply_answers(
    catalog: AssertionCatalog,
    model: SystemModel,
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines = (),
) -> tuple[AssertionCatalog, list[CatalogIssue]]:
    """The catalog with every answer written in: links, then answered open rows.

    ``controls`` are the Control lines the answers Source holds
    (:func:`with_link_answers`), so each quote reads the composed text.

    A fact answer about an attribute is written onto the model instead, by
    :func:`~katra.fact_writes.answered_model`, and one about a subject
    has no row; both still quote their lines of the answers Source. A
    question-kind answer writes a row for each part it answers.
    """
    linked, issues, spans = _linked(catalog, model, links, facts, controls)
    answered, unmatched = fact_rows(linked, model, facts, spans)
    return answered, [*issues, *unmatched]


def _linked(
    catalog: AssertionCatalog,
    model: SystemModel,
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines,
) -> tuple[AssertionCatalog, list[CatalogIssue], list[SupportSpan]]:
    """The link step of :func:`apply_answers`: the catalog with each link
    answer written, the issues of the links, and the span of each fact
    answer's line in the composed answers Source."""
    text, link_spans, fact_spans = _composed(links, facts, controls)
    digest = text_digest(text)
    linked, issues = _link_rows(catalog, model, links, text, digest, link_spans)
    spans = [
        SupportSpan(
            source_label=ANSWERS_LABEL,
            digest=digest,
            start=start,
            end=end,
            quote=text[start:end],
        )
        for start, end in fact_spans
    ]
    return linked, issues, spans


#: Why a link answer places nothing, by the issue :func:`apply_answers` raises
#: for it. The issue's own message repeats what the caller sent, which a
#: report may show its owner and a refusal never repeats.
_LINK_REFUSALS: Mapping[CatalogIssueCode, str] = MappingProxyType(
    {
        "unmatched-link": "no principal in this catalog has that name,"
        " so the answer places nothing",
        "unknown-link-element": "the element is not a component of this model,"
        " so the answer places nothing",
    }
)


class NoCatalogError(ValueError):
    """A link answer to a job whose checkpoint holds no assertion catalog."""


def check_answers(
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    model: SystemModel,
    catalog: AssertionCatalog | None,
    asked: Collection[UnknownKey],
    earlier: Sequence[FactAnswer],
    *,
    asked_links: Collection[str],
    earlier_links: Sequence[LinkAnswer],
    reopen: bool,
) -> None:
    """Refuse an answer that would place nothing, before a resumed run is admitted.

    **The one admission check of a submission's answers.** Its caller is
    :meth:`~katra.answer_state.QuestionSet.admit`. Each link answer
    is checked by :func:`_link_issues`, and each issue it raises is a
    refusal, so a wrong link writes nothing. A link answer with no catalog to
    write it into raises :class:`NoCatalogError`. ``asked`` is the facts the
    job's questions name, and ``asked_links`` the :func:`fold_principal` keys of the
    principals they ask about; ``earlier`` and ``earlier_links`` are the
    answers of the earlier saves, which a later save may answer again. A
    link to any other principal is refused, so a submission cannot replace a
    ``represented-by`` row the sources stated. ``reopen`` lets an ``unknown``
    answer take back an earlier one
    (:func:`~katra.fact_writes.check_fact_answers`). Two fact answers whose
    rows would disagree are refused (:func:`_refuse_disagreeing_facts`).
    """
    if links and catalog is None:
        raise NoCatalogError(
            "this report carries no assertion catalog, so it asked no link question"
        )
    answerable = {
        *asked_links,
        *(fold_principal(link.principal) for link in earlier_links),
    }
    for at, link in enumerate(links):
        if fold_principal(link.principal) not in answerable:
            raise ValueError(
                f"links[{at}]: this job asked no question about its principal"
            )
    check_fact_answers(facts, model, catalog, earlier, reopen=reopen)
    answered_before = {fact.key for fact in earlier}
    for at, fact in enumerate(facts):
        if fact.key not in asked and fact.key not in answered_before:
            raise ValueError(f"facts[{at}]: this job asked no question about its fact")
    if catalog is not None:
        for at, link in enumerate(links):
            if issues := _link_issues(catalog, model, link):
                raise ValueError(f"links[{at}]: {_LINK_REFUSALS[issues[0].code]}")
        _refuse_disagreeing_facts(facts, earlier, model, catalog)


def _link_issues(
    catalog: AssertionCatalog, model: SystemModel, link: LinkAnswer
) -> list[CatalogIssue]:
    """The issues that :func:`apply_answers` raises for ``link`` alone.

    Only the link step (:func:`_linked`) raises an issue for a link, so this
    runs that step and writes no fact row. A check of each link of a save
    then reads the catalog once for each link, and not the whole answer
    write.
    """
    _, issues, _ = _linked(catalog, model, [link], [], ())
    return issues


def _refuse_disagreeing_facts(
    facts: Sequence[FactAnswer],
    earlier: Sequence[FactAnswer],
    model: SystemModel,
    catalog: AssertionCatalog,
) -> None:
    """Refuse an answer whose row disagrees with a row another answer writes.

    The run writes the answers :func:`~katra.fact_answers.merged_facts` makes
    of the earlier answers and this submission's, so the check writes the same
    answers once. Two of the rows disagree where
    :func:`~katra.assertions.conflicts` finds a stated pair of predicates
    (:data:`~katra.assertions.CROSS_CONFLICTS`) with one row stating a control
    missing and the other stating it present. Each row is the answer's whose
    line it quotes (:func:`~katra.fact_answers.quotes_answer`). The service
    cannot know which of the two the submitter meant, as with two answers to
    one fact (:func:`~katra.fact_answers.refuse_repeated_facts`). A pair that
    the earlier answers alone already write is not this submission's to
    refuse.
    """
    merged = merged_facts(earlier, facts)
    new = _disagreeing_keys(catalog, model, merged) - _disagreeing_keys(
        catalog, model, earlier
    )
    if not new:
        return
    position = {fact.key: at for at, fact in enumerate(facts)}

    def order(key: UnknownKey) -> int:
        return position.get(key, len(facts))

    def named(key: UnknownKey) -> str:
        return f"facts[{position[key]}]" if key in position else "an earlier answer"

    one, other = min(
        (sorted(pair, key=order) for pair in new),
        key=lambda pair: [order(key) for key in pair],
    )
    raise ValueError(
        f"{named(one)} and {named(other)} state facts that cannot both hold, so"
        " the service cannot know which one is meant; change one of them"
    )


def _disagreeing_keys(
    catalog: AssertionCatalog, model: SystemModel, answers: Sequence[FactAnswer]
) -> set[frozenset[UnknownKey]]:
    """Each pair of answers, by key, whose rows disagree when written together.

    The check folds each answer's line and each row's quotes once, so the
    folds grow with the answers and the rows. The prefix compares grow with
    the rows times the answers. Only two rows about one subject can disagree
    (:func:`~katra.assertions.conflicts`), so the check compares the rows of
    each subject only.
    """
    written, _ = apply_answers(catalog, model, [], answers)
    lines = {answer.key: normalize(fact_line(answer)) for answer in answers}
    by_subject: defaultdict[str, list[tuple[Assertion, list[UnknownKey]]]] = (
        defaultdict(list)
    )
    # The observations read the catalog alone, so the graph of the model as
    # given serves, whether or not the catalog is projected into it.
    observations = RecordGraph.of_projected(model, written).observations()
    for entry, observation in zip(written.entries, observations, strict=True):
        if entry.predicate not in _PAIRED_PREDICATES:
            continue
        quotes = answer_quotes(observation)
        if keys := [
            key for key, line in lines.items() if quotes_answer(quotes, [line])
        ]:
            by_subject[entry.subject].append((entry, keys))
    return {
        frozenset((one, other))
        for rows in by_subject.values()
        for (first, ones), (second, others) in combinations(rows, 2)
        if disagree(first, second)
        for one in ones
        for other in others
        if one != other
    }


#: Each predicate of a :data:`~katra.assertions.CROSS_CONFLICTS` pair.
_PAIRED_PREDICATES: frozenset[PredicateName] = frozenset(
    name for pair in CROSS_CONFLICTS for name in pair
)


def _link_rows(
    catalog: AssertionCatalog,
    model: SystemModel,
    links: Sequence[LinkAnswer],
    text: str,
    digest: str,
    spans: Spans,
) -> tuple[AssertionCatalog, list[CatalogIssue]]:
    """The catalog with each link answer written as a stated ``represented-by`` row.

    An answer reaches every principal subject whose name folds to its own, and
    replaces any ``represented-by`` row already on it. An answer that reaches no
    principal, or names a component this model does not hold, writes nothing
    and comes back as an issue, so a reader sees why it did nothing. Each row
    written here has the origin ``answer``.
    """
    if not links:
        return catalog, []
    held = set(components(model))
    subjects = list(catalog.subjects)
    known = {subject.id for subject in subjects}
    principals = defaultdict(list)
    for subject in subjects:
        if subject.type == "principal":
            principals[fold_principal(subject.label)].append(subject.id)
    issues: list[CatalogIssue] = []
    answered: dict[str, Assertion] = {}
    for link, (start, end) in zip(links, spans, strict=True):
        targets = principals.get(fold_principal(link.principal), [])
        if not targets:
            issues.append(
                CatalogIssue(
                    code="unmatched-link",
                    message=f"no principal in this catalog is named"
                    f" {link.principal!r}, so the answer placed nothing",
                )
            )
            continue
        if link.element != NONE_OF_THESE and link.element not in held:
            issues.append(
                CatalogIssue(
                    code="unknown-link-element",
                    message=f"{link.element!r} is not a component of this model,"
                    f" so the answer for {link.principal!r} placed nothing",
                )
            )
            continue
        value = ABSENT if link.element == NONE_OF_THESE else link.element
        if value != ABSENT and value not in known:
            subjects.append(Subject(id=value, type="component", label=value))
            known.add(value)
        span = SupportSpan(
            source_label=ANSWERS_LABEL,
            digest=digest,
            start=start,
            end=end,
            quote=text[start:end],
        )
        for subject_id in targets:
            answered[subject_id] = Assertion(
                subject=subject_id,
                predicate="represented-by",
                value=value,
                basis="stated",
                origin="answer",
                support=[span],
            )
    entries = [
        *(
            entry
            for entry in catalog.entries
            if not (entry.predicate == "represented-by" and entry.subject in answered)
        ),
        *answered.values(),
    ]
    labels = {subject.id: subject for subject in subjects}
    return (
        catalog.model_copy(
            update={"subjects": subjects_of(entries, labels), "entries": entries}
        ),
        issues,
    )
