"""The link answers and fact answers that a job keeps together.

A job holds its answers in groups: the answers it was given, a report's draft,
the answers an amendment carried, and the carried answers its questions drop.
Each group has link answers and fact answers, and every reader takes both, so
one set holds them. It also holds the shared answers (ADR 0114).

**A set is in one of two states, and each state has its own type.** An
:class:`AnswerSet` holds each share's answer written as each covered
element's own fact answer, which is what admission stores and what every reader of a
job's answers reads. A :class:`SentAnswers` holds its shares as a request
sent them: a submission's answers, and a report's draft, which admission
checks again at each save and at the run. :meth:`SentAnswers.written` is the
one step from the second state to the first, so the type checker refuses a
draft where a reader needs the written answers.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from katra.answer_shares import (
    SharedAnswer,
    answers_by_key,
    merged_shares,
    without_shares,
)
from katra.assertions import UNKNOWN
from katra.fact_answers import (
    MAX_HELD_FACTS,
    FactAnswer,
    SkipKey,
    answer_facets,
    joined,
    left_of,
    merged_facts,
    needed_facets,
    own_part,
    sent_ref,
    without_part,
)
from katra.links import MAX_HELD_LINKS, LinkAnswer, fold_principal, merged_links
from katra.question_kinds import QUESTION_KINDS

#: The most parts that a question has.
MAX_FACETS = max(len(kind.facets) for kind in QUESTION_KINDS.values())


class TakeBack(BaseModel):
    """An answer that the submitter takes back: "(leave unanswered)" over it.

    ``key`` names a fact by its key, or a link question by its ``key``.
    ``facets`` names the parts that go, and an empty one takes the whole answer
    back. The note of the answer stays, because a note has its own request
    (:attr:`~katra.fact_answers.FactAnswer.takes_note`). Only a request holds a
    take-back: the job keeps what is left of its answers.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: SkipKey
    facets: tuple[str, ...] = Field(default=(), max_length=MAX_FACETS, fail_fast=True)

    @field_validator("key", mode="before")
    @classmethod
    def _bounded_parts(cls, key: Any) -> Any:
        """Bound each part of a key of a fact, before the cache of
        :func:`~katra.fact_answers.key_ref` keeps it. The key takes the spelling of
        the bounded reference, because the bound of an attribute is that of its bare
        name."""
        ref = sent_ref(key)
        return key if ref is None else ref.key

    @model_validator(mode="after")
    def _names_its_parts(self) -> Self:
        known = (
            set()
            if isinstance(self.key, str)
            else {facet.id for facet in answer_facets(self.key)}
        )
        if not known.issuperset(self.facets):
            raise ValueError("a take-back names the facets of its question")
        return self

    def as_answer(self) -> FactAnswer | None:
        """The parts that go, as an answer that names each of them, or ``None``
        for a link. Its values say nothing."""
        if isinstance(self.key, str):
            return None
        facets = dict.fromkeys(needed_facets(self.key, self.facets), UNKNOWN) or None
        return FactAnswer(key=self.key, value=UNKNOWN, facets=facets)


