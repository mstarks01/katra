"""Which findings a reviewer is asked about, and in what order.

Human attention is the scarce resource in this whole design, so the order is a
budget rather than a convenience. A finding twenty runs already agree on gives
no new information. A finding that appears in one run of five, or that two
configurations disagree about, gives the most information a single click can.

It is built from finished artifacts and the ledger, and nothing else. There is
no provider, no credential and no engine. That is what lets a sitting happen on
a laptop with the repository checked out, and it is what makes the queue
reproducible: the same artifacts and the same ledger produce the same queue in
the same order.

It is blind by construction. :class:`QueueItem` carries no model name, no tier
and no configuration label. Those live on the
:class:`~evals.harness.ledger.Vote`, and are stamped after the answer. A
reviewer who can see which configuration produced a finding is a reviewer whose
vote can encode a preference about the configuration, which is exactly the bias
the vote exists to escape.

It skips what is already answered. A vote is cast once and kept for ever,
because it hangs on a fingerprint, so the second sitting over a corpus sees only
what the first did not: new findings from a changed configuration, and
disagreements. That is the whole economic argument for the fingerprint.

It re-asks what was re-argued, and only of the person who answered it. A vote
carries the structural digest of the claim it answered (ADR 0029), so a finding
whose verdict, grounds or ratings have moved since is offered again, last in the
order, with the reason saying so and with that reviewer's earlier answer beside
the new claim. A rewording alone does not re-ask: a model writes new prose every
run, and re-asking on that would fill a whole sitting with paraphrases.

It is limited to the named reviewer's own answers on purpose. In a queue built
for nobody, re-offering a re-argued finding would tell this reviewer that
somebody else had answered the earlier version. That is the same leak a row
ranked by the reference pool would cause; see the note below the rows.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from evals.harness import content as digests
from evals.harness import ledger
from evals.harness.fingerprint import Components, key_claim
from evals.harness.identity import NO_FLOWS, CaseFlows, channels
from evals.harness.ledger import (
    Ledger,
    Vote,
    finding_groups,
    github_login,
    occurrence,
)
from katra.claim_identity import (
    grounded_mechanism,
)
from katra.claims import Claim, FrameworkName
from katra.correspondence import Occurrence
from katra.sources import text_digest

#: One finding in one run: the index of the run, the occurrence and the
#: structural digest of the finding.
Sighting = tuple[int, Occurrence[str], str]


@dataclass(frozen=True)
class Finding:
    """One produced claim, reduced to what a reviewer and the queue read.

    Deliberately not a :class:`~katra.claims.Claim`: a queue item must
    not carry a field a reviewer should not see, and the cheapest way to
    guarantee that is a type that has no room for one.
    """

    case: str
    framework: FrameworkName
    lane: str
    title: str
    description: str
    element_ids: tuple[str, ...]
    #: The two digests of the claim this finding shows, from
    #: :mod:`evals.harness.content`. Carried rather than recomputed here: they
    #: are read off the package's own record, which a queue item does not hold,
    #: and :func:`from_claim` is the single place that computes them.
    content: str
    prose: str
    quotes: tuple[str, ...] = ()
    verb: str | None = None
    #: The catalog requirement this claim names, for a package whose claims
    #: carry one. ``None`` where the package composes its identity instead.
    identifier: str | None = None
    #: How many runs of the sweep produced this finding, out of how many ran.
    seen_in: int = 1
    runs: int = 1
    #: The controls the claim's grounds say are unstated or missing, sorted,
    #: from :func:`~katra.claim_identity.grounded_mechanism`. Two findings
    #: under one fingerprint are two questions where these are distinct.
    mechanism: tuple[str, ...] = ()
    #: Each finding that :func:`merge_runs` joined into this one, as the index
    #: of its run and its occurrence. :func:`answered` reads them, so the order
    #: of the runs never decides whether a vote answers.
    sightings: tuple[Sighting, ...] = ()


@dataclass(frozen=True)
class QueueItem:
    """One question for a reviewer, with everything needed to answer it.

    ``why`` is shown to the reviewer as the reason they are being asked. Telling
    somebody *why* their answer matters is the difference between a queue and a
    chore, and it needs one string.
    """

    fingerprint: str
    components: Components
    finding: Finding
    priority: int
    why: str
    #: Each finding of the runs that this item asks about. A vote that answers
    #: one of them answers the item (:func:`answered`).
    sightings: tuple[Sighting, ...]
    #: This reviewer's own earlier answer, where the claim has been re-argued
    #: since they gave it. Empty otherwise, and empty in a queue built for
    #: nobody — another reviewer's answer is exactly what this queue may not
    #: show. ADR 0029: the reader re-reads a change rather than a paraphrase,
    #: and seeing what they said last time is what makes that a re-read.
    previously: str = ""

    @property
    def key(self) -> str:
        """What names this item to the page: its fingerprint, and a digest of
        its mechanism where it has one, because two items may share a
        fingerprint (ADR 0060).

        A digest, because a mechanism holds sibling flow IDs, and a flow ID
        carries both endpoints' IDs and its label, so it has no useful bound.
        """
        mechanism = self.components.mechanism
        if not mechanism:
            return self.fingerprint
        digest = text_digest("\n".join(mechanism))[:16]
        return f"{self.fingerprint}~{digest}"

    @property
    def content(self) -> str:
        """The structural digest a vote on this item records."""
        return self.finding.content

    @property
    def prose(self) -> str:
        """The prose digest a vote on this item records."""
        return self.finding.prose

    @property
    def volatile(self) -> bool:
        """Did the sweep disagree with itself about this finding?"""
        return 0 < self.finding.seen_in < self.finding.runs

    def to_json(self) -> dict[str, Any]:
        """What the review page reads, and nothing else.

        Every key here is one the page renders. The fields it does not render
        stay on the dataclass, where the server reads them: the vote route takes
        `components` from the session rather than from the browser, and the
        question is picked from `finding.framework` here rather than sent. A key
        the page ignores is a field a reviewer's browser holds for no reason,
        and this payload is the one the queue's blindness rests on.
        """
        return {
            "fingerprint": self.fingerprint,
            "key": self.key,
            "case": self.finding.case,
            "lane": self.finding.lane,
            "title": self.finding.title,
            "description": self.finding.description,
            "element_ids": list(self.finding.element_ids),
            "quotes": list(self.finding.quotes),
            "why": self.why,
            # This reviewer's own earlier answer, and empty unless the claim has
            # been re-argued since they gave it. It is never another reviewer's:
            # `restated` narrows to the named voter, which is what keeps this
            # payload blind.
            "previously": self.previously,
        }


#: What a reason is worth, highest first. A table rather than a chain of ``if``
#: so that adding a reason is a row and the order is readable in one place —
#: the same rule ``evals/harness/instruments.py`` applies to measurements.
#:
#: The ordering is an argument about information, not about importance: a
#: finding the sweep disagreed with itself about splits a recall number two
#: ways, so one answer settles more than an answer about a finding every run
#: produced.
PRIORITIES: tuple[tuple[str, int, str], ...] = (
    (
        "volatile",
        30,
        (
            "the sweep found this in some runs and not others, so one answer here"
            " settles which way a recall number should have gone"
        ),
    ),
    (
        "new",
        10,
        (
            "nobody has answered this finding before, so it counts in no number"
            " until somebody does"
        ),
    ),
    (
        "restated",
        5,
        (
            "you answered this finding before and it has been re-argued since —"
            " its verdict, its grounds or its ratings have moved, so your answer"
            " no longer says whether this version is right"
        ),
    ),
)

# Do not rank by whether the reference pool carries the finding. Such a row
# cannot answer that question without answering a different one.
#
# The pool is derived from votes, and this queue skips what is already
# answered. "Answered" is only this queue's voter's, so a pooled finding that
# survives was pooled by *somebody else* -- and the row's weight, its position
# in the order and the reason printed beside it would tell this reviewer how
# another reviewer voted. The second-opinion pass must not learn that.
#
# Ranking by the corpus reference sets would be a different row, and would
# answer the question honestly.


def priority_of(finding: Finding, restated: bool) -> tuple[int, str]:
    """The first reason that applies, with its weight — never the sum.

    Summing would rank a finding that is merely new above a volatile one, and
    volatility is the reason worth a person's click.

    ``restated`` says this reviewer answered this finding when it rested on a
    different verdict, different grounds or different ratings. It sits below
    ``new`` because the topic already has an answer, which gives less
    information than a finding nobody has answered at all.
    """
    reasons = {
        "volatile": 0 < finding.seen_in < finding.runs,
        "new": not restated,
        "restated": restated,
    }
    for name, weight, why in PRIORITIES:
        if reasons[name]:
            return weight, why
    raise AssertionError("'new' and 'restated' partition every finding")


def answered(
    ledger: Ledger,
    *,
    voter: str,
    sitting: str,
    items: Sequence[QueueItem],
) -> frozenset[str]:
    """The keys of the items this queue skips, and the two answers that do not count.

    ``needs-evidence`` is not an answer about the finding. The reviewer said
    they could not judge it from what they were shown, and the button says
    "Needs more evidence" -- so treating it as answered would take the finding
    out of their queue for good, which is the opposite of what they asked for.

    So it holds for the sitting it was cast in and no longer: enough to stop the
    finding coming straight back in the same session, and not enough to lose it.
    A later sitting asks again, over whatever evidence exists by then, which is
    what the reviewer was asking for.

    An answer on a **re-argued** claim does not count either, and that is
    :func:`restated`. A named reviewer's own vote skips an item only where the
    structural digest of the vote agrees with the digest of the item. Which
    vote answers an item is
    :meth:`~evals.harness.ledger.Ledger.verdicts_for`'s rule, over ``items``
    as one assessment (rule 9 of ADR 0183).

    Only ``voter``'s own votes count, so another reviewer's answer never takes
    an item out of this queue. A ``voter`` that
    :func:`~evals.harness.ledger.github_login` refuses raises
    :class:`~evals.harness.ledger.LedgerError`: a queue is built for one named
    reviewer, whose votes the ledger accepts.

    **Public because the app re-asks the same question per request.** It builds
    the queue once and filters it again on every serve. The app calls this
    function, so one rule applies: a second copy could count a
    `needs-evidence` answer as answered and drop what this re-offers. One rule
    needs one reader.
    """
    github_login(voter)
    return frozenset(
        item.key
        for item, vote, contents in _own_votes(ledger, voter, items)
        if (vote.verdict != "needs-evidence" or vote.sitting == sitting)
        and any(vote.answers_for(content) for content in contents)
    )


def restated(
    ledger: Ledger,
    *,
    voter: str,
    items: Sequence[QueueItem],
) -> dict[str, str]:
    """The key of each item this reviewer answered on a claim that has moved
    since, with what they said.

    What :func:`answered` no longer skips, said positively, so the queue can
    print the reason beside the item rather than calling a re-argued finding
    new — and can show the reader their own earlier answer beside the new claim,
    which is what makes the second look a re-read. Both read
    :meth:`~evals.harness.ledger.Vote.answers_for` — one rule, one reader — and
    both narrow to the named reviewer's own votes for the reason
    :func:`answered` gives.
    """
    return {
        item.key: _said(vote)
        for item, vote, contents in _own_votes(ledger, voter, items)
        if not any(vote.answers_for(content) for content in contents)
    }


def _own_votes(
    ledger: Ledger, voter: str, items: Sequence[QueueItem]
) -> Iterator[tuple[QueueItem, Vote, frozenset[str]]]:
    """Each item that a live vote of ``voter`` answers, with that vote and the
    structural digests of the sightings that it answers.

    Each run is one assessment of
    :meth:`~evals.harness.ledger.Ledger.verdicts_for`, over the sightings of
    the items. A vote that answers a sighting of an item answers the item.
    Where two votes answer one item, the later vote answers (rule 9 of ADR
    0183). A caller compares the vote with the digests of the sightings that
    the vote answers, so the finding that the page shows never decides it.
    """
    live = tuple(vote for vote in ledger.current() if vote.voter == voter)
    later = {id(vote): position for position, vote in enumerate(live)}
    runs: dict[int, list[Occurrence[str]]] = {}
    owner: dict[tuple[int, str], tuple[str, str]] = {}
    for item in items:
        for run, seen, content in item.sightings:
            runs.setdefault(run, []).append(seen)
            owner[(run, seen.label)] = (item.key, content)
    found: dict[str, tuple[Vote, set[str]]] = {}
    for run, seen_in_run in runs.items():
        for label, held in ledger.verdicts_for(seen_in_run, live).items():
            (key, content), vote = owner[(run, label)], held[voter]
            if key not in found or later[id(vote)] > later[id(found[key][0])]:
                found[key] = (vote, {content})
            elif found[key][0] is vote:
                found[key][1].add(content)
    for item in items:
        if item.key in found:
            vote, contents = found[item.key]
            yield item, vote, frozenset(contents)


def _said(vote: ledger.Vote) -> str:
    """One reviewer's own answer, as a line to show them beside the new claim."""
    return f"{vote.verdict} ({vote.reason})" if vote.reason else vote.verdict


