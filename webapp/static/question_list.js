// The question list as every page that asks open facts draws it: the early
// list at a run's pause, and a report's Questions section. Each row sits in a
// box for its group, in the service's order. A box whose rows ask one kind of
// two or more elements asks it once, and a person ticks each element the
// answer covers (ADR 0081, ADR 0113). A facets question is a table: a column
// per facet and a row per element. A row asks only the facets in its
// question's `asks` (ADR 0112), and "Additional details" shows the rest.
//
// `left` is the one rule of what a page sends, and the page keeps its own rule
// for when. The page hands in: `list`, the node the boxes go in;
// `onEdit(rows, event)`, run on each edit with the rows that it changed, which
// are none where only the shared answer of a box changed;
// `inputFor(q, prefill, changed)`, the answerEditor for a row; `settled(row)`, the
// answer whose facets offer no blank and no "I don't know", or null; `contextOf(q)`,
// the lines under a question's "?"; `notes(row)`, nodes under a row's title;
// `extras(row)`, nodes after a row's input, such as a skip button; and
// `hueOf(id)`, an element's hue (katra.element_hues) or undefined.
//
// A row is the page's own object: `{ q, kind, node }`, `kind` "fact" or
// "link". Drawing sets `row.read`, the answer as the service takes it or
// null, `row.set`, `row.input` and `row.compact`. `row.saved` is the answer that
// the service holds, or null, and `row.show` writes an answer or null into each
// part of the editor that shows another one. The page can set `row.conflictNode`, a
// node of the row that stays where the row opens. A fact row also sets
// `row.known`, whether its answer says more than "I don't know" (for a facets
// row, to each facet it asks), and a facets row `row.knownFor(facets)`,
// whether the facets named are. Every label is
// untrusted and lands as text.
const questionList = ({
  list,
  onEdit,
  inputFor,
  settled = () => null,
  contextOf = () => [],
  notes = () => [],
  extras = () => [],
  hueOf = () => undefined,
}) => {
  // A row's element as its tag.
  const partTag = (q) => {
    const id = keyRef(q.key).element_id;
    return elementTag(q.element, id, hueOf(id));
  };
  // Keep supporting context next to the prompt, without taking up a row.
  const context = (q) => {
    const parts = contextOf(q);
    if (!parts.length) return null;
    const help = document.createElement("details");
    help.className = "question-context";
    const trigger = document.createElement("summary");
    trigger.textContent = "?";
    const WHY_THIS_QUESTION = "Why this question?";
    trigger.setAttribute("aria-label", WHY_THIS_QUESTION);
    trigger.title = WHY_THIS_QUESTION;
    const content = document.createElement("div");
    content.className = "question-context-content";
    for (const part of parts) {
      const line = document.createElement("p");
      line.textContent = part;
      content.append(line);
    }
    help.append(trigger, content);
    return help;
  };
  const questionTitle = (q, text) => {
    const title = document.createElement("div");
    title.className = "question-title";
    const label = document.createElement("b");
    label.append(text);
    title.append(label);
    const about = context(q);
    if (about) title.append(about);
    return title;
  };

  // Whether a request of the page is out (`sending`). Each part that a row shows
  // after an edit since then is the person's.
  let requestOut = false;
  const changed = (rows, event) => {
    for (const row of rows) {
      row.editedSince = requestOut;
      forgetBlanks(row);
    }
    onEdit(rows, event);
  };
  // `row.leftOut` holds each part that the person set to "(leave unanswered)" in the
  // row: the ID of a facet, or "" for a value or a link. A shared answer that goes
  // leaves a part blank too, and that blank follows the service. A part that shows an
  // answer again is no blank. `row.noteOut` says that the person took the own note away,
  // and the note of a shared answer in the row does not end that.
  const forgetBlanks = (row) => {
    const answer = row.read();
    const shown = partsOf(answer);
    for (const part of [...row.leftOut]) if (shown[part]) row.leftOut.delete(part);
    if (answer && answer.detail && !(row.inherited && answer.detail === heldNote(row))) row.noteOut = false;
  };
  // What the row says, where the service holds `held`: what it shows, with `held` in
  // each part that is blank and that the person did not blank. `row.typing` says that
  // they still type the answer.
  const said = (row, held) => {
    const shown = row.read();
    const blank = Object.entries(partsOf(held)).filter(([part]) => !row.typing && !row.leftOut.has(part));
    const note = (shown && shown.detail) || (!row.noteOut && held && held.detail) || "";
    return answerOf({ ...Object.fromEntries(blank), ...partsOf(shown) }, note);
  };
  // Make a row under a shared answer an exception, which keeps what it shows and
  // which the shared answer leaves alone from then on.
  const leaveShare = (row) => {
    if (!row.box || !row.box.shared) return;
    row.exception = true;
    row.inherited = false;
    if (row.tick) row.tick.checked = false;
    showCovers(row.box);
  };
  const edited = (row, event, part = "") => {
    leaveShare(row);
    if (part === null) row.noteOut = !(row.read() || {}).detail;
    // An edit of a note blanks no part, and neither does a text that the person still
    // types.
    const blank = part !== null && !partsOf(row.read())[part];
    row.typing = blank && (event?.type === "input" || Boolean(row.incomplete?.()));
    if (blank && !row.typing) row.leftOut.add(part);
    const undone = row.box?.undo?.rows.get(rowKey(row));
    if (undone) undone.split = false;
    // "Undo" brings back no part and no note that the person took away since.
    if (undone && ((blank && !row.typing) || (part === null && row.noteOut))) {
      const { [part]: gone, ...rest } = partsOf(undone.own);
      undone.own = overlaid({ facets: rest, detail: part !== null && undone.own?.detail }, null);
    }
    changed([row], event);
  };
  // The elements the `held` share covers that the box's fact rows `members`
  // do not list, such as one answered before a reload (ADR 0114).
  const heldElsewhere = (held, members) => {
    const listed = new Set(members.map((row) => keyRef(row.q.key).element_id));
    return held ? held.covers.filter((element) => !listed.has(element)) : [];
  };
  // The line beside a shared answer that says which elements it covers: each
  // ticked element, and the elements the saved share covers that the box does
  // not list (ADR 0114). "Cover every element" copies the shared answer, so it is
  // disabled while the shared answer is empty (ADR 0113).
  const showCovers = (box) => {
    if (!box || !box.coverLine) return;
    const answered = Boolean(box.sharedAnswer && box.sharedAnswer());
    box.coverAllButton.disabled = !answered;
    if (box.sharedNoteAlone() && !(box.held && onlyNote(box.held.answer))) {
      box.coverLine.textContent = "The note of this shared answer is not saved, because"
        + " the shared answer is blank. Choose an answer.";
      return;
    }
    const members = box.rows.filter((row) => row.kind === "fact");
    const before = heldElsewhere(box.held, members).length;
    const parts = [
      ...members.filter((row) => row.inherited).map((row) => partTag(row.q)),
      ...(before ? [counted(before, "element answered before", "elements answered before")] : []),
    ];
    box.coverLine.replaceChildren(...(parts.length
      ? ["This answer covers: ", ...commaList(parts)]
      : [answered
        ? "This answer covers no element yet. Tick each element it covers, or use Cover every element."
        : "This answer covers no element yet."]));
  };
  // The saved own answer of an element, or null: what the service holds, without
  // what the held share of its box wrote.
  const ownSaved = (row) => {
    const { saved, box: { held } } = row;
    const covered = saved && held && held.covers.includes(keyRef(row.q.key).element_id);
    return covered ? withoutShare(saved, held) : saved;
  };
  // `own` with each part and the note of `later` over it, or null for none. Each can be
  // null.
  const overlaid = (own, later) => {
    const parts = { ...partsOf(own), ...partsOf(later) };
    const detail = (later && later.detail) || (own && own.detail) || "";
    return detail || Object.values(parts).some(Boolean) ? answerOf(parts, detail) : null;
  };
  // What a row shows of the own answer `own`, or null, under `shared`: an own note stays.
  const coveredBy = (own, shared) => ({ ...overlaid(own, shared), detail: (own && own.detail) || shared.detail });
  // Show in an opened row the saved own answer of its element, under the shared answer
  // that its box shows now. A change of that one can wait for its save, and the held
  // share then wrote another answer.
  const showCurrent = (row) => {
    const { box } = row;
    if (!box || !box.shared) return;
    const [own, shared] = [ownSaved(row), row.inherited && box.sharedAnswer()];
    row.show(shared ? coveredBy(own, shared) : own);
  };
  // The note that the held share of its box wrote for an element, or "".
  const heldNote = (row) => {
    const { held } = row.box;
    const covered = held && held.covers.includes(keyRef(row.q.key).element_id);
    return (covered && row.saved && row.saved.detail === held.answer.detail && held.answer.detail) || "";
  };
  // Show the saved own answer of an element in each part that a shared answer no
  // longer writes. `covered` is whether a shared answer still covers the element:
  // the note that the held share wrote then shows in a blank note, and else it goes.
  const showOwn = (row, covered = Boolean(row.box.sharedAnswer())) => {
    const shown = row.read();
    const note = (shown && shown.detail) || "";
    const shared = heldNote(row);
    const detail = covered ? note || shared : note === shared ? "" : note;
    row.show({ ...said(row, ownSaved(row)), detail });
  };
  // Open a closed row, with its conflict where it has one.
  const reopen = (row) => {
    const { conflictNode } = row;
    drawOpen(row, row.saved);
    showCurrent(row);
    if (conflictNode) row.node.append(conflictNode);
  };
  // What an element says of its own under the answer `shared` that its box shows, or
  // null: each part and the note that no shared answer wrote.
  const ownOf = (row, shared) => {
    if (row.compact) return ownSaved(row);
    const shown = row.read();
    if (!shown || !row.inherited) return shown;
    const sharedNote = [heldNote(row), shared && shared.detail].includes(shown.detail);
    const own = sharedNote ? { ...shown, detail: "" } : shown;
    return withoutShare(own, { answer: shared ? { ...shared, detail: "" } : { facets: {} } });
  };
  // What "Undo" puts back: the shared answer before its last change (`shared`), and by
  // row key each element that the shared answer wrote since (`rows`). An entry holds the
  // `own` answer before that, and the parts that the person left unanswered in it
  // (`leftOut`). `covered` says whether the shared answer covered the element before the
  // change. `split` says that the service moved the element to a second share of the same
  // answer, because an own note stands beside it. The box then shows no tick. The page
  // alone knows this, so a reload offers no "Undo".
  const setUndo = (box, undo) => {
    box.undo = undo;
    if (box.undoButton) box.undoButton.hidden = !undo;
  };
  // Note the own answer that a tick replaces. A second tick keeps each part that the
  // first one replaced and that the row does not answer again.
  const noteOwn = ({ undo }, row) => {
    if (!undo) return;
    const own = ownOf(row);
    const first = undo.rows.get(rowKey(row));
    // The row still shows what the first tick wrote.
    if (first && first.split) return;
    const parts = Object.keys(partsOf(own));
    undo.rows.set(rowKey(row), !first ? { own, leftOut: [...row.leftOut], covered: false } : {
      own: overlaid(first.own, own),
      leftOut: [...first.leftOut, ...row.leftOut],
      // An own answer to what the earlier shared answer says takes its place.
      covered: first.covered && !parts.some((part) => part in partsOf(undo.shared)),
    });
  };
  // Undo the last change of a shared answer: the answer before it, and the own answer
  // of each element that the shared answer wrote since (ADR 0114). One step back.
  const undoShared = (box) => {
    const { undo } = box;
    if (!undo) return;
    setUndo(box, null);
    box.typed = false;
    const { shared } = undo;
    const [now, written] = [box.sharedAnswer(), []];
    for (const row of box.rows) {
      // An element that left the shared answer since the change keeps what it says.
      const { own, leftOut, covered, split } = undo.rows.get(rowKey(row)) || { own: null, leftOut: [], covered: true };
      if (!row.inherited && !split) continue;
      if (row.compact) {
        // The service gives a closed row what the shared answer before the change wrote.
        // A row in conflict opens too, so that its conflict can end.
        if (!own && !row.conflictNode) continue;
        row.inherited = true;
        reopen(row);
      }
      row.inherited = true;
      // A shared answer in parts takes the place of the same parts, and of no note.
      const taken = row.q.form !== "facets" ? own : { facets: Object.fromEntries(
        Object.entries(partsOf(own)).filter(([facet]) => facet in partsOf(now))) };
      const back = overlaid(taken, ownOf(row, now));
      // An element ticked since takes the answer before the change, and one with an own
      // answer leaves the shared answer.
      const under = covered || !own ? shared : null;
      cover(row, covered || !own);
      row.exception = !under && Object.values(partsOf(back)).some(Boolean);
      const next = under ? coveredBy(back, under) : back;
      row.show(next);
      // What the shared answer wrote in a split element stays unless the page takes it back.
      const gone = split ? Object.keys(partsOf(now)) : [];
      for (const part of [...leftOut, ...gone]) if (!partsOf(next)[part]) row.leftOut.add(part);
      // A part that is still blank shows the saved own answer.
      row.show({ ...said(row, ownSaved(row)), detail: next && next.detail });
      written.push(row);
    }
    box.sharedSet(shared || { value: "", facets: {} });
    box.lastShared = shared;
    changed(written, { type: "undo" });
    showCovers(box);
  };
  // An element a person ticks takes the shared answer, and "Undo" puts back the own
  // answer that this replaces. Unticking it takes back what the shared answer wrote:
  // each part goes blank, and shows an own answer only where the service holds one
  // (ADR 0113).
  const tickChanged = (row, event) => {
    const box = row.box;
    if (!box || !box.shared || row.compact) return;
    box.typed = false;
    row.coveredByAll = false;
    if (row.tick.checked) {
      // A blank shared answer takes the place of no own answer.
      if (box.sharedAnswer()) row.exception = false;
      noteOwn(box, row);
      box.sharedWrite(row);
      row.inherited = true;
      showOwn(row);
    } else if (row.inherited) {
      box.sharedClear(row);
      row.inherited = false;
      showOwn(row, false);
      // The service can hold an own answer under the share, which shows once the
      // element left the held share.
      row.refill = true;
    }
    showCovers(box);
    changed([row], event);
  };

  // Take an element out of the shared answer of its box, as an untick does.
  const untick = (row) => {
    if (!row.tick || !row.tick.checked) return;
    row.tick.checked = false;
    tickChanged(row);
  };

  // "Cover every element": tick each element that has no answer of its own, so
  // one click gives the shared answer to every blank element. An element with
  // its own answer, by hand or from before, stays as it is (ADR 0113), and so does
  // one that the person skips, whose row is hidden.
  const coverAll = (box) => {
    for (const row of box.rows) {
      if (row.kind !== "fact" || row.compact || row.node.hidden || !row.tick || row.tick.checked) continue;
      const own = row.read();
      // A note alone is no answer.
      if (row.exception || (own && !onlyNote(own))) continue;
      row.tick.checked = true;
      tickChanged(row);
      row.coveredByAll = true;
    }
  };

  // ---- Rows ---------------------------------------------------------------
  // The values the Sources state for a fact where they disagree, in the
  // service's fixed words (ADR 0163): the lead sentence where the service
  // compared the sources, the question, then one line for each value with
  // each Source that states it. Each quote is the text of its own element, so
  // a quote that holds a quotation mark shows as written; a confirmed reading
  // shows the service's words in place of a quote. Where no rows compared the
  // sources, the note takes the place of the values. Every string is
  // untrusted and lands as text.
  const conflictOf = (q) => {
    if (!q.conflict) return [];
    const box = document.createElement("div");
    box.className = "source-conflict";
    if (q.conflict.lead) {
      const lead = document.createElement("p");
      lead.textContent = q.conflict.lead;
      box.append(lead);
    }
    const ask = document.createElement("p");
    ask.textContent = q.conflict.question;
    box.append(ask);
    if (q.conflict.note) {
      const note = document.createElement("p");
      note.textContent = q.conflict.note;
      box.append(note);
      return [box];
    }
    const lines = document.createElement("ul");
    for (const value of q.conflict.values) {
      const line = document.createElement("li");
      line.append(`${value.label}: `);
      value.said.forEach((statement, at) => {
        if (at) line.append("; ");
        line.append(`${statement.source}, `);
        if (statement.quote === null) {
          line.append(q.conflict.reading_words);
          return;
        }
        const quote = document.createElement("q");
        quote.textContent = statement.quote;
        line.append(quote);
      });
      lines.append(line);
    }
    box.append(lines);
    return [box];
  };
  // A fact row: label, context, editor. `read` is the answer as the service
  // takes it, or null; `set` writes an answer into the editor.
  const drawFact = (row, prefill) => {
    const q = row.q;
    const title = questionTitle(q, q.label);
    const { input, nodes, read, set, setDetail, answer, readDetail, takesNote, known, incomplete } = inputFor(q, prefill, (event) =>
      edited(row, event, event?.target?.className === "answer-detail" ? null : ""),
    );
    row.input = input;
    row.incomplete = incomplete;
    // An input with no note keeps the note that the service holds.
    row.read = () => {
      const kept = !takesNote && row.saved && row.saved.detail;
      return kept ? { ...(answer() || { key: q.key, facets: {} }), detail: kept } : answer();
    };
    row.known = known;
    row.detail = readDetail;
    const valueOf = (next) => (!next || onlyNote(next) ? "" : next.value);
    row.set = (next) => set(valueOf(next));
    row.show = (next) => {
      if (valueOf(next) !== read()) row.set(next);
      setDetail((next && next.detail) || "");
    };
    row.compact = false;
    const fields = document.createElement("div");
    fields.className = "answer-fields";
    fields.append(" ", ...nodes, " ", ...extras(row));
    row.node.dataset.layout = q.form === "choice" ? "split" : "stack";
    row.node.replaceChildren(...(row.tick ? [row.tick] : []), title, ...conflictOf(q), ...notes(row), fields);
  };
  // A saved answer, compact and in place, with "Change".
  const drawCompact = (row, answer) => {
    const q = row.q;
    const title = questionTitle(q, q.label);
    const shown = document.createElement("span");
    shown.textContent = ` — ${answerText(answer)}`;
    row.compact = true;
    row.read = () => null;
    const fields = document.createElement("div");
    fields.className = "answer-fields";
    fields.append(shown, " ", button("Change", () => {
      reopen(row);
      if (row.input && typeof row.input.focus === "function") row.input.focus();
    }, "quiet"));
    row.node.replaceChildren(title, ...notes(row), fields);
  };
  // A link row: which element a principal is.
  const linkSelect = (q, prefill) => {
    const select = document.createElement("select");
    select.dataset.principal = q.principal;
    select.append(optionOf(LEAVE_UNANSWERED, ""));
    // The element whose name matches comes first, marked, and is not chosen.
    const match = q.options.filter((option) => option.id === q.suggested);
    for (const option of [...match, ...q.options.filter((option) => option.id !== q.suggested)]) {
      const text = option.name ? `${option.name} (${option.id})` : option.id;
      select.append(optionOf(option.id === q.suggested ? `${text} (same name)` : text, option.id));
    }
    select.append(optionOf("None of these", "none"));
    select.value = prefill || "";
    return select;
  };
  const drawLink = (row, prefill) => {
    const q = row.q;
    const name = document.createElement("b");
    name.textContent = q.principal;
    const select = linkSelect(q, prefill);
    select.setAttribute("aria-label", `Matching element of your system for ${q.principal}`);
    select.addEventListener("change", (event) => edited(row, event));
    row.input = select;
    row.read = () =>
      select.value ? { principal: q.principal, element: select.value } : null;
    row.set = (next) => {
      select.value = next.element;
    };
    row.show = (next) => row.set(next || { element: "" });
    row.compact = false;
    const fields = document.createElement("div");
    fields.className = "answer-fields";
    // The element whose name matches, offered as an arrow beside the select
    // and never chosen for the person: the page sends only what a person picks.
    const match = !prefill && q.options.find((option) => option.id === q.suggested);
    if (match) {
      // The arrow gives up the focus: a row that holds it stays open, and
      // this answer is complete, so the row closes once it saves.
      const use = button("→", (event) => {
        select.value = match.id;
        use.blur();
        edited(row, event);
      }, "use-match");
      use.title = `Use ${match.name || match.id}`;
      use.setAttribute("aria-label", use.title);
      fields.append(use);
    }
    fields.append(" ", select, " ", ...extras(row));
    row.node.dataset.layout = "split";
    row.node.replaceChildren(name, ...notes(row), fields);
  };
  const drawCompactLink = (row, answer) => {
    const name = document.createElement("b");
    name.textContent = row.q.principal;
    const shown = document.createElement("span");
    const chosen = row.q.options.find((option) => option.id === answer.element);
    shown.append(" — ", chosen && chosen.name
      ? elementTag(chosen.name, chosen.id, hueOf(chosen.id))
      : linkAnswerText(answer));
    row.compact = true;
    row.read = () => null;
    const fields = document.createElement("div");
    fields.className = "answer-fields";
    fields.append(shown, " ", button("Change", () => reopen(row), "quiet"));
    row.node.dataset.layout = "split";
    row.node.replaceChildren(name, ...notes(row), fields);
  };
  // A question with facets is a table: a column per facet, a row per
  // element, and a first row that sets the whole column where two or more
  // rows share it.
  const facetTable = (q) => {
    const table = document.createElement("table");
    const head = document.createElement("tr");
    const corner = document.createElement("th");
    corner.textContent = "Element of your system";
    corner.scope = "col";
    head.append(corner);
    const heads = q.facets.map((facet) => {
      const cell = document.createElement("th");
      cell.textContent = facet.question;
      cell.scope = "col";
      head.append(cell);
      return cell;
    });
    const detailHead = document.createElement("th");
    detailHead.textContent = "Exceptions or detail (optional)";
    detailHead.scope = "col";
    head.append(detailHead);
    table.append(head);
    const grid = { table, facets: q.facets, heads, rows: new Set(), shared: [], more: false, count: 0 };
    grid.toggle = button("", () => {
      grid.more = !grid.more;
      showFacets(grid);
    }, "quiet");
    return grid;
  };
  // A table shows each facet a row asks for and each facet that holds an
  // answer. "Additional details" shows the rest, which stay unknown until a
  // person answers them (ADR 0112). A column that no row shows hides whole,
  // so the cells stay under their headings.
  const showFacets = (grid) => {
    let extra = 0;
    const open = grid.facets.map(() => false);
    for (const row of grid.rows) {
      row.cells.forEach(({ asked, select }, column) => {
        const shown = asked || Boolean(select.value) || grid.more;
        select.hidden = !shown;
        if (!asked && !select.value) extra += 1;
        if (shown) open[column] = true;
      });
    }
    for (const row of grid.rows) {
      row.cells.forEach(({ cell }, column) => {
        cell.hidden = !open[column];
      });
    }
    grid.heads.forEach((head, column) => {
      head.hidden = !open[column];
    });
    grid.shared.forEach((label, column) => {
      label.hidden = !open[column];
    });
    grid.toggle.hidden = !extra;
    grid.toggle.textContent = grid.more ? "Hide additional details" : `Additional details (${extra})`;
    grid.toggle.setAttribute("aria-expanded", String(grid.more));
  };
  const drawFacetRow = (row, prefill) => {
    const q = row.q;
    const grid = row.grid;
    const name = document.createElement("td");
    name.append(...(row.tick ? [row.tick] : []), questionTitle(q, partTag(q)), ...notes(row));
    // A facet that a report read offers no blank and no "I don't know" in its
    // follow-up, which refuses each of the two.
    const selects = q.facets.map((facet) => {
      const before = (prefill && prefill.facets && prefill.facets[facet.id]) || "";
      const fixed = settled(row)?.facets?.[facet.id];
      const select = facetSelect(before, fixed);
      select.dataset.key = questionKey(q.key);
      select.dataset.facet = facet.id;
      select.setAttribute("aria-label", `${q.element}: ${facet.question}`);
      select.addEventListener("change", (event) => edited(row, event, facet.id));
      const cell = document.createElement("td");
      cell.append(select);
      return cell;
    });
    const detail = answerDetail((prefill && prefill.detail) || "", q.label);
    detail.addEventListener("input", (event) => edited(row, event, null));
    const detailCell = document.createElement("td");
    detailCell.append(detail, " ", ...extras(row));
    const inputs = selects.map((cell) => cell.children[0]);
    const asks = new Set(q.asks);
    row.cells = q.facets.map((facet, column) => ({
      asked: asks.has(facet.id),
      cell: selects[column],
      select: inputs[column],
    }));
    row.read = () => {
      const given = {};
      for (const select of inputs) {
        if (select.value) given[select.dataset.facet] = select.value;
      }
      // A note is saved with no answer beside it.
      return Object.keys(given).length || detail.value.trim()
        ? withDetail({ key: q.key, facets: given }, detail.value.trim())
        : null;
    };
    // A finding is covered once each facet it needs says more than "I don't
    // know" (ADR 0073). `facets` lists them as the service sent them: every
    // facet where the finding names none (needed_facets).
    row.knownFor = (facets) => inputs
      .filter((select) => facets.includes(select.dataset.facet))
      .every((select) => select.value && select.value !== DONT_KNOW);
    row.known = () => row.knownFor(q.asks);
    // Whether a facet it asks is still blank, which a skip sets aside.
    row.open = () => row.cells.some(({ asked, select }) => asked && !select.value);
    // A shared answer reaches only the facets the row shows.
    row.setFacet = (id, value) => {
      for (const select of inputs) {
        if (select.dataset.facet === id && !select.hidden) chooseIn(select, value);
      }
    };
    row.set = (next) => {
      for (const select of inputs) chooseIn(select, (next.facets || {})[select.dataset.facet] || "");
      detail.value = next.detail || "";
    };
    row.show = (next) => {
      const { facets, detail: note } = next || {};
      row.set({ facets, detail: (note || "") === detail.value.trim() ? detail.value : note });
      showFacets(grid);
    };
    row.input = row.cells.find(({ asked }) => asked).select;
    row.compact = false;
    row.node.replaceChildren(name, ...selects, detailCell);
    grid.rows.add(row);
    showFacets(grid);
  };
  const drawCompactFacets = (row, answer) => {
    const name = document.createElement("td");
    name.append(questionTitle(row.q, partTag(row.q)), ...notes(row));
    const shown = document.createElement("td");
    shown.textContent = answerText(answer);
    const change = document.createElement("td");
    change.append(button("Change", () => reopen(row), "quiet"));
    row.compact = true;
    row.read = () => null;
    row.cells = [];
    row.node.replaceChildren(name, shown, change);
    showFacets(row.grid);
  };
  // Draw a row's open editor, with `prefill` as its saved answer or null.
  const drawOpen = (row, prefill) => {
    row.leftOut = new Set();
    row.noteOut = row.typing = false;
    if (row.kind === "link") drawLink(row, prefill ? prefill.element : "");
    else if (row.q.form === "facets") drawFacetRow(row, prefill);
    else drawFact(row, prefill);
    row.saved = prefill;
  };
  // Draw a row's saved answer, compact.
  const drawSaved = (row, answer) => {
    row.leftOut = new Set();
    row.noteOut = row.typing = false;
    row.saved = answer;
    if (row.kind === "link") drawCompactLink(row, answer);
    else if (row.q.form === "facets") drawCompactFacets(row, answer);
    else drawCompact(row, answer);
  };

  // ---- Boxes --------------------------------------------------------------
  // The list is a sequence of boxes, one for each run of rows that share a
  // group, in the service's order. The service lists each question kind's
  // rows together (ADR 0080), so a kind takes one box. A capability keeps
  // its place in its framework's turn, so the application's box can come
  // back later in the list, and then it opens a new box.
  // Every box the list holds, so held shares can find theirs.
  const boxes = new Set();
  const newBox = (q) => {
    const node = document.createElement("details");
    node.className = "question-group";
    const title = document.createElement("summary");
    const applies = document.createElement("small");
    applies.className = "group-applies";
    applies.hidden = true;
    const top = document.createElement("div");
    const each = document.createElement("details");
    each.className = "each-one";
    each.open = true;
    const eachTitle = document.createElement("summary");
    eachTitle.hidden = true;
    each.append(eachTitle);
    node.append(title);
    if (q.group === "links") {
      const help = document.createElement("p");
      help.className = "hint group-help";
      help.textContent =
        "Your description says things about these users, teams and accounts, such as " +
        "whether they sign in with MFA. The analysis can use those facts only after you " +
        "match each one to an element of your system. Choose \"None of these\" if no element matches.";
      node.append(help);
    }
    node.append(top, each);
    const box = { node, title, applies, top, each, eachTitle, group: q.group, heading: q.group_heading, rows: [], grid: null, shared: null };
    boxes.add(box);
    return box;
  };
  const titleBox = (box) => {
    const heading = document.createElement("span");
    heading.className = "group-heading";
    heading.textContent = box.heading;
    box.title.replaceChildren(heading, box.applies);
  };
  // A box whose rows ask one attribute or kind of two or more elements asks
  // it once (ADR 0081): one answer for each element a person ticks, sent as that
  // element's own answer (ADR 0113). A row edited by hand is an exception the
  // shared answer leaves alone. A capability asks about the whole
  // application, so it never shares.
  const applyShared = (box, write, event) => {
    // A person who leaves a blank shared answer changes nothing, so "Undo" stays.
    if (event?.type === "focusout" && !box.lastShared && !box.sharedAnswer()) return;
    const undo = { shared: box.lastShared || null, rows: new Map() };
    const written = [];
    for (const row of box.rows) {
      if (row.kind !== "fact" || !row.inherited) continue;
      undo.rows.set(rowKey(row), { own: ownOf(row, undo.shared), leftOut: [...row.leftOut], covered: true });
      if (box.sharedAnswer()) row.exception = false;
      // The service gives a closed row the shared answer.
      if (row.compact) continue;
      write(row);
      showOwn(row);
      written.push(row);
    }
    // A typed answer is one change, so one Undo takes all of it back.
    // The choice to name a mechanism starts it.
    const typed = event?.type === "input" || box.sharedIncomplete();
    if (!typed || !box.typed) setUndo(box, undo);
    box.typed = typed;
    box.lastShared = box.sharedAnswer();
    changed(written, event);
    showCovers(box);
  };
  const sharedControl = (box, q) => {
    const line = document.createElement("p");
    if (q.form === "facets") {
      line.className = "shared-facets";
      const selects = [];
      box.grid.shared = q.facets.map((facet) => {
        const label = document.createElement("label");
        label.className = "shared-facet";
        const select = facetSelect("");
        select.dataset.facet = facet.id;
        select.addEventListener("change", (event) =>
          applyShared(box, (row) => {
            // A part that was blank and stays blank writes nothing.
            if (select.value || facet.id in partsOf(box.lastShared)) row.setFacet(facet.id, select.value);
          }, event));
        selects.push(select);
        const prompt = document.createElement("span");
        prompt.textContent = facet.question;
        label.append(prompt, select);
        line.append(label);
        return label;
      });
      box.sharedWrite = (row) => {
        for (const select of selects) if (select.value) row.setFacet(select.dataset.facet, select.value);
      };
      box.sharedClear = (row) => {
        for (const select of selects) if (select.value) row.setFacet(select.dataset.facet, "");
      };
      box.sharedAnswer = () => {
        const facets = {};
        for (const select of selects) if (select.value) facets[select.dataset.facet] = select.value;
        return Object.keys(facets).length ? { facets } : null;
      };
      box.sharedNoteAlone = () => false;
      box.sharedIncomplete = () => false;
      box.sharedShown = () => null;
      box.sharedSet = (answer) => {
        for (const select of selects) select.value = (answer.facets || {})[select.dataset.facet] || "";
      };
      showFacets(box.grid);
      return line;
    }
    const shared = inputFor(q, null, (event) =>
      applyShared(box, (row) => {
        // A shared answer that was blank and stays blank writes nothing.
        if (shared.read() || box.lastShared) row.set({ value: shared.read() });
      }, event));
    box.sharedWrite = (row) => {
      if (shared.read()) row.set({ value: shared.read() });
    };
    box.sharedClear = (row) => {
      if (shared.read()) row.set({ value: "" });
    };
    box.sharedAnswer = () => {
      const answer = shared.answer();
      if (!answer || onlyNote(answer)) return null;
      const { key, ...rest } = answer;
      return rest;
    };
    box.sharedNoteAlone = () => onlyNote(shared.answer());
    box.sharedIncomplete = shared.incomplete;
    box.sharedShown = shared.answer;
    box.sharedTakesNote = shared.takesNote;
    box.sharedSet = (answer) => {
      shared.set(onlyNote(answer) ? "" : answer.value);
      shared.setDetail(answer.detail || "");
    };
    // The box's heading asks the question for every element it lists, so it
    // names each control; a second control adds what it takes.
    shared.controls.forEach((control, at) => control.setAttribute("aria-label",
      at ? `${q.group_heading}: ${control.placeholder}` : q.group_heading));
    line.append(...shared.nodes);
    return line;
  };
  const ensureShared = (box) => {
    const members = box.rows.filter((row) => row.kind === "fact");
    // A control that holds a shared answer, or whose share the service holds, stays
    // for the last element too, so no answer is lost and a person can change it.
    const answered = Boolean(box.shared && (box.held || box.sharedAnswer()));
    const enough = members.length >= 2 || (members.length > 0 && answered);
    const one = enough && members.every((row) => shareable(row.q, members[0].q));
    box.eachTitle.hidden = !one;
    box.applies.hidden = !one;
    box.eachTitle.textContent = `Elements the answer can cover (${members.length})`;
    if (!one) {
      box.top.className = "";
      box.top.replaceChildren();
      box.shared = null;
      if (box.grid) box.grid.shared = [];
      box.each.open = true;
      return;
    }
    if (!box.shared) {
      box.shared = sharedControl(box, members[0].q);
      // A new control is blank until `followShares` shows the held share in it.
      box.held = undefined;
      for (const row of members) row.inherited = undefined;
    }
    box.each.open = true;
    box.applies.replaceChildren("Elements: ", ...commaList(members.map((row) => partTag(row.q))));
    const hint = document.createElement("p");
    hint.className = "hint";
    hint.textContent = "Tick each element this answer covers. An element left unticked keeps"
      + " its own answer, or none.";
    if (!box.coverLine) {
      box.coverLine = document.createElement("p");
      box.coverLine.className = "share-covers";
      box.coverLine.setAttribute("aria-live", "polite");
      box.undoButton = button("Undo", () => undoShared(box), "quiet");
      box.undoButton.hidden = !box.undo;
      box.coverAllButton = button("Cover every element", () => coverAll(box), "quiet");
    }
    box.top.className = "shared-controls";
    box.top.replaceChildren(box.shared, hint, box.coverLine, box.coverAllButton, box.undoButton);
    for (const row of members) addTick(row);
    showCovers(box);
  };
  // An element starts unticked: the same question does not prove that one
  // control covers every element (ADR 0113). A ticked element takes the shared
  // answer.
  const addTick = (row) => {
    if (row.tick) return;
    const tick = document.createElement("input");
    tick.type = "checkbox";
    tick.checked = false;
    tick.title = "Covered by the answer above";
    tick.setAttribute("aria-label", `${row.q.element}: covered by the answer above`);
    tick.className = "share-answer";
    tick.addEventListener("change", (event) => tickChanged(row, event));
    row.tick = tick;
    if (row.compact || !row.node.children.length) return;
    // A facets row holds the tick in its first cell, beside the element's name.
    const holder = row.grid ? row.node.children[0] : row.node;
    holder.replaceChildren(tick, ...[...holder.children]);
  };
  // Put a new row after `prev`, the listed row before it in the service's
  // order, or first where there is none. A row joins `prev`'s box where the
  // groups match, and a facet row joins its table; otherwise a new box opens
  // right after `prev`'s box. The row's node is created here.
  const place = (row, before) => {
    // A row opened from a box beside the list has no place in it.
    const prev = before && before.box ? before : null;
    let box = prev && prev.box.group === row.q.group ? prev.box : null;
    if (!box) {
      box = newBox(row.q);
      insertAfter(list, box.node, prev ? prev.box.node : null);
    }
    row.box = box;
    const at = prev && prev.box === box ? box.rows.indexOf(prev) : -1;
    box.rows.splice(at + 1, 0, row);
    if (row.q.form === "facets" && row.kind === "fact") {
      if (!box.grid) {
        box.grid = facetTable(row.q);
        box.each.append(box.grid.table, box.grid.toggle);
      }
      row.grid = box.grid;
      const key = row.node.dataset.key;
      row.node = document.createElement("tr");
      row.node.dataset.key = key;
      const after = prev && prev.grid === box.grid ? prev.node : [...box.grid.table.children][0];
      insertAfter(box.grid.table, row.node, after);
      box.grid.count += 1;
    } else {
      insertAfter(box.each, row.node, prev && prev.box === box ? prev.node : box.eachTitle);
    }
    titleBox(box);
    ensureShared(box);
  };
  const removeRow = (row) => {
    const box = row.box;
    row.node.remove();
    if (!box) return;
    box.rows = box.rows.filter((other) => other !== row);
    if (row.grid) {
      row.grid.count -= 1;
      row.grid.rows.delete(row);
      showFacets(row.grid);
    }
    if (!box.rows.length) {
      box.node.remove();
      boxes.delete(box);
    }
    else {
      titleBox(box);
      ensureShared(box);
    }
  };
  // A row drawn on its own, outside the list's boxes, such as one opened from
  // a box of earlier answers. A facets row takes its own table.
  const drawAlone = (row, holder, prefill) => {
    if (row.kind !== "link" && row.q.form === "facets") {
      row.grid = facetTable(row.q);
      row.node = document.createElement("tr");
      row.grid.table.append(row.node);
      holder.append(row.grid.table, row.grid.toggle);
    }
    drawOpen(row, prefill);
  };
  // The share a box holds now, as the service takes it (ADR 0114): the shared
  // answer under the box's question with the element left empty, and each
  // element that holds it. An element of the box holds it where it is ticked;
  // an element the `held` share covers that the box does not list keeps
  // holding it. Null where the box shares nothing or has no answer.
  const shareOf = (box, held = null) => {
    if (!box || !box.shared || !box.sharedAnswer) return null;
    const answer = box.sharedAnswer();
    const members = box.rows.filter((row) => row.kind === "fact");
    if (!answer || !members.length) return null;
    const ticked = members.filter((row) => row.inherited).map((row) => keyRef(row.q.key).element_id);
    const covers = [...heldElsewhere(held, members), ...ticked];
    return { answer: { ...answer, key: shapeOf(members[0].q.key) }, covers };
  };
  // What a box must send so that the service holds its shared answer, or null.
  // A blank shared answer takes the `held` one back. A held note alone stays
  // where the control shows it or has no input for it.
  const shareLeft = (box, held) => {
    if (!box.shared) return null;
    if (!box.sharedAnswer()) {
      const stays = held && onlyNote(held.answer) && (box.sharedNoteAlone() || !box.sharedTakesNote);
      return held && !stays ? { answer: held.answer, covers: [] } : null;
    }
    const share = shareOf(box, held);
    return shareChanged(share, held) ? share : null;
  };
  // What the person set in a row over a part of the `held` share stays the
  // element's own, also a part that they left unanswered.
  // `beside` is another share that covers the element, or undefined.
  const coverHeld = (row, held, beside) => {
    const covered = Boolean(held && held.covers.includes(keyRef(row.q.key).element_id));
    const own = covered && row.exception && !row.compact
      && replaced(null, held.answer, said(row, held.answer));
    if (covered && !own && !row.compact) row.show(said(row, row.saved));
    const undone = row.box.undo?.rows.get(rowKey(row));
    if (undone && row.inherited && !covered) {
      // An own note puts the element in a second share of the same answer. In each other
      // case another tab gave a newer answer than the one that "Undo" puts back.
      undone.split = Boolean(beside && held) && sameParts(beside.answer, held.answer);
      if (!undone.split) row.box.undo.rows.delete(rowKey(row));
    }
    cover(row, covered && !own);
  };
  const cover = (row, covered) => {
    row.inherited = covered;
    if (covered) row.exception = false;
    if (row.tick) row.tick.checked = covered;
  };
  // Whether a box follows the held `share`, or null: where a person did not change it
  // since the last request, if that one sent the box (`sending`), and else since
  // the last share that the box followed. A box whose request left no share keeps
  // its answer and its ticks for the next one.
  const followsShare = (box, share) => {
    const { snap, held } = box;
    delete box.snap;
    if (held === undefined) return Boolean(share);
    if (snap && snap.sent) return Boolean(share) && sameShare(snap.share, shareOf(box));
    return Boolean(share || held) && !shareLeft(box, held);
  };
  // Note that a request goes out: for each open row whether the request holds what
  // the row shows, and for each box the share that it shows too. `entries` is what
  // was left to send, and `sent` what the request holds. So the answer of the
  // request replaces no edit made after it went out.
  const sending = (rows, entries, sent) => {
    requestOut = true;
    const waits = new Map(entries.filter((entry) => !sent.includes(entry)).map((entry) => [entry.key, entry]));
    for (const row of rows) {
      const waiting = waits.get(rowKey(row));
      row.sent = !waiting;
      row.waits = waiting?.after ? waiting.answer : null;
      row.editedSince = false;
    }
    for (const box of boxes) {
      const member = box.shared && box.rows.find((row) => row.kind === "fact");
      if (!member) continue;
      const key = shareKey(member.q.key);
      box.snap = { share: shareOf(box), sent: sent.some((entry) => entry.key === key) };
    }
  };
  // Forget the request that `sending` noted, because the service does not hold it.
  // `landed` holds the key of each share and each answer that a landed part of the
  // request changed.
  const notSent = (rows, landed = new Set()) => {
    requestOut = false;
    for (const row of rows) {
      if (landed.has(rowKey(row))) continue;
      row.sent = row.editedSince = false;
      // After an untick, a row whose own note never reached the service has none to take
      // away. A note that arrives then comes from another tab.
      if (row.refill && !ownSaved(row)?.detail) row.noteOut = false;
    }
    for (const box of boxes) {
      const member = box.rows.find((row) => row.kind === "fact");
      if (!member || !landed.has(shareKey(member.q.key))) delete box.snap;
    }
  };
  // Show the shares that the service holds now: `held` by `shareKey`, and the `others`
  // that no box shows. A box that a person did not change takes the answer and the
  // ticks of its share. A row that is new in the box takes its tick. Gives whether a
  // share took the place of a shared answer or a note that covers no element yet, which
  // no request held.
  const followShares = ({ shown: held, others }) => {
    const beside = sharesByKey(others);
    let dropped = false;
    requestOut = false;
    for (const box of boxes) {
      const members = box.rows.filter((row) => row.kind === "fact");
      if (!box.shared || !members.length) continue;
      const share = held.get(shareKey(members[0].q.key)) || null;
      const covers = (row) => Boolean(share && share.covers.includes(keyRef(row.q.key).element_id));
      const added = members.filter((row) => row.inherited === undefined);
      for (const row of added) coverHeld(row, share, beside.get(rowKey(row)));
      const unsent = box.held !== undefined && (box.sharedAnswer() || box.sharedShown());
      const before = box.held && box.held.answer;
      if (followsShare(box, share)) {
        dropped ||= Boolean(share && unsent && !sameAnswer(unsent, before) && !sameAnswer(unsent, share.answer));
        // The last change of the shared answer is then not one of this page. A second
        // share can leave this one with no note.
        const now = box.sharedAnswer();
        const noted = now && share && !share.answer.detail ? { ...now, detail: "" } : now;
        if (!sameAnswer(noted, share && !onlyNote(share.answer) ? share.answer : null)) setUndo(box, null);
        box.sharedSet(share ? share.answer : { value: "", facets: {} });
        box.lastShared = share && share.answer;
        for (const row of members) coverHeld(row, share, beside.get(rowKey(row)));
      }
      box.held = share;
      for (const row of members) {
        const undone = box.undo?.rows.get(rowKey(row));
        if (!undone || !undone.split) continue;
        const now = partsOf(row.saved);
        const wrote = Object.entries(partsOf(share ? share.answer : box.sharedAnswer()));
        // A part that the element holds otherwise is a newer answer of another tab than
        // the one that "Undo" puts back.
        if (wrote.some(([part, value]) => now[part] && now[part] !== value)) box.undo.rows.delete(rowKey(row));
        else if (covers(row) ? row.inherited : wrote.some(([part]) => !now[part])) undone.split = false;
      }
      for (const row of members) {
        if (!row.refill || (!row.inherited && covers(row))) continue;
        row.refill = false;
        // An own answer that "Undo" put back keeps its note.
        if (!row.compact && !row.exception) showOwn(row, Boolean(row.inherited && box.sharedAnswer()));
      }
      // A part that a shared answer left blank shows the own answer that the service
      // holds. The part that a held share writes can be on its way out. A ticked row
      // with a blank note shows the note that the held share and the box agree on, also
      // where the person cleared an own note before the tick.
      for (const row of members) {
        if (row.compact) continue;
        const own = said(row, ownSaved(row));
        const shared = row.inherited && heldNote(row);
        row.show(shared && shared === box.sharedAnswer()?.detail ? { ...own, detail: own.detail || shared } : own);
      }
      for (const row of added) if (!row.compact && sameAnswer(row.read(), row.saved)) showCurrent(row);
      showCovers(box);
    }
    return dropped;
  };
  // Show the held share of the box of `key` in place of what a person did to the
  // shared answer and the ticks. An answer given in a row stays.
  const dropShare = (key) => {
    for (const box of boxes) {
      const members = box.rows.filter((row) => row.kind === "fact");
      if (!box.shared || !members.length || shareKey(members[0].q.key) !== key) continue;
      const share = shareOf(box);
      for (const row of members) {
        if (!row.exception && !row.compact) {
          const own = row.inherited ? ownBeside(row.read(), row.saved, share) : null;
          row.exception = Boolean(own);
          row.show(own ? filled(own, row.saved) : row.saved);
        }
        row.inherited = undefined;
      }
      box.held = undefined;
      setUndo(box, null);
      box.lastShared = null;
      box.sharedSet({ value: "", facets: {} });
    }
  };
  // Show the answer that the service holds in a row, or none, in place of what the
  // person did there, with the tick of the share that covers it.
  const showHeld = (row) => {
    if (!row.compact) row.show(row.saved);
    if (!row.box || !row.box.shared) return;
    row.exception = false;
    // The person chose this answer over the one that "Undo" puts back.
    row.box.undo?.rows.delete(rowKey(row));
    coverHeld(row, row.box.held);
    showCovers(row.box);
  };
  // Show the answer `now` that the service holds in a row, or null, in each part
  // that a person did not change (`withHeld`).
  const followAnswer = (row, now) => {
    const { saved: was, sent, editedSince, waits } = row;
    row.saved = now;
    row.sent = row.editedSince = false;
    row.waits = null;
    if (sameAnswer(was, now)) return;
    if (row.compact) {
      if (now) drawSaved(row, now);
      return;
    }
    const shown = row.read();
    if (!editedSince) {
      row.show(withHeld(said(row, was), was, now, sent));
      // A note follows the service, as `withHeld` says.
      if (waits && !onlyNote(waits)) row.show(answeredOver(row.read(), { facets: waits.facets }));
      forgetBlanks(row);
      return;
    }
    // Each part that the row shows is the person's. A row that they ticked follows
    // the note of the service unless they cleared it, and takes the rest from its own
    // saved answer once the box has the new share.
    const ticked = Boolean(row.inherited && row.box && row.box.shared);
    if (ticked) row.refill = true;
    if (ticked && row.box.sharedAnswer() && shown) {
      row.show({ ...shown, detail: row.noteOut && !shown.detail ? "" : withHeld(shown, was, now).detail });
    }
  };
  // What a page sends, on each path: what is left to send so that the service
  // holds what `rows` and the boxes show. `row.saved` and the shares are
  // what the service holds now: `shown` holds the share of each box by
  // `shareKey`, and `others` the shares that no box shows. Each entry has the
  // `key` of its question or of its share, a `kind`, and the `answer` to send, or
  // null. `partsBack` holds each part to take back (`takenBack`), or null.
  // An entry with `after` goes in a request after that of the share it names. An
  // empty list says that every answer is saved.
  const left = (rows, { shown, others }) => {
    const found = [];
    const leaving = new Set();
    // The share that each box shows, read once for all its rows.
    const shares = new Map();
    for (const box of boxes) {
      const member = box.rows.find((row) => row.kind === "fact");
      if (!member || box.held === undefined) continue;
      const key = shareKey(member.q.key);
      shares.set(box, shareOf(box, shown.get(key) || null));
      const answer = shareLeft(box, shown.get(key) || null);
      if (!answer) continue;
      leaving.add(key);
      found.push({ key, kind: "share", answer });
    }
    const covering = sharesByKey([...others, ...shown.values()]);
    for (const row of rows) {
      if (row.compact) continue;
      const key = rowKey(row);
      const box = row.kind === "fact" && row.box && row.box.shared ? shareKey(row.q.key) : null;
      const share = covering.get(key);
      const entry = { key, kind: row.kind, q: row.q };
      if (box && row.inherited && (shares.get(row.box) || !share)) {
        entry.answer = ownBeside(row.read(), leaving.has(box) ? ownSaved(row) : row.saved, shares.get(row.box));
        if (leaving.has(box)) entry.after = box;
      } else if (share) {
        entry.answer = partOverShare(
          row.read(), row.saved, share, leaving.has(box) && shown.get(box) === share, row.leftOut,
        );
      } else entry.answer = changedPart(row.read(), row.saved);
      entry.partsBack = takenBack(row, row.saved);
      if (entry.answer || entry.partsBack) found.push(entry);
    }
    // One request gives an element its own answer or the shared one. An element
    // with a row outside the box, which the person edits, leaves the share.
    const own = new Set(found.filter((entry) => entry.kind === "fact" && !entry.after).map((entry) => entry.key));
    return found.map((entry) => (entry.kind === "share"
      ? { ...entry, answer: withoutElements(entry.answer, own) } : entry));
  };
  return {
    place, removeRow, drawOpen, drawSaved, drawAlone, untick, leaveShare, followShares, followAnswer, dropShare, showHeld, said, left, sending, notSent,
  };
};

