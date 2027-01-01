"""What an answer to one open fact is: its key, its kind, and its line.

A ``needs-info`` verdict names the facts an answer would settle (#1225). A
:class:`FactAnswer` answers one of them, and every surface that takes answers
reads it through this module.

**Five kinds of fact, one key.** A key names one fact in one of five
spellings, as :attr:`~katra.claims.UnknownRef.spellings` reads
them, and :func:`fact_kind` says which.

* An **attribute** of an element the model left ``unknown``. The answer is
  written onto the model the resumed run analyses, and the element's notes say
  the submitter answered it. For a pair of
  :data:`~katra.assertions.EQUIVALENT_FACTS`, the answer also writes a stated
  row of the predicate.
* An **assertion** row the sources left open. The answer is a new stated row
  that quotes its line of the answers Source. Each row of a Source at that
  place that states no value, or that disagrees with the answer, goes to the
  list of superseded rows.
* A **question** of one of the kinds in
  :data:`~katra.question_kinds.QUESTION_KINDS`, about one element.
  Each part of the kind is a predicate (ADR 0117), so the answer writes a
  stated row for each part it answers (:func:`part_answers`), quoting its line
  of the answers Source, and the lanes read it in both forms.
* A free-text **subject** where no kind fits. Nothing structured can hold the
  answer, so it reaches the lanes only as its line of the answers Source.
* A **capability** of the whole application, answered yes or no. The answer
  replaces what the sources stated about it with a statement on the model
  that quotes its line of the answers Source.

**An answer's line fits the span that quotes it.** :func:`fact_line` writes
each answer as one line of the answers Source. The admission check refuses
an answer longer than :func:`~katra.answer_forms.answer_limit`,
which keeps the line, with the longest detail, within
:data:`~katra.system_model.EXCERPT_MAX_CHARS`.

**An answer of** ``unknown`` **says the submitter does not know.** It writes
nothing structured, the fact stays open, and it covers no finding. It reaches
the lanes as its line of the answers Source.

An answer to a question this service asked settles the fact, even against the
sources (the maintainer's decision of 2026-09-25 on #1225).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from katra import graph_api
from katra.assertions import (
    FACET_ANSWERS,
    UNKNOWN,
    PredicateName,
    writes_an_answer,
)
from katra.capabilities import CAPABILITIES
from katra.characters import (
    REFUSED_CHARACTER_KINDS,
    as_plain_name,
    plain_name,
    quotable,
)
from katra.claims import (
    CONDITIONAL_GROUNDS,
    UNKNOWN_KEY_FIELDS,
    Ground,
    RuledClaim,
    Spelling,
    UnknownKey,
    UnknownRef,
)
from katra.credentials import credential_hit
from katra.graph_api import SystemGraph
from katra.grounding import normalize
from katra.open_facts import element_names, label_of, routed
from katra.parsing import table_entry
from katra.question_kinds import QUESTION_KINDS, Facet, parse_question_kind
from katra.sources import ANSWERS_LABEL
from katra.system_model import ABSENT_WORD
from katra.validation import ambiguous_lead

__all__ = [
    "CREDENTIAL_ANSWER",
    "FACT_VALUE_MAX_CHARS",
    "MAX_FACT_ANSWERS",
    "MAX_HELD_FACTS",
    "STORED",
    "ControlLines",
    "FactAnswer",
    "FactKind",
    "FactRecord",
    "FactRole",
    "FactStatus",
    "RecordedFact",
    "SkipKey",
    "Spans",
    "answer_facets",
    "answer_quotes",
    "answered_keys",
    "answered_row",
    "asked_facets",
    "attribute_place",
    "composed_answers",
    "control_answer_issue",
    "control_line",
    "covers",
    "detail_note",
    "fact_kind",
    "fact_label",
    "fact_line",
    "fact_record",
    "fact_status",
    "facts_named",
    "joined",
    "kept_after",
    "key_ref",
    "known_content",
    "left_of",
    "merged_facts",
    "needed_facets",
    "needs_of",
    "overlap",
    "own_part",
    "part_answers",
    "quotes_answer",
    "reads_fact",
    "refuse_repeated_facts",
    "routed_facts",
    "same_information",
    "sent_ref",
    "split_by",
    "stated_spans",
    "with_element",
    "without_part",
]


#: How many fact answers one submission carries. The largest of the 202
#: archived reports asks 97 fact questions, so this bounds the body above any
#: real use. A report can ask more than this, so its follow-up saves its
#: answers in batches (ADR 0070).
MAX_FACT_ANSWERS = 200

#: How many fact answers one job holds across every save: the answers the
#: pause and the report's follow-up gathered, and the facts its pause showed.
#: The largest archived job can hold 359: 262 questions a pause lists (case 09,
#: both frameworks) and 97 a report asks. At this ceiling one list of the
#: widest answers is 1.7 MB and validates in 0.11 s; at ten times it, 16.7 MB
#: and 1.1 s. A job record holds four such lists, and each read validates
#: them. The deployment's source limits bound the answers' text as well,
#: because every answer is a line of the answers Source.
MAX_HELD_FACTS = 5 * MAX_FACT_ANSWERS

#: The longest detail one answer carries: a sentence, not a description.
MAX_DETAIL_CHARS = 300

#: What a save skips for now: an early question's fact key, or a link
#: question's key, the :func:`~katra.links.fold_principal` of its principal.
#: A skip of a link places nothing and never means "none of these".
SkipKey = UnknownKey | Annotated[str, StringConstraints(min_length=1, max_length=200)]


#: The five kinds of fact are the five spellings of a reference to one.
FactKind = Spelling


#: The validation context of an answer that the service reads back: a record
#: that a store holds, or an answer that a run's state carries. An answer read
#: back keeps what the service admitted, so a rule that judges a submission,
#: or a later change to a facet's wording, never makes it unreadable.
STORED: Mapping[str, bool] = MappingProxyType({"stored": True})


def read_back(info: ValidationInfo) -> bool:
    """True where the service reads back an answer it admitted earlier.

    **The one reader of "is this a submission or a read-back".** Each rule
    that judges a submission asks it, and applies only to a submission.
    """
    return bool(info.context and info.context.get("stored"))


#: The longest value of one answer to an open fact.
FACT_VALUE_MAX_CHARS = 1000

#: The refusal of a submitted answer that holds a credential shape.
CREDENTIAL_ANSWER = (
    "This answer looks like a credential. Do not put a secret in an answer."
    " Describe the control instead."
)


def control_answer_issue(value: str) -> str | None:
    """Why an answer to a control field is refused, or ``None``.

    A value that opens with a negation other than ``none``, or with a doubt
    (:func:`~katra.validation.ambiguous_lead`), does not say which state the
    submitter means, so the submitter chooses one.
    """
    if not value.strip():
        return (
            f"the answer is empty: write {UNKNOWN!r} where nobody knows, which is"
            " a value an analyst can act on"
        )
    lead = ambiguous_lead(value)
    if lead is None:
        return None
    return (
        f"the answer opens with {lead!r}: write {ABSENT_WORD!r} where there is"
        f" none, {UNKNOWN!r} where nobody knows, and otherwise name the"
        " mechanism first"
    )


def _facet_words(asked: Sequence[Facet], facets: Mapping[str, str]) -> str:
    """The value of a facet answer, one facet a clause, in the order of
    ``asked``, the facets of its kind.

    **The one writer of a facet answer's value**: a new answer and the merge
    of two answers (:func:`merged_facts`) both take it from here."""
    given = [facet for facet in asked if facet.id in facets]
    if all(facets[facet.id] == UNKNOWN for facet in given):
        return UNKNOWN
    return "; ".join(f"{facet.question} {facets[facet.id]}" for facet in given)


def sent_ref(key: Any) -> UnknownRef | None:
    """A key of a request as the reference that it spells, with each part inside
    its bound, or ``None`` for a value of another shape, which the type of the
    field refuses. :func:`key_ref` keeps each key that it reads, so a request
    passes this first."""
    if not isinstance(key, list | tuple) or len(key) != len(UNKNOWN_KEY_FIELDS):
        return None
    return UnknownRef.model_validate(dict(zip(UNKNOWN_KEY_FIELDS, key, strict=True)))


class FactAnswer(BaseModel):
    """One submitter answer to one open fact, named by the fact's key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: UnknownKey
    value: str = Field(min_length=1, max_length=FACT_VALUE_MAX_CHARS)
    #: A ``facets`` kind's answer: each facet's ID and one of
    #: :data:`FACET_ANSWERS` or ``unknown``. The service writes ``value`` from
    #: it, so a submission sends one or the other. An empty map beside a
    #: ``detail`` is a note alone (:attr:`only_note`), for a fact of each kind.
    #: An empty map with no ``detail`` takes the held note away
    #: (:attr:`takes_note`).
    facets: dict[str, str] | None = None
    #: The submitter's own words beside a closed answer: an exception, a scope
    #: or a detail the answer alone would overstate, such as "yes, except the
    #: public status endpoint" (ADR 0073). It is part of the answer's line of
    #: the answers Source, so the analysis reads it as the submitter's words;
    #: no code reads a fact out of it.
    detail: str = Field(default="", max_length=MAX_DETAIL_CHARS)

    @model_validator(mode="before")
    @classmethod
    def _facet_value(cls, data: Any, info: ValidationInfo) -> Any:
        """Write ``value`` from ``facets``, one facet a clause, in the kind's order.

        :func:`_facet_words` writes it, at admission. An answer read back
        under :data:`STORED` keeps the value it holds. A fact of each kind
        takes an empty map (:attr:`only_note`).
        """
        if read_back(info) or not isinstance(data, dict):
            return data
        if not isinstance(data.get("facets"), dict):
            # The type of the field refuses each value but a map and ``None``.
            return data
        facets, key = data["facets"], data.get("key")
        question = ""
        if isinstance(key, list | tuple) and len(key) == len(UNKNOWN_KEY_FIELDS):
            question = dict(zip(UNKNOWN_KEY_FIELDS, key, strict=True))["question"]
        name = parse_question_kind(question)
        asked = () if name is None else QUESTION_KINDS[name].facets
        if not asked and facets != {}:
            raise ValueError("facets answer only a question kind that has facets")
        ids = {facet.id for facet in asked}
        for facet, answer in facets.items():
            if facet not in ids:
                raise ValueError(
                    f"{question!r} has no facet by that ID; its facets are"
                    f" {', '.join(sorted(ids))}"
                )
            if answer not in (*FACET_ANSWERS, UNKNOWN):
                raise ValueError(
                    f"the answer to {facet!r} is not one of"
                    f" {', '.join(FACET_ANSWERS)} or {UNKNOWN}"
                )
        value = _facet_words(asked, facets)
        if data.get("value") not in (None, value):
            raise ValueError("the service writes a facet answer's value")
        return {**data, "value": value}

    @field_validator("key", mode="before")
    @classmethod
    def _one_spelling(cls, key: Any, info: ValidationInfo) -> Any:
        """Bound each part, and blank every part the fact's spelling does not read.

        Two keys that differ only in a part nobody reads name one fact, and
        :func:`merged_facts` would keep both. A key that
        uses more than one spelling is left as sent, for the check to refuse.
        A submission's subject must be :func:`~katra.characters.quotable`;
        an answer read back keeps its subject, which :func:`fact_line` folds.
        """
        ref = sent_ref(key)
        if ref is None:
            return key
        match ref.spellings:
            case ("question",):
                read = {"element_id": ref.element_id, "question": ref.question}
            case ("attribute",):
                read = {"element_id": ref.element_id, "attribute": ref.attribute}
            case ("assertion",):
                read = {"assertion": ref.assertion}
            case ("subject",):
                if not (read_back(info) or quotable(ref.subject)):
                    raise ValueError(
                        "a subject is one line, with no double quote and no"
                        f" {REFUSED_CHARACTER_KINDS} character"
                    )
                read = {"subject": ref.subject}
            case ("capability",):
                read = {"capability": ref.capability}
            case _:
                return ref.key
        return tuple(read.get(part, "") for part in UNKNOWN_KEY_FIELDS)

    @field_validator("value")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return plain_name(value)

    @field_validator("detail")
    @classmethod
    def _one_line_detail(cls, detail: str) -> str:
        return plain_name(detail) if detail.strip() else ""

    @field_validator("value", "detail")
    @classmethod
    def _holds_no_credential(cls, text: str, info: ValidationInfo) -> str:
        """Refuse a submitted answer that holds a credential shape.

        The answer becomes a line of the answers Source, which the next run
        sends to the model vendor and the job store keeps. The scan is
        :func:`~katra.credentials.credential_hit`, and an answer read back
        keeps what the service admitted.
        """
        if not read_back(info) and credential_hit(text):
            raise ValueError(CREDENTIAL_ANSWER)
        return text

    @property
    def kind(self) -> FactKind:
        return fact_kind(self.key)

    @property
    def known(self) -> bool:
        """False where the submitter answered that they do not know, and where
        the answer is a note alone (:attr:`only_note`)."""
        return self.value != UNKNOWN

    @property
    def only_note(self) -> bool:
        """True where the answer is about the note alone and answers nothing. It
        does not say that the submitter does not know."""
        return self.facets == {}

    @property
    def takes_note(self) -> bool:
        """True where the answer takes the held note away. Only a request holds
        such an answer: :func:`merged_facts` applies it and keeps none."""
        return self.only_note and not self.detail

    @property
    def settles(self) -> bool:
        """True where the answer settles its fact for a finding that waits on it.

        A facet answer settles it only once every facet has an answer other
        than "I don't know": a finding names the kind, not a facet, so a
        facet left unknown can be the one it waits on.
        """
        if self.facets is None or self.only_note:
            return self.known
        return all(
            self.facets.get(facet.id, UNKNOWN) != UNKNOWN
            for facet in answer_facets(self.key)
        )


