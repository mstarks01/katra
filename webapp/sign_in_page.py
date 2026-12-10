"""The JSON routes of the Sessions section of the Sign-in page, and the route
of ``/identity-sources``, which leads to the page.

The section shows the session timeouts, two Deployment Settings (ADR 0152).
The check (``POST /sign-in/sessions/check``) writes nothing and gives the
effects of the changes, and the save (``POST /sign-in/sessions``) writes them:
each runs the check and the save of each Settings save
(:mod:`webapp.settings_save`). A body that names another setting is refused.
The data reads the settings rows, never the cell, so the section works while
the Deployment does not load.
"""

from __future__ import annotations

from typing import Any, Literal, get_args

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from katra.account_model import TIMEOUT_RANGES
from katra.authorization import caller_of
from webapp.deployment_settings import (
    RELOAD_MESSAGE,
    DeploymentSettings,
    SecretKeyNotMade,
    checked_answer,
    refused_save,
)
from webapp.login import recent_login_fields
from webapp.page import json_message, model_body
from webapp.settings_page import SETTINGS, SIGN_IN_PATH
from webapp.settings_save import (
    MAX_SAVE_BYTES,
    Checked,
    Save,
    SaveConflict,
    SaveRefused,
)

#: The key of each session timeout, in the order of the section. A test holds
#: the set to the settings of the part ``sessions``.
SessionKey = Literal["sessions.idle_minutes", "sessions.lifetime_hours"]
SESSION_KEYS: tuple[SessionKey, ...] = get_args(SessionKey)


class _SessionsSave(BaseModel):
    """One save of the Sessions section: the settings revision that the page
    loaded, the new value of each changed timeout, or ``None`` for its
    default, and the stored keys that the administrator confirms the save
    deletes, as on the Settings page."""

    model_config = ConfigDict(extra="forbid", strict=True)

    revision: int
    changes: dict[SessionKey, str | None] = Field(min_length=1)
    confirmed_deletions: list[str] = Field(default_factory=list)

    def save(self) -> Save:
        return Save(
            self.revision,
            {str(key): value for key, value in self.changes.items()},
            (),
            frozenset(self.confirmed_deletions),
        )


_BODY_RULE = (
    "Send a 'revision' number, a 'changes' object of at least one session"
    f" timeout ({', '.join(SESSION_KEYS)}), each with text or null, and a"
    " 'confirmed_deletions' list."
)


def add_sign_in_routes(app: FastAPI, settings: DeploymentSettings) -> None:
    """Add the JSON routes of the Sessions section, and the route of
    ``/identity-sources``, which leads to the Sign-in page, to ``app``."""

    async def sessions_data(request: Request) -> dict[str, Any]:
        revision, values = await settings.values(SESSION_KEYS)
        timeouts = []
        for key in SESSION_KEYS:
            span = TIMEOUT_RANGES[SETTINGS[key].variable]
            timeouts.append(
                {
                    "key": key,
                    "label": SETTINGS[key].label,
                    "unit": span.unit,
                    "min": span.low,
                    "max": span.high,
                    "default": span.default,
                    **values[key],
                }
            )
        return {
            "revision": revision,
            "timeouts": timeouts,
            **recent_login_fields(caller_of(request)),
        }

    async def read_save(request: Request) -> _SessionsSave:
        return await model_body(request, _SessionsSave, MAX_SAVE_BYTES, _BODY_RULE)

    @app.get("/identity-sources")
    async def identity_sources() -> Response:
        """``/identity-sources`` leads to the Sign-in page."""
        return RedirectResponse(SIGN_IN_PATH, status_code=308)

    @app.get("/sign-in/sessions")
    async def sessions_list(request: Request) -> Response:
        """Each session timeout with its range, its default and its value with
        its source (:func:`~webapp.settings_view.setting_values`), and the
        settings revision."""
        return JSONResponse(await sessions_data(request))

    @app.post("/sign-in/sessions/check")
    async def check_sessions(request: Request) -> Response:
        """Check a save and write nothing: each stored key that the save
        deletes, as the check of a Settings save gives it. A refused check is
        a 422, and a settings revision that moved is a 409."""
        body = await read_save(request)
        match await settings.check(body.save()):
            case SaveConflict():
                return json_message(409, RELOAD_MESSAGE)
            case SaveRefused(found):
                return refused_save(found)
            case Checked() as checked:
                return JSONResponse(checked_answer(checked))

    @app.post("/sign-in/sessions")
    async def save_sessions(request: Request) -> Response:
        """Write a save through the check and the swap of a Settings save. Its
        refusals and its 409 are the same. The response holds the new data of
        the section."""
        body = await read_save(request)
        try:
            outcome = await settings.apply(body.save(), caller_of(request).actor)
        except SecretKeyNotMade as exc:
            return json_message(500, str(exc))
        match outcome:
            case SaveConflict():
                return json_message(409, RELOAD_MESSAGE)
            case SaveRefused(found):
                return refused_save(found)
        return JSONResponse({"sessions": await sessions_data(request)})
