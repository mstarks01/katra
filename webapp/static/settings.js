// The Settings page: one table of each Deployment Setting, with its value and
// the source of the value, and a panel of the unsaved changes. `SETTINGS`
// comes from webapp/settings_view.py, and a save posts to /settings
// (webapp/settings_save.py). Each value lands as text, never as markup. A key
// field only writes: the page never gets a key, and puts a typed key in no
// attribute.

let SETTINGS = JSON.parse(document.getElementById("settings").textContent);

// Each unsaved change: a Deployment Setting key to its new value, or null for
// a reset. `removals` holds the stored rows that this version does not read.
const changes = new Map();
const removals = new Set();
const invalidNumbers = new Map();
let saving = false;

function h(tag, attrs = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, value);
  for (const child of children.flat()) {
    if (child == null) continue;
    element.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return element;
}

const hint = (...text) => h("small", { class: "hint" }, ...text);
const rowOf = (key) => SETTINGS.rows.find((row) => row.key === key);
const editable = (row) => row.mark === "changes" && row.source !== "process" && !row.secret;

// The value that a row shows: the unsaved change where one exists.
function pending(row) {
  if (!changes.has(row.key)) return row.value;
  const value = changes.get(row.key);
  return value === null ? row.shipped : value;
}

// The vendors that a tier row chooses, with the unsaved changes applied, and
// the vendors that the model tier file's overrides select. The page cannot
// change an override.
const chosenVendors = () =>
  new Set([...SETTINGS.vendor_rows.map(rowOf).filter(Boolean).map(pending).filter(Boolean), ...SETTINGS.override_vendors]);

// The credential mode of a vendor: its only one, else the chosen one.
function chosenMode(vendor) {
  const modes = SETTINGS.modes[vendor];
  return modes.length === 1 ? modes[0] : pending(rowOf(`credentials.${vendor}.mode`));
}

// The keys of the store rows that the selected stores read. Only the process
// environment sets a store setting, so the server decides them once
// (`store_shown` in webapp/settings_view.py).
let storeShown = new Set();

// A store row shows where the selected stores read it. A vendor row shows where
// a tier names the vendor and its mode reads the row.
const visible = (row) =>
  (!row.store || storeShown.has(row.key)) &&
  (!row.vendor || (chosenVendors().has(row.vendor) && (!row.modes || row.modes.includes(chosenMode(row.vendor)))));

// Each stored key that a save deletes, because no tier names
// its vendor after the changes. The server reads the same rule in
// `_unused_keys` (webapp/settings_save.py), and a test in
// tests/test_browser.py checks the two against each other.
const deletedKeys = () =>
  SETTINGS.rows.filter((row) => row.secret && row.key_saved && row.source === "page" && row.vendor && !chosenVendors().has(row.vendor));

// The vendor whose models a tier's model row suggests: the vendor that the
// unsaved changes choose for the tier. The server puts the vendor row's key
// on the model row.
function suggests(row) {
  const vendor = row.vendor_key && rowOf(row.vendor_key);
  return vendor ? pending(vendor) : null;
}

// The row that read_image runs on suggests only the models that read images;
// the server's `model_gate.image_models` decides each one.
const imageRow = (row) => row.key === SETTINGS.image_row;
const listId = (row) => `${imageRow(row) ? "image-models" : "models"}-${suggests(row)}`;
function suggested(row, vendor) {
  const lists = imageRow(row) ? SETTINGS.image_models : SETTINGS.models;
  return Object.hasOwn(lists, vendor) ? lists[vendor] : [];
}

function change(row, value) {
  // A removal where this page saved no row removes nothing.
  const unchanged = value === null ? row.source !== "page" : value === (row.value ?? "");
  if (unchanged) changes.delete(row.key);
  else changes.set(row.key, value);
  document.getElementById("save-errors").hidden = true;
  panel();
}

function textControl(row) {
  const placeholder = row.example ? `e.g. ${row.example}` : "Not set";
  const attrs = {
    type: "text", "aria-label": row.label, value: pending(row) ?? "", placeholder,
    maxlength: String(SETTINGS.value_chars),
  };
  if (suggests(row)) attrs.list = listId(row);
  const input = h("input", attrs);
  input.addEventListener("input", () => change(row, input.value));
  // A model decides what its tier's thinking row offers, so a finished edit
  // draws the table again.
  if (suggests(row)) input.addEventListener("change", () => fill(currentFilter()));
  return input;
}

