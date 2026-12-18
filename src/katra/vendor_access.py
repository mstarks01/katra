"""The access test of each vendor: requests that run no model (#2680, #2792).

:data:`ACCESS_CALLS` holds, for each vendor, the call of each credential mode
that has a test: the access request, and the login step that puts the saved
credentials on each request. :data:`MODEL_CALLS` holds, for each vendor, the
request that asks the vendor for one selected model. No request sends a prompt
to a model: an access request lists models or reads the facts of the key, and
a model request reads the facts of one model or counts the tokens of one word.
An ``api_key`` call reads the saved key. An ``iam`` call gets its
credentials from the login chain of the platform: Google's Application
Default Credentials for Vertex AI, and the standard AWS chain for Amazon
Bedrock. The service gets these credentials only in this test, which an
administrator starts.

:func:`check_access` sends the requests with the saved credentials and gives
one :class:`AccessOutcome`. It reads the body of an answer only where a
:class:`ModelCall` names a reader, and that reader reads one named field. It
logs the status code or the type of the error. For a login error it logs the
message that the login library writes, which can name an account, an ARN, an
account ID or a credential path, so it goes only to the server log, never to
the page.

The deadline of a test stops the wait for a login step, not its thread. Each
network step of the step has the same bound: the Google refresh through its
transport, and each AWS client of the chain through the default client
configuration of the session. A ``credential_process`` of an AWS profile has
no bound.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

import httpx
from litellm.llms.vertex_ai.common_utils import get_vertex_base_url

from katra.offline import live_call_refusal
from katra.vendors import (
    AmbientCredentialError,
    CredentialMode,
    ProviderAuthError,
    SourceVendor,
    VendorName,
    vendor_for,
)

logger = logging.getLogger(__name__)

#: Each result of an access test: the vendor answered, did not accept the
#: key, accepted the key but gave it no access, could not be reached, did not
#: answer in time, or answered with another status; the vendor does not serve
#: a selected model; offline mode or a retired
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
    "model_not_served",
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
#: each network step and of the whole test, which sends its requests at the
#: same time.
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


@dataclass(frozen=True)
class AccessOutcome:
    """The result of an access test, and the selected model whose request
    gave it, or ``None`` where no model request gave it."""

    result: AccessResult
    model: str | None


class _NoRequest(Exception):
    """The call stopped before its request, with ``result``: its login step
    failed, or the host rule refused the saved place."""

    def __init__(self, result: AccessResult) -> None:
        super().__init__(result)
        self.result: AccessResult = result


#: The credential kwargs of a mode (:meth:`~katra.vendors.Vendor.credential_kwargs`).
_Kwargs = Mapping[str, str]

#: The login step of a credential mode: it puts the saved credentials on each
#: request. It raises :class:`_NoRequest` where it fails.
_Sign = Callable[[_Kwargs, Sequence[httpx.Request]], Awaitable[None]]


@dataclass(frozen=True)
class AccessCall:
    """The access call of one credential mode of a vendor: the request that
    runs no model, and the login step of the mode. ``request`` raises
    :class:`_NoRequest` where the host rule refuses the saved place."""

    request: Callable[[_Kwargs], httpx.Request]
    sign: _Sign


@dataclass(frozen=True)
class ModelCall:
    """The request that asks a vendor for one selected model and runs no
    model, and the reader of the body of a success. ``request`` gives ``None``
    where the vendor has no model check for the model, and ``serves`` is
    ``None`` where a success alone says that the vendor serves the model.
    ``request`` and ``serves`` raise ``ValueError`` where they cannot read the
    model or the body."""

    request: Callable[[_Kwargs, str], httpx.Request | None]
    serves: Callable[[bytes], bool] | None


def _key_header(name: str, prefix: str = "") -> _Sign:
    """The login step that puts the saved key in the header ``name``."""

    async def sign(kwargs: _Kwargs, requests: Sequence[httpx.Request]) -> None:
        for request in requests:
            request.headers[name] = f"{prefix}{kwargs['api_key']}"

    return sign


_bearer = _key_header("Authorization", "Bearer ")


def _segment(text: str) -> str:
    """``text`` as one segment of a URL path. Each character that is not
    safe in a segment, the ``/`` too, is quoted."""
    if text in {"", ".", ".."}:
        raise ValueError("the model does not give a segment of a URL path")
    return quote(text, safe="")


def _get(url: str, headers: Mapping[str, str] | None = None) -> httpx.Request:
    return httpx.Request("GET", url, headers=headers)


#: The version header of each request to Anthropic's API.
_ANTHROPIC_VERSION = {"anthropic-version": "2023-06-01"}

#: Each ``lifecycle`` of a model that Anthropic's Models API names.
AnthropicLifecycle = Literal["active", "deprecated", "retired"]

#: Whether Anthropic serves a model in each ``lifecycle``. A deprecated model
#: still answers an organization that used it before.
_ANTHROPIC_SERVES: dict[AnthropicLifecycle, bool] = {
    "active": True,
    "deprecated": True,
    "retired": False,
}


def _anthropic_serves(body: bytes) -> bool:
    """Whether Anthropic serves the model of ``body``, from its ``lifecycle``
    and no other field. A body with no ``lifecycle``, or with a value that
    :data:`AnthropicLifecycle` does not name, raises ``ValueError``."""
    try:
        lifecycle: Any = json.loads(body)["lifecycle"]
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("the answer holds no lifecycle") from exc
    served = next(
        (serves for name, serves in _ANTHROPIC_SERVES.items() if name == lifecycle),
        None,
    )
    if served is None:
        raise ValueError(f"the answer names the unknown lifecycle {lifecycle!r:.40}")
    return served


#: The DNS suffix of each Bedrock host that the access test builds.
_AWS_SUFFIX = "amazonaws.com"


def _bedrock_url(kwargs: _Kwargs, path: str) -> str:
    """The URL of ``path`` on the Bedrock host of the saved region.
    ``credential_kwargs`` holds the region to ``REGION``, so it cannot change
    the host."""
    return f"https://bedrock.{kwargs['aws_region_name']}.{_AWS_SUFFIX}/{path}"


def _bedrock(kwargs: _Kwargs) -> httpx.Request:
    return _get(_bedrock_url(kwargs, "foundation-models"))


def _bedrock_model(kwargs: _Kwargs, model: str) -> httpx.Request:
    """GetInferenceProfile for a model ID with a scope segment, such as
    ``us.anthropic.…``, and GetFoundationModel for each other ID."""
    kind = (
        "inference-profiles"
        if vendor_for("bedrock").scope_of(model) is not None
        else "foundation-models"
    )
    return _get(_bedrock_url(kwargs, f"{kind}/{_segment(model)}"))


def _openrouter_model(kwargs: _Kwargs, model: str) -> httpx.Request:
    """The endpoints of the model ``author/slug``."""
    author, _, slug = model.partition("/")
    return _get(
        "https://openrouter.ai/api/v1/models"
        f"/{_segment(author)}/{_segment(slug)}/endpoints"
    )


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


def _vertex_place(kwargs: _Kwargs) -> str:
    """The URL of the saved project and location on the Vertex AI host of the
    location."""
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
    return f"{host}/v1/projects/{project}/locations/{location}"


def _vertex(kwargs: _Kwargs) -> httpx.Request:
    return httpx.Request(
        "GET", f"{_vertex_place(kwargs)}/models", params={"pageSize": "1"}
    )


def _gemini_count(model: str) -> tuple[str, dict[str, Any]]:
    # https://docs.cloud.google.com/vertex-ai/generative-ai/docs/reference/rest/v1/projects.locations.publishers.models/countTokens
    return f"google/models/{_segment(model)}:countTokens", {
        "contents": [{"role": "user", "parts": [{"text": "hi"}]}]
    }


@dataclass(frozen=True)
class _NoModelCheck:
    """A publisher of Vertex AI whose models get no model check, and why."""

    reason: str


#: The token count of each publisher that the Vertex AI row serves, keyed by
#: the source vendor that the model ID names: the path after ``publishers/``
#: and the body, or the reason why the publisher has no model check. A count
#: runs no model. Google does not document a charge for it. The global
#: ``publishers.models.get`` call is not the check, because it answers ``200``
#: for a model that Vertex AI no longer serves.
_VERTEX_COUNTS: dict[
    SourceVendor, Callable[[str], tuple[str, dict[str, Any]]] | _NoModelCheck
] = {
    "google": _gemini_count,
    # https://docs.cloud.google.com/vertex-ai/generative-ai/docs/partner-models/claude/count-tokens
    "anthropic": _NoModelCheck(
        "the Claude token count names no model in its URL, so its 404 does not"
        " show that one model is not served"
    ),
}


def _vertex_model(kwargs: _Kwargs, model: str) -> httpx.Request | None:
    """The token count of one word with ``model`` at the saved location, or
    ``None`` where the publisher of ``model`` has no model check."""
    publisher = vendor_for("vertex").source_vendor_of(model)
    count = None if publisher is None else _VERTEX_COUNTS.get(publisher)
    if count is None:
        raise ValueError("the model names no publisher that Vertex AI serves")
    if isinstance(count, _NoModelCheck):
        logger.info("the access test asks Vertex AI for no model: %s", count.reason)
        return None
    path, body = count(model)
    return httpx.Request(
        "POST", f"{_vertex_place(kwargs)}/publishers/{path}", json=body
    )


async def _google_sign(kwargs: _Kwargs, requests: Sequence[httpx.Request]) -> None:
    token = await asyncio.to_thread(_google_token)
    for request in requests:
        request.headers["Authorization"] = f"Bearer {token}"


def _aws_sign_all(requests: Sequence[httpx.Request], region: str) -> None:
    """Put the SigV4 headers of each GET of ``requests`` in ``region`` on it,
    signed with the credentials of the standard AWS chain: an attached role,
    ``AWS_PROFILE`` or SSO. It blocks, so the caller runs it in a thread. A region that the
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
        signer = SigV4Auth(credentials.get_frozen_credentials(), "bedrock", region)
        signed = []
        for request in requests:
            aws_request = AWSRequest(method=request.method, url=str(request.url))
            signer.add_auth(aws_request)
            signed.append(aws_request.headers.items())
    except (exceptions.BotoCoreError, exceptions.ClientError) as exc:
        raise _login_failed("AWS", results, exc) from exc
    for request, headers in zip(requests, signed, strict=True):
        request.headers.update(headers)


