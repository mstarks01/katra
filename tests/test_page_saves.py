"""What the two question pages save, in a real browser.

The page of a paused analysis and the page of a report send an answer of one
element, a shared answer, a note, a tick and a skip. Each test here compares
three things: what the page shows, what the stored job holds, and what the
start gives to the run.

:class:`Questions` drives either page. :func:`random_job` gives one job random
actions from a seed and makes the three comparisons. A longer run than that of
CI sets the number of jobs of each page::

    PAGE_SAVES_JOBS=600 pytest -s tests/test_page_saves.py -k random

``PAGE_SAVES_FIRST`` is the first seed. ``PAGE_SAVES_CATALOG=1`` serves jobs with
an assertion catalog, and ``PAGE_SAVES_WIDTH=390`` uses the width of a phone.
The waits of a job use real time. A seed gives the same actions, but a save can land
at another moment, so a failure does not always come back.
"""

from __future__ import annotations

import json
import os
import random
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any
from unittest import mock

import pytest

from katra import answer_state, rate_limit
from katra.claims import UnknownRef
from katra.fact_answers import STORED, FactAnswer, merged_facts
from katra.jobs import Checkpoint, PipelineAwaiting, PipelineCompleted
from tests import test_browser
from tests import test_webapp_questions as web
from tests.factories import HANG_SECONDS, asking_threat, sample_analysis
from tests.test_webapp_controls import zoned_model

browser = test_browser.browser
tiers = test_browser.tiers

STORES = ("store:orders-db", "store:audit-log", "store:cache")
#: The three questions that the tests answer, one for each form of an answer
#: that a box can share: parts, a mechanism, and one value of a list.
PARTS = ("", "", "", "", "stored-copy-access", "")
MECHANISM = ("", "encryption_at_rest", "", "", "", "")
CHOICE = ("", "", "", "", "stored-copy-integrity", "")
SHAPES = (PARTS, MECHANISM, CHOICE)
FACETS = ("encrypted", "restricted")

Key = tuple[str, ...]


def stores_model():
    """A model with three stores, so a box can share each question of a store."""
    model = zoned_model()
    log = model.data_stores[1]
    cache = log.model_copy(update={"id": STORES[2], "name": "Cache"})
    return model.model_copy(update={"data_stores": [*model.data_stores, cache]})


def key_of(shape: Key, element: str) -> Key:
    return (element, *shape[1:])


class StoresRunner(web.PausingRunner):
    """Pauses on :func:`stores_model`, and reports findings that ask each
    question of each store."""

    #: The ID of the Control that :func:`job` keeps once for the service.
    control = ""

    async def run(self, job, on_node):
        catalog = web.HELD.assertions if self.catalog else None
        if job.pauses():
            held = Checkpoint(system_model=stores_model(), assertions=catalog)
            return PipelineAwaiting(checkpoint=held)
        outcome = await super().run(job, on_node)
        assert isinstance(outcome, PipelineCompleted)
        model = stores_model()
        # One finding for each question, so a report lists the rows of one
        # question together.
        named = {PARTS: "question", MECHANISM: "attribute", CHOICE: "question"}
        findings = [
            asking_threat(
                *(
                    UnknownRef(element_id=store, **{part: next(filter(None, shape))})
                    for store in STORES
                )
            ).model_copy(update={"id": f"S-0{at}"})
            for at, (shape, part) in enumerate(named.items(), start=1)
        ]
        report = outcome.report.model_copy(
            update={
                "system_model": model,
                "boundary_crossings": model.boundary_crossings(),
                "elements_analyzed": len(model.elements()),
                "analyses": [sample_analysis(findings)],
            }
        )
        return PipelineCompleted(report=report)


#: What the page shows: the answer and the tick of each open row by its key,
#: the text of each closed row, and the shared answer of each box by the key of
#: its question with no element.
_READ = """() => {
  const root = document.querySelector("#asked, #question-layout");
  const answer = (holder) => {
    const facets = holder.querySelectorAll("select[data-facet]");
    const note = holder.querySelector(".answer-detail");
    const detail = note ? note.value.trim() : "";
    if (facets.length) {
      const given = [...facets].filter((one) => one.value);
      return { facets: Object.fromEntries(given.map((one) => [one.dataset.facet, one.value])), detail };
    }
    const state = holder.querySelector("select");
    const words = holder.querySelector("input[type=text]:not(.answer-detail)");
    return { value: state.value === "mechanism" ? words.value.trim() : state.value, detail };
  };
  const rows = [], closed = [], shares = [];
  for (const input of root.querySelectorAll("select[data-key], input[data-key]")) {
    const holder = input.closest("tr, p");
    if (input.closest(".shared-controls") || holder.hidden) continue;
    const tick = holder.querySelector(".share-answer");
    rows.push([JSON.parse(input.dataset.key), answer(holder), tick && tick.checked]);
  }
  for (const row of root.querySelectorAll("#list [data-key]:is(tr, p)")) {
    if (row.hidden || row.querySelector("select, input")) continue;
    const shown = row.querySelector(".answer-fields span") || row.children[1];
    closed.push([JSON.parse(row.dataset.key), shown.textContent.replace(/^ — /, "")]);
  }
  for (const box of root.querySelectorAll(".question-group")) {
    const control = box.querySelector(".shared-controls");
    const row = box.querySelector(".each-one [data-key]");
    if (control && row) shares.push([JSON.parse(row.dataset.key), answer(control.children[0]),
      box.querySelector(".share-covers").textContent]);
  }
  return { rows, closed, shares };
}"""


def parts_of(answer: dict | FactAnswer | None) -> dict[str, str]:
    """Each part of an answer and its note, by name, without the blank ones."""
    if answer is None:
        return {}
    if isinstance(answer, FactAnswer):
        answer = answer.model_dump()
    facets = answer.get("facets")
    given = {"value": answer.get("value", "")} if facets is None else dict(facets)
    return {
        part: said
        for part, said in (given | {"note": answer["detail"]}).items()
        if said
    }


@dataclass
class Shown:
    """What the page shows (``_READ``)."""

    rows: dict[Key, dict[str, str]]
    #: The rows with a tick, and whether each one is ticked.
    ticks: dict[Key, bool]
    closed: dict[Key, str]
    shares: dict[Key, dict[str, str]]
    covers: dict[Key, str]


@dataclass
class Held:
    """What the stored job holds."""

    answers: dict[Key, dict[str, str]]
    shares: list[tuple[Key, dict[str, str], frozenset[str]]]
    skipped: set[Key]


class NotDrawn(AssertionError):
    """The page shows no editor of an element. A list beside the questions waits
    for the next save while the person edits inside it, so an element that a save
    moves there shows after that save."""


