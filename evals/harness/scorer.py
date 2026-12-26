"""Scoring produced threats against a golden case's reference set.

It is mechanical everywhere, and a human answers the one question code cannot:

1. Lane prefilter, mechanical. A produced threat is only ever a candidate for
   same-category references. That is not a shortcut: the scorer rejects misfiled
   threats and never recategorizes them. It cuts the pair count about sixfold
   for free.
2. Per-pair claim equivalence, mechanical. This is the identity rule from
   :mod:`evals.harness.identity`, which is endpoint subset plus one action, with
   one ruling per pair that is individually auditable in the run artifact. It
   refuses a pair it cannot read rather than guessing, so a reference claim
   without a verb fails the sweep loudly.
3. The correspondence, mechanical. :func:`~katra.correspondence.correspond`
   pairs the references and the threats (ADR 0183). The matcher is its key
   relation. The function accepts a pair only where each side is the single
   best partner of the other, so no order chooses a pair. It runs twice: first
   over the own reading of each reference, then over the ruled readings of the
   references and the threats that the first call left alone. A reference in a
   one-to-one pair, a split or a merge is found. A reference in an ambiguous
   group is missed, and the score counts it apart.
4. The vote status of the unmatched, voted. Unmatched is not a false positive.
   References are non-exhaustive by construction, so that rule would punish
   finding real threats and push every tuning cycle toward under-reporting. The
   scorer keys each unmatched threat by its fingerprint and looks it up in the
   vote ledger. A substance down-vote rejects it and gates. A vote that joins
   the pool marks it real but unlisted. A finding nobody answered is
   ``unvoted``, which is visible, non-gating, and exactly what the review queue
   serves. A finding whose votes were all cast on an earlier version of the
   argument is ``stale``, which gates nothing and pools nothing: the fingerprint
   is blind to what a claim says, so a vote status carried across a re-argument
   would read as a person validating what this run says.
5. Severity calibration, mechanical. ``derive_severity_level`` is shipped
   arithmetic, and comparing bands needs no vote.

Two things this module deliberately does not do. It scores element agreement at
the citation level and never uses it as a prefilter: the endpoint resolution
inside the rule handles the flow-versus-process spelling, and the per-pair
Jaccard here reports citation quality on matched pairs. It also never calls an
unmatched threat a false positive on its own: a ``needs-info`` threat is keyed
and looked up like a confirmed one, and only a person's vote rejects either.

Every number here is rule-relative and ledger-relative. It is valid for tracking
movement and comparing configurations. It is not an absolute, and it is not
comparable to published figures from other tools. The matching half is
deterministic, so it cannot move between two runs of one configuration. The
vote-status half moves only when a person votes.

The scorer takes :class:`~katra.frameworks.stride.record.DraftThreat` rather than
:class:`~katra.frameworks.stride.record.Threat`, so the same function scores the
pre-critic union and the post-critic report. Nothing is promoted to make that
work. ``verdict`` and ``confidence`` are the critic's outputs, and synthesizing
them to measure the critic would decide the answer by fiat, so the scorer reads
neither.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, get_args

from evals.harness import audit
from evals.harness.content import structural
from evals.harness.fingerprint import Components, key_claim
from evals.harness.identity import (
    CaseFlows,
    ClaimPair,
    ClaimRuling,
    Matcher,
    channels,
    endpoint_form,
)
from evals.harness.ledger import JOINING, Ledger, Vote, occurrence
from evals.harness.rates import (
    complete_mean,
    jaccard,
    mean,
    ratio,
    rounded_difference,
    rounded_figure,
    shown_figure,
)
from evals.harness.reference import MUST_FIND, GoldenCase, ReferenceThreat
from evals.harness.standings import SubstanceClass
from katra.claim_identity import NO_ROWS, mechanism_of
from katra.claims import (
    SeverityLevel,
    derive_severity_level,
)
from katra.correspondence import (
    Correspondence,
    CorrespondenceKind,
    Occurrence,
    correspond,
)
from katra.frameworks.stride.record import DraftThreat, StrideCategory
from katra.system_model import ModelIndex

if TYPE_CHECKING:
    from evals.harness.instruments import Cases


def candidate_claim(threat: DraftThreat) -> str:
    """The produced threat's claim, as a pair carries it.

    The ``title``: one scannable line naming the attacker action and its
    target, which is exactly the register a ``ReferenceThreat.claim`` is
    written in. Grading the 4000-character ``description`` instead would grade
    prose no one asked the model to reproduce, and it is what the recorded
    calibration fixtures were written against — so the matching task offline
    and the matching task in a live run are the same task. It is defined on the
    *draft* base class for the same reason: a draft and the threat it becomes
    are matched on the same string, or critic yield compares two numbers that
    were never comparable.
    """
    return threat.title


@dataclass(frozen=True)
class PairRuling:
    """One ruled pair, kept whole for the run artifact."""

    reference_index: int
    threat_id: str
    category: StrideCategory
    cross_lane: bool
    match: bool
    rationale: str

    def to_json(self) -> dict[str, Any]:
        return {
            "reference_index": self.reference_index,
            "threat_id": self.threat_id,
            "category": self.category,
            "cross_lane": self.cross_lane,
            "match": self.match,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class MatchedPair:
    """A reference and the produced threat assigned to it."""

    reference_index: int
    threat_id: str
    tier: str
    element_overlap: bool
    element_jaccard: float
    reference_level: SeverityLevel
    produced_level: SeverityLevel
    likelihood_agrees: bool
    impact_agrees: bool

    @property
    def must_find(self) -> bool:
        """Whether the reference behind this pair drives the hard recall gate.

        The same property :class:`~evals.harness.reference.ReferenceThreat`
        carries, on the pair the scorer emits, so a reader holding either one
        asks the question rather than comparing the string.
        """
        return self.tier == MUST_FIND

    def to_json(self) -> dict[str, Any]:
        return {
            "reference_index": self.reference_index,
            "threat_id": self.threat_id,
            "tier": self.tier,
            "element_overlap": self.element_overlap,
            "element_jaccard": rounded_figure(self.element_jaccard, 3),
            "reference_level": self.reference_level,
            "produced_level": self.produced_level,
            "likelihood_agrees": self.likelihood_agrees,
            "impact_agrees": self.impact_agrees,
        }


#: Where an unmatched produced threat stands with the reviewers.
#:
#: ``rejected`` — a current vote carries a substance reason, so a person read
#: the finding and said the analysis is wrong. The one gating status.
#: ``pooled`` — a current vote puts it in the pool: real, just not in the
#: reference set yet. ``promotion_candidates`` surfaces these.
#: ``open`` — somebody answered ``unsure`` or ``needs-evidence``; neither
#: gates nor pools.
#: ``unvoted`` — nobody answered. Non-gating and visible, and exactly the set
#: the review queue serves.
#: ``stale`` — somebody answered, and the claim has been re-argued since: its
#: verdict, its grounds or its ratings differ from the ones they judged (ADR
#: 0029). It gates nothing and pools nothing, because the person judged a
#: different argument; the vote stands in the ledger and the queue asks its
#: voter again. This is what stops an identity match reading as a human
#: validation of what this run says.
VoteStatus = Literal["rejected", "pooled", "open", "unvoted", "stale"]


@dataclass(frozen=True)
class UnlistedThreat:
    """An unmatched produced threat, its fingerprint, and its vote status.

    The fingerprint is the join key to the vote ledger and the review queue:
    the vote status recorded here is the ledger's answer at scoring time, and the
    same key re-reads the ledger after the next sitting with no re-run.

    A vote status is read against the claim this run produced, never against the
    fingerprint alone. A vote whose structural digest differs from this claim's
    stands ``stale``. A title and an explanation can change to text that asserts
    the opposite of the finding while no key moves, so a vote status carried across
    that change would call a contradiction a human-validated finding.
    """

    threat_id: str
    category: StrideCategory
    claim: str
    fingerprint: str
    status: VoteStatus

    def to_json(self) -> dict[str, Any]:
        return {
            "threat_id": self.threat_id,
            "category": self.category,
            "claim": self.claim,
            "fingerprint": self.fingerprint,
            "standing": self.status,
        }


@dataclass(frozen=True)
class LaneError:
    """A produced threat that matches a reference in a *different* lane.

    The only way lane accuracy is observable at all: in-lane matching cannot
    see a misfiled threat by construction. Recorded here, and deliberately
    **not** counted as a recall hit — misfiled threats are rejected rather than
    recategorized, so the reference stays a miss.
    """

    threat_id: str
    produced_category: StrideCategory
    reference_index: int
    reference_category: StrideCategory
    rationale: str

    def to_json(self) -> dict[str, Any]:
        return {
            "threat_id": self.threat_id,
            "produced_category": self.produced_category,
            "reference_index": self.reference_index,
            "reference_category": self.reference_category,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class CaseScore:
    """Everything one case's scoring produced, metrics and evidence alike."""

    case_id: str
    exemplar_proximity: str
    #: Whether the case is held out of tuning, so its figures are reported apart.
    holdout: bool
    produced_ids: tuple[str, ...]
    produced_count: int
    reference_count: int
    must_find_total: int
    #: One pair for each reference and each threat of a one-to-one pair, a
    #: split or a merge. A split gives one pair for each of its threats, and a
    #: merge one pair for each of its references.
    matched: tuple[MatchedPair, ...]
    missed: tuple[int, ...]
    #: The references of an ambiguous group (rule 5 of ADR 0183). Each one is
    #: in ``missed`` too: the correspondence pairs none of them.
    ambiguous: tuple[int, ...]
    lane_errors: tuple[LaneError, ...]
    unlisted: tuple[UnlistedThreat, ...]
    #: Unmatched threats citing an element the blessed model does not hold.
    #: Only an ``end-to-end`` run can fill this: its lanes cite the IDs a live
    #: extraction spelled, and the references cite the blessed ones, so such a
    #: threat can equal no reference however right its analysis is. Kept apart
    #: from ``unlisted`` because a fingerprint over a foreign ID is a key no
    #: vote can land on, and apart from ``missed`` because the number it feeds
    #: says how much of the gap is spelling rather than analysis (#431).
    foreign: tuple[str, ...]
    rulings: tuple[PairRuling, ...] = field(repr=False)
    severity_confusion: dict[str, int] = field(default_factory=dict)

    # --- Tier 2: the gate-in-waiting -------------------------------------

    @property
    def found(self) -> frozenset[int]:
        """The index of each reference that a pair of :attr:`matched` holds."""
        return frozenset(pair.reference_index for pair in self.matched)

    @property
    def must_find_matched(self) -> int:
        return len({pair.reference_index for pair in self.matched if pair.must_find})

    @property
    def must_find_coverage(self) -> float | None:
        return ratio(self.must_find_matched, self.must_find_total)

    @property
    def expected_coverage(self) -> float | None:
        expected_total = self.reference_count - self.must_find_total
        matched = {
            pair.reference_index for pair in self.matched if pair.tier == "expected"
        }
        return ratio(len(matched), expected_total)

    @property
    def reference_coverage(self) -> float | None:
        """The share of this case's references some produced claim matches.

        **Coverage, not recall, and the distinction is the whole name.** A
        reference is covered when a claim shares its lane, an equivalent action
        and an endpoint-resolved target set one of which contains the other.
        None of that reads what the claim *says*. Replace every finding's title
        and description with "no security problem exists", change nothing else,
        and all three archived Baselines score exactly what they scored before.

        So this tracks whether the run reached the right place under the right
        action. Whether the argument it made there is correct is a separate
        question, answered by a person through the vote ledger and by the
        critic on the way into the report. Reading this number as "the share of
        real threats found" over-claims in the direction nothing here can
        check. See https://github.com/mstarks01/katra/issues/890.
        """
        return ratio(len(self.found), self.reference_count)

    # --- Tier 3: tracked, never absolute ---------------------------------

    @property
    def lane_accuracy(self) -> float | None:
        """Of the produced threats that correspond to a reference at all, the
        fraction filed in the right lane. Categorization is a documented
        failure mode (arXiv:2505.04101) and otherwise invisible."""
        threats = len({pair.threat_id for pair in self.matched})
        return ratio(threats, threats + len(self.lane_errors))

    @property
    def element_agreement(self) -> float | None:
        """Of matched pairs, the fraction citing at least one shared element.

        Traceability is the property the whole report schema exists for.
        Agreement rather than accuracy, because the denominator is the pairs
        the matcher already matched: a reference the run never reached
        contributes nothing, so a thin run and a well-cited one read alike.
        """
        return ratio(
            sum(1 for pair in self.matched if pair.element_overlap), len(self.matched)
        )

    @property
    def element_jaccard(self) -> float | None:
        return mean(pair.element_jaccard for pair in self.matched)

    @property
    def status_counts(self) -> dict[str, int]:
        counts = Counter(entry.status for entry in self.unlisted)
        return {status: counts.get(status, 0) for status in _VOTE_STATUSES}

    @property
    def eligible_count(self) -> int:
        """How many produced findings could ever raise :attr:`rejected_rate`.

        The size of ``unlisted``, which is the only population
        :func:`_status_of_unmatched` keys and looks up. A matched finding
        never reaches it; neither does a lane error, or one citing an element
        the blessed model does not hold. So this is smaller
        than ``produced_count``, sometimes much smaller, and the gap is the
        part of the report the rate says nothing about.
        """
        return len(self.unlisted)

    @property
    def reviewed_count(self) -> int:
        """How many eligible findings a live vote answers.

        The numerator's real denominator. Rejections can only come from here,
        so a rate over ``produced_count`` beside a ``reviewed_count`` of zero
        is not a low false-positive rate — it is no measurement at all. A
        ``stale`` finding is eligible and not reviewed: its vote judged an
        earlier argument.
        """
        answered, _ = review_coverage(self.status_counts)
        return answered

    @property
    def rejected_rate(self) -> float | None:
        """The one gating Tier 3 number: hallucination is what destroys trust.

        Human-confirmed only: the numerator is findings a person voted down
        for substance. An unvoted finding cannot raise it, so a sweep over a
        cold ledger reads 0.0 — beside the ``unvoted`` and ``stale`` counts,
        which say how much of the answer is still waiting on a sitting.

        **It is not a false-positive rate, and the denominator is why.** It
        divides by every produced finding, while the numerator can only come
        from :attr:`eligible_count` — so producing more conditional findings
        lowers this number without a person reading one of them. Read it beside
        :attr:`eligible_count` and :attr:`reviewed_count`, which
        :meth:`to_json` carries for exactly that reason. The definition matches
        what the recorded artifacts hold, and the two denominators it hides
        travel with it.
        """
        return ratio(self.status_counts["rejected"], self.produced_count)

    @property
    def rejected_rate_of_reviewed(self) -> float | None:
        """The same numerator over the findings somebody actually read.

        The nearest honest thing to precision this harness can compute, and it
        is still not precision: the reviewed set is whatever a sitting reached,
        never a sample drawn to represent the rest.
        """
        return ratio(self.status_counts["rejected"], self.reviewed_count)

    @property
    def unvoted_count(self) -> int:
        """How much of the unlisted set nobody voted on at all.

        A ``stale`` finding is unanswered too: see :attr:`stale_count`.
        """
        return self.status_counts["unvoted"]

    @property
    def stale_count(self) -> int:
        """How much of the unlisted set has votes only on an earlier argument."""
        return self.status_counts["stale"]

    @property
    def severity_exact_rate(self) -> float | None:
        exact = sum(
            1 for pair in self.matched if pair.reference_level == pair.produced_level
        )
        return ratio(exact, len(self.matched))

    def to_json(self) -> dict[str, Any]:
        return {
            "case": self.case_id,
            "exemplar_proximity": self.exemplar_proximity,
            "holdout": self.holdout,
            "counts": {
                "produced": self.produced_count,
                "references": self.reference_count,
                "matched": len(self.found),
                "missed": len(self.missed),
                "ambiguous": len(self.ambiguous),
                "must_find_total": self.must_find_total,
                "must_find_matched": self.must_find_matched,
                "foreign": len(self.foreign),
                # The two denominators `rejected_rate` hides. It divides by
                # `produced`, and its numerator can only come from `eligible`
                # — so the three counts have to travel together or the rate
                # reads as a false-positive rate it is not.
                "eligible": self.eligible_count,
                "reviewed": self.reviewed_count,
                "lane_errors": len(self.lane_errors),
                **self.status_counts,
            },
            "metrics": {
                "must_find_coverage": rounded_figure(self.must_find_coverage, 3),
                "expected_coverage": rounded_figure(self.expected_coverage, 3),
                "reference_coverage": rounded_figure(self.reference_coverage, 3),
                "lane_accuracy": rounded_figure(self.lane_accuracy, 3),
                "element_agreement": rounded_figure(self.element_agreement, 3),
                "element_jaccard": rounded_figure(self.element_jaccard, 3),
                "rejected_rate": rounded_figure(self.rejected_rate, 3),
                "rejected_rate_of_reviewed": rounded_figure(
                    self.rejected_rate_of_reviewed, 3
                ),
                "severity_exact_rate": rounded_figure(self.severity_exact_rate, 3),
            },
            "severity_confusion": self.severity_confusion,
            "matched": [pair.to_json() for pair in self.matched],
            "missed": list(self.missed),
            "ambiguous": list(self.ambiguous),
            "lane_errors": [error.to_json() for error in self.lane_errors],
            "unlisted": [entry.to_json() for entry in self.unlisted],
            "foreign": list(self.foreign),
            "rulings": [ruling.to_json() for ruling in self.rulings],
        }


