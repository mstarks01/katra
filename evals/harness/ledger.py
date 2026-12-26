"""The vote ledger: what a person decided about a finding, kept forever.

The ledger records a human judgement as the datum. Everything else under
``evals/`` is agent-authored, and ``evals/README.md`` says
so once for the whole directory. This is the directory that changes that, one
line at a time.

There is one file per voter, at ``evals/review/votes/<login>.jsonl``. The
filename is the GitHub login of the account that submits the votes, and the
loader refuses a row whose ``voter`` differs from its filename, so one voter's
history lives in one file. Two voters' pull requests then merge without
conflict, and two pull requests from one voter may still conflict, by design:
one person sequences their own. Order between voters carries no meaning.
:meth:`Ledger.current` compares a vote only with the votes of its own voter,
so position is chronology only inside one file, which is exactly where the
layout keeps it.

The ledger is append-only, and a correction is a new event. No row is ever
updated or removed. A later vote of one voter replaces each earlier live vote
of that voter that it corresponds to (:meth:`Ledger.current`), which makes the
ledger's history reconstructible at any past date: a metric computed last month
recomputes to the same number today, by ignoring the events after it. A mutable
store cannot offer that, and the whole defensibility argument rests on it.

A vote stores its components rather than only its key. A fingerprint improves,
and improving it changes every key; see :mod:`evals.harness.fingerprint`.
Storing what the key was computed from makes a version bump a pure recompute
over these files rather than a re-vote, which is what stops the ledger expiring
the way a model-scored history does.

A vote also stores **two digests of what it read**, from
:mod:`evals.harness.content`, and ADR 0029 is the record that decided them. The
fingerprint names the topic and survives a rewrite by design; the digests name
what was in front of the reader. The 2026-09-09 audit rewrote every retained
case 01 title and explanation to assert the opposite of the finding and no key
moved, so a ledger holding the key alone cannot say whether a person judged what
it is now attached to.

``content`` is the structural digest — the verdict, the catalogued grounds and
the package's ratings — and it decides whether a substance vote is still live.
``prose`` is the description and the mitigations, and it decides whether a style
vote is. They are separate because prose changes every run and structure does
not: over the six case 01 runs of one configuration a prose digest was shared by
0 of 234 pairs and a structural one by 155. :meth:`Vote.answers_for` and
:meth:`Vote.reviewed_prose` are the two spellings of "this vote is still live",
and every reader takes the one its question needs.

An empty digest is a legal value and reads live against anything. It records
that nothing was captured, for a caller that holds a claim it cannot digest. It
is **not** how a row with no digest key reads: :meth:`Vote.from_json`
requires both keys, so such a row raises :class:`LedgerError` rather than
loading with the question silently open. No row in this repository carries an
empty digest, and each row carries both keys.

A vote carries one reason code, from a closed set, and it decides where the vote
lands. A reviewer who dislikes a finding's writing and a reviewer who says it is
not a threat are reporting two different facts, and averaging them would let
taste move a recall number. :data:`SUBSTANCE_REASONS` counts against the
analysis. :data:`STYLE_REASONS` never does, and lands in
:mod:`evals.harness.writing` instead. That split is the whole safeguard
against personal preference, and it is mechanical rather than a request in a
guide.

On security: these files are the supply chain of every quality number the tool
publishes. ``voter`` is therefore required, is never anonymous, and is recorded
on every event (A09). It must also hold the GitHub login shape, because the
login names this voter's file, and an unvalidated voter would be a path (A01).
Nothing here is deleted, so a bad actor's votes are identifiable and reversible
by appending rather than by rewriting (A08).
"""

from __future__ import annotations

import argparse
import json
import operator
import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import Any, Literal, get_args

from evals.harness.content import (
    PROSE_PREFIX,
    STRUCTURAL_PREFIX,
    ContentError,
    digest_version,
)
from evals.harness.fingerprint import (
    Components,
    FingerprintError,
    fingerprint,
    fingerprint_version,
    version_for,
)
from evals.harness.paths import EVALS_ROOT
from katra.claim_identity import distinct_mechanisms
from katra.correspondence import (
    Correspondence,
    CorrespondenceKind,
    Occurrence,
    correspond,
)

DEFAULT_LEDGER_PATH = EVALS_ROOT / "review" / "votes"

