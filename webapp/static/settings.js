// The Settings page: one section for each part of the Deployment, with each
// Deployment Setting in its part, and a save bar of the unsaved changes.
// `SETTINGS` comes from webapp/settings_view.py, which says the section and the
// part of each row, and a save posts to /settings (webapp/settings_save.py).
// Each value lands as text, never as markup. A key field only writes: the page
// never gets a key, and puts a typed key in no attribute.

// The words of a setting that has no value.
const NOT_SET = "Not set";
// The "Runs on" choice of a node that names its own vendor and model.
const OVERRIDE_CHOICE = "An override";
// The lead of a stored line that a save removes.
const REMOVE_THE_LINE = "Remove the line ";
// The placeholder of a field that shows an example value.
const exampleText = (row) => `e.g. ${row.example}`;

let SETTINGS = JSON.parse(document.getElementById("settings").textContent);

// Each unsaved change: a Deployment Setting key to its new value, or null for
// a reset. `removals` holds the stored rows that this version does not read.
const changes = new Map();
const removals = new Set();
const invalidNumbers = new Map();
// The lines of each refusal of the last save that names a row, by its key.
const rowErrors = new Map();
// Each node whose "Runs on" is "An override" while its vendor row has no
// value yet, because its tier selects no pair to start from.
const chosenOverrides = new Set();
// Each key row whose typed key the page did not keep across a provider login
// (recent_login.js), until a key is typed in it again.
const retype = new Set();
let saving = false;
// The base64 of the logo file of the unsaved change of the logo row. The
// change itself holds the name of the file, or null for the default icon.
let logoUpload = null;

// What the last draw made: the state line of each row, the number field of
// each numeric row, each block that the search filters, and the warning of
// each part that has one, beside its part.
const stateLines = new Map();
const numberFields = new Map();
let searchable = [];
let warnings = [];
// The disclosures that the person opened, by the id of their part, so a new
// draw keeps them open.
const openParts = new Set();
// The source of an override that the model tier file sets.
const TIER_FILE_OVERRIDE = "The model tier file sets this override.";

const hint = (...text) => h("small", { class: "hint" }, ...text);
const rowOf = (key) => SETTINGS.rows.find((row) => row.key === key);
const editable = (row) => row.mark === "changes" && row.source !== "process" && !row.secret;
const idOf = (key) => key.replaceAll(".", "-");

// Whether a pointer button is down: a draw waits for its release.
let pointerHeld = false;
document.addEventListener("pointerdown", () => { pointerHeld = true; }, true);
document.addEventListener("pointerup", () => { pointerHeld = false; }, true);
document.addEventListener("pointercancel", () => { pointerHeld = false; }, true);

// Run `then` one task after the pointer that is down ends: on its release, or
// on its cancel, as a native drag sends.
function afterPointer(then) {
  const done = () => {
    document.removeEventListener("pointerup", done, true);
    document.removeEventListener("pointercancel", done, true);
    setTimeout(then);
  };
  document.addEventListener("pointerup", done, true);
  document.addEventListener("pointercancel", done, true);
}
// The id of a row's element, from the server (settings_page.row_anchor).
const anchorOf = (key) => rowOf(key).anchor;

// The value that a row shows: the unsaved change where one exists.
function pending(row) {
  if (!changes.has(row.key)) return row.value;
  const value = changes.get(row.key);
  return value === null ? row.shipped : value;
}

// The vendor of each node override, with the unsaved changes applied.
const overrideVendors = () =>
  SETTINGS.nodes.rows.filter((node) => node.vendor_key).map((node) => rowOf(node.vendor_key)).filter(Boolean).map(pending).filter(Boolean);

// The vendors that a tier row or an override chooses, with the unsaved changes
// applied, and the vendors that the lane overrides of the model tier file
// select. The page does not change a lane override.
const chosenVendors = () =>
  new Set([...SETTINGS.vendor_rows.map(rowOf).filter(Boolean).map(pending).filter(Boolean), ...overrideVendors(), ...SETTINGS.lane_vendors]);

// The credential mode of a vendor: its only one, else the chosen one.
function chosenMode(vendor) {
  const modes = SETTINGS.modes[vendor];
  return modes.length === 1 ? modes[0] : pending(rowOf(`credentials.${vendor}.mode`));
}

// The keys of the store rows and network rows that show. Only the process
// environment sets them, so the server decides them once
// (`environment_shown` in webapp/settings_view.py).
let environmentShown = new Set();

// An environment row shows where the server says so. A vendor row shows where
// a tier names the vendor and its mode reads the row.
const visible = (row) =>
  (!row.environment || environmentShown.has(row.key)) &&
  (!row.vendor || (chosenVendors().has(row.vendor) && (!row.modes || row.modes.includes(chosenMode(row.vendor)))));

// The vendor whose models a tier's model row suggests: the vendor that the
// unsaved changes choose for the tier. The server puts the vendor row's key
// (`vendor_key`) on a model row and on no other row of the settings. A row of
// the node panel carries its own `vendor_key` for its override.
function suggests(row) {
  const vendor = row.vendor_key && rowOf(row.vendor_key);
  return vendor ? pending(vendor) : null;
}

// The model row that read_image runs on, with the unsaved changes applied:
// its override's row where it has one, else its tier's row. That row suggests
// only the models that read images; the server's `model_gate.image_models`
// decides each one.
function imageRow(row) {
  const node = nodeOf(SETTINGS.image_node);
  return Boolean(node) && row.key === (runsOnOverride(node) ? node.model_key : node.tier_model_key);
}
const listId = (row) => `${imageRow(row) ? "image-models" : "models"}-${suggests(row)}`;
// The datalist of a free-text row that the server gives `suggestions`.
const suggestionsId = (row) => `suggestions-${idOf(row.key)}`;
function suggested(row, vendor) {
  const lists = imageRow(row) ? SETTINGS.image_models : SETTINGS.models;
  return Object.hasOwn(lists, vendor) ? lists[vendor] : [];
}

function change(row, value) {
  // A removal where this page saved no row removes nothing.
  const unchanged = value === null ? row.source !== "page" : value === (row.value ?? "");
  if (unchanged) changes.delete(row.key);
  else changes.set(row.key, value);
  retype.delete(row.key);
  document.getElementById("save-errors").hidden = true;
  document.getElementById("save-status").hidden = true;
  showState(row);
  showWarnings();
  panel();
}

// Whether "Require a certified configuration" applies, with the unsaved
// change. The server names its row (`certified_row`).
function certifiedOn() {
  const row = rowOf(SETTINGS.certified_row);
  return Boolean(row) && pending(row) === "true";
}

// Whether the warning of a part shows: a certified configuration applies,
// and a row of the part has the note that the server gives a row whose change
// warns that runs become uncertified.
const warns = (part) => certifiedOn() && SETTINGS.rows.some((row) => row.part === part.id && row.note);

// A switch flips in place, so a warning follows the change without a new draw.
function showWarnings() {
  for (const { warning, part } of warnings) warning.hidden = !warns(part);
}

// A change that decides which rows show, or what another row offers, draws the
// page again.
function changeAndDraw(row, value) {
  change(row, value);
  fill();
}

