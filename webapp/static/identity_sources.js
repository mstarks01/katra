// The Identity sources page (ADRs 0137, 0144, 0150, 0154): each source with
// its state and its actions, the test login and the claims that it showed,
// and the form of an OIDC source. Each value the server sends reaches the page
// as a text node, never as markup. The client secret never comes back.
(() => {
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  let data = {sources: []};
  // The source that the form edits, or null for a new source.
  let editing = null;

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
  const button = (text, act, className) => {
    const item = node("button", text, className);
    item.type = "button";
    item.addEventListener("click", act);
    return item;
  };
  // A button that puts ``text`` on the clipboard, for a value that the
  // administrator registers at the provider.
  const copyButton = (text) => {
    const item = button("Copy", async () => {
      try {
        await navigator.clipboard.writeText(text);
        item.textContent = "Copied";
      } catch {
        item.textContent = "Copy failed: select the text";
      }
    });
    item.className = "copy";
    return item;
  };
  const sourcePath = (source) => `/identity-sources/${encodeURIComponent(source.id)}`;

  // Send one write; a refusal shows its message in the page's problem box.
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
    const list = node("dl");
    const add = (term, value, copied = false) => {
      if (value === null || value === undefined || value === "") return;
      const shown = node("dd", value);
      if (copied) shown.append(copyButton(value));
      list.append(node("dt", term), shown);
    };
    add("Issuer", source.issuer);
    add("Client ID", source.client_id);
    add("Client authentication", source.token_endpoint_auth_method);
    add("Client secret", source.secret_set ? `set, changed ${day(source.secret_changed_at)}` : "");
    add("API audience", source.api_audience);
    add("Who can log in", source.kind === "passkey" ? "people with an Invitation"
      : source.admits === "open" ? "anybody the provider admits" : "people with an Invitation");
    add("Group claim", source.group_claim);
    const mapped = Object.entries(source.group_roles || {});
    add("Group mapping", mapped.map(([group, role]) => `${group} = ${role}`).join("; "));
    add("MFA rule", source.mfa_rule ? `${source.mfa_rule.claim} in ${source.mfa_rule.values.join(", ")}` : "");
    if (source.kind === "oidc" && source.client_id) {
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

  const card = (source) => {
    const item = node("li");
    item.id = source.id;
    const head = node("h2", source.name);
    const tags = node("p");
    tags.append(node("span", source.enabled ? "on" : "off", "tag"));
    if (source.for_people) tags.append(node("span", "logs people in", "tag"));
    else tags.append(node("span", "checks /v1 tokens only", "tag"));
    if (source.waits_for_test_login) tags.append(node("span", "waits for a test login", "tag warn"));
    if (source.secret_unreadable) {
      tags.append(node("span", "the client secret cannot be read: give it again", "tag warn"));
    }
    const actions = node("div", undefined, "source-actions");
    if (source.kind === "oidc" && source.client_id) {
      actions.append(button("Test login", () => testLogin(source)));
    }
    actions.append(button(source.enabled ? "Turn off" : "Turn on",
      () => setEnabled(source, !source.enabled)));
    if (source.kind === "oidc") {
      actions.append(button("Edit", () => openForm(source)));
      actions.append(button("Delete", () => remove(source), "danger"));
    }
    item.append(head, tags, facts(source), actions);
    return item;
  };

  const draw = () => {
    el("redirect-rule").replaceChildren(
      "Register this redirect URI at each provider: ",
      node("code", data.redirect_uri),
      copyButton(data.redirect_uri),
      ` Each change on this page needs a login in the last ${data.recent_login_minutes} minutes.`,
    );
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

  const openForm = (source) => {
    editing = source;
    el("source-heading").textContent = source ? `Edit ${source.name}` : "Add an OIDC source";
    el("issuer-field").hidden = Boolean(source);
    el("mfa-fields").hidden = !source;
    Object.entries(openingValues(source)).forEach(([id, value]) => leaveGuard.keep(el(id), value));
    el("secret-rule").textContent = source?.secret_set
      ? "The secret is set. Leave the field empty to keep it." : "Katra never shows the secret again.";
    show("source-problem", "");
    el("source-dialog").showModal();
  };

  const formBody = () => {
    const text = (id) => el(id).value.trim();
    const roles = {};
    text("source-group-roles").split("\n").forEach((line) => {
      const [group, role] = line.split("=").map((part) => part.trim());
      if (group && role) roles[group] = role;
    });
    const body = {
      name: text("source-name"),
      client_id: text("source-client-id") || null,
      client_secret: el("source-secret").value,
      api_audience: text("source-audience") || null,
      admits: el("source-admits").value,
      group_claim: text("source-group-claim") || null,
      group_roles: roles,
    };
    const file = editing ? "" : text("source-client-file");
    // The server reads the issuer, the client ID and the secret from a file,
    // and refuses a body that also gives one of the three.
    if (file) body.client_file = file;
    if (!editing && text("source-issuer")) body.issuer = text("source-issuer");
    const claim = el("source-mfa-claim").value;
    const values = text("source-mfa-values").split(",").map((v) => v.trim()).filter(Boolean);
    if (editing && claim) body.mfa_rule = {claim, values};
    return body;
  };

  el("add-button").addEventListener("click", () => openForm(null));
  el("source-cancel").addEventListener("click", () => el("source-dialog").close());
  el("source-save").addEventListener("click", async () => {
    show("source-problem", "");
    const path = editing ? sourcePath(editing) : "/identity-sources";
    const answer = await fetch(path, {method: editing ? "PUT" : "POST", headers: send,
      body: JSON.stringify(formBody())});
    if (await recentLogin.refused(answer)) {
      el("source-dialog").close();
      return;
    }
    if (!answer.ok) {
      const refused = await jsonOf(answer);
      show("source-problem", refusalMessage(refused) ?? "The save failed.");
      return;
    }
    el("source-dialog").close();
    await load();
  });

  // The unsaved changes: each changed field of the open form.
  leaveGuard.watch(() => (el("source-dialog").open
    ? leaveGuard.edited(Object.keys(openingValues(null)).map(el)) : 0));
  el("source-dialog").addEventListener("close", leaveGuard.update);
  load().then(() => recentLogin.atOpen(data));
})();
