"""The access test of each vendor (#2680): one request that runs no model.

Each test of :func:`~katra.vendor_access.check_access` sends the request
through a stub transport, so no test reaches a vendor. A test of the ``iam``
call of Vertex AI replaces ``google.auth.default`` with a fake, so no test
reaches Google. The route tests run with ``KATRA_OFFLINE`` on, as every test
does, except where a fake login answers first.
"""

from __future__ import annotations

import asyncio
import re
import sys
import threading
from collections.abc import Callable
from typing import get_args

import botocore.session
import google.auth
import httpx
import pytest
from botocore import exceptions as aws
from botocore.credentials import ReadOnlyCredentials
from google.auth import exceptions
from google.auth.transport import requests as google_requests
from litellm.llms.vertex_ai.common_utils import get_vertex_base_url

from katra import vendor_access
from katra.rate_limit import LIMITS
from katra.settings_variables import settings_env
from katra.vendor_access import ACCESS_CALLS, AccessResult, check_access
from katra.vendors import VENDORS, CredentialMode, VendorName
from tests.factories import PROJECT_ROOT
from tests.test_settings_save import App, hand_written
from tests.test_webapp import SAME_ORIGIN
from tests.test_webapp_settings import page_data
from webapp.settings_page import ACCESS_WORDS, IAM_SETUP, access_answer

#: A key that no vendor holds, so a page or a log line that carries it leaked it.
KEY = "sk-test-the-page-never-shows"

#: Each vendor that has an access call in the API key mode.
TESTED: list[VendorName] = [
    name for name, calls in ACCESS_CALLS.items() if CredentialMode.API_KEY in calls
]

#: A Google token and an account that the fake login gives, so a page or a log
#: line that carries one leaked it.
TOKEN = "ya29.the-page-never-shows"
ACCOUNT = "someone@example.com"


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
    @pytest.mark.parametrize(
        ("status", "expected"), [(401, "key_not_accepted"), (403, "key_no_access")]
    )
    def test_a_refused_key_names_the_refusal(self, vendor, status, expected):
        result, _ = access_of(vendor, lambda _: httpx.Response(status, text=KEY))

        assert result == expected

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


@pytest.mark.parametrize("vendor", TESTED)
def test_offline_mode_sends_nothing(vendor):
    result, sent = access_of(vendor, lambda _: httpx.Response(200))

    assert (result, sent) == ("offline", [])


#: The saved settings of Vertex AI in the ``iam`` mode.
VERTEX_ENV = {
    "KATRA_VERTEX_PROJECT": "test-project",
    "KATRA_VERTEX_LOCATION": "us-central1",
}


class FakeCredentials:
    """Credentials whose refresh sends one request through the transport it
    gets, which the test answers, and then sets :data:`TOKEN` or raises
    ``error``."""

    def __init__(self, error: Exception | None = None):
        self.error = error
        self.token: str | None = None
        self.service_account_email = ACCOUNT

    def refresh(self, request) -> None:
        request(url="https://oauth2.example/token", method="POST")
        if self.error is not None:
            raise self.error
        self.token = TOKEN


def fake_login(monkeypatch, credentials=None, error: Exception | None = None):
    """Make ``google.auth.default`` give ``credentials``, or raise ``error``,
    and answer each request of the Google transport with nothing. The return
    holds the scopes of each login and the keyword arguments of each request
    of the transport."""
    seen: dict[str, list] = {"scopes": [], "requests": []}

    def default(scopes=None, **kwargs):
        seen["scopes"].append(scopes)
        if error is not None:
            raise error
        return (FakeCredentials() if credentials is None else credentials), None

    def transport(self, *args, **kwargs):
        seen["requests"].append(kwargs)

    monkeypatch.setattr(google.auth, "default", default)
    monkeypatch.setattr(google_requests.Request, "__call__", transport)
    return seen


def wrapped(error: Exception) -> exceptions.TransportError:
    """``error`` in a ``TransportError``, as the Google transport wraps each
    ``requests`` error."""
    transport = exceptions.TransportError(error)
    transport.__cause__ = error
    return transport