@dataclass
class Questions:
    """One question page of one job, driven as a person drives it."""

    page: Any
    runner: StoresRunner
    report: bool = False
    posts: list[tuple[int, dict]] = field(default_factory=list)
    #: How long :meth:`row` waits for an editor.
    patience: float = HANG_SECONDS
    #: How many times :meth:`type` types a text.
    typings: int = 1

    def __post_init__(self) -> None:
        def note(answered) -> None:
            if "/answer/" in answered.url and answered.request.method == "POST":
                self.posts.append((answered.status, answered.request.post_data_json))

        self.page.on("response", note)

    # ---- Where things are ----------------------------------------------------
    def shared(self, shape: Key):
        """The shared answer of a question, in its box, which is shown."""
        ends = json.dumps(json.dumps(shape[1:], separators=(",", ":"))[1:])
        box = self.page.locator(
            "#list .question-group:has(.shared-controls)",
            has=self.page.locator(f"[data-key$={ends}]"),
        ).first
        self._show(box)
        return box.locator(".shared-controls")

    def _show(self, box) -> None:
        """Show ``box``, as a click on its line of the index or on its heading
        does."""
        if not self.report:
            if box.count() and box.get_attribute("open") is None:
                box.locator("summary").first.click()
        elif box.count() and not box.is_visible():
            at = int(box.get_attribute("id").rpartition("-")[2])
            self.page.locator(f'#question-index a[href="#question-group-{at}"]').click()

    def row(self, shape: Key, store: str):
        """The row of an element, with its editor open, in whatever list of the
        page holds it. The focus is in the row, as after a click, so a save that
        lands does not close it."""
        deadline = time.monotonic() + self.patience
        while time.monotonic() < deadline:
            row = self._opened(shape, store)
            if row.evaluate_all(
                """([row]) => { if (!row) return false;
                  const list = row.closest("#earlier, #skipped, #more");
                  if (list) list.open = true;
                  const editor = row.querySelector("select, input:not([type=checkbox])");
                  if (editor) editor.focus({ preventScroll: true });
                  return row.contains(document.activeElement); }"""
            ):
                return row
        raise NotDrawn(f"the page shows no editor of {key_of(shape, store)}")

    def _opened(self, shape: Key, store: str):
        key = json.dumps(json.dumps(key_of(shape, store), separators=(",", ":")))
        listed = self.page.locator(f"#list :is(tr, p)[data-key={key}]:not([hidden])")
        if listed.count():
            row = listed.first
            self._show(
                row.locator(
                    "xpath=ancestor::details[contains(@class, 'question-group')]"
                )
            )
        else:
            editor = self.page.locator(
                f":is(#earlier, #skipped, #more) [data-key={key}]"
            )
            if editor.count():
                return editor.first.locator("xpath=ancestor::*[self::tr or self::p][1]")
            row = self._beside(shape, store)
        # A save that lands can draw the row again, so the page looks and clicks in
        # one step.
        row.locator("button").evaluate_all(
            """(all) => all.find((one) => one.textContent === "Change")?.click()"""
        )
        return row

    def _beside(self, shape: Key, store: str):
        """The row of an element in a list beside the questions, opened."""
        label = self.labels()[key_of(shape, store)]
        lists = self.page.locator(":is(#earlier, #skipped, #more)")
        # A part that a Control gives has a line with no button.
        row = (
            lists.locator("p", has=self.page.get_by_text(label, exact=True))
            .filter(has=self.page.locator("button"))
            .first
        )
        if not row.count():
            # The page has not drawn the list that the service gives now.
            self.page.wait_for_timeout(50)
            return row
        details = row.locator("xpath=ancestor::details")
        if details.get_attribute("open") is None:
            details.locator("summary").first.click()
        row.get_by_role("button", name="Change").or_(
            row.get_by_role("button", name="Answer it")
        ).click()
        return self._opened(shape, store)

    # ---- What the person does ------------------------------------------------
    def put(self, holder, part: str, said: str) -> None:
        """Give ``said`` to one part of an editor. A text is typed."""
        if part == "note":
            self.type(holder.locator(".answer-detail"), said)
        elif part != "value":
            holder.locator(f'select[data-facet="{part}"]').select_option(said)
        elif said and holder.locator('option[value="mechanism"]').count():
            if said in ("none", "unknown"):
                holder.locator("select").first.select_option(said)
            else:
                holder.locator("select").first.select_option("mechanism")
                self.type(holder.locator("input[list]"), said)
        else:
            holder.locator("select").first.select_option(said)

    def type(self, text, said: str) -> None:
        """Type a text. ``typings`` above 1 types it again where a save that landed
        wrote the field."""
        for _ in range(self.typings):
            text.fill("")
            text.press_sequentially(said)
            if text.input_value() == said:
                return

    def tick(self, shape: Key, store: str, on: bool = True) -> None:
        self.row(shape, store).locator(".share-answer").set_checked(on)

    def undo(self, shape: Key) -> None:
        self.shared(shape).get_by_role("button", name="Undo").click()

    def settle(self) -> None:
        """Save, and wait until the page says that nothing is left to send."""
        if self.report:
            save = self.page.get_by_role("button", name="Save draft")
            save.click()
            self.page.wait_for_function(
                "(save) => !save.disabled", arg=save.element_handle()
            )
            problem = self.page.locator("#question-actions .problem")
            assert not problem.is_visible(), problem.inner_text()
            return
        self.page.wait_for_function(
            """() => ["saved", "failed", "conflict"].includes(
                document.querySelector("#save-status").dataset.state)"""
        )
        state = self.page.get_attribute("#save-status", "data-state")
        assert state == "saved", self.page.locator("#answer-problem").inner_text()

    def until(self, true: Callable[[], bool]) -> None:
        """Wait for a state that this process sees and the page does not show."""
        deadline = time.monotonic() + HANG_SECONDS
        while not true():
            assert time.monotonic() < deadline, "the state did not come"
            self.page.wait_for_timeout(10)

    def reload(self) -> None:
        self.page.reload()
        self.open()

    def open(self) -> None:
        self.page.wait_for_selector(
            "#question-layout:not([hidden])" if self.report else "#asked"
        )
        if not self.report:
            test_browser.open_groups(self.page)

    def start(self) -> list[FactAnswer]:
        """Start the run, and give the fact answers that it reads."""
        before = len(self.runner.resumed_facts)
        name = "Update report" if self.report else "Start the analysis"
        button = self.page.get_by_role("button", name=name)
        with self.page.expect_response(
            lambda answered: (
                "/answer/" in answered.url
                and answered.request.method == "POST"
                and not answered.request.post_data_json.get("save")
            )
        ) as started:
            button.click()
        assert started.value.ok, started.value.text()
        self.until(lambda: len(self.runner.resumed_facts) > before)
        return self.runner.resumed_facts[-1]

    # ---- What the page and the job say ---------------------------------------
    def shown(self) -> Shown:
        read = self.page.evaluate(_READ)
        rows = {tuple(key): parts_of(answer) for key, answer, _ in read["rows"]}
        shapes = {("", *key[1:]): (said, words) for key, said, words in read["shares"]}
        return Shown(
            rows=rows,
            ticks={
                tuple(key): ticked
                for key, _, ticked in read["rows"]
                if ticked is not None
            },
            closed={tuple(key): text for key, text in read["closed"]},
            shares={shape: parts_of(said) for shape, (said, _) in shapes.items()},
            covers={shape: words for shape, (_, words) in shapes.items()},
        )

    def served(self) -> dict:
        """The questions of the job as the service gives them now."""
        if self.report:
            return self.page.evaluate(
                """() => fetch(location.pathname).then((r) => r.text()).then((html) =>
                  JSON.parse(new DOMParser().parseFromString(html, "text/html")
                    .getElementById("earlier").textContent))"""
            )
        return self.page.evaluate(
            """() => fetch("/workspace/runs/"
                + new URLSearchParams(location.search).get("run"))
              .then((r) => r.json()).then((run) => run.questions)"""
        )

    def labels(self) -> dict[Key, str]:
        served = self.served()
        lists = (
            "early_questions",
            "answered_early",
            "skipped_early",
            "early_held_back",
        )
        return {tuple(q["key"]): q["label"] for name in lists for q in served[name]}

    def held(self) -> Held:
        served = self.served()
        if self.report:
            ran = [row["answer"] for row in served["answers"]] + served["retained"]
            draft = served["draft"]
            facts = merged_facts(
                *(
                    [FactAnswer.model_validate(one, context=STORED) for one in some]
                    for some in (ran, draft["facts"])
                )
            )
            mine = {tuple(share["answer"]["key"]) for share in draft["shares"]}
            shares = draft["shares"] + [
                share
                for share in served["shares"]
                if tuple(share["answer"]["key"]) not in mine
            ]
            answers = {fact.key: parts_of(fact) for fact in facts}
        else:
            shares = served["answered_shares"]
            answers = {
                tuple(row["key"]): parts_of(row["answer"])
                for row in served["answered_early"]
            }
        return Held(
            answers={key: parts for key, parts in answers.items() if parts},
            shares=[
                (
                    tuple(share["answer"]["key"]),
                    parts_of(share["answer"]),
                    frozenset(share["covers"]),
                )
                for share in shares
            ],
            skipped={tuple(row["key"]) for row in served.get("skipped_early", [])},
        )


