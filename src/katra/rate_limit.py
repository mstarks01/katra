"""The client address and the rate limit of refused attempts (ADRs 0141, 0151).

:func:`client_address` gives the client address of a request. It reads the
TCP peer only: no forwarded header names the client.

:class:`RateLimiter` counts the refused attempts of each address in a sliding
window, by the row of :data:`LIMITS` that the route names. An IPv6 address
counts by its ``/64``, because one host holds the whole prefix. The table
lives in process memory and holds at most :data:`MAX_ADDRESSES` addresses; a
full table drops the address whose last refusal is the oldest. A restart
clears it.
"""

from __future__ import annotations

import ipaddress
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from starlette.requests import HTTPConnection

#: The routes that a row of :data:`LIMITS` guards.
LimitedRoute = Literal["login", "v1"]


@dataclass(frozen=True)
class Limit:
    """One row of :data:`LIMITS`: the refused attempts that one address may
    make in one window."""

    attempts: int
    window_seconds: float


#: The limit of each guarded route (ADR 0151). The table answers for every
#: name of :data:`LimitedRoute`.
LIMITS: dict[LimitedRoute, Limit] = {
    "login": Limit(attempts=10, window_seconds=600.0),
    "v1": Limit(attempts=30, window_seconds=600.0),
}

#: How many addresses the table of each route holds.
MAX_ADDRESSES = 100_000

#: The text that stands for a request with no TCP peer, such as a test client
#: with none.
NO_ADDRESS = "unknown"


def client_address(connection: HTTPConnection) -> str:
    """The client address of ``connection``: the TCP peer, as text."""
    return NO_ADDRESS if connection.client is None else connection.client.host


def counted_address(address: str) -> str:
    """The key that the limiter counts ``address`` under: the address for
    IPv4, and the ``/64`` network for IPv6. Text that is no address counts
    as itself."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if parsed.version == 6:
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
    return str(parsed)


class RateLimiter:
    """The refused attempts of each counted address, by route.

    ``clock`` gives monotonic seconds; a test replaces it.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._refused: dict[LimitedRoute, OrderedDict[str, deque[float]]] = {
            route: OrderedDict() for route in LIMITS
        }

    def _times(self, route: LimitedRoute, key: str) -> deque[float]:
        """The refusal times of ``key`` inside the window, oldest first."""
        times = self._refused[route].get(key, deque())
        cutoff = self._clock() - LIMITS[route].window_seconds
        while times and times[0] <= cutoff:
            times.popleft()
        return times

    def retry_after(self, route: LimitedRoute, address: str) -> int | None:
        """The whole seconds until ``address`` may try ``route`` again, or
        ``None`` where the limit admits it now."""
        times = self._times(route, counted_address(address))
        limit = LIMITS[route]
        if len(times) < limit.attempts:
            return None
        wait = times[0] + limit.window_seconds - self._clock()
        return max(1, math.ceil(wait))

    def refused(self, route: LimitedRoute, address: str) -> bool:
        """Count one refused attempt of ``address`` on ``route``. True where
        this refusal fills the window, which is the one moment that the
        summary Audit Record of the window is written."""
        key = counted_address(address)
        table = self._refused[route]
        times = self._times(route, key)
        times.append(self._clock())
        table[key] = times
        table.move_to_end(key)
        while len(table) > MAX_ADDRESSES:
            table.popitem(last=False)
        return len(times) == LIMITS[route].attempts