def metadata_refusal(error: Exception) -> exceptions.RefreshError:
    """``error`` as the credentials of the metadata server raise it: a
    ``RefreshError`` from a ``TransportError`` from the transport's own
    ``TransportError``."""
    outer = exceptions.TransportError("the metadata server failed")
    outer.__cause__ = wrapped(error)
    refusal = exceptions.RefreshError(outer)
    refusal.__cause__ = outer
    return refusal


def vertex_access(answer: Callable[[httpx.Request], httpx.Response]):
    return access_of("vertex", answer, CredentialMode.IAM, env=VERTEX_ENV)


@pytest.mark.usefixtures("supplied_transport")
class TestTheVertexLogin:
    """Each shape of the ``iam`` call of Vertex AI: the login chain, the
    refresh, and the status of the list of models."""

    def test_a_working_login_works(self, monkeypatch, caplog):
        seen = fake_login(monkeypatch)

        result, [request] = vertex_access(lambda _: httpx.Response(200, json={}))

        assert result == "works"
        assert seen["scopes"] == [["https://www.googleapis.com/auth/cloud-platform"]]
        assert [kwargs["timeout"] for kwargs in seen["requests"]] == [
            vendor_access.ACCESS_TIMEOUT_SECONDS
        ]
        assert request.method == "GET"
        assert str(request.url) == (
            "https://us-central1-aiplatform.googleapis.com/v1/projects/test-project"
            "/locations/us-central1/models?pageSize=1"
        )
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert not request.content
        assert TOKEN not in caplog.text

    @pytest.mark.parametrize("location", ["1abc", "-"])
    def test_a_location_that_a_run_refuses_asks_no_login(self, monkeypatch, location):
        """``REGION`` admits the location, and litellm's host rule refuses it."""
        seen = fake_login(monkeypatch)
        env = {**VERTEX_ENV, "KATRA_VERTEX_LOCATION": location}

        result, sent = access_of(
            "vertex", lambda _: httpx.Response(200), CredentialMode.IAM, env=env
        )

        assert (result, sent, seen["scopes"]) == ("not_found", [], [])

    @pytest.mark.parametrize("location", ["global", "us", "eu", "europe-west4"])
    def test_each_location_uses_the_host_of_a_run(self, monkeypatch, location):
        fake_login(monkeypatch)
        env = {**VERTEX_ENV, "KATRA_VERTEX_LOCATION": location}

        _, [request] = access_of(
            "vertex", lambda _: httpx.Response(200), CredentialMode.IAM, env=env
        )

        assert f"https://{request.url.host}" == get_vertex_base_url(location)
        assert request.url.path.endswith(f"/locations/{location}/models")

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (
                exceptions.DefaultCredentialsError("no file at /home/x/adc.json"),
                "no_login",
            ),
            (exceptions.MalformedError("the file is not JSON"), "no_login"),
            (PermissionError("cannot open /home/x/adc.json"), "no_login"),
            (exceptions.GoogleAuthError("another error"), "other"),
            (ValueError("a value the chain refused"), "other"),
        ],
    )
    def test_a_login_chain_that_fails_sends_nothing(
        self, monkeypatch, caplog, error, expected
    ):
        fake_login(monkeypatch, error=error)

        result, sent = vertex_access(lambda _: httpx.Response(200))

        assert (result, sent) == (expected, [])
        assert f"{type(error).__name__}: {error}" in caplog.text

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (exceptions.RefreshError(f"invalid_grant for {ACCOUNT}"), "login_refused"),
            (exceptions.ReauthFailError("reauth needed"), "login_refused"),
            (exceptions.TransportError("no route to host"), "no_network"),
            (
                wrapped(
                    google_requests.requests.exceptions.ReadTimeout("no token in time")
                ),
                "timeout",
            ),
            (
                wrapped(
                    google_requests.requests.exceptions.ConnectionError("no route")
                ),
                "no_network",
            ),
            (
                metadata_refusal(google_requests.requests.exceptions.ReadTimeout()),
                "timeout",
            ),
            (
                metadata_refusal(google_requests.requests.exceptions.ConnectionError()),
                "no_network",
            ),
        ],
    )
    def test_a_refresh_that_fails_sends_nothing(self, monkeypatch, error, expected):
        fake_login(monkeypatch, FakeCredentials(error))

        result, sent = vertex_access(lambda _: httpx.Response(200))

        assert (result, sent) == (expected, [])

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (401, "login_refused"),
            (403, "permission_refused"),
            (404, "not_found"),
            (400, "other"),
            (500, "other"),
        ],
    )
    def test_each_status_has_its_result(self, monkeypatch, caplog, status, expected):
        fake_login(monkeypatch)

        result, _ = vertex_access(lambda _: httpx.Response(status, text=ACCOUNT))

        assert result == expected
        assert str(status) in caplog.text
        assert ACCOUNT not in caplog.text

    def test_no_network_is_no_network(self, monkeypatch):
        fake_login(monkeypatch)

        assert vertex_access(raising(httpx.ConnectError))[0] == "no_network"

    def test_a_slow_login_stops_at_the_deadline(self, monkeypatch):
        monkeypatch.setattr(vendor_access, "ACCESS_TIMEOUT_SECONDS", 0.05)
        release = threading.Event()

        class Slow(FakeCredentials):
            def refresh(self, request) -> None:
                release.wait(5)
                self.token = TOKEN

        fake_login(monkeypatch, Slow())
        try:
            result, sent = vertex_access(lambda _: httpx.Response(200))
        finally:
            release.set()

        assert (result, sent) == ("timeout", [])

    def test_no_library_is_no_library(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "google.auth", None)

        result, sent = vertex_access(lambda _: httpx.Response(200))

        assert (result, sent) == ("no_library", [])

    def test_no_saved_project_asks_no_login(self, monkeypatch):
        seen = fake_login(monkeypatch)

        result, sent = access_of(
            "vertex", lambda _: httpx.Response(200), CredentialMode.IAM, env={}
        )

        assert (result, sent, seen["scopes"]) == ("not_saved", [], [])