async def _aws_sign(kwargs: _Kwargs, requests: Sequence[httpx.Request]) -> None:
    await asyncio.to_thread(_aws_sign_all, requests, kwargs["aws_region_name"])


#: The access call of each credential mode of each vendor that has a test. The
#: comment of each entry names the vendor's page that states the request.
ACCESS_CALLS: dict[VendorName, Mapping[CredentialMode, AccessCall]] = {
    # https://cloud.google.com/vertex-ai/docs/reference/rest/v1/projects.locations.models/list
    "vertex": {CredentialMode.IAM: AccessCall(_vertex, _google_sign)},
    # https://platform.claude.com/docs/en/api/models/list
    "anthropic": {
        CredentialMode.API_KEY: AccessCall(
            lambda kwargs: _get(
                "https://api.anthropic.com/v1/models", _ANTHROPIC_VERSION
            ),
            _key_header("x-api-key"),
        )
    },
    # https://platform.openai.com/docs/api-reference/models/list
    "openai": {
        CredentialMode.API_KEY: AccessCall(
            lambda kwargs: _get("https://api.openai.com/v1/models"), _bearer
        )
    },
    # https://docs.aws.amazon.com/bedrock/latest/APIReference/API_ListFoundationModels.html
    # and, for the key, https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys-use.html
    "bedrock": {
        CredentialMode.API_KEY: AccessCall(_bedrock, _bearer),
        CredentialMode.IAM: AccessCall(_bedrock, _aws_sign),
    },
    # https://ai.google.dev/api/models#method:-models.list
    # The header carries the key, so no URL holds it.
    "gemini": {
        CredentialMode.API_KEY: AccessCall(
            lambda kwargs: _get(
                "https://generativelanguage.googleapis.com/v1beta/models"
            ),
            _key_header("x-goog-api-key"),
        )
    },
    # https://openrouter.ai/docs/api-reference/api-keys/get-current-key
    "openrouter": {
        CredentialMode.API_KEY: AccessCall(
            lambda kwargs: _get("https://openrouter.ai/api/v1/key"), _bearer
        )
    },
}

