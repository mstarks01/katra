"""What the two question pages save, in a real browser.

The page of a paused analysis and the page of a report send an answer of one
element, a shared answer, a note, a tick and a skip. Each test here compares
three things: what the page shows, what the stored job holds, and what the
start gives to the run.

:class:`Questions` drives either page. :func:`random_job` gives one job random
actions from a seed and makes the three comparisons. :func:`two_tabs_job` opens a
paused job in two tabs, loses some responses and amends some jobs, and checks that
no tab replaces an answer of the other one without a question.
``python -m tests.page_jobs`` (:mod:`tests.page_jobs`) runs more jobs than CI does,
and runs one seed again.
"""

from __future__ import annotations

import json
import random
import time
import traceback
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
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
from tests.page_jobs import JOBS, Batch, QuestionPage, Ran
from tests.test_webapp_controls import zoned_model
from webapp import page as page_files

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
    """The page shows no editor of an element. An element that the person edits in a
    list beside the questions stays there until the next save after the edit."""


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

    def sent(self) -> str:
        """Each request of the page that got a response, one to a line."""
        return "\n".join(
            str((status, *map(body.get, ("facts", "shares", "skip"))))
            for status, body in self.posts
        )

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
            "early_below_floor",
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
    assert note.input_value() == ""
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
    landed = _forward(held[0])
    assert landed.ok, landed.text()


def _forward(route):
    """What the service answers to a held request, which the page does not get."""
    return route.fetch(
        headers=route.request.headers | {"sec-fetch-site": "same-origin"}
    )


def _elsewhere(pause, **answers) -> None:
    """Another tab saves ``answers``."""
    body = {"links": [], "facts": [], **answers, "save": True}
    sent = pause.page.evaluate(
        """(body) => {
          const run = new URLSearchParams(location.search).get("run")
            || location.pathname.split("/").pop();
          return fetch("/answer/" + run, { method: "POST",
            headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
            .then((r) => r.status);
        }""",
        body | {"revision": pause.served()["revision"]},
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


def test_a_lost_take_back_of_a_share_hides_no_answer_of_another_tab(pause):
    """The two tabs take the share back, and the other one then answers the
    element."""
    key = key_of(MECHANISM, ORDERS)
    pause.tick(MECHANISM, ORDERS)
    pause.put(pause.shared(MECHANISM), "value", "none")
    pause.settle()
    ((_, answer, _),) = pause.held().shares
    held = _hold_next(pause)
    # The choice of "a mechanism" takes the element out before the text is typed.
    pause.put(pause.row(MECHANISM, ORDERS), "value", "a vault")
    pause.until(lambda: len(held) == 1)
    share = {"answer": {"key": MECHANISM, "value": answer["value"]}, "covers": []}
    _elsewhere(pause, shares=[share], facts=[{"key": key, "value": "disk encryption"}])
    held[0].abort()
    conflict = pause.page.locator(".conflict")
    assert "Changed elsewhere to “disk encryption”" in conflict.inner_text()
    assert pause.held().answers[key] == {"value": "disk encryption"}


@pytest.mark.parametrize("part", ["value", "note"])
def test_a_share_of_another_tab_says_that_it_replaces_an_unsent_one(pause, part):
    """The shared answer covers no element yet, or it is a note alone."""
    pause.put(pause.shared(CHOICE), part, "no" if part == "value" else "since May")
    share = {"answer": {"key": CHOICE, "value": "yes"}, "covers": [LOG]}
    _elsewhere(pause, shares=[share])
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    test_browser.saved(pause.page)

    assert DROPPED in pause.page.locator("#answer-problem").inner_text()
    assert pause.shown().shares[CHOICE] == {"value": "yes"}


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


@pytest.mark.parametrize("before", [True, False], ids=["tick first", "tick later"])
def test_undo_brings_back_each_own_answer_and_note(asked, before):
    """The shared answer replaced the own answers of two elements, in each form of an
    answer. The page, the job, a reload and the run agree."""
    said = {
        PARTS: ({FACETS[0]: "no", FACETS[1]: "yes", "note": "own"}, FACETS[0], "yes"),
        MECHANISM: ({"value": "a vault"}, "value", "none"),
        CHOICE: ({"value": "no", "note": "own"}, "value", "yes"),
    }
    own = {key_of(shape, s): said[shape][0] for shape in SHAPES for s in (ORDERS, LOG)}
    for shape, (answer, _, _) in said.items():
        for store in (ORDERS, LOG):
            for part, words in answer.items():
                asked.put(asked.row(shape, store), part, words)
    asked.settle()
    for shape, (_, part, words) in said.items():
        if not before:
            asked.put(asked.shared(shape), part, words)
        for store in (ORDERS, LOG):
            asked.tick(shape, store)
        if before:
            asked.put(asked.shared(shape), part, words)
    asked.settle()
    assert {asked.held().answers[key_of(CHOICE, s)]["value"] for s in STORES[:2]} == {
        "yes"
    }
    for shape in SHAPES:
        asked.undo(shape)
    asked.settle()

    assert asked.held().answers == own
    assert asked.held().shares == []
    shown = asked.shown()
    assert {key: shown.rows.get(key, answer) for key, answer in own.items()} == own
    asked.reload()
    assert asked.held().answers == own
    asked.put(asked.row(CHOICE, CACHE), "value", "yes")
    read = {fact.key: parts_of(fact) for fact in asked.start()}
    assert {key: read.get(key) for key in own} == own


def test_undo_returns_a_later_tick_to_its_own_answer(asked):
    """The shared answer before the change stays for the element that it covered. An
    element with an own answer leaves it, and an element with none stays ticked."""
    asked.put(asked.row(CHOICE, LOG), "value", "no")
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "unknown")
    asked.settle()
    asked.put(asked.shared(CHOICE), "value", "yes")
    for store in (LOG, CACHE):
        asked.tick(CHOICE, store)
    asked.settle()
    asked.undo(CHOICE)
    asked.settle()

    held = asked.held()
    assert held.answers[key_of(CHOICE, LOG)] == {"value": "no"}
    ((_, answer, covers),) = held.shares
    assert (answer, covers) == ({"value": "unknown"}, {ORDERS, CACHE})


def test_a_reload_offers_no_undo(asked):
    """The page holds what the shared answer replaced, and no reload keeps it."""
    asked.put(asked.row(CHOICE, ORDERS), "value", "no")
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.settle()
    undo = asked.shared(CHOICE).get_by_role("button", name="Undo")
    assert undo.is_visible()
    asked.reload()

    assert asked.shared(CHOICE).is_visible()
    assert not undo.is_visible()


@pytest.mark.parametrize("read", [False, True], ids=["behind", "in conflict"])
def test_undo_asks_before_it_replaces_an_answer_of_another_tab(pause, read):
    """The own answer that comes back is older than the answer of the other tab."""
    # The order of the page.
    stores = (LOG, ORDERS)
    keys = [key_of(CHOICE, store) for store in stores]
    for store in stores:
        pause.put(pause.row(CHOICE, store), "value", "no")
        pause.tick(CHOICE, store)
    pause.settle()
    theirs = [{"key": key, "value": "unknown"} for key in keys]
    if read:
        _elsewhere(pause, facts=theirs)
    pause.put(pause.shared(CHOICE), "value", "yes")
    conflicts = pause.page.locator(".conflict")
    if read:
        conflicts.nth(1).wait_for()
    else:
        pause.settle()
        _elsewhere(pause, facts=theirs)
    pause.undo(CHOICE)
    conflicts.nth(1).wait_for()
    pause.page.wait_for_timeout(300)
    assert [pause.held().answers[key]["value"] for key in keys] == ["unknown"] * 2

    for name in ("Keep mine", "Take theirs"):
        conflicts.first.get_by_role("button", name=name).click()
    test_browser.saved(pause.page)
    kept = [pause.held().answers[key]["value"] for key in keys]
    assert kept == ["no", "unknown"]