// The server states each bound, and the save refuses a value outside it.
// A row has an inclusive floor (min), an exclusive floor (above) or neither.
function rangeError(row, number) {
  const low = row.min ?? -Infinity;
  const high = row.max ?? Infinity;
  const aboveFloor = row.above == null || number > row.above;
  if (number >= low && number <= high && aboveFloor) return null;
  if (row.above != null) {
    return `Enter a number over ${row.above.toLocaleString()} and up to ${row.max.toLocaleString()}.`;
  }
  if (row.min == null) return `Enter a number of ${row.max.toLocaleString()} or less.`;
  return `Enter a number from ${row.min.toLocaleString()} to ${row.max.toLocaleString()}.`;
}

function numberError(row, value) {
  if (row.numeric === "integer") {
    return /^-?\d+$/.test(value) && Number.isSafeInteger(Number(value))
      ? rangeError(row, Number(value)) : "Enter a whole number.";
  }
  return value !== "" && Number.isFinite(Number(value))
    ? rangeError(row, Number(value)) : "Enter a number.";
}

function markNumber(row, input, note) {
  const error = numberError(row, input.value);
  if (error) invalidNumbers.set(row.key, error);
  else invalidNumbers.delete(row.key);
  input.setAttribute("aria-invalid", String(Boolean(error)));
  note.textContent = error || "";
  note.hidden = !error;
  return error;
}

function numberControl(row) {
  const attrs = {
    type: "number", "aria-label": row.label, value: pending(row) ?? "",
    inputmode: row.numeric === "integer" ? "numeric" : "decimal",
    step: row.numeric === "integer" ? "1" : "any",
  };
  if (row.min != null) attrs.min = String(row.min);
  if (row.max != null) attrs.max = String(row.max);
  if (row.example) attrs.placeholder = `e.g. ${row.example}`;
  const input = h("input", attrs);
  const note = h("small", { class: "field-error", id: `error-${row.key.replaceAll(".", "-")}` });
  note.hidden = true;
  input.setAttribute("aria-describedby", note.id);
  input.addEventListener("input", () => {
    change(row, input.value);
    if (invalidNumbers.has(row.key)) markNumber(row, input, note);
  });
  input.addEventListener("blur", () => markNumber(row, input, note));
  if (invalidNumbers.has(row.key)) markNumber(row, input, note);
  return h("div", {}, input, note);
}

function choiceControl(row) {
  const now = pending(row);
  const options = row.options.includes(now) || now == null ? row.options : [now, ...row.options];
  const select = h("select", { "aria-label": row.label });
  if (row.unset) {
    const attrs = { value: "" };
    if (now == null) attrs.selected = "";
    select.append(h("option", attrs, row.unset));
  } else if (now == null) {
    select.append(h("option", { value: "", disabled: "", selected: "" }, "Not set"));
  }
  for (const option of options) {
    const attrs = { value: option };
    if (option === now) attrs.selected = "";
    select.append(h("option", attrs, option));
  }
  select.addEventListener("change", () => {
    change(row, row.unset && select.value === "" ? null : select.value);
    fill(currentFilter());
  });
  return select;
}

// The vendor and the model of the tier whose thinking row this is, with the
// unsaved changes applied, or null for another row. The server states the
// row's tier and the keys of that tier's vendor row and model row.
function thinkingModel(row) {
  if (!row.tier) return null;
  const vendor = rowOf(row.vendor_key);
  const model = rowOf(row.model_key);
  return vendor && model ? { vendor: pending(vendor), model: pending(model) } : null;
}

// Whether a suggested model takes no thinking level; the server's
// `model_gate.takes_thinking` decides each listed model.
function takesNoLevel(row) {
  const chosen = thinkingModel(row);
  if (!chosen || !chosen.vendor || !Object.hasOwn(SETTINGS.no_thinking, chosen.vendor)) return false;
  return SETTINGS.no_thinking[chosen.vendor].includes(chosen.model);
}

