"""The connect limit of a model call: a bound on the connect phase alone.

``timeout_ms`` in ``config/resilience.toml`` bounds each phase of one HTTP
request, and the connect phase is one of them. A server with no route to the
vendor then waits the full answer limit for a connection, and the failure
reads as a slow model. :data:`CONNECT_TIMEOUT_SECONDS` bounds the connect
phase, so a network that cannot connect fails in seconds, and
:func:`katra.retry.classify` names that failure ``network``.

The limit is a constant and not a configuration value. A connect phase is a
TCP and TLS handshake with the vendor's endpoint, or with a proxy in front of
it. It does not grow with the size of a request or with the speed of a
model, so no deployment needs another value. A connect phase longer than 10
seconds means that the network or the proxy does not work.

The limit reaches the transport on two paths, because the pinned litellm keeps
an ``httpx.Timeout`` only for the providers that
``litellm.utils.supports_httpx_timeout`` names, and reduces it to one number
for each other provider:

* :func:`request_timeout` is the ``timeout`` of each translator. Where litellm
  keeps it, its connect phase reaches the transport.
* :func:`connect_bounding_client_class` gives litellm a client for each other
  call. A hook of that client sets the connect phase of each request.

The limit does not reach the token fetch of a Vertex AI call. litellm gets the
token through ``google.auth``, which opens its own connection, and takes no
timeout from the service.
"""

from __future__ import annotations

from typing import Any

import httpx

#: The longest wait for a connection to a model endpoint, in seconds.
CONNECT_TIMEOUT_SECONDS = 10.0


def request_timeout(seconds: float) -> httpx.Timeout:
    """The timeout of one model request: ``seconds`` for each phase, and the
    connect limit for the connect phase. A request limit below the connect
    limit bounds the connect phase too."""
    return httpx.Timeout(seconds, connect=min(seconds, CONNECT_TIMEOUT_SECONDS))


async def _bound_connect(request: httpx.Request) -> None:
    """Set the connect phase of ``request`` to the connect limit, or to its
    own limit where that is shorter."""
    phases = request.extensions.get("timeout", {})
    stated = phases.get("connect")
    bound = (
        CONNECT_TIMEOUT_SECONDS
        if stated is None
        else min(stated, CONNECT_TIMEOUT_SECONDS)
    )
    request.extensions["timeout"] = {**phases, "connect": bound}


def _keeps_the_timeout(model: str) -> bool:
    """Whether the pinned litellm gives the ``httpx.Timeout`` of a call to
    ``model`` to the transport unchanged."""
    from litellm import get_llm_provider
    from litellm.utils import supports_httpx_timeout

    return supports_httpx_timeout(get_llm_provider(model)[1])


def connect_bounding_client_class(client_cls: type) -> type:
    """A ``LiteLLMClient`` subclass that bounds the connect phase of each call.

    Where litellm drops the connect phase of :func:`request_timeout`, each
    call gets its own litellm client, with the call's timeout and a hook that
    bounds the connect phase of each request, and the call closes the client at
    its end. A call that names its
    own client keeps that client.
    """
    from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

    class ConnectBoundingClient(client_cls):
        """One tier's client, which bounds the connect phase of each call."""

        async def acompletion(
            self, model: Any, messages: Any, tools: Any, **kwargs: Any
        ) -> Any:
            if "client" in kwargs or _keeps_the_timeout(model):
                return await super().acompletion(model, messages, tools, **kwargs)
            # The call's own timeout, for each provider that sends a request
            # with no timeout of its own, where ``None`` means no limit.
            client = AsyncHTTPHandler(
                timeout=kwargs.get("timeout"),
                event_hooks={"request": [_bound_connect]},
            )
            try:
                return await super().acompletion(
                    model, messages, tools, client=client, **kwargs
                )
            finally:
                await client.close()

    return ConnectBoundingClient
