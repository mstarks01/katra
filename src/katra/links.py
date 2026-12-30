"""Link questions: which element of the model a principal is, asked and answered.

A fact about a principal reaches a graph element only through a stated
``represented-by`` row, and the sources almost never state one: over the
archive, 443 of 444 settled principal rows reached no element
(QA-2026-09-26-03-E2). The lanes still read those rows as evidence, but no
candidate rule and no scope check can place them. So a report asks the
submitter, one principal at a time, and a later job takes the answers back.

**The link rule lives here.** This module asks the questions, folds two
spellings of a principal into one, gives the line of each answer in the
answers Source, and writes the row of each answer.
:func:`~katra.fact_answers.composed_answers` writes the text of that Source,
and :func:`~katra.fact_writes.fact_rows` moves each row that a link answer
supersedes to the list of superseded rows.

**An answer is closed.** It names one component of the model, or
:data:`NONE_OF_THESE`. No model reads it: code composes the answers into a
Source so the gate can check the quote like any other, and code writes the
``represented-by`` row that quote supports. An answer to a question this
service asked settles the fact (#1225, the maintainer's decision of
2026-09-25). The ``represented-by`` rows of a Source on that principal stay
(ADR 0180, section 5): each one that states no value or disagrees with the
answer is superseded, and one that repeats the answer stays live.

**A question is derived, never stored.** :func:`link_questions` reads the
typed graph of a report's own catalog and model, as :mod:`katra.open_facts`
does, so it cannot drift from the rows it asks about.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict, Field, field_validator

from katra.assertions import (
    ABSENT,
    ANSWER_ISSUES,
    CATALOG_REFUSALS,
    SUBJECT_PREFIXES,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    CatalogIssue,
    CatalogIssueCode,
    IdentityParts,
    Subject,
    SupportSpan,
    assertion_id,
    identity_parts,
    settled,
    subjects_of,
    writes_an_answer,
)
from katra.characters import plain_name
from katra.claims import UnknownKey
from katra.fact_answers import (
    ControlLines,
    FactAnswer,
    composed_answers,
    merged_facts,
    refuse_repeated_facts,
)
from katra.fact_writes import (
    Displaced,
    answer_spans,
    answered_model,
    check_fact_answers,
    every_row,
    fact_rows,
    refuse_disagreeing_facts,
)
from katra.graph_api import SystemGraph, graph_element_names, graph_endpoint_nodes
from katra.sections import PlanSection, plan_sections, sections_of
from katra.sources import ANSWERS_LABEL, Source, source_texts
from katra.system_model import (
    ELEMENT_ID_MAX_CHARS,
    PLAIN_ID_RE,
    SystemModel,
    id_prefix,
)
from katra.validation import ValidationIssue, validate

__all__ = [
    "ANSWERS_LABEL",
    "MAX_HELD_LINKS",
    "MAX_LINK_ANSWERS",
    "NONE_OF_THESE",
    "AnswerLosses",
    "AnswersLostError",
    "LinkAnswer",
    "LinkQuestion",
    "LostPlace",
    "LostRow",
    "NoCatalogError",
    "answer_losses",
    "answered_record",
    "apply_answers",
    "check_answers",
    "fold_principal",
    "link_options",
    "link_questions",
    "merged_facts",
    "merged_links",
    "new_model_issues",
    "refuse_answers_source",
    "refuse_service_fields",
    "resumed_sources",
    "tried_losses",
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


def _composed(
    links: Sequence[LinkAnswer], facts: Sequence[FactAnswer], controls: ControlLines
) -> tuple[str, list[SupportSpan], list[SupportSpan]]:
    """The answers Source's text, and the span of each link answer's line and
    of each fact answer's line in it
    (:func:`~katra.fact_answers.composed_answers`)."""
    text, link_at, fact_at = composed_answers(
        [_line(link) for link in links], facts, controls
    )
    return text, answer_spans(text, link_at), answer_spans(text, fact_at)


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
    Control writes with the Control's name
    (:func:`~katra.fact_answers.composed_answers`). A caller may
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

    The new answers go over the parent's, and the answers Source is composed
    from the merged set.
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


def link_options(graph: SystemGraph) -> tuple[str, ...]:
    """Each element ID that a link answer may name, in model order: each
    element that a Data Flow can run between
    (:func:`~katra.graph_api.graph_endpoint_nodes`)."""
    return tuple(node.id for node in graph_endpoint_nodes(graph))


def link_questions(graph: SystemGraph) -> tuple[LinkQuestion, ...]:
    """Every principal with a settled fact and no unscoped link, the most
    rows first.

    A principal already answered, by a source or by an earlier answer, holds a
    settled ``represented-by`` row with no scope and is not asked again; "none
    of these" settles one as ``absent``. An answer writes its row with no scope,
    so a row of one scope settles nothing here. The element that a principal is
    in staging does not say what it is in production. The link of one
    spelling of a principal does not end the question of another spelling,
    because a rule reads a fact and its link on one subject. A
    ``represented-by`` row is the link and not a fact that an answer places, so
    :attr:`LinkQuestion.rows` does not count it. An answer may name each element
    of :func:`link_options`. A job with no catalog has no subject, so it asks
    nothing.
    """
    rows: dict[str, int] = defaultdict(int)
    first: dict[str, str] = {}
    settled_counts = Counter(
        observation.subject
        for observation in graph.observations()
        if observation.settled and observation.predicate != "represented-by"
    )
    for subject in graph.subject_nodes():
        if subject.type != "principal":
            continue
        if graph.facts(subject.id, "represented-by", scope=()).settled:
            continue
        facts = settled_counts[subject.id]
        if facts:
            key = fold_principal(subject.label)
            rows[key] += facts
            first.setdefault(key, subject.label)
    options = link_options(graph)
    named: dict[str, list[str]] = defaultdict(list)
    for element_id, name in graph_element_names(graph).items():
        if element_id in options:
            named[fold_principal(name)].append(element_id)
    return tuple(
        LinkQuestion(
            key=key,
            principal=first[key],
            rows=count,
            options=options,
            suggested=named[key][0] if len(named[key]) == 1 else None,
        )
        for key, count in sorted(rows.items(), key=lambda item: (-item[1], item[0]))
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

    A fact answer about an attribute is written onto the model, by
    :func:`~katra.fact_writes.answered_model`, and also as a row for a pair of
    :data:`~katra.assertions.EQUIVALENT_FACTS`. One about a subject has no row.
    Both still quote their lines of the answers Source. A
    question-kind answer writes a row for each part it answers.
    """
    answered, issues, _ = _applied(catalog, model, links, facts, controls)
    return answered, issues


