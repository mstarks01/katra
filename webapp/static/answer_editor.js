// The input for one answer, as every page that takes answers builds it: the
// report page's follow-up and corrections, and the pause page's list. Each
// page keeps its own layout and its own rule for what it sends; the inputs and
// the answer each one reads are built here, once.
//
// The answer limits the service admits (answer_state.ANSWER_LIMITS), handed to
// every page that takes answers.
const ANSWER_LIMITS = JSON.parse(document.getElementById("answer_limits").textContent);
// The answer that says the submitter does not know. The service writes
// nothing for it, so the fact stays open.
const DONT_KNOW = "unknown";
// The words of the answer that says the submitter does not know.
const DONT_KNOW_WORDS = "I don't know";
// Why a choice offers no value to select.
const NOTHING_TO_SELECT = `The model holds nothing that this answer can name. Choose "${DONT_KNOW_WORDS}", and write what you know as the detail.`;
// The choice of an input that the submitter leaves without an answer.
const LEAVE_UNANSWERED = "(leave unanswered)";
// A count with its noun, and its verb where one follows: "1 finding waits",
// "2 findings wait". Every page that loads this file words a count with it.
const counted = (n, one, many) => `${n} ${n === 1 ? one : many}`;
// Whether an answer is a note alone (FactAnswer.only_note): it answers
// nothing, and does not say "I don't know".
const onlyNote = (answer) => Boolean(answer && answer.facets && !Object.keys(answer.facets).length);
// A fact answer as one line of text.
const answerText = (answer) => {
  if (onlyNote(answer)) return "a note, and no answer yet";
  if (answer.facets) return Object.entries(answer.facets).map(([facet, value]) => `${facet}: ${value}`).join("; ");
  return answer.value === DONT_KNOW ? DONT_KNOW_WORDS : answer.value;
};
// The answers a facet takes, from the service (fact_answers.FACET_ANSWERS),
// each under its own words, and then the answer that leaves the facet open.
const FACET_CHOICES = [
  ...JSON.parse(document.getElementById("facet_answers").textContent).map((answer) => [answer, answer]),
  [DONT_KNOW_WORDS, DONT_KNOW],
];
// Whether an input offers "I don't know" where it starts from `before`. With
// `reopen` false, a known value offers none: the service refuses an answer
// that reopens a settled fact or a settled facet, except at a job's pause and
// in a correction (fact_writes.check_fact_answers).
const offersDontKnow = (before, reopen) => reopen || !before || before === DONT_KNOW;
const optionOf = (label, value) => {
  const choice = document.createElement("option");
  choice.value = value;
  choice.textContent = label;
  return choice;
};
// Choose `value` in `select`. A shared answer can write "I don't know" into an
// input that does not offer it.
const chooseIn = (select, value) => {
  if (value === DONT_KNOW && ![...select.children].some((choice) => choice.value === value)) {
    select.append(optionOf(DONT_KNOW_WORDS, DONT_KNOW));
  }
  select.value = value;
};
// The submitter's own words beside a closed answer: an exception or a scope the
// answer alone would overstate (FactAnswer.detail, ADR 0073).
const answerDetail = (value, subject) => {
  const detail = document.createElement("input");
  detail.setAttribute("aria-label", `${subject}: exceptions or detail`);
  detail.type = "text";
  detail.maxLength = ANSWER_LIMITS.detail;
  detail.className = "answer-detail";
  detail.placeholder = "exceptions or detail (optional)";
  detail.value = value;
  return detail;
};
const withDetail = (answer, detail) => (detail ? { ...answer, detail } : answer);
// One facet's select, starting from `before`. `settled` is the answer that the
// service keeps: over a known one, the select offers no blank and no "I don't know".
const facetSelect = (before, settled = "") => {
  const select = document.createElement("select");
  if (!settled) select.append(optionOf(LEAVE_UNANSWERED, ""));
  const dontKnow = offersDontKnow(settled, false);
  for (const [label, value] of FACET_CHOICES) {
    if (value !== DONT_KNOW || dontKnow) select.append(optionOf(label, value));
  }
  select.value = before;
  return select;
};
// Whether the focus goes from `controls` to another part of the page. A person who
// goes to another window comes back to the control.
const leaves = (event, controls) =>
  !controls.includes(event.relatedTarget) && !controls.includes(document.activeElement);
