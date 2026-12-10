// The review page of an image file in Files (ADR 0164). The page starts the
// first reading of a stored image when it opens, shows "Reading" until the
// reading ends, and then mounts the review of reading_review.js on the
// file's draft, or on its confirmed reading where the file holds no draft.
// A file that holds a reading keeps it: the page reads it again only on
// "Read again". Each state of the file's reading (unread, reading, failed,
// read) comes from the server. The failure of the last reading shows beside
// the file's readings, and the page then shows "Read again" only where the
// server's `retry` field is true.
(() => {
  const el = (id) => document.getElementById(id);
  const file = JSON.parse(el("reading_file").textContent);
  const fileBase = `/workspace/files/${encodeURIComponent(file.id)}`;
  const base = `${fileBase}/readings`;
  const imageUrl = `${fileBase}/image`;
  // How long the page waits between two asks for the state of a reading.
  const ASK_EVERY_MS = 1500;
  const READING_WORDS = "The model reads the image. This can take a minute.";
  const NO_RETRY_WORDS = "This image has no reading. A second reading gives the same result, so delete the file in Files or upload another image.";

  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };
  let review = null;
  let shown = null;
  let hasConfirmed = false;
  let busy = false;

  // The words of each state of the file's readings.
  const stateWords = (draft, confirmed) => {
    if (draft && confirmed) return "This is a draft beside the confirmed reading. Analyses use the confirmed reading until you confirm this draft.";
    if (draft) return "This reading is a draft. Confirm it before an analysis can use it.";
    if (confirmed) return "This reading is confirmed, and analyses use it. To change it, edit it here and confirm it again.";
    return "This image has no reading. Select Read again to read it.";
  };
  const factWords = (row) => {
    const [sw, sh] = row.source_size;
    const [tw, th] = row.sent_size;
    const shrunk = sw !== tw || sh !== th ? ` · shrunk from ${sw} × ${sh} to ${tw} × ${th}` : "";
    return `Read by ${row.model}${shrunk}`;
  };

  const setBusy = (state) => {
    busy = state;
    el("read-again").disabled = state;
    el("discard-draft").disabled = state;
  };

  const onConfirmed = async () => {
    await load();
    show("reading-notice", "The reading is confirmed. Each later analysis that uses this file uses it.");
  };

  const draw = (rows) => {
    const confirmed = rows.find((row) => row.state === "confirmed") || null;
    const draft = rows.find((row) => row.state === "draft") || null;
    shown = draft || confirmed;
    hasConfirmed = Boolean(confirmed);
    el("reading-state").textContent = stateWords(draft, confirmed);
    el("reading-facts").textContent = shown ? factWords(shown) : "";
    el("discard-draft").hidden = !draft;
    if (review) review.destroy();
    review = null;
    el("reading-host").replaceChildren();
    if (!shown) return;
    review = mountReadingReview(el("reading-host"), shown, {
      url: `${base}/${encodeURIComponent(shown.id)}`,
      typeNouns: file.type_nouns,
      limits: file.limits,
      imageUrl,
      problem: (text) => show("reading-problem", text),
      notice: (text) => show("reading-notice", text),
      busy: setBusy,
      confirmed: onConfirmed,
    });
  };

  // The notice that the next draw shows, once the reading ends.
  let after = "";
  // Whether the page shows a failed reading: its "Read again" then reads
  // only a failed image, so a page that another tab made stale reads no
  // second time.
  let failed = false;

  // Show the state of the file's reading. A stored image starts its first
  // reading; a reading in progress asks again after ASK_EVERY_MS.
  const showState = async (view) => {
    failed = view.state === "failed";
    if (view.state === "unread") {
      const started = await readingRequest("POST", `${fileBase}/read`, undefined, "The service did not start the reading.");
      if (started.error) {
        show("reading-problem", started.error);
        draw([]);
        return;
      }
      await showState(started.body);
      return;
    }
    if (view.state === "reading") {
      setBusy(true);
      show("reading-problem", "");
      show("reading-notice", READING_WORDS);
      if (!review) draw(view.readings);
      setTimeout(load, ASK_EVERY_MS);
      return;
    }
    setBusy(false);
    show("reading-notice", "");
    draw(view.readings);
    el("read-again").hidden = view.retry === false;
    if (view.state === "failed") {
      if (view.retry !== true) el("reading-state").textContent = NO_RETRY_WORDS;
      show("reading-problem", refusalMessage(view) ?? "The service did not read the image.");
      return;
    }
    // The last "Read again" of a file that holds a reading failed.
    const lastFailure = refusalMessage(view);
    if (lastFailure) show("reading-problem", `The last reading again failed: ${lastFailure}`);
    show("reading-notice", after);
    after = "";
  };

  const load = async () => {
    const listed = await readingRequest("GET", base, undefined, "Could not load the readings. Reload the page.");
    if (listed.error) {
      show("reading-problem", listed.error);
      return;
    }
    await showState(listed.body);
  };

  el("read-again").addEventListener("click", async () => {
    if (busy) return;
    setBusy(true);
    show("reading-problem", "");
    const url = failed ? `${fileBase}/read-again` : base;
    const read = await readingRequest("POST", url, undefined, "The service did not read the image again.");
    if (read.error) {
      setBusy(false);
      show("reading-problem", read.error);
      return;
    }
    if (hasConfirmed) after = "The new reading is a draft. The confirmed reading stays in use until you confirm the draft.";
    await showState(read.body);
  });

  el("discard-draft").addEventListener("click", async () => {
    if (busy || !shown || shown.state !== "draft") return;
    const sure = await confirmAction({
      title: "Discard the draft?",
      body: "The delete removes the draft reading and each edit in it.",
      keep: "A confirmed reading of the file stays in use.",
      action: "Discard the draft",
    });
    if (!sure || busy || !shown || shown.state !== "draft") return;
    if (review) review.destroy();
    review = null;
    setBusy(true);
    const gone = await readingRequest("DELETE", `${base}/${encodeURIComponent(shown.id)}`, undefined, "The service did not discard the draft.");
    setBusy(false);
    if (gone.error) {
      await load();
      show("reading-problem", gone.error);
      return;
    }
    show("reading-problem", "");
    await load();
    show("reading-notice", "The draft is discarded.");
  });

  load();
})();