@contextmanager
def questions(
    browser, tiers, *, report=False, catalog=False, width=1280, before=(), shares=()
) -> Iterator[Questions]:
    """A paused job on its question page, or with ``report`` the report that a
    start with the answers ``before`` and ``shares`` made. Every script error
    fails the test."""
    with (
        service(tiers, catalog=catalog) as (base, runner),
        job(browser, base, runner, report, width, before, shares) as asked,
    ):
        yield asked


@contextmanager
def service(tiers, *, catalog: bool = False) -> Iterator[tuple[str, StoresRunner]]:
    """The app over :class:`StoresRunner`, which lists the questions of
    :data:`SHAPES` and takes any number of posts."""

    def listed(question, _) -> bool:
        return ("", *question.key[1:]) in SHAPES

    runner = StoresRunner(catalog=catalog)
    posts = rate_limit.Limit(calls=10**6, window_seconds=60.0, counts="account")
    with (
        mock.patch.object(answer_state, "passes_floor", listed),
        mock.patch.dict(rate_limit.LIMITS, {"answer_posts": posts}),
        contextmanager(test_browser.serve)(
            web.app_for(tiers, runner, catalog=catalog)
        ) as base,
    ):
        yield base, runner


@contextmanager
def job(
    browser,
    base: str,
    runner,
    report=False,
    width=1280,
    before=(),
    shares=(),
    *,
    controlled=False,
) -> Iterator[Questions]:
    """One job on its page. A ``controlled`` job applies :data:`CONTROL_FACTS` to
    the first store."""
    context = test_browser._new_context(
        browser, base, viewport={"width": width, "height": 900}
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("/")
    analysis = dict(ANALYSIS)
    if controlled:
        if not runner.control:
            scope = {"type": "store", "name": "Orders DB"}
            runner.control = test_browser.keep_control(
                page, "Copies", scope, facts=CONTROL_FACTS
            )
        analysis["controls"] = [runner.control]
    run = page.evaluate(
        """async ([facts, shares, report, analysis]) => {
          const post = (url, body) => fetch(url, { method: "POST",
            headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
            .then((r) => r.json());
          const ended = async (run, state) => {
            for (let tries = 0; tries < 3000; tries += 1) {
              const now = await fetch("/workspace/runs/" + run).then((r) => r.json());
              if (now.status === state) return run;
              if (now.status === "failed") throw new Error(JSON.stringify(now));
              await new Promise((r) => setTimeout(r, 10));
            }
            throw new Error("the run did not reach " + state);
          };
          const { run } = await post("/analyze", analysis);
          await ended(run, "awaiting-answers");
          if (!report) return run;
          const started = await post("/answer/" + run,
            { links: [], facts, shares, revision: 0 });
          return ended(started.run, "completed");
        }""",
        [list(before), list(shares), report, analysis],
    )
    page.goto(f"/report/{run}?view=questions" if report else f"/?run={run}")
    asked = Questions(page, runner, report)
    asked.open()
    try:
        yield asked
    finally:
        context.close()
    assert errors == [], f"the page raised: {errors}"


#: What the Control of a controlled job writes.
CONTROL_FACTS = (
    {"key": PARTS, "facets": {FACETS[0]: "yes"}},
    {"key": CHOICE, "value": "yes"},
)
#: The body of the submission that starts each job.
ANALYSIS = web.posted("A web app talks to a database.") | {
    "questions": True,
    "frameworks": [{"name": "stride"}],
}


@pytest.fixture
def pause(browser, tiers):
    with questions(browser, tiers) as asked:
        yield asked


@pytest.fixture
def report(browser, tiers):
    with questions(browser, tiers, report=True) as asked:
        yield asked


@pytest.fixture(params=["pause", "report"])
def asked(request, browser, tiers):
    """Each of the two pages."""
    with questions(browser, tiers, report=request.param == "report") as asked:
        yield asked


ORDERS, LOG, CACHE = STORES
#: A text that the service refuses in an answer: the example key of AWS.
CREDENTIAL = "aws_access_key_id = AKIAIOSFODNN7EXAMPLE"


def test_a_typed_shared_note_does_not_save_each_letter(pause):
    """The page waits for the end of the typing, as it does for the note of
    one row."""
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    pause.posts.clear()
    note = pause.shared(CHOICE).locator(".answer-detail")
    note.press_sequentially("we check each one", delay=60)
    pause.settle()

    # A pause of the typing on a slow machine can make another one.
    assert len(pause.posts) <= 4
    assert pause.held().answers[key_of(CHOICE, ORDERS)]["note"] == "we check each one"


@pytest.mark.parametrize("own", [True, False], ids=["own", "shared"])
def test_a_typed_mechanism_does_not_save_each_letter(pause, own):
    """A mechanism is a text too."""
    pause.tick(MECHANISM, LOG)
    holder = pause.row(MECHANISM, ORDERS) if own else pause.shared(MECHANISM)
    text = holder.locator("input[list]")
    text.press_sequentially("disk encryption", delay=60)
    pause.settle()

    # A pause of the typing on a slow machine can make another one.
    assert len(pause.posts) <= 4
    held = pause.held().answers[key_of(MECHANISM, ORDERS if own else LOG)]
    assert held == {"value": "disk encryption"}


@pytest.mark.parametrize("shape", SHAPES[::2], ids=["parts", "choice"])
@pytest.mark.parametrize("beside", ["", "yes"], ids=["alone", "beside an answer"])
def test_a_cleared_note_leaves_the_job(asked, shape, beside):
    """The note goes from the job, and the run does not read it."""
    part = "value" if shape == CHOICE else FACETS[0]
    if beside:
        asked.put(asked.row(shape, ORDERS), part, beside)
    asked.put(asked.row(shape, ORDERS), "note", "we checked it")
    asked.settle()
    asked.put(asked.row(shape, ORDERS), "note", "")
    asked.settle()

    left = {part: beside} if beside else {}
    key = key_of(shape, ORDERS)
    assert asked.held().answers.get(key, {}) == left
    asked.put(asked.row(shape, LOG), part, "no")
    read = {fact.key: parts_of(fact) for fact in asked.start()}
    assert read.get(key, {}) == left


@pytest.mark.parametrize("shape", SHAPES[::2], ids=["parts", "choice"])
def test_a_letter_typed_and_deleted_in_a_ticked_row_keeps_the_answer(asked, shape):
    """The edit takes the element out of the share, and the answer that the row
    shows is its own."""
    part = "value" if shape == CHOICE else FACETS[0]
    asked.tick(shape, ORDERS)
    asked.put(asked.shared(shape), part, "yes")
    asked.settle()
    note = asked.row(shape, ORDERS).locator(".answer-detail")
    note.press_sequentially("x")
    note.press("Backspace")
    asked.settle()

    key = key_of(shape, ORDERS)
    assert asked.shown().rows.get(key, {part: "yes"}) == {part: "yes"}
    assert asked.held().answers[key] == {part: "yes"}
    assert asked.held().shares == []


def test_a_start_right_after_a_skip_starts(pause):
    """The start waits for the save of the skip."""
    row = pause.row(PARTS, ORDERS)
    row.get_by_role("button", name="Skip for now").click()
    pause.start()

    assert [status for status, _ in pause.posts] == [200, 200]
    assert pause.posts[0][1]["skip"] == [list(key_of(PARTS, ORDERS))]


def test_a_skip_of_a_ticked_element_takes_it_out_of_the_share(pause):
    """The service refuses a skip of a question that the same request answers."""
    held = test_browser._hold_answers(pause.page)
    pause.put(pause.row(MECHANISM, LOG), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.tick(CHOICE, ORDERS)
    pause.tick(CHOICE, CACHE)
    pause.put(pause.shared(CHOICE), "value", "yes")
    row = pause.row(CHOICE, ORDERS)
    row.get_by_role("button", name="Skip for now").click()
    test_browser._release(pause.page, held, 2)
    pause.settle()

    kept = pause.held()
    assert kept.skipped == {key_of(CHOICE, ORDERS)}
    assert [covers for _, _, covers in kept.shares] == [{CACHE}]


def test_cover_every_element_leaves_out_an_element_just_skipped(pause):
    pause.put(pause.shared(CHOICE), "value", "yes")
    held = test_browser._hold_answers(pause.page)
    pause.put(pause.row(MECHANISM, LOG), "value", "none")
    pause.until(lambda: len(held) == 1)
    row = pause.row(CHOICE, ORDERS)
    row.get_by_role("button", name="Skip for now").click()
    pause.shared(CHOICE).get_by_role("button", name="Cover every element").click()
    test_browser._release(pause.page, held, 2)
    pause.settle()

    kept = pause.held()
    assert kept.skipped == {key_of(CHOICE, ORDERS)}
    assert [covers for _, _, covers in kept.shares] == [{LOG, CACHE}]


def test_undo_beside_a_skip_that_leaves_one_element_takes_the_answer_back(pause):
    """The skip leaves one element in the box of the shared answer."""
    row = pause.row(CHOICE, CACHE)
    row.get_by_role("button", name="Skip for now").click()
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    # The row stays open while it has the focus.
    pause.row(CHOICE, ORDERS)
    held = _hold_next(pause)
    row = pause.row(CHOICE, LOG)
    row.get_by_role("button", name="Skip for now").click()
    pause.until(lambda: len(held) == 1)
    pause.undo(CHOICE)
    held[0].continue_()
    pause.settle()

    assert pause.held().answers == {}
    assert pause.held().shares == []


@pytest.mark.parametrize("edited", [False, True], ids=["untick", "and an edit"])
def test_an_untick_shows_the_answer_that_the_report_read(browser, tiers, edited):
    """The draft loses the shared answer, and the follow-up keeps the equal answer
    of its report."""
    read = [{"key": key_of(PARTS, ORDERS), "facets": {FACETS[0]: "yes"}}]
    with questions(browser, tiers, report=True, before=read) as asked:
        asked.tick(PARTS, ORDERS)
        asked.put(asked.shared(PARTS), FACETS[0], "yes")
        asked.settle()
        asked.tick(PARTS, ORDERS, on=False)
        if edited:
            asked.put(asked.row(PARTS, ORDERS), FACETS[1], "no")
        asked.settle()

        key = key_of(PARTS, ORDERS)
        assert asked.held().shares == []
        both = {FACETS[0]: "yes"} | ({FACETS[1]: "no"} if edited else {})
        assert asked.held().answers[key] == both
        assert asked.shown().rows[key] == both


def test_undo_of_a_tick_brings_back_an_own_answer_whose_save_is_out(pause):
    pause.put(pause.shared(CHOICE), "value", "no")
    held = _hold_next(pause)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.until(lambda: len(held) == 1)
    pause.tick(CHOICE, ORDERS)
    pause.undo(CHOICE)
    # The row stays open while it has the focus.
    pause.row(CHOICE, ORDERS)
    held[0].continue_()
    pause.settle()

    key = key_of(CHOICE, ORDERS)
    assert pause.held().answers[key] == {"value": "yes"}
    assert pause.shown().rows[key] == {"value": "yes"}


def test_undo_while_the_ticks_are_saved_takes_each_answer_back(pause):
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    held = test_browser._hold_answers(pause.page)
    pause.shared(CHOICE).get_by_role("button", name="Cover every element").click()
    pause.until(lambda: len(held) == 1)
    pause.undo(CHOICE)
    test_browser._release(pause.page, held, 2)
    pause.settle()

    assert pause.held().answers == {}
    assert pause.held().shares == []


def test_an_open_row_loses_the_part_of_an_unticked_control(zoned_page):
    """The job no longer holds the part, so the row does not show it."""
    page = zoned_page
    fact = {"key": PARTS, "facets": {FACETS[0]: "yes"}}
    scope = {"type": "store", "name": "Orders DB"}
    control = test_browser.keep_control(page, "Disk", scope, facts=[fact])
    test_browser.submit_with_controls(page)
    asked = Questions(page, StoresRunner())
    asked.open()
    asked.put(asked.row(PARTS, ORDERS), FACETS[1], "no")
    asked.settle()
    row = asked.row(PARTS, ORDERS)
    first = row.locator(f'select[data-facet="{FACETS[0]}"]')
    assert first.input_value() == "yes"
    test_browser.save_offer(page, lambda: page.click(f"#offer-{control}"))
    asked.settle()

    key = key_of(PARTS, ORDERS)
    assert asked.held().answers[key] == {FACETS[1]: "no"}
    assert asked.shown().rows[key] == {FACETS[1]: "no"}


zoned_page = test_browser.zoned_page


def test_a_shared_value_replaces_the_note_that_the_row_shows(asked):
    """One shared value takes the place of the whole answer."""
    asked.put(asked.row(CHOICE, ORDERS), "note", "we checked it")
    asked.settle()
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.settle()

    key = key_of(CHOICE, ORDERS)
    assert asked.held().answers[key] == {"value": "yes"}
    assert asked.shown().rows.get(key, {"value": "yes"}) == {"value": "yes"}


def test_a_shared_note_typed_with_stops_is_saved_whole(asked):
    """The person types on while the save of each earlier part is out."""
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "yes")
    note = asked.shared(CHOICE).locator(".answer-detail")
    note.press_sequentially("we")
    asked.settle()
    asked.row(CHOICE, ORDERS)
    held = _hold_next(asked, 3)

    def add(words: str) -> None:
        note.press("End")
        note.press_sequentially(words)

    add(" check")
    if asked.report:
        asked.page.get_by_role("button", name="Save draft").click()
    asked.until(lambda: len(held) == 1)
    add(" each")
    held[0].continue_()
    asked.until(lambda: len(held) == 2)
    add(" one")
    held[1].continue_()
    asked.until(lambda: len(held) == 3)
    held[2].continue_()
    if not asked.report:
        test_browser.saved(asked.page)
    asked.page.wait_for_function(
        "() => !document.querySelector('button:disabled.primary')"
    )
    asked.settle()

    kept = asked.held()
    both = {"value": "yes", "note": "we check each one"}
    assert kept.answers[key_of(CHOICE, ORDERS)] == both
    assert [(said, covers) for _, said, covers in kept.shares] == [(both, {ORDERS})]


def test_a_shared_note_stays_where_a_skip_leaves_one_element(pause):
    for store in (CACHE, LOG):
        held = _hold_next(pause)
        row = pause.row(CHOICE, store)
        row.get_by_role("button", name="Skip for now").click()
        pause.until(lambda held=held: len(held) == 1)
        if store == LOG:
            pause.tick(CHOICE, ORDERS)
            pause.put(pause.shared(CHOICE), "note", "we checked it")
            pause.put(pause.shared(CHOICE), "value", "yes")
        held[0].continue_()
        pause.settle()
        pause.page.unroute("**/answer/*")

    both = {"value": "yes", "note": "we checked it"}
    assert pause.held().answers == {key_of(CHOICE, ORDERS): both}


def test_a_shared_note_with_no_answer_says_that_it_is_not_saved(asked):
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "note", "we checked it")

    assert "is not saved" in asked.shown().covers[CHOICE]
    asked.put(asked.shared(CHOICE), "value", "yes")
    assert "is not saved" not in asked.shown().covers[CHOICE]
    asked.settle()
    assert asked.held().answers[key_of(CHOICE, ORDERS)]["note"] == "we checked it"