@lru_cache(maxsize=8192)
def key_ref(key: UnknownKey) -> UnknownRef:
    """The key as an unvalidated :class:`~katra.claims.UnknownRef`.

    **The one reader of "which part of a key is which".** A caller reads the
    key's parts by name, or its :attr:`~katra.claims.UnknownRef.spellings`.
    The reference is shared between callers and read, never written: one
    build of the early list reads each key many times over.
    """
    return UnknownRef.model_construct(
        None, **dict(zip(UNKNOWN_KEY_FIELDS, key, strict=True))
    )


def with_element(key: UnknownKey, element_id: str) -> UnknownKey:
    """``key`` with its element part replaced by ``element_id``, read through
    :func:`key_ref`."""
    return key_ref(key).model_copy(update={"element_id": element_id}).key


def attribute_place(key: UnknownKey) -> tuple[str, str]:
    """The element and the attribute that a key names, by name.

    Blank parts for a key that names no attribute, so a caller asks
    :func:`fact_kind` first where the kind matters.
    """
    ref = key_ref(key)
    return ref.element_id, ref.attribute


def fact_kind(key: UnknownKey) -> FactKind:
    """Which of the five kinds of fact this key names.

    Read off :attr:`~katra.claims.UnknownRef.kind`, so a label, a
    group and an answer name one kind for one key.
    """
    return key_ref(key).kind


