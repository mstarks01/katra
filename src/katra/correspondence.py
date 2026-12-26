"""Which occurrences of two assessments are one finding (ADR 0183).

An **Occurrence** is one Claim in one assessment: its key, its place and its
mechanism. :func:`correspond` takes the occurrences of an earlier and a later
assessment and the key relation of its caller, and gives each occurrence one
**Correspondence**. The caller gives the key relation only. This module adds
the mechanism test (:func:`~katra.claim_identity.distinct_mechanisms`) and the
place test, and it owns each step after them.

The function reads sets. List position, a label and a status never choose a
pair, so each permutation of each input gives one result. A label names an
occurrence in the output only. The module does no I/O and holds no state.

The module is in ``katra``, so a module of the service and a module of
``evals/harness`` can each import it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Generic, Literal, TypeVar

from katra.claim_identity import distinct_mechanisms

#: The key of an occurrence: what the key relation of a caller reads.
K = TypeVar("K")
#: The key of an earlier occurrence.
E = TypeVar("E")
#: The key of a later occurrence.
L = TypeVar("L")

#: The type of a correspondence (rules 4 and 5 of ADR 0183).
CorrespondenceKind = Literal["one-to-one", "split", "merge", "gone", "new", "ambiguous"]

#: One compatible pair: the label of the earlier and of the later occurrence.
Pair = tuple[str, str]


@dataclass(frozen=True)
class Occurrence(Generic[K]):
    """One Claim in one assessment.

    ``label`` names the occurrence in the output, and it is unique on its
    side. ``place`` is the folded elements of the Claim, and it is empty where
    the Claim names no element. ``mechanism`` holds the controls and the
    channels that :func:`~katra.claim_identity.mechanism_of` gives.
    """

    label: str
    key: K
    place: frozenset[str]
    mechanism: frozenset[str]


@dataclass(frozen=True)
class Correspondence:
    """One accepted pair, or one group that remains, with its type.

    ``earlier`` and ``later`` hold the labels of the occurrences. For a
    ``one-to-one`` pair, ``candidates`` holds the weaker candidates: each
    other compatible pair of either end that was left when the function
    accepted the pair. For each other type, ``candidates`` holds each
    compatible pair over the whole assessments that holds an occurrence of the
    group.
    """

    kind: CorrespondenceKind
    earlier: frozenset[str]
    later: frozenset[str]
    candidates: frozenset[Pair]


def _by_label(occurrences: Iterable[Occurrence[K]]) -> dict[str, Occurrence[K]]:
    found: dict[str, Occurrence[K]] = {}
    for occurrence in occurrences:
        if occurrence.label in found:
            raise ValueError(
                f"two occurrences on one side have the label {occurrence.label!r}"
            )
        found[occurrence.label] = occurrence
    return found


def _compatible(
    earlier: Occurrence[E], later: Occurrence[L], related: Callable[[E, L], bool]
) -> bool:
    """Rule 4, and rule 6 for an empty place: the key, the mechanism, the place.

    A key that holds its place relates no two occurrences whose places share
    no element, so the place test changes no pair of such a key.
    """
    stated = bool(earlier.place) and bool(later.place)
    return (
        related(earlier.key, later.key)
        and not distinct_mechanisms(earlier.mechanism, later.mechanism)
        and (not stated or bool(earlier.place & later.place))
    )


def _jaccard(one: frozenset[str], other: frozenset[str]) -> tuple[int, int]:
    """The Jaccard of two sets, as its numerator and its denominator."""
    if not one and not other:
        return (1, 1)
    return (len(one & other), len(one | other))


def _ranks(
    shares: Mapping[Pair, tuple[tuple[int, int], tuple[int, int]]],
) -> dict[Pair, int]:
    """The rank of each pair by its share of place, then of mechanism.

    Two shares of one value, such as 1/2 and 2/4, get one rank. The function
    builds one :class:`~fractions.Fraction` for each distinct share, not for
    each pair, so the single-best step compares integers.
    """
    value = {
        share: (Fraction(*share[0]), Fraction(*share[1]))
        for share in set(shares.values())
    }
    rank = {score: index for index, score in enumerate(sorted(set(value.values())))}
    return {pair: rank[value[share]] for pair, share in shares.items()}


#: One end of a pair: the side (0 earlier, 1 later) and the label.
End = tuple[int, str]


def _partners(pairs: Iterable[Pair]) -> defaultdict[End, frozenset[str]]:
    """The partners of each end of the pairs: each end with no pair has none."""
    found: defaultdict[End, set[str]] = defaultdict(set)
    for one, other in pairs:
        found[(0, one)].add(other)
        found[(1, other)].add(one)
    return defaultdict(frozenset, {end: frozenset(ends) for end, ends in found.items()})


def _candidates(
    partners: Mapping[End, frozenset[str]],
    earlier: Iterable[str],
    later: Iterable[str],
) -> frozenset[Pair]:
    """Each compatible pair in ``partners`` that holds one of the occurrences."""
    return frozenset(
        (one, other) for one in earlier for other in partners[(0, one)]
    ) | frozenset((one, other) for other in later for one in partners[(1, other)])


def _single_best(scores: Mapping[Pair, int]) -> set[Pair]:
    """Each pair whose two ends are each the single best partner of the other."""
    best: dict[tuple[int, str], list[Pair]] = {}
    top: dict[tuple[int, str], int] = {}
    for pair, score in scores.items():
        for end in ((0, pair[0]), (1, pair[1])):
            if end not in top or score > top[end]:
                top[end], best[end] = score, [pair]
            elif score == top[end]:
                best[end].append(pair)
    return {
        pair
        for pair in scores
        if best[(0, pair[0])] == [pair] and best[(1, pair[1])] == [pair]
    }


def _components(
    partners: Mapping[End, frozenset[str]], earlier: set[str], later: set[str]
) -> list[tuple[set[str], set[str]]]:
    """The connected components of the compatible pairs over the occurrences."""
    groups: list[tuple[set[str], set[str]]] = []
    unseen = {(0, label) for label in earlier} | {(1, label) for label in later}
    while unseen:
        stack = [unseen.pop()]
        group: tuple[set[str], set[str]] = (set(), set())
        while stack:
            side, label = stack.pop()
            group[side].add(label)
            for partner in partners[(side, label)]:
                if (1 - side, partner) in unseen:
                    unseen.remove((1 - side, partner))
                    stack.append((1 - side, partner))
        groups.append(group)
    return groups


def _kind(earlier: set[str], later: set[str], empty: bool) -> CorrespondenceKind:
    """Rule 5: the type of a group from its counts of occurrences.

    A group of two or more occurrences that holds an empty place is
    ``ambiguous``, by rule 6 or as a group that no row types.
    """
    if not later:
        return "gone"
    if not earlier:
        return "new"
    if empty:
        return "ambiguous"
    if len(earlier) == 1 and len(later) >= 2:
        return "split"
    if len(earlier) >= 2 and len(later) == 1:
        return "merge"
    return "ambiguous"


def correspond(
    earlier: Iterable[Occurrence[E]],
    later: Iterable[Occurrence[L]],
    related: Callable[[E, L], bool],
) -> frozenset[Correspondence]:
    """The correspondence of two assessments, by rules 3 to 6 of ADR 0183.

    ``related`` is the key relation of the caller: it says which earlier key
    and which later key are the same key. Each occurrence is in exactly one
    returned correspondence. Raises :class:`ValueError` where two occurrences
    on one side have one label.
    """
    before, after = _by_label(earlier), _by_label(later)
    pairs = frozenset(
        (one, other)
        for one, first in before.items()
        for other, second in after.items()
        if _compatible(first, second, related)
    )
    whole = _partners(pairs)
    found: set[Correspondence] = set()
    left = (set(before), set(after))

    # Rule 6: an empty place and its one candidate, counted over the whole
    # assessments.
    for one, other in pairs:
        empty = not before[one].place or not after[other].place
        if empty and len(whole[(0, one)]) == 1 and len(whole[(1, other)]) == 1:
            found.add(
                Correspondence(
                    "one-to-one", frozenset({one}), frozenset({other}), frozenset()
                )
            )
            left[0].remove(one)
            left[1].remove(other)

    # Rule 4: the single best partner over the stated places that are left.
    scores = _ranks(
        {
            (one, other): (
                _jaccard(before[one].place, after[other].place),
                _jaccard(before[one].mechanism, after[other].mechanism),
            )
            for one, other in pairs
            if before[one].place and after[other].place
        }
    )
    while True:
        current = _partners(p for p in pairs if p[0] in left[0] and p[1] in left[1])
        accepted = _single_best(
            {
                pair: score
                for pair, score in scores.items()
                if pair[0] in left[0] and pair[1] in left[1]
            }
        )
        if not accepted:
            break
        for one, other in accepted:
            weaker = _candidates(current, {one}, {other}) - {(one, other)}
            found.add(
                Correspondence(
                    "one-to-one", frozenset({one}), frozenset({other}), weaker
                )
            )
        left[0].difference_update(one for one, _ in accepted)
        left[1].difference_update(other for _, other in accepted)

    # Rule 5: each group that remains.
    current = _partners(p for p in pairs if p[0] in left[0] and p[1] in left[1])
    for group_earlier, group_later in _components(current, *left):
        empty = any(not before[label].place for label in group_earlier) or any(
            not after[label].place for label in group_later
        )
        found.add(
            Correspondence(
                _kind(group_earlier, group_later, empty),
                frozenset(group_earlier),
                frozenset(group_later),
                _candidates(whole, group_earlier, group_later),
            )
        )
    return frozenset(found)
