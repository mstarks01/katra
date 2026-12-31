const lines = id => el(id).value.split("\n").map(s => s.trim()).filter(Boolean);

// The case on the stage, the rail as the server last described it, the
// pending save, and which way a contribution leaves.
let current = null;
// A record or a contribution in flight keeps its button off, whatever the
// marks or the stage draw meanwhile.
let finishing = false;
let submitting = false;
let rows = [];
let queued = 0;
let contributionMode = "browser";
// The press that owns the stage, and the last read of the rail, of the
// results stage and of the preview. An answer to an older one is dropped.
let turn = 0;
let railAsked = 0;
let stageAsked = 0;
let previewAsked = 0;

function hide(id) { el(id).classList.add("hidden"); }
function reveal(id) { el(id).classList.remove("hidden"); }

// What the reader does after a request that failed.
const TRY_AGAIN = "Try again.";
// The finish button of a case with no record, and of a recorded case.
const RECORD_REVIEW = "Record review";
const SAVE_CHANGES = "Save changes";
const headers = {"Content-Type": "application/json", "X-Sitting-Token": TOKEN};

function post(path, body) {
  return fetch(path, {method: "POST", headers: headers, body: JSON.stringify(body)});
}

// What one answer gives the page. An answer that is ok gives its `body`. Each
// other answer gives a sentence in `problem`: the `detail` of a refusal of the
// app, `fallback` for a refusal that is not the app's JSON, and the
// interrupted sentence for a request that did not arrive or an ok answer that
// is not JSON. `again` says what the reader does next. `byApp` says that the
// app itself refused. `stale` is true where it refused a write that is older
// than the draft, and `held` then gives the draft.
async function answerOf(request, fallback, again = TRY_AGAIN) {
  const interrupted = {problem: "The connection was interrupted. " + again};
  let res;
  try {
    res = await request;
  } catch {
    return interrupted;
  }
  const body = await jsonOf(res);
  if (res.ok) return body === null ? interrupted : {body};
  const byApp = typeof body?.detail === "string";
  return {
    refused: true, byApp, stale: body?.stale === true, held: body?.held,
    problem: byApp ? body.detail : fallback,
  };
}

const fieldsNow = () => ({
  marks: marksNow(), missing: lines("missing"), notes: el("notes").value,
});
// The fields as one text, to compare two sets of them.
const textOf = ({marks, missing, notes}) => JSON.stringify([marks, missing, notes]);

// The text that each write leaves in the draft. A path with no row changes no
// field.
const LEAVES = {
  "/api/draft": textOf,
  "/api/finish": textOf,
  "/api/reset": () => textOf({marks: {}, missing: [], notes: ""}),
};

// What this page knows of the draft of each case:
//   revision  the revision that the next write sends
//   texts     each text that the draft can hold. A write adds its own when it
//             goes. An answer that lands leaves that one, a refusal takes it
//             away, and a lost answer leaves them all.
//   refusal   the answer of the app that refused the last write, or null
//   last      the last write. The writes of one case go one at a time.
const drafts = new Map();

function draftOf(id) {
  if (!drafts.has(id)) drafts.set(id, {revision: 0, texts: [], refusal: null, last: null});
  return drafts.get(id);
}

// Send one write of a case, once the write before it has its answer. `body`
// gives the fields when the write goes, so a write that waited sends what the
// page holds then. After a lost answer, a `stale` refusal can come from the
// page's own write: where the draft holds a text that this page knows, the page
// takes its revision and sends the write again.
function write(id, path, body, ...words) {
  const held = draftOf(id);
  const before = held.last;
  const send = async () => {
    const fields = body(held.revision);
    const known = held.texts;
    const left = path in LEAVES ? [LEAVES[path](fields)] : [];
    held.texts = [...known, ...left];
    const answer = await answerOf(post(path, {case: id, ...fields}), ...words);
    if (answer.body) held.revision = answer.body.revision;
    if (answer.body) held.texts = left.length ? left : known;
    if (answer.byApp) held.texts = known;
    held.refusal = answer.byApp ? answer : null;
    return answer;
  };
  held.last = (async () => {
    await before;
    const answer = await send();
    const lost = held.texts.length > 1;
    if (!answer.stale || !lost || !held.texts.includes(textOf(answer.held))) return answer;
    held.revision = answer.held.revision;
    held.texts = [textOf(answer.held)];
    return send();
  })();
  return held.last;
}

