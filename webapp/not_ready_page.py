"""The answer of the web app while the cell is empty (ADR 0152): the plain
page, the diagnostic page that shows the faults of the Settings and the place
of their repair, and the ``not-ready`` message of each other route."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from katra import ConfigError
from katra.authorization import caller_of, held
from katra.brand import Brand
from katra.config_files import stored_secret
from katra.model_tiers import ModelTierConfig
from katra.vendors import (
    CREDENTIAL_MODE_NOTES,
    VendorName,
    missing_sdk,
    vendor_for,
)
from webapp.cell import Cell, CellEmpty, Startup
from webapp.login import shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    RenderedPage,
    brand_of,
    client_scripts,
    escape,
    render,
    response,
)
from webapp.settings_page import section_path
from webapp.settings_save import build_failure

#: The diagnostic page and the plain page of a ``member`` while the cell is
#: empty run only the sidebar script, for "Log out".
_NOT_READY_GRANTS = Grants(script=True, style=True, connect=True)

_NOT_READY_PAGE = (Path(__file__).parent / "not_ready.html").read_text(encoding="utf-8")

_DIAGNOSTIC_PAGE = (Path(__file__).parent / "diagnostic.html").read_text(
    encoding="utf-8"
)


def add_not_ready_handler(app: FastAPI, cell: Cell) -> None:
    """Answer each :class:`~webapp.cell.CellEmpty` of a route of ``app`` with
    :func:`not_ready`."""

    async def cell_empty(request: Request, _: CellEmpty) -> Response:
        return await not_ready(cell, request)

    app.exception_handler(CellEmpty)(cell_empty)


async def not_ready(cell: Cell, request: Request) -> Response:
    """The answer of a route that needs the Deployment while the cell is
    empty (ADR 0152). A page of a new install, where no tier names a
    vendor yet, sends a caller whose role holds ``settings.change`` to
    the Models and vendors section of the Settings page (``303``). Else a page
    answers ``503``: with the diagnostic page for a caller whose role
    holds ``settings.read`` where the Deployment failed, because that page
    shows the faults of the Settings and the place of their repair, and
    with the plain page for each other caller. Each other route answers
    ``503`` with the reason ``not-ready``, and its message names the error
    only for a caller whose role holds ``settings.read``. A page is a
    route whose response class is HTML. The plain page and the plain
    message name no vendor, no variable and no error. The ``ready``
    dependency of :func:`~webapp.main.create_app` and a route that finds the
    cell empty at its read both answer with it."""
    permissions = held(caller_of(request).role)
    reads_settings = "settings.read" in permissions
    new_install = cell.shape() == "no_vendor"
    brand = brand_of(request)
    route = request.scope.get("route")
    if getattr(route, "response_class", None) is HTMLResponse:
        if new_install and "settings.change" in permissions:
            return RedirectResponse(section_path("models"), status_code=303)
        page = (
            diagnostic_page(cell.startup, cell.env, brand)
            if reads_settings and not new_install
            else render(
                _NOT_READY_PAGE,
                _NOT_READY_GRANTS,
                brand=brand,
                script=client_scripts("sidebar.js", "service_answer.js"),
                workspace_style=WORKSPACE_STYLE,
                sidebar=SIDEBAR,
                theme=THEME_SCRIPT,
            )
        )
        return response(shown(page, request), status_code=503)
    words = (
        f"{brand.name} is not ready: {cell.error()}. Repair it on the Settings page."
        if reads_settings
        else f"{brand.name} is not ready. Ask an administrator."
    )
    return JSONResponse({"message": words, "reason": "not-ready"}, status_code=503)


def diagnostic_page(
    state: Startup, env: Mapping[str, str], brand: Brand
) -> RenderedPage:
    """The fail-closed page that replaces a work page where the Deployment
    did not build, in the app of the **Brand** ``brand``.

    It says what failed and links to the place of the repair
    (:func:`~webapp.settings_save.build_failure`). It lists the vendor that
    the config selects and that vendor's **full** required set with the unset
    ones marked: presence only. The raised message is in a closed disclosure;
    these errors name the variable, never its value.

    There is no retry button: an environment variable cannot change inside a
    running process. A save on the Settings page that passes fills the cell,
    and the page names a restart for a variable of the process environment.
    """
    error = (
        state.error
        if state.error is not None
        else ConfigError("the Deployment is not built")
    )
    failure, place = build_failure(error)
    repair = (
        ""
        if place is None
        else f'<p>Open <a id="repair-link" href="{escape(place[1])}">'
        f"{escape(place[0])}</a> and correct it.</p>"
    )
    return render(
        _DIAGNOSTIC_PAGE,
        _NOT_READY_GRANTS,
        brand=brand,
        script=client_scripts("sidebar.js", "service_answer.js"),
        failure=escape(failure),
        repair=repair,
        message=escape(str(error)),
        # Where the tier config did not load, no vendor is known, and the page
        # names none: a guess would reinstate the privileged default that the
        # config does not ship.
        vendors=""
        if state.loaded is None
        else vendor_sections(state.loaded.config, env),
        workspace_style=WORKSPACE_STYLE,
        sidebar=SIDEBAR,
        theme=THEME_SCRIPT,
    )


def vendor_sections(tiers: ModelTierConfig, env: Mapping[str, str]) -> str:
    """Each bound vendor's declared mode and required variables, set or unset.

    ``required_env_vars`` comes from the same registry entry that performs the
    check, so this cannot drift from what actually failed — and it lists the
    vendor's *whole* set, because ``Vendor._require`` raises on the first
    missing one and a reader would otherwise discover them one restart at a
    time.

    **Bound to the tiers a node points at.** A tier no node points at builds no
    adapter and needs no credential, so listing every tier would show a
    deployment whose unused ``review`` tier names a second vendor that vendor's
    variables marked NOT SET and its client library to install. None of it is
    needed, and the page is the one surface where being wrong about that sends
    an operator on a detour. ``ModelTierConfig.bound_vendors`` is the reader the
    build uses, so the page and the build read one rule.

    The mode is **reported, never resolved**. Under a mode that passes no
    credential material, the only way to find out whether an identity exists is
    to ask for one — which is a network call on page render, and it reaches the
    instance metadata service. So this page says what the deployment declared
    and what the platform has to supply, and leaves the answer to a run.

    The client library a vendor's provider needs is reported beside its
    variables, from the same table the build-time gate reads. Without that row
    the page would mark every variable "set" while the run still failed at bind
    time, which is exactly the drift this section exists not to have.
    """
    sections = []
    for vendor in tiers.bound_vendors:
        mode = tiers.credential_mode(vendor)
        items = "\n".join(
            _env_var_item(var, _is_set(env, var))
            for var in vendor_for(vendor).required_env_vars(mode)
        )
        sections.append(
            f"<h3>{escape(vendor)}</h3>\n"
            f"<p>Credential mode: <code>{escape(mode.value)}</code>. "
            f"{escape(CREDENTIAL_MODE_NOTES[mode])}</p>\n"
            f"<ul>{items}{_sdk_item(vendor)}</ul>"
        )
    if not sections:
        return ""
    return (
        '<section class="vendor-needs"><h2>What each vendor needs</h2>'
        + "\n".join(sections)
        + "</section>"
    )


def _sdk_item(vendor: VendorName) -> str:
    """One row for the client library this vendor needs, or nothing.

    A vendor whose provider needs no library gets no row: an empty statement
    reads as a missing one, and the section is a list of what an operator has
    to arrange.
    """
    sdk = vendor_for(vendor).sdk
    if sdk is None:
        return ""
    installed = missing_sdk(vendor) is None
    css_class, label = (
        ("muted", "installed") if installed else ("field-error", "NOT INSTALLED")
    )
    return (
        f"<li><code>{escape(sdk.module)}</code> "
        f'<span class="{css_class}">{label}</span> — '
        f"<code>pip install katra[{escape(sdk.extra)}]</code></li>"
    )


def _is_set(env: Mapping[str, str], var: str) -> bool:
    """Whether ``env`` sets ``var``, or holds the stored secret of ``var``
    (:func:`~katra.config_files.stored_secret`)."""
    return stored_secret(env, var) is not None or bool(env.get(var, "").strip())


def _env_var_item(var: str, is_set: bool) -> str:
    """One variable's row — presence only, never the value (OWASP A09)."""
    css_class, label = ("muted", "set") if is_set else ("field-error", "NOT SET")
    return (
        f'<li><code>{escape(var)}</code> <span class="{css_class}">{label}</span></li>'
    )
