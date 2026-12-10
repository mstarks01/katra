// The Accounts page: each account with a link to its page, the open
// Invitations (ADR 0137), and the API Keys of each Machine Account (ADRs
// 0146, 0151). Each value the server sends reaches the page as a text node,
// never as markup. A new key and a new invitation link each show once, in
// their own field, and the page does not keep them after a reload.
(() => {
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  // The page draws only after the first load, which gives each limit.
  let data = {accounts: [], keys: [], invitations: []};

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
  // The kind filter of the list (#2426 D3), with the label of each button.
  const kinds = {
    all: ["All", () => true],
    person: ["People", (account) => account.web_login],
    machine: ["Machine Accounts", (account) => !account.web_login],
  };
  let kind = "all";
  const named = (ownerId) => data.accounts.find((row) => row.owner_id === ownerId)?.name ?? ownerId;

  const keyLine = (key) => {
    const line = node("li");
    const used = key.last_used_at ? `last use ${day(key.last_used_at)}` : "never used";
    line.append(node("code", key.label), " ");
    const expiry = key.expired ? `expired ${day(key.expires_at)}` : `expires ${day(key.expires_at)}`;
    const state = key.expired ? "expired" : key.expiring ? "expiring" : "";
    line.append(node("span", expiry, state));
    line.append(`, ${used} `);
    const revoke = node("button", "Revoke", "danger");
    revoke.type = "button";
    revoke.addEventListener("click", () => revokeKey(key));
    line.append(revoke);
    return line;
  };

  const keyCell = (account) => {
    const cell = node("td");
    if (account.web_login) return cell;
    const held = data.keys.filter((key) => key.owner_id === account.owner_id);
    const list = node("ul", undefined, "keys");
    held.forEach((key) => list.append(keyLine(key)));
    cell.append(held.length ? list : node("span", "No API Key.", "muted"));
    const actions = node("div", undefined, "key-actions");
    const days = node("select");
    days.setAttribute("aria-label", `Life of a new key of ${account.name}`);
    data.key_days.forEach((count) => {
      const option = node("option", `${count} days`);
      option.value = String(count);
      option.selected = count === data.default_key_days;
      days.append(option);
    });
    const create = node("button", "Create an API Key");
    create.type = "button";
    const full = held.length >= data.max_keys;
    days.disabled = create.disabled = full;
    create.addEventListener("click", () => createKey(account, Number(days.value)));
    actions.append(days, create);
    if (full) actions.append(node("span", `A Machine Account holds at most ${data.max_keys} keys. Revoke one first.`, "hint"));
    cell.append(actions);
    return cell;
  };

  const draw = () => {
    el("invite-note").maxLength = data.max_note_chars;
    el("machine-name").maxLength = data.max_name_chars;
    el("new-invitation-rule").textContent = "Copy the link now and send it only to the person you invite. "
      + `Katra shows it only once, and it works once, for ${data.invitation_days} days.`;
    el("invite-rule").textContent = `The invitation needs a login in the last ${data.recent_login_minutes} minutes. `
      + "The person gives their own name and makes a passkey.";
    Object.entries(kinds).forEach(([name, [label, keep]]) => {
      el(`filter-${name}`).textContent = `${label} (${data.accounts.filter(keep).length})`;
      el(`filter-${name}`).setAttribute("aria-pressed", String(name === kind));
    });
    const rows = el("accounts-list");
    rows.replaceChildren();
    data.accounts.filter(kinds[kind][1]).forEach((account) => {
      const row = node("tr");
      const name = node("td", undefined, "name");
      const link = node("a", account.name);
      link.href = `/accounts/${encodeURIComponent(account.owner_id)}`;
      name.append(link);
      const marks = node("td");
      if (account.disabled) marks.append(node("span", "Disabled", "tag"));
      if (account.made_by_recovery) marks.append(node("span", "Made by a recovery", "tag"));
      // A passkey administrator account beside an OIDC source (ADR 0151).
      if (account.passkey_administrator) marks.append(node("span", "Passkey administrator", "tag"));
      row.append(
        name,
        node("td", account.web_login ? "Person" : "Machine Account"),
        node("td", account.role),
        marks,
        keyCell(account),
      );
      rows.append(row);
    });
    const waiting = el("invitations");
    waiting.replaceChildren();
    if (!data.invitations.length) waiting.append(node("li", "No open invitation.", "muted"));
    data.invitations.forEach((invitation) => {
      const line = node("li");
      line.append(node("strong", invitation.note || "No note"), node("span", invitation.role),
        node("span", `made by ${invitation.made_by ?? "no account"}`, "muted"),
        node("span", `expires ${day(invitation.expires_at)}`, "muted"));
      const revoke = node("button", "Revoke", "danger");
      revoke.type = "button";
      revoke.addEventListener("click", () => revokeInvitation(invitation));
      line.append(revoke);
      waiting.append(line);
    });
    const soon = data.keys.filter((key) => key.expiring);
    show(
      "expiring-keys",
      soon.length
        ? `${soon.length} API ${soon.length === 1 ? "Key expires" : "Keys expire"} in the next ${data.warning_days} days: `
          + soon.map((key) => `${named(key.owner_id)}, ${key.label}, on ${day(key.expires_at)}`).join("; ")
          + ". Create a second key, move the program to it, then revoke the first key."
        : "",
    );
  };

  const load = async () => {
    const answer = await fetch("/accounts/list");
    if (!answer.ok) {
      show("accounts-problem", await messageOf(answer, "The accounts could not be read."));
      return;
    }
    const read = await jsonOf(answer);
    if (!read) {
      show("accounts-problem", "The accounts could not be read.");
      return;
    }
    data = read;
    draw();
  };

  const createKey = async (account, days) => {
    show("accounts-problem", "");
    const answer = await fetch(`/accounts/${encodeURIComponent(account.owner_id)}/api-keys`,
      {method: "POST", headers: send, body: JSON.stringify({days})});
    if (await recentLogin.refused(answer)) return;
    if (!answer.ok) {
      show("accounts-problem", await messageOf(answer, "The key was not made."));
      return;
    }
    const made = await jsonOf(answer);
    if (!made) {
      show("accounts-problem", "The key was not shown. Revoke it and make a new key.");
      await load();
      return;
    }
    el("new-key-value").value = made.key;
    el("new-key-copy").textContent = "Copy";
    el("new-key").hidden = false;
    await load();
  };

  const revokeKey = async (key) => {
    const sure = await confirmAction({
      title: `Revoke the API Key “${key.label}” of ${named(key.owner_id)}?`,
      body: "The program that sends this key can no longer call Katra with it.",
      action: "Revoke the key",
    });
    if (!sure) return;
    show("accounts-problem", "");
    const answer = await fetch(
      `/accounts/${encodeURIComponent(key.owner_id)}/api-keys/${encodeURIComponent(key.id)}`,
      {method: "DELETE"});
    if (!answer.ok) {
      show("accounts-problem", await messageOf(answer, "The key was not revoked."));
    }
    await load();
  };

  const revokeInvitation = async (invitation) => {
    const sure = await confirmAction({
      title: `Revoke the Invitation “${invitation.note || "No note"}”?`,
      body: "The link of the Invitation stops working.",
      action: "Revoke the Invitation",
    });
    if (!sure) return;
    show("accounts-problem", "");
    const answer = await fetch(`/accounts/invitations/${encodeURIComponent(invitation.id)}`,
      {method: "DELETE"});
    if (!answer.ok) {
      show("accounts-problem", await messageOf(answer, "The invitation was not revoked."));
    }
    await load();
  };

  const copyButton = (button, field) => el(button).addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(el(field).value);
      el(button).textContent = "Copied";
    } catch {
      el(field).select();
    }
  });
  copyButton("new-invitation-copy", "new-invitation-value");
  Object.keys(kinds).forEach((name) => el(`filter-${name}`).addEventListener("click", () => {
    kind = name;
    draw();
  }));

  const inviteDialog = el("invite-dialog");
  el("invite-button").addEventListener("click", () => {
    el("invite-note").value = "";
    el("invite-role").value = "member";
    show("invite-problem", "");
    inviteDialog.showModal();
  });
  el("invite-cancel").addEventListener("click", () => inviteDialog.close());
  el("invite-save").addEventListener("click", async () => {
    const note = el("invite-note").value.trim();
    const body = note ? {role: el("invite-role").value, note} : {role: el("invite-role").value};
    const answer = await fetch("/accounts/invitations",
      {method: "POST", headers: send, body: JSON.stringify(body)});
    if (await recentLogin.refused(answer)) {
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
      show("accounts-problem", "The link was not shown. Revoke the invitation and make a new one.");
    } else {
      el("new-invitation-value").value = made.link;
      el("new-invitation-copy").textContent = "Copy";
      el("new-invitation").hidden = false;
    }
    await load();
  });

  el("new-key-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(el("new-key-value").value);
      el("new-key-copy").textContent = "Copied";
    } catch {
      el("new-key-value").select();
    }
  });

  const dialog = el("machine-dialog");
  el("machine-button").addEventListener("click", () => {
    el("machine-name").value = "";
    show("machine-problem", "");
    dialog.showModal();
  });
  el("machine-cancel").addEventListener("click", () => dialog.close());
  el("machine-save").addEventListener("click", async () => {
    const answer = await fetch("/accounts/machines",
      {method: "POST", headers: send, body: JSON.stringify({name: el("machine-name").value})});
    if (await recentLogin.refused(answer)) {
      dialog.close();
      return;
    }
    if (!answer.ok) {
      show("machine-problem", await messageOf(answer, "The account was not made."));
      return;
    }
    dialog.close();
    await load();
  });

  // The unsaved changes: each changed field of an open dialog.
  const dialogFields = [[inviteDialog, ["invite-role", "invite-note"]], [dialog, ["machine-name"]]];
  leaveGuard.watch(() => dialogFields.reduce((sum, [box, ids]) => sum + (box.open ? leaveGuard.edited(ids.map(el)) : 0), 0));
  dialogFields.forEach(([box]) => box.addEventListener("close", leaveGuard.update));
  // A page with recent-login writes asks for the login at open (ADR 0139).
  load().then(() => recentLogin.atOpen(data));
})();