// Every field in part two saves on a short delay, and the walk flushes before
// it moves, so what leaves the stage is already on disk.
function queueSave() {
  clearTimeout(queued);
  queued = setTimeout(saveDraft, 600);
}

// The draft that the stage shows, or null where the stage shows no part two.
let draft = null;
let saving = null;

// The stage holds an edit where the draft can hold another text than the page.
const edited = () => draft !== null && draft.texts.some(text => text !== textOf(fieldsNow()));

// The fields of the stage are the ones that the draft holds.
function loaded(id) {
  draft = draftOf(id);
  draft.texts = [textOf(fieldsNow())];
  draft.refusal = null;
}

const NOT_SAVED = "Your draft did not save. ";

// Resolves to whether the stage holds nothing unsaved. The saves go one at a
// time, and an edit made during a save goes in the next one. A save that fails
// says so beside the record button and keeps the edit for the next save. The
// next save that lands takes the sentence away. After a `stale` refusal no save
// goes until the reader opens a case again, so the refusal and the text of the
// reader stay on the page.
function saveDraft() {
  clearTimeout(queued);
  if (saving) return saving;
  if (!edited()) return Promise.resolve(true);
  if (draft.refusal?.stale) return Promise.resolve(false);
  saving = sendSaves(current).finally(() => { saving = null; });
  return saving;
}

async function sendSaves(id) {
  while (edited()) {
    const {body: d, problem} = await write(
      id, "/api/draft", revision => ({revision, ...fieldsNow()}), TRY_AGAIN);
    if (problem) { el("saveStatus").textContent = NOT_SAVED + problem; return false; }
    if (el("saveStatus").textContent.startsWith(NOT_SAVED)) el("saveStatus").textContent = "";
    // A record or a reset whose answer was lost shows here first.
    if (recorded() !== (d.state === "finished")) {
      finishedNow(!recorded());
      loadRail();
    }
  }
  return true;
}

// --- The rail --------------------------------------------------------------

// The state and the label both come off `/api/review-states`. The page keys
// on the state — the vocabulary the rail already speaks — and spells no label
// of its own, so a label the server changes changes nothing here. `DONE`, the
// states that need nothing more, comes from the server with the page.

// The one state whose row does not press and carries a reason for it. Spelled
// once, because the mark that draws it and the sentence that explains it have
// to be about the same row.
const ERROR = "error";
// The step after a load that failed.
const OPEN_AGAIN = "Open the case again.";
// The message where the case did not load.
const CASE_NOT_LOADED = "The case did not load. Open it again.";

function railSymbol(state) {
  if (DONE.includes(state)) return ["✓", "complete"];
  if (state === "draft") return ["…", "progressing"];
  if (state === ERROR) return ["!", "error"];
  return ["", "pending"];
}

// What a row says past its title: the state, and the reason where there is
// one. Written once, so the tooltip, the accessible name and the visible
// reason cannot say three different things about one row.
function railStatus(row) {
  return row.review.label + (row.status ? " — " + row.status : "");
}

function railRow(row) {
  const item = document.createElement("li");
  item.dataset.case = row.case;
  const status = railStatus(row);
  item.title = status;
  const [symbol, cls] = railSymbol(row.review.state);
  const icon = h("span", { class: "state-icon " + cls }, symbol);
  icon.setAttribute("aria-hidden", "true");
  const name = row.number + "  " + row.title;
  const label = h("span", { class: "label" }, name);
  // A row that will not press has to say why in the row, and not only in the
  // tooltip. A keyboard, a touch screen or a screen reader cannot read a
  // tooltip.
  if (row.review.state === ERROR && row.status) {
    label.append(h("span", { class: "reason" }, row.status));
  }
  const readonly = row.state === "signed";
  const clickable = row.pressable || readonly;
  const open = row.pressable ? () => openCase(row.case) : readonly ? () => openReadOnly(row.case) : null;
  item.append(h(clickable ? "button" : "span", {
    class: clickable ? "row" : "row dead",
    "aria-label": name + " — " + status + (readonly ? " — read only" : ""),
    on: open && { click: open },
  }, icon, label));
  return item;
}

