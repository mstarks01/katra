// The page of one account (ADRs 0137, 0143): its marks, its work, its role,
// its ways in, its sessions and the disable, which comes last. Each value
// the server sends reaches the page as a text node, never as markup.
(() => {
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  // The server writes the account's ID into the page.
  const ownerId = el("main").dataset.owner;
  const path = `/accounts/${encodeURIComponent(ownerId)}`;

  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };
  const day = (iso) => (iso ? new Date(iso).toLocaleDateString() : "never");
  const node = (tag, text, className) => {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (className) item.className = className;
    return item;
  };

  // How a Principal joined its account: one entry for each name of
  // `katra.account_model.LinkMethod`.
  const joined = {
    setup: "the first setup",
    invitation: "an Invitation",
    link_code: "a Link Code",
    open_source: "a first login on an open source",
  };

  const draw = (account) => {
    el("account-name").textContent = account.name;
    const tags = el("account-tags");
    tags.replaceChildren(node("span", account.role, "tag"));
    if (!account.web_login) tags.append(node("span", "Machine Account", "tag"));
    if (account.disabled) tags.append(node("span", "Disabled", "tag warn"));
    if (account.made_by_recovery) tags.append(node("span", "Made by a recovery", "tag warn"));
    el("work-jobs").href = `/?view=analyses&account=${encodeURIComponent(account.owner_id)}`;
    el("role-fixed").hidden = account.web_login;
    el("role-form").hidden = !account.web_login;
    el("role").value = account.role;
    const recent = `a login in the last ${account.recent_login_minutes} minutes`;
    el("role-rule").textContent = `A role change needs ${recent}. It applies at the account's next request.`;
    const ways = el("ways");
    ways.replaceChildren();
    if (!account.principals.length) ways.append(node("p", "No way in.", "muted"));
    account.principals.forEach((principal) => {
      const row = node("div", undefined, "row");
      row.append(node("strong", principal.source),
        node("span", `linked ${day(principal.linked_at)} by ${joined[principal.link_method]}, last login ${day(principal.last_login_at)}`));
      ways.append(row);
      principal.passkeys.forEach((passkey) => {
        const line = node("div", undefined, "row");
        line.append(node("span", `Passkey: ${passkey.name}`),
          node("span", `made ${day(passkey.created_at)}, last use ${day(passkey.last_used_at)}`, "muted"));
        ways.append(line);
      });
    });
    el("sessions").textContent = `${account.sessions} open ${account.sessions === 1 ? "session" : "sessions"}. An end of a session stops no job.`;
    el("status-text").textContent = (account.disabled
      ? "Disabled. No login works. The work stays."
      : "A disable stops each login and ends each session. Running jobs finish, and each queued job fails. The work stays.")
      + ` A disable and a re-enable need ${recent}.`;
    el("status-button").textContent = account.disabled ? "Re-enable" : "Disable";
    el("status-button").onclick = () => change("status", {enabled: account.disabled}, "status-problem");
  };

  const load = async () => {
    const answer = await fetch(`${path}/detail`);
    if (!answer.ok) {
      show("account-problem", await messageOf(answer, "The account could not be read."));
      return;
    }
    const account = await jsonOf(answer);
    if (!account) {
      show("account-problem", "The account could not be read.");
      return;
    }
    el("account").hidden = false;
    draw(account);
  };

  const change = async (what, body, box) => {
    show("role-problem", "");
    show("status-problem", "");
    const answer = await fetch(`${path}/${what}`, {method: "PUT", headers: send, body: JSON.stringify(body)});
    if (!answer.ok) show(box, await messageOf(answer, "Katra did not make the change."));
    await load();
  };

  el("role-save").addEventListener("click", () => change("role", {role: el("role").value}, "role-problem"));
  load();
})();