_VOTE_STATUSES: tuple[VoteStatus, ...] = (
    "rejected",
    "pooled",
    "open",
    "unvoted",
    "stale",
)

#: The statuses a live vote gives, which are the statuses that answer the
#: argument this run produced. ``unvoted`` and ``stale`` are eligible and
#: unanswered.
_ANSWERED: tuple[SubstanceClass, ...] = get_args(SubstanceClass)


def review_coverage(counts: Mapping[str, int]) -> tuple[int, int]:
    """(answered, eligible) over one score row's vote-status counts.

    The one reader of which statuses answer a finding. The scorer's
    ``reviewed`` count, the published table's coverage, the gain gate's
    unanswered count and the count that ``command_run`` prints all read it, so
    the four agree on one population.
    """
    answered = sum(counts.get(status, 0) for status in _ANSWERED)
    eligible = sum(counts.get(status, 0) for status in _VOTE_STATUSES)
    return answered, eligible


def score_case(
    case: GoldenCase,
    produced: Sequence[DraftThreat],
    matcher: Matcher,
    votes: Ledger,
    rows: Mapping[str, str] = NO_ROWS,
) -> CaseScore:
    """Score one case's produced threats against its reference set.

    ``produced`` is a bare threat list rather than a report, and typed at the
    draft base class, so this one function scores both sides of the critic: the
    merged drafts going in, and the report's threats coming out.

    ``votes`` decides the vote status of every unmatched threat. Passing the
    object rather than a path keeps this function pure: the caller loads the
    ledger once, and a test hands in one it built in memory.
    """
    rulings: list[PairRuling] = []
    own, ruled = (
        _relation(positions)
        for positions in _match_in_lane(case, produced, matcher, rulings)
    )
    references = case.stride_claims()
    flows = CaseFlows.of_graph(ModelIndex.of(case.model).flow_endpoints)
    threats = _threat_occurrences(produced, flows, rows)
    groups = _correspond_twice(case, flows, range(len(references)), threats, own, ruled)

    matched = tuple(
        sorted(
            (
                _matched_pair(index, references[index], produced[position])
                for index, position in _found_pairs(groups)
            ),
            key=lambda pair: (pair.reference_index, pair.threat_id),
        )
    )
    found = {pair.reference_index for pair in matched}
    missed = tuple(index for index in range(len(references)) if index not in found)
    ambiguous = tuple(sorted(_labels(groups, "ambiguous", earlier=True)))
    gone = sorted(_labels(groups, "gone", earlier=True))
    new = sorted(_labels(groups, "new", earlier=False))

    lane_errors = _find_lane_errors(
        case, produced, matcher, rulings, flows, threats, (gone, new)
    )
    misfiled = {error.threat_id for error in lane_errors}
    # A threat of an ambiguous group and a threat left alone as ``new`` each
    # take the path of an unmatched threat (rule 8 of ADR 0183).
    unmatched = sorted([*new, *_labels(groups, "ambiguous", earlier=False)])
    unlisted, foreign = _status_of_unmatched(
        case, produced, votes, unmatched, misfiled, rows
    )

    return CaseScore(
        case_id=case.id,
        exemplar_proximity=case.declaration("stride").exemplar_proximity,
        holdout=case.meta.holdout,
        produced_ids=tuple(threat.id for threat in produced),
        produced_count=len(produced),
        reference_count=len(references),
        must_find_total=len(case.must_find_for("stride")),
        matched=matched,
        missed=missed,
        ambiguous=ambiguous,
        lane_errors=lane_errors,
        unlisted=unlisted,
        foreign=foreign,
        rulings=tuple(rulings),
        severity_confusion=_severity_confusion(matched),
    )


