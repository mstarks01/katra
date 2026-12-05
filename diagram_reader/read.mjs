// Reads one Mermaid diagram on stdin and prints its structure as one JSON line
// (ADR 0121). A flowchart goes through Mermaid's flowchart grammar, an
// architecture-beta diagram through the Langium grammar in @mermaid-js/parser.
// An architecture icon is printed as written: what it means is extraction's
// judgement. A flowchart shape is not printed: it is a drawing choice with no
// fixed meaning, and the diagram text above the structure still shows it.
//
// The structure writes each label and each diagram ID once (ADR 0156).
// `labels` holds each distinct label. `parts` holds each group, node and
// junction, and a part names its label and the group that holds it by index.
// Each entry of `edges` holds the edges of one line that share a label and an
// arrow, and each of its `ends` is a pair of part indexes. So the structure
// grows with the diagram text, also where `a & b --> c & d` makes one edge for
// each pair.
//
// Output: {"structure": {...}} for a diagram it read, {"refused": "..."} for
// one it cannot read. Exit code 3 means a file of the reader is missing, such
// as a package or the jsdom file beside the bundle, so the caller can tell an
// install fault from a diagram fault. The service runs the bundle that
// build.mjs writes from this file (ADR 0160).
import { readFileSync } from "node:fs";

const text = readFileSync(0, "utf8");
const lines = text.split("\n");

// The first diagram line, past blank lines, %% comments and front matter.
function header() {
  let inFrontMatter = false;
  for (const raw of lines) {
    const line = raw.trim();
    if (line === "---") { inFrontMatter = !inFrontMatter; continue; }
    if (inFrontMatter || !line || line.startsWith("%%")) continue;
    return line;
  }
  return "";
}

// The words of each line, and the lines of each word in order. Both are built
// once, so a lookup reads only the lines that hold its first token.
const wordsOf = lines.map((line) => new Set(line.split(/[^A-Za-z0-9_-]+/)));
const linesOf = new Map();
wordsOf.forEach((words, index) => {
  for (const word of words) {
    if (!linesOf.has(word)) linesOf.set(word, []);
    linesOf.get(word).push(index);
  }
});

// The first line that holds every token as a whole word, 1-based.
function lineOf(first, ...rest) {
  const index = (linesOf.get(first) ?? []).find(
    (at) => rest.every((token) => wordsOf[at].has(token)));
  return index === undefined ? null : index + 1;
}

