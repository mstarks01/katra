// The one confirmation of an action that deletes or ends something saved.
// `confirmAction` asks in a modal dialog and resolves true when the person
// chooses the action, and false on Cancel or Escape. `title` names the
// object, `body` says what ends, the optional `keep` says what stays, and
// `action` is the label of the danger button. Cancel comes first and has the
// focus; the action comes last. The dialog states that the action cannot be
// undone. Each value reaches the dialog as a text node, never as markup.
// Each question resolves once: a new question resolves the open one false.
const confirmAction = (() => {
  let dialog = null;
  let parts = null;
  // The resolver of the open question, or null.
  let pending = null;

  const settle = (answer) => {
    const resolve = pending;
    pending = null;
    if (resolve) resolve(answer);
  };

  const build = () => {
    const node = (tag, id, className) => {
      const item = document.createElement(tag);
      if (id) item.id = id;
      if (className) item.className = className;
      return item;
    };
    dialog = node("dialog", "confirm-action", "confirm-dialog");
    dialog.setAttribute("aria-labelledby", "confirm-action-title");
    dialog.setAttribute("aria-describedby",
      "confirm-action-body confirm-action-keep confirm-action-final");
    parts = {
      title: node("h2", "confirm-action-title"),
      body: node("p", "confirm-action-body"),
      keep: node("p", "confirm-action-keep", "muted"),
      cancel: node("button"),
      go: node("button", undefined, "danger"),
    };
    const final = node("p", "confirm-action-final");
    final.textContent = "You cannot undo this.";
    parts.cancel.type = parts.go.type = "button";
    parts.cancel.textContent = "Cancel";
    // A button answers at once, so a question opened before the close event
    // keeps its own answer.
    parts.cancel.addEventListener("click", () => {
      settle(false);
      dialog.close();
    });
    parts.go.addEventListener("click", () => {
      settle(true);
      dialog.close();
    });
    // Escape closes the dialog with no button. A close event that arrives
    // after a new question opened the dialog again is not an answer to it.
    dialog.addEventListener("close", () => {
      if (!dialog.open) settle(false);
    });
    const actions = node("div", undefined, "dialog-actions");
    actions.append(parts.cancel, parts.go);
    dialog.append(parts.title, parts.body, parts.keep, final, actions);
    document.body.append(dialog);
  };

  return ({title, body, keep = "", action}) => new Promise((resolve) => {
    if (!dialog) build();
    settle(false);
    parts.title.textContent = title;
    parts.body.textContent = body;
    parts.keep.textContent = keep;
    parts.keep.hidden = !keep;
    parts.go.textContent = action;
    pending = resolve;
    if (!dialog.open) dialog.showModal();
    parts.cancel.focus();
  });
})();
