"""The one maximum one-to-one match of the harness.

A reference item and a produced item pair at most once. Each scorer that
pairs reference items with produced ones under that rule calls
:func:`maximum_match`, and gives only its own order of the reference items.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from typing import TypeVar

Reference = TypeVar("Reference", bound=Hashable)
Produced = TypeVar("Produced", bound=Hashable)


def maximum_match(
    order: Sequence[Reference],
    candidates: Mapping[Reference, Sequence[Produced]],
) -> dict[Reference, Produced]:
    """Each matched reference item, against the one produced item it takes.

    Kuhn's augmenting-path algorithm. It visits the reference items in
    ``order`` and the candidates of each one in their given order, so the same
    inputs always give the same match. The match is maximum for any order; the
    order only settles which items match where more than one maximum match
    exists. A greedy pass does not give the maximum: it can give an earlier
    item a candidate that a later item needs, where the earlier item has
    another. An augmenting path moves the earlier item to its other candidate.

    Each path visits a produced item once, so its depth is at most the count
    of produced items.
    """
    holder: dict[Produced, Reference] = {}

    def place(reference: Reference, seen: set[Produced]) -> bool:
        for produced in candidates.get(reference, ()):
            if produced in seen:
                continue
            seen.add(produced)
            if produced not in holder or place(holder[produced], seen):
                holder[produced] = reference
                return True
        return False

    for reference in order:
        place(reference, set())
    return {reference: produced for produced, reference in holder.items()}