function noLevelControl(row) {
  const said = hint("This model takes no thinking level.");
  if (pending(row) == null) return said;
  const remove = h("button", { type: "button", class: "reset" }, "Remove the level");
  remove.addEventListener("click", () => {
    change(row, null);
    fill(currentFilter());
  });
  return [said, remove];
}

// A model that the list does not hold: the save checks whether it takes a level.
function thinkingNote(row) {
  const chosen = thinkingModel(row);
  if (!chosen || !chosen.vendor || !chosen.model) return null;
  const known = Object.hasOwn(SETTINGS.models, chosen.vendor) ? SETTINGS.models[chosen.vendor] : [];
  return known.includes(chosen.model) ? null : hint("The save checks whether this model takes a thinking level.");
}

// A list of names separated by commas, in the order of the options.
function multipleControl(row) {
  const chosen = new Set((pending(row) ?? "").split(",").filter(Boolean));
  const boxes = row.options.map((option) => {
    const attrs = { type: "checkbox", value: option };
    if (chosen.has(option)) attrs.checked = "";
    return h("input", attrs);
  });
  const update = () => change(row, boxes.filter((box) => box.checked).map((box) => box.value).join(","));
  for (const box of boxes) box.addEventListener("change", update);
  return h(
    "fieldset",
    { class: "choices", "aria-label": row.label },
    boxes.map((box) => h("label", {}, box, ` ${box.value}`)),
  );
}

function keyControl(row) {
  const input = h("input", {
    type: "password",
    "aria-label": row.label,
    autocomplete: "off",
    maxlength: String(SETTINGS.value_chars),
    placeholder: row.key_saved ? "Type a key to replace the saved key" : "Type the key",
  });
  input.value = changes.get(row.key) ?? "";
  input.addEventListener("input", () => change(row, input.value));
  return input;
}

function control(row) {
  if (takesNoLevel(row)) return noLevelControl(row);
  if (row.multiple) return multipleControl(row);
  if (row.options) return choiceControl(row);
  if (row.numeric) return numberControl(row);
  return textControl(row);
}

// The value, or a key's state: the page never shows a key.
function shownValue(row) {
  if (row.secret) {
    const state = row.key_saved ? hint("A key is saved. The page never shows it.") : hint("No key is saved.");
    return row.source === "process" || row.mark !== "changes" ? state : [keyControl(row), state];
  }
  if (editable(row)) return control(row);
  if (row.value == null) return h("span", { class: "not-set" }, "Not set");
  return h("code", {}, row.value);
}

// A model that the pinned litellm map does not list still runs, except on the
// row of read_image, whose model must read images.
function modelNote(row) {
  const value = pending(row);
  const vendor = suggests(row);
  if (!vendor || value == null || suggested(row, vendor).includes(value)) return null;
  return imageRow(row)
    ? hint("Not in the list of models that read images. The save checks whether it reads images.")
    : hint("Not in the model list. A check still runs it.");
}

// A reset removes the line, so it is offered only where a shipped value exists.
function resetButton(row) {
  if (row.source !== "page" || row.shipped == null || changes.get(row.key) === null) return null;
  const button = h("button", { type: "button", class: "reset" }, "Reset to shipped");
  button.addEventListener("click", () => {
    changes.set(row.key, null);
    panel();
    fill(currentFilter());
  });
  return button;
}

function notes(row) {
  return [
    row.source === "page" ? hint("Shipped: ", row.shipped == null ? "none shipped" : h("code", {}, row.shipped)) : null,
    resetButton(row),
    modelNote(row),
    thinkingNote(row),
    row.mark === "shows" ? hint(`Shown only. ${row.reason}`) : null,
    row.note ? hint(row.note) : null,
    row.source === "process" ? hint("Unset the variable to change this here.") : null,
  ];
}

// One entry for each source that settings_view.ValueOrigin names. The words
// of a source come with its row (settings_view.ORIGIN_WORDS).
const sources = {
  "process": (row) => [h("span", { class: "tag outside" }, row.source_text), hint(h("code", {}, row.variable))],
  "page": (row) => h("span", { class: "tag" }, row.source_text),
  "file": (row) => h("code", {}, row.file),
  "refused": (row) => [h("span", { class: "tag outside" }, row.source_text), hint(h("code", {}, row.refusal))],
  "default": (row) => h("span", { class: "tag" }, row.source_text),
};

