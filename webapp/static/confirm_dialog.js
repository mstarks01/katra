// The one confirmation of an action that deletes or ends something saved.
// `confirmAction` asks in a modal dialog and resolves true when the person
// chooses the action, and false on Cancel or Escape. `title` names the
// object, `body` says what ends, the optional `keep` says what stays, and
// `action` is the label of the danger button. The button that keeps things as
// they are, `cancel` ("Cancel" by default), comes first and has the focus; the
// action comes last. The dialog states `final`, by default that the action
// cannot be undone. Each value reaches the dialog as a text node, never as
// markup.
// The optional `details` are elements that the caller builds, shown after the
// body. Each label of `checks` is a checkbox that the person must tick before
// the action button turns on. `danger: false` shows the action button as
// primary: use it for an action that deletes nothing.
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
      "confirm-action-body confirm-action-details confirm-action-keep confirm-action-final");
    parts = {
      title: node("h2", "confirm-action-title"),
      body: node("p", "confirm-action-body"),
      details: node("div", "confirm-action-details"),
      checks: node("div", undefined, "confirm-checks"),
      keep: node("p", "confirm-action-keep", "muted"),
      final: node("p", "confirm-action-final"),
      cancel: node("button"),
      go: node("button"),
    };
    parts.cancel.type = parts.go.type = "button";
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
    dialog.append(parts.title, parts.body, parts.details, parts.checks, parts.keep, parts.final, actions);
    document.body.append(dialog);
  };

  // A checkbox with its label, which turns the action on once each box of
  // the question is ticked.
  const checkbox = (label) => {
    const box = document.createElement("input");
    box.type = "checkbox";
    const line = document.createElement("label");
    line.append(box, document.createTextNode(` ${label}`));
    box.addEventListener("change", () => {
      parts.go.disabled = [...parts.checks.querySelectorAll("input")].some((item) => !item.checked);
    });
    return line;
  };

  return ({title, body, keep = "", action, details = [], checks = [], final = "You cannot undo this.", danger = true, cancel = "Cancel"}) => new Promise((resolve) => {
    if (!dialog) build();
    settle(false);
    parts.title.textContent = title;
    parts.body.textContent = body;
    parts.details.replaceChildren(...details);
    parts.checks.replaceChildren(...checks.map(checkbox));
    parts.keep.textContent = keep;
    parts.keep.hidden = !keep;
    parts.final.textContent = final;
    parts.final.hidden = !final;
    parts.cancel.textContent = cancel;
    parts.go.textContent = action;
    parts.go.className = danger ? "danger" : "primary";
    parts.go.disabled = checks.length > 0;
    pending = resolve;
    if (!dialog.open) dialog.showModal();
    parts.cancel.focus();
  });
})();
