"""The cut of one sequence into batches of one size.

Python 3.11, the floor of this project, has no ``itertools.batched``.
"""

from collections.abc import Sequence
from typing import Any, TypeVar, cast

S = TypeVar("S", bound=Sequence[Any])


def batched(items: S, size: int) -> list[S]:
    """``items`` in order, cut into slices of ``size``. Each item goes to
    exactly one slice, the last slice can be shorter, and no items make no
    slice. A slice has the type of ``items``, as a slice of a list or a tuple
    does."""
    return [
        cast(S, items[start : start + size]) for start in range(0, len(items), size)
    ]
