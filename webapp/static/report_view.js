  // Every string in R is untrusted: model-authored from the submitter's own
  // prose, or supplied by the caller. None of it is escaped for HTML.
  //
  // So nothing on this page interpolates a value into innerHTML. Text goes in
  // as textContent and structure is built as DOM nodes — which is why there is
  // no escape helper here to forget to call. A forgotten `textContent` shows
  // junk text and runs no script.
  //
  // `append` is the primitive that makes this cheap: it takes nodes and
  // strings, and a string always becomes a text node, never markup.
  const R = JSON.parse(document.getElementById("report").textContent);
  // The state of an answer that did not save.
  const NOT_SAVED = "Not saved";
  // The button that opens a clamped quote.
  const SHOW_FULL_QUOTE = "Show full quote";
  // The lead of the list of the items that use one item.
  const USED_BY = "Used by: ";
  // The heading of the analysis of one framework.
  const frameworkHeading = (block) => `${frameworkName(block.framework)} · v${block.framework_version}`;
  // The units each framework answers for, joined server-side: this page knows
  // no package, so which claim rules on which unit and what a unit says are
  // both handed to it. Same escape, same discipline — every string below is
  // still untrusted and still goes in as text.
  const UNITS = JSON.parse(document.getElementById("units").textContent);
  // The run whose answers started this one, or that this one adds a framework
  // to, or null.
  const PARENT_RUN = JSON.parse(document.getElementById("parent_run").textContent);
  // The recent-login window and whether the page asks for a login at open,
  // where a save of the page needs a recent login (ADR 0139). Empty otherwise.
  const RECENT_LOGIN = JSON.parse(document.getElementById("recent_login").textContent);
  // The missing controls two or more confirmed findings rest on, grouped and
  // ordered server-side. Each finding is placed under one control.
  const FIXES = JSON.parse(document.getElementById("fixes").textContent);
  // The principals no element stands for yet, ranked server-side by how many
  // stated facts an answer would place. The page only renders what it is handed.
  const LINK_QUESTIONS = JSON.parse(document.getElementById("link_questions").textContent);
  // The open facts the conditional findings rest on, ranked server-side so
  // with the most-cited fact first. The page only renders them.
  const FACT_QUESTIONS = JSON.parse(document.getElementById("fact_questions").textContent);
  // How many of the reviewer's open facts used the fixed list of questions,
  // and how many it wrote in its own words, counted server-side.
  const FALLBACK = JSON.parse(document.getElementById("question_fallback").textContent);
  // True for a report the follow-up wrote: it asks nothing more (ADR 0054).
  const FINAL = JSON.parse(document.getElementById("final").textContent);
  // The review marks code settles without a re-ask, from the server.
  const SETTLED_KINDS = JSON.parse(document.getElementById("settled_kinds").textContent);
  // False for an analysis submitted with no questions: its report has no
  // Questions section.
  const KATRA_ASKS = JSON.parse(document.getElementById("asks").textContent);
  // The run this report's follow-up started, where one locks it: the report
  // then asks nothing, and its follow-up's report is the next one to read.
  const RESUMED_BY = JSON.parse(document.getElementById("resumed_by").textContent);
  // A final report's answers, the corrections kept beside it, and the
  // findings they reach, built server-side (ADR 0054). Empty otherwise.
  const CORRECTIONS = JSON.parse(document.getElementById("corrections").textContent);
  const CORRECTED = new Set(CORRECTIONS.findings || []);
  // A first report's answers and link answers, built server-side, so its
  // follow-up can take a new answer to each. Empty otherwise.
  const EARLIER = JSON.parse(document.getElementById("earlier").textContent);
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
  // Where each finding's facts came from, built server-side: the label of the
  // owner's answers Source, the attributes the owner answered, and why each
  // conditional finding's facts are still open.
  const PROVENANCE = JSON.parse(document.getElementById("provenance").textContent);
  // A display label for each element ID, a flow's as its two endpoints, and
  // for each evidence reference a lane may cite, such as an unstated attribute
  // or a boundary crossing. Built server-side by
  // katra.open_facts.reference_labels, so the page parses no
  // reference.
  const NAMES = JSON.parse(document.getElementById("names").textContent);
  // The hue of each element, from katra.element_hues: its tags,
  // its box in the diagram and the Mermaid download share it.
  const HUES = JSON.parse(document.getElementById("element_hues").textContent);
  // Each data flow by its ID, so a reference to one draws its two endpoints.
  const FLOWS = new Map(R.system_model.data_flows.map(flow => [flow.id, flow]));
  // The field each framework stamps a finding's lane into, or null where it
  // stamps none: the service's own table, so a framework added later needs
  // no edit here.
  const LANES = JSON.parse(document.getElementById("lanes").textContent);
  const laneOf = (framework, claim) => LANES[framework] ? claim[LANES[framework]] : null;
  // How each finding moved since the report a follow-up's answers came from,
  // matched server-side by katra.report_changes. Empty for any
  // other report.
  const CHANGES = JSON.parse(document.getElementById("changes").textContent).findings || [];
  const CHANGED = new Map(CHANGES.filter(c => c.change !== "gone")
    .map(c => [`${c.framework}/${c.claim_id}`, c]));
  const ANSWERED_ATTRIBUTES = new Set(
    (PROVENANCE.answered_attributes || []).map(([element, attribute]) => `${element}>${attribute}`));
  const CONDITIONS = PROVENANCE.conditions || {};
  // The words for each value of a closed service set, from the service
  // (webapp.page_words.REPORT_WORDS).
  const WORDS = JSON.parse(document.getElementById("report_words").textContent);
  // Why an open fact is still open, as the owner reads it.
  const WHY_OPEN = WORDS.why_open;
  // A page shows a framework by its display name, and an anchor keeps its
  // registry name.
  const frameworkName = (name) => WORDS.framework_names[name];
  // The words of each mark beside a judgement that code cannot prove, from the service
  // (katra.report_marks). None of them is a warning.
  const MARK_WORDS = JSON.parse(document.getElementById("report_marks").textContent);
  const code = (text) => h("code", {}, text);
  // The line of a report with no question.
  const NO_QUESTIONS = "This report asks no questions.";
  // The warning sign of a caveat, drawn as an icon and not as a character,
  // so that no font draws it as an emoji. The words beside it say the warning.
  const warningIcon = () => {
    const icon = svg("svg", { "aria-hidden": "true", class: "warning-icon", viewBox: "0 0 24 24", width: 14, height: 14,
      fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round" });
    ["M12 3 2 21h20Z", "M12 10v5", "M12 18h.01"].forEach(d => icon.append(svg("path", { d })));
    return icon;
  };
  // A caveat note: the warning icon, then the words.
  const caveat = (...content) => {
    const note = h("div", { class: "caveat" });
    note.append(warningIcon(), ...content);
    return note;
  };
  // A model writes an identifier the way the prompt hands it over: in
  // backticks. A span that is an element's ID or an evidence reference shows
  // its label, and the identifier stays on hover, so a description reads
  // "Storefront API" rather than `process:storefront-api`. Every other span
  // becomes a `code` element, in the face the element table below shows
  // identifiers in.
  //
  // A pair of backticks around a non-empty span is the entire grammar. No
  // other Markdown is read, and an unpaired backtick stays a backtick: this
  // renders one sentence of prose, and half an emphasis rule reads worse than
  // the raw character does.
  //
  // Still no string that becomes markup — the pieces are text nodes and `code`
  // elements, appended. A quote never comes through here. Its text is the
  // submitter's own words, and a backtick among them is one of those words.
  const CODE_SPAN = /`([^`\n]+)`/g;
  // An element's colour on a node: its hue as the --h custom property, which
  // the CSS reads. A property set through the style object passes the CSP.
  const paint = (node, id) => {
    if (Object.hasOwn(HUES, id)) node.style.setProperty("--h", String(HUES[id]));
    return node;
  };
  // A labelled identifier as a tag in its element's colour, the identifier on
  // hover; a zone or another reference takes a grey tag.
  const hueOf = (id) => (Object.hasOwn(HUES, id) ? HUES[id] : undefined);
  const tag = (id) => elementTag(NAMES[id], id, hueOf(id));
  const arrow = () => {
    const glyph = h("span", { class: "flow-arrow" }, "\u2192");
    glyph.setAttribute("aria-hidden", "true");
    return glyph;
  };
  // A flow as its two endpoint tags with an arrow, its name and ID on hover;
  // any other labelled identifier as its tag; anything else as code.
  const ref = (id) => {
    const flow = FLOWS.get(id);
    if (flow && Object.hasOwn(NAMES, flow.source) && Object.hasOwn(NAMES, flow.destination)) {
      const chip = h("span", { class: "ref-flow" });
      chip.title = `${flow.name} (${id})`;
      chip.setAttribute("aria-label", `${NAMES[flow.source]} to ${NAMES[flow.destination]}`);
      chip.append(tag(flow.source), arrow(), tag(flow.destination));
      return chip;
    }
    return Object.hasOwn(NAMES, id) ? tag(id) : code(id);
  };
  const prose = (text) => {
    const line = String(text);
    const frag = document.createDocumentFragment();
    let end = 0;
    for (const span of line.matchAll(CODE_SPAN)) {
      frag.append(line.slice(end, span.index), ref(span[1]));
      end = span.index + span[0].length;
    }
    frag.append(line.slice(end));
    return frag;
  };
  // An element of the prose `text`, for the fields a model wrote rather than the ones this page words.
  const proseEl = (tagName, cls, text) => {
    const n = h(tagName, { class: cls });
    n.append(prose(text));
    return n;
  };
  const lbl = (text) => h("span", { class: "lbl" }, text);
  const cell = (...kids) => { const n = h("td"); n.append(...kids); return n; };

  // The label of a scope state and what it means to a reader.
  const SCOPE_STATE = WORDS.scope_state;

  // The label and the meaning of a rejected claim that rules on its unit, by
  // the step that ended it. For `evidence` the page says which reader ruled:
  // the lane excluded it and the critic agreed, while "Does it apply here?" on
  // the same row still carries the rule's own answer, which may be unknown.
  const UNIT_RULING = WORDS.unit_ruling;
  // The heading of the group of findings a Control row covers, and the words
  // that name each row, by framework, Control ID and unit
  // (MITIGATION_HEADING, row_names).
  const MITIGATION = JSON.parse(document.getElementById("mitigation").textContent);
  // Each claim of a block against the words that name each row that covers
  // it, from the block's mitigating_rows and the names of one framework. A
  // row the names do not hold reads as "", as mitigating_controls reads it.
  // Own keys only: a key from a stored report never reads an inherited
  // property of the object.
  const coveringNames = (rows, names) => {
    const covering = new Map();
    rows.forEach(r => {
      if (!covering.has(r.claim_id)) covering.set(r.claim_id, []);
      const units = Object.hasOwn(names, r.control) ? names[r.control] : {};
      covering.get(r.claim_id).push(Object.hasOwn(units, r.unit) ? units[r.unit] : "");
    });
    return covering;
  };

  // The same for a claim's verdict, in the service's words (UNIT_VERDICT_WORDS).
  const UNIT_VERDICT = JSON.parse(document.getElementById("unit_verdict_words").textContent);

  // A rejection for `evidence` rules on the unit a draft names: for a
  // framework that answers in units, it means the unit does not apply. It is
  // an answer about the requirement, so it belongs on the requirement's own
  // row and not in the list of drafts that argued badly. Only a block with unit rows reads it so:
  // for a framework whose claims are an open set, an `evidence` rejection is a
  // draft that failed on its own substance, and it stays dismissed. A
  // rejection with no cause, from a report read back, is a ruling too, as
  // `RuledClaim.rules_on_unit` reads it.
  const answersInUnits = (block) => (UNITS[block.framework] || []).length > 0;
  const rulingStep = (c) => c.verdict.rejected_because ?? "evidence";
  const rulesOnUnit = (block, c) =>
    answersInUnits(block) && c.verdict.status === "rejected"
    && Object.hasOwn(UNIT_RULING, rulingStep(c));

  // Each kind named in its own words, so they read as different *kinds* of
  // justification rather than formattings of one. The two attribute kinds
  // carry identical fields, and so do the two assertion kinds, so this line
  // tells a reader "nobody said" from "somebody said".
  const GROUND_KIND = WORDS.ground_kind;
  // Past this, a quote is clamped to three lines behind a toggle. Short quotes
  // are the common case and get no affordance.
  const CLAMP_OVER = 220;

  // Every mark sits in the block whose claims it points at, so these are
  // built per block rather than once for the page. Claim IDs are unique only
  // *within* a block — two frameworks may legitimately compose the same string
  // for unrelated things — so a page-wide map would collide the moment a report
  // carries two frameworks.
  function marksOf(block) {
    // Each claim's quotes that the service looked for in their named source
    // and could not find, so removed from its grounds, in the service's words
    // (unverified_by_claim).
    const unverified = new Map(Object.entries(MARK_WORDS.unverified[block.framework] || {}));
    // Quotes the service rewrote to the source's own nearest span. The ground
    // shows the submitter's words; this carries what the agent wrote.
    const repaired = new Map(
      (block.repaired_quotes || []).map(r => [`${r.claim_id}#${r.index}`, r])
    );
    // Every element ID a description cites that the embedded model does not
    // contain, gathered under the claim that cites it.
    // Element IDs a claim named structurally that the model does not contain.
    // Dropped from the claim and listed here, the way a prose mention is.
    const references = new Map();
    (block.unresolved_references || []).forEach(m => {
      if (!references.has(m.claim_id)) references.set(m.claim_id, []);
      references.get(m.claim_id).push(m.element_id);
    });
    const mentions = new Map();
    (block.unresolved_mentions || []).forEach(m => {
      if (!mentions.has(m.claim_id)) mentions.set(m.claim_id, []);
      mentions.get(m.claim_id).push(m.mention);
    });
    // Every evidence reference a claim cited that its job's catalog did not
    // hold. Unlike an unverified quote there is nothing to render in the
    // grounds list — no ground was ever built from these — so the note is the
    // only trace a reader gets that the agent reached for a fact that does not
    // exist.
    const composed = new Map();
    (block.unresolved_evidence || []).forEach(m => {
      if (!composed.has(m.claim_id)) composed.set(m.claim_id, []);
      composed.get(m.claim_id).push(m.reference);
    });
    // Claims offering no countermeasure and carrying no unknown that would
    // excuse offering none. A framework that recommends nothing declares no
    // such mark, so this is empty for it rather than absent — the same shape
    // either way.
    const unmitigated = new Set((block.missing_mitigations || []).map(m => m.claim_id));
    // Claims the service dropped because they named an identifier this
    // framework does not have -- an ASVS requirement number the standard does
    // not publish. Unlike every mark above, these do NOT key to a surviving
    // claim: the claim is gone, which is why they render as a block-level note
    // rather than on a finding. The title is the only trace of what was lost.
    const unknown = (block.unknown_claim_identities || []);
    // Claims the service dropped because every ground they cited was lost --
    // a quote the source does not contain, or a reference the catalog does
    // not hold. Dropped the same way, listed the same way, and the reason
    // carries the lost quote or reference so a reader can judge the loss.
    const groundless = (block.dropped_claims || []);
    // How the critic's rulings failed to reconcile with its drafts: the
    // first-pass problems the bounded re-ask was asked to fix, the changes the
    // re-ask made that no problem named (unbriefed-change), and the rulings
    // code dropped without a re-ask (SETTLED_KINDS). These key to a claim that
    // may or may not be in the block -- a dropped draft is ruled on the second
    // pass and a ruling on an invented ID never had a claim -- so they render
    // as block-level notes rather than on a finding, grouped by kind.
    const unreconciled = (block.unreconciled_rulings || [])
      .filter(m => !SETTLED_KINDS.includes(m.kind));
    const settled = (block.unreconciled_rulings || [])
      .filter(m => SETTLED_KINDS.includes(m.kind));
    // Claims the review kept on a unit that only a Control row kept from the
    // deferred set, where no row covers them. The job holds no evidence of the
    // kind their unit needs, so the unit is listed as needing other evidence,
    // and the claim is gone from the block.
    const returned = (block.returned_claims || []);
    // Whether the fan-in checked this block's quotes. Only `true` says it did:
    // a block from before schema 3.5 holds null, and it reads as unchecked.
    const unchecked = block.quotes_checked !== true;
    // The "Based on" line of each claim: the Sources its grounds name.
    const sources = new Map(Object.entries(MARK_WORDS.sources[block.framework] || {}));
    // The questions of the rules that the agent says each claim answers, and the
    // ones it named that the service dropped (answered_leads,
    // dropped_candidate_lines).
    const { leads, by_claim: byClaim } = MARK_WORDS.answered[block.framework] || { leads: [], by_claim: {} };
    const answered = new Map(Object.entries(byClaim).map(([claim, places]) => [claim, places.map(i => leads[i])]));
    const notAsked = new Map(Object.entries(MARK_WORDS.dropped_candidates[block.framework] || {}));
    const asked = new Set([...(block.answered_candidates || []), ...(block.unresolved_candidates || [])]
      .map(m => m.claim_id));
    return { asked, answered, notAsked, unverified, repaired, references, mentions, composed, unmitigated, unknown, groundless, unreconciled, settled, returned, unchecked, sources };
  }

  // The label over the reason why a unit applies or does not.
  const APPLIES_HERE = "Does it apply here?";
  // The label of each severity level.
  const SEV = WORDS.severity;
  // Every severity level, most severe first: the service's own order.
  const SEV_ORDER = JSON.parse(document.getElementById("severity_order").textContent);
  // A finding's severity level and its mitigations' summaries, or nothing
  // where its record declares no such field. The CSV export reads the same
  // cells through `JUDGEMENT_CELLS`, and
  // `test_the_report_page_reads_the_judgement_cells_the_csv_writes` holds the
  // two to each other.
  const severityLevel = (t) => (t.severity ? t.severity.level : "");
  const mitigationSummaries = (t) => (t.mitigations || []).map((m) => m.summary);
  // The label of each verdict status, in the service's words (VERDICT_LABELS),
  // and the glyph beside it on a finding's row.
  const VERDICT = JSON.parse(document.getElementById("verdict_labels").textContent);
  const VERDICT_GLYPH = { "confirmed": "✓", "needs-info": "?", "rejected": "✕" };
  // The colour of a severity level: the style sheet names one for each level.
  const svar = (lvl) => `var(--sev-${lvl})`;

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
  // One grounds entry. Every string here is model-authored or lifted verbatim
  // out of the submitter's own prose, so it goes in as text and never as markup.
  //
  // Grounds are the neutral half of a claim: every kind is a property of the
  // shared System Model and of the submission, not of any framework's method,
  // so this renders identically in every block.
  function groundEntry(marks, claimId, ground, index) {
    const row = h("div", { class: "ground " + ground.kind });
    row.append(h("div", { class: "kind" }, GROUND_KIND[ground.kind]));
    const body = h("div", { class: "body" });
    if (ground.kind === "quote") {
      // The quotation marks assert a verbatim span the service found. When it
      // did not look, they come off — the claim they make is the one no check
      // read. A quote the check did not find is not a ground at all.
      body.textContent = marks.unchecked ? ground.text : `\u201c${ground.text}\u201d`;
      row.append(body);
      if (ground.text.length > CLAMP_OVER) {
        body.classList.add("clamped");
        const more = button(SHOW_FULL_QUOTE, () => {
          const clamped = body.classList.toggle("clamped");
          more.textContent = clamped ? SHOW_FULL_QUOTE : "Show less";
        }, "more");
        row.append(more);
      }
      const cite = h("div", { class: "cite" });
      // An owner's answer is an assertion the service did not check, and it
      // says so rather than reading like the description.
      const own = ground.source_label === PROVENANCE.answers_label;
      cite.append(own ? "\u2014 your answer; the service did not check it"
        : marks.unchecked ? `\u2014 ${ground.source_label}; the service did not check this quote`
        : `\u2014 ${ground.source_label}`);
      row.append(cite);
      const repaired = marks.repaired.get(`${claimId}#${index}`);
      if (repaired) {
        const note = h("div", { class: "cite unverified" });
        const moved = (repaired.moved || []).length
          ? ` \u2014 changed a ${repaired.moved.join(" and a ")}`
          : "";
        const scan = repaired.scan_complete === false ? ", scan cut short" : "";
        note.append(`\u270e replaced the agent's wording (similarity ${repaired.similarity}${scan})${moved}: `);
        note.append(document.createTextNode(repaired.written));
        row.append(note);
      }
      return row;
    }
    if (ground.kind === "unknown-attribute" || ground.kind === "absent-attribute") {
      body.append(ref(ground.element_id), " \u2192 ", ref(ground.attribute));
      if (ANSWERED_ATTRIBUTES.has(`${ground.element_id}>${ground.attribute}`)) {
        body.append(h("span", { class: "cite" }, " (your answer; the service did not check it)"));
      }
    } else if (ground.kind === "derived-fact") {
      body.append(ref(ground.flow_id));
    } else if (ground.kind === "absent-element") {
      body.append(code(ground.term));
    } else {
      // An assertion row: its reference is a digest with no short label, so
      // ref shows the reference itself.
      body.append(ref(ground.assertion));
    }
    row.append(body);
    return row;
  }

  function groundsBlock(marks, t) {
    const block = h("div", { class: "grounds" });
    block.append(lbl("Grounds \u2014 why this was raised"));
    if (marks.sources.has(t.id)) block.append(h("p", { class: "meta" }, marks.sources.get(t.id)));
    t.grounds.forEach((g, i) => block.append(groundEntry(marks, t.id, g, i)));
    (marks.unverified.get(t.id) || []).forEach(line => {
      const cite = h("div", { class: "cite unverified" });
      cite.append(warningIcon(), line);
      block.append(cite);
    });
    return block;
  }

  // The elements that a lead is about, each as its tag.
  const leadElements = (ids) => {
    const about = h("div", { class: "refs" });
    ids.forEach((id, i) => about.append(...(i ? [" | "] : []), ref(id)));
    return about;
  };
  // Each open comparison of a lead, with its facts, then the count of the
  // comparisons that the service leaves out.
  const leadComparisons = (lead) => {
    const shown = lead.comparisons.map(each => {
      const open = h("div", { class: "comparison" });
      const facts = h("ul");
      each.facts.forEach(fact => facts.append(h("li", { class: "meta" }, fact)));
      open.append(`${each.reason}:`, facts);
      return open;
    });
    return lead.left_out ? [...shown, h("p", { class: "meta" }, `${lead.left_out}.`)] : shown;
  };
  // The questions that the agent says a finding answers, with what the scopes
  // of the facts behind each one leave open. The first finding that answers a
  // lead shows its comparisons, and each other one names that finding. The
  // words are the service's, and a fact quotes the submission, so each string
  // goes in as text.
  function answeredBlock(marks, t) {
    const block = h("div", { class: "field answered" });
    const leads = marks.answered.get(t.id) || [];
    if (leads.length) {
      block.append(h("div", { class: "lbl" }, MARK_WORDS.answered_heading));
      block.append(h("p", { class: "meta" }, MARK_WORDS.answered_note));
    }
    const list = h("ul");
    leads.forEach(lead => {
      const item = proseEl("li", null, lead.question);
      item.append(leadElements(lead.element_ids));
      if (lead.scopes) item.append(h("p", { class: "unknown" }, lead.scopes));
      const here = lead.shown_in === t.id;
      if (!here && lead.comparisons.length) item.append(h("p", { class: "meta" }, `${lead.elsewhere}.`));
      if (here) item.append(...leadComparisons(lead));
      list.append(item);
    });
    if (leads.length) block.append(list);
    (marks.notAsked.get(t.id) || []).forEach(line => block.append(caveat(line)));
    return block;
  }

  // ---- Findings -----------------------------------------------------------
  // A finding is one row that opens in place. The closed row shows its
  // severity, its title, its next action and its ID. The open row holds
  // everything the report says about it, so concision comes from the closed
  // row and nothing is removed.
  //
  // Built from the neutral shape and *widened* by whatever the framework's
  // own record carries: a consumer that does not know a framework reads an
  // ID, a title, a description, the elements and the grounds. So each extra
  // renders behind a presence test rather than being assumed: a claim with no
  // severity gets no severity, not a row that throws reading
  // `undefined.level`. Adding a framework needs no edit here.

  // A finding's anchor, for a link from a question or a gap to reach.
  const findingId = (t) => `finding-${t.framework}-${t.id}`;
  const findingKey = (t) => `${t.framework}/${t.id}`;
  // Each finding by `framework/claim`, for the questions to name.
  const FINDINGS = new Map(R.analyses.flatMap(block =>
    [...block.claims, ...block.rejected_claims].map(c => [`${block.framework}/${c.id}`, c])));
  // The heading over a finding's two recommendations, by its verdict: a
  // conditional finding's are not actions yet, and a dismissed one's are not
  // actions at all.
  const RECOMMENDATIONS = WORDS.recommendations;
  // The first thing a reader can do about a finding, for its closed row.
  const nextAction = (t) => {
    const waits = CONDITIONS[findingKey(t)] || [];
    if (t.verdict.status === "needs-info" && waits.length) {
      return `Information needed: ${waits[0].label}`;
    }
    if (t.verdict.status === "rejected") return "Dismissed";
    const [first] = mitigationSummaries(t);
    return first ? prose(first) : "";
  };

  function findingBody(marks, t) {
    const body = h("div", { class: "finding-body" });
    // A follow-up's finding says how it moved since the report the answers
    // came from.
    const moved = CHANGED.get(findingKey(t));
    if (moved && moved.change === "new") {
      body.append(h("div", { class: "meta" }, "New since the earlier report."));
    } else if (moved && moved.change === "changed" && !moved.merged) {
      body.append(h("div", { class: "meta" }, `Was ${VERDICT[moved.before]} in the earlier report.`));
    } else if (moved && (moved.change === "changed" || moved.change === "ambiguous")) {
      // A merge holds no single verdict before, and an ambiguous match holds
      // none: the line of the change says which.
      body.append(h("div", { class: "meta" }, moved.line));
    }
    // A final report's owner changed an answer this finding rests on, after
    // the analysis ran; the analysis did not run again (ADR 0054).
    if (CORRECTED.has(findingKey(t))) {
      body.append(h("div", { class: "unknown" }, "Corrected after this report: an answer this finding rests on was " +
        "changed after the analysis ran. The analysis did not run again."));
    }

    // The lane, the confidence and the verdict, on one line.
    const facts = h("div", { class: "badges" });
    const lane = laneOf(t.framework, t);
    if (lane) facts.append(h("span", { class: "cat" }, lane));
    const level = severityLevel(t);
    if (level) {
      const sev = h("span", { class: "chip" });
      const swatch = h("span", { class: "swatch" });
      swatch.style.background = svar(level);
      sev.append(swatch, SEV[level]);
      // A property assignment, not an attribute: there is no markup context
      // to escape out of.
      sev.title = `likelihood ${t.severity.likelihood} × impact ${t.severity.impact} → ${level}`;
      facts.append(sev);
    }
    const status = t.verdict.status;
    facts.append(h("span", { class: "chip verdict" }, `${VERDICT_GLYPH[status]} ${VERDICT[status]}`));
    if (t.confidence) facts.append(h("span", { class: "chip confidence" }, `confidence: ${t.confidence}`));
    body.append(facts);

    // The facts a conditional finding waits on, each by its question and
    // what became of it, each linked to its editor where the report asks it.
    const waits = CONDITIONS[findingKey(t)] || [];
    if (waits.length) {
      const needed = h("div", { class: "field" });
      needed.append(h("div", { class: "lbl" }, "Information needed"));
      const list = h("ul");
      waits.forEach(w => {
        const item = h("li");
        const asked = ASKS && QUESTION_ROWS.has(questionKey(w.key));
        if (asked) {
          const go = h("a", {}, w.label);
          go.href = `?view=questions`;
          go.addEventListener("click", (event) => {
            event.preventDefault();
            goToQuestion(w.key);
          });
          item.append(go);
        } else {
          item.append(w.label);
        }
        item.append(h("span", { class: "meta" }, ` — ${WHY_OPEN[w.status]}`));
        list.append(item);
      });
      needed.append(list);
      body.append(needed);
    }

    if (t.verdict.status === "rejected") {
      const why = h("div", { class: "field why-dismissed" });
      why.append(h("div", { class: "lbl" }, "Why dismissed"), proseEl("p", null, t.verdict.reason));
      body.append(why);
    }

    // The whole description the agent wrote, not a second summary of it.
    const story = h("details", { class: "prov" });
    story.append(h("summary", {}, "Full attack narrative"), proseEl("div", "desc", t.description));
    body.append(story);

    const refs = h("div", { class: "field refs" });
    refs.append(h("div", { class: "lbl" }, "Affected elements"));
    // Put a pipe between two references. A flow is one reference, so its
    // arrow gets no pipe.
    t.affected_element_ids.forEach((r, i) => refs.append(...(i ? [" | "] : []), ref(r)));
    body.append(refs);

    const next = h("div", { class: "field" });
    next.append(h("div", { class: "lbl" }, RECOMMENDATIONS[t.verdict.status]));
    const summaries = mitigationSummaries(t);
    if (summaries.length) {
      const list = h("ul", { class: "mits" });
      summaries.forEach(summary => list.append(proseEl("li", null, summary)));
      next.append(list);
    } else if (marks.unmitigated.has(t.id)) {
      next.append(caveat("No mitigation proposed, and this finding does not rest on an unknown that would explain why."));
    }
    if (next.children.length > 1) body.append(next);

    // Why it matters, the critic's reason, the grounds with who justified
    // what, and each citation the service dropped. A `details` element, so
    // the browser does the toggling, keyboard included.
    const prov = h("details", { class: "prov" });
    prov.append(h("summary", {}, "Evidence and justification"));
    if (t.severity) {
      const why = h("div", { class: "field" });
      why.append(lbl("Why it matters"), h("br"), prose(t.severity.justification));
      prov.append(why);
    }
    if (t.verdict.status !== "rejected" && t.verdict.reason) {
      const reason = h("div", { class: "field" });
      reason.append(lbl("The critic's reason"), h("br"), prose(t.verdict.reason));
      prov.append(reason);
    }
    prov.append(groundsBlock(marks, t));
    if (marks.asked.has(t.id)) prov.append(answeredBlock(marks, t));
    const references = marks.references.get(t.id);
    if (references && references.length) {
      const note = caveat("Named as affected but not in the system model, so dropped from this claim: ");
      references.forEach((m, i) => { if (i) note.append(", "); note.append(code(m)); });
      prov.append(note);
    }
    const mentions = marks.mentions.get(t.id);
    if (mentions && mentions.length) {
      const note = caveat("Cited in the description but not in the system model: ");
      mentions.forEach((m, i) => { if (i) note.append(", "); note.append(code(m)); });
      prov.append(note);
    }
    // Worded as a citation failure rather than a doubt about the finding: the
    // grounds above are the ones that did resolve, and they are why this
    // claim is still here.
    const composed = marks.composed.get(t.id);
    if (composed && composed.length) {
      const note = caveat("Cited evidence not in this job's catalog, and dropped: ");
      composed.forEach((r, i) => { if (i) note.append(", "); note.append(code(r)); });
      prov.append(note);
    }
    body.append(prov);
    return body;
  }

  function findingRow(marks, t) {
    const row = h("details", { class: "finding" + (t.verdict.status === "rejected" ? " rejected" : "") });
    row.id = findingId(t);
    const head = h("summary");
    const sev = h("span", { class: "finding-sev" });
    const level = severityLevel(t);
    if (level) {
      const swatch = h("span", { class: "swatch" });
      swatch.style.background = svar(level);
      sev.append(swatch, SEV[level]);
    }
    const what = h("span", { class: "finding-what" });
    what.append(proseEl("span", "finding-title", t.title));
    const next = nextAction(t);
    if (next) {
      const line = h("span", { class: "finding-next" });
      line.append(next);
      what.append(line);
    }
    head.append(sev, what, h("span", { class: "tid" }, t.id), h("span", { class: "finding-open" }));
    row.append(head, findingBody(marks, t));
    return row;
  }

  // Severity order where every claim is graded, and the order of the report
  // otherwise.
  const bySeverity = (list) => list.every(severityLevel)
    ? [...list].sort((a, b) => SEV_ORDER.indexOf(severityLevel(a)) - SEV_ORDER.indexOf(severityLevel(b)))
    : list;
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
    const row = t && el(findingId(t));
    if (!row) return;
    showSection("report");
    openTo(row);
    row.scrollIntoView({ block: "start" });
    row.querySelector("summary").focus();
  };

  // One row per unit the framework answers for: what the standard asks, what
  // this run concluded, and why. The grouped counts above answer "how much";
  // this answers "which, and on what grounds", which no count can (#659).
  //
  // Collapsed by default through `details`, because a level-3 ASVS block
  // carries 345 of these and a reader opens the two they care about. No
  // scripted toggling: the element does it, keyboard included.
  function unitTable(block) {
    const rows = UNITS[block.framework] || [];
    if (!rows.length) return null;
    const byUnit = {};
    block.scope.forEach(e => { byUnit[e.unit] = e; });
    // Whether the unit has a subject here, apart from what the run did with it.
    const applies = {};
    (block.applicability || []).forEach(e => { applies[e.unit] = e; });
    const byId = {};
    [...block.claims, ...block.rejected_claims].forEach(c => { byId[c.id] = c; });

    const wrap = h("div", { class: "units" });
    wrap.append(h("h3", {}, `Everything this run answered for (${rows.length})`));
    rows.forEach(row => {
      const claim = row.claim_id ? byId[row.claim_id] : null;
      const entry = byUnit[row.unit];
      const [label, meaning] = claim
        ? (rulesOnUnit(block, claim)
            ? UNIT_RULING[rulingStep(claim)]
            : UNIT_VERDICT[claim.verdict.status])
        : SCOPE_STATE[entry ? entry.state : "not-raised"];

      const box = h("details", { class: "unit" });
      const head = h("summary");
      head.append(code(row.unit), h("span", { class: "state" }, label));
      // The requirement's own words on the closed row, so a reader scanning
      // the list can tell which identifiers matter without opening any.
      if (row.text) head.append(h("span", { class: "gist" }, row.text));
      box.append(head);

      const body = h("div", { class: "unit-body" });
      if (row.text) {
        body.append(h("div", { class: "lbl" }, `What ${frameworkName(block.framework)} ${block.framework_version} asks`));
        body.append(h("p", { class: "req" }, row.text));
      }
      if (applies[row.unit]) {
        body.append(h("div", { class: "lbl" }, APPLIES_HERE));
        // Plain text: the reason quotes the submitter, so no backtick is read.
        body.append(h("p", {}, applies[row.unit].reason));
      }
      body.append(h("div", { class: "lbl" }, "This run"));
      body.append(h("p", {}, meaning));
      if (claim) {
        body.append(proseEl("p", "t", claim.title));
        body.append(proseEl("p", null, claim.description));
        if (claim.verdict.reason) {
          body.append(h("div", { class: "lbl" }, "Review"));
          body.append(proseEl("p", null, claim.verdict.reason));
        }
        (CONDITIONS[`${block.framework}/${claim.id}`] || []).forEach(w => {
          body.append(h("div", { class: "lbl" }, "Still to answer"));
          body.append(h("p", {}, w.label));
        });
      } else if (entry) {
        if (entry.reason) body.append(proseEl("p", null, entry.reason));
        // A deferral is a work item, not a count: name the artifact that
        // settles it where the payload names one.
        if (entry.needs) {
          body.append(h("div", { class: "lbl" }, "What would settle it"));
          body.append(h("p", {}, `Evidence of kind: ${entry.needs}`));
        }
      }
      box.append(body);
      wrap.append(box);
    });
    return wrap;
  }

  // ---- The report -----------------------------------------------------------
  // What a block found, in words: the confirmed findings by severity, then
  // how many are conditional and how many were dismissed. A report is
  // complete for what it was told, so the summary says that no question
  // needs an answer.
  function summaryOf(block, conditional, dismissed) {
    const box = h("div", { class: "summary" });
    const confirmed = block.claims.filter(c => c.verdict.status === "confirmed").length;
    const first = h("p");
    let lead = counted(confirmed, "confirmed finding", "confirmed findings");
    const graded = block.summary.by_severity_confirmed;
    if (graded && confirmed) {
      lead += ": " + SEV_ORDER.filter(l => graded[l])
        .map(l => `${graded[l]} ${SEV[l].toLowerCase()}`).join(", ");
    }
    first.append(h("b", {}, `${lead}.`));
    box.append(first);
    const rest = [];
    if (conditional) {
      rest.push(`${counted(conditional, "additional finding is", "additional findings are")} conditional on missing information.`);
    }
    if (dismissed) {
      rest.push(conditional
        ? `${counted(dismissed, "was", "were")} dismissed.`
        : `${counted(dismissed, "finding was", "findings were")} dismissed.`);
    }
    if (conditional) rest.push("You can use this report without answering any questions.");
    if (rest.length) box.append(h("p", {}, rest.join(" ")));
    return box;
  }

  // A collapsed section of finding rows, with its count in its title.
  const findingGroup = (title, rows) => {
    const box = h("details", { class: "finding-group" });
    box.append(h("summary", {}, `${title} · ${rows.length}`), ...rows);
    return box;
  };

  // One framework's whole section: its summary, the actions two findings
  // share, its confirmed findings, then its conditional and its dismissed
  // findings, each closed, and the units it answered for. Its disclaimer,
  // its scope counts and its diagnostics are about how the analysis ran, so
  // they sit under About the analysis.
  function renderBlock(block) {
    const marks = marksOf(block);
    const section = h("section", { class: "analysis" });
    if (R.analyses.length > 1) {
      section.append(h("h2", {}, frameworkHeading(block)));
    }
    // A requirement ruled out by review is an answer about the requirement,
    // and sits on its unit's row; a draft dismissed for arguing badly is not.
    const dismissed = bySeverity(block.rejected_claims.filter(c => !rulesOnUnit(block, c)));
    const confirmed = bySeverity(block.claims.filter(c => c.verdict.status === "confirmed"));
    const conditional = bySeverity(block.claims.filter(c => c.verdict.status === "needs-info"));
    section.append(summaryOf(block, conditional.length, dismissed.length));
    // Each Source that some findings rest on alone. Not a warning.
    (MARK_WORDS.rest_only[block.framework] || []).forEach(line => section.append(h("p", { class: "meta" }, `${line}.`)));

    // One missing control that two or more confirmed findings rest on is one
    // action for all of them. Each finding stays its own row.
    (FIXES[block.framework] || []).forEach(f => {
      const line = h("p", { class: "shared-action" });
      line.append(`One shared action addresses ${f.rests.length} findings: `, h("b", {}, f.label), ". ");
      f.rests.forEach((id, i) => {
        const link = h("a", { class: "tid" }, id);
        link.href = `#${findingId({ framework: block.framework, id })}`;
        link.addEventListener("click", (event) => {
          event.preventDefault();
          goToFinding(`${block.framework}/${id}`);
        });
        line.append(...(i ? [" · "] : []), link);
      });
      section.append(line);
    });

    if (confirmed.length) {
      section.append(h("h3", {}, "Confirmed findings"));
      const list = h("div", { class: "findings" });
      confirmed.forEach(t => list.append(findingRow(marks, t)));
      section.append(list);
    } else {
      // Said rather than left blank: a framework that examined the system and
      // confirmed nothing is a result.
      section.append(h("p", { class: "meta" }, "No finding is confirmed under this framework."));
    }
    if (conditional.length) {
      section.append(findingGroup("Conditional findings", conditional.map(t => findingRow(marks, t))));
    }
    // Each finding a Control row covers, as code decided (ADR 0172), in its
    // own group and in no other list. Each names the rows that cover it, from
    // the block's mitigating_rows in the service's words (row_names).
    const mitigated = bySeverity(block.mitigated_claims || []);
    if (mitigated.length) {
      const covering = coveringNames(
        block.mitigating_rows || [], MITIGATION.rows[block.framework] || {});
      section.append(findingGroup(MITIGATION.heading, mitigated.map(t => {
        const row = findingRow(marks, t);
        row.querySelector(".finding-body").prepend(
          h("p", { class: "meta" }, `Control: ${(covering.get(t.id) || []).join(" · ")}`));
        return row;
      })));
    }
    if (dismissed.length) {
      section.append(findingGroup("Dismissed findings", dismissed.map(t => findingRow(marks, t))));
    }
    const units = unitTable(block);
    if (units) section.append(units);
    el("analyses").append(section);
    frameworkNotes(block, marks);
  }

  // ---- The other frameworks ---------------------------------------------------
  // What code alone says of the assessment under each framework that the job
  // did not select (katra.framework_views). No analysis ran for these, so a
  // view shows no finding, no severity and no verdict. Every string is
  // untrusted and lands as text.
  const VIEWS = JSON.parse(document.getElementById("framework_views").textContent);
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
  // The analysis of a framework that the user added, by the framework: its run,
  // or null where the run was deleted.
  const ADDITIONS = JSON.parse(document.getElementById("additions").textContent);
  // The framework that this run adds to the assessment of PARENT_RUN, or null.
  const ADDS = JSON.parse(document.getElementById("adds").textContent);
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
  // Where the analysis of an added framework is. The form page follows a run
  // that is not finished, and opens the report of a finished one.
  const viewAdded = (run, name) => {
    const line = h("p", {}, `${name} was added to this assessment as its own analysis. `);
    line.append(run === null
      ? "That analysis was deleted, and this assessment takes no second one."
      : Object.assign(h("a", {}, `Open the ${name} analysis`), { href: "/?follow=" + encodeURIComponent(run) }));
    return line;
  };
  VIEWS.forEach(view => {
    const name = frameworkName(view.framework);
    const box = h("details", { class: "framework-view" });
    const added = Object.hasOwn(ADDITIONS, view.framework);
    box.append(h("summary", {}, `${name} · ${added ? "added as its own analysis" : "no analysis ran"}`));
    el("framework-views").append(box);
    if (added) box.append(viewAdded(ADDITIONS[view.framework], name));
    if (view.failed) {
      box.append(h("p", {}, `The service could not compute what the facts of this assessment say for ${name}. ` +
        "The report on this page is complete without it."));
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
      const [label, meaning] = WORDS.view_units[state];
      const group = h("details", { class: "finding-group" });
      group.append(h("summary", {}, `${label} · ${rows.length}`), h("p", { class: "meta" }, meaning),
        ...rows.map(row => viewUnitRow(view, row)));
      box.append(group);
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
  if (ADDS) {
    const line = h("p", {}, `This analysis adds ${frameworkName(ADDS)} to an earlier assessment. `);
    line.append(PARENT_RUN === null
      ? "The report of the first analysis was deleted."
      : Object.assign(h("a", {}, "Open the report of the first analysis"), {
        href: `/report/${encodeURIComponent(PARENT_RUN)}` }));
    el("framework-views").append(line);
  }
  el("framework-views").hidden = !VIEWS.length && !ADDS;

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

  // What the answers did, before any finding: how the follow-up's findings
  // moved since the report the answers came from. A finding the follow-up no
  // longer raises has no row, so it is listed here by title.
  if (CHANGES.length) {
    const tally = new Map();
    CHANGES.forEach(c => {
      tally.set(c.line, (tally.get(c.line) || 0) + 1);
    });
    const box = h("div", { class: "meta" });
    box.append(`Since the report your answers came from, ${counted(CHANGES.length, "finding", "findings")}: ` +
      [...tally].map(([line, n]) => `${n} ${line}`).join("; ") + ".");
    const gone = CHANGES.filter(c => c.change === "gone");
    if (gone.length) {
      const list = h("ul");
      gone.forEach(c => list.append(proseEl("li", null, c.title)));
      box.append(list);
    }
    el("analyses").append(box);
  }
  // In the job's own selection order, which the envelope has already checked
  // against `job.frameworks`.
  R.analyses.forEach(renderBlock);

  // ---- Controls ---------------------------------------------------------------
  // Each Control the job copied: what it matched, each fact it wrote with the
  // state the job keeps, and each row with its outcome and the findings it
  // covers (ADR 0172). The service builds every value and sentence here,
  // and the scope line starts with the service's phrase (scope_phrase). Each
  // one lands as text.
  const CONTROLS = JSON.parse(document.getElementById("controls").textContent);
  // One line for each stage, from the service (section_summary).
  const CONTROLS_SUMMARY = JSON.parse(document.getElementById("controls_summary").textContent);
  const controlMatch = (entry) => {
    const scope = entry.scope_phrase.charAt(0).toUpperCase() + entry.scope_phrase.slice(1);
    if (entry.state === "left-out") return [`${scope}: ${entry.state_text}, because ${entry.meaning}`];
    if (!entry.elements.length) return [`${scope} (${entry.meaning})`];
    return [`${scope} → `, ...commaList(entry.elements.map((element) => tag(element.id))),
      ` (${entry.meaning})`];
  };
  const controlRow = (row) => {
    const open = h("details", { class: "control-row" });
    const summary = h("summary", {}, `${row.title}${row.label ? ` · ${row.label}` : ""} `);
    summary.append(h("span", { class: `tag ${row.outcome}` }, row.outcome_text));
    open.append(summary);
    if (row.findings.length) {
      const items = h("ul", { class: "finding-list" });
      row.findings.forEach((claim) => items.append(h("li", {}, code(claim))));
      open.append(items);
    }
    open.append(h("p", { class: "meta" }, row.meaning));
    return open;
  };
  if (CONTROLS.length) {
    const section = h("section", { class: "controls-section" });
    section.id = "controls-section";
    section.append(h("h2", {}, "Controls"),
      h("p", { class: "meta" }, `The Controls this analysis applied, as they were when it ran. A ticked row covers each finding on its unit that its scope reaches, and the report lists each such finding under “${MITIGATION.heading}”. The service verified nothing.`));
    const summary = h("dl", { class: "controls-summary" });
    for (const [stage, line] of CONTROLS_SUMMARY) summary.append(h("dt", {}, stage), h("dd", {}, line));
    section.append(summary);
    const table = h("table", { class: "controls-table" });
    const head = h("tr");
    ["Control", "Match", "Facts", "Rows and outcomes"].forEach((text) => {
      const th = h("th", {}, text);
      th.scope = "col";
      head.append(th);
    });
    table.append(h("thead"), h("tbody"));
    table.tHead.append(head);
    for (const entry of CONTROLS) {
      const tr = h("tr");
      const facts = h("ul");
      for (const fact of entry.facts) {
        const item = h("li", {}, `${fact.label}: ${fact.value} — ${fact.meaning}.`);
        if (fact.stated) item.append(h("span", { class: "meta" }, ` The description states “${fact.stated}”.`));
        facts.append(item);
      }
      const rows = h("td");
      entry.rows.forEach((row) => rows.append(controlRow(row)));
      const match = h("td");
      match.append(...controlMatch(entry));
      tr.append(h("td", { class: "name" }, entry.name), match, h("td"), rows);
      tr.children[2].append(facts);
      table.tBodies[0].append(tr);
    }
    section.append(table);
    el("analyses").append(section);
  }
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

  // One framework's notes on how its analysis ran: its disclaimer, the units
  // it raised nothing about, and what the service dropped or repaired.
  function frameworkNotes(block, marks) {
    const notes = h("section", { class: "analysis" });
    notes.append(h("h3", {}, frameworkHeading(block)));
    notes.append(h("div", { class: "disclaimer-block" }, block.disclaimer));
    // What this framework considered and raised nothing about, grouped by
    // state, and the deferred group again by the evidence that would settle
    // it. A framework answering in its own units lists every one of them, so
    // the counts stand for the list, which the report holds unit by unit.
    if (block.scope.length) {
      const byState = {};
      block.scope.forEach(e => { (byState[e.state] = byState[e.state] || []).push(e); });
      const ruledOutClaims = block.rejected_claims.filter(c => rulesOnUnit(block, c));
      const lines = [`${counted(block.scope.length, "unit", "units")} with no claim raised`];
      const count = (state) => (byState[state] || []).length;
      if (count("not-applicable")) lines.push(`${count("not-applicable")} ruled out — does not apply`);
      if (ruledOutClaims.length) {
        lines.push(`${ruledOutClaims.length} ruled out by review — does not apply; each on its own row in the report`);
      }
      if (count("undecidable")) {
        lines.push(`${count("undecidable")} undecidable — the input never says whether this framework applies`);
      }
      if (count("not-raised")) {
        lines.push(`${count("not-raised")} not raised — no lane filed a claim; not a verdict that they apply`);
      }
      const deferred = byState["needs-other-evidence"] || [];
      if (deferred.length) {
        lines.push(`${deferred.length} could not be evaluated from this input`);
        const byNeed = {};
        deferred.forEach(e => { byNeed[e.needs] = (byNeed[e.needs] || 0) + 1; });
        Object.keys(byNeed).sort().forEach(need => lines.push(`  ${counted(byNeed[need], "needs", "need")} ${need}`));
      }
      const list = h("ul", { class: "meta" });
      lines.forEach(line => list.append(h("li", {}, line)));
      notes.append(list);
    }
    // What the service dropped for naming something this framework does not
    // have. There is no finding to hang these on, so they are listed here.
    if (marks.unknown.length) {
      const note = h("div", { class: "dropped" });
      note.append(h("b", {}, `${counted(marks.unknown.length, "ruling", "rulings")} dropped for naming an unpublished identifier`));
      const list = h("ul");
      marks.unknown.forEach(m => {
        const item = h("li");
        item.append(code(m.claim_id), " — ", prose(m.title));
        list.append(item);
      });
      note.append(list);
      notes.append(note);
    }
    // The count of this block's quotes that left their grounds, in the
    // service's words (refused_count_line).
    if ((block.unverified_grounds || []).length) {
      notes.append(h("p", { class: "meta" }, MARK_WORDS.refused_count[block.framework]));
    }
    if (marks.groundless.length) {
      const note = h("div", { class: "dropped" });
      note.append(h("b", {}, `${counted(marks.groundless.length, "finding", "findings")} dropped for a fault in one entry`));
      const list = h("ul");
      marks.groundless.forEach(m => {
        const item = h("li");
        item.append(code(m.claim_id), " — ", prose(m.title), " (", prose(m.reason), ")");
        list.append(item);
      });
      note.append(list);
      notes.append(note);
    }
    if (marks.returned.length) {
      const note = h("div", { class: "dropped" });
      note.append(h("b", {}, `${counted(marks.returned.length, "finding", "findings")} that no Control row covers, so each unit needs other evidence`));
      const list = h("ul");
      marks.returned.forEach(m => {
        const item = h("li");
        item.append(code(m.claim_id), " — ", code(m.unit), ` needs ${m.needs}`);
        list.append(item);
      });
      note.append(list);
      notes.append(note);
    }
    // A repaired run and a clean one read alike without this. The count per
    // kind is what a reader acts on, so the kinds are grouped.
    const byKindNote = (found, heading) => {
      const note = h("div", { class: "dropped" });
      note.append(h("b", {}, heading));
      const byKind = new Map();
      found.forEach(m => {
        if (!byKind.has(m.kind)) byKind.set(m.kind, []);
        byKind.get(m.kind).push(m.claim_id);
      });
      const list = h("ul");
      byKind.forEach((ids, kind) => {
        const item = h("li");
        item.append(code(kind), ` — ${ids.length}: `, prose(ids.join(", ")));
        list.append(item);
      });
      note.append(list);
      notes.append(note);
    };
    if (marks.unreconciled.length) {
      byKindNote(marks.unreconciled,
        `${counted(marks.unreconciled.length, "problem", "problems")} the review left for its re-ask or found in it`);
    }
    if (marks.settled.length) {
      byKindNote(marks.settled,
        `${counted(marks.settled.length, "ruling", "rulings")} code dropped without a re-ask`);
    }
    el("framework-notes").append(notes);
  }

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
  const TYPE_NOUNS = JSON.parse(el("element_type_nouns").textContent);
  // The column head of the trust boundary of an element.
  const BOUNDARY_HEAD = TYPE_NOUNS.boundary.charAt(0).toUpperCase() + TYPE_NOUNS.boundary.slice(1);
  const diagram = modelDiagram.draw(R.system_model, {
    typeNouns: TYPE_NOUNS,
    crossings: R.boundary_crossings,
    flowLabels: NAMES,
    assumed: new Set(JSON.parse(el("assumed_zones").textContent)),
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
    const mermaid = JSON.parse(el("mermaid").textContent);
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
  const GAPS = JSON.parse(el("gaps").textContent);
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
      closed: [...document.querySelectorAll("details:not([open])")],
    };
    document.body.classList.add("exporting");
    beforeExport.closed.forEach(d => { d.open = true; });
    el("report-view").hidden = false;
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
    const { section } = beforeExport;
    beforeExport = null;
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