def fact_label(key: UnknownKey, graph: SystemGraph) -> str:
    """What a person reads for one fact: the label its question shows.

    A refusal names a fact by this rather than by its six-part key, which
    means nothing on a page. The observations of ``graph`` word an assertion.
    """
    return label_of(key_ref(key), element_names(graph), graph)


#: How each sentence of an answer's line ends: the closing double quote of
#: the submitter's words, then a full stop. :func:`stated_spans` finds the
#: words by it.
_WORDS_END = '".'


def fact_line(fact: FactAnswer) -> str:
    """The answer as its line of the answers Source, which its span quotes.

    A detail follows the answer in the submitter's own words (ADR 0073). A
    detail alone (:attr:`FactAnswer.only_note`) states no answer.
    """
    ref = key_ref(fact.key)
    unanswered = "has no answer"
    if fact.kind == "attribute":
        head, answered = f"The {ref.attribute} of {ref.element_id}", "is"
    elif fact.kind == "assertion":
        head, answered = f"The open question {ref.assertion}", "is answered"
    else:
        if fact.kind == "capability":
            asked = table_entry(CAPABILITIES, ref.capability).question
        elif fact.kind == "question":
            kind = table_entry(QUESTION_KINDS, ref.question)
            asked = kind.template.format(element=ref.element_id)
        else:
            asked = _phrase(ref.subject)
        head, answered = f'Asked "{asked}",', "the answer is"
        unanswered = "there is no answer"
    if fact.only_note:
        return f"{head} {unanswered}.{detail_note(fact.detail)}"
    return f'{head} {answered} "{fact.value}{_WORDS_END}{detail_note(fact.detail)}'


