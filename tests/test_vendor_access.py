"""The access test of each vendor (#2680): one request that runs no model.

Each test of :func:`~katra.vendor_access.check_access` sends the request
through a stub transport, so no test reaches a vendor. A test of the ``iam``
call of Vertex AI replaces ``google.auth.default`` with a fake, so no test
reaches Google. The route tests run with ``KATRA_OFFLINE`` on, as every test
does, except where a fake login answers first.
"""

from __future__ import annotations

import asyncio
import json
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

from evals.harness.paths import REPO_ROOT
from katra import vendor_access
from katra.rate_limit import LIMITS
from katra.settings_variables import settings_env
from katra.vendor_access import (
    ACCESS_CALLS,
    MODEL_CALLS,
    AccessOutcome,
    AccessResult,
    check_access,
)
from katra.vendors import VENDORS, CredentialMode, VendorName
from tests.factories import HANG_SECONDS
from tests.test_settings_save import BASE_MODEL, App, hand_written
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
    """The result of the access test of ``vendor`` with no selected model
    through a stub transport that gives ``answer``, and each request that
    reached it."""
    outcome, sent = outcome_of(vendor, answer, mode, env, models=())
    assert outcome.model is None
    return outcome.result, sent


def outcome_of(
    vendor: VendorName,
    answer: Callable[[httpx.Request], httpx.Response],
    mode: CredentialMode | None = CredentialMode.API_KEY,
    env=None,
    *,
    models: tuple[str, ...],
) -> tuple[AccessOutcome, list[httpx.Request]]:
    """The outcome of the access test of ``vendor`` with ``models`` through a
    stub transport that gives ``answer``, and each request that reached it."""
    sent: list[httpx.Request] = []

    def stub(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request)

    async def run() -> AccessOutcome:
        async with httpx.AsyncClient(transport=httpx.MockTransport(stub)) as client:
            return await check_access(
                vendor,
                saved_env(vendor) if env is None else env,
                mode,
                client,
                models=models,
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


def handled_refusal(error: Exception) -> exceptions.RefreshError:
    """A ``RefreshError`` raised while ``error`` was handled, so ``error`` is
    its ``__context__`` and not its ``__cause__``."""
    refusal = exceptions.RefreshError("the refresh failed")
    refusal.__context__ = wrapped(error)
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
            (
                handled_refusal(google_requests.requests.exceptions.ReadTimeout()),
                "timeout",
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
                release.wait(HANG_SECONDS)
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

    def test_an_ambient_vertex_credential_sends_no_request(self, monkeypatch, caplog):
        """A run refuses ``VERTEXAI_CREDENTIALS``, so the test sends nothing,
        and the log names the variable and never its value."""
        seen = fake_login(monkeypatch)
        env = {**VERTEX_ENV, "VERTEXAI_CREDENTIALS": KEY}

        result, sent = access_of(
            "vertex", lambda _: httpx.Response(200), CredentialMode.IAM, env=env
        )

        assert (result, sent, seen["scopes"]) == ("offline", [], [])
        assert "refuses VERTEXAI_CREDENTIALS" in caplog.text
        assert KEY not in caplog.text

    def test_no_saved_project_asks_no_login(self, monkeypatch):
        seen = fake_login(monkeypatch)

        result, sent = access_of(
            "vertex", lambda _: httpx.Response(200), CredentialMode.IAM, env={}
        )

        assert (result, sent, seen["scopes"]) == ("not_saved", [], [])


@pytest.mark.usefixtures("supplied_transport")
class TestAServiceAccountKeyFile:
    """The real login chain of Google reads a service account key file from
    ``GOOGLE_APPLICATION_CREDENTIALS``. No Google account holds the key, and
    a stub answers the token endpoint."""

    @pytest.fixture
    def token_answer(self, monkeypatch, tmp_path, key_info):
        """Put the key file in place, and answer each token request with the
        status and the body that the test sets. The return holds both."""
        key_file = tmp_path / "key.json"
        key_file.write_text(json.dumps(key_info), encoding="utf-8")
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key_file))
        answer = {"status": 200, "body": {"access_token": TOKEN, "expires_in": 3600}}

        class _Response:
            def __init__(self):
                self.headers: dict[str, str] = {}
                self.status = answer["status"]
                self.data = json.dumps(answer["body"]).encode()

        def transport(self, url, method="GET", body=None, headers=None, **kwargs):
            assert url == key_info["token_uri"]
            return _Response()

        monkeypatch.setattr(google_requests.Request, "__call__", transport)
        return answer

    def test_a_working_key_works(self, token_answer):
        result, [request] = vertex_access(lambda _: httpx.Response(200, json={}))

        assert result == "works"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"

    def test_a_refused_key_names_the_service_account_in_its_remedy(self, token_answer):
        token_answer["status"] = 400
        token_answer["body"] = {
            "error": "invalid_grant",
            "error_description": "Invalid JWT Signature.",
        }

        result, sent = vertex_access(lambda _: httpx.Response(200))

        assert (result, sent) == ("login_refused", [])
        assert "service account" in access_answer("vertex", result, None, ())["remedy"]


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


