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
  // Whether the form passes the checks of "Prepare analysis", which
  // first_run.js gives: every way into the step runs them.
  let canEnter = () => false;
  // What a 401 of the service starts: the login, with the form kept.
  let sessionEnded = () => {};
  // What the leave of the step runs on the form.
  let left = () => {};
  // Show a line in the form's problem area, which first_run.js gives.
  let formLine = () => {};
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
  // A request of the list. A 401 goes to the login, as the start of the
  // analysis does, so the form and each confirm stay kept.
  const request = async (method, url, body, fallback) => {
    const answer = await readingRequest(method, url, body, fallback);
    if (answer.status === 401) sessionEnded();
    return answer;
  };
  const wordsOf = (row) => (row.message ? `${STATE_WORDS[row.state]}: ${row.message}` : STATE_WORDS[row.state]);

  // ---- the list of the form ----

  // How many image rows hold back "Prepare analysis".
  const waitingCount = () => rows.filter((row) => WAITING.has(row.state)).length;

  // Draw a line for each row into `list`, after the nodes `lead`. Each row
  // keeps its line, and a line changes only where its words or its buttons
  // change, so a poll keeps the focus on a button. `describe(row)` gives the
  // words and the buttons, as [label, onClick] pairs.
  const syncLines = (list, lead, lines, describe) => {
    for (const row of [...lines.keys()]) if (!rows.includes(row)) lines.delete(row);
    const nodes = rows.map((row) => {
      const { text, actions } = describe(row);
      let line = lines.get(row);
      if (!line) {
        const node = document.createElement("li");
        node.className = "hint diagram-row";
        const words = document.createElement("span");
        const buttons = document.createElement("span");
        node.append(words, buttons);
        line = { node, words, buttons, text: null, labels: null };
        lines.set(row, line);
      }
      if (line.text !== text) {
        line.words.textContent = text;
        line.text = text;
      }
      const labels = actions.map(([label]) => label).join("|");
      if (line.labels !== labels) {
        line.buttons.replaceChildren(...actions.flatMap(([label, onClick]) => [" ", button(label, onClick, "quiet")]));
        line.labels = labels;
      }
      return line.node;
    });
    const wanted = [...lead, ...nodes];
    const current = [...list.children];
    if (wanted.length !== current.length || wanted.some((node, at) => node !== current[at])) {
      list.replaceChildren(...wanted);
    }
  };
  const formLines = new Map();
  const stepLines = new Map();

  const drawForm = () => {
    // The Mermaid upload's row stays first.
    syncLines(el("diagram-rows"), [el("diagram-note")], formLines, (row) => ({
      text: `Diagram: ${row.name} · ${wordsOf(row)}`,
      actions: [["Remove", () => remove(row)]],
    }));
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

  // Whether the analysis can start: each image is confirmed, no confirm is
  // in flight, and the open review holds no edit that the service did not
  // keep. The analysis reads only the reading that the service holds, so a
  // refused confirm or an edit with no confirm keeps the earlier reading.
  const ready = () => rows.length > 0
    && rows.every((row) => row.state === "confirmed" && !row.confirming)
    && !review?.holdsEdit();

  const drawStep = () => {
    syncLines(el("review-rows"), [], stepLines, (row) => ({
      text: `${row.name} · ${wordsOf(row)}`,
      actions: [
        ...(row.state === "failed" && row.retry ? [["Read again", () => read(row, "retry")]] : []),
        ...(row.state === "review" ? [["Check", () => openReview(row)]] : []),
        ...(row.state === "confirmed" ? [["Open", () => openReview(row)]] : []),
        ["Remove", () => remove(row)],
      ],
    }));
    // Each image is confirmed, and no confirm or remove of the step started
    // the analysis: the person starts it.
    el("review-start").hidden = started || !ready();
  };

  const draw = () => {
    drawForm();
    if (stepOpen) drawStep();
    changed();
  };

  // A row that goes missing keeps no reading, so no review opens on it. A
  // failed row offers "Read again" only where `retry` is true: the server's
  // `retry` field of a failed reading, or a start that did not reach it.
  const setState = (row, state, message = "", retry = false) => {
    row.state = state;
    row.message = message;
    row.retry = retry;
    if (state === "missing") row.reading = null;
  };
  // Mark a row failed from the service's state of its failed reading.
  const setFailed = (row, body) =>
    setState(row, "failed", refusalMessage(body) ?? "The service did not read this image.", body.retry === true);

  // ---- the state of each reading ----

  // Apply the service's answer about a direct row: its state, or its row.
  // A lost answer keeps the state.
  const fromDirect = (row, asked) => {
    if (asked.status === 404) setState(row, "missing");
    else if (asked.error) return;
    else if (asked.body.state === "unread" || asked.body.state === "reading") setState(row, asked.body.state);
    else if (asked.body.state === "failed") setFailed(row, asked.body);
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
      if (!confirmed && view.state === "failed") setFailed(row, view);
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
      fromDirect(row, await request("GET", directUrl(row), undefined, ""));
    } else fromFileView(row, await request("GET", `${filesBase(row)}/readings`, undefined, ""));
  };

  // The address of each start of a reading of a row: the first reading, or
  // "Read again" after a failure.
  const startUrl = (row, kind) => {
    const first = kind === "first";
    if (row.source === "direct") return first ? `${directUrl(row)}/read` : `${directUrl(row)}/read-again`;
    return first ? `${filesBase(row)}/read` : `${filesBase(row)}/read-again`;
  };

  // Start the reading of a row. The service reads only from the states that
  // its start rule gives for `kind`, and answers each other state as it is.
  const read = async (row, kind) => {
    const url = startUrl(row, kind);
    setState(row, "reading");
    draw();
    const asked = await request("POST", url, undefined, "The service did not start the reading.");
    if (!rows.includes(row)) return;
    if (asked.error && asked.status !== 404) setState(row, "failed", asked.error, true);
    else if (row.source === "direct") fromDirect(row, asked);
    else fromFileView(row, asked);
    draw();
    schedule();
  };

  // Ask again for each row whose reading runs, and in the step start each
  // reading that the service says is not started.
  const ask = async () => {
    timer = null;
    await Promise.all(rows.filter(asks).map(askRow));
    await settle();
  };
  // A row whose reading runs, and a kept row whose state a lost answer left
  // unknown, ask again. An upload in flight has nothing to ask for.
  const asks = (row) => row.state === "reading"
    || (row.state === "checking" && (row.source === "files" || row.readingId !== null));
  const schedule = () => {
    if (!timer && rows.some(asks)) timer = setTimeout(ask, ASK_EVERY_MS);
  };

  // After a change of state: in the step, start each unread reading, open
  // the next draft to check, and start the analysis once each image is
  // confirmed or removed.
  const settle = async () => {
    draw();
    schedule();
    if (!stepOpen || started) return;
    for (const row of rows.filter((each) => each.state === "unread")) read(row, "first");
    if (ready() && acted) {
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

  // Close the review. With `keep`, the review sends the unsaved edit of a
  // draft once no confirm is in flight, and the promise gives the outcome
  // as `close` of reading_review.js gives it. Without it, the review drops
  // the unsaved edit.
  const closeReview = (keep) => {
    let saved = Promise.resolve({ save: "", confirm: "", dropped: false });
    if (review && keep) {
      saved = review.close();
      tellClose(saved, open);
      // A fault of a closed review stops no later open.
      pending = Promise.all([pending, saved.catch(() => null)]).then(() => {});
    } else if (review) review.destroy();
    review = null;
    open = null;
    el("diagram-review").hidden = true;
    el("diagram-review-host").replaceChildren();
    if (stepOpen) drawStep();
    return saved;
  };

  // The line that tells the outcome of the close of the review of `name`,
  // or "".
  const closeLine = ({ save, confirm, dropped }, name) => [
    confirm && `The service did not confirm ${name}. ${confirm}`,
    save && `Your last edit of ${name} is not saved. ${save}`,
    dropped && `The service confirmed ${name} without your last edit. Open it to edit it again.`,
  ].filter(Boolean).join(" ");

  const say = (id) => (text) => {
    el(id).textContent = text;
    el(id).hidden = !text;
  };

  // Show the line of the close of the review of `row` once the close ends:
  // the one writer of that line, for each way that closes a review. While
  // the step shows, the line goes to the review panel, under the name of
  // `row` where no review is open; after a leave of the step, it goes to the
  // form's problem area.
  const tellClose = (saved, row) => saved.then((outcome) => {
    const told = closeLine(outcome, row.name);
    if (!told) return;
    if (!stepOpen) {
      formLine(told);
      return;
    }
    say("diagram-review-problem")(told);
    if (!open) {
      el("diagram-review-name").textContent = row.name;
      el("diagram-review").hidden = false;
    }
  }, () => {});

  // The reading row of a row, or null, and the error of a request that
  // failed: a direct row's reading comes with its state; a Files row's comes
  // from the file's readings.
  const readingOf = async (row) => {
    if (row.source === "direct") {
      await askRow(row);
      return { reading: row.reading || null, error: "" };
    }
    const listed = await request("GET", `${filesBase(row)}/readings`, undefined,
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
    closeReview(true);
    open = row;
    el("diagram-review-name").textContent = row.name;
    say("diagram-review-problem")("");
    say("diagram-review-notice")("");
    el("diagram-review").hidden = false;
    // `tellClose` writes the line of the closed review before `pending`
    // ends, so the line of this open keeps it.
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
      // A confirm in flight and an edit change only the start of the step.
      busy: (state) => {
        row.confirming = state;
        if (stepOpen) drawStep();
      },
      edited: () => {
        if (stepOpen) drawStep();
      },
      sessionEnded,
      // A confirm that dropped a newer edit starts nothing by itself: the
      // next open shows the line about the edit, and the person decides.
      confirmed: (done, { dropped }) => {
        row.readingId = done.id;
        row.reading = done;
        setState(row, "confirmed");
        if (dropped) {
          draw();
          return;
        }
        acted = true;
        // Only the review that sent the confirm closes, and it stays open
        // while it holds an edit newer than the confirm.
        if (review === mounted && !mounted.holdsEdit()) closeReview();
        settle();
      },
    });
    review = mounted;
  };

  // ---- the review step ----

  // Start the analysis once. `settle` calls it only when the step is
  // `ready`: no draft and no confirm in flight, so the close sends nothing
  // and gives "". An edit of a confirmed reading that no confirm kept stays
  // out of the analysis. A refusal leaves the step for the form, which shows
  // the reason.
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
  };

  // Open the review step, where the form passes the checks of "Prepare
  // analysis". `push` gives the step its own history entry; a reload or a
  // Forward is already on it. The promise gives whether the step opened.
  const openStep = (push) => {
    if (!rows.length || waitingCount() || !canEnter()) {
      if (!push && history.state?.step === "review") history.replaceState(null, "", "/");
      return false;
    }
    stepOpen = true;
    started = false;
    acted = false;
    if (push) history.pushState({ step: "review" }, "", "/?step=review");
    if (typeof workspace !== "undefined") workspace.showPanel("review-panel");
    draw();
    el("review-heading").focus();
    // The step reads each state from the service first, then starts each
    // reading that is not started.
    Promise.all(rows.map(askRow)).then(settle);
    return true;
  };

  // The control that takes the focus on the form: "Prepare analysis", or,
  // where a row holds it back, the Remove of the first such row. A disabled
  // button takes no focus.
  const formFocus = () => {
    const holder = rows.find((row) => WAITING.has(row.state));
    return el("go").disabled && holder ? formLines.get(holder).buttons.querySelector("button") : el("go");
  };

  // Leave the review step for the panel `next`, by any way: Back, "Back to
  // the form", a tab of the page, the start of the analysis or a refused
  // analysis. The review sends its unsaved edit. To the form, the page goes
  // back to the entry before the step, so no two entries in a row are the
  // form, and `formFocus` takes the focus after the draw. Another panel
  // writes its own address over the step's entry and keeps the focus.
  const leave = (next = "description-panel") => {
    if (!stepOpen) return;
    stepOpen = false;
    closeReview(true);
    const onStep = history.state?.step === "review";
    if (next === "description-panel") {
      if (onStep) history.back();
      if (typeof workspace !== "undefined") workspace.showPanel(next);
    } else if (onStep) history.replaceState(null, "", "/");
    draw();
    if (next === "description-panel") formFocus().focus();
    left();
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
      if (!stepOpen && !started) openStep(false);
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
    if (row.source === "direct" && row.readingId) request("DELETE", directUrl(row), undefined, "");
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

  // The service takes one image upload of an account at a time, so each
  // image of the form waits for the upload before it.
  let uploads = Promise.resolve();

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
    const sent = uploads.then(() => sendDirect(row, file));
    uploads = sent.catch(() => {});
    await sent;
  };

  // Read the image of `row` and send it. A row that a Remove took from the
  // list sends nothing.
  const sendDirect = async (row, file) => {
    if (!rows.includes(row)) return;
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
    const added = await request("POST", "/workspace/readings", { name: file.name, data },
      "The service did not take the image. Remove it and try again.");
    if (!rows.includes(row)) {
      if (added.body) request("DELETE", `/workspace/readings/${encodeURIComponent(added.body.id)}`, undefined, "");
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
    // `problem` shows a line in the form's problem area.
    init({ onChange, hasMermaid, start, ready, ended, onLeave, problem }) {
      changed = onChange;
      mermaid = hasMermaid;
      startAnalysis = start;
      canEnter = ready;
      sessionEnded = ended;
      left = onLeave;
      formLine = problem;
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
    leave,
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
        } else {
          // The list does not say whether the last reading failed, so the
          // row asks the file's state.
          setState(row, "checking");
          askRow(row).then(settle);
        }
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
      return Promise.all(rows.map(askRow)).then(() => {
        draw();
        schedule();
      });
    },
    // The shape of one kept row, so a kept form of another shape is dropped.
    isKept: (each) => each && (each.source === "direct" || each.source === "files")
      && typeof each.name === "string"
      && (each.fileId === null || typeof each.fileId === "string")
      && (each.readingId === null || typeof each.readingId === "string"),
  };
})();
