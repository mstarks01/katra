"""Offline checks of the Settings script: a pending edit while a save is in
flight, the confirmation of a save, the reset of the lost secrets, and the
keys the script never spells."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SETTINGS_SCRIPT = Path(__file__).resolve().parents[1] / "webapp/static/settings.js"

#: The start of each harness: the page data, ``settings``, and a stand-in for
#: the DOM that the Settings script reads. ``__PAGE__`` is the page data that a
#: test sets over the data here.
_DOM = r"""
const fs = require("fs");
const assert = require("assert");
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.textContent = "";
    this.value = ""; this.hidden = false; this.disabled = false; this.listeners = {};
    this.style = { setProperty: () => {} };
  }
  getAttribute(name) { return this[name] ?? null; }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  addEventListener(name, listener) { this.listeners[name] = listener; }
}
const rows = [
  { key: "tiers.base.vendor", anchor: "setting-tiers-base-vendor", section: "models", part: "tiers", label: "Base tier vendor", value: "anthropic",
    shipped: "anthropic", source: "page", mark: "changes", options: ["anthropic", "openai"],
    labels: { anthropic: "Anthropic", openai: "OpenAI" } },
  { key: "credentials.anthropic.api_key", anchor: "setting-credentials-anthropic-api_key", section: "access", part: "vendors", label: "Anthropic API key",
    value: null, shipped: null, source: "page", mark: "changes", secret: true,
    key_saved: false, vendor: "anthropic", modes: ["api_key"] },
];
const settings = { revision: 1, rows, modes: { anthropic: ["api_key"], openai: ["api_key"] }, access_tests: { anthropic: ["api_key"], openai: ["api_key"] }, access_unavailable: "Not available.", vendor_names: { anthropic: "Anthropic", openai: "OpenAI" },
  vendor_rows: ["tiers.base.vendor"], lane_vendors: [], nodes: { file: null, refusal: null, rows: [] }, models: {}, image_models: {}, image_node: "read_image", review_independence_row: "tiers.review_independence", iam: [], unknown: [],
  error: null, reset: null, reset_words: "reset the secrets", environment_shown: [],
  sections: [{ id: "models", heading: "Models", lead: "" }, { id: "access", heading: "Vendor access", lead: "" }],
  parts: [{ id: "tiers", section: "models", kind: "tiers" }, { id: "vendors", section: "access", kind: "vendors" }],
  tiers: [{ label: "Base tier", vendor: "tiers.base.vendor" }],
  grids: { tiers: [{ label: "Vendor", keys: ["tiers.base.vendor"] }, { label: "Model", keys: ["tiers.base.model"] }] },
  ...__PAGE__ };
const ids = Object.fromEntries([
  "settings", "settings-sections", "model-lists", "settings-search", "changes-list", "change-count",
  "save-dock", "save-bar", "save-changes", "discard-changes", "save-errors", "save-status", "no-match",
  "engine-error", "unknown-lines", "main",
].map((id) => [id, new Node(id)]));
ids.settings.textContent = JSON.stringify(settings);
const layout = ids["settings-sections"];
ids["save-errors"].hidden = true;
globalThis.Node = Node;
globalThis.ResizeObserver = class { observe() {} };
// The confirmation of a save (confirm_dialog.js): each question lands in
// `asked`, and the person confirms it.
const asked = [];
globalThis.confirmAction = async (question) => { asked.push(question); return true; };
// The listeners of leave_guard.js on the window and the document.
globalThis.addEventListener = () => {};
globalThis.removeEventListener = () => {};
globalThis.document = {
  addEventListener: () => {},
  getElementById: (id) => ids[id],
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => { const item = new Node("text"); item.textContent = text; return item; },
};
// A string child stands for the text node that a real append makes of it.
const text = (entry) =>
  typeof entry === "string" ? entry : entry.textContent + entry.children.map(text).join("");