#: The saved settings of Amazon Bedrock in the ``iam`` mode, and an AWS key
#: pair that the fake chain gives.
BEDROCK_ENV = {"KATRA_BEDROCK_REGION": "us-east-1"}
AWS_SECRET = "aws-secret-the-page-never-shows"


class FakeAwsCredentials:
    """Credentials of the AWS chain that give a fixed key pair, or raise
    ``error`` where the chain loads them."""

    def __init__(self, error: Exception | None = None):
        self.error = error

    def get_frozen_credentials(self) -> ReadOnlyCredentials:
        if self.error is not None:
            raise self.error
        return ReadOnlyCredentials("AKIDNOTAREALKEY", AWS_SECRET, None)


def fake_aws(monkeypatch, credentials=None, error: Exception | None = None):
    """Make the botocore session give ``credentials``, ``None`` where
    ``credentials`` is ``False``, or raise ``error``, with the one Bedrock
    region ``us-east-1``, and ``us-iso-east-1`` in a partition of another DNS
    suffix. The return holds each load of the chain and each
    default client configuration that the session gets."""
    loads: list[None] = []
    configs: list = []

    class Loader:
        def load_data(self, name):
            assert name == "endpoints"
            return {
                "partitions": [
                    {"partition": "aws", "dnsSuffix": "amazonaws.com"},
                    {"partition": "aws-iso", "dnsSuffix": "c2s.ic.gov"},
                ]
            }

    class Session:
        def set_default_client_config(self, config):
            configs.append(config)

        def get_component(self, name):
            assert name == "data_loader"
            return Loader()

        def get_available_regions(self, service, partition):
            return {"aws": ["us-east-1"], "aws-iso": ["us-iso-east-1"]}[partition]

        def get_credentials(self):
            loads.append(None)
            if error is not None:
                raise error
            if credentials is False:
                return None
            return FakeAwsCredentials() if credentials is None else credentials

    monkeypatch.setattr(botocore.session, "Session", Session)
    return loads, configs