#: The pairs of the matcher: a reference index and a position in ``produced``.
_Ruled = frozenset[tuple[int, int]]


def _relation(positions: Mapping[int, Sequence[int]]) -> _Ruled:
    """The pairs of a map of reference index -> positions."""
    return frozenset(
        (index, position) for index, found in positions.items() for position in found
    )


def _threat_occurrences(
    produced: Sequence[DraftThreat], flows: CaseFlows, rows: Mapping[str, str]
) -> dict[int, Occurrence[int]]:
    """Each produced threat as an occurrence, keyed by its position."""
    return {
        position: Occurrence(
            label=str(position),
            key=position,
            place=endpoint_form(threat.affected_element_ids, flows),
            mechanism=mechanism_of(threat, flows, rows),
        )
        for position, threat in enumerate(produced)
    }


def _reference_occurrence(
    case: GoldenCase, index: int, flows: CaseFlows, *, ruled: bool
) -> Occurrence[int]:
    """One reference as an occurrence: its own reading, or its ruled readings.

    The place and the channels of the ruled readings are the union over each
    ruled reading of the reference. A reference with no ruled reading has an
    empty place there, and the matcher relates it to no threat.
    """
    readings = case.stride_readings(index)
    element_ids = [
        element_id
        for _, ids in (readings[1:] if ruled else readings[:1])
        for element_id in ids
    ]
    return Occurrence(
        label=str(index),
        key=index,
        place=endpoint_form(element_ids, flows),
        mechanism=channels(element_ids, flows),
    )