@pytest.mark.parametrize("shape", SHAPES, ids=["parts", "mechanism", "choice"])
def test_undo_of_the_first_shared_answer_takes_it_back(asked, shape):
    """The control is blank again, and the job holds no shared answer."""
    asked.tick(shape, ORDERS)
    if shape == MECHANISM:
        asked.put(asked.shared(shape), "value", "disk encryption")
    else:
        asked.put(asked.shared(shape), "value" if shape == CHOICE else FACETS[0], "yes")
    asked.settle()
    asked.undo(shape)
    asked.settle()

    assert asked.shown().shares[shape] == {}
    assert asked.held().shares == []
    assert key_of(shape, ORDERS) not in asked.held().answers


def test_a_request_that_is_lost_twice_waits_for_the_person(pause):
    """The page can read the answers, and no save arrives."""
    lost = []
    pause.page.route("**/answer/*", lambda route: (lost.append(route), route.abort()))
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    status = pause.page.locator("#save-status")
    status.get_by_text("The connection was interrupted").wait_for()
    pause.page.wait_for_timeout(500)
    assert len(lost) == 2

    pause.page.unroute("**/answer/*")
    pause.page.get_by_role("button", name="Save now").click()
    pause.settle()
    assert pause.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}


def _hold_next(pause, count: int = 1) -> list:
    """Hold the next ``count`` posts of an answer. Each later one goes on."""
    held: list = []

    def hold(route) -> None:
        if len(held) < count:
            held.append(route)
        else:
            route.continue_()

    pause.page.route("**/answer/*", hold)
    return held