function textControl(row) {
  const placeholder = row.example ? exampleText(row) : NOT_SET;
  const attrs = {
    type: "text", id: `field-${idOf(row.key)}`, "aria-label": row.label, value: pending(row) ?? "", placeholder,
    maxlength: String(row.max_chars ?? SETTINGS.value_chars),
  };
  if (suggests(row)) attrs.list = listId(row);
  else if (row.suggestions) attrs.list = suggestionsId(row);
  const input = h("input", attrs);
  // A row that trims its value (`trims`) saves no space at an end, and an
  // empty field of it is a reset to the default.
  const typed = () => {
    if (!row.trims) return input.value;
    const value = input.value.trim();
    return value === "" ? null : value;
  };
  input.addEventListener("input", () => change(row, typed()));
  // A model decides which sampling fields its tier shows, so a finished edit
  // draws the page again: at once on Enter, after the focus moves on Tab, and
  // after the release of a pointer that moved the focus, so that the draw keeps
  // the focused control and the click lands on the control that it pressed.
  if (suggests(row)) input.addEventListener("change", () => {
    if (document.activeElement === input) fill();
    else if (pointerHeld) afterPointer(fill);
    else setTimeout(fill);
  });
  return input;
}

// The server states each bound, and the save refuses a value outside it.
// A row has an inclusive floor (min), an exclusive floor (above) or neither,
// and a ceiling (max) or none.
function rangeError(row, number) {
  const low = row.min ?? -Infinity;
  const high = row.max ?? Infinity;
  const aboveFloor = row.above == null || number > row.above;
  if (number >= low && number <= high && aboveFloor) return null;
  const [min, above, max] = [row.min, row.above, row.max].map((bound) => bound?.toLocaleString());
  if (row.above != null) return row.max == null ? `Enter a number over ${above}.` : `Enter a number over ${above} and up to ${max}.`;
  if (row.min != null) return row.max == null ? `Enter a number of ${min} or more.` : `Enter a number from ${min} to ${max}.`;
  return `Enter a number of ${max} or less.`;
}