def _correspond_twice(
    case: GoldenCase,
    flows: CaseFlows,
    references: Iterable[int],
    threats: Mapping[int, Occurrence[int]],
    own: _Ruled,
    ruled: _Ruled,
) -> frozenset[Correspondence]:
    """The correspondence of the references and the threats, in two calls.

    The first call reads the own reading of each reference. The second call
    reads the ruled readings, over only the references and the threats that
    the first call left alone as ``gone`` or ``new``. So a ruled reading never
    moves a pair of the first call, and an ambiguous group of the first call
    stays ambiguous (rule 8 of ADR 0183).
    """
    first = correspond(
        (
            _reference_occurrence(case, index, flows, ruled=False)
            for index in references
        ),
        threats.values(),
        lambda index, position: (index, position) in own,
    )
    second = correspond(
        (
            _reference_occurrence(case, index, flows, ruled=True)
            for index in _labels(first, "gone", earlier=True)
        ),
        (threats[position] for position in _labels(first, "new", earlier=False)),
        lambda index, position: (index, position) in ruled,
    )
    return (
        frozenset(group for group in first if group.kind not in ("gone", "new"))
        | second
    )


def _labels(
    groups: Iterable[Correspondence], kind: CorrespondenceKind, *, earlier: bool
) -> set[int]:
    """The index of each occurrence of one side in the groups of one type."""
    return {
        int(label)
        for group in groups
        if group.kind == kind
        for label in (group.earlier if earlier else group.later)
    }