class _Answers(BaseModel):
    """One group of link answers, fact answers and shared answers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    links: tuple[LinkAnswer, ...] = ()
    facts: tuple[FactAnswer, ...] = ()
    shares: tuple[SharedAnswer, ...] = ()

    @property
    def empty(self) -> bool:
        """True where the set holds no answer."""
        return not (self.links or self.facts or self.shares)

    def over(self, earlier: Self) -> Self:
        """These answers over ``earlier``, a set in the same state: each one
        replaces the earlier answer to its question (:func:`merged_links`,
        :func:`merged_facts`), and each share the earlier share of its shape
        (:func:`merged_shares`). Where a new share leaves out an element of the
        earlier share, ``earlier`` loses what that share wrote there. An element
        that the new share covers keeps a part that the new share leaves out,
        because an :class:`AnswerSet` holds the answer of a share as a fact too.
        :meth:`~katra.answer_state.QuestionSet.admit` removes such a part at a
        pause."""
        shares, past = merged_shares(earlier.shares, self.shares, self.facts)
        answered = {fact.key for fact in self.facts}
        gone = {key: told for key, told in past.items() if key not in answered}
        kept = self._beside_shares(without_shares(earlier.facts, gone))
        return type(self)(
            links=tuple(merged_links(earlier.links, self.links)),
            facts=tuple(merged_facts(kept, self.facts)),
            shares=shares,
        )

    def without(self, taken: Sequence[TakeBack]) -> Self:
        """These answers without each part that ``taken`` names. An element whose
        shared part goes leaves the share, as after an own answer to that part
        (:func:`merged_shares`)."""
        parts = {one.key: one.facets for one in taken}
        gone = [part for one in taken if (part := one.as_answer()) is not None]
        shares, _ = merged_shares(self.shares, (), gone)
        facts = (
            without_part(fact, parts[fact.key]) if fact.key in parts else fact
            for fact in self.facts
        )
        return type(self)(
            links=tuple(
                link
                for link in self.links
                if fold_principal(link.principal) not in parts
            ),
            facts=tuple(fact for fact in facts if fact is not None),
            shares=shares,
        )

    def _beside_shares(self, earlier: Sequence[FactAnswer]) -> Sequence[FactAnswer]:
        """What stays of ``earlier`` beside the shares of this set, where the
        set does not hold the answer of a share as a fact."""
        return earlier


class AnswerSet(_Answers):
    """Answers with each share's answer written as each covered element's own."""

    def own(
        self, written: Sequence[FactAnswer], held: Sequence[FactAnswer]
    ) -> AnswerSet:
        """What of these answers is the submitter's own, part by part
        (:func:`~katra.fact_answers.own_part`).

        **The one reader of "what did the submitter answer" (ADR 0125).**
        ``written`` is each fact that the Controls write, and ``held`` the own
        answers that the job held before. A person ticks each element that a
        share covers, so the answer of a share is an own answer, also where it
        is equal to the Control's."""
        controls = {fact.key: fact for fact in written}
        shared = [fact for share in self.shares for fact in share.facts()]
        before = {fact.key: fact for fact in merged_facts(held, shared)}
        parts = (
            own_part(fact, controls.get(fact.key), before.get(fact.key))
            for fact in self.facts
        )
        own = tuple(part for part in parts if part is not None)
        return self.model_copy(update={"facts": own})


class SentAnswers(_Answers):
    """Answers with each share held as a request sent it."""

    def _beside_shares(self, earlier: Sequence[FactAnswer]) -> Sequence[FactAnswer]:
        """Each own answer of a draft loses the parts that a share writes."""
        shared = answers_by_key(self.shares)
        kept = (
            left_of(fact, shared[fact.key]) if fact.key in shared else fact
            for fact in earlier
        )
        return tuple(fact for fact in kept if fact is not None)

    def written(self) -> AnswerSet:
        """These answers with each share's answer written as each covered
        element's own (:meth:`~katra.answer_shares.SharedAnswer.facts`), beside
        its own answer to another part. The answers of ``facts`` come first, in
        their order, because a refusal names one by its position."""
        written = {fact.key: fact for fact in self.facts}
        for share in self.shares:
            for fact in share.facts():
                own = written.get(fact.key)
                written[fact.key] = fact if own is None else joined(fact, own)
        return AnswerSet(
            links=self.links, facts=tuple(written.values()), shares=self.shares
        )


def within_held_limits(answers: AnswerSet) -> AnswerSet:
    """``answers``, or a ``ValueError`` where they break the limits a job holds.

    Each element a share covers counts as a fact answer.
    """
    facts = len(answers.facts)
    if (
        facts > MAX_HELD_FACTS
        or len(answers.links) > MAX_HELD_LINKS
        or len(answers.shares) > MAX_HELD_FACTS
    ):
        raise ValueError(
            f"a job holds at most {MAX_HELD_FACTS} fact answers, each element a"
            f" shared answer covers counted, {MAX_HELD_LINKS} link answers and"
            f" {MAX_HELD_FACTS} shared answers; these answers would make"
            f" {facts}, {len(answers.links)} and {len(answers.shares)}"
        )
    return answers


def _sent_within_held_limits(answers: SentAnswers) -> SentAnswers:
    """``answers``, or a ``ValueError`` where their written form breaks the
    limits a job holds (:func:`within_held_limits`)."""
    within_held_limits(answers.written())
    return answers


#: An :class:`AnswerSet` a job record stores, within the limits a job holds.
HeldAnswerSet = Annotated[AnswerSet, AfterValidator(within_held_limits)]

#: A :class:`SentAnswers` a job record stores, within the limits a job holds.
HeldSentAnswers = Annotated[SentAnswers, AfterValidator(_sent_within_held_limits)]


#: The set with no answer, which a holder starts from.
NO_ANSWERS = AnswerSet()

#: The sent set with no answer.
NO_SENT_ANSWERS = SentAnswers()