// An empty field of a row that can be unset (`unset`) is a reset, not an error.
function numberError(row, value) {
  if (row.unset && value === "") return null;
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

// The value that applies after an empty field of a row that can be unset: the
// shipped value where this page set the row, else the value of the row, which
// a reset leaves where the page set no row. Null leaves the model's default.
const afterReset = (row) => (row.source === "page" ? row.shipped : row.value);

// A number field shows its unit inside the field, and the unit is part of the
// field's description.
function numberControl(row) {
  const id = idOf(row.key);
  const attrs = {
    type: "number", id: `field-${id}`, "aria-label": row.label, value: pending(row) ?? "",
    inputmode: row.numeric === "integer" ? "numeric" : "decimal",
    step: row.numeric === "integer" ? "1" : "any",
  };
  if (row.min != null) attrs.min = String(row.min);
  if (row.max != null) attrs.max = String(row.max);
  if (row.unset) attrs.placeholder = afterReset(row) ?? row.unset;
  else if (row.example) attrs.placeholder = exampleText(row);
  const input = h("input", attrs);
  const note = h("small", { class: "field-error", id: `error-${id}` });
  note.hidden = true;
  const unit = row.unit ? h("span", { class: "unit", id: `unit-${id}` }, row.unit) : null;
  input.setAttribute("aria-describedby", unit ? `${unit.id} ${note.id}` : note.id);
  input.addEventListener("input", () => {
    change(row, row.unset && input.value === "" ? null : input.value);
    if (invalidNumbers.has(row.key)) markNumber(row, input, note);
  });
  input.addEventListener("blur", () => markNumber(row, input, note));
  if (invalidNumbers.has(row.key)) markNumber(row, input, note);
  numberFields.set(row.key, { input, note });
  return h("div", {}, unit ? h("div", { class: "unit-field" }, input, unit) : input, note);
}

function choiceControl(row) {
  const now = pending(row);
  const options = row.options.includes(now) || now == null ? row.options : [now, ...row.options];
  const select = h("select", { id: `field-${idOf(row.key)}`, "aria-label": row.label });
  if (row.unset) {
    select.append(h("option", { value: "", selected: now == null }, row.unset));
  } else if (now == null) {
    select.append(h("option", { value: "", disabled: true, selected: true }, NOT_SET));
  }
  for (const option of options) {
    select.append(h("option", { value: option, selected: option === now }, optionText(row, option)));
  }
  select.addEventListener("change", () => changeAndDraw(row, row.unset && select.value === "" ? null : select.value));
  return select;
}

// The on/off switch: a button with role="switch", named by the element
// `labelId`, and a state word beside it. A flip changes the button in place, so
// the focus stays on it.
function switchControl(labelId, on, flip, locked) {
  const word = h("span", { "aria-hidden": "true" }, on ? "On" : "Off");
  const button = h(
    "button",
    { type: "button", class: "switch", id: `switch-${labelId}`, role: "switch", "aria-checked": String(on), "aria-labelledby": labelId },
    h("span", { class: "switch-track" }, h("span", { class: "switch-knob" })),
  );
  button.disabled = locked;
  button.addEventListener("click", () => {
    const next = button.getAttribute("aria-checked") !== "true";
    button.setAttribute("aria-checked", String(next));
    word.textContent = next ? "On" : "Off";
    flip(next);
  });
  return h("div", { class: "switch-field" }, button, word);
}

// The server sends an on/off value as "true" or "false"
// (`_flag_form` in webapp/settings_view.py).
const onOff = (value) => (value === "true" ? "On" : "Off");

function flagSwitch(row) {
  return switchControl(`name-${idOf(row.key)}`, pending(row) === "true", (on) => change(row, String(on)), !editable(row));
}

// The vendor and the model of the tier of a sampling row whose param a model
// may not take, with the unsaved changes applied, or null for another row.
// The server states the row's param, its tier and the keys of that tier's
// vendor row and model row (`_tier_keys` in webapp/settings_view.py).
function tierModel(row) {
  if (!row.tier) return null;
  const vendor = rowOf(row.tier_vendor_key);
  const model = rowOf(row.tier_model_key);
  return vendor && model ? { vendor: pending(vendor), model: pending(model) } : null;
}

// Whether a suggested model does not take `param`; the server's
// `model_gate.takes_param` decides each listed model (`models_without`).
function refuses(param, { vendor, model }) {
  const lists = SETTINGS.models_without[param];
  return Boolean(vendor) && Object.hasOwn(lists, vendor) && Object.hasOwn(lists[vendor], model);
}

// The models that use a tier's sampling, with the unsaved changes applied:
// the tier's model, then the model of each override on the tier that has no
// sampling block of its own (`tier_sampling`). A re-ask follows its critic.
function samplingUsers(row) {
  const overrides = SETTINGS.nodes.rows.filter((node) =>
    node.tier === row.tier && node.tier_sampling && !node.follows && (node.lane || runsOnOverride(node)));
  return [{ node: null, ...tierModel(row) }, ...overrides.map((node) => ({ node: node.node, ...runsOn(node) }))];
}

// Whether a model that does not take the row's param still takes `value`:
// the one value that the server states for it (`model_gate.only_value`).
const takesOnly = (user, value) => user.only != null && value != null && Number(value) === user.only;

// The model whose note the row shows, or null where each model that uses the
// tier's sampling takes the row's param. Of the models that do not take it,
// the first that refuses the pending value; with no value, the first that
// takes no value; else the first. A model that the list does not hold shows
// the field: the page cannot say what it takes, and the check of the save
// stays the final check.
function samplingRefuser(row) {
  if (!row.param || !tierModel(row)) return null;
  const value = pending(row);
  const refusers = samplingUsers(row)
    .filter((user) => refuses(row.param, user))
    .map((user) => ({ ...user, only: SETTINGS.models_without[row.param][user.vendor][user.model] }));
  return refusers.find((user) => !takesOnly(user, value) && (value != null || user.only == null)) ?? refusers[0] ?? null;
}

// The words that say what the model takes, without the stop.
function refuserWords(row, user) {
  const takes = user.only == null ? ` takes no ${row.param_words}` : ` takes only ${row.param_words} ${user.only}`;
  return user.node == null ? `This model${takes}` : ["The model of ", h("code", {}, user.node), takes];
}

// A value that a model which uses the tier's sampling does not take: the
// field stays with an error until the value goes. Clear shows where the page
// can remove the value. A value that the model takes alone shows the note and
// no error, as the save takes it.
function heldValueNote(row) {
  const user = samplingRefuser(row);
  const value = pending(row);
  if (!user || value == null) return null;
  if (takesOnly(user, value)) return hint(refuserWords(row, user), ".");
  const clearable = editable(row) && (changes.has(row.key) || row.source === "page");
  const fix = clearable ? " Clear the value, or choose a model that takes it." : " Remove the value at its source, or choose a model that takes it.";
  const error = h("p", { class: "problem", role: "alert" }, refuserWords(row, user), ".", fix);
  if (!clearable) return error;
  const clear = h("button", { type: "button", class: "link-button", id: `clear-${idOf(row.key)}`, "aria-label": `Clear: ${row.label}` }, "Clear");
  clear.addEventListener("click", () => {
    invalidNumbers.delete(row.key);
    changeAndDraw(row, null);
    (document.getElementById(`undo-${idOf(row.key)}`) ?? document.getElementById(`field-${idOf(row.tier_model_key)}`))?.focus();
  });
  return h("div", {}, error, clear);
}

// A model that the list does not hold: the save checks whether it takes a level.
function thinkingNote(row) {
  const chosen = row.param === "thinking" ? tierModel(row) : null;
  if (!chosen || !chosen.vendor || !chosen.model) return null;
  const known = Object.hasOwn(SETTINGS.models, chosen.vendor) ? SETTINGS.models[chosen.vendor] : [];
  return known.includes(chosen.model) ? null : hint("The save checks whether this model takes a thinking level.");
}

function keyInput(row) {
  const input = h("input", {
    type: "password",
    id: `field-${idOf(row.key)}`,
    "aria-label": row.label,
    autocomplete: "off",
    maxlength: String(SETTINGS.value_chars),
    placeholder: row.key_saved ? "Type a key to replace the saved key" : "Paste the key",
  });
  input.value = changes.get(row.key) ?? "";
  input.addEventListener("input", () => change(row, input.value));
  return input;
}

// A saved key shows only that it is saved, with a button that opens a field
// for a new key. The page never shows a key.
function keyControl(row) {
  const locked = row.source === "process" || row.mark !== "changes";
  if (row.key_saved && !changes.has(row.key) && !retype.has(row.key)) {
    const saved = h("span", { class: "chip changed" }, "Key saved");
    if (locked) return saved;
    const replace = h("button", { type: "button", id: `replace-${idOf(row.key)}`, "aria-label": `Replace the key: ${row.label}` }, "Replace the key");
    const box = h("div", { class: "saved-key" }, saved, replace);
    replace.addEventListener("click", () => {
      const input = keyInput(row);
      box.replaceWith(input);
      input.focus();
    });
    return box;
  }
  return locked ? hint("No key is saved.") : keyInput(row);
}

// A row that the process environment sets shows its value in a disabled field.
function lockedControl(row) {
  const input = h("input", { type: "text", id: `field-${idOf(row.key)}`, "aria-label": row.label, value: row.value == null ? "" : optionText(row, row.value) });
  input.disabled = true;
  return input;
}

// The text of a logo file, as base64, for the save body.
async function base64Of(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = "";
  for (let at = 0; at < bytes.length; at += 0x8000) text += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  return btoa(text);
}

// The logo row: the saved logo, a file field, and "Restore the default". The
// page refuses a file over the size limit at once; the check of the save
// applies the rest of the rule (katra.brand.logo_upload) and refuses on the
// row. The policy of the page shows no image that the app does not serve, so
// a chosen file shows its name until the save.
function logoControl(row) {
  const image = row.image;
  const ruleId = `rule-${idOf(row.key)}`;
  const chosen = changes.has(row.key) ? changes.get(row.key) : undefined;
  const preview = image.path && chosen === undefined
    ? h("img", { class: "logo-preview", src: image.path, alt: "The saved logo", width: String(image.width), height: String(image.height) })
    : null;
  const input = h("input", { type: "file", id: `field-${idOf(row.key)}`, accept: image.accept, "aria-describedby": ruleId });
  input.addEventListener("change", async () => {
    const [file] = input.files;
    if (!file) return;
    rowErrors.delete(row.key);
    if (file.size > image.max_bytes) {
      changes.delete(row.key);
      logoUpload = null;
      rowErrors.set(row.key, [image.too_large]);
      fill();
      panel();
      return;
    }
    logoUpload = await base64Of(file);
    changeAndDraw(row, file.name);
    document.getElementById(`field-${idOf(row.key)}`)?.focus();
  });
  const restore = row.source === "page" && chosen !== null
    ? h("button", { type: "button", class: "link-button", id: `reset-${idOf(row.key)}` }, "Restore the default")
    : null;
  restore?.addEventListener("click", () => {
    logoUpload = null;
    changeAndDraw(row, null);
  });
  const said = chosen === undefined ? null : h("span", {}, chosen === null ? "The default icon after the save." : `Chosen: ${chosen}`);
  return h("div", { class: "logo-field" }, preview, input, said, restore, h("small", { class: "hint", id: ruleId }, image.rule));
}

function control(row) {
  if (row.image) return logoControl(row);
  if (row.secret) return keyControl(row);
  if (row.switch) return flagSwitch(row);
  if (row.source === "process" && row.mark === "changes") return lockedControl(row);
  if (!editable(row)) return row.value == null ? h("span", { class: "not-set" }, NOT_SET) : h(row.labels ? "span" : "code", {}, optionText(row, row.value));
  const refuser = samplingRefuser(row);
  if (refuser && pending(row) == null) return hint(refuserWords(row, refuser), ".");
  if (row.options) return choiceControl(row);
  if (row.numeric) return numberControl(row);
  return textControl(row);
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

// The words of a value: a switch says on or off, and a choice of a vendor
// shows the vendor's display name (`labels`). The value itself stays the
// registry name.
const optionText = (row, value) => (row.labels && Object.hasOwn(row.labels, value) ? row.labels[value] : value);
const shownText = (row, value) => (row.switch ? onOff(value) : value == null ? NOT_SET : optionText(row, value));
const vendorName = (vendor) => (Object.hasOwn(SETTINGS.vendor_names, vendor) ? SETTINGS.vendor_names[vendor] : vendor);

// What a row says of its value beside its control, by the source of the value
// (settings_view.ValueOrigin). A default or shipped value takes no tag, except
// on a switch, which shows that the value is the default.
const sources = {
  "process": (row) => [h("span", { class: "chip env" }, "Set by the environment"), h("code", {}, row.variable)],
  "page": (row) => (row.shipped == null ? [] : [h("span", {}, "Shipped: ", h("code", {}, shownText(row, row.shipped))), resetButton(row)]),
  "file": () => [],
  "refused": (row) => [h("span", { class: "chip env" }, "Refused"), h("code", {}, row.refusal)],
  "default": (row) => (row.switch ? [h("span", { class: "chip" }, "Default")] : []),
};

function resetButton(row) {
  const button = h("button", { type: "button", class: "link-button", id: `reset-${idOf(row.key)}`, "aria-label": `Reset to shipped: ${row.label}` }, "Reset to shipped");
  button.addEventListener("click", () => {
    changeAndDraw(row, null);
    document.getElementById(`undo-${idOf(row.key)}`)?.focus();
  });
  return button;
}

function undoButton(row) {
  const button = h("button", { type: "button", class: "link-button", id: `undo-${idOf(row.key)}`, "aria-label": `Undo: ${row.label}` }, "Undo");
  button.addEventListener("click", () => {
    changes.delete(row.key);
    invalidNumbers.delete(row.key);
    panel();
    fill();
    document.getElementById(`field-${idOf(row.key)}`)?.focus?.();
  });
  return button;
}

function wasText(row) {
  if (row.secret) return row.key_saved ? "a saved key" : "no key";
  if (row.image) return row.value ? "a saved logo" : "the default icon";
  return shownText(row, row.value);
}

// The state line of a row: the unsaved change with its old value and its
// Undo, else what the source of the value says.
function stateOf(row) {
  if (changes.has(row.key)) {
    return [h("span", { class: "chip changed" }, "Unsaved"), h("span", {}, `Was ${wasText(row)}`), undoButton(row)];
  }
  return sources[row.source](row);
}

function showState(row) {
  const line = stateLines.get(row.key);
  if (line) line.replaceChildren(...stateOf(row));
}

function stateLine(row) {
  const line = h("div", { class: "setting-state" }, stateOf(row));
  stateLines.set(row.key, line);
  return line;
}

// The notes under a row's value. A block of rows that share one note states
// it once (`shared`).
function notes(row, shared = null) {
  return [
    rowErrors.has(row.key) ? h("p", { class: "problem", role: "alert" }, rowErrors.get(row.key).map((line) => h("span", { class: "problem-line" }, line))) : null,
    retype.has(row.key) ? h("p", { class: "problem" }, `Type the key again. ${brandName()} does not keep a typed key while you log in again.`) : null,
    heldValueNote(row),
    modelNote(row),
    thinkingNote(row),
    row.note && row.note !== shared ? hint(row.note) : null,
  ];
}

// The last save of a row: the account and the day of the newest
// settings_changed Audit Record that names it, as a link to that one record
// on the Audit page.
// The server sends it only for a row that a save sets, and only to a caller
// who may read the Audit page.
function changedBy(row) {
  const change = row.changed_by;
  if (!change) return null;
  const day = new Date(change.time).toLocaleDateString(undefined, { dateStyle: "medium" });
  return h("small", { class: "changed-by" },
    h("a", { href: `/audit?record=${encodeURIComponent(change.seq)}`, title: `Audit Record ${change.seq}` }, `Changed by ${change.account}, `, h("time", { datetime: change.time }, day)));
}

// The help under a row's name: why the page only shows it, else what it does
// (`help`). A block of rows that share one reason states it once (`shared`).
const helpOf = (row, shared) => (row.mark === "shows" ? (row.reason !== shared ? row.reason : null) : row.help || null);

// The reason of each row in `rows`, where they all have one and the same.
function sharedReason(rows) {
  const reasons = new Set(rows.map((row) => (row.mark === "shows" ? row.reason : null)));
  const [only] = reasons;
  return rows.length > 1 && reasons.size === 1 && only ? only : null;
}

// The note of each row in `rows`, where they all have one and the same.
function sharedNote(rows) {
  const said = new Set(rows.map((row) => row.note));
  const [only] = said;
  return rows.length > 1 && said.size === 1 && only ? only : null;
}

// A row of the settings. `label` is the name that the row shows; the control
// keeps the full label as its accessible name.
function settingRow(row, shared = null, label = row.label) {
  const id = idOf(row.key);
  const nameAttrs = { class: "setting-name", id: `name-${id}` };
  const named = row.switch || row.secret || !editable(row) ? h("span", nameAttrs, label) : h("label", { ...nameAttrs, for: `field-${id}` }, label);
  const help = helpOf(row, shared);
  return h(
    "div",
    { class: "setting", id: anchorOf(row.key), "data-key": row.key },
    h("div", {}, named, help ? h("span", { class: "help" }, help) : null, changedBy(row)),
    h("div", {}, control(row), stateLine(row), notes(row)),
  );
}

// The rows of a part that show, and the text that the search reads of each:
// the full label and the key, and for a vendor row also the registry name
// before the short label, so "vertex project" finds the Vertex AI project.
const partRows = (part) => SETTINGS.rows.filter((row) => row.part === part.id && visible(row));
const searchText = (row) => `${row.label} ${row.key}${row.vendor ? ` ${row.vendor} ${row.short_label}` : ""}`.toLowerCase();

function listed(rows, section, details = null, shared = null, labelOf = (row) => row.label) {
  return rows.map((row) => {
    const element = settingRow(row, shared, labelOf(row));
    searchable.push({ element, text: searchText(row), section, details });
    return element;
  });
}

// A cell of a grid of the tiers. A switch is named by the row's label, which
// only a screen reader reads.
function tierCell(row, shared) {
  const name = row.switch ? h("span", { class: "sr-only", id: `name-${idOf(row.key)}` }, row.label) : null;
  return h("div", { id: anchorOf(row.key), "data-key": row.key }, name, control(row), stateLine(row), notes(row, shared), changedBy(row));
}

// One column for each tier, and one line for each setting of a tier. The
// server states the lines of each grid (`grids`) and the key of each tier's
// row on each line.
function tierGrid(part, section, details) {
  const grid = h("div", { class: "tier-grid" }, h("div", { class: "tier-head" }), SETTINGS.tiers.map((tier) => h("div", { class: "tier-head" }, tier.label)));
  grid.style.setProperty("--tiers", String(SETTINGS.tiers.length));
  const lines = SETTINGS.grids[part.id] ?? [];
  const rows = lines.flatMap((line) => line.keys.map(rowOf)).filter(Boolean);
  const shared = sharedNote(rows);
  for (const line of lines) {
    grid.append(h("div", { class: "setting-name" }, line.label));
    for (const key of line.keys) {
      const row = rowOf(key);
      grid.append(row ? tierCell(row, shared) : h("div"));
    }
  }
  searchable.push({ element: grid, text: rows.map(searchText).join(" "), section, details });
  return [shared ? hint(shared) : null, grid].filter(Boolean);
}

// The warning of a part while it applies (`warns`).
function certifiedWarning(part) {
  if (!part.certified_warning) return null;
  const warning = h("p", { class: "problem" }, part.certified_warning);
  warning.hidden = !warns(part);
  warnings.push({ warning, part });
  return warning;
}

// A closed disclosure of a part, with its warning. The page keeps it open
// across a new draw once the person opens it, and opens it where a refusal of
// the last save names one of its rows.
function closedPanel(part, summary = part.summary) {
  const details = h("details", { class: "advanced", "data-part": part.id }, h("summary", { id: `summary-${part.id}` }, part.title, h("small", {}, summary)));
  details.open = openParts.has(part.id) || partRows(part).some((row) => rowErrors.has(row.key));
  const keep = (open) => {
    if (currentFilter()) return;
    if (open) openParts.add(part.id);
    else openParts.delete(part.id);
  };
  // A click on the summary records the choice before the browser opens the
  // panel, so a draw in the next task keeps it. The toggle event, one task
  // later, also records an open by the browser's find in page.
  details.firstChild.addEventListener("click", () => keep(!details.open));
  details.addEventListener("toggle", () => keep(details.open));
  details.append(h("div", { class: "advanced-body" }, certifiedWarning(part)));
  return details;
}

// A closed disclosure of the rows of a part, with their shared reason stated
// once.
function disclosure(part, section) {
  const details = closedPanel(part);
  const rows = partRows(part);
  const shared = sharedReason(rows);
  details.lastChild.append(...[shared ? hint(shared) : null, ...listed(rows, section, details, shared)].filter(Boolean));
  return details;
}

// The sub-heading of a part. The search hides it with the rows of the part.
function subHeading(part, rows, section) {
  const element = h("p", { class: "settings-sub" }, part.title);
  searchable.push({ element, text: rows.map(searchText).join(" "), section, details: null });
  return element;
}

// Each kind of part (settings_page.PartKind) draws its rows.
const parts = {
  "tiers": (part, section) => tierGrid(part, section, null),
  "vendors": (part, section) => {
    const rows = partRows(part);
    const order = Object.keys(SETTINGS.modes).filter((vendor) => chosenVendors().has(vendor));
    return order.map((vendor) => vendorCard(vendor, rows.filter((row) => row.vendor === vendor), section));
  },
  "heading": (part, section) => {
    const rows = partRows(part);
    if (!rows.length) return [];
    return [part.title ? subHeading(part, rows, section) : null, ...listed(rows, section)];
  },
  "disclosure": (part, section) => disclosure(part, section),
  "tiers_disclosure": (part, section) => {
    const details = closedPanel(part);
    details.lastChild.append(...tierGrid(part, section, details));
    return details;
  },
  "nodes": (part, section) => {
    const details = closedPanel(part, nodeSummary(part));
    const rows = partRows(part).filter((row) => row.key === SETTINGS.review_independence_row);
    details.lastChild.append(...listed(rows, section, details), ...nodeRows(section, details));
    return details;
  },
  // The rows of the part show on another page, which the section lead links.
  "other_page": () => [],
  "facts": (part, section) => {
    const rows = partRows(part);
    if (!rows.length) return [];
    const set = rows.filter((row) => row.value != null);
    const unset = rows.filter((row) => row.value == null);
    const list = h("dl", {}, set.flatMap((row) => [
      h("dt", { id: anchorOf(row.key), "data-key": row.key }, row.label),
      h("dd", {}, h("code", {}, row.value)),
    ]));
    const box = h("div", { class: "facts" }, list, unset.length ? h("p", { class: "not-set-line" }, `Not set: ${unset.map((row) => row.label).join(", ")}.`) : null);
    searchable.push({ element: box, text: rows.map(searchText).join(" "), section, details: null });
    return [subHeading(part, rows, section), box];
  },
};

// The card of a vendor that a tier or an override uses: its name and its
// users, its rows under their short labels, and its connection test. The
// search text of the card holds the vendor names and the search text of each
// row in it, so a match on a row also shows its card.
function vendorCard(vendor, rows, section) {
  const setup = chosenMode(vendor) === "iam" ? SETTINGS.iam.find((entry) => entry.vendor === vendor) : null;
  const heading = `vendor-${vendor}`;
  const start = searchable.length;
  const card = h(
    "section",
    { class: "vendor-card", "data-vendor": vendor, "aria-labelledby": heading },
    h("div", { class: "vendor-card-head" }, h("h3", { id: heading }, vendorName(vendor)), h("span", { class: "vendor-users" }, `used by ${usersOf(vendor)}`)),
    h("div", { class: "vendor-card-body" }, listed(rows, section, null, null, (row) => row.short_label), setup ? iamRow(setup, section) : null),
    connectionTest(vendor),
  );
  const text = [vendorName(vendor).toLowerCase(), vendor, ...searchable.slice(start).map((entry) => entry.text)].join(" ");
  searchable.push({ element: card, text, section, details: null });
  return card;
}

// The tiers and the overrides that use a vendor, with the unsaved changes
// applied.
function usersOf(vendor) {
  const tiers = SETTINGS.tiers.filter((tier) => pending(rowOf(tier.vendor)) === vendor).map((tier) => `the ${tier.label}`);
  if (overrideVendors().includes(vendor) || SETTINGS.lane_vendors.includes(vendor)) tiers.push("a node override");
  return tiers.join(" and ");
}

// The last result of the access test of each vendor, by vendor, so a new draw
// keeps it.
const accessResults = new Map();

// The credential mode of a vendor in the saved settings: its only one, else
// the saved value of its mode row.
function savedMode(vendor) {
  const modes = SETTINGS.modes[vendor];
  return modes.length === 1 ? modes[0] : rowOf(`credentials.${vendor}.mode`).value;
}

// The words of one result of an access test: what the test found, its
// remedy, the command that the remedy names, in a `code` element, and each
// warning of the answer, in its own block.
function accessWords(answer) {
  const words = [answer.text];
  if (answer.remedy) words.push(" ", answer.remedy);
  if (answer.command) words.push(" ", h("code", {}, answer.command));
  for (const warning of answer.warnings ?? []) words.push(h("span", { class: "access-warning" }, warning));
  return words;
}

// The "Test connection" button of a vendor, at the foot of its card, and the
// result of its last test. The test reads the saved credentials, so the note
// says so, and a saved credential mode with no test has no button.
function connectionTest(vendor) {
  const available = (SETTINGS.access_tests[vendor] ?? []).includes(savedMode(vendor));
  const button = h("button", { type: "button", id: `test-${vendor}` }, "Test connection");
  const shown = accessResults.get(vendor);
  const result = h("span", { class: "help access-result", id: `test-result-${vendor}`, role: "status", "data-result": shown ? shown.result : "" }, ...(shown ? accessWords(shown) : []));
  if (!available) {
    button.disabled = true;
    result.textContent = SETTINGS.access_unavailable;
  }
  button.addEventListener("click", async () => {
    button.disabled = true;
    result.textContent = "Testing…";
    result.setAttribute("data-result", "");
    let answer;
    try {
      const response = await fetch(`/settings/vendors/${encodeURIComponent(vendor)}/test`, { method: "POST" });
      const body = await jsonOf(response);
      const words = refusalMessage(body);
      answer = response.ok && typeof body?.result === "string" && words
        ? { result: body.result, text: words, remedy: nonEmptyText(body.remedy), command: nonEmptyText(body.command), warnings: Array.isArray(body.warnings) ? body.warnings.filter((warning) => typeof warning === "string") : [] }
        : { result: "refused", text: words ?? UNEXPECTED_ANSWER };
    } catch {
      answer = { result: "refused", text: saveFlow.NO_APP_ANSWER };
    }
    accessResults.set(vendor, answer);
    result.replaceChildren(...accessWords(answer));
    result.setAttribute("data-result", answer.result);
    button.disabled = false;
  });
  return h("div", { class: "vendor-card-foot" }, button, h("span", { class: "help" }, "The test uses the saved settings and runs no model."), result);
}

function iamRow(setup, section) {
  const copy = h("button", { type: "button", id: `copy-${setup.vendor}` }, "Copy");
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(setup.command);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = "Copy failed";
    }
  });
  const element = h(
    "div",
    { class: "setting" },
    h("div", {}, h("span", { class: "setting-name" }, setup.label), h("span", { class: "help" }, setup.note)),
    h("div", { class: "command" }, h("code", {}, setup.command), copy),
  );
  searchable.push({ element, text: `${vendorName(setup.vendor)} ${setup.vendor} ${setup.label} sign-in login`.toLowerCase(), section, details: null });
  return element;
}

