"""Each administration page meets the WCAG 2.2 AA rules of axe-core.

Each case opens one administration page, drives it to one state that a person
reaches, and runs axe-core in each theme at a desktop and a phone width. A
violation of a rule with a WCAG 2.2 AA tag fails the case and names each
element.

``tests/axe/`` holds the axe-core release file, unchanged, and
:func:`test_the_axe_file_is_the_pinned_release` holds it to its digest. The
cases run in headless Chromium, as ``tests/test_browser.py`` says, and fail
where ``REQUIRE_BROWSER=1`` and no browser launches.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.test_browser import (  # noqa: F401
    _new_context,
    _restriction,
    browser,
    serve,
)
from webapp.admin_pages import ADMIN_MENU
from webapp.settings_page import SECTIONS

if TYPE_CHECKING:
    from playwright.sync_api import Page

AXE = Path(__file__).with_name("axe") / "axe.min.js"
AXE_VERSION = "4.14.1"
#: The SHA-256 of ``axe.min.js`` in the npm package ``axe-core@4.14.1``. The
#: package's own list of subresource integrity digests states the same digest.
AXE_SHA256 = "29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c"
#: The axe-core tags of the WCAG 2.0, 2.1 and 2.2 rules of levels A and AA.
#: WCAG 2.2 adds no level A rule that axe-core checks, so it has no
#: ``wcag22a`` tag.
WCAG_22_AA = ("wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa")
THEMES = ("light", "dark")
WIDTHS = (1280, 390)

#: Each violation as one line: the rule, its impact, and each element.
_RUN_AXE = """async (tags) => {
  const { violations } = await axe.run(document, {
    runOnly: { type: "tag", values: tags },
    resultTypes: ["violations"],
  });
  return violations.flatMap((rule) => rule.nodes.map((node) =>
    `${rule.id} (${rule.impact}): ${node.target.join(" ")}: ${node.failureSummary}`));
}"""


def _open_panels(page) -> None:
    """Open each closed disclosure of the page, as a person clicks it."""
    closed = page.locator("details:not([open]) > summary:visible")
    for summary in closed.element_handles():
        summary.click()
    page.wait_for_function(
        "() => ![...document.querySelectorAll('details:not([open]) > summary')]"
        ".some((summary) => summary.checkVisibility())"
    )


def _settings(page) -> None:
    """The page as loaded, with each section that the Settings menu names."""
    page.wait_for_selector("#settings-sections [data-key]")
    for name in SECTIONS:
        page.locator(f"#settings-sections #{name}").wait_for()


def _settings_panels_and_unsaved_rows(page) -> None:
    """Each Advanced panel open, and unsaved rows: a node override and a
    switch, so the rows show their tags and the save bar shows."""
    _settings(page)
    _open_panels(page)
    page.get_by_label("critic/stride runs on", exact=True).select_option(
        label="An override"
    )
    page.get_by_role("switch", name="Compact extraction").click()
    page.locator("#save-bar").wait_for()


def _settings_field_error(page) -> None:
    _settings(page)
    _open_panels(page)
    page.locator("#setting-sampling-base-temperature input").fill("3")
    page.locator("#settings-search").click()
    page.locator("#setting-sampling-base-temperature .field-error").wait_for()


def _settings_refused_row(page) -> None:
    """A save that review independence refuses: the refusal on its row and
    the save-error box."""
    _settings(page)
    _open_panels(page)
    page.get_by_label("Review independence", exact=True).select_option("distinct_model")
    page.click("#save-changes")
    page.locator('[data-key="tiers.review_independence"] [role="alert"]').wait_for()


def _settings_confirmation(page) -> None:
    _settings(page)
    page.get_by_role("switch", name="Compact extraction").click()
    page.click("#save-changes")
    page.locator("dialog.confirm-dialog[open]").wait_for()


def _settings_access_result(page) -> None:
    _settings(page)
    page.locator("#test-openai").click()
    page.locator("#test-result-openai").filter(has_text="Offline mode").wait_for()


def _accounts(page) -> None:
    page.wait_for_selector("#panel-accounts tbody tr")


def _teams(page) -> None:
    page.fill("#team-name", "Payments")
    page.click("#team-create")
    page.wait_for_selector("#teams .team")


def _members_dialog(page) -> None:
    _teams(page)
    page.get_by_role("button", name="Add a member to Payments").click()
    page.locator("#members-dialog[open] #member-suggestions li").first.wait_for()


def _invitations(page) -> None:
    page.evaluate(
        """async () => fetch("/accounts/invitations", {method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({role: "member", note: "For Ada"})})"""
    )
    page.goto("/accounts?tab=invitations")
    page.wait_for_selector("#invitations tr")


def _empty_invitations(page) -> None:
    page.click("#tab-invitations")
    page.locator("#invitations-empty").wait_for()


def _invite_form(page) -> None:
    page.click("#invite-button")
    page.locator("#invite-dialog[open]").wait_for()


def _machine_form(page) -> None:
    page.click("#machine-button")
    page.locator("#machine-dialog[open]").wait_for()


def _account(page) -> None:
    page.wait_for_selector("#account:not([hidden])")


def _source_form(page) -> None:
    page.click("#add-button")
    page.locator("#source-dialog[open]").wait_for()


def _frameworks_restriction(page) -> None:
    _restriction(page)
    page.locator("#save-bar").wait_for()


def _audit(page) -> None:
    page.wait_for_selector("#audit-list tr td")


def _audit_one_record(page) -> None:
    page.wait_for_selector("#audit-one:not([hidden])")


def _audit_no_match(page) -> None:
    page.locator("#audit-empty").wait_for()


def _loaded(page) -> None:
    page.wait_for_load_state("networkidle")


#: Each state of the Settings page that a case checks: its path and the step
#: that leads to it.
SETTINGS_STATES: dict[str, tuple[str, Callable[[Page], None]]] = {
    "settings": ("/settings", _settings),
    "settings, panels open, unsaved rows": (
        "/settings",
        _settings_panels_and_unsaved_rows,
    ),
    "settings, field error": ("/settings", _settings_field_error),
    "settings, refused row": ("/settings", _settings_refused_row),
    "settings, save confirmation": ("/settings", _settings_confirmation),
    "settings, test connection result": ("/settings", _settings_access_result),
}
#: Each state of each other administration page that a case checks.
STATES: dict[str, tuple[str, Callable[[Page], None]]] = {
    "accounts": ("/accounts", _accounts),
    "accounts, teams tab": ("/accounts?tab=teams", _teams),
    "accounts, add a member dialog": ("/accounts?tab=teams", _members_dialog),
    "accounts, invitations tab": ("/accounts", _invitations),
    "accounts, empty invitations tab": ("/accounts", _empty_invitations),
    "accounts, invitation form": ("/accounts", _invite_form),
    "accounts, machine account form": ("/accounts", _machine_form),
    "account": ("/accounts/operator", _account),
    "sign-in": ("/sign-in", _loaded),
    "sign-in, OIDC source form": ("/sign-in", _source_form),
    "frameworks": ("/frameworks", _loaded),
    "frameworks, restriction": ("/frameworks", _frameworks_restriction),
    "audit": ("/audit", _audit),
    "audit, one record": ("/audit?record=1", _audit_one_record),
    "audit, no match": (
        "/audit?since=2000-01-01T00:00:00Z&until=2000-01-02T00:00:00Z",
        _audit_no_match,
    ),
}


def test_the_axe_file_is_the_pinned_release():
    script = AXE.read_bytes()
    assert hashlib.sha256(script).hexdigest() == AXE_SHA256
    assert script.startswith(f"/*! axe v{AXE_VERSION}\n".encode())


@pytest.mark.settings_page
def test_the_states_reach_each_page_of_the_settings_menu():
    """Each entry of the Settings menu opens a page that a state checks."""
    menu = {path.split("#")[0] for _, entries in ADMIN_MENU for _, path in entries}
    states = (SETTINGS_STATES | STATES).values()
    checked = {path.split("?")[0] for path, _ in states}
    assert menu <= checked


@pytest.mark.settings_page
@pytest.mark.parametrize("state", SETTINGS_STATES)
def test_the_settings_page_has_no_wcag_22_aa_violation(browser, tmp_path, state):  # noqa: F811
    """axe-core finds no violation of a WCAG 2.2 AA rule in ``state``, in
    each theme, at each width."""
    _assert_no_state_violation(browser, tmp_path, *SETTINGS_STATES[state])


@pytest.mark.parametrize("state", STATES)
def test_an_administration_page_has_no_wcag_22_aa_violation(browser, tmp_path, state):  # noqa: F811
    """axe-core finds no violation of a WCAG 2.2 AA rule in ``state``, in
    each theme, at each width."""
    _assert_no_state_violation(browser, tmp_path, *STATES[state])


def _assert_no_state_violation(
    chromium, tmp_path, path: str, step: Callable[[Page], None]
) -> None:
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    _assert_no_violation(chromium, app, path, step)


def _folded(page) -> None:
    _settings(page)
    page.click("#sidebar-toggle")
    page.wait_for_selector(".workspace.sidebar-collapsed")


@pytest.mark.settings_page
@pytest.mark.parametrize("step", [_settings, _folded])
def test_the_sidebar_logo_has_no_wcag_22_aa_violation(browser, tmp_path, step):  # noqa: F811
    """A page with a logo in the sidebar, open and folded (#2725)."""
    from tests.test_browser import logo_app

    app, _ = logo_app(tmp_path, 128, 64)
    _assert_no_violation(browser, app, "/settings", step)


def _assert_no_violation(
    chromium, app, path: str, step: Callable[[Page], None]
) -> None:
    """Run axe-core on ``path`` of ``app`` after ``step``, in each theme at
    each width, and fail on each violation and each script error."""
    found: dict[str, list[str]] = {}
    errors: list[str] = []
    for url in serve(app):
        # The page's policy refuses an inline script that it does not
        # stamp, so the context lets the test add axe-core.
        context = _new_context(
            chromium,
            url,
            bypass_csp=True,
            reduced_motion="reduce",
            viewport={"width": WIDTHS[0], "height": 900},
        )
        try:
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(path)
            step(page)
            page.add_script_tag(path=AXE)
            for theme in THEMES:
                page.evaluate("(theme) => katraTheme.choose(theme)", theme)
                for width in WIDTHS:
                    page.set_viewport_size({"width": width, "height": 900})
                    found[f"{theme}, {width} px"] = page.evaluate(
                        _RUN_AXE, list(WCAG_22_AA)
                    )
        finally:
            context.close()
    assert errors == [], f"the page raised: {errors}"
    violations = {case: lines for case, lines in found.items() if lines}
    assert not violations, "\n".join(
        f"{case}: {line}" for case, lines in violations.items() for line in lines
    )