def _applied(
    catalog: AssertionCatalog,
    model: SystemModel,
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines,
) -> tuple[AssertionCatalog, list[CatalogIssue], list[Displaced]]:
    """:func:`apply_answers`, with each answer that another one keeps out."""
    linked, issues, link_rows, spans = _linked(catalog, model, links, facts, controls)
    answered, unmatched, displaced = fact_rows(linked, model, facts, spans, link_rows)
    return answered, [*issues, *unmatched], displaced


def answered_record(
    record: AssertionRecord,
    model: SystemModel,
    sources: Mapping[str, str],
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines,
    *,
    sections: Collection[PlanSection],
) -> AssertionRecord:
    """``record`` with every answer written in, and the gate run on the result.

    The run calls it in ``prepare``, and :func:`tried_losses` calls it before
    the service stores the answers. ``model`` holds the answers already
    (:func:`~katra.fact_writes.answered_model`). ``sources`` maps each label to
    its text, the answers Source among them, and ``sections`` is each section
    of the plan of the job.

    A held record is gated only after the write: the catalog of a resumed job
    holds the answer rows of its parent, and their quotes read the answers
    Source that the parent composed until this function writes them again. The
    record carries the issues of its parent, and each answer is applied again,
    so what placed nothing comes from this write alone.
    """
    written, unplaced = apply_answers(record.catalog, model, links, facts, controls)
    return AssertionRecord.over(
        written,
        model,
        sources,
        proposed=record.proposed,
        issues=[
            *(issue for issue in record.issues if issue.code not in ANSWER_ISSUES),
            *unplaced,
        ],
        quarantined=record.quarantined,
        sections=sections,
    )


@dataclass(frozen=True)
class LostRow:
    """One row that an answer wrote and the gate removed, by its assertion ID,
    with the codes that removed it."""

    answer: LinkAnswer | FactAnswer
    identity: str
    codes: tuple[CatalogIssueCode, ...]


