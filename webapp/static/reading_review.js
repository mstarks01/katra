// The review of one reading row (ADR 0164): it mounts the reading editor on
// the row, saves the edits of a draft as the person makes them, and confirms
// the reading. The Files review page and the analysis form both use it, so
// each edit and each confirm takes one path to the server. The server checks
// each reading again and stays the authority: a refusal goes to `problem` as
// text.
//
//   const review = mountReadingReview(host, row, {
//     url, typeNouns, limits, imageUrl, imageFile, confirmNote, categories,
//     problem, notice, busy, confirmed, sessionEnded, edited });
//   review.close().then(({ save, confirm, dropped }) => ...);
//   review.holdsEdit();
//   review.destroy();
//
// - row: a reading row as the service answers it (webapp.image_files.reading_view);
// - url: the address of the row: an edit is PUT url, a confirm POST url/confirm;
// - imageUrl or imageFile: the image for the thumbnail of the editor;
// - confirmNote: a line above the Confirm button, or null;
// - categories: the tables of threat categories that the editor shows for
//   the type of the selected element, as mountReadingEditor takes them.
//   None by default;
// - problem(text) and notice(text): show a line, or clear it with "";
// - busy(state): called with true while a confirm runs, and false after it;
// - confirmed(row, { dropped }): called with the confirmed row; `dropped` is
//   true where the review was closed and held an edit newer than the
//   confirm, which the confirm did not hold;
// - sessionEnded(): called on a 401 of a save or a confirm, so the page can
//   keep its form and go to the login. The review then drops its unsaved
//   edit, because no request can succeed. Nothing by default;
// - edited(): called after each edit. Nothing by default.
//
// holdsEdit() gives whether the review holds an edit that the service did
// not keep yet: an edit of a draft before its save, or an edit of a
// confirmed reading before a confirm that the service accepts.
//
// close() sends the unsaved edit of a draft once no confirm is in flight.
// Its promise gives, once the save ends: `save`, the error of that save, or
// ""; `confirm`, the refusal of a confirm that answers after the close, or
// ""; and `dropped`, whether a confirm that the service accepted after the
// close left an edit that the confirm did not hold. destroy() drops the
// unsaved edit. After either, a confirm that answers still calls
// confirmed(row), and no answer changes a line or the editor.

// A request to the service. A failed one gives the server's message, or
// `fallback` where the answer is not the service's JSON.
async function readingRequest(method, url, body, fallback) {
  try {
    const answer = await fetch(url, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!answer.ok) return { error: await messageOf(answer, fallback), status: answer.status };
    return { body: answer.status === 204 ? null : await jsonOf(answer) };
  } catch {
    return { error: "The connection was interrupted. Try again." };
  }
}