// A refusal is said where the count would go, rather than left as a page
// that reads "reading the cases…" forever.
async function getJson(path, withToken = false) {
  const {body, problem} = await answerOf(
    fetch(path, withToken ? {headers: headers} : {}),
    "The review did not load. Reload the page.", "Reload the page.");
  if (problem) throw new Error(problem);
  return body;
}

async function loadRail() {
  const asked = ++railAsked;
  let d, states;
  try {
    [d, states] = await Promise.all([getJson("/api/rail"), getJson("/api/review-states")]);
  } catch (err) {
    if (asked === railAsked) el("left").textContent = err.message;
    return {};
  }
  if (asked !== railAsked) return {};
  rows = d.cases.map(r => ({...r, review: states.states[r.case]}));
  const remaining = rows.filter(r => !DONE.includes(r.review.state)).length;
  el("left").textContent = remaining + " remaining";
  el("cases").replaceChildren(...rows.map(railRow));
  el("start").disabled = !firstToDo();
  el("toSubmit").textContent = "Review results — " + d.ready + " ready";
  el("toSubmit").classList.toggle("hidden", !d.ready);
  select(current);
  return d;
}

function select(id) {
  for (const item of el("cases").children) {
    item.classList.toggle("current", item.dataset.case === id);
  }
}

// The cases the walk steps over: the rail's pressable rows, in rail order,
// which is the same list the server resolves a request against.
function walkable() {
  return rows.filter(row => row.pressable);
}

function firstToDo() {
  return rows.find(r => r.pressable && r.review.state === "todo");
}

function updateWalk(id) {
  const list = walkable();
  const i = list.findIndex(r => r.case === id);
  const text = i >= 0 ? "Case " + (i + 1) + " of " + list.length : "";
  el("progressTop").textContent = text;
  el("progressBottom").textContent = text;
  const disabled = i <= 0;
  el("previous").disabled = disabled;
  el("previousBottom").disabled = disabled;
}

function step(delta) {
  const at = rows.findIndex(r => r.case === current);
  for (let i = at + delta; i >= 0 && i < rows.length; i += delta) {
    if (rows[i].pressable) {
      openCase(rows[i].case);
      return;
    }
  }
  if (delta > 0) openSubmit();
}

function closeGuide() {
  hide("guide");
  el("helpToggle").setAttribute("aria-expanded", "false");
}

// --- The stage ---------------------------------------------------------------

// The gate re-arms per case, so a case arriving on the stage arrives blind.
function blank() {
  el("partOne").textContent = "loading…";
  el("waiting").classList.add("hidden");
  el("partTwo").replaceChildren();
  el("frameworkPicker").replaceChildren();
  for (const id of ["own", "missing", "notes"]) el(id).value = "";
  el("summary").textContent = "";
  el("markCounts").textContent = "";
  el("finish").disabled = true;
  el("finishHint").textContent = "";
  el("saveStatus").textContent = "";
  el("own").readOnly = false;
  el("lock").disabled = true;
  el("finish").textContent = RECORD_REVIEW;
  reveal("placeholder");
  for (const id of ["two", "done"]) hide(id);
}

// A case a merged sitting covers in part. The sets it answered arrive marked,
// and the reader is told which set is theirs, so a locked list and a page of
// marks they did not make are not a surprise.
function waiting(d) {
  const partial = d.covered.length && d.waiting.length;
  el("waiting").classList.toggle("hidden", !partial);
  el("waiting").textContent = partial
    ? "A merged review already covers " + d.covered.join(", ") + ". The list and"
      + " those marks ride forward locked; only " + d.waiting.join(", ")
      + " waits for your marks."
    : "";
}

// The text moved under a read in progress. It names files and no more.
function warn(files) {
  el("moved").classList.toggle("hidden", !files.length);
  el("moved").textContent = files.length
    ? "These files changed since you opened this case: " + files.join(", ")
      + ". Read them again and decide whether your answers still apply."
    : "";
}

