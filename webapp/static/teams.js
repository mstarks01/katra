// The Teams page: each Team, its members and the frameworks whose audience
// names it (ADR 0148). Each value the server sends reaches the page as a text
// node, never as markup.
(() => {
  const el = (id) => document.getElementById(id);
  const send = {"Content-Type": "application/json"};
  let data = {teams: [], accounts: []};
  // The Team whose delete waits for a confirmation.
  let deleting = null;

  const show = (text) => {
    el("teams-problem").textContent = text;
    el("teams-problem").hidden = !text;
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
  const account = (ownerId) => data.accounts.find((row) => row.owner_id === ownerId);
  const label = (row) => (row.web_login ? row.name : `${row.name} (Machine Account)`);
  const path = (...parts) => parts.map(encodeURIComponent).join("/");

  // A change, then a new read of the page data. `passed` runs after a
  // change that passed.
  const change = async (url, init, fallback, passed = () => {}) => {
    show("");
    const answer = await fetch(url, init);
    if (await recentLogin.refused(answer, () => change(url, init, fallback, passed))) return;
    if (!answer.ok) show(await messageOf(answer, fallback));
    else passed();
    await load();
  };

  const card = (team) => {
    const box = node("section", undefined, "card");
    box.append(node("h2", team.name));
    const naming = node("div", undefined, "actions");
    const name = node("input");
    name.type = "text";
    name.value = team.name;
    name.maxLength = data.max_name_chars;
    name.setAttribute("aria-label", `Name of ${team.name}`);
    naming.append(name, button("Save the name", () => change(`/teams/${path(team.id)}/name`,
      {method: "PUT", headers: send, body: JSON.stringify({name: name.value})}, "The name was not saved.")));
    box.append(naming, node("h3", "Members"));
    if (!team.members.length) box.append(node("p", "The Team has no member.", "muted"));
    team.members.forEach((ownerId) => {
      const row = node("div", undefined, "row");
      const held = account(ownerId);
      row.append(node("span", held ? label(held) : ownerId),
        button("Remove", () => change(`/teams/${path(team.id, "members", ownerId)}`,
          {method: "DELETE"}, "The account was not removed.")));
      box.append(row);
    });
    const outside = data.accounts.filter((row) => !team.members.includes(row.owner_id));
    if (outside.length) {
      const adding = node("div", undefined, "actions");
      const pick = node("select");
      pick.setAttribute("aria-label", `An account to add to ${team.name}`);
      outside.forEach((row) => {
        const option = node("option", label(row));
        option.value = row.owner_id;
        pick.append(option);
      });
      adding.append(pick, button("Add", () => change(`/teams/${path(team.id, "members", pick.value)}`,
        {method: "PUT"}, "The account was not added.")));
      box.append(adding);
    }
    box.append(node("h3", "Framework access"), node("p", team.frameworks.length
      ? `The audience of ${team.frameworks.join(", ")} names this Team.`
      : "No framework restriction names this Team.", "muted"));
    if (deleting === team.id) {
      const confirm = node("div", undefined, "confirm");
      confirm.setAttribute("role", "alert");
      confirm.append(node("strong", `Delete ${team.name}?`), node("p", team.frameworks.length
        ? `The delete takes the Team out of the audience of ${team.frameworks.join(", ")}. `
          + "A framework whose audience becomes empty stays restricted, and only administrators can run it."
        : "The delete changes no framework audience."), node("p", "The accounts and their work stay."));
      const actions = node("div", undefined, "actions");
      actions.append(button("Delete the Team", () => {
        deleting = null;
        change(`/teams/${path(team.id)}`, {method: "DELETE"}, "The Team was not deleted.");
      }), button("Cancel", () => {
        deleting = null;
        draw();
      }));
      confirm.append(actions);
      box.append(confirm);
    } else {
      box.append(node("div", undefined, "actions"));
      box.lastChild.append(button("Delete the Team…", () => {
        deleting = team.id;
        draw();
      }));
    }
    return box;
  };

  const draw = () => {
    el("team-name").maxLength = data.max_name_chars;
    const list = el("teams");
    list.replaceChildren(...data.teams.map(card));
    if (!data.teams.length) list.append(node("p", "No Team exists yet.", "muted"));
  };

  const load = async () => {
    const answer = await fetch("/teams/list");
    const read = answer.ok ? await jsonOf(answer) : null;
    if (!read) {
      show(await messageOf(answer, "The Teams could not be read."));
      return;
    }
    data = read;
    draw();
  };

  el("team-create").addEventListener("click", async () => {
    await change("/teams", {method: "POST", headers: send,
      body: JSON.stringify({name: el("team-name").value})}, "The Team was not made.",
      () => { el("team-name").value = ""; });
  });

  // A page with recent-login writes asks for the login at open (ADR 0139).
  load().then(() => recentLogin.atOpen(data));
})();
