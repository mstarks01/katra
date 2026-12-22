"""One slot for each owner: the work of one account waits behind itself.

A step that takes a thread or a parser process for a long time holds the slot
of its owner first, and then a slot of the limiter that all owners share. So
one account holds at most one shared slot, however many requests it sends.
"""

from __future__ import annotations

from weakref import WeakValueDictionary

from anyio import CapacityLimiter

__all__ = ["OwnerSlots"]


class OwnerSlots:
    """A limiter of one for each owner that holds or waits for its slot.

    The map holds each limiter weakly, so the entry of an owner ends with its
    last holder, and the map never holds more owners than work in progress.
    """

    def __init__(self) -> None:
        self._slots: WeakValueDictionary[str, CapacityLimiter] = WeakValueDictionary()

    def of(self, owner_id: str) -> CapacityLimiter:
        """The limiter of ``owner_id``. The caller keeps it for as long as it
        holds or waits for the slot."""
        slot = self._slots.get(owner_id)
        if slot is None:
            slot = self._slots[owner_id] = CapacityLimiter(1)
        return slot

    def __len__(self) -> int:
        return len(self._slots)