@dataclass(frozen=True)
class LostPlace:
    """One answer that another answer of the set keeps out, because the two
    state two things about one fact."""

    answer: LinkAnswer | FactAnswer
    holder: LinkAnswer | FactAnswer
    #: The identity of the row that :attr:`answer` would write.
    row: IdentityParts
    #: The part of :attr:`answer` that is kept out, as its page asks it, or
    #: blank where the answer has no parts.
    part: str

    def repeats(self, other: LostPlace) -> bool:
        """Whether the two name one disagreement. An answer to another part of
        the same question, or another detail, does not change it."""
        return (
            self.row == other.row
            and _question(self.answer) == _question(other.answer)
            and _question(self.holder) == _question(other.holder)
            and _stated(self.holder) == _stated(other.holder)
        )


def _question(answer: LinkAnswer | FactAnswer) -> str | UnknownKey:
    """What ``answer`` answers: the key of a principal or of a fact."""
    if isinstance(answer, LinkAnswer):
        return fold_principal(answer.principal)
    return answer.key


def _stated(answer: LinkAnswer | FactAnswer) -> str:
    return answer.element if isinstance(answer, LinkAnswer) else answer.value


@dataclass(frozen=True)
class AnswerLosses:
    """What one set of answers loses, or nothing: a set applies in whole or
    not at all (ADR 0180, section 5)."""

    #: Each row of an answer that the gate removes.
    rows: tuple[LostRow, ...] = ()
    #: Each answer that writes no row because another answer holds its place.
    places: tuple[LostPlace, ...] = ()
    #: The assertion ID of each row of a Source that the record keeps without
    #: the answers and loses with them.
    sources: frozenset[str] = frozenset()
    #: Each issue that the answers bring to the System Model.
    model: tuple[ValidationIssue, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.rows or self.places or self.sources or self.model)

    def beyond(self, held: AnswerLosses) -> AnswerLosses:
        """These losses without each one that ``held`` has too. Where ``held``
        loses the whole catalog, each row of these is lost for that reason."""
        whole = {code for row in held.rows for code in row.codes} & CATALOG_REFUSALS
        return AnswerLosses(
            rows=tuple(
                row
                for row in self.rows
                if row not in held.rows and whole.isdisjoint(row.codes)
            ),
            places=tuple(
                lost for lost in self.places if not any(map(lost.repeats, held.places))
            ),
            sources=self.sources - held.sources,
            model=tuple(issue for issue in self.model if issue not in held.model),
        )


class AnswersLostError(RuntimeError):
    """A run would lose a part of its answers.

    The admission tries the whole set before it starts the job
    (:meth:`~katra.answer_state.AnswerState.answer`), so this is a defect of
    this service and fails the job. The message gives counts and codes, and no
    word of an answer.
    """

    def __init__(self, losses: AnswerLosses) -> None:
        codes: set[str] = {code for row in losses.rows for code in row.codes}
        codes |= {issue.code for issue in losses.model}
        super().__init__(
            f"the answers of this job do not apply in whole: {len(losses.rows)}"
            f" answer rows and {len(losses.sources)} rows of the sources are lost,"
            f" and the answered model has {len(losses.model)} new issues"
            f" ({', '.join(sorted(codes)) or 'no code'})"
        )


def new_model_issues(
    before: SystemModel, answered: SystemModel
) -> tuple[ValidationIssue, ...]:
    """Each issue of the validity gate in ``answered`` that ``before``, the
    model with no answer of this write, does not have."""
    issues = validate(answered)
    if not issues:
        return ()
    held = validate(before)
    return tuple(issue for issue in issues if issue not in held)


def answer_losses(
    held: AssertionRecord,
    after: AssertionRecord,
    model: SystemModel,
    sources: Mapping[str, str],
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines,
    *,
    sections: Collection[PlanSection],
) -> AnswerLosses:
    """What ``after`` lost of ``held`` and of the answers, where ``after`` is
    :func:`answered_record` of ``held`` and of the other arguments.

    A row of a Source that the record loses with no answer too, such as a row
    whose quote its Source does not hold, is no loss of the answers. Where the
    gate removes no row, each row of a Source stays and no issue names an
    answer that placed nothing, the answers lose nothing, and nothing more is
    computed.
    """
    removed = after.quarantined[len(held.quarantined) :]
    placed = all(issue.code not in ANSWER_ISSUES for issue in after.issues)
    if placed and not removed and _source_rows(held) == _source_rows(after):
        return AnswerLosses()
    written, _, displaced = _applied(held.catalog, model, links, facts, controls)
    answer_at = _answers_by_line(links, facts, controls)
    codes = {row.identity: tuple(row.codes) for row in removed}
    kept = {assertion_id(row) for row in after.catalog.entries if writes_an_answer(row)}
    rows = []
    for row in written.entries:
        identity = assertion_id(row)
        if not writes_an_answer(row) or identity in kept:
            continue
        span = row.support[0]
        # A row of an earlier run that no answer of this set writes again
        # quotes another answers Source, and the set loses nothing with it.
        answer = answer_at.get((span.digest, span.start))
        if answer is not None:
            rows.append(LostRow(answer, identity, codes.get(identity, ())))
    alone = answered_record(held, model, sources, (), (), (), sections=sections)
    return AnswerLosses(
        rows=tuple(rows),
        places=_lost_places(displaced, answer_at),
        sources=frozenset(_source_rows(alone) - _source_rows(after)),
    )