#: A model of each vendor with an ``api_key`` call, and the path of the
#: request that asks the vendor for it.
MODEL_PATHS: dict[VendorName, tuple[str, str]] = {
    "anthropic": ("claude-sonnet-5", "/v1/models/claude-sonnet-5"),
    "openai": ("gpt-4o-2024-08-06", "/v1/models/gpt-4o-2024-08-06"),
    "gemini": ("gemini-3.8-flash", "/v1beta/models/gemini-3.8-flash"),
    "openrouter": (
        "anthropic/claude-sonnet-5",
        "/api/v1/models/anthropic/claude-sonnet-5/endpoints",
    ),
    "bedrock": (
        "amazon.nova-pro-v1:0",
        "/foundation-models/amazon.nova-pro-v1%3A0",
    ),
}

#: The body of a model that a vendor serves. Only Anthropic's answer is read.
SERVED = {"lifecycle": "active"}


def model_answer(
    model_status: int, body=None
) -> Callable[[httpx.Request], httpx.Response]:
    """Answer the access request with ``200`` and each model request with
    ``model_status`` and ``body``."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path in {"/v1/models", "/v1beta/models", "/api/v1/key"}:
            return httpx.Response(200, json={})
        if request.url.path.endswith(("/foundation-models", "/models")):
            return httpx.Response(200, json={})
        return httpx.Response(model_status, json=SERVED if body is None else body)

    return answer


def test_each_key_vendor_has_a_model_path():
    assert set(MODEL_PATHS) == set(TESTED)


@pytest.mark.usefixtures("supplied_transport")
class TestTheModelCall:
    """The request of each selected model: it names the model in the path of
    the vendor's own call, carries the saved key, and runs no model."""

    @pytest.mark.parametrize("vendor", TESTED)
    def test_a_served_model_works(self, vendor, caplog):
        model, path = MODEL_PATHS[vendor]

        outcome, [listed, asked] = outcome_of(
            vendor, model_answer(200), models=(model,)
        )

        assert outcome == AccessOutcome("works", None)
        assert asked.method == "GET"
        assert asked.url.scheme == "https"
        assert asked.url.host == listed.url.host
        assert asked.url.raw_path.decode() == path
        assert not asked.content
        assert any(KEY in value for value in asked.headers.values())
        assert KEY not in str(asked.url)
        assert KEY not in caplog.text

    @pytest.mark.parametrize("vendor", TESTED)
    def test_a_model_that_the_vendor_does_not_serve_is_named(self, vendor, caplog):
        model, _ = MODEL_PATHS[vendor]

        outcome, _ = outcome_of(vendor, model_answer(404), models=(model,))

        assert outcome == AccessOutcome("model_not_served", model)
        assert model in caplog.text
        assert KEY not in caplog.text

    @pytest.mark.parametrize("vendor", TESTED)
    @pytest.mark.parametrize(
        ("status", "expected"),
        [(401, "key_not_accepted"), (403, "key_no_access"), (500, "other")],
    )
    def test_a_refused_model_request_names_the_refusal(self, vendor, status, expected):
        model, _ = MODEL_PATHS[vendor]

        outcome, _ = outcome_of(vendor, model_answer(status), models=(model,))

        assert outcome == AccessOutcome(expected, model)

    @pytest.mark.parametrize("vendor", TESTED)
    def test_a_failed_access_request_comes_first(self, vendor):
        model, _ = MODEL_PATHS[vendor]

        outcome, _ = outcome_of(vendor, lambda _: httpx.Response(401), models=(model,))

        assert outcome == AccessOutcome("key_not_accepted", None)

    @pytest.mark.parametrize("vendor", TESTED)
    def test_no_network_for_a_model_is_no_network(self, vendor):
        model, path = MODEL_PATHS[vendor]

        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.raw_path.decode() == path:
                raise httpx.ConnectError("stub", request=request)
            return model_answer(200)(request)

        outcome, _ = outcome_of(vendor, answer, models=(model,))

        assert outcome == AccessOutcome("no_network", model)

    def test_each_model_is_asked_once_and_the_first_failure_is_named(self):
        def answer(request: httpx.Request) -> httpx.Response:
            missing = request.url.path.endswith("gpt-5.6-sol")
            return httpx.Response(404 if missing else 200)

        outcome, sent = outcome_of(
            "openai", answer, models=("gpt-4o-2024-08-06", "gpt-5.6-sol")
        )

        assert outcome == AccessOutcome("model_not_served", "gpt-5.6-sol")
        assert len(sent) == 3

    def test_a_model_that_the_vendor_rule_refuses_sends_nothing(self):
        outcome, sent = outcome_of(
            "openai", model_answer(200), models=("gpt-4o-latest",)
        )

        assert (outcome, sent) == (AccessOutcome("other", "gpt-4o-latest"), [])

    def test_a_model_that_is_not_a_path_segment_sends_nothing(self):
        outcome, sent = outcome_of(
            "openrouter", model_answer(200), models=("anthropic/..",)
        )

        assert (outcome, sent) == (AccessOutcome("other", "anthropic/.."), [])

    def test_offline_mode_asks_for_no_model(self, monkeypatch):
        monkeypatch.setenv("KATRA_OFFLINE", "1")

        outcome, sent = outcome_of(
            "openai", model_answer(200), models=("gpt-4o-2024-08-06",)
        )

        assert (outcome, sent) == (AccessOutcome("offline", None), [])

    @pytest.mark.parametrize("suffix", ["exacto", "nitro", "floor", "free"])
    def test_an_openrouter_suffix_is_sent_quoted(self, suffix):
        """A routing suffix stays in the model ID of the endpoints call,
        quoted, and a ``404`` names the model with its suffix."""
        model = f"anthropic/claude-sonnet-5:{suffix}"

        outcome, [_, asked] = outcome_of(
            "openrouter", model_answer(404), models=(model,)
        )

        assert outcome == AccessOutcome("model_not_served", model)
        assert asked.url.raw_path.decode() == (
            f"/api/v1/models/anthropic/claude-sonnet-5%3A{suffix}/endpoints"
        )

    @pytest.mark.parametrize(
        ("model", "path"),
        [
            (
                "global.anthropic.claude-sonnet-4-6",
                "/inference-profiles/global.anthropic.claude-sonnet-4-6",
            ),
            (
                "us.amazon.nova-pro-v1:0",
                "/inference-profiles/us.amazon.nova-pro-v1%3A0",
            ),
            (
                "anthropic.claude-sonnet-4-6",
                "/foundation-models/anthropic.claude-sonnet-4-6",
            ),
        ],
    )
    def test_a_bedrock_profile_and_a_foundation_model(self, model, path):
        """A model ID with a scope segment is an inference profile."""
        _, [_, asked] = outcome_of("bedrock", model_answer(200), models=(model,))

        assert asked.url.raw_path.decode() == path


