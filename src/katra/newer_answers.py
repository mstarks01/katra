"""The answers that one report of an assessment holds and another one did not read.

An assessment can hold several analyses: the first one, and each **Linked Job**
with its follow-up (ADR 0054). Each report keeps its own answers. So a later
answer in one analysis does not reach the report of another one, and the page of
that report names it (:func:`newer_answers`). No model runs, and no store writes.

**The store keeps no time for an answer, so the order comes from the start of the
Linked Job.** A Linked Job reads every answer that the assessment holds when it
starts. A value that differs from what it read is later than its start. So where
one of two analyses changed an answer after that, the changed answer is the newer
one. Where both changed it, to different values, code cannot order the two.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Literal

from katra.answer_sets import AnswerSet
from katra.claims import UnknownKey
from katra.fact_answers import (
    FactAnswer,
    SkipKey,
    fact_kind,
    fact_label,
    fact_record,
    reads_fact,
    same_information,
)
from katra.frameworks import vocabulary
from katra.graph_api import SystemGraph
from katra.links import LinkAnswer, fold_principal
from katra.open_facts import fact_routes
from katra.report import Report

__all__ = ["AnswerOrder", "MarkedAnswer", "ReportAnswers", "newer_answers"]

#: What code can say of the answer of another report: it is newer than the one
#: that this report holds, or the two differ and their order is unknown.
AnswerOrder = Literal["newer", "unknown"]


@dataclass(frozen=True)
class ReportAnswers:
    """The answers of one report of an assessment."""

    #: The framework that the analysis of the report adds to the assessment, or
    #: ``None`` for the first analysis.
    adds: str | None
    #: What the run of the report read.
    read: AnswerSet
    #: What the report holds now: each saved answer and correction over ``read``.
    held: AnswerSet
    #: Whether a follow-up took the answers of the report.
    followed: bool
    #: What the Linked Job of the analysis read at its start. ``None`` for the
    #: first analysis, and where the owner deleted that job.
    start: AnswerSet | None

    @property
    def current(self) -> AnswerSet:
        """What the report stands for: the answers that it read, where a follow-up
        took each later one, and else the ones that it holds."""
        return self.read if self.followed else self.held


@dataclass(frozen=True)
class MarkedAnswer:
    """One question whose answer in another report this report did not read."""

    question: str
    order: AnswerOrder


_Answer = FactAnswer | LinkAnswer | None


def newer_answers(
    report: Report, graph: SystemGraph, mine: ReportAnswers, other: ReportAnswers
) -> tuple[MarkedAnswer, ...]:
    """Each answer of ``other`` that ``report`` did not read, where the two
    differ. ``mine`` is the answers of ``report``, and ``graph`` its typed graph.

    ``other`` is the latest report of another analysis of the assessment, or the
    follow-up of ``report``. An answer that the frameworks of ``report`` do not
    read gives no mark, and neither does one with the same information.
    """
    used = _open_questions(report, graph)
    capabilities = vocabulary(
        [selection.name for selection in report.job.frameworks]
    ).capabilities
    current, theirs = _by_key(mine.current), _by_key(other.held)
    my_base, their_base = (
        None if base is None else _by_key(base) for base in _bases(mine, other)
    )
    marked = []
    for key, answer in theirs.items():
        before = current.get(key)
        if _same(answer, before) or not _reads(key, before, capabilities, used):
            continue
        order: AnswerOrder | None = (
            "newer"
            if mine.adds == other.adds
            else _order(
                mine_changed=not mine.followed and _changed(key, before, my_base),
                theirs_changed=_changed(key, answer, their_base),
                one_base=not _changed(key, (my_base or {}).get(key), their_base),
            )
        )
        if order is not None:
            question = (
                f'Which element is "{answer.principal}"?'
                if isinstance(answer, LinkAnswer)
                else fact_label(answer.key, graph)
            )
            marked.append(MarkedAnswer(question, order))
    return tuple(marked)


def _order(
    *, mine_changed: bool, theirs_changed: bool, one_base: bool
) -> AnswerOrder | None:
    """The order of two answers that differ, from whether each analysis changed
    its own after the start of the Linked Job. ``None`` where the report holds
    the later one. Two Linked Jobs can start from different answers
    (``one_base`` is false), and nothing then shows an order."""
    if not one_base:
        return "unknown"
    if mine_changed:
        return "unknown" if theirs_changed else None
    return "newer"


def _by_key(answers: AnswerSet) -> Mapping[SkipKey, FactAnswer | LinkAnswer]:
    """Each answer by its fact, and each link answer by its principal."""
    return {fact.key: fact for fact in answers.facts} | {
        fold_principal(link.principal): link for link in answers.links
    }


def _bases(
    mine: ReportAnswers, other: ReportAnswers
) -> tuple[AnswerSet | None, AnswerSet | None]:
    """What each analysis held when a Linked Job took its copy. The first
    analysis starts no copy of its own, so it reads the one of the other."""
    return (
        other.start if mine.adds is None else mine.start,
        mine.start if other.adds is None else other.start,
    )


def _same(one: _Answer, other: _Answer) -> bool:
    if isinstance(one, LinkAnswer) or isinstance(other, LinkAnswer):
        return one == other
    return same_information(one, other)


def _reads(
    key: SkipKey,
    before: _Answer,
    capabilities: Collection[str],
    used: Collection[UnknownKey],
) -> bool:
    """Whether the report read the fact of ``key``, answered or open. The
    frameworks of the report read each attribute and each assertion. A question
    about no stated fact comes from the review of one report, so this report
    used it only where it answered it or still waits on it."""
    if isinstance(key, str):
        return True
    if not reads_fact(key, capabilities):
        return False
    if fact_kind(key) in ("question", "subject"):
        return before is not None or key in used
    return True


def _changed(
    key: SkipKey, answer: _Answer, base: Mapping[SkipKey, _Answer] | None
) -> bool:
    """Whether ``answer`` differs from the one of ``base``. Nothing shows the
    base of a deleted Linked Job, so each answer counts as changed."""
    return base is None or not _same(answer, base.get(key))


def _open_questions(report: Report, graph: SystemGraph) -> frozenset[UnknownKey]:
    """The key of each open fact that a Claim of ``report`` rests on."""
    routes = fact_routes(graph)
    return frozenset(
        ref.key
        for block in report.analyses
        for claim in block.all_claims()
        for role in ("ground", "related-unknown")
        for ref in fact_record(claim, routes).of(role)
    )