// Save the draft, then take the turn of a press. The last press owns the
// stage, so an earlier press gets null. `turn` rises only where the stage
// changes: a press whose draft save fails gets null, and the stage stays on
// its case with what the reader wrote. An edit that the app refuses can fail
// at each press, so the reader may leave without it.
let pressed = 0;
async function takeTurn() {
  const press = ++pressed;
  const clear = await saveDraft() || (draft?.refusal && await leaveUnsaved());
  if (!clear || press !== pressed) return null;
  draft = null;
  return ++turn;
}

const leaveUnsaved = () => confirmAction({
  title: "Leave this case without your last changes?",
  body: "The service did not save your last changes on this page. Copy your text"
    + " first if you want to keep it.",
  action: "Leave without them",
});

// Whether the stage left the case of a press. `turn` rises with each change
// of the stage, and `current` names the case that the stage shows.
const movedOn = (id, mine) => current !== id || mine !== turn;

async function openCase(id) {
  const mine = await takeTurn();
  if (mine === null) return;
  current = id;
  select(id);
  blank();
  closeGuide();
  hide("empty");
  hide("submitStage");
  hide("readOnly");
  reveal("case");
  updateWalk(id);
  // A write of this case still in flight changes what the case holds.
  await drafts.get(id)?.last;
  if (mine !== turn) return;
  const {body: d, problem} = await answerOf(
    fetch("/api/part-one?case=" + encodeURIComponent(id), {headers: headers}),
    CASE_NOT_LOADED, OPEN_AGAIN);
  if (mine !== turn) return;
  if (problem) { el("partOne").textContent = problem; return; }
  draftOf(id).revision = d.revision;
  el("caseTitle").textContent = d.title;
  layout(el("partOne"), d.blocks);
  warn(d.moved);
  waiting(d);
  // A case takes one own list. Where a draft holds one — the reader's own, or
  // the one a merged sitting carries forward — the box comes back filled and
  // locked and the sets open.
  if (d.own_list === null) return;
  el("own").value = d.own_list.join("\n");
  el("missing").value = d.missing.join("\n");
  el("notes").value = d.notes;
  lock();
  finishedNow(d.state === "finished");
  await showSets(id, mine);
  if (mine !== turn) return;
  setMarks(d.marks);
  loaded(id);
}

async function openReadOnly(id) {
  const mine = await takeTurn();
  if (mine === null) return;
  current = id;
  select(id);
  closeGuide();
  hide("empty");
  hide("case");
  hide("submitStage");
  reveal("readOnly");
  const {body: d, problem} = await answerOf(
    fetch("/api/read-only?case=" + encodeURIComponent(id)),
    CASE_NOT_LOADED, OPEN_AGAIN);
  if (mine !== turn) return;
  if (problem) { el("readOnlyDocument").textContent = problem; return; }
  el("readOnlyTitle").textContent = d.title;
  el("readOnlyMeta").textContent = "Reviewed by " + d.reviewed_by + " · " + d.date;
  layout(el("readOnlyPartOne"), d.blocks);
  el("readOnlyDocument").textContent = d.document;
}

async function openSubmit() {
  const mine = await takeTurn();
  if (mine === null) return;
  current = null;
  select(null);
  closeGuide();
  hide("empty");
  hide("case");
  hide("readOnly");
  reveal("submitStage");
  await loadStage();
}

// --- The case, laid out --------------------------------------------------------
//
// Case prose is data, so it lands through textContent rather than through any
// markup. Every builder below writes its own elements and puts the case's own
// words inside them, so a sentence spelling a tag arrives as those characters.

function sourceBlock(block, named) {
  const card = h("div", { class: "card" });
  // The section above already names a lone source. A second source is a
  // different document, so there its label is the only thing telling them apart.
  if (named) {
    const head = h("div", { class: "head" });
    head.append(h("h4", {}, block.label));
    card.append(head);
  }
  card.append(h("pre", { class: "verbatim" }, block.text));
  return card;
}

function tableBlock(block) {
  const out = document.createDocumentFragment();
  const table = h("table");
  const thead = h("thead");
  const hr = h("tr");
  const tbody = h("tbody");
  for (const header of block.headers) hr.append(h("th", {}, header));
  thead.append(hr);
  for (const row of block.rows) {
    const tr = h("tr");
    for (const cell of row) tr.append(h("td", {}, cell));
    tbody.append(tr);
  }
  table.append(thead, tbody);
  const scroll = h("div", { class: "scroll" });
  scroll.append(table);
  out.append(h("h3", {}, block.caption), scroll);
  return out;
}