// The rules both pages read, so neither keeps its own copy.
// Put `node` in `parent` after its child `after`, or first where that is null.
const insertAfter = (parent, node, after) => {
  const children = [...parent.children];
  const at = after ? children.indexOf(after) : -1;
  const next = children[at + 1] || null;
  parent.insertBefore(node, next);
};
// A question's key as every page map holds it: the JSON of the key the
// service serves, for a link row and a fact row alike. One reader, so a
// finding's link and the question it reaches agree on every page.
const questionKey = (key) => JSON.stringify(key);
// A row's key is its question's key.
const rowKey = (row) => questionKey(row.q.key);
// The parts of a question's key, in the order the service serves them
// (UNKNOWN_KEY_FIELDS). A test holds the two equal.
const KEY_FIELDS = ["element_id", "attribute", "assertion", "subject", "question", "capability"];
// `keyRef` names each part of a key.
// `withElement` writes a key in the same order. A test in tests/test_webapp.py
// refuses a read of a key by position anywhere else.
const keyRef = (key) => Object.fromEntries(KEY_FIELDS.map((field, at) => [field, key[at]]));
// The key with its element replaced by `element`.
const withElement = (key, element) =>
  KEY_FIELDS.map((field, at) => (field === "element_id" ? element : key[at]));
// The question a share answers: the key with the element left empty
// (`SharedAnswer.shape`, ADR 0114). A test holds the two equal.
const shapeOf = (key) => withElement(key, "");
// The key a box's share is kept under, read from any element's key or from
// the share's own.
const shareKey = (key) => `share:${questionKey(shapeOf(key))}`;
// The key of each element's question the held shares cover, to the share
// that covers it (`SharedAnswer.key_of`).
const sharesByKey = (shares) => new Map(shares.flatMap((share) => share.covers
  .map((element) => [questionKey(withElement(share.answer.key, element)), share])));
