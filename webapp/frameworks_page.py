"""The JSON routes of the Frameworks page (ADRs 0148, 0171).

The page shows one section for each framework of the registry: whether the
Deployment carries it, and who can run it. Its data reads the store and the
settings rows, never the cell, so the page works while the Deployment does
not load (ADR 0152).

One save holds the carried frameworks and the restrictions. The check
(``POST /frameworks/check``) writes nothing and gives each change with its
value now. The save (``POST /frameworks``) writes the carried frameworks and
the restrictions in one transaction, or writes nothing. A save that changes
the carried frameworks also needs ``settings.change``, and runs the check and
the swap of each Settings save (:mod:`webapp.settings_save`). Each part writes
its own Audit Record: ``settings_changed``, and ``restriction_changed`` or
``restriction_removed`` for each framework whose restriction changes.
"""

from __future__ import annotations

from functools import partial
from typing import Annotated, Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from katra import view_frameworks
from katra.account_model import Audience
from katra.audiences import (
    RestrictionChanges,
    RestrictionRefusal,
    RestrictionRefused,
    audience_detail,
    write_restrictions,
)
from katra.audit import emit
from katra.authorization import caller_of
from katra.claims import FRAMEWORK_NAMES
from katra.framework_config import CARRIED_VAR
from katra.view_frameworks import view_display_name, view_fault
from webapp.audiences_page import REFUSED, account_row
from webapp.deployment_settings import (
    DeploymentSettings,
    SecretKeyNotMade,
    checked_answer,
    unsaved_answer,
)
from webapp.login import access, check_permission, recent_login_fields
from webapp.page import json_message, model_body
from webapp.settings_page import FRAMEWORKS_PATH, SETTINGS
from webapp.settings_save import (
    MAX_SAVE_BYTES,
    Checked,
    Save,
    SaveConflict,
    SaveRefused,
)

#: The most entries of one kind that an audience holds.
MAX_AUDIENCE_ENTRIES = 500


def _names() -> tuple[str, ...]:
    """Each framework that the page shows, and then each View Framework."""
    return (*FRAMEWORK_NAMES, *view_frameworks.VIEW_NAMES)


def _listed(name: str) -> str:
    if name not in _names():
        raise ValueError("no framework has this name")
    return name


_Name = Annotated[str, AfterValidator(_listed)]

#: The key of the Deployment Setting of the carried frameworks.
CARRIED_KEY = next(key for key, row in SETTINGS.items() if row.variable == CARRIED_VAR)


