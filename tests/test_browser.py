"""Every page script in a real browser: headless Chromium through Playwright.

The first-run pages are driven through each step that sends answers. The review
and sitting pages are loaded once each, and fail on a script error or on a page
that draws nothing from its data.

The other page tests run the scripts under ``node`` with a stand-in DOM. These
serve the app over HTTP and drive its pages as a person would, so they also
catch what a stand-in cannot: a script error in a real engine, a request the
browser shapes differently, a page that never reaches its next state.

They need the ``browser`` dependency group and Chromium (``uv sync --group
browser`` and ``uv run playwright install chromium``). Without them they skip,
except where ``REQUIRE_BROWSER=1``, as in CI, where a missing browser fails
rather than lets the check pass without running.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from evals.harness.bundle import read_report
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from katra.analysis import through_paths
from katra.answer_sets import AnswerSet
from katra.assertions import ABSENT, Assertion, AssertionCatalog, Subject
from katra.basis import unbased_attributes
from katra.brand import DEFAULT_BRAND, DEFAULT_NAME
from katra.claims import FrameworkName
from katra.frameworks import PACKAGES
from katra.graph_api import RecordGraph
from katra.images import IMAGE_EXTENSIONS, Size, png_size
from katra.jobs import Checkpoint, PipelineAwaiting, PipelineCompleted
from katra.owner_files import IMAGE_FORMAT, NOT_UTF_8
from katra.report_marks import ADDED_BY_ANALYST, UNBASED_ATTRIBUTE
from katra.retry import CallPlace, FailureKind
from katra.sources import DEFAULT_DESCRIPTION_LABEL, FORMATS
from katra.system_model import (
    Assumption,
    SystemModel,
    derive_element_id,
    make_element_id,
)
from katra.vendors import VENDORS
from tests import test_webapp_questions as web
from tests.factories import ALONE, DESCRIPTION_TEXT, FIREWALL, HANG_SECONDS, drawn_model
from tests.test_webapp import CARRIED
from webapp.page import WORKSPACE_STYLE
from webapp.progress import STEP_WORDS

tiers = web.tiers

REQUIRED = os.environ.get("REQUIRE_BROWSER") == "1"


def _unavailable(reason: str) -> None:
    if REQUIRED:
        pytest.fail(f"REQUIRE_BROWSER=1, and {reason}")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def browser():
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        _unavailable("Playwright is not installed: uv sync --group browser")
    with sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch()
        except Error as error:
            _unavailable(f"Chromium did not launch: {error}")
        yield chromium
        chromium.close()


@pytest.fixture
def served(tiers):
    """The first-run app over a pausing stub run, served on a free local port."""
    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    yield from serve(app)


def logged_in(app):
    """``app`` with the cookie of a seeded administrator Session on each
    request that sends none, where ``app`` is the web app (ADR 0139). The
    browser tests drive the pages, not the login. :func:`log_in_as` changes
    the Session that the cookie names."""
    gate = getattr(app.state, "access", None)
    if gate is None:
        return app
    from webapp.login import SESSION_COOKIE

    log_in_as(app, "operator")

    async def with_cookie(scope, receive, send):
        if scope["type"] == "http":
            headers = list(scope["headers"])
            if not any(SESSION_COOKIE.encode() in value for _, value in headers):
                cookie = f"{SESSION_COOKIE}={app.state.test_session}"
                headers.append((b"cookie", cookie.encode()))
            scope = {**scope, "headers": headers}
        await app(scope, receive, send)

    return with_cookie


def log_in_as(app, owner_id: str) -> None:
    """Give the browser of ``app`` a new administrator Session of
    ``owner_id``, as a new login does."""
    from tests.factories import seed_login

    with ThreadPoolExecutor(max_workers=1) as pool:
        app.state.test_session = pool.submit(
            asyncio.run, seed_login(app.state.access.tables.accounts, owner_id)
        ).result()


def end_sessions(app) -> None:
    """End each Session of ``app``'s store, as a timeout does."""
    from sqlalchemy import delete

    from katra.sql_store import sessions as sessions_table

    async def run():
        async with app.state.access.tables.accounts._transaction(
            writes=True
        ) as connection:
            await connection.execute(delete(sessions_table))

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, run()).result()


def delayed(app):
    """``app``, which answers each HTTP request ``BROWSER_DELAY_MS`` late
    where that variable is set. A run with a delay finds each read of the
    page that does not wait for the fetch that fills it."""
    delay = int(os.environ.get("BROWSER_DELAY_MS", "0")) / 1000
    if not delay:
        return app

    async def late(scope, receive, send):
        if scope["type"] == "http":
            await asyncio.sleep(delay)
        await app(scope, receive, send)

    return late


def serve(app, *, log_in: bool = True):
    """Serve ``app`` on a free local port; yields its base URL. With
    ``log_in``, each request with no cookie carries a seeded administrator
    Session (:func:`logged_in`)."""
    try:
        import uvicorn
    except ImportError:
        _unavailable("uvicorn is not installed: uv sync --group browser")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            delayed(logged_in(app) if log_in else app),
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + HANG_SECONDS
    while not server.started:
        assert time.monotonic() < deadline, "the app did not start"
        time.sleep(0.05)
    yield f"http://localhost:{port}"
    server.should_exit = True
    thread.join(5)


def _new_context(browser, served: str, **options):
    """A browser context on the app at ``served``, with each Playwright
    context option in ``options``. BROWSER_TIMEOUT_MS shortens each wait, for
    a run that expects tests to fail, such as the run of new tests against the
    code before a change."""
    context = browser.new_context(base_url=served, **options)
    if timeout := os.environ.get("BROWSER_TIMEOUT_MS"):
        context.set_default_timeout(int(timeout))
    return context


def confirmation(page):
    """The open confirmation dialog of ``page`` (confirm_dialog.js)."""
    dialog = page.locator("dialog.confirm-dialog[open]")
    dialog.wait_for()
    return dialog


def in_view(page, selector: str) -> bool:
    """Whether the element of ``selector`` is shown and lies inside the
    window."""
    return page.evaluate(
        """(selector) => {
            const box = document.querySelector(selector).getBoundingClientRect();
            return box.height > 0 && box.top >= 0 && box.bottom <= innerHeight;
        }""",
        selector,
    )


def save_settings(page) -> str:
    """Click "Check and save" on the Settings page, tick each key that the
    confirmation says the save deletes, and confirm the save. The text of the
    confirmation."""
    page.click("#save-changes")
    dialog = confirmation(page)
    said = dialog.inner_text()
    for box in dialog.get_by_role("checkbox").all():
        box.check()
    dialog.locator(".dialog-actions button").last.click()
    return said


@pytest.fixture
def page(browser, served):
    """A fresh page on the app's form; every script error fails the test."""
    context = _new_context(browser, served)
    opened = context.new_page()
    errors: list[str] = []
    opened.on("pageerror", lambda error: errors.append(str(error)))
    opened.goto("/")
    yield opened
    context.close()
    assert errors == [], f"the page raised: {errors}"


def _post_to_answer(response) -> bool:
    return "/answer/" in response.url and response.request.method == "POST"


def saved(page) -> None:
    """Wait until the page says every answer is saved."""
    page.wait_for_function(
        "() => document.querySelector('#save-status').dataset.state === 'saved'"
    )


def choose(page, locator, value: str) -> None:
    """Choose ``value`` in ``locator``, which the page saves at once, and wait
    for the save to land."""
    with page.expect_response(_post_to_answer) as done:
        locator.select_option(value)
    assert done.value.ok, done.value.text()
    saved(page)


def open_groups(page) -> None:
    """Open each shown question group, as a submitter clicks its heading."""
    for summary in page.query_selector_all(".question-group:not([open]) > summary"):
        if summary.is_visible():
            summary.click()


def open_frameworks(page) -> None:
    """Open the frameworks menu, so its rows take a tick."""
    if page.get_attribute("#frameworks-toggle", "aria-expanded") == "false":
        page.click("#frameworks-toggle")


def close_frameworks(page) -> None:
    """Close the frameworks menu, which lies over the column under it."""
    page.press("#frameworks-toggle", "Escape")


def pause(page, opened: bool = True) -> None:
    """Submit a description that asks questions, wait for the list, and open
    its groups unless ``opened`` is false."""
    if not page.locator("#analysis-name").input_value():
        page.fill("#analysis-name", "Test analysis")
    page.fill("#description", "A web app talks to a database.")
    page.check("#ask")
    if not page.locator('input[name="framework"]:checked').count():
        open_frameworks(page)
        for framework in page.locator('input[name="framework"]').all():
            framework.check()
        close_frameworks(page)
    page.click("#go")
    page.wait_for_selector("#asked", state="visible")
    if opened:
        open_groups(page)


def test_entry_validates_its_name_framework_and_description_limit(page):
    assert page.locator("#analysis-name").get_attribute("required") is not None
    before = int(page.locator("#description").get_attribute("data-max-bytes"))
    assert f"{before:,} bytes remaining" in page.inner_text("#description-remaining")
    page.fill("#analysis-name", "Test analysis")
    page.fill("#description", "A")
    assert f"{before - 1:,} bytes remaining" in page.inner_text(
        "#description-remaining"
    )
    page.click("#go")
    assert page.inner_text("#problem") == "Please select a framework."


def test_a_form_that_opens_past_the_description_limit_says_so(page):
    """The form script reads the length of a description that the page holds
    when it loads, and states that it is too long."""

    def past_the_limit(route) -> None:
        html = route.fetch().text()
        html = re.sub(
            r'(id="description"[^>]*data-max-bytes=")\d+', r"\g<1>1", html, count=1
        )
        html = html.replace("required></textarea>", "required>ab</textarea>", 1)
        route.fulfill(body=html, content_type="text/html")

    page.route(re.compile(r"/$"), past_the_limit)
    page.reload()
    note = page.locator("#description-remaining")
    assert "too long" in note.inner_text()
    assert "field-error" in note.get_attribute("class")


@pytest.mark.settings_page
def test_sidebar_collapses_and_stays_collapsed_on_settings(page):
    page.click("#sidebar-toggle")
    assert "sidebar-collapsed" in page.locator(".workspace").get_attribute("class")
    assert (
        page.locator("#sidebar-toggle").get_attribute("aria-label") == "Expand sidebar"
    )
    page.goto("/settings")
    assert "sidebar-collapsed" in page.locator(".workspace").get_attribute("class")
    # A collapsed link shows only its icon, and keeps its name and a title.
    settings = page.get_by_role("link", name="Settings")
    assert settings.locator(".nav-icon").is_visible()
    assert settings.locator(".nav-label").bounding_box()["width"] <= 1
    assert settings.get_attribute("title") == "Settings"
    page.click("#sidebar-toggle")
    assert settings.locator(".nav-label").bounding_box()["width"] > 1
    assert settings.get_attribute("title") is None
    assert (
        page.locator("#sidebar-toggle").get_attribute("aria-label")
        == "Collapse sidebar"
    )


@pytest.mark.settings_page
def test_the_theme_switch_sets_the_theme_on_every_page(page):
    """The sidebar's theme switch sets the theme, its pressed button names the
    theme the page shows, and each page the reader opens next draws in it."""
    page.emulate_media(color_scheme="light")
    light_button = page.get_by_role("button", name="Light theme")
    dark_button = page.get_by_role("button", name="Dark theme")
    assert light_button.get_attribute("aria-pressed") == "true"
    assert dark_button.get_attribute("aria-pressed") == "false"
    canvas = "getComputedStyle(document.body).backgroundColor"
    light = page.evaluate(canvas)
    dark_button.click()
    assert dark_button.get_attribute("aria-pressed") == "true"
    assert light_button.get_attribute("aria-pressed") == "false"
    dark = page.evaluate(canvas)
    assert dark != light
    for path in ("/settings", "/files", "/controls"):
        page.goto(path)
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert page.evaluate(canvas) == dark
        assert (
            page.get_by_role("button", name="Dark theme").get_attribute("aria-pressed")
            == "true"
        )
    page.get_by_role("button", name="Light theme").click()
    page.goto("/")
    assert page.evaluate(canvas) == light


def test_a_log_out_that_gets_no_answer_keeps_the_page_and_says_so(page):
    """ "Log out" sends through ``sendRequest``: a request that gets no
    answer keeps the page, opens the sidebar and shows that the app did not
    answer."""
    page.click("#sidebar-toggle")
    page.route("**/logout", lambda route: route.abort())
    url = page.url

    page.click("#logout")

    page.wait_for_selector("#logout-problem:has-text('The app did not answer')")
    assert page.url == url
    assert page.get_attribute("#sidebar-toggle", "aria-expanded") == "true"


@pytest.mark.settings_page
def test_settings_is_the_last_entry_and_the_theme_at_the_foot(page):
    """Settings is the one administration entry of the sidebar, the theme
    switch and "Log out" are at the foot of the sidebar, and the foot stays at
    the bottom of the window as the page scrolls."""
    page.set_viewport_size({"width": 1280, "height": 800})
    menu_links = page.locator("#sidebar-navigation a")
    hrefs = [link.get_attribute("href") for link in menu_links.all()]
    assert hrefs[-1] == "/settings"
    assert "/accounts" not in hrefs
    foot = page.locator(".sidebar-foot")
    assert foot.get_by_role("link").count() == 0
    assert foot.get_by_role("button", name="Log out").count() == 1
    assert foot.get_by_role("group", name="Theme").count() == 1
    menu = page.locator("#sidebar-navigation").bounding_box()
    box = foot.bounding_box()
    assert menu and box
    assert box["y"] > menu["y"] + menu["height"]
    assert 800 - (box["y"] + box["height"]) <= 40
    page.goto("/settings")
    page.wait_for_selector("#settings-sections [data-key]")
    height = page.evaluate("document.documentElement.scrollHeight")
    assert height > 1600, "a page that scrolls past the window"
    page.evaluate(f"window.scrollTo(0, {height // 2 - 400})")
    box = page.locator(".sidebar-foot").bounding_box()
    assert box and 800 - (box["y"] + box["height"]) <= 40
    assert page.get_attribute("#settings-nav", "aria-current") == "page"


def test_an_administration_page_shows_the_settings_menu_beside_its_content(page):
    """The Settings menu sits at the left of the content and marks its page,
    and the sidebar marks Settings. ``/teams`` opens the Teams tab. On a
    narrow screen the menu stacks above the content."""
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto("/teams")
    page.wait_for_url("**/accounts?tab=teams")
    assert page.get_attribute("#tab-teams", "aria-selected") == "true"
    menu = page.get_by_role("navigation", name="Settings pages")
    assert menu.locator('[aria-current="page"]').inner_text() == "Accounts and Teams"
    assert page.get_attribute("#settings-nav", "aria-current") == "page"
    beside, content = menu.bounding_box(), page.locator("main").bounding_box()
    assert beside and content
    assert beside["x"] + beside["width"] <= content["x"]
    page.set_viewport_size({"width": 390, "height": 800})
    above, content = menu.bounding_box(), page.locator("main").bounding_box()
    assert above and content
    assert above["y"] + above["height"] <= content["y"]
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_the_report_draws_in_the_chosen_theme(page):
    """The report's own palette obeys the sidebar's theme switch."""
    page.emulate_media(color_scheme="light")
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    ink = "n => getComputedStyle(n).getPropertyValue('--ink').trim()"
    light = page.locator(".viz-root").evaluate(ink)
    page.get_by_role("button", name="Dark theme").click()
    page.reload()
    assert page.locator(".viz-root").evaluate(ink) != light


def test_a_control_answer_left_unanswered_is_taken_back(page):
    """The page saves "There is none", and "(leave unanswered)" takes it back. The
    start then sends no answer."""
    pause(page)
    control = page.locator('#questions select:has(option[value="mechanism"])').first
    with page.expect_response(_post_to_answer) as first:
        control.select_option("none")
    (fact,) = first.value.request.post_data_json["facts"]
    key = json.dumps(json.dumps(fact["key"], separators=(",", ":")))
    row = page.locator(f"#list :is(tr, p)[data-key={key}]")
    page.locator("#continue").focus()
    row.get_by_role("button", name="Change").click()
    with page.expect_request("**/answer/*") as sent:
        row.locator("select").select_option("")
    (taken,) = sent.value.post_data_json["take_back"]
    assert taken["facets"] == []
    saved(page)
    with page.expect_request("**/answer/*") as sent:
        page.click("#continue")
    assert sent.value.post_data_json["facts"] == []


def test_a_submitter_who_skips_every_question_reaches_a_report_that_says_what_is_open(
    page,
):
    """Skip, the ready state, the start button and the report, end to end."""
    pause(page)
    for _ in range(20):
        if page.is_disabled("#skip"):
            break
        page.click("#skip")
        # The skip hides its rows at once, before its save answers. The
        # start button stays disabled until the whole skip has ended.
        page.wait_for_function("() => !document.querySelector('#continue').disabled")
    else:
        pytest.fail("the list never ended")
    assert "Nothing runs until you choose Start the analysis" in page.inner_text(
        "#questions"
    )
    assert page.is_disabled("#skip")
    assert "primary" in page.get_attribute("#continue", "class")
    page.click("#continue")
    page.wait_for_url("**/report/**")
    report = page.inner_text("#report-view")
    assert re.search(r"\d+ additional findings? (is|are) conditional", report)
    assert "You can use this report without answering any questions." in report
    assert "Conditional findings ·" in report


def test_a_report_moves_between_its_three_sections(page):
    """The report opens on its findings. A conditional finding's question link
    opens Questions on its row, and About the analysis holds the System Model
    and the pipeline (#1884)."""
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    assert page.locator("#analyses").is_visible()
    assert not page.locator("#elements").is_visible()
    assert not page.locator("#question-actions").is_visible()
    page.locator(
        "details.finding-group > summary", has_text="Conditional findings"
    ).click()
    finding = page.locator("details.finding-group details.finding").first
    finding.locator("> summary").click()
    finding.locator(".field ul a").first.click()
    page.wait_for_url("**?view=questions")
    assert page.locator("#question-actions").is_visible()
    assert page.evaluate(
        "document.getElementById('list').contains(document.activeElement)"
    )
    page.get_by_role("link", name="About the analysis").click()
    page.wait_for_url("**?view=about")
    assert page.locator("#elements").is_visible()
    assert not page.locator("#nodes").is_visible()
    page.get_by_text("Pipeline", exact=True).click()
    assert page.locator("#nodes").is_visible()
    assert not page.locator("#analyses").is_visible()
    page.get_by_role("link", name="Report", exact=True).click()
    page.locator("#analyses").wait_for()


def test_a_phone_sized_submitter_answers_skips_corrects_and_starts(browser, served):
    """The #1289 review asked for a small-screen walk through every step."""
    context = _new_context(browser, served, viewport={"width": 375, "height": 667})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    posted: list[str] = []
    page.on(
        "request",
        lambda request: (
            posted.append(request.post_data or "")
            if "/answer/" in request.url and request.method == "POST"
            else None
        ),
    )
    pause(page)
    choose(page, page.locator('#questions select:has(option[value="no"])').first, "no")
    with page.expect_response(_post_to_answer):
        page.click("#skip")
    saved(page)
    # The answered row stays in the list, compact, and "Change" reopens it.
    # A handle keeps the row while the list adds rows above it.
    row = page.locator("#list p", has=page.locator("button", has_text="Change"))
    held = row.first.element_handle()
    held.query_selector("button").click()
    with page.expect_response(_post_to_answer) as corrected:
        held.query_selector("select").select_option("yes")
    facts = corrected.value.request.post_data_json["facts"]
    saved(page)
    wide = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    page.click("#continue")
    page.wait_for_url("**/report/**")
    context.close()
    assert errors == [], f"the page raised: {errors}"
    assert any(fact.get("value") == "yes" for fact in facts), posted
    assert wide <= 0, f"the page scrolls sideways by {wide}px on a phone"


def test_the_page_shows_no_round_control(page):
    """No round counter, no next-round and no save-and-next step (#1632)."""
    pause(page)
    text = page.inner_text("#asked").lower()
    assert "round" not in text and "next" not in text
    assert not page.is_visible("#save"), "nothing is unsaved, so no save button"
    assert page.locator("#list button", has_text="Skip for now").count() > 0


def test_a_focused_editor_survives_another_answer_s_save(page):
    """Typing in one row while another row's save brings the list back keeps
    the node, the text and the focus (#1632)."""
    pause(page)
    typed = page.locator("#list input[list]").first
    typed.click()
    typed.type("the platform tea")
    choose(page, page.locator('#list select:has(option[value="yes"])').first, "yes")
    assert page.evaluate(
        "document.activeElement === document.querySelector('#list input[list]')"
    )
    assert typed.input_value() == "the platform tea"


def test_each_question_control_names_its_question(page):
    """A screen reader names every input of the list by its question, from the
    shared editors and not from a patch after the list is drawn."""
    pause(page)
    unnamed = page.evaluate(
        """() => [...document.querySelectorAll("#list select, #list input")]
          .filter((c) => !c.labels?.length && !c.getAttribute("aria-label"))
          .map((c) => c.outerHTML.slice(0, 80))"""
    )
    assert unnamed == []


def test_a_reload_shows_the_saved_answers(page):
    pause(page)
    control = page.locator('#list select:has(option[value="yes"])').first
    choose(page, control, "yes")
    page.reload()
    page.wait_for_selector("#asked", state="visible")
    open_groups(page)
    page.click("#earlier summary")
    assert "yes" in page.inner_text("#earlier")


def test_a_new_analysis_reuses_the_answers_of_an_earlier_one(page):
    """The form lists the earlier analysis, and the new one asks again none of
    the questions it answered (ADR 0079)."""
    pause(page)
    control = page.locator('#list select:has(option[value="yes"])').first
    label = control.get_attribute("aria-label")
    assert label, "the row's control names its question"
    choose(page, control, "yes")
    page.goto("/")
    page.wait_for_selector("#answers-from-field", state="visible")
    ask_row = page.locator(".ask-with-help").bounding_box()
    reuse_row = page.locator("#answers-from-field").bounding_box()
    help = page.locator(".ask-with-help .question-help summary").bounding_box()
    assert ask_row and reuse_row and help
    assert reuse_row["y"] >= ask_row["y"] + ask_row["height"]
    assert ask_row["y"] <= help["y"] < ask_row["y"] + ask_row["height"]
    earlier = page.locator("#answers-from option").nth(1).get_attribute("value")
    page.select_option("#answers-from", earlier)
    pause(page)
    page.click("#earlier summary")
    assert "yes" in page.inner_text("#earlier")
    assert page.locator(f'#list select[aria-label="{label}"]').count() == 0


def _renamed_store_model():
    """The paused model with its store named "Orders Database", and each flow
    ID built again from the renamed endpoint."""
    model = web.HELD.system_model.model_copy(deep=True)
    old = model.data_stores[0].id
    model.data_stores[0].name = "Orders Database"
    model.data_stores[0].id = make_element_id("store", "Orders Database")
    for flow in model.data_flows:
        if flow.source == old:
            flow.source = model.data_stores[0].id
        if flow.destination == old:
            flow.destination = model.data_stores[0].id
        flow.id = derive_element_id(flow)
    return SystemModel.model_validate(model.model_dump())


class RenamingRunner(web.PausingRunner):
    """Pauses the second job on a model whose store has another name."""

    def __init__(self) -> None:
        super().__init__(catalog=False)
        self.pauses = 0

    async def run(self, job, on_node):
        if job.pauses():
            self.pauses += 1
            if self.pauses == 2:
                renamed = Checkpoint(
                    system_model=_renamed_store_model(), assertions=None
                )
                return PipelineAwaiting(checkpoint=renamed)
        return await super().run(job, on_node)


def test_an_owner_maps_a_carried_answer_to_the_renamed_part(browser, tiers):
    """The earlier analysis answered a fact about "Orders DB". The new one
    names the store "Orders Database", so the answer waits until the owner
    says which part it is now (ADR 0116)."""
    errors: list[str] = []
    for base in serve(web.app_for(tiers, RenamingRunner(), catalog=False)):
        context = _new_context(browser, base)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("/")
        pause(page)
        page.goto("/")
        page.wait_for_selector("#answers-from-field", state="visible")
        earlier = page.locator("#answers-from option").nth(1).get_attribute("value")
        key = [
            web.HELD.system_model.data_stores[0].id,
            "encryption_at_rest",
            "",
            "",
            "",
            "",
        ]
        status = page.evaluate(
            """async ([run, key]) => (await fetch("/answer/" + run, {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({links: [], facts: [{key, value: "AES-256"}],
                  save: true, skip: [], presented: [], revision: 0})})).status""",
            [earlier, key],
        )
        assert status < 300
        page.select_option("#answers-from", earlier)
        pause(page)
        box = page.locator("div.rename")
        box.wait_for(state="visible")
        assert "AES-256" in box.inner_text()
        box.locator("select").select_option("store:orders-database")
        with page.expect_response(_post_to_answer) as done:
            box.get_by_role("button", name="Keep these answers").click()
        assert done.value.ok, done.value.text()
        page.wait_for_selector("div.rename", state="detached")
        assert "now belong to Orders Database" in page.inner_text("#questions")
        row = page.locator("#list .question", has_text="data stored in Orders Database")
        assert "AES-256" in row.inner_text(), "the row shows the carried answer"
        context.close()
        assert errors == [], f"the page raised: {errors}"


class HeldRunner(web.PausingRunner):
    """Holds each run in progress until the test releases it."""

    def __init__(self) -> None:
        super().__init__(catalog=False)
        self.step = threading.Event()
        self.release = threading.Event()

    async def run(self, job, on_node):
        while not self.step.is_set():
            await asyncio.sleep(0.05)
        await on_node("extract")
        while not self.release.is_set():
            await asyncio.sleep(0.05)
        return await super().run(job, on_node)


def test_a_running_analysis_keeps_a_tab_that_leads_back_to_its_progress(browser, tiers):
    """A run that will ask shows its progress under Questions, and the tab
    stays enabled, so a submitter who opens Description can come back."""
    runner = HeldRunner()
    for base in serve(web.app_for(tiers, runner, catalog=False)):
        context = _new_context(browser, base)
        opened = context.new_page()
        opened.goto("/")
        opened.fill("#analysis-name", "Test analysis")
        opened.fill("#description", "A web app talks to a database.")
        opened.check("#ask")
        open_frameworks(opened)
        for framework in opened.locator('input[name="framework"]').all():
            framework.check()
        close_frameworks(opened)
        opened.click("#go")
        opened.wait_for_function(
            "() => document.querySelector('#questions-nav')"
            ".getAttribute('aria-current') === 'page'"
        )
        tab = opened.locator("#questions-nav")
        assert opened.is_visible("#progress-panel")
        # The bar shows a count once the service sends the first line. The
        # deployment runs no assertion pass, so a run that asks has three
        # stages.
        opened.wait_for_function(
            "() => document.querySelector('#status-text').textContent === '0 of 3 stages complete · Reading your description and identifying the elements of your system…'"
        )
        assert opened.locator("#analysis-progress").count() == 1
        assert opened.locator("#analysis-progress").get_attribute("value") == "0"
        assert opened.locator("#analysis-progress").get_attribute("max") == "3"
        elapsed = opened.locator("#status-elapsed")
        assert elapsed.inner_text().startswith("Still working on this step · 0:0")
        assert elapsed.get_attribute("role") is None
        opened.wait_for_function(
            "() => !document.querySelector('#status-elapsed').textContent.includes('· 0:00.')"
        )
        assert opened.is_hidden("#upload")
        assert opened.locator("#upload-file").is_disabled()
        assert opened.locator(".configuration").count() == 0
        assert (
            opened.locator("#progress-panel")
            .locator("h2, details, .spinner, #ticks")
            .count()
            == 0
        )
        assert tab.is_enabled()

        runner.step.set()
        opened.wait_for_function(
            "() => document.querySelector('#status-text').textContent === '1 of 3 stages complete · Checking the system map for gaps or conflicting details…'"
        )
        assert opened.locator("#analysis-progress").get_attribute("value") == "1"
        assert (
            opened.locator("#analysis-progress").get_attribute("aria-valuetext")
            == "1 of 3 stages complete"
        )
        assert elapsed.inner_text().startswith("Still working on this step · 0:0")
        opened.click("#description-nav")
        assert not opened.is_visible("#progress-panel")
        tab.click()
        assert opened.is_visible("#progress-panel")
        assert tab.get_attribute("aria-current") == "page"

        runner.release.set()
        opened.wait_for_selector("#asked", state="visible")
        context.close()


class HeldToReport(HeldRunner):
    """Holds each run again after the node that starts the lanes."""

    def __init__(self) -> None:
        super().__init__()
        self.finish = threading.Event()

    async def run(self, job, on_node):
        async def held(node):
            await on_node(node)
            while node == "prepare" and not self.finish.is_set():
                await asyncio.sleep(0.05)

        return await super().run(job, held)


def test_a_run_to_the_report_shows_the_stage_and_the_words_the_service_sends(
    browser, tiers
):
    """The stream moves the line, and a page that loads again reads the same
    line from the status answer."""
    runner = HeldToReport()
    for base in serve(web.app_for(tiers, runner, catalog=False)):
        context = _new_context(browser, base)
        opened = context.new_page()
        opened.goto("/")
        opened.fill("#analysis-name", "Test analysis")
        opened.fill("#description", "A web app talks to a database.")
        open_frameworks(opened)
        for framework in opened.locator('input[name="framework"]').all():
            framework.check()
        close_frameworks(opened)
        opened.uncheck("#ask")
        opened.click("#go")
        bar = opened.locator("#analysis-progress")

        def line(text, opened=opened):
            opened.wait_for_function(
                "text => document.querySelector('#status-text').textContent === text",
                arg=text,
            )

        line(
            "0 of 4 stages complete · Reading your description and identifying the elements of your system…"
        )
        runner.step.set()
        line(
            "1 of 4 stages complete · Checking the system map for gaps or conflicting details…"
        )
        runner.release.set()
        examining = f"2 of 4 stages complete · {STEP_WORDS['prepare']['to-report']}"
        line(examining)
        assert bar.get_attribute("value") == "2"
        assert bar.get_attribute("max") == "4"
        assert bar.get_attribute("aria-valuetext") == "2 of 4 stages complete"

        opened.reload()
        line(examining)
        assert bar.get_attribute("value") == "2"
        assert bar.get_attribute("aria-valuetext") == "2 of 4 stages complete"

        runner.finish.set()
        opened.wait_for_selector("#progress-panel", state="hidden")
        context.close()


class HeldResumedJob(web.PausingRunner):
    """Completes two steps before its pause, and holds each Resumed Job
    before its first node until the test releases it."""

    def __init__(self) -> None:
        super().__init__(catalog=False)
        self.release = threading.Event()

    async def run(self, job, on_node):
        if job.pauses():
            await on_node("extract")
            await on_node("validate")
        elif job.resumption is not None:
            while not self.release.is_set():
                await asyncio.sleep(0.05)
        return await super().run(job, on_node)


def test_the_bar_of_a_resumed_job_never_shows_a_stage_below_its_lowest_stage(
    browser, tiers
):
    """The parent stopped after two stages, so the bar of its Resumed Job
    starts at 2. Until the service sends the first line, the bar shows no
    count, and no value it shows is below 2."""
    runner = HeldResumedJob()
    for base in serve(web.app_for(tiers, runner, catalog=False)):
        context = _new_context(browser, base)
        opened = context.new_page()
        opened.goto("/")
        pause(opened, opened=False)
        opened.evaluate(
            """() => {
              const bar = document.querySelector('#analysis-progress');
              window.shown = [];
              new MutationObserver(() => window.shown.push(bar.getAttribute('value')))
                .observe(bar, {attributes: true, attributeFilter: ['value']});
            }"""
        )
        opened.click("#continue")
        opened.wait_for_function(
            "text => document.querySelector('#status-text').textContent === text",
            arg="2 of 4 stages complete · Using your answers to continue the analysis…",
        )
        shown = opened.evaluate("() => window.shown")
        runner.release.set()
        opened.wait_for_url("**/report/**")
        context.close()

    assert [value for value in shown if value is not None] == ["2"]


def test_one_shared_answer_saves_the_answer_for_every_element_ticked(page):
    """A box asks its question once (ADR 0081): one choice in the shared
    control saves that answer for each element a person ticks (ADR 0113)."""
    pause(page)
    shared = page.locator("#list .shared-controls select").first
    shared.wait_for()
    box = shared.locator("xpath=ancestor::details[contains(@class, 'question-group')]")
    for tick in box.locator("input.share-answer").all():
        tick.check()
    keys = box.locator(".each-one select[data-facet]")
    facet = shared.get_attribute("data-facet")
    with page.expect_response(_post_to_answer) as response:
        shared.select_option("yes")
    assert response.value.ok
    body = response.value.request.post_data_json
    elements = keys.evaluate_all(
        "(selects, facet) => [...new Set(selects.filter(s => s.dataset.facet === facet)"
        ".map(s => JSON.parse(s.dataset.key)[0]))]",
        facet,
    )
    assert len(elements) >= 2
    # One share for the box (ADR 0114), and no answer of each part's own.
    [share] = body["shares"]
    assert body["facts"] == []
    assert sorted(share["covers"]) == sorted(elements)
    assert share["answer"]["facets"] == {facet: "yes"}
    assert share["answer"]["key"][0] == ""


class TestASharedPartBesideAnOwnPart:
    """An element holds a part of a shared answer, and its own answer to
    another part of the question (ADR 0114)."""

    def shared_box(self, page):
        """The first box that asks one question in parts, the row of its first
        element, and the two parts that the test answers."""
        pause(page)
        box = page.locator(
            "#list details.question-group",
            has=page.locator(".shared-controls select[data-facet]"),
        ).first
        shared = box.locator(".shared-controls select[data-facet]")
        facets = [one.get_attribute("data-facet") for one in shared.all()[:2]]
        return box, box.locator("tr[data-key]").first, facets

    def part(self, holder, facet):
        return holder.locator(f'select[data-facet="{facet}"]')

    def tick(self, page, row, on: bool) -> dict:
        """Tick or untick the element, and give the request that saves it."""
        with page.expect_response(_post_to_answer) as done:
            row.locator("input.share-answer").set_checked(on)
        assert done.value.ok, done.value.text()
        saved(page)
        return done.value.request.post_data_json

    def held(self, page, row) -> tuple[dict[str, str], int]:
        """What the service holds of the element after a reload: its parts, and
        how many shares cover it."""
        key = json.loads(row.get_attribute("data-key"))
        page.reload()
        page.wait_for_selector("#asked", state="visible")
        run = page.url.split("run=")[1].split("&")[0]
        questions = page.evaluate(
            "(run) => fetch('/workspace/runs/' + run).then((r) => r.json())", run
        )["questions"]
        (answer,) = [
            one["answer"]["facets"]
            for one in questions["answered_early"]
            if one["key"] == key
        ]
        covering = [s for s in questions["answered_shares"] if key[0] in s["covers"]]
        open_groups(page)
        return answer, len(covering)

    def test_an_untick_leaves_only_the_own_part(self, page):
        box, row, (first, second) = self.shared_box(page)
        choose(page, self.part(row, second), "no")
        self.part(box.locator(".shared-controls"), first).select_option("yes")
        self.tick(page, row, True)
        assert self.held(page, row) == ({first: "yes", second: "no"}, 1)

        sent = self.tick(page, row, False)

        assert sent["facts"] == []
        assert self.held(page, row) == ({second: "no"}, 0)
        assert self.part(row, first).input_value() == ""
        assert self.part(row, second).input_value() == "no"

    def test_an_edit_by_hand_keeps_each_part_that_the_row_shows(self, page):
        """The element leaves the share, and the shared part is its own from
        then on."""
        box, row, (first, second) = self.shared_box(page)
        self.part(box.locator(".shared-controls"), first).select_option("yes")
        self.tick(page, row, True)

        with page.expect_response(_post_to_answer) as done:
            self.part(row, second).select_option("no")

        assert done.value.ok, done.value.text()
        saved(page)
        assert not row.locator("input.share-answer").is_checked()
        both = {first: "yes", second: "no"}
        assert self.held(page, row) == (both, 0)
        assert self.part(row, first).input_value() == "yes"

    @pytest.mark.parametrize("when", ["fresh", "after the untick", "with the untick"])
    def test_a_note_with_no_answer_is_saved(self, page, when):
        """In a blank row, and in a row whose shared answer the person takes
        back. A reload shows the note, and the question is open."""
        box, row, facets = self.shared_box(page)
        # The first row can change after a reload.
        element = json.loads(row.get_attribute("data-key"))[0]
        row = box.locator(f'tr[data-key*="{element}"]')
        note = row.locator(".answer-detail")
        if when != "fresh":
            for facet in facets:
                self.part(box.locator(".shared-controls"), facet).select_option("yes")
            self.tick(page, row, True)
        if when == "after the untick":
            self.tick(page, row, False)
        held = _hold_answers(page) if when == "with the untick" else []
        if when == "with the untick":
            # The first request waits, so the next one holds the two edits.
            self.part(box.locator("tr[data-key]").nth(1), facets[0]).select_option("no")
            page.wait_for_timeout(100)
            row.locator("input.share-answer").set_checked(False)
        note.fill("we checked it")
        if held:
            _release(page, held, 2)
            sent = held[1].request.post_data_json
            assert [share["covers"] for share in sent["shares"]] == [[]]
            assert [fact["detail"] for fact in sent["facts"]] == ["we checked it"]
        page.wait_for_timeout(600)
        saved(page)

        assert self.held(page, row) == ({}, 0)
        assert note.input_value() == "we checked it"
        assert self.part(row, facets[0]).input_value() == ""

    def send(self, page, **answers) -> None:
        """Save ``answers`` as a client of the API does, and show them."""
        sent = page.evaluate(
            """(body) => {
              const run = new URLSearchParams(location.search).get("run");
              const post = (questions) => fetch("/answer/" + run, { method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ links: [], facts: [], ...body, save: true,
                  revision: questions.revision }) });
              return fetch("/workspace/runs/" + run).then((r) => r.json())
                .then(({ questions }) => post(questions)).then((r) => r.status);
            }""",
            answers,
        )
        assert sent == 200
        page.reload()
        page.wait_for_selector("#asked", state="visible")
        open_groups(page)

    def test_a_changed_share_keeps_the_second_share_of_its_question(self, page):
        """An API client gave the first element an own answer to one shared
        part. The page then unticks the other element."""
        box, row, (first, second) = self.shared_box(page)
        rows = box.locator("tr[data-key]")
        keys = [json.loads(one.get_attribute("data-key")) for one in rows.all()]
        shared = {"key": ["", *keys[0][1:]], "facets": {first: "yes", second: "yes"}}
        covers = [key[0] for key in keys]
        self.send(page, shares=[{"answer": shared, "covers": covers}])
        self.send(page, facts=[{"key": keys[0], "facets": {first: "no"}}])
        assert self.held(page, row) == ({first: "no", second: "yes"}, 1)
        assert not row.locator("input.share-answer").is_checked()

        self.tick(page, rows.nth(1), False)

        assert self.held(page, row) == ({first: "no", second: "yes"}, 0)

    def test_a_blank_part_of_a_second_share_stops_no_start(self, page):
        """The person takes the shared part back from this element, and the
        start then works."""
        box, row, (first, second) = self.shared_box(page)
        rows = box.locator("tr[data-key]").all()
        key, other = (json.loads(one.get_attribute("data-key")) for one in rows)
        shared = {"key": ["", *key[1:]], "facets": {first: "yes", second: "yes"}}
        self.send(page, shares=[{"answer": shared, "covers": [key[0], other[0]]}])
        self.send(page, facts=[{"key": key, "facets": {first: "no"}}])

        self.part(row, second).select_option("")

        saved(page)
        assert self.held(page, row)[0] == {first: "no"}
        page.click("#continue")
        page.wait_for_url("**/report/**")


def test_an_untick_of_a_control_beside_an_edit_of_a_shared_part(zoned_page):
    """The page sends the edited part alone. The other part is the Control's,
    so it goes with the untick."""
    page = zoned_page
    key = ["", "", "", "", "audit-evidence", ""]
    store = "store:orders-db"
    facts = [
        {"key": key, "facets": {"records-actor": "yes", "record-protected": "yes"}}
    ]
    audit = keep_control(
        page, "Audit", {"type": "store", "name": "Orders DB"}, facts=facts
    )
    submit_with_controls(page)
    answer = {"key": key, "facets": {"records-actor": "yes"}}
    TestASharedPartBesideAnOwnPart().send(
        page, shares=[{"answer": answer, "covers": [store]}]
    )
    page.click("#earlier summary")
    row = page.locator("#earlier p", has_text="shared answer")
    row.locator("button", has_text="Change").click()
    held = _hold_answers(page)
    page.click(f"#offer-{audit}")
    page.locator('#earlier select[data-facet="records-actor"]').select_option("no")
    page.wait_for_timeout(600)
    _release(page, held, 2)

    (sent,) = held[1].request.post_data_json["facts"]
    assert sent == {"key": [store, *key[1:]], "facets": {"records-actor": "no"}}


def test_cover_every_element_waits_for_a_shared_answer(page):
    """The button "Cover every element" is disabled while the shared answer is
    empty, so a click copies no empty value. A choice enables it (ADR 0113)."""
    pause(page)
    shared = page.locator("#list .shared-controls select").first
    shared.wait_for()
    box = shared.locator("xpath=ancestor::details[contains(@class, 'question-group')]")
    cover = box.get_by_role("button", name="Cover every element")
    assert cover.is_disabled()
    shared.select_option("yes")
    assert cover.is_enabled()
    shared.select_option("")
    assert cover.is_disabled()
    ticks = box.locator("input.share-answer").all()
    assert not any(tick.is_checked() for tick in ticks)


def test_a_ticked_choice_row_keeps_its_title_beside_the_tick(page):
    """On a wide page a choice row is "split", and a row of a shared box has a
    tick. The title sits in the column after the tick, at its full width."""
    page.set_viewport_size({"width": 1280, "height": 900})
    pause(page)
    page.locator("#list .each-one").first.wait_for()
    title, tick = page.evaluate(
        """() => {
          const row = document.createElement("p");
          row.className = "question";
          row.dataset.layout = "split";
          const tick = document.createElement("input");
          tick.type = "checkbox";
          tick.className = "share-answer";
          const title = document.createElement("div");
          title.className = "question-title";
          title.append(document.createElement("b"));
          title.firstChild.textContent = "What is the trust boundary for this element?";
          const fields = document.createElement("div");
          fields.className = "answer-fields";
          fields.append(document.createElement("select"));
          row.append(tick, title, fields);
          document.querySelector("#list .each-one").append(row);
          const box = (node) => node.getBoundingClientRect().toJSON();
          return [box(title), box(tick)];
        }"""
    )
    assert title["left"] >= tick["right"]
    assert title["height"] < 40, "the title wraps in the tick's column"


def test_no_to_the_rest_answers_each_blank_capability_question(page):
    """The button answers "no" to every capability question left blank, each
    as its own answer, and leaves a capability answered "yes" as it is."""
    pause(page)
    rows = page.locator('#list p[data-key^=\'["","","","","",\']')
    rows.first.wait_for()
    choose(page, rows.first.locator("select").first, "yes")
    blank = rows.evaluate_all(
        "(rows) => rows.filter((row) => !row.hidden && row.querySelector('select')"
        " && !row.querySelector('select').value).map((row) => row.dataset.key)"
    )
    assert len(blank) >= 2
    with page.expect_response(_post_to_answer) as response:
        page.click("#no-rest")
    facts = response.value.request.post_data_json["facts"]
    sent = sorted(json.dumps(fact["key"], separators=(",", ":")) for fact in facts)
    assert sent == sorted(blank)
    assert {fact["value"] for fact in facts} == {"no"}
    saved(page)
    assert page.locator("#no-rest").is_hidden()


def test_a_double_click_on_start_starts_one_run(page):
    pause(page)
    starts: list[str] = []
    page.on(
        "request",
        lambda request: (
            starts.append(request.url)
            if "/answer/" in request.url
            and request.method == "POST"
            and '"save"' not in (request.post_data or "")
            else None
        ),
    )
    page.dblclick("#continue")
    page.wait_for_url("**/report/**")
    assert len(starts) == 1


def test_two_tabs_do_not_write_over_each_other_in_silence(browser, served):
    """The second tab's stale save is refused; it reads the answers again and
    shows the answer the first tab saved, for the submitter to settle (#1632)."""
    context = _new_context(browser, served)
    first = context.new_page()
    errors: list[str] = []
    first.on("pageerror", lambda error: errors.append(str(error)))
    first.goto("/")
    pause(first)
    second = context.new_page()
    second.on("pageerror", lambda error: errors.append(str(error)))
    second.goto(first.url)
    second.wait_for_selector("#asked", state="visible")
    open_groups(second)
    # A plain row's select: the first yes/no select in a STRIDE list can be a
    # facet cell, whose row is a table row.
    control = '#list p select:has(option[value="yes"])'
    choose(first, first.locator(control).first, "yes")
    with second.expect_response(lambda r: "/workspace/runs/" in r.url):
        second.locator(control).first.select_option("no")
    second.wait_for_selector("#list .conflict")
    assert "Changed elsewhere" in second.inner_text("#list .conflict")
    assert "changed elsewhere" in second.inner_text("#save-status")
    # The row with the conflict keeps its place; the list has moved on above
    # it, and "Take theirs" removes the note, so the row is held first.
    row = second.locator("#list p:has(.conflict)").first.element_handle()
    row.query_selector("button:has-text('Take theirs')").click()
    assert row.query_selector("select").input_value() == "yes"
    saved(second)
    context.close()
    assert errors == [], f"a page raised: {errors}"


def test_a_first_report_offers_no_way_to_reopen_a_known_answer(page):
    """The follow-up refuses "I don't know" for a known earlier answer, and
    the page offered it (#1289, F2)."""
    first_report(page)
    earlier = earlier_answers(page)
    for index in range(earlier.count()):
        earlier.nth(index).locator("button", has_text="Change").click()
    offered = earlier.locator("option").evaluate_all("o => o.map(n => n.value)")
    assert "no" in offered
    assert "unknown" not in offered
    assert earlier.locator("label", has_text="I don't know").count() == 0


def earlier_answers(page):
    """The rows of the answers the report read, in the Questions section."""
    page.get_by_role("link", name=re.compile("^Questions")).click()
    page.locator("#question-index a", has_text="Answers this report read").click()
    group = page.locator(".question-group", has_text="Answers this report read")
    return group.locator("p.question")


def first_report(page) -> None:
    """Answer "no" to the first question, start, and wait for the report."""
    pause(page)
    choose(page, page.locator('#questions select:has(option[value="no"])').first, "no")
    page.click("#continue")
    page.wait_for_url("**/report/**")


def final_report(page) -> str:
    """Change the earlier answer to "yes" on a first report, and send the
    follow-up. Returns the final report's path."""
    first_report(page)
    first = page.url
    row = earlier_answers(page).first
    row.locator("button", has_text="Change").click()
    row.locator("select").select_option("yes")
    snapshots = []
    page.on(
        "request",
        lambda request: (
            snapshots.append(request.url) if "/workspace/runs/" in request.url else None
        ),
    )
    with page.expect_request("**/answer/*") as sent:
        page.get_by_role("button", name="Update report").click()
    assert any(
        fact.get("value") == "yes" for fact in sent.value.post_data_json["facts"]
    )
    page.wait_for_url(
        lambda url: "/report/" in url and url.split("?")[0] != first.split("?")[0]
    )
    assert len(snapshots) == 1, "Live progress must not also start reopening the run"
    return page.url


def test_a_first_report_sends_a_changed_answer_and_reaches_the_final_report(page):
    final_report(page)
    page.get_by_role("link", name=re.compile("^Questions")).click()
    assert page.locator("#questions-title").inner_text() == "Correct an answer"
    assert page.get_by_role("button", name="Update report").count() == 0


def test_a_final_report_saves_a_correction(page):
    final_report(page)
    row = earlier_answers(page).first
    row.locator("button", has_text="Change").click()
    row.locator("select").select_option("unknown")
    with page.expect_request("**/correct/*") as sent:
        page.click("text=Save corrections")
    assert sent.value.post_data_json["facts"][0]["value"] == "unknown"
    page.wait_for_selector("text=Corrected after this report", state="attached")


def opened(browser, url: str):
    """A page at ``url``, and the script errors it raises."""
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    return page, errors


def case_title(corpus) -> str:
    """The first sitting case's title, which each sitting page's rail draws."""
    from tests.test_sitting_app import CASE

    return json.loads((corpus / CASE / "case.json").read_text())["title"]


def test_the_review_pages_run_their_scripts(browser, tmp_path):
    from tests import test_review_app as review
    from webapp.review import build_review_session, create_app

    session = build_review_session(
        [[review.STEADY, review.SOMETIMES], [review.STEADY]],
        voter="ada",
        ledger_path=tmp_path / "votes",
        configs={review.STEADY.case: "engine-1.2.3"},
    )
    # Text each page's script draws from the API, so a script that never ran
    # fails here as well as one that raised.
    drawn = {"/": "findings in the reference pool", "/review": review.SOMETIMES.title}
    for url in serve(create_app(session)):
        for path, expected in drawn.items():
            page, errors = opened(browser, f"{url}{path}?key={session.start_key}")
            page.wait_for_load_state("networkidle")
            text = page.inner_text("body")
            page.close()
            assert errors == [], f"{path} raised: {errors}"
            assert expected in text, f"{path} drew nothing from the API"


def test_the_sitting_page_runs_its_script(browser, tmp_path):
    from tests import test_sitting_app as sitting
    from webapp.sitting import create_app

    tree = sitting.build_tree(tmp_path)
    title = case_title(tree / "evals" / "corpus")
    session = sitting.session_for(tree, "ada", sitting.CASE)
    for url in serve(create_app(session)):
        page, errors = opened(browser, f"{url}/?key={session.start_key}")
        page.wait_for_load_state("networkidle")
        text = page.inner_text("body")
        page.close()
    assert errors == [], f"the sitting page raised: {errors}"
    assert title in text


def test_the_offline_sitting_page_runs_its_script(browser, tmp_path):
    from evals.harness.reference import ANONYMOUS
    from tests import test_sitting_app as sitting
    from webapp.offline_sitting import offline_page
    from webapp.sitting import REVIEW_LABELS

    corpus = sitting.build_tree(tmp_path) / "evals" / "corpus"
    written = tmp_path / "sitting.html"
    written.write_text(offline_page(corpus, "ada", ANONYMOUS), encoding="utf-8")
    page, errors = opened(browser, written.as_uri())
    text = page.inner_text("body")
    states = set(page.locator("#rows .s").all_inner_texts())
    page.close()
    assert errors == [], f"the offline sitting page raised: {errors}"
    assert case_title(corpus) in text
    assert states == {REVIEW_LABELS["todo"]}


def test_workspace_reopens_grouped_questions_and_renders_names_as_text(page):
    page.fill("#analysis-name", '<img src=x onerror="alert(1)">')
    pause(page)
    page.wait_for_selector("#question-index a")
    original_url = page.url
    assert page.locator("#analysis-title img").count() == 0
    page.reload()
    page.wait_for_selector("#asked", state="visible")
    assert page.url == original_url
    assert page.locator("#question-index a").count() > 0
    page.locator("#question-index a").first.click()
    assert page.is_visible("#asked")
    page.click("#reports-nav")
    assert page.is_visible("#reports-panel")
    page.click("#library-nav")
    page.wait_for_selector("#analysis-list a")
    assert page.locator("#analysis-list th").all_inner_texts() == [
        "",
        "Name",
        "Date",
        "Status",
        "Actions",
    ]
    assert page.locator("#analysis-list time").first.get_attribute("datetime")
    page.locator('[data-sort="name"]').click()
    assert page.locator("#sort-name").get_attribute("aria-sort") == "ascending"
    page.locator('[data-sort="name"]').click()
    assert page.locator("#sort-name").get_attribute("aria-sort") == "descending"
    assert page.locator("#analysis-list img").count() == 0
    page.locator("#analysis-list a").click()
    page.wait_for_selector("#asked", state="visible")


def idle(page) -> None:
    """Wait until no run of the account runs. The web app runs one job at a
    time for each account, and a job on the SQLite store takes a few
    database writes to end.

    ``wait_for_function`` does not poll a predicate that returns a promise:
    a promise is true at once. So the predicate returns a promise that
    settles only when the list holds no running run, and the wait's timeout
    bounds it."""
    page.wait_for_function(
        """async () => {
            const running = async () => (await (await fetch("/workspace/runs"))
                .json()).some((run) => run.status === "running");
            while (await running()) {
                await new Promise((next) => requestAnimationFrame(next));
            }
            return true;
        }"""
    )


def submitted(page, name: str) -> None:
    """Start a run through the page's own fetch, so the request carries the
    browser's ``Sec-Fetch-Site``. A run of the hanging runner never ends, so
    a test that needs the run to end waits with :func:`idle`."""
    from tests.test_webapp import posted

    body = json.dumps(posted("A web app talks to a database.") | {"name": name})
    status = page.evaluate(
        """async (body) => (await fetch("/analyze", {method: "POST",
        headers: {"Content-Type": "application/json"}, body})).status""",
        body,
    )
    assert status == 200


def test_the_analyses_list_renames_filters_and_deletes(page):
    # The app runs one job at a time for each account, and the status filter
    # below finds no running run.
    submitted(page, '<img src=x onerror="alert(1)">')
    idle(page)
    submitted(page, "Beta")
    idle(page)
    page.goto("/?view=analyses")
    page.wait_for_selector("#analysis-rows tr >> nth=1")
    page.fill("#analysis-search", "beta")
    assert page.locator("#analysis-rows tr").count() == 1
    page.fill("#analysis-search", "")
    page.select_option("#analysis-status", "running")
    assert page.is_visible("#analysis-empty")
    page.select_option("#analysis-status", "")
    page.click('[aria-label="Rename Beta"]')
    page.fill("#analysis-rows input:not([type=checkbox])", "<script>x</script> board")
    page.keyboard.press("Enter")
    page.wait_for_selector("text=<script>x</script> board")
    assert page.locator("#analysis-list img, #analysis-list script").count() == 0
    page.check("#select-shown")
    assert page.inner_text("#delete-selected") == "Delete selected (2)"
    page.click("#delete-selected")
    dialog = confirmation(page)
    assert dialog.locator("h2").inner_text() == "Delete 2 analyses?"
    dialog.get_by_role("button", name="Cancel").click()
    assert page.locator("#analysis-rows tr").count() == 2
    page.click("#delete-selected")
    confirmation(page).get_by_role("button", name="Delete the analyses").click()
    page.wait_for_selector("#analysis-empty", state="visible")
    assert page.inner_text("#workspace-message") == "Deleted 2 analyses."


@pytest.fixture
def hanging(tiers):
    """The first-run app over a run that never ends, served on a free port."""
    from tests.test_jobs import HangingRunner

    yield from serve(web.app_for(tiers, HangingRunner()))


def test_the_stop_buttons_stop_a_running_analysis(browser, hanging):
    """The row's Stop and the progress panel's Stop analysis each end a run
    that would otherwise never end (ADR 0109)."""
    context = _new_context(browser, hanging)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    submitted(page, "Hangs")
    page.goto("/?view=analyses")
    page.click('[aria-label="Stop Hangs"]')
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    page.wait_for_selector("#analysis-rows .badge:text-is('Stopped')")
    assert page.inner_text("#workspace-message") == "Stopped “Hangs”."
    assert page.locator('[aria-label="Stop Hangs"]').count() == 0

    submitted(page, "Hangs again")
    page.goto("/?view=analyses")
    page.click("#analysis-rows a:text-is('Hangs again')")
    page.wait_for_selector("#stop-run", state="visible")
    page.click("#stop-run")
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    page.wait_for_selector("#analysis-state:text-is('Stopped')")
    stopped = page.locator("#reports-panel .problem").inner_text()
    assert stopped.startswith("You stopped the analysis.")
    context.close()
    assert errors == [], f"the page raised: {errors}"


def test_a_redraw_during_a_stop_keeps_its_button_off(browser, hanging):
    context = _new_context(browser, hanging)
    page = context.new_page()
    page.goto("/")
    submitted(page, "Hangs")
    page.goto("/?view=analyses")
    held: list = []
    page.route("**/stop", lambda route: held.append(route))
    page.click('[aria-label="Stop Hangs"]')
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    page.fill("#analysis-search", "Hang")
    assert page.is_disabled('[aria-label="Stop Hangs"]')
    held[0].continue_()
    page.wait_for_selector("#analysis-rows .badge:text-is('Stopped')")
    context.close()


def _count_reads(page, part: str) -> None:
    """Count in ``window.readsDone`` each answer to a URL that holds
    ``part`` once the page's own handler has read it and run on."""
    page.evaluate(
        """(part) => {
          window.readsDone = 0;
          const send = window.fetch;
          window.fetch = async (...args) => {
            const response = await send(...args);
            if (String(args[0]).includes(part)) {
              const read = response.json.bind(response);
              response.json = async () => {
                const body = await read();
                setTimeout(() => { window.readsDone += 1; }, 0);
                return body;
              };
            }
            return response;
          };
        }""",
        part,
    )


def test_an_older_list_answer_leaves_the_newer_list(page):
    page.goto("/")
    _count_reads(page, "/workspace/runs")
    held: list = []
    page.route(
        "**/workspace/runs",
        lambda route: held.append(route) if not held else route.fallback(),
    )
    page.click("#library-nav")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    page.click("#library-nav")
    page.wait_for_selector("#analysis-empty", state="visible")
    old = {
        "run": "old",
        "name": "An older list",
        "status": "completed",
        "created_at": "2026-11-01T00:00:00Z",
        "frameworks": [],
    }
    held[0].fulfill(json=[old])
    page.wait_for_function("() => window.readsDone >= 2")
    assert page.locator("text=An older list").count() == 0


@pytest.mark.settings_page
def test_the_vertex_location_field_suggests_and_takes_any_location(browser, tmp_path):
    """The location field of the Vertex card offers each location of
    :data:`~katra.vendors.VERTEX_LOCATIONS`, and it takes a typed location
    that is not one of them."""
    from katra.vendors import VERTEX_LOCATIONS
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector("#models .vendor-card", state="attached")
        row = page.locator('[data-key="credentials.vertex.location"]')
        field = row.locator("input")
        offered = field.evaluate(
            "(input) => input.list && [...input.list.options].map((o) => o.value)"
        )
        field.fill("europe-west4")
        page.locator("#settings-search").click()
        typed = page.locator('[data-key="credentials.vertex.location"] input')
        value = typed.input_value()
        shown_errors = row.locator(".field-error:visible").count()
        saving = page.is_visible("#save-bar")
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert offered == list(VERTEX_LOCATIONS)
    assert value == "europe-west4"
    assert shown_errors == 0
    assert saving


@pytest.mark.settings_page
def test_the_settings_page_runs_its_script(browser, tmp_path):
    from tests.test_settings_env import hand_written, settings_app
    from webapp.settings_page import EXAMPLES

    app, _ = settings_app(
        tmp_path,
        hand_written(KATRA_MODEL_STRONG_MODEL="gemini-9.9-pro"),
        KATRA_MAX_SOURCES="5",
    )
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector("#settings-sections [data-key]")
        assert page.is_hidden("#save-bar")
        current = page.locator('#settings-nav[aria-current="page"]')
        assert current.inner_text() == "Settings"
        strong = page.locator('[data-key="tiers.strong.model"]').inner_text()
        sources = page.locator('[data-key="resilience.max_sources"]').inner_text()
        groups = page.locator("#limits .settings-sub").all_inner_texts()
        window_help = page.locator(
            '[data-key="resilience.budget_window_seconds"] .help'
        ).inner_text()
        page.get_by_role("button", name="Replace the key").click()
        location, key = (
            page.locator(f'[data-key="{row}"] input').get_attribute("placeholder")
            for row in ("credentials.vertex.location", "credentials.openai.api_key")
        )
        page.get_by_text("Retries and timeouts").click()
        attempts = page.locator('[data-key="resilience.attempts"] input')
        bounds = (attempts.get_attribute("min"), attempts.get_attribute("max"))
        attempts.fill("11")
        page.locator("#settings-search").click()
        over = page.locator('[data-key="resilience.attempts"] .field-error')
        over_text = over.inner_text()
        attempts.fill("3")
        ratio = page.locator('[data-key="resilience.retry_budget_ratio"] input')
        ratio.fill("0")
        page.locator("#settings-search").click()
        floor_text = page.locator(
            '[data-key="resilience.retry_budget_ratio"] .field-error'
        ).inner_text()
        ratio.fill("0.1")
        text_bound = page.locator(
            '[data-key="credentials.vertex.location"] input'
        ).get_attribute("maxlength")
        page.fill("#settings-search", "timeout")
        found = page.locator("#settings-sections [data-key]:visible").all_inner_texts()
        headings = page.locator("#limits .settings-sub:visible").count()
        page.set_viewport_size({"width": 390, "height": 844})
        fits = page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "Not in the model list" in strong
    assert "Shipped" not in strong
    assert "KATRA_MAX_SOURCES" in sources
    assert groups == [
        "Size of one job",
        "Storage for each owner",
        "Throughput",
        "Each owner",
        "All owners",
    ]
    assert window_help == 'The window of each "per window" limit below.'
    assert location == f"e.g. {EXAMPLES['credentials.vertex.location']}"
    assert key is not None and "e.g." not in key
    assert found and all("imeout" in row for row in found)
    assert headings == 0
    assert fits
    assert bounds == ("1", "10")
    assert over_text == "Enter a number from 1 to 10."
    assert floor_text == "Enter a number over 0 and up to 1."
    assert text_bound == "4096"


@pytest.mark.settings_page
def test_the_screenshot_script_writes_a_png_of_each_section_at_each_width(
    browser, tmp_path
):
    """``tests.settings_screenshots.shoot`` writes one PNG for each section
    and each width, and gives the paths in the order of the widths, then the
    sections."""
    from tests.settings_screenshots import shoot
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path / "settings", hand_written())
    for url in serve(app):
        paths = shoot(
            browser,
            url + "/settings",
            tmp_path,
            ("models", "brand"),
            (1280, 390),
            open_panels=True,
        )
    assert paths == [
        tmp_path / name
        for name in (
            "models-1280.png",
            "brand-1280.png",
            "models-390.png",
            "brand-390.png",
        )
    ]
    assert all(path.read_bytes().startswith(b"\x89PNG") for path in paths)


@pytest.mark.settings_page
def test_the_settings_page_records_and_undoes_a_change_in_its_save_bar(
    browser, tmp_path
):
    """The save bar shows only while a change waits. A switch flips by
    keyboard and records a change, which the bar names and the Settings menu
    counts; Undo restores the row. A row that the process environment sets
    shows a disabled field. A model that takes no thinking level hides its
    level, and the TLS key file hides with no certificate file. The search
    opens a closed disclosure that holds a match."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written(), KATRA_MAX_SOURCES="5")
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": 1280, "height": 800})
        page.wait_for_selector("#settings-sections [data-key]")
        bar = page.locator("#save-bar")
        before = bar.is_hidden()
        base = page.locator('[data-key="sampling.base.thinking"]')
        no_level = (base.inner_text(), base.locator("select").count())
        environment = page.locator("#environment").inner_text()
        sources = page.locator('[data-key="resilience.max_sources"]')
        locked = (sources.locator("input").is_disabled(), sources.inner_text())

        switch = page.get_by_role("switch", name="Capability reader")
        switch.focus()
        page.keyboard.press("Space")
        flipped = switch.get_attribute("aria-checked")
        row = page.locator("#setting-passes-capability_reader")
        state = row.inner_text()
        listed = page.locator("#changes-list a").all_inner_texts()
        counted = page.locator('#admin-menu a[href="/settings#analysis"]').inner_text()
        page.evaluate("window.scrollTo(0, 0)")
        box = bar.bounding_box()
        row.get_by_role("button", name="Undo").click()
        undone = page.get_by_role("switch", name="Capability reader").get_attribute(
            "aria-checked"
        )
        after = bar.is_hidden()

        page.fill("#settings-search", "attempts")
        opened_details = page.locator('[data-part="retries"]').get_attribute("open")
        sections = page.locator("#settings-sections > section:visible").count()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert before and after
    assert "This model takes no thinking level." in no_level[0]
    assert no_level[1] == 0
    assert "Key file" not in environment and "Certificate file" in environment
    assert locked[0] and "Set by the environment" in locked[1]
    assert "KATRA_MAX_SOURCES" in locked[1]
    assert flipped == "true"
    assert "Unsaved" in state and "Was Off" in state
    assert listed == ["Capability reader"]
    assert counted.split() == ["Analysis", "1", "unsaved"]
    assert box and 790 <= box["y"] + box["height"] <= 800
    assert undone == "false"
    assert opened_details is not None
    assert sections == 1


def saved_by_ada(store) -> int:
    """Save the base model and the retry attempts as the account "Ada Admin",
    with the ``settings_changed`` Audit Record of the save, and give the
    record's place in the chain."""
    from katra.audit import Actor, AuditEntry
    from tests.factories import in_thread
    from tests.test_settings_env import OTHER_MODEL

    changes = {"KATRA_MODEL_BASE_MODEL": OTHER_MODEL, "KATRA_RETRY_ATTEMPTS": "2"}
    _, rows = in_thread(
        store.settings.save(
            1,
            changes,
            entry=AuditEntry(
                event="settings_changed",
                outcome="allowed",
                actor=Actor(owner_id="operator", name="Ada Admin"),
                detail={"changes": dict.fromkeys(changes, "set")},
            ),
        )
    )
    return rows[-1].seq


@pytest.mark.settings_page
def test_the_settings_page_shows_who_changed_a_row_last(browser, tmp_path):
    """A row that a save set shows "Changed by" with the account and the day
    of the save's Audit Record, as a link to that one record on the Audit
    page. A row that a default sets shows none."""
    from tests.test_settings_env import hand_written, settings_app

    app, store = settings_app(tmp_path, hand_written())
    seq = saved_by_ada(store)
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector("#settings-sections [data-key]")
        links = page.locator(".changed-by a")
        texts = [" ".join(text.split()) for text in links.all_text_contents()]
        hrefs = {link.get_attribute("href") for link in links.all()}
        titles = {link.get_attribute("title") for link in links.all()}
        keys = page.locator("[data-key]:has(.changed-by)").evaluate_all(
            "rows => rows.map((row) => row.dataset.key)"
        )
        day = page.evaluate(
            "new Date().toLocaleDateString(undefined, { dateStyle: 'medium' })"
        )
        links.first.click()
        page.wait_for_selector("#audit-one:not([hidden])")
        opened_records = _listed_records(page)
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert sorted(keys) == ["resilience.attempts", "tiers.base.model"]
    assert texts == [f"Changed by Ada Admin, {day}"] * 2
    assert hrefs == {f"/audit?record={seq}"}
    assert opened_records == [seq]
    assert titles == {f"Audit Record {seq}"}


@pytest.mark.settings_page
def test_the_settings_page_edits_a_sampling_value_in_a_grid_of_the_tiers(
    browser, tmp_path
):
    """The closed panel "Advanced sampling" has one column for each tier. A
    changed value shows the Unsaved tag and its entry in the save bar, and Undo
    restores it. A value outside the loader's range shows a field error. An
    empty field shows the value that the shipped file still gives. The
    panel's warning shows only while "Require a certified configuration"
    applies as on, with the unsaved change, after a certified run. The panel
    and that switch follow the tiers grid in Models and vendors, above the
    vendor cards."""
    from katra.certification import CertifyResult
    from tests.test_settings_env import hand_written, seed_finished_run, settings_app

    app, store = settings_app(tmp_path, hand_written())
    seed_finished_run(store, CertifyResult(certified=True))
    temperature = "#setting-sampling-base-temperature"
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": 1280, "height": 800})
        page.wait_for_selector("#settings-sections [data-key]")
        order = page.eval_on_selector_all(
            "#models :is([data-part], .vendor-card,"
            " #setting-certification-require_certified)",
            "all => all.map(e => e.dataset.part ?? e.dataset.key ?? 'card')",
        )
        certified_help = page.locator(
            "#setting-certification-require_certified .help"
        ).inner_text()
        page.get_by_text("Advanced sampling").click()
        panel = page.locator('[data-part="sampling"]')
        heads = panel.locator(".tier-head").all_inner_texts()
        warning = panel.locator(".problem")
        hidden_before = warning.is_hidden()
        placeholder = page.locator(f"{temperature} input").get_attribute("placeholder")
        seed = page.locator('[data-key="sampling.base.seed"] input')
        seed_placeholder = seed.get_attribute("placeholder")
        constrain = page.get_by_role("switch", name="Base tier constrain output")
        constrained = constrain.get_attribute("aria-checked")
        choices = panel.locator(
            '[data-key="sampling.strong.structured_output"] option'
        ).all_inner_texts()

        certified = page.get_by_role("switch", name="Require a certified configuration")
        certified.click()
        shown_while_on = warning.is_visible()
        certified.click()
        hidden_after = warning.is_hidden()

        page.locator(f"{temperature} input").fill("3")
        page.locator("#settings-search").click()
        refused = page.locator(f"{temperature} .field-error").inner_text()
        page.locator(f"{temperature} input").fill("0.7")
        state = page.locator(temperature).inner_text()
        listed = page.locator("#changes-list a").all_inner_texts()
        page.locator(temperature).get_by_role("button", name="Undo").click()
        undone = page.locator(f"{temperature} input").input_value()
        bar_hidden = page.locator("#save-bar").is_hidden()
        tokens = page.locator("#setting-sampling-base-max_output_tokens")
        tokens.locator("input").fill("")
        page.locator("#settings-search").click()
        cleared = (
            tokens.locator("input").get_attribute("placeholder"),
            tokens.inner_text(),
        )
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert order[:2] == ["sampling", "certification.require_certified"]
    assert order[-1] == "nodes" and set(order[2:-1]) == {"card"}
    assert certified_help == (
        "While it is on, the service withholds the report of each uncertified run."
    )
    assert heads == ["", "Base tier", "Strong tier"]
    assert hidden_before and shown_while_on and hidden_after
    assert placeholder == "Model default"
    assert seed_placeholder == "None"
    assert constrained == "true"
    assert choices == ["auto", "native", "tool"]
    assert refused == "Enter a number from 0 to 2."
    assert "Unsaved" in state and "Was Not set" in state
    assert listed == ["Base tier temperature"]
    assert undone == ""
    assert bar_hidden
    assert cleared[0] == "Fits the model" and "Unsaved" not in cleared[1]


@pytest.mark.settings_page
def test_the_settings_page_shows_a_file_override_on_its_node(browser, tmp_path):
    """Each LLM node has a row. An override that the model tier file sets
    shows its vendor and its model, and the page cannot take it away. A
    re-ask follows its critic and has no control (ADR 0170)."""
    from katra.model_tiers import LLM_NODES
    from tests.test_settings_env import hand_written, settings_app

    tiers = tmp_path / "model_tiers.toml"
    tiers.write_text(
        (REPO_ROOT / "config" / "model_tiers.toml").read_text(encoding="utf-8")
        + '\n[nodes."critic/stride"]\nvendor = "anthropic"\n'
        'model = "claude-opus-5"\n',
        encoding="utf-8",
    )
    app, _ = settings_app(tmp_path, hand_written(), KATRA_TIERS_FILE=str(tiers))
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector("#settings-sections tr[data-node]", state="attached")
        summary = page.locator('[data-part="nodes"] summary').inner_text()
        page.get_by_text("Advanced: node overrides").click()
        shown = page.locator("#settings-sections tr[data-node]").evaluate_all(
            "rows => rows.map(row => row.dataset.node)"
        )
        critic = page.locator('tr[data-node="critic/stride"]')
        critic_text = critic.inner_text()
        critic_vendor = critic.get_by_label(
            "critic/stride vendor", exact=True
        ).input_value()
        critic_model = critic.get_by_label(
            "critic/stride model", exact=True
        ).input_value()
        recritic = page.locator('tr[data-node="recritic/stride"]')
        recritic_text = recritic.inner_text()
        recritic_controls = recritic.locator(":is(input, select)").count()
        extract = page.locator('tr[data-node="extract"]').inner_text()
        where = page.locator('[data-part="nodes"] .advanced-body > .hint').inner_text()
        page.get_by_text("Advanced: node overrides").click()
        page.fill("#settings-search", "critic/stride")
        opened_by_search = page.locator('[data-part="nodes"]').get_attribute("open")
        found = page.locator("#settings-sections tr[data-node]:visible").evaluate_all(
            "rows => rows.map(row => row.dataset.node)"
        )
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "1 node has an override." in summary
    assert "Review independence: shared." in summary
    assert shown == list(LLM_NODES)
    assert "The model tier file sets this override." in critic_text
    assert (critic_vendor, critic_model) == ("anthropic", "claude-opus-5")
    assert "claude-opus-5" in recritic_text
    assert "Follows critic/stride." in recritic_text
    assert recritic_controls == 0
    assert "gpt-4.1-mini" in extract and "Base tier" in extract
    assert str(tiers) in where and '[nodes."<node>"]' in where
    assert found == ["critic/stride", "recritic/stride"]
    assert opened_by_search is not None


@pytest.mark.settings_page
def test_the_settings_page_sets_a_node_override_and_shows_a_breach(browser, tmp_path):
    """The choice "An override" for critic/stride shows a vendor choice and a
    model field on the tier's pair, with "Unsaved", "Was Strong tier", Undo
    and save-bar entries; Undo takes it away. A save that review independence
    refuses shows one short line for each framework on the row of review
    independence, with no file path and no variable, and the save-error box
    only counts the row and links to it (ADR 0170)."""
    from katra.claims import FRAMEWORK_NAMES
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    critic = 'tr[data-node="critic/stride"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": 1280, "height": 900})
        page.wait_for_selector("#settings-sections tr[data-node]", state="attached")
        page.get_by_text("Advanced: node overrides").click()
        before = page.locator(f"{critic} :is(input, select)").count()
        page.get_by_label("critic/stride runs on", exact=True).select_option(
            label="An override"
        )
        vendor = page.get_by_label("critic/stride vendor", exact=True).input_value()
        model = page.get_by_label("critic/stride model", exact=True).input_value()
        state = page.locator(critic).inner_text()
        listed = page.locator("#changes-list a").all_inner_texts()
        summary = page.locator('[data-part="nodes"] summary').inner_text()
        recritic = page.locator('tr[data-node="recritic/stride"]').inner_text()
        page.get_by_label("critic/stride vendor", exact=True).select_option("anthropic")
        users = page.locator(
            '.vendor-card[data-vendor="anthropic"] .vendor-users'
        ).inner_text()
        kept = page.locator("#changes-list").inner_text()
        page.locator(critic).get_by_role(
            "button", name="Undo: critic/stride runs on"
        ).click()
        after_undo = page.locator(f"{critic} :is(input, select)").count()
        runs_on = page.get_by_label("critic/stride runs on", exact=True).input_value()
        bar_hidden = page.locator("#save-bar").is_hidden()

        page.get_by_label("Review independence", exact=True).select_option(
            "distinct_model"
        )
        page.click("#save-changes")
        alert = page.locator(
            '[data-key="tiers.review_independence"] .problem[role="alert"]'
        )
        alert.wait_for()
        breach = alert.inner_text()
        box = page.locator("#save-errors").inner_text()
        link = page.locator("#save-errors a").get_attribute("href")
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert before == 1
    assert (vendor, model) == ("vertex", "gemini-2.5-pro")
    assert "Unsaved" in state and "Was Strong tier" in state
    assert listed == ["critic/stride vendor", "critic/stride model"]
    assert "1 node has an override." in summary
    assert "Follows critic/stride." in recritic
    assert users == "used by a node override"
    assert "Anthropic API key" not in kept
    assert after_undo == 1 and runs_on == "false"
    assert bar_hidden
    assert breach.splitlines() == [
        f"analyze/{name} and critic/{name} run on one model. Give critic/{name}"
        " an override, or set review independence to shared."
        for name in FRAMEWORK_NAMES
    ]
    assert [line for line in box.splitlines() if line] == [
        "The settings were not saved.",
        "Fix 1 row: Review independence.",
    ]
    assert link == "#setting-tiers-review_independence"


#: The width of each placeholder or chosen text of a field, and the room
#: inside the field: a span in the field's font holds the text, and its
#: ``scrollWidth`` must fit the field's ``clientWidth`` less its padding and,
#: for a number, its spin buttons.
_FIELD_FIT = """(fields) => fields.filter((field) => field.offsetParent).map((field) => {
  const style = getComputedStyle(field);
  const text = field.tagName === "SELECT" ? field.selectedOptions[0]?.text ?? "" : field.value || field.placeholder;
  const probe = document.createElement("span");
  probe.style.cssText = "position:absolute;visibility:hidden;white-space:pre";
  probe.style.font = style.font;
  probe.style.letterSpacing = style.letterSpacing;
  probe.textContent = text;
  document.body.append(probe);
  const width = probe.scrollWidth;
  probe.remove();
  const inner = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
  const controls = field.type === "number" ? 16 : field.tagName === "SELECT" ? 24 : 0;
  return { key: field.closest("[data-key]")?.dataset.key ?? field.getAttribute("aria-label"), text, width, room: field.clientWidth - inner - controls };
}).filter((field) => field.width > field.room)"""


@pytest.mark.settings_page
def test_the_sampling_and_override_fields_fit_at_390_px(browser, tmp_path):
    """At 390 px, the text of each sampling field and each node-override field
    fits its field: no placeholder, such as "Model default", is cut off."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": 390, "height": 900})
        page.wait_for_selector("#settings-sections tr[data-node]", state="attached")
        page.get_by_text("Advanced sampling").click()
        page.get_by_text("Advanced: node overrides").click()
        runs_on = page.get_by_label("critic/stride runs on", exact=True)
        runs_on.wait_for()
        runs_on.select_option(label="An override")
        page.get_by_label("critic/stride model", exact=True).fill("")
        fields = (
            '[data-key^="sampling."] :is(input, select), .node-table :is(input, select)'
        )
        checked = page.locator(fields).count()
        cut = page.locator(fields).evaluate_all(_FIELD_FIT)
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert checked > 20
    assert cut == []


@pytest.mark.settings_page
@pytest.mark.parametrize("width", [1280, 390])
def test_the_access_test_shows_its_result_below_its_button(browser, tmp_path, width):
    """Each vendor card has a "Test connection" button. A press shows the
    words and the remedy of the result below the button: offline mode
    sends no request and says so. The ``iam`` mode of Vertex AI has a test, so
    its button is on. The section has no horizontal scroll."""
    from tests.test_settings_env import hand_written, settings_app
    from webapp.settings_page import ACCESS_WORDS

    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": width, "height": 900})
        page.locator("#test-openai").click()
        result = page.locator("#test-result-openai")
        result.filter(has_text="Offline mode").wait_for()
        said = result.inner_text()
        vertex_on = page.locator("#test-vertex").is_enabled()
        wide = page.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
        page.close()
    words = ACCESS_WORDS["offline"]
    assert errors == [], f"the settings page raised: {errors}"
    assert said == f"{words.message} {words.remedy}"
    assert vertex_on
    assert not wide


@pytest.mark.settings_page
@pytest.mark.parametrize("width", [1280, 390])
def test_an_access_test_that_works_shows_each_low_ceiling_warning(
    browser, tmp_path, width, monkeypatch, supplied_transport
):
    """A test that works on a vendor whose model writes fewer output tokens
    than the target of its tier shows the warning of the route below the
    result. A stub answers each request with ``200``, so no request leaves."""
    import httpx

    from tests.test_settings_env import hand_written, settings_app

    async def works(client, request, **kwargs):
        return httpx.Response(200)

    monkeypatch.setattr(httpx.AsyncClient, "send", works)
    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": width, "height": 900})
        page.locator("#test-openai").click()
        warning = page.locator("#test-result-openai .access-warning")
        warning.wait_for()
        said = warning.inner_text()
        state = page.locator("#test-result-openai").get_attribute("data-result")
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert state == "works"
    assert said.startswith("The model gpt-4.1-mini writes at most 32768 output")
    assert "the target of the base tier is 49152" in said


@pytest.mark.settings_page
@pytest.mark.parametrize("width", [1280, 390])
def test_the_vertex_access_test_shows_the_login_command(
    browser, tmp_path, width, monkeypatch, supplied_transport
):
    """A press of "Test connection" on the Vertex AI card with no Google login
    shows the result, its remedy and the login command below the button. A
    fake ``google.auth.default`` finds no login, so no request leaves."""
    import google.auth
    from google.auth.exceptions import DefaultCredentialsError

    from tests.test_settings_env import hand_written, settings_app
    from webapp.settings_page import access_answer

    def no_login(**kwargs):
        raise DefaultCredentialsError("no login on this machine")

    monkeypatch.setattr(google.auth, "default", no_login)
    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": width, "height": 900})
        page.locator("#test-vertex").click()
        result = page.locator("#test-result-vertex")
        result.locator("code").wait_for()
        said = result.inner_text()
        state = result.get_attribute("data-result")
        command = result.locator("code").inner_text()
        page.close()
    answer = access_answer("vertex", "no_login", None, ())
    assert errors == [], f"the settings page raised: {errors}"
    assert state == "no_login"
    assert said == f"{answer['message']} {answer['remedy']} {answer['command']}"
    assert command == "gcloud auth application-default login"


#: The vendor of each card in the Models and vendors section, in its order.
_CARDS = """() => [...document.querySelectorAll("#models .vendor-card")]
  .filter((card) => !card.hidden).map((card) => card.dataset.vendor)"""


@pytest.mark.settings_page
def test_a_vendor_card_shows_only_while_a_tier_or_an_override_uses_its_vendor(
    browser, tmp_path
):
    """The Models and vendors section shows the tiers grid, the sampling
    panel, then one card for each vendor that a tier or a node override uses,
    then the node overrides.
    A card names its vendor in a heading and drops the vendor name from each
    row label; the field, the search and the save bar keep the full label. The
    login command of the ``iam`` mode sits in a "Credentials" row, and a search
    for "credentials", "sign-in" or "login" finds it. An unsaved change of a
    tier's vendor adds and removes a card at once."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": 1280, "height": 900})
        page.wait_for_selector("#models .vendor-card", state="attached")
        order = page.evaluate(
            """() => [...document.querySelectorAll("#models > *")]
              .map((each) => each.className || each.tagName.toLowerCase())"""
        )
        before = page.evaluate(_CARDS)
        vertex = page.locator('.vendor-card[data-vendor="vertex"]')
        heading = vertex.locator("h3").inner_text()
        users = vertex.locator(".vendor-users").inner_text()
        project = page.locator("#name-credentials-vertex-project").inner_text()
        button = vertex.locator(".vendor-card-foot button").inner_text()
        foot = vertex.locator(
            ".vendor-card-foot > .help:not(.access-result)"
        ).inner_text()
        iam = vertex.locator(".setting", has=page.locator(".command"))
        iam_name = iam.locator(".setting-name").inner_text()
        iam_found = []
        for word in ("credentials", "sign-in", "login"):
            page.fill("#settings-search", word)
            iam_found.append(iam.is_visible())
        page.fill("#settings-search", "vertex project")
        found = page.locator("#setting-credentials-vertex-project").is_visible()
        page.fill("#settings-search", "vertex ai project")
        found_full = page.locator("#setting-credentials-vertex-project").is_visible()
        page.fill("#settings-search", "")
        page.get_by_label("Strong tier vendor", exact=True).select_option("anthropic")
        switched = page.evaluate(_CARDS)
        key = page.locator("#name-credentials-anthropic-api_key").inner_text()
        page.get_by_role("button", name="Replace the key: Anthropic API key").click()
        page.get_by_label("Anthropic API key", exact=True).fill("sk-test")
        listed = page.locator("#changes-list a").all_inner_texts()
        page.get_by_label("Strong tier vendor", exact=True).select_option("vertex")
        back = page.evaluate(_CARDS)
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    held = [name for name in order if name in {"tier-grid", "vendor-card", "advanced"}]
    assert held == ["tier-grid", "advanced", "vendor-card", "vendor-card", "advanced"]
    assert before == ["vertex", "openai"]
    assert (heading, users) == ("Vertex AI", "used by the Strong tier")
    assert (project, button) == ("Project", "Test connection")
    assert foot == "The test uses the saved settings and runs no model."
    assert iam_name == "Credentials"
    assert iam_found == [True, True, True]
    assert found and found_full
    assert switched == ["anthropic", "openai"]
    assert key == "API key"
    assert "Anthropic API key" in listed
    assert back == ["vertex", "openai"]


@pytest.mark.settings_page
def test_the_settings_page_shows_the_binding_that_the_loader_gives(browser, tmp_path):
    """The pair that each node row shows, and whether it shows an override,
    equal what ``binding_of`` gives for the same settings: a file override, a
    page row over its model, a page override, and each re-ask (ADR 0170)."""
    from katra.model_tiers import (
        LLM_NODES,
        VARIABLE_OVERRIDE_NODES,
        load_model_tiers,
        tier_named,
    )
    from katra.settings_variables import settings_env
    from tests.test_settings_env import hand_written, settings_app

    tiers = tmp_path / "model_tiers.toml"
    tiers.write_text(
        (REPO_ROOT / "config" / "model_tiers.toml").read_text(encoding="utf-8")
        + '\n[nodes."critic/stride"]\nvendor = "anthropic"\n'
        'model = "claude-opus-5"\n',
        encoding="utf-8",
    )
    rows = hand_written(
        KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL="claude-opus-5-5",
        KATRA_MODEL_NODE_CRITIC_ASVS_VENDOR="openai",
        KATRA_MODEL_NODE_CRITIC_ASVS_MODEL="gpt-5.6-sol",
    )
    process = {"KATRA_TIERS_FILE": str(tiers)}
    loaded = load_model_tiers(tiers, settings_env(process, rows, {}))
    app, _ = settings_app(tmp_path, rows, **process)
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector("#settings-sections tr[data-node]", state="attached")
        page.get_by_text("Advanced: node overrides").click()
        shown = {}
        for node in LLM_NODES:
            line = page.locator(f'tr[data-node="{node}"]')
            vendor = line.get_by_label(f"{node} vendor", exact=True)
            if vendor.count():
                model = line.get_by_label(f"{node} model", exact=True).input_value()
                shown[node] = (vendor.input_value(), model, True)
            else:
                text = line.locator("td").nth(1).inner_text()
                shown[node] = (*text.split(" · "), False)
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    for node in LLM_NODES:
        selection = loaded.resolve_model(node)
        override = (
            node in VARIABLE_OVERRIDE_NODES
            and tier_named(loaded.binding_of(node)) is None
        )
        # A vendor choice holds the registry name, and a line of text shows
        # the display name.
        vendor = (
            selection.vendor if override else VENDORS[selection.vendor].display_name
        )
        assert shown[node] == (vendor, selection.model, override), node


@pytest.mark.settings_page
def test_an_override_starts_with_no_pair_where_its_tier_has_none(browser, tmp_path):
    """Where the tier selects no pair, "An override" still shows its vendor
    choice and its model field, with nothing chosen (ADR 0170)."""
    from tests.test_settings_env import hand_written, settings_app

    rows = {
        var: value
        for var, value in hand_written().items()
        if not var.startswith("KATRA_MODEL_STRONG_")
    }
    app, _ = settings_app(tmp_path, rows)
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector("#settings-sections tr[data-node]", state="attached")
        page.get_by_text("Advanced: node overrides").click()
        page.get_by_label("critic/stride runs on", exact=True).select_option(
            label="An override"
        )
        runs_on = page.get_by_label("critic/stride runs on", exact=True).input_value()
        vendor = page.get_by_label("critic/stride vendor", exact=True).input_value()
        model = page.get_by_label("critic/stride model", exact=True).input_value()
        state = page.locator('tr[data-node="critic/stride"] td').first.inner_text()
        bar_hidden = page.locator("#save-bar").is_hidden()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert (runs_on, vendor, model) == ("true", "", "")
    assert "Unsaved" not in state and bar_hidden


@pytest.mark.settings_page
def test_the_settings_page_saves_resets_and_refuses_a_stale_tab(browser, tmp_path):
    from tests.test_settings_env import hand_written, settings_app, stored

    app, store = settings_app(tmp_path, hand_written())
    timeout = '[data-key="resilience.timeout_ms"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        other, other_errors = opened(browser, url + "/settings")
        for each in (page, other):
            each.get_by_text("Retries and timeouts").click()
        page.locator(f"{timeout} input").fill("")
        page.locator("#settings-search").click()
        assert page.locator(f"{timeout} input").get_attribute("aria-invalid") == "true"
        assert (
            "Enter a whole number"
            in page.locator(f"{timeout} .field-error").inner_text()
        )
        page.click("#save-changes")
        page.wait_for_selector("#save-errors", state="visible")
        refused = page.locator("#save-errors").inner_text()

        page.locator(f"{timeout} input").fill("5000")
        listed = page.locator("#changes-list a").all_inner_texts()
        save_settings(page)
        page.wait_for_selector("#save-status", state="visible")
        status = page.locator("#save-status").inner_text()
        changed = page.locator(timeout).inner_text()
        written = stored(store).values

        other.locator('[data-key="resilience.attempts"] input').fill("2")
        other.click("#save-changes")
        other.wait_for_selector("#save-errors", state="visible")
        stale = other.locator("#save-errors").inner_text()

        page.locator(timeout).get_by_role("button", name="Reset to shipped").click()
        said = save_settings(page)
        page.wait_for_selector("#save-bar", state="hidden")
        reset = stored(store).values
        page.close()
        other.close()
    assert errors == other_errors == [], f"the settings page raised: {errors}"
    assert listed == ["Timeout of one call"]
    assert "Timeout of one call: Enter a whole number." in refused
    assert "next analysis uses the new settings" in status
    assert "Shipped: 300000" in changed and "Reset to shipped" in changed
    assert written["KATRA_TIMEOUT_MS"] == "5000"
    assert "KATRA_TIMEOUT_MS" not in reset
    assert "Timeout of one call: 5000 → 300000" in said
    assert "Reload the page" in stale


@pytest.mark.settings_page
def test_the_store_rows_show_only(browser, tmp_path):
    """Only the process environment sets a store setting, so each store row
    shows its value and offers no control (ADR 0153). The Storage group and
    the Network group each list their own settings that are not set."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    shown = "#settings-sections [data-key^='store.']"
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector(shown)
        on_default = page.eval_on_selector_all(
            shown, "rows => rows.map(r => r.dataset.key)"
        )
        controls = page.locator("#environment :is(input, select)").count()
        said = page.locator("#environment").inner_text()
        groups = page.locator("#environment .settings-sub").all_inner_texts()
        unset = page.locator("#environment .not-set-line").all_inner_texts()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    # With no store setting, the page shows the default SQLite store (ADR 0111).
    assert set(on_default) == {
        "store.job_store",
        "store.database_url",
        "store.object_store",
        "store.object_root",
    }
    assert controls == 0
    assert groups == ["Storage", "Network"]
    assert unset[0] == "Not set: Retention days, Audit retention days."
    assert unset[1].startswith("Not set: Certificate file")
    assert said.count("only shows them") == 1


@pytest.mark.settings_page
def test_a_thinking_row_follows_its_tier_model_and_resets_to_the_default(
    browser, tmp_path
):
    """The base tier's model takes no level, the strong tier's model takes one,
    "Model default" removes a saved level, and a model typed on the
    page that takes none hides the levels before any save."""
    from tests.test_settings_env import hand_written, settings_app, stored

    app, store = settings_app(tmp_path, hand_written())
    base = '[data-key="sampling.base.thinking"]'
    strong = '[data-key="sampling.strong.thinking"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector(strong)
        base_text = page.locator(base).inner_text()
        base_selects = page.locator(f"{base} select").count()
        offered = page.locator(f"{strong} select option").all_inner_texts()

        page.select_option(f"{strong} select", "high")
        save_settings(page)
        page.wait_for_selector("#save-status", state="visible")
        written = stored(store).values

        page.select_option(f"{strong} select", "")
        save_settings(page)
        page.wait_for_selector(f"{strong} >> text=Unsaved", state="detached")
        removed = stored(store).values

        page.select_option('[data-key="tiers.strong.vendor"] select', "openai")
        model = page.locator('[data-key="tiers.strong.model"] input')
        model.fill("gpt-4o-2024-08-06")
        model.press("Tab")
        # The page draws the rows again after the focus moves.
        page.locator(strong).get_by_text(
            "This model takes no thinking level."
        ).wait_for()
        typed = page.locator(strong).inner_text()
        typed_selects = page.locator(f"{strong} select").count()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "This model takes no thinking level." in base_text
    assert base_selects == 0
    assert offered == ["Model default", "low", "medium", "high"]
    assert written["KATRA_SAMPLING_STRONG_THINKING"] == "high"
    assert "KATRA_SAMPLING_STRONG_THINKING" not in removed
    assert "This model takes no thinking level." in typed
    assert typed_selects == 0


def _open_sampling(page) -> None:
    """Open the "Advanced sampling" disclosure, so its cells have text."""
    page.wait_for_selector('details[data-part="sampling"]', state="attached")
    page.locator('details[data-part="sampling"] summary').click()


@pytest.mark.settings_page
def test_a_sampling_field_shows_only_where_the_tier_model_takes_the_param(
    browser, tmp_path
):
    """A tier whose model takes no temperature, top p or seed shows a note in
    place of each field, and the output cap always shows. A model chosen on
    the page that takes each param shows the fields before any save, and so
    does a model that the model list does not hold."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_BASE_VENDOR="anthropic",
            KATRA_MODEL_BASE_MODEL="claude-opus-4-7",
        ),
    )
    params = ("temperature", "top_p", "seed")
    base = {param: f'[data-key="sampling.base.{param}"]' for param in params}
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        _open_sampling(page)
        hidden = {
            param: page.locator(cell).inner_text() for param, cell in base.items()
        }
        hidden_inputs = page.locator(
            ", ".join(f"{cell} input" for cell in base.values())
        ).count()
        strong_inputs = page.locator(
            ", ".join(f'[data-key="sampling.strong.{param}"] input' for param in params)
        ).count()
        cap_input = page.locator(
            '[data-key="sampling.base.max_output_tokens"] input'
        ).count()

        page.select_option('[data-key="tiers.base.vendor"] select', "openai")
        model = page.locator('[data-key="tiers.base.model"] input')
        model.fill("gpt-4o")
        model.press("Tab")
        page.locator(f"{base['seed']} input").wait_for()
        listed_inputs = page.locator(
            ", ".join(f"{cell} input" for cell in base.values())
        ).count()

        model.fill("an-unlisted-model")
        model.press("Tab")
        page.locator(f"{base['seed']} input").wait_for()
        unlisted_inputs = page.locator(
            ", ".join(f"{cell} input" for cell in base.values())
        ).count()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "This model takes no temperature." in hidden["temperature"]
    assert "This model takes no top p." in hidden["top_p"]
    assert "This model takes no seed." in hidden["seed"]
    assert hidden_inputs == 0
    assert strong_inputs == 3
    assert cap_input == 1
    assert listed_inputs == 3
    assert unlisted_inputs == 3


@pytest.mark.settings_page
def test_an_override_removes_a_field_that_its_model_does_not_take_from_its_tier(
    browser, tmp_path
):
    """An override uses its tier's sampling, so a field shows on the tier only
    where the override's model takes it too, and the note names the node. A
    choice of the tier for that node on the page shows the field again."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR="vertex",
            KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL="claude-sonnet-4-6",
        ),
    )
    seed = '[data-key="sampling.strong.seed"]'
    temperature = '[data-key="sampling.strong.temperature"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        _open_sampling(page)
        said = page.locator(seed).inner_text()
        seed_inputs = page.locator(f"{seed} input").count()
        temperature_inputs = page.locator(f"{temperature} input").count()

        page.locator('details[data-part="nodes"] summary').click()
        page.get_by_label("critic/stride runs on", exact=True).select_option("false")
        page.locator(f"{seed} input").wait_for()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "The model of critic/stride takes no seed." in said
    assert seed_inputs == 0
    assert temperature_inputs == 1


@pytest.mark.settings_page
def test_a_saved_value_that_the_model_does_not_take_stays_until_it_is_cleared(
    browser, tmp_path
):
    """A saved temperature on a model that takes none keeps its field, with an
    error that says why and a Clear button. Clear removes the value, the note
    takes the place of the field, and the save removes the row."""
    from tests.test_settings_env import hand_written, settings_app, stored

    app, store = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_BASE_VENDOR="anthropic",
            KATRA_MODEL_BASE_MODEL="claude-opus-4-7",
            KATRA_SAMPLING_BASE_TEMPERATURE="0.2",
        ),
    )
    cell = '[data-key="sampling.base.temperature"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        _open_sampling(page)
        held = page.locator(f"{cell} input").input_value()
        error = page.locator(f"{cell} [role=alert]").inner_text()
        page.click("#clear-sampling-base-temperature")
        page.locator(cell).get_by_text("This model takes no temperature.").wait_for()
        cleared_inputs = page.locator(f"{cell} input").count()
        save_settings(page)
        page.wait_for_selector("#save-status", state="visible")
        written = stored(store).values
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert held == "0.2"
    assert error == (
        "This model takes no temperature."
        " Clear the value, or choose a model that takes it."
    )
    assert cleared_inputs == 0
    assert "KATRA_SAMPLING_BASE_TEMPERATURE" not in written


@pytest.mark.settings_page
def test_an_override_whose_model_takes_no_level_holds_the_tier_thinking_row(
    browser, tmp_path
):
    """An override with no sampling block uses its tier's thinking level, so
    the tier's thinking row counts the override's model. A saved level keeps
    its choice, with an error that names the node and a Clear button. Clear
    removes the level, the note takes the place of the choice, and the save
    removes the row."""
    from tests.test_settings_env import hand_written, settings_app, stored

    app, store = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR="openai",
            KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL="gpt-4o-2024-08-06",
            KATRA_SAMPLING_STRONG_THINKING="high",
        ),
    )
    cell = '[data-key="sampling.strong.thinking"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        _open_sampling(page)
        held = page.locator(f"{cell} select").input_value()
        error = page.locator(f"{cell} [role=alert]").inner_text()
        page.click("#clear-sampling-strong-thinking")
        page.locator(cell).get_by_text(
            "The model of critic/stride takes no thinking level."
        ).wait_for()
        cleared_selects = page.locator(f"{cell} select").count()
        save_settings(page)
        page.wait_for_selector("#save-status", state="visible")
        written = stored(store).values
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert held == "high"
    assert error == (
        "The model of critic/stride takes no thinking level."
        " Clear the value, or choose a model that takes it."
    )
    assert cleared_selects == 0
    assert "KATRA_SAMPLING_STRONG_THINKING" not in written


@pytest.mark.settings_page
@pytest.mark.parametrize(
    ("saved", "error"),
    [
        (None, None),
        ("1", None),
        (
            "0.2",
            (
                "This model takes only temperature 1."
                " Clear the value, or choose a model that takes it."
            ),
        ),
    ],
)
def test_a_model_that_takes_one_temperature_refuses_only_another_value(
    browser, tmp_path, saved, error
):
    """A model that takes only a temperature of 1 hides the field and says
    so. A saved 1 keeps its field with that note and no error, as the save
    takes it. Another saved value keeps its field with an error."""
    from tests.test_settings_env import hand_written, settings_app

    env = {
        "KATRA_MODEL_BASE_VENDOR": "openai",
        "KATRA_MODEL_BASE_MODEL": "gpt-5.6-terra",
    }
    if saved is not None:
        env["KATRA_SAMPLING_BASE_TEMPERATURE"] = saved
    app, _ = settings_app(tmp_path, hand_written(**env))
    cell = '[data-key="sampling.base.temperature"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        _open_sampling(page)
        page.locator(cell).get_by_text("temperature 1").first.wait_for()
        inputs = page.locator(f"{cell} input")
        held = inputs.input_value() if inputs.count() else None
        notes = page.locator(f"{cell} small.hint").all_inner_texts()
        alerts = page.locator(f"{cell} [role=alert]").all_inner_texts()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert held == saved
    if error is None:
        assert "This model takes only temperature 1." in notes
        assert alerts == []
    else:
        assert alerts == [error]


@pytest.mark.settings_page
@pytest.mark.parametrize(
    ("env", "said"),
    [
        (
            {
                "KATRA_MODEL_STRONG_VENDOR": "openai",
                "KATRA_MODEL_STRONG_MODEL": "gpt-5.6-terra",
                "KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR": "anthropic",
                "KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL": "claude-opus-4-7",
            },
            "The model of critic/stride takes no temperature.",
        ),
        (
            {
                "KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR": "openai",
                "KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL": "gpt-5.6-terra",
            },
            "The model of critic/stride takes only temperature 1.",
        ),
    ],
)
@pytest.mark.parametrize("saved", [None, "1"])
def test_the_temperature_note_names_the_override_that_refuses_the_value(
    browser, tmp_path, env, said, saved
):
    """Of the models that do not take a temperature, the note names the
    first that refuses the value. A tier model that takes only 1 does not
    hide an override whose model takes none. A saved 1 is an error only where
    a model takes no temperature."""
    from tests.test_settings_env import hand_written, settings_app

    if saved is not None:
        env = env | {"KATRA_SAMPLING_STRONG_TEMPERATURE": saved}
    app, _ = settings_app(tmp_path, hand_written(**env))
    cell = '[data-key="sampling.strong.temperature"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        _open_sampling(page)
        page.locator(cell).get_by_text("critic/stride").first.wait_for()
        text = page.locator(cell).inner_text()
        alerts = page.locator(f"{cell} [role=alert]").count()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert said in text
    assert alerts == (1 if saved is not None and "takes no" in said else 0)


@pytest.mark.settings_page
def test_a_thinking_level_gets_no_model_note(browser, tmp_path):
    """The note of a model outside the model list sits only under a model
    row. A thinking row whose level the model takes shows no such note."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_STRONG_MODEL="gemini-2.5-flash",
            KATRA_SAMPLING_STRONG_THINKING="low",
        ),
    )
    strong = '[data-key="sampling.strong.thinking"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector(f"{strong} select")
        said = page.locator(strong).inner_text()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "Not in the model list" not in said


@pytest.mark.settings_page
def test_the_settings_page_saves_a_key_with_the_vendor_that_needs_it(browser, tmp_path):
    from katra.secret_key import decrypt
    from tests.test_settings_env import KEY, hand_written, settings_app, stored

    key = "sk-typed-in-the-browser-never-shown"
    app, store = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_STRONG_VENDOR="anthropic",
            KATRA_MODEL_STRONG_MODEL="claude-opus-5",
        ),
    )
    vendor = '[data-key="tiers.strong.vendor"] select'
    key_row = '#settings-sections [data-key="credentials.anthropic.api_key"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector(key_row)
        page.select_option(vendor, "openai")
        hidden = page.locator(key_row).count()

        page.select_option(vendor, "anthropic")
        page.locator(key_row).get_by_role("button", name="Replace the key").click()
        page.locator(f"{key_row} input").fill(key)
        listed = page.locator("#changes-list").inner_text()
        said = save_settings(page)
        page.wait_for_selector("#save-status", state="visible")
        shown = page.locator(key_row).inner_text()
        html = page.content()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert hidden == 0
    assert "Anthropic API key: replaced" in said
    assert key not in said
    assert listed == "Anthropic API key"
    assert "Key saved" in shown
    assert key not in html
    sealed = stored(store).ciphertexts["KATRA_ANTHROPIC_API_KEY_FILE"]
    assert key.encode() not in sealed
    assert decrypt(KEY, "KATRA_ANTHROPIC_API_KEY_FILE", "ciphertext", sealed) == key


@pytest.mark.settings_page
def test_a_new_install_opens_the_models_section_with_its_steps(browser, tmp_path):
    """An administrator of a new install, where no tier names a vendor, goes
    from the form to the Models and vendors section, which shows the steps of
    the setup and no error."""
    from tests.test_settings_env import settings_app

    app, _ = settings_app(tmp_path, {}, keys={})
    for url in serve(app):
        page, errors = opened(browser, url + "/")
        page.wait_for_selector("#models #new-install")
        landed = page.url
        steps = page.locator("#new-install").inner_text()
        banner = page.locator("#engine-error").is_hidden()
        seen = in_view(page, "#new-install")
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert landed.endswith("/settings#models")
    assert "Choose a vendor and a model for each tier" in steps
    assert "give the credentials of the vendor" in steps
    assert "check the credentials with the vendor" in steps
    assert "Test connection" in steps
    assert banner
    assert seen


def test_a_member_of_a_new_install_gets_the_not_ready_page(browser, tmp_path):
    from tests.factories import in_thread, seed_login
    from tests.test_settings_env import settings_app

    app, _ = settings_app(tmp_path, {}, keys={})
    for url in serve(app):
        accounts = app.state.access.tables.accounts
        app.state.test_session = in_thread(seed_login(accounts, "bob", role="member"))
        page, errors = opened(browser, url + "/")
        landed = page.url
        heading = page.locator("h1").inner_text()
        text = page.locator("main").inner_text()
        page.close()
    assert errors == [], f"the page raised: {errors}"
    assert landed == url + "/"
    assert heading == "Katra is not ready"
    assert "Ask an administrator" in text


@pytest.mark.settings_page
def test_a_failed_deployment_shows_the_diagnostic_with_the_message_closed(
    browser, tmp_path
):
    from tests.test_settings_env import hand_written, settings_app

    tiers = tmp_path / "model_tiers.toml"
    tiers.write_text("version = [\n", encoding="utf-8")
    app, _ = settings_app(tmp_path, hand_written(), KATRA_TIERS_FILE=str(tiers))
    for url in serve(app):
        page, errors = opened(browser, url + "/")
        heading = page.locator("h1").inner_text()
        failure = page.locator("main .problem").inner_text()
        repair = page.locator("#repair-link").get_attribute("href")
        closed = page.locator("details.error-message pre").is_hidden()
        page.locator("details.error-message summary").click()
        opened_message = page.locator("details.error-message pre").is_visible()
        sidebar = page.locator("#logout").count()
        page.click("#repair-link")
        page.wait_for_selector("#engine-error #repair-link")
        banner = page.locator("#engine-error").inner_text()
        banner_closed = page.locator("#engine-error details code").is_hidden()
        page.close()
    assert errors == [], f"the page raised: {errors}"
    assert heading == "Katra is not ready"
    assert "The model settings do not load." in failure
    assert repair == "/settings#models"
    assert closed and opened_message
    assert sidebar == 1
    assert banner.startswith("Katra is not ready. The model settings do not load.")
    assert banner_closed


#: A display name with an apostrophe, which the name rule takes and each
#: page must show as its characters in markup, an attribute and a script.
_BRAND = "O'Hara Threat Lab"


@pytest.mark.settings_page
def test_each_page_shows_the_brand_name_and_never_katra(browser, tmp_path):
    """With a display name set, each page shows the name in its title, its
    text and the label of the link home, and never "Katra" (#2724): the form,
    the Settings, the Audit, the account and the sign-in pages, the login
    page and the logged-out page. A page script reads the name from the page,
    and the diagnostic page and the banner of a failed Deployment name it."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(
        tmp_path / "ready",
        hand_written(
            KATRA_MODEL_STRONG_VENDOR="anthropic",
            KATRA_MODEL_STRONG_MODEL="claude-opus-5",
        ),
        KATRA_BRAND_NAME=_BRAND,
    )
    shown = {}
    for url in serve(app):
        for path in ("/", "/settings", "/audit", "/sign-in", "/account", "/login"):
            page, errors = opened(browser, url + path)
            page.wait_for_load_state("load")
            shown[path] = (
                page.title(),
                page.locator("body").inner_text(),
                page.locator("body").get_attribute("data-brand"),
                page.locator("a.brand").get_attribute("aria-label")
                if page.locator("a.brand").count()
                else None,
                page.evaluate("() => brandName()"),
                errors,
            )
            page.close()
        page, errors = opened(browser, url + "/logged-out")
        logged_out = page.locator("h1").inner_text()
        page.close()
    for path, (title, text, attribute, home, scripted, errors) in shown.items():
        assert errors == [], f"{path} raised: {errors}"
        assert title.endswith(_BRAND), path
        assert "Katra" not in title + text, path
        assert attribute == scripted == _BRAND, path
        assert home in (None, f"{_BRAND} home"), path
    assert shown["/login"][1].startswith(_BRAND)
    assert logged_out == f"You logged out of {_BRAND}"

    tiers = tmp_path / "failed" / "model_tiers.toml"
    tiers.parent.mkdir(mode=0o700)
    tiers.write_text("version = [\n", encoding="utf-8")
    app, _ = settings_app(
        tmp_path / "failed",
        hand_written(),
        KATRA_TIERS_FILE=str(tiers),
        KATRA_BRAND_NAME=_BRAND,
    )
    for url in serve(app):
        page, errors = opened(browser, url + "/")
        heading = page.locator("h1").inner_text()
        page.click("#repair-link")
        page.wait_for_selector("#engine-error #repair-link")
        banner = page.locator("#engine-error").inner_text()
        page.close()
    assert errors == [], f"the page raised: {errors}"
    assert heading == f"{_BRAND} is not ready"
    assert banner.startswith(f"{_BRAND} is not ready.")


def logo_app(directory, width: int, height: int, **process: str):
    """The settings app of a ready Deployment whose store holds a logo of
    ``width`` × ``height`` px, made by the image decoder."""
    from katra.brand import LOGO_ROW, Logo, logo_upload, logo_value
    from tests.test_image_decoder import _png
    from tests.test_settings_env import TEST_KEYS, hand_written, settings_app

    logo = logo_upload(_png(width, height))
    assert isinstance(logo, Logo), logo
    rows = hand_written(
        KATRA_MODEL_STRONG_VENDOR="anthropic",
        KATRA_MODEL_STRONG_MODEL="claude-opus-5",
    )
    return settings_app(
        directory, {**rows, LOGO_ROW: logo_value(logo)}, TEST_KEYS, **process
    )


def _box(page, selector: str) -> tuple[int, int]:
    """The rendered width and height of ``selector``, in whole pixels."""
    box = page.locator(selector).bounding_box()
    assert box is not None, selector
    return round(box["width"]), round(box["height"])


def test_the_sidebar_shows_the_logo_and_each_page_links_its_tab_icons(
    browser, tmp_path
):
    """With a logo stored, the link home of the sidebar shows it 32 px tall
    with its ratio and the brand name as its ``alt``, and the folded sidebar
    keeps it inside its width (#2725). Each page, the login page too, links
    the tab icon of 32 px and the home-screen icon of 180 px, and each link
    answers a square PNG of its size."""
    app, _ = logo_app(tmp_path, 128, 64, KATRA_BRAND_NAME=_BRAND)
    icons = {}
    for url in serve(app):
        page, errors = opened(browser, url + "/")
        page.wait_for_load_state("load")
        logo = page.locator("a.brand img.brand-logo")
        alt = logo.get_attribute("alt")
        loaded = logo.evaluate("(img) => img.complete && img.naturalHeight")
        open_box = _box(page, "a.brand img")
        page.click("#sidebar-toggle")
        page.wait_for_selector(".workspace.sidebar-collapsed")
        folded_box = _box(page, "a.brand img")
        folded_visible = logo.is_visible()
        links = {
            rel: page.locator(f'link[rel="{rel}"]').get_attribute("href")
            for rel in ("icon", "apple-touch-icon")
        }
        for rel, href in links.items():
            answer = page.request.get(url + href)
            icons[rel] = (answer.status, answer.headers["content-type"], answer.body())
        page.close()
        login, login_errors = opened(browser, url + "/login")
        login_links = login.locator('link[rel="icon"], link[rel="apple-touch-icon"]')
        login_count = login_links.count()
        login.close()
    assert errors == login_errors == [], f"the pages raised: {errors} {login_errors}"
    assert alt == _BRAND
    assert loaded == 64
    assert open_box == (64, 32)
    assert folded_visible
    assert folded_box[0] <= 44 and folded_box[1] == 32
    assert login_count == 2
    for rel, side in (("icon", 32), ("apple-touch-icon", 180)):
        status, kind, body = icons[rel]
        assert (status, kind) == (200, "image/png"), rel
        assert png_size(body) == Size(width=side, height=side), rel


def test_a_wide_logo_keeps_its_ratio_inside_the_sidebar_width(browser, tmp_path):
    """A logo of 512 × 64 px is 256 px wide at 32 px tall. The sidebar caps
    its box at 120 px, and the image keeps its ratio inside the box."""
    app, _ = logo_app(tmp_path, 512, 64)
    for url in serve(app):
        page, errors = opened(browser, url + "/")
        page.wait_for_load_state("load")
        box = _box(page, "a.brand img")
        fit = page.locator("a.brand img").evaluate(
            "(img) => getComputedStyle(img).objectFit"
        )
        toggle_visible = page.locator("#sidebar-toggle").is_visible()
        page.close()
    assert errors == []
    assert box == (120, 32)
    assert fit == "contain"
    assert toggle_visible


def test_with_no_logo_the_sidebar_keeps_the_stack_icon_and_no_icon_link(
    browser, tmp_path
):
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/")
        page.wait_for_load_state("load")
        images = page.locator("a.brand img").count()
        icon_visible = page.locator("a.brand svg").is_visible()
        links = page.locator('link[rel="icon"], link[rel="apple-touch-icon"]').count()
        page.close()
    assert errors == []
    assert (images, icon_visible, links) == (0, True, 0)


@pytest.mark.settings_page
def test_a_save_that_selects_the_models_links_to_the_analysis_form(browser, tmp_path):
    """The save that starts the engine of a new install says that Katra is
    ready, and its link opens the form of a new analysis."""
    from tests.test_settings_env import settings_app

    app, _ = settings_app(tmp_path, {}, keys={})
    key_row = '#settings-sections [data-key="credentials.openai.api_key"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings#models")
        page.wait_for_selector("#new-install")
        for tier, model in (("base", "gpt-4.1-mini"), ("strong", "gpt-5.6-sol")):
            page.select_option(f'[data-key="tiers.{tier}.vendor"] select', "openai")
            page.fill(f'[data-key="tiers.{tier}.model"] input', model)
        page.wait_for_selector(key_row)
        replace = page.locator(key_row).get_by_role("button", name="Replace the key")
        if replace.count():
            replace.click()
        page.locator(f"{key_row} input").fill("sk-typed-for-a-new-install")
        listed = page.locator("#changes-list").inner_text()
        save_settings(page)
        page.wait_for_selector("#save-status", state="visible")
        said = page.locator("#save-status").inner_text()
        steps = page.locator("#new-install").count()
        page.click("#start-analysis")
        page.wait_for_selector("#analyze")
        landed = page.url
        page.close()
    assert errors == [], f"the page raised: {errors}"
    assert "OpenAI API key" in listed
    assert "Katra is ready to run an analysis." in said
    assert steps == 0
    assert landed == url + "/"


@pytest.mark.settings_page
@pytest.mark.parametrize("run", ["certified", "uncertified", "no run"])
def test_the_uncertified_notes_show_or_hide_together(browser, tmp_path, run):
    """The row notes, the note above the Models grid, the warning of the
    "Advanced sampling" panel and the effect in the confirmation show only
    where the newest finished run was certified."""
    from katra.certification import CertifyResult, UncertifiedNode
    from tests.test_settings_env import hand_written, seed_finished_run, settings_app
    from webapp.settings_page import UNCERTIFIED_NOTE

    app, store = settings_app(tmp_path, hand_written())
    unblessed = tuple(
        UncertifiedNode(node=node, fingerprint="f" * 64)
        for node in ("extract", "critic_stride")
    )
    if run != "no run":
        certified = run == "certified"
        seed_finished_run(
            store,
            CertifyResult(
                certified=certified, uncertified=() if certified else unblessed
            ),
        )
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector('[data-key="tiers.strong.model"] input')
        models = page.locator("#models").inner_text()
        page.get_by_role("switch", name="Require a certified configuration").click()
        page.get_by_text("Advanced sampling").click()
        warned = page.locator('[data-part="sampling"] .problem').is_visible()
        page.fill('[data-key="tiers.strong.model"] input', "gemini-2.5-flash")
        page.press('[data-key="tiers.strong.model"] input', "Tab")
        page.click("#save-changes")
        said = confirmation(page).inner_text()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert (UNCERTIFIED_NOTE in models) is (run == "certified")
    assert warned is (run == "certified")
    assert (UNCERTIFIED_NOTE in said) is (run == "certified")


@pytest.mark.settings_page
def test_a_logo_and_a_name_save_through_the_settings_confirmation(browser, tmp_path):
    """The Brand rows go through the check, the confirmation and the save of
    the Settings page (#2723). The name field trims its spaces. A file that
    the rule refuses shows the rule on the logo row and saves nothing; a file
    that passes shows "Logo: saved" in the confirmation, and after the save
    the row shows the stored logo from ``/brand/logo``."""
    from tests.test_image_decoder import _png
    from tests.test_settings_env import hand_written, settings_app, stored

    app, store = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_STRONG_VENDOR="anthropic",
            KATRA_MODEL_STRONG_MODEL="claude-opus-5",
        ),
    )
    small = tmp_path / "small.png"
    small.write_bytes(_png(128, 32))
    logo = tmp_path / "logo.png"
    logo.write_bytes(_png(128, 64))
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector('[data-key="brand.logo"] input[type=file]')
        page.fill('[data-key="brand.name"] input', "  Acme Security  ")
        page.set_input_files('[data-key="brand.logo"] input[type=file]', str(small))
        page.click("#save-changes")
        page.wait_for_selector('[data-key="brand.logo"] .problem')
        refused = page.inner_text('[data-key="brand.logo"] .problem')
        after_refusal = stored(store)
        page.set_input_files('[data-key="brand.logo"] input[type=file]', str(logo))
        page.click("#save-changes")
        said = confirmation(page).inner_text()
        confirmation(page).get_by_role("button", name="Save", exact=True).click()
        page.wait_for_selector("#save-status", state="visible")
        page.wait_for_selector('[data-key="brand.logo"] img.logo-preview')
        shown = page.evaluate(
            "() => document.querySelector('[data-key=\"brand.logo\"] img').naturalHeight"
        )
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "at least 64 px tall" in refused
    assert "KATRA_BRAND_NAME" not in after_refusal.values
    assert after_refusal.logo is None
    assert "Display name: Katra → Acme Security" in said
    assert "Logo: saved" in said
    after = stored(store)
    assert after.values["KATRA_BRAND_NAME"] == "Acme Security"
    assert after.logo is not None
    assert shown == 64


@pytest.mark.settings_page
def test_a_settings_save_that_deletes_a_key_waits_for_its_confirmation(
    browser, tmp_path
):
    """The confirmation lists each change as its old and its new value, with
    the effect that the check found. A save that deletes a key does not run
    until the administrator ticks the deletion: the action stays off, and
    Cancel and Escape write nothing and give the focus back to "Check and
    save". The dialog keeps the focus while it is open."""
    from katra.certification import CertifyResult
    from tests.test_settings_env import (
        hand_written,
        seed_finished_run,
        settings_app,
        stored,
    )

    app, store = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_STRONG_VENDOR="anthropic",
            KATRA_MODEL_STRONG_MODEL="claude-opus-5",
        ),
    )
    seed_finished_run(store, CertifyResult(certified=True))
    before = stored(store)
    # A modal dialog makes the rest of the page inert: Tab moves through the
    # dialog and the browser's own controls, which leave the focus on the body.
    in_dialog = (
        "() => document.activeElement === document.body"
        " || document.activeElement.closest('dialog[open]') !== null"
    )
    # Escape closes the dialog at once, but its close event, which answers
    # the question and gives the focus back, comes in a later task. Until
    # then the focus can sit on the body or on a button of the closed dialog.
    focus_back = (
        "() => document.activeElement !== document.body"
        " && document.activeElement.closest('dialog') === null"
    )
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector('[data-key="tiers.strong.vendor"] select')
        page.select_option('[data-key="tiers.strong.vendor"] select', "vertex")
        page.fill('[data-key="tiers.strong.model"] input', "gemini-2.5-pro")
        page.press('[data-key="tiers.strong.model"] input', "Tab")
        page.get_by_text("Advanced sampling").click()
        page.fill('[data-key="sampling.base.temperature"] input', "0.5")
        page.click("#save-changes")
        dialog = confirmation(page)
        said = dialog.inner_text()
        go = dialog.get_by_role("button", name="Save and delete")
        off = go.is_disabled()
        first = page.evaluate("() => document.activeElement.textContent")
        trapped = []
        reached = set()
        for _ in range(6):
            page.keyboard.press("Tab")
            trapped.append(page.evaluate(in_dialog))
            reached.add(page.evaluate("() => document.activeElement.textContent"))
        dialog.get_by_role("button", name="Cancel").click()
        page.wait_for_selector("dialog.confirm-dialog[open]", state="detached")
        page.wait_for_function(focus_back)
        back = page.evaluate("() => document.activeElement.id")
        after_cancel = stored(store)

        page.click("#save-changes")
        confirmation(page)
        page.keyboard.press("Escape")
        page.wait_for_selector("dialog.confirm-dialog[open]", state="detached")
        page.wait_for_function(focus_back)
        back_after_escape = page.evaluate("() => document.activeElement.id")

        page.click("#save-changes")
        dialog = confirmation(page)
        dialog.get_by_role(
            "checkbox", name="Delete the saved Anthropic API key"
        ).check()
        on = dialog.get_by_role("button", name="Save and delete").is_enabled()
        dialog.get_by_role("button", name="Save and delete").click()
        page.wait_for_selector("#save-status", state="visible")
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "Strong tier vendor: Anthropic → Vertex AI" in said
    assert "Strong tier model: claude-opus-5 → gemini-2.5-pro" in said
    assert "Base tier temperature: Model default → 0.5" in said
    assert said.count("A change can make runs uncertified") == 3
    assert (
        "No tier and no override uses Anthropic after this save, so the save"
        " deletes the saved Anthropic API key." in said
    )
    assert "You cannot undo the deletion of a key." in said
    assert off and on
    assert first == "Cancel"
    assert all(trapped), trapped
    assert "Cancel" in reached
    assert back == back_after_escape == "save-changes"
    assert after_cancel == before
    after = stored(store)
    assert "KATRA_ANTHROPIC_API_KEY_FILE" not in after.ciphertexts
    assert after.values["KATRA_MODEL_STRONG_VENDOR"] == "vertex"


@pytest.mark.settings_page
def test_a_settings_save_from_the_vertex_rows_shows_its_status_in_view(
    browser, tmp_path
):
    """A save that passes hides the save bar, and the page shows "Saved" in
    the window: the save dock at the bottom of the window holds it, also
    after a save from the Vertex AI rows low on the page. The next edit
    hides "Saved" and shows the save bar."""
    from tests.test_settings_env import hand_written, settings_app, stored

    rows = hand_written(
        KATRA_MODEL_STRONG_VENDOR="anthropic",
        KATRA_MODEL_STRONG_MODEL="claude-opus-5",
    )
    del rows["KATRA_VERTEX_PROJECT"], rows["KATRA_VERTEX_LOCATION"]
    app, store = settings_app(tmp_path, rows)
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector('[data-key="tiers.strong.vendor"] select')
        page.select_option('[data-key="tiers.strong.vendor"] select', "vertex")
        page.fill('[data-key="tiers.strong.model"] input', "gemini-2.5-pro")
        for key, value in (
            ("credentials.vertex.project", "my-project-123"),
            ("credentials.vertex.location", "us-central1"),
        ):
            page.fill(f'[data-key="{key}"] input', value)
            page.press(f'[data-key="{key}"] input', "Tab")
        scrolled = page.evaluate("() => scrollY")
        save_settings(page)
        page.wait_for_selector("#save-status", state="visible")
        shown = in_view(page, "#save-status")
        said = page.inner_text("#save-status")
        bar_hidden = page.locator("#save-bar").is_hidden()
        page.fill('[data-key="credentials.vertex.location"] input', "europe-west4")
        page.press('[data-key="credentials.vertex.location"] input', "Tab")
        after_edit = (
            page.locator("#save-status").is_hidden(),
            page.locator("#save-bar").is_visible(),
        )
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert scrolled > 0
    assert bar_hidden
    assert said.startswith("Saved.")
    assert shown
    assert after_edit == (True, True)
    assert stored(store).values["KATRA_VERTEX_PROJECT"] == "my-project-123"


@pytest.mark.settings_page
def test_a_link_in_the_save_bar_brings_its_row_above_the_dock_on_a_phone(
    browser, tmp_path
):
    """At 390 px the save dock covers the bottom of the window. The page keeps
    the dock's height clear, so a row that a link of the bar or the focus
    reaches is above the dock."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    row = "#setting-resilience-max_active_jobs"
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_selector(f"{row} input")
        page.fill(f"{row} input", "4")
        page.fill('[data-key="tiers.base.model"] input', "gpt-4.1")
        page.press('[data-key="tiers.base.model"] input', "Tab")
        page.evaluate("() => window.scrollTo(0, 0)")
        page.locator("#changes-list a", has_text="Max active jobs").click()
        page.wait_for_timeout(200)
        linked = page.evaluate(
            """(row) => [document.querySelector(row).getBoundingClientRect().bottom,
                document.getElementById("save-dock").getBoundingClientRect().top]""",
            row,
        )
        # The row sits half under the dock, and then its field takes the focus.
        page.evaluate(
            """(row) => {
                const dock = document.getElementById("save-dock").offsetHeight;
                const top = document.querySelector(row).getBoundingClientRect().top;
                window.scrollBy(0, top - (innerHeight - dock / 2));
                document.activeElement.blur();
                document.querySelector(`${row} input`).focus();
            }""",
            row,
        )
        page.wait_for_timeout(200)
        reached = page.evaluate(
            """(row) => [document.querySelector(row).getBoundingClientRect().bottom,
                document.getElementById("save-dock").getBoundingClientRect().top]""",
            row,
        )
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert linked[0] <= linked[1], linked
    assert reached[0] <= reached[1], reached


#: A script that each test page runs before its own: it counts the
#: ``beforeunload`` listeners of the window in ``window.leaveWarnings``.
COUNT_LEAVE_WARNINGS = """
window.leaveWarnings = 0;
const add = EventTarget.prototype.addEventListener;
const remove = EventTarget.prototype.removeEventListener;
EventTarget.prototype.addEventListener = function (type, ...rest) {
  if (this === window && type === "beforeunload") window.leaveWarnings += 1;
  return add.call(this, type, ...rest);
};
EventTarget.prototype.removeEventListener = function (type, ...rest) {
  if (this === window && type === "beforeunload") window.leaveWarnings -= 1;
  return remove.call(this, type, ...rest);
};
"""


def leave_warnings(page) -> int:
    """How many ``beforeunload`` listeners the window of ``page`` holds."""
    return page.evaluate("window.leaveWarnings")


def _flip_capability_reader(page) -> None:
    """Open the Settings page of ``page`` and make one change."""
    page.goto("/settings")
    page.get_by_role("switch", name="Capability reader").click()


@pytest.mark.settings_page
def test_a_link_off_the_settings_page_asks_while_a_change_waits(browser, tmp_path):
    """While a change waits, a link to another page asks first, and the window
    holds one ``beforeunload`` listener. "Stay" keeps the page, the change and
    the focus on the link; "Leave" leaves. A link of the section menu or the
    save bar only scrolls, so it never asks. "Log out" asks too, and "Stay"
    keeps the Session. With no change, and after a discard or a save, a link
    leaves at once."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    shots = tmp_path / "screens"
    errors: list[str] = []
    for url in serve(app):
        context = _new_context(browser, url, viewport={"width": 1440, "height": 900})
        context.add_init_script(COUNT_LEAVE_WARNINGS)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        switch = page.get_by_role("switch", name="Capability reader")
        accounts = page.locator('#admin-menu a[href="/accounts"]')
        page.goto("/settings")
        page.wait_for_selector("#settings-sections [data-key]")
        quiet = leave_warnings(page)
        accounts.click()
        page.wait_for_url("**/accounts")
        at_once = page.url

        _flip_capability_reader(page)
        armed = leave_warnings(page)
        page.locator('#admin-menu a[href="/settings#limits"]').click()
        page.locator("#changes-list a").click()
        scrolled = (page.url, page.locator("dialog.confirm-dialog[open]").count())
        accounts.click()
        dialog = confirmation(page)
        asked = (
            dialog.locator("h2").inner_text(),
            dialog.locator("#confirm-action-body").inner_text(),
            dialog.get_by_role("button").all_inner_texts(),
        )
        page.screenshot(path=shots / "leave-1440.png")
        dialog.get_by_role("button", name="Stay").click()
        stayed = (
            page.url,
            switch.get_attribute("aria-checked"),
            page.evaluate("document.activeElement.getAttribute('href')"),
            leave_warnings(page),
        )
        page.set_viewport_size({"width": 390, "height": 844})
        accounts.click()
        confirmation(page)
        page.screenshot(path=shots / "leave-390.png")
        page.keyboard.press("Escape")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.click("#logout")
        confirmation(page).get_by_role("button", name="Stay").click()
        logged_in_still = page.evaluate(
            'async () => (await fetch("/accounts/list")).status'
        )

        page.click("#discard-changes")
        discarded = leave_warnings(page)
        accounts.click()
        page.wait_for_url("**/accounts")

        _flip_capability_reader(page)
        save_settings(page)
        page.wait_for_selector("#save-status", state="visible")
        saved_warnings = leave_warnings(page)
        accounts.click()
        page.wait_for_url("**/accounts")

        _flip_capability_reader(page)
        accounts.click()
        confirmation(page).get_by_role("button", name="Leave").click()
        page.wait_for_url("**/accounts")
        left = page.url
        context.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert quiet == 0 and at_once.endswith("/accounts")
    assert armed == 1
    assert "/settings#" in scrolled[0]
    assert scrolled[1] == 0
    assert asked == (
        "Leave this page?",
        "Your 1 unsaved change will be lost.",
        ["Stay", "Leave"],
    )
    assert "/settings#" in stayed[0]
    assert stayed[1:] == ("true", "/accounts", 1)
    assert logged_in_still == 200
    assert discarded == 0
    assert saved_warnings == 0
    assert left.endswith("/accounts")


def _new_team_name(page) -> None:
    page.fill("#team-name", "Payments")


def _team_rename(page) -> None:
    page.fill("#team-name", "Payments")
    page.click("#team-create")
    page.get_by_role("button", name="Edit the name of Payments").click()
    page.locator("#teams input").fill("Billing")


def _account_limit(page) -> None:
    page.fill("#limit-running", "3")


def _account_role(page) -> None:
    page.select_option("#role", "member")


def _account_role_back(page) -> None:
    page.select_option("#role", "administrator")


def _restriction(page) -> None:
    page.locator("#frameworks input[value=some]").first.check()


def _source_form(page) -> None:
    page.click("#add-button")
    page.fill("#source-name", "Corporate login")


def _session_timeout(page) -> None:
    page.fill("#timeout-sessions\\.idle_minutes", "15")


def _invitation(page) -> None:
    page.click("#invite-button")
    page.fill("#invite-note", "For Ada")


def _machine_account(page) -> None:
    page.click("#machine-button")
    page.fill("#machine-name", "build bot")


#: Each administration page that holds unsaved input, with the step that makes
#: one change, the button that saves or drops it (or the step that undoes it),
#: and whether a link stays reachable while the change waits. The only
#: administrator cannot save the member role, so that change is undone. A
#: change in a modal dialog blocks each link of the page, so only the browser
#: warning applies there.
GUARDED_PAGES = {
    "a new Team name": ("/accounts?tab=teams", _new_team_name, "#team-create", True),
    "a Team rename": (
        "/accounts?tab=teams",
        _team_rename,
        "#teams .rename button[type=submit]",
        True,
    ),
    "an account limit": ("/accounts/operator", _account_limit, "#limits-save", True),
    "an account role": ("/accounts/operator", _account_role, _account_role_back, True),
    "a restriction": ("/frameworks", _restriction, "#discard-changes", True),
    "an OIDC source": ("/sign-in", _source_form, "#source-cancel", False),
    "a session timeout": ("/sign-in", _session_timeout, "#discard-changes", True),
    "an Invitation": ("/accounts", _invitation, "#invite-cancel", False),
    "a Machine Account": ("/accounts", _machine_account, "#machine-cancel", False),
}


@pytest.mark.parametrize("change", GUARDED_PAGES)
def test_each_administration_page_asks_before_it_drops_a_change(
    browser, served, change
):
    """A change on each page in :data:`GUARDED_PAGES` adds the browser warning
    and makes a link ask; the save or the drop of the change removes both."""
    path, make, end, reachable = GUARDED_PAGES[change]
    context = _new_context(browser, served)
    context.add_init_script(COUNT_LEAVE_WARNINGS)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    audit = page.locator('#admin-menu a[href="/audit"]')
    page.goto(path)
    page.wait_for_load_state("networkidle")
    quiet = leave_warnings(page)
    make(page)
    armed = leave_warnings(page)
    if reachable:
        audit.click()
        dialog = confirmation(page)
        dialog.get_by_role("button", name="Stay").click()
        stayed = page.url
    if callable(end):
        end(page)
    else:
        page.locator(end).first.click()
    page.wait_for_function("() => window.leaveWarnings === 0")
    audit.click()
    page.wait_for_url("**/audit")
    context.close()
    assert errors == [], f"the page raised: {errors}"
    assert quiet == 0
    assert armed == 1
    if reachable:
        assert stayed.endswith(path)


@pytest.mark.settings_page
@pytest.mark.parametrize(
    ("vendors", "override"),
    [
        ({"base": "openai", "strong": "vertex"}, None),
        ({"base": "anthropic", "strong": "anthropic"}, None),
        ({"base": "anthropic", "strong": "vertex"}, None),
        ({"base": "openai", "strong": "vertex"}, "anthropic"),
    ],
)
def test_the_confirmation_names_each_key_that_the_save_removes(
    browser, tmp_path, vendors, override
):
    """The confirmation names the keys that the save removes, from the answer
    of the check, and the save removes those keys. An override's vendor keeps
    its key."""
    from tests.test_settings_env import hand_written, settings_app, stored
    from webapp.settings_page import SETTINGS

    models = {
        "openai": "gpt-4.1",
        "anthropic": "claude-opus-5",
        "vertex": "gemini-2.5-pro",
    }
    process = {}
    if override is not None:
        tiers = tmp_path / "model_tiers.toml"
        tiers.write_text(
            (REPO_ROOT / "config" / "model_tiers.toml").read_text(encoding="utf-8")
            + f'\n[nodes."critic/stride"]\nvendor = "{override}"\n'
            f'model = "{models[override]}"\n',
            encoding="utf-8",
        )
        process["KATRA_TIERS_FILE"] = str(tiers)
    app, store = settings_app(tmp_path, hand_written(), **process)
    before = set(stored(store).ciphertexts)
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector('[data-key="tiers.base.model"]')
        for tier, vendor in vendors.items():
            page.select_option(f'[data-key="tiers.{tier}.vendor"] select', vendor)
            page.fill(f'[data-key="tiers.{tier}.model"] input', models[vendor])
        page.click("#save-changes")
        boxes = confirmation(page).get_by_role("checkbox")
        warned = {
            box.evaluate("box => box.parentElement.textContent").strip()
            for box in boxes.all()
        }
        for box in boxes.all():
            box.check()
        confirmation(page).locator(".dialog-actions button").last.click()
        page.wait_for_selector("#save-status", state="visible")
        page.close()
    gone = before - set(stored(store).ciphertexts)
    removed = {key for key, setting in SETTINGS.items() if setting.variable in gone}
    assert errors == [], f"the settings page raised: {errors}"
    assert {f"Delete the saved {SETTINGS[key].label}" for key in removed} == warned
    if override is not None:
        assert f"credentials.{override}.api_key" not in removed


@pytest.mark.settings_page
def test_a_tier_model_suggests_the_models_of_the_vendor_just_chosen(browser, tmp_path):
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(
        tmp_path, hand_written(KATRA_MODEL_STRONG_MODEL="gemini-9.9-pro")
    )
    model = '[data-key="tiers.strong.model"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector(model)
        before = page.locator(f"{model} input").get_attribute("list")
        page.select_option('[data-key="tiers.strong.vendor"] select', "gemini")
        after = page.locator(f"{model} input").get_attribute("list")
        suggested = page.locator(f"#{after} option").count()
        note = page.locator(model).inner_text()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert (before, after) == ("models-vertex", "models-gemini")
    assert suggested > 0
    assert "Not in the model list" in note


@pytest.mark.settings_page
def test_the_model_of_read_image_suggests_only_the_models_that_read_images(
    browser, tmp_path
):
    """The tier that read_image runs on suggests image models alone, for the
    vendor just chosen too; the other tier suggests every tool model."""
    from katra.model_gate import image_models, tool_models
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written(KATRA_MODEL_BASE_MODEL="not-one"))
    base, strong = (
        '[data-key="tiers.base.model"]',
        '[data-key="tiers.strong.model"]',
    )
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector(base)
        lists = [page.locator(f"{base} input").get_attribute("list")]
        page.select_option('[data-key="tiers.base.vendor"] select', "openai")
        lists.append(page.locator(f"{base} input").get_attribute("list"))
        offered = page.locator(f"#{lists[-1]} option").evaluate_all(
            "(options) => options.map((option) => option.value)"
        )
        other = page.locator(f"{strong} input").get_attribute("list")
        note = page.locator(base).inner_text()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert lists[-1] == "image-models-openai"
    assert all(name.startswith("image-models-") for name in lists)
    assert other.startswith("models-")
    assert offered == list(image_models("openai", read_list=True))
    assert set(offered) < set(tool_models("openai"))
    assert "The save checks whether it reads images" in note


@pytest.mark.settings_page
def test_a_node_override_suggests_the_models_of_its_own_vendor(browser, tmp_path):
    """The model field of an override suggests from the vendor that the
    override chooses; the override of read_image suggests only the models that
    read images. The field keeps a name that no list holds, with its warning."""
    from katra.model_gate import image_models
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector("#settings-sections tr[data-node]", state="attached")
        page.get_by_text("Advanced: node overrides").click()
        for node in ("critic/stride", "read_image"):
            page.get_by_label(f"{node} runs on", exact=True).select_option(
                label="An override"
            )
            page.get_by_label(f"{node} vendor", exact=True).select_option("openai")
        critic = page.get_by_label("critic/stride model", exact=True)
        reader = page.get_by_label("read_image model", exact=True)
        lists = (critic.get_attribute("list"), reader.get_attribute("list"))
        offered = page.locator(f"#{lists[1]} option").evaluate_all(
            "(options) => options.map((option) => option.value)"
        )
        page.get_by_label("critic/stride vendor", exact=True).select_option("gemini")
        moved = critic.get_attribute("list")
        reader.fill("a-model-of-my-own")
        reader.press("Tab")
        note = page.locator('tr[data-node="read_image"]').get_by_text(
            "Not in the list of models that read images"
        )
        note.wait_for()
        kept = reader.input_value()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert lists == ("models-openai", "image-models-openai")
    assert offered == list(image_models("openai", read_list=True))
    assert moved == "models-gemini"
    assert kept == "a-model-of-my-own"


@pytest.mark.settings_page
def test_the_model_field_works_by_keyboard(browser, tmp_path):
    """A model field is a combobox with its name and the list of its vendor.
    The page draws its rows again after each change, and the focus stays: on
    the vendor choice after an arrow key, on the model field after Enter, and
    on the Undo of the model row after Tab."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    focused = "() => document.activeElement.id || document.activeElement.tagName"
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector('[data-key="tiers.strong.model"]')
        page.focus('[data-key="tiers.strong.vendor"] select')
        page.keyboard.press("ArrowDown")
        on_vendor = page.evaluate(focused)
        box = page.get_by_role("combobox", name="Strong tier model", exact=True)
        listed = box.get_attribute("list")
        box.focus()
        page.keyboard.press("Control+a")
        page.keyboard.type("my-model")
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("Enter")
        after_enter = page.evaluate(focused)
        caret = box.evaluate("(input) => input.selectionStart")
        page.keyboard.press("End")
        page.keyboard.type("-2")
        old = box.element_handle()
        page.keyboard.press("Tab")
        page.wait_for_function(
            "(old) => !old.isConnected && document.activeElement !== document.body",
            arg=old,
        )
        after_tab = page.evaluate("() => document.activeElement.ariaLabel")
        value = box.input_value()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert on_vendor == "field-tiers-strong-vendor"
    assert listed == "models-anthropic"
    assert after_enter == "field-tiers-strong-model"
    assert caret == len("my-model") - 2
    assert after_tab == "Undo: Strong tier model"
    assert value == "my-model-2"


@pytest.mark.settings_page
def test_a_click_after_a_model_edit_lands_on_the_control_it_pressed(browser, tmp_path):
    """The press of a button moves the focus out of an edited model field, and
    the page draws the rows again only after the release, so the click acts."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector('[data-key="tiers.strong.model"]')
        page.select_option("#field-tiers-strong-vendor", "anthropic")
        page.fill("#field-tiers-strong-model", "my-model")
        old = page.locator("#field-tiers-strong-model").element_handle()
        page.locator("#undo-tiers-strong-vendor").hover()
        page.mouse.down()
        page.wait_for_timeout(150)
        page.mouse.up()
        page.wait_for_function("(old) => !old.isConnected", arg=old)
        vendor = page.input_value("#field-tiers-strong-vendor")
        listed = page.locator("#changes-list").inner_text()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert vendor == "vertex"
    assert "Strong tier vendor" not in listed


@pytest.mark.settings_page
def test_a_saved_vendor_that_names_an_object_key_still_draws_the_table(
    browser, tmp_path
):
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written(KATRA_MODEL_STRONG_VENDOR="__proto__"))
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.wait_for_selector('[data-key="tiers.strong.model"]')
        note = page.locator('[data-key="tiers.strong.model"]').inner_text()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "Not in the model list" in note


def upload_item(menu: str, name: str) -> str:
    """The selector of the item of the menu ``menu`` that uploads ``name``:
    the item of the format that holds its extension, else the item of plain
    text. The browser does not hold a file of a test to the ``accept`` list,
    so a refusal test can send any file through an item."""
    formats = {
        extension: name for name, row in FORMATS.items() for extension in row.extensions
    } | dict.fromkeys(IMAGE_EXTENSIONS, IMAGE_FORMAT)
    chosen = formats.get(Path(name).suffix.lower(), "text/plain")
    return f'#{menu} [data-format="{chosen}"]'


def upload_from_computer(page, name: str, data: bytes) -> None:
    """Choose a file through the item of its kind in the form's upload menu."""
    page.click("#upload")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("upload-menu", name))
    chosen.value.set_files({"name": name, "mimeType": "text/plain", "buffer": data})


def test_an_uploaded_transcript_alone_starts_an_analysis(page):
    """The menu's upload opens a file chooser, a binary file is refused on the
    page, and a text file goes to ``/analyze`` as the one source, as text."""
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)

    upload_from_computer(page, "call.txt", b"\x89PNG\r\n\x1a\n\x00\x00")
    page.wait_for_selector("#problem", state="visible")
    assert page.inner_text("#problem") == NOT_UTF_8
    assert page.is_hidden("#transcript-note")

    upload_from_computer(
        page, "call.txt", "Ana: the web app talks to a database. — Ben: yes.".encode()
    )
    page.wait_for_selector("#transcript-note", state="visible")
    assert page.inner_text("#transcript-name") == "call.txt"
    page.fill("#analysis-name", "Transcript analysis")
    with page.expect_request("**/analyze") as posted:
        page.click("#go")
    assert posted.value.post_data_json["sources"] == [
        {
            "kind": "transcript",
            "label": "Uploaded transcript",
            "text": "Ana: the web app talks to a database. — Ben: yes.",
        }
    ]
    page.wait_for_selector("#asked", state="visible")


def test_an_uploaded_mermaid_file_starts_an_analysis_as_a_diagram(page):
    """A ``.mmd`` file goes to ``/analyze`` as a ``diagram`` source, and the
    server accepts it."""
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    diagram = "flowchart LR\n    user[Customer] -->|HTTPS| app(Web App)\n"
    upload_from_computer(page, "model.mmd", diagram.encode())
    page.wait_for_selector("#diagram-note", state="visible")
    assert page.inner_text("#diagram-name") == "model.mmd"
    assert page.is_hidden("#transcript-note")
    page.fill("#analysis-name", "Diagram analysis")
    with page.expect_request("**/analyze") as posted:
        page.click("#go")
    assert posted.value.post_data_json["sources"] == [
        {"kind": "diagram", "label": "Uploaded diagram", "text": diagram}
    ]
    page.wait_for_selector("#asked", state="visible")


def test_the_settings_column_sits_beside_the_description_and_stacks_on_a_phone(page):
    """The settings column holds the frameworks, the questions box and the
    button. A wide screen shows it beside the description box, and a phone
    shows it under the box."""
    page.set_viewport_size({"width": 1280, "height": 900})
    settings = page.locator("aside.entry-settings")
    for held in ("#frameworks", "#ask", "#go"):
        assert settings.locator(held).count() == 1, held
    box = page.locator(".composer").bounding_box()
    column = settings.bounding_box()
    assert box and column
    assert column["x"] >= box["x"] + box["width"]
    page.set_viewport_size({"width": 390, "height": 844})
    box = page.locator(".composer").bounding_box()
    column = settings.bounding_box()
    assert box and column
    assert column["y"] >= box["y"] + box["height"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_description_guidance_opens_from_its_help(page):
    """The box holds a short prompt, and its help holds the full guidance."""
    help = page.locator(".label-with-help .question-help")
    assert not help.locator(".question-help-content").is_visible()
    help.locator("summary").click()
    assert "how each side proves who it is" in help.inner_text()
    assert len(page.get_attribute("#description", "placeholder")) < 100


def test_workspace_mobile_has_no_page_overflow(page):
    page.set_viewport_size({"width": 390, "height": 844})
    pause(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.click("#description-nav")
    assert page.is_visible("#description-panel")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_workspace_reopens_selected_framework_options(page):
    open_frameworks(page)
    page.check('input[name="framework"][value="asvs"]')
    page.select_option('select[data-option="level"]', "2")
    close_frameworks(page)
    pause(page)
    page.reload()
    page.wait_for_selector("#asked", state="visible")
    page.click("#description-nav")
    assert not page.is_checked('input[name="framework"][value="stride"]')
    assert page.is_checked('input[name="framework"][value="asvs"]')
    assert page.input_value('select[data-option="level"]') == "2"


def test_an_unticked_framework_shows_its_options_disabled(page):
    """A submitter sees a framework's options before ticking it (#1541)."""
    open_frameworks(page)
    level = page.locator('select[data-option="level"]')
    assert not page.is_checked('input[name="framework"][value="asvs"]'), (
        "asvs starts unticked"
    )
    assert level.is_visible()
    assert level.is_disabled()
    page.check('input[name="framework"][value="asvs"]')
    assert level.is_enabled()
    page.select_option('select[data-option="level"]', "3")
    page.uncheck('input[name="framework"][value="asvs"]')
    assert level.is_visible() and level.is_disabled()
    page.check('input[name="framework"][value="asvs"]')
    assert page.input_value('select[data-option="level"]') == "3", "kept on re-tick"


def test_the_frameworks_menu_names_the_choice_and_closes(page):
    """The menu's button names the ticked frameworks with their options, and
    Escape or a click outside the menu closes it."""
    toggle = page.locator("#frameworks-toggle")
    assert toggle.inner_text() == "Choose frameworks"
    assert page.is_hidden("#frameworks-panel")
    open_frameworks(page)
    page.check('input[name="framework"][value="stride"]')
    page.check('input[name="framework"][value="asvs"]')
    page.select_option('select[data-option="level"]', "2")
    stride, asvs = (PACKAGES[name].display_name for name in ("stride", "asvs"))
    assert toggle.inner_text() == f"{stride}, {asvs} level 2"
    page.keyboard.press("Escape")
    assert page.is_hidden("#frameworks-panel")
    assert toggle.get_attribute("aria-expanded") == "false"
    assert page.evaluate("document.activeElement.id") == "frameworks-toggle"
    open_frameworks(page)
    page.click("#analysis-name")
    assert page.is_hidden("#frameworks-panel")


def test_a_click_on_a_framework_name_ticks_it_and_keeps_the_menu_open(page):
    """A click on a row's text moves focus to no element, and the menu stays
    open so the tick lands."""
    open_frameworks(page)
    page.click('.pick:has(input[value="stride"]) b')
    assert page.is_checked('input[name="framework"][value="stride"]')
    assert page.is_visible("#frameworks-panel")
    assert page.inner_text("#frameworks-toggle") == PACKAGES["stride"].display_name


#: The name each page shows for each framework.
DISPLAY_NAMES = {name: package.display_name for name, package in PACKAGES.items()}


def registry_labels(text: str) -> list[str]:
    """Each registry name that ``text`` shows as a word, of a framework whose
    display name is another word."""
    return [
        name
        for name, shown in DISPLAY_NAMES.items()
        if name != shown and re.search(rf"\b{re.escape(name)}\b", text)
    ]


def test_each_analyst_page_names_each_framework_by_its_display_name(page):
    """The job form, the questions, the report and the Analyses page show the
    display name of each framework, and send its registry name. A search and
    the filter of the Analyses page read both names."""
    offered = [
        box.get_attribute("value")
        for box in page.locator('input[name="framework"]').all()
    ]
    shown = [DISPLAY_NAMES[name] for name in offered]
    assert page.locator(".pick b").all_text_contents() == shown
    assert registry_labels(page.inner_text("body")) == []
    sent = []
    page.on(
        "request",
        lambda request: (
            request.url.endswith("/analyze") and sent.append(request.post_data_json)
        ),
    )
    pause(page)
    assert [pick["name"] for pick in sent[0]["frameworks"]] == offered
    assert page.inner_text("#analysis-frameworks").split(" · ") == shown
    assert registry_labels(page.inner_text("body")) == []
    page.click("#continue")
    page.wait_for_url("**/report/**")
    headings = page.locator("#analyses section.analysis > h2").all_inner_texts()
    assert [heading.split(" · ")[0] for heading in headings] == shown
    assert registry_labels(page.inner_text("body")) == []
    # A second run of one framework, which a search or the filter of each
    # other framework drops.
    from tests.test_webapp import posted

    alone = offered[-1]
    body = posted("A web app talks to a database.", frameworks=(alone,))
    status = page.evaluate(
        """async (body) => (await fetch("/analyze", {method: "POST",
        headers: {"Content-Type": "application/json"}, body})).status""",
        json.dumps(body | {"name": "One framework"}),
    )
    assert status == 200
    idle(page)
    page.goto("/?view=analyses")
    page.wait_for_selector("#analysis-rows tr >> nth=1")
    choices = page.locator("#analysis-framework option").all_inner_texts()
    assert choices == ["All frameworks", *shown]
    assert registry_labels(page.inner_text("body")) == []
    for name in offered:
        runs = 2 if name == alone else 1
        for text in (name, DISPLAY_NAMES[name]):
            page.fill("#analysis-search", text)
            assert page.locator("#analysis-rows tr").count() == runs, text
        page.fill("#analysis-search", "")
        page.select_option("#analysis-framework", name)
        assert page.locator("#analysis-rows tr").count() == runs, name
        page.select_option("#analysis-framework", "")


def test_the_new_analysis_title_is_on_the_line_of_frameworks(page):
    """The page title sits level with "Frameworks" in the settings column, and
    takes the 20px title size."""
    page.set_viewport_size({"width": 1280, "height": 900})
    title = page.locator("#new-analysis-title")
    legend = page.locator("#frameworks legend")
    assert title.evaluate("(node) => getComputedStyle(node).fontSize") == "20px"
    one, two = title.bounding_box(), legend.bounding_box()
    assert one and two
    title_middle = one["y"] + one["height"] / 2
    legend_middle = two["y"] + two["height"] / 2
    assert abs(title_middle - legend_middle) <= 4


def test_every_page_title_and_heading_takes_one_scale(page):
    """A page title is 20px, a section heading 17px and a sub-heading 15px,
    on the Controls editor that shows all three."""
    page.goto("/controls")
    page.click("#new-control")
    size = "(node) => getComputedStyle(node).fontSize"
    assert page.locator("h1").first.evaluate(size) == "20px"
    assert page.locator(".editor h2").first.evaluate(size) == "17px"
    assert page.locator(".editor .card-head h3").first.evaluate(size) == "15px"
    page.goto("/")
    assert page.locator("#controls-offer > h2").evaluate(size) == "17px"


def test_question_guidance_without_a_misleading_progress_count(page):
    assert page.locator('input[name="framework"]:checked').count() == 0
    help = page.locator(".ask-with-help .question-help")
    assert help.locator("summary").text_content().strip() == "How questions work"
    assert not help.locator(".question-help-content").is_visible()
    help.locator("summary").click()
    assert help.locator(".question-help-content").is_visible()
    help.locator("summary").click()
    assert not help.locator(".question-help-content").is_visible()
    assert page.get_by_label("Ask me questions to make the report better.").is_checked()
    pause(page)
    note = "Questions are dynamically generated. Your answers may generate more or answer several at once."
    assert page.locator(".question-note > p:first-child").inner_text() == note
    assert page.locator("#answer-progress-bar").count() == 0
    control = page.locator('#questions select:has(option[value="yes"])').first
    control.select_option("yes")
    assert page.locator(".question-note > p:first-child").inner_text() == note
    assert (
        "Is the connection initiated by Web App to Orders DB encrypted?"
        in page.inner_text("#questions")
    )


def test_reopening_a_completed_analysis_displays_its_report(page):
    pause(page)
    analysis_url = page.url
    page.click("#continue")
    page.wait_for_url("**/report/**")
    report_url = page.url
    page.get_by_role("link", name="About the analysis").click()
    page.get_by_text("How this report was made").click()
    assert "Generated" in page.inner_text("#report-facts")
    page.goto(analysis_url)
    page.wait_for_url(report_url)
    assert page.locator("#sysname").is_visible()
    page.get_by_role("link", name="Reports", exact=True).click()
    page.wait_for_selector("#report-list a")
    assert page.locator("#report-list a").inner_text().startswith("Test analysis")
    assert "Generated " in page.locator("#report-list a").inner_text()


def test_a_question_s_finding_link_opens_its_report_row(page):
    """A Used by link on a question opens the report on that finding, inside
    its closed section, and focuses it (#1884)."""
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    page.get_by_role("link", name=re.compile("^Questions")).click()
    link = page.locator(".used-by a").first
    target = link.get_attribute("href")
    link.click()
    page.locator(target).wait_for(state="visible")
    assert page.locator(target).get_attribute("open") is not None
    assert page.evaluate(
        f"document.querySelector({json.dumps(target)}).contains(document.activeElement)"
    )


def test_a_printed_report_is_the_complete_export(page):
    """A print holds every section, every finding open and every question,
    with no navigation and no editor, in the light palette. After the print,
    the page is as the reader left it (#1884)."""
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    page.get_by_role("button", name="Dark theme").click()
    group = page.locator("details.finding-group").first
    assert group.get_attribute("open") is None
    page.emulate_media(media="print")
    for hidden in (
        ".sidebar",
        "#analysis-tabs",
        "#report-tabs",
        "#invite",
        "#preview-bar",
        "#report-tools",
    ):
        assert not page.locator(hidden).is_visible(), hidden
    assert (
        page.locator(".viz-root").evaluate(
            "n => getComputedStyle(n).getPropertyValue('--ink').trim()"
        )
        == "#0b0b0b"
    )
    page.evaluate("dispatchEvent(new Event('beforeprint'))")
    assert group.get_attribute("open") is not None
    for shown in ("#export-questions", "#about-view", "#analyses"):
        assert page.locator(shown).is_visible(), shown
    assert not page.locator("#question-actions").is_visible()
    assert "open this report online" in page.inner_text("#export-questions")
    page.evaluate("dispatchEvent(new Event('afterprint'))")
    assert group.get_attribute("open") is None
    assert not page.locator("#about-view").is_visible()
    assert not page.locator("#export-questions").is_visible()


def test_a_printed_report_keeps_a_gap_below_its_title(page):
    """In a print, the first line of a report of one framework starts 20 px
    below the title. A report of all the frameworks of ``PACKAGES`` starts
    with a framework heading, 44 px below the title, as its own margin sets."""

    def printed_gap() -> tuple[int, float]:
        """The count of framework headings of a new report, and the gap of
        its print between the title and the first line."""
        pause(page)
        page.click("#continue")
        page.wait_for_url("**/report/**")
        page.emulate_media(media="print")
        return page.locator("#analyses h2").count(), page.evaluate(
            """() => document.querySelector('#analyses > :first-child :first-child')
                .getBoundingClientRect().top
                - document.getElementById('sysname').getBoundingClientRect().bottom"""
        )

    open_frameworks(page)
    page.check('input[name="framework"][value="stride"]')
    close_frameworks(page)
    assert printed_gap() == (0, 20)
    page.emulate_media(media="screen")
    page.goto("/")
    assert printed_gap() == (len(PACKAGES), 44)


def test_the_export_preview_keeps_a_gap_below_its_title(page):
    """In the export preview, the bar starts 20 px below the title at 1280
    px and at 390 px. The gap is the same for a report of one framework and
    for a report of all the frameworks of ``PACKAGES``."""

    def bar_gaps() -> list[float]:
        """The gap between the title and the bar of the export preview of a
        new report, at each width."""
        pause(page)
        page.click("#continue")
        page.wait_for_url("**/report/**")
        page.click("#export-preview")
        gaps = []
        for width in (1280, 390):
            page.set_viewport_size({"width": width, "height": 900})
            gaps.append(
                page.evaluate(
                    """() => document.getElementById('preview-bar')
                        .getBoundingClientRect().top
                        - document.getElementById('sysname')
                        .getBoundingClientRect().bottom"""
                )
            )
        page.set_viewport_size({"width": 1280, "height": 720})
        return gaps

    open_frameworks(page)
    page.check('input[name="framework"][value="stride"]')
    close_frameworks(page)
    assert bar_gaps() == [20, 20]
    page.goto("/")
    assert bar_gaps() == [20, 20]


def test_a_finding_s_question_saves_reloads_and_updates_the_report(page):
    """Finding, question, Save draft, reload, Update report: the draft runs
    nothing, a reload shows it, and the update starts the follow-up (#1884)."""
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    page.locator(
        "details.finding-group > summary", has_text="Conditional findings"
    ).click()
    finding = page.locator("details.finding-group details.finding").first
    finding.locator("> summary").click()
    finding.locator(".field ul a").first.click()
    page.wait_for_url("**?view=questions")
    focused = page.evaluate_handle("document.activeElement")
    key = focused.evaluate("n => n.dataset.key")
    tag = focused.evaluate("n => n.tagName")
    if tag == "SELECT":
        value = focused.evaluate(
            "n => [...n.options].map(o => o.value).find(v => v && v !== 'unknown')"
        )
        focused.as_element().select_option(value)
    else:
        value = "mutual TLS"
        focused.as_element().fill(value)
        focused.as_element().dispatch_event("input")
    assert "Unsaved changes" in page.inner_text("#question-actions")
    with page.expect_request("**/answer/*") as saved:
        page.get_by_role("button", name="Save draft").click()
    assert saved.value.post_data_json["save"] is True
    page.wait_for_selector("text=Saved draft: 1 answer", state="attached")
    page.reload()
    escaped = key.replace(chr(34), chr(92) + chr(34))
    restored = page.locator(f':is(input, select)[data-key="{escaped}"]').first
    assert restored.input_value() == value
    first = page.url.split("?")[0]
    with page.expect_request("**/answer/*") as sent:
        page.get_by_role("button", name="Update report").click()
    assert "save" not in sent.value.post_data_json
    page.wait_for_url(lambda url: "/report/" in url and url.split("?")[0] != first)


def test_the_export_preview_restores_what_the_reader_had_open(page):
    """Preview complete export opens every section and record, and Close
    preview returns to the section and the disclosures the reader had."""
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    page.locator(
        "details.finding-group > summary", has_text="Conditional findings"
    ).click()
    opened = page.evaluate(
        "[...document.querySelectorAll('details[open]')].map(d => d.id || d.className)"
    )
    page.click("#export-preview")
    assert page.locator("#preview-bar").is_visible()
    assert (
        page.evaluate(
            "document.querySelectorAll('#report-view details:not([open])').length"
        )
        == 0
    )
    assert page.locator("#about-view").is_visible()
    page.click("#export-close")
    assert (
        page.evaluate(
            "[...document.querySelectorAll('details[open]')].map(d => d.id || d.className)"
        )
        == opened
    )
    assert page.locator("#analyses").is_visible()
    assert not page.locator("#about-view").is_visible()
    assert page.evaluate("document.activeElement.id") == "export-preview"


@pytest.mark.parametrize("width", [375, 320])
def test_each_report_section_fits_a_phone_without_sideways_scroll(
    browser, served, width
):
    """No section of the report is wider than a phone's screen (#1884)."""
    page = browser.new_page(base_url=served, viewport={"width": width, "height": 800})
    page.goto("/")
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    report = page.url.split("?")[0]
    for view in ("", "?view=questions", "?view=about"):
        page.goto(report + view)
        assert page.evaluate("document.documentElement.scrollWidth") <= width, view
    page.close()


def test_the_report_follows_a_dark_appearance(browser, served):
    """In a dark appearance the report's ink is light, and a print stays light."""
    page = browser.new_page(base_url=served, color_scheme="dark")
    page.goto("/")
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    ink = "n => getComputedStyle(n).getPropertyValue('--ink').trim()"
    assert page.locator(".viz-root").evaluate(ink) == "#ffffff"
    page.emulate_media(media="print")
    assert page.locator(".viz-root").evaluate(ink) == "#0b0b0b"
    page.close()


def test_a_gap_s_answer_link_opens_its_question(page):
    """An Answer link in the model's gaps opens Questions on the question's
    group, with the focus on its input."""
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    page.goto(page.url + "?view=about")
    page.locator("#model-gaps a", has_text="Answer").first.click()
    page.wait_for_url("**?view=questions")
    assert page.locator("#questions-view").is_visible()
    assert not page.locator("#about-view").is_visible()
    assert page.evaluate(
        "document.getElementById('list').contains(document.activeElement)"
    )


def test_a_report_sits_in_the_workspace_with_its_analysis_tabs(page):
    """The report shows the workspace sidebar, and its Description tab opens
    the analysis at its description without a return to the report."""
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    assert page.locator(".sidebar").is_visible()
    assert page.locator("#reports-tab").get_attribute("aria-current") == "page"
    page.click("#sidebar-toggle")
    assert page.locator(".workspace.sidebar-collapsed").count() == 1
    page.click("#description-tab")
    page.wait_for_url("**view=description")
    page.locator("#description-panel").wait_for(state="visible")
    # The page fills the description when its read of the run answers.
    page.wait_for_function("() => document.querySelector('#description').value")
    assert page.input_value("#description")
    assert "/report/" not in page.url


def test_reopening_an_analysis_whose_report_is_withheld_stays_on_it(page, monkeypatch):
    """The page goes to a report only where the snapshot lists it, so a
    withheld report never leads to a 404."""
    from katra.job_answers import JobAnswers

    pause(page)
    analysis_url = page.url
    page.click("#continue")
    page.wait_for_url("**/report/**")
    monkeypatch.setattr(JobAnswers, "withheld", lambda self, record: object())

    page.goto(analysis_url)

    page.wait_for_selector("#reports-panel", state="visible")
    assert "/report/" not in page.url
    assert "withheld" in page.inner_text("#workspace-message")
    assert page.locator("#report-list a").count() == 0


def test_a_320px_submitter_answers_and_skips_without_sideways_scroll(browser, served):
    """The narrowest layout the issue names: every control reachable, no
    horizontal scroll, an answer saved and a question skipped (#1632)."""
    context = _new_context(browser, served, viewport={"width": 320, "height": 568})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    pause(page)
    wide = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    choose(page, page.locator('#list p select:has(option[value="yes"])').first, "yes")
    with page.expect_response(_post_to_answer):
        page.locator("#list button", has_text="Skip for now").first.click()
    saved(page)
    context.close()
    assert errors == [], f"the page raised: {errors}"
    assert wide <= 0, f"the page scrolls sideways by {wide}px at 320px"


def _tab_to(page, reached: str, limit: int = 400) -> None:
    """Press Tab until ``reached``, a script over the focused element, holds."""
    for _ in range(limit):
        page.keyboard.press("Tab")
        if page.evaluate(
            f"(active) => {reached}", page.evaluate_handle("document.activeElement")
        ):
            return
    pytest.fail(f"Tab never reached: {reached}")


def test_a_keyboard_answers_skips_and_starts_with_no_pointer(page):
    """Enter closes and opens a group, Tab reaches each control, an arrow key
    answers, and Enter skips and starts (#1632). The first group starts open
    (#2029 package 8)."""
    pause(page, opened=False)
    _tab_to(page, "active.matches('.question-group > summary')")
    assert page.evaluate("document.activeElement.parentElement.open")
    page.keyboard.press("Enter")
    assert not page.evaluate("document.activeElement.parentElement.open")
    page.keyboard.press("Enter")
    assert page.evaluate("document.activeElement.parentElement.open")
    _tab_to(
        page,
        "active.tagName === 'SELECT' && [...active.options].some((o) => o.value === 'yes')",
    )
    with page.expect_response(_post_to_answer) as answered:
        page.keyboard.press("ArrowDown")
    assert answered.value.ok, answered.value.text()
    saved(page)
    # The answered group can hold no other question; Enter opens the next one.
    _tab_to(
        page,
        "active.textContent === 'Skip for now'"
        " || active.matches('.question-group:not([open]) > summary')",
    )
    if page.evaluate("document.activeElement.tagName === 'SUMMARY'"):
        page.keyboard.press("Enter")
        _tab_to(page, "active.textContent === 'Skip for now'")
    with page.expect_response(_post_to_answer) as skipped:
        page.keyboard.press("Enter")
    assert skipped.value.request.post_data_json["skip"], "the skip names a question"
    saved(page)
    _tab_to(page, "active.id === 'continue'")
    page.keyboard.press("Enter")
    page.wait_for_url("**/report/**")


#: A capability and a question kind: the open facts no "<attribute> on
#: <element>" wording can name.
WAITS_ON = (
    {"capability": "browser-frontend"},
    {"element_id": "process:web-app", "question": "audit-evidence"},
)


class _WaitingAsvsRunner(web.PausingRunner):
    """Completes with an ASVS ruling that waits on :data:`WAITS_ON`."""

    def _stub_block(self, selection):
        from katra.claims import Ground, UnknownRef, Verdict
        from tests.test_asvs import _block, sample_asvs_claim

        if selection.name != "asvs":
            return super()._stub_block(selection)
        # A ruling holds at least one ground, or the stored report does not
        # parse when the store reads it back. The ground quotes the
        # description that ``pause`` types.
        waiting = sample_asvs_claim().model_copy(
            update={
                "grounds": [
                    Ground(
                        kind="quote",
                        text="A web app talks to a database.",
                        source_label="Pasted description",
                    )
                ],
                "verdict": Verdict(
                    status="needs-info",
                    reason="The sources do not state this.",
                    related_unknowns=[UnknownRef(**ref) for ref in WAITS_ON],
                ),
            }
        )
        return _block(selection.options["level"], [waiting])


@pytest.fixture
def waiting_asvs(tiers):
    """The first-run app over :class:`_WaitingAsvsRunner`."""
    app = web.app_for(tiers, _WaitingAsvsRunner(catalog=False), catalog=False)
    yield from serve(app)


def test_a_report_names_each_open_fact_by_its_label(browser, waiting_asvs):
    """The card and the requirement row name each open fact by the label the
    server computes, never as "<attribute> on <element>"."""
    from katra.claims import UnknownRef
    from katra.open_facts import label_of

    context = _new_context(browser, waiting_asvs)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    pause(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")

    labels = [
        label_of(UnknownRef(**ref), {"process:web-app": "Web App"}) for ref in WAITS_ON
    ]
    units = page.locator("details.unit").count()
    heading = page.locator(".units h3").inner_text()
    unit = page.locator("details.unit", has_text="Still to answer")
    unit.locator("summary").click()
    row = unit.locator("div.lbl:text-is('Still to answer') + p").all_inner_texts()
    card = page.locator(".finding .field", has_text=labels[0]).first.locator("li")
    listed = [text.split(" — ")[0] for text in card.all_text_contents()]
    context.close()

    assert errors == [], f"the page raised: {errors}"
    assert heading == f"Everything this run answered for ({units})"
    assert row == labels
    assert listed == labels


#: Principals named as the held model's elements are, so each link row offers
#: its element with the arrow.
_MATCHED = ("customer", "orders db", "web app")


@pytest.fixture
def matched(tiers, monkeypatch):
    """The first-run app over a paused job that asks one link question for
    each of :data:`_MATCHED`, served on a free local port."""
    subjects = [
        Subject(id=f"principal:{name.replace(' ', '-')}", type="principal", label=name)
        for name in _MATCHED
    ]
    entries = [
        Assertion(
            subject=subject.id,
            predicate="mfa-requirement",
            value=ABSENT,
            basis="inferred",
            origin="assertion-pass",
            explanation="the description names one factor",
        )
        for subject in subjects
    ]
    record = web.HELD.assertions.model_copy(
        update={"catalog": AssertionCatalog(subjects=subjects, entries=entries)}
    )
    monkeypatch.setattr(web, "HELD", web.HELD.model_copy(update={"assertions": record}))
    yield from serve(web.app_for(tiers, web.PausingRunner(catalog=True)))


def test_each_arrow_answers_and_closes_its_own_row(browser, matched):
    """A click on a row's arrow chooses its element, and the row closes to its
    answer, the last row too, with no click on another row."""
    context = _new_context(browser, matched)
    page = context.new_page()
    page.goto("/")
    pause(page)
    for name in sorted(_MATCHED):
        row = page.locator(
            "p.question", has=page.locator(f'select[data-principal="{name}"]')
        )
        with page.expect_response(_post_to_answer):
            row.locator(".use-match").click()
        closed = page.locator("p.question", has_text=f"{name} — ")
        closed.locator("button", has_text="Change").wait_for()
    assert page.locator(".use-match").count() == 0
    context.close()


def _drawn(browser, report, runnable=(), **options):
    """A rendered report's About section in a browser, and its script errors.
    ``runnable`` holds the frameworks that the caller can run, and each
    Playwright page option in ``options`` goes to the new page."""
    from tests.factories import report_state
    from webapp.report_page import render_report

    page = browser.new_page(**options)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    html = render_report(
        report,
        report_state(report),
        previous=None,
        parent=None,
        controls=(),
        recent_login=None,
        runnable=runnable,
        brand=DEFAULT_BRAND,
        adds=None,
        joined=ALONE,
        certified_only=False,
    ).html
    page.route(
        "http://report.test/report/r1",
        lambda route: route.fulfill(body=html, content_type="text/html"),
    )
    page.goto("http://report.test/report/r1")
    page.click("#about-tab")
    return page, errors


@pytest.mark.parametrize("width", [1280, 390])
def test_a_finding_shows_the_questions_that_its_agent_says_it_answers(browser, width):
    """The page names the statement as the agent's, shows the question, the open
    comparison with its facts and the ID that the service dropped, and shows
    each text as text."""
    from katra.claims import UnresolvedCandidate
    from katra.report_marks import ANSWERED_HEADING, ANSWERED_NOTE
    from tests import test_answered_candidates as answered

    start = answered.open_checkpoint()
    report, _ = answered.run_job(start, answered.open_refs(start))
    (block,) = report.analyses
    markup = UnresolvedCandidate(
        claim_id="S-01", reference="<img src=x>", cause="other-target-batch"
    )
    block.unresolved_candidates.append(markup)
    page, errors = _drawn(browser, report, viewport={"width": width, "height": 900})
    page.click("#report-tab")
    row = page.locator("#finding-stride-S-01")
    row.locator("summary").first.click()
    row.get_by_text("Evidence and justification").click()
    shown = row.locator(".answered")
    shown.wait_for()
    text = shown.inner_text()
    images = row.locator("img").count()
    wide = page.evaluate("document.documentElement.scrollWidth")
    page.close()

    assert errors == []
    assert ANSWERED_HEADING.lower() in text.lower()
    assert ANSWERED_NOTE in text
    assert "hold together only if their scopes match" in text
    assert "where environment is production" in text
    assert "another call of its lane read: <img src=x>" in text
    assert images == 0
    assert wide <= width


def test_the_page_writes_the_comparisons_of_a_lead_once(browser):
    """Three findings answer one lead. The first one shows its comparisons, and
    each other one names the first."""
    from tests import test_answered_candidates as answered

    report = answered.scoped_report("two principals, and one is open", 3)
    page, errors = _drawn(browser, report)
    text = page.evaluate("document.getElementById('report-view').textContent")
    page.close()

    assert errors == []
    assert text.count("where environment is staging") == 1
    assert text.count("S-01 shows what is open.") == 2


def _view_report(case_number: str, selected: FrameworkName):
    """The finished report of one corpus case under the framework ``selected``."""
    from tests import test_framework_views as views

    (case,) = [case for case in views.cases() if case.id.startswith(case_number)]
    record = views.record_of(views.catalog_of(case))
    return views.finished(case.model, record, [selected])


@pytest.mark.parametrize("width", [1280, 390])
def test_the_keyboard_opens_the_view_of_a_framework_that_did_not_run(browser, width):
    """The view is closed at the start. The keyboard opens it and a lead in it.
    It says that no analysis ran and that a start uses model calls, shows the
    open facts of the lead, and fits the page."""
    report = _view_report("01", "asvs")
    page, errors = _drawn(
        browser, report, tuple(PACKAGES), viewport={"width": width, "height": 900}
    )
    page.click("#report-tab")
    view = page.locator(".framework-view")
    closed = view.evaluate("view => view.open")
    view.locator("> summary").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    start = page.evaluate("document.activeElement.textContent")
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    text = view.inner_text()
    wide = page.evaluate("document.documentElement.scrollWidth")
    page.close()

    assert errors == []
    assert closed is False
    assert "STRIDE · no analysis ran" in text
    assert "It is not a finding" in text
    assert "what authentication, if any, is used?" in text
    assert start == "Run the STRIDE analysis"
    assert "This step uses model calls." in text
    assert wide <= width


#: The name of the example **View Framework**.
EXAMPLE_VIEW = "example_standard"


@pytest.mark.parametrize("width", [1280, 390])
def test_the_keyboard_opens_the_view_of_a_standard(browser, width):
    """The view of a View Framework says that no model ran, and it has no start. A
    requirement with a problem shows its facts, and each fact that nobody read."""
    report = _view_report("14", "stride")
    page, errors = _drawn(
        browser, report, (EXAMPLE_VIEW,), viewport={"width": width, "height": 900}
    )
    page.click("#report-tab")
    view = page.locator(".framework-view")
    view.locator("> summary").focus()
    for key in ("Enter", "Tab", "Enter", "Tab", "Enter"):
        page.keyboard.press(key)
    opened_row = view.locator("details.unit[open]")
    row = opened_row.inner_text()
    text = view.inner_text()
    buttons = view.get_by_role("button").count()
    wide = page.evaluate("document.documentElement.scrollWidth")
    page.close()

    assert errors == []
    assert "Acme Example Standard · checked by rules, no model ran" in text
    assert "no result here proves that the system meets a requirement" in text
    assert "Problem found" in text and "Not read yet" in text
    assert "What Acme Example Standard 1.0 asks" in row
    assert buttons == 0
    assert wide <= width


def test_a_problem_of_a_standard_shows_the_facts_that_nobody_read(browser, monkeypatch):
    """A problem of one subject does not hide that a fact of the requirement was not
    read. The page draws the words of a standard as text."""
    from katra import view_frameworks
    from webapp import report_page

    markup = "<img src=x onerror=alert(1)>"
    (first, *_) = view_frameworks.load_view(EXAMPLE_VIEW).file.requirements
    asked = first.model_copy(update={"title": markup})
    checked = view_frameworks.CheckedRequirement(
        asked=asked,
        state="problem",
        subjects=(
            view_frameworks.CheckedSubject(name="a", state="problem", facts=(markup,)),
            view_frameworks.CheckedSubject(name="b", state="not-read"),
        ),
        not_read=("whether this is read",),
    )
    monkeypatch.setattr(report_page, "check_report", lambda *_: (checked,))
    page, errors = _drawn(browser, _view_report("01", "asvs"), (EXAMPLE_VIEW,))
    page.click("#report-tab")
    view = page.locator(".framework-view")
    for summary in ("> summary", ".finding-group > summary", ".unit > summary"):
        view.locator(summary).click()
    text = view.inner_text()
    images = view.locator("img").count()
    page.close()

    assert errors == []
    assert images == 0
    assert text.count(markup) == 2
    assert "Problem found" in text
    assert "whether this is read" in text


def test_a_view_draws_submitted_text_as_text(browser):
    """An element name of a view that holds markup makes no element."""
    report = _view_report("01", "asvs")
    markup = "<img src=x onerror=alert(1)>"
    for element in report.system_model.processes:
        element.name = markup
    page, errors = _drawn(browser, report, tuple(PACKAGES))
    text = page.locator(".framework-view").evaluate("view => view.textContent")
    images = page.locator(".framework-view img").count()
    page.close()

    assert errors == []
    assert markup in text
    assert images == 0


def serve_assessment(tiers, selected: FrameworkName, **fields: Any):
    """The app with one finished assessment of the first corpus case under
    ``selected``, seeded with ``fields``. Yields its base URL, its store and the
    ID of the job."""
    from tests.factories import WEB_OWNER, StubPipelineRunner, memory_store
    from tests.test_linked_framework import an_assessment
    from webapp.workspace import Workspace

    store = memory_store()
    with ThreadPoolExecutor(max_workers=1) as pool:
        _, job = pool.submit(
            an_assessment, selected, store=store, owner=WEB_OWNER, **fields
        ).result()
    app = web.app_for(tiers, StubPipelineRunner(), workspace=Workspace(store=store))
    for url in serve(app):
        yield url, store, job.id


@pytest.fixture
def assessment(tiers):
    yield from serve_assessment(tiers, "stride")


@pytest.mark.parametrize("width", [1280, 390])
def test_the_keyboard_starts_the_analysis_of_an_added_framework(
    browser, assessment, width
):
    """The keyboard opens the view, chooses the level and starts. The page then
    follows the run to its report. Each of the two reports opens the other one in
    its tab, and the first one offers no second start."""
    served, store, first = assessment
    context = _new_context(browser, served, viewport={"width": width, "height": 900})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"/report/{first}")
    page.locator(".framework-view > summary").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    page.keyboard.press("3")
    chosen = page.locator(".view-start select").input_value()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    page.wait_for_url(lambda url: "/report/" in url and first not in url)
    added = page.url.rsplit("/", 1)[1]
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(asyncio.run, store.get(added)).result()
    own, loaded, starts, wide = {}, {}, [], []
    for run, name in ((first, "OWASP ASVS"), (added, "STRIDE")):
        page.goto(f"/report/{run}")
        own[run] = page.locator("#analyses").inner_text()
        starts.append(page.locator(".view-start").count())
        page.locator("#analysis-choice a", has_text=name).focus()
        page.keyboard.press("Enter")
        other = page.locator(".other-analysis .analysis")
        other.first.wait_for()
        loaded[first if run == added else added] = "\n".join(other.all_inner_texts())
        wide.append(page.evaluate("document.documentElement.scrollWidth"))
        assert page.locator("#own-analysis").is_hidden()
    context.close()

    assert errors == []
    assert chosen == "3"
    assert [dict(one.options) for one in job.whole_frameworks()] == [{"level": 3}]
    assert starts == [0, 0]
    assert all(own.values())
    assert loaded == own
    assert max(wide) <= width


@pytest.fixture
def joined_assessment(tiers):
    """An app with two finished reports of one assessment, and their runs. The
    second report holds markup in the text that a model writes."""
    from tests.test_linked_framework import linked_to

    for served, store, first in serve_assessment(tiers, "stride"):
        with ThreadPoolExecutor(max_workers=1) as pool:
            parent = pool.submit(asyncio.run, store.get(first)).result()
            added = pool.submit(linked_to, store, parent, "asvs").result()
            pool.submit(_finish_linked, store, added).result()
        yield served, store, first, added.id


def _finish_linked(store, job) -> None:
    from tests.test_linked_framework import (
        CASE,
        finish_in,
        reading_of,
        unread_of,
    )
    from tests.test_linked_framework import run as run_offline

    report = run_offline(CASE, job, reading_of(CASE, unread_of(job))).report
    for claim in report.analyses[0].claims:
        claim.title = HOSTILE
    finish_in(store, job, report)


def test_a_report_that_does_not_load_stops_no_other_one(browser, joined_assessment):
    """The tab says so and can try again, and the own report stays. A login page
    in place of the report reads the same."""
    served, _, first, added = joined_assessment
    context = _new_context(browser, served)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"/report/{first}")
    shown = []
    for refusal in (
        {"status": 404, "body": "gone"},
        {"status": 200, "body": "<h1>Log in</h1>", "content_type": "text/html"},
    ):
        page.route(
            f"**/report/{added}", lambda route, _=None, r=refusal: route.fulfill(**r)
        )
        if not shown:
            page.locator("#analysis-choice a", has_text="OWASP ASVS").click()
        else:
            page.get_by_role("button", name="Try again").focus()
            page.keyboard.press("Enter")
            # The button is gone, and the focus stays in the panel.
            assert page.locator(".other-analysis :focus").count() == 1
        problem = page.locator(".other-analysis .problem")
        problem.wait_for()
        shown.append(problem.inner_text())
        page.unroute(f"**/report/{added}")
    page.locator("#analysis-choice a", has_text="STRIDE").click()
    own = page.locator("#analyses").is_visible()
    page.locator("#analysis-choice a", has_text="OWASP ASVS").click()
    page.get_by_role("button", name="Try again").click()
    page.locator(".other-analysis .analysis").first.wait_for()
    context.close()

    assert errors == []
    assert shown == ["This report did not load."] * 2
    assert own


def test_the_complete_export_holds_the_own_report_alone(browser, joined_assessment):
    """The export is of the record of this page. Close gives the tab back."""
    served, _, first, _ = joined_assessment
    context = _new_context(browser, served)
    page = context.new_page()
    page.goto(f"/report/{first}")
    page.locator("#analysis-choice a", has_text="OWASP ASVS").click()
    other = page.locator(".other-analysis .analysis").first
    other.wait_for()
    page.evaluate("dispatchEvent(new Event('beforeprint'))")
    printed = (
        page.locator("#analyses").is_visible(),
        other.is_visible(),
        page.locator("#analysis-choice").is_visible(),
    )
    page.evaluate("dispatchEvent(new Event('afterprint'))")
    after = other.is_visible()
    context.close()

    assert printed == (True, False, False)
    assert after


def test_the_text_of_a_loaded_report_stays_text(browser, joined_assessment):
    """A report holds text that a model or a stranger wrote. The page that loads
    it draws each string as text and runs none of it."""
    served, _, first, _ = joined_assessment
    context = _new_context(browser, served)
    page = context.new_page()
    page.goto(f"/report/{first}")
    page.locator("#analysis-choice a", has_text="OWASP ASVS").click()
    other = page.locator(".other-analysis .analysis").first
    other.wait_for()
    shown = other.text_content()
    images = page.locator(".other-analysis img, .other-analysis script").count()
    ran = page.evaluate("window.ran")
    context.close()

    assert HOSTILE in shown
    assert images == 0
    assert ran is None


def test_a_refused_start_says_why_and_can_be_sent_again(browser, assessment):
    """The page shows the words of the service as text and gives the button
    back."""
    served, _, first = assessment
    context = _new_context(browser, served)
    page = context.new_page()
    page.route(
        "**/add-framework/*",
        lambda route: route.fulfill(status=409, json={"message": "Wait <b>here</b>."}),
    )
    page.goto(f"/report/{first}")
    page.locator(".framework-view > summary").click()
    start = page.get_by_role("button", name="Run the OWASP ASVS analysis")
    start.click()
    problem = page.locator(".view-start .problem")
    problem.wait_for()
    shown = problem.inner_text()
    enabled = start.is_enabled()
    context.close()

    assert shown == "Wait <b>here</b>."
    assert enabled


def test_a_start_waits_for_the_answers_that_are_not_saved(browser, assessment):
    """A Linked Job reads the saved answers, and an assessment takes one, so the
    page sends no start while it holds an answer that is not saved."""
    served, _, first = assessment
    context = _new_context(browser, served)
    page = context.new_page()
    sent: list[str] = []
    page.route("**/add-framework/*", lambda route: sent.append(route.request.url))
    page.goto(f"/report/{first}?view=questions")
    answer = page.locator(":is(input, select)[data-key]").first
    answer.evaluate("""n => {
        n.value = n.tagName === "SELECT"
            ? [...n.options].map(o => o.value).find(v => v && v !== "unknown")
            : "mutual TLS";
        n.dispatchEvent(new Event(n.tagName === "SELECT" ? "change" : "input",
            { bubbles: true }));
    }""")
    assert "Unsaved changes" in page.inner_text("#question-actions")
    page.click("#report-tab")
    page.locator(".framework-view > summary").click()
    page.get_by_role("button", name="Run the OWASP ASVS analysis").click()
    problem = page.locator(".view-start .problem")
    problem.wait_for()
    shown = problem.inner_text()
    context.close()

    assert "answers that are not saved" in shown
    assert sent == []


@pytest.fixture
def corrected_assessment(tiers):
    """A final report that read two answers, so the page can correct them."""
    from tests.test_linked_framework import attribute_answers

    answers = AnswerSet(facts=attribute_answers("stride"))
    yield from serve_assessment(tiers, "stride", answers=answers, follow_up=True)


def test_a_start_waits_for_the_corrections_that_are_not_saved(
    browser, corrected_assessment
):
    """A final report holds corrections, and a start reads the saved ones."""
    served, _, first = corrected_assessment
    context = _new_context(browser, served)
    page = context.new_page()
    sent: list[str] = []
    page.route("**/add-framework/*", lambda route: sent.append(route.request.url))
    page.goto(f"/report/{first}?view=questions")
    row = earlier_answers(page).first
    row.locator("button", has_text="Change").click()
    row.locator("[data-key]").first.evaluate("""n => {
        n.value = n.tagName === "SELECT" ? "unknown" : "another value";
        n.dispatchEvent(new Event(n.tagName === "SELECT" ? "change" : "input",
            { bubbles: true }));
    }""")
    assert "not saved yet" in page.inner_text("#question-actions")
    page.click("#report-tab")
    page.locator(".framework-view > summary").click()
    page.get_by_role("button", name="Run the OWASP ASVS analysis").click()
    problem = page.locator(".view-start .problem")
    problem.wait_for()
    shown = problem.inner_text()
    context.close()

    assert "answers that are not saved" in shown
    assert sent == []


def test_the_complete_export_leaves_the_views_out(browser):
    """A view is no part of the report, so a print does not hold one."""
    page, errors = _drawn(browser, _view_report("01", "asvs"), tuple(PACKAGES))
    page.click("#report-tab")
    shown = page.locator("#framework-views").is_visible()
    page.emulate_media(media="print")
    printed = page.locator("#framework-views").is_visible()
    page.close()

    assert errors == []
    assert (shown, printed) == (True, False)


#: Each drawn element's box and the box of the zone it is drawn in.
_PLACED = """() => [...document.querySelectorAll('#model-diagram > svg g.element')].map(g => {
  const zone = g.dataset.zone;
  const band = [...document.querySelectorAll('#model-diagram > svg g.zone')]
    .find(z => z.dataset.zone === zone).querySelector('rect').getBBox();
  const box = g.querySelector('rect').getBBox();
  return { id: g.dataset.element, zone, inside: box.x >= band.x
    && box.x + box.width <= band.x + band.width && box.y >= band.y
    && box.y + box.height <= band.y + band.height, text: g.textContent };
})"""


def test_the_diagram_link_downloads_the_model_as_mermaid(browser):
    """The link under the diagram saves the service's Mermaid text unchanged."""
    from katra.mermaid import styled_mermaid
    from tests.factories import sample_report

    report = sample_report()
    page, errors = _drawn(browser, report)
    with page.expect_download() as download:
        page.click("#model-diagram .mermaid-link")
    saved = download.value
    text = Path(saved.path()).read_text(encoding="utf-8")
    page.close()

    assert errors == []
    assert saved.suggested_filename == "system-model.mmd"
    assert text == styled_mermaid(
        RecordGraph.of_projected(report.system_model, report.assertion_catalog)
    )


def test_the_diagram_draws_each_element_in_its_zone_and_each_flow_once(browser):
    """Every element once, inside the box of the zone the model states, and
    every flow once, marked where it crosses a boundary (#1884)."""
    from tests.factories import sample_report

    report = sample_report()
    model = report.system_model
    page, errors = _drawn(browser, report)
    placed = page.evaluate(_PLACED)
    flows = page.evaluate(
        "[...document.querySelectorAll('#model-diagram > svg path.flow')]"
        ".map(p => [p.dataset.flow, p.classList.contains('crosses')])"
    )
    page.close()

    assert errors == []
    zoned = {e.id: e.trust_zone for e in model.zoned_elements()}
    assert sorted(p["id"] for p in placed) == sorted(zoned)
    assert all(p["inside"] and p["zone"] == zoned[p["id"]] for p in placed)
    crossing = {c.flow_id for c in report.boundary_crossings if c.decided}
    assert sorted(flows) == sorted([f.id, f.id in crossing] for f in model.data_flows)


def _unplaced_report():
    """The sample report with its data store in no stated trust boundary and
    its process in an inferred one, so that it has a data flow that crosses a
    trust boundary and one that may cross one. It returns the report, the
    store and the process."""
    from katra.system_model import Assumption
    from tests.factories import sample_report

    report = sample_report()
    model = report.system_model
    store, process = model.data_stores[0], model.processes[0]
    model = model.model_copy(
        update={
            "data_stores": [store.model_copy(update={"trust_zone": "unknown"})],
            "assumptions": [
                *model.assumptions,
                Assumption(
                    assumption="placed by its role",
                    element_id=process.id,
                    attribute="trust_zone",
                    basis="inferred from the role",
                ),
            ],
        }
    )
    report = report.model_copy(
        update={"system_model": model, "boundary_crossings": model.boundary_crossings()}
    )
    return report, store, process


#: For each element with the note of an assumed trust boundary, whether its
#: whole label stays inside its box.
_NOTE_INSIDE = """() => Object.fromEntries([...document.querySelectorAll(
  '#model-diagram > svg g.element')].filter(g => g.querySelector('tspan.assumed')).map(g => {
  const box = g.querySelector('rect').getBBox();
  const text = g.querySelector('text').getBBox();
  return [g.dataset.element, text.x >= box.x && text.x + text.width <= box.x + box.width
    && text.y >= box.y && text.y + text.height <= box.y + box.height];
}))"""


def test_the_diagram_places_no_element_in_an_unstated_trust_boundary(browser):
    """Placement is stated, never inferred: an element with no stated trust
    boundary is drawn outside every trust boundary, and an inferred trust
    boundary says so inside the box of the element (#1884)."""
    report, store, process = _unplaced_report()
    page, errors = _drawn(browser, report)
    placed = {p["id"]: p for p in page.evaluate(_PLACED)}
    unplaced = page.evaluate(
        "[...document.querySelectorAll('#model-diagram > svg g.zone.unplaced tspan')]"
        ".map(t => t.textContent).join(' ')"
    )
    dotted = page.evaluate(
        "[...document.querySelectorAll('#model-diagram > svg path.flow.undecided')]"
        ".map(p => p.dataset.flow)"
    )
    noted = page.evaluate(_NOTE_INSIDE)
    page.close()

    assert errors == []
    assert placed[store.id]["zone"] == "" and placed[store.id]["inside"]
    assert unplaced == "No trust boundary stated"
    assert "trust boundary assumed" in placed[process.id]["text"]
    assert noted == {process.id: True}
    assert sorted(dotted) == sorted(
        c.flow_id for c in report.boundary_crossings if not c.decided
    )


def test_the_diagram_s_flows_and_labels_stay_clear_on_every_archived_model(browser):
    """On each distinct model the archive holds, no flow label covers an
    element or another label, and no flow passes over an element it does not
    join."""
    import glob

    reports = {}
    for path in sorted(
        glob.glob(str(REPO_ROOT / "evals/baselines/*/*.reports/*.report.json"))
    ):
        report = read_report(Path(path))
        reports.setdefault(report.system_model.model_dump_json(), (path, report))
    found = {}
    for model, (path, report) in reports.items():
        page, errors = _drawn(browser, report)
        faults = page.evaluate(
            """(model) => {
          const boxes = s => [...document.querySelectorAll(s)].map(n => n.getBBox());
          const meet = (a, b) => a.x < b.x + b.width && b.x < a.x + a.width
            && a.y < b.y + b.height && b.y < a.y + a.height;
          const labels = boxes('#model-diagram > svg .flow-label-box');
          const elements = [...document.querySelectorAll('#model-diagram > svg g.element')]
            .map(g => ({ id: g.dataset.element, box: g.querySelector('rect').getBBox() }));
          const flows = Object.fromEntries(model.data_flows.map(f => [f.id, f]));
          const over = [...document.querySelectorAll('#model-diagram > svg path.flow')].flatMap(path => {
            const f = flows[path.dataset.flow];
            const length = path.getTotalLength();
            return elements.filter(e => e.id !== f.source && e.id !== f.destination)
              .filter(e => Array.from({ length: 50 }, (_, k) => path.getPointAtLength(length * k / 49))
                .some(p => p.x > e.box.x && p.x < e.box.x + e.box.width
                  && p.y > e.box.y && p.y < e.box.y + e.box.height))
              .map(e => `${f.id} over ${e.id}`);
          });
          return {
            covered: labels.filter(l => elements.some(e => meet(l, e.box))).length,
            stacked: labels.filter((l, at) => labels.some((m, other) => other !== at && meet(l, m))).length,
            over,
          };
        }""",
            json.loads(model),
        )
        page.close()
        assert errors == [], path
        if faults != {"covered": 0, "stacked": 0, "over": []}:
            found[Path(path).name] = faults

    assert found == {}


#: The text of each legend item, the computed paint of its swatch and of its
#: arrowhead, and the computed paint of the first drawn node of the same
#: classes and of the drawn arrowhead of the same classes, or null.
_LEGEND = """() => {
  const paint = n => n && (({ fill, stroke, strokeDasharray }) => ({ fill, stroke, strokeDasharray }))(
    getComputedStyle(n));
  const twin = n => n && [...document.querySelectorAll(`#model-diagram > svg .${n.classList[0]}`)]
    .find(drawn => drawn.getAttribute('class') === n.getAttribute('class'));
  return [...document.querySelectorAll('#model-diagram .legend li')].map(li => {
    const swatch = li.querySelector('svg :is(.element-box, .element-fill, .flow, .zone-box)');
    const head = li.querySelector('svg .arrowhead');
    return { text: li.textContent, swatch: [paint(swatch), paint(head)],
      drawn: [paint(twin(swatch)), paint(twin(head))] };
  });
}"""

#: The text of each legend item, in its order.
_LEGEND_TEXTS = [
    "External entity",
    "Process",
    "Data store",
    "Type not sure",
    "Data flow",
    "Crosses a trust boundary",
    "May cross a trust boundary, because one is not stated",
    "Trust boundary",
]


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_legend_replaces_the_caption_and_paints_as_the_drawing(browser, scheme):
    """The caption under the report's diagram is the legend and the Mermaid
    link. The legend names each element shape and each data flow line. Each
    line and trust boundary swatch, and each arrowhead, takes the paint of the
    drawing's own node of its classes in each theme. An element swatch is
    grey, since an element's colour names the element."""
    from tests.factories import sample_report

    compared = set()
    for report in (sample_report(), _unplaced_report()[0]):
        page, errors = _drawn(browser, report, color_scheme=scheme)
        items = page.evaluate(_LEGEND)
        caption = page.evaluate(
            "[...document.querySelector('#model-diagram figcaption').children]"
            ".flatMap(n => n.matches('ul') ? [...n.children].map(li => li.textContent)"
            " : [n.textContent])"
        )
        page.close()

        assert errors == []
        assert [item["text"] for item in items] == _LEGEND_TEXTS
        assert caption == [*_LEGEND_TEXTS, "Download as Mermaid"]
        drawn = [item for item in items[4:] if item["drawn"][0]]
        assert all(item["swatch"] == item["drawn"] for item in drawn), drawn
        compared |= {item["text"] for item in drawn}

    assert compared == set(_LEGEND_TEXTS[4:])


def _diagram_page(browser):
    """A blank page that loads ``model_diagram.js`` into a figure with the
    report's drawing style, and its script errors."""
    from katra.system_model import ELEMENT_TYPE_NOUNS
    from webapp.page import client_script

    style = re.search(
        r"<style[^>]*>(.*?)</style>",
        (REPO_ROOT / "webapp/report_view.html").read_text(),
        re.DOTALL,
    )[1].replace("<!--workspace_style-->", WORKSPACE_STYLE)
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_content(
        f"<!doctype html><style>{style}</style>"
        '<figure class="model-diagram" id="d"></figure>'
        f"<script>{client_script('dom.js')}\n{client_script('model_diagram.js')}\n"
        f"const OPTIONS = {{ typeNouns: {json.dumps(dict(ELEMENT_TYPE_NOUNS))},"
        " crossings: [], flowLabels: {}, assumed: new Set(), paint: n => n,"
        " ariaLabel: () => 'A drawing' };</script>"
    )
    return page, errors


def _element(id_: str, zone: str) -> dict:
    """An element named by its ID, in the trust boundary ``zone``."""
    return {"id": id_, "name": id_, "trust_zone": zone}


#: A model of three trust boundaries, one with two elements in a row and one
#: with no element, an element with no stated trust boundary, an element of
#: no sure type, and a data flow of each direction.
_OPTIONS_MODEL = {
    "trust_boundaries": [
        {"id": "boundary:a", "name": "A"},
        {"id": "boundary:b", "name": "B"},
        {"id": "boundary:c", "name": "C"},
    ],
    "external_entities": [
        _element("entity:user", "boundary:a"),
        _element("entity:partner", "boundary:a"),
    ],
    "processes": [_element("process:api", "boundary:b")],
    "data_stores": [_element("store:loose", "unknown")],
    "unknowns": [_element("box:1", "boundary:b")],
    "data_flows": [
        {
            "id": "f1",
            "name": "one",
            "source": "entity:user",
            "destination": "process:api",
        },
        {
            "id": "f2",
            "name": "two",
            "source": "process:api",
            "destination": "box:1",
            "direction": "two",
        },
        {
            "id": "f3",
            "name": "none",
            "source": "process:api",
            "destination": "store:loose",
            "direction": "none",
        },
    ],
}


def test_the_export_image_of_a_case_repeats_its_bytes(browser):
    """``evals/build_reading_exports.py`` draws a corpus case with no script
    error, as a PNG, and the same case gives the same bytes again."""
    from evals import build_reading_exports
    from evals.harness.reference import development_cases, load_corpus

    case = development_cases(load_corpus(CORPUS_DIR))[0]
    first = build_reading_exports.render(browser, case)
    assert first.startswith(b"\x89PNG\r\n\x1a\n")
    assert build_reading_exports.render(browser, case) == first


def test_the_drawing_takes_each_option_of_the_shared_module(browser):
    """``model_diagram.js`` draws an empty trust boundary on request, puts the
    columns in a given order with the unnamed ones after it and "No trust
    boundary stated" last, and draws the arrowheads of each direction."""
    page, errors = _diagram_page(browser)
    drawn = page.evaluate(
        """(model) => {
      const draw = extra => {
        const host = document.getElementById('d');
        host.replaceChildren(modelDiagram.draw(model, { ...OPTIONS, ...extra }));
        return {
          zones: [...host.querySelectorAll('g.zone')].map(g => g.dataset.zone),
          widths: [...host.querySelectorAll('g.zone > rect')].map(r => r.getAttribute('width')),
          unplaced: [...host.querySelectorAll('g.zone.unplaced tspan')].map(t => t.textContent).join(' '),
          width: Number(host.querySelector('svg').getAttribute('viewBox').split(' ')[2]),
          heads: Object.fromEntries([...host.querySelectorAll('path.flow')].map(p =>
            [p.dataset.flow, [p.hasAttribute('marker-start'), p.hasAttribute('marker-end')]])),
          unsure: host.querySelectorAll('g.element.unknown polygon').length,
        };
      };
      return {
        plain: draw({}),
        options: draw({ emptyBoundaries: true, columnOrder: ['boundary:b', 'boundary:a'] }),
      };
    }""",
        _OPTIONS_MODEL,
    )
    page.close()

    assert errors == []
    plain, options = drawn["plain"], drawn["options"]
    assert plain["zones"][-1] == "" and "boundary:c" not in plain["zones"]
    assert len(set(plain["widths"])) > 1
    assert options["zones"] == ["boundary:b", "boundary:a", "boundary:c", ""]
    assert options["unplaced"] == "No trust boundary stated"
    assert options["heads"] == {
        "f1": [False, True],
        "f2": [True, True],
        "f3": [False, False],
    }
    assert options["unsure"] == 1


def _large_model() -> dict:
    """24 elements in six trust boundaries, four in each, with a data flow
    down each trust boundary and across each pair of next trust boundaries."""
    kinds = ("external_entities", "processes", "processes", "data_stores")
    model: dict = {field: [] for field in ("data_flows", "trust_boundaries", *kinds)}
    for zone in range(6):
        model["trust_boundaries"].append(
            {"id": f"boundary:{zone}", "name": f"Zone {zone}"}
        )
        for at, field in enumerate(kinds):
            model[field].append(_element(f"e{zone}-{at}", f"boundary:{zone}"))
            if at:
                model["data_flows"].append(
                    {
                        "id": f"f{zone}-{at}",
                        "name": "calls",
                        "source": f"e{zone}-{at - 1}",
                        "destination": f"e{zone}-{at}",
                    }
                )
        if zone:
            model["data_flows"].append(
                {
                    "id": f"x{zone}",
                    "name": "crosses",
                    "source": f"e{zone - 1}-1",
                    "destination": f"e{zone}-1",
                }
            )
    return model


#: The median time of one redraw, in milliseconds, after a warm-up.
_REDRAW = """(model) => {
  const host = document.getElementById('d');
  const redraw = () => {
    host.replaceChildren(modelDiagram.draw(model, OPTIONS));
    host.getBoundingClientRect();
  };
  for (let i = 0; i < 20; i++) redraw();
  const times = Array.from({ length: 201 }, () => {
    const start = performance.now();
    redraw();
    return performance.now() - start;
  }).sort((a, b) => a - b);
  return times[100];
}"""


def _heap(session) -> tuple[float, float]:
    """The used JS heap and the count of DOM nodes, after two garbage
    collections: one collection can leave the last drawing's nodes."""
    session.send("HeapProfiler.collectGarbage")
    session.send("HeapProfiler.collectGarbage")
    metrics = {
        m["name"]: m["value"] for m in session.send("Performance.getMetrics")["metrics"]
    }
    return metrics["JSHeapUsedSize"], metrics["Nodes"]


def test_a_redraw_of_24_elements_is_fast_and_keeps_memory_flat(browser):
    """A redraw of 24 elements takes less than 16 ms, and the JS heap and the
    DOM stay flat over 1,500 redraws."""
    page, errors = _diagram_page(browser)
    model = _large_model()
    median = page.evaluate(_REDRAW, model)
    session = page.context.new_cdp_session(page)
    session.send("Performance.enable")
    redraws = """([model, n]) => {
      const host = document.getElementById('d');
      for (let i = 0; i < n; i++) host.replaceChildren(modelDiagram.draw(model, OPTIONS));
    }"""
    page.evaluate(redraws, [model, 300])
    heap_before, nodes_before = _heap(session)
    page.evaluate(redraws, [model, 1500])
    heap_after, nodes_after = _heap(session)
    page.close()

    assert errors == []
    assert median < 16, f"median redraw {median:.2f} ms"
    memory = (
        f"DOM nodes {nodes_before:.0f} -> {nodes_after:.0f}, "
        f"JS heap {heap_before / 1e6:.2f} -> {heap_after / 1e6:.2f} MB"
    )
    assert nodes_after <= nodes_before, memory
    assert heap_after < heap_before * 1.1, memory


# --- the reading editor ------------------------------------------------------

#: A small picture for the thumbnail of the reading editor.
_IMAGE = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' width='640' height='420'%3E"
    "%3Crect width='640' height='420' fill='%23fff'/%3E"
    "%3Crect x='40' y='60' width='160' height='80' fill='none' stroke='%23000'/%3E"
    "%3Crect x='400' y='260' width='160' height='80' fill='none' stroke='%23000'/%3E"
    "%3Cpath d='M200 100 L400 300' stroke='%23000'/%3E%3C/svg%3E"
)


def _image_read():
    """The model's read of a diagram image: three trust boundaries, one of
    them with a made-up name and a plain group inside it, an empty trust
    boundary, an element of no sure type with a made-up name, an element
    with no trust boundary, and a data flow end at a trust boundary of two
    elements and at the empty trust boundary."""
    from katra.readings import ImageRead, ReadEdge, ReadEnd, ReadGroup, ReadNode

    def node(name, type_, group, stated=True):
        return ReadNode(
            name=name, technology="", type=type_, group=group, name_stated=stated
        )

    def zone(name, kind="trust_zone", parent=None, stated=True):
        return ReadGroup(name=name, kind=kind, parent=parent, name_stated=stated)

    def edge(source, target, direction, data, protocol=""):
        return ReadEdge(
            source=ReadEnd(kind=source[0], name=source[1]),
            target=ReadEnd(kind=target[0], name=target[1]),
            direction=direction,
            data=data,
            protocol=protocol,
        )

    return ImageRead(
        outcome="dfd",
        groups=(
            zone("Internet"),
            zone("DMZ"),
            zone("Core", stated=False),
            zone("Cluster", kind="group", parent="Core"),
            zone("Partner"),
        ),
        nodes=(
            node("Browser", "external_entity", "Internet"),
            node("Web app", "process", "DMZ"),
            node("Box 1", "unknown", "DMZ", stated=False),
            node("Worker", "process", "Cluster"),
            node("Orders", "data_store", "Cluster"),
            node("Admin", "external_entity", None),
        ),
        edges=(
            edge(
                ("node", "Browser"), ("node", "Web app"), "one_way", "orders", "HTTPS"
            ),
            edge(("node", "Web app"), ("group", "Cluster"), "one_way", "jobs"),
            edge(("node", "Worker"), ("node", "Orders"), "two_ways", "rows", "SQL"),
            edge(("node", "Web app"), ("group", "Partner"), "none", "feed"),
            edge(("node", "Admin"), ("node", "Web app"), "one_way", "settings"),
        ),
    )


def _reading() -> dict:
    """The draft reading of :func:`_image_read`, as the server flattens it."""
    from katra.readings import flatten

    return flatten(_image_read()).model_dump(mode="json")


def _editor_page(
    browser,
    reading: dict,
    *,
    color_scheme="light",
    width=1200,
    has_touch=False,
    categories=(),
):
    """A blank page that mounts the reading editor on ``reading`` with the
    service's nouns and limits and the tables of threat categories in
    ``categories``, its script errors, and the readings that ``onChange``
    and ``onConfirm`` got in ``changes`` and ``confirmed``."""
    from katra.model_size import (
        DATA_DESCRIPTION_MAX_CHARS,
        MAX_ELEMENTS,
        NAME_MAX_CHARS,
    )
    from katra.system_model import ELEMENT_TYPE_NOUNS
    from webapp.page import client_script

    page = browser.new_page(
        color_scheme=color_scheme,
        viewport={"width": width, "height": 900},
        has_touch=has_touch,
    )
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    options = {
        "typeNouns": dict(ELEMENT_TYPE_NOUNS),
        "limits": {
            "items": MAX_ELEMENTS,
            "name": NAME_MAX_CHARS,
            "data": DATA_DESCRIPTION_MAX_CHARS,
        },
        "imageUrl": _IMAGE,
        "categories": list(categories),
    }
    page.set_content(
        f"<!doctype html><style>{WORKSPACE_STYLE}"
        " main { padding: 16px; }</style><main id='host'></main>"
        f"<script>{client_script('dom.js')}\n{client_script('model_diagram.js')}\n"
        f"{client_script('reading_editor.js')}\n"
        "window.changes = []; window.confirmed = [];"
        "window.mount = (reading) => {"
        " if (window.editor) window.editor.destroy();"
        " window.editor = mountReadingEditor(document.getElementById('host'),"
        f" reading, {{ ...{json.dumps(options)},"
        " onChange: r => changes.push(r), onConfirm: r => confirmed.push(r) }); };"
        "</script>"
    )
    page.evaluate("(reading) => mount(reading)", reading)
    return page, errors


def _last_change(page):
    """The last reading that ``onChange`` got, validated as a TypedDfd."""
    from katra.readings import TypedDfd

    return TypedDfd.model_validate(page.evaluate("changes.at(-1)"))


def _element_at(name: str) -> str:
    return f'g.element[aria-label^="{name},"]'


def _zone_at(name: str) -> str:
    return f'g.zone[aria-label^="Trust boundary {name}"]'


def _centre(page, selector: str) -> tuple[float, float]:
    box = page.locator(selector).first.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def _drag(page, start, end) -> None:
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(*end, steps=10)
    page.mouse.up()


def _columns(page) -> list[str]:
    return page.evaluate(
        "[...document.querySelectorAll('g.zone')].map(z =>"
        " z.getAttribute('aria-label') || 'unplaced')"
    )


def test_the_reading_editor_selects_and_edits_each_label(browser):
    """A click selects an item and a second click clears it. A double-click
    edits a label: an element's name and type, a trust boundary's name, a
    data flow's data and protocol. Each edit gives back a TypedDfd, and a
    name that the person states is no longer made up."""
    page, errors = _editor_page(browser, _reading())

    page.click(_element_at("Web app"))
    picked = page.locator("g.element.picked").count()
    panel = page.locator(".reading-selected h3").inner_text()
    page.click(_element_at("Web app"))
    cleared = page.locator(".reading-selected").is_hidden()

    page.dblclick(_element_at("Box 1"))
    page.fill(".reading-label-edit input", "Load balancer")
    page.select_option(".reading-label-edit select", "process")
    page.click(".reading-label-edit button")
    element = _last_change(page).elements[2]

    page.dblclick(f"{_zone_at('Core')} .zone-label")
    page.fill(".reading-label-edit input", "Back end")
    page.keyboard.press("Enter")
    boundary = _last_change(page).trust_boundaries[2]

    page.dblclick("text.flow-label >> nth=0")
    page.fill(".reading-label-edit input[aria-label=Data]", "carts")
    page.fill(".reading-label-edit input[aria-label=Protocol]", "TLS")
    page.keyboard.press("Enter")
    flow = _last_change(page).data_flows[0]
    page.close()

    assert errors == []
    assert (picked, panel, cleared) == (1, "Selected element", True)
    assert (element.name, element.type, element.name_stated) == (
        "Load balancer",
        "process",
        True,
    )
    assert (boundary.name, boundary.name_stated) == ("Back end", True)
    assert (flow.data, flow.protocol) == ("carts", "TLS")


def test_the_reading_editor_moves_elements_columns_and_data_flow_ends(browser):
    """A drag moves an element into another trust boundary, and a drag of a
    trust boundary moves its column. A selected data flow shows a handle at
    each end, and a drag of a handle onto an element moves that end. A drag
    from a connection point of an element to another element adds a data
    flow that the person added. Each edit gives back a TypedDfd."""
    page, errors = _editor_page(browser, _reading())

    _drag(
        page, _centre(page, _element_at("Box 1")), _centre(page, _zone_at("Internet"))
    )
    moved = {e.name: e.trust_boundary for e in _last_change(page).elements}["Box 1"]

    before = _columns(page)
    header = page.locator(f"{_zone_at('Internet')} .zone-label").bounding_box()
    last = page.locator("g.zone.unplaced > rect").bounding_box()
    _drag(page, (header["x"] + 4, header["y"] + 4), (last["x"] - 20, header["y"] + 4))
    after = _columns(page)

    page.click("text.flow-label >> nth=0")
    handles = page.locator("circle.end-handle").count()
    _drag(
        page,
        _centre(page, 'circle.end-handle[data-end="destination"]'),
        _centre(page, _element_at("Orders")),
    )
    pointed = _last_change(page).data_flows[0]

    page.click("text.flow-label >> nth=0")
    page.hover(_element_at("Browser"))
    ports = page.locator("circle.port").count()
    _drag(
        page, _centre(page, "circle.port >> nth=2"), _centre(page, _element_at("Admin"))
    )
    page.keyboard.press("Escape")
    added = _last_change(page).data_flows[-1]
    page.close()

    assert errors == []
    assert moved == "Internet"
    assert before.index("Trust boundary Internet") < len(before) - 2
    assert after[-2:] == ["Trust boundary Internet", "unplaced"]
    assert sorted(after) == sorted(before)
    assert handles == 2
    assert (pointed.source.name, pointed.destination.name) == ("Browser", "Orders")
    assert ports == 4
    assert (added.source.name, added.destination.name, added.origin) == (
        "Browser",
        "Admin",
        "added",
    )


def test_the_reading_editor_adds_and_deletes_items(browser):
    """The buttons "+ Trust boundary" and "+ Element" add an item that the
    person added, open its name editor where the drawing shows it, and
    scroll to it. A new trust boundary goes last before "No trust boundary
    stated", and a new element goes into the selected trust boundary. The Delete
    key removes the selected item, and a data flow with it, and the marks of
    the edge-end rules follow the data flows that stay."""
    page, errors = _editor_page(browser, _reading(), width=700)

    page.click("text=+ Trust boundary")
    editing = page.evaluate("document.activeElement.value")
    page.keyboard.type("Vendor")
    page.keyboard.press("Enter")
    boundary = _last_change(page).trust_boundaries[-1]
    columns = _columns(page)

    page.click("text=+ Element")
    box = page.locator(".reading-label-edit").bounding_box()
    page.keyboard.type("Cache")
    page.keyboard.press("Enter")
    element = _last_change(page).elements[-1]
    rows = page.locator(".reading-check li").all_inner_texts()
    cache = next(row for row in rows if row.startswith("Cache"))

    page.click(_element_at("Browser"))
    page.keyboard.press("Delete")
    after = _last_change(page)
    page.close()

    assert errors == []
    assert editing == "New trust boundary"
    assert (boundary.name, boundary.origin, boundary.name_stated) == (
        "Vendor",
        "added",
        True,
    )
    assert columns[-2:] == ["Trust boundary Vendor", "unplaced"]
    assert 0 <= box["y"] <= 900 - box["height"]
    assert (element.name, element.origin, element.trust_boundary) == (
        "Cache",
        "added",
        "Vendor",
    )
    assert cache.endswith("Choose a type.")
    assert "The model" not in cache
    assert "Browser" not in {e.name for e in after.elements}
    assert len(after.data_flows) == 4
    assert {
        (after.data_flows[mark.flow].data, mark.end, mark.drawn_at)
        for mark in after.end_marks
    } == {("jobs", "destination", "Core"), ("feed", "destination", "Partner")}


def test_the_reading_editor_works_from_the_keyboard(browser):
    """Each item of the drawing is a stop of the keyboard: Space selects it
    and clears it, Enter opens its label editor, and Delete removes it. The
    "Selected" editor moves an element into another trust boundary, moves a
    column, points a data flow end and adds a data flow, so no edit needs a
    pointer."""
    page, errors = _editor_page(browser, _reading())

    page.focus(_element_at("Worker"))
    page.keyboard.press(" ")
    selected = page.locator(".reading-selected h3").inner_text()
    page.keyboard.press(" ")
    cleared = page.locator(".reading-selected").is_hidden()
    page.keyboard.press("Enter")
    page.keyboard.type("Queue worker")
    page.keyboard.press("Enter")
    renamed = _last_change(page).elements[3].name

    page.select_option('.reading-selected select[data-field="boundary"]', label="DMZ")
    zone = _last_change(page).elements[3].trust_boundary
    page.select_option('.reading-selected select[data-field="connect"]', label="Orders")
    page.keyboard.press("Escape")
    connected = _last_change(page).data_flows[-1]

    before = _columns(page).index("Trust boundary DMZ")
    page.focus(_zone_at("DMZ"))
    page.keyboard.press(" ")
    page.click('.reading-selected button[data-field="right"]')
    columns = _columns(page)

    page.click(".reading-check button >> text=/to Core/")
    page.select_option(
        '.reading-selected select[data-field="destination"]', label="Orders"
    )
    pointed = _last_change(page)

    page.focus(_element_at("Admin"))
    page.keyboard.press(" ")
    page.keyboard.press("Delete")
    deleted = _last_change(page)
    page.close()

    assert errors == []
    assert (selected, cleared, renamed, zone) == (
        "Selected element",
        True,
        "Queue worker",
        "DMZ",
    )
    assert (connected.source.name, connected.destination.name) == (
        "Queue worker",
        "Orders",
    )
    assert columns.index("Trust boundary DMZ") == before + 1
    assert pointed.open_ends() == 0
    assert "Admin" not in {e.name for e in deleted.elements}


def test_the_reading_editor_lists_what_to_check(browser):
    """The list "To check" holds each made-up name, each element of type
    ``unknown``, the element and each data flow end of the edge-end rules,
    and the data flow that the gate does not check, and a click selects the
    item. An element of type ``unknown`` that the edge-end rules added asks
    the person to choose a type or delete it: the model drew no element
    there. The row of each other element of type ``unknown`` asks for a type
    and names no cause, also after a type change back to ``unknown``."""
    page, errors = _editor_page(browser, _reading())
    rows = page.locator(".reading-check li").all_inner_texts()
    labels = page.locator(".reading-check li button").all_inner_texts()
    page.click(".reading-check button >> text=/Partner/ >> nth=0")
    selected = page.locator(".reading-selected h3").inner_text()
    page.select_option('.reading-selected select[data-field="type"]', "process")
    typed = page.locator(".reading-check li").all_inner_texts()
    page.select_option('.reading-selected select[data-field="type"]', "unknown")
    back = next(
        row
        for row in page.locator(".reading-check li").all_inner_texts()
        if row.startswith("Partner")
    )
    page.close()

    assert errors == []
    assert labels == [
        "Trust boundary Core",
        "Box 1",
        "Partner",
        "Data flow Web app to Core",
        "Data flow Web app to Partner",
    ]
    assert "The model made up this name." in rows[0]
    assert "Choose a type." in rows[1] and "could not tell" not in rows[1]
    assert "The reading added this element" in rows[2]
    assert "Choose a type, or delete it." in rows[2]
    assert "could not tell" not in rows[2]
    assert "end is the trust boundary Core, not an element, so the gate" in rows[3]
    assert "The image drew the destination end at the trust boundary Partner" in rows[4]
    assert selected == "Selected element"
    assert not any("The reading added" in row for row in typed)
    assert back == "Partner Choose a type."


def _wide_reading(items: int) -> dict:
    """A reading of ``items`` elements with no trust boundary."""
    from katra.readings import TypedDfd

    return TypedDfd.model_validate(
        {
            "trust_boundaries": [],
            "elements": [
                {
                    "name": f"E{n}",
                    "technology": "",
                    "type": "process",
                    "trust_boundary": None,
                    "name_stated": True,
                    "origin": "read",
                }
                for n in range(items)
            ],
            "data_flows": [],
            "end_marks": [],
            "added_elements": [],
            "open_groups": [],
        }
    ).model_dump(mode="json")


def test_confirm_is_refused_where_the_server_refuses_the_reading(browser):
    """The editor refuses Confirm on the rule of
    :func:`~katra.readings.require_confirmable`, which the server applies
    again: while a data flow end is not an element, while an element that the
    edge-end rules added waits for the person, and while the reading holds
    more items than a System Model may. A reading that the rule admits goes
    to ``onConfirm``."""
    from katra.model_size import MAX_ELEMENTS
    from katra.readings import TypedDfd, require_confirmable

    def server_admits(reading: dict) -> bool:
        try:
            require_confirmable(TypedDfd.model_validate(reading))
        except ValueError:
            return False
        return True

    page, errors = _editor_page(browser, _reading())
    seen = []
    for reading in (
        _reading(),
        _wide_reading(MAX_ELEMENTS + 1),
        _wide_reading(MAX_ELEMENTS),
    ):
        page.evaluate("(reading) => mount(reading)", reading)
        seen.append((page.is_enabled("text=Confirm"), server_admits(reading)))
    page.evaluate("(reading) => mount(reading)", _reading())
    reason = page.locator(".reading-confirm .reading-refusal").inner_text()
    page.click(".reading-check button >> text=/Core/ >> nth=1")
    page.select_option(
        '.reading-selected select[data-field="destination"]', label="Worker"
    )
    waiting = (
        page.is_enabled("text=Confirm"),
        server_admits(_last_change(page).model_dump(mode="json")),
        page.locator(".reading-confirm .reading-refusal").inner_text(),
    )
    page.click(".reading-check button >> text=Partner")
    page.select_option('.reading-selected select[data-field="type"]', "process")
    page.click("text=Confirm")
    confirmed = page.evaluate("confirmed")
    page.close()

    assert errors == []
    assert seen == [(False, False), (False, False), (True, True)]
    assert "Point each such end at an element" in reason
    assert waiting[:2] == (False, False)
    assert "The reading added Partner." in waiting[2]
    assert len(confirmed) == 1
    require_confirmable(TypedDfd.model_validate(confirmed[-1]))


def _one_added(kind: str) -> dict:
    """The draft reading of a line from API to an empty group ``Partner`` of
    ``kind``, where the edge-end rules add the element ``Partner``."""
    from katra.readings import ImageRead, flatten

    return flatten(
        ImageRead.model_validate(
            {
                "outcome": "dfd",
                "nodes": [
                    {
                        "name": "API",
                        "technology": "",
                        "type": "process",
                        "group": None,
                        "name_stated": True,
                    }
                ],
                "groups": [
                    {
                        "name": "Partner",
                        "kind": kind,
                        "parent": None,
                        "name_stated": True,
                    }
                ],
                "edges": [
                    {
                        "source": {"kind": "node", "name": "API"},
                        "target": {"kind": "group", "name": "Partner"},
                        "direction": "one_way",
                        "data": "feed",
                        "protocol": "",
                    }
                ],
            }
        )
    ).model_dump(mode="json")


def _accept(page):
    page.click('.reading-selected button[data-field="accept"]')


def _panel_type(page):
    page.select_option('.reading-selected select[data-field="type"]', "process")


def _label_type(page):
    page.dblclick(_element_at("Partner"))
    page.select_option(".reading-label-edit select", "process")
    page.click(".reading-label-edit button")


def _delete(page):
    page.click(".reading-selected button.danger")


@pytest.mark.parametrize(
    ("kind", "clear"),
    [
        ("network", _accept),
        ("trust_zone", _panel_type),
        ("trust_zone", _label_type),
        ("trust_zone", _delete),
    ],
    ids=["accept", "type", "label type", "delete"],
)
def test_each_way_to_clear_an_added_mark_enables_confirm(browser, kind, clear):
    """Accept, a type change and a delete each drop the mark of an added
    element, and the page enables Confirm where
    :func:`~katra.readings.require_confirmable` admits the reading it sends.
    An added element of type ``unknown`` offers no Accept: the person
    chooses a type or deletes it."""
    from katra.readings import NotConfirmable, TypedDfd, require_confirmable

    def server_admits(reading: TypedDfd) -> bool:
        try:
            require_confirmable(reading)
        except NotConfirmable:
            return False
        return True

    page, errors = _editor_page(browser, _one_added(kind))
    page.click(".reading-check button >> text=Partner")
    before = page.is_enabled("text=Confirm")
    offers = page.locator('.reading-selected button[data-field="accept"]').count()
    row = page.locator(".reading-check li").first.inner_text()
    clear(page)
    sent = _last_change(page)
    after = (page.is_enabled("text=Confirm"), server_admits(sent))
    page.close()

    assert errors == []
    assert before is False
    assert offers == (1 if kind == "network" else 0)
    if kind == "network":
        assert "Accept it, change its type, or delete it." in row
    else:
        assert "Choose a type, or delete it." in row
    assert sent.added_elements == ()
    assert after == (True, True)


def test_a_name_stays_made_up_until_the_person_changes_it(browser):
    """A made-up name stays made up where the person saves the label editor
    with the same name, as when only the type changes; a new name is
    stated."""
    page, errors = _editor_page(browser, _reading())
    page.dblclick(_element_at("Box 1"))
    page.select_option(".reading-label-edit select", "process")
    page.click(".reading-label-edit button")
    kept = _last_change(page).elements[2]
    page.dblclick(_element_at("Box 1"))
    page.fill(".reading-label-edit input", "Proxy")
    page.keyboard.press("Enter")
    renamed = _last_change(page).elements[2]
    page.close()

    assert errors == []
    assert (kept.name, kept.type, kept.name_stated) == ("Box 1", "process", False)
    assert (renamed.name, renamed.name_stated) == ("Proxy", True)


def test_a_refused_label_keeps_its_editor_open(browser):
    """The label editor keeps a refused name, an empty one or one that
    another element holds, open with the reason. While it is open, no other
    edit starts: a click or a double-click on another item selects nothing
    and opens no second editor, a drag adds no data flow and moves no
    element, and the delete button, a row of "To check" and a key outside
    the label editor do nothing."""
    page, errors = _editor_page(browser, _reading())
    seen = []
    for name, reason in (("", "Give a name."), ("Web app", "Another item")):
        page.dblclick(_element_at("Box 1"))
        page.fill(".reading-label-edit input", name)
        page.keyboard.press("Enter")
        page.dblclick(_element_at("Browser"))
        page.hover(_element_at("Browser"))
        _drag(
            page,
            _centre(page, "circle.port >> nth=2"),
            _centre(page, _element_at("Admin")),
        )
        _drag(
            page,
            _centre(page, _element_at("Web app")),
            _centre(page, _zone_at("Internet")),
        )
        page.click(".reading-selected .danger")
        page.click(".reading-check button >> nth=0")
        page.dispatch_event(_element_at("Admin"), "keydown", {"key": "Delete"})
        seen.append(
            (
                page.locator(".reading-label-edit").count(),
                page.input_value(".reading-label-edit input"),
                reason in page.locator(".reading-label-edit").inner_text(),
                page.input_value('.reading-selected input[data-field="name"]'),
            )
        )
        page.keyboard.press("Escape")
    changes = page.evaluate("changes.length")
    page.close()

    assert errors == []
    assert seen == [(1, "", True, "Box 1"), (1, "Web app", True, "Box 1")]
    assert changes == 0


def test_a_drag_saves_a_valid_label_and_goes_on(browser):
    """A label editor with a valid name lets a drag start: the editor saves
    the name when the focus leaves it, and the drag adds its data flow."""
    page, errors = _editor_page(browser, _reading())
    page.dblclick(_element_at("Box 1"))
    page.fill(".reading-label-edit input", "Proxy")
    page.hover(_element_at("Browser"))
    _drag(
        page,
        _centre(page, "circle.port >> nth=2"),
        _centre(page, _element_at("Admin")),
    )
    page.keyboard.press("Escape")
    after = _last_change(page)
    page.close()

    assert errors == []
    assert "Proxy" in {e.name for e in after.elements}
    assert (
        after.data_flows[-1].source.name,
        after.data_flows[-1].destination.name,
    ) == (
        "Browser",
        "Admin",
    )


def test_a_click_saves_a_valid_label_and_acts(browser):
    """A label editor with a valid name saves it on a click elsewhere, and
    the click still acts: a row of "To check" and an item of the drawing
    each select their item. A new height of the "Selected" editor does not
    scroll the drawing away from the pointer between two clicks."""
    page, errors = _editor_page(browser, _reading())
    picked = []
    steps = (
        ("Browser", "Shop", ".reading-check button >> nth=0"),
        ("Shop", "Store", _element_at("Worker")),
    )
    for name, new_name, target in steps:
        page.dblclick(_element_at(name))
        page.fill(".reading-label-edit input", new_name)
        page.click(target)
        picked.append(
            (
                page.locator(".reading-label-edit").count(),
                page.locator(".reading-selected h3").inner_text(),
                page.input_value('.reading-selected input[data-field="name"]'),
            )
        )
    names = {e.name for e in _last_change(page).elements}
    page.close()

    assert errors == []
    assert picked == [
        (0, "Selected trust boundary", "Core"),
        (0, "Selected element", "Worker"),
    ]
    assert "Store" in names


def test_a_double_tap_edits_a_label_on_a_touch_screen(browser):
    """A tap selects an item, and a later tap clears it. A second tap within
    500 ms on the same item edits its label, as a double-click does, and the
    label editor keeps the focus also where the tap is not under it. The next
    press elsewhere closes the label editor."""
    page, errors = _editor_page(browser, _reading(), has_touch=True)
    page.tap(_element_at("Web app"))
    selected = page.locator(".reading-selected h3").inner_text()
    page.wait_for_timeout(600)
    page.tap(_element_at("Web app"))
    cleared = page.locator(".reading-selected").is_hidden()
    page.wait_for_timeout(600)
    page.tap(_element_at("Web app"))
    page.tap(_element_at("Web app"))
    editing = page.input_value(".reading-label-edit input")
    page.keyboard.press("Escape")
    zone = page.locator(f"{_zone_at('Internet')} > rect").bounding_box()
    below = (zone["x"] + 20, zone["y"] + zone["height"] - 20)
    page.wait_for_timeout(600)
    page.touchscreen.tap(*below)
    page.touchscreen.tap(*below)
    page.wait_for_timeout(300)
    zone_editing = [
        page.locator(".reading-label-edit").count(),
        page.evaluate("document.activeElement.value"),
    ]
    page.mouse.click(*_centre(page, _element_at("Worker")))
    page.wait_for_timeout(600)
    # A double tap whose touch sends no mousedown, then a mouse press: the
    # press closes the label editor.
    page.evaluate(
        """([x, y]) => {
          const at = document.elementFromPoint(x, y);
          const send = type => at.dispatchEvent(new PointerEvent(type, {
            bubbles: true, pointerType: "touch", button: 0, clientX: x, clientY: y }));
          for (let n = 0; n < 2; n++) { send("pointerdown"); send("pointerup"); }
        }""",
        list(below),
    )
    tapped = page.locator(".reading-label-edit").count()
    page.mouse.click(*_centre(page, _element_at("Worker")))
    closed = page.locator(".reading-label-edit").count()
    page.wait_for_timeout(600)
    # A pen double tap, then the mousedown that the pen sends after the
    # release: the editor cancels it and stays open.
    pen = page.evaluate(
        """([x, y, worker]) => {
          const at = document.elementFromPoint(x, y);
          const send = type => at.dispatchEvent(new PointerEvent(type, {
            bubbles: true, pointerType: "pen", button: 0, clientX: x, clientY: y }));
          for (let n = 0; n < 2; n++) { send("pointerdown"); send("pointerup"); }
          const late = document.querySelector(worker).dispatchEvent(new MouseEvent(
            "mousedown", { bubbles: true, cancelable: true, detail: 1, clientX: x, clientY: y }));
          return [late, document.querySelectorAll(".reading-label-edit").length];
        }""",
        [*below, _element_at("Worker")],
    )
    page.close()

    assert errors == []
    assert (selected, cleared, editing) == ("Selected element", True, "Web app")
    assert zone_editing == [1, "Internet"]
    assert (tapped, closed) == (1, 0)
    assert pen == [False, 1]


def test_a_click_with_no_pointer_selects_its_item(browser):
    """A click that no pointer sends, as from a screen reader, selects its
    item, and a second one clears it."""
    page, errors = _editor_page(browser, _reading())
    page.dispatch_event(_element_at("Worker"), "click")
    selected = page.input_value('.reading-selected input[data-field="name"]')
    page.dispatch_event(_element_at("Worker"), "click")
    cleared = page.locator(".reading-selected").is_hidden()
    page.close()

    assert errors == []
    assert (selected, cleared) == ("Worker", True)


def test_delete_removes_the_selected_item_only_from_the_drawing(browser):
    """Delete and Backspace remove the selected item while the focus is in
    the drawing, and do nothing while the focus is on a button."""
    page, errors = _editor_page(browser, _reading())
    page.click(_element_at("Admin"))
    page.focus(".reading-thumb")
    page.keyboard.press("Delete")
    page.focus(".reading-tools button >> nth=1")
    page.keyboard.press("Backspace")
    page.focus('.reading-selected button[data-field="left"], .reading-selected .danger')
    page.keyboard.press("Delete")
    kept = page.evaluate("changes.length")
    page.focus(_element_at("Admin"))
    page.keyboard.press("Backspace")
    after = _last_change(page)
    page.click(_element_at("Worker"))
    page.keyboard.press("Delete")
    last = _last_change(page)
    page.close()

    assert errors == []
    assert kept == 0
    assert "Admin" not in {e.name for e in after.elements}
    assert "Worker" not in {e.name for e in last.elements}


def test_the_reading_editor_refuses_a_value_it_does_not_know(browser):
    """A type, a direction, an end kind, a drawn kind or an origin with no
    row in the editor throws when the editor mounts, also where the value
    names a property that each object has."""
    page, errors = _editor_page(browser, _reading())
    refusals = []
    for field, at, key, value in (
        ("elements", 0, "type", "toString"),
        ("data_flows", 0, "direction", "constructor"),
        ("end_marks", 0, "drawn_kind", "toString"),
        ("data_flows", 0, "source", {"kind": "toString", "name": "Browser"}),
        ("elements", 0, "origin", "toString"),
    ):
        reading = _reading()
        reading[field][at][key] = value
        refusals.append(
            page.evaluate(
                "(r) => { try { mount(r); return null; } catch (e) { return e.message; } }",
                reading,
            )
        )
    page.close()

    assert errors == []
    assert all("which the editor does not know" in (r or "") for r in refusals), (
        refusals
    )


def test_a_data_flow_to_its_own_element_keeps_its_ends_in_the_editor(browser):
    """The "From" and "To" choices of a data flow from an element to itself
    show that element, though a new end may not point at the element of the
    other end."""
    reading = _reading()
    reading["data_flows"].append(
        {
            "source": {"kind": "element", "name": "Worker"},
            "destination": {"kind": "element", "name": "Worker"},
            "direction": "one_way",
            "data": "retries",
            "protocol": "",
            "origin": "read",
        }
    )
    page, errors = _editor_page(browser, reading)
    page.click("text.flow-label >> text=retries")
    shown = [
        page.eval_on_selector(
            f'.reading-selected select[data-field="{side}"]',
            "s => s.selectedOptions[0].textContent",
        )
        for side in ("source", "destination")
    ]
    page.close()

    assert errors == []
    assert shown == ["Worker", "Worker"]


def test_the_reading_editor_marks_a_crossing_as_the_model_does(browser):
    """Each drawn data flow carries the crossing that
    :meth:`~katra.system_model.SystemModel.boundary_crossings` gives for the
    same elements, zones and data flows: it crosses a trust boundary, it may
    cross one, or it crosses none."""
    from katra.readings import TypedDfd
    from katra.system_model import UNKNOWN
    from tests.factories import valid_model

    reading = _reading()
    page, errors = _editor_page(browser, reading)
    drawn = page.evaluate(
        "[...document.querySelectorAll('.reading-drawing path.flow')].map(p =>"
        " [p.querySelector('title').textContent.split(': ').at(-1),"
        " p.getAttribute('class')])"
    )
    page.close()

    dfd = TypedDfd.model_validate(reading)
    flows = [
        f
        for f in dfd.data_flows
        if f.source.kind == "element" and f.destination.kind == "element"
    ]
    template = valid_model()
    ids = {e.name: f"process:e{n}" for n, e in enumerate(dfd.elements)}

    def zone(name):
        return UNKNOWN if name is None else f"boundary:{name}"

    model = template.model_copy(
        update={
            "external_entities": [],
            "data_stores": [],
            "assumptions": [],
            "processes": [
                template.processes[0].model_copy(
                    update={
                        "id": ids[e.name],
                        "name": e.name,
                        "trust_zone": zone(e.trust_boundary),
                    }
                )
                for e in dfd.elements
            ],
            "trust_boundaries": [
                template.trust_boundaries[0].model_copy(
                    update={"id": zone(b.name), "name": b.name}
                )
                for b in dfd.trust_boundaries
            ],
            "data_flows": [
                template.data_flows[0].model_copy(
                    update={
                        "id": f"flow{n}",
                        "source": ids[f.source.name],
                        "destination": ids[f.destination.name],
                    }
                )
                for n, f in enumerate(flows)
            ],
        }
    )
    kinds = {
        c.flow_id: "crosses" if c.decided else "undecided"
        for c in model.boundary_crossings()
    }
    expected = {
        f"{f.source.name} to {f.destination.name}": (
            f"flow {kinds.get(f'flow{n}', '')}".strip()
        )
        for n, f in enumerate(flows)
    }

    assert errors == []
    assert dict(drawn) == expected
    assert set(expected.values()) == {"flow", "flow crosses", "flow undecided"}


def test_the_reading_editor_shows_the_image_as_a_thumbnail(browser):
    """The image is a 64 × 42 px thumbnail at the start of the toolbar. It
    enlarges on hover and on a click, and a second click closes it."""
    page, errors = _editor_page(browser, _reading())
    first = page.evaluate(
        "document.querySelector('.reading-tools').firstElementChild.className"
    )
    small = page.locator(".reading-thumb-small").bounding_box()
    large = page.locator(".reading-thumb-large")
    page.hover(".reading-thumb")
    hovered = large.is_visible()
    page.mouse.move(5, 890)
    left = large.is_visible()
    page.click(".reading-thumb")
    page.mouse.move(5, 890)
    pinned = large.is_visible()
    page.click(".reading-thumb")
    closed = large.is_visible()
    page.close()

    assert errors == []
    assert first == "reading-thumb"
    assert (small["width"], small["height"]) == (64, 42)
    assert (hovered, left, pinned, closed) == (True, False, True, False)


def test_escape_and_a_click_outside_close_the_pinned_image(browser):
    """A click pins the large image open. Escape closes it, and so does a
    click outside the thumbnail."""
    page, errors = _editor_page(browser, _reading())
    large = page.locator(".reading-thumb-large")
    page.click(".reading-thumb")
    page.mouse.move(5, 890)
    pinned = large.is_visible()
    page.click(".reading-thumb")
    page.click(".reading-thumb")
    page.keyboard.press("Escape")
    page.mouse.move(5, 890)
    after_escape = large.is_visible()
    page.click(".reading-thumb")
    page.mouse.move(5, 890)
    pinned_again = large.is_visible()
    page.mouse.click(5, 890)
    after_click = (
        large.is_visible(),
        page.get_attribute(".reading-thumb", "aria-expanded"),
    )
    page.close()

    assert errors == []
    assert (pinned, after_escape, pinned_again) == (True, False, True)
    assert after_click == (False, "false")


def test_escape_in_a_label_editor_leaves_the_pinned_image_open(browser):
    """With a label editor open, Escape closes only that editor: the pinned
    image stays open."""
    page, errors = _editor_page(browser, _reading())
    page.click(".reading-thumb")
    page.focus(_element_at("Web app"))
    page.keyboard.press("Enter")
    page.wait_for_selector(".reading-label-edit input")
    page.keyboard.press("Escape")
    editors = page.locator(".reading-label-edit").count()
    page.mouse.move(5, 890)
    pinned = page.locator(".reading-thumb-large").is_visible()
    page.close()

    assert errors == []
    assert (editors, pinned) == (0, True)


def test_a_focused_data_flow_shows_its_focus_along_its_line(browser):
    """After Enter in a data flow's label editor, the focus returns to the
    data flow. Its focus mark follows the line: the browser's box outline
    does not show."""
    page, errors = _editor_page(browser, _reading())
    page.dblclick("text.flow-label >> nth=0")
    page.fill(".reading-label-edit input[aria-label=Data]", "carts")
    page.keyboard.press("Enter")
    focus = page.evaluate(
        """() => {
          const node = document.activeElement;
          const style = getComputedStyle(node);
          return [node.classList.contains('flow-hit'), style.outlineStyle, style.stroke];
        }"""
    )
    page.close()

    assert errors == []
    assert focus[:2] == [True, "none"]
    assert focus[2] != "rgba(0, 0, 0, 0)"


def test_the_reading_editor_draws_an_image_file_on_a_canvas(browser):
    """A page that holds the image file gives it to the editor, which draws
    it on a canvas, so the page policy needs no blob: or data: image."""
    from katra.system_model import ELEMENT_TYPE_NOUNS
    from webapp.page import client_script

    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    options = {
        "typeNouns": dict(ELEMENT_TYPE_NOUNS),
        "limits": {"items": 24, "name": 200, "data": 1000},
    }
    page.set_content(
        f"<!doctype html><style>{WORKSPACE_STYLE}</style><main id='host'></main>"
        f"<script>{client_script('dom.js')}\n{client_script('model_diagram.js')}\n"
        f"{client_script('reading_editor.js')}\n"
        "window.mount = async (reading, png) => {"
        " const bytes = Uint8Array.from(atob(png), c => c.charCodeAt(0));"
        " mountReadingEditor(document.getElementById('host'), reading,"
        f" {{ ...{json.dumps(options)}, imageFile: new Blob([bytes]),"
        " confirmNote: 'A note above Confirm.', categories: [],"
        " onChange: () => {}, onConfirm: () => {} }); };"
        "</script>"
    )
    page.evaluate("([r, png]) => mount(r, png)", [_reading(), TINY_PNG])
    page.wait_for_function(
        "document.querySelector('canvas.reading-thumb-small').width === 4"
    )
    small = page.locator("canvas.reading-thumb-small").bounding_box()
    note = page.inner_text(".reading-confirm-note")
    images = page.locator(".reading-editor img").count()
    page.close()

    assert errors == []
    assert (small["width"], small["height"]) == (64, 42)
    assert note == "A note above Confirm."
    assert images == 0


def test_the_reading_editor_draws_each_column_as_wide_as_its_elements(browser):
    """A network diagram: a LAN of four workstations in a row, a DMZ of two
    elements in a column, and a chain with no trust boundary. Each column is
    as wide as its elements need, so the drawing fits a wide editor with no
    scrollbar and no space added around the narrow columns."""
    from katra.readings import (
        ImageRead,
        ReadEdge,
        ReadEnd,
        ReadGroup,
        ReadNode,
        flatten,
    )

    def node(name, group):
        return ReadNode(
            name=name, technology="", type="process", group=group, name_stated=True
        )

    def edge(source, target):
        return ReadEdge(
            source=ReadEnd(kind="node", name=source),
            target=ReadEnd(kind="node", name=target),
            direction="one_way",
            data="",
            protocol="",
        )

    pcs = [f"LAN Workstation {n}" for n in range(1, 5)]
    read = ImageRead(
        outcome="dfd",
        groups=tuple(
            ReadGroup(name=name, kind="trust_zone", parent=None, name_stated=True)
            for name in ("DMZ Segment", "LAN Segment")
        ),
        nodes=(
            node("Internet", None),
            node("Router", None),
            node("Firewall", None),
            node("DMZ Server", "DMZ Segment"),
            node("DMZ Switch", "DMZ Segment"),
            node("LAN Switch", "LAN Segment"),
            *(node(pc, "LAN Segment") for pc in pcs),
        ),
        edges=(
            edge("Internet", "Router"),
            edge("Router", "Firewall"),
            edge("DMZ Server", "DMZ Switch"),
            *(edge("LAN Switch", pc) for pc in pcs),
        ),
    )
    page, errors = _editor_page(
        browser, flatten(read).model_dump(mode="json"), width=1600
    )
    figure = page.locator("figure.reading-drawing")
    fits = figure.evaluate("f => f.scrollWidth <= f.clientWidth")
    widths = page.evaluate(
        """() => [...document.querySelectorAll('figure.reading-drawing g.zone')].map(g =>
      Number(g.querySelector('rect').getAttribute('width')))"""
    )
    page.close()

    assert errors == []
    assert fits
    one, four = 2 * 14 + 128, 2 * 14 + 4 * 128 + 3 * 18
    assert sorted(widths) == [one, one, four]


def test_the_check_list_names_an_unplaced_element_between_trust_boundaries(browser):
    """An element in no trust boundary whose data flows reach two or more
    gets a note in the list to check that names each once, in the reading's
    order, and says what each choice of placement gives; a flow either way,
    and a flow end at a trust boundary, count. A
    placed element that reaches two, and an unplaced one that reaches one,
    get none."""

    def zone(name):
        return {"name": name, "name_stated": True, "origin": "read"}

    def element(name, boundary):
        return {
            "name": name,
            "technology": "",
            "type": "process",
            "trust_boundary": boundary,
            "name_stated": True,
            "origin": "read",
        }

    def flow(source, destination, source_kind="element", destination_kind="element"):
        return {
            "source": {"kind": source_kind, "name": source},
            "destination": {"kind": destination_kind, "name": destination},
            "direction": "two_ways",
            "data": "",
            "protocol": "",
            "origin": "read",
        }

    reading = {
        "trust_boundaries": [zone("DMZ"), zone("LAN"), zone("Management")],
        "elements": [
            element("Firewall", None),
            element("Backup", None),
            element("DMZ Switch", "DMZ"),
            element("DMZ Server", "DMZ"),
            element("LAN Switch", "LAN"),
            element("Admin PC", "Management"),
        ],
        "data_flows": [
            flow("Firewall", "DMZ Switch"),
            flow("DMZ Server", "Firewall"),
            flow("Firewall", "LAN Switch"),
            flow("Management", "Firewall", source_kind="trust_boundary"),
            flow("LAN Switch", "DMZ Switch"),
            flow("LAN Switch", "Admin PC"),
            flow("Backup", "Admin PC"),
        ],
        "end_marks": [],
        "added_elements": [],
        "open_groups": [],
    }
    page, errors = _editor_page(browser, reading)
    rows = page.locator(".reading-check li").all_inner_texts()
    page.close()

    assert errors == []
    noted = [row for row in rows if "sits between them" in row]
    assert noted == [
        (
            "Firewall Its data flows reach more than one trust boundary: DMZ, LAN"
            " and Management. If it sits between them, as a firewall does, you have"
            " two choices. Put it in a trust boundary of its own: the analysis can"
            ' then cite each crossing at it. Or keep it in "No trust boundary'
            ' stated": its crossings stay open, a lead can name each path through'
            " it from one trust boundary to another, and each finding on such a"
            " path needs more information."
        )
    ]


#: Shared drawn networks for the editor's note and the server's through paths: the
#: firewall; an unplaced element that only sends, to two trust boundaries; and
#: an unplaced element whose data flows reach one.
_THROUGH_PATH_NETWORKS = {
    "firewall": FIREWALL,
    "sender": (
        ("DMZ", "LAN"),
        (
            ("Backup Agent", "process", None),
            ("Web Server", "process", "DMZ"),
            ("App Server", "process", "LAN"),
        ),
        (
            ("Backup Agent", "Web Server", "copy"),
            ("Backup Agent", "App Server", "copy"),
        ),
    ),
    "one zone": (
        ("DMZ",),
        (
            ("Proxy", "process", None),
            ("Web Server", "process", "DMZ"),
            ("Cache", "process", "DMZ"),
        ),
        (("Web Server", "Proxy", "request"), ("Proxy", "Cache", "request")),
    ),
}

#: For each network, the trust boundaries that the editor's note names for
#: each unplaced element, and the pairs of the server's through paths through it.
_THROUGH_PATH_EXPECTED = {
    "firewall": {
        "Firewall": (
            ["Internet", "DMZ", "LAN"],
            [("Internet", "DMZ"), ("Internet", "LAN"), ("DMZ", "LAN")],
        )
    },
    "sender": {"Backup Agent": (["DMZ", "LAN"], [])},
    "one zone": {"Proxy": ([], [])},
}


@pytest.mark.parametrize("network", _THROUGH_PATH_NETWORKS)
def test_the_editor_note_names_each_trust_boundary_of_a_server_through_path(
    browser, network
):
    """The editor's note on an unplaced element and the server's through paths
    through it read one drawn network. Each trust boundary of a through path is
    a trust boundary that the note names, and each element with a through path
    has the note. The note also names a trust boundary that a data flow
    reaches in one direction only, where no through path goes."""
    zones, elements, flows = drawn = _THROUGH_PATH_NETWORKS[network]
    types = {"entity": "external_entity", "process": "process", "store": "data_store"}
    reading = {
        "trust_boundaries": [
            {"name": name, "name_stated": True, "origin": "read"} for name in zones
        ],
        "elements": [
            {
                "name": name,
                "technology": "",
                "type": types[kind],
                "trust_boundary": zone,
                "name_stated": True,
                "origin": "read",
            }
            for name, kind, zone in elements
        ],
        "data_flows": [
            {
                "source": {"kind": "element", "name": source},
                "destination": {"kind": "element", "name": destination},
                "direction": "one_way",
                "data": label,
                "protocol": "",
                "origin": "read",
            }
            for source, destination, label in flows
        ],
        "end_marks": [],
        "added_elements": [],
        "open_groups": [],
    }
    page, errors = _editor_page(browser, reading)
    rows = page.locator(".reading-check li").all_inner_texts()
    page.close()
    noted = {}
    for row in rows:
        if match := re.match(
            r"(.+?) Its data flows reach more than one trust boundary: (.+?)\. ", row
        ):
            noted[match[1]] = re.split(r", | and ", match[2])
    model = drawn_model(drawn)
    zone_names = {boundary.id: boundary.name for boundary in model.trust_boundaries}
    names = {element.id: element.name for element in model.zoned_elements()}
    server: dict[str, list[tuple[str, str]]] = {}
    for path in through_paths(model):
        server.setdefault(names[path.through], []).append(
            (zone_names[path.from_zone], zone_names[path.to_zone])
        )

    assert errors == []
    for name, pairs in server.items():
        assert {zone for pair in pairs for zone in pair} <= set(noted.get(name, []))
    assert {
        name: (noted.get(name, []), server.get(name, []))
        for name, kind, zone in elements
        if zone is None
    } == _THROUGH_PATH_EXPECTED[network]


def test_the_check_list_names_a_process_that_may_also_store_data(browser):
    """A process whose name or technology holds a word of a data store
    product or role, as a whole word in any case, gets a note in the list to
    check that it may also store data. A process in a trust boundary that a
    data flow either way joins to a data store in the same trust boundary
    gets none, and so does an element of another type. An unplaced process
    keeps the note beside an unplaced data store."""

    def zone(name):
        return {"name": name, "name_stated": True, "origin": "read"}

    def element(name, boundary, kind="process", technology=""):
        return {
            "name": name,
            "technology": technology,
            "type": kind,
            "trust_boundary": boundary,
            "name_stated": True,
            "origin": "read",
        }

    def flow(source, destination, destination_kind="element"):
        return {
            "source": {"kind": "element", "name": source},
            "destination": {"kind": destination_kind, "name": destination},
            "direction": "one_way",
            "data": "",
            "protocol": "",
            "origin": "read",
        }

    reading = {
        "trust_boundaries": [zone("LAN"), zone("Mail Host"), zone("Cache Host")],
        "elements": [
            element("Orders DB", "LAN"),
            element("Billing", "LAN", technology="postgresql 16"),
            element("File Server", "LAN"),
            element("Feedback", "LAN"),
            element("DBA Console", "LAN"),
            element("Profile Server", "LAN"),
            element("Mail", "LAN", technology="server mailer"),
            element("Reports", "LAN", kind="data_store", technology="MySQL"),
            element("S3 Bucket", None, kind="external_entity"),
            element("Mail Server", "Mail Host"),
            element("Mailboxes", "Mail Host", kind="data_store"),
            element("Redis", "Cache Host"),
            element("Snapshots", "Cache Host", kind="data_store"),
            element("Archive", "Cache Host", kind="data_store"),
            element("Cache DB", None),
            element("Cache Files", None, kind="data_store"),
        ],
        "data_flows": [
            flow("Orders DB", "LAN", destination_kind="trust_boundary"),
            flow("Billing", "Orders DB"),
            flow("File Server", "Archive"),
            flow("Mail Server", "Mailboxes"),
            flow("Snapshots", "Redis"),
            flow("Cache DB", "Cache Files"),
        ],
        "end_marks": [],
        "added_elements": [],
        "open_groups": [],
    }
    page, errors = _editor_page(browser, reading)
    rows = page.locator(".reading-check li").all_inner_texts()
    page.close()

    assert errors == []
    note = (
        " It may also store data. If it does, add a data store beside it, and"
        " put both in a trust boundary for the host."
    )
    noted = [row for row in rows if "may also store data" in row]
    assert noted == [
        f"{name}{note}" for name in ("Orders DB", "Billing", "File Server", "Cache DB")
    ]


_SQUARES = """(row) => {
  const block = document.querySelectorAll('.reading-categories')[row ?? 0];
  const box = block.querySelector('.category-squares');
  const note = block.querySelector('.category-change');
  return {
    label: box.getAttribute('aria-label'),
    squares: Object.fromEntries([...box.children].map(square => [square.textContent,
      [...square.classList].filter(name => name !== 'category-square').sort().join(' ')])),
    titles: [...box.children].map(square => square.title),
    hint: block.querySelector('.reading-note').textContent,
    note: note ? note.textContent : null,
  };
}"""

_STRIDE_TITLES = [
    "spoofing",
    "tampering",
    "repudiation",
    "information disclosure",
    "denial of service",
    "elevation of privilege",
]


def test_the_stride_squares_compare_a_type_with_the_type_at_selection(browser):
    """Under the type of the selected element, six squares fill the STRIDE
    categories of its type, with R dashed for a data store. After a type
    change, a category of the type at selection that the new type lacks is
    marked and a category that it adds is ringed, and a polite live note
    names them. A status region outside the panel, the same node through
    each draw, holds the note for a screen reader. The type at selection
    stays through each re-render and resets when the person selects another
    element or no element. ``showCategories([])`` removes the squares and
    empties the status region, and ``showCategories`` with the table shows
    them again. The editor reads the categories from the table of the
    package that the server sends."""
    table = _stride_table()
    page, errors = _editor_page(browser, _reading(), categories=[table])
    spoken = []

    def live():
        return page.evaluate(
            """() => {
              const node = document.querySelector('[aria-live]');
              if (!node) return null;
              return [node.mark, node.getAttribute('role'),
                node.getAttribute('aria-live'), Boolean(node.closest('.reading-selected')),
                document.querySelectorAll('[aria-live]').length, node.textContent];
            }"""
        )

    def shown(name, kind=None):
        if name:
            page.click(_element_at(name))
        if kind:
            page.select_option('#host [data-field="type"]', kind)
        squares = page.evaluate(_SQUARES)
        spoken.append((live(), squares["note"]))
        return squares

    page.click(_element_at("Web app"))
    page.evaluate("document.querySelector('[aria-live]').mark = 'first'")
    process = shown(None)
    as_store = shown(None, "data_store")
    as_entity = shown(None, "external_entity")
    as_unknown = shown(None, "unknown")
    entity = shown("Browser")
    entity_as_store = shown(None, "data_store")
    entity_as_process = shown(None, "process")
    page.focus(_element_at("Browser"))
    page.keyboard.press("Escape")
    panel_hidden = page.locator(".reading-selected").is_hidden()
    live_hidden = live()
    again = shown("Browser")
    unknown = shown("Box 1")
    unknown_as_store = shown(None, "data_store")
    store_as_entity = shown("Orders", "external_entity")
    page.evaluate("editor.showCategories([])")
    hidden = (page.locator(".reading-categories").count(), live())
    page.evaluate("(table) => editor.showCategories([table])", table)
    shown_again = page.evaluate(_SQUARES)
    page.close()

    assert hidden == (0, ["first", "status", "polite", False, 1, ""])
    assert shown_again == store_as_entity

    assert errors == []
    assert [said for said, _ in spoken] == [
        ["first", "status", "polite", False, 1, note or ""] for _, note in spoken
    ]
    assert live_hidden == ["first", "status", "polite", False, 1, ""]
    assert process == {
        "label": "Threat categories: S, T, R, I, D, E",
        "squares": dict.fromkeys("STRIDE", "on"),
        "titles": _STRIDE_TITLES,
        "hint": "Threat categories to consider for a process.",
        "note": None,
    }
    assert as_store["label"] == (
        "Threat categories: T, I, D; conditional: R; lost: S, E"
    )
    assert as_store["squares"] == {
        "S": "lost",
        "T": "on",
        "R": "conditional",
        "I": "on",
        "D": "on",
        "E": "lost",
    }
    assert as_store["hint"] == (
        "Threat categories to consider for a data store. R applies when it holds logs."
    )
    assert as_store["note"] == (
        "As a data store, this element no longer gets S (spoofing)"
        " and E (elevation of privilege)."
    )
    assert as_entity["squares"] == {
        "S": "on",
        "T": "lost",
        "R": "on",
        "I": "lost",
        "D": "lost",
        "E": "lost",
    }
    assert as_entity["hint"] == (
        "Threat categories to consider for an external entity."
        " Its other threats go on its data flows."
    )
    assert as_entity["note"] == (
        "As an external entity, this element no longer gets T (tampering),"
        " I (information disclosure), D (denial of service)"
        " and E (elevation of privilege)."
    )
    assert as_unknown == {
        "label": "Threat categories: none; lost: S, T, R, I, D, E",
        "squares": dict.fromkeys("STRIDE", "lost"),
        "titles": _STRIDE_TITLES,
        "hint": (
            'With the type "Type not sure", this element gets no threat'
            " categories. Choose a type."
        ),
        "note": (
            'With the type "Type not sure", this element no longer gets S (spoofing),'
            " T (tampering), R (repudiation), I (information disclosure),"
            " D (denial of service) and E (elevation of privilege)."
        ),
    }
    assert entity["squares"] == {
        "S": "on",
        "T": "",
        "R": "on",
        "I": "",
        "D": "",
        "E": "",
    }
    assert entity["note"] is None
    assert entity_as_store["label"] == (
        "Threat categories: T, I, D; conditional: R; lost: S; gained: T, I, D"
    )
    assert entity_as_store["squares"] == {
        "S": "lost",
        "T": "gained on",
        "R": "conditional",
        "I": "gained on",
        "D": "gained on",
        "E": "",
    }
    assert entity_as_store["note"] == (
        "As a data store, this element no longer gets S (spoofing);"
        " it now also gets T (tampering), I (information disclosure)"
        " and D (denial of service)."
    )
    assert entity_as_process["squares"] == {
        "S": "on",
        "T": "gained on",
        "R": "on",
        "I": "gained on",
        "D": "gained on",
        "E": "gained on",
    }
    assert entity_as_process["note"] == (
        "As a process, this element also gets T (tampering), I (information disclosure),"
        " D (denial of service) and E (elevation of privilege)."
    )
    assert panel_hidden
    assert again["squares"] == dict.fromkeys("STRIDE", "on")
    assert again["note"] is None
    assert unknown == {
        "label": "Threat categories: none",
        "squares": dict.fromkeys("STRIDE", ""),
        "titles": _STRIDE_TITLES,
        "hint": (
            'With the type "Type not sure", this element gets no threat'
            " categories. Choose a type."
        ),
        "note": None,
    }
    assert unknown_as_store["squares"] == {
        "S": "",
        "T": "gained on",
        "R": "conditional gained",
        "I": "gained on",
        "D": "gained on",
        "E": "",
    }
    assert unknown_as_store["note"] == (
        "As a data store, this element also gets T (tampering), R (repudiation),"
        " I (information disclosure) and D (denial of service)."
    )
    assert store_as_entity["squares"] == {
        "S": "gained on",
        "T": "lost",
        "R": "on",
        "I": "lost",
        "D": "lost",
        "E": "",
    }
    assert store_as_entity["note"] == (
        "As an external entity, this element no longer gets T (tampering),"
        " I (information disclosure) and D (denial of service);"
        " it now also gets S (spoofing)."
    )


def _stride_table() -> dict:
    """The table of element categories of the STRIDE package, as the server
    sends it."""
    from katra.frameworks import PACKAGES
    from webapp.analysis_form import categories_json

    table = PACKAGES["stride"].element_categories
    assert table is not None
    return categories_json(table)


def _other_table() -> dict:
    """A table of element categories with letters of no carried package."""
    return {
        "categories": [
            {"letter": "X", "name": "exposure"},
            {"letter": "Y", "name": "yield"},
        ],
        "types": {
            "external_entity": {"letters": ["X"], "conditional": [], "hint": "Hint E."},
            "process": {"letters": ["X", "Y"], "conditional": [], "hint": "Hint P."},
            "data_store": {"letters": [], "conditional": ["Y"], "hint": "Hint S."},
        },
    }


def test_the_squares_show_the_letters_of_each_table_the_server_sends(browser):
    """The editor shows the categories, the names and the hints of the table
    it gets, with no letter of its own, and one row of squares for each
    table, in the order of the tables."""
    page, errors = _editor_page(
        browser, _reading(), categories=[_other_table(), _stride_table()]
    )
    page.click(_element_at("Web app"))
    rows = page.locator(".reading-categories").count()
    process = page.evaluate(_SQUARES, 0)
    page.select_option('#host [data-field="type"]', "data_store")
    as_store = page.evaluate(_SQUARES, 0)
    stride_as_store = page.evaluate(_SQUARES, 1)
    spoken = page.locator("[aria-live]").inner_text()
    page.close()

    assert errors == []
    assert rows == 2
    assert process == {
        "label": "Threat categories: X, Y",
        "squares": {"X": "on", "Y": "on"},
        "titles": ["exposure", "yield"],
        "hint": "Hint P.",
        "note": None,
    }
    assert as_store == {
        "label": "Threat categories: none; conditional: Y; lost: X",
        "squares": {"X": "lost", "Y": "conditional"},
        "titles": ["exposure", "yield"],
        "hint": "Hint S.",
        "note": "As a data store, this element no longer gets X (exposure).",
    }
    assert stride_as_store["squares"]["S"] == "lost"
    assert spoken == f"{as_store['note']} {stride_as_store['note']}"


def test_the_editor_writes_the_hint_of_an_unknown_element_from_the_picker(browser):
    """A table holds no row for the type ``unknown``. For an element of that
    type, each table shows no category, and the editor writes the hint with
    the label of the type picker."""
    page, errors = _editor_page(browser, _reading(), categories=[_other_table()])
    page.click(_element_at("Box 1"))
    picked = page.evaluate(
        """() => { const picker = document.querySelector('#host [data-field="type"]');
          return picker.options[picker.selectedIndex].text; }"""
    )
    unknown = page.evaluate(_SQUARES, 0)
    page.click(_element_at("Web app"))
    page.select_option('#host [data-field="type"]', "unknown")
    process_as_unknown = page.evaluate(_SQUARES, 0)
    page.close()

    hint = f'With the type "{picked}", this element gets no threat categories.'
    assert errors == []
    assert unknown == {
        "label": "Threat categories: none",
        "squares": {"X": "", "Y": ""},
        "titles": ["exposure", "yield"],
        "hint": f"{hint} Choose a type.",
        "note": None,
    }
    assert process_as_unknown["squares"] == {"X": "lost", "Y": "lost"}
    assert process_as_unknown["note"] == (
        f'With the type "{picked}", this element no longer gets X (exposure)'
        " and Y (yield)."
    )


def test_the_reading_editor_uses_the_stride_terms(browser):
    """The editor names an element, a data flow and a trust boundary in the
    STRIDE terms, an element with no trust boundary is under "No trust
    boundary stated", and the legend of the drawing is under the drawing."""
    page, errors = _editor_page(browser, _reading())
    page.click(_element_at("Web app"))
    text = page.locator("#host").inner_text()
    drawn = " ".join(page.locator("g.zone.unplaced tspan").all_text_contents())
    swatch = page.locator(".reading-legend svg").first.bounding_box()
    page.close()

    assert errors == []
    assert "No trust boundary stated" in drawn
    assert (swatch["width"], swatch["height"]) == (40, 24)
    for term in ("Selected element", "Trust boundary", "Add a data flow to"):
        assert term in text, term
    for word in ("zone", "node", "edge", "part "):
        assert word not in text.lower(), word


def test_destroy_removes_the_document_listeners_of_the_editor(browser):
    """``destroy`` removes the two document listeners that the editor adds,
    for Escape and for a click outside the pinned image, adds no window
    listener, and empties its container."""
    page, errors = _editor_page(browser, _reading())
    session = page.context.new_cdp_session(page)

    def listeners(target: str) -> int:
        found = session.send("Runtime.evaluate", {"expression": target})
        return len(
            session.send(
                "DOMDebugger.getEventListeners",
                {"objectId": found["result"]["objectId"]},
            )["listeners"]
        )

    def counts() -> dict[str, int]:
        return {target: listeners(target) for target in ("window", "document")}

    page.evaluate("editor.destroy()")
    destroyed = counts()
    empty = page.evaluate("document.getElementById('host').childElementCount")
    page.evaluate("(reading) => mount(reading)", _reading())
    mounted = counts()
    page.evaluate("editor.destroy()")
    again = counts()
    page.close()

    assert errors == []
    assert empty == 0
    assert mounted == {
        "window": destroyed["window"],
        "document": destroyed["document"] + 2,
    }
    assert again == destroyed


def _large_reading() -> dict:
    """:func:`_large_model` as a reading: 24 elements in six trust
    boundaries."""
    from katra.readings import TypedDfd

    model = _large_model()
    types = {
        "external_entities": "external_entity",
        "processes": "process",
        "data_stores": "data_store",
    }
    names = {e["id"]: e["id"] for field in types for e in model[field]}
    zones = {b["id"]: b["name"] for b in model["trust_boundaries"]}
    return TypedDfd.model_validate(
        {
            "trust_boundaries": [
                {"name": name, "name_stated": True, "origin": "read"}
                for name in zones.values()
            ],
            "elements": [
                {
                    "name": e["id"],
                    "technology": "",
                    "type": type_,
                    "trust_boundary": zones[e["trust_zone"]],
                    "name_stated": True,
                    "origin": "read",
                }
                for field, type_ in types.items()
                for e in model[field]
            ],
            "data_flows": [
                {
                    "source": {"kind": "element", "name": names[f["source"]]},
                    "destination": {"kind": "element", "name": names[f["destination"]]},
                    "direction": "one_way",
                    "data": f["name"],
                    "protocol": "",
                    "origin": "read",
                }
                for f in model["data_flows"]
            ],
            "end_marks": [],
            "added_elements": [],
            "open_groups": [],
        }
    ).model_dump(mode="json")


#: The median time of one redraw of the editor and of its drawing alone, and
#: the fifth fastest time of the drawing and of the work of the editor, in
#: milliseconds, after a warm-up. A click on "Move right" or "Move left" of
#: the selected trust boundary draws the editor again. The work of the editor
#: in one redraw is the redraw time minus the drawing time.
_EDITOR_REDRAW = """(n) => {
  if (!window.drawing) {
    const draw = modelDiagram.draw;
    window.drawing = 0;
    modelDiagram.draw = (...args) => {
      const start = performance.now();
      const out = draw(...args);
      window.drawing = performance.now() - start;
      return out;
    };
  }
  const redraw = () => {
    const move = document.querySelector('.reading-selected button[data-field="right"]:not([disabled])')
      || document.querySelector('.reading-selected button[data-field="left"]');
    const start = performance.now();
    move.click();
    return [performance.now() - start, window.drawing];
  };
  for (let i = 0; i < 20; i++) redraw();
  const times = Array.from({ length: n }, redraw);
  const median = list => list.sort((a, b) => a - b)[Math.floor(list.length / 2)];
  const fifthFastest = list => list.sort((a, b) => a - b)[4];
  return { total: median(times.map(t => t[0])), drawing: median(times.map(t => t[1])),
    fastDrawing: fifthFastest(times.map(t => t[1])),
    fastEditor: fifthFastest(times.map(t => t[0] - t[1])) };
}"""


#: The largest share of the fifth fastest drawing that the fifth fastest work
#: of the editor can take. The share compares the work of the editor with the
#: drawing when no other process takes the CPU. On a loaded machine, the
#: system stops the page for about 4 ms in many redraws. The stop falls in the
#: drawing or in the work of the editor, so the median of each part can fall
#: on a stopped sample or on a sample that ran without a stop. A fast sample
#: of each part ran without a stop. The fifth fastest, not the fastest, skips
#: the rare drawing that runs faster than the others under CDP
#: `Emulation.setCPUThrottlingRate`. The share stays at 0.42 to 0.47 at full
#: speed. It stays at 0.43 to 0.48 with the CPU 4 or 6 times slower. It stays
#: at 0.24 to 0.51 with 12 to 20 processes that use the CPU on 8 cores. It
#: stays at 0.25 to 0.54 with 16 such processes and 2 other browser loops.
#: 0.75 is 1.39 times the largest share measured, 0.54. A slower editor makes
#: each sample slower, so the check fails on it at any load.
_EDITOR_SHARE_OF_DRAWING = 0.75


def test_a_redraw_of_the_editor_is_fast_and_keeps_memory_flat(browser):
    """A redraw of the editor on a reading of 24 elements keeps the drawing
    under 16 ms, keeps the fifth fastest work of the editor below
    `_EDITOR_SHARE_OF_DRAWING` of the fifth fastest drawing, and keeps the JS
    heap and the DOM flat over 1,500 redraws."""
    page, errors = _editor_page(browser, _large_reading())
    page.focus(_zone_at("Zone 2"))
    page.keyboard.press(" ")
    times = page.evaluate(_EDITOR_REDRAW, 201)
    session = page.context.new_cdp_session(page)
    session.send("Performance.enable")
    page.evaluate(_EDITOR_REDRAW, 300)
    heap_before, nodes_before = _heap(session)
    page.evaluate(_EDITOR_REDRAW, 1500)
    heap_after, nodes_after = _heap(session)
    page.close()

    timing = (
        f"median redraw {times['total']:.2f} ms, median drawing"
        f" {times['drawing']:.2f} ms; fifth fastest drawing"
        f" {times['fastDrawing']:.2f} ms, fifth fastest work of the editor"
        f" {times['fastEditor']:.2f} ms"
    )
    memory = (
        f"DOM nodes {nodes_before:.0f} -> {nodes_after:.0f}, "
        f"JS heap {heap_before / 1e6:.2f} -> {heap_after / 1e6:.2f} MB"
    )
    assert errors == []
    assert times["drawing"] < 16, timing
    limit = _EDITOR_SHARE_OF_DRAWING * times["fastDrawing"]
    assert times["fastEditor"] < limit, timing
    assert nodes_after <= nodes_before, memory
    assert heap_after < heap_before * 1.1, memory


def upload_to_files(page, name: str, text: str) -> None:
    """Choose a file on the Files page; the upload dialog opens on a pass."""
    page.click("#upload-file-button")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("file-menu", name))
    chosen.value.set_files(
        {"name": name, "mimeType": "text/plain", "buffer": text.encode()}
    )


def test_text_typed_while_the_example_loads_stays(page):
    page.goto("/")
    held: list = []
    page.route("**/example", lambda route: held.append(route))
    page.click("#load")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    page.fill("#description", "My own system.")
    with page.expect_response("**/example"):
        held[0].continue_()
    page.wait_for_timeout(200)
    assert page.input_value("#description") == "My own system."


def test_an_older_file_read_leaves_the_newer_file_in_the_dialog(page):
    page.goto("/files")
    page.evaluate(
        """() => {
          const read = textFile.read;
          let first = true;
          let open;
          window.releaseFirst = () => open();
          textFile.read = async (...args) => {
            if (!first) return read(...args);
            first = false;
            await new Promise((resolve) => { open = resolve; });
            const out = await read(...args);
            setTimeout(() => { window.firstDone = true; }, 0);
            return out;
          };
        }"""
    )
    upload_to_files(page, "older.txt", "old\n")
    page.wait_for_function("() => typeof window.releaseFirst === 'function'")
    upload_to_files(page, "newer.txt", "new\n")
    page.wait_for_selector("#upload-dialog[open]")
    page.evaluate("window.releaseFirst()")
    page.wait_for_function("() => window.firstDone")
    assert page.input_value("#upload-name") == "newer.txt"


def test_a_save_that_answers_after_a_new_pick_leaves_its_dialog(page):
    page.goto("/files")
    held: list = []
    page.route(
        "**/workspace/files",
        lambda route: (
            held.append(route)
            if route.request.method == "POST" and not held
            else route.fallback()
        ),
    )
    upload_to_files(page, "first.txt", "one\n")
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    page.keyboard.press("Escape")
    page.wait_for_selector("#upload-dialog:not([open])", state="attached")
    upload_to_files(page, "second.txt", "two\n")
    page.wait_for_selector("#upload-dialog[open]")
    with page.expect_response("**/workspace/files"):
        held[0].continue_()
    page.wait_for_selector("#files-notice:has-text('first.txt')")
    assert page.is_visible("#upload-dialog")
    assert page.input_value("#upload-name") == "second.txt"


def test_the_upload_button_of_files_offers_each_kind_of_file(page):
    """The upload button of the Files page opens a menu of each kind of
    file, and each kind opens the file chooser with only its own extensions,
    for one file. A service that reads no image offers no image item, and the
    menu has no item of Files itself. Escape closes the menu and gives the
    focus back to the button."""
    page.goto("/files")
    assert page.get_attribute("#upload-file-button", "aria-expanded") == "false"
    page.click("#upload-file-button")
    assert page.get_attribute("#upload-file-button", "aria-expanded") == "true"
    assert page.inner_text("#file-menu") == TEXT_ITEMS
    page.keyboard.press("Escape")
    assert page.is_hidden("#file-menu")
    assert page.evaluate("document.activeElement.id") == "upload-file-button"
    assert accepts_of(page, "#upload-file-button", "file-menu", "file-input") == {
        "text/plain": (".txt,.vtt,.srt", False),
        "text/vnd.mermaid": (".mmd,.mermaid", False),
    }


def menu_side(page, opener: str, menu: str) -> str:
    """Whether the open menu ``menu`` is above or below its button ``opener``."""
    button = page.locator(opener).bounding_box()
    box = page.locator(menu).bounding_box()
    return "above" if box["y"] + box["height"] <= button["y"] else "below"


def test_a_menu_opens_above_its_button_where_it_has_no_room_below(page):
    """A menu opens above its button where the window has no room for it below
    the button and more room above. Else it opens below. Each item of the open
    menu is inside the window."""
    page.set_viewport_size({"width": 1280, "height": 800})

    def placed(opener: str, menu: str) -> str:
        page.click(opener)
        for item in page.locator(f"{menu} [role=menuitem]").all():
            seen = item.bounding_box()
            assert 0 <= seen["y"] and seen["y"] + seen["height"] <= 800
        side = menu_side(page, opener, menu)
        page.keyboard.press("Escape")
        return side

    page.goto("/")
    assert placed("#upload", "#upload-menu") == "above"
    page.goto("/files")
    assert placed("#upload-file-button", "#file-menu") == "below"


def test_the_files_page_keeps_lists_and_deletes_a_file_as_text(page):
    """A name and a text that spell markup stay text (OWASP A03)."""
    page.goto("/files")
    assert page.get_attribute("#files-nav", "aria-current") == "page"
    # The page shows the empty text when its read of the files lands.
    page.wait_for_selector("#files-empty", state="visible")
    assert page.is_visible("#files-empty")
    hostile = '<img src=x onerror="window.ran=1">.txt'
    upload_to_files(page, hostile, "<script>window.ran=1</script> Ana: hi")
    page.wait_for_selector("#upload-dialog[open]")
    assert page.input_value("#upload-name") == hostile
    assert page.is_checked("input[name=upload-kind][value=transcript]")
    page.check("input[name=upload-kind][value=description]")
    page.click("#upload-save")
    page.wait_for_selector("#files-list tr")
    assert page.inner_text("#files-list td.name") == hostile
    assert page.inner_text("#files-list tr td:nth-child(2)") == "Description"
    assert page.locator("#files-list img").count() == 0
    assert page.evaluate("window.ran") is None
    assert "is in Files" in page.inner_text("#files-notice")

    upload_to_files(page, hostile, "again")
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    page.wait_for_selector("#upload-problem:not([hidden])")
    assert "You already have a file named" in page.inner_text("#upload-problem")
    page.click("#upload-cancel")

    upload_to_files(page, "notes.md", "text")
    assert "Files keeps only" in page.inner_text("#files-problem")

    page.click("#files-list button")
    dialog = confirmation(page)
    assert "keeps its own copy" in dialog.inner_text()
    dialog.get_by_role("button", name="Delete the file").click()
    page.wait_for_selector("#files-empty:not([hidden])")
    assert "keep their copy" in page.inner_text("#files-notice")


def test_a_files_answer_that_is_not_json_says_what_failed(page):
    page.goto("/files")
    page.route(
        "**/workspace/files",
        lambda route: (
            route.fulfill(status=502, body="Bad Gateway")
            if route.request.method == "POST"
            else route.fallback()
        ),
    )
    upload_to_files(page, "notes.txt", "Ana: hi")
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    page.wait_for_selector(
        "#upload-problem:has-text('The service could not keep the file.')"
    )


def test_the_files_page_filters_by_name_kind_and_format(page):
    page.goto("/files")
    for name, text in (
        ("network.mmd", "flowchart LR\n  a --> b\n"),
        ("call.vtt", "Ana: hi"),
    ):
        upload_to_files(page, name, text)
        page.wait_for_selector("#upload-dialog[open]")
        page.click("#upload-save")
        page.wait_for_selector(f"#files-list td.name >> text={name}")

    def names() -> list[str]:
        return page.locator("#files-list td.name").all_inner_texts()

    page.fill("#files-search", "NET")
    assert names() == ["network.mmd"]
    page.fill("#files-search", "")
    page.select_option("#files-kind", "transcript")
    assert names() == ["call.vtt"]
    page.select_option("#files-format", "text/vnd.mermaid")
    assert page.is_hidden("#files-table")
    assert page.inner_text("#files-empty") == "No files match your filters."
    page.select_option("#files-kind", "")
    assert names() == ["network.mmd"]


def _scrolls_in_its_box(page, box: str) -> bool:
    """Whether the table box ``box`` is narrower than its content."""
    return page.eval_on_selector(box, "box => box.scrollWidth > box.clientWidth")


def test_a_phone_scrolls_the_files_table_inside_its_box(page):
    """The table is wider than a phone, so it scrolls in its box, and the
    page stays at the width of the screen."""
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/files")
    name = "a-long-transcript-of-the-design-workshop-for-the-orders-service.txt"
    upload_to_files(page, name, "Ana: hi")
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    page.wait_for_selector("#files-list tr")
    assert _scrolls_in_its_box(page, ".files-table-wrap")
    assert _fits_the_screen(page)


def choose_from_files(page):
    """Tick the first file in the "Select from Files" dialog and select it."""
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open] #files-rows label")
    page.check("#files-rows input[type=checkbox]")
    page.click("#files-select")
    page.wait_for_selector("#chosen-files li")


#: The text of each upload item of a page that reads no image: the name,
#: and the hint below it.
TEXT_ITEMS = "Transcript\n.txt, .vtt or .srt\nMermaid diagram\n.mmd or .mermaid"
#: The text of the image item.
IMAGE_ITEM = "Diagram image\nPNG, JPEG, WebP, GIF or BMP"
#: The text of the item that opens the files of Files.
FILES_ITEM = "Select from Files\nYour saved files"


def chooser_of(page, opener: str, item: str):
    """Open the menu of ``opener``, choose ``item``, and give the file
    chooser that it opens."""
    page.click(opener)
    with page.expect_file_chooser() as chosen:
        page.click(item)
    return chosen.value


def accepts_of(
    page, opener: str, menu: str, input_id: str
) -> dict[str, tuple[str, bool]]:
    """The ``accept`` list of the file input ``input_id``, and whether it
    takes more than one file, after each item of the menu ``menu`` opens it."""
    found = {}
    for item in page.locator(f"#{menu} [data-format]").all():
        name = item.get_attribute("data-format")
        chooser = chooser_of(page, opener, f'#{menu} [data-format="{name}"]')
        found[name] = (
            page.get_attribute(f"#{input_id}", "accept"),
            chooser.is_multiple(),
        )
    return found


def test_the_plus_button_offers_each_kind_of_file_and_a_choice_from_files(page):
    """The menu names each kind of file with its extensions, and Select from
    Files below a line. Each kind opens the file chooser with only its own
    extensions, for one or more files. A service that reads no image offers
    no image item. The arrow keys move between the items, and Escape closes
    the menu and gives the focus back to the + button."""
    page.goto("/")
    assert page.get_attribute("#upload", "aria-expanded") == "false"
    page.click("#upload")
    assert page.get_attribute("#upload", "aria-expanded") == "true"
    assert page.inner_text("#upload-menu") == f"{TEXT_ITEMS}\n{FILES_ITEM}"
    assert page.locator("#upload-menu [role=separator]").count() == 1
    assert page.evaluate("document.activeElement.dataset.format") == "text/plain"
    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement.dataset.format") == "text/vnd.mermaid"
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    assert page.evaluate("document.activeElement.id") == "upload-files"
    page.keyboard.press("Escape")
    assert page.is_hidden("#upload-menu")
    assert page.evaluate("document.activeElement.id") == "upload"
    assert accepts_of(page, "#upload", "upload-menu", "upload-file") == {
        "text/plain": (".txt,.vtt,.srt", True),
        "text/vnd.mermaid": (".mmd,.mermaid", True),
    }
    upload_from_computer(page, "call.vtt", b"Ana: hi")
    page.wait_for_selector("#transcript-note:not([hidden])")
    assert page.inner_text("#transcript-name") == "call.vtt"
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open]")
    assert "Files is empty." in page.inner_text("#files-rows")
    page.click("#files-cancel")
    assert page.is_hidden("#chosen-files")
    page.route("**/workspace/files", lambda route: route.abort())
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open]")
    assert page.inner_text("#files-rows") == (
        "Your files did not load. Close this and open it again to retry."
    )


def test_a_chosen_file_goes_into_the_analysis_and_shows_when_it_opens_again(page):
    diagram = "flowchart LR\n    user[Customer] -->|HTTPS| app(Web App)\n"
    page.goto("/files")
    upload_to_files(page, "network.mmd", diagram)
    page.wait_for_selector("#upload-dialog[open]")
    assert page.is_hidden("#upload-kinds")
    assert "always a diagram" in page.inner_text("#upload-fixed-kind")
    page.click("#upload-save")
    page.wait_for_selector("#files-list tr")
    file_id = page.evaluate("fetch('/workspace/files').then((r) => r.json())")[0]["id"]

    page.goto("/")
    choose_from_files(page)
    assert page.inner_text("#chosen-files").startswith("File: network.mmd · Diagram")
    assert "Up to 102,3" in page.inner_text("#description-remaining")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    page.fill("#analysis-name", "Files analysis")
    with page.expect_response("**/analyze") as answered:
        page.click("#go")
    request = answered.value.request
    assert request.post_data_json["owner_files"] == [file_id]
    assert request.post_data_json["sources"] == []
    run = answered.value.json()["run"]
    page.wait_for_selector("#asked", state="visible")

    page.goto(f"/?run={run}")
    page.wait_for_selector("#asked", state="visible")
    page.click("#description-nav")
    page.wait_for_selector("#files-used", state="visible")
    assert page.inner_text("#files-used-list") == "network.mmd (diagram)"
    assert page.is_hidden("#chosen-files")


def test_files_used_writes_each_reading_label_as_text(page):
    """ "Files used" writes the label of a reading and its note as text, so a
    label that holds markup runs no script."""
    from tests.test_webapp import posted

    run = page.evaluate(
        """async (body) => (await (await fetch("/analyze", {method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body)})).json()).run""",
        posted("A web app talks to a database.") | {"questions": True},
    )
    hostile = '<img src=x onerror="window.ran=1">Whiteboard'

    def with_a_reading(route):
        response = route.fetch()
        reopened = response.json()
        reopened["files_used"] = [{"label": hostile, "note": "Read from an image"}]
        route.fulfill(response=response, json=reopened)

    page.route(f"**/workspace/runs/{run}", with_a_reading)
    page.goto(f"/?run={run}")
    page.wait_for_selector("#asked", state="visible")
    page.click("#description-nav")
    page.wait_for_selector("#files-used", state="visible")
    assert page.inner_text("#files-used-list") == f"{hostile} (Read from an image)"
    assert page.locator("#files-used-list img").count() == 0
    assert page.evaluate("window.ran") is None


def test_a_file_deleted_before_the_submission_shows_as_missing(page):
    page.goto("/files")
    upload_to_files(page, "call.vtt", "Ana: hi")
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    page.wait_for_selector("#files-list tr")
    page.goto("/")
    choose_from_files(page)
    file_id = page.evaluate("fetch('/workspace/files').then((r) => r.json())")[0]["id"]
    page.evaluate(f"fetch('/workspace/files/{file_id}', {{method: 'DELETE'}})")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    page.fill("#analysis-name", "Gone file")
    page.click("#go")
    page.wait_for_selector("#problem:not([hidden])")
    assert "no longer in Files" in page.inner_text("#problem")
    page.wait_for_selector("#chosen-files li >> text=Missing")


# ---- Controls (#2157) ------------------------------------------------------

#: A Control name that spells markup and script. The page shows it as text.
HOSTILE_CONTROL = '<img src=x onerror="window.ran=1">SSO <b>(Okta)</b>'


def new_control(page, name: str, *, scope=("store", "Orders DB")) -> None:
    """Open the editor and fill the name and what the Control protects."""
    page.click("#new-control")
    page.fill("#control-name", name)
    kind, scope_name = scope
    page.select_option("#scope-type", kind)
    if scope_name:
        page.fill("#scope-name", scope_name)


def tick(page, statement: str, how: str = "") -> None:
    """Tick a statement of "What it does", and write how where it asks."""
    page.get_by_label(statement, exact=True).check()
    if how:
        page.fill(f"#statements input[aria-label='How: {statement}']", how)


def add_row(page, framework: str, unit: str) -> None:
    """Find ``unit`` in the unit tree of ``framework``, and add it."""
    page.select_option("#row-framework", framework)
    page.fill("#unit-find", unit)
    page.click(f"[id='unit-add-{framework}-{unit}']")


def save_control(page) -> None:
    """Save the editor, and wait until the list shows the saved name. A
    notice from an earlier save is already shown, so the notice alone does
    not say that the list has reloaded."""
    # The save, not the list read that the page may still have in flight.
    with page.expect_response(
        lambda response: (
            "/workspace/controls" in response.url and response.request.method != "GET"
        )
    ) as answered:
        page.click("#save-control")
    assert answered.value.ok, answered.value.text()
    name = answered.value.json()["name"]
    page.wait_for_function(
        """name => [...document.querySelectorAll('#controls-list td.name-cell a')]
          .some((link) => link.textContent === name)""",
        arg=name,
    )


def test_the_controls_page_refuses_an_alias_or_a_row_over_its_count(page):
    from katra.controls import (
        ALIASES_FULL,
        MAX_CONTROL_ALIASES,
        MAX_CONTROL_ROWS,
        ROWS_FULL,
    )

    page.goto("/controls")
    new_control(page, "SSO")
    for number in range(MAX_CONTROL_ALIASES + 1):
        page.fill("#alias-input", f"alias {number}")
        page.press("#alias-input", "Enter")
    aliases = page.locator(".aliases .tag").count()
    alias_refusal = page.inner_text("#editor-problem")
    from katra.frameworks import PACKAGES

    for unit in PACKAGES["asvs"].units[: MAX_CONTROL_ROWS + 1]:
        add_row(page, "asvs", unit.id)
    rows = page.locator("#rows-list li").count()
    row_refusal = page.inner_text("#editor-problem")
    assert (aliases, alias_refusal) == (MAX_CONTROL_ALIASES, ALIASES_FULL)
    assert (rows, row_refusal) == (MAX_CONTROL_ROWS, ROWS_FULL)


def _two_kept_controls(page) -> None:
    """Keep the Controls A and B, and show them on the Controls page."""
    page.goto("/controls")
    for name in "AB":
        keep_control(page, name, {"type": "application"})
    page.reload()
    page.wait_for_selector("#controls-list tr")


def test_a_save_locks_the_editor_and_lands_on_its_own_draft(page):
    _two_kept_controls(page)
    held: list = []
    page.route(
        "**/workspace/controls/*",
        lambda route: (
            held.append(route) if route.request.method == "PUT" else route.fallback()
        ),
    )
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    page.click("#save-control")
    page.wait_for_function("document.querySelector('fieldset.editor').disabled")
    assert page.inner_text("#editor-status") == "Saving “A2”…"
    assert page.is_disabled('button[aria-label="Edit B"]')
    assert page.is_disabled("#new-control")
    page.locator("#controls-list td.name-cell a", has_text="B").click(force=True)
    assert page.input_value("#control-name") == "A2"
    with page.expect_response("**/workspace/controls/*"):
        held[0].fallback()
    page.wait_for_selector("#controls-notice:has-text('“A2” is saved.')")
    assert page.is_enabled('button[aria-label="Edit B"]')


def test_a_refused_save_unlocks_the_editor_and_keeps_the_draft(page):
    _two_kept_controls(page)
    page.route(
        "**/workspace/controls/*",
        lambda route: (
            route.fulfill(
                status=409, json={"message": "Another tab changed this Control."}
            )
            if route.request.method == "PUT"
            else route.fallback()
        ),
    )
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    page.click("#save-control")
    page.wait_for_selector("#editor-problem:has-text('Another tab changed')")
    assert page.input_value("#control-name") == "A2"
    assert page.is_enabled("#save-control")
    assert page.is_enabled('button[aria-label="Edit B"]')


def test_a_delete_during_a_save_leaves_the_table_usable(page):
    _two_kept_controls(page)
    held: list = []
    page.route("**/workspace/controls/*", lambda route: held.append(route))
    page.click('button[aria-label="Edit A"]')
    page.click('button[aria-label="Delete A"]')
    confirmation(page).locator("button.danger").click()
    page.click("#save-control")
    page.wait_for_function("document.querySelector('fieldset.editor').disabled")
    deleting, saving = sorted(held, key=lambda route: route.request.method)
    deleting.continue_()
    page.wait_for_selector("#controls-notice:has-text('is deleted')")
    with page.expect_response("**/workspace/controls/*"):
        saving.continue_()
    page.wait_for_selector('button[aria-label="Edit B"]:enabled')
    page.wait_for_selector("#new-control:enabled")


def test_a_new_editor_shows_no_old_refusal(page):
    _two_kept_controls(page)
    page.route(
        "**/workspace/controls/*",
        lambda route: (
            route.fulfill(status=409, json={"message": "Another tab changed it."})
            if route.request.method == "PUT"
            else route.fallback()
        ),
    )
    page.click('button[aria-label="Edit A"]')
    page.click("#save-control")
    page.wait_for_selector("#editor-problem:has-text('Another tab changed it.')")
    page.click('button[aria-label="Edit B"]')
    assert page.is_hidden("#editor-problem")


def changed(page) -> bool:
    """Whether the page asks before the owner leaves: the draft has changes."""
    return page.evaluate(
        """() => { const event = new Event('beforeunload', { cancelable: true });
          window.dispatchEvent(event); return event.defaultPrevented; }"""
    )


def test_a_save_answer_that_is_not_json_says_the_service_could_not_save(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.route(
        "**/workspace/controls/*",
        lambda route: (
            route.fulfill(status=502, body="Bad Gateway")
            if route.request.method == "PUT"
            else route.fallback()
        ),
    )
    page.fill("#control-name", "A at rest")
    page.click("#save-control")
    page.wait_for_selector(
        "#editor-problem:has-text('The service could not save the Control.')"
    )


def test_a_delete_answer_that_is_not_json_says_the_service_could_not_delete(page):
    _two_kept_controls(page)
    page.route(
        "**/workspace/controls/*",
        lambda route: route.fulfill(status=502, body="Bad Gateway"),
    )
    page.click('button[aria-label="Delete A"]')
    confirmation(page).locator("button.danger").click()
    page.wait_for_selector(
        "#controls-problem:has-text('The service could not delete the Control.')"
    )


def _save_elsewhere(page, control: str, **changed) -> None:
    """Save the Control named ``control`` as another tab would, with
    ``changed``."""
    answered = page.evaluate(
        """async ([name, changed]) => {
          const [control] = (await (await fetch('/workspace/controls')).json())
            .filter((one) => one.name === name);
          const scope = control.scope.type === 'application'
            ? { type: 'application' } : control.scope;
          const body = { name: control.name, scope, facts: control.facts,
            rows: control.rows, updated_at: control.updated_at, ...changed };
          const sent = await fetch('/workspace/controls/' + control.id, {
            method: 'PUT', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body) });
          return sent.status;
        }""",
        [control, changed],
    )
    assert answered == 200


def test_a_stale_save_shows_what_changed_and_keeps_the_draft(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A mine")
    _save_elsewhere(page, "A", name="A theirs")
    with page.expect_response("**/workspace/controls/*"):
        page.click("#save-control")
    page.wait_for_selector("#stale-note")
    assert page.locator("#stale-fields li").all_inner_texts() == ["Name: A theirs"]
    assert page.input_value("#control-name") == "A mine"
    assert page.inner_text("#editor-problem") == (
        "This Control changed in another tab or window after you opened it."
    )
    assert page.get_attribute("#stale-note", "role") is None
    page.wait_for_selector("#controls-list td.name-cell a:text-is('A theirs')")


def test_keep_my_changes_replaces_the_saved_version(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A mine")
    _save_elsewhere(page, "A", name="A theirs")
    page.click("#save-control")
    page.click("#stale-keep")
    assert page.locator("#stale-note").count() == 0
    assert page.evaluate("document.activeElement.id") == "save-control"
    save_control(page)
    names = page.locator("#controls-list td.name-cell a").all_inner_texts()
    assert sorted(names) == ["A mine", "B"]


def test_open_the_saved_version_drops_the_draft(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A mine")
    _save_elsewhere(page, "A", name="A theirs")
    page.click("#save-control")
    page.click("#stale-open")
    assert page.input_value("#control-name") == "A theirs"
    assert page.locator("#stale-note").count() == 0
    assert not changed(page)


def test_a_second_stale_save_lists_only_what_changed_since_keep(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A mine")
    _save_elsewhere(page, "A", name="A theirs")
    page.click("#save-control")
    page.click("#stale-keep")
    tampering = {"framework": "stride", "unit": "tampering", "version": "1.0"}
    _save_elsewhere(page, "A theirs", rows=[tampering])
    page.click("#save-control")
    page.wait_for_selector("#stale-note")
    assert page.locator("#stale-fields li").all_inner_texts() == [
        f"Rows: {DISPLAY_NAMES['stride']} tampering"
    ]


def _fits_the_screen(page) -> bool:
    return page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


def test_a_narrow_screen_shows_each_row_without_a_side_scroll(page):
    page.set_viewport_size({"width": 390, "height": 844})
    _two_kept_controls(page)
    assert _fits_the_screen(page)
    wrap = page.evaluate(
        """() => { const box = document.querySelector('.controls-table-wrap');
          return box.scrollWidth <= box.clientWidth; }"""
    )
    assert wrap
    for name in ("A", "B"):
        for action in ("Edit", "Delete"):
            box = page.locator(f'button[aria-label="{action} {name}"]').bounding_box()
            assert box["x"] + box["width"] <= 390
    row = page.locator("#controls-list tr", has=page.locator("a:text-is('A')"))
    assert "The whole application" in row.inner_text()
    assert row.locator("td.wide-only").first.is_hidden()
    assert page.is_visible("th[data-sort='updated'] button")
    page.click("summary[aria-label='Details of A']")
    assert (
        f"{PACKAGES['stride'].display_name} spoofing"
        in row.locator(".row-more dl").inner_text()
    )
    row.locator("input[type=checkbox]").check()
    assert row.locator(".row-more").get_attribute("open") == ""
    page.click('button[aria-label="Edit A"]')
    assert _fits_the_screen(page)


def test_a_screen_narrower_than_the_controls_table_scrolls_it_inside_its_box(page):
    """At 700 px the wide columns show and the table is wider than its box,
    so it scrolls in its box, and the page stays at the width of the screen."""
    page.set_viewport_size({"width": 700, "height": 844})
    _two_kept_controls(page)
    assert _scrolls_in_its_box(page, ".controls-table-wrap")
    assert _fits_the_screen(page)


def test_a_narrow_screen_names_each_row_as_the_wide_chip_does(page):
    """The details of a Control name each row with its title, and say "None"
    for a Control with no row."""
    page.set_viewport_size({"width": 390, "height": 844})
    _two_kept_controls(page)
    key = ["", "encryption_at_rest", "", "", "", ""]
    store = {"type": "store", "name": "Orders DB"}
    keep_control(page, "F", store, facts=[{"key": key, "value": "AES-256"}], rows=[])
    encoding = {"framework": "asvs", "unit": "V1", "version": "5.0.0"}
    keep_control(page, "V", {"type": "application"}, rows=[encoding])
    page.reload()
    page.wait_for_selector("#controls-list tr")

    def covers(name: str) -> str:
        row = page.locator(
            "#controls-list tr", has=page.locator(f"a:text-is('{name}')")
        )
        page.click(f"summary[aria-label='Details of {name}']")
        return row.locator(".row-more dd").first.inner_text()

    assert covers("F") == "None"
    assert (
        covers("V") == f"{PACKAGES['asvs'].display_name} V1 · Encoding and Sanitization"
    )


def test_a_stale_save_names_the_scope_in_the_words_of_the_service(page):
    page.goto("/controls")
    store = {"type": "store", "name": "Orders DB"}
    keep_control(page, "S", store)
    page.reload()
    page.wait_for_selector("#controls-list tr")
    page.click('button[aria-label="Edit S"]')
    page.fill("#control-name", "S mine")
    _save_elsewhere(page, "S", scope=store | {"aliases": ["orders"]})
    page.click("#save-control")
    page.wait_for_selector("#stale-note")
    assert page.locator("#stale-fields li").all_inner_texts() == [
        "What it protects: The data store “Orders DB” (aliases: orders)"
    ]


def test_a_wide_screen_shows_the_columns_and_no_details(page):
    page.set_viewport_size({"width": 1280, "height": 800})
    _two_kept_controls(page)
    assert page.locator("#controls-list .row-more").first.is_hidden()
    assert page.locator("#controls-list td.wide-only").first.is_visible()


def test_the_controls_page_names_each_framework_by_its_display_name(page):
    """The rows, the filter and the framework choice of the editor show the
    display name, and the search and the filter read both names."""
    page.goto("/controls")
    spoofing = {"framework": "stride", "unit": "spoofing", "version": "1.0"}
    encoding = {"framework": "asvs", "unit": "V1", "version": "5.0.0"}
    keep_control(page, "Both", {"type": "application"}, rows=[spoofing, encoding])
    keep_control(page, "Stride", {"type": "application"}, rows=[spoofing])
    page.reload()
    page.wait_for_selector("#controls-list tr")
    filter_names = page.locator("#controls-framework option").all_inner_texts()
    assert sorted(filter_names[1:]) == sorted(DISPLAY_NAMES.values())
    both = page.locator("#controls-list tr", has=page.locator("a:text-is('Both')"))
    chips = both.locator("td.wide-only .chip").all_inner_texts()
    assert chips == [
        f"{DISPLAY_NAMES[row['framework']]} {row['unit']}"
        for row in (spoofing, encoding)
    ]
    assert registry_labels(page.inner_text("body")) == []
    names = ("Both", "Stride")

    def listed() -> list[str]:
        return [
            name
            for name in names
            if page.locator(f"#controls-list a:text-is('{name}')").count()
        ]

    for text in ("asvs", DISPLAY_NAMES["asvs"]):
        page.fill("#controls-search", text)
        assert listed() == ["Both"], text
    page.fill("#controls-search", "")
    page.select_option("#controls-framework", "asvs")
    assert listed() == ["Both"]
    page.select_option("#controls-framework", "stride")
    assert listed() == ["Both", "Stride"]
    page.select_option("#controls-framework", "")
    new_control(page, "Rows")
    choices = page.locator("#row-framework option").all_inner_texts()
    assert sorted(choice.rsplit(" ", 1)[0] for choice in choices) == sorted(
        DISPLAY_NAMES.values()
    )
    assert registry_labels(page.inner_text("body")) == []


def test_the_editor_keeps_its_picks_and_focus_across_a_redraw(page):
    page.goto("/controls")
    new_control(page, "Rows")
    page.select_option("#row-framework", "asvs")
    page.fill("#unit-find", "V11.2")
    page.focus("[id='unit-add-asvs-V11.2']")
    page.keyboard.press("Enter")
    assert page.input_value("#row-framework") == "asvs"
    assert page.input_value("#unit-find") == "V11.2"
    # Focus moves to the next unit that shows.
    assert page.evaluate("document.activeElement.id") == "unit-add-asvs-V11.2.1"
    page.keyboard.press("Enter")
    rows = page.locator("#rows-list li").all_inner_texts()
    asvs = PACKAGES["asvs"].display_name
    assert [row.split(" · ")[0] for row in rows] == [f"{asvs} V11.2", f"{asvs} V11.2.1"]
    page.fill("#alias-input", "half typed")
    tick(page, "Encrypts its data at rest.", "AES-256")
    assert page.input_value("#alias-input") == "half typed"


def test_the_unit_tree_opens_by_chapter_and_finds_by_words(page):
    from katra.frameworks import PACKAGES

    page.goto("/controls")
    new_control(page, "Rows")
    page.select_option("#row-framework", "asvs")
    chapters = [unit for unit in PACKAGES["asvs"].units if unit.grain == "chapter"]
    tree = page.locator("#unit-tree > li")
    assert tree.count() == len(chapters)
    assert page.locator("[id='unit-add-asvs-V11.2']").count() == 0
    page.click("[id='unit-open-asvs-V11']")
    assert page.get_attribute("[id='unit-open-asvs-V11']", "aria-expanded") == "true"
    assert page.locator("[id='unit-add-asvs-V11.2']").count() == 1
    label = PACKAGES["asvs"].record.text_of_unit("V11.2.1")
    page.fill("#unit-find", label.split()[0] + " " + label.split()[-1])
    assert "match" in page.inner_text("#unit-count")
    shown = page.locator("#unit-tree").inner_text()
    assert f"V11.2.1 · {label}" in shown
    page.fill("#unit-find", "no unit has this zz")
    assert page.inner_text("#unit-count") == "No unit matches."


def test_a_search_opens_its_lines_and_keeps_one_count_line(page):
    page.goto("/controls")
    new_control(page, "Rows")
    page.select_option("#row-framework", "asvs")
    toggle = page.locator("[id='unit-open-asvs-V11']")
    assert toggle.locator("span[aria-hidden='true']").inner_text().strip() == "▸"
    page.evaluate("document.querySelector('#unit-count').dataset.mark = 'kept'")
    page.fill("#unit-find", "V11")
    assert page.locator("[id^='unit-open-asvs-']").count() == 0
    page.fill("#unit-find", "V11.2")
    assert page.get_attribute("#unit-count", "data-mark") == "kept"
    assert page.get_attribute("#unit-count", "role") == "status"
    page.fill("#unit-find", "")
    assert page.inner_text("#unit-count") == ""
    assert toggle.get_attribute("aria-expanded") == "false"


def test_a_unit_already_a_row_cannot_be_added_again(page):
    page.goto("/controls")
    new_control(page, "Rows")
    add_row(page, "stride", "spoofing")
    assert page.locator("[id='unit-add-stride-spoofing']").count() == 0
    line = page.locator("#unit-tree li", has_text="spoofing")
    assert line.inner_text().endswith("Added")
    page.fill("#unit-find", "")
    assert page.locator("#unit-tree > li").count() == 6


def test_removing_a_row_moves_focus_to_its_neighbour(page):
    page.goto("/controls")
    new_control(page, "Rows")
    add_row(page, "stride", "spoofing")
    add_row(page, "stride", "tampering")
    page.click("#row-remove-0")
    assert page.evaluate("document.activeElement.id") == "row-remove-0"
    page.click("#row-remove-0")
    assert page.evaluate("document.activeElement.id") == "row-framework"


def test_a_table_filter_leaves_the_editor_as_it_is(page):
    page.goto("/controls")
    new_control(page, "Rows")
    page.evaluate("document.querySelector('fieldset.editor').dataset.mark = 'kept'")
    page.fill("#controls-search", "nothing")
    page.fill("#controls-search", "")
    assert page.get_attribute("fieldset.editor", "data-mark") == "kept"


def test_a_row_tick_keeps_its_focus(page):
    _two_kept_controls(page)
    page.focus('input[aria-label="Select A"]')
    page.keyboard.press("Space")
    assert page.is_checked('input[aria-label="Select A"]')
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == (
        "Select A"
    )


def test_cancel_moves_focus_to_the_edit_button(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.focus("#cancel-control")
    page.keyboard.press("Enter")
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == (
        "Edit A"
    )


def test_a_delete_moves_focus_to_the_next_row(page):
    _two_kept_controls(page)
    first = page.locator("#controls-list td.name-cell a").first.inner_text()
    second = page.locator("#controls-list td.name-cell a").nth(1).inner_text()
    page.focus(f'button[aria-label="Delete {first}"]')
    page.keyboard.press("Enter")
    confirmation(page).locator("button.danger").click()
    page.wait_for_selector("#controls-notice:has-text('is deleted')")
    page.wait_for_function(
        "name => document.activeElement?.getAttribute('aria-label') === 'Select ' + name",
        arg=second,
    )


def test_a_saved_control_takes_focus_on_its_edit_button(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    page.focus("#save-control")
    page.keyboard.press("Enter")
    page.wait_for_selector("#controls-notice:has-text('“A2” is saved.')")
    page.wait_for_function(
        "() => document.activeElement?.getAttribute('aria-label') === 'Edit A2'"
    )


def test_a_delete_with_new_control_off_moves_focus_to_search(page):
    page.goto("/controls")
    keep_control(page, "Only", {"type": "application"})
    page.reload()
    page.wait_for_selector("#controls-list tr")
    page.click("#new-control")
    assert page.is_disabled("#new-control")
    page.focus('button[aria-label="Delete Only"]')
    page.keyboard.press("Enter")
    confirmation(page).locator("button.danger").click()
    page.wait_for_selector("#controls-notice:has-text('is deleted')")
    page.wait_for_function("() => document.activeElement?.id === 'controls-search'")


def test_focus_moved_during_a_save_stays(page):
    _two_kept_controls(page)
    held = _hold(page, "**/workspace/controls/*")
    page.click('button[aria-label="Edit A"]')
    page.focus("#save-control")
    page.keyboard.press("Enter")
    _wait_for(page, held)
    page.focus("#controls-search")
    with page.expect_response("**/workspace/controls/*"):
        held[0].continue_()
    page.wait_for_selector("#controls-notice:has-text('is saved')")
    page.wait_for_selector('button[aria-label="Edit A"]:enabled')
    assert page.evaluate("document.activeElement.id") == "controls-search"


def test_focus_moved_during_a_delete_stays(page):
    _two_kept_controls(page)
    held = _hold(page, "**/workspace/controls/*")
    page.focus('button[aria-label="Delete A"]')
    page.keyboard.press("Enter")
    confirmation(page).locator("button.danger").click()
    _wait_for(page, held)
    page.focus("#controls-search")
    with page.expect_response("**/workspace/controls/*"):
        held[0].continue_()
    page.wait_for_selector("#controls-notice:has-text('is deleted')")
    page.wait_for_function(
        "() => document.querySelectorAll('#controls-list tr').length === 1"
    )
    assert page.evaluate("document.activeElement.id") == "controls-search"


def test_each_focusable_control_on_the_controls_page_has_an_id(page):
    """The page keeps focus across a redraw by element ID, so a focusable
    element with no ID loses focus when its box draws again."""
    _two_kept_controls(page)
    # Every part of the editor that holds a focusable element: a named scope
    # with an alias, a fact with its "how" field and a row.
    new_control(page, "Every part")
    page.fill("#alias-input", "orders")
    page.press("#alias-input", "Enter")
    tick(page, "Encrypts its data at rest.", "AES-256")
    add_row(page, "stride", "spoofing")
    ids = page.evaluate("[...document.querySelectorAll('[id]')].map((node) => node.id)")
    assert len(ids) == len(set(ids)), "an ID occurs twice"
    missing = page.evaluate(
        """() => [...document.querySelectorAll('#editor, #controls-list')]
          .flatMap((box) => [...box.querySelectorAll(
            'a[href], button, input, select, textarea, summary')])
          .filter((node) => !node.id)
          .map((node) => node.outerHTML.slice(0, 80))"""
    )
    assert missing == []


def test_another_control_opens_at_once_when_the_draft_has_no_change(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.click('button[aria-label="Edit B"]')
    assert page.is_hidden("#leave-dialog")
    assert page.input_value("#control-name") == "B"


def test_stay_keeps_the_changed_draft(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    page.click('button[aria-label="Edit B"]')
    assert page.inner_text("#leave-question") == (
        "“A2” has changes you have not saved."
    )
    assert page.inner_text("#leave-save") == "Save and open “B”"
    page.click("#leave-stay")
    assert page.is_hidden("#leave-dialog")
    assert page.input_value("#control-name") == "A2"


def test_discard_opens_the_other_control(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    page.click("#new-control")
    assert page.inner_text("#leave-save") == "Save and open a new Control"
    page.click("#leave-discard")
    assert page.input_value("#control-name") == ""
    assert page.locator("#controls-list td.name-cell a").all_inner_texts() == [
        "B",
        "A",
    ]


def test_save_and_open_saves_then_opens_the_other_control(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    page.click('button[aria-label="Edit B"]')
    with page.expect_response("**/workspace/controls/*"):
        page.click("#leave-save")
    page.wait_for_function(
        "() => document.querySelector('#control-name')?.value === 'B'"
    )
    assert page.inner_text("#controls-notice") == "“A2” is saved."


def test_a_refused_save_and_open_keeps_the_draft(page):
    _two_kept_controls(page)
    page.route(
        "**/workspace/controls/*",
        lambda route: (
            route.fulfill(status=409, json={"message": "Changed elsewhere."})
            if route.request.method == "PUT"
            else route.fallback()
        ),
    )
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    page.click('button[aria-label="Edit B"]')
    page.click("#leave-save")
    page.wait_for_selector("#editor-problem:has-text('Changed elsewhere.')")
    assert page.input_value("#control-name") == "A2"


def test_a_scope_change_lists_what_it_removed_and_undo_restores_it(page):
    page.goto("/controls")
    new_control(page, "Orders DB encryption")
    page.fill("#alias-input", "orders")
    page.press("#alias-input", "Enter")
    tick(page, "Encrypts its data at rest.", "AES-256")
    page.select_option("#scope-type", "application")
    assert page.inner_text("#scope-removed").splitlines()[:3] == [
        "This change removed what does not fit the new choice:",
        "its name “Orders DB” and 1 alias",
        "1 fact: “Encrypts its data at rest: AES-256”",
    ]
    page.click("#scope-undo")
    assert page.input_value("#scope-type") == "store"
    assert page.input_value("#scope-name") == "Orders DB"
    assert page.locator(".aliases .tag").all_inner_texts() == ["orders\n×"]
    assert (
        page.input_value(
            "#statements input[aria-label='How: Encrypts its data at rest.']"
        )
        == "AES-256"
    )
    assert page.locator("#scope-removed").count() == 0
    assert page.evaluate("document.activeElement.id") == "scope-type"


def test_a_scope_change_that_removes_nothing_shows_no_notice(page):
    page.goto("/controls")
    new_control(page, "Empty", scope=("store", ""))
    page.select_option("#scope-type", "application")
    assert page.locator("#scope-removed").count() == 0


def test_an_edit_of_the_scope_after_a_scope_change_ends_its_undo(page):
    page.goto("/controls")
    new_control(page, "Orders DB encryption")
    page.select_option("#scope-type", "process")
    assert page.locator("#scope-removed").count() == 1
    page.fill("#scope-name", "Worker")
    assert page.locator("#scope-removed").count() == 0


def test_an_alias_after_a_scope_change_ends_its_undo(page):
    page.goto("/controls")
    new_control(page, "Orders DB encryption")
    page.select_option("#scope-type", "process")
    page.fill("#alias-input", "worker")
    page.press("#alias-input", "Enter")
    assert page.locator("#scope-removed").count() == 0


def test_other_edits_keep_the_undo(page):
    page.goto("/controls")
    new_control(page, "Orders DB encryption")
    page.select_option("#scope-type", "application")
    page.fill("#control-name", "Edge TLS")
    add_row(page, "stride", "spoofing")
    page.click("#scope-undo")
    assert page.input_value("#scope-name") == "Orders DB"
    assert page.input_value("#control-name") == "Edge TLS"


def test_a_scope_change_that_removes_nothing_keeps_the_undo(page):
    page.goto("/controls")
    new_control(page, "Orders DB encryption")
    page.select_option("#scope-type", "boundary")
    page.select_option("#scope-type", "store")
    page.click("#scope-undo")
    assert page.input_value("#scope-name") == "Orders DB"


def test_the_leave_question_names_a_control_with_no_name(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "")
    page.click('button[aria-label="Edit B"]')
    assert page.inner_text("#leave-question") == (
        "This Control has changes you have not saved."
    )


def test_save_and_open_keeps_a_draft_opened_during_the_reload(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    page.click('button[aria-label="Edit B"]')
    held = _hold(page, "**/workspace/controls")
    with page.expect_response("**/workspace/controls/*"):
        page.click("#leave-save")
    _wait_for(page, held)
    page.click("#new-control")
    page.fill("#control-name", "Mine")
    with page.expect_response("**/workspace/controls"):
        held[0].continue_()
    page.wait_for_selector("#controls-list td.name-cell a:text-is('A2')")
    assert page.input_value("#control-name") == "Mine"


def test_a_new_control_starts_with_what_it_protects(page):
    page.goto("/controls")
    page.click("#new-control")
    assert page.input_value("#scope-type") == ""
    steps = page.locator(".editor .card-step").all_inner_texts()
    assert steps == ["1 of 3", "2 of 3", "3 of 3 · optional"]
    does = page.locator(".q-card:has(h3:text-is('What it does'))")
    assert does.inner_text().endswith(
        "Choose what it protects to see the protections it can state."
    )
    assert page.locator("#scope-name").count() == 0
    page.fill("#control-name", "Edge")
    page.click("#save-control")
    assert page.inner_text("#editor-problem") == "Choose what the Control protects."
    assert page.evaluate("document.activeElement.id") == "scope-type"
    page.select_option("#scope-type", "application")
    assert "3 of 3 · required" in page.locator(".editor .card-step").all_inner_texts()
    assert "Add at least one unit." in page.inner_text(
        ".q-card:has(h3:text-is('What it covers'))"
    )
    assert does.inner_text().endswith("It works through the units it covers.")
    page.select_option("#scope-type", "store")
    covers = page.locator(".q-card:has(h3:text-is('What it covers'))")
    assert "3 of 3 · required" in page.locator(".editor .card-step").all_inner_texts()
    assert "Tick a protection above, or add at least one unit." in covers.inner_text()
    tick(page, "Encrypts its data at rest.", "AES-256")
    assert "3 of 3 · optional" in page.locator(".editor .card-step").all_inner_texts()
    assert "Tick a protection above" not in covers.inner_text()
    assert page.locator("#scope-name").count() == 1


def test_an_existing_control_lists_no_placeholder(page):
    _two_kept_controls(page)
    page.click('button[aria-label="Edit A"]')
    assert page.input_value("#scope-type") == "application"
    assert page.locator("#scope-type option[value='']").count() == 0


def test_the_reach_note_says_what_the_whole_application_means(page):
    page.goto("/controls")
    new_control(page, "TLS at the edge")
    add_row(page, "asvs", "V2.4.1")
    note = page.inner_text("#rows-reach")
    assert "only when the protection covers every element of the application" in note
    assert "removes the name and the facts of this element" in note


def test_leaving_with_a_changed_draft_asks_first(page):
    _two_kept_controls(page)
    asked = page.evaluate(
        """() => { const event = new Event('beforeunload', { cancelable: true });
          window.dispatchEvent(event); return event.defaultPrevented; }"""
    )
    assert not asked
    page.click('button[aria-label="Edit A"]')
    page.fill("#control-name", "A2")
    asked = page.evaluate(
        """() => { const event = new Event('beforeunload', { cancelable: true });
          window.dispatchEvent(event); return event.defaultPrevented; }"""
    )
    assert asked


def test_a_failed_save_gives_focus_back(page):
    _two_kept_controls(page)
    page.route(
        "**/workspace/controls/*",
        lambda route: (
            route.fulfill(status=409, json={"message": "Changed elsewhere."})
            if route.request.method == "PUT"
            else route.fallback()
        ),
    )
    page.click('button[aria-label="Edit A"]')
    page.focus("#save-control")
    page.keyboard.press("Enter")
    page.wait_for_selector("#editor-problem:has-text('Changed elsewhere.')")
    assert page.evaluate("document.activeElement.id") == "save-control"


def test_the_controls_page_saves_each_card_and_shows_values_as_text(page):
    page.goto("/controls")
    assert page.get_attribute("#controls-nav", "aria-current") == "page"
    # The page writes the empty text when its read of the Controls lands.
    page.wait_for_selector("#controls-empty:not(:empty)")
    assert page.inner_text("#controls-empty") == "No Controls yet."
    assert page.inner_text("#controls-count") == "0 of 50 Controls"
    new_control(page, HOSTILE_CONTROL)
    page.fill("#alias-input", "orders <i>database</i>")
    page.press("#alias-input", "Enter")
    tick(page, "Encrypts its data at rest.", "AES-256 <script>window.ran=1</script>")
    tick(page, "Encrypts its backups and snapshots.")
    tick(page, "The internet cannot reach it.")
    add_row(page, "asvs", "V11.2")
    add_row(page, "stride", "information-disclosure")
    save_control(page)
    assert page.inner_text("#controls-notice") == f"“{HOSTILE_CONTROL}” is saved."
    assert page.inner_text("#controls-count") == "1 of 50 Controls"
    cells = page.locator("#controls-list tr td")
    assert page.inner_text("#controls-list td.name-cell a") == HOSTILE_CONTROL
    assert (
        "Encrypts its data at rest: AES-256 <script>window.ran=1</script>;"
        " Encrypts its backups and snapshots" in cells.nth(1).inner_text()
    )
    assert cells.nth(2).inner_text() == "The data store “Orders DB”"
    assert cells.nth(3).inner_text().split("\n") == [
        f"{PACKAGES['asvs'].display_name} V11.2",
        f"{PACKAGES['stride'].display_name} information-disclosure",
    ]
    assert page.locator("#controls-list img, #controls-list b").count() == 0
    assert page.evaluate("window.ran") is None
    [control] = page.evaluate("fetch('/workspace/controls').then((r) => r.json())")
    assert control["scope"]["aliases"] == ["orders <i>database</i>"]
    assert control["facts"][0]["value"] == "AES-256 <script>window.ran=1</script>"
    assert [fact.get("facets") for fact in control["facts"][1:]] == [
        {"encrypted": "yes"},
        {"internet": "no"},
    ]

    # An edit opens the same editor with the Control's values, and replaces it.
    page.click("#controls-list button:text('Edit')")
    assert page.input_value("#control-name") == HOSTILE_CONTROL
    assert page.input_value("#scope-name") == "Orders DB"
    assert "orders <i>database</i>" in page.inner_text(".aliases")
    page.fill("#control-name", "Orders DB encrypted")
    assert page.get_by_label("The internet cannot reach it.", exact=True).is_checked()
    page.get_by_label("The internet cannot reach it.", exact=True).uncheck()
    page.fill("#statements input[aria-label='How: Encrypts its data at rest.']", "KMS")
    save_control(page)
    assert page.inner_text("#controls-list td.name-cell a") == "Orders DB encrypted"
    [edited] = page.evaluate("fetch('/workspace/controls').then((r) => r.json())")
    assert edited["id"] == control["id"]
    assert [fact["value"] for fact in edited["facts"]] == [
        "KMS",
        "Are its backups and snapshots encrypted? yes",
    ]
    assert "evidence" not in edited


def test_the_editor_warns_of_a_row_that_an_element_cannot_reach(page):
    page.goto("/controls")
    new_control(page, "TLS at the edge")
    cards = page.locator(".editor .q-card h3")
    assert cards.all_inner_texts() == [
        "What it protects",
        "What it does",
        "What it covers",
    ]
    # An empty list takes no space, so no second line shows under the title.
    assert not page.locator("#rows-list").is_visible()
    add_row(page, "stride", "spoofing")
    assert page.locator("#rows-reach").count() == 0
    add_row(page, "asvs", "V2.4.1")
    assert page.inner_text("#rows-reach").startswith(
        f"Many findings of {DISPLAY_NAMES['asvs']}"
    )

    # The description of a card opens from its "?".
    about = page.locator(".q-card:has(h3:text-is('What it does')) .question-help")
    assert not about.locator(".question-help-content").is_visible()
    about.locator("summary").click()
    assert "Tick each protection the element has." in about.inner_text()
    assert "fills a fact that the description leaves open" in about.inner_text()

    page.select_option("#scope-type", "application")
    assert page.locator("#rows-reach").count() == 0


def test_a_statement_that_asks_how_needs_the_how(page):
    page.goto("/controls")
    new_control(page, "Orders DB encrypted")
    tick(page, "Encrypts its data at rest.")
    page.click("#save-control")
    assert page.inner_text("#editor-problem") == (
        "Write how the element does this: “Encrypts its data at rest.”"
    )


@pytest.mark.parametrize(
    ("fill", "message"),
    [
        (lambda page: new_control(page, " "), "Give the Control a name."),
        (
            lambda page: new_control(page, "WAF", scope=("process", "")),
            "Name what the Control protects, or choose the whole application.",
        ),
        (
            lambda page: new_control(page, "WAF"),
            "Add at least one fact or one row. A Control with neither changes nothing.",
        ),
    ],
)
def test_each_save_refusal_shows_its_message(page, fill, message):
    page.goto("/controls")
    fill(page)
    if "fact or one row" not in message:
        add_row(page, "stride", "spoofing")
    page.click("#save-control")
    page.wait_for_selector("#editor-problem:not([hidden])")
    assert page.inner_text("#editor-problem") == message


def test_a_repeated_row_and_name_are_refused(page):
    page.goto("/controls")
    new_control(page, "WAF")
    add_row(page, "stride", "spoofing")
    # The page offers no second Add for a unit that is a row; the service
    # refuses a repeated row too (tests/test_controls.py).
    assert page.locator("[id='unit-add-stride-spoofing']").count() == 0
    save_control(page)
    new_control(page, "WAF")
    add_row(page, "stride", "tampering")
    page.click("#save-control")
    page.wait_for_selector("#editor-problem:not([hidden])")
    assert page.inner_text("#editor-problem") == (
        "You already have a Control named “WAF”. Give this Control a different name."
    )


def test_a_delete_and_a_multi_delete_ask_first(page):
    page.goto("/controls")
    for name in ("One", "Two", "Three"):
        new_control(page, name, scope=("application", ""))
        add_row(page, "stride", "spoofing")
        save_control(page)
    page.click("#controls-list tr:has-text('Three') button:text('Delete')")
    dialog = confirmation(page)
    assert dialog.locator("h2").inner_text() == "Delete “Three”?"
    assert (
        "Each analysis that already applied it keeps its own copy,"
        " and its reports do not change." in dialog.inner_text()
    )
    assert "You cannot undo this." in dialog.inner_text()
    dialog.get_by_role("button", name="Delete the Control", exact=True).click()
    page.wait_for_selector("#controls-list tr:has-text('Three')", state="detached")
    assert page.inner_text("#controls-notice") == (
        "“Three” is deleted. The analyses that applied it keep their copy."
    )
    page.check("#select-shown")
    assert page.inner_text("#delete-selected") == "Delete selected (2)"
    page.click("#delete-selected")
    dialog = confirmation(page)
    assert dialog.locator("h2").inner_text() == "Delete 2 Controls?"
    dialog.get_by_role("button", name="Delete the Controls").click()
    page.wait_for_selector("#controls-empty:not([hidden])")
    assert page.inner_text("#controls-notice") == (
        "2 Controls are deleted. The analyses that applied them keep their copy."
    )


@pytest.fixture
def zoned_page(browser, tiers):
    """A page on the app over the zoned model of the Control tests."""
    from tests.test_webapp_controls import ZonedRunner

    app = web.app_for(tiers, ZonedRunner())
    with contextmanager(serve)(app) as base:
        context = _new_context(browser, base)
        opened = context.new_page()
        errors: list[str] = []
        opened.on("pageerror", lambda error: errors.append(str(error)))
        opened.on("dialog", lambda dialog: errors.append(f"dialog: {dialog.message}"))
        opened.goto("/controls")
        yield opened
        context.close()
        assert errors == [], f"the page raised: {errors}"


def keep_control(page, name: str, scope: dict, *, facts=(), rows=None) -> str:
    """Keep a Control through the page's own route, and return its ID."""
    body = {
        "name": name,
        "scope": {"name": "", "aliases": []} | scope,
        "facts": list(facts),
        "rows": rows
        if rows is not None
        else [{"framework": "stride", "unit": "spoofing", "version": "1.0"}],
    }
    saved = page.evaluate(
        """(body) => fetch('/workspace/controls', {method: 'POST',
             headers: {'Content-Type': 'application/json'},
             body: JSON.stringify(body)}).then((r) => r.json())""",
        body,
    )
    return saved["id"]


def submit_with_controls(page) -> dict:
    """Submit the form with its ticked Controls, and wait for the pause."""
    page.goto("/")
    page.wait_for_selector("#controls-offer:not([hidden])")
    page.fill("#description", "A web app talks to a database.")
    page.fill("#analysis-name", "Controls analysis")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    with page.expect_response("**/analyze") as answered:
        page.click("#go")
    assert answered.value.ok, answered.value.text()
    page.wait_for_selector("#control-offer .offer-line")
    return answered.value.request.post_data_json


def save_offer(page, action) -> dict:
    """Do ``action`` on the offer, and return the save it sends."""
    with page.expect_response(_post_to_answer) as answered:
        action()
    assert answered.value.ok, answered.value.text()
    page.wait_for_timeout(100)
    return answered.value.request.post_data_json


def _hold_answers(page) -> list:
    """Hold each POST to /answer/, and return the held routes."""
    held: list = []
    page.route(
        "**/answer/*",
        lambda route: (
            held.append(route) if route.request.method == "POST" else route.fallback()
        ),
    )
    return held


def _release(page, held: list, count: int) -> None:
    """Wait for ``count`` held answers in turn, and send each one on."""
    for at in range(count):
        for _ in range(250):
            if len(held) > at:
                break
            page.wait_for_timeout(20)
        with page.expect_response(_post_to_answer):
            held[at].continue_()


def test_rapid_control_changes_save_the_latest_choice(zoned_page):
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    second = keep_control(page, "Second", {"type": "application"})
    submit_with_controls(page)
    held = _hold_answers(page)
    page.click(f"#offer-{first}")
    page.click(f"#offer-{second}")
    assert page.is_visible("#scope-status")
    assert not page.is_checked(f"#offer-{second}")
    _release(page, held, 2)
    page.wait_for_selector("#scope-status", state="hidden")
    sent = [route.request.post_data_json["control_scopes"] for route in held]
    assert sent[-1] == []
    assert not page.is_checked(f"#offer-{first}")
    assert not page.is_checked(f"#offer-{second}")
    page.reload()
    page.wait_for_selector(f"#offer-{first}")
    assert not page.is_checked(f"#offer-{first}")
    assert not page.is_checked(f"#offer-{second}")


def test_a_question_save_during_a_control_save_takes_the_next_revision(zoned_page):
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    submit_with_controls(page)
    held = _hold_answers(page)
    page.click(f"#offer-{first}")
    page.locator("#list select").first.select_option(index=1)
    # Longer than the autosave delay: a question save that does not wait for
    # the Control save goes out now.
    page.wait_for_timeout(600)
    _release(page, held, 2)
    scope, question = (route.request.post_data_json for route in held[:2])
    assert "control_scopes" in scope
    assert question["revision"] == scope["revision"] + 1


def test_a_note_beside_the_answer_of_a_control_makes_no_part_own(zoned_page):
    """The page sends the note alone and still names the Control. After an
    untick, the question is open again and keeps the note."""
    page = zoned_page
    both = {"records-actor": "yes", "record-protected": "yes"}
    key = ["", "", "", "", "audit-evidence", ""]
    scope = {"type": "store", "name": "Orders DB"}
    audit = keep_control(page, "Audit", scope, facts=[{"key": key, "facets": both}])
    submit_with_controls(page)
    page.click("#earlier summary")
    row = page.locator("#earlier p", has_text="from Control Audit")
    row.locator("button", has_text="Change").click()
    note = page.locator("#earlier .answer-detail")
    with page.expect_response(_post_to_answer) as noted:
        note.fill("we log it")
        note.blur()
    assert noted.value.ok, noted.value.text()
    (sent,) = noted.value.request.post_data_json["facts"]
    assert (sent["facets"], sent["detail"]) == ({}, "we log it")
    served = noted.value.json()
    assert [
        (one["answer"]["facets"], one["origin"]["rung"])
        for one in served["answered_early"]
    ] == [(both, "control")]

    unticked = save_offer(page, lambda: page.click(f"#offer-{audit}"))
    assert unticked["control_scopes"] == []
    page.reload()
    page.wait_for_selector("#control-offer .offer-line")
    run = page.url.split("run=")[1].split("&")[0]
    questions = page.evaluate(
        "(run) => fetch('/workspace/runs/' + run).then((r) => r.json())", run
    )["questions"]
    (left,) = questions["answered_early"]
    assert (left["answer"]["facets"], left["answer"]["detail"]) == ({}, "we log it")
    page.click("#earlier summary")
    page.locator("#earlier p", has_text="a note, and no answer yet").wait_for()


def test_a_note_beside_the_one_value_of_a_control_makes_no_answer_own(zoned_page):
    """A question that takes one value from a list. After an untick, the page
    asks it again with no value chosen, and keeps the note."""
    page = zoned_page
    key = ["", "", "", "", "stored-copy-integrity", ""]
    scope = {"type": "store", "name": "Orders DB"}
    fact = {"key": key, "value": "yes"}
    intact = keep_control(page, "Intact", scope, facts=[fact])
    submit_with_controls(page)
    page.click("#earlier summary")
    row = page.locator("#earlier p", has_text="from Control Intact")
    row.locator("button", has_text="Change").click()
    note = page.locator("#earlier .answer-detail")
    with page.expect_response(_post_to_answer) as noted:
        note.fill("we test it")
        note.blur()
    assert noted.value.ok, noted.value.text()
    (sent,) = noted.value.request.post_data_json["facts"]
    asked = ["store:orders-db", *key[1:]]
    assert sent == {"key": asked, "facets": {}, "detail": "we test it"}
    (served,) = noted.value.json()["answered_early"]
    assert (served["answer"]["value"], served["origin"]["rung"]) == ("yes", "control")

    save_offer(page, lambda: page.click(f"#offer-{intact}"))
    page.reload()
    page.wait_for_selector("#control-offer .offer-line")
    page.click("#earlier summary")
    left = page.locator("#earlier p", has_text="a note, and no answer yet")
    left.locator("button", has_text="Change").click()
    assert page.locator("#earlier select").input_value() == ""
    with page.expect_response(_post_to_answer) as changed:
        note.fill("we test it each week")
        note.blur()
    assert changed.value.ok, changed.value.text()
    (held,) = changed.value.json()["answered_early"]
    assert (held["answer"]["facets"], held["answer"]["detail"]) == (
        {},
        "we test it each week",
    )


def test_a_draft_note_stands_beside_the_answer_of_a_control(zoned_page):
    """The follow-up sends the note alone, and a reload shows it beside the
    value that the report read."""
    page = zoned_page
    key = ["", "", "", "", "stored-copy-integrity", ""]
    scope = {"type": "store", "name": "Orders DB"}
    keep_control(page, "Intact", scope, facts=[{"key": key, "value": "yes"}])
    submit_with_controls(page)
    page.click("#continue")
    page.wait_for_url("**/report/**")
    page.goto(page.url.split("?")[0] + "?view=questions")
    asked = ["store:orders-db", *key[1:]]
    page.locator("#question-index a", has_text="Answers this report read").click()
    page.get_by_role("button", name="Change", exact=True).click()
    page.locator("#list .answer-detail:visible").fill("we test it")
    with page.expect_response(_post_to_answer) as saved:
        page.get_by_role("button", name="Save draft").click()
    assert saved.value.ok, saved.value.text()
    (sent,) = saved.value.request.post_data_json["facts"]
    assert sent == {"key": asked, "facets": {}, "detail": "we test it"}

    page.reload()
    page.locator("#question-index a", has_text="Answers this report read").click()
    note = page.locator("#list .answer-detail:visible")
    assert note.input_value() == "we test it"
    value = page.locator("#list select[data-key]:visible")
    assert value.input_value() == "yes"
    # A removed note leaves the draft.
    note.fill("")
    with page.expect_response(_post_to_answer) as removed:
        page.get_by_role("button", name="Save draft").click()
    assert removed.value.ok, removed.value.text()
    page.reload()
    page.locator("#question-index a", has_text="Answers this report read").click()
    assert page.locator("#list .answer-detail:visible").input_value() == ""


def test_an_untick_sends_a_refused_answer_again(zoned_page):
    """An own answer can contradict a Control. The page keeps the refused
    answer, saves the untick, and then sends the answer again."""
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    submit_with_controls(page)
    page.route(
        "**/answer/*",
        lambda route: route.fulfill(status=400, json={"message": "A contradiction."}),
        times=1,
    )
    with page.expect_response(_post_to_answer):
        page.locator("#list select").first.select_option(index=1)
    page.locator("#answer-problem", has_text="A contradiction.").wait_for()
    sent = []
    page.on(
        "response",
        lambda answered: (
            sent.append((answered.status, answered.request.post_data_json))
            if _post_to_answer(answered)
            else None
        ),
    )
    page.click(f"#offer-{first}")
    page.wait_for_selector("#answer-problem", state="hidden")
    for _ in range(100):
        if len(sent) == 2:
            break
        page.wait_for_timeout(20)

    (scoped, untick), (saved, question) = sent
    assert (scoped, saved) == (200, 200)
    assert untick["control_scopes"] == []
    assert question["facts"] or question["links"]


def test_a_double_toggle_saves_the_control_ticked(zoned_page):
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    submit_with_controls(page)
    held = _hold_answers(page)
    page.click(f"#offer-{first}")
    page.click(f"#offer-{first}")
    _release(page, held, 2)
    page.wait_for_selector("#scope-status", state="hidden")
    assert held[-1].request.post_data_json["control_scopes"] == [{"control": first}]
    assert page.is_checked(f"#offer-{first}")


def test_a_failed_control_save_shows_what_the_service_kept(zoned_page):
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    submit_with_controls(page)
    page.route(
        "**/answer/*",
        lambda route: (
            route.abort() if route.request.method == "POST" else route.fallback()
        ),
    )
    page.click(f"#offer-{first}")
    page.wait_for_selector("#answer-problem:has-text('was not saved')")
    page.wait_for_selector("#scope-status", state="hidden")
    assert page.is_checked(f"#offer-{first}")


def test_start_stays_off_while_the_control_choices_save(zoned_page):
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    submit_with_controls(page)
    held = _hold_answers(page)
    page.click(f"#offer-{first}")
    assert page.is_disabled("#continue")
    _release(page, held, 1)
    page.wait_for_selector("#continue:enabled")


def test_a_trust_boundary_control_fans_out_and_the_owner_ticks_an_element(zoned_page):
    page = zoned_page
    zone = keep_control(
        page, "Internal <b>WAF</b>", {"type": "boundary", "name": "Internal Network"}
    )
    sent = submit_with_controls(page)
    assert sent["controls"] == [zone]
    offer = page.locator("#control-offer")
    assert "matches Internal Network" in offer.inner_text()
    assert page.locator("#control-offer b").first.inner_text() == "Internal <b>WAF</b>"
    fanout = page.locator("#control-offer .fanout li")
    assert [text.strip() for text in fanout.all_inner_texts()] == [
        "Web App — a source places this element in the trust boundary",
        "Orders DB — the service inferred this placement",
        "Audit Log — no source places this element",
    ]
    assert page.is_checked(f"#cover-{zone}-process\\:web-app")
    assert not page.is_checked(f"#cover-{zone}-store\\:orders-db")
    body = save_offer(page, lambda: page.check(f"#cover-{zone}-store\\:orders-db"))
    assert body["control_scopes"] == [
        {
            "control": zone,
            "element": "boundary:internal-network",
            "ticked": ["process:web-app", "store:orders-db"],
        }
    ]
    assert page.is_checked(f"#cover-{zone}-store\\:orders-db")
    assert "1 Control of 1 will apply." in offer.inner_text()


def test_an_unmatched_control_takes_a_choice_and_keeps_the_name(zoned_page):
    page = zoned_page
    waf = keep_control(page, "WAF", {"type": "process", "name": "Edge"})
    submit_with_controls(page)
    offer = page.locator("#control-offer")
    assert "left out: no element of this description has the name" in offer.inner_text()
    assert page.is_disabled(f"#offer-{waf}")
    choices = page.locator(f"#apply-{waf} option").all_inner_texts()
    assert choices == ["Not this time", "Web App"]
    body = save_offer(
        page, lambda: page.select_option(f"#apply-{waf}", "process:web-app")
    )
    assert body["control_scopes"] == [{"control": waf, "element": "process:web-app"}]
    page.wait_for_selector("#control-offer >> text=matches Web App")
    assert page.is_checked(f"#offer-{waf}")
    save_offer(page, lambda: page.click("#control-offer button:text('Keep this name')"))
    assert "“Web App” is now an alias of “WAF”." in offer.inner_text()
    [control] = page.evaluate("fetch('/workspace/controls').then((r) => r.json())")
    assert control["scope"]["aliases"] == ["Web App"]


def test_a_zone_chosen_with_no_tick_keeps_its_parts_for_a_tick(zoned_page):
    page = zoned_page
    edge = keep_control(page, "Edge", {"type": "boundary", "name": "Perimeter"})
    submit_with_controls(page)
    body = save_offer(
        page, lambda: page.select_option(f"#apply-{edge}", "boundary:dmz")
    )
    assert body["control_scopes"] == [
        {"control": edge, "element": "boundary:dmz", "ticked": []}
    ]
    assert page.input_value(f"#apply-{edge}") == "boundary:dmz"
    offer = page.locator("#control-offer")
    assert (
        "Tick each element of the DMZ that this Control protects." in offer.inner_text()
    )
    assert not page.is_checked(f"#cover-{edge}-store\\:audit-log")
    body = save_offer(page, lambda: page.check(f"#cover-{edge}-store\\:audit-log"))
    assert body["control_scopes"] == [
        {"control": edge, "element": "boundary:dmz", "ticked": ["store:audit-log"]}
    ]
    page.wait_for_selector("#control-offer >> text=matches DMZ")
    assert page.is_checked(f"#offer-{edge}")


def test_unticking_the_last_part_keeps_the_zone_with_no_tick(zoned_page):
    page = zoned_page
    zone = keep_control(page, "WAF", {"type": "boundary", "name": "Internal Network"})
    submit_with_controls(page)
    body = save_offer(page, lambda: page.uncheck(f"#cover-{zone}-process\\:web-app"))
    assert body["control_scopes"] == [
        {"control": zone, "element": "boundary:internal-network", "ticked": []}
    ]
    offer = page.locator("#control-offer")
    # The page draws the offer after it reads the answer of the save.
    offer.get_by_text("left out: it is not ticked").wait_for()
    assert not page.is_checked(f"#cover-{zone}-process\\:web-app")
    assert "Tick each element of the Internal Network" in offer.inner_text()


def test_a_change_to_a_second_control_keeps_a_zone_chosen_with_no_tick(zoned_page):
    page = zoned_page
    edge = keep_control(page, "Edge", {"type": "boundary", "name": "Perimeter"})
    other = keep_control(page, "Other", {"type": "application"})
    submit_with_controls(page)
    save_offer(page, lambda: page.select_option(f"#apply-{edge}", "boundary:dmz"))
    body = save_offer(page, lambda: page.uncheck(f"#offer-{other}"))
    assert page.input_value(f"#apply-{edge}") == "boundary:dmz"
    assert "left out: it is not ticked" in page.inner_text("#control-offer")
    assert body["control_scopes"] == [
        {"control": edge, "element": "boundary:dmz", "ticked": []}
    ]
    body = save_offer(page, lambda: page.check(f"#cover-{edge}-store\\:audit-log"))
    assert body["control_scopes"] == [
        {"control": edge, "element": "boundary:dmz", "ticked": ["store:audit-log"]}
    ]


def test_a_change_to_a_second_control_keeps_a_matched_zone_with_no_tick(zoned_page):
    page = zoned_page
    zone = keep_control(page, "WAF", {"type": "boundary", "name": "Internal Network"})
    other = keep_control(page, "Other", {"type": "application"})
    submit_with_controls(page)
    save_offer(page, lambda: page.uncheck(f"#cover-{zone}-process\\:web-app"))
    body = save_offer(page, lambda: page.uncheck(f"#offer-{other}"))
    assert body["control_scopes"] == [
        {"control": zone, "element": "boundary:internal-network", "ticked": []}
    ]
    assert not page.is_checked(f"#cover-{zone}-process\\:web-app")
    assert not page.is_checked(f"#offer-{zone}")


def test_ticking_a_zone_control_on_again_restores_its_default_ticks(zoned_page):
    page = zoned_page
    zone = keep_control(page, "WAF", {"type": "boundary", "name": "Internal Network"})
    submit_with_controls(page)
    save_offer(page, lambda: page.uncheck(f"#offer-{zone}"))
    body = save_offer(page, lambda: page.check(f"#offer-{zone}"))
    assert body["control_scopes"] == [
        {
            "control": zone,
            "element": "boundary:internal-network",
            "ticked": ["process:web-app"],
        }
    ]
    page.wait_for_selector("#control-offer >> text=matches Internal Network")
    assert page.is_checked(f"#cover-{zone}-process\\:web-app")


def test_a_zone_chosen_in_an_earlier_run_leaves_a_later_match(zoned_page):
    page = zoned_page
    edge = keep_control(page, "Edge", {"type": "boundary", "name": "Perimeter"})
    submit_with_controls(page)
    with page.expect_response(_post_to_answer) as answered:
        page.select_option(f"#apply-{edge}", "boundary:dmz")
    data = answered.value.json()
    # The next run of an amended description matches the Control's own zone.
    data["run"] = "job-amended"
    [entry] = data["controls"]
    entry |= {
        "match": "name",
        "element": {"id": "boundary:internal-network", "name": "Internal Network"},
        "choices": [],
        "resolution": {"state": "left-out", "control": edge, "reason": "unticked"},
    }
    page.evaluate(
        """(data) => formControls.drawOffer(document.getElementById("control-offer"),
          data, {save() {}, refuse() {}})""",
        data,
    )
    assert page.locator(f"#apply-{edge}").count() == 0
    assert page.locator(f"#cover-{edge}-process\\:web-app").count() == 1
    assert not page.is_checked(f"#cover-{edge}-process\\:web-app")


def test_a_zone_chosen_in_an_earlier_run_is_not_chosen_again(zoned_page):
    page = zoned_page
    edge = keep_control(page, "Edge", {"type": "boundary", "name": "Perimeter"})
    submit_with_controls(page)
    with page.expect_response(_post_to_answer) as answered:
        page.select_option(f"#apply-{edge}", "boundary:dmz")
    data = answered.value.json()
    # The next run of an amended description leaves the Control unmatched
    # again, with the same choices.
    data["run"] = "job-amended"
    [entry] = data["controls"]
    entry["resolution"] = {
        "state": "left-out",
        "control": edge,
        "reason": "missing-element",
    }
    page.evaluate(
        """(data) => formControls.drawOffer(document.getElementById("control-offer"),
          data, {save() {}, refuse() {}})""",
        data,
    )
    assert page.input_value(f"#apply-{edge}") == ""


def test_a_refused_zone_choice_is_not_kept(zoned_page):
    page = zoned_page
    edge = keep_control(page, "Edge", {"type": "boundary", "name": "Perimeter"})
    submit_with_controls(page)
    page.route(
        "**/answer/*",
        lambda route: (
            route.abort() if route.request.method == "POST" else route.fallback()
        ),
    )
    page.select_option(f"#apply-{edge}", "boundary:dmz")
    page.wait_for_selector("#answer-problem:has-text('was not saved')")
    page.wait_for_selector("#scope-status", state="hidden")
    assert page.input_value(f"#apply-{edge}") == ""


def test_a_refused_change_of_zone_shows_the_saved_zone(zoned_page):
    page = zoned_page
    edge = keep_control(page, "Edge", {"type": "boundary", "name": "Perimeter"})
    submit_with_controls(page)
    save_offer(page, lambda: page.select_option(f"#apply-{edge}", "boundary:dmz"))
    assert page.input_value(f"#apply-{edge}") == "boundary:dmz"
    page.route(
        "**/answer/*",
        lambda route: (
            route.abort() if route.request.method == "POST" else route.fallback()
        ),
    )
    page.select_option(f"#apply-{edge}", "boundary:internal-network")
    page.wait_for_selector("#answer-problem:has-text('was not saved')")
    page.wait_for_selector("#scope-status", state="hidden")
    assert page.input_value(f"#apply-{edge}") == "boundary:dmz"


def test_turning_off_a_chosen_zone_shows_no_tick(zoned_page):
    page = zoned_page
    edge = keep_control(page, "Edge", {"type": "boundary", "name": "Perimeter"})
    submit_with_controls(page)
    save_offer(
        page,
        lambda: page.select_option(f"#apply-{edge}", "boundary:internal-network"),
    )
    page.wait_for_selector("#control-offer >> text=matches Internal Network")
    save_offer(page, lambda: page.uncheck(f"#offer-{edge}"))
    assert page.locator("#control-offer .fanout input:checked").count() == 0


def test_two_controls_with_two_values_are_refused_until_one_is_unticked(zoned_page):
    page = zoned_page
    db = {"type": "store", "name": "Orders DB"}
    key = ["", "encryption_at_rest", "", "", "", ""]
    aes = keep_control(page, "AES", db, facts=[{"key": key, "value": "AES-256"}])
    kms = keep_control(page, "KMS", db, facts=[{"key": key, "value": "KMS"}])
    submit_with_controls(page)
    assert "Is data stored in Orders DB encrypted?: AES-256" in page.inner_text(
        "#control-offer"
    )
    message = (
        "The Controls “KMS” and “AES” write “encryption_at_rest” on Orders DB"
        " with two values: “KMS” and “AES-256”. Untick one of them, then"
        " continue."
    )
    page.click("#continue")
    page.wait_for_selector("#answer-problem:not([hidden])")
    assert page.inner_text("#answer-problem") == message
    body = save_offer(page, lambda: page.uncheck(f"#offer-{aes}"))
    assert body["control_scopes"] == [{"control": kms, "element": "store:orders-db"}]
    assert page.is_hidden("#answer-problem")
    assert not page.is_checked(f"#offer-{aes}")
    assert "left out: it is not ticked" in page.inner_text("#control-offer")


def test_a_job_the_app_did_not_continue_waits_for_the_owner(zoned_page, monkeypatch):
    """A job that waits to continue, with no task and no stored refusal,
    shows why, and the page does not continue it by itself (ADR 0125)."""
    from webapp.job_refusals import _NOT_CONTINUED
    from webapp.workspace import Workspace

    async def ended_first(*_):
        """The process ends after the pause and before the continue."""

    monkeypatch.setattr(Workspace, "_continue", ended_first)
    page = zoned_page
    key = ["", "encryption_at_rest", "", "", "", ""]
    db = {"type": "store", "name": "Orders DB"}
    keep_control(page, "AES", db, facts=[{"key": key, "value": "AES-256"}])
    page.goto("/")
    page.wait_for_selector("#controls-offer:not([hidden])")
    page.fill("#description", "A web app talks to a database.")
    page.fill("#analysis-name", "Controls analysis")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    page.uncheck("#ask")
    continues: list[str] = []
    page.on(
        "request",
        lambda request: (
            continues.append(request.url) if "/answer/" in request.url else None
        ),
    )
    page.click("#go")
    page.wait_for_selector("#answer-problem:not([hidden])")
    assert page.inner_text("#answer-problem") == _NOT_CONTINUED
    assert page.is_visible("#continue")
    assert continues == []


def test_a_control_that_fits_no_selected_framework_takes_no_tick(zoned_page):
    page = zoned_page
    spoofing = keep_control(page, "Spoof guard", {"type": "application"})
    page.goto("/")
    page.wait_for_selector(f"#control-{spoofing}", state="attached")
    open_frameworks(page)
    stride = page.locator('#frameworks input[name="framework"][value="stride"]')
    asvs = page.locator('#frameworks input[name="framework"][value="asvs"]')
    asvs.check()
    stride.uncheck()
    # Its one row is STRIDE's and it states no fact, so ASVS alone takes none.
    assert page.is_disabled(f"#control-{spoofing}")
    assert not page.is_checked(f"#control-{spoofing}")
    assert "Not for this analysis" in page.text_content("#controls-unfit-rows")
    stride.check()
    assert page.is_enabled(f"#control-{spoofing}")
    assert page.is_checked(f"#control-{spoofing}")


def test_a_control_whose_rows_are_of_an_older_version_takes_no_tick(zoned_page):
    page = zoned_page
    old_rows = [{"framework": "stride", "unit": "spoofing", "version": "0.9"}]
    old = keep_control(page, "Old guard", {"type": "application"}, rows=old_rows)
    page.goto("/")
    page.wait_for_selector(f"#control-{old}", state="attached")
    open_frameworks(page)
    page.locator('#frameworks input[name="framework"][value="stride"]').check()
    assert page.is_disabled(f"#control-{old}")
    assert (
        "its rows are not at the framework version this service carries"
        in page.text_content("#controls-unfit-rows")
    )


def test_the_form_and_the_service_agree_on_a_control_that_changes_nothing(
    zoned_page,
):
    """The form's check (form_controls.js ``fits``) and the service's
    (``job_controls.changes_nothing``), held against each other over each
    kind of row, in a STRIDE-only analysis."""
    from katra.frameworks import PACKAGES
    from tests.test_webapp import posted

    page = zoned_page
    stride = PACKAGES["stride"].version
    db = {"type": "store", "name": "Orders DB"}
    fact = {"key": ["", "encryption_at_rest", "", "", "", ""], "value": "AES-256"}
    current = {"framework": "stride", "unit": "spoofing", "version": stride}
    old = current | {"version": f"{stride}-old"}
    asvs = {"framework": "asvs", "unit": "V11.2", "version": PACKAGES["asvs"].version}
    cases = {
        "Current row": ({"type": "application"}, [], [current], True),
        "Old row": ({"type": "application"}, [], [old], False),
        "Other framework": ({"type": "application"}, [], [asvs], False),
        "Fact and old row": (db, [fact], [old], True),
    }
    ids = {
        name: keep_control(page, name, scope, facts=facts, rows=rows)
        for name, (scope, facts, rows, _) in cases.items()
    }
    page.goto("/")
    open_frameworks(page)
    page.locator('#frameworks input[name="framework"][value="stride"]').check()
    page.locator('#frameworks input[name="framework"][value="asvs"]').uncheck()
    body = posted("A web app talks to a database.", ("stride",))
    for name, (*_, fits) in cases.items():
        control = ids[name]
        page.wait_for_selector(f"#control-{control}", state="attached")
        status = page.evaluate(
            """(body) => fetch('/analyze', {method: 'POST',
                 headers: {'Content-Type': 'application/json'},
                 body: JSON.stringify(body)}).then((r) => r.status)""",
            body | {"controls": [control]},
        )
        idle(page)
        assert page.is_enabled(f"#control-{control}") is fits, name
        assert (status == 200) is fits, (name, status)


def test_a_control_shows_each_element_as_its_tag(zoned_page):
    page = zoned_page
    key = ["", "encryption_at_rest", "", "", "", ""]
    keep_control(
        page,
        "Encrypted",
        {"type": "store", "name": "Orders DB"},
        facts=[{"key": key, "value": "AES-256"}],
    )
    submit_with_controls(page)
    tags = page.locator("#questions .ref:not(.neutral)")
    assert tags.count() > 0
    assert page.evaluate(
        "() => [...document.querySelectorAll('#questions .ref:not(.neutral)')]"
        ".every((tag) => tag.style.getPropertyValue('--h') !== '')"
    )
    with page.expect_response("**/answer/**"):
        page.click("#continue")
    page.wait_for_url("**/report/**")
    reached = page.locator('.controls-section .ref[title="store:orders-db"]')
    assert reached.inner_text() == "Orders DB"
    assert reached.evaluate("(tag) => tag.style.getPropertyValue('--h')") != ""


def test_the_tag_colours_follow_the_theme_on_every_page(page):
    """The tag tokens live in the shared style, so a page other than the
    report takes the dark ones from the sidebar's theme switch."""
    page.emulate_media(color_scheme="light")
    page.goto("/")
    fill = (
        "() => getComputedStyle(document.documentElement)"
        ".getPropertyValue('--tag-fill-l').trim()"
    )
    assert page.evaluate(fill) == "96%"
    page.get_by_role("button", name="Dark theme").click()
    assert page.evaluate(fill) == "18%"


def test_the_controls_line_names_the_ticked_controls_and_the_dialog_chooses(
    zoned_page,
):
    """The settings column names up to three ticked Controls, then a count;
    the dialog finds a Control by name, ticks and unticks what it shows, and
    Enter in its find box submits nothing."""
    page = zoned_page
    ids = [keep_control(page, name, {"type": "application"}) for name in "ABCDE"]
    page.goto("/")
    page.wait_for_selector(f"#control-{ids[-1]}", state="attached")
    # A form that would submit, so Enter in the find box would send it.
    page.fill("#analysis-name", "Controls analysis")
    page.fill("#description", "A web app talks to a database.")
    open_frameworks(page)
    page.check('input[name="framework"][value="stride"]')
    close_frameworks(page)
    line = page.locator("#controls-summary")
    assert line.inner_text() == "5 ticked: E, D, C and 2 more."
    assert page.is_hidden("#controls-rows")
    page.click("#controls-choose")
    page.fill("#controls-find", "d")
    assert page.is_hidden(f"#control-{ids[0]}")
    assert page.is_visible(f"#control-{ids[3]}")
    page.click("#controls-none")
    assert line.inner_text() == "4 ticked: E, C, B and 1 more."
    assert page.inner_text("#controls-count") == "4 of 5 ticked"
    sent: list[str] = []
    page.on("request", lambda request: sent.append(request.url))
    page.press("#controls-find", "Enter")
    page.wait_for_timeout(300)
    assert not [url for url in sent if url.endswith("/analyze")]
    page.fill("#controls-find", "")
    page.uncheck(f"#control-{ids[0]}")
    assert page.evaluate("document.activeElement.id") == f"control-{ids[0]}"
    page.click("#controls-all")
    assert line.inner_text() == "5 ticked: E, D, C and 2 more."
    page.click("#controls-done")
    assert page.is_hidden("#controls-dialog")


def test_a_deleted_control_shows_missing_and_a_reopened_analysis_lists_its_copy(
    zoned_page,
):
    page = zoned_page
    gone = keep_control(page, "Gone", {"type": "application"})
    page.goto("/")
    page.wait_for_selector(f"#control-{gone}", state="attached")
    assert page.is_checked(f"#control-{gone}")
    page.evaluate(f"fetch('/workspace/controls/{gone}', {{method: 'DELETE'}})")
    page.fill("#description", "A web app talks to a database.")
    page.fill("#analysis-name", "Gone control")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    page.click("#go")
    page.wait_for_selector("#problem:not([hidden])")
    assert "no longer in Controls" in page.inner_text("#problem")
    # The refusal reads the Controls again; the summary changes when the
    # read lands.
    page.wait_for_selector('#controls-summary .hint:has-text("missing.")')
    assert "1 ticked Control is missing." in page.inner_text("#controls-summary")
    page.click("#controls-choose")
    page.wait_for_selector("#controls-rows li >> text=Missing")
    page.click("#controls-rows button:text('Remove')")
    # The list is empty now, so the line and its dialog close.
    assert page.is_hidden("#controls-dialog")

    kept = keep_control(page, "SSO", {"type": "application"})
    page.reload()
    page.wait_for_selector(f"#control-{kept}", state="attached")
    page.uncheck("#ask")
    assert page.is_enabled(f"#control-{kept}")
    page.check("#ask")
    sent = submit_with_controls(page)
    assert sent["controls"] == [kept]
    run = (
        page.evaluate("new URLSearchParams(location.search).get('run')")
        or page.evaluate("fetch('/workspace/runs').then((r) => r.json())")[0]["run"]
    )
    page.goto(f"/?run={run}")
    page.wait_for_selector("#asked", state="visible")
    page.click("#description-nav")
    page.wait_for_selector("#controls-used", state="visible")
    assert page.inner_text("#controls-used-list") == "SSO (applied)"
    assert page.is_hidden("#controls-offer")


def _fail_the_first_list(page, failure: str) -> None:
    """Fail the page's first read of the Controls list in ``failure``'s way."""
    failed: list[str] = []

    def answer(route):
        if route.request.method != "GET" or failed:
            route.fallback()
            return
        failed.append(route.request.url)
        if failure == "network":
            route.abort()
        elif failure == "http":
            route.fulfill(status=500, body="{}", content_type="application/json")
        else:
            route.fulfill(body="not json", content_type="application/json")

    page.route("**/workspace/controls", answer)


@pytest.mark.parametrize("failure", ["http", "malformed", "network"])
def test_a_failed_controls_list_blocks_the_start_until_a_retry(zoned_page, failure):
    """A failed first read of the list says so and holds the start; Retry
    ticks every Control, as a first successful read does."""
    page = zoned_page
    kept = keep_control(page, "Guard", {"type": "application"})
    _fail_the_first_list(page, failure)
    page.goto("/")
    page.wait_for_selector("#controls-retry:visible")
    assert "did not load" in page.inner_text("#controls-status")
    assert page.is_disabled("#go")
    page.click("#controls-retry")
    page.wait_for_selector(f"#control-{kept}", state="attached")
    assert page.is_checked(f"#control-{kept}")
    assert page.inner_text("#controls-summary") == "1 ticked: Guard."
    assert page.is_enabled("#go")


def test_the_controls_line_says_how_the_controls_apply(zoned_page):
    page = zoned_page
    keep_control(page, "Guard", {"type": "application"})
    page.goto("/")
    page.wait_for_selector("#controls-summary:visible")
    assert page.is_checked("#ask")
    assert page.inner_text("#controls-apply") == (
        "You confirm what each Control protects when the questions open."
    )
    page.uncheck("#ask")
    assert page.inner_text("#controls-apply").startswith(
        "Questions are off, so your Controls apply with no check by you. A"
        " Control of the whole application always applies."
    )
    page.click("#controls-choose")
    page.click("#controls-none")
    page.click("#controls-done")
    assert page.is_hidden("#controls-apply")


def test_a_controls_list_in_flight_holds_the_start(zoned_page):
    """The form sends no analysis while it does not know the Controls."""
    page = zoned_page
    keep_control(page, "Guard", {"type": "application"})
    held: list = []
    page.route("**/workspace/controls", lambda route: held.append(route))
    page.goto("/")
    page.wait_for_selector("#controls-status:visible")
    assert page.is_disabled("#go")
    assert page.is_visible("#go-wait")
    page.unroute("**/workspace/controls")
    held[0].fallback()
    page.wait_for_selector("#controls-summary:visible")
    assert page.is_enabled("#go")
    assert page.is_hidden("#go-wait")


def test_continue_without_controls_opens_the_start_and_keeps_retry(zoned_page):
    page = zoned_page
    kept = keep_control(page, "Guard", {"type": "application"})
    _fail_the_first_list(page, "http")
    page.goto("/")
    page.click("#controls-skip")
    assert page.is_enabled("#go")
    assert page.inner_text("#controls-status") == (
        "No Controls: you chose to continue without them."
    )
    assert page.evaluate("formControls.chosen()") is None
    page.click("#controls-retry")
    page.wait_for_selector(f"#control-{kept}", state="attached")
    assert page.is_checked(f"#control-{kept}")


def test_overlapping_failed_reads_keep_the_choice_to_continue(zoned_page):
    page = zoned_page
    keep_control(page, "Guard", {"type": "application"})
    _fail_the_first_list(page, "http")
    page.goto("/")
    page.click("#controls-skip")
    page.route("**/workspace/controls", lambda route: route.abort())
    page.evaluate("Promise.all([formControls.load(), formControls.load()])")
    assert page.inner_text("#controls-status") == (
        "No Controls: you chose to continue without them."
    )
    assert page.is_enabled("#go")


def test_a_read_in_flight_keeps_the_choice_to_continue(zoned_page):
    page = zoned_page
    keep_control(page, "Guard", {"type": "application"})
    _fail_the_first_list(page, "http")
    page.goto("/")
    page.click("#controls-skip")
    held: list = []
    page.route("**/workspace/controls", lambda route: held.append(route))
    page.evaluate("void formControls.load()")
    page.wait_for_timeout(200)
    assert page.is_enabled("#go")
    assert page.is_visible("#controls-retry")
    held[0].abort()


def test_a_controls_read_during_a_run_leaves_the_start_off(zoned_page):
    page = zoned_page
    kept = keep_control(page, "Guard", {"type": "application"})
    _fail_the_first_list(page, "http")
    page.goto("/")
    page.click("#controls-skip")
    page.fill("#description", "A web app talks to a database.")
    page.fill("#analysis-name", "Declined Controls")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    with page.expect_response("**/analyze"):
        page.click("#go")
    assert page.is_disabled("#go")
    page.evaluate("formControls.load()")
    page.wait_for_selector(f"#control-{kept}", state="attached")
    assert page.is_disabled("#go")


def test_a_failed_reload_keeps_the_last_list_and_its_ticks(zoned_page):
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    second = keep_control(page, "Second", {"type": "application"})
    page.goto("/")
    page.wait_for_selector(f"#control-{first}", state="attached")
    page.click("#controls-choose")
    page.uncheck(f"#control-{first}")
    page.click("#controls-done")
    page.route("**/workspace/controls", lambda route: route.abort())
    page.evaluate("formControls.load()")
    page.wait_for_selector("#controls-retry:visible")
    assert "did not refresh" in page.inner_text("#controls-status")
    assert page.evaluate("formControls.chosen()") == [second]
    assert page.is_enabled("#go")


def test_the_report_shows_the_controls_section_and_its_downloads(browser, tiers):
    from tests.test_webapp_controls_page import MitigatingRunner

    runner = MitigatingRunner()
    with contextmanager(serve)(web.app_for(tiers, runner)) as base:
        context = _new_context(browser, base)
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: errors.append(f"dialog: {dialog.message}"))
        page.goto("/controls")
        rows = [
            {"framework": "stride", "unit": unit, "version": "1.0"}
            for unit in ("spoofing", "tampering")
        ]
        runner.control = keep_control(
            page, HOSTILE_CONTROL, {"type": "application"}, rows=rows
        )
        submit_with_controls(page)
        with page.expect_response("**/answer/**"):
            page.click("#continue")
        page.wait_for_url("**/report/**")
        page.wait_for_selector(".controls-section")
        section = page.locator(".controls-section")
        assert page.locator(".controls-section td.name").inner_text() == HOSTILE_CONTROL
        assert page.locator(".controls-summary dt").all_inner_texts() == [
            "Match",
            "Facts",
            "Rows",
        ]
        assert section.locator("img, b").count() == 0
        page.click(".controls-section summary:has-text('spoofing')")
        assert "S-01-2" in section.inner_text()
        assert "mitigates" in section.inner_text()
        assert "no finding" in section.inner_text()
        assert page.get_attribute("#export-md", "href").endswith("/export.md")
        # The download icon opens its three formats, and Escape closes them.
        assert page.is_hidden("#export-menu")
        page.click("#export-download")
        assert page.is_visible("#export-menu")
        # The menu has room below its button, and the class `above` opens it
        # above the button.
        assert menu_side(page, "#export-download", "#export-menu") == "below"
        page.evaluate("document.getElementById('export-menu').classList.add('above')")
        assert menu_side(page, "#export-download", "#export-menu") == "above"
        assert page.evaluate("document.activeElement.id") == "export-md"
        page.keyboard.press("ArrowDown")
        assert page.evaluate("document.activeElement.id") == "export-json"
        page.keyboard.press("ArrowDown")
        assert page.evaluate("document.activeElement.id") == "export-csv"
        assert page.get_attribute("#export-csv", "href").endswith("/export.csv")
        page.keyboard.press("Escape")
        assert page.is_hidden("#export-menu")
        page.click("#export-preview")
        assert page.is_visible(".controls-section")
        assert page.evaluate("window.ran") is None
        context.close()
        assert errors == [], f"the page raised: {errors}"


def test_a_covered_finding_shows_only_under_mitigation_applied(browser, tiers):
    """Each finding a Control row covers sits in its own group with the row
    that covers it, and in no other group of its framework (ADR 0172)."""
    from tests.test_webapp_controls_page import MitigatingRunner

    runner = MitigatingRunner()
    with contextmanager(serve)(web.app_for(tiers, runner)) as base:
        context = _new_context(browser, base)
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("/controls")
        rows = [
            {"framework": "stride", "unit": "spoofing", "version": "1.0"},
            {"framework": "stride", "unit": "denial-of-service", "version": "0.9"},
        ]
        runner.control = keep_control(page, "WAF", {"type": "application"}, rows=rows)
        submit_with_controls(page)
        with page.expect_response("**/answer/**"):
            page.click("#continue")
        page.wait_for_url("**/report/**")
        group = page.locator(
            "details.finding-group",
            has=page.locator("summary", has_text="Mitigation applied"),
        )
        assert group.locator("summary").first.inner_text() == "Mitigation applied · 2"
        group.locator("summary").first.click()
        assert group.locator("details.finding").count() == 2
        stride = PACKAGES["stride"].display_name
        group.locator("details.finding summary").first.click()
        assert f"Control: WAF ({stride} spoofing (version 1.0))" in group.inner_text()
        others = page.locator(
            "details.finding-group",
            has_not=page.locator("summary", has_text="Mitigation applied"),
        )
        assert "S-01" not in " ".join(others.all_inner_texts())
        row = page.locator(".controls-section details.control-row", has_text="spoofing")
        assert row.locator("summary .tag").inner_text() == "mitigates"
        old = page.locator(
            ".controls-section details.control-row", has_text="denial-of-service"
        )
        assert old.locator("summary .tag").inner_text() == "left out"
        old.locator("summary").click()
        assert old.locator("p.meta").all_inner_texts() == [
            (
                f"Left out: this row names version 0.9 of {stride},"
                " and the analysis ran version 1.0, so the service did not read it."
            )
        ]
        context.close()
        assert errors == [], f"the page raised: {errors}"


@pytest.fixture(params=["recorded"])
def sitting_page(browser, tmp_path, request, monkeypatch):
    """A page on a review sitting with two cases: each recorded with a mark
    on every finding, blank, or signed by a central review. A native dialog
    of the browser fails the test."""
    from tests.test_sitting_feedback import (
        CASE,
        OTHER,
        OWN_LIST,
        central_review,
        tree_for,
    )
    from webapp import sitting

    # No GitHub login, on every machine: a contribution takes the browser
    # route, which asks for an author and opens no pull request.
    monkeypatch.setattr(sitting, "_gh_login", lambda root: "")
    tree = tree_for(tmp_path)
    if request.param == "signed":
        central_review(tree, cases=(CASE, OTHER))
    session = sitting.build_session(
        tree,
        sitting.LOCAL_SUBMITTER,
        "anonymous",
        None,
        drafts=tree.parent / "state" / "reviews",
    )
    with contextmanager(serve)(sitting.create_app(session)) as base:
        context = _new_context(browser, base)
        opened = context.new_page()
        errors: list[str] = []
        opened.on("pageerror", lambda error: errors.append(str(error)))
        opened.on("dialog", lambda dialog: errors.append(f"dialog: {dialog.message}"))
        opened.goto(f"/?key={session.start_key}")
        opened.wait_for_selector("#cases li button")
        for case in (CASE, OTHER) if request.param == "recorded" else ():
            opened.evaluate(
                """async ([id, own]) => {
                  const {revision} = await post("/api/own-list", {case: id, items: own})
                    .then((r) => r.json());
                  const two = await fetch("/api/part-two?case=" + id, {headers})
                    .then((r) => r.json());
                  const marks = Object.fromEntries(
                    two.marks.map((t) => [t.fingerprint, "agree"]));
                  await post("/api/finish",
                    {case: id, revision, marks, missing: [], notes: ""});
                }""",
                [case, OWN_LIST],
            )
        opened.reload()
        opened.wait_for_selector("#cases li button")
        yield opened, session, (CASE, OTHER)
        context.close()
        assert errors == [], f"the page raised: {errors}"


def _open_case(page, case: str) -> None:
    page.click(f'#cases li[data-case="{case}"] button')
    page.wait_for_function(
        "id => current === id"
        " && document.querySelectorAll('select[data-finding]').length > 0"
        " && [...document.querySelectorAll('select[data-finding]')]"
        ".every((s) => s.value)",
        arg=case,
    )


def test_the_sitting_names_each_framework_by_its_display_name(sitting_page):
    page, _, (case, _) = sitting_page
    _open_case(page, case)
    labels = page.locator("#frameworkPicker label").all_inner_texts()
    assert labels
    assert set(labels) <= set(DISPLAY_NAMES.values())
    assert registry_labels(" ".join(labels)) == []


def test_a_reset_that_answers_after_another_case_opens_clears_only_its_case(
    sitting_page,
):
    page, session, (case, other) = sitting_page
    held: list = []
    page.route("**/api/reset", lambda route: held.append(route))
    _open_case(page, case)
    page.click("#resetReview")
    confirmation(page).get_by_role("button", name="Reset the answers").click()
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    _open_case(page, other)
    with (
        page.expect_response("**/api/rail"),
        page.expect_response("**/api/reset") as answered,
    ):
        held[0].continue_()
    assert answered.value.ok, answered.value.text()
    assert all(
        page.eval_on_selector_all("select[data-finding]", "s => s.map((x) => x.value)")
    )
    assert session.draft(other).marks


def _open_submit(page) -> None:
    """Open the contribution stage, with an author for the browser route."""
    page.evaluate("openSubmit()")
    page.wait_for_selector("#submit:enabled")
    page.fill("#githubAuthor", "web-reviewer")


def _hold(page, path: str) -> list:
    """Hold each request to ``path``, and return the held routes."""
    held: list = []
    page.route(path, lambda route: held.append(route))
    return held


def _wait_for(page, held: list) -> None:
    for _ in range(250):
        if held:
            return
        page.wait_for_timeout(20)
    raise AssertionError("no request was held")


def test_a_record_that_answers_after_another_case_opens_leaves_it(sitting_page):
    page, _, (case, other) = sitting_page
    held = _hold(page, "**/api/finish")
    _open_case(page, case)
    page.click("#finish")
    _wait_for(page, held)
    _open_case(page, other)
    with page.expect_response("**/api/rail"):
        held[0].continue_()
    assert page.is_hidden("#done")
    page.wait_for_selector("#finish:enabled")


def test_a_mark_change_during_a_record_keeps_its_button_off(sitting_page):
    page, _, (case, _) = sitting_page
    held = _hold(page, "**/api/finish")
    _open_case(page, case)
    page.click("#finish")
    _wait_for(page, held)
    page.select_option("select[data-finding] >> nth=0", "unsure")
    assert page.is_disabled("#finish")
    held[0].continue_()
    page.wait_for_selector("#finish:enabled")


@pytest.mark.parametrize("sitting_page", ["blank"], indirect=True)
def test_a_lock_that_answers_after_another_case_opens_leaves_it(sitting_page):
    page, session, (case, other) = sitting_page
    held = _hold(page, "**/api/own-list")
    page.click(f'#cases li[data-case="{case}"] button')
    page.wait_for_function("id => current === id", arg=case)
    page.fill("#own", "a spoofed device\nanother line of my own list")
    page.click("#lock")
    _wait_for(page, held)
    page.click(f'#cases li[data-case="{other}"] button')
    page.wait_for_function("id => current === id", arg=other)
    with page.expect_response("**/api/rail"):
        held[0].continue_()
    assert not page.evaluate("document.getElementById('own').readOnly")
    assert session.draft(case).own_list


@pytest.mark.parametrize("sitting_page", ["signed"], indirect=True)
def test_a_late_read_only_case_leaves_the_case_opened_after_it(sitting_page):
    page, _, (case, other) = sitting_page
    _count_reads(page, "/api/read-only")
    held = _hold(page, f"**/api/read-only?case={case}")
    page.click(f'#cases li[data-case="{case}"] button')
    _wait_for(page, held)
    page.click(f'#cases li[data-case="{other}"] button')
    page.wait_for_function(
        "() => document.getElementById('readOnlyDocument').textContent"
    )
    shown = page.inner_text("#readOnlyTitle")
    held[0].continue_()
    page.wait_for_function("() => window.readsDone >= 2")
    assert page.inner_text("#readOnlyTitle") == shown


def test_a_stage_redraw_during_a_contribution_keeps_submit_off(sitting_page):
    page, _, _ = sitting_page
    held = _hold(page, "**/api/contribute")
    _open_submit(page)
    page.click("#submit")
    _wait_for(page, held)
    page.evaluate("loadStage()")
    assert page.is_disabled("#submit")
    held[0].fulfill(status=409, json={"detail": "Contribution needs attention"})
    page.wait_for_selector("#submit:enabled")


def test_a_record_that_fails_to_send_gives_its_button_back(sitting_page):
    page, _, (case, _) = sitting_page
    page.route("**/api/finish", lambda route: route.abort())
    _open_case(page, case)
    page.click("#finish")
    page.wait_for_selector("#saveStatus:has-text('connection was interrupted')")
    assert page.is_enabled("#finish")


def test_a_cancelled_pick_drops_an_earlier_read(page):
    page.goto("/files")
    page.evaluate(
        """() => {
          const read = textFile.read;
          let open;
          window.releaseFirst = () => open();
          textFile.read = async (...args) => {
            await new Promise((resolve) => { open = resolve; });
            const out = await read(...args);
            setTimeout(() => { window.firstDone = true; }, 0);
            return out;
          };
        }"""
    )
    upload_to_files(page, "slow.txt", "slow\n")
    page.wait_for_function("() => typeof window.releaseFirst === 'function'")
    page.evaluate(
        """() => {
          const input = document.getElementById("file-input");
          Object.defineProperty(input, "files", {value: [], configurable: true});
          input.dispatchEvent(new Event("change"));
        }"""
    )
    page.evaluate("window.releaseFirst()")
    page.wait_for_function("() => window.firstDone")
    assert page.is_hidden("#upload-dialog")


def test_a_contribution_that_fails_to_send_gives_submit_back(sitting_page):
    page, _, _ = sitting_page
    page.route("**/api/contribute", lambda route: route.abort())
    _open_submit(page)
    page.click("#submit")
    page.wait_for_selector("#contributeStatus:has-text('connection was interrupted')")
    assert page.is_enabled("#submit")


def test_a_stop_that_fails_to_send_says_so(browser, hanging):
    context = _new_context(browser, hanging)
    page = context.new_page()
    page.goto("/")
    submitted(page, "Hangs")
    page.goto("/?view=analyses")
    page.route("**/stop", lambda route: route.abort())
    page.click('[aria-label="Stop Hangs"]')
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    page.wait_for_selector("#workspace-message:has-text('Not stopped')")
    page.wait_for_selector('[aria-label="Stop Hangs"]:enabled')
    context.close()


def test_a_stop_from_the_analysis_that_fails_to_send_says_so(browser, hanging):
    context = _new_context(browser, hanging)
    page = context.new_page()
    page.goto("/")
    submitted(page, "Hangs")
    page.goto("/?view=analyses")
    page.click("#analysis-rows a:text-is('Hangs')")
    page.wait_for_selector("#stop-run", state="visible")
    page.route("**/stop", lambda route: route.abort())
    page.click("#stop-run")
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    page.wait_for_selector("#workspace-message:has-text('Not stopped')")
    assert page.is_enabled("#stop-run")
    context.close()


def test_submit_follows_the_stage_after_a_contribution(sitting_page):
    page, _, _ = sitting_page
    held = _hold(page, "**/api/contribute")
    _open_submit(page)
    page.click("#submit")
    _wait_for(page, held)
    while rows := page.locator("#carrying button").count():
        page.locator("#carrying button").first.click()
        page.wait_for_function(
            "n => document.querySelectorAll('#carrying button').length < n",
            arg=rows,
        )
    held[0].fulfill(status=409, json={"detail": "Contribution needs attention"})
    page.wait_for_selector(
        "#contributeStatus:has-text('needs attention')", state="attached"
    )
    assert page.is_disabled("#submit")


@pytest.mark.parametrize(
    ("path", "button", "status"),
    [
        ("finish", "#finish", "#saveStatus"),
        ("contribute", "#submit", "#contributeStatus"),
    ],
)
def test_a_good_answer_that_is_not_json_says_so(sitting_page, path, button, status):
    page, _, (case, _) = sitting_page
    page.route(f"**/api/{path}", lambda route: route.fulfill(body="<html>oops</html>"))
    if path == "finish":
        _open_case(page, case)
    else:
        _open_submit(page)
    page.click(button)
    page.wait_for_selector(
        f"{status}:has-text('connection was interrupted')", state="attached"
    )
    assert page.is_enabled(button)


def test_the_list_keeps_stop_off_while_the_header_stops_the_run(browser, hanging):
    context = _new_context(browser, hanging)
    page = context.new_page()
    page.goto("/")
    submitted(page, "Hangs")
    page.goto("/?view=analyses")
    page.click("#analysis-rows a:text-is('Hangs')")
    page.wait_for_selector("#stop-run", state="visible")
    held = _hold(page, "**/stop")
    page.click("#stop-run")
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    _wait_for(page, held)
    page.click("#library-nav")
    page.wait_for_selector('[aria-label="Stop Hangs"]')
    assert page.is_disabled('[aria-label="Stop Hangs"]')
    held[0].fulfill(status=409, json={"message": "Not now."})
    page.wait_for_selector('[aria-label="Stop Hangs"]:enabled')
    context.close()


# --- an answer that is not JSON, and an answer that comes late ---------------

#: A refusal as a proxy words it: a plain error page, not the app's JSON.
ERROR_PAGE = {"status": 502, "body": "<html>Bad gateway</html>"}


def _answer_with_an_error_page(page, path: str) -> None:
    page.route(path, lambda route: route.fulfill(**ERROR_PAGE))


def _reload(page, case: str) -> None:
    page.reload()


def _press_case(page, case: str) -> None:
    page.click(f'#cases li[data-case="{case}"] button')


def _reset(page, case: str) -> None:
    page.click("#resetReview")
    confirmation(page).get_by_role("button", name="Reset the answers").click()


def _drop(page, case: str) -> None:
    page.locator("#carrying button").first.click()


def _preview(page, case: str) -> None:
    page.click("#showFiles")


@pytest.mark.parametrize(
    ("path", "stage", "act", "said"),
    [
        ("**/api/rail", None, _reload, "#left:has-text('did not load')"),
        ("**/api/part-one*", None, _press_case, "#partOne:has-text('did not load')"),
        ("**/api/part-two*", None, _press_case, "#ownHint:has-text('did not load')"),
        ("**/api/reset", "case", _reset, "#saveStatus:has-text('Not reset')"),
        ("**/api/drop", "submit", _drop, "#ready:has-text('Not changed')"),
        (
            "**/api/contribution-preview",
            "submit",
            _preview,
            "#contributeStatus:has-text('did not load')",
        ),
    ],
)
def test_a_sitting_refusal_that_is_not_json_says_so(
    sitting_page, path, stage, act, said
):
    page, _, (case, _) = sitting_page
    if stage == "case":
        _open_case(page, case)
    elif stage == "submit":
        _open_submit(page)
    _answer_with_an_error_page(page, path)
    act(page, case)
    page.wait_for_selector(said, state="attached")


def test_a_late_preview_stays_closed_after_the_author_changes(sitting_page):
    page, _, _ = sitting_page
    _count_reads(page, "/api/contribution-preview")
    held = _hold(page, "**/api/contribution-preview")
    _open_submit(page)
    page.click("#showFiles")
    _wait_for(page, held)
    page.fill("#githubAuthor", "another-reviewer")
    held[0].continue_()
    page.wait_for_function("() => window.readsDone >= 1")
    assert page.is_hidden("#filePreview")


def test_an_older_rail_answer_leaves_the_newer_rail(sitting_page):
    page, _, _ = sitting_page
    _count_reads(page, "/api/rail")
    held: list = []
    page.route(
        "**/api/rail",
        lambda route: held.append(route) if not held else route.fallback(),
    )
    page.evaluate("() => { loadRail(); }")
    _wait_for(page, held)
    page.evaluate("loadRail()")
    held[0].fulfill(json={"cases": [], "ready": 0})
    page.wait_for_function("() => window.readsDone >= 2")
    assert page.locator("#cases li").count() == 2


def test_the_last_case_pressed_owns_the_stage(sitting_page):
    """Each press saves the draft first. A press whose save answers late
    leaves the stage to the press after it."""
    page, _, (case, other) = sitting_page
    _open_case(page, case)
    held: list = []
    page.route(
        "**/api/draft",
        lambda route: held.append(route) if not held else route.fallback(),
    )
    page.fill("#notes", "an edit")
    _press_case(page, other)
    _wait_for(page, held)
    _press_case(page, case)
    with page.expect_response("**/api/draft"):
        held[0].continue_()
    page.wait_for_timeout(300)
    assert page.evaluate("current") == case
    _open_case(page, case)


def test_a_record_pressed_while_the_next_case_opens_leaves_it(sitting_page):
    """A press of a case saves the draft before the stage changes. A record
    pressed in that time waits for the save, and records the case that the
    stage shows then."""
    page, _, (case, other) = sitting_page
    _open_case(page, case)
    drafts: list = []
    page.route(
        "**/api/draft",
        lambda route: drafts.append(route) if not drafts else route.fallback(),
    )
    finishes = _hold(page, "**/api/finish")
    page.fill("#notes", "an edit")
    _press_case(page, other)
    _wait_for(page, drafts)
    page.click("#finish")
    page.wait_for_timeout(200)
    assert finishes == []
    drafts[0].continue_()
    _wait_for(page, finishes)
    sent = finishes[0].request.post_data_json
    assert (sent["case"], sent["notes"]) == (case, "an edit")
    page.wait_for_function("id => current === id", arg=other)
    with page.expect_response("**/api/rail"):
        finishes[0].continue_()
    page.wait_for_timeout(300)
    assert page.is_hidden("#done")


def test_a_record_keeps_its_stage_when_the_draft_save_of_two_presses_fails(
    sitting_page,
):
    """The save of an edit made during a record waits for the record, and two
    presses share it. It does not arrive, so the stage keeps its case."""
    page, _, (case, other) = sitting_page
    _open_case(page, case)
    finishes = _hold(page, "**/api/finish")
    page.click("#finish")
    _wait_for(page, finishes)
    drafts = _hold(page, "**/api/draft")
    page.fill("#notes", "an edit")
    _press_case(page, other)
    _press_case(page, other)
    page.wait_for_timeout(200)
    assert drafts == []
    with page.expect_response("**/api/rail"):
        finishes[0].continue_()
    page.wait_for_selector("#done", state="visible")
    _wait_for(page, drafts)
    with page.expect_event("requestfailed"):
        drafts[0].abort()
    page.wait_for_selector(_NOT_SAVED)
    assert len(drafts) == 1
    assert page.evaluate("current") == case


def _lose(route) -> None:
    route.abort()


def _refuse(route) -> None:
    route.fulfill(**ERROR_PAGE)


_NOT_SAVED = "#saveStatus:has-text('Your draft did not save.')"


@pytest.mark.parametrize("fail", [_lose, _refuse])
def test_a_press_whose_draft_save_fails_stays_on_the_case_and_says_so(
    sitting_page, fail
):
    """A press of another case saves the draft first. Where that save fails,
    the stage keeps its case and says that the draft did not save. The next
    press that saves moves on."""
    page, _, (case, other) = sitting_page
    _open_case(page, case)
    page.route("**/api/draft", fail)
    page.fill("#notes", "an edit")
    _press_case(page, other)
    page.wait_for_selector(_NOT_SAVED)
    assert "Try again." in page.inner_text("#saveStatus")
    assert page.evaluate("current") == case
    assert page.is_visible("#two")
    page.unroute("**/api/draft")
    _open_case(page, other)
    assert page.inner_text("#saveStatus") == ""


@pytest.mark.parametrize("fail", [_lose, _refuse])
def test_a_queued_draft_save_that_fails_says_so_until_a_save_lands(sitting_page, fail):
    page, _, (case, _) = sitting_page
    _open_case(page, case)
    page.route("**/api/draft", fail)
    page.fill("#notes", "a note")
    page.wait_for_selector(_NOT_SAVED)
    page.unroute("**/api/draft")
    with page.expect_response("**/api/draft") as saved:
        page.evaluate("saveDraft()")
    assert saved.value.ok
    page.wait_for_function(
        "() => document.getElementById('saveStatus').textContent === ''"
    )


@pytest.mark.parametrize("fail", [_lose, _refuse])
def test_the_guide_opens_and_says_that_the_draft_did_not_save(sitting_page, fail):
    page, _, (case, _) = sitting_page
    _open_case(page, case)
    page.route("**/api/draft", fail)
    page.fill("#notes", "an edit")
    page.click("#helpToggle")
    page.wait_for_selector(_NOT_SAVED)
    page.wait_for_selector("#guide", state="visible")
    assert page.evaluate("current") == case


def _hold_first(page, path: str) -> list:
    """Hold the first request to ``path``, and let the others go."""
    held: list = []
    page.route(path, lambda route: held.append(route) if not held else route.fallback())
    return held


def test_the_newest_edit_survives_a_late_save_and_a_move(sitting_page):
    """An edit made while a save is in flight goes in the next save, so the
    late save never lands on it. The move to another case waits for both."""
    page, session, (case, other) = sitting_page
    _open_case(page, case)
    held = _hold_first(page, "**/api/draft")
    page.fill("#notes", "edit A")
    _wait_for(page, held)
    page.fill("#notes", "edit B")
    _press_case(page, other)
    page.wait_for_timeout(800)
    assert page.evaluate("current") == case
    held[0].continue_()
    page.wait_for_function("id => current === id", arg=other)
    assert session.draft(case).notes == "edit B"
    _open_case(page, case)
    assert page.input_value("#notes") == "edit B"


def test_a_record_waits_for_the_save_in_flight(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    held = _hold_first(page, "**/api/draft")
    page.fill("#notes", "edit A")
    _wait_for(page, held)
    page.fill("#notes", "edit B")
    page.click("#finish")
    with page.expect_response("**/api/finish") as recorded:
        held[0].continue_()
    assert recorded.value.ok, recorded.value.text()
    page.wait_for_selector("#done", state="visible")
    page.wait_for_timeout(800)
    kept = session.draft(case)
    assert (kept.state, kept.notes) == ("finished", "edit B")
    assert page.inner_text("#saveStatus") == ""


def test_a_reset_waits_for_the_save_in_flight(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    held = _hold_first(page, "**/api/draft")
    page.fill("#notes", "edit A")
    _wait_for(page, held)
    _reset(page, case)
    with page.expect_response("**/api/reset") as reset:
        held[0].continue_()
    assert reset.value.ok, reset.value.text()
    page.wait_for_selector("#saveStatus:has-text('Answers reset')")
    kept = session.draft(case)
    assert (kept.state, kept.marks, kept.notes) == ("open", {}, "")


def test_a_case_opened_again_waits_for_its_record(sitting_page):
    """The record raises the revision, so a case opened again before its
    answer would hold an old one and lose the next save."""
    page, session, (case, other) = sitting_page
    _open_case(page, case)
    held = _hold(page, "**/api/finish")
    page.click("#finish")
    _wait_for(page, held)
    _open_case(page, other)
    _press_case(page, case)
    page.wait_for_timeout(300)
    assert page.is_hidden("#two")
    held[0].continue_()
    _open_case(page, case)
    with page.expect_response("**/api/draft") as saved:
        page.fill("#notes", "after the record")
    assert saved.value.ok, saved.value.text()
    assert session.draft(case).notes == "after the record"


def _older_tab(page, case: str) -> None:
    """Open ``case`` on ``page``, and make it the older tab."""
    _open_case(page, case)
    _save_in_a_newer_tab(page, case)


def _save_in_a_newer_tab(page, case: str) -> None:
    newer = page.context.new_page()
    newer.goto(page.url)
    newer.wait_for_selector("#cases li button")
    _open_case(newer, case)
    with newer.expect_response("**/api/draft") as saved:
        newer.fill("#notes", "the newer tab")
    assert saved.value.ok


def test_the_older_tab_is_refused_and_keeps_its_text(sitting_page):
    page, session, (case, other) = sitting_page
    _older_tab(page, case)
    sent = []
    page.on(
        "request", lambda r: sent.append(r) if r.url.endswith("/api/draft") else None
    )
    page.fill("#notes", "the older tab")
    page.wait_for_selector("#saveStatus:has-text('Copy your text')")
    page.fill("#notes", "the older tab, longer")
    page.wait_for_timeout(800)
    assert len(sent) == 1
    assert "Copy your text" in page.inner_text("#saveStatus")
    assert page.input_value("#notes") == "the older tab, longer"
    assert session.draft(case).notes == "the newer tab"

    _press_case(page, other)
    confirmation(page).get_by_role("button", name="Cancel").click()
    assert page.evaluate("current") == case
    assert page.input_value("#notes") == "the older tab, longer"
    assert len(sent) == 1

    _press_case(page, case)
    confirmation(page).get_by_role("button", name="Leave without them").click()
    page.wait_for_function(
        "() => document.getElementById('notes').value === 'the newer tab'"
    )
    _open_case(page, case)
    with page.expect_response("**/api/draft") as saved:
        page.fill("#notes", "both texts")
    assert saved.value.ok, saved.value.text()
    assert session.draft(case).notes == "both texts"


@pytest.mark.parametrize("press", ["#finish", "#resetReview"])
def test_an_older_tab_records_and_resets_nothing(sitting_page, press):
    page, session, (case, other) = sitting_page
    _older_tab(page, case)
    kept = session.draft(case)
    if press == "#finish":
        page.click(press)
    else:
        _reset(page, case)
    page.wait_for_selector("#saveStatus:has-text('Copy your text')")
    assert session.draft(case) == kept
    _open_case(page, other)


def test_an_older_tab_with_no_edit_moves_on(sitting_page):
    """A saved text is no edit, also after its box sends ``change`` on the way
    out of it."""
    page, _, (case, other) = sitting_page
    _open_case(page, case)
    page.click("#notes")
    with page.expect_response("**/api/draft"):
        page.keyboard.type("saved")
    _save_in_a_newer_tab(page, case)
    _open_case(page, other)


def test_a_filter_of_the_findings_saves_nothing(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    kept = session.draft(case)
    page.locator("#frameworkPicker input").first.click()
    page.wait_for_timeout(800)
    assert session.draft(case) == kept


@pytest.mark.parametrize("press", ["Drop", "Put back"])
def test_a_case_opened_during_a_change_of_the_stage_saves(sitting_page, press):
    page, session, (case, _) = sitting_page
    _open_submit(page)
    button = page.locator("#submitStage button", has_text=press)
    if press == "Put back":
        _drop(page, case)
        button.wait_for()
    held = _hold(page, f"**/api/{press.lower().replace(' ', '-')}")
    button.first.click()
    _wait_for(page, held)
    _press_case(page, case)
    page.wait_for_timeout(200)
    held[0].continue_()
    page.wait_for_selector("#two", state="visible")
    with page.expect_response("**/api/draft") as saved:
        page.fill("#notes", "typed")
    assert saved.value.ok, saved.value.text()
    assert session.draft(case).notes == "typed"


def _lose_the_answer(page, path: str) -> None:
    """Let the first request to ``path`` land, and lose its answer."""
    page.evaluate(
        """(lost) => {
          const real = window.fetch;
          window.fetch = async (url, sent) => {
            const answer = await real(url, sent);
            if (url !== lost) return answer;
            window.fetch = real;
            throw new TypeError("the answer did not arrive");
          };
        }""",
        path,
    )


def test_a_save_that_lost_its_answer_is_no_conflict(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    _lose_the_answer(page, "/api/draft")
    page.fill("#notes", "A")
    page.wait_for_selector(_NOT_SAVED)
    assert session.draft(case).notes == "A"
    page.fill("#notes", "AB")
    page.wait_for_function(
        "() => document.getElementById('saveStatus').textContent === ''"
    )
    page.wait_for_timeout(800)
    assert page.inner_text("#saveStatus") == ""
    assert session.draft(case).notes == "AB"


def test_a_record_that_lost_its_answer_is_recorded_again(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    before = session.draft(case).revision
    _lose_the_answer(page, "/api/finish")
    page.click("#finish")
    page.wait_for_selector("#saveStatus:has-text('Record the review again')")
    landed = session.draft(case).revision
    assert landed > before
    page.click("#finish")
    page.wait_for_selector("#done", state="visible")
    assert page.inner_text("#saveStatus") == ""
    kept = session.draft(case)
    assert (kept.state, kept.revision) == ("finished", landed + 1)


def test_a_reset_that_lost_its_answer_resets_again(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    _lose_the_answer(page, "/api/reset")
    _reset(page, case)
    page.wait_for_selector("#saveStatus:has-text('interrupted')")
    assert session.draft(case).marks == {}
    _reset(page, case)
    page.wait_for_selector("#saveStatus:has-text('Answers reset')")
    assert page.inner_text("#saveStatus") == "Answers reset"
    assert session.draft(case).marks == {}


def test_a_change_back_after_a_lost_save_is_saved(sitting_page):
    """The draft can hold the lost text, so the text from before it counts as
    an edit."""
    page, session, (case, other) = sitting_page
    _open_case(page, case)
    _lose_the_answer(page, "/api/draft")
    page.fill("#notes", "A")
    page.wait_for_selector(_NOT_SAVED)
    page.fill("#notes", "")
    _press_case(page, other)
    page.wait_for_function("id => current === id", arg=other)
    assert session.draft(case).notes == ""


def test_a_mark_changed_back_after_a_lost_save_is_saved(sitting_page):
    page, session, (case, other) = sitting_page
    _open_case(page, case)
    before = session.draft(case).marks
    _lose_the_answer(page, "/api/draft")
    page.select_option("select[data-finding] >> nth=0", "unsure")
    page.wait_for_selector(_NOT_SAVED)
    assert session.draft(case).marks != before
    page.select_option("select[data-finding] >> nth=0", "agree")
    _press_case(page, other)
    page.wait_for_function("id => current === id", arg=other)
    assert session.draft(case).marks == before


def test_a_change_back_during_a_record_is_saved(sitting_page):
    page, session, (case, other) = sitting_page
    _open_case(page, case)
    held = _hold(page, "**/api/finish")
    page.evaluate("() => { el('notes').value = 'A'; el('finish').click(); }")
    _wait_for(page, held)
    page.fill("#notes", "")
    _press_case(page, other)
    page.wait_for_timeout(300)
    assert page.evaluate("current") == case
    held[0].continue_()
    page.wait_for_function("id => current === id", arg=other)
    kept = session.draft(case)
    assert (kept.state, kept.notes) == ("finished", "")


def test_a_failed_save_that_did_not_land_is_sent_again(sitting_page):
    page, session, (case, other) = sitting_page
    _open_case(page, case)
    page.route("**/api/draft", lambda route: route.abort(), times=1)
    page.fill("#notes", "A")
    page.wait_for_selector(_NOT_SAVED)
    _press_case(page, other)
    page.wait_for_function("id => current === id", arg=other)
    assert session.draft(case).notes == "A"


def test_a_save_shows_a_record_whose_answer_was_lost(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    _reset(page, case)
    page.wait_for_selector("#finish:has-text('Record review')")
    for select in page.locator("select[data-finding]").all():
        select.select_option("agree")
    _lose_the_answer(page, "/api/finish")
    page.click("#finish")
    page.wait_for_selector("#saveStatus:has-text('Record the review again')")
    assert session.draft(case).state == "finished"
    page.fill("#notes", "after the record")
    page.wait_for_selector("#finish:has-text('Save changes')")
    page.wait_for_function(
        """(id) => document.querySelector(`#cases li[data-case="${id}"]`)
          .title.startsWith("Reviewed")""",
        arg=case,
    )


def test_a_lost_answer_hides_no_write_of_another_tab(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    _lose_the_answer(page, "/api/draft")
    page.fill("#notes", "A")
    page.wait_for_selector(_NOT_SAVED)
    _save_in_a_newer_tab(page, case)
    page.fill("#notes", "AB")
    page.wait_for_selector("#saveStatus:has-text('Copy your text')")
    assert session.draft(case).notes == "the newer tab"


def test_a_case_whose_draft_is_gone_lets_the_reader_leave(sitting_page):
    from evals.harness import sitting as sittings

    page, session, (case, other) = sitting_page
    _open_case(page, case)
    sittings.discard_draft(session.drafts, session.submitted_by, case)
    page.fill("#notes", "typed")
    page.wait_for_selector("#saveStatus:has-text('no draft holds that case')")
    _press_case(page, other)
    confirmation(page).get_by_role("button", name="Cancel").click()
    assert page.input_value("#notes") == "typed"
    _press_case(page, other)
    confirmation(page).get_by_role("button", name="Leave without them").click()
    page.wait_for_function("id => current === id", arg=other)


def test_a_record_clears_the_sentence_of_a_failed_save(sitting_page):
    page, session, (case, _) = sitting_page
    _open_case(page, case)
    page.route("**/api/draft", lambda route: route.abort(), times=1)
    page.fill("#notes", "A")
    page.wait_for_selector(_NOT_SAVED)
    # With no blur of the box, whose event also clears the sentence.
    page.evaluate("document.getElementById('finish').click()")
    page.wait_for_selector("#done", state="visible")
    assert page.inner_text("#saveStatus") == ""
    assert session.draft(case).notes == "A"


def test_a_drop_keeps_the_author_the_reader_typed(sitting_page):
    page, _, _ = sitting_page
    _open_submit(page)
    page.fill("#githubAuthor", "typed-author")
    rows = page.locator("#carrying button").count()
    with page.expect_response("**/api/contribution-status"):
        _drop(page, "")
    page.wait_for_function(
        "n => document.querySelectorAll('#carrying button').length < n", arg=rows
    )
    assert page.input_value("#githubAuthor") == "typed-author"


def _upload(page, name: str) -> None:
    upload_to_files(page, name, "Ana: hi")
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")


def test_an_older_files_answer_leaves_the_newer_list(page):
    """A delete and an upload each read the list again. The read of the
    delete answers last here, with a list that the upload made old."""
    page.goto("/files")
    _upload(page, "first.txt")
    page.wait_for_selector("#files-list td.name >> text=first.txt")
    _upload(page, "second.txt")
    page.wait_for_selector("#files-list td.name >> text=second.txt")
    _count_reads(page, "/workspace/files")
    held: list = []
    page.route(
        "**/workspace/files",
        lambda route: (
            held.append(route)
            if route.request.method == "GET" and not held
            else route.fallback()
        ),
    )
    page.locator("#files-list button").first.click()
    confirmation(page).locator("button.danger").click()
    _wait_for(page, held)
    _upload(page, "third.txt")
    page.wait_for_selector("#files-list td.name >> text=third.txt")
    held[0].fulfill(json=[])
    page.wait_for_function("() => window.readsDone >= 2")
    assert page.locator("#files-list td.name").count() == 2


def test_a_kept_file_whose_answer_is_not_json_closes_the_dialog(page):
    page.goto("/files")
    upload_to_files(page, "kept.txt", "Ana: hi")
    page.wait_for_selector("#upload-dialog[open]")
    page.route(
        "**/workspace/files",
        lambda route: (
            route.fulfill(body="<html>ok</html>")
            if route.request.method == "POST"
            else route.fallback()
        ),
    )
    page.click("#upload-save")
    page.wait_for_selector("#files-notice:has-text('“kept.txt” is in Files.')")
    assert page.is_hidden("#upload-dialog")


def test_a_list_answer_that_is_not_json_says_so_in_plain_words(page):
    page.goto("/")
    page.route("**/workspace/runs", lambda route: route.fulfill(body="<html></html>"))
    page.click("#library-nav")
    page.wait_for_selector(
        "#workspace-message:has-text('Could not load analyses. Try again.')"
    )


def test_an_analysis_answer_that_is_not_json_says_so_in_plain_words(page):
    page.goto("/")
    submitted(page, "Read me")
    page.goto("/?view=analyses")
    page.route("**/workspace/runs/*", lambda route: route.fulfill(body="<html></html>"))
    page.click("#analysis-rows a:text-is('Read me')")
    page.wait_for_selector(
        "#workspace-message:has-text('Could not load this analysis. Try again.')"
    )


def _hanging_list(browser, hanging):
    """A page on the list of a run that hangs."""
    context = _new_context(browser, hanging)
    page = context.new_page()
    page.goto("/")
    submitted(page, "Hangs")
    page.goto("/?view=analyses")
    page.wait_for_selector('[aria-label="Stop Hangs"]')
    return context, page


def test_a_late_stop_answer_keeps_the_ticks_the_sort_and_a_rename(browser, hanging):
    context, page = _hanging_list(browser, hanging)
    page.check('[aria-label="Select Hangs"]')
    page.click('[data-sort="name"]')
    held = _hold(page, "**/stop")
    page.click('[aria-label="Stop Hangs"]')
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    _wait_for(page, held)
    page.click('[aria-label="Rename Hangs"]')
    page.fill('[aria-label="New name for Hangs"]', "Hangs no")
    _count_reads(page, "/workspace/runs")
    held[0].continue_()
    page.wait_for_function("() => window.readsDone >= 1")
    assert page.input_value('[aria-label="New name for Hangs"]') == "Hangs no"
    page.press('[aria-label="New name for Hangs"]', "Escape")
    page.wait_for_selector("#analysis-rows .badge:text-is('Stopped')")
    assert page.is_checked('[aria-label="Select Hangs"]')
    assert page.get_attribute("#sort-name", "aria-sort") == "ascending"
    context.close()


def test_a_rename_that_loses_its_connection_says_so_and_the_list_draws(
    browser, hanging
):
    context, page = _hanging_list(browser, hanging)
    page.route("**/title", lambda route: route.abort())
    page.click('[aria-label="Rename Hangs"]')
    page.fill('[aria-label="New name for Hangs"]', "Hangs no")
    page.press('[aria-label="New name for Hangs"]', "Enter")
    page.wait_for_selector("#workspace-message:has-text('Not renamed')")
    assert page.locator('[aria-label="New name for Hangs"]').count() == 0
    assert page.locator("#analysis-rows a:text-is('Hangs')").count() == 1
    context.close()


def test_a_rename_that_ends_leaves_a_later_rename_open(browser, hanging):
    context, page = _hanging_list(browser, hanging)
    page.click('[aria-label="Stop Hangs"]')
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    page.wait_for_selector("#analysis-rows .badge:text-is('Stopped')")
    page.goto("/")
    submitted(page, "Other")
    page.goto("/?view=analyses")
    page.wait_for_selector('[aria-label="Rename Other"]')
    held = _hold(page, "**/title")
    page.click('[aria-label="Rename Hangs"]')
    page.fill('[aria-label="New name for Hangs"]', "Hangs no")
    page.press('[aria-label="New name for Hangs"]', "Enter")
    _wait_for(page, held)
    page.click('[aria-label="Rename Other"]')
    page.fill('[aria-label="New name for Other"]', "Other no")
    with page.expect_response("**/title"):
        held[0].continue_()
    page.wait_for_timeout(300)
    assert page.input_value('[aria-label="New name for Other"]') == "Other no"
    page.unroute("**/title")
    page.press('[aria-label="New name for Other"]', "Enter")
    page.wait_for_selector("#analysis-rows a:text-is('Other no')")
    assert page.locator("#analysis-rows a:text-is('Hangs no')").count() == 1
    context.close()


@pytest.mark.parametrize("lost", ["no answer", "an answer that is not JSON"])
def test_a_start_with_no_readable_answer_says_to_check_the_run(page, lost):
    pause(page)

    def lose(route):
        if lost == "no answer":
            route.abort()
        else:
            route.fulfill(body="<html></html>")

    page.route(
        "**/answer/*",
        lambda route: (
            lose(route) if route.request.method == "POST" else route.fallback()
        ),
    )
    if lost == "no answer":
        page.route("**/workspace/runs/*", lambda route: route.abort())
    page.click("#continue")
    page.wait_for_selector("#answer-problem:has-text('check whether it started')")
    assert page.is_enabled("#continue")


def _takes_no_press(page, selector: str) -> bool:
    """Whether a press on ``selector`` reaches nothing, as on an inert part."""
    from playwright.sync_api import TimeoutError as NoPress

    try:
        page.click(selector, timeout=500)
    except NoPress:
        return True
    return False


_REFUSED = {
    "status": 503,
    "content_type": "application/json",
    "body": '{"message": "The service is busy. Try again."}',
}


def test_the_controls_take_no_input_while_a_submission_starts(zoned_page):
    """From the press of Start to the answer, the Controls of the form take no
    press. A refusal gives them back."""
    page = zoned_page
    keep_control(page, "First", {"type": "application"})
    page.goto("/")
    page.wait_for_selector("#controls-offer:not([hidden])")
    page.fill("#description", "A web app talks to a database.")
    page.fill("#analysis-name", "Controls analysis")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    held = _hold(page, "**/analyze")
    page.click("#go")
    _wait_for(page, held)
    assert _takes_no_press(page, "#controls-choose")
    assert page.is_hidden("#controls-dialog")
    held[0].fulfill(**_REFUSED)
    page.wait_for_selector("#problem:has-text('The service is busy')")
    page.click("#controls-choose")
    page.wait_for_selector("#controls-dialog[open]")


def _start(page) -> None:
    page.click("#continue")


def _amend(page) -> None:
    page.click(".amend summary")
    page.fill(".amend textarea", "The database is encrypted.")
    page.click(".amend button")


@pytest.mark.parametrize(
    ("path", "press"), [("**/answer/*", _start), ("**/amend/*", _amend)]
)
def test_the_controls_take_no_input_while_a_pause_ends(zoned_page, path, press):
    """From the press that can end the pause to its answer, the Controls of
    the pause take no press, so no change goes to a run that ended. A refusal
    gives them back."""
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    submit_with_controls(page)
    held = _hold(page, path)
    press(page)
    _wait_for(page, held)
    assert _takes_no_press(page, f"#offer-{first}")
    held[0].fulfill(**_REFUSED)
    page.wait_for_selector("#answer-problem:has-text('The service is busy')")
    page.unroute(path)
    assert "control_scopes" in save_offer(page, lambda: page.click(f"#offer-{first}"))


def test_a_control_change_behind_the_hold_goes_to_no_run(zoned_page):
    """A change that an event of a script makes while Start is in flight waits
    for the start. Where the start ended the pause, the paused run takes no
    save."""
    page = zoned_page
    first = keep_control(page, "First", {"type": "application"})
    submit_with_controls(page)
    held = _hold_answers(page)
    page.click("#continue")
    _wait_for(page, held)
    page.dispatch_event(f"#offer-{first}", "click")
    with page.expect_response(_post_to_answer):
        held[0].continue_()
    page.wait_for_url("**/report/**")
    assert len(held) == 1


@pytest.mark.settings_page
def test_a_settings_save_whose_answer_is_not_json_says_to_reload(browser, tmp_path):
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(tmp_path, hand_written())
    timeout = '[data-key="resilience.max_active_jobs"]'
    for url in serve(app):
        page, errors = opened(browser, url + "/settings")
        page.route(
            "**/settings",
            lambda route: (
                route.fulfill(body="<html></html>")
                if route.request.method == "POST"
                else route.fallback()
            ),
        )
        page.locator(f"{timeout} input").fill("4")
        save_settings(page)
        page.wait_for_selector("#save-errors", state="visible")
        said = page.locator("#save-errors").inner_text()
        page.close()
    assert errors == [], f"the settings page raised: {errors}"
    assert "Reload the page" in said


def test_the_review_pages_say_that_a_read_failed(browser, tmp_path):
    from tests import test_review_app as review
    from webapp.review import build_review_session, create_app

    session = build_review_session(
        [[review.STEADY]],
        voter="ada",
        ledger_path=tmp_path / "votes",
        configs={review.STEADY.case: "engine-1.2.3"},
    )
    said = {"/": "#counts", "/review": "#left"}
    for url in serve(create_app(session)):
        for path, line in said.items():
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
            page.route("**/api/*", lambda route: route.fulfill(**ERROR_PAGE))
            page.goto(f"{url}{path}?key={session.start_key}")
            page.wait_for_selector(f"{line}:has-text('did not load')")
            page.close()
            assert errors == [], f"{path} raised: {errors}"


@pytest.fixture
def served_app(tiers):
    """The first-run app and its base URL, for a test that ends and starts
    Sessions."""
    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    for url in serve(app):
        yield app, url


#: What :func:`test_a_session_end_keeps_the_typed_form_for_the_same_account`
#: types into each part of the form, as the page shows it after a login.
TYPED_FORM = {
    "name": "Kept analysis",
    "description": "A web app talks to a database.",
    "transcript": "call.txt",
    "frameworks": ["stride", "asvs"],
    "level": "2",
    "ask": False,
    "files": ["network.mmd"],
    "controls": "1 ticked: Kept.",
}


#: A kept entry of the shape that the form page writes, for the account of
#: the seeded Session.
KEPT_ENTRY = {
    "account": "operator",
    "name": "Kept analysis",
    "description": "A web app talks to a database.",
    "frameworks": [],
    "ask": True,
    "answersFrom": "",
    "ownerFiles": [],
    "diagrams": [],
    "controls": None,
    "uploads": {},
    "dropped": [],
}


def typed_form(page) -> dict:
    """Each part of the form as the page shows it."""
    chosen = page.locator("#chosen-files li")
    return {
        "name": page.input_value("#analysis-name"),
        "description": page.input_value("#description"),
        "transcript": page.inner_text("#transcript-name")
        if page.is_visible("#transcript-note")
        else "",
        "frameworks": [
            box.get_attribute("value")
            for box in page.locator('input[name="framework"]:checked').all()
        ],
        "level": page.input_value('select[data-option="level"]'),
        "ask": page.is_checked("#ask"),
        "files": [
            line.inner_text().split(" · ")[0][len("File: ") :] for line in chosen.all()
        ],
        "controls": page.inner_text("#controls-summary")
        if page.is_visible("#controls-summary")
        else "",
    }


@pytest.mark.parametrize(("owner", "kept"), [("operator", True), ("another", False)])
def test_a_session_end_keeps_the_typed_form_for_the_same_account(
    browser, served_app, owner, kept
):
    """ADR 0139: a refused submit sends the person to the login and keeps the
    typed form in the tab: the name, the description, an upload, the
    frameworks and their options, the questions box, the earlier analysis,
    the chosen Owner Files and the ticked Controls. A new login of the same
    account gets each part back and submits the body that was refused; a
    login of another account gets none."""
    app, url = served_app
    context = _new_context(browser, url)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/files")
    page.wait_for_selector("#files-empty", state="visible")
    upload_to_files(page, "network.mmd", "flowchart LR\n    user --> app\n")
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    page.wait_for_selector("#files-list tr")
    page.goto("/")
    keep_control(page, "Kept", {"type": "application"})
    dropped = keep_control(page, "Dropped", {"type": "application"})
    earlier = page.evaluate(
        """async () => (await (await fetch("/analyze", {method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({name: "Earlier", frameworks: [{name: "stride", options: {}}],
            sources: [{kind: "description", label: "Description",
              text: "A web app talks to a database."}]})})).json()).run"""
    )
    page.reload()
    page.wait_for_selector(f"#answers-from option[value='{earlier}']", state="attached")
    page.select_option("#answers-from", earlier)
    page.wait_for_selector("#controls-offer:not([hidden])")
    page.click("#controls-choose")
    page.uncheck(f"#control-{dropped}")
    page.click("#controls-done")
    page.fill("#analysis-name", TYPED_FORM["name"])
    page.fill("#description", TYPED_FORM["description"])
    upload_from_computer(page, "call.txt", b"Ana: hi")
    page.wait_for_selector("#transcript-note:not([hidden])")
    choose_from_files(page)
    open_frameworks(page)
    for framework in TYPED_FORM["frameworks"]:
        page.check(f'input[name="framework"][value="{framework}"]')
    page.select_option('select[data-option="level"]', TYPED_FORM["level"])
    close_frameworks(page)
    page.uncheck("#ask")
    assert typed_form(page) == TYPED_FORM
    # The form's read of the Controls turns Go on; it must land before the
    # Session ends, or the read is refused too.
    page.wait_for_selector("#go:enabled")
    end_sessions(app)
    with page.expect_request("**/analyze") as refused:
        page.click("#go")
    page.wait_for_url("**/login")
    log_in_as(app, owner)
    page.goto("/")
    page.wait_for_selector("#go:enabled")
    if kept:
        page.wait_for_selector("#chosen-files li:has-text('network.mmd')")
        page.wait_for_function(
            "run => document.getElementById('answers-from').value === run",
            arg=earlier,
        )
    restored = typed_form(page)
    note = page.text_content("#problem") or ""
    resent = None
    if kept:
        with page.expect_request("**/analyze") as posted:
            page.click("#go")
        resent = posted.value.post_data_json
    context.close()
    assert errors == []
    if kept:
        assert restored == TYPED_FORM
        assert resent == refused.value.post_data_json
        assert resent["answers_from"] == earlier
    else:
        assert restored == {
            "name": "",
            "description": "",
            "transcript": "",
            "frameworks": [],
            "level": "1",
            "ask": True,
            "files": [],
            "controls": "",
        }
    assert ("kept your form" in note) is kept


def test_a_session_end_keeps_the_choice_to_continue_without_controls(
    browser, served_app
):
    """ADR 0139: a person whose Controls did not load chose to continue
    without them. After a new login of the same account, the form still has
    no Control ticked, as in the submit that the session end refused."""
    app, url = served_app
    context = _new_context(browser, url)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    keep_control(page, "Kept", {"type": "application"})
    page.route("**/workspace/controls", lambda route: route.abort())
    page.reload()
    page.click("#controls-skip")
    page.fill("#analysis-name", "Kept analysis")
    page.fill("#description", "A web app talks to a database.")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    page.unroute("**/workspace/controls")
    end_sessions(app)
    page.click("#go")
    page.wait_for_url("**/login")
    log_in_as(app, "operator")
    page.goto("/")
    page.wait_for_selector("#go:enabled")
    summary = page.inner_text("#controls-summary")
    with page.expect_request("**/analyze") as posted:
        page.click("#go")
    sent = posted.value.post_data_json
    context.close()
    assert errors == []
    assert summary == "None ticked."
    assert "controls" not in sent


@pytest.mark.parametrize(
    ("entry", "restored"),
    [
        (KEPT_ENTRY, True),
        ({"account": "operator", "name": "Old", "description": "Old text."}, False),
        (
            {**KEPT_ENTRY, "uploads": {"transcript": {"text": 1, "name": "call.txt"}}},
            False,
        ),
    ],
)
def test_a_kept_entry_restores_only_in_the_shape_the_page_writes(
    browser, served_app, entry, restored
):
    """ADR 0139: the page restores a kept entry of the shape that it writes,
    and drops an entry of another shape whole. No part of a dropped entry
    comes back, and the page does not say that it kept the form."""
    _, url = served_app
    context = _new_context(browser, url)
    context.add_init_script(
        f"sessionStorage.setItem('katra-kept-form', {json.dumps(json.dumps(entry))});"
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    page.wait_for_selector("#go:enabled")
    name = page.input_value("#analysis-name")
    note = page.text_content("#problem") or ""
    context.close()
    assert errors == []
    assert name == (KEPT_ENTRY["name"] if restored else "")
    assert ("kept your form" in note) is restored


def test_a_session_end_keeps_the_form_without_an_upload_the_tab_has_no_room_for(
    browser, served_app
):
    """ADR 0139: where the tab storage refuses an upload's text, the page
    keeps the rest of the form and says which upload to add again."""
    app, url = served_app
    context = _new_context(browser, url)
    # The tab storage refuses each entry that holds the upload's text.
    context.add_init_script(
        """const put = Storage.prototype.setItem;
        Storage.prototype.setItem = function (key, value) {
          if (String(value).includes("Ana: hi")) {
            throw new DOMException("full", "QuotaExceededError");
          }
          return put.call(this, key, value);
        };"""
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    page.fill("#analysis-name", "Kept analysis")
    upload_from_computer(page, "call.txt", b"Ana: hi")
    page.wait_for_selector("#transcript-note:not([hidden])")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    page.wait_for_selector("#go:enabled")
    end_sessions(app)
    page.click("#go")
    page.wait_for_url("**/login")
    log_in_as(app, "operator")
    page.goto("/")
    page.wait_for_selector("#go:enabled")
    name = page.input_value("#analysis-name")
    upload_shown = page.is_visible("#transcript-note")
    note = page.inner_text("#problem")
    context.close()
    assert errors == []
    assert name == "Kept analysis"
    assert not upload_shown
    assert "It could not keep the uploaded transcript. Add it again." in note


# ---- The administrator's pages (#2438) -------------------------------------

#: A value that a member controls, which spells markup, a script and a
#: ``javascript:`` link. Each administrator page shows it as text.
HOSTILE = '<img src=x onerror="window.ran=1"><a href="javascript:window.ran=1">x</a>'
#: An issuer that spells markup and that the Sign-in page admits:
#: an ``https`` URL with no query and no fragment.
HOSTILE_ISSUER = f"https://{HOSTILE}"


def shows_as_text(page, pairs: dict[str, str]) -> None:
    """Assert that :data:`HOSTILE` shows as text on ``page``. ``pairs`` maps
    each locator that shows it to the name of its field and page. Each
    locator shows the text and holds no markup of it, then the whole page
    holds no markup of it and ran no script of it."""
    for where, pair in pairs.items():
        shown = page.locator(where)
        assert HOSTILE in shown.inner_text(), f"{pair}: the text is not shown"
        assert shown.locator("img[src=x]").count() == 0, f"{pair}: an img element"
        assert shown.locator("a[href^='javascript:']").count() == 0, f"{pair}: a link"
    named = "; ".join(pairs.values())
    assert page.locator("img[src=x]").count() == 0, f"{named}: an img in the page"
    assert page.locator("a[href^='javascript:']").count() == 0, (
        f"{named}: a link in the page"
    )
    assert page.evaluate("window.ran") is None, f"{named}: a script ran"


def test_a_member_s_hostile_fields_run_no_script_on_an_administrator_s_pages(
    browser, tiers
):
    """ADR 0149: an administrator opens a member's work. Each field that the
    member controls stays text: the account name, the analysis name, an
    Owner File name, a Control name and an answer, on each page and on the
    report."""
    from urllib.parse import urlsplit

    from sqlalchemy import update

    from katra.sql_store import accounts as accounts_table
    from tests.factories import in_thread, seed_login

    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    served = serve(app)
    url = next(served)
    gate = app.state.access
    admin = in_thread(seed_login(gate.tables.accounts, "operator"))
    member = in_thread(seed_login(gate.tables.accounts, "bob", role="member"))
    app.state.test_session = member

    async def rename():
        async with gate.tables.accounts._transaction(writes=True) as connection:
            await connection.execute(
                update(accounts_table)
                .where(accounts_table.c.owner_id == "bob")
                .values(name=HOSTILE)
            )

    in_thread(rename())
    context = _new_context(browser, url)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto("/files")
        page.wait_for_selector("#files-empty", state="visible")
        upload_to_files(page, f"{HOSTILE}.txt", "Ana: hi")
        page.wait_for_selector("#upload-dialog[open]")
        page.click("#upload-save")
        page.wait_for_selector("#files-list tr")
        from tests.test_webapp_controls_page import body as control_body

        page.goto("/")
        made = page.evaluate(
            """async (body) => (await fetch("/workspace/controls", {method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(body)})).status""",
            control_body(name=HOSTILE),
        )
        assert made == 201
        body = page.evaluate(
            """async () => ({
              files: (await (await fetch("/workspace/files")).json()).map((f) => f.id),
              controls: (await (await fetch("/workspace/controls")).json())
                .map((c) => c.id),
            })"""
        )
        from tests.test_webapp import posted

        sent = posted("A web app talks to a database.") | {
            "name": HOSTILE,
            "questions": True,
            "owner_files": body["files"],
            "controls": body["controls"],
        }
        run = page.evaluate(
            """async (body) => (await (await fetch("/analyze", {method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(body)})).json()).run""",
            sent,
        )
        page.goto(f"/?run={run}")
        page.wait_for_selector("#asked", state="visible")
        open_groups(page)
        field = page.locator("#list input[type=text]:visible").first
        field.fill(HOSTILE)
        field.press("Tab")
        saved(page)

        app.state.test_session = admin
        page.goto("/accounts")
        made = page.evaluate(
            """async ([name, framework]) => {
              const send = {"Content-Type": "application/json"};
              const team = (await (await fetch("/teams", {method: "POST",
                headers: send, body: JSON.stringify({name})})).json()).id;
              await fetch(`/teams/${team}/members/bob`, {method: "PUT"});
              const {revision} = await (await fetch("/frameworks/list")).json();
              return (await fetch("/frameworks", {method: "POST", headers: send,
                body: JSON.stringify({revision, restrictions: {[framework]: {
                teams: [team], accounts: ["bob"]}}})})).status;
            }""",
            [HOSTILE, CARRIED[-1]],
        )
        assert made == 200
        for path, ready in (
            ("/accounts?tab=teams", "#teams .team"),
            ("/frameworks", "#frameworks .audience-entry"),
            ("/accounts", "#accounts-list tr"),
            ("/accounts/bob", "#account:not([hidden])"),
            ("/?view=analyses&account=bob", "#analysis-list a"),
            (f"/?run={run}", "#asked"),
        ):
            page.goto(path)
            page.wait_for_selector(ready)
            page.wait_for_load_state("networkidle")
            shows_as_text(page, {"main": f"the member's fields on {path}"})

        # The member starts the analysis, and the administrator opens the report.
        app.state.test_session = member
        page.goto(f"/?run={run}")
        page.click("#continue")
        page.wait_for_url("**/report/**")
        report = urlsplit(page.url).path
        app.state.test_session = admin
        page.goto(report)
        page.wait_for_selector("#report-view")
        page.wait_for_load_state("networkidle")
        # The page text of this report holds no account name and no answer:
        # the value shows only in the parts that ``parts`` names.
        parts = {
            "#sysname": "the analysis name on the report",
            ".controls-section td.name": "the Control name on the report",
            "#report-facts": "the Owner File name on the report",
        }
        shown = page.locator("body").text_content() or ""
        assert shown.count(HOSTILE) == len(parts), (
            "the report shows a stored string outside the named parts"
        )
        shows_as_text(page, parts)
    finally:
        context.close()
        next(served, None)
    assert errors == [], f"the page raised: {errors}"


def test_the_audit_page_lists_filters_and_checks_the_chain(browser, tiers):
    """ADR 0145: the Audit page lists the records of the last 24 hours as
    text, filters them, sets the export to the same filter, and checks the
    chain. A changed record gives the banner on the next page."""
    from katra.audit import Actor, AuditEntry
    from tests.factories import in_thread
    from tests.test_audit import tampered

    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    served = serve(app)
    url = next(served)
    accounts = app.state.access.tables.accounts
    [hostile] = in_thread(
        app.state.access.tables.audit_records.audit(
            AuditEntry(
                event="login_refused",
                outcome="refused",
                actor=Actor(name=HOSTILE, client_address="192.0.2.7"),
                detail={"reason": HOSTILE},
            )
        )
    )
    # A record of a linked identity names its issuer and its sub.
    in_thread(
        app.state.access.tables.audit_records.audit(
            AuditEntry(
                event="principal_linked",
                outcome="allowed",
                actor=Actor(issuer=HOSTILE_ISSUER, sub=HOSTILE),
            )
        )
    )
    page, errors = opened(browser, url + "/audit")
    try:
        page.wait_for_selector("#audit-list tr td")
        page.wait_for_load_state("networkidle")
        refused = '#audit-list tr:has(td:text-is("Login refused"))'
        linked = '#audit-list tr:has(td:text-is("Principal linked"))'
        shows_as_text(
            page,
            {
                refused: "an actor name and a reason on /audit",
                linked: "an issuer and a sub on /audit",
            },
        )
        assert HOSTILE_ISSUER in page.inner_text(linked)
        assert page.input_value("#filter-since"), "the list opens on a start time"
        # The event filter lists each event once, in its group, after the
        # option for each event.
        from webapp.audit_page import event_groups

        assert page.eval_on_selector(
            "#filter-event", "s => [s.options[0].value, s.options[0].text]"
        ) == ["", "Each event"]
        shown_groups = page.eval_on_selector_all(
            "#filter-event optgroup",
            "groups => groups.map(g => [g.label,"
            " [...g.querySelectorAll('option')].map(o => [o.value, o.text])])",
        )
        assert shown_groups == [
            [group, [list(event) for event in events]]
            for group, events in event_groups(DEFAULT_NAME)
        ]

        page.select_option("#filter-event", "login_refused")
        with page.expect_response(lambda answer: "/audit/records?" in answer.url):
            page.click("#audit-filters button[type=submit]")
        # The script draws the rows after the answer arrives, so wait for them.
        page.wait_for_function(
            "() => { const cells = [...document.querySelectorAll("
            "'#audit-list tr td:nth-child(3)')];"
            " return cells.length > 0"
            " && cells.every(c => c.textContent === 'Login refused'); }"
        )
        events = page.eval_on_selector_all(
            "#audit-list tr td:nth-child(3)", "cells => cells.map(c => c.textContent)"
        )
        assert events == ["Login refused"]
        assert "event=login_refused" in page.get_attribute("#audit-export", "href")

        page.click("#audit-check")
        page.wait_for_selector("#audit-result:not([hidden])")
        assert "whole" in page.inner_text("#audit-result")

        # The helper runs its own loop, so it runs in a thread of its own.
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(
                tampered, accounts, hostile.seq, client_address="203.0.113.9"
            ).result()
        page.click("#audit-check")
        page.wait_for_function(
            "() => document.querySelector('#audit-result').textContent.includes('breaks')"
        )
        assert f"record {hostile.seq}" in page.inner_text("#audit-result")
        page.goto(url + "/accounts")
        assert f"record {hostile.seq}" in page.inner_text("main")
    finally:
        page.close()
        next(served, None)
    assert errors == [], f"the audit page raised: {errors}"


def _listed_records(page) -> list[int]:
    """The record numbers of the Audit page's list as it shows now. A new
    filter from the form makes no navigation, so the caller waits for a mark
    of the new list before it reads."""
    return [
        int(text)
        for text in page.eval_on_selector_all(
            "#audit-list tr td:first-child span",
            "spans => spans.map(span => span.textContent)",
        )
    ]


def test_the_audit_page_reads_its_filter_from_the_url(browser, tiers, monkeypatch):
    """The Audit page opens with the filter of its URL in the form, and lists
    the records that the same filter from the form lists. A filter from the
    form replaces the URL, so Back leaves the page. A URL value that the
    server refuses shows the message of the same value from the form, and
    stays text. A record filter shows its one record at any age, from the
    URL and from the form, with a line that names it and a link that clears
    it, also where the server's default start time is a whole minute."""
    from datetime import UTC, datetime, timedelta
    from urllib.parse import quote

    import webapp.audit_page
    from katra.audit import Actor, AuditEntry
    from tests.factories import in_thread
    from tests.test_audit import _At, at_time

    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    served = serve(app)
    url = next(served)
    written = [
        row
        for name in ("Ada", "Bea")
        for row in in_thread(
            app.state.access.tables.audit_records.audit(
                AuditEntry(
                    event="login_refused", outcome="refused", actor=Actor(name=name)
                )
            )
        )
    ]
    with at_time(monkeypatch, datetime.now(UTC) - timedelta(days=3)):
        [old] = in_thread(
            app.state.access.tables.audit_records.audit(
                AuditEntry(event="logout", outcome="allowed", actor=Actor(name="Cy"))
            )
        )
    # The server's default start time falls on a whole minute, which the
    # time field shows without its seconds.
    monkeypatch.setattr(
        webapp.audit_page,
        "datetime",
        _At(datetime.now(UTC).replace(second=0, microsecond=0)),
    )
    page, errors = opened(browser, url + "/accounts")
    try:
        page.goto(url + "/audit")
        page.wait_for_selector("#audit-list tr td")
        page.fill("#filter-record", str(old.seq))
        page.click("#audit-filters button[type=submit]")
        page.wait_for_selector("#audit-one:not([hidden])")
        old_from_form = _listed_records(page)
        old_link = page.url
        page.fill("#filter-record", "")
        page.select_option("#filter-event", "login_refused")
        with page.expect_response(lambda answer: "/audit/records?" in answer.url):
            page.click("#audit-filters button[type=submit]")
        # The script draws the list after the answer arrives, and hides the
        # line of the record filter in the same step.
        page.wait_for_selector("#audit-one", state="hidden")
        from_form = _listed_records(page)
        link = page.url
        page.go_back()
        left_for = page.url

        page.goto(link)
        page.wait_for_selector("#audit-list tr td")
        from_url = _listed_records(page)
        event_shown = page.input_value("#filter-event")

        page.goto(url + "/audit?record=" + quote(HOSTILE))
        page.wait_for_selector("#audit-problem:not([hidden])")
        url_refusal = page.inner_text("#audit-problem")
        record_field = page.input_value("#filter-record")
        page.goto(url + "/audit")
        page.wait_for_selector("#audit-list tr td")
        page.fill("#filter-record", HOSTILE)
        page.click("#audit-filters button[type=submit]")
        page.wait_for_selector("#audit-problem:not([hidden])")
        form_refusal = page.inner_text("#audit-problem")
        ran = page.evaluate("window.ran")

        one = written[0].seq
        page.goto(url + f"/audit?record={one}")
        page.wait_for_selector("#audit-one:not([hidden])")
        only = _listed_records(page)
        named = page.inner_text("#audit-one")
        page.click("#audit-one a")
        page.wait_for_url(url + "/audit")
        page.wait_for_selector("#audit-list tr td")
        cleared = page.is_hidden("#audit-one")
    finally:
        page.close()
        next(served, None)
    assert errors == [], f"the audit page raised: {errors}"
    assert old_from_form == [old.seq]
    assert old_link == url + f"/audit?record={old.seq}"
    assert from_form == [row.seq for row in reversed(written)]
    assert "event=login_refused" in link
    assert left_for == url + "/accounts"
    assert (from_url, event_shown) == (from_form, "login_refused")
    assert url_refusal == form_refusal
    assert "record number" in url_refusal
    assert (record_field, ran) == (HOSTILE, None)
    assert only == [one]
    assert f"Audit Record {one} only" in named
    assert "Clear the filter" in named
    assert cleared


# ---- The account page, the Sessions page and Link Codes (#2439) -------------


@pytest.fixture
def account_pages(browser, tiers):
    """A page of the app logged in as the administrator ``operator``, the
    app, and the store of its accounts. Each script error fails the test.
    The Public Origin names the served port, so a passkey registration in the
    browser names the origin that the app expects."""
    from dataclasses import replace
    from urllib.parse import urlsplit

    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    served = serve(app)
    base_url = next(served)
    network = app.state.access.network
    app.state.access.network = replace(
        network, origin=replace(network.origin, port=urlsplit(base_url).port)
    )
    context = _new_context(browser, base_url)
    opened = context.new_page()
    errors: list[str] = []
    opened.on("pageerror", lambda error: errors.append(str(error)))
    yield opened, app, app.state.access.tables.accounts
    context.close()
    next(served, None)
    assert errors == [], f"the page raised: {errors}"


def _logged_in_minutes_ago(accounts, minutes: int) -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update

    from katra.sql_store import sessions as sessions_table
    from tests.factories import in_thread

    async def run():
        async with accounts._transaction(writes=True) as connection:
            await connection.execute(
                update(sessions_table).values(
                    login_at=datetime.now(UTC) - timedelta(minutes=minutes)
                )
            )

    in_thread(run())


def test_the_own_account_page_renames_a_passkey_as_text(account_pages):
    """#2425 D3: a person renames a passkey. A name that spells markup stays
    text."""
    page, _, _ = account_pages
    page.goto("/account")
    page.wait_for_selector("#passkeys .row")
    assert "Seeded" in page.inner_text("#passkeys")
    assert page.inner_text("#passkeys-heading") == "Passkeys (1 of 10)"
    page.get_by_role("button", name="Rename").click()
    page.fill("#passkeys input", HOSTILE)
    page.get_by_role("button", name="Save").click()
    page.wait_for_function(
        "() => document.querySelector('#passkeys strong')?.textContent.includes('<img')"
    )
    shows_as_text(page, {"#passkeys": "the passkey name on /account"})


@pytest.mark.settings_page
@pytest.mark.parametrize(("minutes", "asks"), [(9, False), (12, True)])
def test_a_page_with_a_recent_login_write_asks_for_the_login_at_open(
    account_pages, minutes, asks
):
    """ADR 0139: the page asks for a login at open when less than 5 minutes
    of the window are left. A click starts the passkey dialog; the page never
    opens it by itself."""
    page, _, accounts = account_pages
    _logged_in_minutes_ago(accounts, minutes)
    for path, ready in (
        ("/account", "#passkeys .row"),
        ("/sessions", "#sessions-list .row"),
        ("/accounts", "#accounts-list tr"),
        ("/accounts/operator", "#account:not([hidden])"),
        ("/settings", "#settings-sections [data-key]"),
        ("/accounts?tab=teams", "#teams-empty"),
        ("/frameworks", "#frameworks section"),
    ):
        page.goto(path)
        page.wait_for_selector(ready)
        button = page.get_by_role("button", name="Confirm your login")
        assert button.is_visible() is asks, path


def _a_passkey_in_the_browser(page, accounts) -> None:
    """Give ``operator`` a passkey of the browser's virtual authenticator, so
    a confirm of a recent login answers at once."""
    _hex_handle(accounts, "operator")
    _virtual_authenticator(page)
    page.goto("/account")
    page.wait_for_selector("#passkeys .row")
    page.get_by_role("button", name="Add a passkey").click()
    page.locator("#passkeys input").wait_for()


def test_a_refused_change_asks_for_the_login_and_then_passes(account_pages):
    """#2510: an administrator change needs a recent login. The page offers
    the confirm after the refusal, and sends the same change again after
    it."""
    page, _, accounts = account_pages
    _a_passkey_in_the_browser(page, accounts)
    _logged_in_minutes_ago(accounts, 20)
    page.goto("/accounts?tab=teams")
    page.wait_for_selector("#teams-empty")
    confirm = page.get_by_role("button", name="Confirm your login")
    confirm.wait_for()

    page.fill("#team-name", "Red")
    page.get_by_role("button", name="Create a Team").click()
    page.get_by_text("This change needs a recent login.").wait_for()
    assert page.locator("#teams .team").count() == 0
    confirm.click()

    page.wait_for_selector("#teams .team-name")
    assert page.inner_text("#teams .team-name") == "Red"
    assert confirm.is_hidden()
    assert page.input_value("#team-name") == ""


def test_a_full_team_shows_the_refused_add_in_the_dialog(account_pages):
    """The store refuses an add to a Team that holds ``MAX_TEAM_MEMBERS``
    accounts, and the dialog of the Team shows the refusal with the limit."""
    from katra.account_model import MAX_TEAM_MEMBERS
    from tests.factories import in_thread, seed_members, seed_teams

    page, _, accounts = account_pages
    in_thread(seed_teams(accounts, 1))
    in_thread(seed_members(accounts, "seed-0", MAX_TEAM_MEMBERS))
    page.goto("/accounts?tab=teams")
    page.get_by_role("button", name="Add a member to Seed 0").click()
    dialog = page.locator("#members-dialog[open]")
    dialog.get_by_label("Find an account to add").fill("operator")
    dialog.get_by_role("button", name="Add operator").click()
    problem = dialog.locator("#members-problem")
    problem.wait_for()
    assert f"at most {MAX_TEAM_MEMBERS} accounts" in problem.inner_text()
    assert page.locator("#teams-problem").is_hidden()


def test_a_dialog_write_sent_again_after_the_confirm_shows_its_refusal(
    account_pages,
):
    """A refused write of a dialog closes the dialog and offers the confirm.
    The confirm opens the dialog again and sends the write again, so a second
    refusal shows beside the fields."""
    page, _, accounts = account_pages
    _a_passkey_in_the_browser(page, accounts)
    _logged_in_minutes_ago(accounts, 20)
    page.goto("/accounts")
    page.wait_for_selector("#accounts-list tr")
    confirm = page.get_by_role("button", name="Confirm your login")
    page.click("#machine-button")
    page.click("#machine-save")
    page.get_by_text("This change needs a recent login.").wait_for()
    assert page.locator("#machine-dialog").is_hidden()
    confirm.click()
    page.locator("#machine-problem").wait_for()
    assert page.locator("#machine-dialog").is_visible()
    assert "name" in page.inner_text("#machine-problem")


@pytest.mark.settings_page
def test_a_refused_settings_save_keeps_the_changes_and_saves_after_the_confirm(
    account_pages,
):
    """#2510: the confirm sends the refused save again, so the unsaved
    changes stay."""
    page, _, accounts = account_pages
    _a_passkey_in_the_browser(page, accounts)
    _logged_in_minutes_ago(accounts, 20)
    timeout = '[data-key="resilience.max_active_jobs"]'
    page.goto("/settings")
    page.wait_for_selector(f"{timeout} input")

    page.locator(f"{timeout} input").fill("4")
    page.click("#save-changes")
    page.get_by_text("This change needs a recent login.").wait_for()
    page.get_by_role("button", name="Confirm your login").click()
    dialog = confirmation(page)
    dialog.get_by_role("button", name="Save", exact=True).click()

    page.wait_for_selector("#save-status", state="visible")
    assert "next analysis uses the new settings" in page.inner_text("#save-status")


def _save_half_way_down(page) -> int:
    """Scroll half way down the page, where a save that closes the save bar
    does not move the page, and press the save from the keyboard, so that no
    click of the test scrolls the page. Give the scroll."""
    scrolled = page.evaluate(
        """() => {
            scrollTo(0, (document.documentElement.scrollHeight - innerHeight) / 2);
            document.getElementById("save-changes").focus({preventScroll: true});
            return scrollY;
        }"""
    )
    page.keyboard.press("Enter")
    return scrolled


@pytest.mark.settings_page
def test_a_refused_settings_save_shows_the_login_prompt_in_view(account_pages):
    """A save from low on the Settings page that the server refuses for an
    old login shows the prompt in the save dock, inside the window, and gives
    its button the focus. The passkey confirm sends the save again and leaves
    the page where it was."""
    page, _, accounts = account_pages
    _a_passkey_in_the_browser(page, accounts)
    _logged_in_minutes_ago(accounts, 20)
    timeout = '[data-key="resilience.max_active_jobs"]'
    page.goto("/settings")
    page.wait_for_selector(f"{timeout} input")
    page.locator(f"{timeout} input").fill("4")
    scrolled = _save_half_way_down(page)
    page.get_by_text("This change needs a recent login.").wait_for()
    shown = in_view(page, ".recent-login")
    _confirm_from_the_keyboard(page)
    confirmation(page).get_by_role("button", name="Save", exact=True).click()
    page.wait_for_selector("#save-status", state="visible")

    assert scrolled > 0
    assert shown
    assert page.evaluate("() => scrollY") == scrolled


def test_a_refused_dialog_write_shows_the_login_prompt_in_view(account_pages):
    """A page with no save dock holds the prompt at the top of the window, so
    a refusal shows it wherever the page is."""
    page, _, accounts = account_pages
    _logged_in_minutes_ago(accounts, 20)
    page.set_viewport_size({"width": 800, "height": 300})
    page.goto("/accounts")
    page.wait_for_selector("#accounts-list tr")
    page.click("#machine-button")
    page.fill("#machine-name", "Robot")
    page.click("#machine-save")
    page.get_by_text("This change needs a recent login.").wait_for()
    page.evaluate("() => scrollTo(0, document.documentElement.scrollHeight)")

    page.wait_for_function(
        "() => document.activeElement?.textContent === 'Confirm your login'"
    )
    assert in_view(page, ".recent-login")


def _confirm_from_the_keyboard(page) -> None:
    """Press "Confirm your login", which the refusal gave the focus."""
    page.wait_for_function(
        "() => document.activeElement?.textContent === 'Confirm your login'"
    )
    page.keyboard.press("Enter")


#: The authorization URL of the provider that the confirm of an OIDC
#: session opens in these tests.
_PROVIDER = "https://idp.test/authorize"


def _a_provider_session(page) -> None:
    """Answer the confirm as for a session of an OIDC source: the page sends
    the person to :data:`_PROVIDER`."""
    page.route(
        "**/account/confirm/options", lambda route: _answer(route, {"provider": True})
    )
    page.route(
        "**/account/confirm/oidc",
        lambda route: _answer(route, {"next": _PROVIDER + "?state=s"}),
    )


def _the_provider_returns(page, accounts, path: str) -> None:
    """The provider logs the person in and sends the browser back to
    ``path``, as the callback of the login does."""

    from urllib.parse import urlsplit

    def back(route):
        _logged_in_minutes_ago(accounts, 0)
        app = urlsplit(page.url)
        route.fulfill(
            status=303, headers={"location": f"{app.scheme}://{app.netloc}{path}"}
        )

    page.route(_PROVIDER + "**", back)


def _the_provider_stays(page) -> None:
    """The provider answers 204, so the browser stays on the page, and a
    test reads what the page kept before it left."""
    page.route(_PROVIDER + "**", lambda route: route.fulfill(status=204, body=""))


_SPOT = """() => Object.fromEntries(Object.keys(sessionStorage)
    .filter((key) => key.startsWith("katra.recent-login:"))
    .map((key) => [key, sessionStorage.getItem(key)]))"""


@pytest.fixture
def key_pages(browser, tmp_path):
    """A page of the app logged in as the administrator ``operator``, over a
    store whose strong tier runs on Anthropic with a saved key that the
    Settings page can replace, the app, and the store of its accounts. Each
    script error fails the test."""
    from tests.test_settings_env import hand_written, settings_app

    app, _ = settings_app(
        tmp_path,
        hand_written(
            KATRA_MODEL_STRONG_VENDOR="anthropic",
            KATRA_MODEL_STRONG_MODEL="claude-opus-5",
        ),
    )
    served = serve(app)
    context = _new_context(browser, next(served))
    opened = context.new_page()
    errors: list[str] = []
    opened.on("pageerror", lambda error: errors.append(str(error)))
    yield opened, app, app.state.access.tables.accounts
    context.close()
    next(served, None)
    assert errors == [], f"the page raised: {errors}"


#: The Settings row of the vendor key that the tests of a kept spot type.
_KEY_ROW = '[data-key="credentials.anthropic.api_key"]'


def _settings_edits(page) -> int:
    """Type a timeout and a vendor key on the Settings page, scroll down and
    save. Give the scroll."""
    timeout = '[data-key="resilience.max_active_jobs"]'
    page.goto("/settings")
    page.wait_for_selector(f"{timeout} input")
    page.locator(f"{timeout} input").fill("4")
    page.locator(_KEY_ROW).get_by_role("button", name="Replace the key").click()
    page.locator(f"{_KEY_ROW} input").fill("sk-typed-secret-value")
    scrolled = _save_half_way_down(page)
    page.get_by_text("This change needs a recent login.").wait_for()
    return scrolled


@pytest.mark.settings_page
def test_a_provider_confirm_keeps_no_typed_key(key_pages):
    """Before the provider login the page keeps the timeout, the scroll and
    the refused save, under the page and the account, and keeps no typed
    key."""
    page, _, accounts = key_pages
    _logged_in_minutes_ago(accounts, 20)
    _a_provider_session(page)
    _the_provider_stays(page)
    scrolled = _settings_edits(page)
    _confirm_from_the_keyboard(page)
    page.wait_for_function(f"() => Object.keys(({_SPOT})()).length === 1")

    [(name, text)] = page.evaluate(_SPOT).items()
    kept = json.loads(text)
    assert name == "katra.recent-login:/settings:operator"
    assert "sk-typed-secret-value" not in text
    assert kept["account"] == "operator"
    assert kept["resume"] is True
    assert kept["scroll"] == scrolled
    assert kept["edits"]["changes"] == [["resilience.max_active_jobs", "4"]]
    assert kept["edits"]["retype"] == ["credentials.anthropic.api_key"]


@pytest.mark.settings_page
def test_a_provider_confirm_puts_back_the_edits_and_asks_to_save(key_pages):
    """The provider opens the page again: the page puts back the timeout,
    scrolls to the spot, marks the vendor key to type again and does not
    save. After the key is typed again, the save shows its confirmation, and
    the confirmed save writes both."""
    page, _, accounts = key_pages
    _logged_in_minutes_ago(accounts, 20)
    _a_provider_session(page)
    _the_provider_returns(page, accounts, "/settings")
    scrolled = _settings_edits(page)
    _confirm_from_the_keyboard(page)

    page.get_by_text("Type again:").wait_for()
    row = page.locator(_KEY_ROW)
    timeout = page.locator('[data-key="resilience.max_active_jobs"] input')
    put_back = timeout.input_value()
    marked = row.inner_text()
    at = page.evaluate("() => scrollY")
    no_dialog = page.locator("dialog.confirm-dialog[open]").count() == 0
    kept = page.evaluate(_SPOT)
    row.locator("input").fill("sk-typed-again")
    page.click("#save-changes")
    confirmation(page).get_by_role("button", name="Save", exact=True).click()
    page.wait_for_selector("#save-status", state="visible")

    assert put_back == "4"
    assert "Type the key again." in marked
    assert at == scrolled
    assert no_dialog
    assert kept == {}


@pytest.mark.settings_page
def test_a_provider_confirm_starts_the_save_again_from_the_check(account_pages):
    """With no typed key, the page that the provider opens again puts back
    the change, scrolls to the spot and starts the save again: the person
    sees and accepts the confirmation."""
    page, _, accounts = account_pages
    _logged_in_minutes_ago(accounts, 20)
    _a_provider_session(page)
    _the_provider_returns(page, accounts, "/settings")
    timeout = '[data-key="resilience.max_active_jobs"]'
    page.goto("/settings")
    page.wait_for_selector(f"{timeout} input")
    page.locator(f"{timeout} input").fill("4")
    scrolled = _save_half_way_down(page)
    _confirm_from_the_keyboard(page)

    dialog = confirmation(page)
    asked = dialog.inner_text()
    at = page.evaluate("() => scrollY")
    dialog.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_selector("#save-status", state="visible")

    assert "Save 1 change?" in asked
    assert at == scrolled
    assert page.locator(f"{timeout} input").input_value() == "4"


@pytest.mark.settings_page
def test_a_kept_spot_of_another_revision_puts_back_nothing(key_pages):
    """A save between the leave and the return makes another settings
    revision: the page puts back nothing and says that the edits must be made
    again."""
    page, _, accounts = key_pages
    _logged_in_minutes_ago(accounts, 20)
    _a_provider_session(page)
    _the_provider_stays(page)
    _settings_edits(page)
    _confirm_from_the_keyboard(page)
    page.wait_for_function(f"() => Object.keys(({_SPOT})()).length === 1")
    page.evaluate(
        """() => {
            const [key] = Object.keys(sessionStorage);
            const kept = JSON.parse(sessionStorage.getItem(key));
            sessionStorage.setItem(key, JSON.stringify({...kept, revision: kept.revision + 1}));
        }"""
    )
    _logged_in_minutes_ago(accounts, 0)
    page.goto("/settings")
    page.get_by_text("Make them again.").wait_for()

    timeout = page.locator('[data-key="resilience.max_active_jobs"] input')
    assert timeout.input_value() != "4"
    assert page.locator("#save-bar").is_hidden()
    assert page.evaluate(_SPOT) == {}


@pytest.mark.settings_page
def test_another_account_gets_no_kept_spot(key_pages):
    """The kept spot names its account: another administrator who opens the
    page in the same browser gets nothing, and the entry goes."""
    page, app, accounts = key_pages
    _logged_in_minutes_ago(accounts, 20)
    _a_provider_session(page)
    _the_provider_stays(page)
    _settings_edits(page)
    _confirm_from_the_keyboard(page)
    page.wait_for_function(f"() => Object.keys(({_SPOT})()).length === 1")
    log_in_as(app, "other")
    page.goto("/settings")
    page.wait_for_selector('[data-key="resilience.max_active_jobs"] input')

    assert (
        page.locator('[data-key="resilience.max_active_jobs"] input').input_value()
        != "4"
    )
    assert page.locator("#save-bar").is_hidden()
    assert page.locator(".recent-login").is_hidden()
    assert page.evaluate(_SPOT) == {}


def _a_refused_restriction(page) -> None:
    page.goto("/frameworks")
    page.wait_for_selector("#frameworks section")
    _restriction(page)
    page.click("#save-changes")


def _a_restriction_asks_to_save(page) -> None:
    confirmation(page)
    assert page.locator("#frameworks input[value=some]").first.is_checked()


def _a_refused_source(page) -> None:
    page.goto("/sign-in")
    page.wait_for_selector("#sources li")
    page.click("#add-button")
    page.fill("#source-name", "Corporate login")
    page.fill("#source-client-id", "katra-web")
    page.fill("#source-secret", "a-typed-client-secret")
    page.click("#source-save")


def _the_source_form_asks_for_the_secret(page) -> None:
    page.wait_for_selector("#source-dialog[open]")
    assert page.input_value("#source-name") == "Corporate login"
    assert page.input_value("#source-client-id") == "katra-web"
    assert page.input_value("#source-secret") == ""
    assert page.get_attribute("#source-secret", "aria-invalid") == "true"
    assert "Type the client secret again" in page.inner_text("#source-problem")


def _a_refused_machine_account(page) -> None:
    page.goto("/accounts")
    page.wait_for_selector("#accounts-list tr")
    page.click("#machine-button")
    page.fill("#machine-name", "build bot")
    page.click("#machine-save")


def _the_machine_dialog_waits_for_its_save(page) -> None:
    page.wait_for_selector("#machine-dialog[open]")
    assert page.input_value("#machine-name") == "build bot"
    assert page.evaluate("document.activeElement.id") == "machine-save"


#: Each page with unsaved values that a provider login keeps, with its path,
#: the step that makes a write that the server refuses, and the check of the
#: page that the provider opens again.
KEPT_PAGES = {
    "Frameworks": ("/frameworks", _a_refused_restriction, _a_restriction_asks_to_save),
    "Sign-in": ("/sign-in", _a_refused_source, _the_source_form_asks_for_the_secret),
    "Accounts and Teams": (
        "/accounts",
        _a_refused_machine_account,
        _the_machine_dialog_waits_for_its_save,
    ),
}


@pytest.mark.parametrize("kept", KEPT_PAGES)
def test_each_page_puts_back_its_values_after_a_provider_confirm(account_pages, kept):
    """The page that the provider opens again puts back the unsaved values
    of the refused write, and removes the kept entry."""
    path, refuse, check = KEPT_PAGES[kept]
    page, _, accounts = account_pages
    _logged_in_minutes_ago(accounts, 20)
    _a_provider_session(page)
    _the_provider_returns(page, accounts, path)
    refuse(page)
    page.get_by_text("This change needs a recent login.").wait_for()
    _confirm_from_the_keyboard(page)

    check(page)
    assert page.evaluate(_SPOT) == {}


def test_the_source_form_keeps_no_client_secret(account_pages):
    """Before the provider login the Sign-in page keeps the form of the
    refused source save without its client secret."""
    page, _, accounts = account_pages
    _logged_in_minutes_ago(accounts, 20)
    _a_provider_session(page)
    _the_provider_stays(page)
    _a_refused_source(page)
    page.get_by_text("This change needs a recent login.").wait_for()
    _confirm_from_the_keyboard(page)
    page.wait_for_function(f"() => Object.keys(({_SPOT})()).length === 1")

    [text] = page.evaluate(_SPOT).values()
    form = json.loads(text)["edits"]["form"]
    assert "a-typed-client-secret" not in text
    assert form["fields"]["source-name"] == "Corporate login"
    assert form["retype"] == ["source-secret"]


def _final_report_of_bob(page, app, accounts) -> str:
    """The path of a final report of the account ``bob``, made in a new
    Session of ``bob``, which the browser then keeps."""
    from tests.factories import in_thread, seed_login

    app.state.test_session = in_thread(seed_login(accounts, "bob"))
    page.goto("/")
    return final_report(page)


def _save_a_correction(page) -> None:
    row = earlier_answers(page).first
    row.locator("button", has_text="Change").click()
    row.locator("select").select_option("unknown")
    page.click("text=Save corrections")


def test_an_administrator_confirms_the_login_and_saves_a_correction_of_another_account(
    account_pages,
):
    """An administrator correction on another account's report needs a recent
    login. The report page asks for the login at open, offers the confirm
    after the refusal, and sends the same correction again after it."""
    page, app, accounts = account_pages
    operator = app.state.test_session
    report = _final_report_of_bob(page, app, accounts)
    app.state.test_session = operator
    _a_passkey_in_the_browser(page, accounts)
    _logged_in_minutes_ago(accounts, 20)
    page.goto(report)
    confirm = page.get_by_role("button", name="Confirm your login")
    confirm.wait_for()

    _save_a_correction(page)
    page.get_by_text("This change needs a recent login.").wait_for()
    confirm.click()

    page.wait_for_selector("text=Corrected after this report", state="attached")


def test_an_administrator_confirms_the_login_and_saves_a_draft_of_another_account(
    account_pages,
):
    """An administrator's draft answer on another account's first report needs
    a recent login. The report page sends the same draft again after the
    confirm."""
    from tests.factories import in_thread, seed_login

    page, app, accounts = account_pages
    operator = app.state.test_session
    app.state.test_session = in_thread(seed_login(accounts, "bob"))
    page.goto("/")
    first_report(page)
    report = page.url
    app.state.test_session = operator
    _a_passkey_in_the_browser(page, accounts)
    _logged_in_minutes_ago(accounts, 20)
    page.goto(report)

    row = earlier_answers(page).first
    row.locator("button", has_text="Change").click()
    row.locator("select").select_option("yes")
    page.get_by_role("button", name="Save draft").click()
    page.get_by_text("This change needs a recent login.").wait_for()
    page.get_by_role("button", name="Confirm your login").click()

    page.wait_for_selector("text=Saved draft: 1 answer", state="attached")


def test_the_owner_saves_a_correction_of_the_own_report_with_an_old_login(
    account_pages,
):
    """A correction of the owner's own report needs no recent login, so the
    report page asks for none."""
    page, app, accounts = account_pages
    report = _final_report_of_bob(page, app, accounts)
    _logged_in_minutes_ago(accounts, 20)
    page.goto(report)
    page.wait_for_selector("#questions-title", state="attached")

    _save_a_correction(page)

    page.wait_for_selector("text=Corrected after this report", state="attached")
    assert page.get_by_role("button", name="Confirm your login").is_hidden()


def test_the_sessions_page_ends_another_session(account_pages):
    page, app, _ = account_pages
    current = app.state.test_session
    log_in_as(app, "operator")
    app.state.test_session = current
    page.goto("/sessions")
    page.wait_for_function(
        "() => document.querySelectorAll('#sessions-list .row').length === 2"
    )
    assert page.locator("#sessions-list").get_by_text("This session").count() == 1
    end = page.locator("#sessions-list").get_by_role("button", name="End")
    end.click()
    dialog = confirmation(page)
    assert dialog.get_by_role("button").all_inner_texts() == [
        "Cancel",
        "End the session",
    ]
    assert page.evaluate("document.activeElement.textContent") == "Cancel"
    dialog.get_by_role("button", name="Cancel").click()
    assert dialog.is_hidden()
    assert page.evaluate("document.activeElement.textContent") == "End"
    assert page.locator("#sessions-list .row").count() == 2
    end.click()
    confirmation(page)
    page.keyboard.press("Escape")
    assert dialog.is_hidden()
    assert page.evaluate("document.activeElement.textContent") == "End"
    assert page.locator("#sessions-list .row").count() == 2
    page.get_by_role("button", name="End each other session").click()
    assert confirmation(page).locator("h2").inner_text() == "End each other session?"
    dialog.get_by_role("button", name="Cancel").click()
    assert page.locator("#sessions-list .row").count() == 2
    end.click()
    confirmation(page).get_by_role("button", name="End the session").click()
    page.wait_for_function(
        "() => document.querySelectorAll('#sessions-list .row').length === 1"
    )
    assert page.inner_text("#sessions-done") == "Katra ended the session."


def test_each_question_of_the_confirmation_resolves_once(account_pages):
    """A second question while one is open answers the first with false and
    shows the second. A question that opens before the close event of an
    answered one keeps its own answer: the late close event answers neither."""
    page, _, _ = account_pages
    page.goto("/sessions")
    page.wait_for_selector("#sessions-list .row")
    page.evaluate(
        """() => {
          window.answers = {};
          const ask = (key) => confirmAction({title: key, body: key, action: `Go ${key}`})
            .then((answer) => { window.answers[key] = answer; });
          ask("first");
          ask("second");
        }"""
    )
    dialog = confirmation(page)
    page.wait_for_function("() => 'first' in window.answers")
    assert page.evaluate("window.answers") == {"first": False}
    assert dialog.locator("h2").inner_text() == "second"
    dialog.get_by_role("button", name="Go second").click()
    page.wait_for_function("() => 'second' in window.answers")
    page.evaluate(
        """() => {
          const ask = (key) => confirmAction({title: key, body: key, action: `Go ${key}`})
            .then((answer) => { window.answers[key] = answer; });
          ask("third");
          document.querySelector("#confirm-action .danger").click();
          ask("fourth");
        }"""
    )
    page.wait_for_function("() => 'third' in window.answers")
    page.wait_for_timeout(100)
    assert page.evaluate("window.answers") == {
        "first": False,
        "second": True,
        "third": True,
    }
    assert confirmation(page).locator("h2").inner_text() == "fourth"
    page.keyboard.press("Escape")
    page.wait_for_function("() => 'fourth' in window.answers")
    assert page.evaluate("window.answers.fourth") is False


def test_an_administrator_makes_and_revokes_a_link_code_and_ends_sessions(
    account_pages,
):
    from tests.factories import in_thread, seed_login

    page, _, accounts = account_pages
    in_thread(seed_login(accounts, "bob", role="member"))
    page.goto("/accounts/bob")
    page.wait_for_selector("#account:not([hidden])")
    page.get_by_role("button", name="Make a Link Code").click()
    page.wait_for_selector("#new-link:not([hidden])")
    assert re.fullmatch(
        r"http://localhost:\d+/link#code=[A-Za-z0-9_-]{43}",
        page.input_value("#new-link-value"),
    )
    page.wait_for_selector("#link-codes .row")
    page.locator("#link-codes").get_by_role("button", name="Revoke").click()
    confirmation(page).get_by_role("button", name="Revoke the Link Code").click()
    page.wait_for_function("() => !document.querySelector('#link-codes .row')")
    assert page.inner_text("#sessions").startswith("1 open session.")
    page.get_by_role("button", name="End each session").click()
    confirmation(page).get_by_role("button", name="End the sessions").click()
    page.wait_for_function(
        "() => document.querySelector('#sessions').textContent.startsWith('0 open')"
    )
    page.locator("#ways").get_by_role("button", name="Remove").click()
    confirmation(page).get_by_role("button", name="Remove the passkey").click()
    page.wait_for_function("() => !document.querySelector('#ways .row + .row')")


def test_an_administrator_deletes_an_account_after_the_typed_job_count(
    account_pages,
):
    """ADRs 0143 and 0154: the delete form states that a disable keeps the
    work, and deletes only after the typed job count."""
    from tests.factories import in_thread, seed_login

    page, _, accounts = account_pages
    in_thread(seed_login(accounts, "bob", role="member"))
    page.goto("/accounts/bob")
    page.wait_for_selector("#account:not([hidden])")
    assert "A disable keeps the work." in page.inner_text("#main")
    assert page.inner_text("#delete-rule").startswith("The account holds 0 jobs.")
    page.fill("#delete-jobs", "1")
    page.get_by_role("button", name="Delete the account and its work").click()
    page.wait_for_selector("#delete-problem:not([hidden])")
    assert "not the account's job count" in page.inner_text("#delete-problem")
    page.fill("#delete-jobs", "0")
    page.get_by_role("button", name="Delete the account and its work").click()
    page.wait_for_url("**/accounts")
    page.wait_for_selector("#accounts-list tr")
    assert "bob" not in [
        account.owner_id for account in in_thread(accounts.all_accounts())
    ]


def test_a_refused_write_on_the_account_page_keeps_the_typed_values(account_pages):
    """A refused role and a refused limit keep each typed value, show the
    refusal in the card of the field and mark the field. A save that passes
    keeps a typed value of another card."""
    page, _, _ = account_pages
    page.goto("/accounts/operator")
    page.wait_for_selector("#account:not([hidden])")
    page.select_option("#role", "member")
    page.click("#role-save")
    page.locator("#role-problem").wait_for()
    assert "no administrator could log in" in page.inner_text("#role-problem")
    assert page.input_value("#role") == "member"
    assert page.get_attribute("#role", "aria-invalid") == "true"

    page.fill("#limit-running", "500")
    page.fill("#limit-jobs", "7")
    page.click("#limits-save")
    page.locator("#limits-problem").wait_for()
    assert page.locator("#role-problem").is_hidden()
    assert [
        page.input_value(field) for field in ("#role", "#limit-running", "#limit-jobs")
    ] == ["member", "500", "7"]
    assert page.get_attribute("#limit-running", "aria-invalid") == "true"
    assert page.get_attribute("#limit-jobs", "aria-invalid") is None
    assert page.get_attribute("#role", "aria-invalid") is None

    page.fill("#limit-running", "3")
    page.click("#limits-save")
    page.wait_for_function(
        "() => document.querySelector('#limit-running').defaultValue === '3'"
    )
    assert page.locator("#limits-problem").is_hidden()
    assert page.input_value("#role") == "member"
    assert page.input_value("#limit-jobs") == "7"


def test_the_link_code_page_lists_the_old_passkeys_checked(account_pages):
    """#2425 D5: the Link Code page lists the account's passkeys, checked.
    An account name and a passkey name that spell markup stay text there and
    on the account's page."""
    page, _, accounts = account_pages
    from sqlalchemy import select, update

    from katra.sql_store import accounts as accounts_table
    from katra.sql_store import passkeys as passkeys_table
    from katra.sql_store import principals as principals_table
    from tests.factories import in_thread, seed_login

    in_thread(seed_login(accounts, "bob", role="member"))

    async def hex_handle():
        # A registration's Principal holds its user handle as hex.
        async with accounts._transaction(writes=True) as connection:
            await connection.execute(
                update(principals_table)
                .where(principals_table.c.owner_id == "bob")
                .values(sub="ab" * 32)
            )
            await connection.execute(
                update(accounts_table)
                .where(accounts_table.c.owner_id == "bob")
                .values(name=HOSTILE)
            )
            await connection.execute(
                update(passkeys_table)
                .where(
                    passkeys_table.c.principal_id.in_(
                        select(principals_table.c.id).where(
                            principals_table.c.owner_id == "bob"
                        )
                    )
                )
                .values(name=HOSTILE)
            )

    in_thread(hex_handle())
    made = page.request.post(
        "/accounts/bob/link-codes", headers={"Sec-Fetch-Site": "same-origin"}
    )
    assert made.status == 201, made.text()
    link = made.json()["link"]
    page.goto(link[link.index("/link") :])
    page.wait_for_selector("#link-passkeys input")
    assert page.is_checked("#link-passkeys input")
    shows_as_text(
        page,
        {
            "#link-account": "the account name on the Link Code page",
            "#link-passkeys": "the passkey name on the Link Code page",
        },
    )
    assert page.is_enabled("#link button[type=submit]")
    assert "code=" not in page.url
    page.goto("/accounts/bob")
    page.wait_for_selector("#ways .row + .row")
    shows_as_text(page, {"#ways": "the passkey name on /accounts/bob"})


def _virtual_authenticator(page) -> None:
    """A platform authenticator in the browser of ``page``, through the
    WebAuthn domain of the DevTools protocol: each passkey dialog then
    answers at once, with user verification."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("WebAuthn.enable")
    cdp.send(
        "WebAuthn.addVirtualAuthenticator",
        {
            "options": {
                "protocol": "ctap2",
                "transport": "internal",
                "hasResidentKey": True,
                "hasUserVerification": True,
                "isUserVerified": True,
            }
        },
    )


def _hex_handle(accounts, owner_id: str) -> None:
    """Give the passkey Principal of ``owner_id`` a hex ``sub``, as a
    registration writes it, so a new registration reads its user handle."""
    from sqlalchemy import update

    from katra.sql_store import principals as principals_table
    from tests.factories import in_thread

    async def run():
        async with accounts._transaction(writes=True) as connection:
            await connection.execute(
                update(principals_table)
                .where(principals_table.c.owner_id == owner_id)
                .values(sub=owner_id.encode().hex())
            )

    in_thread(run())


def _session_of_a_second_passkey(accounts, owner_id: str) -> None:
    """Give ``owner_id`` a second passkey of the host, and let the first one
    start each of its sessions."""
    from datetime import UTC, datetime

    from sqlalchemy import insert, update

    from katra.sql_store import passkeys as passkeys_table
    from katra.sql_store import sessions as sessions_table
    from tests.factories import in_thread

    async def run():
        async with accounts._transaction(writes=True) as connection:
            await connection.execute(
                insert(passkeys_table).values(
                    id=f"passkey-{owner_id}-2",
                    principal_id=f"principal-{owner_id}",
                    credential_id=f"{owner_id}-2".encode(),
                    public_key=b"seeded",
                    sign_count=0,
                    transports="[]",
                    name="Second",
                    rp_id="localhost",
                    created_at=datetime.now(UTC),
                )
            )
            await connection.execute(
                update(sessions_table)
                .where(sessions_table.c.owner_id == owner_id)
                .values(passkey_id=f"passkey-{owner_id}")
            )

    in_thread(run())


def test_an_administrator_s_removal_of_the_passkey_of_the_session_goes_to_login(
    account_pages,
):
    """The administrator removes, on the administrator's own account page,
    the passkey that started the session: the page goes to the login, and
    does not show a failed read."""
    page, _, accounts = account_pages
    _session_of_a_second_passkey(accounts, "operator")
    page.goto("/accounts/operator")
    page.wait_for_selector("#ways .row + .row")
    page.locator("#ways .row", has_text="Passkey: Seeded").get_by_role(
        "button", name="Remove"
    ).click()
    confirmation(page).get_by_role("button", name="Remove the passkey").click()
    page.wait_for_url("**/login")


def test_an_administrator_s_passkey_removal_asks_first(account_pages):
    """The Remove of a passkey on an account page opens the confirmation.
    Cancel and Escape send no request, and the passkey stays; the action
    removes it."""
    from tests.factories import in_thread, seed_login

    page, _, accounts = account_pages
    in_thread(seed_login(accounts, "bob", role="member"))
    deletes: list[str] = []
    page.on(
        "request",
        lambda request: (
            deletes.append(request.url) if request.method == "DELETE" else None
        ),
    )
    page.goto("/accounts/bob")
    page.wait_for_selector("#ways .row + .row")
    remove = page.locator("#ways").get_by_role("button", name="Remove")
    assert remove.get_attribute("class") == "danger"
    remove.click()
    dialog = confirmation(page)
    assert dialog.locator("h2").inner_text().startswith("Remove the passkey “")
    dialog.get_by_role("button", name="Cancel").click()
    remove.click()
    confirmation(page)
    page.keyboard.press("Escape")
    assert dialog.is_hidden()
    assert deletes == []
    assert page.locator("#ways .row + .row").count() == 1
    remove.click()
    confirmation(page).get_by_role("button", name="Remove the passkey").click()
    page.wait_for_function("() => !document.querySelector('#ways .row + .row')")
    assert len(deletes) == 1


def test_an_identity_source_delete_asks_in_the_shared_dialog(account_pages):
    """The Delete of an OIDC source is a danger button that opens the
    confirmation with the name of the source. Cancel leaves the source, and
    "Delete the source" deletes it. The page opens no native dialog."""
    page, app, _ = account_pages
    _source_row(app, "Okta staff")
    natives: list[str] = []
    page.on("dialog", lambda dialog: natives.append(dialog.message))
    page.goto("/sign-in")
    source = page.locator("#sources li#source-hostile")
    source.wait_for()
    delete = source.get_by_role("button", name="Delete")
    assert delete.get_attribute("class") == "danger"
    delete.click()
    dialog = confirmation(page)
    assert dialog.locator("h2").inner_text() == "Delete “Okta staff”?"
    assert dialog.get_by_role("button").all_inner_texts() == [
        "Cancel",
        "Delete the source",
    ]
    dialog.get_by_role("button", name="Cancel").click()
    assert dialog.is_hidden()
    assert source.is_visible()
    delete.click()
    confirmation(page).get_by_role("button", name="Delete the source").click()
    source.wait_for(state="detached")
    assert natives == []


def test_a_new_passkey_opens_its_rename_with_the_suggested_name(account_pages):
    """The ruling of #2439 on #2425 D3: after an add on the account page, the
    rename field of the new passkey opens with the name that Katra gave it."""
    page, _, accounts = account_pages
    _hex_handle(accounts, "operator")
    _virtual_authenticator(page)
    page.goto("/account")
    page.wait_for_selector("#passkeys .row")
    page.get_by_role("button", name="Add a passkey").click()
    field = page.locator("#passkeys input")
    field.wait_for()
    assert page.inner_text("#passkeys-heading") == "Passkeys (2 of 10)"
    assert page.locator("#passkeys .row").nth(1).locator("input").count() == 1
    assert field.input_value()
    assert page.evaluate("() => document.activeElement.tagName") == "INPUT"


def test_a_link_code_lands_on_the_rename_of_the_new_passkey(account_pages):
    """The ruling of #2439 on #2425 D3: after a Link Code registration, the
    account page opens the rename field of the passkey that started the new
    session."""
    page, _, accounts = account_pages
    from tests.factories import in_thread, seed_login

    in_thread(seed_login(accounts, "bob", role="member"))
    _hex_handle(accounts, "bob")
    made = page.request.post(
        "/accounts/bob/link-codes", headers={"Sec-Fetch-Site": "same-origin"}
    )
    assert made.status == 201, made.text()
    _virtual_authenticator(page)
    page.goto(made.json()["link"])
    page.wait_for_selector("#link-passkeys input")
    page.click("#link button[type=submit]")
    page.wait_for_url(re.compile(r"/account(#end-others)?$"))
    field = page.locator("#passkeys input")
    field.wait_for()
    assert field.input_value()
    assert "bob" in page.inner_text("#who")


def _link_page_of_bob(page, accounts) -> None:
    """Open the Link Code page of a new account ``bob``, with a virtual
    authenticator in the browser."""
    from tests.factories import in_thread, seed_login

    in_thread(seed_login(accounts, "bob", role="member"))
    _hex_handle(accounts, "bob")
    made = page.request.post(
        "/accounts/bob/link-codes", headers={"Sec-Fetch-Site": "same-origin"}
    )
    assert made.status == 201, made.text()
    _virtual_authenticator(page)
    page.goto(made.json()["link"])
    page.wait_for_selector("#link-passkeys input")


def test_a_second_try_on_the_link_code_page_works_after_a_cancel(account_pages):
    """A cancel of the passkey dialog leaves the options of the page as the
    server sent them, so the second submit registers the passkey."""
    page, _, accounts = account_pages
    _link_page_of_bob(page, accounts)
    page.evaluate(
        """() => {
          const create = navigator.credentials.create.bind(navigator.credentials);
          let calls = 0;
          navigator.credentials.create = (options) => {
            calls += 1;
            if (calls === 1) {
              return Promise.reject(new DOMException("Cancelled.", "NotAllowedError"));
            }
            return create(options);
          };
        }"""
    )
    page.click("#link button[type=submit]")
    page.wait_for_function("() => document.getElementById('error').textContent")
    page.click("#link button[type=submit]")
    page.wait_for_url(re.compile(r"/account(#end-others)?$"))


def test_a_passkey_already_on_the_device_gets_a_plain_message(account_pages):
    """The browser refuses a second passkey of one account on one device with
    an ``InvalidStateError``. The Link Code page names the cause and the next
    step."""
    page, _, accounts = account_pages
    _link_page_of_bob(page, accounts)
    page.evaluate(
        """() => {
          navigator.credentials.create = () => Promise.reject(
            new DOMException("The browser's own text.", "InvalidStateError"));
        }"""
    )
    page.click("#link button[type=submit]")
    page.wait_for_function("() => document.getElementById('error').textContent")
    assert page.inner_text("#error") == (
        "This device already has a passkey of this account. Log in with it,"
        " or use another device."
    )


def test_an_add_of_a_passkey_already_on_the_device_gets_a_plain_message(
    account_pages,
):
    """The account page reads the rule of the Link Code page: an
    ``InvalidStateError`` names the cause, in a text for a person who is
    logged in."""
    page, _, accounts = account_pages
    _hex_handle(accounts, "operator")
    page.goto("/account")
    page.wait_for_selector("#passkeys .row")
    page.evaluate(
        """() => {
          navigator.credentials.create = () => Promise.reject(
            new DOMException("The browser's own text.", "InvalidStateError"));
        }"""
    )
    page.get_by_role("button", name="Add a passkey").click()
    page.wait_for_function(
        "() => document.getElementById('passkeys-problem').textContent"
    )
    assert page.inner_text("#passkeys-problem") == (
        "This device already has a passkey of this account. Use another device."
    )


def test_an_end_of_the_other_sessions_that_passes_empties_the_problem_box(
    account_pages,
):
    """The button "End the other sessions" sends a write of the page. A
    refusal shows its message in the passkeys problem box, and a later end
    that passes empties the box."""
    page, app, _ = account_pages
    current = app.state.test_session
    log_in_as(app, "operator")
    app.state.test_session = current
    methods = []

    def first_refused(route):
        methods.append(route.request.method)
        if len(methods) == 1:
            route.fulfill(status=409, json={"message": "The end was refused."})
        else:
            route.continue_()

    page.route("**/accounts/operator/sessions", first_refused)
    page.goto("/account#end-others")
    page.wait_for_selector("#offer:not([hidden])")
    page.click("#offer-end")
    page.wait_for_function(
        "() => document.getElementById('passkeys-problem').textContent"
    )
    assert page.inner_text("#passkeys-problem") == "The end was refused."
    page.click("#offer-end")
    page.wait_for_selector("#offer", state="hidden")
    assert methods == ["DELETE", "DELETE"]
    assert page.text_content("#passkeys-problem") == ""


#: A save of the Frameworks page that changes the restriction of one
#: framework, from a page of the app; it gives the status of the answer.
SAVE_ACCESS = """async ([framework, audience]) => {
  const {revision} = await (await fetch("/frameworks/list")).json();
  return (await fetch("/frameworks", {method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({revision, restrictions: {[framework]: audience}})})).status;
}"""


def _frameworks(page):
    page.goto("/frameworks")
    page.wait_for_selector("#frameworks section")
    page.wait_for_load_state("networkidle")


def test_the_frameworks_page_has_a_section_for_each_framework(page):
    """Framework parity: one section for each framework of the registry,
    each with its "Carried" switch (ADR 0171), and then one for each View
    Framework, which is off."""
    from katra.frameworks import PACKAGES
    from katra.view_frameworks import VIEW_NAMES, view_display_name

    _frameworks(page)
    sections = page.locator("#frameworks section")
    assert [
        sections.nth(at).get_attribute("data-framework")
        for at in range(sections.count())
    ] == [*PACKAGES, *VIEW_NAMES]
    for name in PACKAGES:
        switch = page.get_by_role("switch", name=f"Carry {PACKAGES[name].display_name}")
        assert switch.get_attribute("aria-checked") == "true", name
    for name in VIEW_NAMES:
        switch = page.get_by_role("switch", name=f"Carry {view_display_name(name)}")
        assert switch.get_attribute("aria-checked") == "false", name
        card = page.locator(f"#framework-{name}")
        assert "No analysis and no model runs." in card.inner_text()
        assert "so no account can see it." in card.inner_text()
        switch.click()
        card.get_by_role("radiogroup", name="Who can see it").wait_for()


def test_a_carried_switch_shows_and_hides_who_can_run_it(page):
    """A framework that is not carried shows one line and no restriction; Undo
    gives the switch back its saved state and the focus."""
    name = CARRIED[-1]
    _frameworks(page)
    card = page.locator(f"#framework-{name}")
    switch = page.get_by_role("switch", name=f"Carry {PACKAGES[name].display_name}")
    assert card.get_by_role("radiogroup", name="Who can run it").is_visible()
    switch.click()
    card.get_by_text(
        f"This deployment does not carry {PACKAGES[name].display_name}, so no account can run it."
    ).wait_for()
    assert card.get_by_role("radiogroup").count() == 0
    assert switch.get_attribute("aria-checked") == "false"
    assert card.locator(".setting-state").first.inner_text().split() == [
        "Unsaved",
        "Was",
        "Carried",
        "Undo",
    ]
    assert page.locator("#change-count").inner_text() == "1 unsaved change"
    card.get_by_role(
        "button", name=f"Undo: carry {PACKAGES[name].display_name}"
    ).click()
    card.get_by_role("radiogroup", name="Who can run it").wait_for()
    assert page.locator("#save-bar").is_hidden()
    assert page.evaluate("() => document.activeElement.id") == f"carry-{name}"


def test_only_some_teams_and_accounts_shows_the_picker_and_undo_drops_it(page):
    name = CARRIED[-1]
    _frameworks(page)
    card = page.locator(f"#framework-{name}")
    assert card.locator(f"#pick-{name}").count() == 0
    card.get_by_label("Only some Teams and accounts").check()
    card.locator(f"#pick-{name}").wait_for()
    card.get_by_text("No Team and no account is chosen").wait_for()
    card.get_by_role("button", name="Add", exact=True).click()
    card.locator(".audience-entry").wait_for()
    state = card.locator(".setting-state").last.inner_text()
    assert state.startswith("Unsaved") and "Was Every account" in state
    card.get_by_role(
        "button", name=f"Undo: who can run {PACKAGES[name].display_name}"
    ).click()
    assert card.locator(f"#pick-{name}").count() == 0
    assert card.get_by_label("Every account").is_checked()
    assert page.locator("#save-bar").is_hidden()


def test_one_save_confirms_both_kinds_of_change_and_writes_them(page):
    """The save bar holds the carried switch and the restriction, and the
    confirmation names each change as old → new (ADR 0171)."""
    dropped, kept = CARRIED[0], CARRIED[-1]
    _frameworks(page)
    page.get_by_role("switch", name=f"Carry {PACKAGES[dropped].display_name}").click()
    card = page.locator(f"#framework-{kept}")
    card.get_by_label("Only some Teams and accounts").check()
    card.get_by_role("button", name="Add", exact=True).click()
    assert page.locator("#change-count").inner_text() == "2 unsaved changes"
    page.set_viewport_size({"width": 390, "height": 600})
    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    page.click("#save-changes")
    dialog = confirmation(page)
    assert dialog.locator("h2").inner_text() == "Save 2 changes?"
    lines = dialog.locator("li").all_inner_texts()
    assert f"{PACKAGES[dropped].display_name}: Carried → Not carried" in lines
    assert any(
        line.startswith(f"{PACKAGES[kept].display_name}: Every account → Only ")
        for line in lines
    ), lines
    dialog.get_by_role("button", name="Save").click()
    page.locator("#save-status").get_by_text("Saved.").wait_for()
    assert page.locator("#save-bar").is_hidden()
    assert in_view(page, "#save-status")
    page.reload()
    page.wait_for_selector("#frameworks section")
    page.wait_for_load_state("networkidle")
    assert (
        page.get_by_role(
            "switch", name=f"Carry {PACKAGES[dropped].display_name}"
        ).get_attribute("aria-checked")
        == "false"
    )
    assert (
        page.locator(f"#framework-{kept}")
        .get_by_label("Only some Teams and accounts")
        .is_checked()
    )


def test_the_old_framework_access_path_opens_the_frameworks_page(page):
    page.goto("/framework-access")
    page.wait_for_url("**/frameworks")
    assert page.locator("h1").inner_text() == "Frameworks"
    current = page.locator('#admin-menu a[aria-current="page"]')
    assert current.inner_text() == "Frameworks"


def test_the_tabs_of_the_accounts_page_work_by_keyboard_and_keep_a_reload(page):
    """The ARIA tabs pattern: an arrow key, Home and End move the selection
    and the focus, and only the selected tab is in the tab order. The URL
    holds the tab, so a reload keeps it."""
    from urllib.parse import urlsplit

    page.goto("/accounts")
    page.wait_for_selector("#accounts-list tr")
    accounts = page.locator("#accounts-list tr").count()
    tabs = page.get_by_role("tab")
    assert tabs.all_inner_texts() == [
        f"Accounts ({accounts})",
        "Teams (0)",
        "Invitations (0)",
    ]

    def selected() -> tuple[str, str, list[str]]:
        tab = page.locator('[role=tab][aria-selected="true"]')
        panel = page.locator(f"#{tab.get_attribute('aria-controls')}")
        assert panel.is_visible()
        focus = page.evaluate("document.activeElement.id")
        order = page.eval_on_selector_all(
            "[role=tab]", "tabs => tabs.filter(t => t.tabIndex === 0).map(t => t.id)"
        )
        assert order == [tab.get_attribute("id")]
        return tab.get_attribute("id"), focus, urlsplit(page.url).query

    page.locator("#tab-accounts").focus()
    page.keyboard.press("ArrowRight")
    assert selected() == ("tab-teams", "tab-teams", "tab=teams")
    page.keyboard.press("End")
    assert selected() == ("tab-invitations", "tab-invitations", "tab=invitations")
    page.keyboard.press("ArrowRight")
    assert selected() == ("tab-accounts", "tab-accounts", "")
    page.keyboard.press("ArrowLeft")
    page.reload()
    page.wait_for_selector("#accounts-list tr", state="attached")
    assert page.get_attribute("#tab-invitations", "aria-selected") == "true"
    assert page.locator("#invitations-empty").is_visible()
    page.locator("#tab-invitations").focus()
    page.keyboard.press("Home")
    assert selected() == ("tab-accounts", "tab-accounts", "")


def test_the_teams_tab_lists_the_frameworks_that_a_delete_changes(page):
    """ADR 0148: the Teams tab names each framework whose audience names a
    Team, with a link to its section of the Frameworks page. Before a Team
    delete, the page lists each such framework. The framework stays
    restricted."""
    name = CARRIED[-1]
    page.goto("/accounts?tab=teams")
    page.fill("#team-name", "Payments")
    page.click("#team-create")
    team = page.locator("#teams .team", has=page.locator("h2", has_text="Payments"))
    team.get_by_role("button", name="Add a member").click()
    page.locator("#members-dialog").get_by_role("button", name="Add operator").click()
    page.locator("#member-list li").wait_for()
    page.get_by_role("button", name="Close").click()
    team_id = page.evaluate(
        """async () => (await (await fetch("/teams/list")).json()).teams[0].id"""
    )
    status = page.evaluate(SAVE_ACCESS, [name, {"teams": [team_id], "accounts": []}])
    assert status == 200
    page.reload()
    link = team.get_by_role("link", name=PACKAGES[name].display_name)
    assert link.get_attribute("href") == f"/frameworks#framework-{name}"
    team.get_by_role("button", name="Delete the Team").click()
    dialog = confirmation(page)
    assert dialog.locator("h2").inner_text() == "Delete “Payments”?"
    assert PACKAGES[name].display_name in dialog.inner_text()
    dialog.get_by_role("button", name="Delete the Team").click()
    page.get_by_text("No Team exists yet.").wait_for()
    page.goto("/frameworks")
    card = page.locator(f"#framework-{name}")
    card.get_by_text("No Team and no account is chosen").wait_for()


def _make_team(page, name: str) -> None:
    page.goto("/accounts?tab=teams")
    page.fill("#team-name", name)
    page.click("#team-create")
    page.locator("#teams .team-name", has_text=name).wait_for()


def _focus(page) -> str:
    return page.evaluate(
        "document.activeElement.getAttribute('aria-label') ?? document.activeElement.id"
    )


def test_a_team_is_renamed_with_the_keyboard(account_pages):
    """The name of a Team is text with "Edit". Enter on "Edit" opens the name,
    Escape closes it with no change, and Enter in the field saves it. The
    focus goes back to "Edit"."""
    page, _, _ = account_pages
    _make_team(page, "Payments")
    page.get_by_role("button", name="Edit the name of Payments").focus()
    page.keyboard.press("Enter")
    assert _focus(page) == "Name of Payments"
    page.keyboard.type(" and billing")
    page.keyboard.press("Escape")
    assert page.inner_text("#teams .team-name") == "Payments"
    assert _focus(page) == "Edit the name of Payments"

    page.keyboard.press("Enter")
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("Billing")
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => document.activeElement.getAttribute('aria-label')"
        " === 'Edit the name of Billing'"
    )
    assert page.inner_text("#teams .team-name") == "Billing"
    assert page.locator("#teams input").count() == 0


def test_a_member_is_added_and_removed_in_the_dialog_with_the_keyboard(
    account_pages,
):
    """ "Add a member" opens a dialog that finds an account by name. Each add
    and each remove keeps the focus in the dialog, and Escape gives the focus
    back to "Add a member" of the Team."""
    page, _, _ = account_pages
    _make_team(page, "Payments")
    row = page.locator("#teams .team")
    page.get_by_role("button", name="Add a member to Payments").focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#members-dialog[open]")
    assert dialog.locator("h2").inner_text() == "Members of “Payments”"
    assert _focus(page) == "member-find"
    page.keyboard.type("oper")
    page.keyboard.press("Tab")
    assert _focus(page) == "Add operator"
    page.keyboard.press("Enter")
    dialog.get_by_role("button", name="Remove operator").wait_for()
    assert _focus(page) == "member-find"
    assert row.locator("dd").first.inner_text().startswith("operator")

    dialog.get_by_role("button", name="Remove operator").focus()
    page.keyboard.press("Enter")
    dialog.get_by_text("The Team has no member.").wait_for()
    assert _focus(page) == "member-find"
    page.keyboard.press("Escape")
    page.wait_for_function(
        "() => document.activeElement.getAttribute('aria-label')"
        " === 'Add a member to Payments'"
    )
    assert dialog.count() == 0
    assert row.get_by_text("The Team has no member.").is_visible()


def test_the_tabs_and_the_teams_fit_a_phone_width(account_pages):
    """At 390 px the three tabs stay on one line, and the Teams tab, with a
    long name and several members, does not scroll to the side."""
    page, _, _ = account_pages
    page.set_viewport_size({"width": 390, "height": 900})
    _make_team(page, "Platform security and incident response")
    page.evaluate(
        """async () => {
          const send = {"Content-Type": "application/json"};
          const {teams} = await (await fetch("/teams/list")).json();
          for (const name of ["build-bot", "release-bot", "nightly-scan"]) {
            const {owner_id} = await (await fetch("/accounts/machines",
              {method: "POST", headers: send, body: JSON.stringify({name})})).json();
            await fetch(`/teams/${teams[0].id}/members/${owner_id}`, {method: "PUT"});
          }
        }"""
    )
    page.reload()
    page.locator("#teams .team dd", has_text="build-bot").wait_for()
    tops = page.eval_on_selector_all(
        "[role=tab]", "tabs => tabs.map(tab => tab.getBoundingClientRect().top)"
    )
    assert len(set(tops)) == 1
    widths = page.evaluate(
        """() => [document.documentElement.scrollWidth,
                  document.querySelector("#teams").scrollWidth,
                  document.querySelector("#teams").clientWidth]"""
    )
    assert widths[0] <= 390
    assert widths[1] <= widths[2]


def test_delete_the_team_has_one_place_on_each_team_row(account_pages):
    """At each width, "Delete the Team" has the same place on each Team row.
    A long name wraps beside the buttons and does not push them."""
    page, _, _ = account_pages
    _make_team(page, "Payments")
    _make_team(page, "Platform security and incident response")
    places = """() => [...document.querySelectorAll("#teams .team")].map((row) => {
      const top = row.getBoundingClientRect().top;
      const [edit, remove] = [...row.querySelectorAll(".team-head button")]
        .map((button) => button.getBoundingClientRect());
      const name = row.querySelector(".team-name").getBoundingClientRect();
      return {remove: [remove.left, remove.top - top], edit: edit.top - top,
              name: name.height};
    })"""
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 900})
        short, long = page.evaluate(places)
        assert short["remove"] == long["remove"], f"at {width} px"
        assert short["edit"] == long["edit"] == short["remove"][1], f"at {width} px"
        assert page.evaluate("document.documentElement.scrollWidth") <= width
    assert long["name"] > short["name"], "the long name wraps at 390 px"


def test_an_audit_filter_with_no_match_shows_only_its_sentence(account_pages):
    """A filter that no Audit Record matches hides the table, so no empty
    header shows and the keyboard does not stop on an empty table."""
    page, _, _ = account_pages
    page.goto("/audit?since=2000-01-01T00:00:00Z&until=2000-01-02T00:00:00Z")
    page.locator("#audit-empty").wait_for()
    assert page.locator("#audit-table").is_hidden()
    page.fill("#filter-since", "")
    page.fill("#filter-until", "")
    page.click("#audit-filters button[type=submit]")
    page.locator("#audit-table").wait_for()
    assert page.locator("#audit-empty").is_hidden()


def test_an_empty_tab_shows_only_its_sentence(account_pages):
    """A tab or a filter with no row hides its table, so no empty header shows
    and the keyboard does not stop on an empty table."""
    page, _, _ = account_pages
    page.goto("/accounts?tab=invitations")
    page.locator("#invitations-empty").wait_for()
    assert page.locator("#invitations-table").is_hidden()
    page.click("#tab-teams")
    assert page.locator("#teams-empty").is_visible()
    assert page.locator("#teams").is_hidden()
    page.click("#tab-accounts")
    assert page.locator("#accounts-table").is_visible()
    page.click("#filter-machine")
    assert page.locator("#accounts-empty").is_visible()
    assert page.locator("#accounts-table").is_hidden()


def test_a_restored_disabled_submit_comes_back_when_a_framework_is_open(
    browser, served
):
    """A browser can restore the form with its submit disabled. The page reads
    the note of no open framework, not the state of the submit, so the submit
    comes back where a framework is open (ADR 0148)."""
    context = _new_context(browser, served)
    submit = 'id="go" class="primary"'

    def restored(route):
        response = route.fetch()
        body = response.text()
        assert submit in body
        route.fulfill(
            response=response, body=body.replace(submit, f"{submit} disabled")
        )

    try:
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route(f"{served}/", restored)
        page.goto("/")
        page.wait_for_function("() => !document.getElementById('go').disabled")
    finally:
        context.close()
    assert errors == [], f"the page raised: {errors}"


def test_a_member_with_no_framework_open_gets_no_submit_and_no_new_row(browser, tiers):
    """ADR 0148: with no framework open to the account, the form says so and
    offers no submit, and the Controls editor offers no new row."""
    from katra.account_model import Actor, Audience
    from tests.factories import in_thread, seed_login

    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    served = serve(app)
    url = next(served)
    gate = app.state.access
    in_thread(seed_login(gate.tables.accounts, "operator"))
    app.state.test_session = in_thread(
        seed_login(gate.tables.accounts, "bob", role="member")
    )
    empty = Audience(teams=frozenset(), accounts=frozenset())
    for name in CARRIED:
        in_thread(gate.audiences.change_restrictions({name: empty}, Actor()))
    context = _new_context(browser, url)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto("/")
        page.locator("#no-framework").wait_for()
        page.wait_for_load_state("networkidle")
        assert not page.locator("#go").is_visible()
        assert page.locator("#go").is_disabled()
        assert page.locator('input[name="framework"]').count() == 0
        # The fields that the browser checks before a submit hold values, so
        # only the submit button can stop the submit.
        page.fill("#analysis-name", "A name")
        page.fill("#description", "A web app and its database.")
        # Only a submit of the form sends it to /analyze, and a submit by the
        # Enter key fires before the key is released. The test counts each
        # submit and marks the release.
        page.evaluate(
            """() => {
              window.submits = 0;
              document.getElementById("analyze").addEventListener(
                "submit", () => { window.submits += 1; });
              document.addEventListener("keyup", () => {
                window.enterReleased = true;
              });
            }"""
        )
        page.press("#analysis-name", "Enter")
        page.wait_for_function("() => window.enterReleased")
        assert page.evaluate("window.submits") == 0
        page.goto("/controls")
        page.click("#new-control")
        page.locator("#no-framework").wait_for()
        assert page.locator("#row-framework").count() == 0
    finally:
        context.close()
        next(served, None)
    assert errors == [], f"the page raised: {errors}"


# ---- The Sign-in page (#2441, #2671) -----------------------------------------


def _source_row(
    app, name: str, *, group_roles: dict[str, str] | None = None, **changes
) -> None:
    """Write an OIDC source row named ``name`` into the store of ``app``,
    with the column values of ``changes`` and the group mapping
    ``group_roles``."""
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from katra.sql_store import group_roles as group_rows
    from katra.sql_store import identity_sources as identity_sources_table
    from tests.oidc_provider import ENDPOINTS

    row = {
        "id": "source-hostile",
        "kind": "oidc",
        "admits": "invitation",
        "enabled": False,
        "name": name,
        "issuer": "https://idp.test",
        "client_id": name,
        "token_endpoint_auth_method": "client_secret_basic",
        "endpoints": ENDPOINTS,
        "jwks_url": "https://idp.test/jwks",
        "created_at": datetime.now(UTC),
    } | changes

    async def run():
        accounts = app.state.access.tables.accounts
        async with accounts._transaction(writes=True) as connection:
            await connection.execute(insert(identity_sources_table).values(**row))
            for group, role in (group_roles or {}).items():
                await connection.execute(
                    insert(group_rows).values(
                        source_id=row["id"], group_value=group, role=role
                    )
                )

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, run()).result()


def _passkey_source_off(app) -> None:
    """Turn the passkey source of ``app``'s store off, as an OIDC source for
    people does."""
    from sqlalchemy import update

    from katra.sql_store import identity_sources as identity_sources_table

    async def run():
        accounts = app.state.access.tables.accounts
        async with accounts._transaction(writes=True) as connection:
            await connection.execute(
                update(identity_sources_table)
                .where(identity_sources_table.c.kind == "passkey")
                .values(enabled=False)
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, run()).result()


def _keep_source_posts(sent: list[dict]):
    """A route handler that keeps the body of each POST of a new source in
    ``sent`` and answers it as made, and lets each other request through."""

    def keep(route):
        if route.request.method != "POST":
            route.continue_()
            return
        sent.append(route.request.post_data_json)
        route.fulfill(status=201, json={"id": "source-new"})

    return keep


def test_the_add_form_sends_a_client_file_and_copies_the_redirect_uri(browser, tiers):
    """The Copy button puts the redirect URI on the clipboard, and the add
    form sends a pasted Client File in place of the issuer (ADR 0168)."""
    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    served = serve(app)
    base = next(served)
    context = _new_context(
        browser, base, permissions=["clipboard-read", "clipboard-write"]
    )
    opened = context.new_page()
    errors: list[str] = []
    opened.on("pageerror", lambda error: errors.append(str(error)))
    sent: list[dict] = []
    keep = _keep_source_posts(sent)

    try:
        opened.goto("/sign-in")
        opened.wait_for_selector("#redirect-uri code")
        uri = opened.inner_text("#redirect-uri code")
        assert uri.endswith("/login/callback")
        opened.locator("#redirect-uri").get_by_role("button", name="Copy").click()
        opened.wait_for_selector('#redirect-uri button:text-is("Copied")')
        assert opened.evaluate("navigator.clipboard.readText()") == uri

        opened.route("**/identity-sources", keep)
        opened.get_by_role("button", name="Add an OIDC source").click()
        opened.fill("#source-name", "Google")
        opened.fill("#source-client-file", '{"web": {}}')
        opened.get_by_role("button", name="Check and save").click()
        opened.wait_for_function("() => !document.getElementById('source-dialog').open")
    finally:
        context.close()
        next(served, None)

    assert errors == []
    [body] = sent
    assert body["client_file"] == '{"web": {}}'
    assert "issuer" not in body
    assert "token_endpoint_auth_method" not in body


def _shown(page, *ids: str) -> dict[str, bool]:
    """Whether each element of ``ids`` shows on ``page``."""
    return {name: page.locator(f"#{name}").is_visible() for name in ids}


#: The fields of the OIDC form that only a source that logs people in takes.
LOGIN_FIELDS = (
    "source-client-id",
    "source-secret",
    "source-admits",
    "source-group-claim",
)


def test_the_logs_people_in_switch_shows_only_the_fields_a_source_uses(
    account_pages,
):
    """On, the form asks for the client and who can log in; off, it hides
    them and asks for the API audience. The body holds no hidden field and
    names the switch (#2671)."""
    page, _, _ = account_pages
    sent: list[dict] = []
    keep = _keep_source_posts(sent)

    page.goto("/sign-in")
    page.wait_for_selector("#sources li")
    page.route("**/identity-sources", keep)
    page.get_by_role("button", name="Add an OIDC source").click()
    switch = page.get_by_role("switch", name="Logs people in")
    assert switch.get_attribute("aria-checked") == "true"
    on = _shown(page, *LOGIN_FIELDS, "source-mfa-claim", "source-issuer")
    page.fill("#source-name", "Token checks")
    page.fill("#source-issuer", "https://idp.test")
    page.fill("#source-client-id", "katra-web")
    page.fill("#source-secret", "a-secret")
    page.fill("#source-client-file", '{"web": {}}')
    switch.click()
    off = _shown(
        page, *LOGIN_FIELDS, "source-client-file", "source-issuer", "source-audience"
    )
    help_off = page.inner_text("#audience-help")
    page.fill("#source-audience", "katra-api")
    page.get_by_role("button", name="Check and save").click()
    page.wait_for_function("() => !document.getElementById('source-dialog').open")

    assert on == dict.fromkeys(LOGIN_FIELDS, True) | {
        "source-mfa-claim": False,
        "source-issuer": True,
    }
    assert off == dict.fromkeys(LOGIN_FIELDS, False) | {
        "source-client-file": False,
        "source-issuer": True,
        "source-audience": True,
    }
    assert help_off.startswith("The source needs it")
    assert sent == [
        {
            "name": "Token checks",
            "logs_people_in": False,
            "api_audience": "katra-api",
            "issuer": "https://idp.test",
        }
    ]


def test_a_client_file_and_a_group_claim_show_their_fields(account_pages):
    """A pasted client file hides the issuer, the client ID and the secret;
    the group mapping shows only with a group claim, and an empty claim sends
    no mapping."""
    page, _, _ = account_pages
    sent: list[dict] = []
    keep = _keep_source_posts(sent)

    page.goto("/sign-in")
    page.wait_for_selector("#sources li")
    page.route("**/identity-sources", keep)
    page.get_by_role("button", name="Add an OIDC source").click()
    file_fields = ("source-issuer", "source-client-id", "source-secret", "file-gives")
    typed = _shown(page, *file_fields)
    page.fill("#source-client-file", '{"web": {}}')
    pasted = _shown(page, *file_fields)
    page.fill("#source-client-file", "")
    cleared = _shown(page, *file_fields)
    no_claim = _shown(page, "source-group-roles")
    page.fill("#source-group-claim", "groups")
    claim = _shown(page, "source-group-roles")
    page.fill("#source-group-roles", "admins = administrator")
    page.fill("#source-group-claim", "")
    hidden_again = _shown(page, "source-group-roles")
    page.fill("#source-name", "Google")
    page.fill("#source-client-file", '{"web": {}}')
    page.get_by_role("button", name="Check and save").click()
    page.wait_for_function("() => !document.getElementById('source-dialog').open")

    assert (
        typed
        == cleared
        == {
            "source-issuer": True,
            "source-client-id": True,
            "source-secret": True,
            "file-gives": False,
        }
    )
    assert pasted == {
        "source-issuer": False,
        "source-client-id": False,
        "source-secret": False,
        "file-gives": True,
    }
    assert (no_claim, claim, hidden_again) == (
        {"source-group-roles": False},
        {"source-group-roles": True},
        {"source-group-roles": False},
    )
    [body] = sent
    assert body["client_file"] == '{"web": {}}'
    assert {"issuer", "client_id", "client_secret"}.isdisjoint(body)
    assert (body["logs_people_in"], body["group_claim"], body["group_roles"]) == (
        True,
        None,
        {},
    )


def test_an_mfa_rule_shows_the_values_that_count(account_pages):
    """The edit form shows "Values that count" only with an MFA rule, and the
    switch off hides the MFA rule. The form opens a source that only checks
    tokens with the switch off."""
    page, app, _ = account_pages
    _source_row(app, "Company login")
    _source_row(
        app,
        "Token checks",
        id="source-tokens",
        client_id=None,
        issuer="https://tokens.idp.test",
        api_audience="api",
    )
    page.goto("/sign-in")
    page.wait_for_selector("#sources li#source-tokens")
    page.locator("#source-hostile").get_by_role("button", name="Edit").click()
    switch = page.get_by_role("switch", name="Logs people in")
    opened_on = switch.get_attribute("aria-checked")
    no_rule = _shown(page, "source-mfa-claim", "source-mfa-values")
    page.select_option("#source-mfa-claim", "amr")
    rule = _shown(page, "source-mfa-values")
    switch.click()
    off = _shown(page, "source-mfa-claim", "source-mfa-values")
    page.click("#source-cancel")
    page.locator("#source-tokens").get_by_role("button", name="Edit").click()
    token_only = switch.get_attribute("aria-checked")
    hidden = _shown(page, *LOGIN_FIELDS, "source-client-file", "source-issuer")
    page.click("#source-cancel")

    assert (opened_on, token_only) == ("true", "false")
    assert no_rule == {"source-mfa-claim": True, "source-mfa-values": False}
    assert rule == {"source-mfa-values": True}
    assert off == {"source-mfa-claim": False, "source-mfa-values": False}
    assert not any(hidden.values()), hidden


@pytest.mark.settings_page
def test_the_session_timeouts_save_through_the_confirmation(page):
    """A timeout change shows Unsaved, Was and Undo, and saves after the
    confirmation names it as old → new. The Settings page and its menu hold
    no Sessions section (#2671)."""
    page.goto("/sign-in")
    field = page.locator("#timeout-sessions\\.idle_minutes")
    field.wait_for()
    page.wait_for_load_state("networkidle")
    field.fill("15")
    state = page.locator("#state-sessions\\.idle_minutes").inner_text().split()
    assert page.locator("#change-count").inner_text() == "1 unsaved change"
    page.get_by_role("button", name="Undo: Idle timeout").click()
    assert page.locator("#save-bar").is_hidden()
    field.fill("15")
    page.set_viewport_size({"width": 390, "height": 600})
    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    page.click("#save-changes")
    dialog = confirmation(page)
    lines = dialog.locator("li").all_inner_texts()
    dialog.get_by_role("button", name="Save").click()
    page.locator("#save-status").get_by_text("Saved.").wait_for()
    status_shown = in_view(page, "#save-status")
    page.reload()
    field.wait_for()
    page.wait_for_load_state("networkidle")
    saved = field.input_value()
    page.goto("/settings")
    page.wait_for_selector(".settings-section")
    sections = page.locator(".settings-section").evaluate_all(
        "(all) => all.map((section) => section.id)"
    )
    menu = page.locator("#admin-menu a").evaluate_all(
        "(all) => all.map((link) => link.getAttribute('href'))"
    )

    assert state[:2] == ["Unsaved", "Was"]
    assert lines == ["Idle timeout: the default, 60 minutes → 15 minutes"]
    assert saved == "15"
    assert status_shown
    assert "sessions" not in sections
    assert "/settings#sessions" not in menu
    assert "/sign-in" in menu


def test_a_refused_timeout_shows_the_message_of_the_check(page):
    """The check refuses a value outside its range, and the save bar shows the
    words of the server once, with the label of the row."""
    page.goto("/sign-in")
    field = page.locator("#timeout-sessions\\.lifetime_hours")
    field.wait_for()
    page.wait_for_load_state("networkidle")
    field.fill("25")
    page.click("#save-changes")
    page.locator("#save-errors li").first.wait_for()
    shown = page.locator("#save-errors li").all_inner_texts()

    assert shown == ["Lifetime must be a whole number of hours from 1 to 24"]


def test_the_old_identity_sources_path_opens_the_sign_in_page(page):
    page.goto("/identity-sources")
    page.wait_for_url("**/sign-in")
    assert page.locator("h1").inner_text() == "Sign-in"
    current = page.locator('#admin-menu a[aria-current="page"]')
    assert current.inner_text() == "Sign-in"


def test_the_sign_in_page_draws_each_source_as_text(browser, tiers, monkeypatch):
    """A source name, a client ID, an issuer and a group mapping that spell
    markup stay text, and the page shows the source as waiting for its test
    login. The name of a source that logs people in stays text on the login
    page, the Invitation page and the logged-out page, and an Invitation note
    stays text on the Accounts and Teams page. While the passkey source is off, the
    Accounts list marks the passkey administrator."""
    from datetime import UTC, datetime

    import webapp.oidc_login
    from tests.oidc_provider import ENDPOINTS
    from webapp.identity_sources import _https_url
    from webapp.oidc import Client, Endpoints

    assert _https_url(HOSTILE_ISSUER) == HOSTILE_ISSUER
    # The source rows store no client secret, so ``source_client`` gives
    # ``None``. A login of the source starts with a client that holds no secret.
    monkeypatch.setattr(
        webapp.oidc_login,
        "source_client",
        lambda source, keys: Client(
            client_id=source.client_id, method="client_secret_basic"
        ),
    )
    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    served = serve(app)
    base = next(served)
    context = _new_context(browser, base)
    opened = context.new_page()
    errors: list[str] = []
    opened.on("pageerror", lambda error: errors.append(str(error)))
    try:
        _source_row(
            app,
            HOSTILE,
            issuer=HOSTILE_ISSUER,
            admits="open",
            group_claim=HOSTILE,
            group_roles={HOSTILE: "member"},
        )
        _source_row(
            app,
            HOSTILE,
            id="source-people",
            enabled=True,
            client_id="katra-web",
            confirmed_at=datetime.now(UTC),
            endpoints=Endpoints.model_validate_json(ENDPOINTS)
            .model_copy(update={"end_session": "https://idp.test/logout"})
            .model_dump_json(),
        )
        opened.goto("/sign-in")
        opened.wait_for_selector("#sources li#source-hostile")
        opened.wait_for_load_state("networkidle")
        issuer = '#source-hostile dt:text-is("Issuer") + dd'
        mapping = '#source-hostile dt:text-is("Group mapping") + dd'
        shows_as_text(
            opened,
            {
                issuer: "the issuer on /sign-in",
                mapping: "the group mapping on /sign-in",
                "#source-hostile": "a source name and a client ID on /sign-in",
            },
        )
        assert opened.inner_text(issuer) == HOSTILE_ISSUER
        assert opened.inner_text(mapping) == f"{HOSTILE} = member"
        assert "waits for a test login" in opened.inner_text("#source-hostile")
        assert (
            "New identity sources that wait for a test login: 1."
            in opened.inner_text("main")
        )

        made = opened.request.post(
            "/accounts/invitations",
            data={"role": "member", "note": HOSTILE, "source_id": "source-people"},
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        assert made.status == 201, made.text()
        opened.goto("/accounts?tab=invitations")
        opened.wait_for_selector("#invitations button")
        shows_as_text(opened, {"#invitations": "an Invitation note on /accounts"})
        link = made.json()["link"]
        opened.goto(link[link.index("/invitation") :])
        opened.wait_for_selector("#invitation-provider:not([hidden])")
        shows_as_text(
            opened, {"#invitation-provider": "a source name on the Invitation page"}
        )
        opened.goto("/login")
        opened.wait_for_selector("#providers button")
        shows_as_text(opened, {"#providers": "a source name on the login page"})
        opened.goto("/logged-out?source=source-people")
        shows_as_text(opened, {"main": "a source name on the logged-out page"})

        _passkey_source_off(app)
        opened.goto("/accounts")
        opened.wait_for_selector("#accounts-list tr")
        assert "Passkey administrator" in opened.inner_text("#accounts-list")
    finally:
        context.close()
        next(served, None)
    assert errors == [], f"the page raised: {errors}"


def _setup_step(page) -> tuple[str, int, str]:
    """The step count of the setup page, the number of the lit segments of
    its bar, and the name of the step that the bar marks as current."""
    bar = page.locator("#setup-steps")
    return (
        page.inner_text("#setup-step"),
        bar.locator("li.on").count(),
        bar.locator("li[aria-current=step]").text_content(),
    )


@pytest.mark.parametrize("second", [False, True])
def test_the_setup_asks_which_source_logs_other_people_in(browser, tiers, second):
    """After "Skip" or a second passkey, the setup asks which source logs
    other people in. The passkey choice keeps the passkey source on, and the
    OIDC choice turns it off and opens the Sign-in page (ADR 0154)."""
    from dataclasses import replace
    from urllib.parse import urlsplit

    from sqlalchemy import select

    from katra.sql_store import identity_sources as identity_sources_table
    from tests.factories import in_thread, memory_store
    from tests.test_login import CODE
    from tests.test_webapp import startup_for
    from webapp.main import create_app
    from webapp.workspace import Workspace

    store = memory_store()
    app = create_app(
        startup_for(tiers),
        Workspace(store=store),
        env={**os.environ, "KATRA_SETUP_CODE": CODE},
    )
    served = serve(app, log_in=False)
    base = next(served)
    network = app.state.access.network
    app.state.access.network = replace(
        network, origin=replace(network.origin, port=urlsplit(base).port)
    )
    context = _new_context(browser, base)
    opened = context.new_page()
    errors: list[str] = []
    opened.on("pageerror", lambda error: errors.append(str(error)))

    async def passkey_source_on() -> bool:
        async with store._transaction() as connection:
            return bool(
                await connection.scalar(
                    select(identity_sources_table.c.enabled).where(
                        identity_sources_table.c.kind == "passkey"
                    )
                )
            )

    try:
        cdp = context.new_cdp_session(opened)
        cdp.send("WebAuthn.enable")
        added = cdp.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "transport": "internal",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                }
            },
        )
        opened.goto(f"/setup#code={CODE}")
        assert _setup_step(opened) == ("Step 1 of 3", 1, "Your passkey")
        opened.fill("#name", "Ada")
        opened.get_by_role("button", name="Make a passkey").click()
        opened.wait_for_selector("#second:not([hidden])")
        assert _setup_step(opened) == ("Step 2 of 3", 2, "A second passkey")
        assert opened.locator("#people-source").is_hidden()
        if second:
            # The authenticator forgets the first passkey, so the second
            # registration is not refused as one more on the same device.
            cdp.send(
                "WebAuthn.clearCredentials",
                {"authenticatorId": added["authenticatorId"]},
            )
            opened.get_by_role("button", name="Add a second passkey").click()
        else:
            opened.get_by_role("button", name="Skip").click()
        opened.wait_for_selector("#people-source:not([hidden])")
        assert _setup_step(opened) == ("Step 3 of 3", 3, "How other people log in")
        assert "Which source logs other people in?" in opened.inner_text(
            "#people-source"
        )
        assert opened.locator("#second").is_hidden()
        if second:
            opened.get_by_role("button", name="Passkeys, with an Invitation").click()
            opened.wait_for_url(lambda url: urlsplit(url).path != "/setup")
            assert in_thread(passkey_source_on()) is True
        else:
            opened.get_by_role("button", name="An OIDC provider").click()
            opened.wait_for_url("**/sign-in")
            assert in_thread(passkey_source_on()) is False
    finally:
        context.close()
        next(served, None)
    assert errors == [], f"the page raised: {errors}"


@pytest.fixture
def login_pages(browser, tiers):
    """A page of the app with no Session, after a finished setup, and the
    script errors of the page."""
    from tests.factories import in_thread, seed_login

    app = web.app_for(tiers, web.PausingRunner(catalog=False), catalog=False)
    in_thread(seed_login(app.state.access.tables.accounts, "administrator"))
    served = serve(app, log_in=False)
    context = _new_context(browser, next(served))
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page, errors
    context.close()
    next(served, None)


def test_the_logged_out_page_draws_the_panel_and_runs_no_script(login_pages):
    """The logged-out page carries the app's style in one centred panel, and
    no script."""
    page, errors = login_pages
    answer = page.goto("/logged-out")
    assert "style-src 'nonce-" in answer.headers["content-security-policy"]
    assert "script-src" not in answer.headers["content-security-policy"]
    panel = page.locator("main.login-panel")
    assert panel.get_by_role("heading").inner_text() == "You logged out of Katra"
    assert (
        page.evaluate("getComputedStyle(document.querySelector('main')).borderRadius")
        == "10px"
    )
    assert page.locator("script").count() == 0
    assert errors == []


def _answer(route, body: object, status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


@pytest.mark.parametrize(
    "body", [{}, {"source": "Corp"}, {"source": 5, "next": "/x"}, None]
)
def test_an_invitation_answer_of_another_shape_is_not_valid(login_pages, body):
    """An invitation answer with no string ``source`` and ``next`` offers no
    button: the page says that the invitation is not valid."""
    page, errors = login_pages
    page.route("**/invitation/oidc", lambda route: _answer(route, body))
    page.goto("/invitation#code=" + "a" * 43)
    page.wait_for_function("() => document.getElementById('error').textContent")

    assert errors == []
    assert page.inner_text("#error") == "The invitation is not valid."
    assert page.text_content("#invitation-provider-go") == ""


@pytest.mark.parametrize(
    "body",
    [
        {"account": 5, "passkeys": []},
        {"account": "bob"},
        {"account": "bob", "passkeys": "x"},
    ],
)
def test_a_link_code_answer_of_another_shape_stops_the_page(login_pages, body):
    """A Link Code answer with no string ``account`` or no list of passkeys
    stops the page with a line, and Create a passkey stays off."""
    page, errors = login_pages
    page.route("**/link/options", lambda route: _answer(route, body))
    page.goto("/link#code=" + "a" * 43)
    page.wait_for_function("() => document.getElementById('error').textContent")

    assert errors == []
    assert page.inner_text("#error") == (
        "The service did not answer as expected. Open the link again."
    )
    assert page.is_disabled("#link button[type=submit]")


@pytest.mark.parametrize(
    ("body", "buttons"),
    [
        ({"sources": "x"}, 0),
        ({}, 0),
        (None, 0),
        ({"sources": [{"id": "corp", "name": "Corp", "available": True}]}, 1),
    ],
)
def test_the_login_page_draws_a_provider_only_for_a_list_of_sources(
    login_pages, body, buttons
):
    """An answer whose ``sources`` is not a list draws no provider button,
    and the page raises no error. A list draws one button for each source."""
    page, errors = login_pages
    # Count each body that the page reads, so the test reads the page after
    # the script read the answer.
    page.add_init_script(
        """(() => {
          const read = Response.prototype.json;
          window.bodiesRead = 0;
          Response.prototype.json = function () {
            return read.call(this).finally(() => { window.bodiesRead += 1; });
          };
        })()"""
    )
    page.route("**/login/sources", lambda route: _answer(route, body))
    page.goto("/login")
    page.wait_for_function("() => window.bodiesRead >= 1")
    page.evaluate("() => new Promise((done) => setTimeout(done, 0))")

    assert errors == []
    assert page.locator("#providers button").count() == buttons


@pytest.mark.parametrize(
    ("status", "body", "line"),
    [
        (403, {"message": "Log in again."}, "Log in again."),
        (200, {"sources": []}, "The change failed."),
        (200, {"sources": "x"}, "The change failed."),
    ],
)
def test_the_oidc_choice_of_the_setup_reads_the_list_of_sources_by_its_shape(
    browser, tiers, status, body, line
):
    """The OIDC choice of the setup reads the list of identity sources: a
    refusal shows the service's message, and a list with no passkey source
    shows the page's own line. The passkey source stays on."""
    from dataclasses import replace
    from urllib.parse import urlsplit

    from tests.factories import memory_store
    from tests.test_login import CODE
    from tests.test_webapp import startup_for
    from webapp.main import create_app
    from webapp.workspace import Workspace

    app = create_app(
        startup_for(tiers),
        Workspace(store=memory_store()),
        env={**os.environ, "KATRA_SETUP_CODE": CODE},
    )
    served = serve(app, log_in=False)
    base = next(served)
    network = app.state.access.network
    app.state.access.network = replace(
        network, origin=replace(network.origin, port=urlsplit(base).port)
    )
    context = _new_context(browser, base)
    opened = context.new_page()
    errors: list[str] = []
    opened.on("pageerror", lambda error: errors.append(str(error)))
    try:
        cdp = context.new_cdp_session(opened)
        cdp.send("WebAuthn.enable")
        cdp.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "transport": "internal",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                }
            },
        )
        opened.goto(f"/setup#code={CODE}")
        opened.fill("#name", "Ada")
        opened.get_by_role("button", name="Make a passkey").click()
        opened.wait_for_selector("#second:not([hidden])")
        opened.get_by_role("button", name="Skip").click()
        opened.wait_for_selector("#people-source:not([hidden])")
        opened.route(
            "**/identity-sources/list",
            lambda route: _answer(route, body, status),
        )
        opened.get_by_role("button", name="An OIDC provider").click()
        opened.wait_for_function("() => document.getElementById('error').textContent")
        shown = opened.inner_text("#error")
        path = urlsplit(opened.url).path
    finally:
        context.close()
        next(served, None)

    assert errors == []
    assert (shown, path) == (line, "/setup")


UNEXPECTED_ANSWER = "The service did not answer as expected."


@pytest.mark.parametrize(
    ("body", "path", "provider"),
    [
        ({"next": "/"}, "/", "/"),
        ({"next": "/account#end-others"}, "/account#end-others", "/account#end-others"),
        (
            {"next": "https://idp.example/authorize?state=s"},
            None,
            "https://idp.example/authorize?state=s",
        ),
        ({"next": "//idp.example/authorize"}, None, None),
        ({"next": "/\\idp.example/authorize"}, None, None),
        ({"next": "https:///authorize"}, None, "https://authorize/"),
        ({"next": "https:authorize"}, None, "https://authorize/"),
        ({"next": "https:/authorize"}, None, "https://authorize/"),
        ({"next": "https:evil.example"}, None, "https://evil.example/"),
        ({"next": "http://idp.example/authorize"}, None, None),
        ({"next": "javascript:alert(1)"}, None, None),
        ({"next": "/\t/evil.example"}, None, None),
        ({"next": "/\n/evil.example"}, None, None),
        ({"next": "/\r\\evil.example"}, None, None),
        ({"next": "https:// x"}, None, None),
        ({"next": "https://\t"}, None, None),
        ({"next": "account"}, None, None),
        ({"next": 5}, None, None),
        ({}, None, None),
        (None, None, None),
        ("/", None, None),
    ],
)
def test_next_of_reads_each_shape_of_a_next_answer(login_pages, body, path, provider):
    """``nextOf`` gives the URL that the parser reads from a ``next``: a path
    of this site, as an absolute URL of its origin, and an https URL only
    where the answer starts a login through a provider. It gives null for
    each other shape."""
    page, errors = login_pages
    page.goto("/login")

    read = page.evaluate(
        "(body) => [nextOf(body), nextOf(body, {provider: true})]", body
    )
    origin = page.evaluate("() => location.origin")

    def url(value):
        return origin + value if value and value.startswith("/") else value

    assert errors == []
    assert read == [url(path), url(provider)]


@pytest.mark.parametrize(
    "body",
    [{}, {"next": 5}, {"next": "//idp.example"}, {"next": "javascript:alert(1)"}],
)
def test_a_provider_answer_with_a_next_of_another_shape_stays_on_the_login_page(
    login_pages, body
):
    """A provider login whose answer names no path and no https URL in
    ``next`` opens no page: the login page shows its line."""
    from urllib.parse import urlsplit

    page, errors = login_pages
    sources = {"sources": [{"id": "corp", "name": "Corp", "available": True}]}
    page.route("**/login/sources", lambda route: _answer(route, sources))
    page.route("**/login/sources/corp", lambda route: _answer(route, body))
    page.goto("/login")
    page.get_by_role("button", name="Log in with Corp").click()
    page.wait_for_function("() => document.getElementById('error').textContent")

    assert errors == []
    assert page.inner_text("#error") == UNEXPECTED_ANSWER
    assert urlsplit(page.url).path == "/login"


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"challenge": 5},
        {"challenge": "abc", "allowCredentials": "x"},
        {"challenge": "abc", "allowCredentials": [{"id": 5}]},
    ],
)
def test_login_options_of_another_shape_stop_the_passkey_login(login_pages, options):
    """WebAuthn options with no base64url ``challenge``, or with a list of
    credentials of another shape, make no browser call: the login page shows
    its line."""
    page, errors = login_pages
    page.route("**/login/options", lambda route: _answer(route, options))
    page.goto("/login")
    page.get_by_role("button", name="Log in with a passkey").click()
    page.wait_for_function("() => document.getElementById('error').textContent")

    assert errors == []
    assert page.inner_text("#error") == UNEXPECTED_ANSWER


@pytest.mark.parametrize(
    "options",
    [
        {"challenge": "abc"},
        {
            "challenge": "abc",
            "rp": {"name": "Katra"},
            "user": {"id": 5, "name": "ada", "displayName": "Ada"},
            "pubKeyCredParams": [],
        },
        {
            "challenge": "abc",
            "rp": {"name": "Katra"},
            "user": {"id": "dXNlcg", "name": "ada", "displayName": "Ada"},
        },
    ],
)
def test_invitation_options_of_another_shape_stop_the_registration(
    login_pages, options
):
    """Registration options with no ``rp``, no ``user`` of the needed shape or
    no ``pubKeyCredParams`` make no browser call: the Invitation page shows
    its line."""
    page, errors = login_pages
    page.route(
        "**/invitation/oidc", lambda route: _answer(route, {"passkey": True}, 409)
    )
    page.route("**/invitation/options", lambda route: _answer(route, options))
    page.goto("/invitation#code=" + "a" * 43)
    page.wait_for_selector("#invitation:not([hidden])")
    page.fill("#name", "Ada")
    page.get_by_role("button", name="Make a passkey").click()
    page.wait_for_function("() => document.getElementById('error').textContent")

    assert errors == []
    assert page.inner_text("#error") == UNEXPECTED_ANSWER


#: The factory model's login flow, whose stated protocol "HTTPS" no word of
#: the description states.
LOGIN = "flow:entity:customer>process:web-app>login"


class MarkingRunner(web.PausingRunner):
    """Completes a job on ``model``, with the attribute marks the job's reader
    gives that model."""

    def __init__(self, model: SystemModel) -> None:
        super().__init__(catalog=False)
        self.model = model

    async def run(self, job, on_node):
        outcome = await super().run(job, on_node)
        if not isinstance(outcome, PipelineCompleted):
            return outcome
        flags = unbased_attributes(
            RecordGraph.of_projected(self.model, None),
            {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT},
        )
        report = outcome.report.model_copy(
            update={
                "system_model": self.model,
                "boundary_crossings": self.model.boundary_crossings(),
                "unbased_attributes": flags,
            }
        )
        return PipelineCompleted(report=report)


def _login_protocol_cell(browser, tiers, model: SystemModel) -> tuple[str, list[str]]:
    """The text of the login flow's protocol cell, and the text of each mark in
    it, in About the analysis of the report that a job on ``model`` writes."""
    for base in serve(web.app_for(tiers, MarkingRunner(model), catalog=False)):
        context = _new_context(browser, base)
        page = context.new_page()
        page.goto("/")
        pause(page)
        page.click("#continue")
        page.wait_for_url("**/report/**")
        page.get_by_role("link", name="About the analysis").click()
        page.wait_for_url("**?view=about")
        table = page.locator("#elements table", has_text="Protocol")
        cell = table.locator("tr", has_text="Login").locator("td").nth(2)
        found = cell.text_content(), cell.locator("span.meta").all_text_contents()
        context.close()
    return found


def test_a_marked_protocol_shows_the_mark_beside_it_as_text(browser, tiers):
    """The login flow states "HTTPS", and the description names no transport,
    so its protocol cell shows the value and then the mark, as text."""
    text, marks = _login_protocol_cell(browser, tiers, web.HELD.system_model)
    line = f"{UNBASED_ATTRIBUTE}: none of https appears in System description."
    assert text.startswith("HTTPS")
    assert [mark.strip() for mark in marks] == [line]


def test_an_assumed_protocol_shows_no_mark(browser, tiers):
    """An Assumption on the login flow's protocol says the value is inferred,
    so its cell shows the value alone."""
    model = web.HELD.system_model
    entry = Assumption(
        assumption="The login runs over HTTPS.",
        element_id=LOGIN,
        attribute="protocol",
        basis="A browser login to a web app.",
    )
    assumed = model.model_copy(update={"assumptions": [*model.assumptions, entry]})
    text, marks = _login_protocol_cell(browser, tiers, assumed)
    assert (text, marks) == ("HTTPS", [])


class AddingRunner(web.PausingRunner):
    """Completes a job whose report marks the web app and the login flow as
    items that the analyst added."""

    def __init__(self) -> None:
        super().__init__(catalog=False)

    async def run(self, job, on_node):
        outcome = await super().run(job, on_node)
        if not isinstance(outcome, PipelineCompleted):
            return outcome
        report = outcome.report.model_copy(
            update={"analyst_added": ["process:web-app", LOGIN]}
        )
        return PipelineCompleted(report=report)


def test_each_item_the_analyst_added_shows_as_text(browser, tiers):
    """About the analysis lists each element and data flow that the analyst
    added to a confirmed reading, under the words of the mark."""
    for base in serve(web.app_for(tiers, AddingRunner(), catalog=False)):
        context = _new_context(browser, base)
        page = context.new_page()
        page.goto("/")
        pause(page)
        page.click("#continue")
        page.wait_for_url("**/report/**")
        page.get_by_role("link", name="About the analysis").click()
        page.wait_for_url("**?view=about")
        title = page.text_content("#added-title")
        items = page.locator("#added li").all_text_contents()
        context.close()
    assert title == f"{ADDED_BY_ANALYST} (2)"
    assert items[0] == "Web App"
    assert "Customer" in items[1] and "Web App" in items[1]


#: A PNG of 4 × 2 white pixels, for a thumbnail that the browser decodes.
TINY_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAQAAAACCAIAAADwyuo0AAAADklEQVR4nGP4jwQYkDkANvEX6SAX"
    "xcIAAAAASUVORK5CYII="
)


@pytest.fixture
def image_form(browser, tiers):
    """A page on the form of the app over the scripted model of
    ``read_image`` and a fixed decode, and the script errors of the page."""
    from katra.image_reading import ImageModel
    from tests.test_image_reading import DECODED, SAMPLING, SELECTION, scripted
    from tests.test_webapp import stub_settings
    from webapp.cell import Startup
    from webapp.main import create_app

    reader = ImageModel(model=scripted(), selection=SELECTION, sampling=SAMPLING)
    app = create_app(
        Startup(
            settings=stub_settings(images=reader),
            carried_frameworks=CARRIED,
            loaded=tiers,
            error=None,
        ),
        image_decoder=lambda _: DECODED,
    )
    served = serve(app)
    context = _new_context(browser, next(served))
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    yield page, errors
    context.close()
    next(served, None)


def _add_images(page, *names: str) -> None:
    """Choose the images ``names`` at once through the image item of the
    form's upload menu."""
    import base64

    page.click("#upload")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("upload-menu", "a.png"))
    chosen.value.set_files(
        [
            {
                "name": name,
                "mimeType": "image/png",
                "buffer": base64.b64decode(TINY_PNG),
            }
            for name in names
        ]
    )


def test_the_form_reads_each_image_only_in_the_review_step(image_form):
    """The form shows a status line for each image and no editor, and
    "Prepare analysis" does not wait for a review. The review step reads each
    image, opens the editor of each one in turn, and starts the analysis when
    each image is confirmed or removed. The submission names the confirmed
    reading."""
    page, errors = image_form
    reads: list[str] = []
    page.on(
        "request",
        lambda request: (
            reads.append(request.url)
            if request.method == "POST" and request.url.endswith("/read")
            else None
        ),
    )
    _add_images(page, "front.png", "back.png")
    page.wait_for_selector("#diagram-rows li:has-text('back.png · Stored')")
    page.wait_for_selector("#diagram-rows li:has-text('front.png · Stored')")
    on_form = (len(reads), page.is_hidden("#diagram-wait"))
    editors_on_form = page.locator("#analyze .reading-editor").count()
    _to_step(page)
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    heading = page.inner_text("#diagram-review-name")
    notes = page.locator("#diagram-review .reading-confirm-note").count()
    page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#review-rows li:has-text('front.png · Confirmed')")
    page.wait_for_function(
        "() => document.getElementById('diagram-review-name').textContent"
        " === 'back.png'"
    )
    with page.expect_request("**/analyze") as posted:
        page.click("#review-rows li:has-text('back.png') >> button:text-is('Remove')")
    sent = posted.value.post_data_json
    page.wait_for_selector("#review-panel", state="hidden")

    assert errors == []
    assert on_form == (0, True)
    assert editors_on_form == 0
    assert (heading, notes) == ("front.png", 0)
    assert len(reads) == 2
    assert len(sent["readings"]) == 1
    assert "sources" not in sent or all(s["kind"] != "diagram" for s in sent["sources"])
    assert page.is_hidden("#review-panel")


def _reading_starts(page) -> list[str]:
    """The URL of each start of a reading that the page sends from now on."""
    reads: list[str] = []
    page.on(
        "request",
        lambda request: (
            reads.append(request.url)
            if request.method == "POST" and request.url.endswith("/read")
            else None
        ),
    )
    return reads


def test_a_reload_of_the_step_keeps_each_confirm_and_reads_nothing_again(
    image_form,
):
    """A reload of the review step shows the same step: the confirmed image
    stays confirmed, the other image keeps its draft, and the page starts no
    second reading."""
    page, errors = image_form
    _add_images(page, "a.png", "b.png")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('b.png · To check')")
    page.wait_for_selector("#diagram-review .reading-confirm button")
    page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#review-rows li:has-text('a.png · Confirmed')")
    reads = _reading_starts(page)
    page.reload()
    page.wait_for_selector("#review-panel:not([hidden])")
    page.wait_for_selector("#review-rows li:has-text('a.png · Confirmed')")
    page.wait_for_selector("#review-rows li:has-text('b.png · To check')")
    page.wait_for_timeout(300)

    assert errors == []
    assert page.url.endswith("/?step=review")
    assert reads == []
    assert page.input_value("#analysis-name") == "Image analysis"


def test_a_401_in_the_step_keeps_the_form_over_the_login(image_form):
    """A 401 of any request of the step goes to the login as the start of
    the analysis does: the page keeps the form, its name and each confirmed
    image."""
    page, errors = image_form
    _add_images(page, "a.png", "b.png")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('b.png · To check')")
    page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#review-rows li:has-text('a.png · Confirmed')")
    page.route(
        "**/workspace/readings/*/confirm",
        lambda route: route.fulfill(
            status=401,
            content_type="application/json",
            body=json.dumps({"reason": "session-ended", "message": "Log in."}),
        ),
    )
    with page.expect_navigation(url="**/login**"):
        page.click("#diagram-review .reading-confirm button")
    kept = json.loads(
        page.evaluate("sessionStorage.getItem('katra-kept-form')") or "null"
    )

    assert errors == []
    assert kept is not None
    assert kept["name"] == "Image analysis"
    assert [row["name"] for row in kept["diagrams"]] == ["a.png", "b.png"]
    assert page.evaluate("sessionStorage.getItem('katra-step-form')") is None


def test_the_step_moves_the_focus_and_a_poll_keeps_it(image_form):
    """The step takes the focus on its heading, and the form takes it back on
    "Prepare analysis". A poll of a reading keeps the focus on a button of
    the list, and the list is a live region."""
    page, errors = image_form
    _add_images(page, "a.png", "b.png")
    page.wait_for_selector("#diagram-rows li:has-text('b.png · Stored')")
    page.evaluate(READING_FOREVER)
    _to_step(page)
    opened = page.evaluate("document.activeElement.id")
    page.wait_for_selector("#review-rows li:has-text('a.png · Reading')")
    page.focus("#review-rows li:has-text('b.png') >> button:text-is('Remove')")
    page.wait_for_timeout(3_500)
    kept = page.evaluate("document.activeElement.textContent")
    live = page.get_attribute("#review-rows", "aria-live")
    page.click("#review-back")
    page.wait_for_selector("#description-panel:not([hidden])")
    back = page.evaluate("document.activeElement.id")

    assert errors == []
    assert (opened, kept, live, back) == ("review-heading", "Remove", "polite", "go")


#: A page script that answers each ask for the state of a direct upload
#: with ``reading``, so the step polls rows that show Reading.
READING_FOREVER = """() => {
  const send = window.fetch;
  window.fetch = (url, init = {}) => {
    const asked = String(url).includes('/workspace/readings/') && (init.method || 'GET') === 'GET';
    if (!asked) return send(url, init);
    const id = String(url).split('/').pop();
    return Promise.resolve(new Response(JSON.stringify({ id, state: 'reading' }),
      { status: 200, headers: { 'Content-Type': 'application/json' } }));
  };
}"""


def test_forward_runs_the_checks_of_prepare_analysis(image_form):
    """Forward into the step runs the checks of "Prepare analysis": with a
    row that failed at upload, the page stays on the form."""
    from katra.images import MAX_IMAGE_BYTES

    page, errors = image_form
    _add_images(page, "a.png")
    _to_step(page)
    page.go_back()
    page.wait_for_selector("#description-panel:not([hidden])")
    page.click("#upload")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("upload-menu", "a.png"))
    chosen.value.set_files(
        [
            {
                "name": "big.png",
                "mimeType": "image/png",
                "buffer": b"\0" * (MAX_IMAGE_BYTES + 1),
            }
        ]
    )
    page.wait_for_selector("#diagram-rows li:has-text('big.png · Failed')")
    page.go_forward()
    page.wait_for_timeout(300)

    assert errors == []
    assert page.is_hidden("#review-panel")
    assert not page.url.endswith("step=review")


def test_a_kept_row_asks_again_after_a_lost_answer(image_form):
    """A kept row whose first ask for its state is lost asks again, and
    shows its state."""
    page, errors = image_form
    _add_images(page, "kept.png")
    page.wait_for_selector("#diagram-rows li:has-text('kept.png · Stored')")
    kept = page.evaluate("formDiagrams.kept()")
    entry = {**KEPT_ENTRY, "diagrams": kept}
    page.evaluate(
        "(entry) => sessionStorage.setItem('katra-kept-form', JSON.stringify(entry))",
        entry,
    )
    lost: list[str] = []

    def lose_once(route) -> None:
        if lost:
            route.continue_()
            return
        lost.append(route.request.url)
        route.abort()

    page.route("**/workspace/readings/*", lose_once)
    page.reload()
    page.wait_for_selector("#diagram-rows li:has-text('kept.png · Stored')")

    assert errors == []
    assert len(lost) == 1


def test_a_move_to_another_panel_closes_the_step(image_form):
    """A move to another panel of the page leaves the step: an image added on
    the form afterwards is not read."""
    page, errors = image_form
    _add_images(page, "a.png")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('a.png · To check')")
    page.evaluate("workspace.showPanel('description-panel')")
    in_step = page.evaluate("formDiagrams.inStep()")
    page.wait_for_function("() => !location.search.includes('step=review')")
    reads = _reading_starts(page)
    _add_images(page, "b.png")
    page.wait_for_selector("#diagram-rows li:has-text('b.png · Stored')")
    page.wait_for_timeout(500)

    assert errors == []
    assert in_step is False
    assert reads == []
    assert not page.url.endswith("step=review")


#: The words of the form's row of net.png after its reading is gone.
MISSING_ROW = (
    "Diagram: net.png · Missing: this diagram expired or was deleted."
    " Add the image again."
)


@pytest.mark.parametrize(
    ("way", "focus"),
    [
        ("button", ["go", None]),
        ("panel", ["go", None]),
        ("refused", ["Remove", MISSING_ROW]),
    ],
    ids=["button", "panel", "refused"],
)
def test_back_after_the_step_leaves_the_form(image_form, way, focus):
    """Each way back to the form from the step leaves one form entry in the
    history: the next Back leaves the page, and does not stay on the form.
    The focus goes to "Prepare analysis", or, where a row holds it back, to
    the Remove of that row."""
    page, errors = image_form
    _add_images(page, "net.png")
    _to_step(page)
    page.wait_for_selector("#diagram-review-host .reading-editor")
    if way == "button":
        page.click("#review-back")
    elif way == "panel":
        page.evaluate("workspace.showPanel('description-panel')")
    else:
        reading = page.evaluate("formDiagrams.readingIds()[0]")
        _delete_before_the_analysis(page, f"/workspace/readings/{reading}")
        with page.expect_response("**/analyze"):
            page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#description-panel:not([hidden])")
    page.wait_for_function("() => !location.search.includes('step=review')")
    if way == "refused":
        page.wait_for_selector("#diagram-rows li:has-text('net.png · Missing')")
    focused = page.evaluate(
        """() => {
          const active = document.activeElement;
          const name = active === document.body ? "BODY" : active.textContent;
          return [active.id || name, active.closest("li")?.firstChild.textContent ?? null];
        }"""
    )
    page.go_back()

    assert errors == []
    assert focused == focus
    assert page.url == "about:blank"


def test_a_move_to_another_panel_leaves_the_focus_to_that_panel(image_form):
    """A move from the step to a panel that is not the form leaves the step
    and does not put the focus on the hidden form."""
    page, errors = image_form
    _add_images(page, "net.png")
    _to_step(page)
    page.wait_for_selector("#diagram-review-host .reading-editor")
    page.evaluate(
        """() => { window.goFocus = 0;
        document.getElementById('go').addEventListener('focus',
          () => { window.goFocus += 1; }); }"""
    )
    page.evaluate("workspace.showPanel('library-panel')")
    focuses = page.evaluate("window.goFocus")
    in_step = page.evaluate("formDiagrams.inStep()")

    assert errors == []
    assert in_step is False
    assert focuses == 0


def test_a_failed_files_reading_shows_as_failed_on_the_form(image_form):
    """A Files image whose last reading failed shows as Failed on the form,
    with its reason, and not as Stored."""
    page, errors = image_form
    added = _files_image(page, "Network", read=False)
    page.route(
        f"**/workspace/files/{added['id']}/readings",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {"state": "failed", "message": "No diagram.", "readings": []}
            ),
        ),
    )
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open] #files-rows label")
    page.check("#files-rows input[type=checkbox]")
    page.click("#files-select")
    page.wait_for_selector("#diagram-rows li:has-text('Network · Failed: No diagram.')")

    assert errors == []


def test_back_from_the_step_keeps_each_confirm(image_form):
    """The Back button leaves the step for the form, and the form keeps the
    confirmed image. A second "Prepare analysis" shows it as confirmed and
    reads nothing again."""
    page, errors = image_form
    _add_images(page, "a.png", "b.png")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('b.png · To check')")
    page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#review-rows li:has-text('a.png · Confirmed')")
    page.go_back()
    page.wait_for_selector("#description-panel:not([hidden])")
    on_form = page.inner_text("#diagram-rows li:has-text('a.png')")
    reads = _reading_starts(page)
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('a.png · Confirmed')")
    page.wait_for_selector("#review-rows li:has-text('b.png · To check')")

    assert errors == []
    assert on_form.startswith("Diagram: a.png · Confirmed")
    assert reads == []


def test_a_form_with_no_image_starts_the_analysis_with_no_step(page):
    """ "Prepare analysis" on a form with no image starts the analysis at
    once."""
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    page.fill("#analysis-name", "Text analysis")
    page.fill("#description", "A web app talks to a database.")
    with page.expect_request("**/analyze"):
        page.click("#go")

    assert page.is_hidden("#review-panel")
    assert "step=review" not in page.url


def _fail_first_reading(page, failed: dict) -> None:
    """Answer the first start of a reading of the form with ``failed``."""
    answered: list[str] = []

    def fail_once(route) -> None:
        if answered:
            route.continue_()
            return
        answered.append(route.request.url)
        reading_id = route.request.url.split("/")[-2]
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"id": reading_id, **failed}),
        )

    page.route("**/workspace/readings/*/read", fail_once)


def test_a_failed_reading_in_the_step_offers_read_again_and_remove(image_form):
    """A reading that fails where a retry can succeed shows its reason in the
    step, with Read again and Remove. Read again reads the image, and the
    step goes on."""
    page, errors = image_form
    failed = {
        "state": "failed",
        "message": "The model's answer does not fit the schema of a reading.",
        "retry": True,
    }
    _fail_first_reading(page, failed)
    _add_images(page, "net.png")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('net.png · Failed')")
    line = page.inner_text("#review-rows li:has-text('net.png')")
    page.click("#review-rows li:has-text('net.png') >> button:text-is('Read again')")
    page.wait_for_selector("#diagram-review .reading-confirm button")

    assert errors == []
    assert line.startswith(f"net.png · Failed: {failed['message']}")
    assert "Remove" in line


def test_a_failed_reading_with_no_retry_offers_only_remove(image_form):
    """A reading whose ``retry`` is false shows its reason in the step and
    Remove alone: a second reading gives the same outcome."""
    page, errors = image_form
    failed = {
        "state": "failed",
        "message": "The model found no data flow diagram (unreadable).",
        "retry": False,
    }
    _fail_first_reading(page, failed)
    _add_images(page, "net.png")
    _to_step(page)
    row = "#review-rows li:has-text('net.png')"
    page.wait_for_selector(f"{row}:has-text('Failed')")
    line = page.inner_text(row)
    buttons = page.locator(f"{row} button").all_inner_texts()

    assert errors == []
    assert line.startswith(f"net.png · Failed: {failed['message']}")
    assert buttons == ["Remove"]


def test_a_kept_diagram_that_is_gone_shows_as_missing(image_form):
    """After a login, the form reads each kept reading ID again: a stored
    one comes back as Stored, and an ID that the service no longer holds
    shows as Missing, and holds back "Prepare analysis"."""
    page, errors = image_form
    _add_images(page, "kept.png")
    page.wait_for_selector("#diagram-rows li:has-text('kept.png · Stored')")
    kept = page.evaluate("formDiagrams.kept()")
    gone = {**kept[0], "name": "gone.png", "readingId": "reading-" + "0" * 32}
    entry = {**KEPT_ENTRY, "diagrams": [kept[0], gone]}
    page.evaluate(
        "(entry) => sessionStorage.setItem('katra-kept-form', JSON.stringify(entry))",
        entry,
    )
    page.reload()
    page.wait_for_selector("#diagram-rows li:has-text('gone.png · Missing')")
    page.wait_for_selector("#diagram-rows li:has-text('kept.png · Stored')")
    held_back = (page.is_disabled("#go"), page.inner_text("#diagram-wait"))

    assert errors == []
    assert held_back == (True, "1 diagram is not ready: 1 missing.")


def test_a_files_image_is_reviewed_in_the_step_and_its_confirm_writes_to_files(
    image_form,
):
    """A Files image with a draft only enters the list as To check. Its
    review in the step shows the line about later analyses above Confirm,
    and the confirm makes the Files reading confirmed."""
    page, errors = image_form
    added = _files_image(page, "Network")
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open] #files-rows label")
    page.check("#files-rows input[type=checkbox]")
    page.click("#files-select")
    page.wait_for_selector("#diagram-rows li:has-text('Network · To check')")
    _to_step(page)
    page.wait_for_selector("#diagram-review .reading-confirm-note")
    note = page.locator("#diagram-review .reading-confirm-note").inner_text()
    with page.expect_request("**/analyze"):
        page.click("#diagram-review .reading-confirm button")
    listed = page.evaluate("fetch('/workspace/files').then((r) => r.json())")

    assert errors == []
    assert note.startswith("Confirm changes the reading in Files")
    assert listed[0]["readings"] == {
        "confirmed": added["reading"]["id"],
        "draft": None,
    }


def test_the_review_shows_the_server_refusal_of_a_name(image_form):
    """Only the server's confirm reads the rule of normalized names. The
    review shows its refusal in the problem line, keeps the edit and sends
    no analysis. The close of that review after a saved fix shows no
    refusal again."""
    page, errors = image_form
    analyses: list[str] = []
    page.on(
        "request",
        lambda request: (
            analyses.append(request.url) if request.url.endswith("/analyze") else None
        ),
    )
    _add_images(page, "a.png", "b.png")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('b.png · To check')")
    _open_review(page, "a.png")
    _rename(page, "Browser", "東京")
    page.click("#diagram-review .reading-confirm button")
    page.wait_for_function(
        "() => document.getElementById('diagram-review-problem')"
        ".textContent.includes('no letter A to Z')"
    )
    problem = page.inner_text("#diagram-review-problem")
    kept = page.locator(f"#diagram-review {_element_at('東京')}").count()
    _rename(page, "東京", "Shopper")
    _open_review(page, "b.png")
    page.wait_for_timeout(300)
    after_open = page.inner_text("#diagram-review-problem")

    assert errors == []
    assert "'東京'" in problem and "add a letter or a digit" in problem
    assert (kept, analyses) == (1, [])
    assert after_open == ""


def _confirmed_files_image_in_review(page) -> dict:
    """Confirm a Files image ``Network``, select it on the form, open the
    step and the review of its confirmed reading, and give the service's
    answer about the image."""
    added = _files_image(page, "Network")
    page.evaluate(
        """([url, dfd]) => fetch(url, {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({dfd})})""",
        [
            f"/workspace/files/{added['id']}/readings/{added['reading']['id']}/confirm",
            added["reading"]["dfd"],
        ],
    )
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open] #files-rows label")
    page.check("#files-rows input[type=checkbox]")
    page.click("#files-select")
    _to_step(page)
    page.click(
        "#review-rows li:has-text('Network · Confirmed') >> button:text-is('Open')"
    )
    page.wait_for_selector("#diagram-review .reading-confirm-note")
    return added


def _analyses(page) -> list[dict]:
    """The bodies of the ``/analyze`` requests that the page sends from now."""
    sent: list[dict] = []
    page.on(
        "request",
        lambda request: (
            sent.append(request.post_data_json)
            if request.url.endswith("/analyze")
            else None
        ),
    )
    return sent


def test_a_failed_confirm_of_a_confirmed_reading_starts_no_analysis(image_form):
    """While the open review holds an edit of a confirmed reading that no
    confirm kept, and while its confirm is in flight, the step holds back
    the start, and a click of it starts nothing. A refused confirm keeps the
    edit in the review, shows the refusal, keeps the start held back and
    sends no analysis. The next confirm that the service accepts sends one
    analysis of the confirmed reading that holds the edit."""
    page, errors = image_form
    added = _confirmed_files_image_in_review(page)
    analyses = _analyses(page)
    before_edit = page.is_visible("#review-start")
    _rename(page, "Browser", "Shopper")
    edited_hidden = page.is_hidden("#review-start")
    page.eval_on_selector("#review-start", "(start) => start.click()")
    page.wait_for_timeout(300)

    assert (before_edit, edited_hidden, len(analyses)) == (True, True, 0)

    held: list = []
    page.route("**/confirm", lambda route: held.append(route))
    page.click("#diagram-review .reading-confirm button")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    start_hidden = page.is_hidden("#review-start")
    page.eval_on_selector("#review-start", "(start) => start.click()")
    held[0].fulfill(
        status=422,
        content_type="application/json",
        body='{"message": "The test refuses the confirm."}',
    )
    page.wait_for_function(
        "() => !document.getElementById('review-start')"
        " || document.getElementById('diagram-review-problem')"
        ".textContent.includes('The test refuses')"
    )
    page.wait_for_timeout(300)
    page.eval_on_selector("#review-start", "(start) => start.click()")
    page.wait_for_timeout(300)
    after_refusal = (
        page.is_hidden("#review-start"),
        len(analyses),
        page.locator(f"#diagram-review {_element_at('Shopper')}").count(),
    )

    assert start_hidden
    assert after_refusal == (True, 0, 1)

    page.unroute("**/confirm")
    with page.expect_request("**/analyze"):
        page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#review-panel", state="hidden")
    listed = page.evaluate(
        "(id) => fetch('/workspace/files/' + id + '/readings').then((r) => r.json())",
        added["id"],
    )
    confirmed = next(r for r in listed["readings"] if r["state"] == "confirmed")

    assert errors == []
    assert [analysis["readings"] for analysis in analyses] == [[confirmed["id"]]]
    assert "Shopper" in [element["name"] for element in confirmed["dfd"]["elements"]]


def test_an_edit_during_an_accepted_confirm_stays_and_holds_the_start(image_form):
    """An edit that the person makes while a confirm is in flight stays in
    the review after the service accepts the confirm, and the step holds
    back the start. The next confirm sends one analysis of the reading with
    that edit."""
    page, errors = image_form
    added = _confirmed_files_image_in_review(page)
    analyses = _analyses(page)
    _rename(page, "Browser", "Shopper")
    held: list = []
    page.route("**/confirm", lambda route: held.append(route))
    page.click("#diagram-review .reading-confirm button")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    _rename(page, "Shopper", "Buyer")
    held[0].continue_()
    page.wait_for_timeout(500)
    # The unroute waits for the answer: an unroute while a request is in
    # flight can hold that request.
    page.unroute("**/confirm")
    after_answer = (
        len(analyses),
        page.locator(f"#diagram-review {_element_at('Buyer')}").count(),
        page.is_hidden("#review-start"),
    )

    assert after_answer == (0, 1, True)

    with page.expect_request("**/analyze"):
        page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#review-panel", state="hidden")
    listed = page.evaluate(
        "(id) => fetch('/workspace/files/' + id + '/readings').then((r) => r.json())",
        added["id"],
    )
    confirmed = next(r for r in listed["readings"] if r["state"] == "confirmed")

    assert errors == []
    assert [analysis["readings"] for analysis in analyses] == [[confirmed["id"]]]
    assert "Buyer" in [element["name"] for element in confirmed["dfd"]["elements"]]


def test_an_edit_of_a_draft_during_an_accepted_confirm_stays(image_form):
    """A draft sends no save while its confirm is in flight, so an edit
    made then stays in the review after the service accepts the confirm,
    and the step holds back the start. The next confirm sends one analysis
    of the reading with that edit."""
    page, errors = image_form
    analyses = _analyses(page)
    _add_images(page, "net.png")
    _to_step(page)
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    _rename(page, "Browser", "Shopper")
    held: list = []
    page.route("**/confirm", lambda route: held.append(route))
    page.click("#diagram-review .reading-confirm button")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    _rename(page, "Shopper", "Buyer")
    page.wait_for_timeout(1000)
    held[0].continue_()
    page.wait_for_timeout(500)
    # The unroute waits for the answer: an unroute while a request is in
    # flight can hold that request.
    page.unroute("**/confirm")
    after_answer = (
        len(analyses),
        page.locator(f"#diagram-review {_element_at('Buyer')}").count(),
        page.is_hidden("#review-start"),
    )

    assert after_answer == (0, 1, True)

    with page.expect_request("**/analyze"):
        page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#review-panel", state="hidden")
    reading = analyses[0]["readings"][0]
    names = page.evaluate(
        """(id) => fetch('/workspace/readings/' + id).then((r) => r.json())
        .then((row) => row.dfd.elements.map((e) => e.name))""",
        reading,
    )

    assert errors == []
    assert len(analyses) == 1
    assert "Buyer" in names


def test_the_close_of_a_review_drops_its_edit_and_frees_the_start(image_form):
    """An edit of a confirmed reading holds back the start while its review
    is open. A leave of the step drops the edit, so the step shows the start
    again, and the analysis reads the confirmed reading."""
    page, errors = image_form
    added = _confirmed_files_image_in_review(page)
    analyses = _analyses(page)
    _rename(page, "Browser", "Shopper")
    edited_hidden = page.is_hidden("#review-start")
    page.click("#review-back")
    page.wait_for_selector("#description-panel:not([hidden])")
    _to_step(page)
    page.wait_for_selector("#review-start:not([hidden])")
    with page.expect_request("**/analyze"):
        page.click("#review-start")

    assert errors == []
    assert edited_hidden
    assert [analysis["readings"] for analysis in analyses] == [[added["reading"]["id"]]]


def _files_image(page, name: str, *, read: bool = True) -> dict:
    """Upload ``TINY_PNG`` to Files as the image ``name``, and give the
    service's answer. With ``read``, start the file's reading and add its
    draft to the answer as ``reading``."""
    added = page.evaluate(
        """([name, data]) => fetch('/workspace/files/images', {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name, data})}).then((r) => r.json())""",
        [name, TINY_PNG],
    )
    if read:
        added["reading"] = page.evaluate(READ_FILE, added["id"])
    return added


#: Start the first reading of a Files image, and give its first reading row
#: once the reading ends.
READ_FILE = """async (id) => {
  const base = '/workspace/files/' + encodeURIComponent(id);
  await fetch(base + '/read', {method: 'POST'});
  for (;;) {
    const view = await (await fetch(base + '/readings')).json();
    if (view.state !== 'reading') return view.readings[0] || null;
    await new Promise((done) => setTimeout(done, 50));
  }
}"""


def test_the_files_review_page_reads_a_stored_image_once(image_form):
    """An uploaded image stays unread in Files. Its review page starts the
    reading when it opens, shows the reading, and a reload of the page shows
    the same reading and starts no second one."""
    page, errors = image_form
    added = _files_image(page, "Network", read=False)
    page.goto("/files")
    page.wait_for_selector("#files-list td.name")
    listed = page.inner_text("#files-list tr")
    starts: list[str] = []
    page.on(
        "request",
        lambda request: (
            starts.append(request.url)
            if request.method == "POST" and request.url.endswith("/read")
            else None
        ),
    )
    page.goto(f"/files/{added['id']}/reading")
    page.wait_for_selector("#reading-host g.element")
    first = page.evaluate(READ_FILE, added["id"])
    page.reload()
    page.wait_for_selector("#reading-host g.element")
    again = page.evaluate(
        "(id) => fetch('/workspace/files/' + id + '/readings').then((r) => r.json())",
        added["id"],
    )

    assert errors == []
    assert "Not read yet" in listed
    assert len(starts) == 2  # the page once, and READ_FILE once
    assert (again["state"], [row["id"] for row in again["readings"]]) == (
        "read",
        [first["id"]],
    )


@pytest.mark.parametrize("retry", [True, False])
def test_the_files_review_page_offers_read_again_only_where_retry_says(
    image_form, retry
):
    """The review page of a failed Files image shows the reason, and "Read
    again" only where the ``retry`` field of the answer is true."""
    page, errors = image_form
    added = _files_image(page, "Network", read=False)
    page.route(
        f"**/workspace/files/{added['id']}/readings",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "state": "failed",
                    "message": "No diagram.",
                    "retry": retry,
                    "readings": [],
                }
            ),
        ),
    )
    page.goto(f"/files/{added['id']}/reading")
    page.wait_for_selector("#reading-problem:has-text('No diagram.')")

    assert errors == []
    assert page.is_visible("#read-again") is retry


def test_the_files_review_page_shows_a_failed_read_again_beside_the_reading(
    image_form,
):
    """A file that holds a reading and whose last "Read again" failed shows
    the reason beside the reading, and still offers "Read again"."""
    page, errors = image_form
    added = _files_image(page, "Network")
    page.route(
        f"**/workspace/files/{added['id']}/readings",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "state": "read",
                    "message": "No diagram.",
                    "retry": True,
                    "readings": [added["reading"]],
                }
            ),
        ),
    )
    page.goto(f"/files/{added['id']}/reading")
    page.wait_for_selector("#reading-host g.element")
    page.wait_for_selector("#reading-problem:has-text('No diagram.')")

    assert errors == []
    assert page.is_visible("#read-again") is True


def test_a_discard_of_a_draft_reading_asks_first(image_form):
    """ "Discard the draft" opens the confirmation. Cancel keeps the draft,
    and "Discard the draft" in the dialog deletes it."""
    page, errors = image_form
    added = _files_image(page, "Network", read=False)
    page.goto(f"/files/{added['id']}/reading")
    page.wait_for_selector("#reading-host g.element")
    page.click("#discard-draft")
    confirmation(page).get_by_role("button", name="Cancel").click()
    assert page.is_visible("#discard-draft")
    page.click("#discard-draft")
    confirmation(page).get_by_role("button", name="Discard the draft").click()
    page.wait_for_selector("#discard-draft", state="hidden")
    assert errors == []


def test_a_confirm_on_the_files_review_page_shows_the_confirmed_reading(
    image_form,
):
    """Confirm on the review page of a Files image says so, states that
    analyses use the reading, and hides "Discard the draft"."""
    page, errors = image_form
    added = _files_image(page, "Network", read=False)
    page.goto(f"/files/{added['id']}/reading")
    page.wait_for_selector("#reading-host g.element")
    draft = (
        page.inner_text("#reading-state"),
        page.is_visible("#discard-draft"),
    )
    page.click("#reading-host .reading-confirm button")
    page.wait_for_selector("#reading-notice:not([hidden])")
    page.wait_for_selector("#discard-draft", state="hidden")
    notice = page.inner_text("#reading-notice")
    state = page.inner_text("#reading-state")
    problem = page.is_visible("#reading-problem")

    assert errors == []
    assert draft == (
        "This reading is a draft. Confirm it before an analysis can use it.",
        True,
    )
    assert notice == (
        "The reading is confirmed. Each later analysis that uses this file uses it."
    )
    assert state.startswith("This reading is confirmed, and analyses use it.")
    assert problem is False


def _categories_shown(page) -> tuple[int, str]:
    """The count of square sets in the open reading editor, and the text of
    its status region."""
    return (
        page.locator(".reading-categories").count(),
        page.locator(".reading-editor [aria-live]").inner_text(),
    )


def test_the_files_review_page_shows_no_threat_categories(image_form):
    """The review of a Files image shows no threat categories for a selected
    element, and its status region stays empty after a type change."""
    page, errors = image_form
    added = _files_image(page, "Network", read=False)
    page.goto(f"/files/{added['id']}/reading")
    page.click("#reading-host g.element >> nth=0")
    page.wait_for_selector("#reading-host .reading-selected:not([hidden])")
    page.select_option('#reading-host [data-field="type"]', "unknown")
    shown = _categories_shown(page)

    assert errors == []
    assert shown == (0, "")


def test_the_step_review_shows_the_threat_categories_while_a_framework_asks(
    image_form,
):
    """The review in the step shows the threat categories of the selected
    element only while a ticked framework carries
    ``data-element-categories``."""
    page, errors = image_form
    _add_images(page, "net.png")
    page.wait_for_selector("#diagram-rows li:has-text('net.png · Stored')")
    steps = {}
    for ticked in (
        'input[name="framework"]:not([data-element-categories])',
        'input[name="framework"][data-element-categories]',
    ):
        open_frameworks(page)
        for box in page.locator('input[name="framework"]:checked').all():
            box.uncheck()
        page.locator(ticked).first.check()
        close_frameworks(page)
        _to_step(page)
        page.wait_for_selector("#diagram-review-host g.element")
        page.click("#diagram-review-host g.element >> nth=0")
        page.wait_for_selector("#diagram-review-host .reading-selected:not([hidden])")
        steps[ticked] = _categories_shown(page)
        page.click("#review-back")
        page.wait_for_selector("#description-panel:not([hidden])")
    other, asking = steps.values()

    assert errors == []
    assert other[0] == 0
    assert asking[0] == 1


def test_a_save_answer_keeps_the_label_editor_that_the_person_opened(
    image_form,
):
    """The answer of a save that arrives while a label editor is open leaves
    that editor open, with its text and the focus."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "PUT")
    _rename(page, "Browser", "Shopper")
    page.evaluate("fireSaves()")
    page.dblclick(_element_at("API"))
    page.wait_for_selector(".reading-label-edit input")
    page.evaluate("window.releaseFirst()")
    page.wait_for_function("() => window.answered >= 1")
    page.wait_for_timeout(100)
    editors = page.locator(".reading-label-edit").count()
    text = page.input_value(".reading-label-edit input")
    focused = page.evaluate(
        "Boolean(document.activeElement.closest('.reading-label-edit'))"
    )

    assert errors == []
    assert (editors, text, focused) == (1, "API", True)


def test_both_menus_offer_the_image_item_where_the_service_reads_images(image_form):
    """Where the service reads images, the menu of the analysis form and the
    menu of the Files page each offer the image item below the text items,
    and it opens the file chooser with only the image extensions."""
    page, errors = image_form
    images = ",".join(IMAGE_EXTENSIONS)
    page.click("#upload")
    assert (
        page.inner_text("#upload-menu") == f"{TEXT_ITEMS}\n{IMAGE_ITEM}\n{FILES_ITEM}"
    )
    page.keyboard.press("Escape")
    assert accepts_of(page, "#upload", "upload-menu", "upload-file")[IMAGE_FORMAT] == (
        images,
        True,
    )
    page.goto("/files")
    page.click("#upload-file-button")
    assert page.inner_text("#file-menu") == f"{TEXT_ITEMS}\n{IMAGE_ITEM}"
    page.keyboard.press("Escape")
    assert accepts_of(page, "#upload-file-button", "file-menu", "file-input")[
        IMAGE_FORMAT
    ] == (images, False)
    assert errors == []


def test_cancel_during_the_read_of_a_files_image_keeps_the_page(image_form):
    """Cancel during the read of an image closes the dialog, and the page
    stays on Files. The service still keeps the file, and the page says so
    when the read ends."""
    import base64

    page, errors = image_form
    page.goto("/files")
    held: list = []
    page.route("**/workspace/files/images", lambda route: held.append(route))
    page.click("#upload-file-button")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("file-menu", "net.png"))
    chosen.value.set_files(
        {
            "name": "net.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(TINY_PNG),
        }
    )
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    page.click("#upload-cancel")
    waiting = page.inner_text("#files-notice")
    with page.expect_response("**/workspace/files/images"):
        held[0].continue_()
    page.wait_for_selector("#files-list td.name")
    page.wait_for_timeout(200)

    assert errors == []
    assert page.is_hidden("#upload-dialog")
    assert waiting == (
        "The service still checks “net.png”. When the check ends, the page says"
        " whether the file is in Files."
    )
    assert page.url.endswith("/files")
    assert page.inner_text("#files-list td.name") == "net.png"
    assert page.inner_text("#files-notice") == (
        "“net.png” is in Files. Select Review to read it."
    )


def test_a_refused_image_shows_on_its_row_and_the_wait_line_counts_each_state(
    image_form,
):
    """An image over the size limit shows as a Failed row with the reason,
    not at the foot of the form. The line under "Prepare analysis" counts the
    rows of each state that holds it back."""
    import base64

    from katra.images import MAX_IMAGE_BYTES, TOO_LARGE_FILE

    page, errors = image_form
    page.click("#upload")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("upload-menu", "a.png"))
    chosen.value.set_files(
        [
            {
                "name": "big.png",
                "mimeType": "image/png",
                "buffer": b"\0" * (MAX_IMAGE_BYTES + 1),
            },
            {
                "name": "ok.png",
                "mimeType": "image/png",
                "buffer": base64.b64decode(TINY_PNG),
            },
        ]
    )
    page.wait_for_selector("#diagram-rows li:has-text('ok.png · Stored')")
    big = page.inner_text("#diagram-rows li:has-text('big.png')")
    wait = page.inner_text("#diagram-wait")
    foot = page.is_visible("#problem")

    assert errors == []
    assert big.startswith(f"Diagram: big.png · Failed: {TOO_LARGE_FILE}")
    assert wait == "1 diagram is not ready: 1 failed."
    assert foot is False


def test_a_files_image_deleted_before_the_analysis_shows_its_row_as_missing(
    image_form,
):
    """Where the service refuses the analysis because a Files image is gone,
    the step closes its review, the form reads Files again, and the row of
    that image shows as Missing."""
    page, errors = image_form
    added = _files_image(page, "Network")
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open] #files-rows label")
    page.check("#files-rows input[type=checkbox]")
    page.click("#files-select")
    _to_step(page)
    _delete_before_the_analysis(page, f"/workspace/files/{added['id']}")
    with page.expect_response("**/analyze"):
        page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#diagram-rows li:has-text('Network · Missing')")

    assert errors == []
    assert page.is_hidden("#review-panel")
    assert page.is_hidden("#diagram-review")
    assert page.is_disabled("#go")


def _read_ended_after_an_escape(image_form, answer) -> tuple[str, bool, bool]:
    """Press Escape during the read of an image on the Files page, then
    give the held upload ``answer(route)``. The problem line, whether the
    notice of the read is hidden, and whether the page stays on Files."""
    import base64

    page, errors = image_form
    page.goto("/files")
    held: list = []
    page.route("**/workspace/files/images", lambda route: held.append(route))
    page.click("#upload-file-button")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("file-menu", "net.png"))
    chosen.value.set_files(
        {
            "name": "net.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(TINY_PNG),
        }
    )
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    page.keyboard.press("Escape")
    page.wait_for_selector("#files-notice:not([hidden])")
    answer(held[0])
    page.wait_for_selector("#files-problem:not([hidden])")
    assert errors == []
    assert page.is_hidden("#upload-dialog")
    return (
        page.inner_text("#files-problem"),
        page.is_hidden("#files-notice"),
        page.url.endswith("/files"),
    )


@pytest.mark.parametrize("status", [422, 502])
def test_a_refused_read_after_an_escape_says_the_file_is_not_in_files(
    image_form, status
):
    """Escape during the read of an image closes the dialog as Cancel does.
    Where the service then refuses the image, with any status, it keeps no
    file: the page says so, with the reason, and clears the line of the
    read."""
    seen = _read_ended_after_an_escape(
        image_form,
        lambda route: route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps({"message": "The model could not read the image."}),
        ),
    )

    assert seen == (
        (
            "“net.png” is not in Files. The model could not read the image. To try"
            " again, upload the image again."
        ),
        True,
        True,
    )


def test_a_lost_answer_after_an_escape_says_the_page_does_not_know(image_form):
    """Where the answer of a read after an Escape is lost, the page says that
    it does not know whether the file is in Files, and reads the list
    again."""
    page, _ = image_form

    def lost(route) -> None:
        # A file that the list of the page does not show yet.
        page.evaluate(
            """() => fetch('/workspace/files', {method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name: 'notes', kind: 'transcript',
              format: 'text/plain', text: 'Ana: hi'})})"""
        )
        route.abort()

    seen = _read_ended_after_an_escape(image_form, lost)
    page.wait_for_selector("#files-list td.name")
    listed = page.inner_text("#files-list td.name")

    assert seen == (
        (
            "The page does not know whether “net.png” is in Files. The connection"
            " was interrupted. Check Files before you upload again."
        ),
        True,
        True,
    )
    assert listed == "notes"


def test_a_lost_answer_with_the_dialog_open_reads_the_list_again(image_form):
    """Where the answer of a read is lost while the dialog stays open, the
    dialog says so, and the page reads the list again."""
    import base64

    page, errors = image_form
    page.goto("/files")
    page.wait_for_selector("#files-empty", state="visible")

    def lost(route) -> None:
        # A file that the list of the page does not show yet.
        page.evaluate(
            """() => fetch('/workspace/files', {method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name: 'notes', kind: 'transcript',
              format: 'text/plain', text: 'Ana: hi'})})"""
        )
        route.abort()

    page.route("**/workspace/files/images", lost)
    page.click("#upload-file-button")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("file-menu", "net.png"))
    chosen.value.set_files(
        {
            "name": "net.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(TINY_PNG),
        }
    )
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    page.wait_for_selector("#upload-problem:not([hidden])")
    page.wait_for_selector("#files-list td.name")

    assert errors == []
    assert page.inner_text("#upload-problem") == (
        "The page does not know whether “net.png” is in Files. The connection"
        " was interrupted. Check Files before you upload again."
    )
    assert page.inner_text("#files-list td.name") == "notes"


#: Answers of an image upload that are not the service's: a proxy's error
#: page, and a JSON body whose message is empty or not a string.
NOT_THE_SERVICE = {
    "proxy": {"status": 502, "content_type": "text/html", "body": "<h1>Bad</h1>"},
    "empty": {
        "status": 502,
        "content_type": "application/json",
        "body": '{"message": ""}',
    },
    "number": {
        "status": 502,
        "content_type": "application/json",
        "body": '{"message": 5}',
    },
}


@pytest.mark.parametrize("shape", sorted(NOT_THE_SERVICE))
@pytest.mark.parametrize("escaped", [True, False])
def test_an_answer_not_from_the_service_says_the_page_does_not_know(
    image_form, shape, escaped
):
    """An answer of an image upload that is not the service's refusal does
    not say whether the service kept the file. The page says that it does
    not know, in the dialog or, after an Escape, above the list, and reads
    the list again."""
    import base64

    page, errors = image_form
    page.goto("/files")
    page.wait_for_selector("#files-empty", state="visible")
    held: list = []
    page.route("**/workspace/files/images", lambda route: held.append(route))
    page.click("#upload-file-button")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("file-menu", "net.png"))
    chosen.value.set_files(
        {
            "name": "net.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(TINY_PNG),
        }
    )
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    if escaped:
        page.keyboard.press("Escape")
        page.wait_for_selector("#files-notice:not([hidden])")
    # A file that the list of the page does not show yet.
    page.evaluate(
        """() => fetch('/workspace/files', {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name: 'notes', kind: 'transcript',
          format: 'text/plain', text: 'Ana: hi'})})"""
    )
    held[0].fulfill(**NOT_THE_SERVICE[shape])
    line = "#files-problem" if escaped else "#upload-problem"
    page.wait_for_selector(f"{line}:not([hidden])")
    page.wait_for_selector("#files-list td.name")

    assert errors == []
    assert page.inner_text(line) == (
        "The page does not know whether “net.png” is in Files. The answer did"
        " not come from the service. Check Files before you upload again."
    )
    assert page.inner_text("#files-list td.name") == "notes"


def test_an_answer_with_no_id_closes_the_dialog_and_gives_save_back(image_form):
    """A read whose answer names no file closes the dialog, says that the
    file is in Files, and leaves Save on for the next upload."""
    import base64

    page, errors = image_form
    page.goto("/files")
    page.route(
        "**/workspace/files/images",
        lambda route: route.fulfill(
            status=201,
            content_type="application/json",
            body=json.dumps({"name": "net.png"}),
        ),
    )
    page.click("#upload-file-button")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("file-menu", "net.png"))
    chosen.value.set_files(
        {
            "name": "net.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(TINY_PNG),
        }
    )
    page.wait_for_selector("#upload-dialog[open]")
    page.click("#upload-save")
    page.wait_for_selector("#files-notice:not([hidden])")
    notice = page.inner_text("#files-notice")
    upload_to_files(page, "notes.txt", "Ana: hi")
    page.wait_for_selector("#upload-dialog[open]")

    assert errors == []
    assert notice == "“net.png” is in Files. Select Review to read it."
    assert page.is_enabled("#upload-save")


def _prepare_ready(page) -> None:
    page.fill("#analysis-name", "Image analysis")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)


def _to_step(page) -> None:
    """Name the analysis and tick a framework where the form holds neither,
    select "Prepare analysis", and wait for the review step."""
    if not page.input_value("#analysis-name"):
        page.fill("#analysis-name", "Image analysis")
    if not page.locator('input[name="framework"]:checked').count():
        open_frameworks(page)
        page.locator('input[name="framework"]').first.check()
        close_frameworks(page)
    page.wait_for_selector("#go:enabled")
    page.click("#go")
    page.wait_for_selector("#review-panel:not([hidden])")


def _delete_before_the_analysis(page, path: str) -> None:
    """Delete ``path`` when the page sends ``/analyze``, before the service
    reads the request."""

    def delete_first(route) -> None:
        page.evaluate("(path) => fetch(path, {method: 'DELETE'})", path)
        route.continue_()

    page.route("**/analyze", delete_first)


def test_a_gone_reading_closes_its_open_review(image_form):
    """Where the service refuses the analysis because the reading of a
    direct row is gone, the step closes its review and returns to the form,
    and the row shows as Missing."""
    page, errors = image_form
    _add_images(page, "net.png")
    _to_step(page)
    page.wait_for_selector("#diagram-review-host .reading-editor")
    reading = page.evaluate("formDiagrams.readingIds()[0]")
    _delete_before_the_analysis(page, f"/workspace/readings/{reading}")
    with page.expect_response("**/analyze"):
        page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#diagram-rows li:has-text('net.png · Missing')")

    assert errors == []
    assert page.is_hidden("#diagram-review")
    assert page.locator("#diagram-review-host .reading-editor").count() == 0
    assert page.is_disabled("#go")


def test_a_direct_image_gone_before_the_step_shows_its_row_as_missing(
    image_form,
):
    """The step asks for the state of each image. An image that the service
    no longer holds shows as Missing, and the analysis does not start."""
    page, errors = image_form
    analyses: list[str] = []
    page.on(
        "request",
        lambda request: (
            analyses.append(request.url) if request.url.endswith("/analyze") else None
        ),
    )
    _add_images(page, "net.png")
    page.wait_for_selector("#diagram-rows li:has-text('net.png · Stored')")
    page.evaluate(
        "(id) => fetch('/workspace/readings/' + id, {method: 'DELETE'})",
        page.evaluate("formDiagrams.readingIds()[0]"),
    )
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('net.png · Missing')")
    page.wait_for_timeout(300)

    assert errors == []
    assert analyses == []
    assert page.is_hidden("#review-start")


def test_the_files_dialog_adds_images_only_while_the_analysis_has_room(image_form):
    """The Files dialog adds a ticked image only while the analysis takes
    another source, and says why it left the rest out."""
    page, errors = image_form
    for name in ("First", "Second"):
        _files_image(page, name)
    page.fill("#description", "A web app talks to a database.")
    # The description takes one source, and one place stays free.
    room = page.evaluate("formDiagrams.maxSources") - 2
    _add_images(page, *[f"{n}.png" for n in range(room)])
    page.wait_for_function(
        f"document.querySelectorAll('#diagram-rows li.diagram-row').length === {room}"
    )
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open] #files-rows label")
    for tick in page.locator("#files-rows input[type=checkbox]").all():
        tick.check()
    page.click("#files-select")
    rows = page.locator("#diagram-rows li.diagram-row").count()
    problem = page.inner_text("#problem")

    assert errors == []
    assert rows == room + 1
    assert problem.startswith("An analysis takes at most")


def test_the_files_dialog_adds_text_files_only_while_the_analysis_has_room(
    image_form,
):
    """The text files of the Files dialog take the one room rule of the
    form: a ticked file goes in only while the analysis takes another
    source."""
    page, errors = image_form
    for name in ("first.vtt", "second.vtt"):
        page.evaluate(
            """(name) => fetch('/workspace/files', {method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name, kind: 'transcript', format: 'text/plain',
            text: 'Ana: hi'})})""",
            name,
        )
    page.fill("#description", "A web app talks to a database.")
    # The description takes one source, and one place stays free.
    room = page.evaluate("formDiagrams.maxSources") - 2
    _add_images(page, *[f"{n}.png" for n in range(room)])
    page.wait_for_function(
        f"document.querySelectorAll('#diagram-rows li.diagram-row').length === {room}"
    )
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open] #files-rows label")
    for tick in page.locator("#files-rows input[type=checkbox]").all():
        tick.check()
    page.click("#files-select")
    chosen = page.locator("#chosen-files li").count()
    problem = page.inner_text("#problem")

    assert errors == []
    assert chosen == 1
    assert problem.startswith("An analysis takes at most")


def test_one_choice_keeps_one_file_of_each_kind_and_names_it(page):
    """Of two transcripts in one choice, the form keeps the first one, and
    says which one it keeps."""
    page.click("#upload")
    with page.expect_file_chooser() as chosen:
        page.click(upload_item("upload-menu", "first.txt"))
    chosen.value.set_files(
        [
            {"name": "first.txt", "mimeType": "text/plain", "buffer": b"Ana: hi"},
            {"name": "second.txt", "mimeType": "text/plain", "buffer": b"Bo: hi"},
        ]
    )
    page.wait_for_selector("#transcript-note:not([hidden])")
    page.wait_for_selector("#problem:not([hidden])")
    kept = page.inner_text("#transcript-name")
    problem = page.inner_text("#problem")

    assert kept == "first.txt"
    assert problem == "The form takes one uploaded transcript. It keeps first.txt."


def test_a_row_whose_reading_went_opens_no_review(image_form):
    """A row whose reading is gone shows as Missing, and its Check opens
    no editor on the reading that it held."""
    page, errors = image_form
    _add_images(page, "gone.png")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('gone.png · To check')")
    page.evaluate(
        """() => fetch('/workspace/readings/' + formDiagrams.readingIds()[0],
        {method: 'DELETE'})"""
    )
    page.click("#review-rows >> button:text-is('Check')")
    page.wait_for_selector("#review-rows li:has-text('gone.png · Missing')")
    shown = page.is_visible("#diagram-review")
    editors = page.locator("#diagram-review .reading-editor").count()

    assert errors == []
    assert (shown, editors) == (False, 0)


def test_a_remove_during_the_read_of_the_file_sends_no_image(image_form):
    """A Remove while the page still reads the image file sends the image
    to no route."""
    page, errors = image_form
    posts: list[str] = []
    page.on(
        "request",
        lambda request: (
            posts.append(request.url)
            if request.method == "POST" and request.url.endswith("/workspace/readings")
            else None
        ),
    )
    page.evaluate(
        """() => { const read = FileReader.prototype.readAsDataURL;
        window.heldReads = [];
        FileReader.prototype.readAsDataURL = function (file) {
          window.heldReads.push(() => read.call(this, file)); }; }"""
    )
    _add_images(page, "held.png")
    page.wait_for_selector("#diagram-rows li:has-text('held.png · Checking')")
    page.wait_for_function("window.heldReads.length === 1")
    page.click("#diagram-rows li:has-text('held.png') >> button:text-is('Remove')")
    page.evaluate("() => window.heldReads.forEach((go) => go())")
    page.wait_for_timeout(500)
    rows = page.locator("#diagram-rows li.diagram-row").count()

    assert errors == []
    assert (rows, posts) == (0, [])


def test_the_review_shows_the_origin_that_the_server_decides(image_form):
    """After each save, the review shows the ``origin`` of the saved row,
    which the server decides from the draft of the model's read. A renamed
    read element shows as added by the person; a read element that the
    person deletes and adds again shows as read."""
    page, errors = image_form
    added = "You added this item."
    _add_images(page, "net.png")
    _to_step(page)
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")

    def saved(action) -> None:
        with page.expect_response(
            lambda answer: answer.request.method == "PUT" and answer.ok
        ):
            action()

    def pick(name: str) -> None:
        # A click on the selected item clears the selection.
        page.click(_element_at(name))
        if page.locator(".reading-selected").is_hidden():
            page.click(_element_at(name))
        page.wait_for_selector(f'g.element.picked[aria-label^="{name},"]')
        page.locator(".reading-selected").wait_for()

    def rename() -> None:
        page.dblclick(_element_at("Browser"))
        page.fill(".reading-label-edit input", "Shopper")
        page.keyboard.press("Enter")

    saved(rename)
    pick("Shopper")
    page.locator(".reading-selected .reading-note", has_text=added).wait_for()
    renamed_notes = page.locator(".reading-selected .reading-note").all_inner_texts()

    def delete() -> None:
        page.click(_element_at("API"))
        page.keyboard.press("Delete")

    def add_again() -> None:
        page.click("text=+ Element")
        page.keyboard.type("API")
        page.keyboard.press("Enter")

    saved(delete)
    saved(add_again)
    pick("API")
    page.wait_for_function(
        "(words) => ![...document.querySelectorAll("
        "'.reading-selected .reading-note')].some(p => p.textContent === words)",
        arg=added,
    )
    again_notes = page.locator(".reading-selected .reading-note").all_inner_texts()

    assert errors == []
    assert added in renamed_notes
    assert added not in again_notes


#: The time that the review waits after an edit before it saves the draft:
#: ``SAVE_DELAY_MS`` of ``reading_review.js``.
SAVE_DELAY_MS = 600

#: A page script that holds each timer of the review's save delay until the
#: test calls ``fireSaves()``, so the test decides when an unsaved edit saves.
HELD_SAVE_TIMERS = """() => {
  const later = window.setTimeout;
  const stop = window.clearTimeout;
  const held = new Map();
  let next = 1e9;
  window.setTimeout = (fn, ms, ...rest) => {
    if (ms !== SAVE_DELAY_MS) return later(fn, ms, ...rest);
    held.set(++next, fn);
    return next;
  };
  window.clearTimeout = (id) => (held.delete(id) ? undefined : stop(id));
  window.fireSaves = () => {
    const due = [...held.values()];
    held.clear();
    due.forEach((fn) => fn());
  };
}""".replace("SAVE_DELAY_MS", str(SAVE_DELAY_MS))


def test_the_held_save_delay_is_the_delay_of_the_review():
    """The page script of the tests holds the timers of the delay that
    ``reading_review.js`` states."""
    script = (REPO_ROOT / "webapp" / "static" / "reading_review.js").read_text(
        encoding="utf-8"
    )
    stated = re.search(r"const SAVE_DELAY_MS = (\d+);", script)

    assert stated is not None
    assert int(stated.group(1)) == SAVE_DELAY_MS


#: A page script that holds the first request of the method that it takes
#: until the test calls ``releaseFirst()``, and counts the requests of that
#: method that the page sends (``sent``) and the answers whose body the page
#: read (``answered``). The page reads each body with ``json()``. It also
#: counts the reads of a reading that the page sends (``reads``).
HELD_FIRST_REQUEST = """(method) => {
  const send = window.fetch;
  window.sent = 0;
  window.answered = 0;
  window.reads = 0;
  window.fetch = (url, init = {}) => {
    if ((init.method || 'GET') === 'GET' && url.includes('/readings')) window.reads += 1;
    if (init.method !== method) return send(url, init);
    window.sent += 1;
    const go = () => send(url, init).then((answer) => {
      const json = answer.json.bind(answer);
      answer.json = () => json().finally(() => { window.answered += 1; });
      return answer;
    });
    if (window.sent > 1) return go();
    return new Promise((resolve) => { window.releaseFirst = () => resolve(go()); });
  };
}"""


def _open_review(page, name: str) -> None:
    page.click(f"#review-rows li:has-text('{name}') >> button:text-is('Check')")
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    page.wait_for_function(
        "(name) => document.getElementById('diagram-review-name').textContent === name",
        arg=name,
    )


def _rename(page, old: str, new: str) -> None:
    page.dblclick(_element_at(old))
    page.fill(".reading-label-edit input", new)
    page.keyboard.press("Enter")
    page.wait_for_selector(_element_at(new))


def _stored_names(page, index: int) -> list[str]:
    """The element names of the draft that the service stores for the image
    row ``index``."""
    return page.evaluate(
        """(index) => fetch('/workspace/readings/' + formDiagrams.readingIds()[index])
        .then((r) => r.json()).then((row) => row.dfd.elements.map((e) => e.name))""",
        index,
    )


def _refuse_requests(page, method: str, pattern: str) -> None:
    """Answer each ``method`` request to ``pattern`` with a refusal that is
    not the service's JSON."""
    page.route(
        pattern,
        lambda route: (
            route.fulfill(status=500, body="down")
            if route.request.method == method
            else route.continue_()
        ),
    )


def _two_rows_in_review(page) -> None:
    _add_images(page, "a.png", "b.png")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('a.png · To check')")
    page.wait_for_selector("#review-rows li:has-text('b.png · To check')")
    page.evaluate(HELD_SAVE_TIMERS)
    _open_review(page, "a.png")


def _close_during_a_confirm(page, *, newer: bool, answer) -> tuple[dict, str, int]:
    """Rename an element of the draft a.png, hold its confirm, rename again
    where ``newer``, open b.png, and give the held confirm ``answer(route)``.
    The reading that the service holds for a.png, the problem line, and the
    count of the saves that the page sent after the answer."""
    _two_rows_in_review(page)
    _rename(page, "Browser", "Shopper")
    held: list = []
    page.route("**/confirm", lambda route: held.append(route))
    page.click("#diagram-review .reading-confirm button")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    if newer:
        _rename(page, "Shopper", "Buyer")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.wait_for_timeout(300)
    puts: list[str] = []
    page.on(
        "request",
        lambda request: puts.append(request.url) if request.method == "PUT" else None,
    )
    # The route stays: an unroute while the save of the close is in flight
    # can hold that save.
    answer(held[0])
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    page.wait_for_timeout(300)
    reading = page.evaluate(
        """(id) => fetch('/workspace/readings/' + id).then((r) => r.json())
        .then((row) => ({state: row.state, names: row.dfd.elements.map((e) => e.name)}))""",
        page.evaluate("formDiagrams.readingIds()[0]"),
    )
    return reading, page.inner_text("#diagram-review-problem"), len(puts)


def _refuse_the_confirm(route) -> None:
    route.fulfill(
        status=422,
        content_type="application/json",
        body='{"message": "The test refuses the confirm."}',
    )


@pytest.mark.parametrize(
    ("newer", "answer", "held", "problem", "saves"),
    [
        (
            False,
            _refuse_the_confirm,
            ("draft", "Shopper"),
            "The service did not confirm a.png. The test refuses the confirm.",
            1,
        ),
        (
            True,
            _refuse_the_confirm,
            ("draft", "Buyer"),
            "The service did not confirm a.png. The test refuses the confirm.",
            1,
        ),
        (False, lambda route: route.continue_(), ("confirmed", "Shopper"), "", 0),
        (
            True,
            lambda route: route.continue_(),
            ("confirmed", "Shopper"),
            (
                "The service confirmed a.png without your last edit."
                " Open it to edit it again."
            ),
            0,
        ),
    ],
    ids=["refused", "refused-newer-edit", "accepted", "accepted-newer-edit"],
)
def test_a_close_during_a_confirm_saves_after_the_answer(
    image_form, newer, answer, held, problem, saves
):
    """A close of a draft's review while its confirm is in flight waits for
    the answer of the confirm. After a refusal, the close saves the edit
    and the line says that the service did not confirm the row. After an
    acceptance, the close sends no save, and the line names an edit that
    the confirm did not hold."""
    page, errors = image_form
    reading, shown, sent = _close_during_a_confirm(page, newer=newer, answer=answer)
    state, name = held

    assert errors == []
    assert (reading["state"], name in reading["names"]) == (state, True)
    assert (shown, sent) == (problem, saves)


@pytest.mark.parametrize("newer", [False, True], ids=["one-edit", "newer-edit"])
def test_a_close_during_a_confirm_that_ends_the_session_sends_no_save(
    image_form, newer
):
    """A 401 of the confirm of a closed review goes to the login, and the
    close sends no save, also of an edit newer than the confirm."""
    page, errors = image_form
    _two_rows_in_review(page)
    _rename(page, "Browser", "Shopper")
    held: list = []
    page.route("**/confirm", lambda route: held.append(route))
    page.click("#diagram-review .reading-confirm button")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    if newer:
        _rename(page, "Shopper", "Buyer")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.wait_for_timeout(300)
    puts: list[str] = []
    page.on(
        "request",
        lambda request: puts.append(request.url) if request.method == "PUT" else None,
    )
    with page.expect_navigation(url="**/login**"):
        held[0].fulfill(
            status=401,
            content_type="application/json",
            body=json.dumps({"reason": "session-ended", "message": "Log in."}),
        )

    assert errors == []
    assert puts == []


def test_an_accepted_confirm_that_drops_an_edit_starts_no_analysis(image_form):
    """Where the service accepts the confirm of a closed review that held a
    newer edit, the step starts no analysis by itself, also with each other
    image confirmed. The line names the edit that the confirm did not hold,
    and the person starts the analysis."""
    page, errors = image_form
    analyses = _analyses(page)
    _two_rows_in_review(page)
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.wait_for_function(
        "() => document.getElementById('diagram-review-name').textContent === 'b.png'"
    )
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    page.click("#diagram-review .reading-confirm button")
    page.wait_for_selector("#review-rows li:has-text('b.png · Confirmed')")
    page.wait_for_function(
        "() => document.getElementById('diagram-review-name').textContent === 'a.png'"
    )
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    _rename(page, "Browser", "Shopper")
    held: list = []
    page.route("**/confirm", lambda route: held.append(route))
    page.click("#diagram-review .reading-confirm button")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    _rename(page, "Shopper", "Buyer")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Open')")
    page.wait_for_timeout(300)
    held[0].continue_()
    page.wait_for_selector("#review-rows li:has-text('a.png · Confirmed')")
    page.wait_for_timeout(500)
    after_answer = (
        len(analyses),
        page.evaluate(
            "document.getElementById('diagram-review-problem')?.textContent ?? null"
        ),
    )

    assert after_answer == (
        0,
        "The service confirmed a.png without your last edit. Open it to edit it again.",
    )

    page.wait_for_selector("#review-start:not([hidden])")
    with page.expect_request("**/analyze"):
        page.click("#review-start")

    assert errors == []
    assert len(analyses) == 1


@pytest.mark.parametrize(
    ("newer", "answer", "held", "line"),
    [
        (
            False,
            _refuse_the_confirm,
            "draft",
            "The service did not confirm net.png. The test refuses the confirm.",
        ),
        (False, lambda route: route.continue_(), "confirmed", ""),
        (
            True,
            lambda route: route.continue_(),
            "confirmed",
            (
                "The service confirmed net.png without your last edit."
                " Open it to edit it again."
            ),
        ),
    ],
    ids=["refused", "accepted", "accepted-newer-edit"],
)
def test_back_during_a_confirm_shows_its_outcome_on_the_form(
    image_form, newer, answer, held, line
):
    """A move back to the form while a confirm is in flight closes the
    review. The form's problem area shows the line of that close once the
    confirm answers, and the service holds the confirmed edit."""
    page, errors = image_form
    _add_images(page, "net.png")
    _to_step(page)
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    page.evaluate(HELD_SAVE_TIMERS)
    _rename(page, "Browser", "Shopper")
    held_routes: list = []
    page.route("**/confirm", lambda route: held_routes.append(route))
    page.click("#diagram-review .reading-confirm button")
    for _ in range(100):
        if held_routes:
            break
        page.wait_for_timeout(50)
    if newer:
        _rename(page, "Shopper", "Buyer")
    page.click("#review-back")
    page.wait_for_selector("#description-panel:not([hidden])")
    answer(held_routes[0])
    page.wait_for_timeout(800)
    page.unroute("**/confirm")
    shown = page.evaluate(
        "() => { const p = document.getElementById('problem');"
        " return p.hidden ? '' : p.textContent; }"
    )
    reading = page.evaluate(
        """(id) => fetch('/workspace/readings/' + id).then((r) => r.json())
        .then((row) => ({state: row.state, names: row.dfd.elements.map((e) => e.name)}))""",
        page.evaluate("formDiagrams.readingIds()[0]"),
    )

    assert errors == []
    assert shown == line
    assert (reading["state"], "Shopper" in reading["names"]) == (held, True)


def test_a_close_of_the_review_sends_the_unsaved_edit(image_form):
    """An unsaved edit goes to the service at once when the
    person opens another row's review, and that review opens after the save."""
    page, errors = image_form
    _two_rows_in_review(page)
    _rename(page, "Browser", "Shopper")
    _open_review(page, "b.png")
    problem = page.inner_text("#diagram-review-problem")

    assert errors == []
    assert "Shopper" in _stored_names(page, 0)
    assert problem == ""


def test_a_failed_save_at_the_close_of_the_review_says_so(image_form):
    """Where the save of the unsaved edit fails at the close of the review,
    the next review says which row's edit the service did not keep."""
    page, errors = image_form
    _two_rows_in_review(page)
    _refuse_requests(page, "PUT", "**/workspace/readings/*")
    _rename(page, "Browser", "Shopper")
    _open_review(page, "b.png")
    page.wait_for_selector("#diagram-review-problem:not([hidden])")
    problem = page.inner_text("#diagram-review-problem")

    assert errors == []
    assert (
        problem
        == "Your last edit of a.png is not saved. The service did not save the edit."
    )


def test_a_save_waits_for_the_save_in_flight_and_the_newest_edit_stays(
    image_form,
):
    """The review sends one save at a time: an edit made while a save is in
    flight goes after that save's answer, so the service stores the newest
    edit even where the network holds the older save."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "PUT")
    _rename(page, "Browser", "First")
    page.evaluate("fireSaves()")
    _rename(page, "First", "Second")
    page.evaluate("fireSaves()")
    sent_while_held = page.evaluate("window.sent")
    page.evaluate("window.releaseFirst()")
    page.wait_for_function("() => window.answered >= 2")
    sent = page.evaluate("window.sent")
    stored = _stored_names(page, 0)

    assert errors == []
    assert (sent_while_held, sent) == (1, 2)
    assert "Second" in stored


def test_a_close_during_a_save_sends_the_unsaved_edit_after_it(image_form):
    """An edit made while a save is in flight goes after that save when the
    person opens another row's review, and that review opens after both."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "PUT")
    _rename(page, "Browser", "First")
    page.evaluate("fireSaves()")
    _rename(page, "First", "Second")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.evaluate("window.releaseFirst()")
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    answered_at_the_open = page.evaluate("window.answered")
    heading = page.inner_text("#diagram-review-name")
    stored = _stored_names(page, 0)

    assert errors == []
    assert (heading, answered_at_the_open) == ("b.png", 2)
    assert "Second" in stored


def test_two_opens_during_a_save_mount_one_review(image_form):
    """Two clicks on one row's Review during the save of the closed review's
    edit mount one review."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "PUT")
    _rename(page, "Browser", "Shopper")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.evaluate("window.releaseFirst()")
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    page.wait_for_function("() => window.answered === 1")
    reads = page.evaluate("window.reads")
    editors = page.locator("#diagram-review-host .reading-editor").count()

    assert errors == []
    assert (reads, editors) == (1, 1)


def test_a_remove_during_the_open_of_a_review_mounts_no_review(image_form):
    """A Remove of a row while its review waits for the save of the closed
    review's edit mounts no review for the removed row: the step opens the
    next row to check."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "PUT")
    _rename(page, "Browser", "Shopper")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Remove')")
    page.evaluate("window.releaseFirst()")
    page.wait_for_function("() => window.answered === 1")
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    heading = page.inner_text("#diagram-review-name")
    editors = page.locator("#diagram-review-host .reading-editor").count()
    rows = page.locator("#review-rows li.diagram-row").count()

    assert errors == []
    assert (heading, editors, rows) == ("a.png", 1, 1)


def test_a_remove_during_the_open_still_shows_the_failed_save(image_form):
    """Where the save at the close of a review fails while the person
    removes the row whose review opens, the line about the save shows."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "PUT")
    _refuse_requests(page, "PUT", "**/workspace/readings/*")
    _rename(page, "Browser", "Shopper")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Remove')")
    page.evaluate("window.releaseFirst()")
    page.wait_for_selector("#diagram-review-problem:visible")
    problem = page.inner_text("#diagram-review-problem")

    assert errors == []
    assert (
        problem
        == "Your last edit of a.png is not saved. The service did not save the edit."
    )


def test_a_failed_read_of_a_files_reading_keeps_the_failed_save_line(image_form):
    """Where the save at the close of a review fails and the read of the
    next row's Files reading fails too, the line keeps both messages."""
    page, errors = image_form
    _files_image(page, "Network")
    page.click("#upload")
    page.click("#upload-files")
    page.wait_for_selector("#files-dialog[open] #files-rows label")
    page.check("#files-rows input[type=checkbox]")
    page.click("#files-select")
    _add_images(page, "a.png")
    page.wait_for_selector("#diagram-rows li:has-text('a.png · Stored')")
    _to_step(page)
    page.wait_for_selector("#review-rows li:has-text('Network · To check')")
    page.wait_for_selector("#review-rows li:has-text('a.png · To check')")
    page.evaluate(HELD_SAVE_TIMERS)
    _open_review(page, "a.png")
    _refuse_requests(page, "PUT", "**/workspace/readings/*")
    _refuse_requests(page, "GET", "**/workspace/files/*/readings")
    _rename(page, "Browser", "Shopper")
    page.click("#review-rows li:has-text('Network') >> button:text-is('Check')")
    page.wait_for_function(
        "() => document.getElementById('diagram-review-problem')"
        ".textContent.includes('Could not load')"
    )
    problem = page.inner_text("#diagram-review-problem")

    assert errors == []
    assert problem == (
        "Your last edit of a.png is not saved. The service did not save the"
        " edit. Could not load the reading. Try again."
    )


def test_a_confirm_that_answers_after_a_close_leaves_the_next_review_open(
    image_form,
):
    """A confirm whose answer comes after the person opened another row's
    review marks its own row confirmed. That review opens after the confirm,
    and it stays open."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "POST")
    page.click("#diagram-review .reading-confirm button")
    page.wait_for_function("() => window.sent === 1")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.evaluate("window.releaseFirst()")
    page.wait_for_selector("#review-rows li:has-text('a.png · Confirmed')")
    page.wait_for_function("() => window.answered === 1")
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    shown = page.is_visible("#diagram-review")
    heading = page.inner_text("#diagram-review-name")
    editors = page.locator("#diagram-review .reading-editor").count()
    problem = page.inner_text("#diagram-review-problem")

    assert errors == []
    assert (shown, heading, editors, problem) == (True, "b.png", 1, "")


def test_an_open_waits_for_the_save_of_an_earlier_close(image_form):
    """A review that opens while the save of an earlier close is in flight
    reads its reading after that save, so it shows the saved edit."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "PUT")
    _rename(page, "Browser", "Shopper")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.click("#review-rows li:has-text('a.png') >> button:text-is('Check')")
    reads_while_held = page.evaluate("window.reads")
    page.evaluate("window.releaseFirst()")
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    shown = page.locator(_element_at("Shopper")).count()

    assert errors == []
    assert (reads_while_held, shown) == (0, 1)


def test_a_confirm_that_answers_after_its_row_opens_again_keeps_that_review(
    image_form,
):
    """A row whose review opens again while its confirm is in flight opens
    after the confirm, on the confirmed reading, and the answer of the
    confirm leaves that review open."""
    page, errors = image_form
    _two_rows_in_review(page)
    page.evaluate(HELD_FIRST_REQUEST, "POST")
    page.click("#diagram-review .reading-confirm button")
    page.wait_for_function("() => window.sent === 1")
    page.click("#review-rows li:has-text('b.png') >> button:text-is('Check')")
    page.click("#review-rows li:has-text('a.png') >> button:text-is('Check')")
    reads_while_held = page.evaluate("window.reads")
    page.evaluate("window.releaseFirst()")
    page.wait_for_selector("#review-rows li:has-text('a.png · Confirmed')")
    page.wait_for_function("() => window.answered === 1")
    page.wait_for_selector("#diagram-review canvas.reading-thumb-small")
    heading = page.inner_text("#diagram-review-name")
    editors = page.locator("#diagram-review-host .reading-editor").count()

    assert errors == []
    assert (reads_while_held, heading, editors) == (0, "a.png", 1)


#: A failed call of the extraction step on Vertex AI.
_VERTEX_PLACE = CallPlace(
    node="extract",
    binding="base",
    vendor="vertex",
    model="gemini-2.5-flash",
    host="aiplatform.googleapis.com",
    location="global",
)


@pytest.mark.parametrize(
    "kind",
    [
        FailureKind.NETWORK,
        FailureKind.INVALID_REQUEST,
        FailureKind.INPUT_TOO_LARGE,
        FailureKind.MODEL_NOT_SERVED,
    ],
)
def test_a_failed_run_says_what_failed_where_and_the_next_step(browser, tiers, kind):
    """The form and the Reports panel of the reopened analysis each show the
    words of the stored failure as the page's problem line. The panel does not
    say that reports will appear."""
    from katra.jobs import JobFailure
    from tests.factories import FailedCallRunner
    from webapp.page_words import failure_line

    words = failure_line(
        JobFailure(kind=kind, place=_VERTEX_PLACE),
        DEFAULT_NAME,
        "the mapping of the system",
    )
    errors: list[str] = []
    for url in serve(web.app_for(tiers, FailedCallRunner(kind, _VERTEX_PLACE))):
        context = _new_context(browser, url)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("/")
        page.fill("#analysis-name", "Orders")
        page.fill("#description", "A web app talks to a database.")
        open_frameworks(page)
        page.locator('input[name="framework"]').first.check()
        close_frameworks(page)
        page.click("#go")
        page.wait_for_selector("#problem:not([hidden])")
        shown = page.inner_text("#problem")
        page.goto("/?view=analyses")
        page.click("#analysis-rows a:text-is('Orders')")
        page.wait_for_selector("#analysis-state:text-is('Failed')")
        panel = page.locator("#reports-panel")
        reopened = panel.locator(".problem").inner_text()
        panel_text = panel.inner_text()
        hint = page.inner_text("#workspace-message")
        context.close()
    assert errors == [], f"the page raised: {errors}"
    assert shown == words
    assert reopened == words
    assert "will appear" not in panel_text
    assert hint == ""


def _start_on_the_form(page) -> None:
    """Fill the form with one framework and start the run from it."""
    page.goto("/")
    page.fill("#analysis-name", "Orders")
    page.fill("#description", "A web app talks to a database.")
    open_frameworks(page)
    page.locator('input[name="framework"]').first.check()
    close_frameworks(page)
    page.click("#go")


def test_the_badge_shows_failed_when_the_stream_ends_with_a_failure(browser, tiers):
    """The status badge of the form shows the failed state when the stream
    ends with ``failed``, with no reload, and the Stop button goes away. The
    run fails only after the badge shows the running state."""
    from tests.factories import FailedCallRunner

    release = threading.Event()

    class HeldFailure(FailedCallRunner):
        async def run(self, job, on_node):
            await asyncio.to_thread(release.wait, HANG_SECONDS)
            return await super().run(job, on_node)

    errors: list[str] = []
    for url in serve(web.app_for(tiers, HeldFailure())):
        context = _new_context(browser, url)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        _start_on_the_form(page)
        page.wait_for_selector("#analysis-state:text-is('In progress')")
        release.set()
        page.wait_for_selector("#problem:not([hidden])")
        page.wait_for_selector("#analysis-state:text-is('Failed')")
        stop_shown = page.is_visible("#stop-run")
        context.close()
    assert errors == [], f"the page raised: {errors}"
    assert not stop_shown


def test_the_badge_shows_stopped_when_the_stream_ends_with_a_stop(browser, hanging):
    """The status badge of the form shows the stopped state when the stream
    ends with ``stopped``, with no reload."""
    context = _new_context(browser, hanging)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _start_on_the_form(page)
    page.wait_for_selector("#stop-run", state="visible")
    page.click("#stop-run")
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    page.wait_for_selector("#problem:has-text('You stopped the analysis.')")
    page.wait_for_selector("#analysis-state:text-is('Stopped')")
    context.close()
    assert errors == [], f"the page raised: {errors}"


def test_a_stopped_run_shows_the_stop_in_its_reports_panel(browser, hanging):
    """The Reports panel of a reopened stopped analysis shows the stop as the
    page's problem line. The panel does not say that reports will appear."""
    context = _new_context(browser, hanging)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _start_on_the_form(page)
    page.wait_for_selector("#stop-run", state="visible")
    page.click("#stop-run")
    confirmation(page).get_by_role("button", name="Stop the analysis").click()
    page.wait_for_selector("#analysis-state:text-is('Stopped')")
    page.goto("/?view=analyses")
    page.click("#analysis-rows a:text-is('Orders')")
    page.wait_for_selector("#analysis-state:text-is('Stopped')")
    panel = page.locator("#reports-panel")
    reopened = panel.locator(".problem").inner_text()
    panel_text = panel.inner_text()
    hint = page.inner_text("#workspace-message")
    context.close()
    assert errors == [], f"the page raised: {errors}"
    assert reopened == (
        "You stopped the analysis. Open an earlier paused run to retry,"
        " or start a new analysis."
    )
    assert "will appear" not in panel_text
    assert hint == ""
