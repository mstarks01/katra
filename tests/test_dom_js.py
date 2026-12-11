"""Offline checks of ``webapp/static/dom.js``, the DOM helpers of each page,
over a stand-in DOM in node."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

DOM_SCRIPT = Path(__file__).resolve().parents[1] / "webapp/static/dom.js"

#: A stand-in for the DOM. Each node records its attributes, its properties,
#: its children and its listeners, and refuses markup.
_HARNESS = r"""
const fs = require("fs");
const assert = require("assert");
class Node {
  constructor(tag, namespace = null) {
    this.tag = tag; this.namespace = namespace; this.attributes = {}; this.children = [];
    this.listeners = {}; this.hidden = false; this.textContent = "";
  }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(name, listener) { this.listeners[name] = listener; }
  append(...children) { this.children.push(...children); }
  set innerHTML(value) { throw new Error("markup"); }
}
const ids = {};
globalThis.document = {
  getElementById: (id) => (ids[id] ??= new Node("div")),
  createElement: (tag) => new Node(tag),
  createElementNS: (namespace, tag) => new Node(tag, namespace),
};
// The checks run in the scope of the script, beside its top-level names.
eval(fs.readFileSync(process.argv[1], "utf8") + process.argv[2]);
"""


def _run(body: str) -> None:
    """Run ``body`` in node after :data:`_HARNESS`, and fail on a failed
    assert."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is needed to run dom.js")
    result = subprocess.run(
        [node, "-e", _HARNESS, str(DOM_SCRIPT), body],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_null_undefined_and_false_add_nothing():
    _run(r"""
const node = h("div", { title: null, lang: undefined, "aria-busy": false, hidden: true, tabindex: 0 },
  null, undefined, false, 0, "", ["a", [false, "b"]]);
assert.deepStrictEqual(node.attributes, { hidden: "", tabindex: 0 });
assert.deepStrictEqual(node.children, [0, "", "a", "b"]);
""")


def test_a_string_child_is_text_and_never_markup():
    _run(r"""
const node = h("p", {}, "<img src=x onerror=alert(1)>");
assert.deepStrictEqual(node.children, ["<img src=x onerror=alert(1)>"]);
""")


def test_class_value_checked_and_disabled_set_properties_after_the_children():
    _run(r"""
const seen = [];
document.createElement = (tag) => {
  const made = new Node(tag);
  if (tag === "select") {
    Object.defineProperty(made, "value", { set(value) { seen.push([value, made.children.length]); } });
  }
  return made;
};
h("select", { value: "b" }, h("option", {}, "A"), h("option", {}, "B"));
assert.deepStrictEqual(seen, [["b", 2]]);
const box = h("input", { class: "pick", type: "checkbox", checked: true, disabled: true });
assert.deepStrictEqual([box.className, box.checked, box.disabled], ["pick", true, true]);
assert.deepStrictEqual(box.attributes, { type: "checkbox" });
""")


def test_on_adds_a_listener_for_each_event():
    _run(r"""
const click = () => {};
const input = () => {};
const node = h("input", { on: { click, input } });
assert.deepStrictEqual(node.listeners, { click, input });
assert.deepStrictEqual(node.attributes, {});
""")


def test_svg_sets_every_key_as_an_attribute_in_the_svg_namespace():
    _run(r"""
const node = svg("rect", { class: "box", width: 4, rx: null, hidden: false }, null, svg("title", {}, "A box"));
assert.strictEqual(node.namespace, "http://www.w3.org/2000/svg");
assert.deepStrictEqual(node.attributes, { class: "box", width: 4 });
assert.strictEqual(node.className, undefined);
assert.deepStrictEqual(node.children[0].children, ["A box"]);
""")


def test_button_is_a_button_with_its_text_class_and_action():
    _run(r"""
const act = () => {};
const plain = button("Save", act);
assert.deepStrictEqual([plain.tag, plain.attributes.type, plain.children, plain.listeners.click],
  ["button", "button", ["Save"], act]);
assert.strictEqual(plain.className, undefined);
assert.strictEqual(button("Delete", act, "danger").className, "danger");
""")


def test_show_hides_an_empty_box_and_show_table_hides_one_of_two():
    _run(r"""
show("problem", "The account was not saved.");
assert.deepStrictEqual([el("problem").textContent, el("problem").hidden], ["The account was not saved.", false]);
show("problem", "");
assert.strictEqual(el("problem").hidden, true);
showTable("list", "empty", 0);
assert.deepStrictEqual([el("list").hidden, el("empty").hidden], [true, false]);
showTable("list", "empty", 3);
assert.deepStrictEqual([el("list").hidden, el("empty").hidden], [false, true]);
""")