def _lose_response(held, *, lands: bool = True) -> None:
    """The held request lands, or not, and the page gets no response."""
    if lands:
        _land(held)
    held[0].abort()


def _land(held) -> None:
    """The service takes the held request."""
    headers = held[0].request.headers | {"sec-fetch-site": "same-origin"}
    landed = held[0].fetch(headers=headers)
    assert landed.ok, landed.text()


def _elsewhere(pause, **answers) -> None:
    """Another tab saves ``answers``."""
    sent = pause.page.evaluate(
        """async (body) => {
          const run = new URLSearchParams(location.search).get("run");
          const { questions } = await fetch("/workspace/runs/" + run).then((r) => r.json());
          const request = { links: [], facts: [], ...body, save: true, revision: questions.revision };
          return fetch("/answer/" + run, { method: "POST",
            headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) })
            .then((r) => r.status);
        }""",
        answers,
    )
    assert sent == 200


@pytest.mark.parametrize("read", [True, False], ids=["read back", "no read back"])
def test_an_answer_set_back_stays_where_the_response_is_lost(pause, read):
    """The save landed. The page knows it at the first read that succeeds."""
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    if not read:
        pause.page.route("**/workspace/runs/*", lambda route: route.abort())
    _lose_response(held)
    if not read:
        pause.page.locator("#save-status", has_text="Could not read").wait_for()
        pause.page.unroute("**/workspace/runs/*")
        pause.page.get_by_role("button", name="Save now").click()
    test_browser.saved(pause.page)

    key = key_of(CHOICE, ORDERS)
    assert pause.held().answers[key] == {"value": "yes"}
    shown = pause.shown()
    assert shown.closed.get(key, shown.rows.get(key)) in ("yes", {"value": "yes"})


def test_a_shared_answer_changed_while_its_response_is_lost_is_saved(pause):
    """The saved share is that of the page, so no other tab changed it."""
    pause.tick(CHOICE, ORDERS)
    held = _hold_next(pause)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.shared(CHOICE), "value", "no")
    _lose_response(held)
    test_browser.saved(pause.page)

    assert pause.held().answers[key_of(CHOICE, ORDERS)] == {"value": "no"}
    assert not pause.page.locator("#answer-problem").is_visible()


@pytest.mark.parametrize("sent_both", [True, False], ids=["one request", "two"])
def test_a_landed_request_hides_no_conflict_with_another_tab(pause, sent_both):
    """Another tab changed one answer. The page asks about that one, and keeps the
    answer that the person set back."""
    ours, theirs = key_of(CHOICE, ORDERS), key_of(CHOICE, LOG)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.settle()
    held = _hold_next(pause, 2 if sent_both else 1)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.until(lambda: len(held) == 1)
    if sent_both:
        # The second request holds the two answers.
        pause.put(pause.row(CHOICE, ORDERS), "value", "no")
        pause.put(pause.row(CHOICE, LOG), "value", "yes")
        test_browser._release(pause.page, held, 1)
        pause.until(lambda: len(held) == 2)
        pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    else:
        pause.put(pause.row(CHOICE, LOG), "value", "yes")
    _land(held[-1:])
    _elsewhere(pause, facts=[{"key": theirs, "value": "no"}])
    held[-1].abort()
    conflict = pause.page.locator(".conflict")
    assert "Changed elsewhere to “no”" in conflict.inner_text()
    conflict.get_by_role("button", name="Take theirs").click()
    test_browser.saved(pause.page)

    answers = pause.held().answers
    assert (answers[ours], answers[theirs]) == ({"value": "yes"}, {"value": "no"})


def test_a_set_back_answer_replaces_no_answer_of_another_tab(pause):
    """The request did not land, and another tab saved an answer meanwhile."""
    key = key_of(CHOICE, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    _elsewhere(pause, facts=[{"key": key, "value": "unknown"}])
    _lose_response(held, lands=False)
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {"value": "unknown"}
    assert pause.shown().rows[key] == {"value": "unknown"}


def test_a_conflict_in_a_skipped_question_shows_its_row(pause):
    key = key_of(PARTS, ORDERS)
    held = _hold_next(pause)
    pause.put(pause.row(MECHANISM, LOG), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "yes")
    row = pause.row(PARTS, ORDERS)
    row.get_by_role("button", name="Skip for now").click()
    _elsewhere(pause, facts=[{"key": key, "facets": {FACETS[0]: "no"}}])
    held[0].continue_()
    pause.page.get_by_role("button", name="Keep mine").click()
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {FACETS[0]: "yes"}


def test_a_refused_note_of_a_skipped_question_can_be_corrected(pause):
    key = key_of(CHOICE, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "note", CREDENTIAL)
    row = pause.row(CHOICE, ORDERS)
    row.get_by_role("button", name="Skip for now").click()
    pause.page.wait_for_selector("#save-status[data-state=failed]")
    pause.put(pause.row(CHOICE, ORDERS), "note", "in the vault")
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {"note": "in the vault"}


def test_an_answer_to_a_question_whose_skip_was_refused_is_saved(pause):
    """The service refused the skip, because of a bad answer in one request."""
    held = test_browser._hold_answers(pause.page)
    pause.put(pause.row(PARTS, LOG), FACETS[0], "no")
    pause.until(lambda: len(held) == 1)
    row = pause.row(CHOICE, ORDERS)
    row.get_by_role("button", name="Skip for now").click()
    pause.put(pause.row(MECHANISM, LOG), "value", "not sure")
    test_browser._release(pause.page, held, 2)
    pause.page.wait_for_selector("#save-status[data-state=failed]")
    pause.page.unroute("**/answer/*")
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.put(pause.row(MECHANISM, LOG), "value", "a vault")
    test_browser.saved(pause.page)

    kept = pause.held()
    assert kept.skipped == set()
    assert kept.answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}
    assert kept.answers[key_of(MECHANISM, LOG)] == {"value": "a vault"}


