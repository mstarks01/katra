"""Offline checks of the script of the Accounts and Teams page: the class of a
key's expiry, the rows that show API Keys, the Teams of each account, the list
of open Invitations, and the tabs."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "webapp/static"

#: A stand-in for the DOM that the script reads, a ``fetch`` that answers
#: ``/accounts/list`` with ``listed`` and ``/teams/list`` with ``teamed``, and
#: a location that holds the query ``search``.
_HARNESS = r"""
const fs = require("fs");
const assert = require("assert");
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.textContent = ""; this.className = "";
    this.value = ""; this.defaultValue = ""; this.hidden = false; this.disabled = false;
    this.listeners = {}; this.dataset = {}; this.tabIndex = 0;
  }
  focus() { globalThis.focused = this.tag; }
  querySelectorAll() { return []; }
  // A string child stands for the text node that a real append makes of it.
  append(...children) {
    for (const child of children) {
      if (typeof child === "string") this.textContent += child;
      else this.children.push(child);
    }
  }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, listener) { this.listeners[name] = listener; }
}
const ids = {};
// The listeners of leave_guard.js on the window and the document.
globalThis.addEventListener = () => {};
globalThis.removeEventListener = () => {};
globalThis.HTMLSelectElement = class {};
globalThis.location = { href: `https://katra.test/accounts${search}`, search };
globalThis.history = {
  state: null,
  replaceState: (state, title, url) => { location.search = new URL(url).search; },
};
globalThis.document = {
  addEventListener: () => {},
  getElementById: (id) => (ids[id] ??= new Node(id)),
  createElement: (tag) => new Node(tag),
  body: {dataset: {brand: "Katra"}},
};
const day = (offset) => new Date(Date.now() + offset * 86400000).toISOString();
const key = (id, owner_id, expired, expiring) => ({
  id, owner_id, label: `katra_api_...${id}`, created_at: day(-30),
  expires_at: day(expired ? -1 : 3), last_used_at: null, expired, expiring,
});
const listed = {
  accounts: [
    { owner_id: "person", name: "Ada", web_login: true, role: "administrator", disabled: false },
    { owner_id: "bot", name: "build bot", web_login: false, role: "member", disabled: false },
  ],
  keys: [key("old", "bot", true, false), key("soon", "bot", false, true)],
  invitations: [
    { id: "a".repeat(64), role: "member", note: "<img src=x>", made_by: "<b>Ada</b>",
      expires_at: day(7) },
  ],
  key_days: [30, 90, 365], default_key_days: 90, max_keys: 2, warning_days: 14,
};
const teamed = {
  teams: [
    { id: "t1", name: "AppSec", members: ["person"], frameworks: [{ name: "asvs", display_name: "OWASP ASVS" }] },
    { id: "t2", name: "<b>Ops</b>", members: ["person", "bot"], frameworks: [] },
  ],
};
globalThis.fetch = async (url) => ({
  ok: true, json: async () => (url === "/teams/list" ? teamed : listed),
});
const spans = (node) => [
  ...(node.tag === "span" ? [node] : []),
  ...node.children.filter((child) => typeof child === "object").flatMap(spans),
];
eval(process.argv.slice(1).map((file) => fs.readFileSync(file, "utf8")).join("\n"));
"""


def _run(body: str, search: str = "") -> None:
    """Run the script in node over :data:`_HARNESS`, at the query ``search``,
    then ``body``."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is needed to run the script of the Accounts and Teams page")
    result = subprocess.run(
        [
            node,
            "-e",
            f"const search = {json.dumps(search)};" + _HARNESS + body,
            str(STATIC / "dom.js"),
            str(STATIC / "service_answer.js"),
            str(STATIC / "passkey.js"),
            str(STATIC / "recent_login.js"),
            str(STATIC / "leave_guard.js"),
            str(STATIC / "save_flow.js"),
            str(STATIC / "accounts.js"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_an_expired_key_is_marked_expired_and_not_expiring():
    _run(r"""
setImmediate(() => {
  const [person, bot] = ids["accounts-list"].children;
  assert.deepStrictEqual(spans(person.children[5]), []);
  const marked = Object.fromEntries(
    spans(bot.children[5]).filter((span) => span.textContent.startsWith("expire"))
      .map((span) => [span.textContent.split(" ")[0], span.className]));
  assert.deepStrictEqual(marked, { expired: "expired", expires: "expiring" });
  assert.deepStrictEqual(
    [person.children[1].textContent, bot.children[1].textContent],
    ["Person", "Machine Account"]);
});
""")


def test_an_invitation_shows_its_note_as_text_and_its_role():
    _run(r"""
setImmediate(() => {
  const [line] = ids["invitations"].children;
  const [note, role, maker] = line.children;
  const [strong] = note.children;
  assert.deepStrictEqual([strong.tag, strong.textContent], ["strong", "<img src=x>"]);
  assert.strictEqual(role.textContent, "member");
  assert.strictEqual(maker.textContent, "<b>Ada</b>");
  const [person] = ids["accounts-list"].children;
  assert.strictEqual(person.children[0].children[0].href, "/accounts/person");
});
""")


def test_the_kind_filter_shows_the_accounts_of_one_kind():
    """The filter of the Accounts list (#2426 D3): All, People and Machine
    Accounts, each with its count."""
    _run(r"""
setImmediate(() => {
  const names = () => ids["accounts-list"].children
    .map((row) => row.children[0].children[0].textContent);
  assert.deepStrictEqual(names(), ["Ada", "build bot"]);
  assert.deepStrictEqual(
    ["all", "person", "machine"].map((kind) => ids[`filter-${kind}`].textContent),
    ["All (2)", "People (1)", "Machine Accounts (1)"]);
  ids["filter-machine"].listeners.click();
  assert.deepStrictEqual(names(), ["build bot"]);
  assert.strictEqual(ids["filter-machine"]["aria-pressed"], "true");
  assert.strictEqual(ids["filter-all"]["aria-pressed"], "false");
  ids["filter-person"].listeners.click();
  assert.deepStrictEqual(names(), ["Ada"]);
});
""")


def test_the_accounts_list_names_the_teams_of_each_account():
    _run(r"""
setImmediate(() => {
  const teams = ids["accounts-list"].children.map((row) => row.children[3].textContent);
  assert.deepStrictEqual(teams, ["AppSec, <b>Ops</b>", "<b>Ops</b>"]);
  const [appsec, ops] = ids["teams"].children;
  // Each Team: its head with the title (the name and "Edit"), its refusal box, and its facts.
  const facts = (team) => team.children[2].children;
  const [link] = facts(appsec)[3].children;
  assert.deepStrictEqual([link.tag, link.textContent, link.href],
    ["a", "OWASP ASVS", "/frameworks#framework-asvs"]);
  assert.strictEqual(facts(ops)[3].children[0].textContent, "No restriction names this Team.");
  const [name] = ops.children[0].children[0].children;
  assert.deepStrictEqual([name.tag, name.textContent], ["h2", "<b>Ops</b>"]);
  assert.deepStrictEqual(
    [facts(ops)[0].textContent, facts(ops)[1].children[0].textContent],
    ["Members (2)", "Ada, build bot (Machine Account)"]);
});
""")


def test_each_tab_shows_its_count():
    _run(r"""
setImmediate(() => {
  assert.deepStrictEqual(
    ["accounts", "teams", "invitations"].map((tab) => ids[`tab-${tab}`].textContent),
    ["Accounts (2)", "Teams (2)", "Invitations (1)"]);
});
""")


@pytest.mark.parametrize(
    ("search", "shown"),
    [("", "accounts"), ("?tab=teams", "teams"), ("?tab=other", "accounts")],
)
def test_the_query_selects_the_tab(search, shown):
    """The query ``tab`` selects a tab; a name of no tab selects the first."""
    _run(
        rf"""
const tabs = ["accounts", "teams", "invitations"];
assert.deepStrictEqual(tabs.filter((tab) => !ids[`panel-${{tab}}`].hidden), ["{shown}"]);
assert.deepStrictEqual(
  tabs.map((tab) => [ids[`tab-${{tab}}`]["aria-selected"], ids[`tab-${{tab}}`].tabIndex]),
  tabs.map((tab) => (tab === "{shown}" ? ["true", 0] : ["false", -1])));
""",
        search,
    )


def test_the_keys_move_between_the_tabs_and_the_url_keeps_the_tab():
    """The ARIA tabs pattern: an arrow moves to the next or the previous tab,
    round the ends, and Home and End to the first and the last. The query
    names each tab but the first."""
    _run(r"""
const press = (tab, key) => ids[`tab-${tab}`].listeners.keydown(
  { key, preventDefault: () => {} });
const selected = () => ["accounts", "teams", "invitations"]
  .find((tab) => ids[`tab-${tab}`]["aria-selected"] === "true");
press("accounts", "ArrowRight");
assert.deepStrictEqual([selected(), focused, location.search], ["teams", "tab-teams", "?tab=teams"]);
press("teams", "End");
assert.deepStrictEqual([selected(), location.search], ["invitations", "?tab=invitations"]);
press("invitations", "ArrowRight");
assert.deepStrictEqual([selected(), location.search], ["accounts", ""]);
press("accounts", "ArrowLeft");
assert.strictEqual(selected(), "invitations");
press("invitations", "Home");
assert.strictEqual(selected(), "accounts");
press("accounts", "Tab");
assert.strictEqual(selected(), "accounts");
ids["tab-teams"].listeners.click();
assert.strictEqual(selected(), "teams");
""")