const scriptText = process.argv.slice(1).map((file) => fs.readFileSync(file, "utf8")).join("\n");
"""


def _run(body: str, page: str = "{}") -> None:
    """Run ``body`` in node after :data:`_DOM`, with ``page`` over the page
    data, and fail on a failed assert."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is needed to run the Settings script")
    harness = _DOM.replace("__PAGE__", page) + body
    result = subprocess.run(
        [
            node,
            "-e",
            harness,
            str(SETTINGS_SCRIPT.with_name("dom.js")),
            str(SETTINGS_SCRIPT.with_name("service_answer.js")),
            str(SETTINGS_SCRIPT.with_name("passkey.js")),
            str(SETTINGS_SCRIPT.with_name("recent_login.js")),
            str(SETTINGS_SCRIPT.with_name("leave_guard.js")),
            str(SETTINGS_SCRIPT.with_name("save_flow.js")),
            str(SETTINGS_SCRIPT),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_inactive_edit_stays_visible_and_pending_after_save():
    _run(r"""
let resolveSave;
let sent;
globalThis.fetch = (url, request) => {
  if (url === "/settings/check") return Promise.resolve({ ok: true, json: async () => ({ uncertified: [], key_changes: {}, deletions: [] }) });
  sent = JSON.parse(request.body);
  return new Promise((resolve) => { resolveSave = resolve; });
};
eval(scriptText + `
(async () => {
  assert.strictEqual(document.getElementById("save-bar").hidden, true);
  change(rowOf("credentials.anthropic.api_key"), "private-key");
  change(rowOf("tiers.base.vendor"), "openai");
  assert.strictEqual(document.getElementById("save-bar").hidden, false);
  const item = document.getElementById("changes-list").children.find(
    (entry) => entry["data-key"] === "credentials.anthropic.api_key");
  assert(item);
  assert(text(item).includes("stays pending"));
  assert(!text(item).includes("private-key"));
  const pendingSave = save();
  while (!sent) await new Promise((resolve) => setImmediate(resolve));
  assert.strictEqual(asked.length, 1);
  assert.strictEqual(layout.inert, true);
  assert.strictEqual(document.getElementById("unknown-lines").inert, true);
  assert.strictEqual(document.getElementById("save-changes").disabled, true);
  assert.deepStrictEqual(sent.changes, { "tiers.base.vendor": "openai" });
  assert.deepStrictEqual(sent.confirmed_deletions, []);
  resolveSave({ ok: true, json: async () => ({ settings: {
    ...${JSON.stringify(settings)}, revision: 2, rows: ${JSON.stringify(rows)}.map((row) =>
      row.key === "tiers.base.vendor" ? { ...row, value: "openai" } : row),
  } }) });
  await pendingSave;
  assert.strictEqual(layout.inert, false);
  assert.strictEqual(changes.has("tiers.base.vendor"), false);
  assert.strictEqual(changes.get("credentials.anthropic.api_key"), "private-key");
  assert.strictEqual(document.getElementById("save-bar").hidden, false);
  assert.strictEqual(document.getElementById("save-changes").disabled, true);
  assert.strictEqual(document.getElementById("discard-changes").disabled, false);
  discard();
  assert.strictEqual(document.getElementById("save-bar").hidden, true);
})().catch((error) => { console.error(error); process.exitCode = 1; });
`);
""")


def test_a_refused_save_shows_the_page_words_for_a_message_of_another_shape():
    """A refused save lists each error of the answer through
    ``refusalMessage``: an ``errors`` value that is not a list gives the
    refusal's own message, and an error whose message is not a string gives
    the page's own words."""
    _run(r"""
let answer;
globalThis.fetch = async () => answer;
eval(scriptText + `
(async () => {
  const shown = () => text(document.getElementById("save-errors"));
  answer = { ok: false, status: 400, json: async () => ({ errors: "bad", message: "The save is refused." }) };
  change(rowOf("tiers.base.vendor"), "openai");
  await save();
  assert(shown().includes("The save is refused."), shown());
  answer = { ok: false, status: 400, json: async () => ({ errors: [{ message: 5 }] }) };
  change(rowOf("tiers.base.vendor"), "anthropic");
  change(rowOf("tiers.base.vendor"), "openai");
  await save();
  assert(shown().includes("A setting is not valid."), shown());
  assert(!shown().includes("5"), shown());
})().catch((error) => { console.error(error); process.exitCode = 1; });
`);
""")


def test_the_confirmation_states_each_change_and_only_the_checked_effects():
    """The confirmation lists each change as its old and its new value, and a
    key only as saved, replaced or deleted. It states an effect only where the
    answer of the check names it: "uncertified" beside its change, and a box
    to tick for each key that the save deletes. The save names those keys."""
    _run(r"""
const sent = [];
let checked;
globalThis.fetch = async (url, request) => {
  sent.push([url, JSON.parse(request.body)]);
  return url === "/settings/check"
    ? { ok: true, json: async () => checked }
    : { ok: false, status: 409, json: async () => ({ message: "Reload the page." }) };
};
eval(scriptText + `
(async () => {
  const key = rowOf("credentials.anthropic.api_key");
  assert.strictEqual(changeText(key, "k", "set"), "Anthropic API key: saved");
  assert.strictEqual(changeText(key, "k", "replaced"), "Anthropic API key: replaced");
  assert.strictEqual(changeText(key, null, "removed"), "Anthropic API key: deleted");
  assert.strictEqual(changeText(key, "k", "toString"), null);
  assert.strictEqual(changeText(key, null, undefined), null);
  assert(!changeText(key, "a-typed-key", "set").includes("a-typed-key"));

  checked = { uncertified: ["tiers.base.vendor"], uncertified_note: "A change can make runs uncertified.", key_changes: {}, deletions: [
    { variable: "KATRA_ANTHROPIC_API_KEY_FILE", label: "Anthropic API key",
      words: "No tier and no override uses Anthropic after this save, so the save deletes the saved Anthropic API key." }] };
  change(rowOf("tiers.base.vendor"), "openai");
  await save();
  const [deleting] = asked;
  const listed = text(deleting.details[0]);
  assert(listed.includes("Base tier vendor: Anthropic → OpenAI"), listed);
  assert(listed.includes("A change can make runs uncertified."), listed);
  assert(text(deleting.details[1]).includes("No tier and no override uses Anthropic after this save"));
  assert.deepStrictEqual(deleting.checks, ["Delete the saved Anthropic API key"]);
  assert.strictEqual(deleting.action, "Save and delete");
  assert.strictEqual(deleting.danger, true);
  assert.deepStrictEqual(sent.map(([url]) => url), ["/settings/check", "/settings"]);
  assert.strictEqual(sent[0][1].confirmed_deletions, undefined);
  assert.deepStrictEqual(sent[1][1].confirmed_deletions, ["KATRA_ANTHROPIC_API_KEY_FILE"]);
  assert.deepStrictEqual(sent[1][1].changes, sent[0][1].changes);

  checked = { uncertified: [], key_changes: {}, deletions: [] };
  await save();
  const plain = asked[1];
  assert(!text(plain.details[0]).includes("uncertified"));
  assert.strictEqual(plain.details.length, 1);
  assert.deepStrictEqual(plain.checks, []);
  assert.strictEqual(plain.final, "");
  assert.strictEqual(plain.action, "Save");
  assert.strictEqual(plain.danger, false);
})().catch((error) => { console.error(error); process.exitCode = 1; });
`);
""")


def test_a_vendor_choice_shows_the_display_name_and_the_search_reads_both_names():
    """A vendor choice shows each display name and sends the registry name, a
    value with no label shows as it is, and the search text of a vendor row
    holds the display name and the registry name."""
    _run(r"""
eval(scriptText + `
const row = rowOf("tiers.base.vendor");
const options = choiceControl(row).children.map((option) => [option.value, text(option)]);
assert.deepStrictEqual(options, [["anthropic", "Anthropic"], ["openai", "OpenAI"]]);
assert.strictEqual(shownText(row, "openai"), "OpenAI");
assert.strictEqual(shownText(row, "constructor"), "constructor");
const words = searchText(rowOf("credentials.anthropic.api_key"));
assert(words.includes("anthropic api key") && words.includes("credentials.anthropic."), words);
`);
""")


def test_the_reset_lists_what_it_clears_and_sends_only_the_typed_words():
    """Where no loaded key matches the stored key ID, the banner lists what the
    reset clears, and its button sends the reset only after the typed words."""
    _run(
        r"""
const sent = [];
globalThis.fetch = (url, init) => {
  sent.push([url, init.method, JSON.parse(init.body)]);
  return new Promise(() => {});
};
const find = (node, tag) =>
  node.tag === tag ? node : node.children.map((child) => typeof child === "string" ? null : find(child, tag)).find(Boolean);
eval(scriptText + `
const banner = document.getElementById("engine-error");
assert.strictEqual(banner.hidden, false);
assert(text(banner).includes("Anthropic API key"));
const input = find(banner, "input");
const secretsButton = find(banner, "button");
assert.strictEqual(secretsButton.disabled, true);
input.value = "reset";
input.listeners.input();
assert.strictEqual(secretsButton.disabled, true);
input.value = "reset the secrets";
input.listeners.input();
assert.strictEqual(secretsButton.disabled, false);
secretsButton.listeners.click();
assert.deepStrictEqual(sent, [["/settings/secrets", "DELETE", { confirm: "reset the secrets" }]]);
`);
""",
        page='{ reset: ["Anthropic API key", "Each client secret of an identity source"] }',
    )


def test_the_script_spells_no_tier_key():
    """The server states each thinking row's tier, the keys of its tier's
    vendor and model rows, the keys of the tier vendor rows and the key of
    each tier's row on each line of a grid, so the script
    parses no ``sampling.`` or ``tiers.`` key and spells no ``tiers.`` key."""
    script = SETTINGS_SCRIPT.read_text()

    assert "sampling\\." not in script
    assert "tiers\\." not in script
    assert "`tiers.${" not in script


def test_a_number_error_names_each_shape_of_a_range():
    """A range has an inclusive floor, an exclusive floor or neither, and a
    ceiling or none. An empty field of a row that can be unset is a reset."""
    _run(r"""
eval(scriptText + `
const error = (bounds, value) => numberError({ numeric: "decimal", min: null, above: null, max: null, ...bounds }, value);
assert.strictEqual(error({ min: 0, max: 2 }, "3"), "Enter a number from 0 to 2.");
assert.strictEqual(error({ above: 0, max: 1 }, "0"), "Enter a number over 0 and up to 1.");
assert.strictEqual(error({ above: 0 }, "0"), "Enter a number over 0.");
assert.strictEqual(error({ min: 1 }, "0"), "Enter a number of 1 or more.");
assert.strictEqual(error({ max: 5 }, "6"), "Enter a number of 5 or less.");
assert.strictEqual(error({}, "-7"), null);
assert.strictEqual(error({}, ""), "Enter a number.");
assert.strictEqual(error({ unset: "None" }, ""), null);
`);
""")


#: The page data of a save-error test: two rows that the tier grid draws, and
#: a review-independence row that no part draws.
_TWO_ROWS = """{ rows: [
  { key: "tiers.base.vendor", anchor: "setting-tiers-base-vendor", section: "models", part: "tiers", label: "Base tier vendor", value: "anthropic",
    shipped: "anthropic", source: "page", mark: "changes", options: ["anthropic", "openai"],
    labels: { anthropic: "Anthropic", openai: "OpenAI" } },
  { key: "tiers.base.model", anchor: "setting-tiers-base-model", section: "models", part: "tiers", label: "Base tier model", value: "claude-opus-5",
    shipped: null, source: "page", mark: "changes" },
  { key: "tiers.review_independence", anchor: "setting-tiers-review_independence", section: "models", part: "nodes", label: "Review independence",
    value: "shared", source: "file", mark: "changes", options: ["shared", "distinct_model"] },
] }"""


def _refused_save(errors: str, checks: str) -> None:
    """Run a save that the app refuses with ``errors``, then ``checks``."""
    _run(
        r"""
globalThis.fetch = async () => ({ ok: false, status: 422, json: async () => ({ errors: __ERRORS__ }) });
eval(scriptText + `
(async () => {
  const shown = () => text(document.getElementById("save-errors"));
  change(rowOf("tiers.base.vendor"), "openai");
  await save();
  __CHECKS__
})().catch((error) => { console.error(error); process.exitCode = 1; });
`);
""".replace("__ERRORS__", errors).replace("__CHECKS__", checks),
        _TWO_ROWS,
    )


def test_the_page_has_words_for_each_key_change():
    """``keyWords`` holds one entry for each ``HiddenChange`` of the save."""
    from typing import get_args

    from webapp.settings_save import HiddenChange

    changes = sorted(get_args(HiddenChange))
    _run(
        "eval(scriptText + `assert.deepStrictEqual(Object.keys(keyWords).sort(), "
        + f"{changes!r}".replace("'", '"')
        + ");`);"
    )


def test_the_page_has_words_for_each_shared_side():
    """``sharedWords`` holds one entry for each ``SharedSide`` of the loader."""
    from typing import get_args

    from katra.model_tiers import SharedSide

    sides = sorted(get_args(SharedSide))
    _run(
        "eval(scriptText + `assert.deepStrictEqual(Object.keys(sharedWords).sort(), "
        + f"{sides!r}".replace("'", '"')
        + ");`);"
    )


def test_one_line_for_each_framework_whatever_its_nodes_share():
    """A framework whose two analysis nodes share different sides with its
    critic still gets one line, with the words of each side. A side that the
    page does not know gets general words and never the loader's message,
    which starts with a server path."""
    _run(r"""
eval(scriptText + `
const lines = breachLines([
  { framework: "stride", analysis: "analyze/stride", critic: "critic/stride", shared: "source_vendor" },
  { framework: "stride", analysis: "analyze/stride/spoofing", critic: "critic/stride", shared: "unknown_source_vendor" },
  { framework: "asvs", analysis: "analyze/asvs", critic: "critic/asvs", shared: "model" },
]);
assert.deepStrictEqual(lines, [
  "analyze/stride and critic/stride run models from one source vendor. analyze/stride/spoofing and critic/stride may share a source vendor: the source vendor of one model is not known. Give critic/stride an override, or set review independence to shared.",
  "analyze/asvs and critic/asvs run on one model. Give critic/asvs an override, or set review independence to shared.",
]);
for (const side of ["a new side", "toString", "__proto__"]) {
  assert.deepStrictEqual(
    rowLines({ message: "/srv/config/model_tiers.toml: (root): the loader's words", breaches: [{ framework: "asvs", analysis: "analyze/asvs", critic: "critic/asvs", shared: side }] }),
    ["analyze/asvs and critic/asvs are not independent. Give critic/asvs an override, or set review independence to shared."],
  );
}
`);
""")


def test_the_box_counts_the_rows_and_links_to_the_first():
    _refused_save(
        '[{ key: "tiers.base.model", message: "The model refuses it." },'
        ' { key: "tiers.base.vendor", message: "The vendor refuses it." }]',
        r"""assert.strictEqual(shown(), "The settings were not saved.Fix 2 rows. The first: Base tier vendor.");
  const link = document.getElementById("save-errors").children[1].children[1];
  assert.strictEqual(link.href, "#setting-tiers-base-vendor");""",
    )


def test_a_refusal_with_no_drawn_row_shows_in_full():
    """A refusal that names no row, or a row that the draw did not show,
    shows its whole message in the box beside the count of the rows."""
    _refused_save(
        '[{ key: "tiers.base.model", message: "The model refuses it." },'
        ' { key: null, message: "The store refuses it." },'
        ' { key: "tiers.review_independence", message: "The loader refuses it." }]',
        r"""const said = shown();
  assert(said.includes("Fix 1 row: Base tier model."), said);
  assert(said.includes("The store refuses it."), said);
  assert(said.includes("The loader refuses it."), said);
  assert(!said.includes("The model refuses it."), said);""",
    )