def test_undo_asks_before_it_replaces_what_another_tab_took_away(pause):
    """The other tab took the own answer of an element back, and a part of another
    question that the shared answer did not write."""
    key, parts = key_of(CHOICE, ORDERS), key_of(PARTS, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.tick(CHOICE, ORDERS)
    for part, said in zip(FACETS, ("no", "yes"), strict=True):
        pause.put(pause.row(PARTS, ORDERS), part, said)
    pause.tick(PARTS, ORDERS)
    pause.put(pause.shared(PARTS), FACETS[0], "yes")
    pause.settle()
    gone = [{"key": key, "facets": []}, {"key": parts, "facets": [FACETS[1]]}]
    _elsewhere(pause, take_back=gone)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.page.locator(".conflict", has_text="Removed elsewhere").wait_for()
    pause.undo(CHOICE)
    pause.undo(PARTS)
    pause.page.wait_for_timeout(300)
    assert key not in pause.held().answers

    pause.page.get_by_role("button", name="Keep mine").click()
    test_browser.saved(pause.page)
    assert pause.held().answers == {key: {"value": "no"}, parts: {FACETS[0]: "no"}}


def test_undo_after_a_second_tick_brings_back_the_own_answer(asked):
    """The untick left the row blank. What the person gives after the untick takes the
    place of the same part. An answer that was blank before the first tick stays so."""
    asked.put(asked.row(MECHANISM, ORDERS), "value", "a vault")
    asked.put(asked.row(PARTS, ORDERS), FACETS[0], "no")
    for shape, part, said in ((MECHANISM, "value", "none"), (PARTS, FACETS[0], "yes")):
        asked.tick(shape, ORDERS)
        asked.put(asked.shared(shape), part, said)
        asked.tick(shape, ORDERS, on=False)
        if shape == PARTS:
            asked.put(asked.row(PARTS, ORDERS), FACETS[1], "yes")
        asked.tick(shape, ORDERS)
        asked.undo(shape)
    for store, said in ((ORDERS, "no"), (LOG, "no"), (CACHE, "no")):
        asked.put(asked.row(CHOICE, store), "value", said)
    asked.settle()
    asked.put(asked.row(CHOICE, CACHE), "value", "")
    for store in STORES:
        asked.tick(CHOICE, store)
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.settle()
    for store in (ORDERS, LOG):
        asked.tick(CHOICE, store, on=False)
    asked.put(asked.row(CHOICE, LOG), "value", "unknown")
    # A letter typed and deleted takes no answer away.
    note = asked.row(CHOICE, ORDERS).locator(".answer-detail")
    note.press_sequentially("x")
    note.press("Backspace")
    assert note.input_value() == ""
    for store in (ORDERS, LOG):
        asked.tick(CHOICE, store)
    asked.undo(CHOICE)
    asked.settle()

    assert asked.held().answers == {
        key_of(MECHANISM, ORDERS): {"value": "a vault"},
        key_of(PARTS, ORDERS): {FACETS[0]: "no", FACETS[1]: "yes"},
        key_of(CHOICE, ORDERS): {"value": "no"},
        key_of(CHOICE, LOG): {"value": "unknown"},
    }


def test_undo_after_a_second_tick_keeps_the_earlier_shared_answer(asked):
    """The shared answer covered the element before its last change. The own part is
    none of its parts."""
    asked.put(asked.row(PARTS, ORDERS), FACETS[1], "yes")
    asked.tick(PARTS, ORDERS)
    for said in ("no", "yes"):
        asked.put(asked.shared(PARTS), FACETS[0], said)
        asked.settle()
    asked.tick(PARTS, ORDERS, on=False)
    asked.tick(PARTS, ORDERS)
    asked.undo(PARTS)
    asked.settle()

    held = asked.held()
    both = {FACETS[0]: "no", FACETS[1]: "yes"}
    assert held.answers[key_of(PARTS, ORDERS)] == both
    assert [covers for _, _, covers in held.shares] == [{ORDERS}]


def test_undo_brings_back_no_answer_over_take_theirs(pause):
    """The person accepted that another tab took the own answer back."""
    key = key_of(CHOICE, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.tick(CHOICE, ORDERS)
    pause.settle()
    _elsewhere(pause, take_back=[{"key": key, "facets": []}])
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.page.get_by_role("button", name="Take theirs").click()
    test_browser.saved(pause.page)
    pause.tick(CHOICE, ORDERS)
    pause.undo(CHOICE)
    pause.settle()

    assert pause.held().answers == {}


@pytest.mark.parametrize("note", ["own", "we checked it"], ids=["other", "equal"])
def test_undo_keeps_an_own_note_that_no_save_held(asked, note):
    """The own note stands beside a note of the shared answer. The row shows it until
    the save, and "Undo" shows it again."""
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.put(asked.shared(CHOICE), "note", "we checked it")
    if not asked.report:
        test_browser._hold_answers(asked.page)
    asked.put(asked.row(CHOICE, ORDERS), "note", note)
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "unknown")
    asked.undo(CHOICE)

    shown = {"value": "yes", "note": note}
    assert asked.shown().rows[key_of(CHOICE, ORDERS)] == shown


def test_undo_during_a_save_keeps_a_note_equal_to_the_shared_one(pause):
    own = {"value": "no", "note": "we checked it"}
    for part, said in own.items():
        pause.put(pause.row(CHOICE, ORDERS), part, said)
    pause.tick(CHOICE, ORDERS)
    pause.settle()
    pause.put(pause.shared(CHOICE), "note", own["note"])
    held = _hold_next(pause)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.until(lambda: len(held) == 1)
    pause.undo(CHOICE)
    held[0].continue_()
    pause.settle()

    assert pause.held().answers[key_of(CHOICE, ORDERS)] == own


def test_undo_takes_back_a_named_mechanism_in_one_step(asked):
    asked.tick(MECHANISM, ORDERS)
    asked.put(asked.shared(MECHANISM), "value", "none")
    asked.put(asked.shared(MECHANISM), "value", "a vault")
    asked.settle()
    asked.undo(MECHANISM)
    asked.settle()

    assert asked.shown().shares[MECHANISM] == {"value": "none"}
    assert asked.held().answers[key_of(MECHANISM, ORDERS)] == {"value": "none"}


@pytest.mark.parametrize("ticks", [0, 1, 3], ids=["", "tick", "tick untick tick"])
def test_undo_brings_back_an_own_answer_whose_note_splits_the_share(asked, ticks):
    """The own note stays beside the shared value, so the service holds the element in
    a share of its own, and the box shows no tick. The third element had a note and no
    value."""
    if not asked.report:
        held = test_browser._hold_answers(asked.page)
    asked.put(asked.row(CHOICE, ORDERS), "value", "no")
    for store in (ORDERS, CACHE):
        asked.put(asked.row(CHOICE, store), "note", "own")
    asked.put(asked.shared(CHOICE), "note", "we checked it")
    asked.put(asked.shared(CHOICE), "value", "yes")
    for store in STORES:
        asked.tick(CHOICE, store)
    if not asked.report:
        test_browser._release(asked.page, held, 3)
        asked.page.unroute("**/answer/*")
    asked.settle()
    key = key_of(CHOICE, ORDERS)
    assert asked.held().answers[key] == {"value": "yes", "note": "own"}
    for at in range(ticks):
        asked.tick(CHOICE, ORDERS, on=at % 2 == 0)
    asked.undo(CHOICE)
    asked.settle()

    assert asked.held().shares == []
    assert asked.held().answers == {
        key: {"value": "no", "note": "own"},
        key_of(CHOICE, CACHE): {"note": "own"},
    }


@pytest.mark.parametrize("own", ["no", ""], ids=["own part", "no own part"])
def test_undo_leaves_a_part_that_another_tab_gave_beside_a_shared_one(pause, own):
    """The other shared part of the element is then in a share of its own."""
    key = key_of(PARTS, ORDERS)
    if own:
        pause.put(pause.row(PARTS, ORDERS), FACETS[1], own)
    for store in (ORDERS, LOG):
        pause.tick(PARTS, store)
    for part in FACETS:
        pause.put(pause.shared(PARTS), part, "yes")
        pause.settle()
    _elsewhere(pause, facts=[{"key": key, "facets": {FACETS[1]: "unknown"}}])
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.settle()
    pause.undo(PARTS)
    pause.settle()
    assert pause.held().answers[key][FACETS[1]] == "unknown"

    pause.put(pause.shared(PARTS), FACETS[1], "no")
    pause.settle()
    assert pause.held().answers[key][FACETS[1]] == "unknown"
    assert pause.held().answers[key_of(PARTS, LOG)][FACETS[1]] == "no"


@pytest.mark.parametrize("change", ["equal answer", "take-back"])
def test_undo_leaves_an_element_that_another_tab_took_out_of_the_share(pause, change):
    """The other tab gives the shared value as the own answer, with a note, or takes the
    answer back. This page read the change, and a new tick follows the take-back."""
    key = key_of(CHOICE, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    for store in (ORDERS, LOG):
        pause.tick(CHOICE, store)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    if change == "take-back":
        _elsewhere(pause, take_back=[{"key": key, "facets": []}])
    else:
        _elsewhere(pause, facts=[{"key": key, "value": "yes", "detail": "x"}])
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.settle()
    if change == "take-back":
        pause.tick(CHOICE, ORDERS)
        pause.settle()
    pause.undo(CHOICE)
    pause.settle()

    left = {} if change == "take-back" else {"value": "yes", "note": "x"}
    assert pause.held().answers.get(key, {}) == left


def test_undo_brings_back_no_answer_that_another_tab_replaced(pause):
    """The other tab answered the element and took that answer back, and the page read
    each of the two."""
    key = key_of(CHOICE, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.put(pause.shared(CHOICE), "value", "yes")
    for store in (ORDERS, LOG):
        pause.tick(CHOICE, store)
    pause.settle()
    _elsewhere(pause, facts=[{"key": key, "value": "unknown"}])
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.settle()
    _elsewhere(pause, take_back=[{"key": key, "facets": []}])
    pause.put(pause.row(MECHANISM, CACHE), "value", "unknown")
    pause.settle()
    pause.tick(CHOICE, ORDERS)
    pause.undo(CHOICE)
    pause.settle()

    assert key not in pause.held().answers


def test_an_own_note_beside_a_shared_value_shows_after_a_reload(asked):
    """The person typed the note before the tick, so the job holds the two."""
    asked.put(asked.shared(CHOICE), "value", "yes")
    if not asked.report:
        held = test_browser._hold_answers(asked.page)
    asked.put(asked.row(CHOICE, ORDERS), "note", "own")
    asked.tick(CHOICE, ORDERS)
    if not asked.report:
        test_browser._release(asked.page, held, 2)
    asked.settle()
    asked.reload()
    asked.row(CHOICE, ORDERS)

    key, both = key_of(CHOICE, ORDERS), {"value": "yes", "note": "own"}
    assert asked.held().answers[key] == both
    assert asked.shown().rows[key] == both


def test_undo_goes_where_the_shared_answer_of_another_tab_shows(pause):
    """The own answer is older than the shared answer of the other tab."""
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    share = {"answer": {"key": CHOICE, "value": "unknown"}, "covers": [ORDERS]}
    _elsewhere(pause, shares=[share])
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.settle()

    assert pause.shown().shares[CHOICE] == {"value": "unknown"}
    undo = pause.shared(CHOICE).get_by_role("button", name="Undo")
    assert not undo.is_visible()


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


@pytest.mark.parametrize("then", ["tick", "untick", "undo"])
def test_a_note_cleared_before_a_tick_takes_an_equal_shared_note(asked, then):
    """The job holds the own note until the save of the tick. The row then shows the
    note of the shared answer. An untick or "Undo" brings no own note back."""
    key, said = key_of(CHOICE, ORDERS), {"value": "no", "note": "we checked it"}
    asked.put(asked.row(CHOICE, ORDERS), "note", said["note"])
    asked.settle()
    for part, words in said.items():
        asked.put(asked.shared(CHOICE), part, words)
    if not asked.report:
        # The clear and the tick wait for this save, and go in one request.
        held = _hold_next(asked)
        asked.put(asked.row(PARTS, LOG), FACETS[0], "yes")
        asked.until(lambda: len(held) == 1)
    asked.put(asked.row(CHOICE, ORDERS), "note", "")
    asked.tick(CHOICE, ORDERS)
    if not asked.report:
        held[0].continue_()
    asked.settle()
    assert asked.held().answers[key] == said
    assert asked.shown().rows[key] == said

    if then == "untick":
        asked.tick(CHOICE, ORDERS, on=False)
    elif then == "undo":
        asked.undo(CHOICE)
    asked.settle()
    # "Undo" takes back the last change of the shared answer, which is its note.
    left = {"tick": said, "untick": {}, "undo": {"value": "no"}}[then]
    assert asked.held().answers.get(key, {}) == left
    assert asked.shown().rows.get(key, left) == left


@pytest.mark.parametrize("undo", [False, True], ids=["tick", "undo"])
@pytest.mark.parametrize("shape", SHAPES[::2], ids=["parts", "choice"])
def test_a_note_cleared_during_its_save_stays_cleared_under_a_tick(asked, shape, undo):
    """The save that lands after the tick holds the note that the person took away."""
    key, part = key_of(shape, ORDERS), "value" if shape == CHOICE else FACETS[0]
    asked.put(asked.row(shape, ORDERS), part, "no")
    asked.settle()
    asked.put(asked.shared(shape), part, "yes")
    held = _hold_next(asked, 2)
    asked.put(asked.row(shape, ORDERS), "note", "x")
    if asked.report:
        asked.page.get_by_role("button", name="Save draft").click()
    asked.until(lambda: len(held) == 1)
    asked.put(asked.row(shape, ORDERS), "note", "")
    asked.tick(shape, ORDERS)
    held[0].continue_()
    # The page read the first save before it sent the tick.
    asked.until(lambda: len(held) == 2)
    if undo:
        asked.undo(shape)
    held[1].continue_()
    if asked.report:
        save = asked.page.get_by_role("button", name="Save draft")
        asked.until(save.is_enabled)
    asked.settle()

    left = {part: "no" if undo else "yes"}
    assert asked.held().answers[key] == left
    assert asked.shown().rows.get(key, left) == left


@pytest.mark.parametrize("then", ["untick", "undo"])
def test_a_cleared_note_stays_cleared_after_the_shared_note_goes(asked, then):
    """The row showed the shared note before the save of the cleared note landed."""
    asked.tick(CHOICE, ORDERS)
    asked.put(asked.shared(CHOICE), "value", "yes")
    asked.put(asked.shared(CHOICE), "note", "we checked it")
    asked.settle()
    held = _hold_next(asked)
    asked.put(asked.row(CHOICE, ORDERS), "note", "x")
    if asked.report:
        asked.page.get_by_role("button", name="Save draft").click()
    asked.until(lambda: len(held) == 1)
    asked.put(asked.row(CHOICE, ORDERS), "note", "")
    asked.tick(CHOICE, ORDERS)
    if then == "undo":
        asked.undo(CHOICE)
    else:
        asked.tick(CHOICE, ORDERS, on=False)
    held[0].continue_()
    if asked.report:
        save = asked.page.get_by_role("button", name="Save draft")
        asked.until(save.is_enabled)
    asked.settle()

    key = key_of(CHOICE, ORDERS)
    given = asked.held().answers.get(key, {})
    assert "note" not in given
    assert asked.shown().rows.get(key, given) == given


@pytest.mark.parametrize("value", ["yes", "no"], ids=["shared value", "own value"])
@pytest.mark.parametrize("then", ["untick", "undo"])
def test_a_note_cleared_before_its_save_leaves_the_note_of_another_tab(
    pause, then, value
):
    """The service refuses the save, so the job never held the cleared note. "Undo"
    leaves an own answer with no note, so the page asks first."""
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.put(pause.shared(CHOICE), "note", "we checked it")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(CHOICE, ORDERS), "note", "x")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(CHOICE, ORDERS), "note", "")
    pause.tick(CHOICE, ORDERS)
    if then == "undo":
        pause.undo(CHOICE)
    else:
        pause.tick(CHOICE, ORDERS, on=False)
    key = key_of(CHOICE, ORDERS)
    _elsewhere(pause, facts=[{"key": key, "value": value, "detail": "theirs"}])
    held[0].continue_()
    if then == "undo":
        pause.page.get_by_role("button", name="Take theirs").click()
    test_browser.saved(pause.page)

    theirs = {"value": value, "note": "theirs"}
    assert pause.held().answers[key] == theirs
    assert pause.shown().rows.get(key, theirs) == theirs


def test_undo_of_a_shared_note_during_a_save_leaves_the_row_blank(report):
    """The save that lands does not hold the "Undo", and the row still takes no note."""
    report.tick(CHOICE, ORDERS)
    report.put(report.shared(CHOICE), "value", "yes")
    report.settle()
    report.put(report.shared(CHOICE), "note", "we checked it")
    report.settle()
    report.put(report.row(PARTS, LOG), FACETS[0], "yes")
    held = _hold_next(report, 2)
    save = report.page.get_by_role("button", name="Save draft")
    save.click()
    report.until(lambda: len(held) == 1)
    report.undo(CHOICE)
    held[0].continue_()
    report.until(lambda: len(held) == 2)
    key = key_of(CHOICE, ORDERS)
    assert report.shown().rows[key] == {"value": "yes"}
    report.put(report.row(CHOICE, ORDERS), "value", "no")
    held[1].continue_()
    report.until(save.is_enabled)
    report.settle()

    assert report.held().answers[key] == {"value": "no"}
    assert report.shown().rows[key] == {"value": "no"}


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


# ---- An answer left unanswered --------------------------------------------------

STAYS = "read the answer to"


@pytest.mark.parametrize("note", ["", "we checked it"])
@pytest.mark.parametrize(
    ("shape", "told", "blank", "left"),
    [
        (CHOICE, {"value": "yes"}, ["value"], {}),
        (MECHANISM, {"value": "none"}, ["value"], {}),
        (MECHANISM, {"value": "a vault"}, ["value"], {}),
        (PARTS, dict.fromkeys(FACETS, "yes"), [FACETS[0]], {FACETS[1]: "yes"}),
        (PARTS, dict.fromkeys(FACETS, "yes"), list(FACETS), {}),
    ],
    ids=["choice", "none", "mechanism", "one part", "each part"],
)
def test_an_answer_left_unanswered_goes(pause, shape, told, blank, left, note):
    """The latest choice counts: the job holds no answer there, also after a reload,
    and the run reads none."""
    if note and shape == MECHANISM:
        pytest.skip("a mechanism takes no note")
    key = key_of(shape, ORDERS)
    noted = {"note": note} if note else {}
    for part, said in (told | noted).items():
        pause.put(pause.row(shape, ORDERS), part, said)
    pause.settle()
    assert pause.held().answers[key] == told | noted
    for part in blank:
        pause.put(pause.row(shape, ORDERS), part, "")
    pause.settle()

    assert pause.held().answers.get(key, {}) == left | noted
    pause.reload()
    assert pause.shown().rows[key] == left | noted
    read = {fact.key: parts_of(fact) for fact in pause.start()}
    assert read.get(key, {}) == left | noted


@pytest.mark.parametrize("then", ["yes", "no"])
@pytest.mark.parametrize(("shape", "part"), [(CHOICE, "value"), (PARTS, FACETS[0])])
def test_an_answer_given_again_after_a_lost_take_back_stays(pause, shape, part, then):
    """The take-back landed, and the person answered again before the page knew."""
    pause.put(pause.row(shape, ORDERS), part, "yes")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(shape, ORDERS), part, "")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(shape, ORDERS), part, then)
    _lose_response(held)
    test_browser.saved(pause.page)

    assert pause.held().answers[key_of(shape, ORDERS)] == {part: then}


