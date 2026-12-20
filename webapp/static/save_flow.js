// The save of a page of changes: a check that writes nothing, a confirmation
// of what the check found, then the save. `saveFlow.write` is the one-step
// write of a page. Each failure sentence of a save is here. A failure is a
// list of errors, each `{message}` with the `key` of a row where the service
// names one. The script reads dom.js, service_answer.js, recent_login.js and
// confirm_dialog.js.
const saveFlow = (() => {
  // The label of the save button when no save runs.
  const SAVE_LABEL = "Check and save";
  // The message where a request got no answer from the app.
  const NO_APP_ANSWER = "The app did not answer. Check that it runs, then try again.";
  // The message of an error with no message of its own.
  const INVALID_SETTING = "A setting is not valid.";
  const UNREAD_CHECK = "The page could not read the answer of the check. Try again.";
  const UNREAD_SAVE = "The page could not read the answer of the app. Reload the page to see whether the save landed.";

  // The errors of a refused answer: each error that the answer lists, or its
  // message, or a sentence with its status.
  const refusalErrors = (payload, status) => (Array.isArray(payload?.errors) && payload.errors.length
    ? payload.errors
    : [{ message: refusalMessage(payload) ?? `The save failed with status ${status}.` }]);

  // Shows `errors` in the box with the ID "save-errors" under `title`, after
  // `lead` where a page gives one, and shows the save bar.
  const showErrors = (title, errors, lead = null) => {
    const listed = errors.length ? h("ul", {}, errors.map((entry) => h("li", {}, refusalMessage(entry) ?? INVALID_SETTING))) : null;
    el("save-errors").replaceChildren(h("b", {}, title), ...[lead, listed].filter(Boolean));
    el("save-errors").hidden = false;
    el("save-bar").hidden = false;
  };

  // Asks the person to confirm the changes `items` (each a list item) that
  // the check passed, and each stored key that the save deletes, which the
  // person ticks before the save runs.
  const confirmChanges = (items, checked) => {
    const deletes = checked.deletions.length > 0;
    return confirmAction({
      title: items.length === 1 ? "Save 1 change?" : `Save ${items.length} changes?`,
      body: "Each change shows its value now and its value after the save. The changes save together, or none of them saves.",
      details: [h("ul", { class: "save-changes-list" }, items),
        deletes ? h("ul", { class: "save-deletions" }, checked.deletions.map((item) => h("li", { class: "warning" }, item.words))) : null].filter(Boolean),
      checks: checked.deletions.map((item) => `Delete the saved ${item.label}`),
      final: deletes ? "You cannot undo the deletion of a key." : "",
      action: deletes ? "Save and delete" : "Save",
      danger: deletes,
    });
  };

  // Sends `init` to `url`. The answer, or null where the app did not answer,
  // after `unanswered` runs. The scripts of the Settings, Frameworks,
  // Sign-in, Accounts, Account, Audit, own account and Sessions pages send
  // each request through it, or through `fetched`, `post`, `write` or `run`.
  const sent = async (url, init, unanswered) => {
    try {
      return await fetch(url, init);
    } catch {
      unanswered();
      return null;
    }
  };

  // Sends `init` to `url`. The answer, or null where the app did not answer,
  // after the box with the ID `box` shows NO_APP_ANSWER.
  const fetched = (url, init, box) => sent(url, init, () => show(box, NO_APP_ANSWER));

  // Posts `body` to `url` as JSON. Null where the app did not answer, after
  // `refused` shows it.
  const post = (url, body, refused) => sent(
    url,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
    () => refused([{ message: NO_APP_ANSWER }]),
  );

  // Checks `body` at `checkUrl`, asks the person to confirm, and saves it at
  // `saveUrl`. The page gives:
  // - `button`, the save button, whose label names the step;
  // - `busy(on)`, which turns the page off while the save runs and back on;
  // - `readsCheck(checked)`, whether the answer of the check holds the fields
  //   that the page reads, beside `deletions`;
  // - `items(checked)`, the list items of the confirmation;
  // - `readsSave(payload)`, whether the answer of the save holds what the
  //   page reads;
  // - `saved(payload)` and `refused(errors)`;
  // - `again`, which runs the save again after a login (recent_login.js).
  // The save hides the box with the ID "save-errors" before it starts, and
  // `refused` shows it again. The save sends the body that the confirmation
  // showed, and names each key that the person confirmed it deletes.
  const run = async ({ button, busy, checkUrl, saveUrl, body, readsCheck, items, readsSave, saved, refused, again }) => {
    el("save-errors").hidden = true;
    busy(true);
    button.textContent = "Checking…";
    let cancelled = false;
    try {
      const checkResponse = await post(checkUrl, body, refused);
      if (!checkResponse || await recentLogin.refused(checkResponse, again)) return;
      const checked = await jsonOf(checkResponse);
      if (!checkResponse.ok) {
        refused(refusalErrors(checked, checkResponse.status));
        return;
      }
      if (!Array.isArray(checked?.deletions) || !readsCheck(checked)) {
        refused([{ message: UNREAD_CHECK }]);
        return;
      }
      button.textContent = SAVE_LABEL;
      if (!(await confirmChanges(items(checked), checked))) {
        cancelled = true;
        return;
      }
      button.textContent = "Saving…";
      const response = await post(saveUrl, { ...body, confirmed_deletions: checked.deletions.map((item) => item.variable) }, refused);
      if (!response || await recentLogin.refused(response, again)) return;
      const payload = await jsonOf(response);
      if (!response.ok) {
        refused(refusalErrors(payload, response.status));
        return;
      }
      if (!readsSave(payload)) {
        refused([{ message: UNREAD_SAVE }]);
        return;
      }
      saved(payload);
    } finally {
      button.textContent = SAVE_LABEL;
      busy(false);
      // A cancelled confirmation gives the focus back to the button that opened it.
      if (cancelled) button.focus();
    }
  };

  // Sends one write of `init` to `url`, after it empties the box with the ID
  // `box`. An old login offers the passkey confirm, which runs `again`. A
  // refusal shows its message, or `fallback`, in the box. The answer of a
  // write that passed, or null. Where the app did not answer, the box shows
  // NO_APP_ANSWER.
  const write = async (url, init, box, fallback, again) => {
    show(box, "");
    const answer = await fetched(url, init, box);
    if (!answer || await recentLogin.refused(answer, again)) return null;
    if (!answer.ok) {
      show(box, await messageOf(answer, fallback));
      return null;
    }
    return answer;
  };

  return { NO_APP_ANSWER, INVALID_SETTING, showErrors, run, write, fetched, sent };
})();
