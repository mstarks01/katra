"""The **Deployment Setting**s of the web app: the secret keys, the build of
each stored settings revision into the cell, and the Settings page with its
save and its reset of the lost secrets (ADRs 0093, 0150, 0153)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from katra.account_model import Role, session_timeouts
from katra.audiences import AudienceStore
from katra.audit import Actor, AuditEntry, AuditFilter, AuditRow, emit
from katra.authorization import caller_of, held
from katra.binding import LowCeiling, low_ceilings
from katra.brand import Brand, logo_icon, read_brand
from katra.jobs import WorkStore
from katra.secret_key import (
    SECRET_OLD_KEY_FILE_VAR,
    LoadedKeys,
    SecretUnreadable,
    key_not_made,
)
from katra.settings_rows import AlsoWrites, SettingsRows
from katra.settings_variables import build_revision, overridden
from katra.vendor_access import (
    ACCESS_TIMEOUT_SECONDS,
    AccessOutcome,
    AccessResult,
    check_access,
)
from katra.vendors import VENDORS, CredentialMode, VendorName
from webapp.admin_pages import admin_menu, page_banners
from webapp.audit_page import record_read
from webapp.cell import Cell, Startup, not_built
from webapp.identity_sources import report_unreadable_secrets
from webapp.login import Access, access, count_or_refuse, recent_login_fields, shown
from webapp.page import (
    ICON_PATHS,
    LOGO_PATH,
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    brand_of,
    client_scripts,
    display_name,
    json_body,
    json_message,
    render,
    response,
    script_json,
)
from webapp.settings_page import (
    PAGE_ROWS,
    UNCERTIFIED_NOTE,
    access_answer,
    warned_keys,
)
from webapp.settings_save import (
    MAX_SAVE_BYTES,
    MAX_SETTINGS_SAVE_BYTES,
    Checked,
    CheckOutcome,
    Deletion,
    Save,
    SaveConflict,
    Saved,
    SaveOutcome,
    SaveRefusal,
    SaveRefused,
    apply_save,
    build_failure,
    check_save,
    parse_save,
)
from webapp.settings_view import (
    RESET_WORDS,
    lost_secrets,
    setting_values,
    settings_view,
)

logger = logging.getLogger("webapp")

#: The Settings page draws its table from the data in the page, posts the
#: check of a save to ``/settings/check``, posts a save to ``/settings``, and
#: shows the stored logo from :data:`~webapp.page.LOGO_PATH`.
_SETTINGS_GRANTS = Grants(script=True, style=True, connect=True, image=True)
_SETTINGS_PAGE = (Path(__file__).parent / "settings.html").read_text(encoding="utf-8")

#: The most ``settings_changed`` Audit Records that one read of the last
#: changes reads, the newest ones. A row whose last save is older than each of
#: them shows no last change.
LAST_CHANGES_READ = 500
#: The filter of the last changes: each ``settings_changed`` Audit Record.
_SETTINGS_CHANGED = AuditFilter(
    since=None,
    until=None,
    event="settings_changed",
    outcome=None,
    owner_id=None,
    seq=None,
)

RELOAD_MESSAGE = (
    "The settings changed after this page loaded. Reload the page, then make"
    " the change again."
)


class SecretKeyNotMade(Exception):
    """A save needed a new secret key, and the file of the key could not be
    written. The message is the page's words, with the reason of the operating
    system (:func:`~katra.secret_key.key_not_made`)."""


async def _rotate_key(settings: SettingsRows, keys: LoadedKeys) -> None:
    """Re-encrypt each stored secret from the key of
    ``KATRA_SECRET_OLD_KEY_FILE`` to the current key where the start loads
    both (ADR 0150). A secret that fails its check
    stops the change, which then changes nothing, and the start goes on."""
    if keys.old is None or keys.current is None:
        return
    try:
        rotated = await settings.rotate(keys.old, keys.current)
    except SecretUnreadable:
        logger.error(
            "the key change did not run: a stored secret fails its check under"
            " the old key, so nothing changed"
        )
        return
    emit(rotated)
    if rotated:
        logger.warning(
            "each stored secret is now under the new key; remove %s",
            SECRET_OLD_KEY_FILE_VAR,
        )


def _unloaded_result(cell: Cell) -> AccessResult:
    """The result of an access test where no tiers loaded: ``no_settings`` for
    a new install, which names no vendor and model for each tier, and
    ``not_loaded`` for a config that did not load."""
    return "no_settings" if cell.shape() == "no_vendor" else "not_loaded"


class DeploymentSettings:
    """The **Deployment Setting**s of the app: the secret keys, the build of
    each stored settings revision into the cell, and the save and the reset of
    the Settings page (ADRs 0093, 0150, 0153).

    It holds the loaded secret keys, which come from the key files and are not
    Deployment Settings themselves: each stored secret needs them. A build of a
    revision and a save read and replace them here. The OIDC routes read them
    through :meth:`keys` and keep a key that they make through
    :meth:`keep_keys`.
    """

    def __init__(
        self,
        *,
        rows: SettingsRows,
        process_env: Mapping[str, str],
        keys: LoadedKeys,
        cell: Cell,
        gate: Access,
        build: Callable[[Mapping[str, str]], Startup],
        startup: Startup | None,
        store: WorkStore,
        audiences: AudienceStore,
    ) -> None:
        self._rows = rows
        self._process_env = process_env
        self._keys = keys
        self._cell = cell
        self._gate = gate
        self._build = build
        self._startup = startup
        self._store = store
        self._audiences = audiences

    def keys(self) -> LoadedKeys:
        """The secret keys that the app holds now."""
        return self._keys

    def brand(self) -> Brand:
        """The brand that the cell holds now."""
        return self._cell.brand

    def keep_keys(self, made: LoadedKeys) -> None:
        """Hold ``made``, the keys after a change that made a new key."""
        self._keys = made

    async def start(self) -> None:
        """At the start of the app: re-encrypt the stored secrets where the
        start loads an old key beside the current key, report each stored
        secret that no loaded key opens, and build the cell of the stored
        revision."""
        await _rotate_key(self._rows, self._keys)
        await report_unreadable_secrets(self._gate.tables, self._keys)
        await self.load(await self._rows.revision())

    def _apply_timeouts(self, rows: Mapping[str, str]) -> None:
        """Hold the session timeouts of ``rows`` under the process
        environment. A value outside its range takes the strictest value and
        writes an error line (ADR 0152)."""
        gate = self._gate
        gate.timeouts = session_timeouts(overridden(self._process_env, rows))
        for var in gate.timeouts.refused:
            logger.error(
                "%s is outside its range, so each session takes the strictest"
                " value; correct it in the process environment or on the Sign-in"
                " page",
                var,
            )

    async def load(self, revision: int) -> None:
        """Build the cell of the stored revision where ``revision`` is newer
        than the cell's, once for each revision, under the cell's lock
        (:func:`~katra.settings_variables.build_revision`). A revision that does
        not build empties the cell (ADR 0153)."""
        cell = self._cell
        if cell.revision is None and self._startup is not None:
            # An injected startup holds the revision of its first read, and
            # the session timeouts of the rows of that revision.
            stored = await self._rows.read()
            cell.revision = stored.revision
            cell.brand = read_brand(
                overridden(self._process_env, stored.values), stored.logo
            )
            self._apply_timeouts(stored.values)
        if cell.revision is not None and revision <= cell.revision:
            return
        async with cell.lock:
            result = await build_revision(
                self._rows,
                self._process_env,
                self._keys,
                self._build,
                after=cell.revision,
                error_of=lambda built: built.error,
            )
            if result is None:
                return
            self._apply_timeouts(result.values)
            self._keys = result.keys
            built = (
                result.built if result.built is not None else not_built(result.error)
            )
            cell.swap(
                built,
                result.env,
                self._store,
                self._audiences,
                result.revision,
                result.brand,
            )

    async def warned(self, role: Role) -> frozenset[str]:
        """The key of each row whose change warns that runs become
        uncertified (:func:`~webapp.settings_page.warned_keys`), from the
        newest finished run of any owner and the model tiers and the
        sampling that the cell holds now. Only a caller whose role holds
        ``work.read_any``, the permission to read the job of each owner, gets
        one; each other caller, and a cell with no model tiers, gets none."""
        loaded = self._cell.startup.loaded
        if "work.read_any" not in held(role) or loaded is None:
            return frozenset()
        newest = await self._store.newest_certification()
        return warned_keys(newest, loaded.config, loaded.sampling)

    async def check(self, save: Save, role: Role) -> CheckOutcome:
        """Run the check of ``save`` and give the effects of its changes
        (:func:`~webapp.settings_save.check_save`), for a caller of ``role``.
        It writes nothing."""
        return await check_save(
            self._rows,
            save,
            process_env=self._process_env,
            keys=self._keys,
            build=self._build,
            warned=await self.warned(role),
        )

    async def apply(
        self, save: Save, actor: Actor, also: AlsoWrites | None = None
    ) -> SaveOutcome:
        """Check ``save``, write it with the rows of ``also`` and swap the cell
        (:func:`~webapp.settings_save.apply_save`). A save that passes keeps
        its keys, writes its Audit Records and holds the session timeouts of
        the new rows. Raises :class:`SecretKeyNotMade` where the save needs a
        new secret key and the file of the key cannot be written, and each
        exception of ``also``, after which the store holds no change."""

        def swap(built: Startup, revision: int, brand: Brand) -> None:
            self._cell.swap(
                built, self._process_env, self._store, self._audiences, revision, brand
            )

        try:
            outcome = await apply_save(
                self._cell.lock,
                self._rows,
                save,
                process_env=self._process_env,
                keys=self._keys,
                actor=actor,
                build=self._build,
                swap=swap,
                also=also,
            )
        except OSError as exc:
            logger.error("the secret key could not be made: %s", exc)
            raise SecretKeyNotMade(key_not_made(exc)) from exc
        if isinstance(outcome, Saved):
            self._keys = outcome.keys
            emit(outcome.audit)
            logger.info(
                "settings saved at revision %d: %s",
                outcome.revision,
                ", ".join([*save.changes, *save.remove]),
            )
            self._apply_timeouts((await self._rows.read()).values)
        return outcome

    async def save(
        self, save: Save, actor: Actor, role: Role
    ) -> SaveConflict | SaveRefused | dict[str, Any]:
        """Check ``save``, write it and swap the cell (:meth:`apply`). A save
        that passes gives the data of the Settings page for a caller of
        ``role``. A save over a moved revision gives
        :class:`~webapp.settings_save.SaveConflict`, and a refused save gives
        :class:`~webapp.settings_save.SaveRefused`."""
        outcome = await self.apply(save, actor)
        if isinstance(outcome, Saved):
            return await self.page_data(role)
        return outcome

    async def values(
        self, keys: Iterable[str]
    ) -> tuple[int, dict[str, dict[str, Any]]]:
        """The settings revision, and the value of each Deployment Setting of
        ``keys`` with its source (:func:`~webapp.settings_view.setting_values`),
        from one read of the rows."""
        stored = await self._rows.read()
        # A value can read a shipped TOML file, so a thread reads them.
        values = await asyncio.to_thread(
            setting_values, self._process_env, stored, keys
        )
        return stored.revision, values

    async def reset_lost_secrets(self, actor: Actor) -> bool:
        """Clear each vendor key and each client secret, and the stored key
        ID, where no loaded key matches the stored key ID, then build the cell
        again (ADRs 0153, 0154). False, and no change, where a loaded key
        matches."""
        if not lost_secrets(await self._rows.read(), self._keys):
            return False
        emit(await self._rows.reset_secrets(actor))
        logger.warning("the lost secrets were reset")
        await self.load(await self._rows.revision())
        return True

    async def test_access(
        self, vendor: VendorName, client: httpx.AsyncClient
    ) -> AccessOutcome:
        """Send the access call of ``vendor`` with the credentials of the
        Deployment that the cell holds now: the saved settings, never the
        unsaved changes of a page (:func:`~katra.vendor_access.check_access`).
        The test asks for each model that a binding selects on ``vendor``: a
        bound tier or an override. The mode is ``None`` where the saved
        settings declare none. The test does not run where no tiers loaded: a
        new install names no vendor and model for each tier, and each other
        cell holds a config that did not load."""
        cell = self._cell
        loaded = cell.startup.loaded
        if loaded is None:
            return AccessOutcome(_unloaded_result(cell), None)
        config = loaded.config
        mode: CredentialMode | None = None
        with suppress(ValueError):
            mode = config.credential_mode(vendor)
        models = tuple(
            dict.fromkeys(
                config.selection_for(binding).model
                for binding in config.bindings_on(vendor)
            )
        )
        return await check_access(vendor, cell.env, mode, client, models=models)

    def low_ceilings(self, vendor: VendorName) -> tuple[LowCeiling, ...]:
        """Each binding on ``vendor`` in the tiers that the cell holds now
        whose model writes fewer output tokens than its target
        (:func:`~katra.binding.low_ceilings`), or none where no tiers
        loaded."""
        loaded = self._cell.startup.loaded
        if loaded is None:
            return ()
        return low_ceilings(loaded.sampling, loaded.config, vendor)

    async def page_data(self, role: Role) -> dict[str, Any]:
        """The data of the Settings page for a caller of ``role``, with the
        state of the cell and the note of each row that :meth:`warned` names.
        Where the Deployment failed, the banner shows what failed and the
        place of its repair (``failure``, from
        :func:`~webapp.settings_save.build_failure`) and the message of the
        error (``error``)."""
        warned = await self.warned(role)
        stored = await self._rows.read()
        engine = self._cell.shape()
        data = await asyncio.to_thread(
            settings_view, self._process_env, stored, self._keys, engine, warned
        )
        error = self._cell.error()
        if engine != "failed" or error is None:
            return data | {"error": None, "failure": None}
        words, place = build_failure(error)
        failure = {
            "words": words,
            "place": None if place is None else {"words": place[0], "path": place[1]},
        }
        return data | {"error": str(error), "failure": failure}


def unsaved_answer(outcome: SaveConflict | SaveRefused) -> JSONResponse:
    """The answer to a check or a save that wrote nothing: a 409 for a
    settings revision that moved, and a 422 with each refusal. Each route of
    a Settings save gives it. The 422 holds no title: each page names what it
    did not save."""
    if isinstance(outcome, SaveConflict):
        return json_message(409, RELOAD_MESSAGE)
    return _refused_save(outcome.refusals)


def _refused_save(found: Sequence[SaveRefusal]) -> JSONResponse:
    return JSONResponse(
        {
            "errors": [
                {
                    "key": item.key,
                    "message": item.message,
                    "breaches": [
                        {
                            "framework": breach.framework,
                            "analysis": breach.analysis,
                            "critic": breach.critic,
                            "shared": breach.shared,
                        }
                        for breach in item.breaches
                    ],
                }
                for item in found
            ],
        },
        status_code=422,
    )


def checked_answer(checked: Checked) -> dict[str, Any]:
    """The answer of a check that passed: the effects of its changes, and for
    each stored key that the save deletes, its variable, its label and the
    sentence that the confirmation shows (:func:`deletion_words`). The words
    of the "uncertified" effect come with the answer, so the confirmation
    reads them from the check and not from the rows that the page loaded."""
    return {
        "uncertified": list(checked.uncertified),
        "uncertified_note": UNCERTIFIED_NOTE,
        "key_changes": checked.key_changes,
        "deletions": [
            {
                "variable": item.variable,
                "label": item.label,
                "words": deletion_words(item),
            }
            for item in checked.deletions
        ],
    }


def deletion_words(item: Deletion) -> str:
    """The sentence of a deletion in a confirmation: the vendor by its display
    name where no tier and no override uses it after the save."""
    if item.vendor is None:
        return f"The save deletes the saved {item.label}."
    return (
        f"No tier and no override uses {VENDORS[item.vendor].display_name} after"
        f" this save, so the save deletes the saved {item.label}."
    )


def last_changes(records: Iterable[AuditRow]) -> dict[str, AuditRow]:
    """The newest of ``records``, ``settings_changed`` Audit Records in the
    order of the chain, that names each settings row. The ``changes`` of a
    record's detail has one key for each settings row that its save changed
    (:func:`~webapp.settings_save.settings_changes`): a variable, or the row
    of an image (:class:`~webapp.settings_page.ImageRow`)."""
    latest: dict[str, AuditRow] = {}
    for record in records:
        latest |= dict.fromkeys(record.entry.detail["changes"], record)
    return latest


def brand_png(request: Request, png: bytes, digest: str) -> Response:
    """The answer of a brand route: ``png``, a PNG of the image decoder, and
    ``digest``, its SHA-256 as hex.

    The answer is ``image/png`` with ``nosniff`` and a policy that allows
    nothing. The ETag is ``digest``, so a browser asks again at each use and
    gets a 304 while the PNG stays. The login pages show the brand, so each
    brand route is public.
    """
    etag = f'"{digest}"'
    headers = {
        "ETag": etag,
        "Cache-Control": "no-cache",
        "Content-Security-Policy": "default-src 'none'",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
    }
    asked = request.headers.get("if-none-match", "")
    if etag in (tag.strip() for tag in asked.split(",")):
        return Response(status_code=304, headers=headers)
    return Response(png, media_type="image/png", headers=headers)


def _changed_by(record: AuditRow, brand_name: str) -> dict[str, str | int]:
    """The last change of a row as the page shows it: the name of the account
    as it was at the save, else its ID, else the display name ``brand_name`` as the
    Audit page says, the time and the record's place in the chain."""
    actor = record.entry.actor
    return {
        "account": actor.name or actor.owner_id or brand_name,
        "time": record.time.astimezone(UTC).isoformat(),
        "seq": record.seq,
    }


