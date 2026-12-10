// The diagram images of the analysis form, and the review step (ADR 0164).
//
// One list holds every diagram of the form: the Mermaid upload, each image of
// the direct upload, and each image from Files. The form shows one status
// line for each image and no editor. A direct upload goes to the service,
// which checks and keeps the image and makes no model call.
//
// "Prepare analysis" on a form that holds an image opens the review step: a
// full view of the page with its own history entry, so the Back button
// returns to the form. The step starts the reading of each image that is not
// read, shows "Reading" for each one, then the reading editor of each image
// in turn, through reading_review.js. When each image is confirmed or
// removed, the step starts the analysis. The step asks the service for the
// state of each image when it opens, and starts only the reading of an image
// that is not read, so a reload or a second open never reads an image twice.
// The server analyses only confirmed readings.
//
// A Files image enters the list with the state of its Files reading, and its
// confirm writes to the Files row. The submission sends the reading ID of
// each image row in the order of the list, and the server labels each one.
// Every name and message lands as text.
const formDiagrams = (() => {
  const el = (id) => document.getElementById(id);
  const IMAGES = JSON.parse(el("diagram_images").textContent);
  // How long the page waits between two asks for the state of a reading.
  const ASK_EVERY_MS = 1500;
  // The words of each state of an image row:
  // - checking: the upload is in flight;
  // - refused: the service refused the upload, with its reason;
  // - unread: the service holds the image, and no reading started;
  // - reading: the reading runs;
  // - failed: the reading failed, with its reason;
  // - review: the reading is a draft to check;
  // - confirmed: the reading is confirmed;
  // - missing: the service no longer holds the image or its reading.
  const STATE_WORDS = {
    checking: "Checking the image.",
    refused: "Failed",
    unread: "Stored. A model reads it after you select Prepare analysis.",
    reading: "Reading the image. This can take a minute.",
    failed: "Failed",
    review: "To check",
    confirmed: "Confirmed",
    missing: "Missing: this diagram expired or was deleted. Add the image again.",
  };
  // The states that hold back "Prepare analysis", each with its words in the
  // line under it, in the order of that line. The review step takes each
  // other state.
  const WAIT_WORDS = {
    checking: "being checked",
    refused: "failed",
    missing: "missing",
  };
  const WAITING = new Set(Object.keys(WAIT_WORDS));
  const FILES_NOTE = "Confirm changes the reading in Files, and each later analysis that uses this file uses it.";

  const rows = [];
  let nextKey = 0;
  let open = null;
  let review = null;
  let timer = null;
  let changed = () => {};
  let mermaid = () => false;
  // The start of the analysis, which first_run.js gives. Its promise gives
  // whether the analysis started.
  let startAnalysis = async () => false;
  // Whether the review step shows, whether it started the analysis, and
  // whether the person confirmed or removed an image in it.
  let stepOpen = false;
  let started = false;
  let acted = false;

  // The table of threat categories of each ticked framework that has one,
  // which the server writes on its box: the review shows the categories of
  // each element type from these tables.
  const categories = () => [...document.querySelectorAll(
    '#frameworks input[name="framework"][data-element-categories]:checked')]
    .map(box => JSON.parse(box.dataset.elementCategories));
  const hasImageName = (name) => IMAGES.extensions.some((extension) => name.toLowerCase().endsWith(extension));
  const isImage = (name) => IMAGES.reads_images && hasImageName(name);
  const directUrl = (row) => `/workspace/readings/${encodeURIComponent(row.readingId)}`;
  const filesBase = (row) => `/workspace/files/${encodeURIComponent(row.fileId)}`;
  const button = (text, onClick, className = "quiet") => {
    const node = document.createElement("button");
    node.type = "button";
    node.className = className;
    node.textContent = text;
    node.addEventListener("click", onClick);
    return node;
  };
  const wordsOf = (row) => (row.message ? `${STATE_WORDS[row.state]}: ${row.message}` : STATE_WORDS[row.state]);

  // ---- the list of the form ----

  // How many image rows hold back "Prepare analysis".
  const waitingCount = () => rows.filter((row) => WAITING.has(row.state)).length;

  const drawForm = () => {
    const lines = rows.map((row) => {
      const line = document.createElement("li");
      line.className = "hint diagram-row";
      line.append(`Diagram: ${row.name} · ${wordsOf(row)} `, button("Remove", () => remove(row)));
      return line;
    });
    // The Mermaid upload's row stays first.
    el("diagram-rows").replaceChildren(el("diagram-note"), ...lines);
    el("diagram-rows").hidden = !rows.length && !mermaid();
    const waiting = waitingCount();
    const counts = Object.entries(WAIT_WORDS)
      .map(([state, words]) => [rows.filter((row) => row.state === state).length, words])
      .filter(([count]) => count)
      .map(([count, words]) => `${count} ${words}`);
    const hint = el("diagram-wait");
    hint.textContent = `${waiting === 1 ? "1 diagram is" : `${waiting} diagrams are`} not ready: ${counts.join(", ")}.`;
    hint.hidden = !waiting;
  };

  // ---- the list of the review step ----

  const drawStep = () => {
    const lines = rows.map((row) => {
      const line = document.createElement("li");
      line.className = "hint diagram-row";
      line.append(`${row.name} · ${wordsOf(row)} `);
      if (row.state === "failed") line.append(button("Read again", () => read(row)), " ");
      if (row.state === "review" || row.state === "confirmed") {
        line.append(button(row.state === "review" ? "Check" : "Open", () => openReview(row)), " ");
      }
      line.append(button("Remove", () => remove(row)));
      return line;
    });
    el("review-rows").replaceChildren(...lines);
    // Each image is confirmed, and no confirm or remove of the step started
    // the analysis: the person starts it.
    el("review-start").hidden = started || !rows.length || rows.some((row) => row.state !== "confirmed");
  };

  const draw = () => {
    drawForm();
    if (stepOpen) drawStep();
    changed();
  };

  // A row that goes missing keeps no reading, so no review opens on it.
  const setState = (row, state, message = "") => {
    row.state = state;
    row.message = message;
    if (state === "missing") row.reading = null;
  };

  // ---- the state of each reading ----

  // Apply the service's answer about a direct row: its state, or its row.
  // A lost answer keeps the state.
  const fromDirect = (row, asked) => {
    if (asked.status === 404) setState(row, "missing");
    else if (asked.error) return;
    else if (asked.body.state === "unread" || asked.body.state === "reading") setState(row, asked.body.state);
    else if (asked.body.state === "failed") setState(row, "failed", refusalMessage(asked.body) ?? "The service did not read this image.");
    else {
      row.reading = asked.body;
      setState(row, asked.body.state === "confirmed" ? "confirmed" : "review");
    }
  };

  // Apply the service's answer about a Files row. With a confirmed reading,
  // the form uses it, also beside a draft or a reading that runs.
  const fromFileView = (row, asked) => {
    if (asked.status === 404) setState(row, "missing");
    else if (asked.error) return;
    else {
      const view = asked.body;
      const confirmed = view.readings.find((each) => each.state === "confirmed");
      const reading = confirmed || view.readings.find((each) => each.state === "draft");
      if (!confirmed && view.state === "failed") setState(row, "failed", refusalMessage(view) ?? "The service did not read this image.");
      else if (!confirmed && (view.state === "unread" || view.state === "reading")) setState(row, view.state);
      else {
        row.readingId = reading.id;
        row.reading = reading;
        setState(row, reading.state === "confirmed" ? "confirmed" : "review");
      }
    }
  };

  // Ask the service for the state of a row.
  const askRow = async (row) => {
    if (row.source === "direct") {
      if (!row.readingId) return;
      fromDirect(row, await readingRequest("GET", directUrl(row), undefined, ""));
    } else fromFileView(row, await readingRequest("GET", `${filesBase(row)}/readings`, undefined, ""));
  };

  // Start the reading of a row. The service reads only an image that is not
  // read or whose reading failed, and answers each other state as it is.
  const read = async (row) => {
    const url = row.source === "direct" ? `${directUrl(row)}/read` : `${filesBase(row)}/read`;
    setState(row, "reading");
    draw();
    const asked = await readingRequest("POST", url, undefined, "The service did not start the reading.");
    if (!rows.includes(row)) return;
    if (asked.error && asked.status !== 404) setState(row, "failed", asked.error);
    else if (row.source === "direct") fromDirect(row, asked);
    else fromFileView(row, asked);
    draw();
    schedule();
  };

  // Ask again for each row whose reading runs, and in the step start each
  // reading that the service says is not started.
  const ask = async () => {
    timer = null;
    await Promise.all(rows.filter((row) => row.state === "reading").map(askRow));
    await settle();
  };
  const schedule = () => {
    if (!timer && rows.some((row) => row.state === "reading")) timer = setTimeout(ask, ASK_EVERY_MS);
  };

  // After a change of state: in the step, start each unread reading, open
  // the next draft to check, and start the analysis once each image is
  // confirmed or removed.
  const settle = async () => {
    draw();
    schedule();
    if (!stepOpen || started) return;
    for (const row of rows.filter((each) => each.state === "unread")) read(row);
    const done = rows.every((row) => row.state === "confirmed");
    if (done && acted) {
      await finish();
      return;
    }
    if (!open) {
      const next = rows.find((row) => row.state === "review");
      if (next) openReview(next);
    }
  };

  // ---- the review ----

  // The saves and the confirms that closed reviews still send. Each open
  // reads its reading after them.
  let pending = Promise.resolve();

  // Close the review. With `keep`, the review sends the unsaved edit at
  // once, and the promise gives the error of that save, or "", once that
  // save and a confirm in flight end. Without it, the review drops the
  // unsaved edit.
  const closeReview = (keep) => {
    let saved = Promise.resolve("");
    if (review && keep) {
      saved = review.close();
      // A fault of a closed review stops no later open.
      pending = Promise.all([pending, saved.catch(() => "")]).then(() => {});
    } else if (review) review.destroy();
    review = null;
    open = null;
    el("diagram-review").hidden = true;
    el("diagram-review-host").replaceChildren();
    return saved;
  };

  const say = (id) => (text) => {
    el(id).textContent = text;
    el(id).hidden = !text;
  };

  // The reading row of a row, or null, and the error of a request that
  // failed: a direct row's reading comes with its state; a Files row's comes
  // from the file's readings.
  const readingOf = async (row) => {
    if (row.source === "direct") {
      await askRow(row);
      return { reading: row.reading || null, error: "" };
    }
    const listed = await readingRequest("GET", `${filesBase(row)}/readings`, undefined,
      "Could not load the reading. Try again.");
    if (listed.error) return { reading: null, error: listed.error };
    return { reading: listed.body.readings.find((each) => each.id === row.readingId) || null, error: "" };
  };

  // The count of the reviews that the person opened: only the last open may
  // mount its review, and only while its row stays open.
  let opens = 0;

  // The review of the row opens after each save and confirm that a closed
  // review still sends, so it reads the newest reading of its row.
  const openReview = async (row) => {
    const ticket = ++opens;
    const left = open;
    const saved = closeReview(true);
    open = row;
    el("diagram-review-name").textContent = row.name;
    say("diagram-review-problem")("");
    say("diagram-review-notice")("");
    el("diagram-review").hidden = false;
    // The line stays where another review opened during the save. Where no
    // review is open, the panel shows the line under the name of the row
    // whose edit the service did not keep.
    const error = await saved;
    if (error) {
      say("diagram-review-problem")(`Your last edit of ${left.name} is not saved. ${error}`);
      if (!open) {
        el("diagram-review-name").textContent = left.name;
        el("diagram-review").hidden = false;
      }
    }
    await pending;
    // A later open or a Remove of the row ends this open.
    const ended = () => ticket !== opens || open !== row;
    if (ended()) return;
    const { reading, error: failed } = await readingOf(row);
    if (ended()) return;
    // The line keeps the error of the closed review's save beside this one.
    if (failed) say("diagram-review-problem")([el("diagram-review-problem").textContent, failed].filter(Boolean).join(" "));
    if (!reading) {
      if (row.source === "files" && !failed) setState(row, "missing");
      draw();
      if (row.state === "missing") closeReview();
      return;
    }
    const files = row.source === "files";
    const mounted = mountReadingReview(el("diagram-review-host"), reading, {
      url: files ? `${filesBase(row)}/readings/${encodeURIComponent(reading.id)}` : directUrl(row),
      typeNouns: IMAGES.type_nouns,
      limits: IMAGES.limits,
      imageUrl: files ? `${filesBase(row)}/image` : null,
      imageFile: files ? null : row.file,
      confirmNote: files ? FILES_NOTE : null,
      categories: categories(),
      problem: say("diagram-review-problem"),
      notice: say("diagram-review-notice"),
      busy: () => {},
      confirmed: (done) => {
        row.readingId = done.id;
        row.reading = done;
        setState(row, "confirmed");
        acted = true;
        // Only the review that sent the confirm closes.
        if (review === mounted) closeReview();
        settle();
      },
    });
    review = mounted;
  };

  // A tick or an untick of a framework shows or hides the categories in the
  // open review.
  el("frameworks")?.addEventListener("change", () => review?.showCategories(categories()));

  // ---- the review step ----

  // Start the analysis once. A refusal leaves the step for the form, which
  // shows the reason.
  const finish = async () => {
    if (started) return;
    started = true;
    drawStep();
    await closeReview(true);
    if (await startAnalysis()) {
      stepOpen = false;
      return;
    }
    started = false;
    leave();
    if (history.state?.step === "review") history.back();
  };

  // Open the review step. `push` gives the step its own history entry; a
  // reload or a Forward is already on it.
  const openStep = (push) => {
    stepOpen = true;
    started = false;
    acted = false;
    if (push) history.pushState({ step: "review" }, "", "/?step=review");
    if (typeof workspace !== "undefined") workspace.show("review-panel");
    draw();
    // The step reads each state from the service first, then starts each
    // reading that is not started.
    Promise.all(rows.map(askRow)).then(settle);
  };

  // Leave the review step for the form. The review sends its unsaved edit.
  const leave = () => {
    if (!stepOpen) return;
    stepOpen = false;
    closeReview(true);
    if (typeof workspace !== "undefined") workspace.show("description-panel");
    draw();
  };

  el("review-back").addEventListener("click", () => {
    if (history.state?.step === "review") history.back();
    else leave();
  });
  el("review-start").addEventListener("click", () => {
    acted = true;
    settle();
  });
  // Back leaves the step; Forward opens it again on the same rows.
  window.addEventListener("popstate", (event) => {
    if (event.state?.step === "review") {
      if (!stepOpen && rows.length && !started) openStep(false);
    } else leave();
  });

  // ---- the changes of the list ----

  // The first `room` of `items`, and a refusal of the rest: the analysis
  // takes at most max_sources sources.
  const within = (items, room, fail) => {
    const taken = items.slice(0, Math.max(0, room));
    if (taken.length < items.length) {
      fail(`An analysis takes at most ${IMAGES.max_sources} sources. Remove one to add another.`);
    }
    return taken;
  };

  const remove = (row) => {
    if (open === row) closeReview();
    rows.splice(rows.indexOf(row), 1);
    // A direct row's image and reading go at once; the service deletes the
    // result of a call that still runs. A Files row leaves its file as it is.
    if (row.source === "direct" && row.readingId) readingRequest("DELETE", directUrl(row), undefined, "");
    if (stepOpen) {
      acted = true;
      settle();
    } else draw();
  };

  // The bytes of an image as base64: a data URL is "data:<type>;base64,<data>".
  const base64Of = (file) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });

  // An image over the size limit gets a refused row with the reason, so the
  // refusal shows beside the image's name.
  const addDirect = async (file) => {
    const row = { key: nextKey++, source: "direct", name: file.name, file, fileId: null, readingId: null, reading: null };
    rows.push(row);
    if (file.size > IMAGES.max_bytes) {
      setState(row, "refused", IMAGES.too_large);
      draw();
      return;
    }
    setState(row, "checking");
    draw();
    let data;
    try {
      data = await base64Of(file);
    } catch {
      setState(row, "refused", "The page could not read this image. Add it again.");
      draw();
      return;
    }
    // A Remove during the read of the file sends nothing.
    if (!rows.includes(row)) return;
    const added = await readingRequest("POST", "/workspace/readings", { name: file.name, data },
      "The service did not take the image. Remove it and try again.");
    if (!rows.includes(row)) {
      if (added.body) readingRequest("DELETE", `/workspace/readings/${encodeURIComponent(added.body.id)}`, undefined, "");
      return;
    }
    if (added.error) setState(row, "refused", added.error);
    else {
      row.readingId = added.body.id;
      setState(row, "unread");
    }
    draw();
  };

  return {
    // `onChange` runs after each change of the list. `hasMermaid` says
    // whether the form holds a Mermaid upload, whose row heads the list.
    // `start` starts the analysis, and its promise gives whether it started.
    init({ onChange, hasMermaid, start }) {
      changed = onChange;
      mermaid = hasMermaid;
      startAnalysis = start;
    },
    isImage,
    // Why the form takes no image, for an image name where it takes none.
    imageOff: (name) => (!IMAGES.reads_images && hasImageName(name) ? IMAGES.off : null),
    redraw: draw,
    count: () => rows.length,
    waiting: waitingCount,
    // Open the review step, with its own history entry.
    openStep: () => openStep(true),
    // Open the review step on the history entry that a reload kept.
    reopenStep: () => openStep(false),
    inStep: () => stepOpen,
    // The reading ID of each image row, in the order of the list.
    readingIds: () => rows.map((row) => row.readingId),
    // Add each image of a direct upload, one row each, while the analysis
    // has room for another source. `room` is how many more sources fit.
    async addImages(files, room, fail) {
      await Promise.all(within(files, room, fail).map(addDirect));
    },
    // The Files images that the Files dialog ticks, in its order, from the
    // Files list `files`, while the analysis has room for more: `room()`
    // gives it after the unticked rows go. A row that the dialog unticks goes.
    chooseFiles(ids, files, room, fail) {
      for (const row of rows.filter((each) => each.source === "files" && !ids.includes(each.fileId))) remove(row);
      const added = ids.filter((id) => !rows.some((row) => row.source === "files" && row.fileId === id));
      for (const id of within(added, room(), fail)) {
        const file = files.find((each) => each.id === id);
        rows.push({ key: nextKey++, source: "files", name: file.name, fileId: id, readingId: null, reading: null });
      }
      this.refreshFiles(files);
    },
    maxSources: IMAGES.max_sources,
    // The one room rule of the form's sources, for the text files too.
    within,
    fileIds: () => rows.filter((row) => row.source === "files").map((row) => row.fileId),
    // Ask again for the state of each row, so a reading that the service no
    // longer holds shows as Missing.
    async recheck() {
      await Promise.all(rows.map(askRow));
      draw();
    },
    // Read the state of each Files row again from the Files list `files`.
    refreshFiles(files) {
      for (const row of rows.filter((each) => each.source === "files")) {
        const file = files.find((each) => each.id === row.fileId);
        // The open review keeps its row's state, unless the file is gone:
        // the review then closes, and the row shows Missing.
        if (open === row && file) continue;
        if (open === row) closeReview();
        if (!file) setState(row, "missing");
        else if (file.readings.confirmed) {
          row.readingId = file.readings.confirmed;
          setState(row, "confirmed");
        } else if (file.readings.draft) {
          row.readingId = file.readings.draft;
          setState(row, "review");
        } else setState(row, "unread");
      }
      draw();
    },
    // What the form keeps of the list over a login or a reload of the step:
    // each row's source, name and IDs, never an image.
    kept: () => rows.map(({ source, name, fileId, readingId }) => ({ source, name, fileId, readingId })),
    // Restore the kept rows. Each row asks for its state again, so an
    // expired, deleted or foreign one shows as Missing.
    restore(kept) {
      for (const each of kept) {
        rows.push({ key: nextKey++, ...each, file: null, reading: null });
        // A direct row that the service never took has nothing to ask for.
        setState(rows.at(-1), each.source === "direct" && !each.readingId ? "missing" : "checking");
      }
      draw();
      return Promise.all(rows.map(askRow)).then(draw);
    },
    // The shape of one kept row, so a kept form of another shape is dropped.
    isKept: (each) => each && (each.source === "direct" || each.source === "files")
      && typeof each.name === "string"
      && (each.fileId === null || typeof each.fileId === "string")
      && (each.readingId === null || typeof each.readingId === "string"),
  };
})();
