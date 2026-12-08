// The reading editor: one component that shows a Reading's typed DFD in the
// drawing of model_diagram.js, lets a person correct it in the drawing, and
// gives back the edited reading. It knows nothing of the page that mounts it.
//
//   const editor = mountReadingEditor(container, reading, {
//     typeNouns, limits, imageUrl, imageFile, confirmNote, categories, onChange, onConfirm });
//   editor.takeOrigins(saved);
//   editor.showCategories(on);
//   editor.destroy();
//
// - reading: a TypedDfd of katra.readings, as JSON;
// - typeNouns: the service's ELEMENT_TYPE_NOUNS;
// - limits: { items, name, data }: the most elements, trust boundaries and
//   data flows of one model (MAX_ELEMENTS), and the longest name and data
//   (NAME_MAX_CHARS, DATA_MAX_CHARS);
// - imageUrl: the address of the uploaded image, for the thumbnail; or
//   imageFile: the image file that the page holds, which the thumbnail draws
//   on a canvas, because the page policy allows no blob: or data: image.
//   With neither, the thumbnail says that the page holds no image;
// - confirmNote: a line above the Confirm button, or null;
// - categories: whether the panel of a selected element shows the threat
//   categories of its type, with their hint and the note of a type change.
//   showCategories(on) changes it;
// - onChange(reading): called with the edited TypedDfd after each edit;
// - onConfirm(reading): called with the TypedDfd when the person confirms it.
//   The server checks the reading again and stays the authority.
//
// takeOrigins(saved) copies the `origin` of each item of `saved`, the row
// that the server wrote from the last reading the editor gave, by its place
// in each list, and draws again. The server decides each origin from the
// draft of the model's read (katra.reading_origins), so the notes and the
// hints follow its decision and not the editor's own guess.
//
// Every name in a reading is untrusted. Each one goes in as textContent or as
// an attribute value through setAttribute, never as markup.
function mountReadingEditor(container, reading, {
  typeNouns, limits, imageUrl = null, imageFile = null, confirmNote = null, categories, onChange, onConfirm,
}) {
  if (!typeNouns || !limits || typeof categories !== "boolean" || !onChange || !onConfirm) {
    throw new Error("mountReadingEditor needs typeNouns, limits, categories, onChange and onConfirm.");
  }
  const SVG_NS = "http://www.w3.org/2000/svg";
  const html = (tag, attributes = {}, ...children) => {
    const node = document.createElement(tag);
    Object.entries(attributes).forEach(([name, value]) => {
      if (name === "on") Object.entries(value).forEach(([event, handler]) => node.addEventListener(event, handler));
      else if (value !== null && value !== false) node.setAttribute(name, value === true ? "" : String(value));
    });
    node.append(...children.flat().filter(child => child !== null));
    return node;
  };
  const svg = (tag, attributes = {}) => {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attributes).forEach(([name, value]) => node.setAttribute(name, String(value)));
    return node;
  };
  const capital = text => text.charAt(0).toUpperCase() + text.slice(1);

  // The noun of each drawing kind, which the type picker also shows.
  const kindNouns = modelDiagram.kindNouns(typeNouns);
  const notSure = `With the type "${capital(kindNouns.unknown)}"`;
  // The STRIDE categories, by letter, in the order of the squares.
  const STRIDE = {
    S: "spoofing", T: "tampering", R: "repudiation", I: "information disclosure",
    D: "denial of service", E: "elevation of privilege",
  };
  // Each element type of a reading (katra.readings.ElementType): the System
  // Model field that the drawing reads, the drawing's kind, and the letters of
  // the STRIDE categories that STRIDE-per-element gives the type. A
  // conditional letter applies only in a stated case, which the hint names.
  // `as` starts the note of a type change, and `hint` is the line under the
  // squares. The hint names the categories to consider, never a finding.
  const TYPES = {
    "external_entity": { field: "external_entities", kind: "entity", stride: "SR", conditional: "",
      as: `As an ${kindNouns.entity}`,
      hint: `Threat categories to consider for an ${kindNouns.entity}. Its other threats go on its ${kindNouns.flow}s.` },
    "process": { field: "processes", kind: "process", stride: Object.keys(STRIDE).join(""), conditional: "",
      as: `As a ${kindNouns.process}`,
      hint: `Threat categories to consider for a ${kindNouns.process}.` },
    "data_store": { field: "data_stores", kind: "store", stride: "TID", conditional: "R",
      as: `As a ${kindNouns.store}`,
      hint: `Threat categories to consider for a ${kindNouns.store}. R applies when it holds logs.` },
    "unknown": { field: "unknowns", kind: "unknown", stride: "", conditional: "",
      as: notSure,
      hint: `${notSure}, this element gets no threat categories. Choose a type.` },
  };
  // Each direction of a reading (katra.readings.Direction): the drawing's
  // direction, and its words.
  const DIRECTIONS = {
    "one_way": { drawn: "one", words: "One way" },
    "two_ways": { drawn: "two", words: "Both ways" },
    "none": { drawn: "none", words: "No direction" },
  };
  const typeWords = type => capital(kindNouns[TYPES[type].kind]);
  const BOUNDARY = typeNouns.boundary;
  const FLOW = typeNouns.flow;
  const STORE = typeNouns.store;
  const UNPLACED = modelDiagram.unplacedName(typeNouns);
  // Who wrote an item of a reading (katra.readings.Origin): the reading, or
  // the person in the review.
  const ORIGINS = {
    "read": "read",
    "added": "added",
  };
  // The time windows of a double tap of a touch or a pen, and of the
  // mousedown that the touch or pen sends after its release, in ms.
  const DOUBLE_TAP_MS = 500;
  const LATE_MOUSEDOWN_MS = 1000;
  // The noun of what the image drew an open end at (katra.readings.DrawnKind).
  const DRAWN = {
    "trust_boundary": BOUNDARY,
    "group": "group",
  };
  const drawnWords = kind => DRAWN[kind];

  // ---- the state: each item under a key that a rename does not change ----

  let made = 0;
  const newKey = prefix => `${prefix}${made++}`;
  const known = (table, value, what) => {
    if (!Object.hasOwn(table, value)) throw new Error(`A reading holds the ${what} ${value}, which the editor does not know.`);
    return value;
  };
  let boundaries = reading.trust_boundaries.map(b => ({
    key: newKey("b"), name: b.name, name_stated: b.name_stated, origin: known(ORIGINS, b.origin, "origin") }));
  const boundaryKey = new Map(boundaries.map(b => [b.name, b.key]));
  let elements = reading.elements.map(e => ({
    key: newKey("e"), name: e.name, technology: e.technology, type: known(TYPES, e.type, "element type"),
    boundary: e.trust_boundary === null ? null : boundaryKey.get(e.trust_boundary),
    name_stated: e.name_stated, origin: known(ORIGINS, e.origin, "origin") }));
  const elementKey = new Map(elements.map(e => [e.name, e.key]));
  // A data flow end of each kind (katra.readings.EndKind): an element or a
  // trust boundary by its key, or a plain group by its name.
  const ENDS = {
    "element": name => ({ kind: "element", key: elementKey.get(name) }),
    "trust_boundary": name => ({ kind: "trust_boundary", key: boundaryKey.get(name) }),
    "group": name => ({ kind: "group", name }),
  };
  const endOf = end => ENDS[known(ENDS, end.kind, "end kind")](end.name);
  let flows = reading.data_flows.map(f => ({
    key: newKey("f"), source: endOf(f.source), destination: endOf(f.destination),
    direction: known(DIRECTIONS, f.direction, "direction"), data: f.data, protocol: f.protocol,
    origin: known(ORIGINS, f.origin, "origin") }));
  let marks = reading.end_marks.map(m => ({
    flow: flows[m.flow].key, end: m.end, drawn_kind: known(DRAWN, m.drawn_kind, "drawn kind"), drawn_at: m.drawn_at }));
  const added = new Set(reading.added_elements.map(name => elementKey.get(name)));
  let openGroups = reading.open_groups.map(g => ({ name: g.name, members: g.members.map(name => elementKey.get(name)) }));
  // The trust boundary keys in the order of their columns: the first
  // drawing's order, until the person drags a column.
  let order = null;
  let selected = null;
  // The selected element and the type it had when the person selected it:
  // the squares compare its type with this one. A re-render keeps it, and a
  // new selection sets it again.
  let typeAtSelection = null;
  // The note of a type change for the selected element, which `strideOf`
  // writes at each draw of the panel and `showPanels` gives the live region.
  let strideNote = "";
  // Whether the panel of a selected element shows the squares.
  let showsCategories = categories;

  const elementBy = key => elements.find(e => e.key === key);
  const boundaryBy = key => boundaries.find(b => b.key === key);
  const flowBy = key => flows.find(f => f.key === key);
  const itemBy = ({ kind, key }) => ({ element: elementBy, trust_boundary: boundaryBy, flow: flowBy })[kind](key);
  const endName = end => (end.kind === "element" ? elementBy(end.key).name
    : end.kind === "trust_boundary" ? boundaryBy(end.key).name : end.name);
  const flowWords = f => `${endName(f.source)} to ${endName(f.destination)}`;
  const flowLabel = f => [f.data, f.protocol && (f.data ? `(${f.protocol})` : f.protocol)].filter(Boolean).join(" ") || FLOW;

  // The edited reading, as a TypedDfd.
  const edited = () => {
    const nameOf = new Map([...elements, ...boundaries].map(item => [item.key, item.name]));
    const end = e => ({ kind: e.kind, name: e.kind === "group" ? e.name : nameOf.get(e.key) });
    const at = new Map(flows.map((f, n) => [f.key, n]));
    const used = new Set(flows.flatMap(f => [f.source, f.destination]).filter(e => e.kind === "group").map(e => e.name));
    return {
      trust_boundaries: boundaries.map(b => ({ name: b.name, name_stated: b.name_stated, origin: b.origin })),
      elements: elements.map(e => ({ name: e.name, technology: e.technology, type: e.type,
        trust_boundary: e.boundary === null ? null : nameOf.get(e.boundary), name_stated: e.name_stated, origin: e.origin })),
      data_flows: flows.map(f => ({ source: end(f.source), destination: end(f.destination), direction: f.direction,
        data: f.data, protocol: f.protocol, origin: f.origin })),
      end_marks: marks.map(m => ({ flow: at.get(m.flow), end: m.end, drawn_kind: m.drawn_kind, drawn_at: m.drawn_at })),
      added_elements: elements.filter(e => added.has(e.key)).map(e => e.name),
      open_groups: openGroups.filter(g => used.has(g.name)).map(g => ({ name: g.name, members: g.members.map(k => nameOf.get(k)) })),
    };
  };

  // Why Confirm is refused, or null: katra.readings.require_confirmable, which
  // the server applies again.
  const refusal = () => {
    const open = flows.reduce((n, f) => n + (f.source.kind !== "element") + (f.destination.kind !== "element"), 0);
    if (open) {
      return `A ${FLOW} end is a ${BOUNDARY} or a group, not an element. Point each such end at an element.`
        + ` Ends to point: ${open}.`;
    }
    const waiting = elements.filter(e => added.has(e.key)).map(e => e.name);
    if (waiting.length) {
      return `The reading added ${listed(waiting)}. Accept, change or delete each element that the reading added.`;
    }
    const items = elements.length + boundaries.length + flows.length;
    if (items > limits.items) {
      return `The reading holds ${items} items, over the ${limits.items} that a model may hold.`
        + ` Each element, ${BOUNDARY} and ${FLOW} is one item. Delete some, or split the diagram.`;
    }
    return null;
  };

  // ---- the edits ----

  const unique = (name, list, except) => !list.some(item => item.key !== except && item.name === name);
  const freeName = (base, list) => {
    let name = base;
    for (let n = 2; !unique(name, list, null); n++) name = `${base} ${n}`;
    return name;
  };
  // A name for `item`, or the reason it is refused.
  const nameRefusal = (name, list, item) => {
    if (!name) return "Give a name.";
    if (!unique(name, list, item.key)) return "Another item of this kind holds this name.";
    return null;
  };
  // Set the type of the element `e`. A new type drops the mark of an element
  // that the reading added: the person chose its type.
  const setType = (e, type) => {
    if (type !== e.type) added.delete(e.key);
    e.type = type;
  };
  const touchesEnd = (end, kind, key) => end.kind === kind && end.key === key;
  const removeFlows = gone => {
    flows = flows.filter(f => !gone(f));
    const kept = new Set(flows.map(f => f.key));
    marks = marks.filter(m => kept.has(m.flow));
  };
  const remove = ({ kind, key }) => {
    if (kind === "element") {
      elements = elements.filter(e => e.key !== key);
      added.delete(key);
      openGroups = openGroups.map(g => ({ ...g, members: g.members.filter(k => k !== key) }));
      removeFlows(f => touchesEnd(f.source, "element", key) || touchesEnd(f.destination, "element", key));
    } else if (kind === "trust_boundary") {
      boundaries = boundaries.filter(b => b.key !== key);
      elements.forEach(e => { if (e.boundary === key) e.boundary = null; });
      order = order && order.filter(k => k !== key);
      removeFlows(f => touchesEnd(f.source, "trust_boundary", key) || touchesEnd(f.destination, "trust_boundary", key));
    } else {
      removeFlows(f => f.key === key);
    }
  };
  // Whether a data flow end may point at the element `key`, where `other`
  // is its other end: at any element but the element of the other end.
  const mayJoin = (other, key) => !touchesEnd(other, "element", key);
  const otherEnd = (flow, side) => flow[side === "source" ? "destination" : "source"];
  // Point one end of a data flow at an element. The person's end needs no
  // mark of the edge-end rules.
  const pointEnd = (flow, side, key) => {
    flow[side] = { kind: "element", key };
    marks = marks.filter(m => !(m.flow === flow.key && m.end === side));
  };
  const addFlow = (from, to) => {
    const flow = { key: newKey("f"), source: { kind: "element", key: from }, destination: { kind: "element", key: to },
      direction: "one_way", data: "", protocol: "", origin: ORIGINS.added };
    flows.push(flow);
    return { kind: "flow", key: flow.key };
  };
  const addElement = () => {
    const at = selected && selected.kind === "trust_boundary" ? selected.key
      : selected && selected.kind === "element" ? elementBy(selected.key).boundary : null;
    const element = { key: newKey("e"), name: freeName("New element", elements), technology: "", type: "unknown",
      boundary: at, name_stated: true, origin: ORIGINS.added };
    elements.push(element);
    return { kind: "element", key: element.key };
  };
  const addBoundary = () => {
    const boundary = { key: newKey("b"), name: freeName(`New ${BOUNDARY}`, boundaries), name_stated: true, origin: ORIGINS.added };
    boundaries.push(boundary);
    if (order) order.push(boundary.key);
    return { kind: "trust_boundary", key: boundary.key };
  };

  // ---- the page parts ----

  // The two pictures of the thumbnail: the image at its address, or the
  // page's file drawn on a canvas, or a note where the page holds neither.
  // The canvas keeps a long edge of 2,576 px at most, as the model's image.
  const LONGEST_EDGE = 2576;
  const picture = (attributes) => {
    if (imageUrl) return html("img", { ...attributes, src: imageUrl });
    if (!imageFile) return html("span", { class: `${attributes.class || ""} reading-thumb-none` }, "No image");
    const canvas = html("canvas", { class: attributes.class || null, role: "img",
      "aria-label": attributes.alt || null });
    createImageBitmap(imageFile).then((bitmap) => {
      const scale = Math.min(1, LONGEST_EDGE / Math.max(bitmap.width, bitmap.height));
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      bitmap.close();
    }).catch(() => canvas.replaceWith(html("span", { class: `${attributes.class || ""} reading-thumb-none` },
      "This browser does not show the image")));
    return canvas;
  };
  let pinned = false;
  // Whether Escape closed the large image: it then stays closed while the
  // thumbnail keeps the focus.
  let escaped = false;
  // Pin the large image open, or close it until the pointer or the focus
  // leaves the thumbnail.
  const pin = state => {
    pinned = state;
    thumb.classList.toggle("open", pinned);
    thumb.classList.toggle("shut", !pinned);
    thumb.setAttribute("aria-expanded", String(pinned));
  };
  const large = html("span", { class: "reading-thumb-large" }, picture({ alt: "The uploaded diagram image" }));
  const thumb = html("button", {
    type: "button", class: "reading-thumb", "aria-expanded": "false",
    "aria-label": "The uploaded image. Hover, focus or click to enlarge it. Escape closes it.",
    on: {
      click: () => pin(!pinned),
      pointerleave: () => {
        if (escaped && document.activeElement === thumb) return;
        escaped = false;
        thumb.classList.remove("shut");
      },
      blur: () => {
        escaped = false;
        thumb.classList.remove("shut");
      },
    },
  }, picture({ alt: "", class: "reading-thumb-small" }), large);
  const addButton = (text, add) => html("button", { type: "button", on: { click: () => {
    const item = add();
    selected = item;
    change();
    openLabel(item);
  } } }, text);
  const tools = html("div", { class: "reading-tools" }, thumb,
    addButton(`+ ${capital(BOUNDARY)}`, addBoundary), addButton("+ Element", addElement),
    html("p", { class: "reading-hint" },
      "Click to select, and double-click a label to edit it. Drag an element into another column,"
      + ` or a column to another place. Drag from a dot on an element to another element to add a ${FLOW}.`));
  const figure = html("figure", { class: "model-diagram reading-drawing" });
  const legend = html("div", { class: "model-diagram reading-legend" }, modelDiagram.legend(typeNouns));
  const selectedPanel = html("section", { class: "reading-selected", hidden: true });
  const checkPanel = html("section", { class: "reading-check" });
  const confirmReason = html("p", { class: "reading-refusal", id: `reading-refusal-${Math.random().toString(36).slice(2)}` });
  const confirmButton = html("button", { type: "button", class: "primary", "aria-describedby": confirmReason.id,
    on: { click: () => { if (!refusal()) onConfirm(edited()); } } }, "Confirm");
  // The live region of the note of a type change. It stays in one place in
  // the editor, outside the panel that each draw builds again, so a screen
  // reader reads each new text.
  const strideLive = html("p", { class: "sr-only", role: "status", "aria-live": "polite" });
  const root = html("div", { class: "reading-editor" }, tools, figure, legend, selectedPanel, strideLive, checkPanel,
    confirmNote ? html("p", { class: "hint reading-confirm-note" }, confirmNote) : null,
    html("div", { class: "reading-confirm" }, confirmButton, confirmReason));
  container.replaceChildren(root);

  // ---- the drawing ----

  let drawn = null;
  let labelEditor = null;
  // Whether a new edit may start: an open label editor closes first, and one
  // that refuses its text stays open with the reason.
  const mayEdit = () => !labelEditor || labelEditor.close(true);
  // While a label editor refuses its text, a press, a click, a double-click
  // or a key anywhere else in the editor does nothing, and the editor says
  // the reason again. This guards each pointer and key path: a drag, a
  // button, a choice, a row of "To check" and Confirm. A label editor with a
  // valid text passes each event, and it saves when the focus leaves it or
  // when a button outside the drawing is clicked.
  // A cancelled pointerdown sends no mousedown, so pointerdown is only
  // stopped, and mousedown is cancelled, which keeps the focus.
  ["pointerdown", "mousedown", "click", "dblclick", "keydown"].forEach(type => root.addEventListener(type, event => {
    if (!labelEditor || labelEditor.node.contains(event.target)) return;
    if (!labelEditor.refuses()) {
      onValidEditor(type, event);
      return;
    }
    if (type !== "pointerdown") event.preventDefault();
    event.stopPropagation();
    if (type === "mousedown" || type === "keydown") labelEditor.close(true);
  }, true));
  // A label editor with a valid text saves before a click on a button
  // outside the drawing acts. The save draws the panels again, so the button
  // keeps the focus off until its click: the mousedown is cancelled, the
  // click saves first, and the click then reaches the button that the
  // person pressed.
  const onValidEditor = (type, event) => {
    const button = event.target.closest && event.target.closest("button");
    if (!button || figure.contains(button)) return;
    if (type === "mousedown") event.preventDefault();
    if (type === "click") labelEditor.close(true);
  };
  const model = () => {
    const model = { trust_boundaries: boundaries.map(b => ({ id: b.key, name: b.name })), data_flows: [] };
    Object.values(TYPES).forEach(({ field }) => { model[field] = []; });
    elements.forEach(e => model[TYPES[e.type].field].push({ id: e.key, name: e.name, trust_zone: e.boundary || "unknown" }));
    model.data_flows = flows.filter(f => f.source.kind === "element" && f.destination.kind === "element")
      .map(f => ({ id: f.key, name: flowLabel(f), source: f.source.key, destination: f.destination.key,
        direction: DIRECTIONS[f.direction].drawn }));
    return model;
  };
  // A data flow crosses a trust boundary where its two elements name two
  // different ones, and may cross one where an element names none
  // (SystemModel.boundary_crossings).
  const crossings = drawnFlows => drawnFlows.flatMap(f => {
    const zones = [f.source, f.destination].map(key => elementBy(key).boundary);
    if (zones.includes(null)) return [{ flow_id: f.id, decided: false }];
    return zones[0] === zones[1] ? [] : [{ flow_id: f.id, decided: true }];
  });
  const draw = () => {
    const shown = model();
    drawn = modelDiagram.draw(shown, {
      typeNouns, crossings: crossings(shown.data_flows), assumed: new Set(), paint: node => node,
      flowLabels: Object.fromEntries(shown.data_flows.map(f => [f.id, flowWords(flowBy(f.id))])),
      ariaLabel: () => `The reading drawn: each element, ${FLOW} and ${BOUNDARY}`,
      emptyBoundaries: true, columnOrder: order,
    });
    // An open label editor stays over the new drawing, in its place: a move
    // of its node takes the focus from it, and the focus loss closes it.
    [...figure.children].forEach(node => { if (!labelEditor || node !== labelEditor.node) node.remove(); });
    if (!drawn) {
      figure.prepend(html("p", { class: "reading-hint" }, "The reading holds no element. Add one."));
      return;
    }
    figure.prepend(drawn);
    if (!order) order = [...drawn.querySelectorAll("g.zone")].map(zone => zone.dataset.zone).filter(Boolean);
    // Each item is a stop of the keyboard, a data flow has a wide line that
    // a pointer can hit, and a made-up name is marked.
    drawn.querySelectorAll("g.element").forEach(group => {
      const e = elementBy(group.dataset.element);
      group.setAttribute("tabindex", "0");
      group.setAttribute("aria-label", `${e.name}, ${kindNouns[TYPES[e.type].kind]}${e.name_stated ? "" : ", name made up"}`);
      if (!e.name_stated) group.classList.add("made-up");
    });
    drawn.querySelectorAll("g.zone").forEach(group => {
      const b = boundaryBy(group.dataset.zone);
      if (!b) return;
      group.setAttribute("tabindex", "0");
      group.setAttribute("aria-label", `${capital(BOUNDARY)} ${b.name}${b.name_stated ? "" : ", name made up"}`);
      if (!b.name_stated) group.classList.add("made-up");
    });
    const hits = svg("g", { class: "flow-hits" });
    drawn.querySelectorAll("path.flow").forEach(path => {
      const hit = svg("path", { d: path.getAttribute("d"), class: "flow-hit", "data-flow": path.dataset.flow, tabindex: 0,
        "aria-label": `${capital(FLOW)} from ${flowWords(flowBy(path.dataset.flow))}` });
      hits.append(hit);
    });
    drawn.querySelector("g.flows").after(hits);
    drawn.append(svg("g", { class: "ports" }), svg("g", { class: "end-handles" }),
      svg("line", { class: "draft-line", visibility: "hidden" }), svg("line", { class: "insert-line", visibility: "hidden" }));
  };

  // The nodes of the drawing that show `item`. The first one is the stop of
  // the keyboard; a data flow also has its line and its label.
  const nodesOf = ({ kind, key }) => {
    if (!drawn) return [];
    const at = CSS.escape(key);
    return {
      element: [`g.element[data-element="${at}"]`],
      trust_boundary: [`g.zone[data-zone="${at}"]`],
      flow: [`.flow-hit[data-flow="${at}"]`, `path.flow[data-flow="${at}"]`, `rect.flow-label-box[data-flow="${at}"]`],
    }[kind].map(selector => drawn.querySelector(selector)).filter(Boolean);
  };
  const nodeOf = item => nodesOf(item)[0] || null;
  // The item that a node of the drawing shows, or null.
  const itemAt = node => {
    const element = node.closest && node.closest("g.element");
    if (element) return { kind: "element", key: element.dataset.element };
    const flow = node.closest && node.closest("[data-flow]");
    if (flow) return { kind: "flow", key: flow.dataset.flow };
    const zone = node.closest && node.closest("g.zone");
    if (zone && zone.dataset.zone) return { kind: "trust_boundary", key: zone.dataset.zone };
    return null;
  };
  const same = (a, b) => Boolean(a && b && a.kind === b.kind && a.key === b.key);

  // The four connection points of an element, shown on the element under the
  // pointer, or else on the selected element.
  const showPorts = key => {
    if (!drawn) return;
    const ports = drawn.querySelector("g.ports");
    const element = key && nodeOf({ kind: "element", key });
    if (!element) {
      ports.replaceChildren();
      return;
    }
    const b = element.querySelector(".element-box, .element-fill").getBBox();
    ports.replaceChildren(...[[b.x + b.width / 2, b.y], [b.x + b.width, b.y + b.height / 2],
      [b.x + b.width / 2, b.y + b.height], [b.x, b.y + b.height / 2]]
      .map(([cx, cy]) => svg("circle", { cx, cy, r: 6, class: "port", "data-port-of": key })));
  };
  const selectedElement = () => (selected && selected.kind === "element" ? selected.key : null);

  const showSelection = () => {
    if (!drawn) return;
    drawn.querySelectorAll(".picked").forEach(node => node.classList.remove("picked"));
    const handles = drawn.querySelector("g.end-handles");
    handles.replaceChildren();
    if (selected) {
      const shown = nodesOf(selected);
      shown.forEach(node => node.classList.add("picked"));
      const path = shown.find(node => node.matches("path.flow"));
      if (path) {
        // A handle at each end of the selected data flow.
        const length = path.getTotalLength();
        [["source", path.getPointAtLength(0)], ["destination", path.getPointAtLength(length)]].forEach(([end, at]) =>
          handles.append(svg("circle", { cx: at.x, cy: at.y, r: 7, class: "end-handle", "data-end": end })));
      }
    }
    showPorts(selectedElement());
  };

  // ---- the editors ----

  const field = (label, control) => html("label", { class: "reading-field" }, html("span", {}, label), control);
  const input = (name, value, max, apply) => html("input", { type: "text", value, maxlength: max, "data-field": name,
    on: { change: event => apply(event.target.value.trim(), event.target) } });
  const choice = (name, options, value, apply) => {
    const select = html("select", { "data-field": name, on: { change: event => apply(event.target.value) } },
      options.map(option => (option.group
        ? html("optgroup", { label: option.group }, option.options.map(each =>
          html("option", { value: each.value, selected: each.value === value }, each.text)))
        : html("option", { value: option.value, selected: option.value === value, disabled: option.disabled || false },
          option.text))));
    return select;
  };
  const say = (where, text) => {
    const line = where.querySelector(".reading-refusal") || html("p", { class: "reading-refusal", role: "alert" });
    line.textContent = text;
    where.append(line);
  };
  // Give `item` the name `name`, or give the reason it is refused. A new
  // name is the person's, so the model no longer made it up.
  const setName = (item, list, name) => {
    const refused = nameRefusal(name, list, item);
    if (!refused && name !== item.name) {
      item.name = name;
      item.name_stated = true;
    }
    return refused;
  };
  const rename = (item, list, name, control) => {
    const refused = setName(item, list, name);
    if (refused) {
      control.value = item.name;
      say(selectedPanel, refused);
      return;
    }
    change();
  };
  const boundaryOptions = [{ value: "", text: UNPLACED }];
  const elementOptions = (side, flow) => {
    const end = flow[side];
    // The current end stays a choice, also where a reading holds a data flow
    // from an element to itself.
    const all = elements.filter(e => touchesEnd(end, "element", e.key) || mayJoin(otherEnd(flow, side), e.key))
      .map(e => ({ value: e.key, text: e.name }));
    if (end.kind === "element") return all;
    const members = end.kind === "trust_boundary"
      ? elements.filter(e => e.boundary === end.key).map(e => e.key)
      : (openGroups.find(g => g.name === end.name) || { members: [] }).members;
    return [
      { value: "", text: `${endName(end)} (${drawnWords(end.kind)}, not an element)`, disabled: true },
      { group: `In ${endName(end)}`, options: all.filter(o => members.includes(o.value)) },
      { group: "Other elements", options: all.filter(o => !members.includes(o.value)) },
    ];
  };
  const deleteButton = (item, text) => html("button", { type: "button", class: "danger",
    on: { click: () => { remove(item); selected = null; change(); } } }, text);
  const notes = item => [
    item.name_stated === false ? "The model made up this name." : null,
    item.origin === ORIGINS.added ? "You added this item." : null,
  ].filter(Boolean).map(text => html("p", { class: "reading-note" }, text));

  // The STRIDE squares of the element `e`: a filled square for each category
  // of its type, a dashed one for a conditional category, a marked one for a
  // category that the type at selection had and this type has not, and a
  // ring on a category that this type adds. A note names the lost or the
  // gained categories.
  const strideOf = e => {
    const letters = type => TYPES[type].stride + TYPES[type].conditional;
    const { stride, conditional, as, hint } = TYPES[e.type];
    const before = letters(typeAtSelection.type);
    const now = letters(e.type);
    const lost = Object.keys(STRIDE).filter(l => before.includes(l) && !now.includes(l));
    const gained = Object.keys(STRIDE).filter(l => !before.includes(l) && now.includes(l));
    const named = list => listed(list.map(l => `${l} (${STRIDE[l]})`));
    const square = l => html("span", { title: STRIDE[l], "data-letter": l, class: ["category-square",
      stride.includes(l) ? "on" : conditional.includes(l) ? "conditional" : lost.includes(l) ? "lost" : null,
      gained.includes(l) ? "gained" : null].filter(Boolean).join(" ") }, l);
    const text = lost.length && gained.length
      ? `${as}, this element no longer gets ${named(lost)}; it now also gets ${named(gained)}.`
      : lost.length ? `${as}, this element no longer gets ${named(lost)}.`
        : gained.length ? `${as}, this element also gets ${named(gained)}.` : "";
    strideNote = text;
    const label = [
      `Threat categories: ${stride.split("").join(", ") || "none"}`,
      conditional && `conditional: ${conditional.split("").join(", ")}`,
      lost.length && `lost: ${lost.join(", ")}`,
      gained.length && `gained: ${gained.join(", ")}`,
    ].filter(Boolean).join("; ");
    return html("div", { class: "reading-categories" },
      html("div", { class: "category-squares", role: "img", "aria-label": label }, Object.keys(STRIDE).map(square)),
      html("p", { class: "reading-note" }, hint),
      text ? html("p", { class: `category-change ${lost.length ? "lost" : "gained"}` }, text) : null);
  };

  const editorOf = item => {
    if (item.kind === "element") {
      const e = elementBy(item.key);
      return [html("h3", {}, "Selected element"), ...notes(e),
        ...(added.has(e.key) && e.type !== "unknown" ? [html("div", { class: "reading-actions" },
          html("button", { type: "button", "data-field": "accept",
            on: { click: () => { added.delete(e.key); change(); } } }, "Accept"))] : []),
        field("Name", input("name", e.name, limits.name, (value, control) => rename(e, elements, value, control))),
        field("Technology", input("technology", e.technology, limits.name, value => { e.technology = value; change(); })),
        field("Type", choice("type", Object.keys(TYPES).map(type => ({ value: type, text: typeWords(type) })), e.type,
          value => { setType(e, value); change(); })),
        ...(showsCategories ? [strideOf(e)] : []),
        field(capital(BOUNDARY), choice("boundary", [...boundaryOptions,
          ...boundaries.map(b => ({ value: b.key, text: b.name }))], e.boundary || "",
        value => { e.boundary = value || null; change(); })),
        field(`Add a ${FLOW} to`, choice("connect", [{ value: "", text: "Choose an element" },
          ...elements.filter(other => mayJoin({ kind: "element", key: e.key }, other.key)).map(other => ({ value: other.key, text: other.name }))], "",
        value => { if (value) { selected = addFlow(e.key, value); change(); openLabel(selected); } })),
        deleteButton(item, "Delete element")];
    }
    if (item.kind === "trust_boundary") {
      const b = boundaryBy(item.key);
      const at = order ? order.indexOf(b.key) : -1;
      const move = step => () => {
        order.splice(at, 1);
        order.splice(at + step, 0, b.key);
        render();
      };
      return [html("h3", {}, `Selected ${BOUNDARY}`), ...notes(b),
        field("Name", input("name", b.name, limits.name, (value, control) => rename(b, boundaries, value, control))),
        html("div", { class: "reading-actions" },
          html("button", { type: "button", "data-field": "left", disabled: at <= 0, on: { click: move(-1) } }, "Move left"),
          html("button", { type: "button", "data-field": "right", disabled: at < 0 || at >= order.length - 1,
            on: { click: move(1) } }, "Move right"),
          deleteButton(item, `Delete ${BOUNDARY}`))];
    }
    const f = flowBy(item.key);
    const end = side => field(side === "source" ? "From" : "To", choice(side,
      elementOptions(side, f), f[side].kind === "element" ? f[side].key : "",
      value => { pointEnd(f, side, value); change(); }));
    return [html("h3", {}, `Selected ${FLOW}`), ...notes(f), end("source"),
      field("Direction", choice("direction", Object.entries(DIRECTIONS).map(([value, { words }]) => ({ value, text: words })),
        f.direction, value => { f.direction = value; change(); })),
      end("destination"),
      field("Data", input("data", f.data, limits.data, value => { f.data = value; change(); })),
      field("Protocol", input("protocol", f.protocol, limits.name, value => { f.protocol = value; change(); })),
      deleteButton(item, `Delete ${FLOW}`)];
  };

  // The trust boundaries that the data flows of the element `e` reach, in the
  // order of the reading. An element in no trust boundary whose flows reach
  // two or more can sit between them, as a firewall with an interface in
  // each does; the person chooses where it goes.
  const joined = e => {
    const zoneOf = end => (end.kind === "element" ? elementBy(end.key).boundary
      : end.kind === "trust_boundary" ? end.key : null);
    const mine = end => end.kind === "element" && end.key === e.key;
    const reached = new Set(flows.flatMap(f => [
      mine(f.source) ? zoneOf(f.destination) : null,
      mine(f.destination) ? zoneOf(f.source) : null,
    ]));
    return boundaries.filter(b => reached.has(b.key));
  };
  const listed = names => (names.length < 3 ? names.join(" and ")
    : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);

  // The words that name a product or a role that keeps data, matched as a
  // whole word in any case. A process whose name or technology holds one may
  // also store data, as a database server does. A word raises the lead and
  // never rules one out: a process with no such word may store data too.
  const STORE_WORDS = [
    "PostgreSQL", "Postgres", "MySQL", "MariaDB", "SQL Server", "MSSQL", "Oracle", "MongoDB", "DynamoDB",
    "Redis", "Elasticsearch", "OpenSearch", "SQLite", "Cassandra", "SMB", "NFS", "MinIO", "S3",
    "file server", "file share", "mail server", "database", "DB",
  ];
  const STORE_WORD = new RegExp(`\\b(?:${STORE_WORDS.join("|")})\\b`, "i");
  // Whether a data flow either way joins the element `e` in a trust boundary
  // to a data store in that same trust boundary: the person split the store
  // off. An unplaced data store is on no stated host, so it is never beside.
  const storeBeside = e => e.boundary !== null && flows.some(f => [[f.source, f.destination], [f.destination, f.source]].some(
    ([mine, other]) => mine.kind === "element" && mine.key === e.key && other.kind === "element"
      && elementBy(other.key).type === "data_store" && elementBy(other.key).boundary === e.boundary));
  const mayStore = e => e.type === "process" && [e.name, e.technology].some(text => STORE_WORD.test(text))
    && !storeBeside(e);

  // Each item to check: each name the model made up, each element of type
  // unknown, each element and each data flow end of the edge-end rules, each
  // element in no trust boundary between two or more, each process that may
  // also store data, and each data flow that the gate does not check.
  const checks = () => {
    const rows = [];
    boundaries.filter(b => !b.name_stated).forEach(b =>
      rows.push({ item: { kind: "trust_boundary", key: b.key }, label: `${capital(BOUNDARY)} ${b.name}`,
        why: ["The model made up this name."] }));
    elements.forEach(e => {
      const between = e.boundary === null ? joined(e) : [];
      const why = [
        e.name_stated ? null : "The model made up this name.",
        e.type !== "unknown" || added.has(e.key) ? null : "Choose a type.",
        added.has(e.key) ? `The reading added this element, because a ${FLOW} ends at an empty ${BOUNDARY} or group of this name.`
          + (e.type === "unknown" ? " Choose a type, or delete it." : " Accept it, change its type, or delete it.") : null,
        between.length < 2 ? null
          : `Its ${FLOW}s reach more than one ${BOUNDARY}: ${listed(between.map(b => b.name))}. If it sits between them,`
            + ` as a firewall does, put it in a ${BOUNDARY} of its own, or keep it in "${UNPLACED}".`,
        mayStore(e) ? `It may also store data. If it does, add a ${STORE} beside it, and put both in a ${BOUNDARY}`
          + " for the host." : null,
      ].filter(Boolean);
      if (why.length) rows.push({ item: { kind: "element", key: e.key }, label: e.name, why });
    });
    flows.forEach(f => {
      const why = ["source", "destination"].flatMap(side => {
        const end = f[side];
        if (end.kind !== "element") {
          return [`The ${side} end is the ${drawnWords(end.kind)} ${endName(end)}, not an element, so the gate does not`
            + ` check this ${FLOW}. Point the end at an element.`];
        }
        return marks.filter(m => m.flow === f.key && m.end === side).map(m =>
          `The image drew the ${side} end at the ${drawnWords(m.drawn_kind)} ${m.drawn_at}.`
          + ` The reading points it at ${endName(end)}.`);
      });
      if (why.length) rows.push({ item: { kind: "flow", key: f.key }, label: `${capital(FLOW)} ${flowWords(f)}`, why });
    });
    return rows;
  };

  const showPanels = () => {
    const focused = root.contains(document.activeElement) && selectedPanel.contains(document.activeElement)
      ? document.activeElement.dataset.field : null;
    if (selected?.kind !== "element") typeAtSelection = null;
    else if (typeAtSelection?.key !== selected.key) typeAtSelection = { key: selected.key, type: elementBy(selected.key).type };
    strideNote = "";
    selectedPanel.hidden = !selected;
    selectedPanel.replaceChildren(...(selected ? editorOf(selected) : []));
    if (strideLive.textContent !== strideNote) strideLive.textContent = strideNote;
    if (focused) {
      const again = selectedPanel.querySelector(`[data-field="${CSS.escape(focused)}"]`);
      if (again) again.focus({ preventScroll: true });
    }
    const rows = checks();
    checkPanel.replaceChildren(html("h3", {}, `To check (${rows.length})`),
      rows.length ? html("ul", {}, rows.map(row => html("li", {},
        html("button", { type: "button", class: same(row.item, selected) ? "link-button on" : "link-button",
          on: { click: () => select(row.item) } }, row.label),
        html("span", { class: "reading-note" }, ` ${row.why.join(" ")}`))))
        : html("p", { class: "reading-note" }, "Nothing to check."));
    const refused = refusal();
    confirmButton.disabled = Boolean(refused);
    confirmReason.textContent = refused || "";
  };

  // Run `work`, and keep the drawing where it was on the page. A panel of a
  // new height must not let the page scroll the drawing away from the
  // pointer, as the scroll anchoring of a browser can.
  const steady = work => {
    const top = figure.getBoundingClientRect().top;
    work();
    const shift = figure.getBoundingClientRect().top - top;
    if (!shift) return;
    let box = figure.parentElement;
    while (box && !(box.scrollHeight > box.clientHeight && /auto|scroll/.test(getComputedStyle(box).overflowY))) {
      box = box.parentElement;
    }
    (box || document.scrollingElement).scrollTop += shift;
  };
  const select = item => steady(() => {
    selected = item;
    showSelection();
    showPanels();
  });
  const render = () => steady(() => {
    const focused = root.contains(document.activeElement) && drawn && drawn.contains(document.activeElement)
      ? itemAt(document.activeElement) : null;
    draw();
    if (selected && !itemBy(selected)) selected = null;
    showSelection();
    showPanels();
    if (focused && itemBy(focused)) {
      const again = nodeOf(focused);
      if (again) again.focus({ preventScroll: true });
    }
  });
  const change = () => {
    onChange(edited());
    render();
  };

  // The editor of a label, over the label where the drawing shows it.
  const openLabel = item => {
    if (!mayEdit()) return;
    const label = {
      element: ".element-box, .element-fill",
      trust_boundary: ".zone-label",
      flow: "rect.flow-label-box",
    }[item.kind];
    const target = nodesOf(item).map(node => (node.matches(label) ? node : node.querySelector(label))).find(Boolean);
    if (!target) return;
    const thing = itemBy(item);
    const fields = item.kind === "flow"
      ? [["data", "Data", thing.data, limits.data], ["protocol", "Protocol", thing.protocol, limits.name]]
      : [["name", "Name", thing.name, limits.name]];
    const inputs = fields.map(([name, label, value, max]) =>
      html("input", { type: "text", value, maxlength: max, "aria-label": label, placeholder: label.toLowerCase(), "data-field": name }));
    const type = item.kind === "element" ? choice("type", Object.keys(TYPES).map(each => ({ value: each, text: typeWords(each) })),
      thing.type, () => {}) : null;
    if (type) type.setAttribute("aria-label", "Type");
    const editor = html("div", { class: "reading-label-edit", role: "group", "aria-label": "Edit the label" },
      inputs, type, html("button", { type: "button", class: "primary", on: { click: () => close(true) } }, "Done"));
    let closed = false;
    // Close the editor and say true, or say false where it refuses the text
    // and stays open.
    const close = save => {
      if (closed) return true;
      if (save) {
        const values = inputs.map(each => each.value.trim());
        if (item.kind === "flow") {
          [thing.data, thing.protocol] = values;
        } else {
          const list = item.kind === "element" ? elements : boundaries;
          const refused = setName(thing, list, values[0]);
          if (refused) {
            say(editor, refused);
            inputs[0].focus();
            return false;
          }
          if (type) setType(thing, type.value);
        }
      }
      closed = true;
      labelEditor = null;
      editor.remove();
      if (save) change();
      const node = nodeOf(item);
      if (node) node.focus({ preventScroll: true });
      return true;
    };
    editor.addEventListener("keydown", event => {
      if (event.key === "Enter" && event.target.tagName === "INPUT") { event.preventDefault(); close(true); }
      if (event.key === "Escape") { event.preventDefault(); close(false); }
      event.stopPropagation();
    });
    editor.addEventListener("focusout", event => { if (!editor.contains(event.relatedTarget)) close(true); });
    const box = target.getBoundingClientRect();
    const base = figure.getBoundingClientRect();
    editor.style.left = `${box.left - base.left + figure.scrollLeft}px`;
    editor.style.top = `${box.top - base.top + figure.scrollTop}px`;
    editor.style.minWidth = `${Math.max(box.width, 160)}px`;
    figure.append(editor);
    // Whether the text of the editor is refused, with no save.
    const refuses = () => item.kind !== "flow"
      && Boolean(nameRefusal(inputs[0].value.trim(), item.kind === "element" ? elements : boundaries, thing));
    labelEditor = { close, refuses, node: editor };
    editor.scrollIntoView({ block: "nearest", inline: "nearest" });
    inputs[0].focus({ preventScroll: true });
    inputs[0].select();
  };

  // ---- the pointer and the keyboard ----

  let drag = null;
  // The item under the last press of the pointer, and the item of the last
  // tap. A tap reads its item at the press, so a save that draws the drawing
  // again before the release does not lose it.
  let press = null;
  let lastTap = null;
  // The time at which a touch or pen double tap opened a label editor, or null.
  let tapOpened = null;
  const toDrawing = (x, y) => {
    const m = drawn.getScreenCTM();
    return { x: (x - m.e) / m.a, y: (y - m.f) / m.d };
  };
  const under = (event, selector) => document.elementsFromPoint(event.clientX, event.clientY)
    .map(node => node.closest && node.closest(selector)).find(node => node && drawn.contains(node));
  // Where a dragged column lands: before the first other column whose middle
  // is right of the pointer. "No trust boundary stated" stays last.
  const slotAt = (x, key) => {
    const columns = [...drawn.querySelectorAll("g.zone")].filter(zone => zone.dataset.zone && zone.dataset.zone !== key)
      .map(zone => ({ key: zone.dataset.zone, box: zone.querySelector("rect").getBoundingClientRect() }));
    const at = columns.findIndex(column => x < column.box.left + column.box.width / 2);
    return { columns, at: at < 0 ? columns.length : at };
  };
  const line = (node, attributes) => Object.entries(attributes).forEach(([name, value]) => node.setAttribute(name, value));

  figure.addEventListener("pointerdown", event => {
    press = null;
    tapOpened = null;
    if (!drawn || event.button !== 0 || !drawn.contains(event.target)) return;
    const port = event.target.closest(".port");
    const handle = event.target.closest(".end-handle");
    if (port) {
      drag = { kind: "connect", from: port.dataset.portOf,
        start: { x: Number(port.getAttribute("cx")), y: Number(port.getAttribute("cy")) } };
    } else if (handle) {
      const other = drawn.querySelector(`.end-handle:not([data-end="${handle.dataset.end}"])`);
      drag = { kind: "end", flow: selected.key, end: handle.dataset.end,
        start: { x: Number(other.getAttribute("cx")), y: Number(other.getAttribute("cy")) } };
    } else {
      const item = itemAt(event.target);
      if (!item) return;
      press = { item, x: event.clientX, y: event.clientY };
      if (item.kind === "flow") return;
      drag = { kind: item.kind, key: item.key };
    }
    Object.assign(drag, { x: event.clientX, y: event.clientY, started: false, pointer: event.pointerId });
  });
  figure.addEventListener("pointermove", event => {
    if (!drag) {
      const element = drawn && event.target.closest && (event.target.closest("g.element") || event.target.closest(".port"));
      showPorts(element ? element.dataset.element || element.dataset.portOf : selectedElement());
      return;
    }
    if (!drag.started) {
      if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) <= 6) return;
      drag.started = true;
      figure.setPointerCapture(drag.pointer);
      figure.classList.add("dragging");
    }
    const m = drawn.getScreenCTM();
    if (drag.kind === "connect" || drag.kind === "end") {
      const at = toDrawing(event.clientX, event.clientY);
      line(drawn.querySelector(".draft-line"), { x1: drag.start.x, y1: drag.start.y, x2: at.x, y2: at.y, visibility: "visible" });
      drawn.querySelectorAll(".connect-target").forEach(node => node.classList.remove("connect-target"));
      const target = under(event, "g.element");
      if (target) target.classList.add("connect-target");
      return;
    }
    if (drag.kind === "trust_boundary") {
      const moving = nodeOf(drag);
      moving.classList.add("lifted");
      moving.setAttribute("transform", `translate(${(event.clientX - drag.x) / m.a} 0)`);
      const { columns, at } = slotAt(event.clientX, drag.key);
      const edge = at < columns.length ? columns[at].box.left - 8 : columns.length ? columns[columns.length - 1].box.right + 8 : event.clientX;
      const box = moving.querySelector("rect");
      const top = Number(box.getAttribute("y"));
      const x = toDrawing(edge, 0).x;
      line(drawn.querySelector(".insert-line"), { x1: x, x2: x, y1: top, y2: top + Number(box.getAttribute("height")), visibility: "visible" });
      return;
    }
    // A dragged element lifts and follows the pointer, above the others.
    const moving = nodeOf(drag);
    if (!moving.classList.contains("lifted")) {
      moving.classList.add("lifted");
      drawn.append(moving);
    }
    moving.setAttribute("transform", `translate(${(event.clientX - drag.x) / m.a} ${(event.clientY - drag.y) / m.d})`);
    drawn.querySelectorAll("g.zone.drop").forEach(node => node.classList.remove("drop"));
    const zone = under(event, "g.zone");
    if (zone) zone.classList.add("drop");
  });
  const drop = event => {
    const done = drag;
    const tap = press;
    drag = null;
    press = null;
    figure.classList.remove("dragging");
    if (!done || !done.started) {
      tapped(event, tap);
      return;
    }
    if (done.kind === "connect") {
      const target = under(event, "g.element");
      if (target && mayJoin({ kind: "element", key: done.from }, target.dataset.element)) {
        selected = addFlow(done.from, target.dataset.element);
        change();
        openLabel(selected);
        return;
      }
    } else if (done.kind === "end") {
      const target = under(event, "g.element");
      const flow = flowBy(done.flow);
      if (target && mayJoin(otherEnd(flow, done.end), target.dataset.element)) {
        pointEnd(flow, done.end, target.dataset.element);
        change();
        return;
      }
    } else if (done.kind === "trust_boundary") {
      const { columns, at } = slotAt(event.clientX, done.key);
      order = columns.map(column => column.key);
      order.splice(at, 0, done.key);
    } else {
      const zone = under(event, "g.zone");
      const element = elementBy(done.key);
      const into = zone ? zone.dataset.zone || null : undefined;
      if (zone && into !== element.boundary) {
        element.boundary = into;
        change();
        return;
      }
    }
    render();
  };
  figure.addEventListener("pointerup", drop);
  figure.addEventListener("pointercancel", () => {
    drag = null;
    press = null;
    figure.classList.remove("dragging");
    render();
  });
  figure.addEventListener("pointerleave", () => {
    if (drag) return;
    press = null;
    showPorts(selectedElement());
  });
  // A tap on an item selects it, and a second tap clears it. A double-click
  // on one item edits its label: for a mouse, the second press of the
  // browser's count of the clicks; for a touch or a pen, which sends its
  // mousedown after the release, a second tap within DOUBLE_TAP_MS.
  // The label editor that a touch or pen double tap opened keeps the focus:
  // the mousedown that the touch or pen sends after the release must not
  // move it. The next press of any pointer drops the mark.
  figure.addEventListener("mousedown", event => {
    if (press) press.count = event.detail;
    const opened = tapOpened;
    tapOpened = null;
    if (opened !== null && event.timeStamp - opened < LATE_MOUSEDOWN_MS && labelEditor && !labelEditor.node.contains(event.target)) {
      event.preventDefault();
    }
  });
  // A click that no pointer sent (its count of clicks is 0), as from a
  // screen reader or a script, selects its item and clears it as a tap does.
  figure.addEventListener("click", event => {
    if (event.detail !== 0 || !drawn || !drawn.contains(event.target)) return;
    const item = itemAt(event.target);
    if (item) select(same(item, selected) ? null : item);
  });
  const tapped = (event, tap) => {
    if (!tap || Math.hypot(event.clientX - tap.x, event.clientY - tap.y) > 6) return;
    const again = Boolean(lastTap) && same(lastTap.item, tap.item);
    const twice = again && (event.pointerType === "mouse" ? tap.count === 2 : event.timeStamp - lastTap.at < DOUBLE_TAP_MS);
    lastTap = { item: tap.item, at: event.timeStamp };
    if (twice) {
      select(tap.item);
      openLabel(tap.item);
      if (event.pointerType !== "mouse") tapOpened = event.timeStamp;
    } else {
      select(same(tap.item, selected) ? null : tap.item);
    }
  };
  root.addEventListener("keydown", event => {
    if (["INPUT", "SELECT", "TEXTAREA"].includes(event.target.tagName)) return;
    const item = drawn && drawn.contains(event.target) ? itemAt(event.target) : null;
    // Delete, or Backspace (the "delete" key of a Mac), removes the selected
    // item while the focus is in the drawing, never on a button.
    if (["Delete", "Backspace"].includes(event.key) && selected && drawn && drawn.contains(event.target)) {
      event.preventDefault();
      remove(selected);
      selected = null;
      change();
    } else if (event.key === "Escape" && selected) {
      select(null);
    } else if (item && event.key === " ") {
      event.preventDefault();
      select(same(item, selected) ? null : item);
    } else if (item && event.key === "Enter") {
      event.preventDefault();
      select(item);
      openLabel(item);
    }
  });

  // Escape closes the large image where it shows, and a click outside the
  // thumbnail closes the pinned image. With a label editor open, Escape
  // closes only that editor.
  const unpin = event => {
    if (event.type === "click") {
      if (pinned && !thumb.contains(event.target)) pin(false);
    } else if (event.key === "Escape" && !labelEditor && (pinned || thumb.matches(":hover, :focus-visible"))) {
      escaped = true;
      pin(false);
    }
  };
  document.addEventListener("keydown", unpin, true);
  document.addEventListener("click", unpin, true);
  render();

  return {
    // Show or hide the squares, the hint and the note of a type change.
    showCategories(on) {
      if (on === showsCategories) return;
      showsCategories = on;
      steady(showPanels);
    },
    takeOrigins(saved) {
      const lists = [
        [boundaries, saved.trust_boundaries],
        [elements, saved.elements],
        [flows, saved.data_flows],
      ];
      // A row that is not the shape of the editor's lists, or that holds an
      // origin the editor does not know, changes nothing: the server still
      // holds its own origins, and the next save or load shows them.
      const fits = lists.every(([items, kept]) => Array.isArray(kept) && kept.length === items.length
        && kept.every(item => Object.hasOwn(ORIGINS, item?.origin)));
      if (!fits) return;
      for (const [items, kept] of lists) {
        items.forEach((item, at) => { item.origin = kept[at].origin; });
      }
      render();
    },
    destroy() {
      document.removeEventListener("keydown", unpin, true);
      document.removeEventListener("click", unpin, true);
      container.replaceChildren();
    },
  };
}