#: The shape of a GitHub login: alphanumeric with single inner hyphens, at
#: most 39 characters. #320 makes the login the voter's one name, and the
#: login names the voter's file under :data:`DEFAULT_LEDGER_PATH` — so this
#: check is also what keeps a ``voter`` from carrying a path (A01: the value
#: reaches a filesystem join in :func:`append_vote` and :func:`write_all`).
GITHUB_LOGIN = re.compile(r"(?=.{1,39}\Z)[A-Za-z0-9](?:-?[A-Za-z0-9])*\Z")

#: What a reviewer can answer. ``unsure`` is a real answer and is counted as
#: one: review sitting 01 answered ``unclear`` on 4 of 30 pairs, and that
#: finding is what fixed the specificity rule in ``BLESSING.md``. A two-valued
#: button would have thrown it away.
#:
#: ``needs-evidence`` is not a verdict about the finding at all — it says the
#: reviewer cannot answer from what they were shown. It moves no number, and it
#: holds only for the sitting it was cast in: a later sitting asks again, over
#: whatever evidence exists by then. That is what makes it different from
#: ``unsure``, which is a final answer like any other.
VoteChoice = Literal["up", "down", "unsure", "needs-evidence"]

#: Reasons that speak to whether the finding is *right*. A ``down`` carrying one
#: of these counts against the configuration that produced it.
SubstanceReason = Literal[
    "not-a-threat",
    "unsupported-by-the-model",
    "duplicate",
    "wrong-lane",
    "out-of-scope",
]
SUBSTANCE_REASONS: frozenset[SubstanceReason] = frozenset(get_args(SubstanceReason))

#: Reasons that speak to how the finding is *written*. A ``down`` carrying one
#: of these leaves every analysis metric untouched and is counted by
#: :mod:`evals.harness.writing` instead. This is what stops a reviewer's taste
#: moving recall.
StyleReason = Literal[
    "too-vague",
    "poorly-written",
    "wrong-severity",
    "unhelpful-mitigation",
]
STYLE_REASONS: frozenset[StyleReason] = frozenset(get_args(StyleReason))

#: Every reason a ``down`` vote may carry.
Reason = Literal[SubstanceReason, StyleReason]
REASONS: frozenset[Reason] = SUBSTANCE_REASONS | STYLE_REASONS

#: One-line gloss per reason, shown as the button label. Required for every
#: reason — ``test_evals_ledger.py`` checks the two sets match, because a reason
#: with no gloss is a reason two reviewers will read two ways.
REASON_GLOSS: dict[Reason, str] = {
    "not-a-threat": "this is not a threat to this system",
    "unsupported-by-the-model": "it asserts something the description does not say",
    "duplicate": "another finding in this report already says it",
    "wrong-lane": "real, but filed under the wrong category",
    "out-of-scope": "real, but outside what this system is responsible for",
    "too-vague": "real, but too unspecific to act on",
    "poorly-written": "real, but the wording is wrong or confusing",
    "wrong-severity": "real, but rated too high or too low",
    "unhelpful-mitigation": "real, but the suggested fix does not help",
}


class LedgerError(ValueError):
    """A vote is malformed, or the ledger cannot be read."""


def github_login(voter: str) -> str:
    """``voter``, refused unless it is a GitHub login.

    The one rule for who may vote. A vote and a review queue both read it, so
    a queue is never built for a voter whose every vote the ledger refuses.
    """
    if not voter.strip():
        raise LedgerError("a vote carries no voter; this ledger is never anonymous")
    if not GITHUB_LOGIN.match(voter):
        raise LedgerError(
            f"{voter!r} is not a GitHub login; the voter is the account that"
            " opens the PR (#320), and the login names this voter's file in the"
            " ledger directory"
        )
    return voter


#: The fields of a :class:`Vote` that hold a string. A ``sitting`` of another
#: type compares unequal to every sitting, so the vote drops out of the queue.
_TEXT_FIELDS = (
    "fingerprint",
    "content",
    "prose",
    "case",
    "verdict",
    "voter",
    "recorded",
    "claim_text",
    "config",
    "note",
    "sitting",
)