@pytest.mark.parametrize("saved", ["none", "a vault"])
def test_a_mechanism_with_no_name_is_left_unanswered_only_after_the_row(pause, saved):
    """The page takes nothing back while the person can still type the name."""
    key = key_of(MECHANISM, ORDERS)
    pause.put(pause.row(MECHANISM, ORDERS), "value", saved)
    pause.settle()
    row = pause.row(MECHANISM, ORDERS)
    row.locator("select").first.select_option("mechanism")
    row.locator("input[list]").fill("")
    pause.page.wait_for_timeout(500)
    assert pause.held().answers[key] == {"value": saved}

    pause.page.locator("#start, #continue").first.focus()
    pause.until(lambda: key not in pause.held().answers)
    pause.settle()
    assert pause.shown().rows[key] == {}
    assert row.locator("select").first.input_value() == ""


def _press(asked: Questions, button) -> None:
    """Press a button as a mouse does: the focus leaves the field before the click."""
    button.scroll_into_view_if_needed()
    box = button.bounding_box()
    middle = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    asked.page.mouse.move(*middle)
    asked.page.mouse.down()
    asked.page.wait_for_timeout(120)
    asked.page.mouse.up()


#: Makes the page read each question of a mechanism as one that takes free text.
_FREE_TEXT = """(() => {
  const free = (data) => {
    const text = (one) => { if (one.key[1] === "encryption_at_rest") one.form = "text"; };
    for (const name of ["early_questions", "answered_early", "skipped_early"]) {
      for (const from of [data, data?.questions]) (from?.[name] || []).forEach(text);
    }
    return data;
  };
  const [parse, json] = [JSON.parse, Response.prototype.json];
  JSON.parse = (...given) => free(parse(...given));
  Response.prototype.json = function () { return json.call(this).then(free); };
})()"""


@pytest.mark.parametrize("choice", ["Keep mine", "Take theirs"])
def test_a_press_from_a_text_answers_its_conflict(pause, choice):
    """The question takes free text. The press leaves the text, and it is no edit."""
    key = key_of(MECHANISM, ORDERS)
    pause.page.add_init_script(_FREE_TEXT)
    pause.reload()
    text = pause.row(MECHANISM, ORDERS).locator("input[type=text]").first
    assert not pause.row(MECHANISM, ORDERS).locator("select").count()
    text.press_sequentially("internal")
    test_browser.saved(pause.page)
    _elsewhere(pause, facts=[{"key": key, "value": "public"}])
    text = pause.row(MECHANISM, ORDERS).locator("input[type=text]").first
    text.click()
    text.fill("secret")
    pause.page.locator(".conflict").wait_for()
    _press(pause, pause.page.get_by_role("button", name=choice))
    test_browser.saved(pause.page)

    kept = "secret" if choice == "Keep mine" else "public"
    assert pause.held().answers[key] == {"value": kept}


def test_undo_brings_back_a_shared_answer_after_a_mechanism_with_no_name(pause):
    for store in (ORDERS, LOG):
        pause.tick(MECHANISM, store)
    pause.put(pause.shared(MECHANISM), "value", "none")
    pause.settle()
    state = pause.shared(MECHANISM).locator("select").first
    state.focus()
    state.select_option("mechanism")
    test_browser.saved(pause.page)
    undo = pause.shared(MECHANISM).get_by_role("button", name="Undo")
    _press(pause, undo)
    pause.until(lambda: pause.held().shares != [])
    pause.settle()

    ((_, said, covers),) = pause.held().shares
    assert (said, covers) == ({"value": "none"}, {ORDERS, LOG})


def test_a_person_in_another_window_leaves_no_answer_out(pause):
    """The control keeps the focus of the page, so the person comes back to it."""
    key = key_of(MECHANISM, ORDERS)
    pause.put(pause.row(MECHANISM, ORDERS), "value", "none")
    pause.settle()
    state = pause.row(MECHANISM, ORDERS).locator("select").first
    state.focus()
    state.select_option("mechanism")
    state.evaluate(
        "(one) => one.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))"
    )
    pause.page.wait_for_timeout(300)

    assert state.input_value() == "mechanism"
    assert pause.held().answers[key] == {"value": "none"}


def test_a_row_that_the_person_did_not_change_takes_nothing_back(pause):
    """An answer of another tab arrives in a blank row, and an edit of another row
    then saves."""
    key = key_of(CHOICE, ORDERS)
    row = pause.row(CHOICE, ORDERS)
    row.locator("select").first.focus()
    _elsewhere(pause, facts=[{"key": key, "value": "yes"}])
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.settle()

    assert pause.held().answers[key] == {"value": "yes"}


@pytest.mark.parametrize("choice", ["Keep mine", "Take theirs"])
def test_an_answer_left_unanswered_asks_over_one_of_another_tab(pause, choice):
    key = key_of(CHOICE, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.settle()
    _elsewhere(pause, facts=[{"key": key, "value": "no"}])
    pause.put(pause.row(CHOICE, ORDERS), "value", "")
    conflict = pause.page.locator(".conflict")
    assert "Changed elsewhere to “no”" in conflict.inner_text()
    conflict.get_by_role("button", name=choice).click()
    test_browser.saved(pause.page)

    left = None if choice == "Keep mine" else {"value": "no"}
    assert pause.held().answers.get(key) == left


def test_an_answer_of_a_control_shows_again(zoned_page):
    """The Control still states the fact, so the page says so and the run reads its
    answer."""
    page = zoned_page
    fact = {"key": PARTS, "facets": {FACETS[0]: "yes"}}
    scope = {"type": "store", "name": "Orders DB"}
    test_browser.keep_control(page, "Disk", scope, facts=[fact])
    test_browser.submit_with_controls(page)
    asked = Questions(page, StoresRunner())
    asked.open()
    key = key_of(PARTS, ORDERS)
    asked.put(asked.row(PARTS, ORDERS), FACETS[0], "no")
    asked.settle()
    problem = page.locator("#answer-problem", has_text="Untick the Control")
    # The first blank takes the own answer back, and the second one finds none.
    for _ in range(2):
        asked.put(asked.row(PARTS, ORDERS), FACETS[0], "")
        problem.wait_for()
        asked.settle()
        assert asked.held().answers[key] == {FACETS[0]: "yes"}
        assert asked.shown().rows[key] == {FACETS[0]: "yes"}
        # The next save hides the message.
        asked.put(asked.row(PARTS, LOG), FACETS[0], "yes")
        problem.wait_for(state="hidden")
        asked.settle()
        asked.put(asked.row(PARTS, LOG), FACETS[0], "")
        asked.settle()


def test_a_carried_answer_stays_and_the_page_says_so(pause):
    """An earlier analysis read the answer, and "I don't know" replaces it."""
    key = key_of(CHOICE, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.settle()
    _amended(pause)
    pause.page.goto(pause.page.url)
    pause.open()
    assert pause.held().answers[key] == {"value": "yes"}
    pause.put(pause.row(CHOICE, ORDERS), "value", "")
    problem = pause.page.locator("#answer-problem", has_text=STAYS)
    assert "choose “I don't know”" in problem.inner_text()
    assert pause.page.get_attribute("#save-status", "data-state") == "failed"
    assert pause.held().answers[key] == {"value": "yes"}

    pause.put(pause.row(CHOICE, ORDERS), "value", "unknown")
    pause.settle()
    assert pause.held().answers[key] == {"value": "unknown"}


def test_a_match_of_a_user_left_unanswered_goes(browser, tiers):
    """The question is asked again, and the run reads no match."""
    with questions(browser, tiers, catalog=True) as pause:
        select = pause.page.locator("select[data-principal]").first
        name = select.get_attribute("data-principal")
        element = select.locator("option").nth(1).get_attribute("value")
        select.select_option(element)
        pause.settle()
        assert len(pause.served()["answered_links"]) == 1
        pause.page.reload()
        pause.open()
        earlier = pause.page.locator("#earlier")
        earlier.locator("summary").click()
        earlier.get_by_role("button", name="Change").click()
        earlier.locator("select").select_option("")
        pause.settle()

        served = pause.served()
        assert served["answered_links"] == []
        assert name in {one["principal"] for one in served["link_questions"]}
        pause.start()
        assert pause.runner.resumed_links[-1] == []


def test_a_skip_of_an_answer_left_unanswered_takes_it_back(pause):
    """The skip goes out with the blank, and the saved part does not come back."""
    key = key_of(PARTS, ORDERS)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "yes")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "")
    pause.row(PARTS, ORDERS).get_by_role("button", name="Skip for now").click()
    held[0].continue_()
    pause.settle()

    now = pause.held()
    assert key not in now.answers
    assert key in now.skipped


@contextmanager
def final_report(browser, tiers, read: list[dict]) -> Iterator[Questions]:
    """The questions of the final report of a job whose first run read ``read``."""
    with questions(browser, tiers, report=True, before=read) as report:
        report.put(report.row(MECHANISM, LOG), "value", "none")
        with report.page.expect_navigation(url="**/?follow=*"):
            report.page.get_by_role("button", name="Update report").click()
        report.page.wait_for_url("**/report/**")
        report.page.goto(report.page.url.split("?")[0] + "?view=questions")
        yield report


@pytest.mark.parametrize("shape", [CHOICE, PARTS], ids=["one value", "a part"])
def test_a_correction_left_unanswered_stays_and_the_page_says_so(browser, tiers, shape):
    """A final report keeps each correction as an answer, so it takes none back."""
    given = {"value": "yes"} if shape == CHOICE else {"facets": {FACETS[0]: "yes"}}
    read = [{"key": key_of(shape, ORDERS), **given}]
    with final_report(browser, tiers, read) as report:
        sent = []
        report.page.on("request", lambda one: sent.append(one.url))
        row = report.row(shape, ORDERS)
        row.locator("select").first.select_option("")
        actions = report.page.locator("#question-actions")
        assert "1 correction not saved yet" in actions.inner_text()
        report.page.get_by_role("button", name="Save corrections").click()

        said = actions.locator(".problem").inner_text()
        assert STAYS in said
        assert "choose “I don't know”" in said
        assert not [url for url in sent if "/correct/" in url]


@pytest.mark.parametrize("shape", [CHOICE, PARTS], ids=["one value", "a part"])
def test_a_correction_of_a_note_is_saved_and_shown(browser, tiers, shape):
    """The answer itself stays as the run of the final report read it."""
    part = "value" if shape == CHOICE else FACETS[0]
    given = {"value": "yes"} if shape == CHOICE else {"facets": {part: "yes"}}
    key = key_of(shape, ORDERS)
    with final_report(
        browser, tiers, [{"key": key, "detail": "we checked it", **given}]
    ) as report:
        report.put(report.row(shape, ORDERS), "note", "only in staging")
        with report.page.expect_response("**/correct/*") as saved:
            report.page.get_by_role("button", name="Save corrections").click()
        assert saved.value.ok, saved.value.text()

        report.page.locator("#list").get_by_text(
            "Corrected after this report"
        ).wait_for()
        held = json.loads(report.page.locator("#corrections").text_content())
        answers = {
            tuple(row["key"]): parts_of(row["answer"]) for row in held["answers"]
        }
        assert answers[key] == {part: "yes", "note": "only in staging"}
        assert held["findings"]
        note = report.row(shape, ORDERS).locator(".answer-detail")
        assert note.input_value() == "only in staging"


