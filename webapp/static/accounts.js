// The Accounts page: each account, and the API Keys of each Machine Account
// (ADRs 0146, 0151). Each value the server sends reaches the page as a text
// node, never as markup. A new key shows once, in its own field, and the page
// does not keep it after a reload.
(() => {
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  // The page draws only after the first load, which gives each limit.
  let data = {accounts: [], keys: []};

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
  const named = (ownerId) => data.accounts.find((row) => row.owner_id === ownerId)?.name ?? ownerId;

  const keyLine = (key) => {
    const line = node("li");
    const used = key.last_used_at ? `last use ${day(key.last_used_at)}` : "never used";
    line.append(node("code", key.label), " ");
    const expiry = key.expired ? `expired ${day(key.expires_at)}` : `expires ${day(key.expires_at)}`;
    const state = key.expired ? "expired" : key.expiring ? "expiring" : "";
    line.append(node("span", expiry, state));
    line.append(`, ${used} `);
    const revoke = node("button", "Revoke");
    revoke.type = "button";
    revoke.addEventListener("click", () => revokeKey(key));
    line.append(revoke);
    return line;
  };

  const keyCell = (account) => {
    const cell = node("td");
    if (account.kind !== "machine") return cell;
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
    const rows = el("accounts-list");
    rows.replaceChildren();
    data.accounts.forEach((account) => {
      const row = node("tr");
      row.append(
        node("td", account.name, "name"),
        node("td", account.kind === "machine" ? "Machine Account" : "Person"),
        node("td", account.disabled ? `${account.role}, disabled` : account.role),
        keyCell(account),
      );
      rows.append(row);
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
    show("accounts-problem", "");
    const answer = await fetch(
      `/accounts/${encodeURIComponent(key.owner_id)}/api-keys/${encodeURIComponent(key.id)}`,
      {method: "DELETE"});
    if (!answer.ok) {
      show("accounts-problem", await messageOf(answer, "The key was not revoked."));
    }
    await load();
  };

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
    if (!answer.ok) {
      show("machine-problem", await messageOf(answer, "The account was not made."));
      return;
    }
    dialog.close();
    await load();
  });

  load();
})();