def stated_spans(fact: FactAnswer) -> tuple[tuple[int, int], ...]:
    """Where the normalized :func:`fact_line` holds the answer's own words: its
    value, and its detail where it has one.

    Half-open offsets into ``normalize(fact_line(fact))``. A Control's line
    starts with that line (:func:`control_line`), so they hold there too. Each
    word sits between double quotes, and :func:`~katra.grounding.normalize`
    folds one character at a time and collapses whitespace. So the text up to
    a double quote normalizes to the head of the normalized line.
    """
    line = fact_line(fact)
    ends = [len(line) - len(detail_note(fact.detail)) - len(_WORDS_END)]
    words = [fact.value]
    if fact.only_note:
        ends, words = [], []
    if fact.detail:
        ends.append(len(line) - len(_WORDS_END))
        words.append(fact.detail)
    return tuple(
        (len(normalize(line[: end - len(word)])), len(normalize(line[: end + 1])) - 1)
        for word, end in zip(words, ends, strict=True)
    )


def answer_quotes(entry: graph_api.Observation) -> tuple[str, ...]:
    """The quote of each span of ``entry`` on the answers Source, as
    :func:`~katra.grounding.normalize` folds it, or none where ``entry`` is
    no answer row. :func:`quotes_answer` reads them."""
    if not writes_an_answer(entry):
        return ()
    return tuple(
        normalize(quote) for label, quote in entry.support if label == ANSWERS_LABEL
    )


def quotes_answer(quotes: Sequence[str], lines: Sequence[str]) -> bool:
    """Whether the answer row of ``quotes`` (:func:`answer_quotes`) is one
    that one of ``lines`` wrote.

    The writer gives each
    row an answer writes a span on the whole line of the answers Source that
    wrote the fact: the answer's own line (:func:`fact_line`), or a Control's
    line of it, which starts with that line (:func:`control_line`). So a row
    rests on an answer where its quote starts with the answer's line, and a
    row at the same place that another answer wrote quotes another line.
    ``lines`` are normalized (:func:`~katra.grounding.normalize`). A caller
    that asks of many lines folds the quotes of each row once.
    """
    return any(quote.startswith(tuple(lines)) for quote in quotes)


def control_line(name: str, fact: FactAnswer) -> str:
    """A fact a Control writes as its line of the answers Source, which names
    the Control (ADR 0125)."""
    return f'{fact_line(fact)} From the Control "{_phrase(name)}".'


#: Each fact a Control writes, with the Control's name (ADR 0125).
ControlLines = Sequence[tuple[str, FactAnswer]]