// The vendor row and the model row of a node's override, or null for a re-ask
// and a lane, which have none.
function overrideRows(node) {
  const vendor = node.vendor_key && rowOf(node.vendor_key);
  const model = node.model_key && rowOf(node.model_key);
  return vendor && model ? [vendor, model] : null;
}

// Whether a node runs on its override, as the loader reads it: its vendor row
// has a value. `runsOnOverride` applies the unsaved changes and the choice of
// "An override"; `savedOverride` reads the saved value.
const runsOnOverride = (node) =>
  Boolean(node.vendor_key) && (chosenOverrides.has(node.node) || pending(rowOf(node.vendor_key)) != null);
const savedOverride = (node) => Boolean(node.vendor_key) && rowOf(node.vendor_key).value != null;

// An override whose vendor the process environment or the model tier file
// sets: the page can change its vendor and its model, but not take it away.
function fixedOverride(node) {
  const vendor = rowOf(node.vendor_key);
  return vendor.source === "process" || vendor.source === "file" || (vendor.source === "page" && vendor.shipped != null);
}

const nodeOf = (name) => SETTINGS.nodes.rows.find((node) => node.node === name);

// The vendor and the model that a node runs on, with the unsaved changes
// applied. A re-ask runs on its critic's model.
function runsOn(node) {
  if (node.follows) return runsOn(nodeOf(node.follows));
  if (node.lane) return node.lane;
  const [vendor, model] = runsOnOverride(node) ? overrideRows(node) : [rowOf(node.tier_vendor_key), rowOf(node.tier_model_key)];
  return { vendor: pending(vendor), model: pending(model) };
}