def test_a_good_answer_beside_a_refused_one_is_saved_after_the_fix(pause):
    """The refusal of one answer refuses the whole request."""
    held = test_browser._hold_answers(pause.page)
    pause.put(pause.row(MECHANISM, ORDERS), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(MECHANISM, LOG), "value", "not sure")
    pause.put(pause.row(CHOICE, LOG), "value", "yes")
    test_browser._release(pause.page, held, 2)
    pause.page.wait_for_selector("#save-status[data-state=failed]")
    pause.page.unroute("**/answer/*")
    pause.put(pause.row(MECHANISM, LOG), "value", "a vault")
    test_browser.saved(pause.page)

    answers = pause.held().answers
    assert answers[key_of(MECHANISM, LOG)] == {"value": "a vault"}
    assert answers[key_of(CHOICE, LOG)] == {"value": "yes"}


def test_a_tick_beside_a_blank_shared_answer_keeps_the_own_answer(asked):
    """The shared answer wrote nothing, so an untick takes nothing away."""
    asked.put(asked.row(CHOICE, ORDERS), "value", "yes")
    asked.settle()
    asked.tick(CHOICE, ORDERS)
    asked.tick(CHOICE, ORDERS, on=False)
    asked.settle()

    assert asked.shown().rows[key_of(CHOICE, ORDERS)] == {"value": "yes"}
    assert asked.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}


def test_undo_keeps_the_own_answer_of_an_element_that_left_the_share(asked):
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.put(asked.row(CHOICE, ORDERS), "value", "no")
    asked.settle()
    asked.undo(CHOICE)
    asked.settle()

    key = key_of(CHOICE, ORDERS)
    assert asked.held().answers[key] == {"value": "no"}
    assert asked.shown().rows.get(key, {"value": "no"}) == {"value": "no"}


def test_undo_before_a_save_keeps_the_answer_from_before_the_share(asked):
    """The own answer and the shared one are equal, and the job holds the shared
    one."""
    asked.put(asked.row(CHOICE, ORDERS), "value", "yes")
    asked.settle()
    asked.put(asked.row(CHOICE, LOG), "note", "we checked it")
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.settle()
    asked.undo(CHOICE)
    asked.settle()

    key = key_of(CHOICE, ORDERS)
    assert asked.held().shares == []
    assert asked.held().answers[key] == {"value": "yes"}


def test_a_note_cleared_before_a_tick_is_the_note_of_the_share(asked):
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "note", "we checked it")
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.settle()
    if not asked.report:
        test_browser._hold_answers(asked.page)
    asked.put(asked.row(CHOICE, ORDERS), "note", "")
    asked.tick(CHOICE, ORDERS)

    assert asked.shown().rows[key_of(CHOICE, ORDERS)]["note"] == "we checked it"


def test_a_text_typed_under_your_answers_is_saved_when_the_focus_leaves(pause):
    pause.put(pause.row(MECHANISM, ORDERS), "value", "a vault")
    pause.settle()
    pause.reload()
    text = pause.row(MECHANISM, ORDERS).locator("input[list]")
    text.press("End")
    text.press_sequentially(" two")
    pause.page.evaluate("document.activeElement.blur()")
    pause.settle()

    answers = pause.held().answers
    assert answers == {key_of(MECHANISM, ORDERS): {"value": "a vault two"}}


def test_an_answer_set_back_while_its_save_is_out_stays(pause):
    """The page sends the last answer that the person gave, also where it is the
    one from before the save."""
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.settle()
    held = test_browser._hold_answers(pause.page)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    test_browser._release(pause.page, held, 2)
    pause.settle()

    assert pause.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}


def test_an_answer_given_again_while_its_share_goes_stays(pause):
    """The row was closed when the take-back went out."""
    pause.tick(CHOICE, ORDERS)
    pause.shared(CHOICE).locator("select").focus()
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    assert pause.shown().closed == {key_of(CHOICE, ORDERS): "yes"}
    held = test_browser._hold_answers(pause.page)
    pause.undo(CHOICE)
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    test_browser._release(pause.page, held, 2)
    pause.settle()

    assert pause.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}
    assert pause.held().shares == []


def test_an_answer_given_again_under_your_answers_stays(pause):
    """The element has no row in the box of the shared answer after a reload."""
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    pause.reload()
    held = test_browser._hold_answers(pause.page)
    pause.put(pause.shared(CHOICE), "value", "")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    test_browser._release(pause.page, held, 2)
    pause.settle()

    assert pause.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}


def test_a_ticked_row_shows_the_shared_note_after_a_second_choice(pause):
    """The person chooses the shared answer again while its save is out."""
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.put(pause.shared(CHOICE), "note", "we checked it")
    held = test_browser._hold_answers(pause.page)
    pause.tick(CHOICE, ORDERS)
    pause.until(lambda: len(held) == 1)
    pause.put(pause.shared(CHOICE), "value", "yes")
    test_browser._release(pause.page, held, 1)
    pause.settle()

    both = {"value": "yes", "note": "we checked it"}
    key = key_of(CHOICE, ORDERS)
    assert pause.held().answers[key] == both
    assert pause.shown().rows.get(key, both) == both


@pytest.mark.parametrize("undo", [True, False], ids=["undo", "choice"])
def test_a_shared_answer_that_comes_back_shows_its_note(asked, undo):
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "note", "we checked it")
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.settle()
    asked.row(CHOICE, ORDERS)
    shared = asked.shared(CHOICE).locator("select")
    shared.evaluate(
        """(select, undo) => {
          const choose = (value) => {
            select.value = value;
            select.dispatchEvent(new Event("change", { bubbles: true }));
          };
          choose("");
          if (!undo) choose("yes");
        }""",
        undo,
    )
    if undo:
        asked.undo(CHOICE)

    asked.settle()
    asked.row(CHOICE, ORDERS)
    both = {"value": "yes", "note": "we checked it"}
    assert asked.held().answers[key_of(CHOICE, ORDERS)] == both
    assert asked.shown().rows[key_of(CHOICE, ORDERS)] == both


@pytest.mark.parametrize("undo", [True, False], ids=["undo", "blank"])
def test_a_shared_answer_that_goes_takes_its_note(asked, undo):
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "note", "we checked it")
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.settle()
    # Open on each page.
    asked.row(CHOICE, ORDERS)
    if undo:
        asked.undo(CHOICE)
    else:
        asked.put(asked.shared(CHOICE), "value", "")
    asked.settle()

    assert key_of(CHOICE, ORDERS) not in asked.held().answers
    assert asked.shown().rows.get(key_of(CHOICE, ORDERS), {}) == {}


@pytest.mark.parametrize("untick", [True, False], ids=["untick", "hand edit"])
def test_a_shared_note_stays_only_after_a_hand_edit(asked, untick):
    """An untick takes the note back. After an edit by hand, each part that the
    row shows is the element's own (ADR 0114)."""
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "unknown")
    asked.put(asked.shared(CHOICE), "note", "we checked it")
    asked.settle()
    if untick:
        asked.tick(CHOICE, ORDERS, on=False)
    else:
        asked.put(asked.row(CHOICE, ORDERS), "value", "")
    asked.settle()

    left = {} if untick else {"note": "we checked it"}
    key = key_of(CHOICE, ORDERS)
    assert asked.shown().rows[key] == left
    assert asked.held().answers.get(key, {}) == left


def test_a_skipped_question_that_holds_a_note_is_listed(pause):
    pause.put(pause.row(CHOICE, ORDERS), "note", "we checked it")
    row = pause.row(CHOICE, ORDERS)
    row.get_by_role("button", name="Skip for now").click()
    pause.settle()

    skipped = pause.page.locator("#skipped")
    assert "Skipped for now (1" in skipped.inner_text()
    pause.row(CHOICE, ORDERS)
    assert skipped.locator(".answer-detail").input_value() == "we checked it"