@dataclass(frozen=True)
class Vote:
    """One reviewer's answer on one finding, at one moment.

    ``case`` and ``claim_text`` are carried for a reader, never for a
    comparison: a person auditing this file needs to see what was voted on
    without resolving a hash against an artifact that may no longer exist.

    ``config`` records which configuration produced the finding the reviewer
    saw. It is written **after** the vote and is never shown to the reviewer —
    that is what makes the vote blind, and it is why the field lives here rather
    than being asked for.
    """

    fingerprint: str
    components: Components
    #: The structural digest of what this vote answered, from
    #: :mod:`evals.harness.content`: the verdict, the grounds and the ratings.
    #: It decides whether a substance vote is still live -- see
    #: :meth:`answers_for`.
    content: str
    #: The prose digest of the same claim: the description and the mitigations.
    #: It decides whether a *style* vote is still live -- see
    #: :meth:`reviewed_prose`. Separate from ``content`` because prose moves
    #: every run and structure does not.
    prose: str
    case: str
    verdict: VoteChoice
    voter: str
    recorded: str
    reason: str | None = None
    claim_text: str = ""
    config: str = ""
    note: str = ""
    sitting: str = ""

    def __post_init__(self) -> None:
        """Refuse a vote no metric could read, at the moment it is built.

        On the type rather than in a helper a caller has to remember: a ledger
        is worth what its worst row is, and a row nobody can interpret is worse
        than a missing one because it still counts in a denominator.
        """
        for name in _TEXT_FIELDS:
            if not isinstance(getattr(self, name), str):
                raise LedgerError(
                    f"vote {name} {getattr(self, name)!r} is not a string"
                )
        if self.verdict not in get_args(VoteChoice):
            raise LedgerError(f"{self.verdict!r} is not a verdict")
        github_login(self.voter)
        if self.verdict == "down" and self.reason is None:
            raise LedgerError(
                "a down-vote needs a reason, because the reason is what decides"
                " whether it moves an analysis number or a writing one"
            )
        if self.reason is not None and self.reason not in REASONS:
            raise LedgerError(
                f"reason is not a reason code; the set is {', '.join(sorted(REASONS))}"
            )
        # A row states the case twice: once as the descriptive `case` a reviewer
        # reads, and once inside `components.scope`, which the key is made of.
        # Two spellings of one fact drift, and this one drifts silently -- the
        # fingerprint would name a system the row does not claim to be about,
        # and `rekey` would carry that forward for ever. `cast` stamps the scope
        # from the case so no caller composes them separately; this refuses the
        # pair a hand-built row could still disagree on. An empty scope is a row
        # keyed under a version that does not read one, which still has to load.
        if self.components.scope and self.components.scope != self.case:
            raise LedgerError(
                f"this vote is recorded against case {self.case!r} and its"
                f" components are keyed to {self.components.scope!r}; the scope"
                " is the case, and a row keyed to another system would answer"
                " for a finding nobody voted on"
            )
        # Each digest is a value of its own kind, not free text. The prefix is
        # checked per field so the two cannot be swapped: a prose digest stored
        # where the structural one belongs would read live against every claim,
        # and no eye tells one sixteen-character hash from another.
        #
        # Empty is legal and means nothing was captured (ADR 0029).
        for value, prefix, field_name in (
            (self.content, STRUCTURAL_PREFIX, "content"),
            (self.prose, PROSE_PREFIX, "prose"),
        ):
            if not value:
                continue
            try:
                digest_version(value, prefix)
            except ContentError as exc:
                raise LedgerError(f"vote {field_name}: {exc}") from exc
        # The key is computed, never stated. A row arrives from a contributor's
        # pull request, so the key is recomputed from `components` -- the
        # fields the key is *made of* -- and never trusted as stored. A stored
        # string taken on the row's word could describe one finding and key
        # another, and every reader keys on the string: `pool`, `_vote_status`,
        # `agreement`.
        #
        # A maintainer cannot catch that by reading. A roster edit says
        # `standing = "maintainer"` in a diff; this says sixteen hex characters,
        # and no eye tells a right hash from a wrong one.
        #
        # It also keeps the promise the module opens with. `rekey` recomputes
        # from `components`, so a mismatched row *moves* on a re-key -- the
        # ledger scored one thing before and another after, which is exactly
        # what "a metric computed last month recomputes to the same number
        # today" says cannot happen.
        try:
            # The version the row names, not the framework's current one.
            # A ledger written before a rule change has to keep loading: it is
            # what `rekey` reads, and it is what `current`, `pool` and scoring
            # read too. Demanding `version_for` here would make one stale row
            # refuse the whole file for every command, including the one command
            # that exists to fix it.
            #
            # A row keyed under a version its framework has moved past is
            # refused where it arrives instead -- `_check_your_file_appends`,
            # on the pull request that adds it -- and `rekey` names any row it
            # cannot move.
            expected = fingerprint(
                self.components, version=fingerprint_version(self.fingerprint)
            )
        except FingerprintError as exc:
            raise LedgerError(f"vote fingerprint: {exc}") from exc
        except (TypeError, ValueError) as exc:
            raise LedgerError(f"malformed vote: {exc}") from exc
        if self.fingerprint != expected:
            raise LedgerError(
                f"{self.fingerprint!r} is not the fingerprint of this vote's"
                f" components ({expected!r}); the key is computed, never stated"
            )

    @property
    def counts_against_analysis(self) -> bool:
        """Does this vote move a recall or precision number?

        Only a ``down`` carrying a substance reason does. A style ``down``
        leaves the finding in the reference pool and moves the writing
        instrument's numbers instead; ``unsure`` and ``needs-evidence`` move
        nothing at all.
        """
        return self.verdict == "down" and self.reason in SUBSTANCE_REASONS

    @property
    def joins_the_pool(self) -> bool:
        """Does this vote put the finding into the reference pool?

        An ``up`` does. So does a ``down`` for a style reason: the reviewer
        confirmed the finding is real and objected to the writing, and dropping
        it from the pool would score a later run as wrong for finding it.
        """
        if self.verdict == "up":
            return True
        return self.verdict == "down" and self.reason in STYLE_REASONS

    def answers_for(self, content: str) -> bool:
        """Is this vote's **substance** judgement still live?

        ``content`` is the structural digest of the claim now in front of the
        reader. ``True`` means the verdict, the grounds and the ratings this
        person judged are the ones produced now; ``False`` means the claim has
        been re-argued since, and the vote stands as history rather than as a
        judgement of what this run says.

        The one spelling of the question, because the queue, the writing
        instrument and the scorer all ask it and two readers of one rule
        disagree eventually. An empty digest on the row reads live, which is
        what "nothing was captured" has to mean.

        The vote is kept either way. Nothing in this ledger is retired: a row
        whose claim has moved on stays readable through
        :meth:`Ledger.for_fingerprint`, and stays the topic's history.
        """
        return not self.content or self.content == content

    def reviewed_prose(self, prose: str) -> bool:
        """Is this vote's **writing** judgement still live?

        Beside :meth:`answers_for` and never folded into it. A style objection
        is about the words on the page, so it expires when the words do — which
        in practice means within the sitting that cast it, because a model
        writes new prose every run. That is the honest scope of a style vote.
        """
        return not self.prose or self.prose == prose

    def to_json(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint,
            "components": self.components.to_json(),
            "content": self.content,
            "prose": self.prose,
            "case": self.case,
            "verdict": self.verdict,
            "voter": self.voter,
            "recorded": self.recorded,
            "reason": self.reason,
            "claim_text": self.claim_text,
            "config": self.config,
            "note": self.note,
            "sitting": self.sitting,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Vote:
        try:
            vote = cls(
                fingerprint=raw["fingerprint"],
                components=Components.from_json(raw["components"]),
                content=raw["content"],
                prose=raw["prose"],
                case=raw["case"],
                verdict=raw["verdict"],
                voter=raw["voter"],
                recorded=raw["recorded"],
                reason=raw.get("reason"),
                claim_text=raw.get("claim_text", ""),
                config=raw.get("config", ""),
                note=raw.get("note", ""),
                sitting=raw.get("sitting", ""),
            )
        except (KeyError, TypeError) as exc:
            raise LedgerError(f"malformed vote: {exc}") from exc
        except FingerprintError as exc:
            raise LedgerError(f"malformed vote components: {exc}") from exc
        except ContentError as exc:
            raise LedgerError(f"malformed vote digest: {exc}") from exc
        return vote


def cast(
    components: Components,
    case: str,
    verdict: VoteChoice,
    voter: str,
    *,
    content: str,
    prose: str,
    reason: str | None,
    claim_text: str,
    config: str,
    note: str,
    sitting: str,
    version: int | None = None,
) -> Vote:
    """Build one validated vote, stamping its fingerprint and the time.

    The version comes from :data:`~evals.harness.fingerprint.VERSION_FOR` keyed
    by the claim's own framework, never from a default. A default is a single
    rule for a table with one row per package: it keyed an ASVS claim under
    STRIDE's rule, which reads an action verb an ASVS claim does not carry, so
    every ASVS vote raised instead of recording. ``version`` stays overridable
    for a caller re-keying a row deliberately.

    ``components`` is stamped with ``case`` as its scope, so the fields the key
    is made of and the case the row is filed under cannot disagree. A caller
    that composed both separately would be the second reader of one fact, and
    the disagreement would be sixteen hex characters nobody could read.

    ``content``, ``prose`` and the five fields after them are keyword-only and
    have no default, so each caller states what the row records.
    ``content`` and ``prose`` have no default for a second reason. They are
    the two digests of the claim the reviewer was shown, from
    :mod:`evals.harness.content`. A caller that could omit them would write a
    row that goes on answering for a claim nobody has read since — which is
    exactly what the fields exist to stop.
    """
    if version is None:
        version = version_for(components.framework)
    components = replace(components, scope=case)
    return Vote(
        fingerprint=fingerprint(components, version=version),
        components=components,
        content=content,
        prose=prose,
        case=case,
        verdict=verdict,
        voter=voter,
        recorded=datetime.now(UTC).isoformat(timespec="seconds"),
        reason=reason,
        claim_text=claim_text,
        config=config,
        note=note,
        sitting=sitting,
    )


#: The types of a correspondence in which the earlier occurrences answer for
#: the later ones: a one-to-one pair, a split and a merge (rule 9 of ADR 0183).
#: A group that is ambiguous, gone or new joins nothing.
JOINING: frozenset[CorrespondenceKind] = frozenset({"one-to-one", "split", "merge"})

#: One finding over one or more assessments: its fingerprint, and the sorted
#: distinct targets and mechanisms of its occurrences. The queue asks one
#: question per finding, and the pool counts by it.
FindingIdentity = tuple[str, tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]]