#: The half-open offsets of each line of the answers Source.
Spans = tuple[tuple[int, int], ...]


def composed_answers(
    links: Sequence[str], facts: Sequence[FactAnswer], controls: ControlLines
) -> tuple[str, Spans, Spans]:
    """The answers Source's text, and where each answer's line sits in it.

    ``links`` is the line of each link answer, and the lines start with them.
    Each Control line follows the link lines. A fact of ``facts`` that a
    Control line writes quotes that line and has no line of its own, so a
    fact an own answer changed keeps the Control's line beside its own. The
    two spans are the spans of ``links`` and of ``facts``, in their order.
    """
    lines = list(links)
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


def _phrase(value: str) -> str:
    """``value`` as a phrase that its double quotes hold on one line.

    A submission's key admits only a :func:`~katra.characters.quotable`
    subject, and this returns it unchanged. An answer read back under
    :data:`STORED` keeps the subject it holds, which an earlier rule admitted.
    This folds each run of white space in such a value into one space, takes
    out each character that a plain name refuses
    (:func:`~katra.characters.as_plain_name`), and writes each double quote as
    a single quote, so the line says what its key says.
    """
    if quotable(value):
        return value
    return "".join(
        "'" if '"' in normalize(char) else char
        for char in as_plain_name(" ".join(value.split()))
    )


def detail_note(detail: str) -> str:
    """The sentence a detail adds after an answer, or nothing (ADR 0073).

    The answers Source and the model's element notes both read it, so the two
    word a detail alike.
    """
    return f' The submitter adds: "{detail}{_WORDS_END}' if detail else ""


def answer_facets(key: UnknownKey) -> tuple[Facet, ...]:
    """The facets a question kind is answered in, or empty."""
    name = (
        parse_question_kind(key_ref(key).question)
        if fact_kind(key) == "question"
        else None
    )
    return () if name is None else QUESTION_KINDS[name].facets


def part_answers(fact: FactAnswer) -> tuple[tuple[PredicateName, str], ...]:
    """Each predicate a question-kind answer names, with what it answers that part.

    Each part comes from :attr:`~katra.question_kinds.QuestionKind.parts`
    (ADR 0117). A facet the answer leaves out reads ``unknown``, and a
    ``choice`` kind's one part reads the answer's value.
    Empty for every other fact, and for a kind this table no longer holds.
    """
    name = parse_question_kind(key_ref(fact.key).question)
    if fact.kind != "question" or name is None:
        return ()
    given = fact.facets or {}
    return tuple(
        (predicate, fact.value if facet is None else given.get(facet, UNKNOWN))
        for facet, predicate in QUESTION_KINDS[name].parts
    )


def answered_row(
    observations: Sequence[graph_api.Observation], identity: str
) -> graph_api.Observation | None:
    """The row an answer to the open place ``identity`` writes over, if any.

    **The one reader of "which row does this answer settle".**
    ``observations`` are each observation of a job in record order
    (:meth:`~katra.graph_api.SystemGraph.observations`). The writer of the
    answers gives the rows of both lists of the catalog
    (:func:`~katra.fact_writes.every_row`), so there a superseded row counts
    by the same rules. ``identity`` names a place
    (:attr:`~katra.graph_api.Observation.place`). The row is the stated row an
    earlier answer wrote there, the open row there, or a side of a
    disagreement there: a row whose assertion ID is the ID of a disputed
    observation. The stated row of an earlier answer is the row a resumed
    job's checkpoint holds, and a later run writes it again, so that its quote
    reads the answers Source this run composed. A row the sources settled is none of
    these, so no answer names it. The earlier answer comes first, so a later
    answer writes over it and not beside it, whatever the catalog order. The
    open row comes before a side of a disagreement.
    """
    sides = {entry.id for entry in observations if entry.disputed}
    at_place = [entry for entry in observations if entry.place == identity]
    earlier = [entry for entry in at_place if writes_an_answer(entry)]
    unfilled = [entry for entry in at_place if entry.value == UNKNOWN]
    disagreeing = [entry for entry in at_place if entry.id in sides]
    return next(iter([*earlier, *unfilled, *disagreeing]), None)


def refuse_repeated_facts(facts: Sequence[FactAnswer]) -> None:
    """Refuse two answers to one open fact in one submission.

    Refused rather than resolved by order: the service cannot know which of the
    two the submitter meant.
    """
    keys = [fact.key for fact in facts]
    if len(set(keys)) != len(keys):
        raise ValueError("facts answers one open fact twice")