def test_an_edit_outside_the_box_leaves_the_share_that_changes_beside_it(pause):
    """After a reload, a covered element is under "Your answers". One request
    takes it out of the share and gives it its own answer."""
    for store in STORES:
        pause.tick(CHOICE, store)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    # Two open questions keep the box of the shared answer.
    pause.tick(CHOICE, LOG, on=False)
    pause.tick(CHOICE, CACHE, on=False)
    pause.settle()
    pause.reload()
    held = test_browser._hold_answers(pause.page)
    pause.put(pause.row(MECHANISM, ORDERS), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.tick(CHOICE, CACHE)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    test_browser._release(pause.page, held, 2)
    pause.settle()

    answers = pause.held().answers
    assert answers[key_of(CHOICE, ORDERS)] == {"value": "no"}
    assert answers[key_of(CHOICE, CACHE)] == {"value": "yes"}


# ---- Random jobs ----------------------------------------------------------------

#: What a person can give to each part of a question.
_SAID: Mapping[Key, Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        PARTS: dict.fromkeys(FACETS, ("yes", "no", "unknown")),
        MECHANISM: {"value": ("none", "unknown", "disk encryption", "a vault")},
        CHOICE: {"value": ("yes", "no", "unknown")},
    }
)
_NOTES = ("we checked it", "since May", "")
#: The random jobs of each page in one run of the suite.
JOBS = 8


class RandomJob:
    """Random actions on one job, and the comparisons after them.

    ``asserted`` holds what the last action on a part of a row gave it, until
    another action can change it: the page must still show it when nothing is left
    to send. ``blanked`` holds each part that a person left blank over a saved
    answer. A blank part sends nothing, and the job keeps the answer.
    """

    def __init__(self, asked: Questions, seed: int) -> None:
        self.asked = asked
        # A garbage collection of a CI worker takes up to 4.2 s (HANG_SECONDS).
        asked.patience = HANG_SECONDS / 5
        asked.typings = 3
        self.random = random.Random(seed)
        # Many actions on few rows meet more often.
        self.shapes = self.random.sample(SHAPES, k=self.random.choice((1, 1, 2)))
        self.stores = self.random.sample(STORES, k=2)
        self.log: list[str] = []
        self.asserted: dict[tuple[Key, str], str] = {}
        self.blanked: set[tuple[Key, str]] = set()
        self.control: str | None = None
        #: The actions whose control a save that landed took away.
        self.missed = 0
        #: Whether the run of the report read answers.
        self.settled = False

    def noted(self) -> Key:
        """A question whose row takes a note."""
        noted = [shape for shape in self.shapes if shape != MECHANISM]
        return self.random.choice(noted or [PARTS])

    # ---- The actions ---------------------------------------------------------
    def own(self) -> None:
        shape, store = self.random.choice(self.shapes), self.random.choice(self.stores)
        part = self.random.choice(list(_SAID[shape]))
        self._put(shape, store, part, self.random.choice(_SAID[shape][part]))

    def own_note(self) -> None:
        shape = self.noted()
        store = self.random.choice(self.stores)
        self._put(shape, store, "note", self.random.choice(_NOTES))

    def blank(self) -> None:
        shape, store = self.random.choice(self.shapes), self.random.choice(self.stores)
        part = self.random.choice(list(_SAID[shape]))
        self._put(shape, store, part, "")

    def _put(self, shape: Key, store: str, part: str, said: str) -> None:
        row = self.asked.row(shape, store)
        if not self._offered(row, part, said):
            return
        if part == "note" and not (said or row.locator(".answer-detail").input_value()):
            # A blank note stays blank, and no edit takes the element out of a share.
            return
        self.log.append(f"put {shape} {store} {part}={said!r}")
        self.asked.put(row, part, said)
        key = key_of(shape, store)
        # A part that is equal to that of the Control stays the Control's.
        controlled = {
            (key_of(PARTS, ORDERS), FACETS[0]),
            (key_of(CHOICE, ORDERS), "value"),
        }
        if self.control is None or (key, part) not in controlled:
            self.asserted[key, part] = said
        self.blanked.discard((key, part))
        if not said and part != "note":
            self.blanked.add((key, part))

    @staticmethod
    def _offered(row, part: str, said: str) -> bool:
        """A follow-up offers no blank and no "I don't know" over an answer that
        its report read."""
        if part == "note" or said not in ("", "unknown"):
            return True
        select = f'select[data-facet="{part}"]' if part in FACETS else "select"
        return bool(row.locator(f'{select} >> option[value="{said}"]').count())

    def letter(self) -> None:
        """Type a letter in a note and delete it."""
        shape, store = self.noted(), self.random.choice(self.stores)
        self.log.append(f"letter {shape} {store}")
        note = self.asked.row(shape, store).locator(".answer-detail")
        note.press("End")
        note.press_sequentially("x")
        note.press("Backspace")

    def tick(self) -> None:
        shape, store = self.random.choice(self.shapes), self.random.choice(self.stores)
        tick = self.asked.row(shape, store).locator(".share-answer")
        if not tick.count():
            return
        self.log.append(f"tick {shape} {store}")
        tick.click()
        self._forget(shape)

    def share(self) -> None:
        shape = self.random.choice(self.shapes)
        if not self.asked.shared(shape).count():
            return
        part = self.random.choice([*_SAID[shape], "note"])
        if part == "note" and shape != CHOICE:
            return
        said = self.random.choice(
            _NOTES if part == "note" else (*_SAID[shape][part], "")
        )
        if said == "unknown" and self.settled:
            # A follow-up gives no "I don't know" over an answer that its report
            # read.
            return
        self.log.append(f"share {shape} {part}={said!r}")
        self.asked.put(self.asked.shared(shape), part, said)
        self._forget(shape)

    def share_note_in_steps(self) -> None:
        """Type a shared note with a stop after which a save goes out."""
        if CHOICE not in self.shapes or not self.asked.shared(CHOICE).count():
            return
        said = self.random.sample(("we", " check", " each", " one"), k=3)
        self.log.append(f"share {CHOICE} note in steps {said}")
        note = self.asked.shared(CHOICE).locator(".answer-detail")
        note.press("End")
        for words in said:
            note.press_sequentially(words)
            self.asked.page.wait_for_timeout(self.random.choice((5, 405, 430)))
        self._forget(CHOICE)

    def cover_all(self) -> None:
        self._press("Cover every element")

    def undo(self) -> None:
        self._press("Undo")

    def _press(self, name: str) -> None:
        shape = self.random.choice(self.shapes)
        shared = self.asked.shared(shape)
        if not shared.count():
            return
        if self._clicked(shared.get_by_role("button", name=name)):
            self.log.append(f"{name} {shape}")
            self._forget(shape)

    @staticmethod
    def _clicked(button) -> bool:
        """Click a button that a person can press, and say whether there was one.
        A save that lands can take the button away, so the page looks and clicks in
        one step."""
        return button.evaluate_all(
            """([one]) => Boolean(one && !one.hidden && !one.disabled
              && (one.click(), true))"""
        )

    def _forget(self, shape: Key) -> None:
        """A shared answer or a tick can write each row of its question."""
        for key, part in list(self.asserted):
            if key[1:] == shape[1:]:
                del self.asserted[key, part]

    def skip(self) -> None:
        shape, store = self.random.choice(self.shapes), self.random.choice(self.stores)
        button = self.asked.row(shape, store).get_by_role("button", name="Skip for now")
        if self.asked.report or not self._clicked(button):
            return
        self.log.append(f"skip {shape} {store}")
        self._forget(shape)

    def untick_control(self) -> None:
        """Tick or untick the Control of the job, where it has one."""
        if self.control is None:
            return
        self.log.append("control")
        self.asked.page.click(f"#offer-{self.control}")
        self.asserted.clear()

    def reload(self) -> None:
        self.settle()
        self.log.append("reload")
        self.asked.reload()
        self.asserted.clear()
        self.blanked.clear()
        self.compare()

    def settle(self) -> None:
        self.log.append("settle")
        self._controls_saved()
        self.asked.settle()
        self.compare()

    def _controls_saved(self) -> None:
        if self.control is not None:
            self.asked.page.wait_for_selector("#scope-status", state="hidden")

    def wait(self) -> None:
        delay = self.random.choice((5, 60, 420))
        self.log.append(f"wait {delay}")
        self.asked.page.wait_for_timeout(delay)

    ACTIONS = (
        (own, 6),
        (own_note, 4),
        (blank, 1),
        (letter, 2),
        (tick, 6),
        (share, 6),
        (share_note_in_steps, 2),
        (cover_all, 1),
        (undo, 2),
        (skip, 1),
        (untick_control, 2),
        (reload, 1),
        (settle, 3),
        (wait, 4),
    )

    # ---- The comparisons -----------------------------------------------------
    def compare(self) -> None:
        """The page shows what the job holds, and what the last action on each
        part gave it."""
        shown, held = self.asked.shown(), self.asked.held()
        for key, row in shown.rows.items():
            job = held.answers.get(key, {})
            wrong = {
                part
                for part in row.keys() | job.keys()
                if row.get(part) != job.get(part)
                and not (part not in row and (key, part) in self.blanked)
            }
            assert not wrong, f"{key}: the page shows {row}, the job holds {job}"
        for (key, part), said in self.asserted.items():
            if (key, part) in self.blanked:
                # The job keeps the answer, and a row drawn again shows it.
                continue
            row = shown.rows.get(key, held.answers.get(key, {}))
            now = row.get(part, "")
            assert now == said, f"{key}: {part} was {said!r}, and is {now!r}"
        for key, text in shown.closed.items():
            job = held.answers.get(key, {})
            note_alone = "note" in job and len(job) == 1
            words = "a note, and no answer yet" if note_alone else self._words(job)
            assert text == words, f"{key}: closed as {text!r}, the job holds {job}"
        for shape, shared in shown.shares.items():
            self._compare_share(shape, shared, shown, held)

    @staticmethod
    def _words(job: dict[str, str]) -> str:
        if "value" in job:
            return "I don't know" if job["value"] == "unknown" else job["value"]
        return "; ".join(
            f"{part}: {said}" for part, said in job.items() if part != "note"
        )

    def _compare_share(self, shape: Key, said: dict, shown: Shown, held: Held) -> None:
        answered = {part: a for part, a in said.items() if part != "note"}
        ticks = {key[0]: on for key, on in shown.ticks.items() if key[1:] == shape[1:]}
        ticked = {store for store, on in ticks.items() if on}
        shares = [one for one in held.shares if one[0] == shape]
        if not answered:
            assert not shares, f"{shape}: a blank control, and the job holds {shares}"
            assert ("is not saved" in shown.covers[shape]) == bool(said)
        elif ticked:
            # An own note beside a shared one leaves a second share of the question,
            # which the box does not show.
            same = [one for one in shares if one[1] == said]
            assert len(same) == 1, f"{shape}: shows {said}, the job holds {shares}"
            (one,) = same
            assert one[2] & ticks.keys() == ticked, (
                f"{shape}: ticks {ticked}, covers {one[2]}"
            )
        else:
            covered = frozenset().union(*(one[2] for one in shares))
            assert not covered & ticks.keys(), f"{shape}: no tick, and covers {covered}"

    def finish(self) -> None:
        """Start the run right after the last action, with no wait, and compare
        what it reads with what the page showed."""
        if self.asked.report:
            # A follow-up starts only on an answer that adds something.
            self._put(PARTS, self.random.choice(STORES), "note", "the last word")
        self._controls_saved()
        shown = self.asked.shown()
        self.log.append("start")
        read: dict[Key, dict[str, str]] = {
            fact.key: parts_of(fact) for fact in self.asked.start()
        }
        for key, row in shown.rows.items():
            job = read.get(key, {})
            wrong = {
                part
                for part in row.keys() | job.keys()
                if row.get(part) != job.get(part)
                and not (part not in row and (key, part) in self.blanked)
                # A shared answer changes the note when it is saved.
                and not (part == "note" and self._shared_note(key, shown))
            }
            assert not wrong, f"{key}: the page showed {row}, the run read {job}"

    @staticmethod
    def _shared_note(key: Key, shown: Shown) -> bool:
        noted = "note" in shown.shares.get(("", *key[1:]), {})
        return noted or shown.ticks.get(key, False)

    def run(self, steps: int) -> None:
        from playwright.sync_api import Error as PlaywrightError

        actions, weights = zip(*self.ACTIONS, strict=True)
        try:
            for action in self.random.choices(actions, weights, k=steps):
                try:
                    action(self)
                except NotDrawn:
                    self.missed += 1
                except PlaywrightError as missed:
                    # A save that landed drew the control again under the action.
                    gone = "locator resolved" not in str(missed)
                    known = gone and "waiting for locator" in str(missed)
                    if not known and "detached from the DOM" not in str(missed):
                        raise
                    self.missed += 1
            if self.random.random() < 0.7:
                self.settle()
            self.finish()
            refused = [body for status, body in self.asked.posts if status >= 400]
            assert not refused, f"the service refused {refused}"
        except Exception as wrong:
            wrong.add_note("\n".join(self.log))
            sent = [
                (status, *map(body.get, ("facts", "shares", "skip")))
                for status, body in self.asked.posts
            ]
            wrong.add_note("\n".join(map(str, sent)))
            raise