def occurrence(label: str, value: str, components: Components) -> Occurrence[str]:
    """A finding or a vote as an occurrence of the correspondence (ADR 0183).

    The key is the fingerprint ``value``. The place is the folded targets of
    ``components``, and the mechanism is its mechanism.
    """
    return Occurrence(
        label=label,
        key=value,
        place=frozenset(components.targets),
        mechanism=frozenset(components.mechanism),
    )


def _vote_occurrences(votes: Mapping[str, Vote]) -> list[Occurrence[str]]:
    return [
        occurrence(label, vote.fingerprint, vote.components)
        for label, vote in votes.items()
    ]


def _joining(groups: Iterable[Correspondence]) -> Iterator[Correspondence]:
    return (group for group in groups if group.kind in JOINING)


#: One occurrence in :func:`finding_groups`: the index of its side and its label.
_Member = tuple[int, str]


def finding_groups(
    sides: Sequence[Sequence[Occurrence[str]]],
) -> list[frozenset[_Member]]:
    """The findings over two or more assessments, as sets of occurrences.

    Inside one side, two occurrences join where their keys are equal and their
    mechanisms are not distinct
    (:func:`~katra.claim_identity.distinct_mechanisms`). For each pair of
    sides, :func:`~katra.correspondence.correspond` runs under the equality of
    the key, and each group of a type in :data:`JOINING` joins its
    occurrences. A finding is a connected component of the joins, so no order
    of a side or of the sides chooses a group (rule 9 of ADR 0183).
    """
    parent: dict[_Member, _Member] = {
        (index, item.label): (index, item.label)
        for index, side in enumerate(sides)
        for item in side
    }

    def root(member: _Member) -> _Member:
        while parent[member] != member:
            parent[member] = parent[parent[member]]
            member = parent[member]
        return member

    def join(members: Iterable[_Member]) -> None:
        first, *rest = members
        for member in rest:
            parent[root(member)] = root(first)

    for index, side in enumerate(sides):
        for one, other in combinations(side, 2):
            if one.key == other.key and not distinct_mechanisms(
                one.mechanism, other.mechanism
            ):
                join([(index, one.label), (index, other.label)])
    for (first, earlier), (second, later) in combinations(enumerate(sides), 2):
        for group in _joining(correspond(earlier, later, operator.eq)):
            join(
                [(first, label) for label in group.earlier]
                + [(second, label) for label in group.later]
            )
    found: dict[_Member, set[_Member]] = {}
    for member in parent:
        found.setdefault(root(member), set()).add(member)
    return [frozenset(group) for group in found.values()]


