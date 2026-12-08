// The one confirmation of an action that deletes or ends something saved.
// `confirmAction` asks in a modal dialog and resolves true when the person
// chooses the action, and false on Cancel or Escape. `title` names the
// object, `body` says what ends, the optional `keep` says what stays, and
// `action` is the label of the danger button. Cancel comes first and has the
// focus; the action comes last. The dialog states that the action cannot be
// undone. Each value reaches the dialog as a text node, never as markup.
const confirmAction = (() => {
  let dialog = null;
  let parts = null;

  const build = () => {
    const node = (tag, id, className) => {
      const item = document.createElement(tag);
      if (id) item.id = id;
      if (className) item.className = className;
      return item;
    };
    dialog = node("dialog", "confirm-action", "confirm-dialog");
    dialog.setAttribute("aria-labelledby", "confirm-action-title");
    dialog.setAttribute("aria-describedby", "confirm-action-body");
    parts = {
      title: node("h2", "confirm-action-title"),
      body: node("p", "confirm-action-body"),
      keep: node("p", undefined, "muted"),
      cancel: node("button"),
      go: node("button", undefined, "danger"),
    };
    const final = node("p");
    final.textContent = "You cannot undo this.";
    parts.cancel.type = parts.go.type = "button";
    parts.cancel.textContent = "Cancel";
    parts.cancel.addEventListener("click", () => dialog.close(""));
    parts.go.addEventListener("click", () => dialog.close("go"));
    const actions = node("div", undefined, "dialog-actions");
    actions.append(parts.cancel, parts.go);
    dialog.append(parts.title, parts.body, parts.keep, final, actions);
    document.body.append(dialog);
  };

  return ({title, body, keep = "", action}) => new Promise((resolve) => {
    if (!dialog) build();
    if (dialog.open) {
      resolve(false);
      return;
    }
    parts.title.textContent = title;
    parts.body.textContent = body;
    parts.keep.textContent = keep;
    parts.keep.hidden = !keep;
    parts.go.textContent = action;
    dialog.returnValue = "";
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "go"), {once: true});
    dialog.showModal();
    parts.cancel.focus();
  });
})();