def bedrock_access(answer: Callable[[httpx.Request], httpx.Response], env=None):
    return access_of(
        "bedrock", answer, CredentialMode.IAM, env=BEDROCK_ENV if env is None else env
    )


@pytest.mark.usefixtures("supplied_transport")
class TestTheBedrockLogin:
    """Each shape of the ``iam`` call of Amazon Bedrock: the region, the AWS
    chain, and the status of the list of foundation models."""

    def test_a_working_login_works(self, monkeypatch, caplog):
        _, configs = fake_aws(monkeypatch)

        result, [request] = bedrock_access(lambda _: httpx.Response(200, json={}))

        assert result == "works"
        assert request.method == "GET"
        assert str(request.url) == (
            "https://bedrock.us-east-1.amazonaws.com/foundation-models"
        )
        assert request.headers["Authorization"].startswith(
            "AWS4-HMAC-SHA256 Credential=AKIDNOTAREALKEY/"
        )
        assert AWS_SECRET not in str(request.headers)
        assert not request.content
        [config] = configs
        assert config.connect_timeout == vendor_access.ACCESS_TIMEOUT_SECONDS
        assert config.read_timeout == vendor_access.ACCESS_TIMEOUT_SECONDS
        assert config.retries == {"total_max_attempts": 1}

    @pytest.mark.parametrize("region", ["us-nowhere-1", "us-iso-east-1"])
    def test_a_region_with_no_bedrock_host_sends_nothing(self, monkeypatch, region):
        """A region that botocore does not name for Bedrock, or names in a
        partition whose hosts do not end in ``amazonaws.com``."""
        loads, _ = fake_aws(monkeypatch)

        result, sent = bedrock_access(
            lambda _: httpx.Response(200), env={"KATRA_BEDROCK_REGION": region}
        )

        assert (result, sent, loads) == ("not_found", [], [])

    def test_no_credentials_is_no_login(self, monkeypatch):
        fake_aws(monkeypatch, credentials=False)

        assert bedrock_access(lambda _: httpx.Response(200)) == ("no_login", [])

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (aws.ProfileNotFound(profile="nobody"), "no_login"),
            (aws.PartialCredentialsError(provider="env", cred_var="key"), "no_login"),
            (aws.UnauthorizedSSOTokenError(), "login_refused"),
            (aws.SSOTokenLoadError(error_msg="the token expired"), "login_refused"),
            (
                aws.TokenRetrievalError(provider="sso", error_msg="expired"),
                "login_refused",
            ),
            (
                aws.ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole"),
                "login_refused",
            ),
            (
                aws.CredentialRetrievalError(provider="process", error_msg="exit 1"),
                "login_refused",
            ),
            (aws.EndpointConnectionError(endpoint_url="https://sts"), "no_network"),
            (aws.HTTPClientError(error="a reset"), "no_network"),
            (aws.ConnectTimeoutError(endpoint_url="https://sts"), "timeout"),
            (aws.ReadTimeoutError(endpoint_url="https://sts"), "timeout"),
            (aws.InvalidConfigError(error_msg="a bad file"), "other"),
        ],
    )
    def test_a_chain_that_fails_sends_nothing(
        self, monkeypatch, caplog, error, expected
    ):
        fake_aws(monkeypatch, FakeAwsCredentials(error))

        result, sent = bedrock_access(lambda _: httpx.Response(200))

        assert (result, sent) == (expected, [])
        assert type(error).__name__ in caplog.text

    def test_a_chain_that_fails_on_load_sends_nothing(self, monkeypatch):
        fake_aws(monkeypatch, error=aws.ProfileNotFound(profile="nobody"))

        assert bedrock_access(lambda _: httpx.Response(200)) == ("no_login", [])

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (401, "login_refused"),
            (403, "permission_refused"),
            (404, "not_found"),
            (500, "other"),
        ],
    )
    def test_each_status_has_its_result(self, monkeypatch, status, expected):
        fake_aws(monkeypatch)

        assert bedrock_access(lambda _: httpx.Response(status))[0] == expected

    def test_no_network_is_no_network(self, monkeypatch):
        fake_aws(monkeypatch)

        assert bedrock_access(raising(httpx.ConnectError))[0] == "no_network"

    def test_no_library_is_no_library(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "botocore.session", None)

        assert bedrock_access(lambda _: httpx.Response(200)) == ("no_library", [])


