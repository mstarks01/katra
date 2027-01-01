// Draws the analyses of one report: its findings, its units, its Controls and
// the notes on how each analysis ran. `island` reads a JSON block of the page
// of that report by its ID. So the page of one report draws the analyses of
// another report of the assessment from the page that the service serves for it,
// with the same code.
//
// `questionLink` gives what a click on an open fact does, or null where this
// page does not ask the fact. `goToRow` opens the finding with an element ID.
const reportAnalyses = (island, { questionLink, goToRow }) => {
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
  const R = island("report");
  // The button that opens a clamped quote.
  const SHOW_FULL_QUOTE = "Show full quote";
  // The heading of the analysis of one framework.
  const frameworkHeading = (block) => `${frameworkName(block.framework)} · v${block.framework_version}`;
  // The units each framework answers for, joined server-side: this page knows
  // no package, so which claim rules on which unit and what a unit says are
  // both handed to it. Same escape, same discipline — every string below is
  // still untrusted and still goes in as text.
  const UNITS = island("units");
  // The missing controls two or more confirmed findings rest on, grouped and
  // ordered server-side. Each finding is placed under one control.
  const FIXES = island("fixes");
  // The review marks code settles without a re-ask, from the server.
  const SETTLED_KINDS = island("settled_kinds");
  // Where each finding's facts came from, built server-side: the label of the
  // owner's answers Source, the attributes the owner answered, and why each
  // conditional finding's facts are still open.
  const PROVENANCE = island("provenance");
  // A display label for each element ID, a flow's as its two endpoints, and
  // for each evidence reference a lane may cite, such as an unstated attribute
  // or a boundary crossing. Built server-side by
  // katra.open_facts.reference_labels, so the page parses no
  // reference.
  const NAMES = island("names");
  // The hue of each element, from katra.element_hues: its tags,
  // its box in the diagram and the Mermaid download share it.
  const HUES = island("element_hues");
  // Each data flow by its ID, so a reference to one draws its two endpoints.
  const FLOWS = new Map(R.system_model.data_flows.map(flow => [flow.id, flow]));
  // The field each framework stamps a finding's lane into, or null where it
  // stamps none: the service's own table, so a framework added later needs
  // no edit here.
  const LANES = island("lanes");
  const laneOf = (framework, claim) => LANES[framework] ? claim[LANES[framework]] : null;
  // How each finding moved since the report a follow-up's answers came from,
  // matched server-side by katra.report_changes. Empty for any
  // other report.
  const CHANGES = island("changes").findings || [];
  const CHANGED = new Map(CHANGES.filter(c => c.change !== "gone")
    .map(c => [`${c.framework}/${c.claim_id}`, c]));
  const ANSWERED_ATTRIBUTES = new Set(
    (PROVENANCE.answered_attributes || []).map(([element, attribute]) => `${element}>${attribute}`));
  // The findings that a correction of a final report reaches (ADR 0054).
  const CORRECTED = new Set(island("corrections").findings || []);
  const CONDITIONS = PROVENANCE.conditions || {};
  // The words for each value of a closed service set, from the service
  // (webapp.page_words.REPORT_WORDS).
  const WORDS = island("report_words");
  // Why an open fact is still open, as the owner reads it.
  const WHY_OPEN = WORDS.why_open;
  // A page shows a framework by its display name, and an anchor keeps its
  // registry name.
  const frameworkName = (name) => WORDS.framework_names[name];
  // The words of each mark beside a judgement that code cannot prove, from the service
  // (katra.report_marks). None of them is a warning.
  const MARK_WORDS = island("report_marks");
  const code = (text) => h("code", {}, text);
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
  const MITIGATION = island("mitigation");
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
  const UNIT_VERDICT = island("unit_verdict_words");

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
  const SEV_ORDER = island("severity_order");
  // A finding's severity level and its mitigations' summaries, or nothing
  // where its record declares no such field. The CSV export reads the same
  // cells through `JUDGEMENT_CELLS`, and
  // `test_the_report_page_reads_the_judgement_cells_the_csv_writes` holds the
  // two to each other.
  const severityLevel = (t) => (t.severity ? t.severity.level : "");
  const mitigationSummaries = (t) => (t.mitigations || []).map((m) => m.summary);
  // The label of each verdict status, in the service's words (VERDICT_LABELS),
  // and the glyph beside it on a finding's row.
  const VERDICT = island("verdict_labels");
  const VERDICT_GLYPH = { "confirmed": "✓", "needs-info": "?", "rejected": "✕" };
  // The colour of a severity level: the style sheet names one for each level.
  const svar = (lvl) => `var(--sev-${lvl})`;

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
        const asked = questionLink(w.key);
        if (asked) {
          const go = h("a", {}, w.label);
          go.href = `?view=questions`;
          go.addEventListener("click", (event) => {
            event.preventDefault();
            asked();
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
          goToRow(findingId({ framework: block.framework, id }));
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
    return section;
  }

  // What the answers did, before any finding: how the follow-up's findings
  // moved since the report the answers came from. A finding the follow-up no
  // longer raises has no row, so it is listed here by title.
  const changesBox = () => {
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
    return box;
  };

  // ---- Controls ---------------------------------------------------------------
  // Each Control the job copied: what it matched, each fact it wrote with the
  // state the job keeps, and each row with its outcome and the findings it
  // covers (ADR 0172). The service builds every value and sentence here,
  // and the scope line starts with the service's phrase (scope_phrase). Each
  // one lands as text.
  const CONTROLS = island("controls");
  // One line for each stage, from the service (section_summary).
  const CONTROLS_SUMMARY = island("controls_summary");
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
  const controlsSection = () => {
    const section = h("section", { class: "controls-section" });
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
    return section;
  };

  // The changes, each analysis and the Controls section of this report, in
  // `into`. The analyses keep the job's own selection order, which the envelope
  // has already checked against `job.frameworks`.
  const drawAnalyses = (into) => into.append(
    ...(CHANGES.length ? [changesBox()] : []),
    ...R.analyses.map(renderBlock),
    ...(CONTROLS.length ? [controlsSection()] : []));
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
    return notes;
  }

  return {
    R, WORDS, MARK_WORDS, NAMES, HUES, FINDINGS,
    frameworkName, laneOf, code, findingId, leadElements, leadComparisons, APPLIES_HERE,
    paint, hueOf, arrow, ref, proseEl, drawAnalyses,
    drawNotes: () => R.analyses.map(block => frameworkNotes(block, marksOf(block))),
  };
};

