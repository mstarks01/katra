"""Offline checks of ``webapp/static/save_flow.js``, the check, the
confirmation and the save of a page of changes, over a stand-in DOM in node."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "webapp/static"

#: A stand-in DOM, a ``fetch`` that answers from ``answers`` by URL and
#: records each request in ``sent``, a ``recentLogin`` that refuses a 401, and
#: a ``confirmAction`` that records each question and answers ``confirms``.
_HARNESS = r"""
const fs = require("fs");
const assert = require("assert");
class Node {
  constructor(tag) {
    this.tag = tag; this.attributes = {}; this.children = []; this.listeners = {};
    this.hidden = false; this.textContent = "";
  }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(name, listener) { this.listeners[name] = listener; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  focus() { globalThis.focused = this; }
}
const text = (node) => typeof node === "string" ? node
  : node.textContent + node.children.map(text).join("");
const ids = {};
globalThis.document = {
  getElementById: (id) => (ids[id] ??= new Node("div")),
  createElement: (tag) => new Node(tag),
  createElementNS: (namespace, tag) => new Node(tag),
  body: { dataset: { brand: "Katra" } },
};
const sent = [];
let answers = {};
globalThis.fetch = async (url, init) => {
  sent.push([url, init.method, init.body === undefined ? undefined : JSON.parse(init.body)]);
  const answer = answers[url];
  if (answer === "offline") throw new TypeError("Failed to fetch");
  return { ok: answer.status < 400, status: answer.status, json: async () => answer.body,
    clone() { return this; } };
};
const logins = [];
globalThis.recentLogin = { refused: async (answer, again) => {
  if (answer.status !== 401) return false;
  logins.push(again);
  return true;
} };
const asked = [];
let confirms = true;
globalThis.confirmAction = async (question) => { asked.push(question); return confirms; };
const steps = [];
const saveButton = new Node("button");
const scripts = ["dom.js", "service_answer.js", "save_flow.js", "passkey.js"]
  .map((name) => fs.readFileSync(`${process.argv[1]}/${name}`, "utf8")).join("\n");
// A save of the stand-in page, with each step in `steps`. It and the checks
// run in the scope of the scripts, beside their top-level names.
const runner = `
const run = (extra = {}) => saveFlow.run({
  button: saveButton,
  busy: (on) => steps.push(["busy", on, saveButton.textContent]),
  checkUrl: "/check",
  saveUrl: "/save",
  body: { revision: 3, changes: { a: "1" } },
  readsCheck: (checked) => Array.isArray(checked.effects),
  items: (checked) => checked.effects.map((effect) => h("li", {}, effect)),
  readsSave: (payload) => typeof payload?.saved === "object" && payload.saved !== null,
  saved: (payload) => steps.push(["saved", payload.saved]),
  refused: (errors) => steps.push(["refused", errors]),
  again: () => {},
  ...extra,
});
`;
eval(scripts + runner + "\n(async () => {\n" + process.argv[2] + "\n})().catch((error) => { console.error(error); process.exit(1); });");
"""

CHECKED = (
    '{ status: 200, body: { effects: ["a: 0 → 1"], deletions: '
    '[{ variable: "KEY", label: "key", words: "The key goes." }] } }'
)


def _run(body: str) -> None:
    """Run ``body`` in node after :data:`_HARNESS`, and fail on a failed
    assert."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is needed to run save_flow.js")
    result = subprocess.run(
        [node, "-e", _HARNESS, str(STATIC), body],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_a_save_checks_confirms_and_sends_the_confirmed_deletions():
    _run(
        f"""
answers = {{ "/check": {CHECKED}, "/save": {{ status: 200, body: {{ saved: {{ revision: 4 }} }} }} }};
await run();
assert.deepStrictEqual(sent, [
  ["/check", "POST", {{ revision: 3, changes: {{ a: "1" }} }}],
  ["/save", "POST", {{ revision: 3, changes: {{ a: "1" }}, confirmed_deletions: ["KEY"] }}],
]);
assert.deepStrictEqual(steps, [["busy", true, ""], ["saved", {{ revision: 4 }}], ["busy", false, "Check and save"]]);
const [question] = asked;
assert.strictEqual(question.title, "Save 1 change?");
assert.strictEqual(question.body, "Each change shows its value now and its value after the save. The changes save together, or none of them saves.");
assert.deepStrictEqual(question.details.map(text), ["a: 0 → 1", "The key goes."]);
assert.deepStrictEqual(question.checks, ["Delete the saved key"]);
assert.deepStrictEqual([question.action, question.danger], ["Save and delete", true]);
"""
    )


def test_a_cancelled_confirmation_saves_nothing_and_gives_back_the_focus():
    _run(
        f"""
answers = {{ "/check": {CHECKED} }};
confirms = false;
await run();
assert.deepStrictEqual(sent.map(([url]) => url), ["/check"]);
assert.deepStrictEqual(steps, [["busy", true, ""], ["busy", false, "Check and save"]]);
assert.strictEqual(focused, saveButton);
"""
    )


def test_each_failure_has_its_sentence():
    _run(
        r"""
const failures = [
  [{ "/check": "offline" }, [{ message: "The app did not answer. Check that it runs, then try again." }]],
  [{ "/check": { status: 409, body: { errors: [{ key: "a", message: "Too big." }] } } },
    [{ key: "a", message: "Too big." }]],
  [{ "/check": { status: 409, body: { message: "Stale." } } }, [{ message: "Stale." }]],
  [{ "/check": { status: 500, body: null } }, [{ message: "The save failed with status 500." }]],
  [{ "/check": { status: 200, body: { effects: [] } } },
    [{ message: "The page could not read the answer of the check. Try again." }]],
  [{ "/check": { status: 200, body: { effects: [], deletions: [] } }, "/save": "offline" },
    [{ message: "The app did not answer. Check that it runs, then try again." }]],
  [{ "/check": { status: 200, body: { effects: [], deletions: [] } }, "/save": { status: 502, body: null } },
    [{ message: "The save failed with status 502." }]],
  [{ "/check": { status: 200, body: { effects: [], deletions: [] } }, "/save": { status: 200, body: null } },
    [{ message: "The page could not read the answer of the app. Reload the page to see whether the save landed." }]],
];
for (const [answered, errors] of failures) {
  answers = answered;
  steps.length = 0;
  await run();
  assert.deepStrictEqual(steps.filter(([step]) => step !== "busy"), [["refused", errors]]);
  assert.deepStrictEqual(steps.at(-1), ["busy", false, "Check and save"]);
}
"""
    )


def test_an_old_login_stops_the_save_and_offers_the_save_again():
    _run(
        r"""
answers = { "/check": { status: 401, body: null } };
const again = () => {};
await run({ again });
assert.deepStrictEqual(logins, [again]);
assert.deepStrictEqual(steps, [["busy", true, ""], ["busy", false, "Check and save"]]);
"""
    )


def test_show_errors_lists_each_message_under_its_title():
    _run(
        r"""
saveFlow.showErrors("The settings were not saved.", [{ message: "Too big." }, { key: "b" }], "Fix 1 row.");
const box = el("save-errors");
assert.deepStrictEqual([box.hidden, el("save-bar").hidden], [false, false]);
assert.deepStrictEqual(box.children.slice(0, 2).map(text), ["The settings were not saved.", "Fix 1 row."]);
assert.deepStrictEqual(box.children[2].children.map(text), ["Too big.", "A setting is not valid."]);
"""
    )


def test_a_write_shows_its_refusal_in_its_box():
    _run(
        r"""
answers = { "/one": { status: 409, body: { message: "<b>Taken</b>" } }, "/two": { status: 200, body: {} } };
el("problem").textContent = "An old problem.";
assert.strictEqual(await saveFlow.write("/one", { method: "PUT" }, "problem", "Not changed."), null);
assert.deepStrictEqual([el("problem").textContent, el("problem").hidden], ["<b>Taken</b>", false]);
answers["/one"] = { status: 400, body: null };
await saveFlow.write("/one", { method: "PUT" }, "problem", "Not changed.");
assert.strictEqual(el("problem").textContent, "Not changed.");
assert.strictEqual((await saveFlow.write("/two", { method: "DELETE" }, "problem", "Not changed.")).status, 200);
assert.deepStrictEqual([el("problem").textContent, el("problem").hidden], ["", true]);
"""
    )


def test_a_write_that_gets_no_answer_shows_that_the_app_did_not_answer():
    """``saveFlow.write`` catches a fetch that gets no answer: its box shows
    ``NO_APP_ANSWER``, and the write gives null."""
    _run(
        """
answers = { "/write": "offline" };
const answer = await saveFlow.write("/write", { method: "PUT" }, "box", "The write failed.", () => {});
assert.strictEqual(answer, null);
assert.strictEqual(document.getElementById("box").textContent, NO_APP_ANSWER);
assert.strictEqual(document.getElementById("box").hidden, false);
"""
    )


def test_a_load_that_gets_no_answer_shows_that_the_app_did_not_answer():
    """``saveFlow.fetched`` gives the answer of the app, or null after its box
    shows ``NO_APP_ANSWER``."""
    _run(
        """
answers = { "/load": "offline", "/read": { status: 200, body: {} } };
assert.strictEqual(await saveFlow.fetched("/load", {}, "box"), null);
assert.strictEqual(document.getElementById("box").textContent, NO_APP_ANSWER);
assert.strictEqual((await saveFlow.fetched("/read", {}, "other")).status, 200);
assert.strictEqual(document.getElementById("other").hidden, false);
assert.strictEqual(document.getElementById("other").textContent, "");
"""
    )


def test_a_save_hides_the_save_errors_box_before_the_page_turns_busy():
    """``saveFlow.run`` owns the save-errors box: it hides the box before it
    calls ``busy``, and ``refused`` shows it again."""
    _run(
        """
answers = { "/check": "offline" };
document.getElementById("save-errors").hidden = false;
const seen = [];
await run({ busy: (on) => seen.push([on, document.getElementById("save-errors").hidden]) });
assert.deepStrictEqual(seen, [[true, true], [false, true]]);
"""
    )


def test_show_takes_a_node_or_the_id_of_one():
    """``show`` writes and hides a node that a page holds, as it does the
    node of an ID."""
    _run(
        """
const node = new Node("p");
show(node, "A line.");
assert.deepStrictEqual([node.textContent, node.hidden], ["A line.", false]);
show(node, "");
assert.deepStrictEqual([node.textContent, node.hidden], ["", true]);
show("box", "Another line.");
assert.deepStrictEqual([el("box").textContent, el("box").hidden], ["Another line.", false]);
"""
    )


def test_a_refused_change_names_the_app():
    """The one sentence of a write that the service refused with no message."""
    _run(
        """
assert.strictEqual(saveFlow.notChanged(), "Katra did not make the change.");
"""
    )


def test_a_passkey_post_that_gets_no_answer_throws_that_the_app_did_not_answer():
    """``passkeys.post`` sends through ``sendRequest``: a request that gets no
    answer throws ``NO_APP_ANSWER``, which the page shows."""
    _run(
        """
answers = { "/login/options": "offline" };
await assert.rejects(passkeys.post("/login/options"), { message: NO_APP_ANSWER });
"""
    )