function source(row) {
  return sources[row.source](row);
}

function iamRows() {
  const chosen = SETTINGS.iam.filter((setup) => chosenVendors().has(setup.vendor) && chosenMode(setup.vendor) === "iam");
  return chosen.map((setup) =>
    h(
      "tr",
      {},
      h("td", {}, `${setup.vendor} setup`),
      h("td", { colspan: "2" }, hint(`${setup.note} `, h("code", {}, setup.command))),
    ),
  );
}

// One read-only row for each LLM node: the vendor and the model it runs on,
// and their source, its tier or an override. The server reads each one with
// the loader (`_node_models` in webapp/settings_view.py), from the saved
// settings. Only the model tier file sets an override.
function nodeRows(filter) {
  const nodes = SETTINGS.nodes;
  const rows = nodes.rows.filter((row) => `${row.node} ${row.vendor} ${row.model}`.toLowerCase().includes(filter));
  if (filter && !rows.length) return [];
  const where = nodes.file == null ? [] : [
    "Set an override in ", h("code", {}, nodes.file), ", under ", h("code", {}, '[nodes."<node>"]'),
    ". No variable sets an override, and the Settings page does not change one.",
  ];
  const refusal = nodes.refusal != null && nodes.refusal !== SETTINGS.error ? h("code", {}, nodes.refusal) : null;
  const intro = nodes.refusal == null
    ? "Each node runs on its tier's model unless it has an override. These rows show the saved settings. "
    : ["The node rows show when the loader takes the model tier file. ", refusal, " "];
  return [
    h("tr", { class: "groupline" }, h("th", { colspan: "3", scope: "colgroup" }, "Node models")),
    h("tr", {}, h("td", { colspan: "3" }, hint(intro, where))),
    ...rows.map((row) =>
      h(
        "tr",
        { "data-node": row.node },
        h("th", { scope: "row" }, h("code", {}, row.node)),
        h("td", {}, h("code", {}, row.model), hint("Vendor: ", h("code", {}, row.vendor))),
        h(
          "td",
          {},
          h("span", { class: row.source === "override" ? "tag outside" : "tag" }, row.source === "override" ? "override" : `${row.source} tier`),
          row.follows ? hint("Follows ", h("code", {}, row.follows), ".") : null,
        ),
      ),
    ),
  ];
}

function modelLists() {
  const lists = document.getElementById("model-lists");
  lists.replaceChildren(
    ...Object.entries(SETTINGS.models).map(([vendor, models]) =>
      h("datalist", { id: `models-${vendor}` }, models.map((model) => h("option", { value: model }))),
    ),
    ...Object.entries(SETTINGS.image_models).map(([vendor, models]) =>
      h("datalist", { id: `image-models-${vendor}` }, models.map((model) => h("option", { value: model }))),
    ),
  );
}

const currentFilter = () => document.getElementById("settings-search").value.toLowerCase();

function fill(filter) {
  const body = document.getElementById("settings-rows");
  body.replaceChildren();
  const groups = [...new Set(SETTINGS.rows.map((row) => row.group))];
  for (const group of groups) {
    const rows = SETTINGS.rows.filter(
      (row) => row.group === group && visible(row) && `${row.label} ${row.key}`.toLowerCase().includes(filter),
    );
    const extra = group === "Credentials" && !filter ? iamRows() : [];
    if (rows.length || extra.length) {
      body.append(h("tr", { class: "groupline" }, h("th", { colspan: "3", scope: "colgroup" }, group)));
      for (const row of rows) {
        body.append(
          h(
            "tr",
            { "data-key": row.key },
            h("th", { scope: "row" }, row.label),
            h("td", {}, shownValue(row), notes(row)),
            h("td", {}, source(row)),
          ),
        );
      }
      body.append(...extra);
    }
    if (group === "Models") body.append(...nodeRows(filter));
  }
}

const shown = (value) => (value == null ? h("span", { class: "not-set" }, "Not set") : h("code", {}, value));