def _identity(votes: Iterable[Vote]) -> FindingIdentity:
    held = list(votes)
    return held[0].fingerprint, tuple(
        sorted({(v.components.targets, v.components.mechanism) for v in held})
    )


def _by_voter(votes: Iterable[Vote]) -> dict[str, dict[str, Vote]]:
    """The votes of each voter, each labelled by its position in ``votes``."""
    found: dict[str, dict[str, Vote]] = {}
    for position, vote in enumerate(votes):
        found.setdefault(vote.voter, {})[str(position)] = vote
    return found


def _findings_of(sides: Sequence[Mapping[str, Vote]]) -> list[list[Vote]]:
    """The votes of each finding, with each voter as one side."""
    groups = finding_groups([_vote_occurrences(side) for side in sides])
    return [[sides[index][label] for index, label in group] for group in groups]


@dataclass
class Ledger:
    """Every vote ever cast, in the order it was cast.

    Loaded whole. At a corpus of thirteen cases and a few hundred findings the
    files are small enough that streaming would gain nothing and lose the
    ability to answer a question about the whole history in one pass. When
    they stop being small the answer is a different store, not a lazier
    reader.
    """

    votes: list[Vote] = field(default_factory=list)
    path: Path | None = None

    def __len__(self) -> int:
        return len(self.votes)

    def __iter__(self) -> Iterator[Vote]:
        return iter(self.votes)

    def current(self) -> tuple[Vote, ...]:
        """The live votes, in the order they were cast.

        A later vote of one voter replaces each earlier live vote of that
        voter that it corresponds to.
        :func:`~katra.correspondence.correspond` compares each new vote with
        the live votes of its voter, under the equality of the fingerprint, and
        a group of a type in :data:`JOINING` replaces its earlier votes. The
        file is append-only, so its order is the order of the votes. That
        order decides which vote corrects another, and which vote of a merge
        answers in :meth:`verdicts_for` (rule 9 of ADR 0183).
        """
        live: dict[str, dict[str, Vote]] = {}
        for position, vote in enumerate(self.votes):
            held = live.setdefault(vote.voter, {})
            new = occurrence(str(position), vote.fingerprint, vote.components)
            for group in _joining(
                correspond(_vote_occurrences(held), [new], operator.eq)
            ):
                for label in group.earlier:
                    del held[label]
            held[str(position)] = vote
        return tuple(
            vote
            for _, vote in sorted(
                (int(label), vote)
                for held in live.values()
                for label, vote in held.items()
            )
        )

    def verdicts_for(
        self,
        findings: Iterable[Occurrence[str]],
        live: Sequence[Vote] | None = None,
    ) -> dict[str, dict[str, Vote]]:
        """Each voter's live vote on each finding of one assessment.

        **The one reader of which vote answers a finding.** ``findings`` holds
        the occurrences of one assessment (:func:`occurrence`), each with a
        label that is unique in it. For each voter,
        :func:`~katra.correspondence.correspond` takes the live votes of that
        voter as the earlier side and ``findings`` as the later side, under
        the equality of the fingerprint. In a group of a type in
        :data:`JOINING`, the latest vote of the group answers each finding of
        the group. So a vote answers each finding of a split, and in a merge
        the later vote answers. A finding of an ambiguous group gets no vote.
        The vote of one voter never takes a finding from the vote of another
        voter (rule 9 of ADR 0183).

        The result maps the label of each answered finding to its voters and
        their votes. ``live`` is :meth:`current` already read, for a caller
        that asks about many assessments.
        """
        later = list(findings)
        answers: dict[str, dict[str, Vote]] = {}
        held = _by_voter(self.current() if live is None else live)
        for voter, votes in held.items():
            for group in _joining(
                correspond(_vote_occurrences(votes), later, operator.eq)
            ):
                latest = votes[max(group.earlier, key=int)]
                for label in group.later:
                    answers.setdefault(label, {})[voter] = latest
        return answers

    def pool(self) -> frozenset[FindingIdentity]:
        """The reference pool: every finding a live verdict puts in it.

        Derived, never stored. A pool file kept beside the ledger would be a
        second source of truth that could disagree with it, and the disagreement
        would be silent. Recomputing costs one pass over a small file. Counted
        by :data:`FindingIdentity`, so two findings under one fingerprint are two.
        """
        return frozenset(self.pool_members())

    def pool_members(self) -> dict[FindingIdentity, frozenset[Components]]:
        """Each finding in the pool, against the components of its live votes.

        The components are what a re-key keeps, so two pools keyed under two
        rules compare by these where their identities cannot. Each voter is
        one side of :func:`finding_groups`, over the live votes that put a
        finding in the pool.
        """
        joining = [vote for vote in self.current() if vote.joins_the_pool]
        members: dict[FindingIdentity, set[Components]] = {}
        for votes in _findings_of(list(_by_voter(joining).values())):
            members.setdefault(_identity(votes), set()).update(
                vote.components for vote in votes
            )
        return {identity: frozenset(held) for identity, held in members.items()}

    def for_fingerprint(self, value: str) -> tuple[Vote, ...]:
        """Every vote on one finding, oldest first, including superseded ones."""
        return tuple(vote for vote in self.votes if vote.fingerprint == value)

    def voters(self) -> tuple[str, ...]:
        """Everyone who has ever voted, sorted, for the agreement measures."""
        return tuple(sorted({vote.voter for vote in self.votes}))

    def double_voted(self) -> tuple[FindingIdentity, ...]:
        """Findings two or more people answered independently.

        The sample that measures reviewer agreement, which is the ceiling on
        what any single vote can mean. Each voter is one side of
        :func:`finding_groups`, over each vote of that voter. Counted by
        :data:`FindingIdentity`, so two people who answered two findings under
        one fingerprint are not a double vote.
        """
        return tuple(
            sorted(
                _identity(votes)
                for votes in _findings_of(list(_by_voter(self.votes).values()))
                if len({vote.voter for vote in votes}) > 1
            )
        )