#: Each answer by the digest and the start of its line in the answers Source.
_AnswerLines = Mapping[tuple[str, int], LinkAnswer | FactAnswer]


def _answers_by_line(
    links: Sequence[LinkAnswer], facts: Sequence[FactAnswer], controls: ControlLines
) -> _AnswerLines:
    """The place of a line in the answers Source names the answer of the line."""
    _, link_spans, fact_spans = _composed(links, facts, controls)
    answers: list[LinkAnswer | FactAnswer] = [*links, *facts]
    return {
        (span.digest, span.start): answer
        for span, answer in zip((*link_spans, *fact_spans), answers, strict=True)
    }


def _lost_places(
    displaced: Sequence[Displaced], answer_at: _AnswerLines
) -> tuple[LostPlace, ...]:
    """Each pair of answers of ``displaced``, once. A link answer writes a row
    for each spelling of its principal, so one pair of lines can come more than
    once."""
    places = {}
    for lost in displaced:
        line, holder = lost.row.support[0], lost.holder
        answer = answer_at[line.digest, line.start]
        in_parts = isinstance(answer, FactAnswer) and answer.kind == "question"
        places[line.start, holder.start] = LostPlace(
            answer,
            answer_at[holder.digest, holder.start],
            identity_parts(lost.row),
            lost.part if in_parts else "",
        )
    return tuple(places.values())


def _source_rows(record: AssertionRecord) -> Counter[str]:
    """How many rows of the Sources the record holds of each assertion ID, live
    and superseded."""
    return Counter(
        assertion_id(row)
        for row in every_row(record.catalog).entries
        if not writes_an_answer(row)
    )


def tried_losses(
    model: SystemModel,
    record: AssertionRecord | None,
    sources: Sequence[Source],
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines,
    *,
    notes: bool,
) -> AnswerLosses:
    """What these answers lose in a run from ``model`` and ``record``.

    It takes the steps of the run in the order of the run: the answered model
    and its validity gate (:mod:`katra.pipeline`), then the answered record
    and its gate (:func:`answered_record`). It changes neither
    ``model`` nor ``record``. ``sources`` are the Sources of the run, the
    answers Source among them (:func:`with_link_answers`), and ``notes`` is
    false for a follow-up, as in the run.

    The run of a job with no ``record`` writes no row, so it loses none. Two
    answers can still state two things about one fact, so the trial writes them
    into an empty catalog and reads the places alone.
    """
    answered = answered_model(model, facts, notes=notes)
    issues = new_model_issues(model, answered)
    if record is None:
        empty = AssertionCatalog()
        _, _, displaced = _applied(empty, answered, links, facts, controls)
        lines = _answers_by_line(links, facts, controls)
        return AnswerLosses(places=_lost_places(displaced, lines), model=issues)
    # Only a job in sections has rows that name a section, and the bound on the
    # text of such a job bounds the split.
    split = {
        span.source_label
        for row in every_row(record.catalog).entries
        for span in row.support
        if span.section is not None
    }
    sections = plan_sections(
        {
            "label": source.label,
            "kind": source.kind,
            "start": section.start,
            "end": section.end,
        }
        for source in sources
        if source.label in split
        for section in sections_of(source)
    )
    texts = source_texts(sources)
    after = answered_record(
        record, answered, texts, links, facts, controls, sections=sections
    )
    losses = answer_losses(
        record, after, answered, texts, links, facts, controls, sections=sections
    )
    return replace(losses, model=issues)


