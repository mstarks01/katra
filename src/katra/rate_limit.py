"""The client address and the rate limits of the limited calls (ADRs 0141, 0151).

:func:`client_address` gives the client address of a request: the TCP
peer, or an address of ``X-Forwarded-For`` where the peer is a trusted proxy.

:class:`RateLimiter` counts, for each address in a sliding window, the calls
that each row of :data:`LIMITS` names: refused attempts for the ``login`` and
``v1`` rows, each options call for the ``login_options`` row, and each
refusal of a known caller for the ``access`` row. The ``save`` row counts
each save of an account, by its owner ID, in place of an address. An
IPv6 address counts by its ``/64``, because one host holds the whole prefix.
The table lives in process memory and holds at most :data:`MAX_ADDRESSES`
keys; a full table drops the key whose last call is the oldest. A
restart clears it.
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

from katra.network import TrustedProxies, parse_address

#: The routes that a row of :data:`LIMITS` guards: the refused logins,
#: Setup Codes and passkey responses; the refused ``/v1`` credentials; the
#: login options, which each add a login record; the refusals of a known
#: caller, which each add an Audit Record up to the bound of the row; and the
#: answer, amendment and correction saves of one account.
LimitedRoute = Literal["login", "v1", "login_options", "access", "save"]


@dataclass(frozen=True)
class Limit:
    """One row of :data:`LIMITS`: the calls that one address may make in
    one window."""

    calls: int
    window_seconds: float


#: The limit of each guarded route (ADR 0151). The table answers for every
#: name of :data:`LimitedRoute`.
LIMITS: dict[LimitedRoute, Limit] = {
    "login": Limit(calls=10, window_seconds=600.0),
    "v1": Limit(calls=30, window_seconds=600.0),
    "login_options": Limit(calls=30, window_seconds=600.0),
    "access": Limit(calls=10, window_seconds=600.0),
    # Two saves a second for a minute. The page sends one save at a time,
    # after each answer, so a person who answers each question by hand stays
    # under it. A save at the ceiling of the held answers checks its answer
    # pairs in about 1 s, so the row bounds the CPU that one account holds.
    "save": Limit(calls=120, window_seconds=60.0),
}

#: How many addresses the table of each route holds.
MAX_ADDRESSES = 100_000


def client_address(connection: HTTPConnection, proxies: TrustedProxies) -> str | None:
    """The client address of ``connection``, or ``None`` for a connection
    with no TCP peer, such as one on a Unix socket.

    **The one reader of the client address** (ADR 0141). Where the TCP peer
    is not in ``proxies``, the peer is the client, and no header counts. Where
    it is, the address is the rightmost address of ``X-Forwarded-For`` that
    is not in ``proxies``; several headers read as one list. The walk stops
    at an entry that is no address, such as ``unknown`` or an address with a
    port, and gives the last trusted address before it, so that a client
    never chooses the key that the limiter counts it under. A header of
    trusted addresses only gives its leftmost address.
    """
    if connection.client is None:
        return None
    address = connection.client.host
    if not _trusted(address, proxies):
        return address
    forwarded = ",".join(connection.headers.getlist("x-forwarded-for"))
    if not forwarded:
        return address
    for entry in reversed(forwarded.split(",")):
        if parse_address(entry.strip()) is None:
            return address
        address = entry.strip()
        if not _trusted(address, proxies):
            break
    return address


def _trusted(address: str, proxies: TrustedProxies) -> bool:
    parsed = parse_address(address)
    return parsed is not None and any(parsed in network for network in proxies)


def counted_address(address: str | None) -> str | None:
    """The key that the limiter counts ``address`` under: the address for
    IPv4, also where a dual-stack socket gives it as an IPv4-mapped IPv6
    address, and the ``/64`` network for IPv6. Text that is no address counts
    as itself.

    ``None`` where the request has no address. The limiter counts no such
    request: one key for each of them would put every client of a Unix
    socket in one bucket, so that one client could lock out all.
    """
    if address is None:
        return None
    parsed = parse_address(address)
    if parsed is None:
        return address
    if parsed.version == 6:
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
    return str(parsed)


class RateLimiter:
    """The calls of each counted address, by route.

    ``clock`` gives monotonic seconds; a test replaces it.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._calls: dict[LimitedRoute, OrderedDict[str, deque[float]]] = {
            route: OrderedDict() for route in LIMITS
        }
        #: The time of the last summary of each full window, by route.
        self._summarized: dict[LimitedRoute, OrderedDict[str, float]] = {
            route: OrderedDict() for route in LIMITS
        }

    def _times(self, route: LimitedRoute, key: str) -> deque[float]:
        """The call times of ``key`` inside the window, oldest first."""
        times = self._calls[route].get(key, deque())
        cutoff = self._clock() - LIMITS[route].window_seconds
        while times and times[0] <= cutoff:
            times.popleft()
        return times

    def retry_after(self, route: LimitedRoute, address: str | None) -> int | None:
        """The whole seconds until ``address`` may try ``route`` again, or
        ``None`` where the limit admits it now."""
        key = counted_address(address)
        if key is None:
            return None
        times = self._times(route, key)
        limit = LIMITS[route]
        if len(times) < limit.calls:
            return None
        wait = times[0] + limit.window_seconds - self._clock()
        return max(1, math.ceil(wait))

    def hit(self, route: LimitedRoute, address: str | None) -> int:
        """Count one call of ``address`` on ``route``, and give how many calls
        of the address the window holds now. A request with no address
        counts nothing and gives 0."""
        key = counted_address(address)
        if key is None:
            return 0
        table = self._calls[route]
        times = self._times(route, key)
        times.append(self._clock())
        table[key] = times
        table.move_to_end(key)
        while len(table) > MAX_ADDRESSES:
            table.popitem(last=False)
        return len(times)

    def refused(self, route: LimitedRoute, address: str | None) -> bool:
        """Count one refused attempt of ``address`` on ``route``. True where
        this refusal fills the window and no summary of a full window of the
        address is younger than one window: the one moment that the summary
        Audit Record of the window is written (ADR 0145)."""
        key = counted_address(address)
        if key is None or self.hit(route, address) < LIMITS[route].calls:
            return False
        now = self._clock()
        summaries = self._summarized[route]
        last = summaries.get(key)
        if last is not None and now - last < LIMITS[route].window_seconds:
            return False
        summaries[key] = now
        summaries.move_to_end(key)
        while len(summaries) > MAX_ADDRESSES:
            summaries.popitem(last=False)
        return True