def test_offline_mode_asks_no_login(monkeypatch):
    seen = fake_login(monkeypatch)
    loads, _ = fake_aws(monkeypatch)

    vertex = vertex_access(lambda _: httpx.Response(200))
    bedrock = bedrock_access(lambda _: httpx.Response(200))

    assert (vertex, bedrock) == (("offline", []), ("offline", []))
    assert (seen["scopes"], loads) == ([], [])


@pytest.mark.parametrize(
    "vendor",
    [name for name, calls in ACCESS_CALLS.items() if CredentialMode.IAM in calls],
)
def test_each_iam_call_has_its_setup_and_each_remedy(vendor):
    """Each vendor with an ``iam`` call has an :data:`IAM_SETUP` row, so each
    result that names a field of the row has a remedy, and each result that
    shows the login command shows the vendor's command."""
    setup = IAM_SETUP[vendor]
    assert setup is not None
    for result in get_args(AccessResult):
        answer = access_answer(vendor, result)
        words = ACCESS_WORDS[result]
        if words.setup is not None:
            assert answer["remedy"] == getattr(setup, words.setup)
        assert answer["command"] == (setup.command if words.command else None)


def test_each_credential_mode_has_its_refusals():
    assert set(vendor_access._REFUSALS) == set(CredentialMode)


def test_a_key_vendor_shows_no_login_command():
    assert access_answer("openai", "login_refused")["command"] is None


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
        assert answer.json() == access_answer("openai", "offline")
        assert answer.json()["message"].startswith("Offline mode")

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

    def test_a_vertex_test_gives_the_remedy_and_no_detail(
        self, tmp_path, monkeypatch, supplied_transport, caplog
    ):
        no_send(monkeypatch)
        fake_login(
            monkeypatch, FakeCredentials(exceptions.RefreshError(f"{ACCOUNT} {TOKEN}"))
        )
        app = App(tmp_path)

        answer = post(app, "vertex")

        assert answer.json() == access_answer("vertex", "login_refused")
        assert answer.json()["command"] == "gcloud auth application-default login"
        assert ACCOUNT not in answer.text
        assert TOKEN not in answer.text
        assert "RefreshError" in caplog.text

    def test_settings_that_do_not_load_send_nothing(self, tmp_path, monkeypatch):
        """Saved settings that do not load give ``not_loaded``, and the page
        shows the error banner that its words point to."""
        no_send(monkeypatch)
        app = App(tmp_path, rows=hand_written(KATRA_MODEL_BASE_VENDOR="nobody"))

        assert post(app).json()["result"] == "not_loaded"
        assert page_data(app.client.get("/settings"))["failure"] is not None

    def test_a_new_install_asks_for_a_save_and_sends_nothing(
        self, tmp_path, monkeypatch
    ):
        """A new install has no saved settings and no error banner, so the test
        asks for a save first."""
        no_send(monkeypatch)
        app = App(tmp_path, rows={})

        answer = post(app, "vertex")

        assert answer.json()["result"] == "no_settings"
        assert answer.json() == access_answer("vertex", "no_settings")
        data = page_data(app.client.get("/settings"))
        assert (data["engine"], data["failure"]) == ("no_vendor", None)

    def test_a_failed_build_with_loaded_tiers_runs_the_test(
        self, tmp_path, monkeypatch
    ):
        """Where the tiers load and the credentials fail, the page shows the
        banner and the test still reads the saved settings."""
        no_send(monkeypatch)
        rows = hand_written(
            KATRA_MODEL_BASE_VENDOR="gemini", KATRA_MODEL_BASE_MODEL="gemini-3.8-flash"
        )
        app = App(tmp_path, rows=rows)

        answer = post(app, "gemini")

        data = page_data(app.client.get("/settings"))
        assert (data["engine"], data["failure"] is not None) == ("failed", True)
        assert answer.json() == access_answer("gemini", "not_saved")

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
