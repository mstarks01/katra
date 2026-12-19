"""What each call of a lane in batches reads, and how code joins the answers.

A lane of a package with lane batches (:class:`~katra.frameworks.LaneBatches`)
files claims on each of its subjects, so the output of one call grows with the
system. Where the lane has more subjects than one batch holds, the lane makes
one call for each batch (#2804). Each call reads the lane's instruction and the
whole model, as the one call does, with two changes: it reads only the
candidates that name a subject of its batch, and its user turn names the
subjects of its batch.

Code then joins the proposals in batch order. It drops, with a mark, each
proposal that names a subject of another batch and no subject of its own: that
proposal is a claim on the subjects of another call, so two calls could file it
twice. A proposal that names no subject of the lane stays, because the lane
skills let a claim name the elements it acts through, which need not be
subjects.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from google.genai import types

from katra.candidates import CandidateSet
from katra.claims import DroppedClaim
from katra.frameworks import FrameworkPackage
from katra.references import canonical
from katra.system_model import SystemModel

#: What the user turn of one batch call says about its batch. The part sits
#: before the lane's closing part, which stays last.
SUBJECTS_PART = (
    "This call is batch {index} of {count} of your lane. Your analysis targets"
    " in this call are these {size} elements: {subjects}. File a claim only on"
    " these targets. Other calls of your lane analyze your other targets, and"
    " code drops a claim that names another call's targets and none of these."
)


def subject_batches(
    package: FrameworkPackage, model: SystemModel, lane: str
) -> list[tuple[str, ...]]:
    """The batches of subjects of ``lane`` in ``model``, or none where
    ``package`` has no lane batches."""
    if package.lane_batches is None:
        return []
    return package.lane_batches.batches(model, lane)


def batch_candidates(
    candidate_set: CandidateSet, subjects: Sequence[str]
) -> CandidateSet:
    """The candidates of ``candidate_set`` that name a subject of the batch,
    with the questions of their rules."""
    held = set(subjects)
    kept = tuple(
        candidate
        for candidate in candidate_set.candidates
        if held.intersection(candidate.element_ids)
    )
    fired = {candidate.rule_id for candidate in kept}
    questions = {
        rule: question
        for rule, question in candidate_set.questions.items()
        if rule in fired
    }
    return candidate_set.model_copy(update={"candidates": kept, "questions": questions})


def batch_turn(
    turn: types.Content,
    closing: str | None,
    index: int,
    batches: Sequence[Sequence[str]],
) -> types.Content:
    """The lane's user turn with the part that names batch ``index``.

    ``closing`` is the lane's closing part, which the graph appends last; the
    new part goes before it, so the closing part stays last.
    """
    subjects = batches[index]
    part = types.Part(
        text=SUBJECTS_PART.format(
            index=index + 1,
            count=len(batches),
            size=len(subjects),
            subjects=", ".join(subjects),
        )
    )
    parts = list(turn.parts or [])
    head, tail = (parts[:-1], parts[-1:]) if closing else (parts, [])
    return types.Content(role="user", parts=[*head, part, *tail])


def joined_proposals(
    framework: str,
    lane: str,
    batches: Sequence[Sequence[str]],
    answers: Sequence[Sequence[Any]],
) -> tuple[list[Any], list[DroppedClaim]]:
    """The proposals of each batch, in batch order, less each proposal that
    names a subject of another batch and no subject of its own, and a mark for
    each of those.

    ``answers`` holds the raw entries of each batch's answer, in batch order.
    An entry that is not an object, or that names no element at all, stays for
    the lane's schema to judge.
    """
    if len(answers) != len(batches):
        raise ValueError(f"{len(answers)} lane answers for {len(batches)} batches")
    lane_subjects = tuple(subject for batch in batches for subject in batch)
    kept: list[Any] = []
    dropped: list[DroppedClaim] = []
    for number, (subjects, answer) in enumerate(
        zip(batches, answers, strict=True), start=1
    ):
        for place, entry in enumerate(answer):
            if _names_another_batch(entry, subjects, lane_subjects):
                dropped.append(
                    DroppedClaim.of(
                        claim_id=f"{framework}:{lane}:batch-{number}-proposal-{place}",
                        title=str(entry.get("title") or ""),
                        reason=(
                            f"names no subject of lane batch {number} of"
                            f" {len(batches)}, which filed it, and names a"
                            " subject of another batch of the lane"
                        ),
                    )
                )
            else:
                kept.append(entry)
    return kept, dropped


def _names_another_batch(
    entry: Any, subjects: Sequence[str], lane_subjects: Sequence[str]
) -> bool:
    """Whether ``entry`` names a subject of ``lane_subjects`` and none of
    ``subjects``, the subjects of its own batch."""
    if not isinstance(entry, dict):
        return False
    named = entry.get("affected_element_ids")
    if not isinstance(named, list):
        return False
    names = [name for name in named if isinstance(name, str)]
    own = any(canonical(name, subjects) for name in names)
    other = any(canonical(name, lane_subjects) for name in names)
    return other and not own
