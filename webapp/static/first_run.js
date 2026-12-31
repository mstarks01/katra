  const form = document.getElementById("analyze");
  const box = document.getElementById("description");
  const problem = document.getElementById("problem");
  const go = document.getElementById("go");
  const status = document.getElementById("status");
  const statusText = document.getElementById("status-text");

  // Show the current stage from the moment a run starts until it stops.
  const working = (message) => {
    if (typeof workspace !== "undefined") workspace.showPanel("progress-panel");
    statusText.textContent = message;
    status.hidden = false;
  };
  const idle = () => {
    status.hidden = true;
  };
  // State the count of emoji that the service removed from the text it
  // keeps, or clear the note of an earlier run.
  const removedEmoji = (answer) => {
    const note = document.getElementById("workspace-message");
    if (!note) return;
    note.textContent = answer.removed_emoji ? `Removed ${answer.removed_emoji} emoji from the sources.` : "";
  };

  // The words for each value of a closed service set, from the service
  // (webapp.page_words.FORM_WORDS).
  const FORM_WORDS = JSON.parse(document.getElementById("form_words").textContent);
  // A page shows a framework by its display name and sends its registry name.
  const frameworkName = (name) => FORM_WORDS.framework_names[name];

  // The messages of the form. Each one sits above the first top-level call,
  // because a call reads a const only after its declaration runs.
  const NO_NAME = "Enter an analysis name.";
  // The refusal of a step while answers are not saved.
  const UNSAVED_ANSWERS = "Some answers are not saved yet. Save them, then try again.";
  // The message of a start that failed.
  const NOT_STARTED = "The service could not start the analysis. Try again.";
  // The message of a page whose job another tab started or amended.
  const NO_LONGER_WAITS = "This analysis no longer waits for answers. Open Analyses to see where it went.";
  // The message of a description and files past the size limit.
  const TOO_LONG = "The description and the files are too long. Remove a file or shorten the description.";
  const CONTROLS_UNKNOWN = "Your Controls are not known yet. Wait for them to load, retry, or continue without Controls.";

  // The picker. A checkbox reaches its own option controls through the row
  // that contains them, never through a selector built from its value: the
  // DOM already says which controls belong to which framework, and reading
  // that beats keeping a second copy of the mapping on this page.
  const boxes = [...document.querySelectorAll("input[name=framework]")];
  const optionsOf = (checkbox) => [
    ...checkbox.closest(".pick").querySelectorAll("select"),
  ];

  // Keep each framework's options visible so its choices are discoverable.
  // Unticking disables them without resetting what was chosen.
  const sync = (checkbox) => {
    for (const control of optionsOf(checkbox)) control.disabled = !checkbox.checked;
  };
  for (const checkbox of boxes) {
    checkbox.addEventListener("change", () => sync(checkbox));
    sync(checkbox);
  }

  // The frameworks menu: its button names the ticked frameworks with their
  // options, as "STRIDE, OWASP ASVS level 1", and opens the panel of rows. Escape,
  // or a click or focus outside the menu, closes it. A click on a row's text
  // moves focus to no element, so only a focus that lands outside closes it.
  const picker = document.getElementById("frameworks");
  const menuButton = document.getElementById("frameworks-toggle");
  const menu = document.getElementById("frameworks-panel");
  const optionText = (select) =>
    `${select.closest("label").firstChild.textContent.trim()} ${select.selectedOptions[0].textContent}`;
  const showFrameworks = () => {
    const names = boxes
      .filter((checkbox) => checkbox.checked)
      .map((checkbox) => [frameworkName(checkbox.value), ...optionsOf(checkbox).map(optionText)].join(" "));
    document.getElementById("frameworks-summary").textContent = names.join(", ") || "Choose frameworks";
  };
  const openMenu = (open) => {
    menu.hidden = !open;
    menuButton.setAttribute("aria-expanded", String(open));
  };
  menuButton.addEventListener("click", () => openMenu(menu.hidden));
  picker.addEventListener("change", showFrameworks);
  picker.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || menu.hidden) return;
    openMenu(false);
    menuButton.focus();
  });
  picker.addEventListener("focusout", (event) => {
    if (event.relatedTarget && !picker.contains(event.relatedTarget)) openMenu(false);
  });
  document.addEventListener("click", (event) => {
    if (!picker.contains(event.target)) openMenu(false);
  });
  // A reload can restore ticks after this script runs.
  showFrameworks();
  window.addEventListener("pageshow", showFrameworks);

  // What the server allows. Each choice's value is the JSON of the choice
  // itself, so a level posts as the number its options model declares rather
  // than as the string a form control would otherwise send.
  const selection = () =>
    boxes
      .filter((checkbox) => checkbox.checked)
      .map((checkbox) => ({
        name: checkbox.value,
        options: Object.fromEntries(
          optionsOf(checkbox).map((s) => [s.dataset.option, JSON.parse(s.value)]),
        ),
      }));

  document.getElementById("load").addEventListener("click", async () => {
    // Text typed while the example loads stays: the example fills only the
    // description the click left.
    const before = box.value;
    try {
      const response = await fetch("/example");
      if (!response.ok) throw new Error();
      const example = await response.text();
      if (box.value !== before) return;
      box.value = example;
      updateDescriptionRemaining();
    } catch {
      fail("Could not load the example. Try again.");
    }
  });

  // An uploaded transcript or diagram, checked by text_file.js so that only
  // text leaves the page: the body carries the decoded text as a JSON string,
  // as it does for a pasted description. A refused file leaves the uploads the
  // page holds as they were. The upload takes the default kind of the file's
  // row in the format table (ADR 0120). The page holds one file of each kind,
  // under the label the server names for it.
  const uploadFile = document.getElementById("upload-file");
  const PAGE_LABELS = JSON.parse(document.getElementById("page_labels").textContent);
  const maxUploadBytes = Number(uploadFile.dataset.maxBytes);
  const maxDescriptionBytes = Number(box.dataset.maxBytes);
  const remainingNote = document.getElementById("description-remaining");
  const UPLOADS = {
    transcript: { label: PAGE_LABELS.transcript, text: null },
    diagram: { label: PAGE_LABELS.diagram, text: null },
  };
  const filledUploads = () => Object.entries(UPLOADS).filter(([, upload]) => upload.text !== null);

  // The Owner Files this analysis copies (ADR 0119). "Select from Files"
  // lists the files in Files in a dialog, and the form lists the chosen ones.
  // The submission sends only the chosen IDs: the server reads each text from
  // the store. A chosen file that the list no longer holds stays on the form
  // as "Missing" until it is removed. An image file goes to the diagram list
  // of form_diagrams.js, and in as its confirmed reading (ADR 0164).
  const filesRows = document.getElementById("files-rows");
  const chosenList = document.getElementById("chosen-files");
  let ownerFiles = [];
  const chosen = new Set();
  const chosenFiles = () => ownerFiles.filter((file) => chosen.has(file.id));
  // An image row counts here for no byte: the server counts the text of its
  // reading, not the bytes of its image.
  const updateDescriptionRemaining = () => {
    const used = [box.value, ...filledUploads().map(([, upload]) => upload.text)]
      .reduce((sum, text) => sum + new TextEncoder().encode(text).length, 0)
      + chosenFiles().reduce((sum, file) => sum + file.size_bytes, 0);
    const remaining = maxDescriptionBytes - used;
    remainingNote.textContent = remaining < 0
      ? TOO_LONG
      : `Up to ${remaining.toLocaleString()} bytes remaining`;
    remainingNote.classList.toggle("field-error", remaining < 0);
    return remaining;
  };
  const needsDescription = () => !filledUploads().length && !chosen.size && !formDiagrams.count();
  // How many more sources the analysis takes: the description where it holds
  // text, each upload, each chosen file and each diagram count one each.
  const sourceRoom = () => formDiagrams.maxSources
    - (box.value.trim() ? 1 : 0) - filledUploads().length - chosen.size - formDiagrams.count();
  const removeButton = (id) => button("Remove", () => { chosen.delete(id); drawChosen(); }, "quiet");
  const drawChosen = () => {
    const present = new Set(ownerFiles.map((file) => file.id));
    const lines = [...chosen].map((id) => {
      const line = document.createElement("li");
      line.className = "hint";
      const file = ownerFiles.find((each) => each.id === id);
      line.append(present.has(id)
        ? `File: ${file.name} · ${textFile.kindLabel(file.kind)} · ${textFile.size(file.size_bytes)} `
        : "Missing: a file you chose is no longer in Files. ", removeButton(id));
      return line;
    });
    chosenList.replaceChildren(...lines);
    chosenList.hidden = !lines.length;
    box.required = needsDescription();
    updateDescriptionRemaining();
  };
  // A failed read keeps the last list, so a chosen file does not read as
  // missing, and the dialog says the read failed.
  let filesFailed = false;
  const loadFiles = async () => {
    let body = null;
    try {
      const listed = await fetch("/workspace/files");
      if (listed.ok) body = await jsonOf(listed);
    } catch {
      // A failed read leaves `body` null.
    }
    filesFailed = !Array.isArray(body);
    if (!filesFailed) {
      ownerFiles = body;
      formDiagrams.refreshFiles(ownerFiles);
    }
    drawChosen();
  };
  // The dialog ticks the chosen files. Select makes the ticked files the
  // chosen ones, and Cancel changes nothing.
  const filesDialog = document.getElementById("files-dialog");
  const openFiles = async () => {
    await loadFiles();
    const rows = ownerFiles.map((file) => {
      const row = document.createElement("label");
      const tick = document.createElement("input");
      tick.type = "checkbox";
      tick.value = file.id;
      tick.dataset.image = file.readings ? "true" : "";
      tick.checked = file.readings ? formDiagrams.fileIds().includes(file.id) : chosen.has(file.id);
      const name = document.createElement("span");
      name.className = "file-name";
      name.textContent = file.name;
      const facts = document.createElement("span");
      facts.className = "hint";
      facts.textContent = `${textFile.kindLabel(file.kind)} · ${file.format_label} · ${textFile.size(file.size_bytes)}`;
      if (file.readings && !file.readings.confirmed) facts.textContent += " · Review its reading on this form";
      row.append(tick, name, facts);
      return row;
    });
    if (filesFailed || !rows.length) {
      const note = document.createElement("p");
      note.className = "hint";
      note.textContent = filesFailed
        ? "Your files did not load. Close this and open it again to retry."
        : "Files is empty.";
      rows.unshift(note);
    }
    filesRows.replaceChildren(...rows);
    filesDialog.showModal();
  };
  document.getElementById("files-cancel").addEventListener("click", () => filesDialog.close());
  // The unticked files go first, so their places are free. Then the ticked
  // images and the ticked text files go in while the analysis has room.
  document.getElementById("files-select").addEventListener("click", () => {
    const images = [];
    const texts = [];
    for (const tick of filesRows.querySelectorAll("input[type=checkbox]")) {
      if (tick.dataset.image) {
        if (tick.checked) images.push(tick.value);
      } else if (tick.checked) {
        if (!chosen.has(tick.value)) texts.push(tick.value);
      } else chosen.delete(tick.value);
    }
    filesDialog.close();
    formDiagrams.chooseFiles(images, ownerFiles, sourceRoom, fail);
    for (const id of formDiagrams.within(texts, sourceRoom(), fail)) chosen.add(id);
    drawChosen();
  });

  // The plus button opens a menu of each kind of file and of Select from
  // Files.
  const uploadMenu = document.getElementById("upload-menu");
  popupMenu(document.getElementById("upload"), uploadMenu);
  textFile.offerKinds(uploadMenu, uploadFile);
  document.getElementById("upload-files").addEventListener("click", openFiles);

  box.addEventListener("input", updateDescriptionRemaining);
  updateDescriptionRemaining();
  const hold = (kind, text, name) => {
    UPLOADS[kind].text = text;
    document.getElementById(`${kind}-name`).textContent = name;
    document.getElementById(`${kind}-note`).hidden = text === null;
    box.required = needsDescription();
    updateDescriptionRemaining();
    formDiagrams.redraw();
  };
  Object.keys(UPLOADS).forEach(kind => document.getElementById(`${kind}-remove`)
    .addEventListener("click", () => hold(kind, null, "")));
  // Each image goes to the diagram list, one row each. A text file takes
  // the place of its kind's upload. One choice holds one file of each kind:
  // the first one stays, and the page names it.
  uploadFile.addEventListener("change", async () => {
    const files = [...uploadFile.files];
    uploadFile.value = "";
    problem.hidden = true;
    const images = files.filter((file) => formDiagrams.isImage(file.name));
    if (images.length) formDiagrams.addImages(images, sourceRoom(), fail);
    const kept = {};
    for (const file of files.filter((each) => !images.includes(each))) {
      const off = formDiagrams.imageOff(file.name);
      if (off) {
        fail(off);
        continue;
      }
      const read = await textFile.read(file, maxUploadBytes, "The page reads");
      if (read.error) {
        fail(read.error);
        continue;
      }
      const kind = read.row.default_kind;
      if (kept[kind]) {
        fail(`The form takes one ${UPLOADS[kind].label.toLowerCase()}. It keeps ${kept[kind]}.`);
        continue;
      }
      kept[kind] = file.name;
      hold(kind, read.text, file.name);
    }
  });

  // The description goes with an upload or a file only where it holds text,
  // and always where there is neither, so the service says what is missing.
  const sources = () => [
    ...(box.value.trim() || needsDescription()
      ? [{ kind: "description", label: PAGE_LABELS.description, text: box.value }]
      : []),
    ...filledUploads().map(([kind, upload]) => ({ kind, label: upload.label, text: upload.text })),
  ];

  // The start button is off while a submission or a run is under way, and
  // while the Controls of a submission are unknown. With no framework open to
  // the account, the server renders the note and a disabled button, and the
  // button stays so. The script reads the note, not the button, because a
  // browser can restore a form with its button disabled. The Controls of the
  // form take no input while a submission or a run is under way.
  const closed = document.getElementById("no-framework") !== null;
  let running = false;
  const gate = () => {
    go.disabled = closed || running || !formControls.ready() || formDiagrams.waiting() > 0;
    formControls.hold(running);
  };
  formControls.onChange(gate);
  formDiagrams.init({
    onChange: () => {
      box.required = needsDescription();
      gate();
      // A reload of the review step reads the form that the step keeps.
      if (formDiagrams.inStep()) keepForm(stepKey);
    },
    hasMermaid: () => UPLOADS.diagram.text !== null,
    start: () => submitForm(),
    // Forward and a reload of the step run the checks of "Prepare analysis"
    // too, and show their reason on the form.
    ready: () => {
      const reason = entryProblem();
      if (reason) fail(reason);
      return !reason;
    },
    ended: () => toLogin(),
    onLeave: () => dropKept(stepKey),
    problem: (line) => {
      problem.textContent = line;
      problem.hidden = false;
    },
  });
  // Nodes and strings, never markup. replaceChildren() inserts a string as a
  // text node, so a source label or a validator message that spells markup
  // shows the characters the submitter typed. Same rule as the report viewer,
  // and for the same reason: with no escape helper on the page there is none
  // to forget, and forgetting shows junk on screen instead of running.
  const fail = (...content) => {
    problem.replaceChildren(...content);
    problem.hidden = false;
    idle();
    running = false;
    gate();
  };

  // The question toggle. Every install can pause, so the form always has it.
  const ask = document.getElementById("ask");
  const asked = document.getElementById("asked");
  const questions = document.getElementById("questions");
  const list = document.getElementById("list");
  const saveButton = document.getElementById("save");
  const skipButton = document.getElementById("skip");
  const noRestButton = document.getElementById("no-rest");
  const noRestHint = document.getElementById("no-rest-hint");
  const skippedBox = document.getElementById("skipped");
  const moreBox = document.getElementById("more");
  const earlierBox = document.getElementById("earlier");
  const saveStatus = document.getElementById("save-status");
  const changesNote = document.getElementById("changes");
  const startButton = document.getElementById("continue");

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    problem.hidden = true;
    running = true;
    gate();

    const reason = entryProblem();
    if (reason) {
      fail(reason);
      if (reason === NO_NAME) document.getElementById("analysis-name").focus();
      return;
    }
    // A job with Controls pauses even with the questions off: the service
    // continues it at once (ADR 0125).
    if (!formControls.ready()) {
      fail(CONTROLS_UNKNOWN);
      return;
    }
    // A form with an image goes to the review step first. The step starts
    // the analysis when each image is confirmed or removed.
    if (formDiagrams.count()) {
      running = false;
      gate();
      keepForm(stepKey);
      formDiagrams.openStep();
      return;
    }
    await submitForm();
  });

  // The reason that the form cannot go to the review step or to the
  // analysis, or null: the checks of "Prepare analysis".
  const entryProblem = () => {
    if (!document.getElementById("analysis-name").value.trim()) return NO_NAME;
    if (!selection().length) return "Please select a framework.";
    if (updateDescriptionRemaining() < 0) {
      return TOO_LONG;
    }
    if (formDiagrams.waiting()) {
      return "Remove each diagram that failed or is missing, or wait for its check, before you prepare the analysis.";
    }
    return null;
  };

  // Send the form to /analyze. The promise gives whether the analysis
  // started.
  const submitForm = async () => {
    problem.hidden = true;
    running = true;
    gate();
    if (!formControls.ready()) {
      fail(CONTROLS_UNKNOWN);
      return false;
    }
    const name = document.getElementById("analysis-name").value.trim();
    const frameworks = selection();
    const controls = formControls.chosen();
    try {
      const started = await fetch("/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sources: sources(),
          name,
          frameworks,
          questions: Boolean(ask && ask.checked),
          answers_from: document.getElementById("answers-from")?.value || undefined,
          // A chosen file that the list no longer holds goes as a file, and
          // the server refuses it as missing.
          owner_files: chosen.size ? [...chosen] : undefined,
          readings: formDiagrams.count() ? formDiagrams.readingIds() : undefined,
          controls,
        }),
      });
      if (started.status === 401) {
        const refusal = await jsonOf(started);
        if (refusal?.reason === "session-ended" || refusal?.reason === "login-required") {
          toLogin();
          return false;
        }
        fail(refusalMessage(refusal) ?? NOT_STARTED);
        return false;
      }
      if (!started.ok) {
        fail(await messageOf(started, NOT_STARTED));
        // A chosen file, a diagram's reading or a Control can be gone: the
        // lists show it as missing. The start settles after the two lists
        // that hold back "Prepare analysis" show it, so the leave of the
        // review step focuses a control that stays enabled. A list that
        // fails to read leaves the refusal message as it is.
        formControls.load();
        await Promise.allSettled([
          ...(chosen.size || formDiagrams.fileIds().length ? [loadFiles()] : []),
          formDiagrams.recheck(),
        ]);
        return false;
      }
      const answer = await jsonOf(started);
      const run = answer?.run;
      if (!run) throw new Error("the answer names no run");
      removedEmoji(answer);
      dropKept(stepKey);
      follow(run);
      return true;
    } catch {
      fail("The connection was interrupted. Check Analyses before starting again.");
      return false;
    }
  };

  // ------------------------------------------------------------------------
  // A paused run's questions: one adaptive list, saved as the submitter answers
  // (ADR 0078). The service decides what the list holds and in what order.
  // This page draws each row once, by its key, keeps it in place while the
  // list around it changes, and sends what is left to save. The service
  // answers every save with the list again, and the page reconciles by key.
  // Every label and option is untrusted and lands as text.
  // ------------------------------------------------------------------------
  let pausedRun = null;
  // Whether a start or an amendment ended the pause of `pausedRun`.
  let pauseEnded = false;
  const startPause = (run) => {
    pausedRun = run;
    pauseEnded = false;
  };
  // The revision this page last read. Every save and the start send it, so a
  // page left open on an earlier revision cannot write over a later one.
  let revision = 0;
  // The list as the service last served it.
  let view = null;
  // Every row the page has drawn, by its key as a string: the question, its
  // node, its editor, and the answer the service last acknowledged for it.
  const rows = new Map();
  // What the rows and the boxes do not show of what is left to send, by key
  // string. `skips` holds each question that the submitter skips and that the
  // service did not take yet. `fixes` holds the other half of a correction
  // (`offerCorrection`) where its question has no row. `conflicts` holds the
  // answer, or null, that another tab saved over an answer of this page.
  // `refused` holds what the service refused, as it was sent: the page sends it
  // again after an edit, a retry, a start or a save that lands, because one answer
  // of a request refuses the others. `unkept` holds what the service took and does
  // not hold: a save that lands does not send it again.
  const skips = new Map();
  const fixes = new Map();
  const conflicts = new Map();
  const refused = new Map();
  const unkept = new Map();
  // How long the page waits after a keystroke before it saves. A chosen
  // option is saved at once. 400 ms is the initial target #1632 sets; no
  // measurement of typing chose it.
  const AUTOSAVE_DELAY = 400;
  // `rowKey` is question_list.js's, shared with the report page.
  const say = (node, text) => {
    if (node) node.textContent = text;
  };
  // The input for one early question, built by answerEditor. `prefill` is an
  // earlier answer, or null. A job waiting at its pause takes "I don't know"
  // over a known answer, so every input offers it.
  const inputFor = (q, prefill, changed) =>
    answerEditor(q, { choices: q.choices, prefill, reopen: true, changed });
  // Whether `node` holds the focused element. A stand-in document has no
  // focus, and a row then counts as not focused.
  const focused = (node) => {
    const active = document.activeElement;
    return Boolean(active && typeof node.contains === "function" && node.contains(active));
  };
  // The key of each answer that was left to send at the last list of the service
  // (`reconcile`).
  let waiting = new Set();
  // An element that holds its box's shared answer waits on the box's share.
  const dirty = (row) => waiting.has(rowKey(row))
    || Boolean(row.inherited && waiting.has(shareKey(row.q.key)));
  // A row the page must not rebuild: the submitter is editing it, or the service
  // does not hold what it shows.
  const busy = (row) => dirty(row) || focused(row.node);

  // The parts of the question area. The intro is redrawn from each payload,
  // what the description says and the tail once for each run, and the list
  // is reconciled by key.
  const intro = document.createElement("div");
  intro.className = "list-intro";
  const tail = document.createElement("div");
  tail.className = "list-tail";
  // What the description says, drawn once for each run (drawDetected).
  const detectedBox = document.createElement("div");
  detectedBox.className = "detected-facts";
  // The copied Controls and their match, redrawn from each payload.
  const controlsBox = document.createElement("div");
  controlsBox.className = "control-offer";
  controlsBox.id = "control-offer";
  // An action that can end the pause runs here. The Controls of the pause
  // take no input until it answers, so no change goes to a run that ended.
  const holdControls = async (action) => {
    controlsBox.inert = true;
    try { await action(); }
    finally { controlsBox.inert = false; }
  };
  // Says that the Control choices are saving, below the offer.
  const scopeStatus = document.createElement("p");
  scopeStatus.className = "hint";
  scopeStatus.id = "scope-status";
  scopeStatus.setAttribute("role", "status");
  scopeStatus.hidden = true;
  // The answers this run carried from an earlier one and could not take,
  // redrawn from each payload (drawCarried).
  const carried = document.createElement("div");
  carried.className = "carried";
  let framed = false;
  const frame = () => {
    if (framed) return;
    questions.replaceChildren(detectedBox, controlsBox, scopeStatus, intro, list, carried, tail);
    framed = true;
  };

  // Which analysis an answer serves: a capability decides what a framework
  // covers, and every other fact is read by the analysis itself.
  const serves = (q) => {
    const names = q.frameworks || [];
    if (!names.length) return null;
    const which = `the ${names.map(frameworkName).join(" and ")} ${names.length > 1 ? "analyses" : "analysis"}`;
    if ((q.gates || []).length) return `Decides whether ${which} runs`;
    return q.kind === "capability" ? `Decides what ${which} covers` : `Used by ${which}`;
  };
  // What each answer to a yes/no question proves about the others, from the
  // service's own figures (QuestionSet.effects). "May remove" and "lists",
  // never "resolves": no finding exists yet. Neither answer is favoured.
  const effectOf = (q) => {
    const rank = q.rank;
    if (!rank || !rank.answers) return null;
    const parts = [];
    for (const [answer, effect] of Object.entries(rank.answers)) {
      const said = [];
      if (effect.settles) said.push(`may remove ${counted(effect.settles, "follow-up question", "follow-up questions")}`);
      if (effect.unlocks) said.push(`lists ${effect.unlocks} more`);
      if (said.length) parts.push(`“${answer}” ${said.join(" and ")}`);
    }
    return parts.length ? parts.join("; ") : null;
  };
  // The lines under a question's "?": why it is asked, what it serves, what
  // each answer does, and the submitter's own words about the element.
  const contextOf = (q) => {
    const parts = [];
    if ((q.reasons || []).length) parts.push(`Why: ${q.reasons[0]}`);
    const use = serves(q);
    if (use) parts.push(use);
    const effect = effectOf(q);
    if (effect) parts.push(effect);
    // A link question holds no excerpts.
    for (const excerpt of q.excerpts || []) {
      parts.push(`Your description of this element, for reference: “${excerpt}”`);
    }
    return parts;
  };

  // ---- Saving -------------------------------------------------------------
  // One request at a time, for this run. Each request holds what is left to send
  // when it goes out (`left`), and the next one follows until nothing is left.
  let saveTimer = null;
  let saving = false;
  let again = false;
  // What the last request held, where its response was lost.
  let lostRequest = "";
  // The entries of a request with a lost response, until the page reads the
  // answers again and knows whether they landed. Null with none.
  let unread = null;
  // A save that landed, or one in flight, says nothing; the other states do.
  // The save line says something only on an error: a failed save, or an
  // answer that changed elsewhere. `state` is always on the line's data.
  const setStatus = (state, text) => {
    const words = {
      failed: "Not saved",
      conflict: "Not saved: an answer changed elsewhere",
    };
    const word = words[state] || "";
    say(saveStatus, word && text ? `${word}: ${text}` : word);
    if (saveStatus) saveStatus.dataset.state = state;
    // "Save now" shows after a failed save, so it can be retried by hand.
    saveButton.hidden = state !== "failed";
  };
  // Every entry that is left to send (`questionList.left`), with the skips and
  // the corrections. "Saved" says that there is none. `shares` is what the service
  // holds.
  const left = (shares = sharesOf(view || {})) => {
    const found = listLeft(rows.values(), shares);
    for (const [key, { q, answer }] of fixes) found.push({ key, kind: "fact", q, answer });
    for (const [key, skip] of skips) {
      const entry = found.find((each) => each.key === key);
      if (entry) entry.skip = skip;
      else found.push({ key, ...skip, answer: null, skip });
    }
    return found;
  };
  const sentAs = ({ answer, partsBack, skip }) => JSON.stringify([answer, partsBack || null, Boolean(skip)]);
  const isRefused = (entry) => [refused, unkept].some((kept) => kept.get(entry.key) === sentAs(entry));
  const retryRefused = () => {
    refused.clear();
    unkept.clear();
  };
  // The entries of `entries` that a request can send now.
  const ready = (entries = left()) =>
    entries.filter((entry) => !isRefused(entry) && !inConflict(entry));
  // Whether an entry waits for the submitter to settle a conflict. A shared answer
  // waits with each element that it covers, or that the service holds it for.
  const inConflict = ({ key, kind, answer }) => {
    if (kind !== "share") return conflicts.has(key);
    const held = sharesOf(view).shown.get(key);
    return [...sharesByKey(held ? [answer, held] : [answer]).keys()].some((each) => conflicts.has(each));
  };
  // The status that the answers of the page warrant.
  const showState = () => {
    const entries = left();
    if (conflicts.size) setStatus("conflict");
    else if (unread || entries.some(isRefused)) setStatus("failed");
    else setStatus(entries.length ? "unsaved" : "saved");
  };
  const scheduleSave = (delay) => {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => flush(), delay);
  };
  const stopTimer = () => {
    clearTimeout(saveTimer);
    saveTimer = null;
  };
  // The listed early questions this page shows: every row drawn from the
  // list the service serves now. The service records only these as shown,
  // and takes a skip only of one of them (ADR 0078). A link row is not one.
  const presented = () =>
    [...rows.values()]
      .filter((row) => row.kind === "fact" && row.listed)
      .map((row) => row.q.key);
  // Send what is left. While a request is in flight, the promise returned
  // settles once the requests after it are sent too, so a caller that awaits it
  // sees every edit made before the call answered.
  let inFlight = Promise.resolve();
  const flush = () => {
    stopTimer();
    if (saving) again = true;
    else inFlight = send();
    return inFlight;
  };
  const send = async () => {
    saving = true;
    try {
      do again = false;
      // A person still types where a timer runs, and its end sends the rest.
      while (await sendNext() && (again || !saveTimer));
    } finally {
      saving = false;
    }
  };
  // The service took an entry: a skip and a correction that it held wait no more.
  const dropTaken = (entry) => {
    if (skips.get(entry.key) === entry.skip) skips.delete(entry.key);
    if (fixes.get(entry.key)?.answer === entry.answer) fixes.delete(entry.key);
  };
  // Send the next request. Gives whether another one can follow.
  const sendNext = async () => {
    // A Control save in flight returns the next revision: wait for it. With
    // none, the request goes out at once, as leaving the page needs.
    if (scopeInFlight) await scopeInFlight;
    if (unread && !await resync()) return false;
    const { others } = sharesOf(view || {});
    const entries = left();
    const { sent, body, skip } = nextRequest(ready(entries), others, answersOf(view || {}));
    if (!sent.length) {
      // A later loss of an equal request is the first one of that request.
      lostRequest = "";
      showState();
      return false;
    }
    setStatus("saving");
    sending(rows.values(), entries, sent);
    const sentAt = revision;
    try {
      const response = await fetch("/answer/" + pausedRun, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, save: true, skip, presented: presented(), revision }),
      });
      await recentLogin.refused(response);
      // A refusal can carry a contradiction beside its message, so the page
      // reads the body once here.
      const data = await jsonOf(response);
      if (response.ok && data) {
        const asSent = new Map(sent.map((entry) => [entry.key, sentAs(entry)]));
        for (const entry of sent) dropTaken(entry);
        answerProblem.hidden = !droppedShare;
        lostRequest = "";
        refused.clear();
        reconcile(data);
        // The service took these answers and does not hold them, so the page
        // does not send them without end.
        const lost = left().filter((entry) => asSent.get(entry.key) === sentAs(entry));
        for (const entry of lost) {
          if (entry.partsBack && !entry.answer) showHeld(rows.get(entry.key));
          else unkept.set(entry.key, sentAs(entry));
        }
        if (lost.some((entry) => unkept.has(entry.key))) refuse(NOT_KEPT);
        // A Control states a fact that the submitter left unanswered, so its answer
        // shows again.
        const held = answersOf(view);
        const stated = sent.find(({ key, partsBack }) => partsBack && holdsPart(held.get(key), partsBack));
        if (stated) {
          refuse(`A Control answers “${stated.q.label}”, so its answer shows again.`
            + " Untick the Control, or choose another answer.");
        }
        showState();
        return true;
      }
      if (response.ok) return await readBack(sent);
      if (response.status === 409) {
        // Another tab saved first. Read the answers again, keep every edit that
        // does not contradict them, and show the ones that do. Where the answers
        // are no newer than the request, the same request gets the same refusal,
        // so it waits for the submitter as each refused one does.
        if (!await resync()) return false;
        if (revision !== sentAt) return true;
      }
      notSent(rows.values());
      for (const entry of sent) {
        refused.set(entry.key, sentAs(entry));
        // The submitter can correct a row that its skip hid.
        if (entry.skip && rows.has(entry.key)) rows.get(entry.key).node.hidden = false;
      }
      const problem = refusalMessage(data) ?? "The service did not save these answers. Retry.";
      refuse(problem);
      setStatus("failed", problem);
      if (data?.contradiction) offerCorrection(data.contradiction);
      return again;
    } catch {
      return await readBack(sent);
    }
  };
  // The response was lost, or has no readable body, and the save may have landed.
  // Read the answers back before anything is sent again. What is lost twice waits
  // for the submitter.
  const readBack = async (sent) => {
    const words = "The connection was interrupted. Retry to save again.";
    setStatus("failed", words);
    const request = JSON.stringify(sent.map((entry) => [entry.key, sentAs(entry)]));
    const twice = request === lostRequest;
    lostRequest = request;
    unread = sent;
    if (!await resync()) return false;
    if (!twice) return true;
    const asSent = new Map(sent.map((entry) => [entry.key, sentAs(entry)]));
    // An answer in conflict waits for the submitter already.
    const lost = left().filter((entry) => asSent.get(entry.key) === sentAs(entry) && !inConflict(entry));
    for (const entry of lost) refused.set(entry.key, sentAs(entry));
    if (lost.length) setStatus("failed", words);
    return again;
  };
  // The shares that the service holds: the one that each box shows, by its
  // `shareKey`, and the others.
  const sharesOf = (data) => ({
    shown: boxShares(data.answered_shares || []), others: otherShares(data.answered_shares || []),
  });
  // What the service holds for each answered question, by key string.
  const answersOf = (data) => {
    const held = new Map();
    for (const a of data.answered_early || []) held.set(questionKey(a.key), a.answer);
    for (const a of data.answered_links || []) {
      held.set(questionKey(a.key), { principal: a.principal, element: a.answer.element });
    }
    return held;
  };
  // The entries of `sent` that the questions `data` hold.
  const landed = (sent, data) => {
    const held = answersOf(data);
    const { shown } = sharesOf(data);
    const listed = new Set([...data.early_questions, ...data.link_questions].map((q) => questionKey(q.key)));
    return sent.filter(({ key, kind, answer, partsBack, skip }) => {
      if (skip && listed.has(key)) return false;
      if (partsBack && holdsPart(held.get(key), partsBack)) return false;
      if (!answer) return true;
      if (kind !== "share") return holdsAnswer(held.get(key) || null, answer);
      return coveredCount([answer]) ? sameShare(shown.get(key), answer) : !shown.has(key);
    });
  };
  // `view` as the entries `taken`, which landed with a lost response, left it, and
  // the key of each answer that they `changed`. Each share of the page is the one that
  // `latest` holds.
  const viewAfter = (taken, latest) => {
    const held = answersOf(view);
    const [before, now] = [sharesOf(view), sharesOf(latest)];
    const shown = new Map(before.shown);
    const shares = taken.filter(({ kind }) => kind === "share");
    const changed = new Set(taken.map(({ key }) => key));
    // The service takes the parts back before it reads the answers of the request.
    for (const { key, partsBack } of taken) if (partsBack) held.set(key, withoutPart(held.get(key) || null, partsBack));
    for (const { key, answer } of shares) {
      const [old, covered] = [shown.get(key), sharesByKey([answer])];
      for (const each of sharesByKey(old ? [answer, old] : [answer]).keys()) {
        changed.add(each);
        const was = held.get(each) || null;
        const own = old && was && sharesByKey([old]).has(each) ? withoutShare(was, old) : was;
        held.set(each, covered.has(each) ? { ...answeredOver(own, answer.answer), key: JSON.parse(each) } : own);
      }
      if (now.shown.has(key)) shown.set(key, now.shown.get(key));
      else shown.delete(key);
    }
    for (const { key, kind, answer } of taken) {
      if (kind !== "share" && answer) held.set(key, answeredOver(held.get(key) || null, answer));
    }
    return { held, changed, shares: { shown, others: before.others.filter((share) => !changed.has(shareKey(share.answer.key))) } };
  };
  // Read the answers again, after a stale save or a lost response. The page first
  // follows a request that landed with a lost response, as it follows a response, so
  // an edit made after it went out stays. Another tab made each other change
  // (`findConflicts`). What is still left is sent again. Gives whether the page read
  // the answers.
  const resync = async () => {
    let payload;
    try {
      const response = await fetch("/workspace/runs/" + encodeURIComponent(pausedRun));
      payload = await jsonOf(response);
      if (!response.ok || !payload) throw new Error();
    } catch {
      setStatus("failed", "Could not read the saved answers. Retry.");
      return false;
    }
    if (payload.questions?.run !== pausedRun) {
      // The run no longer waits: its answers started a run, it stopped, or an
      // amendment took its place. The snapshot then gives the questions of the
      // amended job, and this page saves to the earlier one.
      refuse(NO_LONGER_WAITS);
      setStatus("failed");
      startButton.disabled = true;
      return false;
    }
    const latest = payload.questions;
    const sent = unread || [];
    const taken = landed(sent, latest);
    unread = null;
    for (const entry of taken) dropTaken(entry);
    const was = viewAfter(taken, latest);
    // Another tab can make one of the changes of a request that did not land.
    for (const entry of sent) if (!taken.includes(entry)) was.changed.delete(entry.key);
    notSent(rows.values(), was.changed);
    for (const [key, row] of rows) followAnswer(row, was.held.get(key) || null);
    followShares(was.shares);
    findConflicts(was, latest);
    reconcile(latest);
    showState();
    return true;
  };
  // Whether the page says that it dropped a shared answer. The message stays until
  // the next edit, also where another answer is saved after it.
  let droppedShare = false;
  const sayDropped = () => {
    refuse("A shared answer changed in another tab or window. The page shows the saved one.");
    droppedShare = true;
  };
  // Read the answers again after a request that changes the run and no answer, where
  // its response was lost or the page was behind. Without this, each later request
  // names a revision that the service refuses.
  const readAgain = async (response) => {
    if (response && response.ok === false && response.status !== 409) return false;
    unread ??= [];
    return await resync();
  };
  // An answer of this page over one that another tab changed is a conflict for the
  // submitter to settle. `before` is what the service held for this page
  // (`viewAfter`).
  const findConflicts = (before, latest) => {
    const [was, now] = [before.held, answersOf(latest)];
    const [shared, sharedNow] = [before.shares.shown, sharesOf(latest).shown];
    const answered = (answer) => Boolean(answer) && !onlyNote(answer);
    // "Cover every element" leaves an own answer alone (ADR 0113), also one that the
    // page did not show.
    const sharedElsewhere = sharesByKey(latest.answered_shares || []);
    for (const [key, row] of rows) {
      if (row.coveredByAll && row.inherited && !sharedElsewhere.has(key)
        && !answered(was.get(key)) && answered(now.get(key))) untick(row);
    }
    // The submitter skipped a question that another tab answered since. Its parts can
    // complete the question, and the service refuses a skip of an answered one.
    for (const key of [...skips.keys()]) {
      if (sameAnswer(was.get(key) || null, now.get(key) || null)) continue;
      skips.delete(key);
      if (rows.has(key)) rows.get(key).node.hidden = false;
    }
    const entries = left(before.shares);
    // Each element that the submitter gave an own answer to, which leaves its share.
    const ownRows = new Set(entries.filter(({ kind, after }) => kind === "fact" && !after).map(({ key }) => key));
    for (const { key, kind, answer } of entries) {
      if (kind === "share") {
        const [old, after] = [shared.get(key) || null, sharedNow.get(key) || null];
        const saved = coveredCount([answer]) ? sameShare(after, answer) : !after;
        if (saved) continue;
        // The elements whose answer from another tab this shared answer replaces.
        const over = [...sharesByKey([answer]).keys()].filter((each) =>
          replaced(was.get(each), now.get(each), answeredOver(now.get(each), answer.answer)));
        if (sameShare(old, after) && over.every((each) => rows.get(each)?.inherited)) {
          for (const each of over) setConflict(each, now.get(each));
          continue;
        }
        // A shared answer changed in another tab: the page shows the saved
        // one, and says so, rather than overwrite it. An own answer that takes its
        // element out of the share is no change of the shared answer.
        dropShare(key);
        const sameAnswerLeft = old && coveredCount([answer]) && sameShare(answer, withoutElements(old, ownRows));
        if (!sameAnswerLeft) sayDropped();
        continue;
      }
      const [old, after] = [was.get(key) || null, now.get(key) || null];
      const row = rows.get(key);
      if (!row) {
        // The answer that this half of a correction corrects changed.
        if (!sameAnswer(old, after)) fixes.delete(key);
      } else if (clash(said(row, old), old, after)) {
        // With no shared answer of the page over it, the row holds an own answer.
        if (!row.inherited || !row.box.sharedAnswer()) leaveShare(row);
        setConflict(key, after);
      }
    }
  };
  // `reconcile` draws the conflict, in place of an earlier one of the row.
  const setConflict = (key, theirs) => {
    clearConflict(rows.get(key));
    conflicts.set(key, theirs);
  };
  // Leaving the page with an answer that is not saved sends it, and the browser
  // asks the submitter to confirm.
  window.addEventListener("beforeunload", (event) => {
    if (!saving && !unread && !left().length) return;
    flush();
    event.preventDefault();
    event.returnValue = "";
  });
  // The service refused an answer that would leave a part present under an
  // absent ancestor (a contradiction it names). The page offers to answer
  // the other question the same way in one save: "no" to the part under a
  // "no", or "yes" to the ancestor over a "yes". The service decides again.
  const offerCorrection = ({ part, ancestor }) => {
    const [partKey, ancestorKey] = [questionKey(part), questionKey(ancestor)];
    const own = left().find((entry) =>
      [partKey, ancestorKey].includes(entry.key) && entry.answer && isRefused(entry));
    if (!own) return;
    const mine = own.key;
    const otherKey = mine === partKey ? ancestorKey : partKey;
    const other = questionOf(otherKey);
    // The sources state the other side: nothing on the page answers it.
    if (!other) return;
    const value = own.answer.value;
    const fix = button(`Answer “${other.label}” “${value}” too, in one save`, () => {
      fix.remove();
      retryRefused();
      const row = rows.get(otherKey);
      if (row?.compact) drawOpen(row, row.saved);
      // The correction changes the value alone, so the note stays.
      const now = row ? row.read() : answersOf(view).get(otherKey);
      const answer = withDetail({ key: other.key, value }, now?.detail);
      if (row) row.show(answer);
      else fixes.set(otherKey, { q: other, answer });
      flush();
    }, "quiet");
    answerProblem.append(" ", fix);
  };
  // A question the payload names, by key string: listed, waiting on its
  // parent, answered, or set aside. Null where the payload names none.
  const questionOf = (key) =>
    [
      ...(view.early_questions || []),
      ...(view.early_blocked || []),
      ...(view.answered_early || []),
      ...(view.skipped_early || []),
      ...(view.early_held_back || []),
      ...(view.early_below_floor || []),
    ].find((q) => questionKey(q.key) === key) || null;
  // "Save now": what is left, and every refused answer again.
  saveButton.addEventListener("click", async () => {
    retryRefused();
    // With nothing left, the page did not read the answers after its last request.
    if (ready().length || await resync() && ready().length) flush();
  });

  // ---- Edits --------------------------------------------------------------
  // The submitter changed `changed` rows, or a shared answer alone.
  const onEdit = (changed, event) => {
    droppedShare = false;
    for (const row of changed) {
      // A new shared answer does not choose between the two answers of an element, and
      // neither does a person who leaves the row, such as for one of the two buttons.
      // "Undo" does not choose either: it brings back an older answer.
      const theirs = conflicts.get(rowKey(row));
      const unsettled = event?.type === "undo" ? !sameAnswer(theirs, row.read())
        : event?.type === "focusout" || (row.inherited && replaced(null, theirs, row.read()));
      if (row.conflict && !unsettled) {
        clearConflict(row);
      }
      // An answer takes the place of a skip that waits.
      if (!row.node.hidden) skips.delete(rowKey(row));
    }
    if (saving) setStatus("saving");
    else showState();
    if (ready().length) scheduleSave(event && event.type === "input" ? AUTOSAVE_DELAY : 0);
    updateQuestionActions();
  };
  // Skip one listed question for now, with any part answer it holds. A skip
  // is not an answer: the fact stays open, and "Answer it" opens it again.
  const skipRow = (row) => {
    if (row.conflict) {
      refuse("Choose “Keep mine” or “Take theirs” first. Then skip the question.");
      return;
    }
    const answer = row.read();
    const partial = answer && (onlyNote(answer) || (row.q.form === "facets" && row.open && row.open()));
    if (!partial) {
      untick(row);
      // A question that the submitter left unanswered stays so.
      if (answer) row.show(row.saved);
    } else {
      // The parts that it shows are its own: a new shared answer does not complete
      // a question that waits for its skip.
      leaveShare(row);
    }
    skips.set(rowKey(row), { q: row.q, kind: row.kind });
    row.node.hidden = true;
    scheduleSave(0);
    setStatus("unsaved");
  };
  // A row's "Skip for now". The service takes a skip only of a question the
  // list holds, so a row the list no longer holds, such as one just answered
  // or one opened from a box, shows none (`reconcile` keeps this current).
  const skipControl = (row) => {
    const skip = button("Skip for now", () => skipRow(row), "quiet skip");
    skip.hidden = !row.listed;
    row.skipButton = skip;
    return skip;
  };
  const clearConflict = (row) => {
    delete row.conflict;
    conflicts.delete(rowKey(row));
    if (row.conflictNode) {
      row.conflictNode.remove();
      row.conflictNode = null;
    }
  };
  // The submitter settles a conflict: keep this page's answer, or take the one
  // saved elsewhere. Neither happens in silence.
  const showConflict = (row) => {
    if (row.conflictNode) row.conflictNode.remove();
    const note = document.createElement("div");
    note.className = "conflict";
    const theirs = conflicts.get(rowKey(row));
    const text = document.createElement("span");
    text.textContent = theirs
      ? `Changed elsewhere to “${theirs.element ? linkAnswerText(theirs) : answerText(theirs)}”. `
      : "Removed elsewhere. ";
    const keep = button("Keep mine", () => {
      clearConflict(row);
      scheduleSave(0);
    }, "quiet");
    const take = button("Take theirs", () => {
      clearConflict(row);
      showHeld(row);
      scheduleSave(0);
    }, "quiet");
    note.append(text, keep, " ", take);
    row.node.append(note);
    row.conflictNode = note;
    row.conflict = true;
  };

  // ---- Rows and boxes ------------------------------------------------------
  // Drawn by questionList, as every page that asks open facts draws them. A
  // job waiting at its pause takes "I don't know" over a known answer, so
  // every input offers it. Each row offers "Skip for now".
  const {
    place, removeRow: unplace, drawOpen, drawSaved, drawAlone, untick, leaveShare, followShares, followAnswer, dropShare, showHeld, said, sending, notSent, left: listLeft,
  } = questionList({
    list,
    onEdit,
    inputFor,
    contextOf,
    extras: (row) => [skipControl(row)],
    // Each element's hue, from the payload the page drew last.
    hueOf: (id) => (view && Object.hasOwn(view.element_hues, id) ? view.element_hues[id] : undefined),
  });
  const removeRow = (row) => {
    rows.delete(rowKey(row));
    unplace(row);
  };

  // ---- Reconcile ----------------------------------------------------------
  // The list the service serves now, drawn over the rows the page holds. Each
  // part of an answer that the submitter did not change follows the service, and
  // a row that they edit, or that is not saved, stays open. Rows are matched by key and
  // never moved: a new row is inserted where the service's order puts it.
  let pass = 0;
  let updateQuestionActions = () => {};
  // True while an answer action runs (`answerAction`). The skip and start
  // buttons stay disabled until it ends.
  let answerBusy = false;
  // How many new rows wait above a focused editor (`reconcile`).
  let queued = 0;
  const reconcile = (data) => {
    const before = view;
    view = data;
    revision = data.revision;
    pass += 1;
    const held = answersOf(data);
    for (const [key, row] of rows) followAnswer(row, held.get(key) || null);
    const shares = sharesOf(data);
    if (followShares(shares)) sayDropped();
    const listed = [
      ...data.link_questions.map((q) => ({
        q: { ...q, group: "links", group_heading: LINK_GROUP_HEADING },
        kind: "link",
      })),
      ...data.early_questions.map((q) => ({ q, kind: "fact" })),
    ];
    // The service took an answer to a question that the submitter then skipped, so
    // no skip of it is left.
    const listedNow = new Set(listed.map(rowKey));
    for (const key of [...skips.keys()]) if (!listedNow.has(key)) skips.delete(key);
    waiting = new Set(left().map((entry) => entry.key));
    // A conflict ends where the page no longer has another answer to send.
    for (const key of [...conflicts.keys()]) {
      const row = rows.get(key);
      if (!row) conflicts.delete(key);
      else if (!dirty(row)) clearConflict(row);
    }
    // `drawBoxes` draws the line of a row beside the list again, or the list draws the
    // question, unless the submitter still edits the row.
    for (const [key, row] of [...rows]) if (row.lazyBox && !busy(row)) rows.delete(key);
    // A new row the service ranks above the editor the submitter is typing
    // in waits until the focus leaves that editor, so the editor does not
    // move. A new row below it is drawn at once.
    const anchor = [...rows.values()].find((row) => row.listed && focused(row.node));
    let above = Boolean(anchor) && listed.some((each) => rowKey(each) === rowKey(anchor));
    queued = 0;
    let prev = null;
    for (const { q, kind } of listed) {
      const key = rowKey({ q, kind });
      if (anchor && key === rowKey(anchor)) above = false;
      let row = rows.get(key);
      if (!row && above) {
        queued += 1;
        continue;
      }
      if (!row) {
        row = { q, kind, node: document.createElement("p"), saved: null, seen: 0, listed: true };
        row.node.className = "question";
        row.node.dataset.key = key;
        rows.set(key, row);
        place(row, prev);
        drawOpen(row, held.get(key) || null);
      } else {
        row.q = q;
        row.listed = true;
        // A row whose skip waits stays hidden, unless the submitter must settle a
        // conflict in it.
        row.node.hidden = skips.has(key) && !conflicts.has(key);
        if (row.skipButton) row.skipButton.hidden = false;
        // A row answered in part comes back listed: its editor stays open.
        if (row.compact && !busy(row)) drawOpen(row, held.get(key) || null);
      }
      row.seen = pass;
      prev = row;
    }
    for (const [key, row] of [...rows]) {
      if (row.seen === pass) continue;
      row.listed = false;
      if (row.skipButton) row.skipButton.hidden = true;
      // The answer goes with the next save; the service then says what became
      // of the question.
      if (row.node.hidden && !dirty(row)) {
        // The submitter skipped it: "Skipped for now" lists it, with the part
        // that the service holds.
        removeRow(row);
        continue;
      }
      if (busy(row)) continue;
      if (held.has(key)) {
        // Answered: compact, in place, still editable.
        const answer = held.get(key);
        drawSaved(row, answer);
        continue;
      }
      removeRow(row);
    }
    for (const [key, row] of rows) if (conflicts.has(key) && !row.conflict) showConflict(row);
    // The rows and the boxes that this list drew take the held shares too.
    followShares(shares);
    openFirstBatch();
    drawIntro(data);
    drawCarried(data);
    drawDetected(data);
    drawOffer(data);
    drawTail(data);
    drawBoxes(data);
    announce(before, data);
    updateQuestionActions();
    if (typeof workspace !== "undefined") workspace.grouped(data);
  };
  // What changed in the list since the last payload, in one short line the
  // page announces: questions no longer needed, and questions added.
  // The last change the note told; a redraw of the same list keeps it.
  let noted = [];
  const announce = (before, data) => {
    if (!before) return;
    if (before !== data) {
      const was = new Set(before.early_questions.map((q) => questionKey(q.key)));
      const now = new Set(data.early_questions.map((q) => questionKey(q.key)));
      const moot = (data.early_unnecessary || []).filter((q) => was.has(questionKey(q.key))).length;
      const added = [...now].filter((key) => !was.has(key)).length;
      noted = [];
      if (moot) noted.push(`${counted(moot, "question is", "questions are")} no longer needed`);
      if (added) noted.push(`${counted(added, "relevant question", "relevant questions")} added`);
    }
    const parts = queued
      ? [...noted, `${counted(queued, "of them shows", "of them show")} when you leave the answer you are typing`]
      : noted;
    say(changesNote, parts.join(". ") + (parts.length ? "." : ""));
  };
  // The focus left an editor: draw the rows that waited above it.
  list.addEventListener("focusout", () => {
    if (!queued) return;
    setTimeout(() => {
      // The answer of a request in flight draws the list too.
      if (view && !saving && ![...rows.values()].some((row) => focused(row.node))) reconcile(view);
    }, 0);
  });
  // The intro: what will not run, why the list ends, and what stays open.
  // Redrawn from each payload.
  const drawIntro = (data) => {
    intro.replaceChildren();
    const asksMore = data.early_stop == null;
    // Each selected analysis whose precondition does not hold yet
    // (QuestionSet.gates): it will not run as the model reads now.
    const gates = Object.entries(data.framework_gates || {}).filter(([, state]) => state !== "satisfied");
    for (const [name, state] of gates) {
      const note = document.createElement("p");
      note.className = "hint gate-note";
      note.textContent = FORM_WORDS.gate_notes[state].replace("{name}", frameworkName(name));
      intro.append(note);
    }
    if (!asksMore) {
      const introLine = document.createElement("p");
      introLine.className = "hint";
      // The service's own reason decides the sentence (QuestionSet.empty_list_reason).
      // No reason says every fact is settled, so the page lists what stays open.
      const heldBack = counted((data.early_held_back || []).length, "more question is", "more questions are");
      introLine.textContent = data.asks === false
        ? "This analysis asks no questions. Untick or resolve a Control, then choose Start the analysis."
        : FORM_WORDS.empty_list[data.early_stop].replace("{held_back}", heldBack)
          + " You can still change an answer below. Nothing runs until you choose Start the analysis.";
      intro.append(introLine);
    }
    // What the pause leaves open (PauseSummary): never "everything is settled".
    const summary = data.early_summary;
    // What the list asks now, and what an answer can still add. An answer can
    // raise either count, so the line names no total (PauseSummary).
    if (summary && asksMore && summary.recommended) {
      const now = document.createElement("p");
      now.className = "hint list-progress";
      now.textContent = `${counted(summary.recommended, "question is", "questions are")} in the list,`
        + ` with ${counted(summary.recommended_choices, "choice", "choices")} to make.`
        + (summary.blocked
          ? ` ${counted(summary.blocked, "more question waits", "more questions wait")} on an answer`
            + " in the list, so your answers can add questions."
          : "");
      intro.append(now);
    }
    if (summary) {
      const open = [];
      const count = (n, one, many, text) => { if (n) open.push(`${counted(n, one, many)} ${text}`); };
      count(summary.skipped, "question", "questions", "skipped for now");
      count(summary.partial, "question", "questions", "answered in part");
      count(summary.unknown, "answer", "answers", "of “I don't know”");
      count(summary.held_back, "question", "questions", "held back by the question limit");
      count(summary.below_floor, "question", "questions", "ranked below the threshold for the list");
      for (const [name, bands] of Object.entries(summary.applicability || {})) {
        for (const band of bands) {
          const unknown = band.states.unknown || 0;
          if (!unknown) continue;
          const total = Object.values(band.states).reduce((sum, n) => sum + n, 0);
          const where = band.band ? `${name}, ${band.band}` : name;
          open.push(`${where}: whether ${unknown} of ${counted(total, "unit applies", "units apply")} is still unknown`
            + (band.unaskable ? `, and no open question can settle ${band.unaskable} of them` : ""));
        }
      }
      if (!asksMore && open.length) {
        const lead = document.createElement("p");
        lead.className = "hint";
        lead.textContent = "Still open:";
        const items = document.createElement("ul");
        items.className = "still-open";
        for (const line of open) {
          const item = document.createElement("li");
          item.textContent = line;
          items.append(item);
        }
        intro.append(lead, items);
      }
    }
  };
  // ---- First batch -------------------------------------------------------
  // A new pause opens its boxes in the list's order until the open boxes hold
  // FIRST_BATCH choices, once, and leaves the rest closed with their counts.
  // A prototype (#2029 package 8): owner testing (#1286) decides the size. It
  // hides no row, so a skip, "no to the rest" and the questions recorded as
  // shown read every row of the list.
  const FIRST_BATCH = 3;
  let batchOpened = false;
  const openFirstBatch = () => {
    if (batchOpened) return;
    const opened = new Set();
    let choices = 0;
    for (const node of list.children) {
      if (choices >= FIRST_BATCH) break;
      const held = [...rows.values()].filter((row) => row.box && row.box.node === node);
      if (!held.length) continue;
      node.open = true;
      opened.add(node);
      choices += held.reduce((sum, row) => sum + ((row.q.facets || []).length || 1), 0);
    }
    batchOpened = opened.size > 0;
  };

  // ---- Carried answers ----------------------------------------------------
  // Answers this run carried from an earlier one and could not take
  // (AnswerState.carried, ADRs 0072 and 0079). An answer about an element this
  // model does not have can follow the element to its new name, where the
  // submitter says which element it is now (ADR 0116). Nothing is matched by a
  // similar name.
  const plainList = (lines) => {
    const items = document.createElement("ul");
    for (const line of lines) {
      const item = document.createElement("li");
      item.textContent = line;
      items.append(item);
    }
    return items;
  };
  const hint = (text) => {
    const line = document.createElement("p");
    line.className = "hint";
    line.textContent = text;
    return line;
  };
  // Save every rename the run holds after this change, and nothing else.
  const saveRenames = (renames) => answerAction(async () => {
    await flush();
    if (left().length) {
      refuse(UNSAVED_ANSWERS);
      return;
    }
    const response = await fetch("/answer/" + pausedRun, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        links: [], facts: [], save: true, skip: [], presented: presented(), revision, renames,
      }),
    }).catch(() => null);
    const data = response?.ok ? await jsonOf(response) : null;
    if (!data) {
      if (response) await recentLogin.refused(response);
      const lost = !response || response.ok;
      if (!lost) refuse(await messageOf(response, "The service did not keep this change."));
      if (await readAgain(response) && lost) {
        refuse("The connection was interrupted. The page shows what the service kept.");
      }
      return;
    }
    answerProblem.hidden = true;
    if (data.early_questions) reconcile(data);
  });
  // Save the resolution of each copied Control after a change at the pause
  // (ADR 0124). The page keeps the newest choices in `wantedScopes` and
  // sends them when the save before answers, with the revision it returned,
  // so no change is dropped. While newer choices wait, an answer does not
  // draw the offer again. A failed save draws the offer from the last
  // answer and drops the choices that wait.
  let wantedScopes = null;
  let savingScopes = false;
  // The Control save in flight, settled when its answer is drawn, so a
  // question save sends the revision that answer returned. Null with none.
  let scopeInFlight = null;
  const unsaved = "Your last Control change was not saved. The list shows the choices the service kept. Make the change again.";
  const sendScopes = async (scopes) => {
    await flush();
    // A refused answer can wait for this change: an own answer can contradict
    // the Control.
    if (ready().length) {
      refuse(UNSAVED_ANSWERS);
      return false;
    }
    let response, data, settle;
    scopeInFlight = new Promise((resolve) => { settle = resolve; });
    try {
      try {
        response = await fetch("/answer/" + pausedRun, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            links: [], facts: [], save: true, skip: [], presented: presented(), revision, control_scopes: scopes,
          }),
        });
        await recentLogin.refused(response);
        data = await jsonOf(response);
      } catch {
        response = null;
      }
      if (!response?.ok || !data) {
        const said = refusalMessage(data);
        refuse(said ? `${unsaved} ${said}` : unsaved);
        // Where the save landed and its response was lost, the service holds it.
        if (!await readAgain(response) || !formControls.holds(view, scopes)) return false;
        data = view;
      }
      answerProblem.hidden = true;
      formControls.accepted(scopes);
      if (data.early_questions) reconcile(data);
      retryRefused();
      if (ready().length) scheduleSave(0);
      return true;
    } finally {
      scopeInFlight = null;
      settle();
    }
  };
  const saveScopes = (scopes) => {
    wantedScopes = scopes;
    if (savingScopes) return;
    savingScopes = true;
    (async () => {
      show(scopeStatus, "Saving your Control choices…");
      let saved = true;
      try {
        while (wantedScopes && saved) {
          const next = wantedScopes;
          wantedScopes = null;
          saved = false;
          // Another action may take the turn first: wait, then try again. A
          // start or an amendment that ended the pause leaves no run to save
          // the change to.
          while (!pauseEnded && !await answerAction(async () => { saved = await sendScopes(next); })) await answerDone;
        }
      } finally {
        wantedScopes = null;
        savingScopes = false;
        scopeStatus.hidden = true;
        if (!saved) drawOffer(view);
      }
    })();
  };
  const drawOffer = (data) => {
    if (wantedScopes) return;
    formControls.drawOffer(controlsBox, data, { save: saveScopes, refuse });
  };
  // Whether the row of the own answer `own` shows no mark of the Control that
  // states `stated`. The row shows one only where the answer holds more facets.
  // The page cannot see which of the same facets the submitter gave.
  const hidesControl = (own, stated) => Boolean(own) && !(own.facets && stated.facets
    && Object.keys(own.facets).length > Object.keys(stated.facets).length);
  // Whether a dropped answer waits for the submitter to choose an element, by its
  // reason (CarriedReason).
  const waitsForElement = {
    "missing-element": true,
    "not-taken": false,
    "control-states": false,
  };
  const drawCarried = (data) => {
    const dropped = data.carried_dropped || [];
    const renames = (data.carried_renames || []).map(({ earlier, element }) => ({ earlier, element }));
    carried.replaceChildren();
    // The change review: what this run kept from the earlier analysis, what
    // it did not keep, and what waits for the submitter to choose an element.
    const kept = (data.carried_kept || []).length + (data.carried_kept_links || []).length;
    const waiting = dropped.filter((a) => waitsForElement[a.reason]).length;
    const notKept = dropped.length - waiting + (data.carried_dropped_links || []).length;
    if (kept + waiting + notKept) {
      const parts = [`${counted(kept, "answer is", "answers are")} kept and marked under Your answers`];
      if (notKept) parts.push(`${counted(notKept, "answer is", "answers are")} not kept`);
      if (waiting) parts.push(`${counted(waiting, "answer waits", "answers wait")} for you to choose an element`);
      const review = document.createElement("p");
      review.className = "carried-review";
      review.textContent = `From the earlier analysis: ${parts.join(", ")}.`;
      carried.append(review);
    }
    // The change review counts what the Controls answered (ADR 0125). An own
    // answer with the same value takes the place of that of a Control.
    const own = new Map((data.answered_early || [])
      .filter((a) => a.origin && a.origin.rung !== "control")
      .map((a) => [questionKey(a.key), a.answer]));
    const byControl = new Set((data.control_facts || [])
      .filter((f) => f.state === "written" && !hidesControl(own.get(questionKey(f.answer.key)), f.answer))
      .map((f) => questionKey(f.answer.key))).size;
    if (byControl) {
      const review = document.createElement("p");
      review.className = "carried-review";
      review.textContent = `${counted(byControl, "fact is", "facts are")} answered by a Control`
        + " and marked under Your answers.";
      carried.append(review);
    }
    for (const [index, rename] of (data.carried_renames || []).entries()) {
      const line = document.createElement("p");
      line.className = "hint";
      line.append(
        `Earlier answers about ${rename.earlier} now belong to ${rename.name}. `,
        button("Undo", () => saveRenames(renames.filter((_, other) => other !== index)), "quiet"),
      );
      carried.append(line);
    }
    for (const { earlier, choices } of data.rename_choices || []) {
      const about = dropped.filter((a) => keyRef(a.key).element_id === earlier);
      if (!about.length) continue;
      const box = document.createElement("div");
      box.className = "rename";
      box.append(
        hint(`${counted(about.length, "earlier answer is", "earlier answers are")} about ${earlier},`
          + " which this system model does not have:"),
        plainList(about.map((a) => `${a.label} — ${answerText(a)}`)),
      );
      if (choices.length) {
        const label = document.createElement("label");
        label.textContent = "If it is now another element, choose it: ";
        const pick = document.createElement("select");
        const option = (text, value) => {
          const one = document.createElement("option");
          one.textContent = text;
          one.value = value;
          return one;
        };
        pick.append(option("Not in this system", ""));
        for (const choice of choices) pick.append(option(choice.name, choice.element));
        label.append(pick);
        const keep = button("Keep these answers", () => {
          if (!pick.value) {
            refuse(`Choose the element that ${earlier} is now.`);
            return;
          }
          saveRenames([...renames, { earlier, element: pick.value }]);
        }, "quiet");
        box.append(label, " ", keep);
      }
      carried.append(box);
    }
    const controlled = dropped.filter((a) => a.reason === "control-states");
    if (controlled.length) {
      carried.append(
        hint(`${counted(controlled.length, "earlier answer is", "earlier answers are")} not kept,`
          + " because a Control states the fact:"),
        plainList(controlled.map((a) => `${a.label} — ${answerText(a)}`)),
      );
    }
    const others = [
      ...dropped.filter((a) => a.reason === "not-taken")
        .map((a) => `${a.label} — ${answerText(a)}`),
      ...(data.carried_dropped_links || []).map((a) => `${a.principal} — ${linkAnswerText(a)}`),
    ];
    if (others.length) {
      carried.append(
        hint(`${counted(others.length, "earlier answer is", "earlier answers are")} not kept, because`
          + " this system model states the fact or does not ask it:"),
        plainList(others),
      );
    }
  };

  // What the extraction read from the description (detected_facts), open
  // above the questions: each element with the facts stated about it and the
  // words they came from, so a wrong fact is seen before any answer. Read
  // only: the amendment after the questions corrects one.
  let detectedDrawn = false;
  const drawDetected = (data) => {
    if (detectedDrawn) return;
    detectedDrawn = true;
    const detected = data.detected_facts || [];
    if (!detected.length) return;
    // The noun of each element type, by its ID prefix, in the service's words
    // (ELEMENT_TYPE_NOUNS).
    const TYPE_NOUNS = JSON.parse(document.getElementById("element_type_nouns").textContent);
    const review = document.createElement("details");
    review.className = "detected";
    review.open = true;
    const title = document.createElement("summary");
    title.textContent = `What your description says (${counted(detected.length, "element", "elements")})`;
    review.append(title, hint("These facts were read from your description. Where one is wrong, or"
      + " an element is missing, say so in the box after the questions."));
    for (const element of detected) {
      const line = document.createElement("p");
      const name = document.createElement("b");
      name.textContent = element.name;
      const facts = element.facts.map((fact) => `${fact.label}: ${fact.value}`
        + (fact.inferred ? ` (inferred: ${fact.inferred})` : ""));
      line.append(name, ` (${TYPE_NOUNS[element.type]})`, facts.length ? ` — ${facts.join("; ")}` : "");
      review.append(line);
      for (const citation of element.citations) {
        review.append(hint(`From ${citation.label}: “${citation.excerpt}”`));
      }
    }
    detectedBox.append(review);
  };

  // The tail: the amendment.
  let tailDrawn = false;
  const drawTail = (data) => {
    if (tailDrawn) return;
    tailDrawn = true;
    // An amendment to the description itself: an element missing, or a fact read
    // wrongly. The service reads the description again with it, asks again,
    // and keeps every answer that still fits (ADR 0072).
    const fix = document.createElement("details");
    fix.className = "amend";
    const fixTitle = document.createElement("summary");
    fixTitle.textContent = "Is an element of your system missing, or described wrongly?";
    const fixHint = document.createElement("p");
    fixHint.className = "hint";
    fixHint.textContent = "Write what is true. The service reads your description again"
      + " with it, which takes a few minutes, and asks again. Answers that still fit"
      + " are kept.";
    const fixText = document.createElement("textarea");
    fixText.rows = 3;
    const fixButton = button("Read the description again with this", () => answerAction(() => holdControls(async () => {
      const text = fixText.value.trim();
      if (!text) {
        refuse("Write the amendment first.");
        return;
      }
      await flush();
      if (left().length) {
        refuse("Some answers are not saved yet. Save them, then amend.");
        return;
      }
      const amended = await fetch("/amend/" + pausedRun, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, revision }),
      });
      if (!amended.ok) {
        await recentLogin.refused(amended);
        refuse(await messageOf(amended, "The service could not read the corrected description. Try again."));
        await readAgain(amended);
        return;
      }
      const answer = await jsonOf(amended);
      const run = answer?.run;
      if (run) removedEmoji(answer);
      if (!run) {
        refuse("The connection was interrupted. Reload this analysis to check whether the service reads the description again.");
        return;
      }
      answerProblem.hidden = true;
      asked.hidden = true;
      pauseEnded = true;
      follow(run);
    })), "");
    fix.append(fixTitle, fixHint, fixText, fixButton);
    if (data.asks) tail.append(fix);
  };
  // The boxes beside the list: every earlier answer, every skipped question,
  // and the questions the list leaves out. Each is redrawn from the payload,
  // except a row that the submitter edits.
  // "Answer it" and "Change" build an editor only when pressed.
  const drawBoxes = (data) => {
    const held = answersOf(data);
    const covered = sharesByKey(data.answered_shares || []);
    // The answers the earlier analysis gave, which this run kept (ADR 0079).
    const carriedKeys = new Set([
      ...(data.carried_kept || []).map(questionKey),
      ...(data.carried_kept_links || []).map(questionKey),
    ]);
    // Each fact a Control writes, by its key, with its state (ADR 0125) and
    // the name of the last Control that writes it.
    const controlFacts = new Map((data.controls || [])
      .flatMap((control) => control.facts.map((at) => ({ ...data.control_facts[at], name: control.name })))
      .filter((f) => f.state !== "stated")
      .map((f) => [questionKey(f.answer.key), f]));
    // A question has one editor. One that the list holds, compact or open, or that the
    // submitter edits in another box has no line in this one.
    const elsewhere = (box, key) => {
      const row = rows.get(key);
      return Boolean(row && row.lazyBox !== box);
    };
    const lazyRow = (box, q, kind, before) => {
      const key = rowKey({ q, kind });
      const row = document.createElement("p");
      const label = document.createElement("b");
      label.textContent = kind === "link" ? q.principal : q.label;
      row.append(label);
      const kept = document.createElement("span");
      if (before) {
        kept.textContent = ` — ${kind === "link" ? linkAnswerText(before) : answerText(before)}`;
        // Changing it here makes it this element's own answer (ADR 0114).
        if (covered.has(key)) kept.textContent += " (shared answer)";
        // Changing it here makes it this run's own answer.
        if (carriedKeys.has(key)) kept.textContent += " (from the earlier analysis)";
        // The rung of the answer (fact_origin): a Control's value, or an own
        // answer over it, which shows the Control's value as "was".
        const control = controlFacts.get(key);
        if (q.origin && q.origin.rung === "control") {
          kept.textContent += ` (from Control ${q.origin.name})`;
        } else if (control && control.state === "changed") {
          kept.textContent += ` (was “${answerText(control.answer)}” from Control ${control.name})`;
        } else if (control && !hidesControl(before, control.answer)) {
          // The answer holds a facet that the Control does not state.
          kept.textContent += ` (with an answer from Control ${control.name})`;
        }
      }
      row.append(kept);
      // A fact no question asks is listed, and no editor can change it.
      if (kind === "control") return row;
      const open = button(before ? "Change" : "Answer it", () => {
        open.hidden = true;
        kept.hidden = true;
        const entry = { q, kind, node: row, saved: before || null, listed: false, lazyBox: box, line: row };
        rows.set(key, entry);
        drawAlone(entry, row, before || null);
        if (entry.input && typeof entry.input.focus === "function") entry.input.focus();
      }, "quiet");
      row.append(" ", open);
      return row;
    };
    // Draw each line of a box again, because "Change" starts from the answer that its
    // line shows. The line of a row that the submitter edits stays in its place.
    const redraw = (box, title, entries) => {
      const edited = new Map();
      for (const [key, row] of rows) {
        if (row.lazyBox === box) edited.set(key, row.line);
      }
      const stays = new Set(edited.values());
      for (const line of [...box.children]) if (!stays.has(line)) line.remove();
      const summary = document.createElement("summary");
      insertAfter(box, summary, null);
      let prev = summary;
      for (const { q, kind, before } of entries) {
        const key = rowKey({ q });
        const line = edited.get(key) || lazyRow(box, q, kind, before);
        if (!edited.delete(key)) insertAfter(box, line, prev);
        prev = line;
      }
      // An edited row whose question a save moved to another box counts here too.
      const count = entries.length + edited.size;
      summary.textContent = title(count);
      box.hidden = !count;
    };
    const outside = (box, entries) =>
      entries.filter((entry) => !elsewhere(box, rowKey(entry)));
    // A question answered in part and skipped has its one editor under
    // "Skipped for now", so the page cannot send two answers to one key.
    const setAside = new Set([
      ...(data.skipped_links || []).map((q) => questionKey(q.key)),
      ...(data.skipped_early || []).map((q) => questionKey(q.key)),
    ]);
    const answered = outside(earlierBox, [
      ...(data.answered_links || []).map((a) => ({ q: a, kind: "link", before: { principal: a.principal, element: a.answer.element } })),
      ...(data.answered_early || []).map((a) => ({ q: a, kind: "fact", before: a.answer })),
    ]).filter((entry) => !setAside.has(rowKey(entry)));
    // A fact a Control writes that no question asks is still listed (ADR 0125).
    const listed = new Set(answered.map(rowKey));
    for (const f of controlFacts.values()) {
      const q = { key: f.answer.key, label: f.label, origin: { rung: "control", name: f.name } };
      if (f.state === "written" && !listed.has(questionKey(q.key)) && !elsewhere(earlierBox, questionKey(q.key))) {
        answered.push({ q, kind: "control", before: f.answer });
      }
    }
    redraw(earlierBox, (n) => `Your answers (${n})`, answered);
    const skipped = outside(skippedBox, [
      ...(data.skipped_links || []).map((q) => ({ q, kind: "link", before: null })),
      ...(data.skipped_early || []).map((q) => ({ q, kind: "fact", before: held.get(questionKey(q.key)) || null })),
    ]);
    redraw(skippedBox, (n) => `Skipped for now (${n}, optional)`, skipped);
    // "Your answers" lists a question that is answered in part.
    const more = outside(moreBox, [...(data.early_held_back || []), ...(data.early_below_floor || [])]
      .map((q) => ({ q, kind: "fact", before: held.get(questionKey(q.key)) || null })))
      .filter((entry) => !listed.has(rowKey(entry)));
    redraw(moreBox, (n) => `More questions (${n}, optional, not in the list)`, more);
    if (!moreBox.hidden) {
      const moreHint = document.createElement("p");
      moreHint.className = "hint";
      moreHint.textContent = "The list leaves these out: some are past the question limit,"
        + " and others rank below the threshold for the list. An answer to one still"
        + " reaches the analysis.";
      moreBox.insertBefore(moreHint, [...moreBox.children][1] || null);
    }
  };

  // ---- Showing the list ---------------------------------------------------
  const showQuestions = (data) => {
    // The service says whether the pause asks anything more (QuestionSet.empty_list_reason).
    const asksMore = data.early_stop == null;
    const saved = (data.answered_early || []).length || (data.answered_links || []).length
      || (data.skipped_early || []).length || (data.skipped_links || []).length;
    const gates = Object.entries(data.framework_gates || {}).filter(([, state]) => state !== "satisfied");
    // Questions the list leaves out, which the submitter may still choose to answer.
    const optional = (data.early_held_back || []).length + (data.early_below_floor || []).length;
    // A pause with nothing to ask, nothing answered or skipped, no optional
    // question and no analysis to explain starts the analysis, with no page
    // between, where the job's owner opens it. After a save, or after a
    // refused continue, only the start button starts it, and only the start
    // button starts the job of another account.
    if (data.owned_by_viewer && !asksMore && !saved && !gates.length && !optional
      && !data.refusal) {
      startPause(data.run);
      revision = data.revision;
      holdControls(startAnalysis);
      return;
    }
    if (pausedRun !== data.run) {
      // A different run: start the page afresh.
      rows.clear();
      for (const kept of [skips, fixes, conflicts, refused, unkept]) kept.clear();
      lostRequest = "";
      unread = null;
      list.replaceChildren();
      tailDrawn = false;
      detectedDrawn = false;
      batchOpened = false;
      tail.replaceChildren();
      detectedBox.replaceChildren();
      view = null;
    }
    startPause(data.run);
    frame();
    skipButton.hidden = false;
    reconcile(data);
    showState();
    asked.hidden = false;
    // Why the service did not continue the job at its pause (ADR 0125).
    if (data.refusal) refuse(data.refusal);
  };
  // The capability rows that "no" to the rest answers: listed, open, blank
  // and offering "no". A "no" rules out every unit that needs the capability,
  // so a row with an answer, a typed detail, or a skip is left as it is.
  const blankCapabilities = () => [...rows.values()].filter((row) =>
    row.listed && !row.compact && !row.node.hidden && row.kind === "fact"
    && row.q.kind === "capability" && !row.read() && !row.detail()
    && (row.q.choices || []).some((choice) => choice.id === "no"));
  // Keep bulk-answer and start actions in sync with the changing question set.
  updateQuestionActions = () => {
    if (!view) return;
    const asksMore = view.early_stop == null;
    const blank = blankCapabilities().length;
    noRestButton.hidden = !blank;
    noRestHint.hidden = !blank;
    noRestButton.disabled = answerBusy;
    noRestButton.textContent = "Answer “no” to every question about the application"
      + ` left blank (${blank})`;
    skipButton.disabled = answerBusy || !asksMore;
    startButton.className = asksMore ? "" : "primary";
  };

  // A refused answer is shown beside the list, and every answer stays as it
  // was, for the submitter to correct.
  const answerProblem = document.getElementById("answer-problem");
  const refuse = (message) => {
    droppedShare = false;
    show("answer-problem", message);
  };

  // The job that a start of the paused run made, read from the snapshot of
  // the run. Null, with a message, where the snapshot does not arrive, or names this
  // run or a job that stops to ask: that one is an amendment. The snapshot names the
  // last job, so the page follows a start that another tab made too.
  const startedRun = async () => {
    const snapshot = await fetch("/workspace/runs/" + encodeURIComponent(pausedRun)).catch(() => null);
    const latest = snapshot?.ok ? await jsonOf(snapshot) : null;
    if (!latest || latest.run === pausedRun) {
      refuse("The connection was interrupted. Reload this analysis to check whether it started.");
      return null;
    }
    if (latest.status === "awaiting-answers" || (latest.status === "running" && latest.pauses)) {
      refuse(NO_LONGER_WAITS);
      return null;
    }
    return latest.run;
  };
  // Start the analysis once: every unsaved answer is saved first, at the
  // revision the save returns, and the start names that revision. A response
  // that is lost, or that is not JSON, is read back from the run, so a second
  // click cannot start a second run.
  let starting = false;
  const startAnalysis = async () => {
    if (starting) return;
    starting = true;
    startButton.disabled = true;
    try {
      retryRefused();
      await flush();
      const unsent = left();
      if (unread || unsent.length) {
        // A refusal names the answer; anything else needs a retry.
        if (!unsent.some(isRefused)) refuse("Some answers are not saved. Save them, then start the analysis.");
        return;
      }
      const resumed = await fetch("/answer/" + pausedRun, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ links: [], facts: [], presented: presented(), revision }),
      }).catch(() => null);
      if (resumed && !resumed.ok) {
        await recentLogin.refused(resumed);
        refuse(await messageOf(resumed, "The service could not continue the analysis. Try again."));
        await readAgain(resumed);
        return;
      }
      // Where the start landed, the run names the job it started; follow it
      // instead of starting again.
      const run = (resumed && (await jsonOf(resumed))?.run) || await startedRun();
      if (!run) return;
      answerProblem.hidden = true;
      asked.hidden = true;
      pauseEnded = true;
      follow(run);
    } finally {
      starting = false;
      startButton.disabled = false;
    }
  };

  // Settles when the action under way ends, so a later save can wait for it.
  let answerDone = Promise.resolve();
  // Resolves to whether the action ran: an action under way turns it away.
  const answerAction = async (action) => {
    if (answerBusy) return false;
    answerBusy = true;
    let done;
    answerDone = new Promise((resolve) => { done = resolve; });
    const controls = [skipButton, startButton, noRestButton];
    controls.forEach((control) => { control.disabled = true; });
    try { await action(); }
    catch { refuse("The connection was interrupted. Reload this analysis to check whether your answers were saved."); }
    finally {
      answerBusy = false;
      controls.forEach((control) => { control.disabled = false; });
      updateQuestionActions();
      done();
    }
    return true;
  };
  startButton.addEventListener("click", () => answerAction(() => holdControls(startAnalysis)));

  // Answer "no" to each of them, as each row's own answer, saved as any
  // answer is. Each one stays in its place and can be changed.
  noRestButton.addEventListener("click", () => {
    for (const row of blankCapabilities()) {
      row.set({ value: "no" });
      onEdit([row]);
    }
  });

  // Skip every listed question left blank, and every one with facets
  // answered only in part: its facets given are kept, and the rest are set
  // aside for now (QuestionSet.presented).
  skipButton.addEventListener("click", () => answerAction(async () => {
    for (const row of [...rows.values()]) {
      if (!row.listed || row.compact || row.node.hidden) continue;
      const answer = row.read();
      if (!answer || onlyNote(answer) || (row.open && row.open())) skipRow(row);
    }
    await flush();
  }));

  asked.addEventListener("input", () => updateQuestionActions());
  asked.addEventListener("change", () => updateQuestionActions());
  asked.addEventListener("click", () => updateQuestionActions());

  // Follow one run's progress to its end: a report, questions, or a failure.
  const follow = (runId) => {
    running = true;
    gate();
    if (typeof workspace !== "undefined") workspace.track(runId);
    working("");
    if (typeof workspace !== "undefined") workspace.processing(null, runId);
    // Show a progress line that the service sends: on the bar of the
    // workspace, or as the status words alone on a page with no bar.
    const shown = (event) => {
      const line = JSON.parse(event.data);
      if (typeof workspace !== "undefined") workspace.processing(line, runId);
      else working(line.words);
    };
    const stream = new EventSource("/events/" + encodeURIComponent(runId));
    // A stream that ends with the run on this page reads the run again, so
    // the status badge and the Stop button show the state that it ended in.
    const ended = () => { if (typeof workspace !== "undefined") workspace.track(runId); };
    // A stream that breaks, or that the service refuses because the account
    // holds the most streams it may (429), leaves the run to the status
    // answer, which the workspace reads every 1.5 seconds.
    stream.addEventListener("error", () => {
      stream.close();
      if (typeof workspace !== "undefined") workspace.open(runId);
      else fail("The progress connection was interrupted. Open Analyses to check this run before starting another.");
    });
    stream.addEventListener("questions", (event) => {
      stream.close();
      idle();
      showQuestions(JSON.parse(event.data));
      ended();
    });
    // A job with Controls and no questions continues at its pause at once.
    stream.addEventListener("continuing", shown);
    stream.addEventListener("continued", (event) => {
      stream.close();
      follow(JSON.parse(event.data).run);
    });
    stream.addEventListener("node", shown);
    stream.addEventListener("session-ended", () => {
      stream.close();
      toLogin();
    });
    stream.addEventListener("done", (event) => {
      stream.close();
      location.href = "/report/" + encodeURIComponent(runId);
    });
    stream.addEventListener("rejected", (event) => {
      stream.close();
      const lead = document.createElement("b");
      lead.textContent = "That description could not be modelled.";
      const issues = document.createElement("ul");
      for (const issue of JSON.parse(event.data).issues) {
        const item = document.createElement("li");
        const code = document.createElement("code");
        code.textContent = issue.code;
        item.append(code, " " + (refusalMessage(issue) ?? ""));
        issues.append(item);
      }
      fail(lead, issues);
      ended();
    });
    stream.addEventListener("stopped", () => {
      stream.close();
      fail("You stopped the analysis.");
      ended();
    });
    stream.addEventListener("failed", (event) => {
      stream.close();
      fail(refusalMessage(JSON.parse(event.data)) ?? "");
      ended();
    });
  };

  // The typed form outlives the end of a Session in this tab, with the
  // account that typed it, and comes back only after a new login of the same
  // account (ADR 0139). A login of another account drops it and restores
  // nothing. The page keeps the text of an upload and its file name, never
  // the file. Where the tab storage has no room for an upload, the page keeps
  // the rest of the form and says which upload to add again.
  const keptKey = "katra-kept-form";
  // The form that the review step keeps, so a reload of the step reads the
  // same form and the same diagrams.
  const stepKey = "katra-step-form";
  const accountIsland = document.getElementById("account");
  const account = accountIsland ? JSON.parse(accountIsland.textContent) : null;
  const nameBox = document.getElementById("analysis-name");
  const answersFrom = document.getElementById("answers-from");
  const keepForm = (key) => {
    const entry = {
      account,
      name: nameBox.value,
      description: box.value,
      frameworks: boxes.map((checkbox) => ({
        name: checkbox.value,
        on: checkbox.checked,
        options: Object.fromEntries(optionsOf(checkbox).map((s) => [s.dataset.option, s.value])),
      })),
      ask: ask.checked,
      answersFrom: answersFrom?.value || "",
      ownerFiles: [...chosen],
      diagrams: formDiagrams.kept(),
      controls: formControls.ticks(),
      uploads: {},
      dropped: [],
    };
    const put = () => sessionStorage.setItem(key, JSON.stringify(entry));
    try {
      put();
      for (const [kind, upload] of filledUploads()) {
        entry.uploads[kind] = { text: upload.text, name: document.getElementById(`${kind}-name`).textContent };
        try {
          put();
        } catch {
          delete entry.uploads[kind];
          entry.dropped.push(upload.label);
          put();
        }
      }
    } catch {
      // A tab with no storage keeps nothing; the login still goes on.
    }
  };
  const dropKept = (key) => {
    try {
      sessionStorage.removeItem(key);
    } catch {
      // A tab with no storage keeps nothing.
    }
  };
  const toLogin = () => {
    dropKept(stepKey);
    keepForm(keptKey);
    location.assign("/login");
  };
  // Restore the form that the entry `key` keeps, once. The promise gives
  // whether it held a form of this account, after the diagrams read their
  // state.
  const restoreForm = async (key) => {
    const kept = JSON.parse(sessionStorage.getItem(key) || "null");
    sessionStorage.removeItem(key);
    // An entry of another shape is dropped whole, so no part of it comes back.
    const text = (value) => typeof value === "string";
    const whole = kept && text(kept.name) && text(kept.description)
      && Array.isArray(kept.frameworks) && kept.frameworks.every((pick) => text(pick?.name)
        && typeof pick.on === "boolean" && pick.options && typeof pick.options === "object")
      && typeof kept.ask === "boolean" && text(kept.answersFrom)
      && Array.isArray(kept.ownerFiles) && kept.ownerFiles.every(text)
      && Array.isArray(kept.diagrams) && kept.diagrams.every(formDiagrams.isKept)
      && (kept.controls === null || (Array.isArray(kept.controls) && kept.controls.every(text)))
      && kept.uploads && typeof kept.uploads === "object"
      && Object.values(kept.uploads).every((upload) => text(upload?.text) && text(upload.name))
      && Array.isArray(kept.dropped) && kept.dropped.every(text);
    if (whole && kept.account === account) {
      nameBox.value = kept.name;
      box.value = kept.description;
      for (const pick of kept.frameworks) {
        const checkbox = boxes.find((each) => each.value === pick.name);
        if (!checkbox) continue;
        checkbox.checked = pick.on;
        for (const select of optionsOf(checkbox)) {
          const value = pick.options[select.dataset.option];
          if ([...select.options].some((option) => option.value === value)) select.value = value;
        }
        sync(checkbox);
      }
      showFrameworks();
      ask.checked = kept.ask;
      // workspace.js lists the earlier analyses, and selects this one if it
      // lists it.
      if (answersFrom) answersFrom.dataset.kept = kept.answersFrom;
      for (const [kind, upload] of Object.entries(kept.uploads)) {
        if (Object.hasOwn(UPLOADS, kind)) hold(kind, upload.text, upload.name);
      }
      for (const id of kept.ownerFiles) chosen.add(id);
      if (chosen.size) loadFiles();
      formControls.restore(kept.controls);
      await formDiagrams.restore(kept.diagrams);
      return kept;
    }
    return null;
  };
  const step = new URLSearchParams(location.search).get("step") === "review";
  (async () => {
    try {
      if (step) {
        // A reload of the review step opens the step again on the kept form.
        // Each image reads its state, so no image is read twice.
        const kept = await restoreForm(stepKey);
        if (kept && !kept.dropped.length && formDiagrams.reopenStep()) {
          keepForm(stepKey);
          return;
        }
        history.replaceState(null, "", "/");
        if (kept?.dropped.length) {
          // The tab storage had no room for an upload: the form shows which.
          show("problem", kept.dropped.map((label) => `This page could not keep the ${label.toLowerCase()}. Add it again.`).join(" "));
        }
        return;
      }
      dropKept(stepKey);
      const kept = await restoreForm(keptKey);
      if (kept) {
        // This page kept the form when the earlier session ended, so it says so.
        const dropped = kept.dropped.map((label) => ` It could not keep the ${label.toLowerCase()}. Add it again.`);
        show("problem", `Your session ended, and this page kept your form.${dropped.join("")} Start the analysis again.`);
      }
    } catch {
      // Nothing kept, or no storage.
    }
  })();

  formControls.load();

  // A report page that started a resumed run sends the browser here to watch
  // it, because the report page shows one finished report and nothing else.
  const followed = new URLSearchParams(location.search).get("follow");
  if (followed) {
    follow(followed);
  }
