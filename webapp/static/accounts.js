// The Accounts and Teams page, in three tabs. Accounts: each account with a
// link to its page, its Teams, and the API Keys of each Machine Account (ADRs
// 0146, 0151). Teams: each Team with its name, its first members and the
// frameworks whose restriction names it (ADR 0148); "Edit" opens the name, and
// "Add a member" opens a dialog of the members of the Team. Invitations: the
// open Invitations (ADR 0137). A tab with no row shows only its sentence.
// Each value the server sends reaches the page as a text node, never as
// markup. A new key and a new invitation link each show once, in their own
// field, and the page does not keep them after a reload.
(() => {
  // The message where the page could not read its accounts.
  const ACCOUNTS_NOT_READ = "The accounts and Teams could not be read.";
  // The action that deletes a Team.
  const DELETE_TEAM = "Delete the Team";
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  // The page draws only after the first load, which gives each limit.
  let data = {accounts: [], keys: [], invitations: []};
  let teams = [];
  // Each account by its ID, and the names of the Teams of each account, from
  // the last load. Each draw reads them, so its work grows with the rows and
  // not with their product.
  let accountsById = new Map();
  let teamNames = new Map();
  // The typed name of each Team whose name is open to edit, by Team ID.
  const editing = new Map();
  // The dialog whose write the server refused for an old login: the dialog
  // closes, and its values wait for the confirm.
  let refusedDialog = null;

  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };
  const day = (iso) => new Date(iso).toLocaleDateString();
  const node = (tag, text, className) => {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (className) item.className = className;
    return item;
  };
  const button = (text, act, className) => {
    const item = node("button", text, className);
    item.type = "button";
    item.addEventListener("click", act);
    return item;
  };
  const cell = (...children) => {
    const item = node("td");
    item.append(...children);
    return item;
  };
  const path = (...parts) => parts.map(encodeURIComponent).join("/");

  // The tabs, in their order, with the count of each from the page data. The
  // URL holds the selected tab as `?tab=`, and no query holds the first.
  const tabs = {
    accounts: ["Accounts", () => data.accounts.length],
    teams: ["Teams", () => teams.length],
    invitations: ["Invitations", () => data.invitations.length],
  };
  const tabNames = Object.keys(tabs);
  const selectTab = (name, focus = false) => {
    tabNames.forEach((tab) => {
      const on = tab === name;
      el(`tab-${tab}`).setAttribute("aria-selected", String(on));
      el(`tab-${tab}`).tabIndex = on ? 0 : -1;
      el(`panel-${tab}`).hidden = !on;
    });
    if (focus) el(`tab-${name}`).focus();
    const url = new URL(location.href);
    if (name === tabNames[0]) url.searchParams.delete("tab");
    else url.searchParams.set("tab", name);
    history.replaceState(history.state, "", url);
  };
  // The keys of the ARIA tabs pattern: an arrow moves to the next or the
  // previous tab, and Home and End to the first and the last.
  const tabKeys = {
    ArrowRight: (at) => (at + 1) % tabNames.length,
    ArrowLeft: (at) => (at + tabNames.length - 1) % tabNames.length,
    Home: () => 0,
    End: () => tabNames.length - 1,
  };
  tabNames.forEach((name, at) => {
    el(`tab-${name}`).addEventListener("click", () => selectTab(name));
    el(`tab-${name}`).addEventListener("keydown", (event) => {
      const move = tabKeys[event.key];
      if (!move) return;
      event.preventDefault();
      selectTab(tabNames[move(at)], true);
    });
  });
  const asked = new URLSearchParams(location.search).get("tab");
  selectTab(tabNames.includes(asked) ? asked : tabNames[0]);

  // The kind filter of the list (#2426 D3), with the label of each button.
  const kinds = {
    all: ["All", () => true],
    person: ["People", (account) => account.web_login],
    machine: ["Machine Accounts", (account) => !account.web_login],
  };
  let kind = "all";
  const named = (ownerId) => accountsById.get(ownerId)?.name ?? ownerId;
  const label = (row) => (row.web_login ? row.name : `${row.name} (Machine Account)`);
  const labelOf = (ownerId) => {
    const held = accountsById.get(ownerId);
    return held ? label(held) : ownerId;
  };

  // A write, then a new read of the page data. An old login offers the
  // confirm, which sends `again`; any other refusal shows its message in
  // `box` and keeps the page as it is, with each typed value. The answer of
  // a write that passed, or null.
  const write = async (url, init, box, fallback, again) => {
    show(box, "");
    const answer = await fetch(url, init);
    if (await recentLogin.refused(answer, again)) return null;
    if (!answer.ok) {
      show(box, await messageOf(answer, fallback));
      return null;
    }
    await load();
    return answer;
  };

  const keyLine = (key) => {
    const line = node("li");
    const used = key.last_used_at ? `last use ${day(key.last_used_at)}` : "never used";
    line.append(node("code", key.label), " ");
    const expiry = key.expired ? `expired ${day(key.expires_at)}` : `expires ${day(key.expires_at)}`;
    const state = key.expired ? "expired" : key.expiring ? "expiring" : "";
    line.append(node("span", expiry, state));
    line.append(`, ${used} `, button("Revoke", () => revokeKey(key), "danger"));
    return line;
  };

  const keyCell = (row) => {
    const keys = node("td");
    if (row.web_login) return keys;
    const held = data.keys.filter((key) => key.owner_id === row.owner_id);
    const list = node("ul", undefined, "keys");
    held.forEach((key) => list.append(keyLine(key)));
    keys.append(held.length ? list : node("span", "No API Key.", "muted"));
    const actions = node("div", undefined, "key-actions");
    const days = node("select");
    days.setAttribute("aria-label", `Life of a new key of ${row.name}`);
    data.key_days.forEach((count) => {
      const option = node("option", `${count} days`);
      option.value = String(count);
      option.selected = count === data.default_key_days;
      days.append(option);
    });
    const create = button("Create an API Key", () => createKey(row, Number(days.value)));
    const full = held.length >= data.max_keys;
    days.disabled = create.disabled = full;
    actions.append(days, create);
    if (full) actions.append(node("span", `A Machine Account holds at most ${data.max_keys} keys. Revoke one first.`, "hint"));
    keys.append(actions);
    return keys;
  };

  const drawAccounts = () => {
    Object.entries(kinds).forEach(([name, [text, keep]]) => {
      el(`filter-${name}`).textContent = `${text} (${data.accounts.filter(keep).length})`;
      el(`filter-${name}`).setAttribute("aria-pressed", String(name === kind));
    });
    const shown = data.accounts.filter(kinds[kind][1]);
    el("accounts-table").hidden = !shown.length;
    el("accounts-empty").hidden = Boolean(shown.length);
    el("accounts-list").replaceChildren(...shown.map((row) => {
      const line = node("tr");
      const link = node("a", row.name);
      link.href = `/accounts/${encodeURIComponent(row.owner_id)}`;
      const marks = node("td");
      if (row.disabled) marks.append(node("span", "Disabled", "tag"));
      if (row.made_by_recovery) marks.append(node("span", "Made by a recovery", "tag"));
      // A passkey administrator account beside an OIDC source (ADR 0151).
      if (row.passkey_administrator) marks.append(node("span", "Passkey administrator", "tag"));
      line.append(
        cell(link),
        node("td", row.web_login ? "Person" : "Machine Account"),
        node("td", row.role),
        node("td", (teamNames.get(row.owner_id) ?? []).join(", ")),
        marks,
        keyCell(row),
      );
      return line;
    }));
  };

  // A refused name shows on the row of the Team.
  const rowProblem = (team) => `team-problem-${team.id}`;
  const focusRow = (team, part) => el("teams").querySelector(`[data-team="${CSS.escape(team.id)}"] [data-part="${part}"]`)?.focus();

  const rename = async (team) => {
    const typed = editing.get(team.id);
    editing.delete(team.id);
    const done = await write(`/teams/${path(team.id)}/name`,
      {method: "PUT", headers: send, body: JSON.stringify({name: typed})},
      rowProblem(team), "The name was not saved.", () => rename(team));
    if (done) {
      focusRow(team, "edit");
      return;
    }
    // A refused name stays open to edit, with the typed value.
    editing.set(team.id, typed);
    leaveGuard.update();
  };

  const nameEditor = (team) => {
    const form = node("form", undefined, "actions rename");
    const name = node("input");
    name.type = "text";
    name.maxLength = data.max_name_chars;
    name.dataset.part = "name";
    name.setAttribute("aria-label", `Name of ${team.name}`);
    leaveGuard.setSaved(name, team.name);
    name.value = editing.get(team.id);
    name.addEventListener("input", () => editing.set(team.id, name.value));
    const cancel = () => {
      editing.delete(team.id);
      drawTeams();
      focusRow(team, "edit");
    };
    name.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      cancel();
    });
    const save = node("button", "Save the name", "primary");
    save.type = "submit";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      rename(team);
    });
    form.append(name, save, button("Cancel", cancel));
    return form;
  };

  // The first members of a Team by name, then the count of the rest. The
  // dialog of the Team lists each member.
  const SUMMARY_NAMES = 3;
  const memberSummary = (team) => {
    const count = team.members.length;
    if (!count) return "The Team has no member.";
    const names = team.members.slice(0, SUMMARY_NAMES).map(labelOf).join(", ");
    const rest = count - SUMMARY_NAMES;
    return rest > 0 ? `${names} and ${rest} more` : names;
  };

  const teamRow = (team) => {
    const item = node("li", undefined, "team");
    item.dataset.team = team.id;
    const head = node("div", undefined, "team-head");
    if (editing.has(team.id)) {
      head.append(nameEditor(team));
    } else {
      const edit = button("Edit", () => {
        editing.set(team.id, team.name);
        drawTeams();
        focusRow(team, "name");
      });
      edit.dataset.part = "edit";
      edit.setAttribute("aria-label", `Edit the name of ${team.name}`);
      const title = node("div", undefined, "team-title");
      title.append(node("h2", team.name, "team-name"), edit);
      head.append(title);
    }
    head.append(button(DELETE_TEAM, () => deleteTeam(team), "danger"));

    const problem = node("div", undefined, "problem");
    problem.id = rowProblem(team);
    problem.setAttribute("role", "alert");
    problem.hidden = true;

    const facts = node("dl", undefined, "team-facts");
    const members = node("dd");
    const add = button("Add a member", () => openMembers(team));
    add.dataset.part = "add";
    add.setAttribute("aria-label", `Add a member to ${team.name}`);
    members.append(node("span", memberSummary(team), team.members.length ? undefined : "muted"), add);
    const frameworks = node("dd");
    team.frameworks.forEach((framework, at) => {
      const link = node("a", framework.display_name);
      link.href = `/frameworks#framework-${encodeURIComponent(framework.name)}`;
      frameworks.append(...(at ? [", "] : []), link);
    });
    if (!team.frameworks.length) frameworks.append(node("span", "No restriction names this Team.", "muted"));
    facts.append(node("dt", `Members (${team.members.length})`), members, node("dt", "Frameworks"), frameworks);

    item.append(head, problem, facts);
    return item;
  };

  const deleteTeam = async (team) => {
    const sure = await confirmAction({
      title: `Delete “${team.name}”?`,
      body: team.frameworks.length
        ? `The delete takes the Team out of the audience of ${team.frameworks.map((framework) => framework.display_name).join(", ")}. `
          + "A framework whose audience becomes empty stays restricted, and only administrators can run it."
        : "The delete changes no framework audience.",
      keep: "The accounts and their work stay.",
      action: DELETE_TEAM,
    });
    const remove = () => write(`/teams/${path(team.id)}`, {method: "DELETE"},
      "teams-problem", "The Team was not deleted.", remove);
    if (sure) await remove();
  };

  const drawTeams = () => {
    // A Team that a write removed has no name open to edit.
    const ids = new Set(teams.map((team) => team.id));
    [...editing.keys()].filter((id) => !ids.has(id)).forEach((id) => editing.delete(id));
    el("teams").replaceChildren(...teams.map(teamRow));
    el("teams").hidden = !teams.length;
    el("teams-empty").hidden = teams.length > 0;
  };

  // The dialog of the members of one Team: the accounts to add, found by
  // name, and each member with "Remove". A refused write shows in the dialog.
  const membersDialog = el("members-dialog");
  // The ID of the Team of the open dialog.
  let membersTeam = null;
  const SUGGESTIONS = 8;

  const memberLine = (text, action) => {
    const line = node("li");
    line.append(node("span", text), action);
    return line;
  };

  const drawMembers = () => {
    const team = teams.find((row) => row.id === membersTeam);
    if (!team) {
      membersDialog.close();
      return;
    }
    el("members-heading").textContent = `Members of “${team.name}”`;
    const held = new Set(team.members);
    const outside = data.accounts.filter((row) => !held.has(row.owner_id));
    const text = el("member-find").value.trim().toLocaleLowerCase();
    const found = outside.filter((row) => label(row).toLocaleLowerCase().includes(text));
    el("member-suggestions").replaceChildren(...found.slice(0, SUGGESTIONS).map((row) => {
      const add = button("Add", () => changeMember(team, row.owner_id, "PUT", "The account was not added."));
      add.setAttribute("aria-label", `Add ${label(row)}`);
      return memberLine(label(row), add);
    }));
    el("member-suggestions").hidden = !found.length;
    const hint = !outside.length ? "Each account is a member of the Team."
      : !found.length ? "No account outside the Team has this name."
        : found.length > SUGGESTIONS ? `${SUGGESTIONS} of ${found.length} accounts show. Type more of a name to find another.`
          : "";
    show("member-find-hint", hint);
    el("member-list-heading").textContent = `Members (${team.members.length})`;
    el("member-list").replaceChildren(...team.members.map((ownerId) => {
      const remove = button("Remove", () => changeMember(team, ownerId, "DELETE", "The account was not removed."));
      remove.setAttribute("aria-label", `Remove ${labelOf(ownerId)}`);
      return memberLine(labelOf(ownerId), remove);
    }));
    el("member-list").hidden = !team.members.length;
    el("member-list-empty").hidden = team.members.length > 0;
  };

  const openMembers = (team) => {
    membersTeam = team.id;
    el("member-find").value = "";
    show("members-problem", "");
    drawMembers();
    membersDialog.showModal();
    el("member-find").focus();
  };

  // An add or a remove of `ownerId`. The focus stays in the dialog: on the
  // next line of a removed member, or else on the field that finds an account.
  // An add empties that field, because the next add needs a new search.
  const changeMember = async (team, ownerId, method, fallback) => {
    show("members-problem", "");
    const at = team.members.indexOf(ownerId);
    const answer = await fetch(`/teams/${path(team.id, "members", ownerId)}`, {method});
    if (await recentLogin.refused(answer, () => {
      openMembers(team);
      return changeMember(team, ownerId, method, fallback);
    })) {
      membersDialog.close();
      return;
    }
    if (!answer.ok) {
      show("members-problem", await messageOf(answer, fallback));
      return;
    }
    if (method === "PUT") el("member-find").value = "";
    await load();
    const lines = el("member-list").querySelectorAll("button");
    (method === "DELETE" && lines.length ? lines[Math.min(at, lines.length - 1)] : el("member-find")).focus();
  };

  el("member-find").addEventListener("input", drawMembers);
  el("members-close").addEventListener("click", () => membersDialog.close());
  // The focus goes back to "Add a member" of the Team.
  membersDialog.addEventListener("close", () => {
    const team = teams.find((row) => row.id === membersTeam);
    if (team) focusRow(team, "add");
  });

  const drawInvitations = () => {
    el("invitations-table").hidden = !data.invitations.length;
    el("invitations").replaceChildren(...data.invitations.map((invitation) => {
      const line = node("tr");
      line.append(cell(node("strong", invitation.note || "No note")),
        node("td", invitation.role),
        node("td", invitation.made_by ?? "no account"),
        node("td", day(invitation.expires_at)),
        cell(button("Revoke", () => revokeInvitation(invitation), "danger")));
      return line;
    }));
    el("invitations-empty").hidden = data.invitations.length > 0;
  };

  const draw = () => {
    el("invite-note").maxLength = data.max_note_chars;
    el("machine-name").maxLength = data.max_name_chars;
    el("team-name").maxLength = data.max_name_chars;
    el("new-invitation-rule").textContent = "Copy the link now and send it only to the person you invite. "
      + `${brandName()} shows it only once, and it works once, for ${data.invitation_days} days.`;
    el("invite-rule").textContent = `The invitation needs a login in the last ${data.recent_login_minutes} minutes. `
      + "The person gives their own name and makes a passkey.";
    Object.entries(tabs).forEach(([name, [text, count]]) => {
      el(`tab-${name}`).textContent = `${text} (${count()})`;
    });
    drawAccounts();
    drawTeams();
    drawInvitations();
    if (membersDialog.open) drawMembers();
    const soon = data.keys.filter((key) => key.expiring);
    show(
      "expiring-keys",
      soon.length
        ? `${soon.length} API ${soon.length === 1 ? "Key expires" : "Keys expire"} in the next ${data.warning_days} days: `
          + soon.map((key) => `${named(key.owner_id)}, ${key.label}, on ${day(key.expires_at)}`).join("; ")
          + ". Create a second key, move the program to it, then revoke the first key."
        : "",
    );
    leaveGuard.update();
  };

  // Read the accounts and the Teams. The page draws only when it has both.
  const load = async () => {
    const [listed, teamed] = await Promise.all([fetch("/accounts/list"), fetch("/teams/list")]);
    for (const answer of [listed, teamed]) {
      if (!answer.ok) {
        show("page-problem", await messageOf(answer, ACCOUNTS_NOT_READ));
        return;
      }
    }
    const [read, readTeams] = await Promise.all([jsonOf(listed), jsonOf(teamed)]);
    if (!read || !readTeams) {
      show("page-problem", ACCOUNTS_NOT_READ);
      return;
    }
    show("page-problem", "");
    data = read;
    teams = readTeams.teams;
    accountsById = new Map(data.accounts.map((row) => [row.owner_id, row]));
    teamNames = new Map();
    teams.forEach((team) => team.members.forEach((ownerId) => {
      if (!teamNames.has(ownerId)) teamNames.set(ownerId, []);
      teamNames.get(ownerId).push(team.name);
    }));
    draw();
  };

  const createKey = async (row, days) => {
    const answer = await write(`/accounts/${encodeURIComponent(row.owner_id)}/api-keys`,
      {method: "POST", headers: send, body: JSON.stringify({days})},
      "accounts-problem", "The key was not made.", () => createKey(row, days));
    if (!answer) return;
    const made = await jsonOf(answer);
    if (!made) {
      show("accounts-problem", "The key was not shown. Revoke it and make a new key.");
      return;
    }
    el("new-key-value").value = made.key;
    el("new-key-copy").textContent = "Copy";
    el("new-key").hidden = false;
  };

  const revokeKey = async (key) => {
    const sure = await confirmAction({
      title: `Revoke the API Key “${key.label}” of ${named(key.owner_id)}?`,
      body: `The program that sends this key can no longer call ${brandName()} with it.`,
      action: "Revoke the key",
    });
    const revoke = () => write(`/accounts/${path(key.owner_id)}/api-keys/${path(key.id)}`,
      {method: "DELETE"}, "accounts-problem", "The key was not revoked.", revoke);
    if (sure) await revoke();
  };

  const revokeInvitation = async (invitation) => {
    const sure = await confirmAction({
      title: `Revoke the Invitation “${invitation.note || "No note"}”?`,
      body: "The link of the Invitation stops working.",
      action: "Revoke the Invitation",
    });
    const revoke = () => write(`/accounts/invitations/${path(invitation.id)}`,
      {method: "DELETE"}, "invitations-problem", "The invitation was not revoked.", revoke);
    if (sure) await revoke();
  };

  const copyButton = (copy, field) => el(copy).addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(el(field).value);
      el(copy).textContent = "Copied";
    } catch {
      el(field).select();
    }
  });
  copyButton("new-invitation-copy", "new-invitation-value");
  copyButton("new-key-copy", "new-key-value");
  Object.keys(kinds).forEach((name) => el(`filter-${name}`).addEventListener("click", () => {
    kind = name;
    drawAccounts();
  }));

  const createTeam = async () => {
    const made = await write("/teams", {method: "POST", headers: send,
      body: JSON.stringify({name: el("team-name").value})}, "teams-problem", "The Team was not made.", createTeam);
    if (!made) return;
    leaveGuard.setSaved(el("team-name"), "");
    leaveGuard.update();
  };
  el("team-create").addEventListener("click", createTeam);

  // Open `dialog` again and send its write: the retry after a login confirm
  // shows a refusal in the dialog, beside its fields.
  const reopen = (dialog, send) => {
    dialog.showModal();
    return send();
  };

  const inviteDialog = el("invite-dialog");
  const openInvite = () => {
    refusedDialog = null;
    leaveGuard.setSaved(el("invite-note"), "");
    leaveGuard.setSaved(el("invite-role"), "member");
    show("invite-problem", "");
    inviteDialog.showModal();
  };
  el("invite-button").addEventListener("click", openInvite);
  el("invite-cancel").addEventListener("click", () => inviteDialog.close());
  const invite = async () => {
    const note = el("invite-note").value.trim();
    const body = note ? {role: el("invite-role").value, note} : {role: el("invite-role").value};
    const answer = await fetch("/accounts/invitations",
      {method: "POST", headers: send, body: JSON.stringify(body)});
    refusedDialog = null;
    if (await recentLogin.refused(answer, () => reopen(inviteDialog, invite))) {
      inviteDialog.close();
      refusedDialog = inviteDialog;
      return;
    }
    if (!answer.ok) {
      show("invite-problem", await messageOf(answer, "The invitation was not made."));
      return;
    }
    const made = await jsonOf(answer);
    inviteDialog.close();
    if (!made) {
      show("page-problem", "The link was not shown. Revoke the invitation and make a new one.");
    } else {
      el("new-invitation-value").value = made.link;
      el("new-invitation-copy").textContent = "Copy";
      el("new-invitation").hidden = false;
    }
    await load();
  };
  el("invite-save").addEventListener("click", invite);

  const machineDialog = el("machine-dialog");
  const openMachine = () => {
    refusedDialog = null;
    leaveGuard.setSaved(el("machine-name"), "");
    show("machine-problem", "");
    machineDialog.showModal();
  };
  el("machine-button").addEventListener("click", openMachine);
  el("machine-cancel").addEventListener("click", () => machineDialog.close());
  const makeMachine = async () => {
    const answer = await fetch("/accounts/machines",
      {method: "POST", headers: send, body: JSON.stringify({name: el("machine-name").value})});
    refusedDialog = null;
    if (await recentLogin.refused(answer, () => reopen(machineDialog, makeMachine))) {
      machineDialog.close();
      refusedDialog = machineDialog;
      return;
    }
    if (!answer.ok) {
      show("machine-problem", await messageOf(answer, "The account was not made."));
      return;
    }
    machineDialog.close();
    await load();
  };
  el("machine-save").addEventListener("click", makeMachine);

  // The unsaved changes: each changed field of an open dialog, the name of a
  // new Team, and each changed name of a Team that is open to edit.
  leaveGuard.watch(() => leaveGuard.openEdits(inviteDialog, [el("invite-role"), el("invite-note")])
    + leaveGuard.openEdits(machineDialog, [el("machine-name")])
    + leaveGuard.editedCount([el("team-name"), ...el("teams").querySelectorAll("input")]));
  // Each dialog with a write, by its ID: the step that opens it, its fields
  // and its save button. The dialog that waits is an open one, or one whose
  // write was refused.
  const dialogs = {
    "invite-dialog": {open: openInvite, fields: ["invite-role", "invite-note"], save: "invite-save"},
    "machine-dialog": {open: openMachine, fields: ["machine-name"], save: "machine-save"},
  };
  const waitingDialog = () => [inviteDialog, machineDialog].find((dialog) => dialog.open) ?? refusedDialog;
  // Open a kept dialog again with its values, and give the focus to its save.
  const putDialog = (kept) => {
    if (typeof kept !== "object" || kept === null || !Object.hasOwn(dialogs, kept.id)) return;
    const dialog = dialogs[kept.id];
    dialog.open();
    for (const id of dialog.fields) {
      if (typeof kept.values?.[id] === "string") el(id).value = kept.values[id];
    }
    el(dialog.save).focus();
  };

  // A page with recent-login writes asks for the login at open (ADR 0139),
  // and keeps its unsaved values across a provider login. The page puts the
  // values back, and the person sends the write again.
  load().then(() => {
    recentLogin.atOpen(data);
    recentLogin.keep({
      account: data.login_account,
      revision: () => null,
      edits: () => {
        const dialog = waitingDialog();
        const teamName = el("team-name").value;
        if (!dialog && !teamName && !editing.size) return null;
        return {
          tab: tabNames.find((name) => el(`tab-${name}`).getAttribute("aria-selected") === "true"),
          teamName,
          renames: [...editing],
          dialog: dialog ? {id: dialog.id, values: Object.fromEntries(dialogs[dialog.id].fields.map((id) => [id, el(id).value]))} : null,
        };
      },
      apply: (kept) => {
        if (tabNames.includes(kept.tab)) selectTab(kept.tab);
        if (typeof kept.teamName === "string") el("team-name").value = kept.teamName;
        for (const entry of Array.isArray(kept.renames) ? kept.renames : []) {
          if (Array.isArray(entry) && typeof entry[1] === "string" && teams.some((team) => team.id === entry[0])) editing.set(entry[0], entry[1]);
        }
        drawTeams();
        putDialog(kept.dialog);
        leaveGuard.update();
        return [];
      },
      resume: null,
    });
  });
})();
