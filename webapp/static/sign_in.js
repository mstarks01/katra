// The Sign-in page (ADRs 0137, 0144, 0150, 0154): each identity source with
// its state and its actions, the test login and the claims that it showed,
// the form of an OIDC source, and the session timeouts. Each value the server
// sends reaches the page as a text node, never as markup. The client secret
// never comes back.
//
// The form shows a field only where another value asks for it: the "Logs
// people in" switch, a pasted client file, the group claim and the MFA rule.
// The server checks each combination again, and the form sends no hidden
// field. The session timeouts wait in the save bar, and one save sends them
// through /sign-in/sessions/check, the confirmation and /sign-in/sessions.
(() => {
  // The label of the save button when no save runs.
  const SAVE_LABEL = "Check and save";
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  let data = {sources: []};
  // The source that the form edits, or null for a new source.
  let editing = null;
  // The "Logs people in" value that the form opened with.
  let openedLogsIn = true;
  // Whether the form's save was refused for an old login: the dialog closes,
  // and its values wait for the confirm.
  let formRefused = false;
  // The session timeouts as the server sent them, and each unsaved value by key.
  let sessions = null;
  const timeoutChanges = new Map();
  let saving = false;

  function h(tag, attrs = {}, ...children) {
    const element = document.createElement(tag);
    for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, value);
    for (const child of children.flat()) {
      if (child == null) continue;
      element.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return element;
  }
  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };
  const day = (iso) => (iso ? new Date(iso).toLocaleDateString() : "never");
  const button = (text, act, className) => {
    const item = h("button", className ? {type: "button", class: className} : {type: "button"}, text);
    item.addEventListener("click", act);
    return item;
  };
  // A button that puts ``text`` on the clipboard, for a value that the
  // administrator registers at the provider.
  const copyButton = (text, label) => {
    const item = button("Copy", async () => {
      try {
        await navigator.clipboard.writeText(text);
        item.textContent = "Copied";
      } catch {
        item.textContent = "Copy failed: select the text";
      }
    }, "copy");
    item.setAttribute("aria-label", `Copy the ${label}`);
    return item;
  };
  const linkButton = (text, label, act) => {
    const item = button(text, act, "link-button");
    item.setAttribute("aria-label", label);
    return item;
  };
  const sourcePath = (source) => `/identity-sources/${encodeURIComponent(source.id)}`;

  // Send one write; a refusal shows its message in the problem box of the
  // sources.
  const write = async (method, path, body) => {
    show("sources-problem", "");
    const answer = await fetch(path, {method, headers: send,
      body: body === undefined ? undefined : JSON.stringify(body)});
    if (await recentLogin.refused(answer)) return null;
    if (!answer.ok) {
      const refused = await jsonOf(answer);
      show("sources-problem", refusalMessage(refused) ?? "The change failed.");
      return null;
    }
    return answer;
  };

  const facts = (source) => {
    const list = h("dl");
    const add = (term, value, copied = false) => {
      if (value === null || value === undefined || value === "") return;
      const shown = h("dd", {}, value);
      if (copied) shown.append(copyButton(value, term));
      list.append(h("dt", {}, term), shown);
    };
    add("Issuer", source.issuer);
    add("Client ID", source.client_id);
    add("Client authentication", source.token_endpoint_auth_method);
    add("Client secret", source.secret_set ? `set, changed ${day(source.secret_changed_at)}` : "");
    add("API audience", source.api_audience);
    if (source.for_people) {
      add("Who can log in", source.kind === "passkey" || source.admits !== "open"
        ? "people with an Invitation" : "anybody the provider admits");
    }
    add("Group claim", source.group_claim);
    const mapped = Object.entries(source.group_roles || {});
    add("Group mapping", mapped.map(([group, role]) => `${group} = ${role}`).join("; "));
    add("MFA rule", source.mfa_rule ? `${source.mfa_rule.claim} in ${source.mfa_rule.values.join(", ")}` : "");
    if (source.kind === "oidc" && source.for_people) {
      add("Back-channel logout URI", `${location.origin}/logout/backchannel/${source.id}`, true);
    }
    const tested = source.test_login;
    if (tested) {
      add("Test login: groups", tested.groups.join(", ") || "none");
      add("Test login: amr", tested.amr.join(", ") || "none");
      add("Test login: acr", tested.acr || "none");
    }
    return list;
  };

  // The on/off switch of a source. A change writes at once.
  const enabledSwitch = (source) => {
    const item = h("button", {type: "button", id: `enabled-${source.id}`, class: "switch", role: "switch",
      "aria-checked": String(source.enabled), "aria-label": `Use ${source.name}`},
    h("span", {class: "switch-track"}, h("span", {class: "switch-knob"})));
    item.addEventListener("click", () => setEnabled(source, !source.enabled));
    return h("div", {class: "switch-field"}, item, h("span", {"aria-hidden": "true"}, source.enabled ? "On" : "Off"));
  };

  const card = (source) => {
    const item = h("li", {id: source.id});
    const tags = h("p");
    tags.append(h("span", {class: "tag"}, source.for_people ? "logs people in" : "checks /v1 tokens only"));
    if (source.waits_for_test_login) tags.append(h("span", {class: "tag warn"}, "waits for a test login"));
    if (source.secret_unreadable) {
      tags.append(h("span", {class: "tag warn"}, "the client secret cannot be read: give it again"));
    }
    const actions = h("div", {class: "source-actions"});
    if (source.kind === "oidc" && source.for_people) {
      actions.append(button("Test login", () => testLogin(source)));
    }
    if (source.kind === "oidc") {
      actions.append(button("Edit", () => openForm(source)));
      actions.append(button("Delete", () => remove(source), "danger"));
    }
    item.append(h("div", {class: "source-head"}, h("h3", {}, source.name), enabledSwitch(source)),
      tags, facts(source), actions);
    return item;
  };

  const draw = () => {
    el("recent-rule").textContent = ` Each change on this page needs a login in the last ${data.recent_login_minutes} minutes.`;
    el("redirect-uri").replaceChildren(h("code", {}, data.redirect_uri), copyButton(data.redirect_uri, "redirect URI"));
    el("sources").replaceChildren(...data.sources.map(card));
  };

  const load = async () => {
    const answer = await fetch("/identity-sources/list");
    if (!answer.ok) {
      show("sources-problem", "The identity sources did not load.");
      return;
    }
    data = (await jsonOf(answer)) || {sources: []};
    draw();
  };

  const testLogin = async (source) => {
    const answer = await write("POST", `${sourcePath(source)}/test-login`);
    if (!answer) return;
    const next = nextOf(await jsonOf(answer), {provider: true});
    if (next === null) show("sources-problem", UNEXPECTED_ANSWER);
    else location.assign(next);
  };
  const setEnabled = async (source, enabled) => {
    if (await write("PUT", `${sourcePath(source)}/status`, {enabled})) await load();
    el(`enabled-${source.id}`)?.focus();
  };
  const remove = async (source) => {
    const sure = await confirmAction({
      title: `Delete “${source.name}”?`,
      body: "Each session that came through it ends.",
      keep: "Each account that it bound keeps its last role.",
      action: "Delete the source",
    });
    if (sure && await write("DELETE", sourcePath(source))) await load();
  };

  // The form of an OIDC source.
  const logsIn = () => el("source-logs-in").getAttribute("aria-checked") === "true";
  const filled = (id) => el(id).value.trim() !== "";
  // A pasted client file gives the issuer, the client ID and the secret. Only
  // a new source that logs people in takes one.
  const fromFile = () => !editing && logsIn() && filled("source-client-file");

  // Show each field that the values of the form ask for.
  const showFields = () => {
    const on = logsIn();
    const file = fromFile();
    el("client-file-field").hidden = Boolean(editing) || !on;
    el("file-gives").hidden = !file;
    el("issuer-field").hidden = Boolean(editing) || file;
    el("login-fields").hidden = !on;
    el("client-fields").hidden = file;
    el("group-mapping-field").hidden = !filled("source-group-claim");
    // A new MFA rule saves only after a test login, so a new source has none.
    el("mfa-fields").hidden = !editing;
    el("mfa-values-field").hidden = !el("source-mfa-claim").value;
    el("logs-in-word").textContent = on ? "On" : "Off";
    el("audience-help").textContent = on
      ? "Optional. The audience that a /v1 token must name."
      : "The source needs it: the audience that a /v1 token must name.";
  };
  const setLogsIn = (on) => {
    el("source-logs-in").setAttribute("aria-checked", String(on));
    showFields();
    leaveGuard.update();
  };

  // Each field of the form, by its id, with the value that the form opens
  // with for `source`, or for a new source where `source` is null.
  const openingValues = (source) => ({
    "source-name": source?.name || "",
    "source-issuer": "",
    "source-client-file": "",
    "source-client-id": source?.client_id || "",
    "source-secret": "",
    "source-audience": source?.api_audience || "",
    "source-admits": source?.admits || "invitation",
    "source-group-claim": source?.group_claim || "",
    "source-group-roles": Object.entries(source?.group_roles || {})
      .map(([group, role]) => `${group} = ${role}`).join("\n"),
    "source-mfa-claim": source?.mfa_rule?.claim || "",
    "source-mfa-values": (source?.mfa_rule?.values || []).join(", "),
  });
  const formFields = () => Object.keys(openingValues(null)).map(el);

  const openForm = (source) => {
    formRefused = false;
    editing = source;
    el("source-heading").textContent = source ? `Edit ${source.name}` : "Add an OIDC source";
    Object.entries(openingValues(source)).forEach(([id, value]) => leaveGuard.setSaved(el(id), value));
    openedLogsIn = source ? source.for_people : true;
    el("source-logs-in").setAttribute("aria-checked", String(openedLogsIn));
    el("secret-rule").textContent = source?.secret_set
      ? "The secret is set. Leave the field empty to keep it." : `${brandName()} never shows the secret again.`;
    show("source-problem", "");
    showFields();
    el("source-dialog").showModal();
  };

  // The body of the save: only the fields that the form shows.
  const formBody = () => {
    const text = (id) => el(id).value.trim();
    const on = logsIn();
    const body = {name: text("source-name"), logs_people_in: on, api_audience: text("source-audience") || null};
    if (!editing) {
      if (fromFile()) body.client_file = text("source-client-file");
      else if (text("source-issuer")) body.issuer = text("source-issuer");
    }
    if (!on) return body;
    if (!fromFile()) {
      body.client_id = text("source-client-id") || null;
      body.client_secret = el("source-secret").value;
    }
    body.admits = el("source-admits").value;
    body.group_claim = text("source-group-claim") || null;
    const roles = {};
    if (body.group_claim) {
      text("source-group-roles").split("\n").forEach((line) => {
        const [group, role] = line.split("=").map((part) => part.trim());
        if (group && role) roles[group] = role;
      });
    }
    body.group_roles = roles;
    const claim = el("source-mfa-claim").value;
    if (editing && claim) {
      body.mfa_rule = {claim, values: text("source-mfa-values").split(",").map((v) => v.trim()).filter(Boolean)};
    }
    return body;
  };

  // The unsaved changes of the open form: each changed field that shows, and
  // the switch. A hidden field does not reach the save.
  const formEdits = () => {
    const dialog = el("source-dialog");
    const shown = formFields().filter((field) => !field.closest("[hidden]"));
    return leaveGuard.openEdits(dialog, shown) + (dialog.open && logsIn() !== openedLogsIn ? 1 : 0);
  };

  el("add-button").addEventListener("click", () => openForm(null));
  el("source-cancel").addEventListener("click", () => el("source-dialog").close());
  el("source-logs-in").addEventListener("click", () => setLogsIn(!logsIn()));
  for (const id of ["source-client-file", "source-group-claim", "source-mfa-claim"]) {
    el(id).addEventListener("input", showFields);
  }
  // The save of the form. A refusal for an old login closes the dialog, and
  // the passkey confirm opens it again and sends the save again.
  const saveSource = async () => {
    show("source-problem", "");
    formRefused = false;
    const path = editing ? sourcePath(editing) : "/identity-sources";
    const answer = await fetch(path, {method: editing ? "PUT" : "POST", headers: send,
      body: JSON.stringify(formBody())});
    if (await recentLogin.refused(answer, () => {
      el("source-dialog").showModal();
      return saveSource();
    })) {
      el("source-dialog").close();
      formRefused = true;
      return;
    }
    if (!answer.ok) {
      const refused = await jsonOf(answer);
      show("source-problem", refusalMessage(refused) ?? "The save failed.");
      return;
    }
    el("source-dialog").close();
    await load();
  };
  el("source-save").addEventListener("click", saveSource);

  // The session timeouts.
  const timeoutOf = (key) => sessions.timeouts.find((timeout) => timeout.key === key);
  const savedText = (timeout) => timeout.value ?? "";
  // The words of a value: a number with its unit, or the default.
  const valueWords = (timeout, value) => (value === "" || value == null
    ? `the default, ${timeout.default} ${timeout.unit}` : `${value} ${timeout.unit}`);
  // The process environment sets the value, so the page only shows it.
  const locked = (timeout) => timeout.source === "process";

  function setTimeoutValue(key, value) {
    if (value === savedText(timeoutOf(key))) timeoutChanges.delete(key);
    else timeoutChanges.set(key, value);
    el("save-errors").hidden = true;
    el("save-status").hidden = true;
    drawState(key);
    panel();
  }

  function stateOf(timeout) {
    if (timeoutChanges.has(timeout.key)) {
      return [h("span", {class: "chip changed"}, "Unsaved"), h("span", {}, `Was ${valueWords(timeout, savedText(timeout))}`),
        linkButton("Undo", `Undo: ${timeout.label}`, () => {
          timeoutChanges.delete(timeout.key);
          el(`timeout-${timeout.key}`).value = savedText(timeout);
          drawState(timeout.key);
          panel();
          el(`timeout-${timeout.key}`).focus();
        })];
    }
    if (locked(timeout)) return [h("span", {class: "chip env"}, "Set by the environment"), h("code", {}, timeout.variable)];
    return [];
  }
  const drawState = (key) => el(`state-${key}`).replaceChildren(...stateOf(timeoutOf(key)));

  function timeoutRow(timeout) {
    const id = `timeout-${timeout.key}`;
    const input = h("input", {type: "text", inputmode: "numeric", id, autocomplete: "off",
      placeholder: String(timeout.default), "aria-describedby": `help-${timeout.key}`});
    input.value = timeoutChanges.get(timeout.key) ?? savedText(timeout);
    input.disabled = locked(timeout) || saving;
    input.addEventListener("input", () => setTimeoutValue(timeout.key, input.value.trim()));
    return h("div", {class: "timeout-row"},
      h("div", {}, h("label", {for: id}, timeout.label),
        h("span", {class: "help", id: `help-${timeout.key}`},
          `From ${timeout.min} to ${timeout.max} ${timeout.unit}. Empty: the default, ${timeout.default} ${timeout.unit}.`)),
      h("div", {}, h("div", {class: "unit-field"}, input, h("span", {class: "muted"}, timeout.unit)),
        h("div", {class: "setting-state", id: `state-${timeout.key}`}, stateOf(timeout))));
  }

  const drawSessions = () => el("timeouts").replaceChildren(...sessions.timeouts.map(timeoutRow));
  const unsavedCount = () => timeoutChanges.size + formEdits();

  // The save bar: it shows while a timeout change waits, and names each
  // change as a link to its row.
  function panel() {
    const items = [...timeoutChanges].map(([key, value]) =>
      h("li", {}, h("a", {href: `#timeout-${key}`}, `${timeoutOf(key).label}: ${valueWords(timeoutOf(key), value)}`)));
    el("changes-list").replaceChildren(...items);
    el("change-count").textContent = leaveGuard.unsavedText(timeoutChanges.size);
    el("save-bar").hidden = timeoutChanges.size === 0 && el("save-errors").hidden;
    el("save-changes").disabled = saving || timeoutChanges.size === 0;
    el("discard-changes").disabled = saving || timeoutChanges.size === 0;
    leaveGuard.update();
  }

  function showErrors(payload, status) {
    const messages = Array.isArray(payload?.errors) && payload.errors.length
      ? payload.errors.map((entry) => refusalMessage(entry) ?? "A change is not valid.")
      : [refusalMessage(payload) ?? `The save failed with status ${status}.`];
    el("save-errors").replaceChildren(h("b", {}, "The session timeouts were not saved."), h("ul", {}, messages.map((text) => h("li", {}, text))));
    el("save-errors").hidden = false;
    el("save-bar").hidden = false;
  }

  // The confirmation of a save that the check passed: each change as old →
  // new, then each stored key that the save deletes, which the person ticks.
  function confirmSave(checked) {
    const items = [...timeoutChanges].map(([key, value]) => {
      const timeout = timeoutOf(key);
      return h("li", {}, `${timeout.label}: ${valueWords(timeout, savedText(timeout))} → ${valueWords(timeout, value)}`);
    });
    const deletes = checked.deletions.length > 0;
    return confirmAction({
      title: items.length === 1 ? "Save 1 change?" : `Save ${items.length} changes?`,
      body: "Each change shows its value now and its value after the save. The changes save together, or none of them saves.",
      details: [h("ul", {class: "save-changes-list"}, items),
        deletes ? h("ul", {}, checked.deletions.map((item) => h("li", {class: "warning"}, item.words))) : null].filter(Boolean),
      checks: checked.deletions.map((item) => `Delete the saved ${item.label}`),
      final: deletes ? "You cannot undo the deletion of a key." : "",
      action: deletes ? "Save and delete" : "Save",
      danger: deletes,
    });
  }

  async function post(url, body) {
    try {
      return await fetch(url, {method: "POST", headers: send, body: JSON.stringify(body)});
    } catch {
      showErrors({message: "The app did not answer. Check that it runs, then try again."});
      return null;
    }
  }

  async function save() {
    if (saving || !timeoutChanges.size) return;
    saving = true;
    const saveButton = el("save-changes");
    saveButton.textContent = "Checking…";
    el("timeouts").inert = true;
    el("save-errors").hidden = true;
    panel();
    let cancelled = false;
    try {
      const changes = Object.fromEntries([...timeoutChanges].map(([key, value]) => [key, value === "" ? null : value]));
      const body = {revision: sessions.revision, changes, confirmed_deletions: []};
      const checkResponse = await post("/sign-in/sessions/check", body);
      if (!checkResponse || await recentLogin.refused(checkResponse, save)) return;
      const checked = await jsonOf(checkResponse);
      if (!checkResponse.ok) {
        showErrors(checked, checkResponse.status);
        return;
      }
      if (!Array.isArray(checked?.deletions)) {
        showErrors({message: "The page could not read the answer of the check. Try again."});
        return;
      }
      saveButton.textContent = SAVE_LABEL;
      if (!(await confirmSave(checked))) {
        cancelled = true;
        return;
      }
      saveButton.textContent = "Saving…";
      const response = await post("/sign-in/sessions", {...body, confirmed_deletions: checked.deletions.map((item) => item.variable)});
      if (!response || await recentLogin.refused(response, save)) return;
      const payload = await jsonOf(response);
      if (!response.ok || !payload?.sessions) {
        showErrors(payload ?? {message: "The page could not read the answer of the app. Reload the page to see whether the save landed."}, response.status);
        return;
      }
      sessions = payload.sessions;
      timeoutChanges.clear();
      el("save-status").textContent = "Saved.";
      el("save-status").hidden = false;
    } finally {
      saving = false;
      el("timeouts").inert = false;
      saveButton.textContent = SAVE_LABEL;
      drawSessions();
      panel();
      if (cancelled) el("save-changes").focus();
    }
  }

  function discard() {
    if (saving) return;
    timeoutChanges.clear();
    el("save-errors").hidden = true;
    drawSessions();
    panel();
  }

  const loadSessions = async () => {
    const answer = await fetch("/sign-in/sessions");
    const read = answer.ok ? await jsonOf(answer) : null;
    if (!read) {
      show("sessions-problem", await messageOf(answer, "The session timeouts could not be read."));
      return;
    }
    sessions = read;
    drawSessions();
    panel();
  };

  // The save dock (the save status and the save bar) covers the bottom of
  // the window, so the page keeps its height clear when it scrolls a row
  // into view.
  const saveDock = el("save-dock");
  new ResizeObserver(() => document.documentElement.style.setProperty("--save-dock-height", `${saveDock.offsetHeight}px`)).observe(saveDock);
  el("save-changes").addEventListener("click", save);
  el("discard-changes").addEventListener("click", discard);
  leaveGuard.watch(unsavedCount);
  // The fields of the form that hold a secret: the client secret, and the
  // client file, which holds one. The kept spot holds neither.
  const secretFields = {"source-secret": "the client secret", "source-client-file": "the client file"};
  // The form's values for the kept spot, or null where the form waits for
  // nothing.
  const formSpot = () => (el("source-dialog").open || formRefused ? {
    editing: editing?.id ?? null,
    logsIn: logsIn(),
    fields: Object.fromEntries(formFields().filter((field) => !Object.hasOwn(secretFields, field.id))
      .map((field) => [field.id, field.value])),
    retype: Object.keys(secretFields).filter((id) => el(id).value !== ""),
  } : null);
  // Open the kept form again with its values; it gives the label of each
  // secret to type again.
  const putForm = (kept) => {
    const source = kept.editing === null ? null : data.sources.find((one) => one.id === kept.editing && one.kind === "oidc");
    if (source === undefined || typeof kept.fields !== "object" || kept.fields === null) return [];
    openForm(source);
    for (const field of formFields()) {
      const value = kept.fields[field.id];
      if (typeof value === "string" && !Object.hasOwn(secretFields, field.id)) field.value = value;
    }
    if (typeof kept.logsIn === "boolean") setLogsIn(kept.logsIn);
    showFields();
    const retype = (Array.isArray(kept.retype) ? kept.retype : []).filter((id) => Object.hasOwn(secretFields, id));
    retype.forEach((id) => el(id).setAttribute("aria-invalid", "true"));
    show("source-problem", retype.length
      ? `Type ${retype.map((id) => secretFields[id]).join(" and ")} again. ${brandName()} does not keep a secret while you log in again. Then save.`
      : "");
    (retype.length ? el(retype[0]) : el("source-save")).focus();
    return [];
  };
  const keptTimeout = (entry) => Array.isArray(entry) && typeof entry[1] === "string"
    && sessions.timeouts.some((timeout) => timeout.key === entry[0] && !locked(timeout));

  // A page with recent-login writes asks for the login at open (ADR 0139),
  // and keeps its unsaved changes across a provider login.
  Promise.all([load(), loadSessions()]).then(() => {
    recentLogin.atOpen(data);
    if (!sessions) return;
    recentLogin.keep({
      account: data.login_account,
      revision: () => sessions.revision,
      edits: () => {
        const form = formSpot();
        return timeoutChanges.size || form ? {timeouts: [...timeoutChanges], form} : null;
      },
      apply: (kept) => {
        for (const entry of Array.isArray(kept.timeouts) ? kept.timeouts : []) {
          if (keptTimeout(entry)) timeoutChanges.set(entry[0], entry[1]);
        }
        drawSessions();
        panel();
        return kept.form && typeof kept.form === "object" ? putForm(kept.form) : [];
      },
      resume: save,
    });
  });
})();