function termsBlock(block) {
  const out = document.createDocumentFragment();
  const list = h("ul", { class: "terms" });
  out.append(h("h3", {}, block.caption));
  if (block.hint) out.append(h("p", { class: "hint" }, block.hint));
  for (const item of block.items) {
    const li = h("li");
    li.append(h("code", { class: "id" }, item.term), " — ", item.text);
    list.append(li);
  }
  out.append(list);
  return out;
}

// One builder per block kind, keyed rather than branched.
const BLOCKS = {source: sourceBlock, table: tableBlock, terms: termsBlock};

function layout(box, blocks) {
  box.replaceChildren();
  const named = blocks.filter(b => b.kind === "source").length > 1;
  for (const block of blocks) {
    const build = BLOCKS[block.kind];
    if (build) box.append(build(block, named));
    else box.append(h("p", { class: "note" }, "This page cannot display part of this case."));
  }
}

function fieldRow(row) {
  const li = h("li");
  row.forEach((field, n) => {
    if (n) li.append(" · ");
    if (field.label) li.append(h("span", { class: "lbl" }, field.label));
    field.values.forEach((v, i) => {
      if (i) li.append(", ");
      li.append(field.code ? h("code", { class: "id" }, v) : document.createTextNode(v));
    });
  });
  return li;
}

// The standard's own sentence for a record that names one, closed until the
// reader opens it. The claim stays the anchor; the sentence is what the
// reader rules the claim against, and the summary says what opens so the
// reader knows the words are there.
function standardText(standard) {
  const details = h("details", { class: "standard" });
  details.append(h("summary", {}, "Show the " + standard.label));
  details.append(h("p", { class: "quote" }, standard.text));
  details.append(h("p", { class: "aside" }, standard.source));
  return details;
}

function recordCard(record, target, values, answered, framework) {
  const card = h("div", { class: "card rec" });
  const head = h("div", { class: "head" });
  head.append(h("span", { class: "num" }, record.label));
  if (record.identifier) head.append(h("code", { class: "id" }, record.identifier));
  head.append(h("h4", {}, record.title));
  card.append(head);
  if (record.standard) card.append(standardText(record.standard));
  if (record.fields.length) {
    const list = h("ul", { class: "fields" });
    for (const row of record.fields) list.append(fieldRow(row));
    card.append(list);
  }
  if (!target) {
    card.append(h("p", { class: "aside" }, "No mark is available for this recorded claim."));
    return card;
  }
  // Two claims the identity rule calls one finding share one target, and the
  // second card says so rather than offering a second select.
  const first = answered.get(target.fingerprint);
  if (first !== undefined) {
    card.append(h("p", { class: "aside" }, "The same finding as " + first + " above, so the mark there answers this too."));
    return card;
  }
  answered.set(target.fingerprint, record.label);
  const markMenu = document.createElement("select");
  markMenu.dataset.finding = target.fingerprint;
  markMenu.dataset.framework = framework;
  for (const value of ["", ...values]) {
    const o = document.createElement("option");
    o.value = value;
    o.textContent = value ? value[0].toUpperCase() + value.slice(1) : "—";
    markMenu.append(o);
  }
  const mark = h("div", { class: "mark" });
  mark.append(h("span", { class: "hint" }, "Your mark"), markMenu);
  card.append(mark);
  return card;
}

// A framework's checkbox, under its display name, shows or hides its set. It
// changes nothing about the record: every finding in every set still needs a
// mark before the press.
function frameworkChoice(name, shownName, details) {
  const label = h("label");
  const input = document.createElement("input");
  input.type = "checkbox";
  input.checked = true;
  input.dataset.framework = name;
  input.addEventListener("change", () => {
    details.classList.toggle("hidden", !input.checked);
    if (input.checked) details.open = true;
  });
  label.append(input, document.createTextNode(shownName));
  return label;
}

