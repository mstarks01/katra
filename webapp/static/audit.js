// The Audit page (ADR 0145): the Audit Records of the filter, newest first,
// the export of the same filter as JSON Lines, and the chain check. The list
// opens on the filter of the page's URL, or on the last 24 hours. Each value
// the server sends, and each value of the URL, reaches the page as a text
// node, never as markup.
(() => {
  const el = (id) => document.getElementById(id);
  const node = (tag, text, className) => {
    const item = document.createElement(tag);
    if (text !== undefined && text !== null) item.textContent = text;
    if (className) item.className = className;
    return item;
  };
  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };

  // The event filter: one group of options for each subject, in the order
  // that the server sends.
  // Each option shows the label of its event and sends the event name.
  JSON.parse(el("audit-event-groups").textContent).forEach(([label, events]) => {
    const group = node("optgroup");
    group.label = label;
    events.forEach(([event, eventLabel]) => {
      const option = node("option", eventLabel);
      option.value = event;
      group.append(option);
    });
    el("filter-event").append(group);
  });

  // The field of each key of the query. A time field holds a local time,
  // which the query states as UTC.
  const FIELDS = [
    ["since", "filter-since", "time"],
    ["until", "filter-until", "time"],
    ["event", "filter-event"],
    ["outcome", "filter-outcome"],
    ["account", "filter-account"],
    ["record", "filter-record"],
  ];
  const localTime = (date) => {
    const local = new Date(date);
    local.setMinutes(local.getMinutes() - local.getTimezoneOffset());
    return local.toISOString().slice(0, 19);
  };

  // The start time that the page shows where the filter sets none: the
  // server's default. The query leaves it out while the field still holds
  // it, so the server decides the default for each filter.
  let defaultSince = "";

  // The query of the filter in the form.
  const query = () => {
    const params = new URLSearchParams();
    for (const [name, id, kind] of FIELDS) {
      const value = el(id).value.trim();
      if (!value || (id === "filter-since" && value === defaultSince)) continue;
      params.set(name, kind === "time" ? new Date(value).toISOString() : value);
    }
    return params.toString();
  };

  // The form shows the filter of the URL. The page sends the URL's query
  // itself to the server, which checks it as it checks the form's query, so
  // a value that a field cannot hold is refused and not dropped.
  const opened = new URLSearchParams(location.search);
  for (const [name, id, kind] of FIELDS) {
    const value = opened.get(name);
    if (value === null) continue;
    if (kind !== "time") {
      el(id).value = value;
      continue;
    }
    const time = new Date(value);
    if (!Number.isNaN(time.getTime())) el(id).value = localTime(time);
  }

  const who = (row) => {
    if (row.name || row.owner_id) return `${row.name ?? ""} ${row.email ? `<${row.email}> ` : ""}(${row.owner_id ?? "no account"})`.trim();
    if (row.sub) return `${row.issuer} ${row.sub}`;
    return "Katra";
  };

  // The target of a record: its kind and ID, or the framework that a
  // Framework Restriction record names.
  const target = (row) => {
    if (row.target_kind) return `${row.target_kind} ${row.target_id ?? ""}`;
    return row.framework_name ? `Framework ${row.framework_name}` : "";
  };

  const line = (row) => {
    const tr = node("tr");
    const seq = node("td");
    seq.append(node("span", String(row.seq)), node("br"), node("code", `${row.hash.slice(0, 12)}…`));
    seq.title = `hash ${row.hash}\nprevious ${row.prev_hash}`;
    tr.append(
      seq,
      node("td", new Date(row.time).toLocaleString()),
      node("td", row.event_label),
      node("td", row.outcome, row.outcome === "refused" ? "refused" : ""),
      node("td", who(row)),
      node("td", row.client_address ?? ""),
      node("td", target(row)),
      node("td", Object.keys(row.detail).length ? JSON.stringify(row.detail) : ""),
    );
    return tr;
  };

  const load = async (filter) => {
    el("audit-export").href = `/audit/export.jsonl${filter ? `?${filter}` : ""}`;
    const answer = await fetch(`/audit/records${filter ? `?${filter}` : ""}`);
    if (!answer.ok) {
      show("audit-problem", await messageOf(answer, "Katra could not read the records."));
      return;
    }
    const data = await jsonOf(answer);
    if (!data) {
      show("audit-problem", "Katra could not read the records.");
      return;
    }
    show("audit-problem", "");
    if (!el("filter-since").value && data.since) {
      defaultSince = localTime(data.since);
      el("filter-since").value = defaultSince;
    }
    const record = new URLSearchParams(filter).get("record");
    el("audit-one-text").textContent = record ? `The list shows Audit Record ${record} only.` : "";
    el("audit-one").hidden = !record;
    const list = el("audit-list");
    list.replaceChildren(...data.records.slice().reverse().map(line));
    if (!data.records.length) {
      const empty = node("tr");
      const cell = node("td", "No record matches the filter.", "muted");
      cell.colSpan = 8;
      empty.append(cell);
      list.append(empty);
    }
    show("audit-more", data.more ? `The list shows the newest ${data.records.length} records. The export holds each record of the filter.` : "");
  };

  // A new filter replaces the URL, so a copy of the link opens the same
  // list, and Back leaves the page.
  el("audit-filters").addEventListener("submit", (event) => {
    event.preventDefault();
    const filter = query();
    history.replaceState(null, "", `${location.pathname}${filter ? `?${filter}` : ""}`);
    load(filter);
  });

  el("audit-check").addEventListener("click", async () => {
    el("audit-check").disabled = true;
    try {
      const answer = await fetch("/audit/check", {method: "POST"});
      if (!answer.ok) {
        show("audit-problem", await messageOf(answer, "Katra could not check the chain."));
        return;
      }
      const data = await jsonOf(answer);
      if (!data) {
        show("audit-problem", "Katra could not check the chain.");
        return;
      }
      const broken = data.broken_at;
      show("audit-result", broken === null
        ? "The chain is whole: each record holds the hash of the record before it."
        : `The chain breaks at record ${broken}. Each administrator sees a banner until a check from this page finds no break.`);
    } finally {
      el("audit-check").disabled = false;
    }
  });

  load(opened.toString());
})();