def build_queue(
    findings: Iterable[Finding],
    flows_by_case: Mapping[str, CaseFlows],
    ledger: Ledger,
    voter: str,
    sitting: str,
) -> list[QueueItem]:
    """The queue: unanswered findings, most informative first.

    ``voter`` is the reviewer the queue is for, and "already answered" means
    answered by them, which is what makes a second opinion possible.
    :func:`answered` refuses an empty ``voter``.
    ``sitting`` is this session's id, which decides how long a ``needs-evidence``
    answer holds -- see :func:`answered`.

    One question per finding of :func:`~evals.harness.ledger.finding_groups`,
    over ``findings`` as one side: two findings under one fingerprint whose
    mechanisms are not distinct are one question, and two mechanisms under
    one fingerprint are two questions (ADR 0060). The item shows the first
    finding of its group in the order of ``findings``, and a vote on the item
    stores the components of that finding. That order never chooses a group,
    and never decides whether a vote answers the item: the item holds the
    sightings of each finding of its group. :func:`_keyed` is where a finding
    gets its fingerprint, under its own framework's rule.

    Keyed first and filtered second, because "already answered" reads the
    claim this queue would show: :func:`answered` cannot decide a fingerprint
    until the structural digest beside it exists.
    """
    shown = []
    for members in _groups([list(_keyed(findings, flows_by_case))]):
        _, _, (value, components, finding) = members[0]
        shown.append(
            QueueItem(
                fingerprint=value,
                components=components,
                finding=finding,
                priority=0,
                why="",
                sightings=tuple(_sightings(members)),
            )
        )
    skip = answered(ledger, voter=voter, sitting=sitting, items=shown)
    reargued = restated(ledger, voter=voter, items=shown)

    items = []
    for item in shown:
        if item.key in skip:
            continue
        weight, why = priority_of(item.finding, restated=item.key in reargued)
        items.append(
            replace(
                item, priority=weight, why=why, previously=reargued.get(item.key, "")
            )
        )

    # Sorted by weight, then by case and title, so a queue is stable across
    # rebuilds. A reviewer who steps away mid-sitting comes back to the same
    # order rather than to a reshuffled one.
    return sorted(
        items,
        key=lambda item: (-item.priority, item.finding.case, item.finding.title),
    )