#: The request of each vendor that asks for one selected model and runs no
#: model. The login step of the saved mode signs it. The comment of each entry
#: names the vendor's page that states the request.
MODEL_CALLS: dict[VendorName, ModelCall] = {
    # The token count of the model at the saved location; see _VERTEX_COUNTS.
    "vertex": ModelCall(_vertex_model, serves=None),
    # https://platform.claude.com/docs/en/api/models/retrieve
    # A retired model stays in the list, with the ``lifecycle`` "retired".
    "anthropic": ModelCall(
        lambda kwargs, model: _get(
            f"https://api.anthropic.com/v1/models/{_segment(model)}",
            _ANTHROPIC_VERSION,
        ),
        serves=_anthropic_serves,
    ),
    # https://platform.openai.com/docs/api-reference/models/retrieve
    "openai": ModelCall(
        lambda kwargs, model: _get(
            f"https://api.openai.com/v1/models/{_segment(model)}"
        ),
        serves=None,
    ),
    # https://docs.aws.amazon.com/bedrock/latest/APIReference/API_GetFoundationModel.html
    # and https://docs.aws.amazon.com/bedrock/latest/APIReference/API_GetInferenceProfile.html
    "bedrock": ModelCall(_bedrock_model, serves=None),
    # https://ai.google.dev/api/models#method:-models.get
    "gemini": ModelCall(
        lambda kwargs, model: _get(
            f"https://generativelanguage.googleapis.com/v1beta/models/{_segment(model)}"
        ),
        serves=None,
    ),
    # https://openrouter.ai/docs/api/api-reference/endpoints/list-all-endpoints-for-a-model
    "openrouter": ModelCall(_openrouter_model, serves=None),
}

