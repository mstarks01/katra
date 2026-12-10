// The Framework access page: one card for each framework that the install
// carries, with its audience of Teams and accounts (ADR 0148, #2426 D6). Each
// value the server sends reaches the page as a text node, never as markup.
(() => {
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  let data = {frameworks: [], teams: [], accounts: []};
  // The open frameworks whose card shows the form of a first audience entry.
  const restricting = new Set();

  const show = (text) => {
    el("access-problem").textContent = text;
    el("access-problem").hidden = !text;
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
  const teamName = (id) => data.teams.find((team) => team.id === id)?.name ?? id;
  const accountName = (ownerId) => {
    const row = data.accounts.find((account) => account.owner_id === ownerId);
    if (!row) return ownerId;
    return row.web_login ? row.name : `${row.name} (Machine Account)`;
  };

  const change = async (name, init, fallback) => {
    show("");
    const answer = await fetch(`/framework-access/${encodeURIComponent(name)}`, init);
    if (await recentLogin.refused(answer, () => change(name, init, fallback))) return;
    if (!answer.ok) show(await messageOf(answer, fallback));
    await load();
  };
  // Send the audience `teams` and `accounts` of the framework `name`.
  const setAudience = (name, teams, accounts) => {
    restricting.delete(name);
    return change(name, {method: "PUT", headers: send, body: JSON.stringify({teams, accounts})},
      "The audience was not saved.");
  };

  const card = (framework) => {
    const {name, restriction} = framework;
    const box = node("section", undefined, "card");
    const head = node("div", undefined, "actions");
    head.append(node("h2", name), node("span", restriction ? "Restricted" : "Open to every account", "tag"));
    box.append(head);
    const audience = restriction ?? {teams: [], accounts: []};
    if (!restriction && !restricting.has(name)) {
      box.append(node("p", "Every account can run it.", "muted"));
      box.lastChild.append(" ", button("Restrict…", () => {
        restricting.add(name);
        draw();
      }));
      return box;
    }
    if (restriction) {
      const chips = node("div", undefined, "chips");
      chips.append(node("span", "Audience:"));
      audience.teams.forEach((id) => {
        const chip = node("span", `Team: ${teamName(id)}`, "chip");
        chip.append(button("✕", () => setAudience(name, audience.teams.filter((one) => one !== id), audience.accounts), "quiet"));
        chip.lastChild.setAttribute("aria-label", `Remove the Team ${teamName(id)} from the audience of ${name}`);
        chips.append(chip);
      });
      audience.accounts.forEach((ownerId) => {
        const chip = node("span", `Account: ${accountName(ownerId)}`, "chip");
        chip.append(button("✕", () => setAudience(name, audience.teams, audience.accounts.filter((one) => one !== ownerId)), "quiet"));
        chip.lastChild.setAttribute("aria-label", `Remove the account ${accountName(ownerId)} from the audience of ${name}`);
        chips.append(chip);
      });
      box.append(chips);
      if (!audience.teams.length && !audience.accounts.length) {
        box.append(node("p", `The audience is empty, so only administrators can run ${name}. `
          + "Add a Team or an account, or remove the restriction.", "problem"));
      }
    }
    const adding = node("div", undefined, "actions");
    const pick = node("select");
    pick.setAttribute("aria-label", `A Team or an account to add to the audience of ${name}`);
    data.teams.filter((team) => !audience.teams.includes(team.id)).forEach((team) => {
      const option = node("option", `Team: ${team.name}`);
      option.value = `team:${team.id}`;
      pick.append(option);
    });
    data.accounts.filter((row) => !audience.accounts.includes(row.owner_id)).forEach((row) => {
      const option = node("option", `Account: ${accountName(row.owner_id)}`);
      option.value = `account:${row.owner_id}`;
      pick.append(option);
    });
    const add = button("Add to the audience", () => {
      const [kind, id] = [pick.value.slice(0, pick.value.indexOf(":")), pick.value.slice(pick.value.indexOf(":") + 1)];
      setAudience(name, kind === "team" ? [...audience.teams, id] : audience.teams,
        kind === "account" ? [...audience.accounts, id] : audience.accounts);
    }, "primary");
    add.disabled = !pick.options.length;
    adding.append(pick, add);
    if (restriction) {
      adding.append(button("Remove the restriction", async () => {
        const sure = await confirmAction({
          title: `Remove the restriction of ${name}?`,
          body: `${name} opens to every account. A new restriction needs each Team and each account of the audience again.`,
          action: "Remove the restriction",
        });
        if (sure) await change(name, {method: "DELETE"}, "The restriction was not removed.");
      }, "danger"));
    } else {
      adding.append(button("Cancel", () => {
        restricting.delete(name);
        draw();
      }));
    }
    box.append(adding);
    return box;
  };

  const draw = () => {
    el("frameworks").replaceChildren(...data.frameworks.map(card));
    leaveGuard.update();
  };

  const load = async () => {
    const answer = await fetch("/framework-access/list");
    const read = answer.ok ? await jsonOf(answer) : null;
    if (!read) {
      show(await messageOf(answer, "The frameworks could not be read."));
      return;
    }
    data = read;
    draw();
  };

  // The unsaved changes: each restriction that waits for its first audience
  // entry.
  leaveGuard.watch(() => restricting.size);
  // A page with recent-login writes asks for the login at open (ADR 0139).
  load().then(() => recentLogin.atOpen(data));
})();