def load_ledger(path: Path | str) -> Ledger:
    """Read every voter's file in filename order, failing closed on any row.

    ``path`` is the ledger *directory*, one ``<login>.jsonl`` per voter. A
    missing directory is an empty ledger rather than an error: before the
    first sitting there are no votes, and that is a starting state and not a
    fault. A single ledger file is refused outright — the ledger is a directory
    (#322), and reading a file as empty would silently discard votes.
    """
    path = Path(path)
    if path.is_file():
        raise LedgerError(
            f"{path}: the ledger is a directory of <login>.jsonl files, one"
            " per voter; a single ledger file is not a shape this loader reads"
        )
    if not path.exists():
        return Ledger(votes=[], path=path)

    votes: list[Vote] = []
    for file in voter_files(path):
        votes.extend(_read_voter_file(file))
    return Ledger(votes=votes, path=path)


def voter_files(path: Path) -> tuple[Path, ...]:
    """Each voter's file in the ledger directory ``path``, in filename order."""
    return tuple(sorted(path.glob("*.jsonl")))


def _read_voter_file(path: Path) -> list[Vote]:
    """One voter's history, every row checked against the filename it lives in."""
    login = path.stem
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LedgerError(f"{path}: cannot be read: {exc}") from exc

    votes: list[Vote] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LedgerError(f"{path}:{number}: invalid JSON: {exc}") from exc
        try:
            vote = Vote.from_json(raw)
        except LedgerError as exc:
            raise LedgerError(f"{path}:{number}: {exc}") from exc
        if vote.voter != login:
            raise LedgerError(
                f"{path}:{number}: names voter {vote.voter!r}, but this file"
                f" is {login!r}'s; one voter's history lives in one file"
            )
        votes.append(vote)
    return votes