def _linked(
    catalog: AssertionCatalog,
    model: SystemModel,
    links: Sequence[LinkAnswer],
    facts: Sequence[FactAnswer],
    controls: ControlLines,
) -> tuple[AssertionCatalog, list[CatalogIssue], list[Assertion], list[SupportSpan]]:
    """The link step of :func:`apply_answers`: the catalog with each link
    answer written, the issues of the links, the rows the links wrote, and
    the span of each fact answer's line in the composed answers Source. It
    reads the rows of both lists of the catalog as one
    (:func:`~katra.fact_writes.every_row`), as :func:`fact_rows` does."""
    _, link_spans, fact_spans = _composed(links, facts, controls)
    linked, issues, link_rows = _link_rows(every_row(catalog), model, links, link_spans)
    return linked, issues, link_rows, fact_spans


#: Why a link answer places nothing, by the issue :func:`apply_answers` raises
#: for it. The issue's own message repeats what the caller sent, which a
#: report may show its owner and a refusal never repeats.
# partial: no other code is about a link answer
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
    rows would disagree are refused
    (:func:`~katra.fact_writes.refuse_disagreeing_facts`). Such a pair needs
    an answer to a row, so a job with no catalog cannot hold one.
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
        refuse_disagreeing_facts(facts, earlier, model, catalog)


def _link_issues(
    catalog: AssertionCatalog, model: SystemModel, link: LinkAnswer
) -> list[CatalogIssue]:
    """The issues that :func:`apply_answers` raises for ``link`` alone.

    Only the link step (:func:`_linked`) raises an issue for a link, so this
    runs that step and writes no fact row. A check of each link of a save
    then reads the catalog once for each link, and not the whole answer
    write.
    """
    _, issues, _, _ = _linked(catalog, model, [link], [], ())
    return issues


def _link_rows(
    catalog: AssertionCatalog,
    model: SystemModel,
    links: Sequence[LinkAnswer],
    spans: Sequence[SupportSpan],
) -> tuple[AssertionCatalog, list[CatalogIssue], list[Assertion]]:
    """The catalog with each link answer written as a stated ``represented-by``
    row, the issues of the links, and the rows written.

    An answer reaches every principal subject whose name folds to its own. Where
    a Source settles the link of one of them, the answer reaches the others
    only, so it does not replace a link that nobody asked about. An
    answer that reaches no principal, or names a component this model does not hold,
    writes nothing and comes back as an issue, so a reader sees why it did
    nothing. Each row written here has the origin ``answer``. **The answer
    deletes no row of a Source**: each ``represented-by`` row of a Source on
    the principal stays, and :func:`~katra.fact_writes.fact_rows` moves it to
    the list of superseded rows where the answer supersedes it. An answer row
    of an earlier run on the principal is written again at the place of the
    first one, and each other answer row on that principal is deleted.
    """
    if not links:
        return catalog, [], []
    held = {element.id for element in model.zoned_elements()}
    subjects = list(catalog.subjects)
    known = {subject.id for subject in subjects}
    principals = defaultdict(list)
    for subject in subjects:
        if subject.type == "principal":
            principals[fold_principal(subject.label)].append(subject.id)
    spelled = (principals.get(fold_principal(link.principal), ()) for link in links)
    several = any(len(spellings) > 1 for spellings in spelled)
    stated = _linked_by_sources(catalog) if several else set[str]()
    issues: list[CatalogIssue] = []
    answered: dict[str, Assertion] = {}
    for link, span in zip(links, spans, strict=True):
        targets = principals.get(fold_principal(link.principal), [])
        targets = [name for name in targets if name not in stated] or targets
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
        for subject_id in targets:
            answered[subject_id] = Assertion(
                subject=subject_id,
                predicate="represented-by",
                value=value,
                basis="stated",
                origin="answer",
                support=[span],
            )
    entries: list[Assertion] = []
    placed: set[str] = set()
    for entry in catalog.entries:
        earlier = (
            entry.predicate == "represented-by"
            and entry.subject in answered
            and writes_an_answer(entry)
        )
        if not earlier:
            entries.append(entry)
        elif entry.subject not in placed:
            entries.append(answered[entry.subject])
            placed.add(entry.subject)
    entries += [row for subject, row in answered.items() if subject not in placed]
    labels = {subject.id: subject for subject in subjects}
    return (
        catalog.model_copy(
            update={"subjects": subjects_of(entries, labels), "entries": entries}
        ),
        issues,
        list(answered.values()),
    )


def _linked_by_sources(catalog: AssertionCatalog) -> set[str]:
    """Each subject whose link with no scope the Sources settle, whatever an
    answer says."""
    sources = [row for row in catalog.entries if not writes_an_answer(row)]
    return {
        row.subject
        for row in settled(catalog.model_copy(update={"entries": sources}))
        if row.predicate == "represented-by" and not row.scope
    }
