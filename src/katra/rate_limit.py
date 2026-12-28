"""The client address and the rate limits of the limited calls (ADRs 0141, 0151).

:func:`client_address` gives the client address of a request: the TCP
peer, or an address of ``X-Forwarded-For`` where the peer is a trusted proxy.

:class:`RateLimiter` counts, for each caller key in a sliding window, the calls
that each row of :data:`LIMITS` names: refused attempts for the ``login``,
``v1`` and ``backchannel_logout`` rows, each options call for the
``login_options`` row, and each refusal of a known caller for the ``access``
row. The ``answer_posts`` row
counts each answer, amendment and correction post of an account, by its
owner ID (:attr:`Limit.counts`), and the ``vendor_tests`` row each access
test of a vendor of an account. An
IPv6 address counts by its ``/64``, because one host holds the whole prefix.
The table lives in process memory and holds at most :data:`MAX_KEYS`
keys for each route; a full table drops the key whose last call is the
oldest. A restart clears it.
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
#: refused back-channel logouts, on a row of their own because a page of
#: another site can send one from a visitor's address; the
#: login options, which each add a login record; the refusals of a known
#: caller, which each add an Audit Record up to the bound of the row; the
#: answer, amendment and correction posts of one account; and the access tests
#: of a vendor by one account.
#: The routes whose rows count a refused credential: a refused login or Link
#: Code, and a refused ``/v1`` token.
CredentialRoute = Literal["login", "v1"]

LimitedRoute = Literal[
    "login",
    "v1",
    "backchannel_logout",
    "login_options",
    "access",
    "answer_posts",
    "vendor_tests",
]


@dataclass(frozen=True)
class Limit:
    """One row of :data:`LIMITS`: the calls that one caller may make in
    one window. ``counts`` says what names the caller: the client address,
    which :func:`counted_address` keys, or the owner ID of an account."""

    calls: int
    window_seconds: float
    counts: Literal["address", "account"]


#: The limit of each guarded route (ADR 0151). The table answers for every
#: name of :data:`LimitedRoute`.
LIMITS: dict[LimitedRoute, Limit] = {
    "login": Limit(calls=10, window_seconds=600.0, counts="address"),
    "v1": Limit(calls=30, window_seconds=600.0, counts="address"),
    # Each back-channel logout can send one JWKS request to the provider.
    "backchannel_logout": Limit(calls=10, window_seconds=600.0, counts="address"),
    "login_options": Limit(calls=30, window_seconds=600.0, counts="address"),
    "access": Limit(calls=10, window_seconds=600.0, counts="address"),
    # The row allows two posts a second for one minute. The page sends one
    # post at a time, after each answer, so a person who answers each
    # question by hand stays under it. The row bounds the count of posts,
    # not their CPU: one answer check at the ceiling of the held answers
    # takes about 1.2 s.
    "answer_posts": Limit(calls=120, window_seconds=60.0, counts="account"),
    # Each access test sends one request to a vendor with a saved key.
    "vendor_tests": Limit(calls=10, window_seconds=60.0, counts="account"),
}

#: How many keys the table of each route holds.
MAX_KEYS = 100_000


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


def _counted(route: LimitedRoute, caller: str | None) -> str | None:
    """The key that the table of ``route`` counts ``caller`` under: the owner
    ID itself on a row that counts accounts, else :func:`counted_address`."""
    if LIMITS[route].counts == "account":
        return caller
    return counted_address(caller)


class RateLimiter:
    """The calls of each counted caller, by route.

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

    def retry_after(self, route: LimitedRoute, caller: str | None) -> int | None:
        """The whole seconds until ``caller`` may try ``route`` again, or
        ``None`` where the limit admits it now."""
        key = _counted(route, caller)
        if key is None:
            return None
        times = self._times(route, key)
        limit = LIMITS[route]
        if len(times) < limit.calls:
            return None
        wait = times[0] + limit.window_seconds - self._clock()
        return max(1, math.ceil(wait))

    def hit(self, route: LimitedRoute, caller: str | None) -> int:
        """Count one call of ``caller`` on ``route``, and give how many calls
        of the caller the window holds now. A request with no caller key
        counts nothing and gives 0."""
        key = _counted(route, caller)
        if key is None:
            return 0
        table = self._calls[route]
        times = self._times(route, key)
        times.append(self._clock())
        table[key] = times
        table.move_to_end(key)
        while len(table) > MAX_KEYS:
            table.popitem(last=False)
        return len(times)

    def refused(self, route: LimitedRoute, caller: str | None) -> bool:
        """Count one refused attempt of ``caller`` on ``route``. True where
        this refusal fills the window and no summary of a full window of the
        caller is younger than one window: the one moment that the summary
        Audit Record of the window is written (ADR 0145)."""
        key = _counted(route, caller)
        if key is None or self.hit(route, caller) < LIMITS[route].calls:
            return False
        now = self._clock()
        summaries = self._summarized[route]
        last = summaries.get(key)
        if last is not None and now - last < LIMITS[route].window_seconds:
            return False
        summaries[key] = now
        summaries.move_to_end(key)
        while len(summaries) > MAX_KEYS:
            summaries.popitem(last=False)
        return True