def append_vote(vote: Vote, path: Path | str) -> Vote:
    """Add one vote to the end of its voter's file, and never touch what is there.

    ``path`` is the ledger directory; the vote routes to
    ``<path>/<voter>.jsonl``, which is safe because :class:`Vote` refused any
    voter that does not hold the GitHub login shape. Opened in append mode
    with one ``write`` of one line, so a crash mid-sitting truncates at a row
    boundary rather than corrupting the row before it. The directory is
    created because a first sitting should not fail on a missing folder.
    """
    directory = Path(path)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{vote.voter}.jsonl"
    line = json.dumps(vote.to_json(), ensure_ascii=False, sort_keys=True)
    try:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        raise LedgerError(f"{target}: cannot be written: {exc}") from exc
    return vote


def write_all(votes: Sequence[Vote], path: Path | str) -> None:
    """Write a whole ledger atomically per file. For a re-key and for tests, never for a
    vote.

    A re-key under a new fingerprint version rewrites every row from its
    stored components. That is the one legitimate whole-ledger write. Every
    line serialises before the first byte lands, so a row that cannot
    serialise raises while the files on disk are still whole; each file then goes
    through a temporary sibling and a rename, so an interruption between two
    files leaves every file whole — old or new — and git covers that window.
    """
    directory = Path(path)
    lines_by_voter: dict[str, list[str]] = {}
    for vote in votes:
        line = json.dumps(vote.to_json(), ensure_ascii=False, sort_keys=True)
        lines_by_voter.setdefault(vote.voter, []).append(line)
    directory.mkdir(parents=True, exist_ok=True)
    for login, lines in sorted(lines_by_voter.items()):
        _replace_voter_file(directory / f"{login}.jsonl", lines)


