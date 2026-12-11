// The Frameworks page (ADRs 0148, 0171): one section for each framework of the
// registry, with its "Carried" switch and, for a carried framework, who can run
// it. Each change waits in the save bar, and one save sends them together:
// /frameworks/check writes nothing and gives the value now of each change, and
// /frameworks writes all of them or none. Each value that the server sends
// reaches the page as a text node, never as markup.
(() => {
  // The label of the save button when no save runs.
  const SAVE_LABEL = "Check and save";
  const el = (id) => document.getElementById(id);
  let data = null;
  // Each unsaved change, by framework name: the new carried state, and the
  // new audience ({teams, accounts}) or null for "Every account".
  const carriedChanges = new Map();
  const restrictionChanges = new Map();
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
  const linkButton = (text, label, act) => {
    const button = h("button", { type: "button", class: "link-button", "aria-label": label }, text);
    button.addEventListener("click", act);
    return button;
  };

  // The saved values, and the values with the unsaved changes applied.
  const savedCarried = (name) => (data.carried.value ?? "").split(",").includes(name);
  const carried = (name) => (carriedChanges.has(name) ? carriedChanges.get(name) : savedCarried(name));
  const savedRestriction = (name) => data.frameworks.find((framework) => framework.name === name).restriction;
  const nameOf = (name) => data.frameworks.find((framework) => framework.name === name).display_name;
  const restrictionOf = (name) => (restrictionChanges.has(name) ? restrictionChanges.get(name) : savedRestriction(name));
  // The process environment sets the carried frameworks, so the page only
  // shows them.
  const locked = () => data.carried.source === "process";

  const sameList = (one, two) => {
    const [left, right] = [[...one].sort(), [...two].sort()];
    return left.length === right.length && left.every((item, at) => item === right[at]);
  };
  const sameAudience = (one, two) =>
    one === two || (one != null && two != null && sameList(one.teams, two.teams) && sameList(one.accounts, two.accounts));

  const teamName = (id) => data.teams.find((team) => team.id === id)?.name ?? id;
  const accountName = (ownerId) => {
    const row = data.accounts.find((account) => account.owner_id === ownerId);
    if (!row) return ownerId;
    return row.web_login ? row.name : `${row.name} (Machine Account)`;
  };
  const carriedWord = (on) => (on ? "Carried" : "Not carried");
  // The words of a restriction: every account, or the audience.
  function restrictionWords(audience) {
    if (audience == null) return "Every account";
    const entries = [...audience.teams.map((id) => `Team ${teamName(id)}`), ...audience.accounts.map(accountName)];
    return entries.length ? `Only ${entries.join(", ")}` : "Only administrators";
  }

  function setCarried(name, on) {
    if (on === savedCarried(name)) carriedChanges.delete(name);
    else carriedChanges.set(name, on);
    // A framework that is not carried shows no "Who can run it", so its edit ends.
    if (!on) restrictionChanges.delete(name);
    changed();
  }
  function setRestriction(name, audience) {
    if (sameAudience(audience, savedRestriction(name))) restrictionChanges.delete(name);
    else restrictionChanges.set(name, audience);
    changed();
  }
  // Draw again, and keep the focus on the control that had it.
  function changed() {
    const focused = document.activeElement?.id;
    el("save-errors").hidden = true;
    el("save-status").hidden = true;
    draw();
    if (focused) el(focused)?.focus();
  }

  // "Unsaved", the saved value and Undo of a change.
  const unsaved = (was, label, undo) => [h("span", { class: "chip changed" }, "Unsaved"), h("span", {}, `Was ${was}`), linkButton("Undo", `Undo: ${label}`, undo)];

  function carriedState(name) {
    if (carriedChanges.has(name)) {
      return unsaved(carriedWord(savedCarried(name)), `carry ${nameOf(name)}`, () => {
        carriedChanges.delete(name);
        changed();
        el(`carry-${name}`).focus();
      });
    }
    if (locked()) return [h("span", { class: "chip env" }, "Set by the environment"), h("code", {}, data.carried.variable)];
    return [];
  }

  function carriedSwitch(name) {
    const on = carried(name);
    const button = h(
      "button",
      { type: "button", id: `carry-${name}`, class: "switch", role: "switch", "aria-checked": String(on), "aria-label": `Carry ${nameOf(name)}` },
      h("span", { class: "switch-track" }, h("span", { class: "switch-knob" })),
    );
    button.disabled = locked() || saving;
    button.addEventListener("click", () => setCarried(name, !carried(name)));
    return h("div", { class: "switch-field" }, button, h("span", { "aria-hidden": "true" }, carriedWord(on)));
  }

  function radio(name, value, label, checked, act) {
    const input = h("input", { type: "radio", name: `who-${name}`, id: `${value}-${name}`, value });
    input.checked = checked;
    input.addEventListener("change", act);
    return h("label", { class: "radio" }, input, label);
  }

  // The audience of a restriction: an entry for each Team and account, and a
  // field that adds one.
  function audienceField(name, audience) {
    const chips = h("div", { class: "chips" });
    for (const id of audience.teams) {
      chips.append(h("span", { class: "audience-entry" }, `Team ${teamName(id)}`,
        linkButton("✕", `Remove the Team ${teamName(id)} from who can run ${nameOf(name)}`, () =>
          setRestriction(name, { ...audience, teams: audience.teams.filter((one) => one !== id) }))));
    }
    for (const ownerId of audience.accounts) {
      chips.append(h("span", { class: "audience-entry" }, accountName(ownerId),
        linkButton("✕", `Remove ${accountName(ownerId)} from who can run ${nameOf(name)}`, () =>
          setRestriction(name, { ...audience, accounts: audience.accounts.filter((one) => one !== ownerId) }))));
    }
    const pick = h("select", { id: `pick-${name}`, "aria-label": `A Team or an account that can run ${nameOf(name)}` });
    for (const team of data.teams.filter((one) => !audience.teams.includes(one.id))) {
      pick.append(h("option", { value: `team:${team.id}` }, `Team ${team.name}`));
    }
    for (const row of data.accounts.filter((one) => !audience.accounts.includes(one.owner_id))) {
      pick.append(h("option", { value: `account:${row.owner_id}` }, accountName(row.owner_id)));
    }
    const add = h("button", { type: "button", id: `add-${name}` }, "Add");
    add.addEventListener("click", () => {
      const at = pick.value.indexOf(":");
      const [kind, id] = [pick.value.slice(0, at), pick.value.slice(at + 1)];
      setRestriction(name, kind === "team"
        ? { ...audience, teams: [...audience.teams, id] }
        : { ...audience, accounts: [...audience.accounts, id] });
    });
    const empty = audience.teams.length || audience.accounts.length ? null
      : h("p", { class: "problem" }, `No Team and no account is chosen, so only administrators can run ${nameOf(name)}. Add a Team or an account, or choose Every account.`);
    // Each Team and each account is in the audience: nothing is left to add.
    const adding = pick.options.length ? h("div", { class: "add-entry" }, pick, add) : null;
    return h("div", { class: "audience" }, audience.teams.length || audience.accounts.length ? chips : null, empty, adding);
  }

  function whoCanRun(name) {
    const audience = restrictionOf(name);
    const group = h(
      "div",
      { role: "radiogroup", "aria-labelledby": `who-label-${name}` },
      radio(name, "every", "Every account", audience == null, () => setRestriction(name, null)),
      radio(name, "some", "Only some Teams and accounts", audience != null,
        () => setRestriction(name, savedRestriction(name) ?? { teams: [], accounts: [] })),
      audience == null ? null : audienceField(name, audience),
      h("div", { class: "setting-state" }, restrictionChanges.has(name)
        ? unsaved(restrictionWords(savedRestriction(name)), `who can run ${nameOf(name)}`, () => {
          restrictionChanges.delete(name);
          changed();
          el(`${savedRestriction(name) == null ? "every" : "some"}-${name}`).focus();
        })
        : []),
    );
    return h("div", { class: "framework-row" }, h("span", { class: "framework-name", id: `who-label-${name}` }, "Who can run it"), group);
  }

  function section({ name }) {
    const head = h(
      "div",
      { class: "framework-row" },
      h("h2", { id: `name-${name}` }, nameOf(name)),
      h("div", {}, carriedSwitch(name), h("div", { class: "setting-state" }, carriedState(name))),
    );
    return h(
      "section",
      { class: "framework", id: `framework-${name}`, "aria-labelledby": `name-${name}`, "data-framework": name },
      head,
      carried(name) ? whoCanRun(name) : h("p", { class: "not-carried" }, `This deployment does not carry ${nameOf(name)}, so no account can run it.`),
    );
  }

  const unsavedCount = () => carriedChanges.size + restrictionChanges.size;

  // The save bar: it shows while a change waits, and names each change as a
  // link to its framework.
  function panel() {
    const items = [
      ...[...carriedChanges].map(([name, on]) => [name, `${nameOf(name)}: ${carriedWord(on)}`]),
      ...[...restrictionChanges].map(([name, audience]) => [name, `${nameOf(name)}: ${restrictionWords(audience)}`]),
    ];
    el("changes-list").replaceChildren(...items.map(([name, text]) => h("li", {}, h("a", { href: `#framework-${name}` }, text))));
    const count = unsavedCount();
    el("change-count").textContent = leaveGuard.unsavedText(count);
    el("save-bar").hidden = count === 0 && el("save-errors").hidden;
    el("save-changes").disabled = saving || count === 0;
    el("discard-changes").disabled = saving || count === 0;
    leaveGuard.update();
  }

  function draw() {
    el("frameworks").replaceChildren(...data.frameworks.map(section));
    el("frameworks-problem").hidden = data.carried.source !== "refused";
    el("frameworks-problem").textContent = data.carried.source === "refused"
      ? `The carried frameworks cannot be read: ${data.carried.refusal}` : "";
    panel();
  }

  // The messages of a refused check or save.
  function showErrors(payload, status) {
    const messages = Array.isArray(payload?.errors) && payload.errors.length
      ? payload.errors.map((entry) => refusalMessage(entry) ?? "A change is not valid.")
      : [refusalMessage(payload) ?? `The save failed with status ${status}.`];
    el("save-errors").replaceChildren(h("b", {}, "The frameworks were not saved."), h("ul", {}, messages.map((text) => h("li", {}, text))));
    el("save-errors").hidden = false;
    el("save-bar").hidden = false;
  }

  // The confirmation of a save that the check passed: each change with its
  // value now and after the save. The check gives the audience now of each
  // restriction; then each stored key that the save deletes, which the
  // person ticks before the save runs.
  function confirmSave(checked) {
    const items = [
      ...[...carriedChanges].map(([name, on]) => `${nameOf(name)}: ${carriedWord(!on)} → ${carriedWord(on)}`),
      ...checked.restrictions.map((entry) => `${nameOf(entry.framework)}: ${restrictionWords(entry.before)} → ${restrictionWords(entry.after)}`),
    ].map((text) => h("li", {}, text));
    const deletes = checked.deletions.length > 0;
    return confirmAction({
      title: items.length === 1 ? "Save 1 change?" : `Save ${items.length} changes?`,
      body: "Each change shows its value now and its value after the save. The changes save together, or none of them saves.",
      details: [h("ul", { class: "save-changes-list" }, items),
        deletes ? h("ul", {}, checked.deletions.map((item) => h("li", { class: "warning" }, item.words))) : null].filter(Boolean),
      checks: checked.deletions.map((item) => `Delete the saved ${item.label}`),
      final: deletes ? "You cannot undo the deletion of a key." : "",
      action: deletes ? "Save and delete" : "Save",
      danger: deletes,
    });
  }

  async function post(url, body) {
    try {
      return await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    } catch {
      showErrors({ message: "The app did not answer. Check that it runs, then try again." });
      return null;
    }
  }

  async function save() {
    if (saving || !unsavedCount()) return;
    saving = true;
    const button = el("save-changes");
    button.textContent = "Checking…";
    el("frameworks").inert = true;
    el("save-errors").hidden = true;
    panel();
    let cancelled = false;
    try {
      const body = { revision: data.revision, restrictions: Object.fromEntries(restrictionChanges), confirmed_deletions: [] };
      if (carriedChanges.size) body.carried = data.frameworks.map((framework) => framework.name).filter(carried);
      const checkResponse = await post("/frameworks/check", body);
      if (!checkResponse || await recentLogin.refused(checkResponse, save)) return;
      const checked = await jsonOf(checkResponse);
      if (!checkResponse.ok) {
        showErrors(checked, checkResponse.status);
        return;
      }
      if (!Array.isArray(checked?.restrictions) || !Array.isArray(checked?.deletions)) {
        showErrors({ message: "The page could not read the answer of the check. Try again." });
        return;
      }
      button.textContent = SAVE_LABEL;
      if (!(await confirmSave(checked))) {
        cancelled = true;
        return;
      }
      button.textContent = "Saving…";
      const response = await post("/frameworks", { ...body, confirmed_deletions: checked.deletions.map((item) => item.variable) });
      if (!response || await recentLogin.refused(response, save)) return;
      const payload = await jsonOf(response);
      if (!response.ok || !payload?.frameworks) {
        showErrors(payload ?? { message: "The page could not read the answer of the app. Reload the page to see whether the save landed." }, response.status);
        return;
      }
      data = payload.frameworks;
      carriedChanges.clear();
      restrictionChanges.clear();
      el("save-status").textContent = "Saved. A change applies when a run starts.";
      el("save-status").hidden = false;
    } finally {
      saving = false;
      el("frameworks").inert = false;
      button.textContent = SAVE_LABEL;
      draw();
      if (cancelled) el("save-changes").focus();
    }
  }

  function discard() {
    if (saving) return;
    carriedChanges.clear();
    restrictionChanges.clear();
    el("save-errors").hidden = true;
    draw();
  }

  async function load() {
    const answer = await fetch("/frameworks/list");
    const read = answer.ok ? await jsonOf(answer) : null;
    if (!read) {
      el("frameworks-problem").textContent = await messageOf(answer, "The frameworks could not be read.");
      el("frameworks-problem").hidden = false;
      return;
    }
    data = read;
    draw();
  }

  // The save dock (the save status and the save bar) covers the bottom of
  // the window, so the page keeps its height clear when it scrolls a
  // framework into view.
  const saveDock = el("save-dock");
  new ResizeObserver(() => document.documentElement.style.setProperty("--save-dock-height", `${saveDock.offsetHeight}px`)).observe(saveDock);
  el("save-changes").addEventListener("click", save);
  el("discard-changes").addEventListener("click", discard);
  leaveGuard.watch(unsavedCount);
  // The audience of a kept restriction: null, or lists of Team and account
  // IDs that the page lists.
  const keptAudience = (audience) => audience === null || (typeof audience === "object"
    && Array.isArray(audience.teams) && audience.teams.every((id) => data.teams.some((team) => team.id === id))
    && Array.isArray(audience.accounts) && audience.accounts.every((id) => data.accounts.some((row) => row.owner_id === id)));
  const listed = (name) => data.frameworks.some((framework) => framework.name === name);
  // A page with recent-login writes asks for the login at open (ADR 0139),
  // and keeps its unsaved changes across a provider login.
  load().then(() => {
    if (!data) return;
    recentLogin.atOpen(data);
    recentLogin.keep({
      account: data.login_account,
      revision: () => data.revision,
      edits: () => (unsavedCount() ? { carried: [...carriedChanges], restrictions: [...restrictionChanges] } : null),
      apply: (kept) => {
        for (const entry of Array.isArray(kept.carried) ? kept.carried : []) {
          if (Array.isArray(entry) && listed(entry[0]) && typeof entry[1] === "boolean" && !locked()) setCarried(entry[0], entry[1]);
        }
        for (const entry of Array.isArray(kept.restrictions) ? kept.restrictions : []) {
          if (Array.isArray(entry) && listed(entry[0]) && carried(entry[0]) && keptAudience(entry[1])) setRestriction(entry[0], entry[1]);
        }
        return [];
      },
      resume: save,
    });
  });
})();
