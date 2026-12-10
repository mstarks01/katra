"""The access test of each vendor: one request that runs no model (#2680).

:data:`ACCESS_CALLS` holds the call of each vendor that checks an API key and
sends no prompt: a list of models, or the facts of the key. A vendor whose row
allows no API key has no entry, because its request needs a token from the
platform identity, and this service gets no such token itself.

:func:`check_access` sends the call with the saved credentials and gives one
:data:`AccessResult`. It never reads the body of the answer, and it logs the
status code or the type of the error, never a key.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import Literal

import httpx

from katra.offline import live_call_refusal
from katra.vendors import CredentialMode, ProviderAuthError, VendorName, vendor_for

logger = logging.getLogger(__name__)

#: Each result of an access test: the vendor answered, refused the key, could
#: not be reached, did not answer in time, or answered with another status;
#: offline mode or a retired setting refused the call; the vendor or its saved credential mode has
#: no access call; the saved settings hold no credentials for it; or the saved
#: settings did not load.
AccessResult = Literal[
    "works",
    "refused_key",
    "no_network",
    "timeout",
    "other",
    "offline",
    "not_available",
    "not_saved",
    "not_loaded",
]

#: The longest wait for the answer of an access test, in seconds: the bound of
#: each network step and of the whole request.
ACCESS_TIMEOUT_SECONDS = 5.0

#: The status codes that refuse a key.
_REFUSED = frozenset({401, 403})


#: The request of an access call, from the credential kwargs of the API key
#: mode (:meth:`~katra.vendors.Vendor.credential_kwargs`).
AccessCall = Callable[[Mapping[str, str]], httpx.Request]


def _bearer_get(url: str, kwargs: Mapping[str, str]) -> httpx.Request:
    return httpx.Request(
        "GET", url, headers={"Authorization": f"Bearer {kwargs['api_key']}"}
    )


def _bearer(url: str) -> AccessCall:
    return lambda kwargs: _bearer_get(url, kwargs)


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


def _bedrock(kwargs: Mapping[str, str]) -> httpx.Request:
    # ``credential_kwargs`` holds the region to ``REGION``, so it cannot
    # change the host.
    region = kwargs["aws_region_name"]
    return _bearer_get(
        f"https://bedrock.{region}.amazonaws.com/foundation-models", kwargs
    )


#: The access call of each vendor, and ``None`` for a vendor whose row allows
#: no API key. The comment of each entry names the vendor's page that states
#: the call.
ACCESS_CALLS: dict[VendorName, AccessCall | None] = {
    "vertex": None,
    # https://platform.claude.com/docs/en/api/models/list
    "anthropic": _anthropic,
    # https://platform.openai.com/docs/api-reference/models/list
    "openai": _bearer("https://api.openai.com/v1/models"),
    # https://docs.aws.amazon.com/bedrock/latest/APIReference/API_ListFoundationModels.html
    # and, for the key, https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys-use.html
    "bedrock": _bedrock,
    # https://ai.google.dev/api/models#method:-models.list
    "gemini": _gemini,
    # https://openrouter.ai/docs/api-reference/api-keys/get-current-key
    "openrouter": _bearer("https://openrouter.ai/api/v1/key"),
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
    call = ACCESS_CALLS[vendor]
    if call is None or mode == CredentialMode.IAM:
        return "not_available"
    if mode is None:
        return "not_saved"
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
            response = await client.send(call(kwargs), stream=True)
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
    return "refused_key" if status in _REFUSED else "other"
