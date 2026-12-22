"""Each log line of the service is one JSON object with fixed fields (ADR 0145).

A line carries ``time`` (RFC 3339, UTC), ``severity``, ``service``,
``message``, ``logger`` and ``request_id``, in that order. Cloud Logging and
Splunk read these fields with no setup. ``service`` is the display name of the
**Brand** (#2722) that :func:`line_brand` gives for the line, and ``logger``
is the Python module path. JSON encoding also escapes each line break that a
message or a traceback holds, so a request
cannot write a second line into the log. An Audit Record's line is its own OCSF
event, with none of these fields.
"""

import json
import logging
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4
from weakref import WeakSet

from starlette.types import ASGIApp, Receive, Scope, Send

from katra.brand import DEFAULT_BRAND, Brand

#: The ID of the request that the current task serves, or of the request that
#: started the current job. ``None`` for a line that no request causes.
REQUEST_ID: ContextVar[str | None] = ContextVar("request_id", default=None)

#: The function that gives the Brand that the app of the current task holds
#: now (:class:`BrandLines`), or ``None`` for a line that no app writes, such
#: as a start or a stop line of ``uvicorn``.
LINE_BRAND: ContextVar[Callable[[], Brand] | None] = ContextVar(
    "line_brand", default=None
)

#: The :class:`BrandLines` of each app that serves in this process.
_SERVED: WeakSet["BrandLines"] = WeakSet()


def line_brand() -> Brand:
    """The Brand of a line that is written now: the Brand of the app that
    writes it. A line that no app writes takes the Brand of the one app that
    serves in this process, and :data:`~katra.brand.DEFAULT_BRAND` where no app
    or more than one app serves."""
    brand = LINE_BRAND.get()
    if brand is not None:
        return brand()
    served = list(_SERVED)
    return served[0].brand() if len(served) == 1 else DEFAULT_BRAND


Severity = Literal["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]

#: Each severity with the lowest ``logging`` level that it names, highest
#: first. A level below ``INFO`` is ``DEBUG``.
_SEVERITIES: tuple[tuple[int, Severity], ...] = (
    (logging.CRITICAL, "CRITICAL"),
    (logging.ERROR, "ERROR"),
    (logging.WARNING, "WARNING"),
    (logging.INFO, "INFO"),
)


def severity(level: int) -> Severity:
    """The severity name of a ``logging`` level, also for a custom level."""
    return next((name for floor, name in _SEVERITIES if level >= floor), "DEBUG")


#: The attribute of a log record that holds an Audit Record's OCSF event
#: (:func:`katra.audit.emit`).
AUDIT_EVENT = "ocsf_event"


class JsonLines(logging.Formatter):
    """Write a record as one JSON object.

    The message holds the traceback and the stack of the record, as the
    plain ``logging`` format does. ``service`` carries the name of the Brand
    that :func:`line_brand` gives when the line is written. The formatter
    holds no Brand, so two apps in one process each name their own lines.
    """

    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, AUDIT_EVENT, None)
        if event is not None:
            # An Audit Record is its own OCSF event, with ``time_dt`` first
            # (ADR 0145).
            return json.dumps(event)
        return json.dumps(
            {
                "time": datetime.fromtimestamp(record.created, UTC).isoformat(
                    timespec="milliseconds"
                ),
                "severity": severity(record.levelno),
                "service": line_brand().name,
                "message": super().format(record),
                "logger": record.name,
                "request_id": REQUEST_ID.get(),
            }
        )


class BrandLines:
    """Name each line that the app writes with the Brand that ``brand`` gives.

    ``brand`` is the function that gives the Brand that the app holds now.
    Pure ASGI: it sets :data:`LINE_BRAND` for each request and for the
    lifespan of the app, so a line of a request, of a job that a request
    starts and of the start of the app carries the app's Brand. The formatter
    calls ``brand`` for each line, so a settings save that changes the name
    changes the next line, with no restart. A line that an app writes before
    it reads the settings carries :data:`~katra.brand.DEFAULT_NAME`, because
    its Brand is then :data:`~katra.brand.DEFAULT_BRAND`. As
    :class:`RequestIds` does, it does not reset the value at the end. It also
    counts the app as one that serves in this process (:func:`line_brand`).
    """

    def __init__(self, app: ASGIApp, brand: Callable[[], Brand]) -> None:
        self._app = app
        self.brand = brand

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        _SERVED.add(self)
        LINE_BRAND.set(self.brand)
        await self._app(scope, receive, send)


class RequestIds:
    """Give each request a new ID, which each line that it writes carries.

    The service makes the ID and never reads one from the request, so a caller
    cannot write a chosen value into the log.

    Pure ASGI, and added last so that it wraps the other middleware. The ID
    is not reset at the end, because the server runs each request in a task
    of its own. So the lines that the server and the outer error handler
    write for an unhandled error carry the ID too. A job that the request
    starts runs in the context of the request, so each line of the job
    carries the ID of that request: ``/v1`` runs the job in the task of the
    request, and the web app starts a task that copies the context. Where
    the web app continues a job at its pause, the Resumed Job carries the ID
    of the request that started the paused job.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            REQUEST_ID.set(uuid4().hex)
        await self._app(scope, receive, send)


#: The log configuration of both apps, for ``logging.config.dictConfig``. The
#: web app applies it at its start; ``docs/HTTP-API.md`` gives it to
#: ``uvicorn --log-config`` for ``/v1``. Each other logger sends its lines up
#: to the root handler.
LOG_CONFIG = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": f"{JsonLines.__module__}.{JsonLines.__qualname__}"}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"level": "WARNING", "handlers": ["stderr"]},
    "loggers": {
        "katra": {"level": "INFO"},
        "webapp": {"level": "INFO"},
        "uvicorn": {"level": "INFO"},
        # google.auth.default() warns when the login carries no project. The
        # service reads the Vertex project from its own setting and never from
        # the login, so that warning points to the wrong setting.
        "google.auth._default": {"level": "ERROR"},
    },
}
