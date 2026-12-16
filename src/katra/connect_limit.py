"""The connect limit of a model call: a bound on the connect phase alone.

``timeout_ms`` in ``config/resilience.toml`` bounds each phase of one HTTP
request, and the connect phase is one of them. A server with no route to the
vendor then waits the full answer limit for a connection, and the failure
reads as a slow model. :data:`CONNECT_TIMEOUT_SECONDS` bounds the connect
phase, so a network that cannot connect fails in seconds, and
:func:`katra.retry.classify` names that failure ``network``.

The limit is a constant and not a configuration value. A connect phase is a
name lookup and a TCP and TLS handshake with the vendor's endpoint, or with a
proxy in front of it. It does not grow with the size of a request or with the
speed of a model, so no deployment needs another value. A connect phase longer
than 10 seconds means that the network or the proxy does not work.

The limit sets two phases of an ``httpx`` timeout: ``connect``, and ``pool``,
which is the wait for a free place in the pool. The aiohttp transport of
litellm reads ``connect`` as the bound of the handshake with one address, and
``pool`` as the bound of the whole connect, with the name lookup and each
address. The ``httpx`` transport reads ``connect`` as the bound of the
handshake, with the name lookup.

The limit reaches the transport on two paths, because the pinned litellm keeps
an ``httpx.Timeout`` only for the providers that
``litellm.utils.supports_httpx_timeout`` names, and reduces it to one number
for each other provider:

* :func:`request_timeout` is the ``timeout`` of each translator. Where litellm
  keeps it, its connect phase reaches the transport.
* :func:`connect_bounding_client_class` gives litellm a client for each other
  call. A hook of that client sets the connect phase of each request.

That client of each call also takes the hooks of
:func:`katra.call_metrics.watched_hooks`, so the log line of the call holds the
time of the first response byte. A call where litellm keeps the
``httpx.Timeout`` names no client of its own: litellm reaches the OpenAI SDK
client or its own kept client, which it builds from the credential. The log
line of such a call holds the total time alone.

The limit does not reach the token fetch of a Vertex AI call. litellm gets the
token through ``google.auth``, which opens its own connection, and takes no
timeout from the service.
"""

from __future__ import annotations

from typing import Any

import httpx

from katra.call_metrics import watched_hooks

#: The longest wait for a connection to a model endpoint, in seconds.
CONNECT_TIMEOUT_SECONDS = 10.0


def request_timeout(seconds: float) -> httpx.Timeout:
    """The timeout of one model request: ``seconds`` for each phase, and the
    connect limit for the connect phase and the pool. A request limit below the
    connect limit bounds those two phases too."""
    bound = min(seconds, CONNECT_TIMEOUT_SECONDS)
    return httpx.Timeout(seconds, connect=bound, pool=bound)


async def _bound_connect(request: httpx.Request) -> None:
    """Set the connect phase and the pool of ``request`` to the connect limit,
    or to the request's own limit where that is shorter. An ``httpx`` timeout
    of ``None`` has no limit, so the connect limit stands there."""
    phases = request.extensions.get("timeout", {})
    request.extensions["timeout"] = {
        **phases,
        **{
            phase: CONNECT_TIMEOUT_SECONDS
            if phases.get(phase) is None
            else min(phases[phase], CONNECT_TIMEOUT_SECONDS)
            for phase in ("connect", "pool")
        },
    }


def _keeps_the_timeout(model: str) -> bool:
    """Whether the pinned litellm gives the ``httpx.Timeout`` of a call to
    ``model`` to the transport unchanged."""
    from litellm import get_llm_provider
    from litellm.utils import supports_httpx_timeout

    return supports_httpx_timeout(get_llm_provider(model)[1])


def connect_bounding_client_class(client_cls: type) -> type:
    """A ``LiteLLMClient`` subclass that bounds the connect phase of each call.

    Where litellm drops the connect phase of :func:`request_timeout`, each
    call gets its own litellm client, with the call's timeout and the hooks of
    ``event_hooks_for``. The call closes the client at its end. A call that
    names its own client keeps that client: ``tests.factories.inject_transport``
    names one for its mock transport, with the hooks of
    ``event_hooks_for``.
    """
    from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

    class ConnectBoundingClient(client_cls):
        """One tier's client, which bounds the connect phase of each call."""

        def event_hooks_for(self, model: Any) -> dict[str, list] | None:
            """The event hooks of the own client of a call to ``model``: the
            connect bound and the timing hooks. ``None`` where litellm keeps
            the ``httpx.Timeout``, because the call then names no client."""
            if _keeps_the_timeout(model):
                return None
            timing = watched_hooks()
            return {**timing, "request": [_bound_connect, *timing["request"]]}

        async def acompletion(
            self, model: Any, messages: Any, tools: Any, **kwargs: Any
        ) -> Any:
            hooks = None if "client" in kwargs else self.event_hooks_for(model)
            if hooks is None:
                return await super().acompletion(model, messages, tools, **kwargs)
            # The call's own timeout, for each provider that sends a request
            # with no timeout of its own. A handler with no timeout sends that
            # request with no limit.
            client = AsyncHTTPHandler(timeout=kwargs.get("timeout"), event_hooks=hooks)
            try:
                return await super().acompletion(
                    model, messages, tools, client=client, **kwargs
                )
            finally:
                await client.close()

    return ConnectBoundingClient