@pytest.mark.parametrize("shape", [CHOICE, PARTS], ids=["one value", "a part"])
def test_a_correction_that_clears_a_note_is_not_sent(browser, tiers, shape):
    given = {"value": "yes"} if shape == CHOICE else {"facets": {FACETS[0]: "yes"}}
    read = [{"key": key_of(shape, ORDERS), "detail": "we checked it", **given}]
    with final_report(browser, tiers, read) as report:
        sent = []
        report.page.on("request", lambda one: sent.append(one.url))
        report.put(report.row(shape, ORDERS), "note", "")
        report.page.get_by_role("button", name="Save corrections").click()

        said = report.page.locator("#question-actions .problem").inner_text()
        assert "A correction cannot take a note away" in said
        assert not [url for url in sent if "/correct/" in url]


@pytest.mark.parametrize("reload", [False, True], ids=["same page", "reload"])
def test_a_drafted_answer_left_unanswered_goes(report, reload):
    key = key_of(PARTS, ORDERS)
    for part in FACETS:
        report.put(report.row(PARTS, ORDERS), part, "yes")
    report.put(report.row(CHOICE, ORDERS), "value", "no")
    report.settle()
    if reload:
        report.reload()
    report.put(report.row(PARTS, ORDERS), FACETS[0], "")
    report.put(report.row(CHOICE, ORDERS), "value", "")
    report.settle()

    assert report.held().answers == {key: {FACETS[1]: "yes"}}
    read = {fact.key: parts_of(fact) for fact in report.start()}
    assert read == {key: {FACETS[1]: "yes"}}


def test_an_answer_that_the_report_read_stays_and_the_page_says_so(browser, tiers):
    """The follow-up refuses the blank, and names the question."""
    key = key_of(CHOICE, ORDERS)
    read = [{"key": key, "value": "yes"}]
    with questions(browser, tiers, report=True, before=read) as report:
        report.put(report.row(CHOICE, ORDERS), "value", "")
        report.page.get_by_role("button", name="Save draft").click()
        problem = report.page.locator("#question-actions .problem", has_text=STAYS)
        assert "choose another answer" in problem.inner_text()
        assert "Not saved" in report.page.locator("#question-actions").inner_text()
        assert report.held().answers[key] == {"value": "yes"}


# ---- Two tabs -------------------------------------------------------------------

GONE = "This analysis no longer waits for answers. Open Analyses to see where it went."


@contextmanager
def second_tab(asked: Questions) -> Iterator[Questions]:
    """Another tab on the job of ``asked``. Every script error fails the test."""
    page = asked.page.context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(asked.page.url)
    other = Questions(page, asked.runner, asked.report)
    other.open()
    try:
        yield other
    finally:
        page.close()
    assert errors == [], f"the second tab raised: {errors}"


def _amended(asked: Questions) -> None:
    """Another tab amends the description, and the new job reaches its pause."""
    asked.page.evaluate(
        """async () => {
          const run = new URLSearchParams(location.search).get("run");
          const read = (id) => fetch("/workspace/runs/" + id).then((r) => r.json());
          const { questions } = await read(run);
          const amended = await fetch("/amend/" + run, { method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text: "There is a CDN.", revision: questions.revision }) });
          if (!amended.ok) throw new Error(await amended.text());
          const next = (await amended.json()).run;
          while ((await read(next)).status !== "awaiting-answers") {
            await new Promise((done) => setTimeout(done, 10));
          }
        }"""
    )


@pytest.mark.parametrize("path", ["edit", "save now", "lost response"])
def test_a_page_of_an_amended_job_stops(pause, path):
    """The snapshot gives the questions of the job that took the place of this one.
    The page draws none of them, and sends no answer again and again."""
    if path == "edit":
        _amended(pause)
        pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    else:
        held = _hold_next(pause)
        pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
        pause.until(lambda: len(held) == 1)
        if path == "save now":
            pause.page.route("**/workspace/runs/*", lambda route: route.abort())
            _lose_response(held)
            pause.page.locator("#save-status", has_text="Could not read").wait_for()
            pause.page.unroute("**/workspace/runs/*")
            _amended(pause)
            pause.page.get_by_role("button", name="Save now").click()
        else:
            _land(held)
            _amended(pause)
            held[0].abort()
    pause.page.locator("#answer-problem", has_text=GONE).wait_for()
    pause.page.wait_for_timeout(500)

    assert len([status for status, _ in pause.posts if status == 409]) == (
        path == "edit"
    )
    assert pause.page.get_attribute("#save-status", "data-state") == "failed"


def test_a_start_with_a_lost_response_follows_no_amended_job(pause):
    """The start did not land, and the job of the snapshot is an amendment of
    another tab."""
    held = _hold_next(pause)
    pause.page.get_by_role("button", name="Start the analysis").click()
    pause.until(lambda: len(held) == 1)
    _amended(pause)
    held[0].abort()

    pause.page.locator("#answer-problem", has_text=GONE).wait_for()
    assert pause.page.locator("#asked").is_visible()


def test_a_stale_refusal_with_no_newer_answers_is_not_repeated(pause):
    """The service refuses a save as stale, and the answers that the page reads
    have the revision that it sent."""
    sent = []

    def refuse(route) -> None:
        sent.append(route)
        route.fulfill(status=409, json={"message": "Another tab saved first."})

    pause.page.route("**/answer/*", refuse)
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.page.locator("#save-status", has_text="Another tab saved first").wait_for()
    pause.page.wait_for_timeout(300)
    assert len(sent) == 1

    pause.page.unroute("**/answer/*")
    pause.page.get_by_role("button", name="Save now").click()
    pause.settle()
    assert pause.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}


def test_a_stale_untick_shows_the_shared_answer_of_the_other_tab(pause):
    """The page drops the untick, so the row shows its saved answer again."""
    with second_tab(pause) as other:
        pause.tick(CHOICE, ORDERS)
        pause.put(pause.shared(CHOICE), "value", "yes")
        pause.settle()
        other.put(other.row(MECHANISM, CACHE), "value", "none")
        other.settle()
        # The other tab read the share, and this one changes it again.
        pause.tick(CHOICE, LOG)
        pause.settle()
        other.tick(CHOICE, ORDERS, on=False)
        problem = other.page.locator("#answer-problem")
        problem.get_by_text("A shared answer changed in another tab").wait_for()
        test_browser.saved(other.page)

        key = key_of(CHOICE, ORDERS)
        assert other.held().answers[key] == {"value": "yes"}
        shown = other.shown()
        assert (shown.closed.get(key), shown.rows.get(key)) in (
            ("yes", None),
            (None, {"value": "yes"}),
        )


def test_a_shared_part_after_a_skip_does_not_answer_the_skipped_question(pause):
    """The skip and the new part wait for one request, and the service refuses a
    skip of an answered question."""
    held = _hold_next(pause)
    pause.tick(PARTS, ORDERS)
    pause.tick(PARTS, LOG)
    pause.put(pause.shared(PARTS), FACETS[0], "yes")
    pause.until(lambda: len(held) == 1)
    row = pause.row(PARTS, ORDERS)
    row.get_by_role("button", name="Skip for now").click()
    pause.put(pause.shared(PARTS), FACETS[1], "no")
    held[0].continue_()
    pause.settle()

    now = pause.held()
    assert now.answers[key_of(PARTS, ORDERS)] == {FACETS[0]: "yes"}
    assert now.skipped == {key_of(PARTS, ORDERS)}
    assert now.answers[key_of(PARTS, LOG)] == {FACETS[0]: "yes", FACETS[1]: "no"}


def test_an_equal_change_of_another_tab_takes_no_answer_away(pause):
    """The two tabs take the shared answer back, and this one gives the element its
    own answer in the same request, which did not land."""
    key = key_of(CHOICE, ORDERS)
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    ((shape, answer, _),) = pause.held().shares
    first = _hold_next(pause)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.until(lambda: len(first) == 1)
    share = {"answer": {"key": shape, "value": answer["value"]}, "covers": []}
    _elsewhere(pause, shares=[share])
    first[0].abort()
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {"value": "no"}


def test_an_answer_that_is_lost_twice_can_wait_for_a_conflict(pause):
    """The two lost requests hold one answer, and each time the other tab has a newer
    one. "Keep mine" sends it."""
    key = key_of(CHOICE, ORDERS)
    for theirs in ("yes", "unknown"):
        held = _hold_next(pause)
        pause.put(pause.row(CHOICE, ORDERS), "value", "no")
        pause.until(lambda held=held: len(held) == 1)
        _elsewhere(pause, facts=[{"key": key, "value": theirs}])
        _lose_response(held, lands=False)
        pause.page.locator("#save-status[data-state=conflict]").wait_for()
        choice = "Take theirs" if theirs == "yes" else "Keep mine"
        pause.page.get_by_role("button", name=choice).click()
        test_browser.saved(pause.page)

    assert pause.held().answers[key] == {"value": "no"}


@pytest.mark.parametrize("choice", ["Keep mine", "Take theirs"])
def test_a_shared_answer_asks_about_an_element_with_a_closed_row(pause, choice):
    """The person ticked the element under a blank shared answer, and an answer of
    another tab closed its row."""
    key = key_of(CHOICE, ORDERS)
    pause.tick(CHOICE, ORDERS)
    _elsewhere(pause, facts=[{"key": key, "value": "yes"}])
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.settle()
    assert pause.shown().closed[key] == "yes"
    _elsewhere(pause, facts=[{"key": key, "value": "no"}])
    pause.put(pause.shared(CHOICE), "value", "unknown")
    pause.page.locator(".conflict").wait_for()
    assert pause.held().answers[key] == {"value": "no"}

    pause.page.get_by_role("button", name=choice).click()
    test_browser.saved(pause.page)
    kept = "unknown" if choice == "Keep mine" else "no"
    assert pause.held().answers[key] == {"value": kept}


def test_a_start_of_a_page_that_is_behind_starts_with_the_second_click(pause):
    """The refused start shows the answers that the other tab saved, so the next one
    names their revision."""
    _elsewhere(pause, facts=[{"key": key_of(CHOICE, ORDERS), "value": "yes"}])
    before = pause.shown().rows[key_of(CHOICE, ORDERS)]
    pause.page.get_by_role("button", name="Start the analysis").click()
    pause.page.locator("#answer-problem", has_text="another tab").wait_for()
    pause.until(lambda: key_of(CHOICE, ORDERS) not in pause.shown().rows)

    assert before == {}
    read = {fact.key: parts_of(fact) for fact in pause.start()}
    assert read[key_of(CHOICE, ORDERS)] == {"value": "yes"}


def test_a_report_page_that_is_behind_sends_one_request(report):
    """The report page reads no job again, so it keeps the answer and asks for a
    reload."""
    with second_tab(report) as other:
        report.put(report.row(CHOICE, ORDERS), "value", "yes")
        report.settle()
        other.put(other.row(CHOICE, ORDERS), "value", "no")
        other.page.get_by_role("button", name="Save draft").click()
        other.page.locator("#question-actions .problem").wait_for()
        other.page.wait_for_timeout(300)

        assert [status for status, _ in other.posts] == [409]
        assert report.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}


@pytest.mark.parametrize(
    ("choice", "kept"),
    [("Keep mine", {"value": "no"}), ("Take theirs", {"value": "yes"})],
)
def test_a_shared_answer_over_an_own_answer_of_another_tab_asks(pause, choice, kept):
    """The person ticks an element that another tab answered. The other ticked
    element takes the shared answer with each choice."""
    with second_tab(pause) as other:
        pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
        pause.settle()
        other.put(other.shared(CHOICE), "value", "no")
        other.tick(CHOICE, ORDERS)
        other.tick(CHOICE, LOG)
        conflict = other.page.locator(".conflict")
        assert "Changed elsewhere to “yes”" in conflict.inner_text()
        assert pause.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}
        conflict.get_by_role("button", name=choice).click()
        test_browser.saved(other.page)

        answers = other.held().answers
        assert answers[key_of(CHOICE, ORDERS)] == kept
        assert answers[key_of(CHOICE, LOG)] == {"value": "no"}
        ((_, _, covers),) = other.held().shares
        assert (ORDERS in covers) == (choice == "Keep mine")


def test_a_new_shared_value_keeps_the_question_of_a_conflict(pause):
    """The person did not choose between the two answers of the element."""
    with second_tab(pause) as other:
        pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
        pause.settle()
        other.put(other.shared(CHOICE), "value", "no")
        other.tick(CHOICE, ORDERS)
        other.page.locator(".conflict").wait_for()
        other.put(other.shared(CHOICE), "value", "unknown")
        other.page.wait_for_timeout(500)
        assert other.held().answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}

        other.page.get_by_role("button", name="Keep mine").click()
        test_browser.saved(other.page)
        assert other.held().answers[key_of(CHOICE, ORDERS)] == {"value": "unknown"}


def test_cover_every_element_leaves_an_own_answer_of_another_tab(pause):
    """The page is behind, so it ticks the element, and unticks it when it reads the
    own answer (ADR 0113)."""
    with second_tab(pause) as other:
        pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
        pause.settle()
        other.put(other.shared(CHOICE), "value", "no")
        box = other.shared(CHOICE)
        box.get_by_role("button", name="Cover every element").click()
        test_browser.saved(other.page)

        answers = other.held().answers
        assert answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}
        assert answers[key_of(CHOICE, LOG)] == {"value": "no"}
        assert answers[key_of(CHOICE, CACHE)] == {"value": "no"}
        assert not other.shown().ticks.get(key_of(CHOICE, ORDERS), False)