#: One keyed finding: its fingerprint, its components and the finding.
_Keyed = tuple[str, Components, "Finding"]

#: One member of a group: its run index, its position in the run and the
#: keyed finding.
_Member = tuple[int, int, _Keyed]


def _sightings(members: Iterable[_Member]) -> Iterator[Sighting]:
    """The sightings of the findings of one group of :func:`build_queue`.

    A finding from :func:`merge_runs` brings its own. Another finding is one
    sighting of its own, in run 0.
    """
    for _, position, (value, components, finding) in members:
        yield from finding.sightings or (
            (0, occurrence(f"q:{position}", value, components), finding.content),
        )


def _groups(runs: Sequence[Sequence[_Keyed]]) -> list[list[_Member]]:
    """The findings of :func:`~evals.harness.ledger.finding_groups`, one run a side.

    The members of each group, and the groups by their first member, come in
    the order of the runs and of each run. That order chooses which finding a
    page shows, never a group.
    """
    sides = [
        [
            occurrence(str(position), value, components)
            for position, (value, components, _) in enumerate(run)
        ]
        for run in runs
    ]
    groups = [
        sorted((index, int(label), runs[index][int(label)]) for index, label in group)
        for group in finding_groups(sides)
    ]
    return sorted(groups, key=lambda members: members[0][:2])