def _replace_voter_file(path: Path, lines: list[str]) -> None:
    # A temporary file in the *same* directory, so the rename below is atomic:
    # ``os.replace`` is only atomic within one filesystem, and the system
    # temporary directory is often a different one.
    scratch = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with scratch.open("w", encoding="utf-8") as handle:
            handle.write("".join(line + "\n" for line in lines))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(scratch, path)
    except OSError as exc:
        scratch.unlink(missing_ok=True)
        raise LedgerError(f"{path}: cannot be written: {exc}") from exc


def rekey(votes: Iterable[Vote]) -> list[Vote]:
    """Recompute every fingerprint from stored components, under the table.

    The operation that makes a better recogniser affordable: no re-vote, no
    provider, no credentials, and the answer is a pure function of the ledger.
    A vote whose components cannot satisfy its framework's version raises, so a
    partial re-key is impossible.

    Each row is keyed under :data:`~evals.harness.fingerprint.VERSION_FOR` for **its
    own** framework rather than under one version for the file. One version for the
    file cannot be right once the table holds two: a ledger carrying a STRIDE row and
    an ASVS row has no single value that re-keys it, because either choice raises on
    the other package's rows. So a rule improves by editing its package's entry in the
    table, and this recomputes what that moved.
    """
    moved = []
    for vote in votes:
        try:
            key = fingerprint(
                vote.components, version=version_for(vote.components.framework)
            )
        except FingerprintError as exc:
            # Name the row. Refusing the whole ledger is right -- a partial
            # re-key is worse -- but an audit found the refusal unactionable,
            # because the message said only that some row somewhere could not
            # move, over a file that holds thousands.
            raise FingerprintError(
                f"{vote.voter}'s vote on {vote.case} ({vote.fingerprint}): {exc}"
            ) from exc
        moved.append(replace(vote, fingerprint=key))
    return moved


def command_rekey(args: argparse.Namespace) -> int:
    """Recompute every vote's fingerprint under a new rule, in place.

    The operation the whole versioning argument rests on: a better recogniser
    changes every key, and a vote stores its **components** rather than its
    hash, so moving the ledger is arithmetic over a file. No provider, no
    credentials, no re-vote: the ledger stores each vote's components, so a
    version bump is a pure recomputation over the file.

    Every row is keyed under its own framework's entry in ``VERSION_FOR``, so
    the way to move a rule is to edit that entry and run this. There is no
    target version to pass: one version for the whole file stopped being a
    coherent request when the table grew its second row.

    Refuses to write anything unless ``--yes`` is given, like ``promote``: this
    rewrites the only human record in the repository, and a preview that also
    edited would be a preview nobody could trust. Each voter's file is replaced
    by an atomic rename, so an interrupted re-key leaves every file whole —
    old or new — rather than half of a new one.
    """
    path = Path(args.ledger)
    current = load_ledger(path)
    if not current:
        print(f"{path}: no votes to re-key")
        return 0

    try:
        moved = rekey(current.votes)
    except FingerprintError as exc:
        print(f"cannot re-key: {exc}")
        return 1

    changed = sum(
        1
        for before, after in zip(current.votes, moved, strict=True)
        if before.fingerprint != after.fingerprint
    )
    was = sorted({fingerprint_version(v.fingerprint) for v in current.votes})
    now = sorted({fingerprint_version(v.fingerprint) for v in moved})
    print(f"{len(moved)} votes at version {was} -> {now}")
    print(f"{changed} fingerprints move, {len(moved) - changed} unchanged")
    # Both pools are computed, not one asserted to hold for the other: a
    # re-key that moves a row to a different finding is what this must catch.
    # Compared by the votes each finding holds, never by key: a re-key moves
    # every key of a row whose version changed.
    before = set(current.pool_members().values())
    after = set(Ledger(votes=moved).pool_members().values())
    if before == after:
        print(f"{len(before)} findings in the pool, before and after")
    else:
        print(
            f"POOL MOVED: {len(before)} findings before, {len(after)} after."
            " The new rule puts the pool's votes into other findings: it joins"
            " findings the old rule kept apart, or splits one. Read those rows"
            " before you write."
        )

    if not args.yes:
        print("\npreview only; nothing written. Re-run with --yes to apply.")
        return 0

    write_all(moved, path)
    print(f"\n{path} rewritten")
    return 0