DROPPED = "A shared answer changed in another tab"


def test_cover_every_element_over_the_share_of_another_tab_says_so(pause):
    """The answers of the other tab are shared ones, so the page shows its share."""
    with second_tab(pause) as other:
        pause.put(pause.shared(CHOICE), "value", "yes")
        box = pause.shared(CHOICE)
        box.get_by_role("button", name="Cover every element").click()
        pause.settle()
        held = _hold_next(other)
        other.put(other.shared(CHOICE), "value", "no")
        box = other.shared(CHOICE)
        box.get_by_role("button", name="Cover every element").click()
        other.until(lambda: len(held) == 1)
        # The save of a second answer keeps the message.
        other.put(other.row(MECHANISM, LOG), "value", "none")
        held[0].continue_()
        test_browser.saved(other.page)

        assert DROPPED in other.page.locator("#answer-problem").inner_text()
        undo = other.shared(CHOICE).get_by_role("button", name="Undo")
        assert not undo.is_visible()
        answers = other.held().answers
        assert answers[key_of(CHOICE, ORDERS)] == {"value": "yes"}
        assert answers[key_of(MECHANISM, LOG)] == {"value": "none"}


@pytest.mark.parametrize("change", ["share", "own"])
def test_a_conflict_ends_where_the_page_has_nothing_to_send(pause, change):
    """The other tab changes its answers again, and this tab has no other answer
    left."""
    ours = key_of(CHOICE, ORDERS)
    with second_tab(pause) as other:
        _elsewhere(pause, facts=[{"key": ours, "value": "yes"}])
        if change == "share":
            other.put(other.shared(CHOICE), "value", "no")
            other.tick(CHOICE, ORDERS)
        else:
            other.put(other.row(CHOICE, ORDERS), "value", "no")
        other.page.locator(".conflict").wait_for()
        if change == "share":
            shared = {"answer": {"key": CHOICE, "value": "unknown"}, "covers": [LOG]}
            _elsewhere(pause, shares=[shared])
        else:
            _elsewhere(pause, facts=[{"key": ours, "value": "no"}])
        other.put(other.row(MECHANISM, CACHE), "value", "none")
        test_browser.saved(other.page)

        assert other.page.locator(".conflict").count() == 0
        said = "yes" if change == "share" else "no"
        assert other.held().answers[ours] == {"value": said}
        shown = other.shown()
        assert shown.closed.get(ours) == said or shown.rows[ours] == {"value": said}


def test_a_skip_of_a_question_in_conflict_asks_for_the_choice_first(pause):
    key = key_of(PARTS, ORDERS)
    with second_tab(pause) as other:
        _elsewhere(pause, facts=[{"key": key, "facets": {FACETS[0]: "yes"}}])
        other.put(other.row(PARTS, ORDERS), FACETS[0], "no")
        other.page.locator(".conflict").wait_for()
        skip = other.row(PARTS, ORDERS).get_by_role("button", name="Skip for now")
        skip.click()
        assert "first" in other.page.locator("#answer-problem").inner_text()

        other.page.get_by_role("button", name="Keep mine").click()
        test_browser.saved(other.page)
        other.row(PARTS, ORDERS).get_by_role("button", name="Skip for now").click()
        test_browser.saved(other.page)
        held = other.held()
        assert held.answers[key] == {FACETS[0]: "no"}
        assert key in held.skipped


def test_a_dropped_share_keeps_the_other_parts_of_the_row(pause):
    """The page shows the saved shared part, and the own part goes to the service."""
    key = key_of(PARTS, ORDERS)
    share = {"answer": {"key": PARTS, "facets": {FACETS[0]: "yes"}}, "covers": [LOG]}
    held = _hold_next(pause)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(PARTS, ORDERS), FACETS[1], "no")
    pause.put(pause.shared(PARTS), FACETS[0], "no")
    pause.tick(PARTS, ORDERS)
    _elsewhere(pause, shares=[share])
    held[0].continue_()
    test_browser.saved(pause.page)

    assert DROPPED in pause.page.locator("#answer-problem").inner_text()
    assert pause.held().answers[key] == {FACETS[1]: "no"}
    assert pause.held().answers[key_of(PARTS, LOG)] == {FACETS[0]: "yes"}


def test_a_part_left_unanswered_leaves_the_newer_share_of_another_tab(pause):
    """The page is behind. The other tab changed no answer of the element, so the
    part goes, and each other element keeps the newer share."""
    with second_tab(pause) as other:
        for store in (ORDERS, LOG):
            pause.tick(PARTS, store)
        pause.put(pause.shared(PARTS), FACETS[0], "yes")
        pause.settle()
        other.put(other.row(MECHANISM, CACHE), "value", "none")
        other.settle()
        pause.tick(PARTS, CACHE)
        pause.settle()
        other.put(other.row(PARTS, ORDERS), FACETS[0], "")
        test_browser.saved(other.page)

        answers = other.held().answers
        assert key_of(PARTS, ORDERS) not in answers
        assert other.shown().rows[key_of(PARTS, ORDERS)] == {}
        assert answers[key_of(PARTS, CACHE)] == {FACETS[0]: "yes"}


@pytest.mark.parametrize("shared", [True, False], ids=["shared part", "blank"])
def test_an_own_part_under_a_tick_asks_about_the_share_of_another_tab(pause, shared):
    """The person answers a part, and ticks the element under a shared answer that
    does not give the part."""
    key = key_of(PARTS, ORDERS)
    theirs = {FACETS[0]: "yes", FACETS[1]: "yes"}
    held = _hold_next(pause)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(PARTS, ORDERS), FACETS[1], "no")
    if shared:
        pause.put(pause.shared(PARTS), FACETS[0], "no")
    pause.tick(PARTS, ORDERS)
    share = {"answer": {"key": PARTS, "facets": theirs}, "covers": [ORDERS, LOG]}
    _elsewhere(pause, shares=[share])
    held[0].continue_()
    pause.page.locator(".conflict").wait_for()
    assert pause.held().answers[key] == theirs

    pause.page.get_by_role("button", name="Keep mine").click()
    test_browser.saved(pause.page)
    assert pause.held().answers[key][FACETS[1]] == "no"
    assert pause.held().answers[key_of(PARTS, LOG)] == theirs


def test_a_cleared_note_goes_where_another_tab_changed_the_share(pause):
    with second_tab(pause) as other:
        for store in (ORDERS, LOG):
            pause.tick(PARTS, store)
        pause.put(pause.row(PARTS, ORDERS), "note", "since May")
        pause.settle()
        pause.tick(PARTS, ORDERS)
        pause.put(pause.shared(PARTS), FACETS[0], "yes")
        pause.settle()
        other.put(other.row(MECHANISM, CACHE), "value", "none")
        other.settle()
        pause.tick(PARTS, CACHE)
        pause.settle()
        other.put(other.row(PARTS, ORDERS), "note", "")
        test_browser.saved(other.page)

        assert other.held().answers[key_of(PARTS, ORDERS)] == {FACETS[0]: "yes"}


def test_a_tick_set_back_asks_about_the_answer_of_another_tab(pause):
    """The page sent the share without the element, and then took the element in
    again. The other tab gave the element its own answer, so its share is equal to
    the one of the lost request."""
    key = key_of(MECHANISM, ORDERS)
    for store in (ORDERS, LOG):
        pause.tick(MECHANISM, store)
    pause.put(pause.shared(MECHANISM), "value", "disk encryption")
    pause.settle()
    held = _hold_next(pause)
    pause.tick(MECHANISM, ORDERS, on=False)
    pause.until(lambda: len(held) == 1)
    pause.tick(MECHANISM, ORDERS)
    _elsewhere(pause, facts=[{"key": key, "value": "none"}])
    held[0].abort()
    conflict = pause.page.locator(".conflict")
    assert "Changed elsewhere to “none”" in conflict.inner_text()
    assert pause.held().answers[key] == {"value": "none"}


def test_a_second_own_answer_stays_where_the_first_one_landed(pause):
    """The first own answer took the element out of the share, and its response is
    lost."""
    key = key_of(PARTS, ORDERS)
    pause.tick(PARTS, ORDERS)
    pause.put(pause.shared(PARTS), FACETS[1], "unknown")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "unknown")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "no")
    _lose_response(held)
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {FACETS[0]: "no", FACETS[1]: "unknown"}


def test_a_cleared_shared_note_goes_where_another_tab_changed_the_share(pause):
    """The element leaves the share and keeps the answer as its own."""
    with second_tab(pause) as other:
        for store in (ORDERS, LOG):
            pause.tick(CHOICE, store)
        pause.put(pause.shared(CHOICE), "value", "yes")
        pause.put(pause.shared(CHOICE), "note", "since May")
        pause.settle()
        other.put(other.row(MECHANISM, CACHE), "value", "none")
        other.settle()
        pause.tick(CHOICE, CACHE)
        pause.settle()
        other.put(other.row(CHOICE, ORDERS), "note", "")
        test_browser.saved(other.page)

        key = key_of(CHOICE, ORDERS)
        assert other.held().answers[key] == {"value": "yes"}
        assert other.held().answers[key_of(CHOICE, CACHE)]["note"] == "since May"


def test_a_second_part_asks_about_the_one_of_another_tab(pause):
    """The first part landed and its response is lost. The other tab then answers the
    second part."""
    key = key_of(PARTS, ORDERS)
    held = _hold_next(pause)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "yes")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(PARTS, ORDERS), FACETS[1], "yes")
    _land(held)
    _elsewhere(pause, facts=[{"key": key, "facets": {FACETS[1]: "no"}}])
    held[0].abort()
    pause.page.locator(".conflict").wait_for()
    assert pause.held().answers[key] == {FACETS[0]: "yes", FACETS[1]: "no"}

    pause.page.get_by_role("button", name="Take theirs").click()
    test_browser.saved(pause.page)
    assert pause.shown().rows.get(key) in (None, pause.held().answers[key])


def test_a_part_of_another_tab_shows_beside_a_later_edit(pause):
    """The two tabs answered two parts, and this tab changed its part again."""
    key = key_of(PARTS, ORDERS)
    held = _hold_next(pause)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "yes")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "no")
    _land(held)
    _elsewhere(pause, facts=[{"key": key, "facets": {FACETS[1]: "no"}}])
    held[0].abort()
    test_browser.saved(pause.page)

    both = {FACETS[0]: "no", FACETS[1]: "no"}
    assert pause.held().answers[key] == both
    assert pause.shown().rows.get(key, both) == both


@pytest.mark.parametrize("then", ["yes", "unknown"])
def test_an_own_answer_changed_again_asks_nothing_in_one_tab(pause, then):
    """The first own answer took the element out of its share, and its response is
    lost."""
    for store in (ORDERS, LOG):
        pause.tick(CHOICE, store)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(CHOICE, ORDERS), "value", then)
    _lose_response(held)
    test_browser.saved(pause.page)

    assert pause.held().answers[key_of(CHOICE, ORDERS)] == {"value": then}


@pytest.mark.parametrize("then", ["set back", "untick"])
@pytest.mark.parametrize(("shape", "part"), [(CHOICE, "value"), (PARTS, FACETS[0])])
def test_an_edit_under_a_landed_share_stays(pause, shape, part, then):
    """The share landed with a lost response, and the person then changed the row of
    an element that it covers."""
    key = key_of(shape, ORDERS)
    if then == "set back":
        pause.put(pause.row(shape, ORDERS), part, "no")
        pause.settle()
    pause.tick(shape, ORDERS)
    held = _hold_next(pause)
    pause.put(pause.shared(shape), part, "yes")
    pause.until(lambda: len(held) == 1)
    if then == "set back":
        pause.put(pause.row(shape, ORDERS), part, "no")
    else:
        pause.tick(shape, ORDERS, on=False)
    _lose_response(held)
    test_browser.saved(pause.page)

    left = {part: "no"} if then == "set back" else None
    assert pause.held().answers.get(key) == left
    shown = pause.shown()
    assert shown.closed.get(key) == "no" or shown.rows[key] == (left or {})


def test_a_skip_of_a_question_that_another_tab_completes_saves_the_answer(pause):
    """The two parts complete the question, so it takes no skip."""
    key = key_of(PARTS, ORDERS)
    held = _hold_next(pause)
    pause.put(pause.row(PARTS, ORDERS), FACETS[0], "no")
    pause.row(PARTS, ORDERS).get_by_role("button", name="Skip for now").click()
    pause.until(lambda: len(held) == 1)
    _elsewhere(pause, facts=[{"key": key, "facets": {FACETS[1]: "yes"}}])
    held[0].continue_()
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {FACETS[0]: "no", FACETS[1]: "yes"}


