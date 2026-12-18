"""The times and the token counts of one attempt of a model call, for its
log line.

The retry loop opens a clock with :func:`timed` for each attempt.
:func:`watched_hooks` gives the ``httpx`` event hooks that write the times of
the attempt's requests on that clock. The hooks find the clock through a
context variable, so a call of another lane in the same process writes on its
own clock. :class:`CallTiming` is the value that the clock gives at the end of
the attempt, and its ``str()`` is the one text of the times.

Each time counts from the start of the attempt. An attempt can send more than
one request, as when its tier moves down the ladder, and the times are those
of the last request.

Three phases, and what can measure each one:

* The total time. The clock measures it on each attempt.
* The first response byte: the time at which the response headers arrive.
  The response hook of the call's own client measures it, on each transport.
  Only a call that takes the hooks measures it, and
  :mod:`katra.connect_limit` says which calls take them.
* The connect phase: the name lookup and the TCP and TLS handshake. The
  ``httpx`` transport reports it through the ``trace`` extension of a request.
  The aiohttp transport of litellm, which is its default, takes no trace
  extension, so a call on that transport does not measure it.

:class:`CallTokens` holds the token counts that the answer reports, and its
``str()`` is the one text of the counts.

No value here holds text of the request or of the answer (OWASP LLM02).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Self, get_args

import httpx


class Unmeasured(StrEnum):
    """Why a phase of one attempt has no time."""

    #: The attempt can measure the phase, and the attempt ended before it.
    NOT_REACHED = "not_reached"
    #: The client or the transport of the attempt does not report the phase.
    NOT_SEEN = "not_seen"


#: The time of one phase in seconds from the start of the attempt, or the
#: reason that it has none.
Phase = float | Unmeasured


def _seconds(value: float) -> str:
    return f"{value:.2f} s"


@dataclass(frozen=True)
class CallTiming:
    """The times of one attempt: the connect phase, the first response byte
    and the total, each in seconds from the start of the attempt.

    ``str()`` leaves out a phase that the attempt does not see. A phase that
    the attempt did not reach reads "no ... after" the total. A first byte
    after a connection that did not open adds nothing, so the text leaves it
    out.
    """

    connect: Phase
    first_byte: Phase
    total: float

    def __str__(self) -> str:
        clauses = []
        if self.connect is Unmeasured.NOT_REACHED:
            clauses.append(f"no connection after {_seconds(self.total)}")
        elif isinstance(self.connect, float):
            clauses.append(f"connected in {_seconds(self.connect)}")
        if self.first_byte is Unmeasured.NOT_REACHED:
            if self.connect is not Unmeasured.NOT_REACHED:
                clauses.append(f"no first byte after {_seconds(self.total)}")
        elif isinstance(self.first_byte, float):
            clauses.append(f"first byte in {_seconds(self.first_byte)}")
        clauses.append(f"total {_seconds(self.total)}")
        return ", ".join(clauses)


#: The trace events of ``httpcore`` that end a connect phase: the TCP
#: handshake, and the TLS handshake after it on an ``https`` endpoint.
ConnectedEvent = Literal[
    "connection.connect_tcp.complete", "connection.start_tls.complete"
]
_CONNECTED_EVENTS: tuple[ConnectedEvent, ...] = get_args(ConnectedEvent)

#: The trace event of ``httpcore`` that starts a connect phase.
_CONNECT_STARTED = "connection.connect_tcp.started"

#: The trace event of ``httpcore`` that starts the TLS handshake of a connect
#: phase.
_TLS_STARTED = "connection.start_tls.started"


@dataclass
class _Clock:
    """The marks of one attempt, from :func:`time.monotonic`."""

    started: float
    #: Whether the attempt's client took the hooks of :func:`watched_hooks`.
    watched: bool = False
    #: Whether the transport started a connect phase for the last request.
    connecting: bool = False
    connected: float | None = None
    first_byte: float | None = None

    def _since_start(self) -> float:
        return time.monotonic() - self.started

    def sent(self) -> None:
        """Clear the marks of an earlier request of the same attempt."""
        self.connecting = False
        self.connected = None
        self.first_byte = None

    async def trace(self, event: str, _info: Mapping[str, Any]) -> None:
        """The ``trace`` extension of a request: marks the connect phase."""
        if event == _CONNECT_STARTED:
            self.connecting = True
        if event == _TLS_STARTED:
            # The connect phase ends only when the TLS handshake ends too.
            self.connected = None
        if event in _CONNECTED_EVENTS:
            self.connected = self._since_start()

    def answered(self) -> None:
        self.first_byte = self._since_start()

    def timing(self) -> CallTiming:
        """The times so far, as a value."""
        first_byte: Phase
        if not self.watched:
            first_byte = Unmeasured.NOT_SEEN
        elif self.first_byte is None:
            first_byte = Unmeasured.NOT_REACHED
        else:
            first_byte = self.first_byte
        connect: Phase
        if self.connected is not None:
            connect = self.connected
        elif self.connecting:
            connect = Unmeasured.NOT_REACHED
        else:
            # No trace, or a request on a kept connection, which has no
            # connect phase of its own.
            connect = Unmeasured.NOT_SEEN
        return CallTiming(
            connect=connect, first_byte=first_byte, total=self._since_start()
        )


_CLOCK: ContextVar[_Clock | None] = ContextVar("katra_call_clock", default=None)


@contextmanager
def timed() -> Iterator[_Clock]:
    """A clock for one attempt, which the hooks of the attempt write on."""
    clock = _Clock(started=time.monotonic())
    token = _CLOCK.set(clock)
    try:
        yield clock
    finally:
        _CLOCK.reset(token)


async def _on_request(request: httpx.Request) -> None:
    clock = _CLOCK.get()
    if clock is None:
        return
    clock.sent()
    request.extensions["trace"] = clock.trace


async def _on_response(_response: httpx.Response) -> None:
    clock = _CLOCK.get()
    if clock is not None:
        clock.answered()


def watched_hooks() -> dict[str, list[Callable[..., Any]]]:
    """The ``httpx`` event hooks that time each request of the current
    attempt. The clock of the attempt records that its client takes them, so
    an attempt that ends before its first request reads "no first byte"."""
    clock = _CLOCK.get()
    if clock is not None:
        clock.watched = True
    return {"request": [_on_request], "response": [_on_response]}


#: Each count of :class:`CallTokens`, with its field on the usage that ADK
#: maps from litellm's answer, and its word in the log line.
_TOKEN_FIELDS = (
    ("input", "prompt_token_count"),
    ("output", "candidates_token_count"),
    ("thinking", "thoughts_token_count"),
)


@dataclass(frozen=True)
class CallTokens:
    """The token counts that one answer reports: input, output and thinking.

    A count is ``None`` where the answer reports none. ADK maps litellm's
    ``reasoning_tokens`` to the thinking count, and leaves it unset where the
    vendor reports no such count. The output count holds the thinking count
    on each vendor row: the Anthropic, Bedrock, OpenAI and OpenRouter APIs
    count it so, and litellm adds the thinking count of a Gemini answer where
    the candidate count does not hold it. Where a
    vendor reports no thinking count, the output count still holds the
    thinking tokens. ``str()`` is the one text of the counts.
    """

    input: int | None
    output: int | None
    thinking: int | None

    @classmethod
    def of(cls, usages: Iterable[Any]) -> Self:
        """The counts of the usage of each response of one answer, added.
        A usage of ``None`` adds nothing."""
        totals: dict[str, int | None] = dict.fromkeys(word for word, _ in _TOKEN_FIELDS)
        for usage in usages:
            for word, field in _TOKEN_FIELDS:
                count = getattr(usage, field, None)
                if count is not None:
                    totals[word] = (totals[word] or 0) + count
        return cls(**totals)

    def __str__(self) -> str:
        counts = [
            f"{word} {getattr(self, word)}"
            for word, _ in _TOKEN_FIELDS
            if getattr(self, word) is not None
        ]
        return "tokens: " + (", ".join(counts) or "none reported")
