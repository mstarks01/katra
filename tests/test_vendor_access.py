"""The access test of each vendor (#2680): one request that runs no model.

Each test of :func:`~katra.vendor_access.check_access` sends the request
through a stub transport, so no test reaches a vendor. The route tests run
with ``KATRA_OFFLINE`` on, as every test does.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import get_args

import httpx
import pytest

from katra import vendor_access
from katra.rate_limit import LIMITS
from katra.settings_variables import settings_env
from katra.vendor_access import ACCESS_CALLS, AccessResult, check_access
from katra.vendors import VENDORS, CredentialMode, VendorName
from tests.factories import PROJECT_ROOT
from tests.test_settings_save import App, hand_written
from tests.test_webapp import SAME_ORIGIN
from webapp.settings_page import ACCESS_WORDS

#: A key that no vendor holds, so a page or a log line that carries it leaked it.
KEY = "sk-test-the-page-never-shows"

#: Each vendor that has an access call.
TESTED: list[VendorName] = [name for name, call in ACCESS_CALLS.items() if call]


def saved_env(vendor: VendorName):
    """The settings of a Deployment that saved ``KEY`` for ``vendor``, with a
    region in each variable of the API key mode that is not a secret."""
    row = VENDORS[vendor]
    secrets = row.secret_env_vars(CredentialMode.API_KEY)
    rows = {
        var: "us-east-1"
        for var in row.required_env_vars(CredentialMode.API_KEY)
        if var not in secrets
    }
    return settings_env({}, rows, dict.fromkeys(secrets, KEY))


def access_of(
    vendor: VendorName,
    answer: Callable[[httpx.Request], httpx.Response],
    mode: CredentialMode | None = CredentialMode.API_KEY,
    env=None,
) -> tuple[AccessResult, list[httpx.Request]]:
    """The result of the access test of ``vendor`` through a stub transport
    that gives ``answer``, and each request that reached it."""
    sent: list[httpx.Request] = []

    def stub(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request)

    async def run() -> AccessResult:
        async with httpx.AsyncClient(transport=httpx.MockTransport(stub)) as client:
            return await check_access(
                vendor, saved_env(vendor) if env is None else env, mode, client
            )

    return asyncio.run(run()), sent


def raising(error: type[httpx.TransportError]):
    def answer(request: httpx.Request) -> httpx.Response:
        raise error("stub", request=request)

    return answer


@pytest.mark.usefixtures("supplied_transport")
class TestTheCallOfEachVendor:
    @pytest.mark.parametrize("vendor", TESTED)
    def test_a_working_key_works(self, vendor):
        result, [request] = access_of(vendor, lambda _: httpx.Response(200, json={}))

        assert result == "works"
        assert request.method == "GET"
        assert request.url.scheme == "https"
        assert not request.content
        assert KEY not in str(request.url)
        assert any(KEY in value for value in request.headers.values())

    @pytest.mark.parametrize("vendor", TESTED)
    @pytest.mark.parametrize("status", [401, 403])
    def test_a_refused_key_is_refused(self, vendor, status):
        result, _ = access_of(vendor, lambda _: httpx.Response(status, text=KEY))

        assert result == "refused_key"

    @pytest.mark.parametrize("vendor", TESTED)
    def test_no_network_is_no_network(self, vendor, caplog):
        result, _ = access_of(vendor, raising(httpx.ConnectError))

        assert result == "no_network"
        assert KEY not in caplog.text

    @pytest.mark.parametrize("vendor", TESTED)
    def test_a_timeout_is_a_timeout(self, vendor):
        assert access_of(vendor, raising(httpx.ReadTimeout))[0] == "timeout"

    @pytest.mark.parametrize("vendor", TESTED)
    def test_a_slow_answer_stops_at_the_deadline(self, vendor, monkeypatch):
        monkeypatch.setattr(vendor_access, "ACCESS_TIMEOUT_SECONDS", 0.05)

        async def slow(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            return httpx.Response(200)

        assert access_of(vendor, slow)[0] == "timeout"

    @pytest.mark.parametrize("vendor", TESTED)
    def test_another_status_is_other_and_the_log_holds_no_body(self, vendor, caplog):
        result, _ = access_of(vendor, lambda _: httpx.Response(500, text=KEY))

        assert result == "other"
        assert "500" in caplog.text
        assert KEY not in caplog.text

    @pytest.mark.parametrize("vendor", TESTED)
    def test_no_saved_key_sends_nothing(self, vendor):
        result, sent = access_of(vendor, lambda _: httpx.Response(200), env={})

        assert (result, sent) == ("not_saved", [])

    @pytest.mark.parametrize("vendor", TESTED)
    def test_no_saved_mode_sends_nothing(self, vendor):
        result, sent = access_of(vendor, lambda _: httpx.Response(200), mode=None)

        assert (result, sent) == ("not_saved", [])

    @pytest.mark.parametrize(
        "vendor",
        [
            name
            for name, row in VENDORS.items()
            if CredentialMode.IAM in row.credential_modes
        ],
    )
    def test_the_iam_mode_has_no_test(self, vendor):
        result, sent = access_of(
            vendor, lambda _: httpx.Response(200), CredentialMode.IAM, env={}
        )

        assert (result, sent) == ("not_available", [])


@pytest.mark.parametrize("vendor", TESTED)
def test_offline_mode_sends_nothing(vendor):
    result, sent = access_of(vendor, lambda _: httpx.Response(200))

    assert (result, sent) == ("offline", [])


def test_each_result_has_its_words():
    assert set(ACCESS_WORDS) == set(get_args(AccessResult))


def test_the_page_colours_only_results_that_exist():
    """Each result that the style of the page names is an access result, or
    ``refused``, which the page gives where the route itself refuses."""
    style = (PROJECT_ROOT / "webapp" / "settings.html").read_text(encoding="utf-8")
    named = set(re.findall(r'data-result="([a-z_]+)"', style))

    assert named
    assert named <= {*get_args(AccessResult), "refused"}


def no_send(monkeypatch) -> None:
    """Make each send of an ``httpx.AsyncClient`` fail the test."""

    async def refuse(*args, **kwargs):
        raise AssertionError("the access test sent a request")

    monkeypatch.setattr(httpx.AsyncClient, "send", refuse)


def post(app: App, vendor: str = "openai") -> httpx.Response:
    return app.client.post(f"/settings/vendors/{vendor}/test", headers=SAME_ORIGIN)


class TestTheRoute:
    def test_offline_mode_sends_nothing_and_says_so(self, tmp_path, monkeypatch):
        no_send(monkeypatch)
        app = App(tmp_path)

        answer = post(app)

        assert answer.status_code == 200, answer.text
        assert answer.json() == {
            "result": "offline",
            "message": ACCESS_WORDS["offline"],
        }

    def test_it_writes_an_audit_record(self, tmp_path, monkeypatch):
        no_send(monkeypatch)
        app = App(tmp_path)

        post(app)

        [record] = [
            row for row in app.records() if row.entry.event == "vendor_access_tested"
        ]
        assert record.entry.outcome == "allowed"
        assert dict(record.entry.detail) == {"vendor": "openai", "result": "offline"}
        assert record.entry.actor.owner_id is not None

    def test_it_reads_the_saved_key(self, tmp_path, monkeypatch, supplied_transport):
        sent: list[httpx.Request] = []

        async def stub(client, request, **kwargs):
            sent.append(request)
            return httpx.Response(200)

        monkeypatch.setattr(httpx.AsyncClient, "send", stub)
        app = App(tmp_path)

        answer = post(app)

        assert answer.json()["result"] == "works"
        [request] = sent
        assert request.headers["Authorization"] == "Bearer sk-not-a-real-key"
        assert "sk-not-a-real-key" not in answer.text

    def test_settings_that_do_not_load_send_nothing(self, tmp_path, monkeypatch):
        no_send(monkeypatch)
        app = App(tmp_path, rows=hand_written(KATRA_MODEL_BASE_VENDOR="nobody"))

        assert post(app).json()["result"] == "not_loaded"

    @pytest.mark.member
    def test_a_member_is_refused_and_sends_nothing(self, tmp_path, monkeypatch):
        no_send(monkeypatch)
        app = App(tmp_path)

        assert post(app).status_code == 403
        assert not [
            row for row in app.records() if row.entry.event == "vendor_access_tested"
        ]

    def test_a_cross_origin_post_is_refused(self, tmp_path, monkeypatch):
        no_send(monkeypatch)
        app = App(tmp_path)

        answer = app.client.post("/settings/vendors/openai/test")

        assert answer.status_code == 403

    def test_an_unknown_vendor_is_refused(self, tmp_path, monkeypatch):
        no_send(monkeypatch)

        assert post(App(tmp_path), "nobody").status_code == 422

    def test_the_tests_of_one_account_have_a_bound(self, tmp_path, monkeypatch):
        no_send(monkeypatch)
        app = App(tmp_path)
        for _ in range(LIMITS["vendor_tests"].calls):
            assert post(app).status_code == 200

        refused = post(app)

        assert refused.status_code == 429
        assert int(refused.headers["Retry-After"]) > 0
