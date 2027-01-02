  // The JSON block `id` of this page. Every string in it is untrusted, and each
  // one lands as text.
  const island = (id) => JSON.parse(el(id).textContent);
  // The drawing of this page's own report. The callbacks reach the questions
  // and the sections, which only this page holds.
  const {
    R, WORDS, MARK_WORDS, NAMES, HUES, FINDINGS,
    frameworkName, laneOf, code, findingId, leadElements, leadComparisons, APPLIES_HERE,
    paint, hueOf, arrow, ref, proseEl, drawAnalyses, drawNotes,
  } = reportAnalyses(island, {
    questionLink: (key) => (ASKS && QUESTION_ROWS.has(questionKey(key)) ? () => goToQuestion(key) : null),
    goToRow: (id) => goToRow(id),
  });
  // The state of an answer that did not save.
  const NOT_SAVED = "Not saved";
  // The lead of the list of the items that use one item.
  const USED_BY = "Used by: ";
  // The run whose answers started this one, or that this one adds a framework
  // to, or null.
  const PARENT_RUN = island("parent_run");
  // The recent-login window and whether the page asks for a login at open,
  // where a save of the page needs a recent login (ADR 0139). Empty otherwise.
  const RECENT_LOGIN = island("recent_login");
  // The principals no element stands for yet, ranked server-side by how many
  // stated facts an answer would place. The page only renders what it is handed.
  const LINK_QUESTIONS = island("link_questions");
  // The open facts the conditional findings rest on, ranked server-side so
  // with the most-cited fact first. The page only renders them.
  const FACT_QUESTIONS = island("fact_questions");
  // How many of the reviewer's open facts used the fixed list of questions,
  // and how many it wrote in its own words, counted server-side.
  const FALLBACK = island("question_fallback");
  // True for a report the follow-up wrote: it asks nothing more (ADR 0054).
  const FINAL = island("final");
  // False for an analysis submitted with no questions: its report has no
  // Questions section.
  const KATRA_ASKS = island("asks");
  // The run this report's follow-up started, where one locks it: the report
  // then asks nothing, and its follow-up's report is the next one to read.
  const RESUMED_BY = island("resumed_by");
  // A final report's answers, the corrections kept beside it, and the
  // findings they reach, built server-side (ADR 0054). Empty otherwise.
  const CORRECTIONS = island("corrections");
  // A first report's answers and link answers, built server-side, so its
  // follow-up can take a new answer to each. Empty otherwise.
  const EARLIER = island("earlier");
  const EARLIER_FACTS = EARLIER.answers || [];
  const EARLIER_LINKS = EARLIER.links || [];
  // The answers a follow-up question starts from: a facet answer with facets
  // left out, which the question asks again. Keyed by the fact's key.
  const RETAINED = new Map((EARLIER.retained || []).map(a => [questionKey(a.key), a]));
  // The follow-up's saved draft (ADR 0070): answers saved in batches that no
  // run has read yet. Every editor starts from its draft answer, and each save
  // answers with the whole draft.
  let draftFacts;
  // Keyed by the principal's fold, as every other link map.
  let draftLinks;
  // The saved shares (ADR 0114), as `questionList.left` takes them: the draft's
  // over those the report's run read. A follow-up share replaces the saved one of
  // its question, so a box sends the elements that one covers too. A share that
  // the run read and that no box shows stays, because the follow-up refuses to
  // reopen its parts.
  let savedShares;
  const takeDraft = ({ links, facts, shares }) => {
    draftFacts = new Map(facts.map(a => [questionKey(a.key), a]));
    draftLinks = new Map(links.map(a => [a.key, a.element]));
    const ran = EARLIER.shares || [];
    savedShares = {
      shown: new Map([...boxShares(ran), ...boxShares(shares)]),
      others: [...otherShares(ran), ...otherShares(shares)],
    };
  };
  takeDraft({ links: [], facts: [], shares: [], ...EARLIER.draft });
  // An answer to start an editor from: the draft's, over a kept answer's.
  const startFrom = (kept, key) => {
    const drafted = draftFacts.get(questionKey(key));
    if (!drafted) return kept || null;
    if (!drafted.facets) return drafted;
    if (kept && onlyNote(drafted)) return { ...kept, detail: drafted.detail };
    return {
      ...drafted,
      facets: { ...((kept && kept.facets) || {}), ...drafted.facets },
      detail: drafted.detail || (kept && kept.facets && kept.detail) || "",
    };
  };
  // The line of a report with no question.
  const NO_QUESTIONS = "This report asks no questions.";
  const cell = (...kids) => { const n = h("td"); n.append(...kids); return n; };

  // The run ID of a served report: this page's own path, /report/{run}.
  // Undefined for an exported page.
  const RUN = location.pathname?.match(/^\/report\/([A-Za-z0-9_-]+)$/)?.[1];
  // The served report links to its analysis's description and report list.
  if (RUN) {
    const analysis = "/?run=" + encodeURIComponent(RUN);
    el("description-tab").href = analysis + "&view=description";
    el("reports-tab").href = analysis + "&view=reports";
    el("analysis-tabs").hidden = false;
  }
  // header
  el("sysname").textContent = `${R.input.system_name} security assessment`;
  // The static title names no system and no framework. The report names
  // both, so the tab reads the run rather than the template.
  document.title = R.input.system_name + " — report";
  // A time to the second, in UTC.
  const fmt = (t) => `${new Date(t).toISOString().slice(0, 19).replace("T", " ")} UTC`;

  // ---- Sections -----------------------------------------------------------
  // The page has three sections: the report, its questions, and how it was
  // made. The report is the one a reader lands on, and ?view= names another,
  // so a reload stays where the reader was.
  const SECTIONS = KATRA_ASKS ? ["report", "questions", "about"] : ["report", "about"];
  el("questions-tab").hidden = !KATRA_ASKS;
  const showSection = (name) => {
    SECTIONS.forEach(each => {
      el(`${each}-view`).hidden = each !== name;
      if (each === name) el(`${each}-tab`).setAttribute("aria-current", "page");
      else el(`${each}-tab`).removeAttribute("aria-current");
    });
    const query = name === "report" ? "" : `?view=${name}`;
    if (location.search !== query) history.replaceState(null, "", location.pathname + query);
  };
  SECTIONS.forEach(name => {
    el(`${name}-tab`).href = location.pathname + (name === "report" ? "" : `?view=${name}`);
    el(`${name}-tab`).addEventListener("click", (event) => {
      event.preventDefault();
      showSection(name);
    });
  });
  el("back-to-report").addEventListener("click", () => showSection("report"));
  // Open every `details` around a node, and the node itself, so a link to it
  // lands on it.
  const openTo = (node) => {
    if (node.tagName === "DETAILS") node.open = true;
    for (let d = node.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) {
      d.open = true;
    }
  };
  // A link from a question to a finding: the report, with the finding open
  // and focused.
  const goToFinding = (key) => {
    const t = FINDINGS.get(key);
    if (t) goToRow(findingId(t));
  };
  // The report section, with the finding of the element ID `id` open and
  // focused.
  const goToRow = (id) => {
    const row = el(id);
    if (!row) return;
    showSection("report");
    const holder = TABS.find(({ panel }) => panel.node.contains(row));
    if (holder) showAnalysis(holder.panel);
    openTo(row);
    row.scrollIntoView({ block: "start" });
    row.querySelector("summary").focus();
  };

  // ---- The other frameworks ---------------------------------------------------
  // What code alone says of the assessment under each framework that the job
  // did not select (katra.framework_views). No analysis ran for these, so a
  // view shows no finding, no severity and no verdict. Every string is
  // untrusted and lands as text.
  const VIEWS = island("framework_views");
  // A list of the questions or the facts `lines`, under `label`.
  const factList = (label, lines) => {
    const box = h("div", { class: "field" });
    const list = h("ul");
    lines.forEach(line => list.append(h("li", {}, line)));
    box.append(h("div", { class: "lbl" }, label), list);
    return box;
  };
  // A closed row: `head` on the row, and `body` under it.
  const viewRow = (head, body) => {
    const row = h("details", { class: "unit" });
    const inner = h("div", { class: "unit-body" });
    inner.append(...body);
    row.append(h("summary", {}, ...head), inner);
    return row;
  };
  // One rule's question, with each place where the rule raised it.
  const leadRow = ({ question, places }) => viewRow(
    [h("span", { class: "state" }, counted(places.length, "lead", "leads")), proseEl("span", "question", question)],
    places.map(place => {
      const item = h("div", { class: "lead" });
      item.append(leadElements(place.element_ids));
      if (place.open_facts.length) item.append(factList("Open facts", place.open_facts));
      if (place.scopes) item.append(h("p", { class: "meta" }, place.scopes));
      item.append(...leadComparisons(place));
      return item;
    }));
  const viewUnitRow = (view, row) => viewRow(
    [code(row.unit), ...(row.band ? [h("span", { class: "state" }, row.band)] : []), h("span", { class: "gist" }, row.text)],
    [
      h("div", { class: "lbl" }, `What ${frameworkName(view.framework)} ${view.version} asks`),
      h("p", { class: "req" }, row.text),
      ...(row.reason ? [h("div", { class: "lbl" }, APPLIES_HERE), h("p", {}, row.reason)] : []),
      ...(row.not_read.length ? [factList(WORDS.view_facts["not-read"], row.not_read)] : []),
      ...(row.unsettled.length ? [factList(WORDS.view_facts.open, row.unsettled)] : []),
    ]);
  // A group of a view: its label, the count of its rows, what it means, and the rows.
  const viewGroup = ([label, meaning], rows) => {
    const group = h("details", { class: "finding-group" });
    group.append(h("summary", {}, `${label} · ${rows.length}`), h("p", { class: "meta" }, meaning), ...rows);
    return group;
  };
  // One requirement of a View Framework (katra.view_frameworks), with each subject
  // under its state and the facts that the state rests on.
  const requirementRow = (view, { asked, subjects, not_read }) => viewRow(
    [code(asked.id), h("span", { class: "state" }, asked.level), h("span", { class: "gist" }, asked.title)],
    [
      h("div", { class: "lbl" }, `What ${view.display_name} ${view.version} asks · ${view.categories[asked.category]}`),
      h("p", { class: "req" }, asked.title),
      ...(asked.limit ? [h("div", { class: "lbl" }, "What the rule cannot see"), h("p", {}, asked.limit)] : []),
      ...(asked.not_checked ? [h("div", { class: "lbl" }, "Why no rule checks it"), h("p", {}, asked.not_checked)] : []),
      ...(not_read.length ? [factList(`Facts of this requirement · ${WORDS.view_facts["not-read"]}`, not_read)] : []),
      ...subjects.map(subject => {
        const item = h("div", { class: "lead" });
        item.append(h("span", { class: "state" }, WORDS.view_requirements[subject.state][0]), ` ${subject.name}`);
        if (subject.facts.length) item.append(factList("Facts", subject.facts));
        if (subject.unsettled.length) item.append(factList(WORDS.view_facts.open, subject.unsettled));
        return item;
      }),
    ]);
  const requirementGroups = (view) => Object.entries(WORDS.view_requirements).flatMap(([state, words]) => {
    const rows = view.requirements.filter(one => one.state === state);
    return rows.length ? [viewGroup(words, rows.map(row => requirementRow(view, row)))] : [];
  });
  // The run of each framework that the user added, or null where it was deleted.
  // The page shows a view of such a framework only where no run of it can give a
  // report any more.
  const ADDITIONS = island("additions");
  // The framework that this run adds to the assessment of PARENT_RUN, or null.
  const ADDS = island("adds");
  // Whether the page holds answers or corrections that are not saved. The form
  // of the questions sets it.
  let unsaved = () => false;
  const START_UNKNOWN = "The connection was interrupted. Reload this page to check whether the analysis started.";
  // What the step that starts the analysis of a view does, its options and its
  // button.
  const viewStart = (view, name) => {
    const box = h("div", { class: "view-start" });
    if (view.refusal) {
      box.append(h("p", {}, view.refusal));
      return box;
    }
    box.append(h("p", {}, `You can run ${name} on this assessment. This step uses model calls. ` +
      "It starts from the facts and the saved answers of this assessment, and it changes none of them. " +
      "It reads the sources only for facts that this assessment did not ask them for. " +
      `The new analysis gets its own report${KATRA_ASKS ? " and one follow-up" : ""}.`));
    const row = h("div", { class: "row" });
    // Each choice carries its JSON, so the service gets a value of the type
    // that the option declares.
    const selects = Object.entries(view.options).map(([field, choices]) => {
      const select = h("select", { "data-option": field });
      choices.forEach(choice => select.append(h("option", { value: JSON.stringify(choice) }, String(choice))));
      const label = h("label", {}, `${field} `);
      label.append(select);
      row.append(label);
      return [field, select];
    });
    const start = h("button", { type: "button", class: "primary" }, `Run the ${name} analysis`);
    const status = h("span", { class: "meta", role: "status" });
    const problem = h("p", { class: "problem", role: "alert" });
    problem.hidden = true;
    const ready = () => {
      start.disabled = false;
      status.textContent = "";
    };
    const run = async () => {
      start.disabled = true;
      problem.hidden = true;
      status.textContent = "Starting the analysis…";
      try {
        if (unsaved()) throw new Error("This page holds answers that are not saved. Save them first, so that the new analysis reads them.");
        const options = Object.fromEntries(selects.map(([field, select]) => [field, JSON.parse(select.value)]));
        const response = await fetch("/add-framework/" + encodeURIComponent(R.job.id), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ framework: { name: view.framework, options } }),
        }).catch(() => null);
        if (!response) throw new Error(START_UNKNOWN);
        if (await recentLogin.refused(response, run)) {
          ready();
          return;
        }
        if (!response.ok) throw new Error(await messageOf(response, "The service did not start the analysis."));
        const reply = await jsonOf(response);
        if (!reply) throw new Error(START_UNKNOWN);
        location.href = "/?follow=" + encodeURIComponent(reply.run);
      } catch (error) {
        problem.textContent = error.message;
        problem.hidden = false;
        ready();
      }
    };
    start.addEventListener("click", run);
    row.append(start, status);
    box.append(row, problem);
    return box;
  };
  VIEWS.forEach(view => {
    const name = view.display_name ?? frameworkName(view.framework);
    const box = h("details", { class: "framework-view" });
    const added = Object.hasOwn(ADDITIONS, view.framework);
    box.append(h("summary", {}, `${name} · ${added ? "added as its own analysis" : view.requirements ? "checked by rules, no model ran" : "no analysis ran"}`));
    el("framework-views").append(box);
    if (added) {
      box.append(h("p", {}, `${name} was added to this assessment as its own analysis. ` +
        "That analysis was deleted, and this assessment takes no second one."));
    }
    if (view.failed) {
      box.append(h("p", {}, `The service could not compute what the facts of this assessment say for ${name}. ` +
        "The report on this page is complete without it."));
      return;
    }
    if (view.requirements) {
      box.append(h("p", {}, `Fixed rules compared the facts of this assessment with the requirements of ${name} ${view.version}. No model ran. ` +
        "The facts come from what the sources state, so no result here proves that the system meets a requirement."),
        ...requirementGroups(view));
      return;
    }
    if (!added) box.append(viewStart(view, name));
    box.append(h("p", {}, `This report holds no ${name} analysis. ` +
      "What follows comes from fixed rules that read the facts of this assessment. It holds no findings."));
    const note = WORDS.view_gate_notes[view.precondition];
    if (note) box.append(h("p", { class: "gate-note" }, note.replaceAll("{name}", name)));
    if (view.deciding.length) box.append(factList("An answer to one of these can decide it", view.deciding));
    if (view.leads.length) {
      box.append(h("h3", {}, "Leads"),
        h("p", { class: "meta" }, "A lead is a question that a rule raised for an analysis to investigate. It is not a finding, and no one investigated it."),
        ...view.leads.map(leadRow));
    }
    if (!note && !view.leads.length && !view.units.length) {
      box.append(h("p", {}, "No rule raised a lead from the facts of this assessment."));
    }
    view.units.forEach(({ state, rows }) => {
      box.append(viewGroup(WORDS.view_units[state], rows.map(row => viewUnitRow(view, row))));
    });
    if (view.not_read.length) {
      const group = h("details", { class: "finding-group" });
      group.append(h("summary", {}, `Facts not read yet · ${view.not_read.length}`),
        h("p", { class: "meta" }, `${name} uses these facts, and this analysis did not ask the sources for them. They are not unknown: the sources can state them.`),
        factList(WORDS.view_facts["not-read"], view.not_read));
      box.append(group);
    }
    const credit = WORDS.unit_text_credits[view.framework];
    if (credit && view.units.length) box.append(h("p", { class: "meta" }, credit));
  });
  el("framework-views").hidden = !VIEWS.length;

  // ---- Questions --------------------------------------------------------------
  // What the report asks: which element each principal is (link questions),
  // and the open facts its conditional findings rest on (fact questions), in
  // the question list the early questions use. Answers go to /answer/{run}:
  // a save keeps a draft and runs nothing, and an update starts the report's
  // one follow-up (ADR 0070). Code writes every answer, so no model reads
  // one. Every label is untrusted and lands as text.
  //
  // A final report asks nothing. Its answers can be corrected (ADR 0054) in
  // the same list, and a correction runs nothing.

  // Whether the report asks the questions its conditional findings wait on.
  const ASKS = !FINAL && !RESUMED_BY
    && (FACT_QUESTIONS.length + LINK_QUESTIONS.length + EARLIER_FACTS.length + EARLIER_LINKS.length) > 0;
  // Every question row the page draws, by `rowKey` (question_list.js's, shared
  // with the first-run page). One map, so a finding's link and the question it
  // reaches agree.
  const QUESTION_ROWS = new Map();
  // What became of a question before this report, in the words its row shows.
  const HISTORY = WORDS.question_history;
  const questionTotal = FACT_QUESTIONS.length + LINK_QUESTIONS.length;
  el("questions-tab").textContent = questionTotal ? `Questions (${questionTotal})` : "Questions";

  // A question's findings as links, each its ID with its title on hover.
  const usedBy = (findings) => {
    const line = h("div", { class: "meta used-by" });
    line.append(USED_BY);
    findings.forEach((key, i) => {
      const t = FINDINGS.get(key);
      const link = h("a", {}, t ? t.id : key);
      link.href = t ? `#${findingId(t)}` : "#";
      if (t) link.title = t.title;
      link.addEventListener("click", (event) => {
        event.preventDefault();
        goToFinding(key);
      });
      line.append(...(i ? [" · "] : []), link);
    });
    return line;
  };
  // The lines under a question's "?": what the answer informs, and that the
  // analysis decides again.
  const whyAsked = (q) => {
    const parts = [];
    const findings = q.findings || [];
    if (findings.length) {
      const titles = findings.map(f => (FINDINGS.get(f) || { title: f }).title);
      parts.push(`Your answer informs ${counted(findings.length, "finding", "findings")}: ${titles.join("; ")}.`);
      parts.push("A finding can need other facts too. The analysis decides again whether each one is settled.");
    } else if (q.findings) {
      parts.push("No conditional finding waits on this fact. The next analysis reads the answer.");
    }
    if (q.band) parts.push(`The most important finding it informs is ${q.band}.`);
    if (q.basis === "critic") {
      parts.push("The reviewer raised this question. It can change when the analysis runs again.");
    }
    return parts;
  };
  // The answer that the service holds for a row: the draft's, over the answer
  // `ran` that the report's run read.
  const startOf = ({ q, kind, ran }) => {
    if (kind !== "link") return startFrom(ran || RETAINED.get(questionKey(q.key)), q.key);
    return draftLinks.has(q.key) ? { principal: q.principal, element: draftLinks.get(q.key) } : ran || null;
  };

  // Select one group of the list: its box shows, open, and every other box
  // hides. The index marks it.
  const selectGroup = (box) => {
    [...el("list").children].forEach(node => { node.hidden = node !== box; });
    box.open = true;
    el("question-index").querySelectorAll("a").forEach(link => {
      if (link.box === box) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
  };
  // A link from a finding to a question: the question's group, open, with
  // the focus on its first input.
  const goToQuestion = (key) => {
    const row = QUESTION_ROWS.get(questionKey(key));
    if (!row) return;
    showSection("questions");
    selectGroup(row.box.node);
    openTo(row.node);
    row.node.scrollIntoView({ block: "center" });
    if (row.input && typeof row.input.focus === "function") row.input.focus();
  };

  // A list over `entries`, each `{ q, kind, saved }`, drawn into the layout.
  // `reopen` is whether a known answer may go back to "I don't know".
  const drawList = (entries, { reopen, onEdit, notes }) => {
    const list = questionList({
      list: el("list"),
      onEdit,
      settled: (row) => (reopen ? null : row.ran || RETAINED.get(rowKey(row)) || null),
      inputFor: (q, prefill, changed) => answerEditor(q, {
        choices: q.choices.map(id => ({ id, name: NAMES[id] })),
        prefill,
        reopen,
        changed,
      }),
      contextOf: whyAsked,
      notes,
      hueOf,
    });
    let prev = null;
    entries.forEach(({ q, kind, ran, saved, compact }) => {
      const row = { q, kind, ran, node: h("p", { class: "question" }), saved: null };
      row.node.dataset.key = rowKey(row);
      QUESTION_ROWS.set(rowKey(row), row);
      list.place(row, prev);
      if (compact) list.drawSaved(row, saved);
      else list.drawOpen(row, saved);
      prev = row;
    });
    el("question-layout").hidden = false;
    indexGroups(el("question-index"), el("list"), selectGroup);
    if (el("list").children.length) selectGroup(el("list").children[0]);
    return list;
  };
  // A link question as a row of the list.
  const linkQuestion = (q) => ({
    ...q,
    group: "links",
    group_heading: LINK_GROUP_HEADING,
  });
  // An answer this report read, as a row the list draws compact. The answers
  // share one group, after the questions.
  // The heading of the answers that a report read.
  const EARLIER_HEADING = "Answers this report read";
  const EARLIER_GROUP = { group: "earlier", group_heading: EARLIER_HEADING };
  const earlierFact = (a) => ({ ...a, ...EARLIER_GROUP, element: a.label });
  // The note under an answer its owner corrected after a final report.
  const correctionNote = (q) => (q.corrected ? [h("div", { class: "meta" }, "Corrected after this report")] : []);
  // Every row the Questions section draws, as `drawList` takes it: a final
  // report's answers, each open to a correction, or the questions a report
  // asks with the answers it read. The export lists the same rows.
  const ENTRIES = FINAL
    ? (CORRECTIONS.answers || []).map(a => ({ q: earlierFact(a), kind: "fact", saved: a.answer, compact: true }))
    : !ASKS ? [] : [
      ...LINK_QUESTIONS.map(q => ({ q: linkQuestion(q), kind: "link" })),
      ...FACT_QUESTIONS.map(q => ({ q, kind: "fact" })),
      ...EARLIER_LINKS.map(a => ({
        q: { ...linkQuestion(a), ...EARLIER_GROUP },
        kind: "link",
        ran: { principal: a.principal, element: a.answer.element },
        compact: !draftLinks.has(a.key),
      })),
      ...EARLIER_FACTS.map(a => ({
        q: earlierFact(a),
        kind: "fact",
        ran: a.answer,
        compact: !draftFacts.has(questionKey(a.key)),
      })),
    ].map(entry => ({ ...entry, saved: startOf(entry) }));

  // The action area: what the answers on the page are, and the two buttons.
  const status = h("p", { class: "save-line" });
  status.setAttribute("role", "status");
  const problem = h("p", { class: "problem" });
  problem.hidden = true;
  // What each row that a person changed sends as the row's own answer.
  const changes = () => [...QUESTION_ROWS.values()]
    .filter(row => !row.compact)
    .map(row => changedPart(row.read(), row.saved))
    .filter(answer => answer);

  // The rows that a person left unanswered over a saved answer (`takenBack`).
  const rowsLeftOut = () => [...QUESTION_ROWS.values()]
    .filter(row => !row.compact && takenBack(row, row.saved));

  // The answer that each row shows, by its key. A compact row reads none.
  const rowAnswers = () => new Map([...QUESTION_ROWS]
    .map(([key, row]) => [key, row.compact ? row.saved : row.read()])
    .filter(([, answer]) => answer));

  if (RESUMED_BY) {
    // The follow-up has run, or runs now: the page offers no second one.
    const note = h("p", { class: "meta" }, "Your answers to this report started its follow-up, so this report asks " +
      "no more questions. When the follow-up finishes, its report is ");
    const link = h("a", {}, "here");
    link.href = `/report/${encodeURIComponent(RESUMED_BY)}`;
    note.append(link, ".");
    el("questions-state").append(note);
    el("questions-lead").textContent = "This report's one follow-up has started.";
  } else if (FINAL) {
    el("questions-title").textContent = "Correct an answer";
    el("questions-lead").textContent = "This report is final: its one follow-up has run, " +
      "so it asks no more questions. If an answer was wrong or a guess, change it, or " +
      "choose \"I don't know\". A correction is kept beside this report and marks the " +
      "findings that rest on it. Saving corrections does not run the analysis again, " +
      "and does not change the verdicts in this report.";
    if (!ENTRIES.length) {
      el("questions-state").append(h("p", { class: "meta" }, "This report read no answers to correct."));
    } else {
      const save = h("button", { type: "button", class: "primary" }, "Save corrections");
      const showState = () => {
        const n = new Set([...changes().map(answer => questionKey(answer.key)), ...rowsLeftOut().map(rowKey)]).size;
        status.textContent = n ? `${counted(n, "correction", "corrections")} not saved yet` : "No new corrections";
      };
      drawList(ENTRIES, { reopen: true, onEdit: showState, notes: (row) => correctionNote(row.q) });
      recentLogin.atOpen(RECENT_LOGIN);
      let saving = false;
      unsaved = () => saving || changes().length > 0 || rowsLeftOut().length > 0;
      save.addEventListener("click", async () => {
        if (saving) return;
        problem.hidden = true;
        const [blank] = rowsLeftOut();
        if (blank) {
          show(problem, `This report read the answer to “${blank.q.label}”, so it stays. To replace it, choose “${DONT_KNOW_WORDS}” or another answer.`);
          status.textContent = NOT_SAVED;
          return;
        }
        const facts = changes();
        if (!facts.length) {
          status.textContent = "No new corrections to save.";
          return;
        }
        // The service keeps the note of an answer in parts, and of a value that stays.
        const cleared = [...QUESTION_ROWS.values()].find(({ compact, read, saved }) => {
          if (compact || !saved.detail) return false;
          const now = read() || {};
          return !now.detail && (saved.facets || now.value === saved.value);
        });
        if (cleared) {
          show(problem, `A correction cannot take a note away. Write another note for “${cleared.q.label}”.`);
          status.textContent = NOT_SAVED;
          return;
        }
        saving = save.disabled = true;
        status.textContent = "Saving…";
        try {
          const saved = await fetch("/correct/" + encodeURIComponent(RUN), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ facts, revision: CORRECTIONS.revision }),
          });
          if (await recentLogin.refused(saved, () => save.click())) {
            status.textContent = NOT_SAVED;
            saving = save.disabled = false;
            return;
          }
          if (!saved.ok) throw new Error(await messageOf(saved, "The service did not save your corrections. They are still on this page."));
          location.href = location.pathname + "?view=questions";
        } catch (error) {
          show(problem, error.message || "The connection was interrupted. Your corrections are still on this page.");
          status.textContent = NOT_SAVED;
          saving = save.disabled = false;
        }
      });
      showState();
      el("question-actions").append(status, h("p", { class: "hint" }, "Saving corrections runs nothing."), save, problem);
    }
  } else if (!ASKS) {
    el("questions-lead").textContent = NO_QUESTIONS;
  } else {
    el("questions-lead").textContent = "Answer what you know. You can save and come back.";
    const save = h("button", { type: "button" }, "Save draft");
    const update = h("button", { type: "button", class: "primary" }, "Update report");
    let revision = EARLIER.revision || 0;
    let busy = false;
    const showState = (text) => {
      if (text) {
        status.textContent = text;
        return;
      }
      // One shared answer is one entry, and changes many rows.
      const waiting = left().length;
      const n = waiting && Math.max(waiting, changes().length);
      const drafted = draftFacts.size + draftLinks.size;
      status.textContent = n
        ? `${n} of ${counted(questionTotal, "question", "questions")} edited · Unsaved changes`
        : drafted
          ? `Saved draft: ${counted(drafted, "answer", "answers")}. Nothing runs until you choose Update report.`
          : "No new answers";
    };
    // How far the answers reach, before Update report is pressed (#561). A
    // finding is covered once every question that names it has an answer
    // other than "I don't know", in any order, so the count follows the
    // answers given and not the rank. A finding that needs only some facets
    // of a question is covered once those are known (FactQuestion.needs).
    const coverage = h("p", { class: "meta" });
    const reach = h("p", { class: "meta" });
    const waitsOn = new Map();
    FACT_QUESTIONS.forEach((q, index) => q.findings.forEach(finding => {
      if (!waitsOn.has(finding)) waitsOn.set(finding, []);
      waitsOn.get(finding).push(index);
    }));
    const factRow = index => QUESTION_ROWS.get(questionKey(FACT_QUESTIONS[index].key));
    // The service sends the facets each waiting finding needs, every facet
    // included (FactQuestion.to_json), so the page reads them as sent.
    const needOf = (index, finding) => FACT_QUESTIONS[index].needs[finding];
    const knownFor = (index, facets) => {
      const row = factRow(index);
      return row.knownFor ? row.knownFor(facets) : row.known();
    };
    // Each finding's lane, read from the field its package stamps, so the
    // scope line can say how many lanes the answers reach.
    const laneOfFinding = new Map(R.analyses.flatMap(block => block.claims.map(c =>
      [`${block.framework}/${c.id}`, laneOf(block.framework, c) || block.framework])));
    const recount = () => {
      if (!waitsOn.size) return;
      const covered = [...waitsOn]
        .filter(([finding, asked]) => asked.every(index => knownFor(index, needOf(index, finding))))
        .length;
      coverage.textContent =
        `Your answers cover every question for ${covered} of the ${counted(waitsOn.size, "finding", "findings")} ` +
        "that wait on one. The analysis decides again whether they are settled.";
      const given = FACT_QUESTIONS.filter((q, index) => factRow(index).known()).length;
      const reached = [...waitsOn]
        .filter(([, asked]) => asked.some(index => factRow(index).known())).map(([f]) => f);
      const lanes = new Set(reached.map(f => laneOfFinding.get(f)).filter(Boolean));
      reach.textContent = given
        ? `${counted(given, "answer reaches", "answers reach")} ${counted(reached.length, "finding", "findings")} in ${counted(lanes.size, "lane", "lanes")}. ` +
          "Code records each answer, and no model interprets it before the analysis. " +
          "The follow-up then runs the whole analysis once, and its report is final."
        : "No answer given yet.";
    };
    const list = drawList(ENTRIES, {
      reopen: false,
      onEdit: () => {
        showState();
        recount();
      },
      notes: (row) => {
        const lines = [];
        if (row.q.history) lines.push(h("div", { class: "meta question-history" }, HISTORY[row.q.history]));
        if ((row.q.findings || []).length) lines.push(usedBy(row.q.findings));
        return lines;
      },
    });
    list.followShares(savedShares);
    const left = () => list.left(QUESTION_ROWS.values(), savedShares);
    recentLogin.atOpen(RECENT_LOGIN);

    // A POST of the answers. Where the server refuses it for an old login,
    // the banner offers the login, `again` sends the answers again after the
    // confirm, and the error carries `reauth` and no message of its own.
    const post = async (body, again) => {
      let response;
      let reply;
      try {
        response = await fetch("/answer/" + encodeURIComponent(RUN), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        reply = response.ok ? await jsonOf(response) : null;
        // An accepted answer that is not JSON reads as a lost connection.
        if (response.ok && !reply) throw new Error();
      } catch {
        throw new Error("The connection was interrupted. Your answers are still on this page."
          + " Reload it to check what was saved.");
      }
      if (await recentLogin.refused(response, again)) {
        throw Object.assign(new Error(""), { reauth: true });
      }
      if (!response.ok) throw new Error(await messageOf(response, "The service did not save your answers. They are still on this page."));
      return reply;
    };
    // Save what is left to send, in as many requests as it needs, each naming the
    // revision the last one returned. A retry after a refusal for an old login
    // sends what is left then.
    const saveLeft = async (again) => {
      let before = "";
      for (;;) {
        const entries = left();
        const { sent, body } = nextRequest(entries, savedShares.others, rowAnswers());
        if (!sent.length) return;
        const now = JSON.stringify(body);
        // The service took these answers and does not hold them.
        if (now === before) throw new Error(NOT_KEPT);
        before = now;
        list.sending(QUESTION_ROWS.values(), entries, sent);
        const reply = await post({ ...body, save: true, revision }, again);
        revision = reply.revision;
        takeDraft(reply.draft);
        for (const row of QUESTION_ROWS.values()) list.followAnswer(row, startOf(row));
        list.followShares(savedShares);
        recount();
      }
    };
    const setBusy = (on) => {
      busy = on;
      save.disabled = update.disabled = on;
    };
    save.addEventListener("click", async () => {
      if (busy) return;
      if (!left().length) {
        showState("No new answers to save.");
        return;
      }
      setBusy(true);
      problem.hidden = true;
      showState("Saving…");
      try {
        await saveLeft(() => save.click());
        showState();
      } catch (error) {
        problem.textContent = error.message;
        problem.hidden = Boolean(error.reauth);
        showState(NOT_SAVED);
      } finally {
        setBusy(false);
      }
    });
    update.addEventListener("click", async () => {
      if (busy) return;
      setBusy(true);
      problem.hidden = true;
      showState("Starting the follow-up…");
      try {
        // The follow-up runs on the draft.
        await saveLeft(() => update.click());
        const reply = await post({ links: [], facts: [], revision }, () => update.click());
        // The form page follows a run's progress and opens its report.
        location.href = "/?follow=" + encodeURIComponent(reply.run);
      } catch (error) {
        problem.textContent = error.message;
        problem.hidden = Boolean(error.reauth);
        showState();
        setBusy(false);
      }
    });
    unsaved = () => busy || left().length > 0;
    // Leaving with answers that are not saved asks first.
    window.addEventListener("beforeunload", (event) => {
      if (busy || !left().length) return;
      event.preventDefault();
      event.returnValue = "";
    });
    showState();
    recount();
    el("question-actions").append(status, coverage, reach,
      h("p", { class: "hint" }, "Update report uses this report's one follow-up: the analysis runs " +
        "once more with your answers, and its report is final. A fact you do not know " +
        "stays open. This report stays available."),
      save, " ", update, problem);
  }

  // The invitation under the report: optional, and only where the report
  // asks something or can be corrected.
  if (ASKS) {
    const invite = h("div", { class: "invite" });
    const lead = h("p");
    lead.append(h("b", {}, "Have more information?"));
    invite.append(lead,
      h("p", { class: "meta" }, "Answer a question once, and use it for every finding that depends on it."));
    invite.append(button("Add information", () => {
      showSection("questions");
      el("question-index").querySelector("a")?.focus();
    }, "quiet"));
    el("invite").append(invite);
  } else if (RESUMED_BY) {
    const note = h("p", { class: "meta" }, "This report's follow-up has started. Its report is ");
    const link = h("a", {}, "here");
    link.href = `/report/${encodeURIComponent(RESUMED_BY)}`;
    note.append(link, ".");
    el("invite").append(note);
  } else if (FINAL && (CORRECTIONS.answers || []).length) {
    const note = h("p", { class: "meta" }, "This report is final. You can still ");
    const link = h("a", {}, "correct an answer");
    link.href = "?view=questions";
    link.addEventListener("click", (event) => {
      event.preventDefault();
      showSection("questions");
    });
    note.append(link, "; a correction runs nothing.");
    el("invite").append(note);
  }

  // ---- The analyses of the assessment -----------------------------------------
  // An assessment can hold an analysis for each framework, each with its own
  // report (webapp.joined_reports). Each analysis has a tab. The report of
  // another analysis loads when a reader opens its tab, from the page that the
  // service serves for it, and the code of this page draws it. So it passes the
  // checks of its own page, and a report that fails to load stops no other one.
  const JOINED = island("joined");
  const analysisName = ({ frameworks }) =>
    (frameworks.length ? frameworks.map(frameworkName).join(" · ") : "First analysis");
  const pageOf = (run) => `/report/${encodeURIComponent(run)}`;
  // The form page follows a run that is not finished, and it says why a run
  // ended with no report.
  const followOf = (run) => `/?follow=${encodeURIComponent(run)}`;
  // Each question of `marks` that another report answers in another way, in one
  // box for each report and each order of the answers.
  const newerBoxes = (marks) => {
    const boxes = new Map();
    marks.forEach(mark => {
      const key = `${mark.run} ${mark.order}`;
      if (!boxes.has(key)) {
        const name = mark.own ? "follow-up of this report" : `${analysisName(mark)} report`;
        const link = h("a", { href: pageOf(mark.run) }, name);
        const questions = h("ul");
        boxes.set(key, { questions, node: h("div", { class: "unknown newer-answer" }, ...(mark.failed
          ? ["The service could not compare the answers of this report with the ", link, "."]
          : ["The ", link, ` ${WORDS.answer_order[mark.order]}`, questions])) });
      }
      if (!mark.failed) boxes.get(key).questions.append(h("li", {}, mark.question));
    });
    return [...boxes.values()].map(({ node }) => node);
  };
  // Load the report of the run `run` and draw it in `box`.
  const loadReport = async (run, box) => {
    box.replaceChildren(h("p", { class: "meta", role: "status" }, "Loading the report…"));
    try {
      const answer = await fetch(pageOf(run));
      if (!answer.ok) throw new Error("no report");
      // A parsed document runs no script and loads nothing. The page reads only
      // its JSON blocks, and a login page holds none.
      const page = new DOMParser().parseFromString(await answer.text(), "text/html");
      const theirs = (id) => JSON.parse(page.getElementById(id).textContent);
      const report = h("div", {}, newerBoxes(theirs("newer")));
      reportAnalyses(theirs, { questionLink: () => null, goToRow }).drawAnalyses(report);
      box.replaceChildren(report);
    } catch {
      box.replaceChildren(h("p", { class: "problem", role: "alert" }, "This report did not load."),
        button("Try again", () => {
          // The button goes, so the focus moves to what takes its place.
          box.focus();
          loadReport(run, box);
        }));
    }
  };
  // The panel of another analysis: its state, and where its own page is.
  const analysisPanel = ({ frameworks, report, latest, state }) => {
    const name = analysisName({ frameworks });
    const word = WORDS.analysis_states[state];
    const box = h("div", { tabindex: "-1" });
    const node = h("section", { class: "other-analysis", "aria-label": name });
    if (report) {
      node.append(h("p", { class: "meta" }, `This is the report of the ${name} analysis. Its questions, its answers, its downloads and the notes on how it ran are on `,
        h("a", { href: pageOf(report) }, "its own page"), "."));
    }
    if (report && latest !== report) {
      node.append(h("p", { class: "meta" }, `Its follow-up: ${word}. `, h("a", { href: followOf(latest) }, "Open the follow-up")));
    }
    if (!report) {
      node.append(h("p", {}, `${name}: ${word}. `, latest && h("a", { href: followOf(latest) }, "Open this analysis")));
    }
    node.append(box);
    let asked = !report;
    const open = () => {
      if (!asked) loadReport(report, box);
      asked = true;
    };
    return { node, open };
  };
  const OWN = { node: el("own-analysis"), open: () => {} };
  let shownAnalysis = OWN;
  const TABS = JOINED.map(analysis => {
    const { own, report, latest, state } = analysis;
    const panel = own ? OWN : analysisPanel(analysis);
    const word = own || state === "completed" ? "" : ` · ${WORDS.analysis_states[state]}`;
    const href = own ? location.pathname : report ? pageOf(report) : latest ? followOf(latest) : "#";
    const tab = h("a", { href, on: { click: (event) => {
      event.preventDefault();
      showAnalysis(panel);
    } } }, analysisName(analysis) + word);
    el("analysis-choice").append(tab);
    if (!own) el("other-analyses").append(panel.node);
    return { tab, panel };
  });
  const showAnalysis = (shown) => {
    shownAnalysis = shown;
    TABS.forEach(({ tab, panel }) => {
      panel.node.hidden = panel !== shown;
      if (panel === shown) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    });
    shown.open();
  };
  el("analysis-choice").hidden = !TABS.length;
  showAnalysis(OWN);
  el("newer-answers").append(...newerBoxes(island("newer")));
  drawAnalyses(el("analyses"));
  // The three downloads: the report as Markdown and as JSON, each with the
  // Controls section, and its findings as CSV.
  for (const format of ["md", "json", "csv"]) {
    el(`export-${format}`).href = `/report/${encodeURIComponent(R.job.id)}/export.${format}`;
  }
  // The download icon opens a menu of the three formats.
  popupMenu(el("export-download"), el("export-menu"));

  // ---- About the analysis -----------------------------------------------------
  // A Source that a model read from an image says so beside its label, with
  // the image's digest, the model, and the shrink where the two sizes differ
  // (ADR 0164).
  const SOURCE_NOTES = WORDS.source_notes;
  const sourceLabel = s => {
    if (!s.image) return s.label;
    const { sha256, model, source_size: from, sent_size: to } = s.image;
    const shrunk = from.width !== to.width || from.height !== to.height
      ? `, shrunk from ${from.width} × ${from.height} to ${to.width} × ${to.height}`
      : "";
    return `${s.label} (${SOURCE_NOTES.image}, SHA-256 ${sha256}, by ${model}${shrunk})`;
  };
  // How this report was made: its identifiers, its times and the versions
  // that ran, each by a readable label with its whole value. A value the
  // report does not carry is left out, never made up.
  const facts = [
    ["Report ID", code(R.job.id)],
    [ADDS ? "Added to" : "Follow-up of", PARENT_RUN && Object.assign(h("a", {}, PARENT_RUN), {
      href: `/report/${encodeURIComponent(PARENT_RUN)}` })],
    ["Follow-up run", RESUMED_BY && Object.assign(h("a", {}, RESUMED_BY), {
      href: `/report/${encodeURIComponent(RESUMED_BY)}` })],
    // One time where the report started and finished in the same second.
    ["Started", fmt(R.job.created_at) !== fmt(R.job.completed_at) && fmt(R.job.created_at)],
    ["Generated", fmt(R.job.completed_at)],
    // "in the model", never "analysed". `elements_analyzed` is the embedded
    // model's own element count and nothing more: no stage records that an
    // element was examined. No field here supports the statement that every
    // element was examined.
    ["Elements in the model", String(R.elements_analyzed)],
    ["Frameworks", R.analyses.map(b => `${frameworkName(b.framework)} ${b.framework_version}`).join(", ")],
    ["Sources", R.input.sources.map(sourceLabel).join(", ")],
    ["Report schema", R.schema_version],
    ["Critic re-asks", String(R.job.revise_rounds)],
    ["Instruction digest", R.analysis_context && code(R.analysis_context.instruction_sha256)],
    ["Domain packs", R.analysis_context && R.analysis_context.domain_packs.join(", ")],
    ["Execution identity version", R.execution && String(R.execution.identity_version)],
    ["Review independence", R.execution && R.execution.review_independence],
    ["Builds", R.execution && Object.keys(R.execution.build).length
      && Object.entries(R.execution.build).map(([name, version]) => `${name} ${version}`).join(", ")],
  ];
  facts.filter(([, value]) => value).forEach(([label, value]) => {
    const term = h("dt", {}, label);
    const detail = h("dd");
    detail.append(value);
    el("report-facts").append(term, detail);
  });

  el("framework-notes").append(...drawNotes());

  // Each question by its Q number and label, with the reference the service
  // keys it by. The reference stays here, out of the question list.
  if (FACT_QUESTIONS.length) {
    const table = h("table");
    const head = h("tr");
    head.append(h("th", {}, "Q"), h("th", {}, "Question"), h("th", {}, "Reference"));
    table.append(head);
    FACT_QUESTIONS.forEach((q, index) => {
      const row = h("tr");
      row.append(cell(`Q${index + 1}`), cell(q.label), cell(code(q.key.filter(Boolean).join(" · "))));
      table.append(row);
    });
    el("question-refs").append(table);
    // How the reviewer named the open facts: from the fixed list of question
    // kinds, or in its own words.
    if (FALLBACK.typed + FALLBACK.free_text) {
      el("question-refs").append(h("div", { class: "meta" }, `The reviewer asked ${counted(FALLBACK.typed, "open fact", "open facts")} from the fixed list of ` +
        `questions and ${FALLBACK.free_text} in its own words.`));
    }
  } else {
    el("question-refs").append(h("div", { class: "meta" }, NO_QUESTIONS));
  }

  // ---- The system model, drawn ------------------------------------------------
  // The drawing of model_diagram.js, with its legend under it. The table
  // below holds the same facts in words, so it stays the text a reader and a
  // screen reader use. An element whose trust boundary the service inferred
  // says "trust boundary assumed" (SystemModel.assumed_zone_elements), and
  // whether a flow crosses a trust boundary is the service's reading too
  // (boundary_crossings), never the page's.
  // The noun of each element type, by its ID prefix, in the service's words
  // (ELEMENT_TYPE_NOUNS).
  const TYPE_NOUNS = island("element_type_nouns");
  // The column head of the trust boundary of an element.
  const BOUNDARY_HEAD = TYPE_NOUNS.boundary.charAt(0).toUpperCase() + TYPE_NOUNS.boundary.slice(1);
  const diagram = modelDiagram.draw(R.system_model, {
    typeNouns: TYPE_NOUNS,
    crossings: R.boundary_crossings,
    flowLabels: NAMES,
    assumed: new Set(island("assumed_zones")),
    paint,
    ariaLabel: ({ elements, flows, boundaries }) =>
      `Diagram of the system model, with ${counted(elements, "element", "elements")}; ` +
      `${TYPE_NOUNS.flow} count: ${flows}; ${TYPE_NOUNS.boundary} count: ${boundaries}. ` +
      "The table below lists the same elements.",
  });
  if (diagram) {
    const caption = h("figcaption", { class: "meta" });
    caption.append(modelDiagram.legend(TYPE_NOUNS));
    el("model-diagram").append(diagram, caption);
    // The same model as Mermaid text, written by the service, to paste into
    // a document that renders Mermaid.
    const mermaid = island("mermaid");
    if (mermaid) {
      const link = h("a", { class: "mermaid-link" }, "Download as Mermaid");
      link.href = URL.createObjectURL(new Blob([mermaid], { type: "text/plain" }));
      link.download = "system-model.mmd";
      caption.append(link);
    }
  } else {
    el("model-diagram").hidden = true;
  }

  // The model's elements, a table per kind. Each column names its attribute,
  // and every value the model does not state reads "unknown" in one style.
  // An element's ID shows on hover over its name.
  // Each cell gets its children as nodes, never markup: `technology`,
  // `protocol`, `authentication` and `data_classification` are free text
  // copied out of submitted prose.
  const mark = (v) => (v === "unknown" ? h("span", { class: "unk" }, "unknown") : String(v));
  // A control is `{state, detail}`. The detail is submitted prose, so it
  // lands as text.
  const controlMark = (c) => {
    const detail = c && typeof c.detail === "string" ? c.detail : "";
    if (c && c.state === "stated") return [detail];
    const word = c && c.state === "absent" ? "none" : mark("unknown");
    return detail ? [word, `; ${detail}`] : [word];
  };
  const named = (e) => cell(Object.hasOwn(HUES, e.id)
    ? elementTag(e.name, e.id, HUES[e.id])
    : Object.assign(h("span", {}, e.name), { title: e.id }));
  const zoneCell = (zone) => cell(zone === "unknown" ? mark(zone) : ref(zone));
  // The mark of each stated control, technology or protocol that no word of
  // its cited Source echoes.
  const UNBASED = new Map(MARK_WORDS.unbased.map(u => [`${u.element_id}>${u.attribute}`, u.line]));
  const withMark = (e, attribute, parts) => {
    const line = UNBASED.get(`${e.id}>${attribute}`);
    return line ? [...parts, h("span", { class: "meta" }, ` ${line}`)] : parts;
  };
  const markedControl = (e, attribute) => withMark(e, attribute, controlMark(e[attribute]));
  const markedValue = (e, attribute) => withMark(e, attribute, [mark(e[attribute])]);
  const ELEMENT_TABLES = [
    { title: "External entities", rows: R.system_model.external_entities,
      head: ["Name", BOUNDARY_HEAD, "Kind", "Assets"],
      cells: e => [named(e), zoneCell(e.trust_zone), cell(mark(e.kind)),
        cell(e.assets.length ? e.assets.join(", ") : "none stated")] },
    { title: "Processes", rows: R.system_model.processes,
      head: ["Name", BOUNDARY_HEAD, "Technology", "Exposure", "Presents"],
      cells: e => [named(e), zoneCell(e.trust_zone), cell(...markedValue(e, "technology")),
        cell(mark(e.exposure)), cell(mark(e.interface_kind))] },
    { title: "Data stores", rows: R.system_model.data_stores,
      head: ["Name", BOUNDARY_HEAD, "Technology", "Classification", "Encrypted at rest"],
      cells: e => [named(e), zoneCell(e.trust_zone), cell(...markedValue(e, "technology")),
        cell(mark(e.data_classification)), cell(...markedControl(e, "encryption_at_rest"))] },
    { title: "Data flows", rows: R.system_model.data_flows,
      head: ["Name", "From → to", "Protocol", "Authentication", "Encrypted in transit"],
      cells: e => [named(e), cell(ref(e.id)), cell(...markedValue(e, "protocol")),
        cell(...markedControl(e, "authentication")),
        cell(...markedControl(e, "encryption_in_transit"))] },
  ];
  ELEMENT_TABLES.filter(t => t.rows.length).forEach(t => {
    const table = h("table");
    const head = h("tr");
    t.head.forEach(header => head.append(h("th", {}, header)));
    table.append(head);
    t.rows.forEach(e => {
      const row = h("tr");
      row.append(...t.cells(e));
      table.append(row);
    });
    el("elements").append(h("h3", {}, `${t.title} (${t.rows.length})`), table);
  });

  // Each flow that crosses a trust boundary, or may cross one because a zone
  // is not stated. A crossing one of whose zones the service inferred says
  // so here, so a reader does not have to join it to the assumptions to find
  // out that it rests on a placement nobody stated.
  const listed = (id, title, items, line) => {
    el(`${id}-title`).textContent = `${title} (${items.length})`;
    items.forEach(item => {
      const li = h("li");
      li.append(...line(item));
      el(id).append(li);
    });
    el(`${id}-title`).hidden = el(id).hidden = !items.length;
  };
  listed("crossings", "Boundary crossings", R.boundary_crossings, c => [
    ref(c.flow_id), " | ", ref(c.source_zone), " ", arrow(), " ", ref(c.destination_zone),
    ...(c.decided ? [] : [" — may cross, because a trust boundary is not stated"]),
    ...c.assumed_endpoints.flatMap(id => [" — assumed trust boundary for ", ref(id)]),
  ]);
  listed("assumptions", "Assumptions", R.system_model.assumptions, a => [
    ref(a.element_id), ` | ${a.assumption} — ${a.basis}`,
  ]);
  // Each element and data flow that the analyst added to a confirmed reading,
  // as the service decided it (Report.analyst_added).
  listed("added", MARK_WORDS.analyst_added, R.analyst_added, id => [ref(id)]);

  // What the model leaves open, on the most elements first. An element
  // whose fact this report asks links to its question.
  const GAPS = island("gaps");
  if (GAPS.length) {
    const table = h("table");
    const head = h("tr");
    head.append(h("th", {}, "Open"), h("th", {}, "Elements"), h("th", {}, "Where"));
    table.append(head);
    GAPS.forEach(g => {
      const words = NAMES[g.attribute] || g.attribute;
      const where = h("td");
      g.elements.forEach((e, i) => {
        if (i) where.append(" | ");
        where.append(ref(e.id));
        if (QUESTION_ROWS.has(questionKey(e.key)) && ASKS) {
          const answer = h("a", {}, "Answer");
          answer.href = "?view=questions";
          answer.addEventListener("click", (event) => {
            event.preventDefault();
            goToQuestion(e.key);
          });
          where.append(" (", answer, ")");
        }
      });
      const row = h("tr");
      row.append(cell(words[0].toUpperCase() + words.slice(1)), cell(String(g.elements.length)), where);
      table.append(row);
    });
    el("model-gaps").append(table);
  } else {
    el("model-gaps").append(h("div", { class: "meta" }, "The system model states every attribute."));
  }

  // The pipeline: a table of the steps that called a model, with each
  // execution fingerprint shown once with the steps that share it, and the
  // code steps on one line. The fingerprint is the whole value, to copy:
  // sha256 of the requested route, the served build, the resolved tier
  // sampling, the instruction digest and the build versions.
  const seconds = (ms) => `${(ms / 1000).toFixed(1)} s`;
  const called = R.nodes.filter(n => n.model);
  if (called.length) {
    const table = h("table");
    const head = h("tr");
    head.append(h("th", {}, "Step"), h("th", {}, "Model"), h("th", {}, "Time"));
    table.append(head);
    called.forEach(n => {
      const row = h("tr");
      row.append(cell(n.node), cell(code(n.model)), cell(seconds(n.duration_ms)));
      table.append(row);
    });
    el("nodes").append(table);
    const shared = new Map();
    called.filter(n => n.execution_fingerprint).forEach(n =>
      shared.set(n.execution_fingerprint, [...(shared.get(n.execution_fingerprint) || []), n.node]));
    shared.forEach((steps, fingerprint) => {
      const line = h("div", { class: "meta" });
      const value = h("code", { class: "fingerprint" }, fingerprint);
      value.title = "execution-identity fingerprint";
      line.append(steps.length === called.length ? "Fingerprint of every model step: "
        : `Fingerprint of ${steps.join(", ")}: `, value);
      el("nodes").append(line);
    });
  }
  const local = R.nodes.filter(n => !n.model);
  if (local.length) {
    el("nodes").append(h("div", { class: "meta" }, `Code steps: ${local.map(n => `${n.node} ${n.duration_ms} ms`).join(" · ")}`));
  }
  // per-tier resolved sampling (provenance clear block)
  Object.entries(R.sampling || {}).forEach(([tier, params]) => {
    const set = Object.entries(params).filter(([, v]) => v !== null)
      .map(([k, v]) => `${k} = ${v}`).join(", ");
    const row = h("div", { class: "meta" });
    row.append(`Tier ${tier} sampling: ${set} `, h("span", { class: "m" }, "(others: model default)"));
    el("nodes").append(row);
  });

  // ---- The complete export ---------------------------------------------------
  // The export is this page as one document: every section and finding open,
  // each question with its findings and its history, and About the analysis
  // as an appendix. It reads the same data, and it leaves out the editors: a
  // link says where to answer the questions online. A print is the export.
  const exportQuestions = el("export-questions");
  exportQuestions.append(h("h2", { class: "view-title" }, FINAL ? EARLIER_HEADING : "Questions"));
  if (ASKS) {
    const online = location.origin + location.pathname + "?view=questions";
    const note = h("p", { class: "meta" }, "To answer these questions, open this report online: ");
    const link = h("a", {}, online);
    link.href = online;
    note.append(link);
    exportQuestions.append(note);
  }
  // The rows the Questions section draws, under their group headings. An
  // earlier answer prints as its text; an open question prints its history
  // and the findings it informs.
  // An answer a share wrote in whole prints so, with how many elements the share
  // covers (ADR 0114). A corrected answer is its element's own.
  // Each answer here is one that the run read, so the shares are those of the run.
  const shareOfKey = sharesByKey((FINAL ? CORRECTIONS : EARLIER).shares || []);
  const byGroup = new Map();
  ENTRIES.forEach(entry => {
    const group = entry.q.group_heading;
    if (!byGroup.has(group)) byGroup.set(group, []);
    byGroup.get(group).push(entry);
  });
  byGroup.forEach((entries, group) => {
    exportQuestions.append(h("h3", {}, group));
    entries.forEach(({ q, kind }) => {
      const item = h("div", { class: "export-question" });
      item.append(h("b", {}, kind === "link" ? q.principal : q.label));
      if (q.answer) {
        item.append(h("div", { class: "meta" }, `Answer: ${kind === "link" ? linkAnswerText(q.answer) : answerText(q.answer)}`));
        const share = kind === "fact" && !q.corrected && shareOfKey.get(questionKey(q.key));
        if (share && sameAnswer(q.answer, share.answer)) item.append(h("div", { class: "meta" }, `One shared answer for ${counted(coveredCount([share]), "element", "elements")}`));
      }
      item.append(...correctionNote(q));
      if (q.history) item.append(h("div", { class: "meta" }, HISTORY[q.history]));
      if ((q.findings || []).length) {
        item.append(h("div", { class: "meta" }, USED_BY +
          q.findings.map(f => (FINDINGS.get(f) || { id: f }).id).join(" \u00b7 ")));
      }
      exportQuestions.append(item);
    });
  });
  if (!ENTRIES.length) exportQuestions.append(h("p", { class: "meta" }, NO_QUESTIONS));

  // Entering the export opens what was closed and shows every section;
  // leaving it closes those again and returns to the section the reader was
  // in, so the reader's own view comes back as it was.
  let beforeExport = null;
  const enterExport = () => {
    if (beforeExport) return;
    beforeExport = {
      section: SECTIONS.find(name => !el(`${name}-view`).hidden) || "report",
      analysis: shownAnalysis,
      closed: [...document.querySelectorAll("details:not([open])")],
    };
    document.body.classList.add("exporting");
    beforeExport.closed.forEach(d => { d.open = true; });
    el("report-view").hidden = false;
    showAnalysis(OWN);
    el("questions-view").hidden = true;
    exportQuestions.hidden = !KATRA_ASKS;
    el("about-view").hidden = false;
    el("preview-bar").hidden = false;
  };
  const leaveExport = () => {
    if (!beforeExport) return;
    beforeExport.closed.forEach(d => { d.open = false; });
    document.body.classList.remove("exporting");
    exportQuestions.hidden = true;
    el("preview-bar").hidden = true;
    const { section, analysis } = beforeExport;
    beforeExport = null;
    showAnalysis(analysis);
    showSection(section);
  };
  el("export-preview").addEventListener("click", () => {
    enterExport();
    el("export-close").focus();
  });
  el("export-close").addEventListener("click", () => {
    leaveExport();
    el("export-preview").focus();
  });
  el("export-print").addEventListener("click", () => window.print());
  // A print outside the preview prints the export too, and leaves it after.
  let printedExport = false;
  window.addEventListener("beforeprint", () => {
    printedExport = !beforeExport;
    enterExport();
  });
  window.addEventListener("afterprint", () => {
    if (printedExport) leaveExport();
    printedExport = false;
  });

  // The section ?view= names, and a link from elsewhere lands on its target,
  // opened.
  const view = new URLSearchParams(location.search).get("view");
  showSection(SECTIONS.includes(view) ? view : "report");
  const landed = location.hash && document.getElementById(location.hash.slice(1));
  if (landed) {
    const holder = SECTIONS.find(name => el(`${name}-view`).contains(landed));
    if (holder) showSection(holder);
    openTo(landed);
    landed.scrollIntoView();
  }