#: The longest body of a success that a :class:`ModelCall` reader reads, in
#: bytes. A longer body is ``other``.
_MAX_BODY_BYTES = 65_536

#: What a request gave: its status and the body that the test read, or the
#: result of an error that stopped it.
_Answer = tuple[int, bytes] | AccessResult


async def _send(
    client: httpx.AsyncClient, vendor: VendorName, request: httpx.Request, read: bool
) -> _Answer:
    """Send ``request`` and read its body where ``read`` and the vendor
    answered with a success, up to one byte more than :data:`_MAX_BODY_BYTES`."""
    try:
        response = await client.send(request, stream=True)
        try:
            body = b""
            if read and response.is_success:
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > _MAX_BODY_BYTES:
                        break
        finally:
            await response.aclose()
    except httpx.TimeoutException:
        logger.warning("the access test of %s timed out", vendor)
        return "timeout"
    except httpx.NetworkError as exc:
        logger.warning("the access test of %s failed: %s", vendor, type(exc).__name__)
        return "no_network"
    except httpx.HTTPError as exc:
        logger.warning("the access test of %s failed: %s", vendor, type(exc).__name__)
        return "other"
    return response.status_code, body


def _status_result(
    vendor: VendorName, mode: CredentialMode, status: int
) -> AccessResult:
    if httpx.codes.is_success(status):
        return "works"
    logger.warning("the access test of %s got the status %d", vendor, status)
    return _REFUSALS[mode].get(status, "other")


