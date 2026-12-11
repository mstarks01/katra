// The Sessions page (ADR 0139): each session of the caller's account, with
// its browser label, and the ends that need a recent login. Each value the
// server sends reaches the page as a text node, never as markup.
(() => {
  // The action of each end of other sessions.
  const END_SESSIONS = "End the sessions";
  // What each end of other sessions keeps.
  const THIS_SESSION_STAYS = "This session stays, and each job keeps running.";
  const el = (id) => document.getElementById(id);
  const when = (iso) => new Date(iso).toLocaleString();
  let ownerId = "";

  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };

  // Send an end, and name the refusal or the count.
  const end = async (path, done) => {
    show("sessions-problem", "");
    el("sessions-done").textContent = "";
    const answer = await fetch(path, {method: "DELETE"});
    if (await recentLogin.refused(answer)) return;
    if (!answer.ok) {
      show("sessions-problem", await messageOf(answer, `${brandName()} did not end the session.`));
      return;
    }
    el("sessions-done").textContent = done(answer.status === 204 ? null : await jsonOf(answer));
    await load();
  };
  const ended = (data) => `${brandName()} ended ${data?.ended ?? 0} ${data?.ended === 1 ? "session" : "sessions"}.`;

  const draw = (data) => {
    el("sessions-rule").textContent = "An end of a session stops no job. Each end needs a login in"
      + ` the last ${data.recent_login_minutes} minutes.`;
    const list = el("sessions-list");
    list.replaceChildren();
    data.sessions.forEach((session) => {
      const row = document.createElement("div");
      row.className = "row";
      const label = document.createElement("strong");
      label.textContent = session.browser_label;
      const times = document.createElement("span");
      times.textContent = `logged in ${when(session.login_at)}, last use ${when(session.last_used_at)}`;
      row.append(label, times);
      if (session.current) {
        const mark = document.createElement("span");
        mark.className = "muted";
        mark.textContent = "This session";
        row.append(mark);
      } else {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "danger";
        button.textContent = "End";
        button.addEventListener("click", async () => {
          const sure = await confirmAction({
            title: `End the session of ${session.browser_label}?`,
            body: "The browser of this session must log in again. A job that it started keeps running.",
            action: "End the session",
          });
          if (sure) await end(`/sessions/${encodeURIComponent(session.id)}`, () => `${brandName()} ended the session.`);
        });
        row.append(button);
      }
      list.append(row);
    });
    el("end-others").hidden = data.sessions.length < 2;
    el("end-install").hidden = !data.end_install;
  };

  const load = async () => {
    const answer = await fetch("/sessions/list");
    const data = answer.ok ? await jsonOf(answer) : null;
    if (!data) {
      show("sessions-problem", await messageOf(answer, "The sessions could not be read."));
      return null;
    }
    draw(data);
    return data;
  };

  el("end-others").addEventListener("click", async () => {
    const sure = await confirmAction({
      title: "End each other session?",
      body: "Each browser of your account but this one must log in again.",
      keep: THIS_SESSION_STAYS,
      action: END_SESSIONS,
    });
    if (sure) await end(`/accounts/${encodeURIComponent(ownerId)}/sessions`, ended);
  });
  el("end-install").addEventListener("click", async () => {
    const sure = await confirmAction({
      title: "End each session of the install?",
      body: "Each person and each browser must log in again, on each account.",
      keep: THIS_SESSION_STAYS,
      action: END_SESSIONS,
    });
    if (sure) await end("/sessions", ended);
  });
  (async () => {
    const data = await load();
    if (!data) return;
    ownerId = data.owner_id;
    recentLogin.atOpen(data);
  })();
})();
