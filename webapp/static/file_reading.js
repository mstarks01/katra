// The review page of an image file in Files (ADR 0164). It mounts the review
// of reading_review.js on the file's draft, or on its confirmed reading where
// the file holds no draft.
(() => {
  const el = (id) => document.getElementById(id);
  const file = JSON.parse(el("reading_file").textContent);
  const base = `/workspace/files/${encodeURIComponent(file.id)}/readings`;
  const imageUrl = `/workspace/files/${encodeURIComponent(file.id)}/image`;

  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };
  let review = null;
  let shown = null;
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

  const load = async () => {
    const listed = await readingRequest("GET", base, undefined, "Could not load the readings. Reload the page.");
    if (listed.error) {
      show("reading-problem", listed.error);
      return;
    }
    show("reading-notice", "");
    draw(listed.body || []);
  };

  el("read-again").addEventListener("click", async () => {
    if (busy) return;
    setBusy(true);
    show("reading-problem", "");
    show("reading-notice", "The model reads the image. This can take a minute.");
    const read = await readingRequest("POST", base, undefined, "The service did not read the image again.");
    setBusy(false);
    if (read.error) {
      show("reading-notice", "");
      show("reading-problem", read.error);
      return;
    }
    await load();
    show("reading-notice", "The new reading is a draft. The confirmed reading stays in use until you confirm the draft.");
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