// A share without each element whose question's key is in `keys`.
const withoutElements = ({ answer, covers }, keys) => ({
  answer, covers: covers.filter((element) => !keys.has(questionKey(withElement(answer.key, element)))),
});
// The share that each box shows, by its `shareKey`. An own answer to one part
// of a share leaves a second share of the question with the other parts, for
// that element alone. The box shows the first one with the most parts.
const boxShares = (shares) => {
  const parts = (share) => Object.keys(share.answer.facets || {}).length;
  const found = new Map();
  for (const share of shares) {
    const key = shareKey(share.answer.key);
    if (!found.has(key) || parts(share) > parts(found.get(key))) found.set(key, share);
  }
  return found;
};
// Each share that no box shows.
const otherShares = (shares) => {
  const shown = new Set(boxShares(shares).values());
  return shares.filter((share) => !shown.has(share));
};
// How many elements the shares cover. Each counts as one fact answer in a
// request (ADR 0114).
const coveredCount = (shares) => shares.reduce((n, share) => n + share.covers.length, 0);
// Whether a box's share is an edit against the saved `base`: it differs, and
// it covers an element or takes back a saved share.
const shareChanged = (share, base) =>
  Boolean(share) && !sameShare(share, base) && Boolean(share.covers.length || base);
// Whether a page asks two questions once (ADR 0081): one attribute or kind,
// each of an element, with one form and one set of choices. The
// `shared-answers` instrument reads the same rule, and a test holds the two to
// each other.
const shareable = (a, b) => {
  const [one, other] = [keyRef(a.key), keyRef(b.key)];
  return Boolean(one.element_id && other.element_id)
    && one.attribute === other.attribute && one.question === other.question
    && a.form === b.form
    && JSON.stringify(a.choices) === JSON.stringify(b.choices);
};
// The heading of the box of link questions, on both pages and in the export.
const LINK_GROUP_HEADING = "Match each user, team or account to an element of your system";
// An element as a tag in its colour (`hue`, from
// katra.element_hues), its ID on hover; with no hue, a grey tag.
// The report page and the question rows draw each element tag here.
const elementTag = (name, id, hue) => {
  const tag = document.createElement("span");
  tag.className = hue === undefined ? "ref neutral" : "ref";
  tag.textContent = name;
  tag.title = id;
  if (hue !== undefined) tag.style.setProperty("--h", String(hue));
  return tag;
};
// Nodes or strings with ", " between them, so a list of tags reads as a list.
const commaList = (items) => items.flatMap((item, at) => (at ? [", ", item] : [item]));
// A link answer as one line of text: the element, or "none of these".
const linkAnswerText = (answer) => (answer.element === "none" ? "none of these" : answer.element);
// The index beside the list: a link for each box with a row that shows, with
// its count of rows. A box whose rows are all hidden hides. A click opens the
// box, runs `select(box, link)`, and moves the focus to the box's heading.
const indexGroups = (index, list, select) => {
  index.replaceChildren();
  [...list.children].forEach((box, at) => {
    const rows = [...box.querySelectorAll(".question, tr[data-key]")].filter((row) => !row.hidden);
    box.hidden = !rows.length;
    if (box.hidden) return;
    box.id = `question-group-${at}`;
    const link = document.createElement("a");
    link.textContent = box.querySelector(".group-heading").textContent;
    const count = document.createElement("small");
    count.textContent = counted(rows.length, "question", "questions");
    link.append(count);
    link.href = `#${box.id}`;
    link.box = box;
    link.addEventListener("click", (event) => {
      event.preventDefault();
      box.open = true;
      select(box, link);
      box.querySelector("summary").focus();
    });
    index.append(link);
  });
};
// Two shares are one share when their answers agree and they cover the same
// elements, in any order (ADR 0114).
const sameShare = (a, b) => {
  if (!a || !b) return !a && !b;
  const covers = (share) => [...share.covers].sort().join("\n");
  return sameAnswer(a.answer, b.answer) && covers(a) === covers(b);
};
// Each part of an answer, or of null, by name: a facet by its ID, and a value or the
// element of a link by "".
const partsOf = (answer) => (!answer ? {} : answer.facets || { "": answer.element || answer.value });
// The answer with the parts `parts` (`partsOf`) and the note `detail`.
const answerOf = ({ "": value = "", ...facets }, detail) => ({
  value, element: value, facets: Object.keys(facets).length || !value ? facets : undefined, detail,
});
// Whether two answers agree in each part. Their notes can differ.
const sameParts = (a, b) => sameAnswer(answerOf(partsOf(a), ""), answerOf(partsOf(b), ""));
// What a row shows after the service holds `now` in place of `was`: `shown`, with
// each part that a person did not change taken from `now`. A part is one facet,
// the value, the element of a link, or the note. Each answer can be null. `sent`
// says that a request held what the row shows (`sending`): each part that the
// request changed is then the service's.
const withHeld = (shown, was, now, sent = false) => {
  const noteOf = (answer) => (answer && answer.detail) || "";
  const pick = (mine = "", before = "", held = "") =>
    (mine === before || (sent && held !== before) ? held : mine);
  const [mine, before, held] = [shown, was, now].map(partsOf);
  const next = {};
  for (const part of Object.keys({ ...mine, ...before, ...held })) {
    const said = pick(mine[part], before[part], held[part]);
    if (said) next[part] = said;
  }
  return answerOf(next, pick(noteOf(shown), noteOf(was), noteOf(now)));
};
// `shown` with each blank part taken from `held`. A blank note stays blank, because a
// person can take a note away. Each answer can be null.
const filled = (shown, held) => ({ ...withHeld(shown, null, held), detail: (shown && shown.detail) || "" });
// Whether a person and somebody else changed one part of `was` to two answers.
const clash = (shown, was, now) => !sameAnswer(withHeld(shown, was, now), withHeld(now, was, shown));
// What stays of `answer`, which `share` covers, after the element leaves the share, or
// null: each part and the note that the share did not write.
const withoutShare = (answer, { answer: shared }) => {
  const detail = shared.detail ? "" : answer.detail || "";
  // A share of a note alone wrote no value.
  if (!answer.facets && shared.facets) return { ...answer, detail };
  const facets = Object.fromEntries(Object.entries(answer.facets || {})
    .filter(([facet]) => !(shared.facets && facet in shared.facets)));
  return Object.keys(facets).length || detail ? withDetail({ key: answer.key, facets }, detail) : null;
};
// What stays of `held`, or of null, after a request takes the parts `partsBack` back
// (`takenBack`, `without_part`): the other parts and the note.
const withoutPart = (held, partsBack) => {
  const facets = Object.fromEntries(Object.entries((held && held.facets) || {})
    .filter(([facet]) => partsBack.length && !partsBack.includes(facet)));
  const detail = (held && held.detail) || "";
  return Object.keys(facets).length || detail ? { key: held.key, facets, detail } : null;
};
// What the service holds after a request gives `answer` over `held`, or null, as an own
// answer or as that of a share (`merged_facts`): each part that it names, and its
// note. A test holds this rule, `withoutPart` and `withoutShare` equal to those of
// the service.
const answeredOver = (held, answer) => {
  if (onlyNote(answer)) {
    if (held && !onlyNote(held)) return { ...held, detail: answer.detail || "" };
    return answer.detail ? answer : null;
  }
  if (!answer.facets || !held || !held.facets) return answer;
  return { ...held, facets: { ...held.facets, ...answer.facets }, detail: answer.detail || held.detail || "" };
};
// Whether `next` holds another answer than `now` in a part that changed since `was`,
// also a part that went. Each answer can be null.
const replaced = (was, now, next) => {
  const [before, after, last] = [was, now, next]
    .map((answer) => ({ ...partsOf(answer), detail: answer && answer.detail }));
  return Object.keys({ ...before, ...after }).some((part) =>
    (after[part] || "") !== (before[part] || "") && (after[part] || "") !== (last[part] || ""));
};
// Whether the answer `held` by the service, or null, holds what a request said with
// `answer`: each part that it names, and its note or that the note goes.
const holdsAnswer = (held, answer) => {
  if (!answer.facets) return sameAnswer(held, answer);
  const note = (held && held.detail) || "";
  if (answer.detail ? note !== answer.detail : onlyNote(answer) && note) return false;
  return Object.entries(answer.facets).every(([facet, value]) => held && held.facets && held.facets[facet] === value);
};
// What a page sends of `answer`, where the service holds `start`. Each of the two
// can be null. A facets answer sends only the facets answered otherwise: the
// service keeps the earlier answer to a facet left out, and a facet that a Control
// wrote is no answer of the submitter. A changed note alone sends no facet and no
// value, for the same reason, and an empty map with no note takes the note away
// (FactAnswer.takes_note). A request that gives a facet keeps the note, so the
// note goes with the next one. `takenBack` gives the blank parts. Null where
// nothing is left to send.
const changedPart = (answer, start) => {
  if (!start) return answer;
  if (sameAnswer(answer, start)) return null;
  const note = (answer && answer.detail) || "";
  const noted = note === (start.detail || "") ? null
    : withDetail({ key: start.key, facets: {} }, note);
  if (!answer || onlyNote(answer)) return noted;
  if (!answer.facets && !start.facets) return note && answer.value === start.value ? noted : answer;
  if (!answer.facets || !start.facets) return answer;
  const given = Object.fromEntries(Object.entries(answer.facets)
    .filter(([facet, value]) => value !== start.facets[facet]));
  return Object.keys(given).length ? withDetail({ key: answer.key, facets: given }, note) : noted;
};
// The parts of `held`, what the service holds, that the person set to "(leave
// unanswered)" in `row` (`leftOut`): the IDs of the facets, an empty list for a whole
// answer in one value or a link, or null for none. A note goes on its own way
// (`changedPart`).
const takenBack = (row, held) => {
  const shown = partsOf(row.read());
  const gone = Object.keys(partsOf(held)).filter((part) => !shown[part] && row.leftOut.has(part));
  if (!gone.length) return null;
  return held.facets ? gone : [];
};
// Whether `held`, or null, holds a part that a request took back (`takenBack`).
const holdsPart = (held, partsBack) => Boolean(held) && !onlyNote(held)
  && (!partsBack.length || partsBack.some((facet) => held.facets && facet in held.facets));