@pytest.mark.usefixtures("supplied_transport")
class TestTheAnthropicLifecycle:
    """Anthropic keeps a retired model in its list, so the test reads the
    ``lifecycle`` of the answer and no other field."""

    def test_each_lifecycle_has_an_answer(self):
        assert set(vendor_access._ANTHROPIC_SERVES) == set(
            get_args(vendor_access.AnthropicLifecycle)
        )

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ({"lifecycle": "active"}, "works"),
            ({"lifecycle": "deprecated"}, "works"),
            ({"lifecycle": "retired"}, "model_not_served"),
            ({"lifecycle": "sunset"}, "other"),
            ({"lifecycle": None}, "other"),
            ({"lifecycle": ["retired"]}, "other"),
            ({"id": "claude-sonnet-5"}, "other"),
            (["lifecycle"], "other"),
            ("retired", "other"),
        ],
    )
    def test_each_shape_has_its_result(self, body, expected, caplog):
        outcome, _ = outcome_of(
            "anthropic", model_answer(200, body), models=("claude-sonnet-5",)
        )

        named = None if expected == "works" else "claude-sonnet-5"
        assert outcome == AccessOutcome(expected, named)
        assert KEY not in caplog.text

    def test_a_body_that_is_not_json_is_other(self):
        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(200)
            return httpx.Response(200, text="not json")

        outcome, _ = outcome_of("anthropic", answer, models=("claude-sonnet-5",))

        assert outcome == AccessOutcome("other", "claude-sonnet-5")

    def test_a_long_body_is_other(self):
        long = {"lifecycle": "active", "pad": "x" * vendor_access._MAX_BODY_BYTES}

        outcome, _ = outcome_of(
            "anthropic", model_answer(200, long), models=("claude-sonnet-5",)
        )

        assert outcome == AccessOutcome("other", "claude-sonnet-5")

    @pytest.mark.parametrize("vendor", [v for v in TESTED if v != "anthropic"])
    def test_no_other_vendor_reads_the_body(self, vendor):
        assert MODEL_CALLS[vendor].serves is None