// The line of a closed "Advanced: node overrides" panel: how many nodes have
// an override, and the review independence, with the unsaved changes applied.
function nodeSummary(part) {
  const count = SETTINGS.nodes.rows.filter((node) => node.lane || runsOnOverride(node)).length;
  const said = count === 0 ? "Each node runs on its tier's model." : count === 1 ? "1 node has an override." : `${count} nodes have an override.`;
  const independence = rowOf(SETTINGS.review_independence_row);
  return [said, independence ? ` Review independence: ${pending(independence) ?? NOT_SET}.` : "", ` ${part.summary}`].join("");
}

// "Runs on" of a node with override rows: its tier or an override. An
// override starts on the vendor and the model of the tier where the tier has
// a pair, and the person then changes them. A choice of the tier resets both
// rows.
function runsOnControl(node) {
  const rows = overrideRows(node);
  const label = (override) => (override ? OVERRIDE_CHOICE : node.tier_label);
  const now = runsOnOverride(node);
  const saved = savedOverride(node);
  if (fixedOverride(node)) {
    const where = rowOf(node.vendor_key).source === "process" ? "The process environment sets this override." : TIER_FILE_OVERRIDE;
    return [h("span", {}, label(true)), hint(where)];
  }
  const select = h("select", { id: `runs-on-${node.node}`, "aria-label": `${node.node} runs on` },
    [false, true].map((override) => h("option", { value: String(override), selected: override === now }, label(override))));
  select.addEventListener("change", () => {
    const override = select.value === "true";
    const tier = [rowOf(node.tier_vendor_key), rowOf(node.tier_model_key)];
    if (override) chosenOverrides.add(node.node);
    else chosenOverrides.delete(node.node);
    rows.forEach((row, at) => change(row, override ? pending(tier[at]) ?? "" : null));
    fill();
  });
  // A choice of "An override" with no pair to start from changes no row yet,
  // so it is not an unsaved change.
  if (now === saved || !rows.some((row) => changes.has(row.key))) return select;
  const undo = h("button", { type: "button", class: "link-button", id: `undo-runs-on-${node.node}`, "aria-label": `Undo: ${node.node} runs on` }, "Undo");
  undo.addEventListener("click", () => {
    for (const row of rows) changes.delete(row.key);
    chosenOverrides.delete(node.node);
    panel();
    fill();
    document.getElementById(select.id)?.focus();
  });
  return [select, h("div", { class: "setting-state" }, h("span", { class: "chip changed" }, "Unsaved"), h("span", {}, `Was ${label(saved)}`), undo)];
}