async def _read_save(request: Request) -> Save | Response:
    """The save that the body of ``request`` holds, or the 400 that refuses
    it."""
    try:
        return parse_save(await json_body(request, MAX_SETTINGS_SAVE_BYTES))
    except ValueError:
        return json_message(
            400,
            "Expected a JSON object with a 'revision' number, a 'changes'"
            " object, a 'remove' list, a 'confirmed_deletions' list and an"
            " optional 'logo' of base64 text or null.",
        )


def add_settings_routes(
    app: FastAPI, settings: DeploymentSettings, gate: Access
) -> None:
    """Add the Settings page, its save and its reset of the lost secrets to
    ``app``."""

    async def with_last_changes(request: Request, data: dict[str, Any]) -> dict:
        """``data`` with the last change of each row whose value a save of the
        page sets (``changed_by``), from the newest ``settings_changed`` Audit
        Record that names its settings row, in one read of
        :data:`LAST_CHANGES_READ` records. A row that the process environment,
        a file or a default sets gets none. Only a caller whose role holds
        ``audit.read``, the permission of the Audit page, gets them, and the
        read first writes its ``audit_read`` Audit Record, as each read of
        the Audit page does (ADR 0145)."""
        if "audit.read" not in held(caller_of(request).role):
            return data
        await record_read(request, {"filter": {"event": "settings_changed"}})
        latest = last_changes(
            await gate.tables.audit_records.audit_rows(
                _SETTINGS_CHANGED, LAST_CHANGES_READ
            )
        )
        for row in data["rows"]:
            record = latest.get(PAGE_ROWS[row["key"]].stored_row)
            if row["source"] == "page" and record is not None:
                row["changed_by"] = _changed_by(record, display_name(request))
        return data

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page(request: Request) -> Response:
        """The Settings page. It serves also where the Deployment did not
        build, with the error in a banner. Its data holds the fields of its
        recent-login prompt (ADR 0139)."""
        role = caller_of(request).role
        data = await with_last_changes(request, await settings.page_data(role))
        data |= recent_login_fields(caller_of(request))
        return response(
            shown(
                render(
                    _SETTINGS_PAGE,
                    _SETTINGS_GRANTS,
                    brand=brand_of(request),
                    script=client_scripts(
                        "dom.js",
                        "sidebar.js",
                        "service_answer.js",
                        "passkey.js",
                        "recent_login.js",
                        "confirm_dialog.js",
                        "leave_guard.js",
                        "save_flow.js",
                        "settings.js",
                    ),
                    settings=script_json(data),
                    banners=await page_banners(
                        gate, display_name(request), engine=None
                    ),
                    admin_menu=admin_menu(None),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                ),
                request,
            )
        )

    @app.post("/settings/check")
    async def check_settings(request: Request) -> Response:
        """Run the check of a save and give the effects of its changes: the
        key of each change that warns that runs become uncertified, what the save
        does to each key that it changes, and each stored key that the save
        deletes. It writes nothing. A refused check is a
        422 and a revision that moved is a 409, as for a save."""
        save = await _read_save(request)
        if isinstance(save, Response):
            return save
        outcome = await settings.check(save, caller_of(request).role)
        match outcome:
            case SaveConflict() | SaveRefused():
                return unsaved_answer(outcome)
            case Checked() as checked:
                return JSONResponse(checked_answer(checked))

    @app.post("/settings")
    async def save_settings(request: Request) -> Response:
        """Check a save, write it and swap the cell (ADRs 0093, 0153).

        :meth:`DeploymentSettings.save` runs the save under the lock and swaps
        the cell to the Deployment that its check built. A refused save is a
        422 that holds one message for each refusal, and a revision that
        moved is a 409; each of them changes nothing. A save that does not
        confirm exactly the keys that it deletes is refused. The response
        holds the new page data.
        """
        save = await _read_save(request)
        if isinstance(save, Response):
            return save
        try:
            caller = caller_of(request)
            outcome = await settings.save(save, caller.actor, caller.role)
        except SecretKeyNotMade as exc:
            return json_message(500, str(exc))
        match outcome:
            case SaveConflict() | SaveRefused():
                return unsaved_answer(outcome)
            case dict() as data:
                return JSONResponse(
                    {"settings": await with_last_changes(request, data)}
                )

    @app.get(LOGO_PATH)
    async def brand_logo(request: Request) -> Response:
        """The stored logo: the PNG that the image decoder wrote, never the
        uploaded file (:func:`brand_png`). The cell holds the logo; the
        settings reach it through :meth:`DeploymentSettings.brand`."""
        logo = settings.brand().logo
        if logo is None:
            return json_message(404, "No logo is set.")
        return brand_png(request, logo.png, logo.digest)

    def add_icon_route(side: int, path: str) -> None:
        @app.get(path, name=f"brand_icon_{side}")
        async def brand_icon(request: Request) -> Response:
            """The tab icon of ``side`` pixels of the stored logo
            (:func:`~katra.brand.logo_icon`), which the decoder makes off the
            event loop, once for each logo and side (:func:`brand_png`). The
            ETag is the SHA-256 of the icon, so a new icon of the same logo
            is a new ETag."""
            logo = settings.brand().logo
            if logo is None:
                return json_message(404, "No logo is set.")
            icon = await asyncio.to_thread(logo_icon, logo, side)
            if icon is None:
                return json_message(404, "The tab icon is not available.")
            return brand_png(request, icon, hashlib.sha256(icon).hexdigest())

    for side, path in ICON_PATHS.items():
        add_icon_route(side, path)

    @app.post("/settings/vendors/{vendor}/test")
    async def test_vendor_access(request: Request, vendor: VendorName) -> Response:
        """Test the access to ``vendor`` with the saved credentials: one
        request that runs no model (#2680). The answer holds the result and
        its words, never a key and never the body of the vendor's answer. Each
        test writes a ``vendor_access_tested`` Audit Record, and the
        ``vendor_tests`` row of the limiter bounds the tests of one account.
        The answer holds the words, the remedy and the login command of the
        result (:func:`~webapp.settings_page.access_answer`). Where a model
        request gave the result, the record and the words name the model. A
        test that works also warns about each binding on ``vendor`` whose
        model writes fewer output tokens than its target, where no block
        states its cap (:meth:`DeploymentSettings.low_ceilings`)."""
        caller = caller_of(request)
        count_or_refuse(
            request,
            "vendor_tests",
            caller.account.owner_id,
            "Too many connection tests. Wait a minute, then test again.",
        )
        async with httpx.AsyncClient(timeout=ACCESS_TIMEOUT_SECONDS) as client:
            outcome = await settings.test_access(vendor, client)
        works = outcome.result == "works"
        low = settings.low_ceilings(vendor) if works else ()
        detail: dict[str, str] = {"vendor": vendor, "result": outcome.result}
        if outcome.model is not None:
            detail["model"] = outcome.model
        entry = AuditEntry(
            event="vendor_access_tested",
            outcome="allowed",
            actor=caller.actor,
            detail=detail,
        )
        emit(await access(request).tables.audit_records.audit(entry))
        return JSONResponse(access_answer(vendor, outcome.result, outcome.model, low))

    @app.delete("/settings/secrets")
    async def reset_secrets(request: Request) -> Response:
        """Clear each vendor key and each client secret, and the stored key ID,
        where no loaded key matches the stored key ID (ADRs 0153, 0154). The
        body types :data:`RESET_WORDS`, and the route's permission needs a
        recent login."""
        body = await json_body(request, MAX_SAVE_BYTES)
        if not isinstance(body, dict) or body.get("confirm") != RESET_WORDS:
            return json_message(400, f"Type '{RESET_WORDS}' to confirm the reset.")
        if not await settings.reset_lost_secrets(caller_of(request).actor):
            return json_message(
                409, "A loaded key matches the stored key ID, so no secret is lost."
            )
        data = await settings.page_data(caller_of(request).role)
        return JSONResponse({"settings": await with_last_changes(request, data)})