let suggestLists = 0;
// The input for one answer that is not a facet table: a select of `choices`
// with a detail beside it, a control's none / don't know / mechanism, or a
// line of text with an "I don't know" box. A "choice" question with no
// `choices` takes only "I don't know". `choices` are `{ id, name }`;
// `prefill` is an earlier answer to start from, or null; `changed` runs on
// every edit, with its event.
//
// Each control names its question in `aria-label`, so a screen reader says
// which question it answers on every page that builds one.
//
// `nodes` follow the label, and `controls` are the selects and text inputs
// among them, in order. `read` is the answer's value, or "" for none;
// `set` writes a value into the input; `answer` is the answer as the service
// takes it, or null; `known` is whether it says more than "I don't know";
// `incomplete` is whether the person chose to name a mechanism and gave no name yet.
const answerEditor = (q, { choices, prefill, reopen, changed = () => {} }) => {
  const value = (prefill && !onlyNote(prefill) && prefill.value) || "";
  const dontKnowOffered = offersDontKnow(value, reopen);
  let input;
  let read = () => input.value.trim();
  let set;
  let nodes;
  let controls;
  let incomplete = () => false;
  // A closed answer takes a detail beside it; free text needs none.
  let detail = null;
  if (q.form === "choice") {
    input = document.createElement("select");
    input.setAttribute("aria-label", q.label);
    input.append(optionOf(LEAVE_UNANSWERED, ""));
    for (const { id, name } of choices) input.append(optionOf(name ? `${name} (${id})` : id, id));
    // A draft can hold a value that the service does not take. "I don't know"
    // then replaces it.
    const refused = !choices.some(({ id }) => id === value);
    if (dontKnowOffered || refused) input.append(optionOf(DONT_KNOW_WORDS, DONT_KNOW));
    input.addEventListener("change", changed);
    set = (next) => { chooseIn(input, next); };
    detail = answerDetail((prefill && prefill.detail) || "", q.label);
    detail.addEventListener("input", changed);
    nodes = [input, " ", detail];
    if (!choices.length) {
      const why = document.createElement("small");
      why.className = "hint";
      why.textContent = NOTHING_TO_SELECT;
      nodes.push(" ", why);
    }
    controls = [input, detail];
  } else if (q.form === "control") {
    // A control: say there is none, say you do not know, or name the
    // mechanism. The suggestions are a start; the text is the answer.
    input = document.createElement("input");
    input.type = "text";
    input.maxLength = q.max_length;
    input.placeholder = "type it, or pick a common one";
    const list = document.createElement("datalist");
    list.id = `answer-suggest-${suggestLists++}`;
    for (const suggestion of q.suggestions) list.append(optionOf(suggestion, suggestion));
    input.setAttribute("list", list.id);
    input.setAttribute("aria-label", `${q.label}: the mechanism`);
    const state = document.createElement("select");
    state.setAttribute("aria-label", q.label);
    state.append(optionOf(LEAVE_UNANSWERED, ""), optionOf("There is none", "none"));
    if (dontKnowOffered) state.append(optionOf(DONT_KNOW_WORDS, DONT_KNOW));
    state.append(optionOf("A mechanism, in my own words:", "mechanism"));
    // The state is the answer, and the text is read only under "mechanism". Typing a mechanism chooses it.
    const fix = () => { input.disabled = state.value === "none" || state.value === DONT_KNOW; };
    state.addEventListener("change", (event) => {
      fix();
      changed(event);
    });
    input.addEventListener("input", (event) => {
      if (input.value.trim()) state.value = "mechanism";
      changed(event);
    });
    incomplete = () => state.value === "mechanism" && !input.value.trim();
    // A mechanism with no name is no answer once the person leaves it, so the select
    // says so.
    const leave = (event) => {
      if (!incomplete() || !leaves(event, [state, input])) return;
      state.value = "";
      changed(event);
    };
    for (const control of [state, input]) control.addEventListener("focusout", leave);
    set = (next) => {
      const fixed = next === "none" || next === DONT_KNOW;
      chooseIn(state, fixed || !next ? next : "mechanism");
      input.value = fixed ? "" : next;
      fix();
    };
    read = () => (state.value === "mechanism" ? input.value.trim() : state.value);
    nodes = [state, " ", input, list];
    controls = [state, input];
  } else {
    input = document.createElement("input");
    input.type = "text";
    input.maxLength = q.max_length;
    input.placeholder = LEAVE_UNANSWERED;
    input.setAttribute("aria-label", q.label);
    const box = document.createElement("input");
    box.type = "checkbox";
    box.addEventListener("change", (event) => {
      input.value = box.checked ? DONT_KNOW : "";
      input.disabled = box.checked;
      changed(event);
    });
    // The text is blank where the person leaves the input, not while they type.
    let typed = false;
    input.addEventListener("input", (event) => {
      typed = true;
      changed(event);
    });
    input.addEventListener("focusout", (event) => {
      if (!typed || !leaves(event, [input])) return;
      typed = false;
      if (!read()) changed(event);
    });
    const dontKnow = document.createElement("label");
    dontKnow.append(box, ` ${DONT_KNOW_WORDS}`);
    set = (next) => {
      input.value = next;
      box.checked = input.disabled = next === DONT_KNOW;
    };
    nodes = dontKnowOffered ? [input, " ", dontKnow] : [input];
    controls = [input];
  }
  set(value);
  input.dataset.key = questionKey(q.key);
  const readDetail = () => (detail ? detail.value.trim() : "");
  return {
    input,
    nodes,
    controls,
    read,
    set,
    // The service trims a detail, so the spaces that a person types stay.
    setDetail: (text) => { if (detail && readDetail() !== text) detail.value = text; },
    readDetail,
    takesNote: Boolean(detail),
    answer: () => {
      if (read()) return withDetail({ key: q.key, value: read() }, readDetail());
      // A note is saved with no answer beside it.
      return readDetail() ? { key: q.key, facets: {}, detail: readDetail() } : null;
    },
    known: () => Boolean(read()) && read() !== DONT_KNOW,
    incomplete,
  };
};