class _Audience(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    teams: list[str] = Field(max_length=MAX_AUDIENCE_ENTRIES)
    accounts: list[str] = Field(max_length=MAX_AUDIENCE_ENTRIES)


class _FrameworksSave(BaseModel):
    """One save of the Frameworks page. ``carried`` is the new carried set,
    or ``None`` where the save does not change it. ``restrictions`` holds the new
    audience of each framework whose restriction changes, or ``None`` for
    "every account". ``revision`` is the settings revision that the page
    loaded, and ``confirmed_deletions`` names the stored keys that the
    administrator confirms the save deletes, as on the Settings page."""

    model_config = ConfigDict(extra="forbid", strict=True)

    revision: int
    carried: list[_Name] | None = Field(default=None, max_length=100)
    restrictions: dict[_Name, _Audience | None] = Field(default_factory=dict)
    confirmed_deletions: list[str] = Field(
        default_factory=list, max_length=len(SETTINGS)
    )

    def restriction_changes(self) -> RestrictionChanges:
        return {
            name: None
            if audience is None
            else Audience(
                teams=frozenset(audience.teams), accounts=frozenset(audience.accounts)
            )
            for name, audience in self.restrictions.items()
        }

    def settings_save(self) -> Save | None:
        """The Settings save of the carried set, in the order of the
        registry, or ``None`` where this save does not change it."""
        if self.carried is None:
            return None
        chosen = ",".join(name for name in _names() if name in self.carried)
        return Save(
            self.revision,
            {CARRIED_KEY: chosen},
            (),
            frozenset(self.confirmed_deletions),
        )


_BODY_RULE = (
    "Send a 'revision' number, an optional 'carried' list of framework names,"
    " a 'restrictions' object of framework names, each with null or a 'teams' list"
    f" and an 'accounts' list of at most {MAX_AUDIENCE_ENTRIES} IDs, and a"
    " 'confirmed_deletions' list."
)


def _refused_restriction(refusal: RestrictionRefusal) -> Response:
    _, message = REFUSED[refusal]
    return json_message(422, message)


def add_frameworks_routes(app: FastAPI, settings: DeploymentSettings) -> None:
    """Add the JSON routes of the Frameworks page, and the route of
    ``/framework-access``, which leads to the page, to ``app``."""

    async def page_data(request: Request) -> dict[str, Any]:
        gate = access(request)
        revision, values = await settings.values((CARRIED_KEY,))
        restrictions = await gate.audiences.restrictions()
        return {
            "revision": revision,
            "carried": values[CARRIED_KEY],
            "frameworks": [
                {
                    "name": name,
                    "display_name": view_display_name(name),
                    "restriction": audience_detail(restrictions.get(name)),
                    "view": (is_view := name in view_frameworks.VIEW_NAMES),
                    "fault": view_fault(name) if is_view else None,
                }
                for name in _names()
            ],
            "teams": [
                {"id": team.id, "name": team.name}
                for team in await gate.audiences.teams()
            ],
            "accounts": [
                account_row(account)
                for account in await gate.tables.accounts.all_accounts()
            ],
            **recent_login_fields(caller_of(request)),
        }

    async def read_save(request: Request) -> _FrameworksSave:
        body = await model_body(request, _FrameworksSave, MAX_SAVE_BYTES, _BODY_RULE)
        if body.carried is not None:
            # The carried frameworks are a Deployment Setting.
            await check_permission(
                request, caller_of(request), "settings", "change", None
            )
        return body

    @app.get("/framework-access")
    async def framework_access() -> Response:
        """``/framework-access`` leads to the Frameworks page."""
        return RedirectResponse(FRAMEWORKS_PATH, status_code=308)

    @app.get("/frameworks/list")
    async def frameworks_list(request: Request) -> Response:
        """One entry for each framework of the registry with its restriction
        or ``None``, the value of the carried frameworks with its source
        (:func:`~webapp.settings_view.setting_values`) and the settings
        revision, and the Teams and accounts that an
        audience can hold."""
        return JSONResponse(await page_data(request))

    @app.post("/frameworks/check")
    async def check_frameworks(request: Request) -> Response:
        """Check a save and write nothing: the audience now and after the save
        of each framework whose restriction the save changes, and each stored
        key that a change of the carried frameworks deletes, as the check of a
        Settings save gives it.
        A refused check is a 422, and a settings revision that moved is a
        409."""
        body = await read_save(request)
        audiences = access(request).audiences
        changes = body.restriction_changes()
        if refusal := await audiences.restriction_refusal(changes):
            return _refused_restriction(refusal)
        checked = Checked((), {}, ())
        if (save := body.settings_save()) is not None:
            outcome = await settings.check(save, caller_of(request).role)
            match outcome:
                case SaveConflict() | SaveRefused():
                    return unsaved_answer(outcome)
                case Checked() as checked:
                    pass
        stored = await audiences.restrictions()
        return JSONResponse(
            {
                "deletions": checked_answer(checked)["deletions"],
                # A change that the store already holds writes nothing.
                "restrictions": [
                    {
                        "framework": name,
                        "before": audience_detail(stored.get(name)),
                        "after": audience_detail(after),
                    }
                    for name, after in changes.items()
                    if stored.get(name) != after
                ],
            }
        )

    @app.post("/frameworks")
    async def save_frameworks(request: Request) -> Response:
        """Write a save: the carried frameworks and each restriction, in one
        transaction, or nothing (ADR 0171). A save that changes the carried
        frameworks runs the check and the swap of a Settings save, and its
        refusals and its 409 are the same. The response holds the new page
        data."""
        body = await read_save(request)
        actor = caller_of(request).actor
        changes = body.restriction_changes()
        save = body.settings_save()
        if save is None:
            made = await access(request).audiences.change_restrictions(changes, actor)
            if not isinstance(made, list):
                return _refused_restriction(made)
            emit(made)
            return JSONResponse({"frameworks": await page_data(request)})
        also = (
            partial(write_restrictions, changes=changes, actor=actor)
            if changes
            else None
        )
        try:
            outcome = await settings.apply(save, actor, also)
        except RestrictionRefused as exc:
            return _refused_restriction(exc.refusal)
        except SecretKeyNotMade as exc:
            return json_message(500, str(exc))
        match outcome:
            case SaveConflict() | SaveRefused():
                return unsaved_answer(outcome)
        return JSONResponse({"frameworks": await page_data(request)})
