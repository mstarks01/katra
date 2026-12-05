// PROTOTYPE for ticket #2572. Never merges. A copy of drawModel from
// report_view.js, so the review page draws a Reading in the report's style.
// A built page imports one shared module; this copy only shows the look.
// Changes: a fourth shape (a hexagon for an unknown type), a note line under a
// name, and a "picked" class on the selected element or flow.
const drawReadingModel = (() => {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const svg = (tag, attributes = {}, text = null) => {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attributes).forEach(([name, value]) => node.setAttribute(name, String(value)));
    if (text != null) node.textContent = text;
    return node;
  };
  // A label cut to `max` characters; the whole text is in the node's title.
  const clip = (text, max) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);
  // A name in at most two lines of about `width` characters.
  const wrapped = (text, width) => {
    const out = [""];
    String(text).split(/\s+/).forEach(word => {
      const last = out.length - 1;
      if (!out[last] || `${out[last]} ${word}`.length <= width) out[last] = `${out[last]} ${word}`.trim();
      else out.push(word);
    });
    return (out.length > 2 ? [out[0], out.slice(1).join(" ")] : out).map(line => clip(line, width));
  };
  // The noun of each element type, by its ID prefix, in the service's words
  // (ELEMENT_TYPE_NOUNS).
  const TYPE_NOUNS = { entity: "external entity", process: "process", store: "data store", unknown: "type not sure" };
  // The geometry, in viewBox units.
  const DIAGRAM = { pad: 12, inset: 14, nodeW: 128, nodeH: 54, slotGap: 18,
    columnGap: 26, rowGap: 68, bottom: 16 };
  // The way out of a box through each side.
  const NORMALS = { top: { x: 0, y: -1 }, bottom: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };
  // A point on a cubic curve.
  const onCurve = ([p, c1, c2, q], t) => {
    const u = 1 - t;
    const mix = key => u * u * u * p[key] + 3 * u * u * t * c1[key] + 3 * u * t * t * c2[key] + t * t * t * q[key];
    return { x: mix("x"), y: mix("y") };
  };
  const meets = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  const within = (pt, b) => pt.x > b.x && pt.x < b.x + b.w && pt.y > b.y && pt.y < b.y + b.h;
  // Every order of `items`, the given order first.
  const orders = items => (items.length <= 1 ? [items] : items.flatMap((item, at) =>
    orders([...items.slice(0, at), ...items.slice(at + 1)]).map(rest => [item, ...rest])));

  function drawModel(model, R, NAMES, paint, counted) {
    const nodes = [
      ...model.external_entities.map(e => ({ kind: "entity", e })),
      ...model.processes.map(e => ({ kind: "process", e })),
      ...model.data_stores.map(e => ({ kind: "store", e })),
      ...model.unknowns.map(e => ({ kind: "unknown", e })),
    ];
    if (!nodes.length) return null;
    const index = new Map(nodes.map((node, i) => [node.e.id, i]));
    const flows = model.data_flows.filter(f => index.has(f.source) && index.has(f.destination));

    // Each element's row: the longest path to it along the flows, with each
    // flow that closes a cycle left out, so the drawing reads in the flows'
    // direction from the top down. An element that no flow reaches then moves
    // down to just above the first element it sends to.
    const next = nodes.map(() => []);
    flows.forEach(f => next[index.get(f.source)].push(index.get(f.destination)));
    const state = nodes.map(() => 0);
    const closes = new Set();
    const visit = (i) => {
      state[i] = 1;
      next[i].forEach(j => {
        if (state[j] === 1) closes.add(`${i}>${j}`);
        else if (!state[j]) visit(j);
      });
      state[i] = 2;
    };
    nodes.forEach((_, i) => { if (!state[i]) visit(i); });
    const forward = next.map((targets, i) => targets.filter(j => j !== i && !closes.has(`${i}>${j}`)));
    const rank = nodes.map(() => 0);
    nodes.forEach(() => forward.forEach((targets, i) => targets.forEach(j => {
      if (rank[j] < rank[i] + 1) rank[j] = rank[i] + 1;
    })));
    const reached = new Set(forward.flat());
    nodes.forEach((_, i) => {
      if (!reached.has(i) && forward[i].length) rank[i] = Math.min(...forward[i].map(j => rank[j])) - 1;
    });
    const rows = [...new Set(rank)].sort((a, b) => a - b);
    rows.forEach((r, at) => rank.forEach((value, i) => { if (value === r) rank[i] = at; }));

    // A column per zone that holds an element, in the order that keeps the
    // flows between zones shortest, and the elements with no stated zone
    // last, in a column of their own.
    const zones = model.trust_boundaries.map(b => ({ id: b.id, name: b.name, members: [] }));
    const zoneOf = new Map(zones.map(zone => [zone.id, zone]));
    const unplaced = { id: null, name: "No trust boundary stated", members: [] };
    nodes.forEach((node, i) => (zoneOf.get(node.e.trust_zone) || unplaced).members.push(i));
    // An empty zone keeps a column, last, so a zone the person just added shows.
    const lead = zone => (zone.members.length ? Math.min(...zone.members.map(i => rank[i])) : Infinity);
    const mean = zone => (zone.members.length ? zone.members.reduce((sum, i) => sum + rank[i], 0) / zone.members.length : Infinity);
    const used = zones.filter(() => true)
      .sort((a, b) => lead(a) - lead(b) || mean(a) - mean(b));
    const zoneAt = new Map();
    used.forEach(zone => zone.members.forEach(i => zoneAt.set(i, zone)));
    const spread = order => flows.reduce((sum, f) => {
      const a = order.indexOf(zoneAt.get(index.get(f.source)));
      const b = order.indexOf(zoneAt.get(index.get(f.destination)));
      return a < 0 || b < 0 ? sum : sum + Math.abs(a - b);
    }, 0);
    // A person's order of the zones wins; a zone it does not name goes last.
    const placeIn = (order, zone) => (order.includes(zone.id) ? order.indexOf(zone.id) : order.length);
    const best = model.zone_order ? [...used].sort((a, b) => placeIn(model.zone_order, a) - placeIn(model.zone_order, b))
      : used.length > 6 ? used
        : orders(used).reduce((kept, order) => (spread(order) < spread(kept) ? order : kept));
    const columns = unplaced.members.length ? [...best, unplaced] : best;

    // Each column is as wide as its fullest row. Each element takes the slot
    // nearest the elements it talks to, so the flows run straight.
    const D = DIAGRAM;
    const columnOf = new Map();
    columns.forEach((column, l) => column.members.forEach(i => columnOf.set(i, l)));
    const cells = columns.map(column => {
      const byRow = new Map();
      column.members.forEach(i => byRow.set(rank[i], [...(byRow.get(rank[i]) || []), i]));
      return [...byRow.values()];
    });
    const slots = cells.map(rowsOf => Math.max(1, ...rowsOf.map(row => row.length)));
    // With model.fill_width, every column takes the same width and together
    // they fill it; each column's elements stay centred in it.
    const natural = slots.map(n => 2 * D.inset + n * D.nodeW + (n - 1) * D.slotGap);
    const even = model.fill_width
      ? Math.max(...natural, (model.fill_width - 2 * D.pad - (natural.length - 1) * D.columnGap) / natural.length) : 0;
    const columnW = natural.map(w => (even || w));
    const centring = natural.map((w, l) => (columnW[l] - w) / 2);
    const columnX = [];
    let right = D.pad;
    columnW.forEach((w, l) => { columnX[l] = right; right += w + D.columnGap; });
    const width = right - D.columnGap + D.pad;
    const slotX = (l, s) => columnX[l] + centring[l] + D.inset + s * (D.nodeW + D.slotGap);
    const slotOf = new Map();
    cells.forEach((rowsOf, l) => rowsOf.forEach(row => row.forEach((i, at) =>
      slotOf.set(i, at + Math.floor((slots[l] - row.length) / 2)))));
    const centreX = i => slotX(columnOf.get(i), slotOf.get(i)) + D.nodeW / 2;
    const neighbours = nodes.map(() => []);
    flows.forEach(f => {
      const a = index.get(f.source);
      const b = index.get(f.destination);
      if (a !== b) { neighbours[a].push(b); neighbours[b].push(a); }
    });
    for (let sweep = 0; sweep < 4; sweep++) {
      cells.forEach((rowsOf, l) => rowsOf.forEach(row => {
        const want = new Map(row.map(i => [i, neighbours[i].length
          ? neighbours[i].reduce((sum, j) => sum + centreX(j), 0) / neighbours[i].length
          : centreX(i)]));
        row.sort((a, b) => want.get(a) - want.get(b) || a - b);
        let from = 0;
        row.forEach((i, at) => {
          const nearest = Math.round((want.get(i) - D.nodeW / 2 - columnX[l] - D.inset) / (D.nodeW + D.slotGap));
          const slot = Math.min(Math.max(nearest, from), slots[l] - (row.length - at));
          slotOf.set(i, slot);
          from = slot + 1;
        });
      }));
    }
    // Each zone's name wraps to the width of its column, and the tallest name
    // sets the height of every header.
    const names = columns.map((column, l) => wrapped(column.name, Math.floor((columnW[l] - 24) / 7)));
    const header = 22 + 15 * Math.max(...names.map(lines => lines.length));
    const place = new Map(nodes.map((_, i) => [i, {
      x: slotX(columnOf.get(i), slotOf.get(i)),
      y: D.pad + header + rank[i] * (D.nodeH + D.rowGap),
    }]));
    const height = D.pad + header + rows.length * D.nodeH + (rows.length - 1) * D.rowGap + D.bottom + D.pad;

    const root = svg("svg", {
      viewBox: `0 0 ${width} ${height}`,
      role: "img",
      "aria-label": `Diagram of the system model: ${counted(nodes.length, "element", "elements")}, ` +
        `${counted(flows.length, "flow", "flows")} and ${counted(used.length, "trust zone", "trust zones")}. ` +
        "The table below lists the same elements.",
    });
    // The drawing keeps about its own size: it never grows far past it, and
    // below 72% of it the figure scrolls.
    root.style.maxWidth = model.fill_width ? "none" : `${Math.round(width * 1.1)}px`;
    root.style.minWidth = `${Math.round(width * 0.72)}px`;
    const defs = svg("defs");
    ["", "crosses"].forEach(kind => {
      const marker = svg("marker", { id: kind ? `model-arrow-${kind}` : "model-arrow", viewBox: "0 0 10 10",
        refX: 9, refY: 5, markerWidth: 10, markerHeight: 10, markerUnits: "userSpaceOnUse",
        orient: "auto-start-reverse" });
      marker.append(svg("path", { d: "M0,1 L10,5 L0,9 z", class: `arrowhead ${kind}`.trim() }));
      defs.append(marker);
    });
    root.append(defs);

    const headers = columns.map((column, l) => ({ x: columnX[l], y: D.pad, w: columnW[l], h: header }));
    columns.forEach((column, l) => {
      const group = svg("g", { class: column.id === null ? "zone unplaced" : "zone",
        "data-zone": column.id === null ? "" : column.id });
      const label = svg("text", { x: columnX[l] + 14, y: D.pad + 22, class: "zone-label" });
      names[l].forEach((line, at) => label.append(svg("tspan", { x: columnX[l] + 14, dy: at ? 15 : 0 }, line)));
      group.append(
        svg("rect", { x: columnX[l], y: D.pad, width: columnW[l], height: height - 2 * D.pad, rx: 12, class: "zone-box" }),
        label,
      );
      if (names[l].join(" ") !== column.name) group.append(svg("title", {}, column.name));
      root.append(group);
    });

    // Each flow leaves the side of its source that faces its destination: a
    // flow down the rows leaves the bottom, a flow back up leaves the top,
    // and a flow along a row leaves the side. The flows on one side spread
    // out in the order of where they go, so no two meet at the box.
    const boxes = nodes.map((_, i) => ({ i, ...place.get(i), w: D.nodeW, h: D.nodeH }));
    const centre = i => ({ x: place.get(i).x + D.nodeW / 2, y: place.get(i).y + D.nodeH / 2 });
    const routes = flows.map((f, n) => {
      const from = index.get(f.source);
      const to = index.get(f.destination);
      if (from === to) return { f, n, from, to };
      const sides = rank[to] > rank[from] ? ["bottom", "top"]
        : rank[to] < rank[from] ? ["top", "bottom"]
          : centre(to).x > centre(from).x ? ["right", "left"] : ["left", "right"];
      return { f, n, from, to, out: sides[0], into: sides[1] };
    });
    const ports = new Map();
    routes.filter(r => r.out).forEach(r => {
      [[r.from, r.out, r.to, "p"], [r.to, r.into, r.from, "q"]].forEach(([i, side, other, end]) => {
        const key = `${i}:${side}`;
        ports.set(key, [...(ports.get(key) || []), { r, other, end }]);
      });
    });
    ports.forEach((list, key) => {
      const [i, side] = key.split(":");
      const across = side === "top" || side === "bottom";
      list.sort((a, b) => (across ? centre(a.other).x - centre(b.other).x : centre(a.other).y - centre(b.other).y)
        || a.r.n - b.r.n);
      const room = across ? D.nodeW - 40 : D.nodeH - 20;
      const step = list.length > 1 ? Math.min(32, room / (list.length - 1)) : 0;
      const { x, y } = place.get(Number(i));
      list.forEach(({ r, end }, at) => {
        const shift = (at - (list.length - 1) / 2) * step;
        r[end] = {
          top: { x: x + D.nodeW / 2 + shift, y },
          bottom: { x: x + D.nodeW / 2 + shift, y: y + D.nodeH },
          left: { x, y: y + D.nodeH / 2 + shift },
          right: { x: x + D.nodeW, y: y + D.nodeH / 2 + shift },
        }[side];
      });
    });
    // Each flow is a chain of curves that leave and meet its boxes square to
    // their sides. A flow between two next rows is one curve in the gap
    // between them. A flow over more rows turns, in the gap after its source,
    // into a free channel down the columns, and turns out of it in the gap
    // before its destination; a channel used once already costs more, so two
    // flows seldom share one. A flow along a row bows out until it passes
    // over no other element.
    const padded = b => ({ x: b.x - 8, y: b.y - 8, w: b.w + 16, h: b.h + 16 });
    const clearOf = (curve, ends) => Array.from({ length: 23 }, (_, k) => onCurve(curve, (k + 1) / 24))
      .every(pt => boxes.every(b => ends.includes(b.i) || !within(pt, padded(b))));
    const channels = [
      ...cells.flatMap((_, l) => Array.from({ length: slots[l] }, (_, s) => ({ x: slotX(l, s) + D.nodeW / 2, cost: 0 }))),
      ...cells.flatMap((_, l) => Array.from({ length: slots[l] - 1 }, (_, s) =>
        ({ x: slotX(l, s) + D.nodeW + D.slotGap / 2, cost: 0 }))),
      ...columnX.flatMap((x, l) => [{ x: x + D.inset / 2, cost: 400 }, { x: x + columnW[l] - D.inset / 2, cost: 400 }]),
    ];
    const occupied = [];
    const line = (a, b) => [a, { x: a.x + (b.x - a.x) / 3, y: a.y + (b.y - a.y) / 3 },
      { x: a.x + 2 * (b.x - a.x) / 3, y: a.y + 2 * (b.y - a.y) / 3 }, b];
    routes.forEach(r => {
      if (!r.out) {
        const { x, y } = place.get(r.from);
        const p = { x: x + D.nodeW, y: y + D.nodeH / 2 - 10 };
        const q = { x: x + D.nodeW, y: y + D.nodeH / 2 + 10 };
        r.curves = [[p, { x: p.x + 30, y: p.y - 16 }, { x: q.x + 30, y: q.y + 16 }, q]];
        return;
      }
      const a = NORMALS[r.out];
      const b = NORMALS[r.into];
      const span = Math.abs(rank[r.to] - rank[r.from]);
      if (span > 1) {
        const step = a.y * D.rowGap / 2;
        const top = Math.min(rank[r.from], rank[r.to]);
        const low = Math.max(rank[r.from], rank[r.to]);
        const between = boxes.filter(box => rank[box.i] > top && rank[box.i] < low).map(padded);
        const free = channels.filter(c => between.every(box => c.x <= box.x || c.x >= box.x + box.w));
        const busy = c => occupied.filter(u => u.x === c.x && u.top < low && top < u.low).length * 300;
        const channel = free.reduce((kept, c) => {
          const score = each => each.cost + busy(each) + Math.abs(each.x - r.p.x) + Math.abs(each.x - r.q.x);
          return !kept || score(c) < score(kept) ? c : kept;
        }, null);
        if (channel) {
          occupied.push({ x: channel.x, top, low });
          const A = { x: channel.x, y: r.p.y + step };
          const B = { x: channel.x, y: r.q.y - step };
          r.curves = [
            [r.p, { x: r.p.x, y: r.p.y + step / 2 }, { x: A.x, y: A.y - step / 2 }, A],
            line(A, B),
            [B, { x: B.x, y: B.y + step / 2 }, { x: r.q.x, y: r.q.y - step / 2 }, r.q],
          ];
          return;
        }
      }
      const reach = Math.max(28, 0.45 * (a.x ? Math.abs(r.q.x - r.p.x) : Math.abs(r.q.y - r.p.y)));
      const curve = bow => [r.p,
        { x: r.p.x + a.x * reach + (a.x ? 0 : bow), y: r.p.y + a.y * reach + (a.y ? 0 : bow) },
        { x: r.q.x + b.x * reach + (b.x ? 0 : bow), y: r.q.y + b.y * reach + (b.y ? 0 : bow) },
        r.q];
      r.curves = [[0, 90, -90, 150, -150, 210, -210, 270, -270].map(curve)
        .find(each => clearOf(each, [r.from, r.to])) || curve(0)];
    });

    // Each label touches its own flow: on it, or just beside it where the
    // flow has no room. It covers no element and no other label, and the
    // fewest other flows. A flow down a channel takes its label on the
    // channel.
    const crossing = new Map(R.boundary_crossings.map(c => [c.flow_id, c.decided ? "crosses" : "undecided"]));
    const traces = routes.map(r => r.curves.flatMap(curve => Array.from({ length: 41 }, (_, k) => onCurve(curve, k / 40))));
    const bounds = { x: 0, y: 0, w: width, h: height };
    const taken = [];
    const lines = svg("g", { class: "flows" });
    const labels = svg("g", { class: "flow-labels" });
    routes.forEach((r, n) => {
      const kind = crossing.get(r.f.id) || "";
      const [first] = r.curves[0];
      const d = `M${first.x},${first.y}` + r.curves.map(([, c1, c2, q]) => ` C${c1.x},${c1.y} ${c2.x},${c2.y} ${q.x},${q.y}`).join("");
      // The arrowheads show the direction: one at the destination, one at each
      // end for two ways, none for no direction.
      const head = kind === "crosses" ? "url(#model-arrow-crosses)" : "url(#model-arrow)";
      const path = svg("path", { d, class: `flow ${kind}${R.picked === r.f.id ? " picked" : ""}`.trim(), "data-flow": r.f.id,
        "marker-end": r.f.direction === "none" ? "" : head, "marker-start": r.f.direction === "two" ? head : "" });
      path.append(svg("title", {}, `${r.f.name}: ${NAMES[r.f.id] || r.f.id}`));
      // A wide line that nobody sees takes the clicks, so a thin flow is easy to hit.
      lines.append(path, svg("path", { d, class: "flow-hit", "data-flow": r.f.id }));
      const text = clip(r.f.name, 22);
      const w = text.length * 6.2 + 10;
      const main = r.curves[Math.floor(r.curves.length / 2)];
      const along = [0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8].map(t => onCurve(main, t));
      const aside = !r.out ? [{ x: 30 + w / 2, y: 0 }]
        : NORMALS[r.out].y ? [{ x: 0, y: 0 }, { x: w / 2 + 6, y: 0 }, { x: -w / 2 - 6, y: 0 }, { x: w * 0.3, y: 0 }, { x: -w * 0.3, y: 0 }]
          : [{ x: 0, y: 0 }, { x: 0, y: 14 }, { x: 0, y: -14 }];
      const spots = aside.flatMap(o => along.map(pt => ({ x: pt.x + o.x, y: pt.y + o.y })));
      const cost = spot => {
        const label = { x: spot.x - w / 2, y: spot.y - 8, w, h: 16 };
        const inside = label.x >= bounds.x && label.y >= bounds.y
          && label.x + label.w <= bounds.w && label.y + label.h <= bounds.h;
        const touches = traces[n].some(pt => within(pt, { x: label.x - 10, y: label.y - 10, w: label.w + 20, h: label.h + 20 }));
        return 1000 * (boxes.some(b => meets(label, b)) + taken.some(t => meets(label, t)) + !inside + !touches)
          + 300 * headers.some(h => meets(label, h))
          + 20 * traces.reduce((sum, trace, other) => sum
            + (other === n ? 0 : trace.filter(pt => within(pt, label)).length), 0);
      };
      const spot = spots.reduce((kept, each) => (cost(each) < cost(kept) ? each : kept));
      const label = { x: spot.x - w / 2, y: spot.y - 8, w, h: 16 };
      taken.push(label);
      labels.append(
        svg("rect", { x: label.x, y: label.y, width: label.w, height: label.h, rx: 8, class: `flow-label-box ${kind}${R.picked === r.f.id ? " picked" : ""}`.trim(), "data-flow": r.f.id }),
        svg("text", { x: spot.x, y: spot.y + 3.5, class: "flow-label", "data-flow": r.f.id }, text),
      );
    });
    root.append(lines);

    columns.forEach(column => column.members.forEach(i => {
      const { kind, e } = nodes[i];
      const { x, y } = place.get(i);
      const group = paint(svg("g", { class: `element ${kind}${R.picked === e.id ? " picked" : ""}`, "data-element": e.id,
        "data-zone": column.id === null ? "" : column.id }), e.id);
      const assumed = e.note || "";
      group.append(svg("title", {}, `${e.name} (${TYPE_NOUNS[kind]})${assumed ? `, ${assumed}` : ""}`));
      if (kind === "store") {
        group.append(
          svg("rect", { x, y, width: D.nodeW, height: D.nodeH, class: "element-fill" }),
          svg("path", { d: `M${x},${y} H${x + D.nodeW} M${x},${y + D.nodeH} H${x + D.nodeW}`, class: "element-line" }),
        );
      } else if (kind === "unknown") {
        const k = 14;
        group.append(svg("polygon", { class: "element-box",
          points: `${x + k},${y} ${x + D.nodeW - k},${y} ${x + D.nodeW},${y + D.nodeH / 2} ${x + D.nodeW - k},${y + D.nodeH} ${x + k},${y + D.nodeH} ${x},${y + D.nodeH / 2}` }));
      } else {
        group.append(svg("rect", { x, y, width: D.nodeW, height: D.nodeH,
          rx: kind === "process" ? 16 : 3, class: "element-box" }));
      }
      const words = wrapped(e.name, 17);
      const all = assumed ? [...words, assumed] : words;
      const label = svg("text", { x: x + D.nodeW / 2, y: y + D.nodeH / 2 - (all.length - 1) * 7 + 4,
        class: "element-label" });
      all.forEach((line, at) => label.append(svg("tspan", {
        x: x + D.nodeW / 2, dy: at ? 15 : 0, class: at >= words.length ? "assumed" : "",
      }, line)));
      group.append(label);
      root.append(group);
    }));
    root.append(labels);
    return root;
  }
  return drawModel;
})();
