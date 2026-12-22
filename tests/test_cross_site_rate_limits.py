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
from webapp import login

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


def rows_read(client, state, route, value: str, site: str) -> RowsRead:
    """The rows of the limiter that ``route`` reads and counts for a request
    with no credential, sent by a page of ``site``. ``value`` fills each path
    parameter. ``state`` is the object that keeps the app's limiter."""
    method, path = route
    state.limiter = RowsRead()
    statuses = set()
    for body in ({},) if method == "GET" else BODIES:
        client.cookies.clear()
        answer = client.request(
            method,
            re.sub(r"\{\w+\}", value, path),
            headers={"Sec-Fetch-Site": site},
            follow_redirects=False,
            **body,
        )
        statuses.add(answer.status_code)
    # 415 and 422 say that the route did not read the body, so the request
    # shows nothing about the rows that the route counts.
    assert statuses - {415, 422}, f"BODIES holds no body that {route} reads"
    return state.limiter


class TestThePageOfAnotherSite:
    """A page of another site can send, from its visitor's address, each
    request that needs no ``Sec-Fetch-Site: same-origin``. Such a request with
    no credential counts only on a row of the rate limit that no other route
    reads, so the page cannot lock the visitor out of a login or of ``/v1``
    (ADR 0151).

    The route table gives the routes, and the requests themselves show the
    rows that each route reads, so a new route needs no edit here."""

    def check(self, client, state, table, value: str) -> None:
        readers: dict[LimitedRoute, set[tuple[str, str]]] = defaultdict(set)
        for route in table:
            for row in rows_read(client, state, route, value, "same-origin").asked:
                readers[row].add(route)
        assert readers["login"], "no route reads the login row"
        found = {
            (route, row)
            for route, row_of_route in table.items()
            if not row_of_route.needs_same_origin(route[0])
            for row in rows_read(client, state, route, value, "cross-site").counted
            if readers[row] != {route}
        }
        assert found == set()

    @pytest.mark.parametrize("known", [False, True])
    def test_it_fills_no_row_that_another_web_route_reads(self, web, provider, known):
        client, store = web
        source_id = source_for_people(client, store, provider)
        self.check(
            client,
            client.app.state.access,
            login.ROUTES,
            source_id if known else "x",
        )

    def test_it_fills_no_row_that_another_v1_route_reads(self):
        client, _ = make_client()
        self.check(client, client.app.state, api.ROUTES, "x")