def _found_pairs(groups: Iterable[Correspondence]) -> Iterator[tuple[int, int]]:
    """Each reference and threat of a one-to-one pair, a split or a merge.

    A split or a merge holds one side of one occurrence, so each of its
    occurrences on the other side is compatible with that occurrence.
    """
    for group in groups:
        if group.kind in JOINING:
            for one in group.earlier:
                for other in group.later:
                    yield int(one), int(other)


def _match_in_lane(
    case: GoldenCase,
    produced: Sequence[DraftThreat],
    matcher: Matcher,
    rulings: list[PairRuling],
) -> tuple[dict[int, list[int]], dict[int, list[int]]]:
    """Step 1 and 2: same-lane pairs only, one ruled verdict each.

    Returns two maps of reference index -> the positions in ``produced`` the
    rule called equivalent, which are the key relations of the two calls of
    step 3: the matches the claim's own reading makes, and the ones only a
    ruled reading makes.

    The pair carries both verbs, because the rule's verb half is what separates
    a read from a write against one store. A reference claim with no verb makes
    the rule raise, which fails the sweep and names the case — the corpus
    carries a verb on every claim, so that failure means a new case arrived
    without one.
    """
    own: dict[int, list[int]] = {}
    ruled: dict[int, list[int]] = {}
    for reference_index, reference in enumerate(case.stride_claims()):
        own[reference_index], ruled[reference_index] = [], []
        for position, threat in enumerate(produced):
            if threat.category != reference.category:
                continue
            ruling, by_ruling = _rule(matcher, case, reference_index, threat)
            rulings.append(
                PairRuling(
                    reference_index=reference_index,
                    threat_id=threat.id,
                    category=reference.category,
                    cross_lane=False,
                    match=ruling.match,
                    rationale=ruling.rationale,
                )
            )
            if ruling.match:
                (ruled if by_ruling else own)[reference_index].append(position)
    return own, ruled


#: How a draft's stated position stands to a reference's ruled one. ``holds``:
#: the draft can answer the reference. ``other``: it states another position.
#: ``unstated``: it states none, because the archive holds it with no
#: ``attacker_position``.
PositionFate = Literal["holds", "other", "unstated"]


def position_fate(ruled_position: str | None, stated_position: object) -> PositionFate:
    """How a draft that states one position stands to a reference ruled one.

    **The one reader of the position rule.** A reference with no ruled position
    takes any draft. A ruled one takes only a draft that states that position,
    so a draft that states another one, or none, cannot answer it. The scorer's
    gate reads it through :func:`holds_position`, and the loss report reads it
    to tell a draft that states another position from one that states none.
    """
    if ruled_position is None or stated_position == ruled_position:
        return "holds"
    return "unstated" if stated_position is None else "other"


def none_stated(ruled_position: str | None, stated_positions: Iterable[object]) -> bool:
    """Whether :func:`position_fate` reads every one of ``stated_positions`` as
    ``unstated`` against ``ruled_position``: the items state no position at
    all, so the position rule cannot be read on them. False for no items."""
    fates = {position_fate(ruled_position, stated) for stated in stated_positions}
    return fates == {"unstated"}


def holds_position(ruled_position: str | None, stated_position: object) -> bool:
    """Whether a draft that states one position can answer a reference ruled one."""
    return position_fate(ruled_position, stated_position) == "holds"