// A label as plain text: a line break a space, any other markup dropped, and
// each entity code decoded to its character. A flowchart label then reads as
// Mermaid draws it. An architecture label reads as its author meant it: Mermaid
// draws that label as SVG text, which decodes only `&amp;`, `&lt;`, `&gt;` and
// `&#39;`. Mermaid encodes `#quot;` and `#34;` in the source before it parses,
// so the flowchart parser gives placeholders. The architecture parser reads the
// source as written, so the codes are encoded here first. Each becomes `&quot;`
// or `&#34;` before the DOM decodes it.
function plain(label) {
  const text = String(label ?? "")
    .replace(/#(\d+);/g, "ﬂ°°$1¶ß")
    .replace(/#(\w+);/g, "ﬂ°$1¶ß")
    .replace(/<br\s*\/?>/gi, " ")
    .replace(/<[^>]*>/g, "")
    .replace(/ﬂ°°/g, "&#")
    .replace(/ﬂ°/g, "&")
    .replace(/¶ß/g, ";");
  return decoded(text).replace(/\s+/g, " ").trim();
}

function decoded(text) {
  const area = document.createElement("textarea");
  area.innerHTML = text;
  return area.value;
}

function arrowOf(type) {
  if (type.startsWith("double_arrow")) return "both";
  if (type === "arrow_open" || type === "invisible") return "none";
  return "forward";
}

// Mermaid's flowchart grammar and the entity decode both need a DOM.
async function useDom() {
  const { JSDOM } = await import("jsdom");
  const dom = new JSDOM("<!doctype html><body></body>");
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
}

// The structure under construction: each label and each part once.
function table(kind) {
  const labels = [];
  const labelIndex = new Map();
  const parts = [];
  const partIndex = new Map();
  const edges = new Map();
  const label = (text) => {
    if (!text) return null;
    if (!labelIndex.has(text)) {
      labelIndex.set(text, labels.length);
      labels.push(text);
    }
    return labelIndex.get(text);
  };
  const part = (id) => {
    if (!partIndex.has(id)) throw new Error(`the diagram names no part ${id}`);
    return partIndex.get(id);
  };
  return {
    // A part whose label is its ID has no label of its own.
    add(type, id, text, shape, group, line) {
      partIndex.set(id, parts.length);
      parts.push({
        type, id, label: text === id ? null : label(text), shape,
        group: group == null ? null : part(group), line });
    },
    edge(source, target, text, arrow, line) {
      const key = JSON.stringify([text, arrow, line]);
      if (!edges.has(key)) edges.set(key, { label: label(text), arrow, line, ends: [] });
      edges.get(key).ends.push([part(source), part(target)]);
    },
    structure() {
      return { kind, labels, parts, edges: [...edges.values()] };
    },
  };
}

async function flowchart() {
  const { default: mermaid } = await import("mermaid");
  mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });
  const db = (await mermaid.mermaidAPI.getDiagramFromText(text)).db;
  const subgraphs = db.getSubGraphs();
  const parentOf = new Map();
  for (const subgraph of subgraphs) {
    for (const member of subgraph.nodes) if (!parentOf.has(member)) parentOf.set(member, subgraph.id);
  }
  const groupIds = new Set(subgraphs.map((subgraph) => subgraph.id));
  const read = table("flowchart");
  // Mermaid lists a subgraph after the subgraphs it holds, so each parent
  // goes in first.
  const added = new Set();
  const addGroup = (subgraph) => {
    if (added.has(subgraph.id)) return;
    added.add(subgraph.id);
    const parent = subgraphs.find((other) => other.id === parentOf.get(subgraph.id));
    if (parent) addGroup(parent);
    read.add("group", subgraph.id, plain(subgraph.title) || subgraph.id, null,
      parentOf.get(subgraph.id) ?? null, lineOf(subgraph.id));
  };
  subgraphs.forEach(addGroup);
  for (const vertex of db.getVertices().values()) {
    if (groupIds.has(vertex.id)) continue;
    read.add("node", vertex.id, plain(vertex.text) || vertex.id, null,
      parentOf.get(vertex.id) ?? null, lineOf(vertex.id));
  }
  for (const edge of db.getEdges()) {
    read.edge(edge.start, edge.end, plain(edge.text), arrowOf(edge.type || "arrow_point"),
      lineOf(edge.start, edge.end));
  }
  return read.structure();
}

// The 1-based diagram line of an architecture AST node, from Langium's own
// position.
function astLine(node) {
  const line = node.$cstNode?.range.start.line;
  return line === undefined ? null : line + 1;
}

async function architecture() {
  const { parse } = await import("@mermaid-js/parser");
  const ast = await parse("architecture", text);
  const parentOf = new Map([...ast.services, ...ast.junctions].map((item) => [item.id, item.in ?? null]));
  // An end marked {group} is the group that holds the node, not the node.
  const end = (id, group) => (group && parentOf.get(id)) || id;
  const read = table("architecture");
  const groupOf = new Map(ast.groups.map((group) => [group.id, group]));
  const added = new Set();
  const addGroup = (group) => {
    if (added.has(group.id)) return;
    added.add(group.id);
    if (groupOf.has(group.in)) addGroup(groupOf.get(group.in));
    read.add("group", group.id, plain(group.title) || group.id, null, group.in ?? null,
      astLine(group));
  };
  ast.groups.forEach(addGroup);
  for (const service of ast.services) {
    read.add("node", service.id, plain(service.title) || service.id, service.icon ?? "",
      service.in ?? null, astLine(service));
  }
  for (const junction of ast.junctions) {
    read.add("junction", junction.id, null, null, junction.in ?? null, astLine(junction));
  }
  for (const edge of ast.edges) {
    read.edge(end(edge.lhsId, edge.lhsGroup), end(edge.rhsId, edge.rhsGroup), plain(edge.title),
      edge.lhsInto && edge.rhsInto ? "both" : edge.rhsInto ? "forward" : edge.lhsInto ? "backward" : "none",
      astLine(edge));
  }
  return read.structure();
}

const first = header();
const read = /^(flowchart|graph)\b/.test(first) ? flowchart
  : /^architecture-beta\b/.test(first) ? architecture : null;
try {
  if (!read) {
    console.log(JSON.stringify({ refused: "the diagram is not a flowchart or an architecture-beta diagram" }));
  } else {
    await useDom();
    console.log(JSON.stringify({ structure: await read() }));
  }
} catch (error) {
  if (error?.code === "MODULE_NOT_FOUND" || error?.code === "ERR_MODULE_NOT_FOUND") {
    console.error(String(error.message));
    process.exit(3);
  }
  console.log(JSON.stringify({ refused: String(error?.message ?? error).slice(0, 500) }));
}