def _keyed(
    findings: Iterable[Finding],
    flows_by_case: Mapping[str, CaseFlows],
) -> Iterator[tuple[str, Components, Finding]]:
    """Each finding with its fingerprint, under its own framework's rule.

    One spelling of the keying, because the queue and the merge below have to
    agree on it exactly: a finding counted under one key and asked about under
    another would carry a run count from a different finding.

    **Each finding is keyed by its own framework's rule.**
    :func:`~evals.harness.fingerprint.key_claim` reads
    :data:`~evals.harness.fingerprint.VERSION_FOR` per finding, rather than one
    version being chosen for the whole queue. A sweep carries both packages'
    findings and they do not compose identity the same way; one version over
    both would key an ASVS claim under a rule that reads a verb it never has.

    Both components are offered on every finding and the version keeps what it
    reads, so this loop states no rule of its own about which version wants
    which field.
    """
    for finding in findings:
        value, components = key_claim(
            finding.framework,
            finding.case,
            finding.lane,
            finding.element_ids,
            flows_by_case.get(finding.case, NO_FLOWS),
            verb=finding.verb,
            identifier=finding.identifier,
            mechanism=frozenset(finding.mechanism)
            | channels(finding.element_ids, flows_by_case.get(finding.case, NO_FLOWS)),
        )
        yield value, components, finding