def _rule(
    matcher: Matcher, case: GoldenCase, reference_index: int, threat: DraftThreat
) -> tuple[ClaimRuling, bool]:
    """The rule's answer on one pair, and whether only a ruled reading matched.

    The reference's own reading is asked first, and its ruling is the answer
    when no reading matches, so a miss reports the claim as it is written. A
    match on a ruled reading says so in the rationale, because a reader of the
    artifact would otherwise see a match the claim's own fields do not explain.

    A reference a person ruled an attacker position on matches only a draft
    that states that position, so no reading is asked of a draft that states
    another one or none.
    """
    reference = case.stride_claims()[reference_index]
    position = case.ruled_positions.get(reference_index)
    if not holds_position(position, threat.attacker_position):
        return ClaimRuling(
            match=False,
            rationale=f"a person ruled the reference's attacker {position}, and"
            f" the draft states {threat.attacker_position or 'no position'}",
        ), False
    rulings = [
        matcher.equivalent(
            ClaimPair(
                case=case.id,
                category=reference.category,
                reference_claim=reference.claim,
                candidate_claim=candidate_claim(threat),
                reference_element_ids=tuple(element_ids),
                candidate_element_ids=tuple(threat.affected_element_ids),
                reference_verb=verb,
                candidate_verb=threat.verb,
            )
        )
        for verb, element_ids in case.stride_readings(reference_index)
    ]
    if rulings[0].match or not any(ruling.match for ruling in rulings[1:]):
        return rulings[0], False
    ruled = next(ruling for ruling in rulings[1:] if ruling.match)
    return ClaimRuling(
        match=True, rationale=f"a ruled reading: {ruled.rationale}"
    ), True


def _matched_pair(
    reference_index: int, reference: ReferenceThreat, threat: DraftThreat
) -> MatchedPair:
    reference_ids = set(reference.affected_element_ids)
    produced_ids = set(threat.affected_element_ids)
    shared = reference_ids & produced_ids
    return MatchedPair(
        reference_index=reference_index,
        threat_id=threat.id,
        tier=reference.tier,
        element_overlap=bool(shared),
        element_jaccard=jaccard(reference_ids, produced_ids),
        reference_level=reference.severity.level,
        # The matrix rather than the field: ``Severity.level`` is optional
        # until the model validator derives it, and this is that same
        # derivation, which is what the band comparison is defined as.
        produced_level=derive_severity_level(
            threat.severity.likelihood, threat.severity.impact
        ),
        likelihood_agrees=reference.severity.likelihood == threat.severity.likelihood,
        impact_agrees=reference.severity.impact == threat.severity.impact,
    )


def _find_lane_errors(
    case: GoldenCase,
    produced: Sequence[DraftThreat],
    matcher: Matcher,
    rulings: list[PairRuling],
    flows: CaseFlows,
    threats: Mapping[int, Occurrence[int]],
    left: tuple[Sequence[int], Sequence[int]],
) -> tuple[LaneError, ...]:
    """The cross-lane pass, over the references left ``gone`` and the threats
    left ``new`` only.

    Bounded on purpose: a produced threat that already corresponds to a
    reference cannot also be evidence of a lane error, and a reference that
    matched is not missing. A reference or a threat of an ambiguous group
    corresponds in its own lane, so it is not in this pass either.

    Every cross-lane pair is ruled, and the two calls of the correspondence
    that step 3 makes give the pairs, so no order of ``produced`` chooses a
    lane error.
    """
    references = case.stride_claims()
    gone, new = left
    own: set[tuple[int, int]] = set()
    ruled: set[tuple[int, int]] = set()
    rationales: dict[tuple[int, int], str] = {}
    # The threats in ID order, so the rulings of the artifact keep one order.
    for position in sorted(new, key=lambda at: produced[at].id):
        threat = produced[position]
        for reference_index in gone:
            reference = references[reference_index]
            if reference.category == threat.category:
                continue
            ruling, by_ruling = _rule(matcher, case, reference_index, threat)
            rulings.append(
                PairRuling(
                    reference_index=reference_index,
                    threat_id=threat.id,
                    category=reference.category,
                    cross_lane=True,
                    match=ruling.match,
                    rationale=ruling.rationale,
                )
            )
            if ruling.match:
                (ruled if by_ruling else own).add((reference_index, position))
                rationales[reference_index, position] = ruling.rationale

    groups = _correspond_twice(
        case,
        flows,
        gone,
        {position: threats[position] for position in new},
        frozenset(own),
        frozenset(ruled),
    )
    return tuple(
        LaneError(
            threat_id=produced[position].id,
            produced_category=produced[position].category,
            reference_index=reference_index,
            reference_category=references[reference_index].category,
            rationale=rationales[reference_index, position],
        )
        for reference_index, position in sorted(
            _found_pairs(groups), key=lambda pair: (produced[pair[1]].id, pair[0])
        )
    )


