"""A page of another site cannot lock its visitor out through a rate limit
(ADR 0151), over each route of both route tables."""

from __future__ import annotations

import re
from collections import defaultdict

import pytest

from katra import api
from katra.rate_limit import LimitedRoute, RateLimiter
from tests import test_identity_sources
from tests.test_api import make_client
from tests.test_oidc_login import source_for_people
from tests.test_webapp import tiers  # noqa: F401
from webapp import login, page

#: The local OIDC provider, a settings directory of the test's own, and the web
#: app over both.
provider = test_identity_sources.provider
settings_dir = test_identity_sources.settings_dir
web = test_identity_sources.web


class RowsRead(RateLimiter):
    """A new limiter that keeps the rows that one request reads and counts."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: set[LimitedRoute] = set()
        self.counted: set[LimitedRoute] = set()

    def retry_after(self, route, caller):
        self.asked.add(route)
        return super().retry_after(route, caller)

    def hit(self, route, caller):
        self.counted.add(route)
        return super().hit(route, caller)


#: Each kind of body that a write takes: a JSON object with a one-time code,
#: and the form of a back-channel logout.
BODIES: tuple[dict[str, dict[str, str]], ...] = (
    {"json": {"code": "x"}},
    {"data": {"logout_token": "x"}},
)

#: What a page of another site puts in the address of a ``GET``: an invented
#: answer of a provider.
QUERY: dict[str, dict[str, str]] = {"params": {"state": "x", "code": "x"}}


@pytest.fixture
def unread(monkeypatch) -> list[int]:
    """The status of each body that a web route refused before it read the
    fields."""
    statuses: list[int] = []
    start = page.BodyUnread.__init__

    def kept(self, status: int, words: str) -> None:
        statuses.append(status)
        start(self, status, words)

    monkeypatch.setattr(page.BodyUnread, "__init__", kept)
    return statuses


def rows_read(client, state, route, value: str, site: str, unread) -> RowsRead:
    """The rows of the limiter that ``route`` reads and counts for a request
    with no credential, sent by a page of ``site``. ``value`` fills each path
    parameter. ``state`` is the object that keeps the app's limiter."""
    method, path = route
    state.limiter = RowsRead()
    read = False
    for sent in (QUERY,) if method == "GET" else BODIES:
        client.cookies.clear()
        unread.clear()
        answer = client.request(
            method,
            re.sub(r"\{\w+\}", value, path),
            headers={"Sec-Fetch-Site": site},
            follow_redirects=False,
            **sent,
        )
        read = read or not (unread or answer.status_code == 422)
    # A refused body shows nothing about the rows that the route counts.
    assert read or site == "same-origin", f"BODIES holds no body that {route} reads"
    return state.limiter


class TestThePageOfAnotherSite:
    """A page of another site can send, from its visitor's address, a request
    to each route that needs no ``Sec-Fetch-Site: same-origin``. Such a request
    with no credential counts only on a row of the rate limit that no other
    route reads, so the page cannot lock the visitor out of a login or of
    ``/v1`` (ADR 0151).

    The route tables give the routes, and the requests show the rows that each
    route reads. A new route is in the test with no edit. A write that another
    site can send fails the test where it refuses the shape of each body of
    :data:`BODIES`, and then :data:`BODIES` needs its body. The test does not
    see a row that a route reads only after it accepts a credential or a
    field that no body here holds."""

    def check(self, client, state, table, value: str, unread) -> None:
        readers: dict[LimitedRoute, set[tuple[str, str]]] = defaultdict(set)
        for route in table:
            own = rows_read(client, state, route, value, "same-origin", unread)
            for row in own.asked:
                readers[row].add(route)
        assert readers["login"], "no route reads the login row"
        found = {
            (route, row)
            for route, row_of_route in table.items()
            if not row_of_route.needs_same_origin(route[0])
            for row in rows_read(
                client, state, route, value, "cross-site", unread
            ).counted
            if readers[row] != {route}
        }
        assert found == set()

    @pytest.mark.parametrize("known", [False, True])
    def test_it_fills_no_row_that_another_web_route_reads(
        self, web, provider, unread, known
    ):
        client, store = web
        source_id = source_for_people(client, store, provider)
        self.check(
            client,
            client.app.state.access,
            login.ROUTES,
            source_id if known else "x",
            unread,
        )

    def test_it_fills_no_row_that_another_v1_route_reads(self, unread):
        client, _ = make_client()
        self.check(client, client.app.state, api.ROUTES, "x", unread)