def from_claim(
    case: str,
    claim: Claim,
    lane: str,
    identifier: str | None,
    rows: Mapping[str, str],
) -> Finding:
    """One produced claim as the queue's shape, digests and all.

    The single reader of "what a queue item shows and what a vote on it
    records". The review app hands whole claims through here rather than
    composing a :class:`Finding` itself, so the digests a vote stores are always
    the ones :mod:`evals.harness.content` computes from the package's own
    record — never a second reading assembled from a report's JSON.
    """
    return Finding(
        case=case,
        framework=claim.framework,
        lane=lane,
        title=claim.title,
        description=claim.description,
        element_ids=tuple(claim.affected_element_ids),
        content=digests.structural(claim),
        prose=digests.prose(claim),
        quotes=tuple(ground.text for ground in claim.grounds if ground.text),
        verb=claim.verb,
        identifier=identifier,
        mechanism=tuple(sorted(grounded_mechanism(claim, rows))),
    )


def merge_runs(
    runs: Sequence[Sequence[Finding]],
    flows_by_case: Mapping[str, CaseFlows],
) -> list[Finding]:
    """One finding per group over the runs, with the count of runs that hold it.

    Each run is one side of :func:`~evals.harness.ledger.finding_groups`, so
    two runs are joined through the correspondence function (rule 9 of ADR
    0183). The finding shows the first finding of its group, in the order of
    the runs.

    The reading :attr:`QueueItem.volatile` rests on, and the reason the review
    app takes several artifacts rather than one: a finding every sweep of one
    configuration produced is settled, and a finding two sweeps of five produced
    is where a reviewer's click gives the most information. Over a single
    artifact every count is 1 of 1 and nothing is volatile, which is the honest
    reading of one run rather than a missing measurement.

    **A run that holds one finding twice counts once.** The denominator is
    runs, so a lane repeating itself inside one report is a different question
    from a sweep disagreeing with itself.
    """
    keyed = [list(_keyed(findings, flows_by_case)) for findings in runs]
    return [
        replace(
            members[0][2][2],
            seen_in=len({index for index, _, _ in members}),
            runs=len(runs),
            sightings=tuple(
                (
                    index,
                    occurrence(f"{index}:{position}", value, components),
                    finding.content,
                )
                for index, position, (value, components, finding) in members
            ),
        )
        for members in _groups(keyed)
    ]


def summarise(items: Sequence[QueueItem], ledger: Ledger) -> dict[str, Any]:
    """What is left to answer, for a reviewer deciding whether to start.

    ``by_case`` rather than a single total because a sitting is usually one
    case: a reviewer who has fifteen minutes wants to know which case they can
    finish, not that four hundred findings exist somewhere.
    """
    by_case: dict[str, int] = {}
    for item in items:
        by_case[item.finding.case] = by_case.get(item.finding.case, 0) + 1
    return {
        "waiting": len(items),
        "volatile": sum(1 for item in items if item.volatile),
        "by_case": dict(sorted(by_case.items())),
        "votes_recorded": len(ledger),
        "voters": list(ledger.voters()),
        "double_voted": len(ledger.double_voted()),
        "pool": len(ledger.pool()),
    }


def command_review(args: argparse.Namespace) -> int:
    """What a reviewer has waiting, and what the ledger already holds.

    Credential-free, like ``promote`` and ``stability``: it reads a finished
    sweep's reports and ``evals/review/votes/`` and calls nothing. This is
    the read-only half of the loop — ``webapp/review.py`` is where an answer is
    recorded, because a vote wants the source text beside the finding and a
    terminal is the wrong place to read 1,400 characters of prose.

    Prints per case, never one total: a sitting is usually one case, and a
    reviewer with fifteen minutes needs to know which one they can finish.
    """
    from webapp.review import build_review_session, findings_from_artifacts

    runs, _ = findings_from_artifacts([Path(path) for path in args.artifact])
    session = build_review_session(runs, args.voter, Path(args.ledger))
    recorded = ledger.load_ledger(Path(args.ledger))
    waiting = session.remaining(recorded)
    summary = summarise(waiting, recorded)

    print(
        f"{summary['waiting']} findings waiting for {args.voter},"
        f" over {len(runs)} sweep(s)"
    )
    print(f"  {summary['volatile']} found in some runs and not others")
    for case_id, count in summary["by_case"].items():
        print(f"    {case_id:<34} {count}")
    print(
        f"\nledger: {summary['votes_recorded']} votes by"
        f" {', '.join(summary['voters']) or 'nobody'};"
        f" {summary['pool']} findings in the pool;"
        f" {summary['double_voted']} answered twice"
    )
    if waiting:
        print("\nrecord answers with:")
        artifacts = " ".join(f"--artifact {path}" for path in args.artifact)
        print(f"  uv run python webapp/review.py --voter {args.voter} {artifacts}")
    return 0