def merged_facts(
    earlier: Sequence[FactAnswer], later: Sequence[FactAnswer]
) -> list[FactAnswer]:
    """A resumed job's fact answers: the parent's, with the new ones over them.

    **A facet answer adds to the earlier one.** A page sends only the facets
    the submitter chose, so a facet the later answer leaves out keeps its
    earlier answer, and a later answer to a facet replaces it. A note alone
    replaces the note of the earlier answer, and an answer that takes the note
    away (:attr:`FactAnswer.takes_note`) leaves the rest of it. Every other answer
    replaces the earlier answer to its fact.
    """
    refuse_repeated_facts(later)
    merged = {fact.key: fact for fact in earlier}
    for fact in later:
        before = merged.get(fact.key)
        if fact is before:
            # Controls that state one fact share it, so it adds nothing.
            continue
        if fact.takes_note and (before is None or before.only_note):
            merged.pop(fact.key, None)
            continue
        if before and fact.only_note:
            fact = before.model_copy(update={"detail": fact.detail})
        elif fact.facets is not None and before and before.facets is not None:
            # A later facet answer that adds facets keeps the earlier detail
            # unless it gives one of its own.
            facets = {**before.facets, **fact.facets}
            detail = fact.detail or before.detail
            fact = _with_facets(fact, facets).model_copy(update={"detail": detail})
        merged[fact.key] = fact
    return list(merged.values())


def known_content(answer: FactAnswer | None) -> frozenset[tuple[str, str]]:
    """What an answer states, without its "I don't know" parts."""
    if answer is None:
        return frozenset()
    if answer.facets is not None:
        return frozenset(
            (facet, value) for facet, value in answer.facets.items() if value != UNKNOWN
        )
    return frozenset({("", answer.value)}) if answer.known else frozenset()


def same_information(one: FactAnswer | None, other: FactAnswer | None) -> bool:
    """Whether two answers to one fact tell an analysis the same: the same known
    content and the same detail. So "I don't know" tells the same as no
    answer."""
    details = ["" if answer is None else answer.detail for answer in (one, other)]
    return known_content(one) == known_content(other) and details[0] == details[1]


def reads_fact(key: UnknownKey, capabilities: Collection[str]) -> bool:
    """Whether frameworks that read ``capabilities`` read the fact of ``key``.
    They read each fact but an answer about another **Capability** (ADR 0182,
    rule 6)."""
    return fact_kind(key) != "capability" or key_ref(key).capability in capabilities


def _with_facets(fact: FactAnswer, facets: Mapping[str, str]) -> FactAnswer:
    """``fact`` with ``facets``, which passed the checks. They are not checked
    again: a job's Controls can merge thousands of them."""
    value = _facet_words(answer_facets(fact.key), facets)
    return fact.model_copy(update={"facets": dict(facets), "value": value})


def own_part(
    fact: FactAnswer, controlled: FactAnswer | None, own: FactAnswer | None
) -> FactAnswer | None:
    """What of ``fact`` the submitter answered, or ``None`` for nothing.

    ``fact`` holds a request over ``own``, the own answer that the job held,
    over ``controlled``, what the Controls write. A part that ``own`` holds is
    the submitter's, and so is a part that differs from the part of the
    Controls. A page can send a part of a Control back beside an answer to
    another part or beside a note, so another equal part is the Control's. An
    answer in one value has one part. A Control states no detail, so a detail is
    the submitter's, and it stays also where no part is
    (:attr:`FactAnswer.only_note`).
    """
    if controlled is None or fact.only_note:
        return fact
    if fact.facets is None or controlled.facets is None:
        held_value = own is not None and not own.only_note
        if held_value or fact.value != controlled.value:
            return fact
        return _with_facets(fact, {}) if fact.detail else None
    held = own.facets if own is not None and own.facets is not None else {}
    facets = {
        part: answer
        for part, answer in fact.facets.items()
        if part in held or controlled.facets.get(part) != answer
    }
    return _with_facets(fact, facets) if facets or fact.detail else None


def left_of(fact: FactAnswer, written: FactAnswer) -> FactAnswer | None:
    """``fact`` without what ``written``, which was merged into it
    (:func:`merged_facts`), wrote: each facet that it names, and its detail.
    ``None`` for nothing."""
    if written.facets is None:
        return None
    detail = "" if written.detail or written.takes_note else fact.detail
    if fact.facets is None:
        # Only a note alone merges into an answer in one value.
        return fact.model_copy(update={"detail": detail})
    facets = {part: a for part, a in fact.facets.items() if part not in written.facets}
    if not (facets or detail):
        return None
    return _with_facets(fact, facets).model_copy(update={"detail": detail})


def kept_after(fact: FactAnswer, written: FactAnswer) -> FactAnswer | None:
    """What stays of ``fact`` after ``written``, which was merged into it before,
    goes. It is :func:`left_of`, and a detail that ``written`` does not hold stays
    alone after an answer in one value goes: a later note added it."""
    if written.facets is None and fact.detail and not written.detail:
        return _with_facets(fact, {})
    return left_of(fact, written)