def test_a_shared_answer_over_one_that_another_tab_removed_asks(pause):
    key = key_of(CHOICE, ORDERS)
    taken = {"key": key, "facets": []}
    with second_tab(pause) as other:
        pause.put(pause.row(CHOICE, ORDERS), "value", "unknown")
        pause.settle()
        other.put(other.row(MECHANISM, CACHE), "value", "none")
        other.settle()
        _elsewhere(pause, take_back=[taken])
        other.tick(CHOICE, ORDERS)
        other.put(other.shared(CHOICE), "value", "yes")
        conflict = other.page.locator(".conflict")
        assert "Removed elsewhere" in conflict.inner_text()
        assert key not in other.held().answers


def test_undo_of_a_share_that_another_tab_changed_brings_the_own_answer_back(pause):
    """The own answer comes back, and the other element keeps the newer share."""
    key = key_of(CHOICE, ORDERS)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.tick(CHOICE, ORDERS)
    pause.settle()
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    share = {"answer": {"key": CHOICE, "value": "yes"}, "covers": [ORDERS, CACHE]}
    _elsewhere(pause, shares=[share])
    pause.undo(CHOICE)
    test_browser.saved(pause.page)

    answers = pause.held().answers
    assert answers[key] == {"value": "no"}
    assert answers[key_of(CHOICE, CACHE)] == {"value": "yes"}


@pytest.mark.parametrize("way", ["undo", "blank", "untick"])
def test_a_share_taken_back_leaves_the_own_answer_of_another_tab(pause, way):
    """The person takes back the shared answer, not the own answer that the other tab
    gave to the element meanwhile."""
    key = key_of(CHOICE, ORDERS)
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    _elsewhere(pause, facts=[{"key": key, "value": "unknown"}])
    if way == "undo":
        pause.undo(CHOICE)
    elif way == "blank":
        pause.put(pause.shared(CHOICE), "value", "")
    else:
        pause.tick(CHOICE, ORDERS, on=False)
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {"value": "unknown"}
    shown = pause.shown()
    assert shown.closed.get(key) == "I don't know" or shown.rows[key] == {
        "value": "unknown"
    }


def test_a_covered_element_left_unanswered_asks_over_a_new_shared_value(pause):
    """The person blanks the row of an element that a share covers, and another tab
    gave the share another value."""
    key = key_of(CHOICE, ORDERS)
    for store in (ORDERS, LOG):
        pause.tick(CHOICE, store)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    share = {"answer": {"key": CHOICE, "value": "no"}, "covers": [ORDERS, LOG]}
    _elsewhere(pause, shares=[share])
    pause.put(pause.row(CHOICE, ORDERS), "value", "")
    conflict = pause.page.locator(".conflict")
    assert "Changed elsewhere to “no”" in conflict.inner_text()
    conflict.get_by_role("button", name="Keep mine").click()
    test_browser.saved(pause.page)

    answers = pause.held().answers
    assert key not in answers
    assert answers[key_of(CHOICE, LOG)] == {"value": "no"}


def test_a_part_that_became_own_stays_beside_a_new_shared_part(asked):
    """A hand edit makes the shared part the element's own. The new shared answer
    does not give that part."""
    key = key_of(PARTS, ORDERS)
    asked.tick(PARTS, ORDERS)
    asked.put(asked.shared(PARTS), FACETS[1], "yes")
    asked.settle()
    asked.put(asked.row(PARTS, ORDERS), "note", "we checked it")
    asked.put(asked.shared(PARTS), FACETS[1], "")
    asked.put(asked.shared(PARTS), FACETS[0], "no")
    asked.tick(PARTS, ORDERS)
    shown = asked.shown().rows[key]
    asked.settle()

    assert shown == {FACETS[0]: "no", FACETS[1]: "yes", "note": "we checked it"}
    assert asked.held().answers[key] == shown


def test_a_tick_beside_a_blank_shared_answer_keeps_a_conflict(pause):
    """The other tab shares its answer with the element. The person ticks the element
    and then edits another question."""
    key = key_of(CHOICE, ORDERS)
    share = {"answer": {"key": CHOICE, "value": "no"}, "covers": [ORDERS]}
    _elsewhere(pause, facts=[{"key": key, "value": "no"}])
    pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
    pause.page.locator(".conflict").wait_for()
    _elsewhere(pause, shares=[share])
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.page.wait_for_timeout(300)
    assert pause.held().answers[key] == {"value": "no"}
    pause.page.get_by_role("button", name="Keep mine").click()
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {"value": "yes"}


def test_an_untick_keeps_the_note_that_another_tab_gave(pause):
    """The untick takes the shared note away, not the own note of the other tab."""
    key = key_of(CHOICE, ORDERS)
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.put(pause.shared(CHOICE), "note", "we checked it")
    pause.settle()
    theirs = {"key": key, "value": "yes", "detail": "since May"}
    _elsewhere(pause, facts=[theirs])
    pause.tick(CHOICE, ORDERS, on=False)
    test_browser.saved(pause.page)

    assert pause.held().answers[key] == {"value": "yes", "note": "since May"}


def test_an_equal_request_that_is_lost_later_goes_again(pause):
    """The person set the first one back, so nothing was sent between the two."""
    key = key_of(CHOICE, ORDERS)
    for then in ("", "yes"):
        held = _hold_next(pause)
        pause.put(pause.row(CHOICE, ORDERS), "value", "yes")
        pause.until(lambda held=held: len(held) == 1)
        pause.put(pause.row(CHOICE, ORDERS), "value", then)
        _lose_response(held, lands=False)
        test_browser.saved(pause.page)

    assert pause.held().answers[key] == {"value": "yes"}


def test_a_skip_of_a_question_that_another_tab_answered_shows_the_conflict(pause):
    """The answer of the other tab takes the question from the list."""
    key = key_of(CHOICE, ORDERS)
    held = _hold_next(pause)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(CHOICE, ORDERS), "note", "we checked it")
    pause.row(CHOICE, ORDERS).get_by_role("button", name="Skip for now").click()
    theirs = {"key": key, "value": "yes", "detail": "since May"}
    _elsewhere(pause, facts=[theirs])
    held[0].continue_()
    pause.page.get_by_role("button", name="Keep mine").click()
    test_browser.saved(pause.page)

    noted = {"value": "yes", "note": "we checked it"}
    assert pause.held().answers[key] == noted
    assert pause.held().skipped == set()


def test_undo_shows_the_own_answer_that_the_job_holds(pause):
    """The person answered the element between the shared answer and "Undo", and the
    response of that save is lost."""
    key = key_of(CHOICE, ORDERS)
    pause.tick(CHOICE, ORDERS)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.until(lambda: len(held) == 1)
    pause.tick(CHOICE, ORDERS)
    pause.undo(CHOICE)
    _lose_response(held)
    test_browser.saved(pause.page)

    held_now = pause.held().answers.get(key, {})
    shown = pause.shown()
    closed = (
        "I don't know" if held_now.get("value") == "unknown" else held_now.get("value")
    )
    assert shown.closed.get(key, closed) == closed
    assert shown.rows.get(key, held_now) == held_now


def test_a_shared_part_taken_away_becomes_no_own_answer(pause):
    """The response of another save comes before the page sends the new shared
    answer."""
    for store in (ORDERS, LOG):
        pause.tick(PARTS, store)
    pause.put(pause.shared(PARTS), FACETS[0], "yes")
    pause.settle()
    for store in (ORDERS, LOG):
        pause.row(PARTS, store)
    held = _hold_next(pause)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.shared(PARTS), FACETS[1], "no")
    pause.put(pause.shared(PARTS), FACETS[0], "")
    held[0].continue_()
    pause.settle()

    answers = pause.held().answers
    for store in (ORDERS, LOG):
        assert answers[key_of(PARTS, store)] == {FACETS[1]: "no"}


def test_a_row_opened_while_its_share_changes_shows_the_new_shared_answer(pause):
    """The person opens the row before the new shared answer is saved, and edits
    nothing in it."""
    key = key_of(PARTS, ORDERS)
    for store in (ORDERS, LOG):
        pause.tick(PARTS, store)
    for part, said in zip(FACETS, ("yes", "no"), strict=True):
        pause.put(pause.shared(PARTS), part, said)
    pause.settle()
    # One open row keeps the shared parts on the page.
    pause.row(PARTS, LOG)
    assert key in pause.shown().closed
    held = _hold_next(pause)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    pause.until(lambda: len(held) == 1)
    pause.put(pause.shared(PARTS), FACETS[0], "")
    pause.row(PARTS, ORDERS)
    assert pause.shown().rows[key] == {FACETS[1]: "no"}
    held[0].continue_()
    pause.settle()

    assert pause.held().answers[key] == {FACETS[1]: "no"}
    assert pause.held().answers[key_of(PARTS, LOG)] == {FACETS[1]: "no"}


def test_a_later_refusal_goes_after_the_save_lands(pause):
    """The page dropped a share before the refusal."""
    share = {"answer": {"key": CHOICE, "value": "yes"}, "covers": [LOG]}
    _elsewhere(pause, shares=[share])
    held = _hold_next(pause, 2)
    pause.put(pause.shared(CHOICE), "value", "no")
    pause.tick(CHOICE, ORDERS)
    pause.until(lambda: len(held) == 1)
    pause.put(pause.row(MECHANISM, CACHE), "value", "none")
    held[0].continue_()
    pause.until(lambda: len(held) == 2)
    problem = pause.page.locator("#answer-problem")
    assert DROPPED in problem.inner_text()
    held[1].fulfill(status=503, json={"message": "The service is busy."})
    problem.get_by_text("The service is busy").wait_for()
    pause.page.get_by_role("button", name="Save now").click()
    test_browser.saved(pause.page)
    assert not problem.is_visible()


def test_a_shared_part_beside_an_own_part_of_another_tab_asks_nothing(pause):
    """The two tabs answered two parts, and no answer replaces the other."""
    with second_tab(pause) as other:
        pause.put(pause.row(PARTS, ORDERS), FACETS[0], "yes")
        pause.settle()
        other.put(other.shared(PARTS), FACETS[1], "no")
        other.tick(PARTS, ORDERS)
        test_browser.saved(other.page)

        assert other.held().answers[key_of(PARTS, ORDERS)] == {
            FACETS[0]: "yes",
            FACETS[1]: "no",
        }


@pytest.mark.parametrize("change", ["value", "gained", "lost"])
def test_an_own_answer_over_a_share_that_changed_in_another_tab_asks(pause, change):
    """The share of the other tab changed its value, or took the element in or let
    it go."""
    key = key_of(CHOICE, ORDERS)
    if change != "gained":
        pause.tick(CHOICE, ORDERS)
    pause.tick(CHOICE, LOG)
    pause.put(pause.shared(CHOICE), "value", "yes")
    pause.settle()
    with second_tab(pause) as other:
        if change == "value":
            pause.put(pause.shared(CHOICE), "value", "no")
        else:
            pause.tick(CHOICE, ORDERS, on=change == "gained")
        pause.settle()
        theirs = pause.held().answers.get(key)
        other.put(other.row(CHOICE, ORDERS), "value", "unknown")
        conflict = other.page.locator(".conflict")
        conflict.wait_for()
        assert pause.held().answers.get(key) == theirs
        conflict.get_by_role("button", name="Keep mine").click()
        test_browser.saved(other.page)

        assert other.held().answers[key] == {"value": "unknown"}
        assert "changed" not in other.page.locator("#answer-problem").inner_text()


def test_a_control_change_whose_response_is_lost_does_not_block_the_start(zoned_page):
    """The page reads what the service kept, so the start names its revision."""
    page = zoned_page
    scope = {"type": "store", "name": "Orders DB"}
    fact = {"key": PARTS, "facets": {FACETS[0]: "yes"}}
    control = test_browser.keep_control(page, "Disk", scope, facts=[fact])
    test_browser.submit_with_controls(page)
    asked = Questions(page, StoresRunner())
    asked.open()
    held = _hold_next(asked)
    page.click(f"#offer-{control}")
    asked.until(lambda: len(held) == 1)
    _lose_response(held)
    page.wait_for_selector("#scope-status", state="hidden")

    assert not page.locator("#answer-problem").is_visible()
    assert not page.locator(f"#offer-{control}").is_checked()
    with page.expect_response(lambda one: "/answer/" in one.url) as started:
        page.get_by_role("button", name="Start the analysis").click()
    assert started.value.ok, started.value.text()


def test_a_line_beside_an_open_editor_holds_the_saved_note(pause):
    """The answers beside the list follow each save, also while the person edits
    another answer there. So "Change" opens the saved note, and a new value keeps
    it."""
    pause.row(CHOICE, CACHE).get_by_role("button", name="Skip for now").click()
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.settle()
    pause.reload()
    pause.put(pause.row(CHOICE, CACHE), "value", "unknown")
    pause.settle()
    held = _hold_next(pause)
    pause.put(pause.row(CHOICE, CACHE), "note", "we checked it")
    pause.until(lambda: len(held) == 1)
    pause.row(CHOICE, ORDERS)
    held[0].continue_()
    pause.settle()

    pause.put(pause.row(CHOICE, CACHE), "value", "yes")
    pause.settle()
    said = {"value": "yes", "note": "we checked it"}
    assert pause.held().answers[key_of(CHOICE, CACHE)] == said
    assert pause.shown().rows[key_of(CHOICE, CACHE)] == said