// What a page sends of `answer` where `share` covers the element and the
// service holds `start`. The answer takes over each part and the note that the share
// wrote and that the row still shows, so these stay when the element leaves the
// share. `leaves` says that the page sends the share of the box without the
// element, which takes back each part that the row does not show. Where it does not,
// an edit takes over each part of the share outside `leftOut`. Null where nothing is
// left to send.
const partOverShare = (answer, start, share, leaves, leftOut) => {
  const part = changedPart(answer, start);
  const sharedNote = (leaves && share.answer.detail) || "";
  if (!answer) return sharedNote ? null : part;
  if (!part && !leaves) return null;
  const note = answer.detail && answer.detail === sharedNote ? sharedNote : (part && part.detail) || "";
  if (!answer.facets || !share.answer.facets) {
    if (!onlyNote(answer)) return answer;
    return note ? withDetail({ key: answer.key, facets: {} }, note) : part;
  }
  const written = Object.entries(share.answer.facets)
    .filter(([facet]) => facet in answer.facets || !(leaves || leftOut.has(facet)))
    .map(([facet, value]) => [facet, answer.facets[facet] || value]);
  const facets = { ...Object.fromEntries(written), ...(part && part.facets) };
  return Object.keys(facets).length || note ? withDetail({ key: answer.key, facets }, note) : part;
};
// What a person answered in a row before a tick gave the element `share`, where
// the service holds `start`: each part that the share does not write, and a
// changed note. Null where nothing is left. A page sends it after the share,
// because the service refuses two notes for one answer in one request.
const ownBeside = (answer, start, share) => {
  const part = changedPart(answer, start);
  if (!part || !share) return part;
  const [note, before] = [answer, start].map((each) => (each && each.detail) || "");
  const facets = Object.fromEntries(Object.entries(part.facets || {})
    .filter(([facet]) => share.answer.facets && !(facet in share.answer.facets)));
  if (Object.keys(facets).length) return withDetail({ key: part.key, facets }, note);
  // The note of the share takes the place of a note that the row does not show.
  if (note === before || (!note && share.answer.detail)) return null;
  return withDetail({ key: part.key, facets: {} }, note);
};
// What a page says where the service took an answer and does not hold it.
const NOT_KEPT = "The service did not keep an answer of this page. Change it, then save again.";
// The next request of what is `left` (`questionList.left`), up to the limits that
// the service publishes for one request (ANSWER_LIMITS): its `sent` entries, and
// the answers and skips of its body. `others` and `current` are those of
// `answersOfOthers`.
const nextRequest = (left, others, current) => {
  const sent = [];
  const count = { facts: 0, links: 0, skips: 0, take_backs: 0 };
  const waits = new Set(left.filter((entry) => entry.kind === "share").map((entry) => entry.key));
  for (const entry of left) {
    if (waits.has(entry.after)) continue;
    const need = { facts: 0, links: 0, skips: entry.skip ? 1 : 0, take_backs: entry.partsBack ? 1 : 0 };
    if (entry.kind === "share") {
      need.facts = coveredCount([entry.answer, ...others.filter((share) => shareKey(share.answer.key) === entry.key)]);
    } else if (entry.answer) need[entry.kind === "link" ? "links" : "facts"] = 1;
    if (Object.keys(need).some((kind) => count[kind] + need[kind] > ANSWER_LIMITS[kind])) continue;
    for (const kind of Object.keys(need)) count[kind] += need[kind];
    sent.push(entry);
  }
  const answersOf = (kind) => sent.filter((entry) => entry.kind === kind && entry.answer).map((entry) => entry.answer);
  const [links, facts, shares] = ["link", "fact", "share"].map(answersOf);
  const takeBack = sent.filter((entry) => entry.partsBack).map(({ q, partsBack }) => ({ key: q.key, facets: partsBack }));
  facts.push(...answersOfOthers(others, shares, { facts, takeBack }, current));
  return {
    sent,
    body: {
      links,
      facts,
      ...(shares.length ? { shares } : {}),
      ...(takeBack.length ? { take_back: takeBack } : {}),
    },
    skip: sent.filter((entry) => entry.skip).map((entry) => entry.q.key),
  };
};
// The answers that a request sends beside its `shares`, because a share
// replaces each share of its question. The row of an element of one of the
// `others` (`otherShares`) shows its answer with no tick, so the page sends that
// answer as the element's own. `current` holds the answer of each row by key. An
// element that a share or one of the `facts` of the request answers sends none here.
// The service refuses an answer beside a take-back of the same part (`takeBack`), so
// the element sends the other parts, and nothing where the whole answer goes.
const answersOfOthers = (others, shares, { facts, takeBack }, current) => {
  const sent = new Set(shares.map((share) => shareKey(share.answer.key)));
  const gone = new Map(takeBack.map(({ key, facets }) => [questionKey(key), facets]));
  const whole = [...gone].filter(([, facets]) => facets.length === 0).map(([key]) => key);
  const answered = new Set([
    ...facts.map((fact) => questionKey(fact.key)), ...whole, ...sharesByKey(shares).keys(),
  ]);
  return [...sharesByKey(others)]
    .filter(([key, share]) => sent.has(shareKey(share.answer.key)) && !answered.has(key))
    .map(([key, share]) => {
      const now = current.get(key);
      let own = now || { ...share.answer, key: JSON.parse(key) };
      if (now?.facets && share.answer.facets) {
        own = withDetail({ key: now.key, facets: { ...share.answer.facets, ...now.facets } }, now.detail);
      }
      return gone.has(key) ? withoutPart(own, gone.get(key)) : own;
    })
    .filter((answer) => answer);
};
// Two answers are one answer when the fields the submitter gives agree. The
// service serves every field, with its defaults and with the value it
// writes from a facets answer; a page builds only the fields given.
const sameAnswer = (a, b) => {
  if (!a || !b) return !a && !b;
  if ("principal" in a) return a.principal === b.principal && a.element === b.element;
  if ((a.detail || "") !== (b.detail || "")) return false;
  if (!a.facets && !b.facets) return a.value === b.value;
  if (!a.facets || !b.facets) return false;
  const given = Object.entries(a.facets);
  return given.length === Object.keys(b.facets).length
    && given.every(([facet, value]) => b.facets[facet] === value);
};
