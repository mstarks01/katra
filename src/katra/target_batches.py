"""What each call of a lane in target batches reads, and how code joins the answers.

A lane of a package with target batches (:class:`~katra.frameworks.TargetBatches`)
files claims on each of its analysis targets, so the output of one call grows
with the system. Where the lane has more targets than one target batch holds,
the lane makes one call for each target batch (#2804). Each call reads the
lane's instruction and the whole model, as the one call does, with two changes:
it reads only the candidates that concern its targets, and its user turn names
its targets.

Code then joins the proposals in batch order. It drops, with a mark, each
proposal that names a target of another batch and no target of its own: that
proposal is a claim on the targets of another call, so two calls could file it
twice. It also moves each Candidate ID that only another batch read out of the
IDs that a proposal states (:func:`joined_proposals`). A proposal that names no
target of the lane stays, because the lane skills let a claim name the elements
it acts through, which need not be targets.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any

from google.genai import types

from katra.candidates import CandidateSet, by_id
from katra.claims import DroppedClaim, candidate_ids
from katra.critic_round import BatchRequest
from katra.frameworks import FrameworkPackage, target_batches
from katra.graph_api import SystemGraph
from katra.references import canonical
from katra.sources import render_fenced

#: What the user turn of one target batch call says about its batch. The part
#: sits before the lane's closing part, which stays last.
TARGETS_PART = (
    "This call is target batch {index} of {count} of your lane. Your analysis"
    " targets in this call are these {size} elements: {targets}. File a claim"
    " only on these targets. Other calls of your lane analyze your other"
    " targets, and code drops a claim that names another call's targets and"
    " none of these."
)

#: The claim ID of a proposal that code drops for naming the targets of
#: another batch, by framework, lane, batch number and place in the answer.
_STRAY_ID = "{framework}:{lane}:target-batch-{number}-proposal-{place}"


def candidates_text(candidate_set: CandidateSet) -> str:
    """One lane's candidates as its instruction renders them."""
    return render_fenced(candidate_set.model_dump(mode="json"))


def batch_requests(
    package: FrameworkPackage,
    graph: SystemGraph,
    lane: str,
    candidates_key: str,
    candidate_set: CandidateSet,
    turn: types.Content,
    closing: str | None,
) -> tuple[list[tuple[str, ...]], list[BatchRequest]]:
    """The target batches of ``lane`` in the typed graph ``graph``, and what
    each call reads, or neither where the lane has at most one target batch.

    ``candidates_key`` is the rendered state key of the lane's candidates, and
    ``turn`` the lane's user turn, with ``closing`` as its last part. The
    graph's lane callback and the lane replay send these requests.
    """
    batches = target_batches(package, graph, lane)
    if len(batches) < 2:
        return [], []
    targets = tuple(target for batch in batches for target in batch)
    requests = [
        BatchRequest(
            {
                candidates_key: candidates_text(
                    batch_candidates(candidate_set, batch, targets)
                )
            },
            batch_turn(turn, closing, index, batches),
        )
        for index, batch in enumerate(batches)
    ]
    return batches, requests


def batch_candidates(
    candidate_set: CandidateSet, batch: Sequence[str], targets: Sequence[str]
) -> CandidateSet:
    """The candidates of ``candidate_set`` that one target batch reads, with
    the questions of their rules.

    A candidate that names a target of ``batch`` goes to that batch. A
    candidate that names no target of the lane (``targets``) goes to every
    batch, so each candidate of the lane reaches a call.
    """
    held, lane = set(batch), set(targets)
    kept = tuple(
        candidate
        for candidate in candidate_set.candidates
        if held.intersection(candidate.element_ids)
        or not lane.intersection(candidate.element_ids)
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
    """The lane's user turn with the part that names target batch ``index``.

    ``closing`` is the lane's closing part, which the graph appends last; the
    new part goes before it, so the closing part stays last.
    """
    batch = batches[index]
    part = types.Part(
        text=TARGETS_PART.format(
            index=index + 1,
            count=len(batches),
            size=len(batch),
            targets=", ".join(batch),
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
    candidate_set: CandidateSet,
) -> tuple[list[Any], list[DroppedClaim]]:
    """The proposals of each target batch, in batch order, less each proposal
    that names a target of another batch and no target of its own, and a mark
    for each of those.

    ``answers`` holds the raw entries of each batch's answer, in batch order.
    An entry that is not an object, or that names no element at all, stays for
    the lane's schema to judge.

    ``candidate_set`` is the lane's whole set. A proposal can answer only a
    Candidate that its own call read, so an ID of another one goes to
    ``other_batch_candidate_refs`` for the fan-in to mark, and the proposal
    stays.
    """
    if len(answers) != len(batches):
        raise ValueError(f"{len(answers)} lane answers for {len(batches)} batches")
    targets = tuple(target for batch in batches for target in batch)
    kept: list[Any] = []
    dropped: list[DroppedClaim] = []
    for number, (batch, answer) in enumerate(
        zip(batches, answers, strict=True), start=1
    ):
        unread = by_id(candidate_set).keys() - by_id(
            batch_candidates(candidate_set, batch, targets)
        )
        for place, entry in enumerate(answer):
            if _names_another_batch(entry, batch, targets):
                dropped.append(
                    DroppedClaim.of(
                        claim_id=_STRAY_ID.format(
                            framework=framework, lane=lane, number=number, place=place
                        ),
                        title=str(entry.get("title") or ""),
                        reason=(
                            f"names no target of target batch {number} of"
                            f" {len(batches)}, which filed it, and names a target"
                            " of another batch of the lane"
                        ),
                        cause="other-target-batch",
                    )
                )
            else:
                kept.append(_with_own_candidates(entry, unread))
    return kept, dropped


def _names_another_batch(
    entry: Any, batch: Sequence[str], targets: Sequence[str]
) -> bool:
    """Whether ``entry`` names a target of the lane (``targets``) and none of
    ``batch``, the targets of its own batch."""
    if not isinstance(entry, dict):
        return False
    named = entry.get("affected_element_ids")
    if not isinstance(named, list):
        return False
    names = [name for name in named if isinstance(name, str)]
    own = any(canonical(name, batch) for name in names)
    other = any(canonical(name, targets) for name in names)
    return other and not own


def _with_own_candidates(entry: Any, unread: Collection[str]) -> Any:
    """``entry`` with each Candidate ID of ``unread`` moved to
    ``other_batch_candidate_refs``, or ``entry`` itself where it states none."""
    if not isinstance(entry, dict):
        return entry
    stated = candidate_ids(entry.get("candidate_refs"))
    other = [ref for ref in stated if ref in unread]
    if not other:
        return entry
    return entry | {
        "candidate_refs": [ref for ref in stated if ref not in unread],
        "other_batch_candidate_refs": other,
    }
