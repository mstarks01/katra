"""Offline checks of the Accounts script: the class of a key's expiry, the
rows that show API Keys, and the list of open Invitations."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "webapp/static"

#: A stand-in for the DOM that the Accounts script reads, and a ``fetch`` that
#: answers ``/accounts/list`` with ``listed``.
_HARNESS = r"""
const fs = require("fs");
const assert = require("assert");
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.textContent = ""; this.className = "";
    this.value = ""; this.hidden = false; this.disabled = false; this.listeners = {};
  }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, listener) { this.listeners[name] = listener; }
}
const ids = {};
// The listeners of leave_guard.js on the window and the document.
globalThis.addEventListener = () => {};
globalThis.removeEventListener = () => {};
globalThis.document = {
  addEventListener: () => {},
  getElementById: (id) => (ids[id] ??= new Node(id)),
  createElement: (tag) => new Node(tag),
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
globalThis.fetch = async () => ({ ok: true, json: async () => listed });
const spans = (node) => [
  ...(node.tag === "span" ? [node] : []),
  ...node.children.filter((child) => typeof child === "object").flatMap(spans),
];
eval(process.argv.slice(1).map((file) => fs.readFileSync(file, "utf8")).join("\n"));
"""


def _run(body: str) -> None:
    """Run the Accounts script in node over :data:`_HARNESS`, then ``body``."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is needed to run the Accounts script")
    result = subprocess.run(
        [
            node,
            "-e",
            _HARNESS + body,
            str(STATIC / "service_answer.js"),
            str(STATIC / "passkey.js"),
            str(STATIC / "recent_login.js"),
            str(STATIC / "leave_guard.js"),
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
  assert.deepStrictEqual(spans(person.children[4]), []);
  const marked = Object.fromEntries(
    spans(bot.children[4]).filter((span) => span.textContent.startsWith("expire"))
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
  assert.deepStrictEqual([note.tag, note.textContent], ["strong", "<img src=x>"]);
  assert.strictEqual(role.textContent, "member");
  assert.strictEqual(maker.textContent, "made by <b>Ada</b>");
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