// A control of an override row, with its anchor for the save bar. The vendor
// row and the model row share one note, which the vendor row states.
const overrideField = (row, at) =>
  h("div", { id: anchorOf(row.key), "data-key": row.key }, control(row), stateLine(row), notes(row, at ? row.note : null), changedBy(row));

// One line for each LLM node: "Runs on", its tier or an override, and the
// vendor and the model that it runs on. An override shows a vendor choice and
// a model field. A re-ask follows its critic and has no control. A lane
// override comes only from the model tier file, and the page only shows it.
function nodeRows(section, details) {
  const nodes = SETTINGS.nodes;
  const where = nodes.file == null ? [] : [
    "A lane override has no row here: set it in ", h("code", {}, nodes.file), ", under ",
    h("code", {}, '[nodes."<node>"]'), ".",
  ];
  const refusal = nodes.refusal != null && nodes.refusal !== SETTINGS.error ? h("code", {}, nodes.refusal) : null;
  const intro = nodes.refusal == null
    ? "Each node runs on its tier's model, or on an override of its own. "
    : ["The lane rows show when the loader takes the model tier file. ", refusal, " "];
  const table = h(
    "table",
    { class: "node-table" },
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Node"), h("th", { scope: "col" }, "Runs on"), h("th", { scope: "col" }, "Model"))),
    h("tbody", {}, nodes.rows.map((node) => {
      const shown = runsOn(node);
      const rows = overrideRows(node);
      let source;
      if (node.follows) source = hint("Follows ", h("code", {}, node.follows), ".");
      else if (node.lane) source = [h("span", {}, OVERRIDE_CHOICE), hint(TIER_FILE_OVERRIDE)];
      else source = runsOnControl(node);
      const model = rows && runsOnOverride(node) ? rows.map(overrideField) : [`${shown.vendor == null ? NOT_SET : vendorName(shown.vendor)} · `, h("code", {}, shown.model ?? NOT_SET)];
      const line = h(
        "tr",
        { "data-node": node.node },
        h("th", { scope: "row" }, h("code", {}, node.node)),
        h("td", {}, source),
        h("td", {}, model),
      );
      searchable.push({ element: line, text: `${node.node} ${shown.vendor == null ? "" : `${vendorName(shown.vendor)} ${shown.vendor}`} ${shown.model ?? ""}`.toLowerCase(), section, details });
      return line;
    })),
  );
  return [hint(intro, where), table];
}

function suggestionLists() {
  const lists = document.getElementById("suggestion-lists");
  lists.replaceChildren(
    ...SETTINGS.rows.filter((row) => row.suggestions).map((row) =>
      h("datalist", { id: suggestionsId(row) }, row.suggestions.map((value) => h("option", { value }))),
    ),
    ...Object.entries(SETTINGS.models).map(([vendor, models]) =>
      h("datalist", { id: `models-${vendor}` }, models.map((model) => h("option", { value: model }))),
    ),
    ...Object.entries(SETTINGS.image_models).map(([vendor, models]) =>
      h("datalist", { id: `image-models-${vendor}` }, models.map((model) => h("option", { value: model }))),
    ),
  );
}

const currentFilter = () => document.getElementById("settings-search").value.toLowerCase();

// A draw replaces each control, so the focus goes back to the new control of
// the same id, and a text field keeps its caret.
function focusPlace() {
  const focused = document.activeElement;
  if (!focused?.id || !document.getElementById("settings-sections").contains(focused)) return null;
  return { id: focused.id, start: focused.selectionStart, end: focused.selectionEnd };
}
function focusAgain(place) {
  const control = place && document.getElementById(place.id);
  if (!control) return;
  control.focus();
  if (place.start != null && control.selectionStart != null) control.setSelectionRange(place.start, place.end);
}

// The steps of a new install, where no tier names a vendor yet, at the top
// of the Models and vendors section.
function newInstallNote() {
  if (SETTINGS.engine !== "no_vendor") return null;
  return h(
    "div",
    { id: "new-install", class: "saved" },
    h("b", {}, "Choose the models of this install. "),
    "Choose a vendor and a model for each tier. In the card of each vendor below the tiers, give the credentials of the vendor. Then click Check and save. After the save, click Test connection to check the credentials with the vendor.",
  );
}

