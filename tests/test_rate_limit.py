"""The sliding-window limit of refused attempts (ADR 0151)."""

from __future__ import annotations

from katra import rate_limit
from katra.rate_limit import LIMITS, RateLimiter, counted_address


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_eleventh_refused_login_waits_for_the_oldest_to_leave():
    clock = Clock()
    limiter = RateLimiter(clock)
    for _ in range(LIMITS["login"].attempts):
        assert limiter.retry_after("login", "192.0.2.1") is None
        limiter.refused("login", "192.0.2.1")
        clock.now += 1
    wait = limiter.retry_after("login", "192.0.2.1")
    assert wait == 600 - 10
    assert limiter.retry_after("login", "192.0.2.2") is None
    clock.now += wait
    assert limiter.retry_after("login", "192.0.2.1") is None


def test_the_v1_row_allows_thirty():
    limiter = RateLimiter(Clock())
    for _ in range(29):
        limiter.refused("v1", "192.0.2.1")
    assert limiter.retry_after("v1", "192.0.2.1") is None
    limiter.refused("v1", "192.0.2.1")
    assert limiter.retry_after("v1", "192.0.2.1") is not None


def test_an_ipv6_address_counts_by_its_64():
    limiter = RateLimiter(Clock())
    for host in range(10):
        limiter.refused("login", f"2001:db8:1:2::{host + 1:x}")
    assert limiter.retry_after("login", "2001:db8:1:2:ffff::1") is not None
    assert limiter.retry_after("login", "2001:db8:1:3::1") is None
    assert counted_address("2001:db8:1:2::5") == "2001:db8:1:2::/64"


def test_the_refusal_that_fills_the_window_is_the_one_that_says_so():
    limiter = RateLimiter(Clock())
    filled = [limiter.refused("login", "192.0.2.1") for _ in range(11)]
    assert filled.count(True) == 1
    assert filled[9] is True


def test_a_full_table_drops_the_oldest_address(monkeypatch):
    monkeypatch.setattr(rate_limit, "MAX_ADDRESSES", 2)
    limiter = RateLimiter(Clock())
    for address in ("192.0.2.1", "192.0.2.2", "192.0.2.3"):
        for _ in range(10):
            limiter.refused("login", address)
    assert limiter.retry_after("login", "192.0.2.1") is None
    assert limiter.retry_after("login", "192.0.2.3") is not None