def without_part(fact: FactAnswer, facets: Collection[str]) -> FactAnswer | None:
    """``fact`` without its answer to each of ``facets``, or without its whole
    answer where ``facets`` is empty. The detail stays, also alone
    (:attr:`FactAnswer.only_note`). ``None`` for nothing."""
    left = {
        part: answer
        for part, answer in (fact.facets or {}).items()
        if facets and part not in facets
    }
    return _with_facets(fact, left) if left or fact.detail else None


def overlap(one: FactAnswer, other: FactAnswer) -> bool:
    """Whether two answers to one question both answer one part of it, or both
    hold a detail or take it away. An answer in one value has one part."""
    if all(answer.detail or answer.takes_note for answer in (one, other)):
        return True
    if one.facets is None or other.facets is None:
        return one.facets is other.facets
    return not one.facets.keys().isdisjoint(other.facets)


def joined(one: FactAnswer, other: FactAnswer) -> FactAnswer:
    """One answer with each part and the detail of two that do not
    :func:`overlap`."""
    # A value replaces an earlier note, so the note alone goes last.
    earlier, later = (other, one) if one.only_note else (one, other)
    (both,) = merged_facts([earlier], [later])
    return both


def split_by(
    fact: FactAnswer, controlled: FactAnswer | None
) -> tuple[FactAnswer | None, FactAnswer | None]:
    """``fact`` as what no Control states of it, and what ``controlled``, the
    fact that the Controls write, states too, whatever the values are. A detail
    with no part is stated by no Control, and states no part."""
    if controlled is None or fact.only_note or controlled.only_note:
        return fact, None
    if fact.facets is None or controlled.facets is None:
        return None, fact
    left = {part: a for part, a in fact.facets.items() if part not in controlled.facets}
    stated = {part: a for part, a in fact.facets.items() if part in controlled.facets}
    return (
        _with_facets(fact, left) if left else None,
        _with_facets(fact, stated) if stated else None,
    )


def answered_keys(answers: Sequence[FactAnswer]) -> frozenset[UnknownKey]:
    """The facts these answers answer in full, which a later list does not ask.

    An answer of "I don't know" answers its fact: asking it again after every
    save would ask a submitter who does not know until they stop. A facet
    answer answers its fact once every facet has an answer, "I don't know"
    included, so a later list still asks the facets left out. A note alone
    answers no fact.
    """
    return frozenset(
        answer.key
        for answer in answers
        if answer.facets is None
        or (
            not answer.only_note
            and {facet.id for facet in answer_facets(answer.key)}
            <= answer.facets.keys()
        )
    )


#: What became of one fact before the analysis: an answer said "I don't
#: know", an answer gave some facets and left the rest open, the submitter
#: skipped it, the pause showed it and it was left blank, an answer was given
#: and the analysis still found the finding open, or it was never shown.
FactStatus = Literal["unknown", "partial", "skipped", "unanswered", "answered", "open"]


def fact_status(
    key: UnknownKey,
    said: Mapping[UnknownKey, FactAnswer],
    shown: Collection[UnknownKey],
    skipped: Collection[SkipKey],
    facets: Sequence[str] = (),
) -> FactStatus:
    """What became of one fact before the analysis (#1542 F4).

    **The one reader of a fact's history**, which a report's conditions and
    its follow-up questions both read. ``said`` is every answer the run read,
    by key, ``shown`` every early question a page presented, and ``skipped``
    every question the submitter skipped and did not answer since. A skip is
    the submitter's act and is told apart from a question left blank, and a
    question the page never presented reads ``open``. ``facets`` are the
    parts a finding needs (:func:`needs_of`): an answer that covers them is
    ``answered`` for that finding, though other parts stay open.
    """
    answer = said.get(key)
    if answer is None or answer.only_note:
        if key in skipped:
            return "skipped"
        return "unanswered" if key in shown else "open"
    if covers(answer, facets):
        return "answered"
    return "partial" if answer.known else "unknown"


def needed_facets(key: UnknownKey, named: Collection[str]) -> tuple[str, ...]:
    """The facets of ``key``'s question kind that a need names, in the kind's order.

    **The one reader of "which part of a question does a finding need"** (ADR
    0073). ``named`` is what a dependency or a finding names: the facets it
    names that the kind has, or every facet the kind has where it names none
    of them, so the finding waits on the whole question (ADR 0112). Empty for
    a fact answered in one value.
    """
    every = tuple(facet.id for facet in answer_facets(key))
    return tuple(facet for facet in every if facet in named) or every


def needs_of(refs: Sequence[UnknownRef]) -> dict[UnknownKey, tuple[str, ...]]:
    """Each fact these references name, with the facets a finding needs of it.

    A fact named twice needs the facets of both, so a reference to the whole
    question makes the finding wait on the whole question.
    """
    needs: dict[UnknownKey, set[str]] = {}
    for ref in refs:
        needs.setdefault(ref.key, set()).update(needed_facets(ref.key, ref.facets))
    return {
        key: tuple(facet.id for facet in answer_facets(key) if facet.id in held)
        for key, held in needs.items()
    }