// Draw each section and its parts, then apply the search.
function fill() {
  const place = focusPlace();
  stateLines.clear();
  numberFields.clear();
  searchable = [];
  warnings = [];
  const sections = SETTINGS.sections.map((section) => {
    const status = section.status ? h("p", { class: "status", id: `status-${section.id}` }, section.status) : null;
    const element = h(
      "section",
      { class: "settings-section", id: section.id, "aria-labelledby": `heading-${section.id}` },
      h("h2", { id: `heading-${section.id}` }, section.heading),
      h("p", { class: "lead" }, section.lead, section.link ? [" ", h("a", { id: `link-${section.id}`, href: section.link.path }, section.link.words)] : null),
      status,
      section.id === "models" ? newInstallNote() : null,
    );
    // The search finds the status line by the heading and the words of the line.
    if (status) searchable.push({ element: status, text: `${section.heading} ${section.status}`.toLowerCase(), section: element, details: null });
    for (const part of SETTINGS.parts.filter((entry) => entry.section === section.id)) {
      element.append(...[parts[part.kind](part, element)].flat().filter(Boolean));
    }
    return element;
  });
  document.getElementById("settings-sections").replaceChildren(...sections);
  search(sections);
  focusAgain(place);
}

// The search hides each block that does not match, and each section with no
// match, and opens each closed disclosure that holds a match.
function search(sections) {
  const filter = currentFilter();
  const shown = new Set();
  const opened = new Set();
  for (const entry of searchable) {
    const match = !filter || entry.text.includes(filter);
    entry.element.hidden = !match;
    if (match) shown.add(entry.section);
    if (match && entry.details) opened.add(entry.details);
  }
  if (filter) {
    for (const entry of searchable) if (entry.details) entry.details.open = opened.has(entry.details);
  }
  for (const section of sections) section.hidden = Boolean(filter) && !shown.has(section);
  document.getElementById("no-match").hidden = !filter || shown.size > 0;
}

// The count of unsaved changes of each section, on its entry in the Settings
// menu.
function menuCounts() {
  const menu = document.getElementById("admin-menu");
  if (!menu) return;
  const counts = new Map();
  for (const key of changes.keys()) {
    const section = rowOf(key).section;
    counts.set(section, (counts.get(section) ?? 0) + 1);
  }
  for (const link of menu.querySelectorAll("a")) {
    const section = link.hash.slice(1);
    if (!section) continue;
    link.querySelector(".chip")?.remove();
    const count = counts.get(section);
    if (count) link.append(h("span", { class: "chip changed" }, String(count), h("span", { class: "sr-only" }, " unsaved")));
  }
}

// The number of unsaved changes: each changed row and each removal.
const unsavedCount = () => changes.size + removals.size;

// The save bar: it shows while a change waits, and names each change as a link
// to its row.
function panel() {
  const list = document.getElementById("changes-list");
  list.replaceChildren();
  for (const key of changes.keys()) {
    const row = rowOf(key);
    const item = h("li", { "data-key": key }, h("a", { href: `#${anchorOf(key)}` }, row.label));
    if (!visible(row)) {
      item.append(" (inactive: this edit stays pending and is not in this save) ");
      const discardEdit = h("button", { type: "button", class: "link-button",
        "aria-label": `Discard edit for ${row.label}` }, "Discard this edit");
      discardEdit.disabled = saving;
      discardEdit.addEventListener("click", () => {
        changes.delete(key);
        fill();
        panel();
      });
      item.append(discardEdit);
    }
    list.append(item);
  }
  const saveable = [...changes.keys()].filter((key) => visible(rowOf(key))).length + removals.size;
  for (const key of removals) list.append(h("li", { "data-key": key }, REMOVE_THE_LINE, h("code", {}, key)));
  const count = unsavedCount();
  document.getElementById("change-count").textContent = leaveGuard.unsavedText(count);
  document.getElementById("save-bar").hidden = count === 0 && document.getElementById("save-errors").hidden;
  document.getElementById("save-changes").disabled = saving || saveable === 0;
  document.getElementById("discard-changes").disabled = saving || count === 0;
  menuCounts();
  leaveGuard.update();
}

// What a refusal of review independence shares, in the words of the page.
const sharedWords = {
  model: (sides) => `${sides} run on one model.`,
  source_vendor: (sides) => `${sides} run models from one source vendor.`,
  unknown_source_vendor: (sides) => `${sides} may share a source vendor: the source vendor of one model is not known.`,
};

// The words of a side that the page does not know.
const notIndependent = (sides) => `${sides} are not independent.`;

// One short line for each framework, from the breaches that the loader found
// (katra.model_tiers.Breach): what its nodes share, by side, and the fix.
function breachLines(breaches) {
  return [...Map.groupBy(breaches, (breach) => breach.framework).values()].map((group) => {
    const { critic } = group[0];
    const said = [...Map.groupBy(group, (breach) => breach.shared)].map(([shared, same]) =>
      (Object.hasOwn(sharedWords, shared) ? sharedWords[shared] : notIndependent)(`${same.map((breach) => breach.analysis).join(", ")} and ${critic}`));
    return `${said.join(" ")} Give ${critic} an override, or set review independence to shared.`;
  });
}

// The lines that a refusal shows on its row.
const rowLines = (entry) =>
  Array.isArray(entry.breaches) && entry.breaches.length ? breachLines(entry.breaches) : [refusalMessage(entry) ?? saveFlow.INVALID_SETTING];

// The keys of the rows that show an error, in the order of the last draw,
// which gives each drawn row a state line.
const errorRows = () => [...stateLines.keys()].filter((key) => rowErrors.has(key));

// The save-error box. A refusal on a row shows only on its row: the box
// counts those rows and links to the first. A refusal with no row shows in
// full.
function showErrors(errors) {
  const rows = errorRows();
  const fix = rows.length
    ? h("p", {}, rows.length === 1 ? "Fix 1 row: " : `Fix ${rows.length} rows. The first: `, h("a", { href: `#${anchorOf(rows[0])}` }, rowOf(rows[0]).label), ".")
    : null;
  saveFlow.showErrors("The settings were not saved.", errors.filter((entry) => !rowErrors.has(entry.key)), fix);
}

// The refusal of a check or a save: each error that names a shown row lands
// on that row, and the box lists the rest.
function showRefusal(errors) {
  for (const entry of errors) {
    const row = typeof entry.key === "string" ? rowOf(entry.key) : null;
    if (row && visible(row)) rowErrors.set(entry.key, [...(rowErrors.get(entry.key) ?? []), ...rowLines(entry)]);
  }
  if (rowErrors.size) fill();
  // A row that the draw did not show gives its refusal to the box.
  const shown = new Set(errorRows());
  for (const key of [...rowErrors.keys()]) if (!shown.has(key)) rowErrors.delete(key);
  showErrors(errors);
}

// What the confirmation of a save shows of a value, or null for a key row or
// the logo row that the save does not change. A key and a logo show only what
// the check says the save does to their row (settings_save.HiddenChange),
// never a value.
const keyWords = { set: "saved", replaced: "replaced", removed: "deleted" };
const valueText = (row, value) => (value == null || value === "" ? row.unset ?? NOT_SET : shownText(row, value));
function changeText(row, value, keyChange) {
  if (row.secret || row.image) return Object.hasOwn(keyWords, keyChange) ? `${row.label}: ${keyWords[keyChange]}` : null;
  return `${row.label}: ${valueText(row, row.value)} → ${valueText(row, value === null ? row.shipped : value)}`;
}

