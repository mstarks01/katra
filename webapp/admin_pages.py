"""The administration pages of the web app, with the banners that an
administration page shows."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from katra.account_model import SESSION_IDLE_VAR, SESSION_LIFETIME_VAR, SessionTimeouts
from katra.account_tables import AccountTables
from webapp.audit_page import event_groups, record_read
from webapp.cell import Cell, CellShape
from webapp.login import Access, shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    RenderedPage,
    brand_of,
    client_scripts,
    display_name,
    escape,
    render,
    response,
    script_json,
)
from webapp.settings_page import (
    FRAMEWORKS_PATH,
    SECTIONS,
    SIGN_IN_PATH,
    Section,
    section_path,
    section_place,
)

#: An administration page calls its own JSON routes, such as
#: ``/accounts/list`` and the routes that make a Machine Account.
_ACCOUNTS_GRANTS = Grants(script=True, style=True, connect=True)

_ACCOUNTS_PAGE = (Path(__file__).parent / "accounts.html").read_text(encoding="utf-8")
_SIGN_IN_PAGE = (Path(__file__).parent / "sign_in.html").read_text(encoding="utf-8")
_ACCOUNT_PAGE = (Path(__file__).parent / "account.html").read_text(encoding="utf-8")
_AUDIT_PAGE = (Path(__file__).parent / "audit.html").read_text(encoding="utf-8")
_FRAMEWORKS_PAGE = (Path(__file__).parent / "frameworks.html").read_text(
    encoding="utf-8"
)


#: The page of the Deployment group that follows each section of the Settings
#: page in the menu, as its label and its path, or ``None``.
_PAGE_AFTER: dict[Section, tuple[str, str] | None] = {
    "models": None,
    "analysis": ("Frameworks", FRAMEWORKS_PATH),
    "limits": None,
    "brand": None,
    "environment": None,
    "reader": None,
}


def _deployment_entries() -> tuple[tuple[str, str], ...]:
    """Each section of the Settings page, followed by its page of
    :data:`_PAGE_AFTER`."""
    entries = []
    for name, section in SECTIONS.items():
        entries.append((section.heading, section_path(name)))
        page = _PAGE_AFTER[name]
        if page is not None:
            entries.append(page)
    return tuple(entries)


#: The Settings menu that each administration page shows at the left of its
#: content: each group with its entries, as a label and the path it opens.
#: The Deployment entries open each section of the Settings page, from
#: :data:`~webapp.settings_page.SECTIONS`, and each page of
#: :data:`_PAGE_AFTER` (:func:`_deployment_entries`).
ADMIN_MENU: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Deployment",
        _deployment_entries(),
    ),
    (
        "People and access",
        (
            ("Accounts and Teams", "/accounts"),
            ("Sign-in", SIGN_IN_PATH),
        ),
    ),
    ("Records", (("Audit", "/audit"),)),
)


def admin_menu(current: str | None) -> str:
    """The markup of :data:`ADMIN_MENU`. The entry that opens the path
    ``current`` carries ``aria-current="page"``. The Settings page gives
    ``None``: its entries are places on that page, so none is the page.
    A path that no entry opens raises :class:`ValueError`."""
    paths = {path for _, entries in ADMIN_MENU for _, path in entries}
    if current is not None and current not in paths:
        raise ValueError(f"no entry of the Settings menu opens {current}")
    marked = ' aria-current="page"'
    groups = []
    for number, (group, entries) in enumerate(ADMIN_MENU):
        links = "".join(
            f'<li><a href="{path}"{marked * (path == current)}>{label}</a></li>'
            for label, path in entries
        )
        groups.append(
            f'<p class="admin-menu-group" id="admin-menu-{number}">{group}</p>'
            f'<ul aria-labelledby="admin-menu-{number}">{links}</ul>'
        )
    return (
        '<nav id="admin-menu" class="admin-menu" aria-label="Settings pages">'
        f"{''.join(groups)}</nav>"
    )


def admin_banners(
    timeouts: SessionTimeouts,
    brand_name: str,
    *,
    engine: CellShape | None,
    audit_break: int | None,
    pending_sources: int,
) -> str:
    """The banners of an administration page of the app of the display name
    ``brand_name``, as markup: one where a session
    timeout is outside its range, one where no tier names a vendor yet, one
    where the Deployment does not load (ADR 0152), one where the last chain check found the Audit Record
    ``audit_break`` changed or missing (ADR 0145), and one while a new
    identity source waits for its test login, with the one action that keeps
    it (a Pending Change, ADR 0144). The Settings page shows the error of the
    state of the engine itself, so it gives ``None``."""
    banners = []
    if pending_sources:
        banners.append(
            f"New identity sources that wait for a test login: {pending_sources}."
            f' Run it on the <a href="{SIGN_IN_PATH}">Sign-in page</a>.'
        )
    if timeouts.refused:
        hours = _minutes(timeouts.lifetime) // 60
        in_force = {
            SESSION_IDLE_VAR: f"{_minutes(timeouts.idle)} minutes idle",
            SESSION_LIFETIME_VAR: f"{hours} hour{'s' * (hours != 1)} in all",
        }
        values = " and ".join(in_force[var] for var in timeouts.refused)
        banners.append(
            "A session timeout is outside its range, so each session takes the"
            f" strictest value: {values}."
            f" Correct {escape(' and '.join(timeouts.refused))} in the process"
            f' environment or on the <a href="{SIGN_IN_PATH}#sessions">Sign-in'
            " page</a>."
        )
    if engine == "no_vendor":
        words, path = section_place("models")
        banners.append(
            f"{escape(brand_name)} has no model yet. Choose a vendor and a model for each tier"
            f' in <a href="{path}">{words}</a>.'
        )
    if engine == "failed":
        banners.append(
            "The Deployment does not load, so no analysis can run. Repair it on"
            ' the <a href="/settings">Settings page</a>.'
        )
    if audit_break is not None:
        banners.append(
            f"The audit chain breaks at record {int(audit_break)}: a record changed"
            f" or went missing outside {escape(brand_name)}. Compare the records with the copy"
            ' in your log system, and check the chain again on the <a href="/audit">'
            "Audit page</a>."
        )
    return "".join(
        f'<div class="problem" role="status">{banner}</div>' for banner in banners
    )


def _minutes(span: timedelta) -> int:
    return int(span.total_seconds()) // 60


async def page_banners(
    gate: Access, brand_name: str, *, engine: CellShape | None
) -> str:
    """The banners of an administration page (:func:`admin_banners`), from the
    session timeouts, the last audit chain check and the identity sources that
    the guard reads."""
    return admin_banners(
        gate.timeouts,
        brand_name,
        engine=engine,
        audit_break=await gate.tables.audit_records.audit_break(),
        pending_sources=await _pending_sources(gate.tables),
    )


async def _pending_sources(tables: AccountTables) -> int:
    """How many new identity sources for people wait for a test login."""
    return sum(
        1
        for source in await tables.identity_sources.identity_sources()
        if source.waits_for_test_login
    )


def add_admin_page_routes(app: FastAPI, cell: Cell, gate: Access) -> None:
    """Add the administration pages to ``app``. Each page reads its data from
    its own JSON routes."""

    async def admin_page(
        request: Request, template: str, current: str, *scripts: str, **fields: str
    ) -> RenderedPage:
        """An administration page with its banners (ADRs 0144, 0145, 0152)
        and the Settings menu, with the entry of the path ``current`` marked.
        The page reads its data from its own JSON routes."""
        return render(
            template,
            _ACCOUNTS_GRANTS,
            brand=brand_of(request),
            script=client_scripts(
                "dom.js", "sidebar.js", "service_answer.js", *scripts
            ),
            banners=await page_banners(
                gate, display_name(request), engine=cell.shape()
            ),
            admin_menu=admin_menu(current),
            workspace_style=WORKSPACE_STYLE,
            sidebar=SIDEBAR,
            theme=THEME_SCRIPT,
            **fields,
        )

    @app.get(SIGN_IN_PATH, response_class=HTMLResponse)
    async def sign_in_page(request: Request) -> Response:
        """The Sign-in page: the identity sources (ADRs 0137, 0144) and the
        session timeouts. It reads the sources from ``/identity-sources/list``
        and the timeouts from ``/sign-in/sessions``."""
        return response(
            shown(
                await admin_page(
                    request,
                    _SIGN_IN_PAGE,
                    SIGN_IN_PATH,
                    "passkey.js",
                    "recent_login.js",
                    "confirm_dialog.js",
                    "leave_guard.js",
                    "save_flow.js",
                    "sign_in.js",
                ),
                request,
            )
        )

    @app.get("/accounts", response_class=HTMLResponse)
    async def accounts_page(request: Request) -> Response:
        """The Accounts and Teams page, in three tabs: each account with the
        API Keys of each Machine Account (ADRs 0146, 0151), each Team (ADR
        0148), and the open Invitations (ADR 0137). The page reads them from
        ``/accounts/list`` and ``/teams/list``."""
        return response(
            shown(
                await admin_page(
                    request,
                    _ACCOUNTS_PAGE,
                    "/accounts",
                    "passkey.js",
                    "recent_login.js",
                    "confirm_dialog.js",
                    "leave_guard.js",
                    "save_flow.js",
                    "accounts.js",
                ),
                request,
            )
        )

    @app.get("/teams")
    async def teams_page() -> Response:
        """``/teams`` leads to the Teams tab of the Accounts and Teams page."""
        return RedirectResponse("/accounts?tab=teams", status_code=308)

    @app.get("/audit", response_class=HTMLResponse)
    async def audit_page(request: Request) -> Response:
        """The Audit page: the Audit Records of the filter in its URL, its
        filters, the export and the chain check (ADR 0145). The page sends
        its URL query to ``/audit/records``, which checks it and reads the
        rows."""
        await record_read(request)
        groups = script_json(event_groups(display_name(request)))
        return response(
            shown(
                await admin_page(
                    request,
                    _AUDIT_PAGE,
                    "/audit",
                    "passkey.js",
                    "recent_login.js",
                    "confirm_dialog.js",
                    "save_flow.js",
                    "audit.js",
                    groups=groups,
                ),
                request,
            )
        )

    @app.get("/accounts/{owner_id}", response_class=HTMLResponse)
    async def account_page(owner_id: str, request: Request) -> Response:
        """The page of one account: its role, its ways in, its sessions and
        the disable (ADRs 0137, 0143). The page holds the escaped account ID,
        and reads the account from ``/accounts/{owner_id}/detail``."""
        return response(
            shown(
                await admin_page(
                    request,
                    _ACCOUNT_PAGE,
                    "/accounts",
                    "passkey.js",
                    "recent_login.js",
                    "confirm_dialog.js",
                    "leave_guard.js",
                    "save_flow.js",
                    "account.js",
                    owner=escape(owner_id),
                ),
                request,
            )
        )

    @app.get(FRAMEWORKS_PATH, response_class=HTMLResponse)
    async def frameworks_page(request: Request) -> Response:
        """The Frameworks page: one section for each framework of the
        registry, whether the Deployment carries it and who can run it, with
        one save (ADRs 0148, 0171)."""
        return response(
            shown(
                await admin_page(
                    request,
                    _FRAMEWORKS_PAGE,
                    FRAMEWORKS_PATH,
                    "passkey.js",
                    "recent_login.js",
                    "confirm_dialog.js",
                    "leave_guard.js",
                    "save_flow.js",
                    "frameworks.js",
                ),
                request,
            )
        )