@pytest.mark.usefixtures("supplied_transport")
class TestTheVertexModel:
    """The model check of Vertex AI counts the tokens of one word with the
    model at the saved location: the global get of a publisher model answers
    ``200`` for a model that Vertex AI no longer serves."""

    PLACE = (
        "https://us-central1-aiplatform.googleapis.com/v1/projects/test-project"
        "/locations/us-central1/publishers"
    )

    def outcome(self, answer, *models):
        return outcome_of(
            "vertex", answer, CredentialMode.IAM, env=VERTEX_ENV, models=models
        )

    def test_a_gemini_model_counts_its_tokens(self, monkeypatch):
        seen = fake_login(monkeypatch)

        outcome, [listed, asked] = self.outcome(model_answer(200), "gemini-3.8-flash")

        assert outcome == AccessOutcome("works", None)
        assert len(seen["scopes"]) == 1
        assert asked.method == "POST"
        assert str(asked.url) == (
            f"{self.PLACE}/google/models/gemini-3.8-flash:countTokens"
        )
        assert json.loads(asked.content) == {
            "contents": [{"role": "user", "parts": [{"text": "hi"}]}]
        }
        assert asked.headers["Authorization"] == f"Bearer {TOKEN}"
        assert listed.headers["Authorization"] == f"Bearer {TOKEN}"

    def test_a_claude_model_gets_only_the_access_check(self, monkeypatch):
        """Google's Claude token count names no model in its URL, so a Claude
        model on Vertex AI gets no model request."""
        fake_login(monkeypatch)

        outcome, [listed, asked] = self.outcome(
            model_answer(404), "claude-opus-5-5", "gemini-3.8-flash"
        )

        assert outcome == AccessOutcome("model_not_served", "gemini-3.8-flash")
        assert listed.url.path.endswith("/models")
        assert asked.url.path.endswith("/google/models/gemini-3.8-flash:countTokens")

    def test_each_vertex_publisher_has_a_count_or_a_reason(self):
        rule = VENDORS["vertex"].source_vendor_rule
        makers = set(getattr(rule, "makers", {}).values())

        assert set(vendor_access._VERTEX_COUNTS) == makers
        reasons = [
            count.reason
            for count in vendor_access._VERTEX_COUNTS.values()
            if isinstance(count, vendor_access._NoModelCheck)
        ]
        assert reasons
        assert all(reason.strip() for reason in reasons)

    def test_a_retired_model_is_named(self, monkeypatch):
        fake_login(monkeypatch)

        outcome, _ = self.outcome(model_answer(404), "gemini-2.5-flash")

        assert outcome == AccessOutcome("model_not_served", "gemini-2.5-flash")

    def test_a_refused_count_is_a_refused_permission(self, monkeypatch):
        fake_login(monkeypatch)

        outcome, _ = self.outcome(model_answer(403), "gemini-3.8-flash")

        assert outcome == AccessOutcome("permission_refused", "gemini-3.8-flash")

    def test_a_failed_login_asks_for_no_model(self, monkeypatch):
        fake_login(monkeypatch, FakeCredentials(exceptions.RefreshError("expired")))

        outcome, sent = self.outcome(model_answer(200), "gemini-3.8-flash")

        assert (outcome, sent) == (AccessOutcome("login_refused", None), [])


