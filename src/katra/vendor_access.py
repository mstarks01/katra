"""The access test of each vendor: one request that runs no model (#2680).

:data:`ACCESS_CALLS` holds, for each vendor, the call of each credential mode
that has a test. Each call sends no prompt: a list of models, or the facts of
the key. An ``api_key`` call reads the saved key. An ``iam`` call gets its
credentials from the login chain of the platform: Google's Application
Default Credentials for Vertex AI, and the standard AWS chain for Amazon
Bedrock. The service gets these credentials only in this test, which an
administrator starts.

:func:`check_access` sends the call with the saved credentials and gives one
:data:`AccessResult`. It never reads the body of the answer. It logs the status
code or the type of the error. For a login error it logs the message that
the login library writes, which can name an account, an ARN, an account ID
or a credential path, so it goes only to the server log, never to the page.

The deadline of a test stops the wait for a login step, not its thread. Each
network step of the step has the same bound: the Google refresh through its
transport, and each AWS client of the chain through the default client
configuration of the session. A ``credential_process`` of an AWS profile has
no bound.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Literal

import httpx
from litellm.llms.vertex_ai.common_utils import get_vertex_base_url

from katra.offline import live_call_refusal
from katra.vendors import CredentialMode, ProviderAuthError, VendorName, vendor_for

logger = logging.getLogger(__name__)

#: Each result of an access test: the vendor answered, did not accept the
#: key, accepted the key but gave it no access, could not be reached, did not
#: answer in time, or answered with another status; offline mode or a retired
#: setting refused the call; the saved credential mode of the vendor has no
#: access call; the saved settings hold no credentials for it; no vendor and
#: model are saved for each tier yet; or the saved settings did not load. In
#: the ``iam`` mode: the login chain found no credentials, the login expired or
#: the vendor refused it, the vendor refused the permission, the saved project,
#: location or region does not exist for the vendor, or the login library did
#: not load.
AccessResult = Literal[
    "works",
    "key_not_accepted",
    "key_no_access",
    "no_network",
    "timeout",
    "other",
    "offline",
    "not_available",
    "not_saved",
    "no_settings",
    "not_loaded",
    "no_login",
    "login_refused",
    "permission_refused",
    "not_found",
    "no_library",
]

#: The longest wait for the answer of an access test, in seconds: the bound of
#: each network step and of the whole request.
ACCESS_TIMEOUT_SECONDS = 5.0

#: The result of each refusing status code, by credential mode. Each other
#: status that is not a success is ``other``.
_REFUSALS: dict[CredentialMode, Mapping[int, AccessResult]] = {
    CredentialMode.API_KEY: {401: "key_not_accepted", 403: "key_no_access"},
    CredentialMode.IAM: {
        401: "login_refused",
        403: "permission_refused",
        404: "not_found",
    },
}

#: The OAuth scope of the token of the ``iam`` call of Vertex AI.
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class _NoRequest(Exception):
    """The call stopped before its request, with ``result``: its login step
    failed, or the host rule refused the saved place."""

    def __init__(self, result: AccessResult) -> None:
        super().__init__(result)
        self.result: AccessResult = result


#: The request of an access call, from the credential kwargs of its mode
#: (:meth:`~katra.vendors.Vendor.credential_kwargs`). A call raises
#: :class:`_NoRequest` where it stops before its request.
AccessCall = Callable[[Mapping[str, str]], Awaitable[httpx.Request]]


def _at_once(build: Callable[[Mapping[str, str]], httpx.Request]) -> AccessCall:
    """The access call that builds its request from the saved key alone."""

    async def call(kwargs: Mapping[str, str]) -> httpx.Request:
        return build(kwargs)

    return call


def _bearer_get(url: str, kwargs: Mapping[str, str]) -> httpx.Request:
    return httpx.Request(
        "GET", url, headers={"Authorization": f"Bearer {kwargs['api_key']}"}
    )


def _bearer(url: str) -> AccessCall:
    return _at_once(lambda kwargs: _bearer_get(url, kwargs))


def _anthropic(kwargs: Mapping[str, str]) -> httpx.Request:
    return httpx.Request(
        "GET",
        "https://api.anthropic.com/v1/models",
        headers={"x-api-key": kwargs["api_key"], "anthropic-version": "2023-06-01"},
    )


def _gemini(kwargs: Mapping[str, str]) -> httpx.Request:
    # The header carries the key, so no URL holds it.
    return httpx.Request(
        "GET",
        "https://generativelanguage.googleapis.com/v1beta/models",
        headers={"x-goog-api-key": kwargs["api_key"]},
    )


#: The DNS suffix of each Bedrock host that the access test builds.
_AWS_SUFFIX = "amazonaws.com"


def _bedrock_models_url(kwargs: Mapping[str, str]) -> str:
    """The ListFoundationModels URL of the saved region. ``credential_kwargs``
    holds the region to ``REGION``, so it cannot change the host."""
    return (
        f"https://bedrock.{kwargs['aws_region_name']}.{_AWS_SUFFIX}/foundation-models"
    )


def _bedrock(kwargs: Mapping[str, str]) -> httpx.Request:
    return _bearer_get(_bedrock_models_url(kwargs), kwargs)


#: The result of each error class of a login step, in order: the first class
#: that the error, or an error in the chain of errors that it wraps, is an
#: instance of.
_LoginResults = tuple[tuple[type[BaseException], AccessResult], ...]


def _login_failed(platform: str, results: _LoginResults, exc: Exception) -> _NoRequest:
    """The failure of the login step of ``platform`` with ``exc``, from
    ``results``, and ``other`` where no class matches. The log holds the type
    and the message of ``exc``."""
    chain: list[BaseException] = []
    link: BaseException | None = exc
    while link is not None and link not in chain:
        chain.append(link)
        link = link.__cause__
    result: AccessResult = next(
        (
            found
            for kind, found in results
            if any(isinstance(each, kind) for each in chain)
        ),
        "other",
    )
    logger.warning(
        "the %s login of the access test failed: %s: %s",
        platform,
        type(exc).__name__,
        exc,
    )
    return _NoRequest(result)


def _google_token() -> str:
    """A token from Google's Application Default Credentials, after one
    refresh. It blocks, so the caller runs it in a thread. Each failure raises
    :class:`_NoRequest` with its result."""
    try:
        import google.auth
        from google.auth import exceptions
        from google.auth.transport import requests as transport
    except ImportError as exc:
        logger.warning("the Google login library did not load: %s", exc)
        raise _NoRequest("no_library") from exc
    # The transport wraps each ``requests`` error, a timeout too, in a
    # ``TransportError``, and the credentials of the metadata server wrap that
    # in a ``RefreshError``. So the transport rows come before the refresh
    # row. A file that the chain cannot open is an ``OSError``.
    results: _LoginResults = (
        (transport.requests.exceptions.Timeout, "timeout"),
        (exceptions.DefaultCredentialsError, "no_login"),
        (exceptions.TransportError, "no_network"),
        (exceptions.RefreshError, "login_refused"),
        (OSError, "no_login"),
    )
    session = transport.Request()
    try:
        credentials, _ = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
        # Each step of the refresh waits at most the bound of the test.
        credentials.refresh(
            lambda *args, **kwargs: session(
                *args, **{**kwargs, "timeout": ACCESS_TIMEOUT_SECONDS}
            )
        )
    except (exceptions.GoogleAuthError, OSError, ValueError) as exc:
        raise _login_failed("Google", results, exc) from exc
    return str(credentials.token)


async def _vertex(kwargs: Mapping[str, str]) -> httpx.Request:
    # ``credential_kwargs`` holds the project to ``VERTEX_PROJECT`` and the
    # location to ``REGION``, so neither can change the host or the path.
    # litellm's own rule gives the host, so the test reaches the host that a
    # run reaches: ``global``, a multi-region location and a region each have
    # their own. litellm refuses a location that ``REGION`` admits but that
    # does not start with a letter, as a run does, and no login runs.
    project = kwargs["vertex_project"]
    location = kwargs["vertex_location"]
    try:
        host = get_vertex_base_url(location)
    except ValueError as exc:
        logger.warning("litellm refused the Vertex location: %s", exc)
        raise _NoRequest("not_found") from exc
    token = await asyncio.to_thread(_google_token)
    return httpx.Request(
        "GET",
        f"{host}/v1/projects/{project}/locations/{location}/models",
        params={"pageSize": "1"},
        headers={"Authorization": f"Bearer {token}"},
    )


def _aws_headers(url: str, region: str) -> dict[str, str]:
    """The SigV4 headers of a GET of ``url`` in ``region``, signed with the
    credentials of the standard AWS chain: an attached role, ``AWS_PROFILE``
    or SSO. It blocks, so the caller runs it in a thread. A region that the
    endpoint data of botocore does not name for Bedrock in a partition whose
    hosts end in :data:`_AWS_SUFFIX` is ``not_found``, and no request leaves.
    Each failure raises :class:`_NoRequest` with its result."""
    try:
        import botocore.session
        from botocore import exceptions
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.config import Config
    except ImportError as exc:
        logger.warning("the AWS login library did not load: %s", exc)
        raise _NoRequest("no_library") from exc
    results: _LoginResults = (
        (exceptions.NoCredentialsError, "no_login"),
        (exceptions.PartialCredentialsError, "no_login"),
        (exceptions.ProfileNotFound, "no_login"),
        (exceptions.SSOError, "login_refused"),
        (exceptions.TokenRetrievalError, "login_refused"),
        (exceptions.CredentialRetrievalError, "login_refused"),
        (exceptions.ClientError, "login_refused"),
        (exceptions.ConnectTimeoutError, "timeout"),
        (exceptions.ReadTimeoutError, "timeout"),
        (exceptions.EndpointConnectionError, "no_network"),
        (exceptions.HTTPClientError, "no_network"),
    )
    try:
        session = botocore.session.Session()
        session.set_default_client_config(
            Config(
                connect_timeout=ACCESS_TIMEOUT_SECONDS,
                read_timeout=ACCESS_TIMEOUT_SECONDS,
                retries={"total_max_attempts": 1},
            )
        )
        partitions = session.get_component("data_loader").load_data("endpoints")
        known = {
            name
            for partition in partitions["partitions"]
            if partition["dnsSuffix"] == _AWS_SUFFIX
            for name in session.get_available_regions("bedrock", partition["partition"])
        }
        if region not in known:
            logger.warning("botocore names no Bedrock endpoint in %r", region)
            raise _NoRequest("not_found")
        credentials = session.get_credentials()
        if credentials is None:
            raise exceptions.NoCredentialsError()
        request = AWSRequest(method="GET", url=url)
        SigV4Auth(credentials.get_frozen_credentials(), "bedrock", region).add_auth(
            request
        )
    except (exceptions.BotoCoreError, exceptions.ClientError) as exc:
        raise _login_failed("AWS", results, exc) from exc
    return dict(request.headers.items())


async def _bedrock_iam(kwargs: Mapping[str, str]) -> httpx.Request:
    url = _bedrock_models_url(kwargs)
    headers = await asyncio.to_thread(_aws_headers, url, kwargs["aws_region_name"])
    return httpx.Request("GET", url, headers=headers)


#: The access call of each credential mode of each vendor that has a test. The
#: comment of each entry names the vendor's page that states the call.
ACCESS_CALLS: dict[VendorName, Mapping[CredentialMode, AccessCall]] = {
    # https://cloud.google.com/vertex-ai/docs/reference/rest/v1/projects.locations.models/list
    "vertex": {CredentialMode.IAM: _vertex},
    # https://platform.claude.com/docs/en/api/models/list
    "anthropic": {CredentialMode.API_KEY: _at_once(_anthropic)},
    # https://platform.openai.com/docs/api-reference/models/list
    "openai": {CredentialMode.API_KEY: _bearer("https://api.openai.com/v1/models")},
    # https://docs.aws.amazon.com/bedrock/latest/APIReference/API_ListFoundationModels.html
    # and, for the key, https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys-use.html
    "bedrock": {
        CredentialMode.API_KEY: _at_once(_bedrock),
        CredentialMode.IAM: _bedrock_iam,
    },
    # https://ai.google.dev/api/models#method:-models.list
    "gemini": {CredentialMode.API_KEY: _at_once(_gemini)},
    # https://openrouter.ai/docs/api-reference/api-keys/get-current-key
    "openrouter": {CredentialMode.API_KEY: _bearer("https://openrouter.ai/api/v1/key")},
}


async def check_access(
    vendor: VendorName,
    env: Mapping[str, str],
    mode: CredentialMode | None,
    client: httpx.AsyncClient,
) -> AccessResult:
    """Send the access call of ``vendor`` through ``client``, with the
    credentials of ``env`` in the saved credential ``mode``, or ``None`` where
    the saved settings declare no mode for the vendor."""
    if mode is None:
        return "not_saved"
    call = ACCESS_CALLS[vendor].get(mode)
    if call is None:
        return "not_available"
    try:
        kwargs = vendor_for(vendor).credential_kwargs(env, mode)
    except ProviderAuthError:
        return "not_saved"
    refusal = live_call_refusal(f"the access test of {vendor}")
    if refusal is not None:
        logger.warning("%s", refusal)
        return "offline"
    try:
        async with asyncio.timeout(ACCESS_TIMEOUT_SECONDS):
            response = await client.send(await call(kwargs), stream=True)
    except _NoRequest as exc:
        return exc.result
    except (httpx.TimeoutException, TimeoutError):
        logger.warning("the access test of %s timed out", vendor)
        return "timeout"
    except httpx.NetworkError as exc:
        logger.warning("the access test of %s failed: %s", vendor, type(exc).__name__)
        return "no_network"
    except httpx.HTTPError as exc:
        logger.warning("the access test of %s failed: %s", vendor, type(exc).__name__)
        return "other"
    await response.aclose()
    status = response.status_code
    if response.is_success:
        return "works"
    logger.warning("the access test of %s got the status %d", vendor, status)
    return _REFUSALS[mode].get(status, "other")