async function showSets(id, mine) {
  const {body: sets, problem} = await answerOf(
    fetch("/api/part-two?case=" + encodeURIComponent(id), {headers: headers}),
    "The findings did not load. Open the case again.", OPEN_AGAIN);
  if (movedOn(id, mine)) return;
  // Said beside the case rather than swallowed: a reader who cannot see why
  // the sets stay closed cannot act on it.
  if (problem) { el("ownHint").textContent = problem; return; }
  const byClaim = new Map();
  for (const target of sets.marks) {
    for (const claim of target.claims) byClaim.set(claim, target);
  }
  const box = el("partTwo");
  const picker = el("frameworkPicker");
  const fieldset = h("fieldset", { class: "framework-picker" });
  box.replaceChildren();
  picker.replaceChildren();
  fieldset.append(h("legend", {}, "Frameworks shown"));
  for (const [name, part] of Object.entries(sets.frameworks)) {
    const details = h("details", { class: "framework" });
    details.open = true;
    details.dataset.framework = name;
    details.append(h("summary", {}, part.heading));
    const body = h("div", { class: "framework-body" });
    body.append(h("p", { class: "note" }, part.question));
    const answered = new Map();
    for (const group of part.groups) {
      body.append(h("h3", {}, group.name));
      for (const record of group.records) {
        body.append(recordCard(record, byClaim.get(record.title), sets.values, answered, name));
      }
    }
    details.append(body);
    box.append(details);
    fieldset.append(frameworkChoice(name, sets.framework_names[name], details));
  }
  picker.append(fieldset);
  hide("placeholder");
  reveal("two");
  updateMarkCounts();
}

// --- The marks ---------------------------------------------------------------
//
// Every select on the stage, whatever the picker shows. A hidden set is still a
// set the record answers for, so a count over the visible ones would enable a
// press the server refuses.

function allSelects() {
  return [...document.querySelectorAll("select[data-finding]")];
}

function marksNow() {
  const marks = {};
  for (const s of allSelects()) if (s.value) marks[s.dataset.finding] = s.value;
  return marks;
}

function setMarks(marks) {
  for (const s of allSelects()) s.value = marks[s.dataset.finding] || "";
  updateMarkCounts();
}

function markSummary() {
  const selects = allSelects();
  const counts = {};
  for (const value of MARK_VALUES) counts[value] = 0;
  let marked = 0;
  for (const s of selects) {
    if (s.value in counts) { counts[s.value]++; marked++; }
  }
  return "Review summary: " + MARK_VALUES.map(v => counts[v] + " " + v).join(" · ")
    + " · " + (selects.length - marked) + " unmarked";
}

function unmarked() {
  return allSelects().filter(s => !s.value).length;
}

function updateMarkCounts() {
  el("markCounts").textContent = markSummary();
  const left = unmarked();
  el("finish").disabled = finishing || left > 0;
  el("finishHint").textContent = left > 0
    ? "Answer every finding to record this review — " + left + " left."
    : "";
}

function lock() {
  el("own").readOnly = true;
  el("lock").disabled = true;
  el("ownHint").textContent = "";
}

function gate() {
  if (!el("own").readOnly) el("lock").disabled = lines("own").join("").length < MIN_OWN_LIST;
}

function finishedNow(done) {
  el("finish").textContent = done ? SAVE_CHANGES : RECORD_REVIEW;
  if (!done) hide("done");
}

const recorded = () => el("finish").textContent === SAVE_CHANGES;

el("own").addEventListener("input", gate);

el("lock").addEventListener("click", async () => {
  const id = current;
  const mine = turn;
  const items = lines("own");
  const {problem} = await write(id, "/api/own-list", () => ({items}), "Not locked. Try again.");
  // A case opened meanwhile owns the stage: the answer changes only the rail.
  if (movedOn(id, mine)) { if (!problem) await loadRail(); return; }
  if (problem) { el("ownHint").textContent = problem; return; }
  lock();
  await loadRail();
  await showSets(id, mine);
  if (movedOn(id, mine)) return;
  loaded(id);
  el("two").scrollIntoView({behavior: "smooth"});
});

for (const event of ["input", "change"]) {
  el("two").addEventListener(event, () => {
    updateMarkCounts();
    if (draft?.refusal?.stale) return;
    queueSave();
    if (edited()) el("saveStatus").textContent = "";
  });
}