// The panel of unsaved changes: each one with its old value and its new value.
function panel() {
  const list = document.getElementById("changes-list");
  list.replaceChildren();
  for (const [key, value] of changes) {
    const row = rowOf(key);
    const before = row.secret ? (row.key_saved ? "a saved key" : "no key") : shown(row.value);
    const after = row.secret ? (value === null ? "no key" : "a new key")
      : value === null ? [shown(row.shipped), " (shipped)"] : [shown(value)];
    const item = h("li", { "data-key": key }, h("b", {}, row.label), ": ", before, " → ", after);
    if (!visible(row)) {
      item.append(h("small", { class: "hint pending-note" },
        "This setting is inactive. Its edit stays pending and is not included in this save."));
      const discardEdit = h("button", { type: "button", class: "quiet discard-edit",
        "aria-label": `Discard edit for ${row.label}` }, "Discard this edit");
      discardEdit.disabled = saving;
      discardEdit.addEventListener("click", () => {
        changes.delete(key);
        fill(currentFilter());
        panel();
      });
      item.append(discardEdit);
    }
    list.append(item);
  }
  const saveable = [...changes.keys()].filter((key) => visible(rowOf(key))).length + removals.size;
  if (saveable) {
    for (const row of deletedKeys()) {
      list.append(
        h("li", { "data-key": row.key, class: "warning" }, `No tier and no override uses ${row.vendor} after this save, so the save deletes the saved ${row.label}.`),
      );
    }
  }
  for (const key of removals) list.append(h("li", { "data-key": key }, "Remove the line ", h("code", {}, key)));
  const count = changes.size + removals.size;
  document.getElementById("changes-column").hidden = count === 0;
  document.getElementById("save-changes").disabled = saving || saveable === 0;
  document.getElementById("discard-changes").disabled = saving || count === 0;
}

function showErrors(errors) {
  const box = document.getElementById("save-errors");
  box.replaceChildren(
    h("b", {}, "The settings were not saved."),
    h("ul", {}, errors.map((entry) => h("li", {}, refusalMessage(entry) ?? "A setting is not valid."))),
  );
  box.hidden = false;
}

function showSaved() {
  const box = document.getElementById("save-status");
  box.replaceChildren(
    changes.size || removals.size
      ? "Saved the active settings. Edits to inactive settings are still pending. The next analysis uses the new settings, and an analysis that runs now finishes on the old ones."
      : "Saved. The next analysis uses the new settings, and an analysis that runs now finishes on the old ones.",
  );
  box.hidden = false;
}

async function save() {
  if (saving) return;
  const sentChanges = new Map([...changes].filter(([key]) => visible(rowOf(key))));
  const sentRemovals = new Set(removals);
  if (!sentChanges.size && !sentRemovals.size) return;
  const numericErrors = [];
  for (const [key, value] of sentChanges) {
    const row = rowOf(key);
    if (!row.numeric || value === null) continue;
    const input = [...document.querySelectorAll("#settings-rows tr[data-key] input[type=number]")]
      .find((item) => item.closest("tr").dataset.key === key);
    const note = input && document.getElementById(`error-${key.replaceAll(".", "-")}`);
    const error = input && note ? markNumber(row, input, note) : numberError(row, value);
    if (error) {
      invalidNumbers.set(key, error);
      numericErrors.push({ message: `${row.label}: ${error}` });
    }
  }
  if (numericErrors.length) {
    document.getElementById("settings-search").value = "";
    fill("");
    showErrors(numericErrors);
    return;
  }
  saving = true;
  const layout = document.querySelector(".settings-layout");
  const unknown = document.getElementById("unknown-lines");
  layout.inert = true;
  unknown.inert = true;
  layout.setAttribute("aria-busy", "true");
  const button = document.getElementById("save-changes");
  button.textContent = "Saving…";
  panel();
  document.getElementById("save-errors").hidden = true;
  document.getElementById("save-status").hidden = true;
  try {
    let response;
    try {
      response = await fetch("/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          revision: SETTINGS.revision,
          changes: Object.fromEntries(sentChanges),
          remove: [...sentRemovals],
        }),
      });
    } catch {
      showErrors([{ message: "The app did not answer. Check that it runs, then try again." }]);
      return;
    }
    if (await recentLogin.refused(response, save)) return;
    const payload = await jsonOf(response);
    if (response.ok && !payload) {
      showErrors([{ message: "The page could not read the answer of the app. Reload the page to see whether the save landed." }]);
      return;
    }
    if (response.ok) {
      SETTINGS = payload.settings;
      for (const key of sentChanges.keys()) changes.delete(key);
      for (const key of sentRemovals) removals.delete(key);
      invalidNumbers.clear();
      render();
      showSaved();
      return;
    }
    showErrors(Array.isArray(payload?.errors) && payload.errors.length
      ? payload.errors
      : [{ message: refusalMessage(payload) ?? `The save failed with status ${response.status}.` }]);
  } finally {
    saving = false;
    layout.inert = false;
    unknown.inert = false;
    layout.removeAttribute("aria-busy");
    button.textContent = "Check and save";
    panel();
  }
}