def _model_result(
    vendor: VendorName, mode: CredentialMode, model: str, answer: _Answer
) -> AccessResult:
    """The result of the request for ``model``: ``model_not_served`` for a
    ``404``, or for a success whose body says that the vendor does not serve
    the model."""
    if isinstance(answer, str):
        return answer
    status, body = answer
    if status == httpx.codes.NOT_FOUND:
        logger.warning("%s does not serve the model %r", vendor, model)
        return "model_not_served"
    serves = MODEL_CALLS[vendor].serves
    if not httpx.codes.is_success(status) or serves is None:
        return _status_result(vendor, mode, status)
    try:
        if len(body) > _MAX_BODY_BYTES:
            raise ValueError("the answer is longer than the test reads")
        served = serves(body)
    except ValueError as exc:
        logger.warning("the answer of %s for the model %r: %s", vendor, model, exc)
        return "other"
    if served:
        return "works"
    logger.warning("%s does not serve the model %r", vendor, model)
    return "model_not_served"


async def check_access(
    vendor: VendorName,
    env: Mapping[str, str],
    mode: CredentialMode | None,
    client: httpx.AsyncClient,
    *,
    models: Sequence[str],
) -> AccessOutcome:
    """Send the access call of ``vendor`` and a request for each of
    ``models`` that the vendor has a model check for, through ``client``,
    with the credentials of ``env`` in the saved credential ``mode``, or
    ``None`` where the saved settings declare no mode for the vendor. The result of the access request comes first, then
    the first model, in the order of ``models``, that has a result other than
    ``works``."""
    if mode is None:
        return AccessOutcome("not_saved", None)
    call = ACCESS_CALLS[vendor].get(mode)
    if call is None:
        return AccessOutcome("not_available", None)
    try:
        kwargs = vendor_for(vendor).credential_kwargs(env, mode)
    except AmbientCredentialError as exc:
        logger.warning("the access test of %s sends no request: %s", vendor, exc)
        return AccessOutcome("offline", None)
    except ProviderAuthError:
        return AccessOutcome("not_saved", None)
    refusal = live_call_refusal(f"the access test of {vendor}")
    if refusal is not None:
        logger.warning("%s", refusal)
        return AccessOutcome("offline", None)
    try:
        access = call.request(kwargs)
    except _NoRequest as exc:
        return AccessOutcome(exc.result, None)
    checked: list[str] = []
    asked: list[httpx.Request] = []
    for model in models:
        try:
            vendor_for(vendor).validate_model(model, "the selected model")
            request = MODEL_CALLS[vendor].request(kwargs, model)
        except ValueError as exc:
            logger.warning(
                "the access test of %s cannot ask for a model: %s", vendor, exc
            )
            return AccessOutcome("other", model)
        if request is not None:
            checked.append(model)
            asked.append(request)
    read = MODEL_CALLS[vendor].serves is not None
    try:
        async with asyncio.timeout(ACCESS_TIMEOUT_SECONDS):
            await call.sign(kwargs, [access, *asked])
            first, *answers = await asyncio.gather(
                _send(client, vendor, access, read=False),
                *(_send(client, vendor, request, read=read) for request in asked),
            )
    except _NoRequest as exc:
        return AccessOutcome(exc.result, None)
    except TimeoutError:
        logger.warning("the access test of %s timed out", vendor)
        return AccessOutcome("timeout", None)
    result = first if isinstance(first, str) else _status_result(vendor, mode, first[0])
    if result != "works":
        return AccessOutcome(result, None)
    for model, answer in zip(checked, answers, strict=True):
        result = _model_result(vendor, mode, model, answer)
        if result != "works":
            return AccessOutcome(result, model)
    return AccessOutcome("works", None)