def _status_of_unmatched(
    case: GoldenCase,
    produced: Sequence[DraftThreat],
    votes: Ledger,
    unmatched_positions: Sequence[int],
    misfiled: set[str],
    rows: Mapping[str, str],
) -> tuple[tuple[UnlistedThreat, ...], tuple[str, ...]]:
    """Step 4: each unmatched threat's fingerprint, looked up in the ledger.

    Whether the **System Model** supports a claim nobody wrote down is a
    question about prose, and a person answers it — once per fingerprint,
    kept forever. This function only reads the answers. A ``needs-info``
    threat is keyed like any other: a conditional finding can ask an
    irrelevant question, invent its prerequisite, or attach to the wrong
    control, and the first Baseline carried 100 unmatched ones against 16 a
    person could answer. The verdict exempted nothing from a vote; it only
    hid the vote from the numbers. A threat already recorded
    as a lane error is accounted for too, and keying it again would
    double-count one mistake. A threat citing an element the blessed model
    does not hold is counted as ``foreign`` and not keyed either: only an
    end-to-end run produces one, and its fingerprint would name an ID no
    reviewer can resolve.

    The fingerprint is computed exactly the way the review queue computes it,
    because it is the same call: :func:`~evals.harness.fingerprint.key_claim`
    is the one spelling of which version keys a package and which components
    that version reads. Composing the parts here — read the version, build the
    components, hash them — would be a second reader of one rule, and the two
    would disagree the first time either moved.
    """
    unlisted: list[UnlistedThreat] = []
    foreign: list[str] = []
    flows = CaseFlows.of_graph(ModelIndex.of(case.model).flow_endpoints)
    blessed_ids = {element.id for element in case.model.elements()}

    keyed: list[tuple[DraftThreat, str, Components]] = []
    for position in unmatched_positions:
        threat = produced[position]
        if threat.id in misfiled:
            continue
        if not blessed_ids.issuperset(threat.affected_element_ids):
            foreign.append(threat.id)
            continue
        value, components = key_claim(
            "stride",
            case.id,
            threat.category,
            tuple(threat.affected_element_ids),
            flows,
            verb=threat.verb,
            mechanism=mechanism_of(threat, flows, rows),
        )
        keyed.append((threat, value, components))
    # The keyed unmatched threats are the one assessment of the ledger here.
    answers = votes.verdicts_for(
        occurrence(str(index), value, components)
        for index, (_, value, components) in enumerate(keyed)
    )
    for index, (threat, value, _) in enumerate(keyed):
        current = list(answers.get(str(index), {}).values())
        unlisted.append(
            UnlistedThreat(
                threat_id=threat.id,
                category=threat.category,
                claim=candidate_claim(threat),
                fingerprint=value,
                status=_vote_status(current, structural(threat)),
            )
        )
    return tuple(unlisted), tuple(foreign)


def _vote_status(current: Sequence[Vote], content: str) -> VoteStatus:
    """One fingerprint's vote status against the claim this run produced.

    ``content`` is that claim's structural digest. A vote answers only while its
    own digest matches: a claim re-argued since the vote was cast is a different
    argument, and the person judged the earlier one. Those votes fall out first,
    and what is left decides the vote status.

    ``rejected`` wins over ``pooled`` when reviewers disagree: a vote status that
    hid a substance objection behind a second reviewer's up-vote would let the
    gate pass on the vote most favourable to the tool. The disagreement itself
    is the queue's business to surface for a third opinion.

    ``stale`` is the answer when every vote is on an earlier argument, and it
    sits apart from ``unvoted`` because the two are different facts: nobody has
    answered this argument, and somebody answered another one. It gates nothing
    and pools nothing.
    """
    live = [vote for vote in current if vote.answers_for(content)]
    if any(vote.counts_against_analysis for vote in live):
        return "rejected"
    if any(vote.joins_the_pool for vote in live):
        return "pooled"
    if live:
        return "open"
    return "stale" if current else "unvoted"


def _severity_confusion(matched: Iterable[MatchedPair]) -> dict[str, int]:
    """Step 5: the band confusion over matched pairs, purely arithmetic.

    Keyed ``reference->produced`` so a systematic bias (everything inflated one
    band) is readable straight off the artifact.
    """
    counts = Counter(
        f"{pair.reference_level}->{pair.produced_level}" for pair in matched
    )
    return dict(sorted(counts.items()))


def exemplar_delta(scores: Sequence[CaseScore]) -> dict[str, float | None]:
    """The near-vs-far recall delta: tracked, deliberately **non-gating**.

    A case whose figure has no value adds nothing to its mean
    (:func:`~evals.harness.rates.mean`), because each mean reads one sweep. A
    reader comparing two sweeps' figures compares means over the cases each
    sweep could measure.

    A large delta is a finding to act on — the exemplars live in their own
    subtree precisely so they can be diversified — not a build to break.

    "Near" is every architecture the exemplars demonstrate, so the number
    survives the exemplar set growing: with two worked systems and one near case in
    the corpus apiece, this asks the one question worth asking, which is
    whether recall depends on having been shown the architecture. What it
    cannot do is attribute a gap to a *particular* exemplar system — for
    that, read the per-case coverage figures behind it.
    """
    near = [score for score in scores if score.exemplar_proximity == "near"]
    far = [score for score in scores if score.exemplar_proximity == "far"]
    near_coverage = mean(score.reference_coverage for score in near)
    far_coverage = mean(score.reference_coverage for score in far)
    return {
        "near_coverage": rounded_figure(near_coverage, 3),
        "far_coverage": rounded_figure(far_coverage, 3),
        "delta": rounded_difference(near_coverage, far_coverage),
    }


def holdout_split(scores: Sequence[CaseScore]) -> dict[str, float | None] | None:
    """Coverage on the development cases beside coverage on the holdout cases (#744).

    A case whose figure has no value adds nothing to its mean
    (:func:`~evals.harness.rates.mean`), because each mean reads one sweep. A
    reader comparing two sweeps' figures compares means over the cases each
    sweep could measure.

    ``None`` where no holdout case was scored. A fix whose gain shows on the
    development cases and not on the holdout ones was shaped by the cases it was
    read on. A holdout the ledger exhausted counts as a development case
    (:func:`~evals.harness.audit.held_out`).
    """
    ledger = audit.load()
    held = [
        score
        for score in scores
        if audit.held_out(score.case_id, flagged=score.holdout, ledger=ledger)
    ]
    if not held:
        return None
    development = [score for score in scores if score not in held]
    return {
        "development_coverage": rounded_figure(
            mean(score.reference_coverage for score in development), 3
        ),
        "holdout_coverage": rounded_figure(
            mean(score.reference_coverage for score in held), 3
        ),
        "development_must_find_coverage": rounded_figure(
            mean(score.must_find_coverage for score in development), 3
        ),
        "holdout_must_find_coverage": rounded_figure(
            mean(score.must_find_coverage for score in held), 3
        ),
    }


