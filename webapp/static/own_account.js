// The page of the caller's own account (ADR 0151): its passkeys, with a
// rename and a removal, a new passkey, whose rename opens with the name that
// Katra gave it (#2425 D3), and after a change the offer to end the other
// sessions. Each value the server sends reaches the page as a text
// node, never as markup.
(() => {
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  const day = (iso) => (iso ? new Date(iso).toLocaleDateString() : "never");
  let account = null;

  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };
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

  // The answer to a write: an old login offers the passkey confirm, and any
  // other refusal shows its message. Whether the write went through.
  const accepted = async (answer) => {
    if (answer.ok) return true;
    if (!(await recentLogin.refused(answer))) {
      show("passkeys-problem", await messageOf(answer, `${brandName()} did not make the change.`));
    }
    return false;
  };

  // After an add or a removal, offer to end the other sessions (ASVS 7.4.3).
  const offer = () => {
    const others = account.other_sessions;
    el("offer").hidden = others === 0;
    el("offer-text").textContent = `You have ${others} other ${others === 1 ? "session" : "sessions"}.`
      + " If you changed passkeys because a device is lost or shared, end them.";
  };

  const rename = (row, passkey) => {
    const field = node("input");
    field.value = passkey.name;
    field.maxLength = account.max_name_chars;
    field.setAttribute("aria-label", "A name for this passkey");
    const save = button("Save", async () => {
      show("passkeys-problem", "");
      const answer = await fetch(`/account/passkeys/${encodeURIComponent(passkey.id)}`,
        {method: "PUT", headers: send, body: JSON.stringify({name: field.value})});
      if (await accepted(answer)) await load();
    });
    row.replaceChildren(field, save, button("Cancel", () => draw()));
    field.focus();
  };

  const remove = async (passkey) => {
    const sure = await confirmAction({
      title: `Remove the passkey “${passkey.name}”?`,
      body: "The passkey no longer logs you in, and each session that it started ends.",
      action: "Remove the passkey",
    });
    if (!sure) return;
    show("passkeys-problem", "");
    const answer = await fetch(
      `/accounts/${encodeURIComponent(account.owner_id)}/passkeys/${encodeURIComponent(passkey.id)}`,
      {method: "DELETE"});
    if (!(await accepted(answer))) return;
    const removed = await jsonOf(answer);
    if (removed?.session_ended) {
      location.assign("/login");
      return;
    }
    await load();
    offer();
  };

  // Open the rename of the passkey that `pick` finds, as after a new one.
  const renameWhere = (pick) => {
    const at = account.passkeys.findIndex(pick);
    if (at >= 0) rename(el("passkeys").children[at], account.passkeys[at]);
  };

  const draw = () => {
    el("who").textContent = `${account.name} · ${account.role}`;
    // A passkey login does not go through the provider of an OIDC session,
    // so such a session gets no passkey (ADRs 0151, 0154).
    el("passkeys-card").hidden = !account.on_passkey_source;
    el("passkeys-heading").textContent = `Passkeys (${account.passkeys.length} of ${account.max_passkeys})`;
    el("passkeys-rule").textContent = "Each passkey logs you in from one device. An add or a removal"
      + ` needs a login in the last ${account.recent_login_minutes} minutes.`;
    const list = el("passkeys");
    list.replaceChildren();
    account.passkeys.forEach((passkey) => {
      const row = node("div", undefined, "row");
      row.append(node("strong", passkey.name),
        node("span", `added ${day(passkey.created_at)}, last used ${day(passkey.last_used_at)}`, "muted"));
      if (passkey.current) row.append(node("span", "started this session", "muted"));
      row.append(button("Rename", () => rename(row, passkey)), button("Remove", () => remove(passkey), "danger"));
      list.append(row);
    });
    el("add-passkey").disabled = account.passkeys.length >= account.max_passkeys;
  };

  const load = async () => {
    const answer = await fetch("/account/detail");
    const data = answer.ok ? await jsonOf(answer) : null;
    if (!data) {
      show("account-problem", await messageOf(answer, "Your account could not be read."));
      return false;
    }
    account = data;
    draw();
    return true;
  };

  el("add-passkey").addEventListener("click", async () => {
    show("passkeys-problem", "");
    let added;
    try {
      added = await passkeys.add();
    } catch (error) {
      if (error.reason === "reauth-required") recentLogin.needed();
      else show("passkeys-problem", error.message);
      return;
    }
    await load();
    offer();
    renameWhere((passkey) => passkey.id === added.id);
  });
  el("offer-keep").addEventListener("click", () => { el("offer").hidden = true; });
  el("offer-end").addEventListener("click", async () => {
    const answer = await fetch(`/accounts/${encodeURIComponent(account.owner_id)}/sessions`,
      {method: "DELETE"});
    if (!(await accepted(answer))) return;
    el("offer").hidden = true;
    await load();
  });
  (async () => {
    if (!(await load())) return;
    recentLogin.atOpen(account);
    // A Link Code login comes here with this mark, to offer the end of the
    // other sessions (#2425 D5).
    // The passkey of the Link Code started this session, so its rename opens.
    if (location.hash === "#end-others") {
      history.replaceState(null, "", location.pathname);
      offer();
      renameWhere((passkey) => passkey.current);
    }
  })();
})();
