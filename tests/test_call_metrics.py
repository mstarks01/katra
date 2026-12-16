"""The times and the token counts of one attempt of a model call, and the
one text of each."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from katra.call_metrics import (
    CallTiming,
    CallTokens,
    Unmeasured,
    timed,
    watched_hooks,
)

NOT_SEEN = Unmeasured.NOT_SEEN
NOT_REACHED = Unmeasured.NOT_REACHED


@pytest.mark.parametrize(
    ("timing", "text"),
    [
        (
            CallTiming(0.31, 2.4, 2.58),
            "connected in 0.31 s, first byte in 2.40 s, total 2.58 s",
        ),
        (CallTiming(NOT_SEEN, 2.4, 2.58), "first byte in 2.40 s, total 2.58 s"),
        (CallTiming(NOT_SEEN, NOT_SEEN, 2.58), "total 2.58 s"),
        (
            CallTiming(0.31, NOT_REACHED, 300.0),
            "connected in 0.31 s, no first byte after 300.00 s, total 300.00 s",
        ),
        (
            CallTiming(NOT_SEEN, NOT_REACHED, 300.0),
            "no first byte after 300.00 s, total 300.00 s",
        ),
        (
            CallTiming(NOT_REACHED, NOT_REACHED, 10.0),
            "no connection after 10.00 s, total 10.00 s",
        ),
    ],
)
def test_the_text_names_each_phase_that_the_attempt_sees(timing, text):
    assert str(timing) == text


def _requested(trace_events: tuple[str, ...], answered: bool) -> CallTiming:
    """The times of one attempt whose client takes the hooks, whose transport
    sends ``trace_events`` and whose answer arrives where ``answered``."""

    async def attempt() -> CallTiming:
        with timed() as clock:
            hooks = watched_hooks()
            request = httpx.Request("POST", "https://model.invalid/")
            for hook in hooks["request"]:
                await hook(request)
            for event in trace_events:
                await request.extensions["trace"](event, {})
            if answered:
                for hook in hooks["response"]:
                    await hook(httpx.Response(200, request=request))
            return clock.timing()

    return asyncio.run(attempt())


def test_a_tls_handshake_ends_the_connect_phase():
    timing = _requested(
        ("connection.connect_tcp.complete", "connection.start_tls.complete"), True
    )
    assert isinstance(timing.connect, float)
    assert isinstance(timing.first_byte, float)
    assert timing.connect <= timing.first_byte <= timing.total


def test_a_connect_phase_that_does_not_end_is_not_reached():
    timing = _requested(("connection.connect_tcp.started",), False)
    assert (timing.connect, timing.first_byte) == (NOT_REACHED, NOT_REACHED)


def test_an_answer_on_a_kept_connection_has_no_connect_phase():
    timing = _requested(("http11.send_request_headers.started",), True)
    assert timing.connect is NOT_SEEN
    assert isinstance(timing.first_byte, float)


def test_a_tls_handshake_that_does_not_end_is_no_connection():
    timing = _requested(
        (
            "connection.connect_tcp.started",
            "connection.connect_tcp.complete",
            "connection.start_tls.started",
        ),
        False,
    )
    assert (timing.connect, timing.first_byte) == (NOT_REACHED, NOT_REACHED)


def test_a_kept_connection_with_no_answer_waits_for_the_first_byte():
    timing = _requested(
        (
            "http11.send_request_headers.started",
            "http11.receive_response_headers.started",
        ),
        False,
    )
    assert (timing.connect, timing.first_byte) == (NOT_SEEN, NOT_REACHED)


def test_a_transport_with_no_trace_does_not_see_the_connect_phase():
    timing = _requested((), False)
    assert (timing.connect, timing.first_byte) == (NOT_SEEN, NOT_REACHED)


def test_an_attempt_whose_client_takes_no_hooks_sees_only_the_total():
    async def attempt() -> CallTiming:
        with timed() as clock:
            return clock.timing()

    timing = asyncio.run(attempt())
    assert (timing.connect, timing.first_byte) == (NOT_SEEN, NOT_SEEN)


def test_the_httpx_transport_reports_the_connect_phase():
    """The hooks time a real request of the ``httpx`` transport to a server on
    the loopback address, with its connect phase."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()

    async def attempt() -> CallTiming:
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            with timed() as clock:
                async with httpx.AsyncClient(event_hooks=watched_hooks()) as client:
                    await client.get(f"http://127.0.0.1:{port}/")
                return clock.timing()

    timing = asyncio.run(attempt())
    assert isinstance(timing.connect, float)
    assert isinstance(timing.first_byte, float)


def test_the_token_counts_add_over_the_responses_and_skip_an_absent_count():
    usages = [
        SimpleNamespace(
            prompt_token_count=10, candidates_token_count=3, thoughts_token_count=None
        ),
        None,
        SimpleNamespace(
            prompt_token_count=1, candidates_token_count=4, thoughts_token_count=None
        ),
    ]
    tokens = CallTokens.of(usages)
    assert tokens == CallTokens(input=11, output=7, thinking=None)
    assert str(tokens) == "tokens: input 11, output 7"
    assert str(CallTokens.of([None])) == "tokens: none reported"