function discard() {
  if (saving) return;
  changes.clear();
  removals.clear();
  invalidNumbers.clear();
  document.getElementById("save-errors").hidden = true;
  render();
}

// The reset of the lost secrets: the server offers it where no loaded key
// matches the stored key ID, and the person types `reset_words` to confirm.
function resetBox() {
  const RESET_WORDS = SETTINGS.reset_words;
  const input = h("input", { type: "text", "aria-label": `Type ${RESET_WORDS} to confirm`, autocomplete: "off" });
  const button = h("button", { type: "button", class: "danger" }, "Reset the lost secrets");
  const said = h("div", { role: "status" });
  button.disabled = true;
  input.addEventListener("input", () => {
    button.disabled = input.value !== RESET_WORDS;
  });
  button.addEventListener("click", async () => {
    button.disabled = true;
    let response;
    try {
      response = await fetch("/settings/secrets", {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm: input.value }),
      });
    } catch {
      said.textContent = "The app did not answer. Check that it runs, then try again.";
      button.disabled = false;
      return;
    }
    if (await recentLogin.refused(response, () => button.click())) {
      button.disabled = false;
      return;
    }
    const payload = await jsonOf(response);
    if (response.ok && payload) {
      SETTINGS = payload.settings;
      render();
      return;
    }
    said.textContent = refusalMessage(payload) ?? `The reset failed with status ${response.status}.`;
    button.disabled = false;
  });
  return h(
    "div",
    {},
    h("b", {}, "No loaded secret key matches the key of the stored keys. "),
    "Set KATRA_SECRET_KEY_FILE to the key of this install and restart, or reset the lost secrets. A reset clears:",
    h("ul", {}, SETTINGS.reset.map((label) => h("li", {}, label))),
    h("label", {}, `Type "${RESET_WORDS}" to confirm: `, input),
    " ",
    button,
    said,
  );
}

function banners() {
  const banner = document.getElementById("engine-error");
  banner.replaceChildren();
  banner.hidden = !SETTINGS.error && !SETTINGS.reset;
  if (SETTINGS.error) {
    banner.append(
      h("b", {}, "The engine could not start. "),
      "No analysis can run until this is fixed.",
      h("div", {}, h("code", {}, SETTINGS.error)),
    );
  }
  if (SETTINGS.reset) banner.append(resetBox());
  const unknown = document.getElementById("unknown-lines");
  unknown.replaceChildren();
  unknown.hidden = !SETTINGS.unknown.length;
  if (SETTINGS.unknown.length) {
    unknown.append(
      h("b", {}, "The store holds settings that this version does not read."),
      h(
        "ul",
        {},
        SETTINGS.unknown.map((row) => {
          const button = h("button", { type: "button" }, "Remove the setting");
          button.disabled = removals.has(row.key);
          button.addEventListener("click", () => {
            removals.add(row.key);
            button.disabled = true;
            panel();
          });
          return h("li", {}, h("code", {}, row.key), " ", button);
        }),
      ),
    );
  }
}

function render() {
  storeShown = new Set(SETTINGS.store_shown);
  banners();
  modelLists();
  fill(currentFilter());
  panel();
}

document.getElementById("settings-search").addEventListener("input", (event) => fill(event.target.value.toLowerCase()));
document.getElementById("save-changes").addEventListener("click", save);
document.getElementById("discard-changes").addEventListener("click", discard);
render();
// A page with recent-login writes asks for the login at open (ADR 0139).
recentLogin.atOpen(SETTINGS);