// The changes of the confirmation of a save that the check passed: each
// change with its old and its new value, and beside it the effect that the
// check found. The page states only the effects in the answer of the check;
// the words of "uncertified" come with the answer of the check.
function confirmItems(sentChanges, sentRemovals, checked) {
  const uncertified = new Set(checked.uncertified);
  const items = [...sentChanges].map(([key, value]) => [key, changeText(rowOf(key), value, checked.key_changes[key])])
    .filter(([, text]) => text !== null)
    .map(([key, text]) => h("li", {}, text, uncertified.has(key) ? h("small", { class: "hint effect" }, checked.uncertified_note) : null));
  for (const key of sentRemovals) items.push(h("li", {}, REMOVE_THE_LINE, h("code", {}, key)));
  return items;
}

// The words of a save that passed. A save that starts the engine links to
// the form of a new analysis.
function showSaved(started) {
  const box = document.getElementById("save-status");
  box.replaceChildren(
    changes.size || removals.size
      ? "Saved the active settings. Edits to inactive settings are still pending. "
      : "Saved. ",
    ...(started
      ? [`${brandName()} is ready to run an analysis. `, h("a", { id: "start-analysis", href: "/" }, "Start an analysis")]
      : ["The next analysis uses the new settings, and an analysis that runs now finishes on the old ones."]),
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
    const field = numberFields.get(key);
    const error = field ? markNumber(row, field.input, field.note) : numberError(row, value);
    if (error) {
      invalidNumbers.set(key, error);
      numericErrors.push({ message: `${row.label}: ${error}` });
    }
  }
  if (numericErrors.length) {
    document.getElementById("settings-search").value = "";
    fill();
    showErrors(numericErrors);
    return;
  }
  const layout = document.getElementById("settings-sections");
  const unknown = document.getElementById("unknown-lines");
  // The logo goes in its own field: the base64 of the file, or null for the
  // default icon (webapp/settings_save.py).
  const body = { revision: SETTINGS.revision, changes: Object.fromEntries([...sentChanges].filter(([key]) => !rowOf(key).image)), remove: [...sentRemovals] };
  for (const [key, value] of sentChanges) if (rowOf(key).image) body.logo = value === null ? null : logoUpload;
  await saveFlow.run({
    button: document.getElementById("save-changes"),
    busy: (on) => {
      saving = on;
      layout.inert = on;
      unknown.inert = on;
      if (on) layout.setAttribute("aria-busy", "true");
      else layout.removeAttribute("aria-busy");
      panel();
      if (!on) return;
      document.getElementById("save-errors").hidden = true;
      document.getElementById("save-status").hidden = true;
      rowErrors.clear();
    },
    checkUrl: "/settings/check",
    saveUrl: "/settings",
    body,
    readsCheck: (checked) => Array.isArray(checked.uncertified) && typeof checked.key_changes === "object" && checked.key_changes !== null,
    items: (checked) => confirmItems(sentChanges, sentRemovals, checked),
    readsSave: (payload) => typeof payload?.settings === "object" && payload.settings !== null,
    saved: (payload) => {
      const started = SETTINGS.engine !== "ready" && payload.settings.engine === "ready";
      SETTINGS = payload.settings;
      chosenOverrides.clear();
      for (const key of sentChanges.keys()) changes.delete(key);
      for (const key of sentRemovals) removals.delete(key);
      logoUpload = null;
      invalidNumbers.clear();
      render();
      showSaved(started);
    },
    refused: showRefusal,
    again: save,
  });
}

function discard() {
  if (saving) return;
  changes.clear();
  removals.clear();
  retype.clear();
  invalidNumbers.clear();
  chosenOverrides.clear();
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
      said.textContent = saveFlow.NO_APP_ANSWER;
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
    const { words, place } = SETTINGS.failure;
    banner.append(
      h("b", {}, `${brandName()} is not ready. `),
      `${words} No analysis can run until you correct it.`,
      ...(place ? [h("div", {}, "Open ", h("a", { id: "repair-link", href: place.path }, place.words), " and correct it.")] : []),
      h("details", {}, h("summary", {}, "The message of the error"), h("code", {}, SETTINGS.error)),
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
            document.getElementById("save-status").hidden = true;
            panel();
          });
          return h("li", {}, h("code", {}, row.key), " ", button);
        }),
      ),
    );
  }
}

function render() {
  environmentShown = new Set(SETTINGS.environment_shown);
  banners();
  suggestionLists();
  fill();
  panel();
}

// The entry of the section at the top of the window carries
// aria-current="location" in the Settings menu.
function markSectionInView() {
  const menu = document.getElementById("admin-menu");
  if (!menu) return;
  const sections = [...document.querySelectorAll(".settings-section:not([hidden])")];
  const current = sections.filter((section) => section.getBoundingClientRect().top <= innerHeight / 3).pop() ?? sections[0];
  for (const link of menu.querySelectorAll("a")) {
    if (current && link.hash === `#${current.id}`) link.setAttribute("aria-current", "location");
    else if (link.getAttribute("aria-current") === "location") link.removeAttribute("aria-current");
  }
}

// The save dock (the save status and the save bar) covers the bottom of the
// window, so the page keeps its height clear when it scrolls a row into view:
// a row that a link or the focus reaches stays above the dock.
const saveDock = document.getElementById("save-dock");
new ResizeObserver(() => document.documentElement.style.setProperty("--save-dock-height", `${saveDock.offsetHeight}px`)).observe(saveDock);
document.getElementById("settings-search").addEventListener("input", () => fill());
document.getElementById("save-changes").addEventListener("click", save);
document.getElementById("discard-changes").addEventListener("click", discard);
leaveGuard.watch(unsavedCount);
render();
if (document.getElementById("admin-menu")) {
  markSectionInView();
  addEventListener("scroll", () => requestAnimationFrame(markSectionInView), { passive: true });
}
// A page with recent-login writes asks for the login at open (ADR 0139).
recentLogin.atOpen(SETTINGS);
// A typed key stays out of the kept spot: its row asks for the key again. A
// removal of a key holds no key, so it stays. The page puts back only a
// change of a row that it can change, a removal of a line that the store
// holds, and an override of a node that it lists.
const changeable = (row) => Boolean(row) && row.mark === "changes" && row.source !== "process";
// A chosen logo file stays out of the kept spot too, and the page does not ask
// for it again.
const typedKey = ([key, value]) => (rowOf(key).secret || rowOf(key).image) && value !== null;
recentLogin.keep({
  account: SETTINGS.login_account,
  revision: () => SETTINGS.revision,
  edits: () => (unsavedCount() || retype.size ? {
    changes: [...changes].filter((entry) => !typedKey(entry)),
    removals: [...removals],
    overrides: [...chosenOverrides],
    retype: [...new Set([...retype, ...[...changes].filter(typedKey).map(([key]) => key)])],
  } : null),
  apply: (kept) => {
    const list = (value) => (Array.isArray(value) ? value : []);
    for (const entry of list(kept.changes)) {
      if (!Array.isArray(entry)) continue;
      const [key, value] = entry;
      const row = typeof key === "string" ? rowOf(key) : null;
      if (changeable(row) && (typeof value === "string" || value === null) && !typedKey(entry)) changes.set(key, value);
    }
    for (const key of list(kept.removals)) {
      if (SETTINGS.unknown.some((row) => row.key === key)) removals.add(key);
    }
    for (const node of list(kept.overrides)) {
      if (nodeOf(node)) chosenOverrides.add(node);
    }
    for (const key of list(kept.retype)) {
      const row = typeof key === "string" ? rowOf(key) : null;
      if (changeable(row) && row.secret) retype.add(key);
    }
    render();
    return [...retype].map((key) => rowOf(key).label);
  },
  resume: save,
});