def random_job(
    browser, base: str, runner: StoresRunner, seed: int, *, report=False, width=1280
) -> tuple[int, int]:
    """Run the random job of ``seed``, and give how many requests its page sent
    and how many actions found their control gone.

    One job in three starts from answers: on the pause page a Control gives them,
    and on the report page the run of the report read them."""
    chosen = random.Random(seed * 7919)
    given = chosen.random() < 1 / 3
    before: list[dict] = []
    if given and report:
        store = chosen.choice(STORES)
        before = [
            {"key": key_of(PARTS, store), "facets": {FACETS[0]: "yes"}},
            {"key": key_of(CHOICE, store), "value": "yes"},
        ]
    controlled = given and not report
    with job(
        browser, base, runner, report, width, before, controlled=controlled
    ) as asked:
        driver = RandomJob(asked, seed)
        driver.control = runner.control if controlled else None
        driver.settled = bool(before)
        driver.run(chosen.randint(12, 28))
        return len(asked.posts), driver.missed


def _setting(name: str, default: int) -> int:
    return int(os.environ.get(f"PAGE_SAVES_{name}", default))


@pytest.mark.parametrize("asks", ["pause", "report"])
def test_a_random_job_saves_what_its_page_shows(browser, tiers, asks):
    """The page, the stored job and the run hold one set of answers after each
    settled step of each random job. The module docstring says how to run more
    jobs than the :data:`JOBS` of each page."""
    from playwright.sync_api import Error as PlaywrightError

    first, count = _setting("FIRST", 0), _setting("JOBS", JOBS)
    requests, missed, failed = 0, 0, []
    catalog = bool(_setting("CATALOG", 0))
    with service(tiers, catalog=catalog) as (base, runner):
        for seed in range(first, first + count):
            try:
                sent, gone = random_job(
                    browser,
                    base,
                    runner,
                    seed,
                    report=asks == "report",
                    width=_setting("WIDTH", 1280),
                )
                requests += sent
                missed += gone
            except (AssertionError, PlaywrightError) as wrong:
                failed.append(
                    "\n".join(
                        [f"seed {seed}: {wrong}", *getattr(wrong, "__notes__", ())]
                    )
                )
    print(
        f"{asks}: {count} jobs, {requests} requests, {len(failed)} failed,"
        f" {missed} actions with no control"
    )
    assert not failed, "\n\n".join(failed)
    assert missed <= max(3, count // 5), f"{missed} actions found no control"