function mountReadingReview(host, row, {
  url, typeNouns, limits, imageUrl, imageFile, confirmNote, categories = [], problem, notice, busy, confirmed,
  sessionEnded = () => {}, edited = () => {},
}) {
  // The time that the review waits after an edit before it saves the draft.
  const SAVE_DELAY_MS = 600;
  let saveTimer = null;
  let unsaved = null;
  let confirming = false;
  // The saves of the review, while one is in flight. The review sends one
  // save at a time, so the service stores the edits in the order of the
  // person's edits, and the newest edit stays.
  let saving = null;
  // Whether the review is closed or destroyed: the answer of a save or of a
  // confirm then changes no line and no list of the editor.
  let closed = false;
  // The count of saves sent and stopped: only the answer to the last save or
  // to the confirm may change the problem line or the editor's lists.
  let saves = 0;

  // A 401: no request can succeed, so the review drops its unsaved edit and
  // sends no save of it.
  const endSession = () => {
    unsaved = null;
    sessionEnded();
  };

  const stopSave = () => {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
    unsaved = null;
    saves += 1;
  };

  // Send the unsaved edit, and each edit that the person makes during that
  // save, one at a time. The answer is the last save's error, or "". While
  // a confirm is in flight, no save goes: the confirm would write its older
  // reading over it, or the draft would be gone. The edit waits for the
  // answer of the confirm. A refusal leaves the edit to the next save, and
  // an acceptance makes the review hold a confirmed reading, which takes no
  // save.
  const sendSaves = async () => {
    let error = "";
    while (unsaved && row.state === "draft" && !confirming) {
      const dfd = unsaved;
      unsaved = null;
      const sent = ++saves;
      const saved = await readingRequest("PUT", url, { dfd }, "The service did not save the edit.");
      if (saved.status === 401) endSession();
      // A confirm or a destroy stopped the saves.
      if (sent !== saves) return "";
      error = saved.error || "";
      // A newer edit waits: its save sends the whole reading again, so its
      // answer, not this one, tells the person the outcome.
      if (unsaved || closed) continue;
      if (error) {
        problem(error);
        continue;
      }
      problem("");
      // The server decides each origin. With no newer save sent and no edit
      // waiting, the editor's lists are the ones it saved, in the same order.
      editor.takeOrigins(saved.body.dfd);
    }
    return error;
  };

  const saveDraft = () => {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
    if (!saving) saving = sendSaves().finally(() => { saving = null; });
    return saving;
  };

  const onChange = (dfd) => {
    unsaved = dfd;
    edited();
    if (row.state !== "draft") {
      notice("The service keeps your edits of a confirmed reading when you confirm it.");
      return;
    }
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(saveDraft, SAVE_DELAY_MS);
  };

  // The confirm in flight, or a resolved promise. It gives what the close
  // tells of a confirm that answers after the close: its refusal, or "", and
  // whether the service accepted it with a newer edit in the review.
  const NOTHING_TO_TELL = { confirm: "", dropped: false };
  let confirmation = Promise.resolve(NOTHING_TO_TELL);

  const onConfirm = (dfd) => {
    if (!confirming) confirmation = sendConfirm(dfd);
  };

  const sendConfirm = async (dfd) => {
    stopSave();
    const sent = saves;
    confirming = true;
    busy(true);
    const done = await readingRequest("POST", `${url}/confirm`, { dfd }, "The service did not confirm the reading.");
    // A refused confirm kept no edit: the edit waits again for the next
    // confirm, or, for a draft, for its save.
    if (done.status === 401) endSession();
    else if (done.error && sent === saves && !unsaved) unsaved = dfd;
    // The review now holds the confirmed reading: a newer edit waits for
    // its confirm, as each edit of a confirmed reading does.
    if (!done.error) row = done.body;
    confirming = false;
    busy(false);
    if (closed) {
      if (done.error) return { confirm: done.error, dropped: false };
      const dropped = unsaved !== null;
      confirmed(done.body, { dropped });
      return { confirm: "", dropped };
    }
    // The problem line shows the refusal, so the close does not give it.
    if (done.error) {
      problem(done.error);
      return NOTHING_TO_TELL;
    }
    problem("");
    if (sent === saves && !unsaved) editor.takeOrigins(done.body.dfd);
    confirmed(done.body, { dropped: false });
    return NOTHING_TO_TELL;
  };

  const editor = mountReadingEditor(host, row.dfd, {
    typeNouns, limits, imageUrl, imageFile, confirmNote, categories, onChange, onConfirm,
  });
  return {
    // Close the review. Once no confirm is in flight, send the unsaved edit
    // of a draft, and give the outcome, as the comment at the top says.
    close() {
      closed = true;
      editor.destroy();
      return confirmation.then(async ({ confirm, dropped }) => ({ save: await saveDraft(), confirm, dropped }));
    },
    holdsEdit: () => unsaved !== null,
    // Remove the review and drop the unsaved edit.
    destroy() {
      closed = true;
      stopSave();
      editor.destroy();
    },
  };
}
