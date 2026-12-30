"""A shared answer: one answer a person gives once for each element it covers (ADR
0114).

A page asks a box of same-shape questions once, and a person ticks the elements
the answer covers (ADR 0113). :class:`SharedAnswer` stores that answer with
the exact elements it covers, so a reload, a resume, the API and the export keep
the coverage and its exceptions.

**The service writes each covered element's answer when it admits the share.**
:meth:`SharedAnswer.facts` gives one fact answer for each covered element, and
admission checks each one as it checks any other. So every reader of a job's
fact answers reads a covered element's answer as that element's own, and nothing
else reads a share to learn a fact.

**A covered element holds each part of the share's answer, and its own answer
to each other part.** A submission that gives a covered element its own answer
to a part of the share is refused (:func:`check_shares`). A later answer of an
element's own wins for the parts that it names: the element leaves the share, and
a second share of the same question holds what the first one still writes there
(:func:`merged_shares`). So the held shares tell which parts of a fact
answer a share wrote. An element that leaves a share loses only these parts and
the note that the share wrote (:func:`without_shares`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from katra.claims import UnknownKey
from katra.fact_answers import (
    MAX_FACT_ANSWERS,
    FactAnswer,
    kept_after,
    key_ref,
    left_of,
    overlap,
    with_element,
)
from katra.system_model import ELEMENT_ID_MAX_CHARS

__all__ = [
    "SharedAnswer",
    "answers_by_key",
    "check_shares",
    "merged_shares",
    "without_shares",
]


class SharedAnswer(BaseModel):
    """One answer and the elements it covers.

    ``answer`` carries the question's shape as its key: the key of each
    element's question with the element left empty. ``covers`` names the elements, each
    once. An empty ``covers`` takes the share back from every element it covered.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: FactAnswer
    covers: tuple[Annotated[str, Field(max_length=ELEMENT_ID_MAX_CHARS)], ...] = Field(
        max_length=MAX_FACT_ANSWERS, fail_fast=True
    )

    @field_validator("answer")
    @classmethod
    def _a_shape(cls, answer: FactAnswer) -> FactAnswer:
        ref = key_ref(answer.key)
        if ref.element_id or not {"attribute", "question"} & set(ref.spellings):
            raise ValueError(
                "a shared answer's key names an attribute or a question kind"
                " and leaves the element empty"
            )
        if answer.takes_note:
            raise ValueError("a shared answer holds an answer or a note")
        return answer

    @field_validator("covers")
    @classmethod
    def _each_element_once(cls, covers: tuple[str, ...]) -> tuple[str, ...]:
        if any(not element for element in covers):
            raise ValueError("a shared answer covers named elements")
        twice = sorted(element for element, n in Counter(covers).items() if n > 1)
        if twice:
            raise ValueError(f"a shared answer covers each element once: {twice}")
        return covers

    @property
    def shape(self) -> UnknownKey:
        """The key of the question it answers, with the element empty."""
        return self.answer.key

    def key_of(self, element: str) -> UnknownKey:
        """The key of ``element``'s question of this shape."""
        return with_element(self.shape, element)

    def keys(self) -> frozenset[UnknownKey]:
        """The key of each covered element's question."""
        return frozenset(self.key_of(element) for element in self.covers)

    def facts(self) -> tuple[FactAnswer, ...]:
        """One fact answer for each covered element: the share's answer, as its own."""
        return tuple(
            self.answer.model_copy(update={"key": self.key_of(element)})
            for element in self.covers
        )


def answers_by_key(shares: Sequence[SharedAnswer]) -> dict[UnknownKey, FactAnswer]:
    """The answer of the share that covers each element, by the key of the
    element's question."""
    found: dict[UnknownKey, FactAnswer] = {}
    for share in shares:
        found |= dict.fromkeys(share.keys(), share.answer)
    return found


def check_shares(shares: Sequence[SharedAnswer], facts: Sequence[FactAnswer]) -> None:
    """Raise a ``ValueError`` where one submission's shares and answers clash.

    Two shares of one shape, or a part of a share that the submission also
    answers for a covered element on its own, each leave which answer holds to the
    order of a list, so the service refuses them and names the clash.
    """
    shapes = Counter(share.shape for share in shares)
    twice = sorted(shape for shape, n in shapes.items() if n > 1)
    if twice:
        raise ValueError(f"one submission shares each question once: {twice}")
    covered = answers_by_key(shares)
    both = sorted(
        fact.key
        for fact in facts
        if fact.key in covered and overlap(covered[fact.key], fact)
    )
    if both:
        raise ValueError(
            f"an element takes either a shared answer or its own answer, not both:"
            f" {both}"
        )


def merged_shares(
    earlier: Sequence[SharedAnswer],
    shares: Sequence[SharedAnswer],
    facts: Sequence[FactAnswer],
) -> tuple[tuple[SharedAnswer, ...], dict[UnknownKey, FactAnswer]]:
    """The shares after a submission, and the shared answer that it replaces at
    each key (:func:`without_shares`).

    A submitted share replaces each earlier share of its shape. So each element
    that an earlier share covered loses the answer the share wrote, also where
    the new share covers it and writes another one. An answer that ``facts``
    gives an element of its own takes over the parts that it names
    (:func:`~katra.fact_answers.left_of`). The element loses none of them. It
    stays in the share where the share still writes its whole answer there, and
    it leaves where nothing is left. Between the two, a share of its own holds
    the parts that are left. So one element is in at most one share of a shape,
    and a covered element holds the whole answer of its share. A share that
    covers nothing is dropped.
    """
    replaced = {share.shape for share in shares}
    own = {fact.key: fact for fact in facts}
    past: dict[UnknownKey, FactAnswer] = {}
    kept = []
    for share in earlier:
        whole, split = [], []
        for element in share.covers:
            key = share.key_of(element)
            left = left_of(share.answer, own[key]) if key in own else share.answer
            if left is None:
                continue
            if share.shape in replaced:
                past[key] = left
            elif left == share.answer:
                whole.append(element)
            else:
                split.append(SharedAnswer(answer=left, covers=(element,)))
        kept += [share.model_copy(update={"covers": tuple(whole)}), *split]
    merged = tuple(share for share in (*kept, *shares) if share.covers)
    return merged, past


def without_shares(
    facts: Sequence[FactAnswer], past: Mapping[UnknownKey, FactAnswer]
) -> tuple[FactAnswer, ...]:
    """``facts`` without what each shared answer of ``past`` wrote. An
    answer to another part, and a detail that the share did not write, stay
    (:func:`~katra.fact_answers.kept_after`)."""
    kept = (
        kept_after(fact, past[fact.key]) if fact.key in past else fact for fact in facts
    )
    return tuple(fact for fact in kept if fact is not None)
