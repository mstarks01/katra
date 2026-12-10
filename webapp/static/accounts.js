// The Accounts and Teams page, in three tabs. Accounts: each account with a
// link to its page, its Teams, and the API Keys of each Machine Account (ADRs
// 0146, 0151). Teams: each Team, its members and the frameworks whose
// restriction names it (ADR 0148). Invitations: the open Invitations (ADR
// 0137). Each value the server sends reaches the page as a text node, never
// as markup. A new key and a new invitation link each show once, in their own
// field, and the page does not keep them after a reload.
(() => {
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  // The page draws only after the first load, which gives each limit.
  let data = {accounts: [], keys: [], invitations: []};
  let teams = [];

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
  const account = (ownerId) => data.accounts.find((row) => row.owner_id === ownerId);
  const named = (ownerId) => account(ownerId)?.name ?? ownerId;
  const label = (row) => (row.web_login ? row.name : `${row.name} (Machine Account)`);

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
    el("accounts-list").replaceChildren(...data.accounts.filter(kinds[kind][1]).map((row) => {
      const line = node("tr");
      const link = node("a", row.name);
      link.href = `/accounts/${encodeURIComponent(row.owner_id)}`;
      const marks = node("td");
      if (row.disabled) marks.append(node("span", "Disabled", "tag"));
      if (row.made_by_recovery) marks.append(node("span", "Made by a recovery", "tag"));
      // A passkey administrator account beside an OIDC source (ADR 0151).
      if (row.passkey_administrator) marks.append(node("span", "Passkey administrator", "tag"));
      const held = teams.filter((team) => team.members.includes(row.owner_id)).map((team) => team.name);
      line.append(
        cell(link),
        node("td", row.web_login ? "Person" : "Machine Account"),
        node("td", row.role),
        node("td", held.join(", ")),
        marks,
        keyCell(row),
      );
      return line;
    }));
  };

  const teamRow = (team, typed) => {
    const name = node("input");
    name.type = "text";
    name.dataset.team = team.id;
    name.maxLength = data.max_name_chars;
    name.setAttribute("aria-label", `Name of ${team.name}`);
    leaveGuard.setSaved(name, team.name);
    // A redraw after another write keeps a typed name that waits.
    if (typed !== undefined) name.value = typed;
    const rename = () => write(`/teams/${path(team.id)}/name`,
      {method: "PUT", headers: send, body: JSON.stringify({name: name.value})},
      "teams-problem", "The name was not saved.", rename);
    const naming = node("div", undefined, "actions");
    naming.append(name, button("Save the name", rename));

    const members = node("td");
    const list = node("ul", undefined, "members");
    team.members.forEach((ownerId) => {
      const held = account(ownerId);
      const remove = () => write(`/teams/${path(team.id, "members", ownerId)}`, {method: "DELETE"},
        "teams-problem", "The account was not removed.", remove);
      const line = node("li");
      line.append(node("span", held ? label(held) : ownerId),
        button("Remove", remove));
      list.append(line);
    });
    members.append(team.members.length ? list : node("p", "The Team has no member.", "muted"));
    const outside = data.accounts.filter((row) => !team.members.includes(row.owner_id));
    if (outside.length) {
      const pick = node("select");
      pick.setAttribute("aria-label", `An account to add to ${team.name}`);
      outside.forEach((row) => {
        const option = node("option", label(row));
        option.value = row.owner_id;
        pick.append(option);
      });
      // A refused add, such as a full Team, shows on the row of the Team.
      const problem = node("div", undefined, "problem");
      problem.id = `team-problem-${team.id}`;
      problem.setAttribute("role", "alert");
      problem.hidden = true;
      const add = (ownerId) => write(`/teams/${path(team.id, "members", ownerId)}`, {method: "PUT"},
        problem.id, "The account was not added.", () => add(ownerId));
      const adding = node("div", undefined, "actions");
      adding.append(pick, button("Add", () => add(pick.value)));
      members.append(adding, problem);
    }

    const frameworks = node("td");
    team.frameworks.forEach((framework, at) => {
      const link = node("a", framework.display_name);
      link.href = `/frameworks#framework-${encodeURIComponent(framework.name)}`;
      frameworks.append(...(at ? [", "] : []), link);
    });
    if (!team.frameworks.length) frameworks.append(node("span", "No restriction names this Team.", "muted"));

    const line = node("tr");
    line.append(cell(node("strong", team.name), naming), members, frameworks,
      cell(button("Delete the Team", () => deleteTeam(team), "danger")));
    return line;
  };

  const deleteTeam = async (team) => {
    const sure = await confirmAction({
      title: `Delete “${team.name}”?`,
      body: team.frameworks.length
        ? `The delete takes the Team out of the audience of ${team.frameworks.map((framework) => framework.display_name).join(", ")}. `
          + "A framework whose audience becomes empty stays restricted, and only administrators can run it."
        : "The delete changes no framework audience.",
      keep: "The accounts and their work stay.",
      action: "Delete the Team",
    });
    const remove = () => write(`/teams/${path(team.id)}`, {method: "DELETE"},
      "teams-problem", "The Team was not deleted.", remove);
    if (sure) await remove();
  };

  const drawTeams = () => {
    const typed = new Map([...el("teams").querySelectorAll("input")]
      .filter((field) => leaveGuard.editedCount([field]))
      .map((field) => [field.dataset.team, field.value]));
    el("teams").replaceChildren(...teams.map((team) => teamRow(team, typed.get(team.id))));
    el("teams-empty").hidden = teams.length > 0;
  };

  const drawInvitations = () => {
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
      + `Katra shows it only once, and it works once, for ${data.invitation_days} days.`;
    el("invite-rule").textContent = `The invitation needs a login in the last ${data.recent_login_minutes} minutes. `
      + "The person gives their own name and makes a passkey.";
    Object.entries(tabs).forEach(([name, [text, count]]) => {
      el(`tab-${name}`).textContent = `${text} (${count()})`;
    });
    drawAccounts();
    drawTeams();
    drawInvitations();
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
        show("page-problem", await messageOf(answer, "The accounts and Teams could not be read."));
        return;
      }
    }
    const [read, readTeams] = await Promise.all([jsonOf(listed), jsonOf(teamed)]);
    if (!read || !readTeams) {
      show("page-problem", "The accounts and Teams could not be read.");
      return;
    }
    show("page-problem", "");
    data = read;
    teams = readTeams.teams;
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
      body: "The program that sends this key can no longer call Katra with it.",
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
  el("invite-button").addEventListener("click", () => {
    leaveGuard.setSaved(el("invite-note"), "");
    leaveGuard.setSaved(el("invite-role"), "member");
    show("invite-problem", "");
    inviteDialog.showModal();
  });
  el("invite-cancel").addEventListener("click", () => inviteDialog.close());
  const invite = async () => {
    const note = el("invite-note").value.trim();
    const body = note ? {role: el("invite-role").value, note} : {role: el("invite-role").value};
    const answer = await fetch("/accounts/invitations",
      {method: "POST", headers: send, body: JSON.stringify(body)});
    if (await recentLogin.refused(answer, () => reopen(inviteDialog, invite))) {
      inviteDialog.close();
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
  el("machine-button").addEventListener("click", () => {
    leaveGuard.setSaved(el("machine-name"), "");
    show("machine-problem", "");
    machineDialog.showModal();
  });
  el("machine-cancel").addEventListener("click", () => machineDialog.close());
  const makeMachine = async () => {
    const answer = await fetch("/accounts/machines",
      {method: "POST", headers: send, body: JSON.stringify({name: el("machine-name").value})});
    if (await recentLogin.refused(answer, () => reopen(machineDialog, makeMachine))) {
      machineDialog.close();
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
  // new Team, and each changed name of a Team.
  leaveGuard.watch(() => leaveGuard.openEdits(inviteDialog, [el("invite-role"), el("invite-note")])
    + leaveGuard.openEdits(machineDialog, [el("machine-name")])
    + leaveGuard.editedCount([el("team-name"), ...el("teams").querySelectorAll("input")]));
  // A page with recent-login writes asks for the login at open (ADR 0139).
  load().then(() => recentLogin.atOpen(data));
})();