def test_an_answer_has_one_editor(pause):
    """An answer that a person still edits under "Skipped for now" has no second line
    under "Your answers", whose editor would take its place."""
    pause.row(CHOICE, CACHE).get_by_role("button", name="Skip for now").click()
    pause.settle()
    pause.put(pause.row(CHOICE, CACHE), "value", "unknown")
    pause.settle()
    label = pause.labels()[key_of(CHOICE, CACHE)]
    lines = pause.page.locator(":is(#earlier, #skipped, #more) p", has_text=label)
    assert lines.count() == 1


def test_a_question_answered_in_part_outside_the_list_has_one_editor(pause):
    """The list leaves the question out, and the service gives it both as answered and
    as left out."""

    def listed(question, _) -> bool:
        return question.key[1:] == CHOICE[1:]

    with mock.patch.object(answer_state, "passes_floor", listed):
        pause.reload()
        pause.put(pause.row(PARTS, ORDERS), FACETS[0], "yes")
        pause.settle()
        pause.reload()
        label = pause.labels()[key_of(PARTS, ORDERS)]
        lines = pause.page.locator(":is(#earlier, #skipped, #more) p", has_text=label)
        assert lines.count() == 1
        pause.put(pause.row(PARTS, ORDERS), FACETS[1], "no")
        pause.settle()
        said = dict(zip(FACETS, ("yes", "no"), strict=True))
        assert pause.held().answers[key_of(PARTS, ORDERS)] == said


def test_a_question_that_comes_back_to_the_list_shows_there(pause):
    """A person sets an answer beside the list back to "(leave unanswered)" and goes
    on. The question then shows in the list."""
    pause.put(pause.row(CHOICE, CACHE), "value", "yes")
    pause.settle()
    pause.reload()
    pause.put(pause.row(CHOICE, CACHE), "value", "")
    pause.settle()
    pause.put(pause.row(CHOICE, ORDERS), "value", "no")
    pause.settle()
    key = json.dumps(json.dumps(key_of(CHOICE, CACHE), separators=(",", ":")))
    assert pause.page.locator(f"#list p[data-key={key}]").count() == 1


@pytest.mark.parametrize("gone", [FACETS[1:], FACETS], ids=["shared part", "each part"])
def test_a_take_back_in_a_second_share_beside_a_changed_shared_answer(asked, gone):
    """An own part that another request gave puts the element in a second share of the
    question. One request then takes parts of the element back and changes the shared
    answer."""
    encrypted, restricted = FACETS
    asked.put(asked.shared(PARTS), encrypted, "yes")
    asked.put(asked.shared(PARTS), restricted, "no")
    asked.tick(PARTS, ORDERS)
    asked.tick(PARTS, LOG)
    asked.settle()
    note = "we checked it"
    fact = {"key": key_of(PARTS, ORDERS), "facets": {encrypted: "no"}, "detail": note}
    _elsewhere(asked, facts=[fact])
    if asked.report:
        asked.reload()
    else:
        asked.put(asked.row(CHOICE, LOG), "value", "yes")
        asked.settle()
    assert len(asked.held().shares) == 2

    held = [] if asked.report else _hold_next(asked)
    asked.put(asked.row(CHOICE, CACHE), "value", "yes")
    asked.until(lambda: asked.report or len(held) == 1)
    for part in gone:
        asked.put(asked.row(PARTS, ORDERS), part, "")
    asked.put(asked.shared(PARTS), encrypted, "unknown")
    for route in held:
        route.continue_()
    asked.settle()

    own = {part: "no" for part in FACETS if part not in gone} | {"note": note}
    answers = asked.held().answers
    assert answers[key_of(PARTS, LOG)] == {encrypted: "unknown", restricted: "no"}
    assert answers[key_of(PARTS, ORDERS)] == own
    assert asked.shown().rows[key_of(PARTS, ORDERS)] == own


# ---- Random jobs ----------------------------------------------------------------

#: What a person can give to each part of a question.
_SAID: Mapping[Key, Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        PARTS: dict.fromkeys(FACETS, ("yes", "no", "unknown")),
        MECHANISM: {"value": ("none", "unknown", "disk encryption", "a vault")},
        CHOICE: {"value": ("yes", "no", "unknown")},
    }
)
#: Each part that the Control of a controlled job states.
_CONTROLLED = {(key_of(PARTS, ORDERS), FACETS[0]), (key_of(CHOICE, ORDERS), "value")}
_NOTES = ("we checked it", "since May", "")