el("finish").addEventListener("click", async () => {
  const id = current;
  const mine = turn;
  const was = recorded();
  const atPress = fieldsNow();
  finishing = true;
  updateMarkCounts();
  let answer;
  try {
    // A record that waited for a save takes the edits made since the press,
    // unless the stage shows another case by then.
    answer = await write(id, "/api/finish",
      revision => ({revision, ...(movedOn(id, mine) ? atPress : fieldsNow())}),
      "Not recorded. Try again.", "Record the review again.");
  } finally {
    finishing = false;
    updateMarkCounts();
  }
  const {body: d, problem} = answer;
  if (movedOn(id, mine)) { if (!problem) await loadRail(); return; }
  el("saveStatus").textContent = problem || "";
  if (problem) return;
  warn(d.moved);
  el("summary").textContent = markSummary();
  el("doneTitle").textContent = was ? "Changes saved" : "Recorded";
  finishedNow(true);
  reveal("done");
  await loadRail();
});

el("resetReview").addEventListener("click", async () => {
  const id = current;
  const mine = turn;
  if (!id) return;
  const sure = await confirmAction({
    title: "Reset your Part 2 answers for this case?",
    body: "The reset clears each Part 2 answer of this case.",
    keep: "Your independent list will stay locked.",
    action: "Reset the answers",
  });
  if (!sure) return;
  // The reader gave these answers up, so they hold no press of another case.
  if (!edited()) draft = null;
  const {problem} = await write(
    id, "/api/reset", revision => ({revision}), "Not reset. Try again.");
  if (movedOn(id, mine)) { if (!problem) await loadRail(); return; }
  draft = draftOf(id);
  if (problem) { el("saveStatus").textContent = problem; return; }
  for (const s of allSelects()) s.value = "";
  el("missing").value = "";
  el("notes").value = "";
  finishedNow(false);
  updateMarkCounts();
  el("saveStatus").textContent = "Answers reset";
  await loadRail();
});

// --- The results stage -----------------------------------------------------------

function stageRow(row, label, act) {
  const li = h("li");
  const line = h("div", { class: "line" });
  const text = h("span", {}, row.number + "  " + row.title);
  line.append(text, button(label, () => act(row.case)));
  li.append(line);
  return li;
}

async function stageAct(path, id) {
  const {problem} = await write(id, path, () => ({}), "Not changed. Try again.");
  if (problem) { el("ready").textContent = problem; return; }
  await loadRail();
  await loadStage();
}

const drop = id => stageAct("/api/drop", id);
const putBack = id => stageAct("/api/put-back", id);

// Submit is on when the stage carries a case and no contribution is in flight.
function submitGate() {
  el("submit").disabled = submitting || !el("carrying").children.length;
}

async function loadStage() {
  const asked = ++stageAsked;
  let d, status;
  try {
    [d, status] = await Promise.all([
      getJson("/api/stage"), getJson("/api/contribution-status", true),
    ]);
  } catch (err) {
    if (asked === stageAsked) el("ready").textContent = err.message;
    return;
  }
  if (asked !== stageAsked) return;
  contributionMode = status.mode;
  el("ready").textContent = d.ready.length + " cases are recorded locally. "
    + d.unfinished + " cases remain unfinished.";
  el("carrying").replaceChildren(...d.ready.map(r => stageRow(r, "Drop", drop)));
  el("held").replaceChildren(...d.held_back.map(r => stageRow(r, "Put back", putBack)));
  el("heldBox").classList.toggle("hidden", !d.held_back.length);
  el("waysOut").classList.toggle("hidden", !d.ready.length);
  el("showFiles").disabled = !d.ready.length;
  submitGate();
  el("browserIdentity").classList.toggle("hidden", status.mode !== "browser");
  if (status.author) el("githubAuthor").value = status.author;
  closePreview();
  hide("result");
  hide("thanks");
  hide("browserSteps");
  hide("uploadSteps");
  el("contributeStatus").textContent = "";
}

function contributionChoice() {
  const picked = document.querySelector('input[name="reviewerAttribution"]:checked');
  return {
    reviewer: (picked && picked.value) || "anonymous",
    author: el("githubAuthor").value.trim() || null,
  };
}