def unlisted_for_promotion(scores: Sequence[CaseScore]) -> list[dict[str, Any]]:
    """The corpus feedback loop: the pool feeds promotion.

    Findings a person voted into the pool — real, just not in the reference
    set — surfaced for the next blessing pass. A non-exhaustive reference set
    converges from real output a reviewer confirmed; it never converges from
    someone trying to be exhaustive up front. The fingerprint rides along so
    the blessing pass can retire the vote's pool membership when the claim
    becomes a reference.

    **Only what a person read.** Promotion writes ``entry.claim`` — this run's
    finding — into the reference set, so a vote cast on a different argument
    must not offer it. ``pooled`` already means that: :func:`_vote_status` drops a
    vote whose structural digest has moved and answers ``stale`` instead, so a
    re-argued finding leaves this list until somebody answers it again.
    """
    return [
        {
            "case": score.case_id,
            "category": entry.category,
            "claim": entry.claim,
            "fingerprint": entry.fingerprint,
        }
        for score in scores
        for entry in score.unlisted
        if entry.status == "pooled"
    ]


def render(scores: Sequence[CaseScore]) -> None:
    """Every case's row, then the near/far exemplar delta under them."""
    for score in scores:
        print(
            f"{score.case_id:<26} must-find {score.must_find_matched}/"
            f"{score.must_find_total}"
            f"  coverage {shown_figure(score.reference_coverage, '.2f')}"
            f" (ambiguous {len(score.ambiguous)})"
            f"  lane {shown_figure(score.lane_accuracy, '.2f')}"
            f"  element {shown_figure(score.element_agreement, '.2f')}"
            f"  rejected {shown_figure(score.rejected_rate, '.2f')}"
            f"  unvoted {score.unvoted_count}"
            f"  stale {score.stale_count}"
            + (f"  foreign {len(score.foreign)}" if score.foreign else "")
        )
    if scores:
        # Named because the rows above are a mean over survivors. The artifact
        # carries the same counts; printing one without the other is how a
        # sweep that lost cases gets quoted as if it had not.
        print(
            f"scored {len(scores)} case(s); a mean above skips a case whose"
            " figure has no value"
        )
        delta = exemplar_delta(scores)
        print(
            f"exemplar delta: near {shown_figure(delta['near_coverage'], '.2f')}"
            f" vs far {shown_figure(delta['far_coverage'], '.2f')}"
            f" = {shown_figure(delta['delta'], '+.2f')} (tracked, non-gating)"
        )
        split = holdout_split(scores)
        if split:
            print(
                f"holdout: coverage {shown_figure(split['holdout_coverage'], '.2f')}"
                " vs development"
                f" {shown_figure(split['development_coverage'], '.2f')}; must-find"
                f" {shown_figure(split['holdout_must_find_coverage'], '.2f')}"
                " vs development"
                f" {shown_figure(split['development_must_find_coverage'], '.2f')}"
            )
        line = audit.exhausted_line(score.case_id for score in scores if score.holdout)
        if line:
            print(line)


def published(blocks: Mapping[str, Any], metric: str, cases: Cases) -> float | None:
    """One metric's mean across the selected cases that **finished**, for the table.

    The knowledge that a STRIDE number lives at ``scores[].metrics`` stays
    here rather than in the generator, so a change to the block's shape is one
    edit in the module that owns it.

    **Conditional on success, never end-to-end.** A case whose graph refused
    its model, or whose fan-in rejected every draft, produces no score and so
    contributes to neither half of this mean. A sweep that lost three cases
    reads the same as one that lost none. A scored case whose figure has no
    value makes the mean have none (:func:`~evals.harness.rates.complete_mean`),
    so two rows of the table never average over different cases. The
    artifact's ``completion`` block carries the ``attempted`` and ``scored``
    counts, which are the numbers to quote beside any mean taken from here.
    """
    rows = blocks.get("scores") or []
    values = [
        row["metrics"][metric]
        for row in rows
        if isinstance(row, Mapping)
        and metric in row.get("metrics", {})
        and cases.wanted(row.get("case"))
    ]
    return complete_mean(values)


def vote_coverage(blocks: Mapping[str, Any]) -> tuple[int, int]:
    """(answered, eligible) unmatched findings, so a reader can weigh the row."""
    rows = blocks.get("scores") or []
    total = answered = 0
    for row in rows:
        counts = row.get("counts", {}) if isinstance(row, Mapping) else {}
        here, eligible = review_coverage(counts)
        total += eligible
        answered += here
    return answered, total


def artifact(scores: Sequence[CaseScore]) -> dict[str, Any]:
    """This instrument's artifact keys.

    The aggregates carry the sweep's verdict alongside them on the envelope, so
    nothing downstream folds an uncertified run into a trusted number unaware.
    """
    return {
        "scores": [score.to_json() for score in scores],
        "exemplar_delta": exemplar_delta(scores) if scores else None,
        "holdout_split": holdout_split(scores),
        "unlisted_for_promotion": unlisted_for_promotion(scores),
    }