class RandomJob:
    """Random actions on one job, and the comparisons after them.

    ``asserted`` holds what the last action on a part of a row gave it, until
    another action can change it: the page must still show it when nothing is left
    to send.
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
        self.control: str | None = None
        #: What each part of a shared answer was before the first action on it, and
        #: what the last one gave it.
        self.shared: dict[tuple[Key, str], tuple[str, str]] = {}
        #: The own answers that the shared answer replaced since its last change, which
        #: "Undo" puts back.
        self.replaced: dict[Key, dict[str, str]] = {}
        #: The same of each element that the person then unticked. A new tick covers it
        #: again.
        self.unticked: dict[Key, dict[str, str]] = {}
        #: The actions whose control a save that landed took away.
        self.missed = 0
        #: The questions whose answer the run of the report read.
        self.settled: frozenset[Key] = frozenset()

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
        if not said and part != "note" and key_of(shape, store) in self.settled:
            # The follow-up refuses this blank, and another test holds that.
            return
        if not self._offered(row, part, said):
            return
        if part == "note" and not (said or row.locator(".answer-detail").input_value()):
            # A blank note stays blank, and no edit takes the element out of a share.
            return
        self.log.append(f"put {shape} {store} {part}={said!r}")
        self.asked.put(row, part, said)
        key = key_of(shape, store)
        self._given_again(key, part, said)
        # A part that is equal to that of the Control stays the Control's.
        if self.control is None or (key, part) not in _CONTROLLED:
            self.asserted[key, part] = said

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
        self._given_again(key_of(shape, store), "note", note.input_value())

    def tick(self) -> None:
        shape, store = self.random.choice(self.shapes), self.random.choice(self.stores)
        tick = self.asked.row(shape, store).locator(".share-answer")
        if not tick.count():
            return
        self.log.append(f"tick {shape} {store}")
        key = key_of(shape, store)
        if tick.is_checked():
            self.unticked[key] = self.replaced.pop(key, {})
        else:
            first = self.unticked.pop(key, {})
            self.replaced[key] = first | self._own_answers().get(key, {})
        tick.click()
        self._forget(shape)

    def share(self) -> None:
        shape = self.random.choice(self.shapes)
        if not self.asked.shared(shape).count():
            return
        part = self.random.choice([*_SAID[shape], "note"])
        if part == "note" and shape != CHOICE:
            return
        facet = self.asked.shared(shape).locator(f'select[data-facet="{part}"]')
        if part in FACETS and not facet.is_visible():
            # The table hides a column where each row is closed.
            return
        said = self.random.choice(
            _NOTES if part == "note" else (*_SAID[shape][part], "")
        )
        if said == "unknown" and self.settled:
            # A follow-up gives no "I don't know" over an answer that its report
            # read.
            return
        self.log.append(f"share {shape} {part}={said!r}")
        before = self.asked.shown().shares.get(shape, {}).get(part, "")
        self._replace(shape)
        self.asked.put(self.asked.shared(shape), part, said)
        self._forget(shape)
        first, _ = self.shared.get((shape, part), (before, said))
        self.shared[shape, part] = first, said

    def share_note_in_steps(self) -> None:
        """Type a shared note with a stop after which a save goes out."""
        if CHOICE not in self.shapes or not self.asked.shared(CHOICE).count():
            return
        said = self.random.sample(("we", " check", " each", " one"), k=3)
        self.log.append(f"share {CHOICE} note in steps {said}")
        self._replace(CHOICE)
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

    def share_and_undo(self) -> None:
        """Share an answer over an own one, with the tick before or after it, and undo
        the change after a save or before it."""
        shapes, stores = self.shapes, self.stores
        self.shapes = [self.random.choice(shapes)]
        self.stores = [self.random.choice(stores)]
        first = self.random.sample((RandomJob.tick, RandomJob.share), k=2)
        then = self.random.choice((RandomJob.settle, RandomJob.wait))
        for action in (RandomJob.own, *first, then, RandomJob.undo, RandomJob.settle):
            self.act(action)
        self.shapes, self.stores = shapes, stores

    def _press(self, name: str) -> None:
        shape = self.random.choice(self.shapes)
        shared = self.asked.shared(shape)
        if not shared.count():
            return
        if self._clicked(shared.get_by_role("button", name=name)):
            self.log.append(f"{name} {shape}")
            self._forget(shape)
            if name == "Undo":
                self._press_undo(shape)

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

    def _own_answers(self) -> dict[Key, dict[str, str]]:
        """What the open row of each element shows, or else what the job holds."""
        return self.asked.held().answers | self.asked.shown().rows

    def _replace(self, shape: Key) -> None:
        """Note what a change of a shared answer replaces. Over an earlier shared
        answer, the page and the job do not show the own answer of an element."""
        shown = self.asked.shown()
        blank = not shown.shares[shape].keys() - {"note"}
        answers = self._own_answers()
        for noted in (self.replaced, self.unticked):
            for key in [key for key in noted if key[1:] == shape[1:]]:
                del noted[key]
        for key, ticked in shown.ticks.items():
            if blank and ticked and key[1:] == shape[1:]:
                self.replaced[key] = answers.get(key, {})

    def _given_again(self, key: Key, part: str, said: str) -> None:
        """An edit takes the element out of the shared answer. "Undo" after a new tick
        brings back no part that the person took away."""
        if key in self.replaced:
            self.unticked[key] = self.replaced.pop(key)
        if not said:
            self.unticked.get(key, {}).pop(part, None)

    def _press_undo(self, shape: Key) -> None:
        """An "Undo" can change each part of the shared answer, and puts back each own
        answer."""
        for key in [key for key in self.replaced if key[1:] == shape[1:]]:
            for part, said in self.replaced.pop(key).items():
                if self.control is None or (key, part) not in _CONTROLLED:
                    self.asserted[key, part] = said
        for asked, part in list(self.shared):
            if asked == shape:
                del self.shared[asked, part]

    def skip(self) -> None:
        shape, store = self.random.choice(self.shapes), self.random.choice(self.stores)
        button = self.asked.row(shape, store).get_by_role("button", name="Skip for now")
        if self.asked.report or not self._clicked(button):
            return
        self.log.append(f"skip {shape} {store}")
        self.replaced.pop(key_of(shape, store), None)
        self.unticked.pop(key_of(shape, store), None)
        self._forget(shape)

    def untick_control(self) -> None:
        """Tick or untick the Control of the job, where it has one."""
        if self.control is None:
            return
        self.log.append("control")
        self.asked.page.click(f"#offer-{self.control}")
        self.asserted.clear()
        self.replaced.clear()
        self.unticked.clear()

    def reload(self) -> None:
        self.settle()
        self.log.append("reload")
        self.asked.reload()
        self.asserted.clear()
        self.replaced.clear()
        self.unticked.clear()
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
        (share_and_undo, 2),
        (skip, 1),
        (untick_control, 2),
        (reload, 1),
        (settle, 3),
        (wait, 4),
    )

    # ---- The comparisons -----------------------------------------------------
    def compare(self) -> Held:
        """The page shows what the job holds, and what the last action on each
        part gave it. Gives what the job holds."""
        shown, held = self.asked.shown(), self.asked.held()
        for key, row in shown.rows.items():
            job = held.answers.get(key, {})
            wrong = {
                part
                for part in row.keys() | job.keys()
                if row.get(part) != job.get(part)
            }
            assert not wrong, f"{key}: the page shows {row}, the job holds {job}"
        for (key, part), said in self.asserted.items():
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
        return held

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
            covered = frozenset().union(*(one[2] for one in shares if one[1] == said))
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
                # The Control states a part that the page takes back.
                and not (self.control and (key, part) in _CONTROLLED)
                # A shared answer changes the note when it is saved.
                and not (part == "note" and self._shared_note(key, shown))
            }
            assert not wrong, f"{key}: the page showed {row}, the run read {job}"

    @staticmethod
    def _shared_note(key: Key, shown: Shown) -> bool:
        noted = "note" in shown.shares.get(("", *key[1:]), {})
        return noted or shown.ticks.get(key, False)

    def act(self, action: Callable[[RandomJob], None]) -> None:
        """Do one action, or count it where a save took its control away."""
        from playwright.sync_api import Error as PlaywrightError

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

    def run(self, steps: int) -> None:
        actions, weights = zip(*self.ACTIONS, strict=True)
        try:
            for action in self.random.choices(actions, weights, k=steps):
                self.act(action)
            if self.random.random() < 0.7:
                self.settle()
            self.finish()
            refused = [body for status, body in self.asked.posts if status >= 400]
            assert not refused, f"the service refused {refused}"
        except Exception as wrong:
            wrong.add_note("\n".join(self.log))
            wrong.add_note(self.asked.sent())
            raise


class TwoTabs:
    """Two tabs on one job. In each round one tab, which can be behind, does some
    actions while its first save is held. The other tab can save meanwhile.

    An answer that a tab saved stays until the person who changes it sees it:
    after each round of the other tab, the job holds it, or that tab asks about it.
    """

    ACTIONS = (
        (RandomJob.own, 6),
        (RandomJob.own_note, 3),
        (RandomJob.blank, 1),
        (RandomJob.tick, 6),
        (RandomJob.share, 6),
        (RandomJob.cover_all, 2),
        (RandomJob.undo, 1),
        (RandomJob.skip, 1),
    )

    def __init__(self, first: Questions, second: Questions, seed: int) -> None:
        self.random = random.Random(seed)
        self.tabs = [RandomJob(first, seed), RandomJob(second, seed)]
        self.log = self.tabs[0].log
        for tab in self.tabs:
            tab.log, tab.random = self.log, self.random
            tab.shapes, tab.stores = self.tabs[0].shapes, self.tabs[0].stores
        #: What the job held when each tab read it last.
        self.read = [tab.asked.held() for tab in self.tabs]
        #: The tab that saved last, which is not behind.
        self.last = 0
        #: The questions with a conflict after the last round.
        self.asks: set[Key] = set()

    def _actions(self, tab: RandomJob, count: int) -> None:
        actions, weights = zip(*self.ACTIONS, strict=True)
        for action in self.random.choices(actions, weights, k=count):
            tab.act(action)

    @staticmethod
    def _nothing_left(tab: RandomJob) -> bool:
        state = tab.asked.page.get_attribute("#save-status", "data-state")
        return state == "saved"

    @staticmethod
    def _asks(tab: RandomJob) -> set[Key]:
        """The questions that show a conflict."""
        keys = tab.asked.page.locator(".conflict").evaluate_all(
            """(all) => all.map((one) => (one.closest("[data-key]")
                || one.parentElement.querySelector("[data-key]")).dataset.key)"""
        )
        return {tuple(json.loads(key)) for key in keys}

    @staticmethod
    def _quiet(tab: RandomJob) -> None:
        """Wait until the page sends nothing more. It says "conflict" exactly where a
        question shows."""
        tab.asked.page.wait_for_function(
            """() => {
              const state = document.querySelector("#save-status").dataset.state;
              const asks = [...document.querySelectorAll(".conflict")]
                .some((one) => !one.closest("[hidden]"));
              const now = performance.now();
              if (window.quietState !== state) [window.quietState, window.quietAt] = [state, now];
              return state === (asks ? "conflict" : "saved") && now - window.quietAt > 60;
            }"""
        )

    @staticmethod
    def _changed(since: Held, held: Held) -> dict[tuple[Key, str], str]:
        """What ``held`` holds otherwise than ``since``, by question and part."""
        was, now = since.answers, held.answers
        return {
            (key, part): now.get(key, {}).get(part, "")
            for key in was.keys() | now.keys()
            for part in was.get(key, {}).keys() | now.get(key, {}).keys()
            if was.get(key, {}).get(part) != now.get(key, {}).get(part)
        }

    @staticmethod
    def _given(body: dict, key: Key, part: str) -> set[str]:
        """What a request says about one part of a question. A share that covers no
        element takes the part back."""
        given = [fact for fact in body["facts"] if tuple(fact["key"]) == key]
        for share in body.get("shares", ()):
            if tuple(share["answer"]["key"][1:]) == key[1:]:
                given += [share["answer"]] if key[0] in share["covers"] else [None]
        return {
            parts_of(answer and {"detail": ""} | answer).get(part, "")
            for answer in given
        }

    def round(self, at: int, *, inner: bool = False) -> None:
        tab = self.tabs[at]
        page = tab.asked.page
        self.log.append(f"-- tab {at}")
        page.evaluate("() => { window.quietState = null; }")
        tab.asserted.clear()
        tab.shared.clear()
        tab.replaced.clear()
        tab.unticked.clear()
        held = _hold_next(tab.asked)
        self._actions(tab, self.random.randint(1, 4))
        for action in (RandomJob.share, RandomJob.tick, RandomJob.own):
            if self._nothing_left(tab):
                tab.act(action)
        if self._nothing_left(tab):
            # The page sends nothing, so it does not read what is new.
            page.unroute("**/answer/*")
            return
        if page.locator(".conflict").count():
            # Each answer that is left can wait for a choice.
            page.wait_for_timeout(500)
            if not held:
                page.unroute("**/answer/*")
                return
        tab.asked.until(lambda: len(held) == 1)
        if self.random.random() < 0.5:
            self.log.append("-- while the request is out")
            self._actions(tab, self.random.randint(1, 2))
        way = "goes" if inner else self.random.choice(("goes", "goes", "lost", "lands"))
        landed = self.read[at]
        if way == "lands":
            status = _forward(held[0]).status
            self.log.append(f"lands: {status}")
            if status == 200:
                landed, self.last = tab.asked.held(), at
            if self.random.random() < 0.5:
                self.round(1 - at, inner=True)
                self.log.append(f"-- tab {at} again")
        sharing = self._sharing(at)
        asked_before = self._asks(tab)
        # Where the request landed, the page cannot see that the other tab then set an
        # answer back to the one before the request.
        now = tab.asked.held()
        seen = self._changed(self.read[at], now)
        changed = seen or now.shares != self.read[at].shares
        for key, part in seen:
            # An edit that sets a part back to what the page read changes nothing.
            if tab.asserted.get((key, part)) == self.read[at].answers.get(key, {}).get(
                part, ""
            ):
                del tab.asserted[key, part]
        unread = {
            part: said
            for part, said in self._changed(landed, now).items()
            if part in seen
        }
        self.log.append(f"response: {way}")
        if way == "goes":
            held[0].continue_()
        else:
            held[0].abort()
        if way != "goes":
            # The page reads an equal change of the other tab as its own, which landed.
            body = held[0].request.post_data_json
            for (key, part), said in list(unread.items()):
                if said in self._given(body, key, part):
                    del unread[key, part]
        self._settle(at, unread, sharing)
        new = self.asks - asked_before
        assert changed or not new, f"no other tab changed an answer: {new}"
        page.unroute("**/answer/*")

    def _sharing(self, at: int) -> dict[tuple[Key, str], str]:
        """What the round gave to each part of a shared answer that has a tick. A
        blank part says something only over a saved share."""
        tab = self.tabs[at]
        saved = {shape for shape, _, _ in self.read[at].shares}
        ticks = tab.asked.shown().ticks
        ticked = {("", *key[1:]) for key, on in ticks.items() if on}
        return {
            (shape, part): said
            for (shape, part), (before, said) in tab.shared.items()
            if shape in ticked and said != before and (said or shape in saved)
        }

    def _settle(
        self,
        at: int,
        unread: dict[tuple[Key, str], str],
        sharing: dict[tuple[Key, str], str],
    ) -> None:
        """Compare what the job holds with what the other tab saved, and answer
        each question of the page."""
        tab = self.tabs[at]
        page = tab.asked.page
        self._quiet(tab)
        asks = self._asks(tab)
        now_held = tab.asked.held().answers if unread else {}
        for (key, part), said in unread.items():
            tab.asserted.pop((key, part), None)
            now = now_held.get(key, {}).get(part, "")
            assert now == said or key in asks, (
                f"{key}: {part} was {said!r} from the other tab, is {now!r}, and"
                f" the page asked about {asks or 'nothing'}"
            )
        told = page.locator("#answer-problem").is_visible()
        shares = tab.asked.shown().shares
        for (shape, part), said in sharing.items():
            shown = shares.get(shape, {part: said}).get(part, "")
            assert shown == said or told, (
                f"{shape}: {part} was {said!r}, is {shown!r}, and the page says nothing"
            )
        self.asks = asks
        if asks or told:
            tab.asserted.clear()
        if asks and self.random.random() < 0.3:
            # The person leaves the questions for later.
            self.log.append("later")
            self.read[at], self.last = tab.asked.held(), at
            return
        self._choose(at)

    def _choose(self, at: int) -> None:
        """Answer each question of the page, and compare it with the job."""
        tab = self.tabs[at]
        page = tab.asked.page
        conflicts = page.locator(".conflict")
        while conflicts.count():
            choice = self.random.choice(("Keep mine", "Take theirs"))
            self.log.append(choice)
            conflicts.first.get_by_role("button", name=choice).evaluate(
                "(one) => { window.quietState = null; one.click(); }"
            )
            self._quiet(tab)
        self.read[at], self.last = tab.compare(), at

    def amend(self) -> None:
        """One tab amends the job, and the other one tries to save."""
        behind = self.tabs[self.random.randrange(2)]
        posts = behind.asked.posts
        _amended(behind.asked)
        new = behind.asked.held()
        sent = len(posts)
        self.log.append("-- amended")
        self._actions(behind, 3)
        behind.asked.page.wait_for_timeout(450)
        assert len(posts) - sent <= 3, f"the page sent {posts[sent:]}"
        assert all(status == 409 for status, _ in posts[sent:])
        assert behind.asked.held() == new

    def run(self) -> None:
        try:
            for _ in range(self.random.randint(3, 6)):
                # Most rounds are of the tab that is behind.
                behind = self.random.random() < 0.8
                self.round(1 - self.last if behind else self.last)
            self.log.append("-- the end")
            if self.random.random() < 0.5:
                self.amend()
            else:
                self._choose(self.last)
                self.tabs[self.last].finish()
        except Exception as wrong:
            wrong.add_note("\n".join(self.log))
            for tab in self.tabs:
                wrong.add_note(tab.asked.sent())
            raise


def two_tabs_job(
    browser, base: str, runner: StoresRunner, seed: int, *, width: int
) -> Ran:
    """Run the job of ``seed`` in two tabs, as :func:`random_job` runs one tab."""
    with (
        job(browser, base, runner, width=width) as first,
        second_tab(first) as second,
    ):
        driver = TwoTabs(first, second, seed)
        driver.run()
        return Ran(
            seed,
            requests=sum(len(tab.asked.posts) for tab in driver.tabs),
            missed=sum(tab.missed for tab in driver.tabs),
            trace="\n".join([*driver.log, *(tab.asked.sent() for tab in driver.tabs)]),
        )


def random_job(
    browser, base: str, runner: StoresRunner, seed: int, *, report: bool, width: int
) -> Ran:
    """Run the random job of ``seed``.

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
        driver.settled = frozenset(tuple(row["key"]) for row in before)
        driver.run(chosen.randint(12, 28))
        trace = "\n".join([*driver.log, asked.sent()])
        return Ran(seed, len(asked.posts), driver.missed, trace)


def ran_jobs(browser, tiers, asks: QuestionPage, batch: Batch) -> list[Ran]:
    """Run each job of ``batch``. An error of one job stops no other one."""
    scripts = Path(batch.scripts) if batch.scripts else page_files._STATIC
    ran = []
    with (
        mock.patch.object(page_files, "_STATIC", scripts),
        service(tiers, catalog=batch.catalog) as (base, runner),
    ):
        for seed in range(batch.first, batch.first + batch.jobs):
            place = (browser, base, runner, seed)
            try:
                if asks == "two-tabs":
                    one = two_tabs_job(*place, width=batch.width)
                else:
                    one = random_job(*place, report=asks == "report", width=batch.width)
            except Exception as wrong:  # noqa: BLE001 - keep the other jobs
                problem = str(wrong)
                if not isinstance(wrong, AssertionError):
                    where = "".join(traceback.format_tb(wrong.__traceback__))
                    problem = f"{type(wrong).__name__}: {wrong}\n{where}"
                trace = "\n".join(getattr(wrong, "__notes__", ()))
                one = Ran(seed, trace=trace, problem=problem or repr(wrong))
            ran.append(one)
    return ran


@pytest.mark.parametrize("asks", JOBS)
def test_a_random_job_saves_what_its_page_shows(browser, tiers, asks):
    """The page, the stored job and the run hold one set of answers after each
    settled step of each random job. :mod:`tests.page_jobs` gives more jobs than
    the :data:`~tests.page_jobs.JOBS` of the suite."""
    batch = Batch.given(asks)
    ran = ran_jobs(browser, tiers, asks, batch)
    if batch.results:
        # The command reads each job and gives the verdict.
        Path(batch.results).write_text(json.dumps(ran), encoding="utf-8")
        return
    failed = [
        f"seed {one.seed}: {one.problem}\n{one.trace}" for one in ran if one.problem
    ]
    assert not failed, "\n\n".join(failed)
    missed = sum(one.missed for one in ran)
    assert missed <= max(3, batch.jobs // 5), f"{missed} actions found no control"


def test_an_error_of_one_random_job_stops_no_other_one(tiers, monkeypatch):
    def random_job(browser, base, runner, seed, **_):
        if seed == 1:
            raise KeyError("store")
        return Ran(seed)

    monkeypatch.setattr(f"{__name__}.random_job", random_job)
    first, wrong, last = ran_jobs(None, tiers, "pause", Batch(3))
    assert (first, last) == (Ran(0), Ran(2))
    assert wrong.seed == 1
    assert wrong.problem.startswith("KeyError: 'store'\n  File ")