function requireBrowserAuthor(choice) {
  if (contributionMode === "browser" && !choice.author) {
    el("contributeStatus").textContent = "Enter the GitHub username that will open the pull request.";
    el("githubAuthor").focus();
    return false;
  }
  return true;
}

// The preview shows one choice of attribution and author. A change of that
// choice closes it, and an answer about a different choice stays off the page.
function closePreview() {
  previewAsked++;
  hide("filePreview");
}

async function showFiles() {
  const choice = contributionChoice();
  if (!requireBrowserAuthor(choice)) return;
  const asked = ++previewAsked;
  const {body: d, problem} = await answerOf(
    post("/api/contribution-preview", choice), "The preview did not load. Try again.");
  if (asked !== previewAsked) return;
  if (problem) { el("contributeStatus").textContent = problem; return; }
  el("previewPath").textContent = d.path;
  el("previewContent").textContent = d.content;
  reveal("filePreview");
}

el("showFiles").addEventListener("click", showFiles);
for (const input of document.querySelectorAll('input[name="reviewerAttribution"]')) {
  input.addEventListener("change", closePreview);
}
el("githubAuthor").addEventListener("input", closePreview);

el("submit").addEventListener("click", async () => {
  const choice = contributionChoice();
  if (!requireBrowserAuthor(choice)) return;
  submitting = true;
  el("submit").disabled = true;
  // The preview is the reader's to reopen; the way out must not sit below it.
  closePreview();
  el("contributeStatus").textContent = "Preparing contribution…";
  let d, problem, refused;
  try {
    ({body: d, problem, refused} = await answerOf(
      post("/api/contribute", choice), "Contribution needs attention",
      // In mode "direct" the service opens the pull request before it answers.
      contributionMode === "direct"
        ? "Check whether a pull request opened before you contribute again."
        : "Contribute again."));
  } finally {
    submitting = false;
    submitGate();
  }
  if (d || refused) reveal("thanks");
  if (problem) { el("contributeStatus").textContent = problem; return; }
  if (d.mode === "direct") {
    el("contributeStatus").textContent = "Pull request opened";
    // A draft that would not delete stops nothing: the pull request is open,
    // and the file is in a store only the reader can clear. So it is said
    // here rather than dropped.
    el("result").textContent = [d.url, ...(d.warnings.length
      ? ["", "these drafts would not delete:", ...d.warnings] : [])].join("\n");
    reveal("result");
    return;
  }
  // Which door GitHub opens is the server's call, from one limit both pages
  // read: the editor with the file typed in, or the upload page for a file
  // the reader drops in. The download below serves both.
  const steps = d.route === "upload" ? "uploadSteps" : "browserSteps";
  el(steps === "uploadSteps" ? "uploadLink" : "contributeLink").href = d.url;
  const blob = new Blob([d.content], {type: "application/json"});
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = d.filename;
  document.body.append(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  el("contributeStatus").textContent = "Ready to publish";
  reveal(steps);
  el(steps).scrollIntoView({block: "nearest"});
});

// --- Wiring ------------------------------------------------------------------

el("helpToggle").addEventListener("click", async () => {
  await saveDraft();
  const opening = el("guide").classList.contains("hidden");
  el("guide").classList.toggle("hidden", !opening);
  el("helpToggle").setAttribute("aria-expanded", String(opening));
  if (opening) el("guide").scrollIntoView({behavior: "smooth", block: "start"});
});

el("start").addEventListener("click", () => {
  const first = firstToDo();
  if (first) openCase(first.case);
});
for (const id of ["previous", "previousBottom"]) el(id).addEventListener("click", () => step(-1));
for (const id of ["next", "nextBottom"]) el(id).addEventListener("click", () => step(1));
el("toSubmit").addEventListener("click", openSubmit);
el("backToWalk").addEventListener("click", () => {
  const list = walkable();
  if (list.length) openCase(list[list.length - 1].case);
});

// A preselect moves the rail. It opens the case only when the rail presses it.
loadRail().then(d => {
  if (!d.preselect) return;
  const row = rows.find(r => r.case === d.preselect);
  if (row?.pressable) openCase(row.case);
  else if (row?.state === "signed") openReadOnly(row.case);
});