@pytest.mark.usefixtures("supplied_transport")
def test_one_aws_login_signs_each_bedrock_request(monkeypatch):
    loads, _ = fake_aws(monkeypatch)

    outcome, sent = outcome_of(
        "bedrock",
        model_answer(200),
        CredentialMode.IAM,
        env=BEDROCK_ENV,
        models=("global.anthropic.claude-sonnet-4-6", "amazon.nova-pro-v1:0"),
    )

    assert outcome == AccessOutcome("works", None)
    assert len(loads) == 1
    assert len(sent) == 3
    for request in sent:
        assert request.headers["Authorization"].startswith(
            "AWS4-HMAC-SHA256 Credential=AKIDNOTAREALKEY/"
        )
        assert AWS_SECRET not in str(request.headers)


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
        answer = access_answer(vendor, result, None, ())
        words = ACCESS_WORDS[result]
        if words.setup is not None:
            assert answer["remedy"] == getattr(setup, words.setup)
        assert answer["command"] == (setup.command if words.command else None)


def test_each_credential_mode_has_its_refusals():
    assert set(vendor_access._REFUSALS) == set(CredentialMode)


def test_a_key_vendor_shows_no_login_command():
    assert access_answer("openai", "login_refused", None, ())["command"] is None


def test_each_result_has_its_words():
    assert set(ACCESS_WORDS) == set(get_args(AccessResult))


def test_the_page_colours_only_results_that_exist():
    """Each result that the style of the page names is an access result, or
    ``refused``, which the page gives where the route itself refuses."""
    style = (REPO_ROOT / "webapp" / "settings.html").read_text(encoding="utf-8")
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
        assert answer.json() == access_answer("openai", "offline", None, ())
        assert answer.json()["message"].startswith("Offline mode")
        assert answer.json()["warnings"] == []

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
        [warning] = answer.json()["warnings"]
        assert f"The model {BASE_MODEL} writes at most 32768 output tokens" in warning
        assert "the target of the base tier is 49152" in warning
        listed, *asked = sent
        assert listed.url.path == "/v1/models"
        assert f"/v1/models/{BASE_MODEL}" in [request.url.path for request in asked]
        for request in sent:
            assert request.headers["Authorization"] == "Bearer sk-not-a-real-key"
        assert "sk-not-a-real-key" not in answer.text

    def test_a_model_that_the_vendor_does_not_serve_is_named(
        self, tmp_path, monkeypatch, supplied_transport
    ):
        """The answer and the Audit Record name the selected model that the
        vendor does not serve, and the words name the remedy."""

        async def stub(client, request, **kwargs):
            missing = request.url.path == f"/v1/models/{BASE_MODEL}"
            return httpx.Response(404 if missing else 200)

        monkeypatch.setattr(httpx.AsyncClient, "send", stub)
        app = App(tmp_path)

        answer = post(app)

        assert answer.json() == access_answer(
            "openai", "model_not_served", BASE_MODEL, ()
        )
        assert BASE_MODEL in answer.json()["message"]
        assert "Choose another model" in answer.json()["remedy"]
        [record] = [
            row for row in app.records() if row.entry.event == "vendor_access_tested"
        ]
        assert dict(record.entry.detail) == {
            "vendor": "openai",
            "result": "model_not_served",
            "model": BASE_MODEL,
        }

    def test_a_vertex_test_gives_the_remedy_and_no_detail(
        self, tmp_path, monkeypatch, supplied_transport, caplog
    ):
        no_send(monkeypatch)
        fake_login(
            monkeypatch, FakeCredentials(exceptions.RefreshError(f"{ACCOUNT} {TOKEN}"))
        )
        app = App(tmp_path)

        answer = post(app, "vertex")

        assert answer.json() == access_answer("vertex", "login_refused", None, ())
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
        assert answer.json() == access_answer("vertex", "no_settings", None, ())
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
        assert answer.json() == access_answer("gemini", "not_saved", None, ())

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


def test_a_404_has_one_name_in_a_run_and_in_the_access_test():
    """A run and the access test give a 404 of a model the same name."""
    from katra.retry import classify

    exc = ValueError("not found")
    exc.status_code = 404
    tested = vendor_access._model_result(
        "anthropic", CredentialMode.API_KEY, "fake-model", (404, b"")
    )

    assert classify(exc).kind.value == tested == "model_not_served"
