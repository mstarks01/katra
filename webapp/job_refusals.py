"""The words and the status of each refusal of the job operations, and the
handlers that answer them on the web app."""

from __future__ import annotations

import logging
from functools import partial

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from katra.answer_state import AlreadyResumed, SourcesOverLimit, StaleRevision
from katra.api import JOB_REFUSAL_STATUS
from katra.job_answers import NotAdmitted, Refused, Withheld
from katra.job_state import NotContinuedReason, StoredRefusal
from katra.jobs import RefusalOutcome, UnreadableSchema
from webapp.page import display_name, json_message

logger = logging.getLogger("webapp")


class WorkspaceFull(Exception):
    """Every job the workspace holds runs or waits for answers, so none can make
    room."""


#: Each typed refusal of the job operations and of the answer rules, with the
#: status the page is answered under: the ``/v1`` table, and the refusals that
#: only this app answers by a table. :func:`refusal_message` gives the words:
#: the page's own words for some refusals, such as ``UnreadableSchema``, and the
#: refusal's own message for each other one. The refusal's own message names the
#: submitter's choices and the frameworks the form offers, and never a setting
#: of this deployment.
REFUSAL_STATUS: dict[type[Exception], int] = {
    **JOB_REFUSAL_STATUS,
    Withheld: 409,
    WorkspaceFull: 409,
}


#: What the page says where a save in another tab moved the answers first.
_STALE_MESSAGE = (
    "Your saved answers changed in another tab or window. Reload this page to see them."
)


#: What the page is told for each admission refusal, keyed by outcome. An
#: outcome missing here is this app's defect: ``duplicate`` cannot follow from
#: a page, because ``JobRecord.create`` mints the ID.
_ADMISSION_MESSAGES: dict[RefusalOutcome, str] = {
    "at_ceiling": (
        "This account runs or queues as many analyses as its limit allows."
        " Wait for one to finish."
    ),
    "over_rate": "This workspace started too many analyses in the current"
    " window. Wait for the window to roll past the earlier ones.",
    "over_owner_budget": "This workspace has reached its consumption limit"
    " for the current window. Retry later, or submit less text.",
    "over_global_budget": "This workspace has reached its consumption limit"
    " for the current window. Retry later, or submit less text.",
    "resumed_already": "These answers already started an analysis. Open its"
    " report, or answer again only if it fails.",
    "already_added": "This framework was already added to this assessment.",
    "parent_stale": _STALE_MESSAGE,
    "parent_missing": "This analysis was deleted.",
    "account_disabled": "This account is disabled.",
}


async def _refused(status: int, request: Request, exc: Exception) -> JSONResponse:
    fields = exc.fields() if isinstance(exc, Refused) else {}
    words = refusal_words(exc, display_name(request))
    return JSONResponse({"message": words, **fields}, status_code=status)


#: What the page says where this app cannot start a job and the reason is in
#: the server log only.
NOT_STARTED = "The analysis could not be started. Check the server log."


#: What the page says for a job that waits to continue at its pause where no
#: task of this process continues it, no refusal is stored and no Resumed Job
#: exists (ADR 0125): the app restarted, a stop came after the pause, or the
#: last continue ended without a report.
_NOT_CONTINUED = (
    "The app did not continue this job, for example after a restart or a stop."
    " Continue it."
)


def refusal_key(refusal: NotContinuedReason | None) -> dict[str, str]:
    """The ``refusal`` key of the questions of a job: why the continue at its
    pause did not happen. Empty where :func:`~katra.job_state.why_not_continued` gives
    ``None``."""
    match refusal:
        case StoredRefusal(words=words):
            return {"refusal": words}
        case "not-continued":
            return {"refusal": _NOT_CONTINUED}
        case None:
            return {}


def refusal_message(refusal: Exception, brand: str) -> str | None:
    """What the page says for a typed refusal of the job operations, or
    ``None`` for any other exception. Each handler of these refusals, each
    end frame of the run stream and the continue at a pause (ADR 0125) take
    the words from here. ``brand`` is the display name of the app."""
    if isinstance(refusal, NotAdmitted):
        # An outcome missing from the table gets no words: it is this app's
        # defect, and the server log names it.
        outcome = refusal.admission.outcome
        if outcome not in _ADMISSION_MESSAGES:
            return None
        return _ADMISSION_MESSAGES[outcome]
    if isinstance(refusal, AlreadyResumed):
        return _ADMISSION_MESSAGES["resumed_already"]
    if isinstance(refusal, StaleRevision):
        return _STALE_MESSAGE
    if isinstance(refusal, SourcesOverLimit):
        return refusal.breach.message
    if isinstance(refusal, UnreadableSchema):
        # The page names no schema version: the owner can only submit again.
        return f"{brand} could not read this analysis. Submit it again."
    if isinstance(refusal, tuple(REFUSAL_STATUS)):
        return str(refusal)
    return None


def refusal_words(refusal: Exception, brand: str) -> str:
    """What the page says for ``refusal``: its words from
    :func:`refusal_message`, or :data:`NOT_STARTED` for any other
    exception."""
    return refusal_message(refusal, brand) or NOT_STARTED


async def _not_admitted(request: Request, exc: NotAdmitted) -> JSONResponse:
    words = refusal_message(exc, display_name(request))
    if words is not None:
        return json_message(409, words)
    logger.error("job was not admitted: %s", exc.admission.outcome)
    return json_message(500, NOT_STARTED)


async def _worded(status: int, request: Request, exc: Exception) -> JSONResponse:
    """The page's words for ``exc``, under ``status``."""
    return json_message(status, refusal_words(exc, display_name(request)))


def add_refusal_handlers(app: FastAPI) -> None:
    """Answer each typed refusal of the job operations on ``app`` with its
    status and the page's words."""
    for refusal, status in REFUSAL_STATUS.items():
        app.add_exception_handler(refusal, partial(_refused, status))
    app.exception_handler(NotAdmitted)(_not_admitted)
    app.add_exception_handler(AlreadyResumed, partial(_worded, 409))
    app.add_exception_handler(StaleRevision, partial(_worded, 409))
    app.add_exception_handler(SourcesOverLimit, partial(_worded, 400))
