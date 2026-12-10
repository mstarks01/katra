// The page of one account (ADRs 0137, 0142, 0143, 0151): its marks, its
// work, its role, its limits, its ways in with the removal of a passkey, its
// Link Codes, its sessions, the disable and the delete, which come last. Each value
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

  // Whether the account is a person's: a Machine Account's Link Code is a
  // bare code for its program, not a link.
  let person = true;

  // Each Limit Override field, by the key of the account's limits.
  const limitFields = {
    max_running_jobs: "limit-running",
    max_jobs_per_window: "limit-jobs",
    max_tokens_per_window: "limit-tokens",
    max_kept_jobs: "limit-kept",
  };

  const draw = (account) => {
    person = account.web_login;
    el("account-name").textContent = account.name;
    const tags = el("account-tags");
    tags.replaceChildren(node("span", account.role, "tag"));
    if (!account.web_login) tags.append(node("span", "Machine Account", "tag"));
    if (account.disabled) tags.append(node("span", "Disabled", "tag warn"));
    if (account.made_by_recovery) tags.append(node("span", "Made by a recovery", "tag warn"));
    el("work-jobs").href = `/?view=analyses&account=${encodeURIComponent(account.owner_id)}`;
    el("role-fixed").hidden = account.web_login;
    el("role-form").hidden = !account.web_login;
    leaveGuard.setSaved(el("role"), account.role);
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
        const remove = node("button", "Remove", "danger");
        remove.type = "button";
        remove.addEventListener("click", async () => {
          const sure = await confirmAction({
            title: `Remove the passkey “${passkey.name}”?`,
            body: "The passkey no longer logs in to this account, and each session that it started ends.",
            action: "Remove the passkey",
          });
          if (sure) await write("DELETE", `passkeys/${encodeURIComponent(passkey.id)}`, undefined, "ways-problem");
        });
        line.append(node("span", `Passkey: ${passkey.name}`),
          node("span", `made ${day(passkey.created_at)}, last use ${day(passkey.last_used_at)}`, "muted"),
          remove);
        ways.append(line);
      });
    });
    Object.entries(limitFields).forEach(([key, id]) => {
      leaveGuard.setSaved(el(id), account.limits[key] ?? "");
    });
    el("sessions").textContent = `${account.sessions} open ${account.sessions === 1 ? "session" : "sessions"}.`
      + ` An end of a session stops no job. An end needs ${recent}.`;
    el("sessions-end").hidden = account.sessions === 0;
    el("link-card").hidden = !account.takes_link_code;
    el("link-make").disabled = account.disabled;
    el("link-rule").textContent = (account.web_login
      ? "A Link Code lets the person register a new passkey on this account and remove the old ones."
      : "A Link Code lets the program bind its OIDC identity to this account:"
        + " it sends the code with its token to POST /v1/account/link.")
      + ` It works once, for ${account.link_code_days} days, and needs ${recent}.`;
    const codes = el("link-codes");
    codes.replaceChildren();
    account.link_codes.forEach((code) => {
      const line = node("div", undefined, "row");
      const revoke = node("button", "Revoke", "danger");
      revoke.type = "button";
      revoke.addEventListener("click", async () => {
        const sure = await confirmAction({
          title: "Revoke the Link Code?",
          body: "The Link Code stops working.",
          action: "Revoke the Link Code",
        });
        if (sure) await write("DELETE", `link-codes/${encodeURIComponent(code.id)}`, undefined, "link-problem");
      });
      line.append(node("span", `Open Link Code, made by ${code.made_by ?? "no account"}`
        + ` on ${day(code.created_at)}, expires ${day(code.expires_at)}`), revoke);
      codes.append(line);
    });
    el("status-text").textContent = (account.disabled
      ? "Disabled. No login works. The work stays."
      : "A disable stops each login and ends each session. Running jobs finish, and each queued job fails. The work stays.")
      + ` A disable and a re-enable need ${recent}.`;
    el("status-button").textContent = account.disabled ? "Re-enable" : "Disable";
    el("status-button").onclick = () => change("status", {enabled: account.disabled}, "status-problem");
    el("delete-rule").textContent = `The account holds ${account.jobs} ${account.jobs === 1 ? "job" : "jobs"}.`
      + ` Type ${account.jobs} to delete them. A delete needs ${recent}, and Katra refuses it`
      + " while a job of the account runs or waits in the queue.";
  };

  const load = async () => {
    const answer = await fetch(`${path}/detail`);
    if (!answer.ok) {
      show("account-problem", await messageOf(answer, "The account could not be read."));
      return null;
    }
    const account = await jsonOf(answer);
    if (!account) {
      show("account-problem", "The account could not be read.");
      return null;
    }
    el("account").hidden = false;
    draw(account);
    leaveGuard.update();
    return account;
  };

  const boxes = ["delete-problem", "role-problem", "status-problem", "ways-problem", "limits-problem", "link-problem", "sessions-problem"];
  // A write of `method` on the account's path `what`. An old login offers
  // the passkey confirm; any other refusal shows its message in `box`. A
  // write that ended the caller's own session goes to the login.
  const write = async (method, what, body, box) => {
    boxes.forEach((name) => show(name, ""));
    const sent = body === undefined ? {method} : {method, headers: send, body: JSON.stringify(body)};
    const answer = await fetch(`${path}/${what}`, sent);
    if (!(await recentLogin.refused(answer)) && !answer.ok) {
      show(box, await messageOf(answer, "Katra did not make the change."));
    }
    if (answer.ok && (await jsonOf(answer.clone()))?.session_ended) {
      leaveGuard.leave("/login");
      return answer;
    }
    await load();
    return answer;
  };
  const change = (what, body, box) => write("PUT", what, body, box);

  el("link-make").addEventListener("click", async () => {
    el("new-link").hidden = true;
    const answer = await write("POST", "link-codes", undefined, "link-problem");
    const made = answer.ok ? await jsonOf(answer) : null;
    if (!made) return;
    el("new-link-value").value = person ? made.link : made.code;
    el("new-link-copy").textContent = "Copy";
    el("new-link").hidden = false;
  });
  el("new-link-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(el("new-link-value").value);
      el("new-link-copy").textContent = "Copied";
    } catch {
      el("new-link-value").select();
    }
  });
  // A delete goes to the Accounts list, or to the login where it deleted
  // the caller's own account.
  el("delete-button").addEventListener("click", async () => {
    boxes.forEach((name) => show(name, ""));
    const typed = el("delete-jobs").value.trim();
    if (!/^[0-9]+$/.test(typed)) {
      show("delete-problem", "Type the job count of the account.");
      return;
    }
    const answer = await fetch(path, {method: "DELETE", headers: send, body: JSON.stringify({jobs: Number(typed)})});
    if (await recentLogin.refused(answer)) return;
    if (!answer.ok) {
      show("delete-problem", await messageOf(answer, "Katra did not delete the account."));
      return;
    }
    const deleted = await jsonOf(answer);
    leaveGuard.leave(deleted?.session_ended ? "/login" : "/accounts");
  });
  el("sessions-end").addEventListener("click", async () => {
    const sure = await confirmAction({
      title: `End each session of ${el("account-name").textContent}?`,
      body: "Each browser of the account must log in again.",
      keep: "Each job of the account keeps running.",
      action: "End the sessions",
    });
    if (sure) await write("DELETE", "sessions", undefined, "sessions-problem");
  });

  el("role-save").addEventListener("click", () => change("role", {role: el("role").value}, "role-problem"));
  el("limits-save").addEventListener("click", () => {
    const limits = Object.fromEntries(Object.entries(limitFields).map(([key, id]) => [key, el(id).value === "" ? null : Number(el(id).value)]));
    change("limits", limits, "limits-problem");
  });
  // The unsaved changes: the role and each limit that differs from the
  // account's.
  leaveGuard.watch(() => leaveGuard.editedCount([el("role"), ...Object.values(limitFields).map(el)]));
  // A page with recent-login writes asks for the login at open (ADR 0139).
  load().then((account) => account && recentLogin.atOpen(account));
})();
