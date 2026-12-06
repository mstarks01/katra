// The review page of an image file in Files (ADR 0164). It mounts the reading
// editor on the file's draft, or on its confirmed reading where the file holds
// no draft. The edits of a draft go to the server as the person makes them; the
// edits of a confirmed reading go with its confirm. The server checks each
// reading again and stays the authority: the page shows its refusal as text.
(() => {
  const el = (id) => document.getElementById(id);
  const file = JSON.parse(el("reading_file").textContent);
  const base = `/workspace/files/${encodeURIComponent(file.id)}/readings`;
  const imageUrl = `/workspace/files/${encodeURIComponent(file.id)}/image`;
  // The time that the page waits after an edit before it saves the draft.
  const SAVE_DELAY_MS = 600;

  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };
  let editor = null;
  let shown = null;
  let saveTimer = null;
  let unsaved = null;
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

  // A failed request shows the server's message, or the fallback where the
  // answer is not the service's JSON.
  const send = async (method, url, body, fallback) => {
    try {
      const answer = await fetch(url, {
        method,
        headers: body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (!answer.ok) return { error: await messageOf(answer, fallback) };
      return { body: answer.status === 204 ? null : await jsonOf(answer) };
    } catch {
      return { error: "The connection was interrupted. Reload the page." };
    }
  };

  const saveDraft = async () => {
    saveTimer = null;
    if (!unsaved || !shown || shown.state !== "draft") return;
    const dfd = unsaved;
    unsaved = null;
    const saved = await send("PUT", `${base}/${encodeURIComponent(shown.id)}`, { dfd }, "The service did not save the edit.");
    if (saved.error) show("reading-problem", saved.error);
    else if (!unsaved) show("reading-problem", "");
  };

  const onChange = (dfd) => {
    unsaved = dfd;
    if (shown.state !== "draft") {
      show("reading-notice", "The service keeps your edits of a confirmed reading when you confirm it.");
      return;
    }
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(saveDraft, SAVE_DELAY_MS);
  };

  const onConfirm = async (dfd) => {
    if (busy || !shown) return;
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
    unsaved = null;
    setBusy(true);
    const done = await send("POST", `${base}/${encodeURIComponent(shown.id)}/confirm`, { dfd }, "The service did not confirm the reading.");
    setBusy(false);
    if (done.error) {
      show("reading-problem", done.error);
      return;
    }
    show("reading-problem", "");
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
    if (editor) editor.destroy();
    editor = null;
    el("reading-host").replaceChildren();
    if (!shown) return;
    editor = mountReadingEditor(el("reading-host"), shown.dfd, {
      typeNouns: file.type_nouns,
      limits: file.limits,
      imageUrl,
      onChange,
      onConfirm,
    });
  };

  const load = async () => {
    const listed = await send("GET", base, undefined, "Could not load the readings. Reload the page.");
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
    const read = await send("POST", base, undefined, "The service did not read the image again.");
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
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
    unsaved = null;
    setBusy(true);
    const gone = await send("DELETE", `${base}/${encodeURIComponent(shown.id)}`, undefined, "The service did not discard the draft.");
    setBusy(false);
    if (gone.error) {
      show("reading-problem", gone.error);
      return;
    }
    show("reading-problem", "");
    await load();
    show("reading-notice", "The draft is discarded.");
  });

  load();
})();
