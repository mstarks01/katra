// PROTOTYPE for ticket #2572: the review page of a Reading. Never merges.
//
// Three variants via ?variant=A|B|C, two hosts via ?host=files|form, three
// stub readings via ?scenario=normal|large|no-dfd, and ?boxes=1 to show what a
// box for each part (a position on the image) would add. State lives in this
// page only. Every name is set through text nodes, never through innerHTML.

const startPrototype = () => {
  const VARIANTS = {
    A: "Rows: a table for parts, groups and flows",
    B: "Canvas: drag parts between zone boxes",
    C: "Doubts first: walk only the doubtful items",
    D: "Report-style drawing, image as a thumbnail, then the tools",
    E: "Edit in the drawing: no tool panels",
  };
  const SCENARIOS = {
    normal: "Network diagram, 7 elements",
    large: "Large diagram, 24 elements",
    "no-dfd": "Not a diagram (no_dfd)",
  };
  const HOSTS = { files: "Files page", form: "Analysis form" };
  const TYPES = {
    external_entity: "External entity",
    process: "Process",
    data_store: "Data store",
    unknown: "Not sure (unknown)",
  };
  const DIRECTIONS = { one: "→ one way", two: "↔ two ways", none: "— no direction" };
  const NO_DFD = {
    not_a_diagram: "This image is not a diagram. Upload a diagram of the system.",
    other_diagram: "This diagram shows no components and no connections, so it gives no data-flow facts.",
    unreadable: "The model could not read this image. Try a sharper export or a larger size.",
    other: "The model could not read a data-flow diagram from this image.",
  };

  // The hash holds variant-scenario-host-boxes, e.g. #B-normal-files-0; the
  // query string works too.
  const [hv, hs, hh, hb] = location.hash.slice(1).split("-");
  const params = new URLSearchParams(location.search);
  if (hv) {
    params.set("variant", hv);
    params.set("scenario", hs === "nodfd" ? "no-dfd" : hs || "normal");
    params.set("host", hh || "files");
    params.set("boxes", hb || "0");
  }
  const variant = VARIANTS[params.get("variant")] ? params.get("variant") : "A";
  const scenario = SCENARIOS[params.get("scenario")] ? params.get("scenario") : "normal";
  const host = HOSTS[params.get("host")] ? params.get("host") : "files";
  const boxes = params.get("boxes") === "1";

  // ---- helpers ---------------------------------------------------------------

  const h = (tag, attrs = {}, ...children) => {
    const element = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (key === "on") {
        for (const [event, handler] of Object.entries(value)) element.addEventListener(event, handler);
      } else if (key === "class") element.className = value;
      else if (key === "value") element.value = value;
      else if (value === true) element.setAttribute(key, "");
      else if (value !== false && value != null) element.setAttribute(key, value);
    }
    element.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
    return element;
  };
  const SVG = "http://www.w3.org/2000/svg";
  const s = (tag, attrs = {}, text) => {
    const element = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, value);
    if (text != null) element.textContent = text;
    return element;
  };
  const select = (options, value, onChange, label) =>
    h("select", { "aria-label": label, on: { change: (e) => onChange(e.target.value) } },
      Object.entries(options).map(([k, v]) => h("option", { value: k, selected: k === value }, v)));
  const input = (value, onChange, label, placeholder) =>
    h("input", { type: "text", value, "aria-label": label, placeholder, maxlength: label === "Data" ? 1000 : 200,
      on: { change: (e) => onChange(e.target.value) } });

  // ---- stub readings -----------------------------------------------------------

  // `box` is where a part sits on the image. The schema of #2569 holds no box;
  // the image drawing uses it, and ?boxes=1 shows what a reading box would add.
  const normal = () => ({
    outcome: "dfd",
    file: "checkout-network.png",
    model: "base tier · claude-sonnet-4-6",
    groups: [
      { id: "g1", name: "DMZ", name_stated: true, kind: "trust_zone", parent: "", box: [170, 40, 190, 250] },
      { id: "g2", name: "Internal network", name_stated: true, kind: "trust_zone", parent: "", box: [390, 40, 300, 330] },
      { id: "g3", name: "Group 1", name_stated: false, kind: "group", parent: "g2", box: [405, 70, 170, 200] },
    ],
    nodes: [
      { id: "n1", name: "Customer", name_stated: true, technology: "", type: "external_entity", group: "", box: [40, 120, 90, 50] },
      { id: "n2", name: "WAF", name_stated: true, technology: "", type: "process", group: "g1", box: [200, 70, 120, 50] },
      { id: "n3", name: "Web portal", name_stated: true, technology: "nginx", type: "process", group: "g1", box: [200, 190, 120, 60] },
      { id: "n4", name: "Orders API", name_stated: true, technology: "Java", type: "process", group: "g3", box: [425, 95, 130, 60] },
      { id: "n5", name: "Box 1", name_stated: false, technology: "", type: "unknown", group: "g3", box: [425, 195, 130, 50] },
      { id: "n6", name: "Postgres", name_stated: true, technology: "", type: "data_store", group: "g2", box: [600, 280, 80, 70] },
      { id: "n7", name: "Stripe", name_stated: true, technology: "", type: "external_entity", group: "", box: [600, 400, 100, 50] },
    ],
    edges: [
      { id: "e1", from: "n1", to: "n2", data: "", protocol: "HTTPS", direction: "one" },
      { id: "e2", from: "n2", to: "n3", data: "", protocol: "", direction: "one" },
      { id: "e3", from: "n3", to: "n4", data: "orders", protocol: "REST", direction: "one" },
      { id: "e4", from: "n4", to: "n6", data: "", protocol: "SQL", direction: "one" },
      { id: "e5", from: "n4", to: "n7", data: "payments", protocol: "HTTPS", direction: "one" },
      { id: "e6", from: "n5", to: "n6", data: "", protocol: "", direction: "two" },
      { id: "e7", from: "n3", to: "g3", data: "metrics", protocol: "", direction: "one" },
    ],
  });

  const large = () => {
    const zones = ["Internet", "Edge", "App tier", "Data tier"];
    const groups = zones.map((name, i) => ({
      id: `g${i + 1}`, name, name_stated: i !== 0, kind: i === 0 ? "group" : "trust_zone", parent: "",
      box: [10 + i * 180, 20, 170, 500],
    }));
    const kinds = ["external_entity", "process", "process", "data_store"];
    const nodes = [];
    for (let i = 0; i < 24; i += 1) {
      const z = i % 4;
      const row = Math.floor(i / 4);
      const doubtful = i === 9 || i === 17;
      nodes.push({
        id: `n${i + 1}`,
        name: doubtful ? `Box ${i === 9 ? 1 : 2}` : `${["Partner", "Service", "Worker", "Store"][z]} ${row + 1}`,
        name_stated: !doubtful, technology: z === 3 ? "S3" : "", type: doubtful ? "unknown" : kinds[z],
        group: groups[z].id, box: [25 + z * 180, 50 + row * 75, 140, 50],
      });
    }
    const edges = nodes.slice(0, 20).map((n, i) => ({
      id: `e${i + 1}`, from: n.id, to: nodes[i + 1].id, data: i % 3 ? "" : "events", protocol: i % 2 ? "HTTPS" : "", direction: "one",
    }));
    return { outcome: "dfd", file: "platform-overview.jpg", model: "base tier · claude-sonnet-4-6", groups, nodes, edges };
  };

  const noDfd = () => ({
    outcome: "no_dfd", reason: "not_a_diagram", note: "The image shows a photo of a meeting room whiteboard with a shopping list.",
    file: "IMG_2231.jpeg", model: "base tier · claude-sonnet-4-6", groups: [], nodes: [], edges: [],
  });

  // The upload's code flattens what the model reported, before the review:
  // each element takes its nearest trust boundary, a plain group goes, a data
  // flow that ends at a plain group ends at that group's nearest trust
  // boundary, and every trust boundary stands alone.
  const flatten = (raw) => {
    const byId = new Map(raw.groups.map((g) => [g.id, g]));
    const nearest = (id) => {
      let g = byId.get(id);
      while (g && g.kind !== "trust_zone") g = byId.get(g.parent);
      return g ? g.id : "";
    };
    return {
      ...raw,
      groups: raw.groups.filter((g) => g.kind === "trust_zone").map((g) => ({ ...g, parent: "" })),
      nodes: raw.nodes.map((n) => ({ ...n, group: nearest(n.group) })),
      edges: raw.edges.flatMap((e) => {
        const end = (x) => (byId.has(x) ? nearest(x) : x);
        const from = end(e.from);
        const to = end(e.to);
        return from && to ? [{ ...e, from, to }] : [];
      }),
    };
  };
  const original = flatten({ normal, large, "no-dfd": noDfd }[scenario]());
  const reading = structuredClone(original);

  // ---- rules the page reads ---------------------------------------------------

  const groupOf = (id) => reading.groups.find((g) => g.id === id);
  const nodeOf = (id) => reading.nodes.find((n) => n.id === id);
  const endName = (id) => (nodeOf(id) || groupOf(id) || { name: "(deleted)" }).name;
  const isGroupEnd = (id) => Boolean(groupOf(id));
  // The nearest trust_zone group that contains the part (#2569 decision 4).
  const zoneOf = (node) => {
    let g = groupOf(node.group);
    while (g && g.kind !== "trust_zone") g = groupOf(g.parent);
    return g ? g.name : "unknown";
  };
  const doubts = () => [
    ...reading.groups.filter((g) => !g.name_stated).map((g) => ({ kind: "group", id: g.id, why: "The model made this name up." })),
    ...reading.nodes.filter((n) => !n.name_stated || n.type === "unknown").map((n) => ({
      kind: "node", id: n.id,
      why: [!n.name_stated && "The model made this name up.", n.type === "unknown" && "The model could not tell the type."].filter(Boolean).join(" "),
    })),
    ...reading.edges.filter((e) => isGroupEnd(e.from) || isGroupEnd(e.to)).map((e) => ({
      kind: "edge", id: e.id, why: "One end is a trust boundary, not an element, so the gate does not check this data flow.",
    })),
  ];
  const changes = () => {
    const before = JSON.stringify(original);
    let count = 0;
    for (const list of ["groups", "nodes", "edges"]) {
      const ids = new Set([...original[list], ...reading[list]].map((x) => x.id));
      for (const id of ids) {
        const a = original[list].find((x) => x.id === id);
        const b = reading[list].find((x) => x.id === id);
        if (JSON.stringify(a) !== JSON.stringify(b)) count += 1;
      }
    }
    return before === JSON.stringify(reading) ? 0 : count;
  };
  const removeNode = (id) => {
    reading.nodes = reading.nodes.filter((n) => n.id !== id);
    reading.edges = reading.edges.filter((e) => e.from !== id && e.to !== id);
  };
  const removeGroup = (id) => {
    const g = groupOf(id);
    for (const n of reading.nodes) if (n.group === id) n.group = g.parent;
    for (const c of reading.groups) if (c.parent === id) c.parent = g.parent;
    reading.groups = reading.groups.filter((x) => x.id !== id);
    for (const e of reading.edges) {
      if (e.from === id || e.to === id) e[e.from === id ? "from" : "to"] = "";
    }
  };

  // The Mermaid text code writes from the reading (#2569 decision 14).
  const mermaid = () => {
    const shape = {
      external_entity: (l) => `["${l}"]`, process: (l) => `("${l}")`,
      data_store: (l) => `[("${l}")]`, unknown: (l) => `{{"${l}"}}`,
    };
    const enc = (t) => t.replace(/[\"#%&<>`|]/g, (c) => `#${c.charCodeAt(0)};`);
    const pos = new Map();
    reading.nodes.forEach((n, i) => pos.set(n.id, `n${i}`));
    reading.groups.forEach((g, i) => pos.set(g.id, `z${i}`));
    const lines = ["flowchart LR",
      "%% Shapes: id[name] is an external entity, id(name) a process, id[(name)] a data store, id{{name}} an unknown type."];
    const nodeLine = (n, pad) => {
      const label = enc(n.technology ? `${n.name} (${n.technology})` : n.name);
      return `${pad}${pos.get(n.id)}${shape[n.type](label)}`;
    };
    const walk = (parent, pad) => {
      for (const g of reading.groups.filter((x) => x.parent === parent)) {
        const title = g.kind === "trust_zone" ? `Trust zone: ${g.name}` : g.name;
        lines.push(`${pad}subgraph ${pos.get(g.id)}["${enc(title)}"]`);
        for (const n of reading.nodes.filter((x) => x.group === g.id)) lines.push(nodeLine(n, `${pad}  `));
        walk(g.id, `${pad}  `);
        lines.push(`${pad}end`);
      }
    };
    for (const n of reading.nodes.filter((x) => !x.group)) lines.push(nodeLine(n, "  "));
    walk("", "  ");
    const arrow = { one: "-->", two: "<-->", none: "---" };
    for (const e of reading.edges) {
      if (!pos.get(e.from) || !pos.get(e.to)) continue;
      const label = [e.data, e.protocol && (e.data ? `(${e.protocol})` : e.protocol)].filter(Boolean).join(" ");
      lines.push(`  ${pos.get(e.from)} ${arrow[e.direction]}${label ? `|"${enc(label)}"|` : ""} ${pos.get(e.to)}`);
    }
    return lines.join("\n");
  };

  // ---- the uploaded image (a stub drawing) -----------------------------------------

  const drawImage = () => {
    const svg = s("svg", { viewBox: scenario === "large" ? "0 0 730 540" : "0 0 720 470", role: "img",
      "aria-label": `The uploaded image ${original.file}` });
    if (original.outcome === "no_dfd") {
      svg.setAttribute("viewBox", "0 0 400 300");
      svg.append(s("rect", { x: 20, y: 20, width: 360, height: 260, fill: "#f4f4ef", stroke: "#999" }));
      ["eggs", "milk", "coffee", "call plumber"].forEach((t, i) =>
        svg.append(s("text", { x: 60, y: 80 + i * 40, "font-family": "cursive", "font-size": 22, fill: "#245" }, `– ${t}`)));
      return svg;
    }
    for (const g of original.groups) {
      const [x, y, w, hgt] = g.box;
      svg.append(s("rect", { x, y, width: w, height: hgt, rx: 6, fill: "none", stroke: g.kind === "trust_zone" ? "#c0392b" : "#888",
        "stroke-dasharray": g.id === "g1" ? "8 5" : "0", "stroke-width": 2, "data-key": g.id }));
      if (g.name_stated) svg.append(s("text", { x: x + 8, y: y + 16, "font-size": 13, "font-weight": 700, fill: "#c0392b" }, g.name));
    }
    const centre = (id) => {
      const it = original.nodes.find((n) => n.id === id) || original.groups.find((g) => g.id === id);
      const [x, y, w, hgt] = it.box;
      return [x + w / 2, y + hgt / 2];
    };
    const marker = s("marker", { id: "arr", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" });
    marker.append(s("path", { d: "M0,0 L10,5 L0,10 z", fill: "#333" }));
    const defs = s("defs");
    defs.append(marker);
    svg.append(defs);
    for (const e of original.edges) {
      const [x1, y1] = centre(e.from);
      const [x2, y2] = centre(e.to);
      svg.append(s("line", { x1, y1, x2, y2, stroke: "#333", "stroke-width": 1.5, "marker-end": "url(#arr)",
        "marker-start": e.direction === "two" ? "url(#arr)" : "", "data-key": e.id }));
      const label = [e.data, e.protocol].filter(Boolean).join(" / ");
      if (label) svg.append(s("text", { x: (x1 + x2) / 2 + 4, y: (y1 + y2) / 2 - 4, "font-size": 11, fill: "#333" }, label));
    }
    for (const n of original.nodes) {
      const [x, y, w, hgt] = n.box;
      const attrs = { "data-key": n.id, fill: "#eef4fb", stroke: "#2c5d8a", "stroke-width": 2 };
      if (n.type === "data_store") svg.append(s("ellipse", { ...attrs, cx: x + w / 2, cy: y + hgt / 2, rx: w / 2, ry: hgt / 2 }));
      else svg.append(s("rect", { ...attrs, x, y, width: w, height: hgt, rx: n.type === "external_entity" ? 0 : 10 }));
      if (n.name_stated) {
        svg.append(s("text", { x: x + w / 2, y: y + hgt / 2 + (n.technology ? -2 : 4), "text-anchor": "middle", "font-size": 13 }, n.name));
        if (n.technology) svg.append(s("text", { x: x + w / 2, y: y + hgt / 2 + 13, "text-anchor": "middle", "font-size": 11, fill: "#555" }, n.technology));
      }
    }
    return svg;
  };

  const highlight = (key, on) => {
    if (!boxes) return;
    for (const el of document.querySelectorAll(`svg [data-key="${key}"]`)) el.classList.toggle("svg-hot", on);
  };
  const hoverable = (el, key) => {
    el.addEventListener("mouseenter", () => highlight(key, true));
    el.addEventListener("mouseleave", () => highlight(key, false));
    el.addEventListener("focusin", () => highlight(key, true));
    el.addEventListener("focusout", () => highlight(key, false));
    return el;
  };

  const imagePane = () => h("div", { class: "image-pane" }, drawImage(),
    h("div", { class: "caption" }, `${original.file} · read by ${original.model}`,
      boxes ? " · hover an element to find it on the image" : " · the reading holds no position, so the page cannot point at an element"));

  // ---- shared chrome ---------------------------------------------------------------

  const tally = () => {
    const d = doubts();
    return h("div", { class: "tally" },
      h("span", {}, h("b", {}, String(reading.nodes.length)), " elements"),
      h("span", {}, h("b", {}, String(reading.edges.length)), " data flows"),
      h("span", {}, h("b", {}, String(reading.groups.filter((g) => g.kind === "trust_zone").length)), " trust boundaries"),
      h("span", {}, h("b", {}, String(d.length)), " to check"),
      h("span", {}, h("b", {}, String(changes())), " changed by you"));
  };

  const mermaidBox = () => h("details", {}, h("summary", {}, "Mermaid text the analysis gets"), h("pre", { class: "mermaid-text" }, mermaid()));

  const say = (text) => {
    const note = document.getElementById("proto-note");
    note.textContent = text;
    note.hidden = false;
  };
  const confirmBar = () => {
    const label = host === "files" ? "Confirm and save to Files" : "Confirm and use in this analysis";
    return h("div", { class: "confirm-bar" },
      h("span", { class: "hint" }, host === "form" ? "An unconfirmed reading is deleted after 24 hours." : "Files keeps the confirmed reading, not the image."),
      h("button", { type: "button", on: { click: () => say("PROTOTYPE: a new reading would replace this one.") } }, "Read again"),
      h("button", { type: "button", on: { click: () => say("PROTOTYPE: cancel drops the reading.") } }, "Cancel"),
      h("button", { type: "button", class: "primary", on: { click: () => say(`PROTOTYPE: confirmed with ${changes()} changes. The analysis gets the Mermaid text above.`) } }, label));
  };

  const hostHead = () => {
    if (host === "files") {
      return [h("h1", {}, "Files"), h("h2", {}, "Check the reading of ", h("q", {}, original.file)),
        h("p", { class: "muted" }, variant === "D"
          ? "Check each element against the image. Click an element, a trust boundary or a data flow to edit it, and press Delete to remove it. Double-click a name to rename it. Drag an element into another trust boundary to move it, and drag a trust boundary to reorder them. Drag from a connection point on an element to another element to add a data flow, and drag the end of a selected data flow to attach it elsewhere. Then confirm. An analysis uses only what you confirm."
          : "Check each part against the image, correct what is wrong, then confirm. An analysis uses only what you confirm.")];
    }
    return [h("h1", {}, "New analysis"),
      h("p", { class: "muted" }, "Description · Transcripts · ", h("b", {}, "Diagram"), " · Frameworks"),
      h("h2", {}, "Check the reading of ", h("q", {}, original.file)),
      h("p", { class: "muted" }, "Check each part against your image, correct what is wrong, then confirm to add it as this analysis's diagram.")];
  };

  const noDfdView = () => h("div", { class: "review" }, imagePane(), h("div", {},
    h("div", { class: "no-dfd", role: "alert" }, h("p", {}, h("b", {}, NO_DFD[reading.reason])),
      h("p", { class: "hint" }, "The model's note: ", reading.note)),
    h("div", { class: "confirm-bar" }, h("button", { type: "button" }, "Upload another image"), h("button", { type: "button" }, "Read again"))));

  const madeUp = (item) => (item.name_stated ? null : h("span", { class: "made-up", title: "The image shows no name here" }, "name made up"));
  const endOptions = () => Object.fromEntries([
    ...reading.nodes.map((n) => [n.id, n.name]),
    ...reading.groups.map((g) => [g.id, `${g.name} (group)`]),
  ]);
  const groupOptions = (except) => Object.fromEntries([["", "No trust boundary stated"],
    ...reading.groups.filter((g) => g.id !== except).map((g) => [g.id, g.name])]);

  // ---- variant A: rows ----------------------------------------------------------------

  let selected = null;
  const flowTable = () => {
    const flowRows = reading.edges.map((e) => hoverable(h("tr", { class: selected === e.id ? "hot" : "" },
      h("td", {}, select(endOptions(), e.from, (v) => { e.from = v; rerender(); }, "From")),
      h("td", {}, select(DIRECTIONS, e.direction, (v) => { e.direction = v; rerender(); }, "Direction")),
      h("td", {}, select(endOptions(), e.to, (v) => { e.to = v; rerender(); }, "To")),
      h("td", {}, input(e.data, (v) => { e.data = v; rerender(); }, "Data", "none stated")),
      h("td", {}, input(e.protocol, (v) => { e.protocol = v; rerender(); }, "Protocol", "none stated")),
      h("td", {}, isGroupEnd(e.from) || isGroupEnd(e.to) ? h("span", { class: "flag", title: "The gate does not check a flow with a group end" }, "group end") : null,
        h("button", { type: "button", on: { click: () => { reading.edges = reading.edges.filter((x) => x !== e); rerender(); } } }, "Delete"))), e.id));
    return h("div", { class: "files-table-wrap" }, h("table", { class: "rows" },
      h("thead", {}, h("tr", {}, ["From", "", "To", "Data", "Protocol", ""].map((c) => h("th", {}, c)))), h("tbody", {}, flowRows)));
  };

  const variantA = () => {
    const partRows = reading.nodes.map((n) => hoverable(h("tr", {},
      h("td", {}, input(n.name, (v) => { n.name = v; n.name_stated = true; rerender(); }, "Name"), madeUp(n)),
      h("td", {}, input(n.technology, (v) => { n.technology = v; rerender(); }, "Technology", "none stated")),
      h("td", {}, select(TYPES, n.type, (v) => { n.type = v; rerender(); }, "Type")),
      h("td", {}, select(groupOptions(), n.group, (v) => { n.group = v; rerender(); }, "Inside")),
      h("td", {}, zoneOf(n) === "unknown" ? h("i", { class: "muted" }, "unplaced") : zoneOf(n)),
      h("td", {}, h("button", { type: "button", on: { click: () => { removeNode(n.id); rerender(); } } }, "Delete"))), n.id));
    const groupRows = reading.groups.map((g) => hoverable(h("tr", {},
      h("td", {}, input(g.name, (v) => { g.name = v; g.name_stated = true; rerender(); }, "Name"), madeUp(g)),
      h("td", {}, select({ trust_zone: "Trust zone", group: "Group only" }, g.kind, (v) => { g.kind = v; rerender(); }, "Kind")),
      h("td", {}, select(groupOptions(g.id), g.parent, (v) => { g.parent = v; rerender(); }, "Inside")),
      h("td", {}, h("button", { type: "button", on: { click: () => { removeGroup(g.id); rerender(); } } }, "Delete"))), g.id));
    return h("div", { class: "review" }, imagePane(), h("div", {}, tally(),
      h("h3", {}, "Parts"),
      h("table", { class: "rows" }, h("thead", {}, h("tr", {}, ["Name", "Technology", "Type", "Inside", "Trust zone", ""].map((c) => h("th", {}, c)))), h("tbody", {}, partRows)),
      h("h3", {}, "Zones and groups"),
      h("table", { class: "rows" }, h("thead", {}, h("tr", {}, ["Name", "Kind", "Inside", ""].map((c) => h("th", {}, c)))), h("tbody", {}, groupRows)),
      h("h3", {}, "Flows"),
      flowTable(),
      mermaidBox(), confirmBar()));
  };

  // ---- variant B: canvas ------------------------------------------------------------------

  let made = 0;
  let imageOpen = false;
  const added = (item) => (item.added ? h("span", { class: "made-up", title: "Not in the image: you added it" }, "added by you") : null);
  const addPart = (groupId) => {
    made += 1;
    const n = { id: `new-n${made}`, name: `New element ${made}`, name_stated: true, technology: "", type: "unknown", group: groupId, added: true };
    reading.nodes.push(n);
    selected = n.id;
    rerender();
  };
  const addGroup = (parentId) => {
    made += 1;
    const g = { id: `new-g${made}`, name: `New trust boundary ${made}`, name_stated: true, kind: "trust_zone", parent: parentId, added: true };
    reading.groups.push(g);
    selected = g.id;
    rerender();
  };
  const variantB = (layout = "B") => {
    const chip = (n) => hoverable(h("div", {
      class: `chip${selected === n.id ? " selected" : ""}`, draggable: "true", "data-type": n.type, tabindex: 0,
      on: {
        dragstart: (ev) => ev.dataTransfer.setData("text/plain", n.id),
        click: () => { selected = n.id; rerender(); },
        keydown: (ev) => { if (ev.key === "Enter") { selected = n.id; rerender(); } },
      },
    }, n.name, " ", madeUp(n), added(n), h("small", {}, [TYPES[n.type], n.technology].filter(Boolean).join(" · "))), n.id);
    const dropTarget = (el, groupId) => {
      el.addEventListener("dragover", (ev) => { ev.preventDefault(); el.classList.add("over"); ev.stopPropagation(); });
      el.addEventListener("dragleave", () => el.classList.remove("over"));
      el.addEventListener("drop", (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        const n = nodeOf(ev.dataTransfer.getData("text/plain"));
        if (n) { n.group = groupId; rerender(); }
      });
      return el;
    };
    const box = (g) => hoverable(dropTarget(h("div", { class: `zone${g.kind === "trust_zone" ? " trust" : ""}` },
      h("header", {}, g.kind === "trust_zone" ? "Trust zone:" : "Group:", " ", g.name, madeUp(g), added(g),
        h("button", { type: "button", on: { click: () => { selected = g.id; rerender(); } } }, "Edit"),
        h("button", { type: "button", on: { click: () => addPart(g.id) } }, "+ Part"),
        h("button", { type: "button", on: { click: () => addGroup(g.id) } }, "+ Zone inside")),
      h("div", { class: "children" }, reading.nodes.filter((n) => n.group === g.id).map(chip),
        reading.groups.filter((c) => c.parent === g.id).map(box))), g.id), g.id);
    const outside = dropTarget(h("div", { class: "zone" }, h("header", {}, "Outside every group (unplaced)",
        h("button", { type: "button", on: { click: () => addPart("") } }, "+ Part"),
        h("button", { type: "button", on: { click: () => addGroup("") } }, "+ Zone")),
      h("div", { class: "children" }, reading.nodes.filter((n) => !n.group).map(chip))), "");

    // One field per row: its name above its control. A choice from a closed
    // set is a joined row of buttons. The actions sit last, split left and right.
    const field = (name, control) => h("label", { class: "field" }, h("span", { class: "field-name" }, name), control);
    const segmented = (name, options, value, pick) => h("div", { class: "field", role: "group", "aria-label": name },
      h("span", { class: "field-name" }, name),
      h("div", { class: "segmented" }, options.map(([k, v]) =>
        h("button", { type: "button", class: value === k ? "on" : "", "aria-pressed": String(value === k), on: { click: () => pick(k) } }, v))));
    const actions = (left, right) => h("div", { class: "actions" }, h("div", {}, left), right);
    const flowText = (e) => `${endName(e.from)} ${DIRECTIONS[e.direction].split(" ")[0]} ${endName(e.to)}`
      + (e.data || e.protocol ? `: ${[e.data, e.protocol].filter(Boolean).join(" (")}${e.data && e.protocol ? ")" : ""}` : "");
    const inspector = () => {
      const n = nodeOf(selected);
      const g = groupOf(selected);
      const e = reading.edges.find((x) => x.id === selected);
      if (n) {
        const others = Object.fromEntries([["", "+ Data flow to…"], ...Object.entries(endOptions()).filter(([k]) => k !== n.id)]);
        return h("div", { class: "inspector" }, h("b", {}, "Element"),
          field("Name", input(n.name, (v) => { n.name = v; n.name_stated = true; rerender(); }, "Name")),
          field("Technology", input(n.technology, (v) => { n.technology = v; rerender(); }, "Technology", "none stated")),
          segmented("Type", Object.entries(TYPES), n.type, (k) => { n.type = k; rerender(); }),
          field("Trust boundary", select(groupOptions(), n.group, (v) => { n.group = v; rerender(); }, "Trust boundary")),
          h("div", { class: "field" }, h("span", { class: "field-name" }, "Data flows"),
            h("ul", { class: "flow-list" }, reading.edges.filter((x) => x.from === n.id || x.to === n.id).map((x) => h("li", {},
              h("button", { type: "button", class: "link", on: { click: () => { selected = x.id; rerender(); } } }, flowText(x))))),
            select(others, "", (v) => {
              if (!v) return;
              made += 1;
              reading.edges.push({ id: `new-e${made}`, from: n.id, to: v, data: "", protocol: "", direction: "one", added: true });
              selected = `new-e${made}`;
              rerender();
            }, "Add a data flow to")),
          actions(null, h("button", { type: "button", class: "danger", on: { click: () => { removeNode(n.id); selected = null; rerender(); } } }, "Delete element")));
      }
      if (g) {
        return h("div", { class: "inspector" }, h("b", {}, g.kind === "trust_zone" ? "Trust boundary" : "Group"),
          field("Name", input(g.name, (v) => { g.name = v; g.name_stated = true; rerender(); }, "Name")),

          actions(h("button", { type: "button", on: { click: () => addPart(g.id) } }, "+ Element"),
            h("button", { type: "button", class: "danger", title: "Its elements stay, one level up", on: { click: () => { removeGroup(g.id); selected = null; rerender(); } } }, "Delete box")));
      }
      if (e) {
        const groupEnd = isGroupEnd(e.from) || isGroupEnd(e.to);
        return h("div", { class: "inspector" }, h("b", {}, "Data flow"), added(e),
          groupEnd ? h("p", { class: "flag" }, "One end is a trust boundary, not an element, so the gate does not check this data flow, and the drawing does not show it.") : null,
          h("div", { class: "field-row" },
            field("From", select(endOptions(), e.from, (v) => { e.from = v; rerender(); }, "From")),
            field("Direction", select(DIRECTIONS, e.direction, (v) => { e.direction = v; rerender(); }, "Direction")),
            field("To", select(endOptions(), e.to, (v) => { e.to = v; rerender(); }, "To"))),
          h("div", { class: "field-row" },
            field("Data", input(e.data, (v) => { e.data = v; rerender(); }, "Data", "none stated")),
            field("Protocol", input(e.protocol, (v) => { e.protocol = v; rerender(); }, "Protocol", "none stated"))),
          actions(null, h("button", { type: "button", class: "danger", on: { click: () => { reading.edges = reading.edges.filter((x) => x !== e); selected = null; rerender(); } } }, "Delete data flow")));
      }
      return h("div", { class: "inspector hint" }, "Select an element, a trust boundary or a data flow to edit it.");
    };
    const flows = h("details", {}, h("summary", {}, `All flows (${reading.edges.length})`),
      h("ul", {}, reading.edges.map((e) => hoverable(h("li", {}, `${endName(e.from)} ${DIRECTIONS[e.direction].split(" ")[0]} ${endName(e.to)}`,
        e.data || e.protocol ? `: ${[e.data, e.protocol].filter(Boolean).join(" / ")}` : "",
        isGroupEnd(e.from) || isGroupEnd(e.to) ? h("span", { class: "flag" }, " group end") : null), e.id))));
    const canvas = h("div", { class: "canvas" }, reading.groups.filter((g) => !g.parent).map(box), outside);
    if (layout === "D") {
      const pick = (d) => { selected = d.id; rerender(); };
      const label = (d) => (d.kind === "edge"
        ? (() => { const e = reading.edges.find((x) => x.id === d.id); return `Data flow ${endName(e.from)} → ${endName(e.to)}`; })()
        : `${d.kind === "group" ? "Trust boundary" : "Element"} ${(nodeOf(d.id) || groupOf(d.id)).name}`);
      const toCheck = h("ul", { class: "check-list" }, doubts().map((d) => hoverable(h("li", {},
        h("button", { type: "button", class: selected === d.id ? "on" : "", on: { click: () => pick(d) } }, label(d)),
        h("span", { class: "hint" }, ` ${d.why}`)), d.id)));
      return h("div", {}, tally(),
        h("div", { class: "stacked" },
          reportDrawing()),
        h("div", { class: "tools" },
          selected ? h("section", {}, h("h3", {}, "Selected"), inspector()) : null,
          h("section", {}, h("h3", {}, `To check (${doubts().length})`), toCheck)),
        mermaidBox(), confirmBar());
    }
    return h("div", { class: "review" }, imagePane(), h("div", {}, tally(),
      canvas, inspector(), flows, mermaidBox(), confirmBar()));
  };

  // ---- the report's drawing of the reading (variant D) ------------------------------------------

  const nearestZoneId = (node) => {
    let g = groupOf(node.group);
    while (g && g.kind !== "trust_zone") g = groupOf(g.parent);
    return g ? g.id : "";
  };
  const flowName = (e) => [e.data, e.protocol && (e.data ? `(${e.protocol})` : e.protocol)].filter(Boolean).join(" ") || "data flow";
  const thumbnail = () => h("div", { class: `thumb${imageOpen ? " pinned" : ""}`, tabindex: 0, role: "button",
            "aria-label": `Your image ${original.file}. Hover or focus to enlarge, click to keep it open.`,
            on: {
              click: () => { imageOpen = !imageOpen; rerender(); },
              keydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); imageOpen = !imageOpen; rerender(); } },
            } },
            h("div", { class: "thumb-small", title: "Your image" }, drawImage()),
            h("div", { class: "thumb-large" }, imagePane(), h("span", { class: "hint" }, imageOpen ? "Click to close" : "Click to keep open")));
  // A second press on the same label within 400 ms opens it for editing.
  let labelEdit = null;
  let lastTap = null;
  // A click on the item that is already selected clears the selection, after
  // 400 ms, so that the second click of a double-click can still open the editor.
  let clearing = null;
  const tapped = (kind, id, wasSelected) => {
    const now = Date.now();
    const twice = lastTap && lastTap.kind === kind && lastTap.id === id && now - lastTap.t < 400;
    lastTap = twice ? null : { kind, id, t: now };
    clearTimeout(clearing);
    if (twice) {
      labelEdit = { kind, id };
    } else if (wasSelected) {
      clearing = setTimeout(() => { if (selected === id && !labelEdit) { selected = null; rerender(); } }, 400);
    }
  };
  // The legend draws each shape and line with the drawing's own classes, so
  // it always matches the drawing.
  const legend = () => {
    const swatch = (draw) => { const svg = s("svg", { viewBox: "0 0 40 24", "aria-hidden": "true" }); draw(svg); return svg; };
    const element = (kind, shape) => swatch((svg) => { const g = s("g", { class: `element ${kind}` }); shape(g); svg.append(g); });
    const box = (rx) => (g) => g.append(s("rect", { x: 3, y: 4, width: 34, height: 16, rx, class: "element-box" }));
    const line = (kind) => swatch((svg) => {
      svg.append(s("path", { d: "M3,12 H31", class: `flow ${kind}`.trim() }),
        s("path", { d: "M31,8 L37,12 L31,16 z", class: `arrowhead ${kind === "crosses" ? "crosses" : ""}`.trim() }));
    });
    const items = [
      [element("entity", box(1.5)), "External entity"],
      [element("process", box(8)), "Process"],
      [element("store", (g) => g.append(s("rect", { x: 3, y: 4, width: 34, height: 16, class: "element-fill" }),
        s("path", { d: "M3,4 H37 M3,20 H37", class: "element-line" }))), "Data store"],
      [element("unknown", (g) => g.append(s("polygon", { points: "9,4 31,4 37,12 31,20 9,20 3,12", class: "element-box" }))), "Type not sure"],
      [line(""), "Data flow"],
      [line("crosses"), "Crosses a trust boundary"],
      [line("undecided"), "May cross: a trust boundary is not stated"],
      [swatch((svg) => svg.append(s("rect", { x: 2, y: 2, width: 36, height: 20, rx: 4, class: "zone-box" }))), "Trust boundary"],
    ];
    return h("ul", { class: "model-diagram legend", "aria-label": "Legend" },
      items.map(([icon, label]) => h("li", {}, icon, h("span", {}, label))));
  };
  const reportDrawing = () => {
    const note = (n) => [!n.name_stated && "name made up", n.added && "added by you"].filter(Boolean).join(", ");
    const element = (n) => ({ id: n.id, name: n.name, trust_zone: nearestZoneId(n), note: note(n) });
    const of = (type) => reading.nodes.filter((n) => n.type === type).map(element);
    const flows = reading.edges.filter((e) => nodeOf(e.from) && nodeOf(e.to))
      .map((e) => ({ id: e.id, name: flowName(e), source: e.from, destination: e.to, direction: e.direction }));
    const model = {
      external_entities: of("external_entity"), processes: of("process"), data_stores: of("data_store"), unknowns: of("unknown"),
      data_flows: flows, trust_boundaries: reading.groups.filter((g) => g.kind === "trust_zone").map((g) => ({ id: g.id, name: g.name })),
      zone_order: reading.zone_order,
      fill_width: document.getElementById("proto-root").clientWidth,
    };
    const crossings = flows.flatMap((f) => {
      const a = nearestZoneId(nodeOf(f.source));
      const b = nearestZoneId(nodeOf(f.destination));
      if (!a || !b) return [{ flow_id: f.id, decided: false }];
      return a === b ? [] : [{ flow_id: f.id, decided: true }];
    });
    const names = Object.fromEntries(reading.nodes.map((n) => [n.id, n.name]));
    const hue = new Map(reading.nodes.map((n, i) => [n.id, (i * 47) % 360]));
    const paint = (node, id) => { if (hue.has(id)) node.style.setProperty("--h", String(hue.get(id))); return node; };
    const counted = (n, one, many) => `${n} ${n === 1 ? one : many}`;
    const root = drawReadingModel(model, { boundary_crossings: crossings, picked: selected }, names, paint, counted);
    const figure = h("figure", { class: "model-diagram" });
    if (!root) return figure;
    for (const zone of root.querySelectorAll("g.zone")) if (selected && zone.dataset.zone === selected) zone.classList.add("picked");
    // The first drawing's column order stays until the analyst drags a column,
    // so an edit does not move a whole trust boundary. A new one goes last.
    if (!reading.zone_order) reading.zone_order = [...root.querySelectorAll("g.zone")].map((z) => z.dataset.zone).filter(Boolean);
    figure.append(root);

    // The label being edited gets an input over it, where the label is drawn.
    const overlay = () => {
      if (!labelEdit) return;
      const { kind, id } = labelEdit;
      const target = {
        part: () => root.querySelector(`g[data-element="${id}"] .element-box, g[data-element="${id}"] .element-fill`),
        zone: () => root.querySelector(`g.zone[data-zone="${id}"] .zone-label`),
        flow: () => root.querySelector(`rect.flow-label-box[data-flow="${id}"]`),
      }[kind]();
      if (!target) { labelEdit = null; return; }
      const box = target.getBoundingClientRect();
      const base = figure.getBoundingClientRect();
      let closed = false;
      const close = (save) => {
        if (closed) return;
        closed = true;
        if (save) save();
        labelEdit = null;
        rerender();
      };
      const field = (value, label, placeholder, apply) => h("input", {
        type: "text", value, "aria-label": label, placeholder, maxlength: label === "Data" ? 1000 : 200,
        on: { keydown: (ev) => {
          if (ev.key === "Enter") close(() => apply(ev.target.value.trim()));
          if (ev.key === "Escape") close(null);
        } },
      });
      let fields;
      let save;
      if (kind === "flow") {
        const e = reading.edges.find((x) => x.id === id);
        save = () => { e.data = fields[0].value.trim(); e.protocol = fields[1].value.trim(); };
        fields = [field(e.data, "Data", "data", () => save()), field(e.protocol, "Protocol", "protocol", () => save())];
      } else {
        const item = kind === "part" ? nodeOf(id) : groupOf(id);
        let type = item.type;
        save = () => {
          const v = fields[0].value.trim();
          if (v) { item.name = v; item.name_stated = true; }
          if (kind === "part") item.type = type;
        };
        fields = [field(item.name, "Name", "name", () => save())];
        if (kind === "part") {
          const buttons = Object.entries(TYPES).map(([k, v]) => h("button", {
            type: "button", class: type === k ? "on" : "", "aria-pressed": String(type === k),
            on: { click: () => {
              type = k;
              for (const b of buttons) { b.classList.toggle("on", b === buttons.find((x) => x.dataset.k === k)); b.setAttribute("aria-pressed", String(b.dataset.k === k)); }
              fields[0].focus();
            } },
            "data-k": k,
          }, v.replace(" (unknown)", "")));
          fields.push(h("div", { class: "segmented", role: "group", "aria-label": "Type" }, buttons),
            h("button", { type: "button", class: "primary", on: { click: () => close(save) } }, "Done"));
        }
      }
      const editor = h("div", { class: `label-edit${kind === "part" ? " part" : ""}`, style: `left:${box.left - base.left}px; top:${box.top - base.top}px; min-width:${Math.max(box.width, 140)}px`,
        on: { focusout: (ev) => { if (!editor.contains(ev.relatedTarget)) close(save); } } }, fields);
      figure.append(editor);
      editor.scrollIntoView({ block: "center" });
      fields[0].focus({ preventScroll: true });
      fields[0].select();
    };
    requestAnimationFrame(overlay);

    // Connectors, as in Visio. Each element has four connection points, shown
    // on hover and on the selected element; a drag from one to another element
    // draws a new data flow. A selected data flow shows a handle at each end; a
    // drag of a handle onto another element moves that end there.
    const toSvg = (cx, cy) => { const m = root.getScreenCTM(); return { x: (cx - m.e) / m.a, y: (cy - m.f) / m.d }; };
    const wireLine = s("line", { class: "wire-draft", visibility: "hidden" });
    const decorate = () => {
      for (const g of root.querySelectorAll("g[data-element]")) {
        const b = g.querySelector(".element-box, .element-fill").getBBox();
        const ports = s("g", { class: `ports${g.dataset.element === selected ? " show" : ""}`, "data-ports-of": g.dataset.element });
        [[b.x + b.width / 2, b.y], [b.x + b.width, b.y + b.height / 2], [b.x + b.width / 2, b.y + b.height], [b.x, b.y + b.height / 2]]
          .forEach(([cx, cy]) => ports.append(s("circle", { cx, cy, r: 6, class: "port", "data-port-of": g.dataset.element })));
        root.append(ports);
      }
      const path = selected && root.querySelector(`path.flow[data-flow="${selected}"]`);
      if (path) {
        const len = path.getTotalLength();
        [["from", path.getPointAtLength(0)], ["to", path.getPointAtLength(len)]].forEach(([end, pt]) =>
          root.append(s("circle", { cx: pt.x, cy: pt.y, r: 7, class: "end-handle", "data-end": end, "data-flow-end": selected })));
      }
      root.append(wireLine);
    };
    requestAnimationFrame(decorate);
    root.addEventListener("pointerover", (ev) => {
      const host = ev.target.closest && (ev.target.closest("[data-element]") || ev.target.closest("[data-ports-of]"));
      const id = host && (host.dataset.element || host.dataset.portsOf);
      for (const ports of root.querySelectorAll("g.ports")) ports.classList.toggle("show", ports.dataset.portsOf === id || ports.dataset.portsOf === selected);
    });
    const elementAt = (ev) => document.elementsFromPoint(ev.clientX, ev.clientY)
      .map((el) => el.closest && (el.closest("g[data-element]") || el.closest("[data-ports-of]"))).find(Boolean);
    const idOf = (el) => el && (el.dataset.element || el.dataset.portsOf);

    // A press on a part or on a zone column starts a drag. A part dropped on
    // another zone column moves into that zone. A zone dropped on another zone
    // column takes that column's place. A release where the press started is a
    // click, which selects the item or, on the selected item, clears it.
    let dragging = null;
    let over = null;
    const zoneAt = (ev) => document.elementsFromPoint(ev.clientX, ev.clientY).map((el) => el.closest && el.closest("g.zone")).find(Boolean);
    root.addEventListener("pointerdown", (ev) => {
      const port = ev.target.closest(".port");
      const handle = ev.target.closest(".end-handle");
      if (port || handle) {
        const start = port ? { x: Number(port.getAttribute("cx")), y: Number(port.getAttribute("cy")) } : null;
        if (port) dragging = { kind: "connect", from: port.dataset.portOf, start };
        else {
          const other = root.querySelector(`.end-handle[data-flow-end="${handle.dataset.flowEnd}"]:not([data-end="${handle.dataset.end}"])`);
          dragging = { kind: "reattach", flow: handle.dataset.flowEnd, end: handle.dataset.end,
            start: { x: Number(other.getAttribute("cx")), y: Number(other.getAttribute("cy")) } };
        }
        Object.assign(dragging, { x: ev.clientX, y: ev.clientY });
        root.setPointerCapture(ev.pointerId);
        ev.preventDefault();
        return;
      }
      if (ev.target.closest("[data-flow]")) return;
      const part = ev.target.closest("[data-element]");
      const zone = ev.target.closest("g.zone");
      if (part) dragging = { kind: "part", id: part.dataset.element };
      else if (zone && zone.dataset.zone) dragging = { kind: "zone", id: zone.dataset.zone };
      else return;
      Object.assign(dragging, { x: ev.clientX, y: ev.clientY });
      root.setPointerCapture(ev.pointerId);
      ev.preventDefault();
    });
    // Where a dragged trust boundary lands: before the first other column
    // whose middle is right of the pointer. "No trust boundary stated" stays last.
    const slotAt = (clientX, id) => {
      const columns = [...root.querySelectorAll("g.zone")].filter((z) => z.dataset.zone && z.dataset.zone !== id)
        .map((z) => ({ id: z.dataset.zone, rect: z.querySelector("rect").getBoundingClientRect() }));
      const at = columns.findIndex((c) => clientX < c.rect.left + c.rect.width / 2);
      return { columns, at: at < 0 ? columns.length : at };
    };
    const marker = s("line", { class: "insert-line", visibility: "hidden" });
    root.append(marker);
    const toSvgX = (clientX) => {
      const ctm = root.getScreenCTM();
      return (clientX - ctm.e) / ctm.a;
    };
    root.addEventListener("pointermove", (ev) => {
      if (!dragging || Math.hypot(ev.clientX - dragging.x, ev.clientY - dragging.y) <= 6) return;
      root.classList.add("dragging");
      if (dragging.kind === "connect" || dragging.kind === "reattach") {
        const pt = toSvg(ev.clientX, ev.clientY);
        Object.entries({ x1: dragging.start.x, y1: dragging.start.y, x2: pt.x, y2: pt.y, visibility: "visible" })
          .forEach(([k, v]) => wireLine.setAttribute(k, v));
        const target = elementAt(ev);
        for (const g of root.querySelectorAll("g.connect-target")) g.classList.remove("connect-target");
        const tid = idOf(target);
        const g = tid && root.querySelector(`g[data-element="${tid}"]`);
        if (g && tid !== dragging.from) g.classList.add("connect-target");
        return;
      }
      if (dragging.kind === "zone") {
        const ctm = root.getScreenCTM();
        const moving = root.querySelector(`g.zone[data-zone="${dragging.id}"]`);
        moving.classList.add("lifted");
        moving.setAttribute("transform", `translate(${(ev.clientX - dragging.x) / ctm.a} 0)`);
        const { columns, at } = slotAt(ev.clientX, dragging.id);
        const edge = at < columns.length ? columns[at].rect.left - 8 : columns.length ? columns[columns.length - 1].rect.right + 8 : ev.clientX;
        const box = moving.querySelector("rect");
        const y1 = Number(box.getAttribute("y"));
        Object.entries({ x1: toSvgX(edge), x2: toSvgX(edge), y1, y2: y1 + Number(box.getAttribute("height")), visibility: "visible" })
          .forEach(([k, v]) => marker.setAttribute(k, v));
        return;
      }
      // A dragged element lifts and follows the pointer, above the others.
      const ctm = root.getScreenCTM();
      const moving = root.querySelector(`g[data-element="${dragging.id}"]`);
      if (!moving.classList.contains("lifted")) { moving.classList.add("lifted"); root.append(moving); }
      moving.setAttribute("transform", `translate(${(ev.clientX - dragging.x) / ctm.a} ${(ev.clientY - dragging.y) / ctm.d})`);
      const zone = zoneAt(ev);
      const target = dragging.kind === "zone" && zone && !zone.dataset.zone ? null : zone;
      if (over && over !== target) over.classList.remove("drop");
      over = target;
      if (target && !(dragging.kind === "zone" && target.dataset.zone === dragging.id)) target.classList.add("drop");
    });
    root.addEventListener("pointerup", (ev) => {
      const flow = ev.target.closest && ev.target.closest("[data-flow]");
      if (!dragging) {
        if (!flow) return;
        const was = selected === flow.dataset.flow;
        selected = flow.dataset.flow;
        tapped("flow", selected, was);
        rerender();
        return;
      }
      const { kind, id } = dragging;
      const moved = Math.hypot(ev.clientX - dragging.x, ev.clientY - dragging.y) > 6;
      if (kind === "connect" || kind === "reattach") {
        const target = idOf(elementAt(ev));
        const drag = dragging;
        dragging = null;
        root.classList.remove("dragging");
        if (kind === "connect" && target && target !== drag.from) {
          made += 1;
          const flowId = `new-e${made}`;
          reading.edges.push({ id: flowId, from: drag.from, to: target, data: "", protocol: "", direction: "one", added: true });
          selected = flowId;
          labelEdit = { kind: "flow", id: flowId };
        } else if (kind === "reattach" && target) {
          const e = reading.edges.find((x) => x.id === drag.flow);
          const other = drag.end === "from" ? e.to : e.from;
          if (target !== other) e[drag.end] = target;
        }
        rerender();
        return;
      }
      const zone = zoneAt(ev);
      dragging = null;
      root.classList.remove("dragging");
      if (kind === "part") {
        const n = nodeOf(id);
        if (moved && zone && zone.dataset.zone !== nearestZoneId(n)) n.group = zone.dataset.zone;
        else if (!moved) { const was = selected === id; selected = id; tapped("part", id, was); }
      } else if (moved) {
        const { columns, at } = slotAt(ev.clientX, id);
        const order = columns.map((c) => c.id);
        order.splice(at, 0, id);
        reading.zone_order = order;
      } else {
        const was = selected === id;
        selected = id;
        tapped("zone", id, was);
      }
      rerender();
    });

    const into = groupOf(selected) ? selected : "";
    const plainGroups = reading.groups.filter((g) => g.kind === "group");
    return h("div", {},
      h("div", { class: "draw-tools" },
        thumbnail(),
        // A new zone or part opens its name for editing where the drawing
        // shows it, and the page scrolls to it.
        h("button", { type: "button", on: { click: () => { labelEdit = { kind: "zone", id: `new-g${made + 1}` }; addGroup(""); } } }, "+ Trust boundary"),
        h("button", { type: "button", on: { click: () => { labelEdit = { kind: "part", id: `new-n${made + 1}` }; addPart(into); } } }, into ? `+ Element in ${groupOf(into).name}` : "+ Element")),
      figure,
      legend(),
      plainGroups.length
        ? h("p", { class: "hint" }, "Groups that the drawing does not show, because they are not trust boundaries: ",
          plainGroups.map((g, i) => [i ? ", " : "", h("button", { type: "button", class: "link", on: { click: () => { selected = g.id; rerender(); } } }, g.name)]))
        : null);
  };

  // ---- variant E: edit in the drawn diagram -----------------------------------------------------

  let connecting = null;
  let boardWatch = null;
  let editing = null;
  let flowOpen = null;
  const variantE = () => {
    const done = (fn) => (ev) => { fn(ev.target.value); editing = null; rerender(); };
    const nameField = (item) => h("input", {
      type: "text", value: item.name, "aria-label": "Name", maxlength: 200, class: "inline-name",
      on: {
        change: done((v) => { if (v.trim()) { item.name = v.trim(); item.name_stated = true; } }),
        keydown: (ev) => { if (ev.key === "Escape") { editing = null; rerender(); } },
      },
    });
    const nameText = (item) => h("span", {
      class: "name", title: "Double-click to rename", on: { dblclick: (ev) => { ev.stopPropagation(); editing = item.id; rerender(); } },
    }, item.name);
    const finishConnect = (targetId) => {
      made += 1;
      reading.edges.push({ id: `new-e${made}`, from: connecting, to: targetId, data: "", protocol: "", direction: "one", added: true });
      connecting = null;
      flowOpen = `new-e${made}`;
      rerender();
    };

    const shape = (n) => h("div", {
      class: `chip shape${selected === n.id ? " selected" : ""}${connecting && connecting !== n.id ? " target" : ""}`,
      draggable: editing === n.id ? "false" : "true", "data-type": n.type, "data-el": n.id, tabindex: 0,
      on: {
        dragstart: (ev) => ev.dataTransfer.setData("text/plain", n.id),
        click: (ev) => {
          ev.stopPropagation();
          if (connecting && connecting !== n.id) finishConnect(n.id);
          else { selected = n.id; flowOpen = null; rerender(); }
        },
      },
    }, editing === n.id ? nameField(n) : nameText(n), " ", madeUp(n), added(n),
      h("small", {}, [TYPES[n.type], n.technology].filter(Boolean).join(" · ")),
      selected === n.id && !connecting ? h("div", { class: "mini", on: { click: (ev) => ev.stopPropagation() } },
        select(TYPES, n.type, (v) => { n.type = v; rerender(); }, "Type"),
        input(n.technology, (v) => { n.technology = v; rerender(); }, "Technology", "technology"),
        h("button", { type: "button", title: "Draw a flow from this part", on: { click: () => { connecting = n.id; rerender(); } } }, "→ Flow"),
        h("button", { type: "button", class: "danger", on: { click: () => { removeNode(n.id); selected = null; rerender(); } } }, "Delete")) : null);

    const dropTarget = (el, groupId) => {
      el.addEventListener("dragover", (ev) => { ev.preventDefault(); ev.stopPropagation(); el.classList.add("over"); });
      el.addEventListener("dragleave", () => el.classList.remove("over"));
      el.addEventListener("drop", (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        const n = nodeOf(ev.dataTransfer.getData("text/plain"));
        if (n) { n.group = groupId; rerender(); }
      });
      return el;
    };
    const zoneBox = (g) => dropTarget(h("div", {
      class: `zone${g.kind === "trust_zone" ? " trust" : ""}${selected === g.id ? " selected-zone" : ""}${connecting ? " target" : ""}`, "data-el": g.id,
      on: { click: (ev) => {
        ev.stopPropagation();
        if (connecting) finishConnect(g.id);
        else { selected = g.id; flowOpen = null; rerender(); }
      } },
    }, h("header", {}, g.kind === "trust_zone" ? "Trust zone: " : "Group: ", editing === g.id ? nameField(g) : nameText(g), madeUp(g), added(g),
      selected === g.id && !connecting ? h("span", { class: "mini", on: { click: (ev) => ev.stopPropagation() } },
        select({ trust_zone: "Trust zone", group: "Group only" }, g.kind, (v) => { g.kind = v; rerender(); }, "Kind"),
        h("button", { type: "button", on: { click: () => addPart(g.id) } }, "+ Part"),
        h("button", { type: "button", on: { click: () => addGroup(g.id) } }, "+ Zone inside"),
        h("button", { type: "button", class: "danger", on: { click: () => { removeGroup(g.id); selected = null; rerender(); } } }, "Delete box")) : null),
    h("div", { class: "children" }, reading.nodes.filter((n) => n.group === g.id).map(shape),
      reading.groups.filter((c) => c.parent === g.id).map(zoneBox))), g.id);

    const outside = dropTarget(h("div", { class: "zone loose", on: { click: () => { selected = null; flowOpen = null; connecting = null; rerender(); } } },
      h("header", {}, "Outside every zone",
        h("span", { class: "mini" },
          h("button", { type: "button", on: { click: (ev) => { ev.stopPropagation(); addPart(""); } } }, "+ Part"),
          h("button", { type: "button", on: { click: (ev) => { ev.stopPropagation(); addGroup(""); } } }, "+ Zone"))),
      h("div", { class: "children" }, reading.nodes.filter((n) => !n.group).map(shape))), "");

    const lines = s("svg", { class: "wires", "aria-hidden": "true" });
    const labels = h("div", { class: "wire-labels" });
    const board = h("div", { class: "board" },
      h("div", { class: "canvas" }, reading.groups.filter((g) => !g.parent).map(zoneBox), outside), lines, labels);

    // Draws each flow as a line between the two shapes, once the layout is known.
    const edgePoint = (r, tx, ty) => {
      const cx = r.x + r.w / 2;
      const cy = r.y + r.h / 2;
      const dx = tx - cx;
      const dy = ty - cy;
      const k = Math.min(Math.abs((r.w / 2) / (dx || 1e-6)), Math.abs((r.h / 2) / (dy || 1e-6)));
      return [cx + dx * k, cy + dy * k];
    };
    const wire = () => {
      const base = board.getBoundingClientRect();
      const rect = (id) => {
        const el = board.querySelector(`[data-el="${id}"]`);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { x: r.left - base.left, y: r.top - base.top, w: r.width, h: r.height };
      };
      lines.setAttribute("width", base.width);
      lines.setAttribute("height", base.height);
      const marker = s("marker", { id: "warr", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" });
      marker.append(s("path", { d: "M0,0 L10,5 L0,10 z", fill: "currentColor" }));
      const defs = s("defs");
      defs.append(marker);
      lines.replaceChildren(defs);
      labels.replaceChildren();
      for (const e of reading.edges) {
        const a = rect(e.from);
        const b = rect(e.to);
        if (!a || !b) continue;
        const [x1, y1] = edgePoint(a, b.x + b.w / 2, b.y + b.h / 2);
        const [x2, y2] = edgePoint(b, a.x + a.w / 2, a.y + a.h / 2);
        const groupEnd = isGroupEnd(e.from) || isGroupEnd(e.to);
        lines.append(s("line", { x1, y1, x2, y2, class: `wire${flowOpen === e.id ? " open" : ""}${groupEnd ? " group-end" : ""}`,
          "marker-end": e.direction === "none" ? "" : "url(#warr)", "marker-start": e.direction === "two" ? "url(#warr)" : "" }));
        const text = [e.data, e.protocol && (e.data ? `(${e.protocol})` : e.protocol)].filter(Boolean).join(" ") || "·";
        const tag = h("button", { type: "button", class: `wire-label${groupEnd ? " flag" : ""}`, title: "Edit this flow",
          style: `left:${(x1 + x2) / 2}px; top:${(y1 + y2) / 2}px`,
          on: { click: (ev) => { ev.stopPropagation(); flowOpen = e.id; selected = null; rerender(); } } }, text);
        labels.append(tag);
        if (flowOpen === e.id) {
          labels.append(h("div", { class: "flow-pop", style: `left:${(x1 + x2) / 2}px; top:${(y1 + y2) / 2 + 16}px`, on: { click: (ev) => ev.stopPropagation() } },
            h("b", {}, `${endName(e.from)} → ${endName(e.to)}`),
            groupEnd ? h("p", { class: "flag" }, "One end is a trust boundary, not an element, so the gate does not check this data flow.") : null,
            h("label", {}, "From ", select(endOptions(), e.from, (v) => { e.from = v; rerender(); }, "From")),
            h("label", {}, "To ", select(endOptions(), e.to, (v) => { e.to = v; rerender(); }, "To")),
            h("label", {}, "Data ", input(e.data, (v) => { e.data = v; rerender(); }, "Data", "none stated")),
            h("label", {}, "Protocol ", input(e.protocol, (v) => { e.protocol = v; rerender(); }, "Protocol", "none stated")),
            select(DIRECTIONS, e.direction, (v) => { e.direction = v; rerender(); }, "Direction"),
            h("div", { class: "dialog-actions" },
              h("button", { type: "button", class: "danger", on: { click: () => { reading.edges = reading.edges.filter((x) => x !== e); flowOpen = null; rerender(); } } }, "Delete flow"),
              h("button", { type: "button", on: { click: () => { flowOpen = null; rerender(); } } }, "Close"))));
        }
      }
    };
    requestAnimationFrame(wire);
    if (boardWatch) boardWatch.disconnect();
    boardWatch = new ResizeObserver(() => wire());
    boardWatch.observe(board);

    const help = connecting
      ? h("p", { class: "notice" }, `Click the part or the box that the flow from ${endName(connecting)} goes to. `,
        h("button", { type: "button", on: { click: () => { connecting = null; rerender(); } } }, "Cancel"))
      : h("p", { class: "hint" }, "Drag a part into a box to move it. Double-click a name to rename it. Click a part, a box or a flow label to edit it.");
    return h("div", {}, tally(), h("div", { class: "review" }, imagePane(), h("div", {}, help, board)), mermaidBox(), confirmBar());
  };

  // ---- variant C: doubts first ----------------------------------------------------------------

  let step = 0;
  const settled = new Set();
  const variantC = () => {
    const list = doubts().filter((d) => !settled.has(`${d.kind}:${d.id}`) || true);
    const total = list.length;
    const at = Math.min(step, total);
    const progress = h("div", { class: "progress", "aria-label": `Item ${at + 1} of ${total + 1}` },
      [...list, { kind: "end" }].map((d, i) => h("span", {
        class: i === at ? "now" : settled.has(`${d.kind}:${d.id}`) ? "done" : "", title: d.kind === "end" ? "Everything else" : d.why,
        on: { click: () => { step = i; rerender(); } } })));
    const next = (d) => { if (d) settled.add(`${d.kind}:${d.id}`); step = at + 1; rerender(); };

    let card;
    const d = list[at];
    if (!d) {
      card = h("div", { class: "step" }, h("h3", {}, "Everything else reads as the model read it"),
        h("p", { class: "muted" }, `You checked ${settled.size} of ${total} doubtful items. The other parts and flows below came from labels on the image.`),
        h("details", {}, h("summary", {}, `Look over all ${reading.nodes.length} parts and ${reading.edges.length} flows`),
          h("ul", {}, reading.nodes.map((n) => hoverable(h("li", {}, `${n.name} · ${TYPES[n.type]} · zone ${zoneOf(n)}`,
            n.technology ? ` · ${n.technology}` : "", " ",
            h("button", { type: "button", on: { click: () => { removeNode(n.id); rerender(); } } }, "Delete")), n.id))),
          h("ul", {}, reading.edges.map((e) => hoverable(h("li", {}, `${endName(e.from)} ${DIRECTIONS[e.direction].split(" ")[0]} ${endName(e.to)}`,
            e.data || e.protocol ? `: ${[e.data, e.protocol].filter(Boolean).join(" / ")}` : ""), e.id)))),
        h("p", { class: "hint" }, "To change a part that is not on the list, open it here, or edit the trust zones:"),
        h("ul", {}, reading.groups.map((g) => h("li", {}, `${g.name}: `,
          select({ trust_zone: "Trust zone", group: "Group only" }, g.kind, (v) => { g.kind = v; rerender(); }, "Kind")))),
        mermaidBox(), confirmBar());
    } else if (d.kind === "node") {
      const n = nodeOf(d.id);
      card = hoverable(h("div", { class: "step" }, h("h3", {}, `Part: ${n.name}`), h("p", { class: "flag" }, d.why),
        h("label", {}, "What does the image call it? ", input(n.name_stated ? n.name : "", (v) => { n.name = v || n.name; n.name_stated = Boolean(v); rerender(); }, "Name", n.name)),
        h("p", {}, "What is it?"),
        h("div", { class: "choices" }, Object.entries(TYPES).map(([k, v]) =>
          h("button", { type: "button", class: n.type === k ? "on" : "", on: { click: () => { n.type = k; rerender(); } } }, v))),
        h("p", { class: "hint" }, `Inside: ${groupOf(n.group)?.name || "no group"} · trust zone: ${zoneOf(n)}`),
        h("div", { class: "confirm-bar" },
          h("button", { type: "button", class: "danger", on: { click: () => { removeNode(n.id); rerender(); } } }, "Not a part: delete it"),
          h("button", { type: "button", on: { click: () => next(null) } }, "Skip"),
          h("button", { type: "button", class: "primary", on: { click: () => next(d) } }, "Next"))), n.id);
    } else if (d.kind === "group") {
      const g = groupOf(d.id);
      card = hoverable(h("div", { class: "step" }, h("h3", {}, `Box: ${g.name}`), h("p", { class: "flag" }, d.why),
        h("p", {}, `It holds: ${reading.nodes.filter((n) => n.group === g.id).map((n) => n.name).join(", ") || "nothing"}.`),
        h("label", {}, "What is this box called? ", input(g.name_stated ? g.name : "", (v) => { g.name = v || g.name; g.name_stated = Boolean(v); rerender(); }, "Name", g.name)),
        h("p", {}, "Is it a trust zone?"),
        h("div", { class: "choices" }, [["trust_zone", "Yes, a trust zone"], ["group", "No, only a group"]].map(([k, v]) =>
          h("button", { type: "button", class: g.kind === k ? "on" : "", on: { click: () => { g.kind = k; rerender(); } } }, v))),
        h("div", { class: "confirm-bar" },
          h("button", { type: "button", on: { click: () => next(null) } }, "Skip"),
          h("button", { type: "button", class: "primary", on: { click: () => next(d) } }, "Next"))), g.id);
    } else {
      const e = reading.edges.find((x) => x.id === d.id);
      card = hoverable(h("div", { class: "step" }, h("h3", {}, `Flow: ${endName(e.from)} → ${endName(e.to)}`), h("p", { class: "flag" }, d.why),
        h("p", {}, "Which part does it reach?"),
        h("label", {}, "From ", select(endOptions(), e.from, (v) => { e.from = v; rerender(); }, "From")),
        h("label", {}, " To ", select(endOptions(), e.to, (v) => { e.to = v; rerender(); }, "To")),
        h("div", { class: "confirm-bar" },
          h("button", { type: "button", on: { click: () => next(null) } }, "Keep the group end"),
          h("button", { type: "button", class: "primary", on: { click: () => next(d) } }, "Next"))), e.id);
    }
    return h("div", { class: "review" }, imagePane(), h("div", {}, tally(), progress, card));
  };

  // ---- page and switcher --------------------------------------------------------------------

  const root = document.getElementById("proto-root");
  // A rerender keeps the page where it is: the old height holds while the new
  // content draws, so no scroller clamps, and each scroller gets its offset back.
  const scrollers = () => [document.scrollingElement, ...document.querySelectorAll("main, .workspace-body, body")]
    .filter((el, i, all) => el && all.indexOf(el) === i);
  const rerender = () => {
    const kept = scrollers().map((el) => [el, el.scrollTop]);
    const scrollY = window.scrollY;
    root.style.minHeight = `${root.offsetHeight}px`;
    root.replaceChildren(...hostHead(),
      reading.outcome === "no_dfd" ? noDfdView() : { A: variantA, B: () => variantB("B"), C: variantC, D: () => variantB("D"), E: variantE }[variant]());
    for (const [el, top] of kept) el.scrollTop = top;
    window.scrollTo(0, scrollY);
    requestAnimationFrame(() => { root.style.minHeight = ""; });
  };

  const go = (changes) => {
    const next = { variant, scenario, host, boxes: boxes ? "1" : "0", ...changes };
    location.hash = [next.variant, next.scenario === "no-dfd" ? "nodfd" : next.scenario, next.host, next.boxes].join("-");
  };
  const keys = Object.keys(VARIANTS);
  const cycle = (delta) => go({ variant: keys[(keys.indexOf(variant) + delta + keys.length) % keys.length] });
  document.getElementById("proto-switcher").replaceChildren(
    h("button", { type: "button", "aria-label": "Previous variant", on: { click: () => cycle(-1) } }, "←"),
    h("span", {}, `${variant} (${VARIANTS[variant]})`),
    h("button", { type: "button", "aria-label": "Next variant", on: { click: () => cycle(1) } }, "→"),
    select(SCENARIOS, scenario, (v) => go({ scenario: v }), "Scenario"),
    select(HOSTS, host, (v) => go({ host: v }), "Host"),
    h("label", {}, h("input", { type: "checkbox", checked: boxes, on: { change: (e) => go({ boxes: e.target.checked ? "1" : "0" }) } }), " boxes"));
  rerender();
  // The drawing fills the width of the page, so it draws again at a new width.
  if (!window.protoResize) {
    let wait = null;
    window.protoResize = () => { clearTimeout(wait); wait = setTimeout(() => window.protoRerender(), 150); };
    window.addEventListener("resize", () => window.protoResize());
  }
  window.protoRerender = rerender;
  window.protoDelete = () => {
    if (!selected) return false;
    if (nodeOf(selected)) removeNode(selected);
    else if (groupOf(selected)) removeGroup(selected);
    else reading.edges = reading.edges.filter((x) => x.id !== selected);
    selected = null;
    rerender();
    return true;
  };
  return cycle;
};

(() => {
  let cycle = startPrototype();
  window.addEventListener("hashchange", () => { cycle = startPrototype(); });
  document.addEventListener("keydown", (ev) => {
    if (ev.target.closest("input, textarea, select, [contenteditable]")) return;
    if ((ev.key === "Delete" || ev.key === "Backspace") && window.protoDelete && window.protoDelete()) { ev.preventDefault(); return; }
    if (ev.key === "ArrowLeft") cycle(-1);
    if (ev.key === "ArrowRight") cycle(1);
  });
})();
