// The review of one reading row (ADR 0164): it mounts the reading editor on
// the row, saves the edits of a draft as the person makes them, and confirms
// the reading. The Files review page and the analysis form both use it, so
// each edit and each confirm takes one path to the server. The server checks
// each reading again and stays the authority: a refusal goes to `problem` as
// text.
//
//   const review = mountReadingReview(host, row, {
//     url, typeNouns, limits, imageUrl, imageFile, confirmNote,
//     problem, notice, busy, confirmed });
//   review.destroy();
//
// - row: a reading row as the service answers it (webapp.image_files.reading_view);
// - url: the address of the row: an edit is PUT url, a confirm POST url/confirm;
// - imageUrl or imageFile: the image for the thumbnail of the editor;
// - confirmNote: a line above the Confirm button, or null;
// - problem(text) and notice(text): show a line, or clear it with "";
// - busy(state): called with true while a confirm runs, and false after it;
// - confirmed(row): called with the confirmed row.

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
  url, typeNouns, limits, imageUrl, imageFile, confirmNote, problem, notice, busy, confirmed,
}) {
  // The time that the review waits after an edit before it saves the draft.
  const SAVE_DELAY_MS = 600;
  let saveTimer = null;
  let unsaved = null;
  let confirming = false;
  // The count of saves sent and stopped: only the answer to the last save or
  // to the confirm may change the problem line or the editor's lists.
  let saves = 0;

  const stopSave = () => {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
    unsaved = null;
    saves += 1;
  };

  const saveDraft = async () => {
    saveTimer = null;
    if (!unsaved || row.state !== "draft") return;
    const dfd = unsaved;
    unsaved = null;
    const sent = ++saves;
    const saved = await readingRequest("PUT", url, { dfd }, "The service did not save the edit.");
    // A newer save or the confirm sends the whole reading again, so its
    // answer, not this one, tells the person the outcome.
    if (sent !== saves) return;
    if (saved.error) {
      problem(saved.error);
      return;
    }
    if (unsaved) return;
    problem("");
    // The server decides each origin. With no newer save sent and no edit
    // waiting, the editor's lists are the ones it saved, in the same order.
    editor.takeOrigins(saved.body.dfd);
  };

  const onChange = (dfd) => {
    unsaved = dfd;
    if (row.state !== "draft") {
      notice("The service keeps your edits of a confirmed reading when you confirm it.");
      return;
    }
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(saveDraft, SAVE_DELAY_MS);
  };

  const onConfirm = async (dfd) => {
    if (confirming) return;
    stopSave();
    const sent = saves;
    confirming = true;
    busy(true);
    const done = await readingRequest("POST", `${url}/confirm`, { dfd }, "The service did not confirm the reading.");
    confirming = false;
    busy(false);
    if (done.error) {
      problem(done.error);
      return;
    }
    problem("");
    if (sent === saves && !unsaved) editor.takeOrigins(done.body.dfd);
    confirmed(done.body);
  };

  const editor = mountReadingEditor(host, row.dfd, {
    typeNouns, limits, imageUrl, imageFile, confirmNote, onChange, onConfirm,
  });
  return {
    destroy() {
      stopSave();
      editor.destroy();
    },
  };
}