def facts_named(refs: Sequence[UnknownRef]) -> list[UnknownRef]:
    """Each fact these references name, once, in the order first named.

    The facts are :func:`needs_of`'s keys, so two rows routed to one attribute
    are one fact. A reference here carries no facets.
    """
    return [key_ref(key) for key in needs_of(refs)]


def routed_facts(
    refs: Iterable[UnknownRef], routes: Mapping[str, UnknownRef]
) -> list[UnknownRef]:
    """Each fact ``refs`` name, once, with each reference to an open row read
    as the fact it is asked as.

    ``routes`` is :func:`~katra.open_facts.fact_routes`'s, which
    :func:`~katra.open_facts.routed` reads; :func:`facts_named` then names
    each fact once.
    """
    return facts_named(routed(refs, routes))


#: Why a fact is in the record of facts of a Claim (ADR 0180, section 7): a
#: fact that the Lane Agent cited, a fact that the critic named, or a part of
#: a Question Kind that a fact of the critic names.
FactRole = Literal["ground", "related-unknown", "part"]


@dataclass(frozen=True)
class RecordedFact:
    """One fact of a record, as the question that asks it, with its role."""

    role: FactRole
    ref: UnknownRef


@dataclass(frozen=True)
class FactRecord:
    """Each fact that one ruled Claim rests on or waits on, and each ground of
    the Claim that cites no open fact (:func:`fact_record`)."""

    facts: tuple[RecordedFact, ...]
    #: Each ground outside :data:`~katra.claims.CONDITIONAL_GROUNDS`, in the
    #: order of :attr:`~katra.claims.Claim.grounds`. An open ground is a fact
    #: of the role ``ground``.
    settled: tuple[Ground, ...]

    def of(self, role: FactRole) -> list[UnknownRef]:
        """The facts of ``role``, in the order of the record."""
        return [fact.ref for fact in self.facts if fact.role == role]

    def needs(self) -> dict[UnknownKey, tuple[str, ...]]:
        """Each fact that the Claim waits on, with the facets of its parts:
        the facets that the finding needs of it (:func:`needs_of`)."""
        held: dict[UnknownKey, list[str]] = {
            ref.key: [] for ref in self.of("related-unknown")
        }
        for ref in self.of("part"):
            held.setdefault(ref.key, []).extend(ref.facets)
        return {key: tuple(facets) for key, facets in held.items()}


def fact_record(claim: RuledClaim, routes: Mapping[str, UnknownRef]) -> FactRecord:
    """The record of facts of ``claim``: each open fact that its grounds cite
    (:meth:`~katra.claims.Claim.unknown_grounds`), each fact that it waits on
    (:meth:`~katra.claims.RuledClaim.waits_on`), each part of a Question
    Kind that it waits on (:func:`needs_of`), and each settled ground.

    **The one reader that joins the grounds of a Claim with the facts that it
    waits on.** Each reference to an open row reads as the fact that a question
    asks (:func:`~katra.open_facts.routed`, with the ``routes`` of
    :func:`~katra.open_facts.fact_routes`).
    """
    grounds = routed(claim.unknown_grounds(), routes)
    related = routed(claim.waits_on(), routes)
    parts = [
        key_ref(key).model_copy(update={"facets": [facet]})
        for key, facets in needs_of(related).items()
        for facet in facets
    ]
    return FactRecord(
        (
            *(RecordedFact("ground", ref) for ref in grounds),
            *(RecordedFact("related-unknown", ref) for ref in related),
            *(RecordedFact("part", ref) for ref in parts),
        ),
        tuple(
            ground for ground in claim.grounds if ground.kind not in CONDITIONAL_GROUNDS
        ),
    )


def asked_facets(
    key: UnknownKey,
    findings: Sequence[str] = (),
    needs: Mapping[str, Sequence[str]] | None = None,
) -> tuple[str, ...]:
    """The facets of ``key`` a page asks for: each facet a waiting finding needs.

    ``findings`` wait on the fact, and ``needs`` maps a finding that needs only
    some facets to those facets (ADR 0073). :func:`needed_facets` reads each
    finding's need, so a finding absent from ``needs`` needs every facet, and
    so does a fact no finding waits on, such as an early question or an
    earlier answer (ADR 0112). Empty for a fact with no facets.
    """
    needs = needs or {}
    if not findings:
        return needed_facets(key, ())
    wanted = {
        facet
        for finding in findings
        for facet in needed_facets(key, needs.get(finding, ()))
    }
    return tuple(facet.id for facet in answer_facets(key) if facet.id in wanted)


def covers(answer: FactAnswer | None, facets: Sequence[str]) -> bool:
    """True where ``answer`` gives every one of ``facets`` an answer other than
    "I don't know"; with no facets, where it settles its fact."""
    if answer is None:
        return False
    if not facets or answer.facets is None:
        return answer.settles
    return all(answer.facets.get(facet, UNKNOWN) != UNKNOWN for facet in facets)
